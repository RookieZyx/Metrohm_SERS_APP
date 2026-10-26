package ch.sers.android

import android.webkit.JavascriptInterface
import android.webkit.WebView
import org.json.JSONObject

/**
 * `window.SersBridge` for the page (replaces HTTP + WebSocket of the PC app).
 *
 * - `request(id, method, path, body)` → `window.__sersResolve(id, status, json)`
 * - `subscribe()` → worker events as `window.__sersEvent(json)`
 *
 * JavaScript calls arrive on a WebView binder thread; Python runs on [SersRuntime.pool];
 * results go back to the page on the UI thread.
 */
class SersBridge(private val web: WebView, private val activity: MainActivity) {
    @Volatile private var token: Int? = null
    @Volatile private var closed = false

    @JavascriptInterface
    fun request(id: Int, method: String, path: String, body: String?) {
        SersRuntime.pool.execute {
            val (status, json) = SersRuntime.handle(method, path, body)
            eval("window.__sersResolve($id, $status, ${JSONObject.quote(json)})")
        }
    }

    /** Called once per page load; a reload replaces the previous subscription. */
    @JavascriptInterface
    fun subscribe() {
        SersRuntime.pool.execute {
            synchronized(this) {
                token?.let { SersRuntime.unsubscribe(it) }
                token = null
                if (closed) return@execute
                token = SersRuntime.subscribe(EventSink { json ->
                    eval("window.__sersEvent && window.__sersEvent(${JSONObject.quote(json)})")
                })
            }
        }
    }

    @JavascriptInterface
    fun isSimulated(): Boolean = SersRuntime.simulate

    /** True when the core talks to a real MIRA over Bluetooth (not the simulator). */
    @JavascriptInterface
    fun isBluetooth(): Boolean = SersRuntime.transport != null && !SersRuntime.simulate

    /** Debug build (shows the simulate-mode switch on the Device tab). */
    @JavascriptInterface
    fun isDebug(): Boolean = BuildConfig.DEBUG

    /** Open the native debug dialog (simulate mode on/off). */
    @JavascriptInterface
    fun debugMenu() {
        if (BuildConfig.DEBUG) activity.runOnUiThread { activity.showDebugMenu() }
    }

    /** Share a zip from `SERS_App/exports/` with the Android share sheet (History). */
    @JavascriptInterface
    fun shareFile(path: String) {
        activity.runOnUiThread { activity.shareZip(path) }
    }

    /** Open the native "Choose MIRA" list (Device tab). */
    @JavascriptInterface
    fun chooseMira() {
        activity.runOnUiThread { activity.chooseMira() }
    }

    /** The Activity is going away: stop sending events to its WebView. */
    fun close() {
        closed = true
        SersRuntime.pool.execute {
            synchronized(this) { token?.let { SersRuntime.unsubscribe(it) }; token = null }
        }
    }

    private fun eval(js: String) {
        if (closed) return
        web.post { if (!closed) web.evaluateJavascript(js, null) }
    }
}
