package ch.sers.android

import android.Manifest
import android.app.Activity
import android.content.pm.PackageManager
import android.os.Bundle
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.webkit.WebViewAssetLoader
import com.chaquo.python.Python
import org.json.JSONObject
import java.util.concurrent.Executors

/**
 * Milestone 0 feasibility spike: WebView (via WebViewAssetLoader) + Chaquopy + RFCOMM `id`.
 * Python and Bluetooth always run on a background thread, never on the UI thread.
 */
class MainActivity : Activity() {

    private lateinit var web: WebView
    private val worker = Executors.newSingleThreadExecutor()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val loader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()
        web = WebView(this)
        web.settings.javaScriptEnabled = true
        web.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(
                view: WebView, request: WebResourceRequest,
            ): WebResourceResponse? = loader.shouldInterceptRequest(request.url)
        }
        web.addJavascriptInterface(SpikeBridge(), "SpikeBridge")
        setContentView(web)
        web.loadUrl("https://appassets.androidplatform.net/assets/spike/m0.html")
    }

    override fun onDestroy() {
        worker.shutdownNow()
        super.onDestroy()
    }

    /** Sends a result back to the page as `window.spikeResult(kind, json)` on the UI thread. */
    private fun reply(kind: String, json: String) {
        val js = "window.spikeResult(${JSONObject.quote(kind)}, ${JSONObject.quote(json)})"
        runOnUiThread { web.evaluateJavascript(js, null) }
    }

    private inner class SpikeBridge {
        /** Runs `m0_spike.run_json()` (sers.unmixing on the fixtures) in Python. */
        @JavascriptInterface
        fun runUnmixing() {
            worker.execute {
                val out = try {
                    Python.getInstance().getModule("m0_spike").callAttr("run_json").toString()
                } catch (e: Throwable) {
                    JSONObject().put("error", e.toString()).toString()
                }
                reply("unmixing", out)
            }
        }

        /** Connects to the bonded "Mira DS" device and sends only `id`. Run by the user. */
        @JavascriptInterface
        fun bluetoothId() {
            if (checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT)
                != PackageManager.PERMISSION_GRANTED
            ) {
                runOnUiThread {
                    requestPermissions(arrayOf(Manifest.permission.BLUETOOTH_CONNECT), REQ_BT)
                }
                reply("bt", "BLUETOOTH_CONNECT not granted yet - allow it, then tap again.")
                return
            }
            worker.execute { reply("bt", BtIdSpike.run(this@MainActivity) { reply("bt", it) }) }
        }
    }

    private companion object {
        const val REQ_BT = 1
    }
}
