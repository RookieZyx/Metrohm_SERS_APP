package ch.sers.android

import android.Manifest
import android.bluetooth.BluetoothManager
import android.content.Context
import androidx.annotation.RequiresPermission
import java.io.IOException
import java.util.UUID

/**
 * Milestone 0: open an RFCOMM socket to the bonded MIRA and send `id` — nothing else.
 * The command is hard-coded on purpose; this spike can never send any other command.
 */
object BtIdSpike {
    private val SPP_UUID: UUID = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB")
    private const val PROMPT = "\r\n\r\n>"
    private const val TIMEOUT_MS = 15_000L

    /** Returns a human-readable report; [progress] receives intermediate status lines. */
    @RequiresPermission(Manifest.permission.BLUETOOTH_CONNECT)
    fun run(context: Context, progress: (String) -> Unit): String {
        val adapter = context.getSystemService(BluetoothManager::class.java)?.adapter
            ?: return "No Bluetooth adapter."
        if (!adapter.isEnabled) return "Bluetooth is off - turn it on in Android settings."
        val bonded = adapter.bondedDevices.orEmpty()
        val miras = bonded.filter { (it.name ?: "").trim().startsWith("Mira DS", ignoreCase = true) }
        if (miras.isEmpty()) {
            val names = bonded.joinToString("\n") { "  '${it.name}' (${it.address}, type ${it.type})" }
            return "No paired 'Mira DS' device. Pair it in Android Settings (PIN 1234).\n" +
                "Bonded devices (${bonded.size}):\n$names"
        }
        val device = miras.first()
        progress("Connecting to ${device.name} (${device.address}) ...")
        val t0 = System.currentTimeMillis()
        return try {
            device.createRfcommSocketToServiceRecord(SPP_UUID).use { sock ->
                sock.connect()
                val tConnect = System.currentTimeMillis() - t0
                sock.outputStream.apply { write("id\r".toByteArray(Charsets.US_ASCII)); flush() }
                val input = sock.inputStream
                val buf = StringBuilder()
                val deadline = System.currentTimeMillis() + TIMEOUT_MS
                while (!buf.endsWith(PROMPT) && System.currentTimeMillis() < deadline) {
                    if (input.available() > 0) {
                        val b = ByteArray(input.available())
                        val n = input.read(b)
                        buf.append(String(b, 0, n, Charsets.US_ASCII))
                    } else {
                        Thread.sleep(20)
                    }
                }
                val reply = buf.toString().replace("\r", "\\r").replace("\n", "\\n")
                val ok = if (buf.endsWith(PROMPT)) "OK" else "TIMEOUT (no prompt)"
                "$ok - ${device.name}\nconnect ${tConnect} ms\nreply: $reply"
            }
        } catch (e: IOException) {
            "Connect failed: ${e.message}\nIs the MIRA in Bluetooth Mode (System Settings → " +
                "Transfer Data → Enable Bluetooth) and within 10 m?"
        }
    }
}
