package ch.sers.android

import android.content.Context
import android.util.Log
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import org.json.JSONObject
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * The Python core (`sers.android_api`) for the whole process — not per Activity, so a
 * recreated Activity or a reloaded page reuses the running device worker.
 *
 * Python is never called on the UI thread: [init] starts it on its own thread, [handle] and
 * [subscribe] run on a small pool and wait until init has finished. [shutdown] closes the
 * link (the app was closed); a later [init] starts a fresh worker. Init and shutdown run in
 * order on one lifecycle thread, so a quick reopen cannot overtake the shutdown.
 */
object SersRuntime {
    private const val TAG = "SersRuntime"

    /** Requests run here (like FastAPI's thread pool); the device itself is owned by the Python worker thread. */
    val pool: ExecutorService = Executors.newFixedThreadPool(4)
    private val lifecycle: ExecutorService = Executors.newSingleThreadExecutor { Thread(it, "sers-lifecycle") }

    @Volatile private var ready = CountDownLatch(1)
    @Volatile private var api: PyObject? = null
    @Volatile private var initError: String? = null
    @Volatile var simulate: Boolean = false
        private set
    @Volatile var transport: BluetoothTransport? = null
        private set
    private var started = false

    /** Latest worker state ("idle", "measuring", ...), for keep-screen-on and the close warning. */
    @Volatile var deviceState: String = "detecting"
        private set
    /** Called (on a background thread) whenever [deviceState] changes. */
    @Volatile var onDeviceState: ((String) -> Unit)? = null

    /** Start Python and the device worker (idempotent while running). */
    @Synchronized
    fun init(context: Context, simulate: Boolean) {
        if (started) return
        started = true
        this.simulate = simulate
        val latch = CountDownLatch(1)
        ready = latch
        val home = File(context.applicationContext.getExternalFilesDir(null), "SERS_App")
        val bt = if (simulate) null else (transport ?: BluetoothTransport(context))
        transport = bt
        lifecycle.execute {
            api = null
            initError = null
            try {
                val py = Python.getInstance()
                // paths.py reads SERS_APP_HOME at import: set it before anything imports `sers`.
                py.getModule("os").get("environ")!!.callAttr("__setitem__", "SERS_APP_HOME", home.path)
                val module = py.getModule("sers.android_api")
                module.callAttr("init", home.path, simulate, bt)
                module.callAttr("subscribe", EventSink(::watchState))
                api = module
                Log.i(TAG, "sers.android_api ready (simulate=$simulate, home=$home)")
            } catch (e: Throwable) {
                initError = e.message ?: e.toString()
                Log.e(TAG, "init failed", e)
            } finally {
                latch.countDown()
            }
        }
    }

    /** One API call → (status, json text). Blocks until init has finished; call off the UI thread. */
    fun handle(method: String, path: String, body: String?): Pair<Int, String> {
        ready.await()
        val module = api ?: return 503 to JSONObject().put("detail", initError).toString()
        return try {
            val out = module.callAttr("handle", method, path, body?.ifEmpty { null }).asList()
            out[0].toInt() to out[1].toString()
        } catch (e: Throwable) {
            Log.e(TAG, "handle $method $path failed", e)
            500 to JSONObject().put("detail", e.message ?: e.toString()).toString()
        }
    }

    /**
     * Register [sink] for worker events (the first one is a snapshot). Returns a token for
     * [unsubscribe], or null if the core did not start (then [sink] gets a state event saying why).
     */
    fun subscribe(sink: EventSink): Int? {
        ready.await()
        val module = api
        if (module == null) {
            sink.onEvent(
                JSONObject().put("type", "state").put("state", "no_device")
                    .put("message", initError).toString()
            )
            return null
        }
        return module.callAttr("subscribe", sink).toInt()
    }

    fun unsubscribe(token: Int) {
        pool.execute {
            try {
                api?.callAttr("unsubscribe", token)
            } catch (e: Throwable) {
                Log.e(TAG, "unsubscribe failed", e)
            }
        }
    }

    /** Ask the worker to detect again now (e.g. permission granted, another MIRA chosen). */
    fun detectAgain() {
        pool.execute { handle("POST", "/api/detect", "{}") }
    }

    /**
     * Cancel any set and close the link (no `software off` over Bluetooth) — the app was
     * closed. Runs in the background; a later [init] starts a new worker after it.
     */
    @Synchronized
    fun shutdown(timeoutS: Double, then: (() -> Unit)? = null) {
        if (!started) { then?.invoke(); return }
        started = false
        lifecycle.execute {
            val module = api
            api = null
            initError = "The app is closing."
            try {
                module?.callAttr("shutdown", timeoutS)
            } catch (e: Throwable) {
                Log.e(TAG, "shutdown failed", e)
            }
            transport?.close()
            setState("detecting")
            Log.i(TAG, "sers.android_api shut down")
            then?.invoke()
        }
    }

    /** Kotlin's own listener: picks the device state out of state/snapshot events. */
    private fun watchState(json: String) {
        if (!json.startsWith("{\"type\": \"state\"") && !json.startsWith("{\"type\": \"snapshot\"")) return
        try {
            JSONObject(json).optString("state").takeIf { it.isNotEmpty() }?.let(::setState)
        } catch (e: Exception) {
            Log.w(TAG, "bad event: ${e.message}")
        }
    }

    private fun setState(state: String) {
        if (state == deviceState) return
        deviceState = state
        onDeviceState?.invoke(state)
    }
}

/** Receives worker events from Python (`android_api.subscribe` calls `onEvent(String)`). */
class EventSink(private val deliver: (String) -> Unit) {
    fun onEvent(json: String) = deliver(json)
}
