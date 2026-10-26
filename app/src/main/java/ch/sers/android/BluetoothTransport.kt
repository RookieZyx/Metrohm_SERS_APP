@file:Suppress("FunctionName")

package ch.sers.android

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothSocket
import android.content.Context
import android.content.pm.PackageManager
import android.util.Log
import java.io.IOException
import java.io.InputStream
import java.util.UUID

/**
 * The MIRA's classic Bluetooth SPP link (PROTOCOL.md §8) for `sers.mira.bt_backend`.
 *
 * Python calls the snake_case methods (the `BtTransport` protocol). None of them throws:
 * failures come back as return values. A reader thread fills a buffer so [available] and
 * timed [read]s work like pyserial. This class only moves bytes — the command whitelist
 * lives in Python (`protocol.py`).
 *
 * Only bonded devices are used (no scanning), so only `BLUETOOTH_CONNECT` is needed.
 */
@SuppressLint("MissingPermission") // every entry point checks hasPermission() first
class BluetoothTransport(context: Context) {
    private val app = context.applicationContext
    private val prefs = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private val buffer = RxBuffer()
    private val lock = Any()

    @Volatile private var problem: String? = null
    @Volatile private var socket: BluetoothSocket? = null
    @Volatile private var connected = false

    // ------------------------------------------------------------------ finding the MIRA

    /** Name of the chosen bonded MIRA, or null (then [problem] says why). */
    fun find_mira(): String? {
        return chosenMira()?.let { nameOf(it) }
    }

    /** Why [find_mira] returned null: a key of `bt_backend.PROBLEMS`. */
    fun problem(): String? = problem

    /** All bonded MIRAs (name starts with "Mira DS", any case), for the chooser. */
    fun bondedMiras(): List<BluetoothDevice> {
        val adapter = adapter() ?: return emptyList()
        if (!hasPermission() || !adapter.isEnabled) return emptyList()
        return adapter.bondedDevices.orEmpty()
            .filter { nameOf(it).startsWith(NAME_PREFIX, ignoreCase = true) }
            .sortedBy { nameOf(it) }
    }

    /** Remember the user's choice when several MIRAs are paired. */
    fun choose(address: String) {
        prefs.edit().putString(KEY_ADDRESS, address).apply()
    }

    fun chosenAddress(): String? = prefs.getString(KEY_ADDRESS, null)

    private fun chosenMira(): BluetoothDevice? {
        val adapter = adapter()
        problem = when {
            adapter == null -> "no_adapter"
            !hasPermission() -> "no_permission"
            !adapter.isEnabled -> "off"
            else -> null
        }
        if (problem != null) return null
        val miras = bondedMiras()
        val remembered = chosenAddress()
        return when {
            miras.isEmpty() -> { problem = "not_paired"; null }
            miras.size == 1 -> miras[0]
            else -> miras.firstOrNull { it.address == remembered } ?: run { problem = "several"; null }
        }
    }

    // ------------------------------------------------------------------ the socket

    /** Open the RFCOMM socket to the MIRA named [name]. Null on success, else the error text. */
    fun connect(name: String): String? {
        close()
        val device = chosenMira()?.takeIf { nameOf(it) == name }
            ?: return "MIRA '$name' is no longer available (${problem ?: "renamed"})"
        val t0 = System.currentTimeMillis()
        return try {
            val sock = device.createRfcommSocketToServiceRecord(SPP_UUID)
            synchronized(lock) { socket = sock }
            sock.connect() // blocks until connected or failed (MIRA not in Bluetooth Mode, out of range)
            synchronized(lock) {
                if (socket !== sock) throw IOException("closed while connecting")
                buffer.clear()
                connected = true
            }
            startReader(sock)
            Log.i(TAG, "connected to $name in ${System.currentTimeMillis() - t0} ms")
            null
        } catch (e: IOException) {
            Log.i(TAG, "connect to $name failed after ${System.currentTimeMillis() - t0} ms: ${e.message}")
            close()
            e.message ?: e.toString()
        } catch (e: SecurityException) {
            close()
            problem = "no_permission"
            e.message ?: e.toString()
        }
    }

    fun is_connected(): Boolean = connected

    /** Bytes waiting in the receive buffer. */
    fun available(): Int = buffer.size()

    /**
     * Up to [max_bytes], waiting at most [timeout_ms] for the first byte. Empty on timeout;
     * null if the link is lost and nothing is buffered.
     */
    fun read(max_bytes: Int, timeout_ms: Int): ByteArray? =
        buffer.take(max_bytes, timeout_ms.toLong()) { connected }

    /** Send [data]; false if the link is lost. */
    fun write(data: ByteArray): Boolean {
        val sock = socket ?: return false
        if (!connected) return false
        return try {
            sock.outputStream.apply { write(data); flush() }
            true
        } catch (e: IOException) {
            Log.w(TAG, "write failed: ${e.message}")
            lost()
            false
        }
    }

    /** Close the socket (also aborts a connect in progress). Safe to call any time. */
    fun close() {
        val sock = synchronized(lock) {
            val s = socket
            socket = null
            connected = false
            s
        }
        try {
            sock?.close()
        } catch (_: IOException) {
        }
        buffer.wake()
    }

    private fun lost() {
        connected = false
        buffer.wake()
    }

    private fun startReader(sock: BluetoothSocket) {
        Thread({
            val chunk = ByteArray(4096)
            val input: InputStream = try { sock.inputStream } catch (_: IOException) { lost(); return@Thread }
            try {
                while (true) {
                    val n = input.read(chunk)
                    if (n < 0) break
                    if (n > 0) buffer.put(chunk, n)
                }
            } catch (e: IOException) {
                Log.i(TAG, "link ended: ${e.message}")
            }
            if (socket === sock) lost()
        }, "bt-reader").apply { isDaemon = true }.start()
    }

    // ------------------------------------------------------------------ helpers

    private fun adapter(): BluetoothAdapter? =
        app.getSystemService(BluetoothManager::class.java)?.adapter

    fun hasPermission(): Boolean =
        app.checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED

    private fun nameOf(d: BluetoothDevice): String = (d.name ?: "").trim()

    companion object {
        private const val TAG = "BluetoothTransport"
        private val SPP_UUID: UUID = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB")
        const val NAME_PREFIX = "Mira DS" // bonded as "MIRA DS <serial>" (PROTOCOL §8)
        private const val PREFS = "sers"
        private const val KEY_ADDRESS = "mira_address"
    }
}

/** Bytes received from the MIRA, waiting to be read by Python. */
private class RxBuffer {
    private val lock = Object()
    private var data = ByteArray(64 * 1024)
    private var size = 0

    fun size(): Int = synchronized(lock) { size }

    fun clear() = synchronized(lock) { size = 0 }

    fun wake() = synchronized(lock) { lock.notifyAll() }

    fun put(src: ByteArray, n: Int) = synchronized(lock) {
        if (size + n > data.size) data = data.copyOf(maxOf(data.size * 2, size + n))
        System.arraycopy(src, 0, data, size, n)
        size += n
        lock.notifyAll()
    }

    /** See [BluetoothTransport.read]. */
    fun take(max: Int, timeoutMs: Long, alive: () -> Boolean): ByteArray? = synchronized(lock) {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (size == 0) {
            if (!alive()) return null
            val left = deadline - System.currentTimeMillis()
            if (left <= 0) return ByteArray(0)
            lock.wait(left)
        }
        val n = minOf(max, size)
        val out = data.copyOf(n)
        System.arraycopy(data, n, data, 0, size - n)
        size -= n
        out
    }
}
