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
 * Python is never called on the UI thread: [init] starts it on its own thread, [request] and
 * [subscribe] run on a small pool and wait until init has finished.
 */
object SersRuntime {
    private const val TAG = "SersRuntime"

    /** Requests run here (like FastAPI's thread pool); the device itself is owned by the Python worker thread. */
    val pool: ExecutorService = Executors.newFixedThreadPool(4)

    private val ready = CountDownLatch(1)
    @Volatile private var api: PyObject? = null
    @Volatile private var initError: String? = null
    @Volatile var simulate: Boolean = false
        private set
    private var started = false

    /** Start Python and the device worker once per process (idempotent). */
    @Synchronized
    fun init(context: Context, simulate: Boolean) {
        if (started) return
        started = true
        this.simulate = simulate
        val home = File(context.applicationContext.getExternalFilesDir(null), "SERS_App")
        Thread({
            try {
                val py = Python.getInstance()
                // paths.py reads SERS_APP_HOME at import: set it before anything imports `sers`.
                py.getModule("os").get("environ")!!.callAttr("__setitem__", "SERS_APP_HOME", home.path)
                val module = py.getModule("sers.android_api")
                if (!simulate) {
                    // The Bluetooth transport (Kotlin) arrives in milestone 3.
                    throw IllegalStateException(
                        "Bluetooth is not available yet (milestone 3). Use simulate mode (debug menu ⚙)."
                    )
                }
                module.callAttr("init", home.path, simulate)
                api = module
                Log.i(TAG, "sers.android_api ready (simulate=$simulate, home=$home)")
            } catch (e: Throwable) {
                initError = e.message ?: e.toString()
                Log.e(TAG, "init failed", e)
            } finally {
                ready.countDown()
            }
        }, "sers-init").start()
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

    /** Cancel any set and close the link (used before restarting the process). Blocking. */
    fun shutdown(timeoutS: Double) {
        if (ready.count > 0L) return
        try {
            api?.callAttr("shutdown", timeoutS)
        } catch (e: Throwable) {
            Log.e(TAG, "shutdown failed", e)
        }
    }
}

/** Receives worker events from Python (`android_api.subscribe` calls `onEvent(String)`). */
class EventSink(private val deliver: (String) -> Unit) {
    fun onEvent(json: String) = deliver(json)
}
