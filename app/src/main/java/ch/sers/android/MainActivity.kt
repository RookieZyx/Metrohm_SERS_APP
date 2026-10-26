package ch.sers.android

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.view.WindowInsets
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import androidx.webkit.WebViewAssetLoader
import kotlin.system.exitProcess

/**
 * The SERS page (`web/`, packaged as assets) in a WebView, talking to the Python core
 * through [SersBridge]. Debug builds have a ⚙ button to switch simulate mode.
 */
class MainActivity : Activity() {

    private lateinit var web: WebView
    private lateinit var bridge: SersBridge

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        SersRuntime.init(this, simulate = simulatePref())

        val assets = WebViewAssetLoader.AssetsPathHandler(this)
        val loader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", assets)
            // The page references /static/... as on the PC: serve those from assets/web/.
            .addPathHandler("/static/") { path -> assets.handle("web/$path") }
            .build()
        web = WebView(this)
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true // the page keeps small UI choices in localStorage
        web.webChromeClient = WebChromeClient() // confirm() / alert()
        web.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(
                view: WebView, request: WebResourceRequest,
            ): WebResourceResponse? = loader.shouldInterceptRequest(request.url)
        }
        bridge = SersBridge(web)
        web.addJavascriptInterface(bridge, "SersBridge")

        val root = FrameLayout(this)
        // Android 15+ draws edge-to-edge: keep the page clear of the status and navigation bars.
        root.setOnApplyWindowInsetsListener { v, insets ->
            val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            WindowInsets.CONSUMED
        }
        root.addView(web)
        if (BuildConfig.DEBUG) root.addView(debugButton(), FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT,
            Gravity.BOTTOM or Gravity.START,
        ))
        setContentView(root)
        web.loadUrl(PAGE_URL)
    }

    override fun onDestroy() {
        bridge.close()
        web.destroy()
        super.onDestroy()
    }

    private fun simulatePref(): Boolean =
        BuildConfig.DEBUG && getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean(KEY_SIMULATE, true)

    // ------------------------------------------------------------------ debug menu

    private fun debugButton() = Button(this).apply {
        text = "⚙"
        alpha = 0.6f
        setBackgroundColor(Color.TRANSPARENT)
        setOnClickListener { showDebugMenu() }
    }

    private fun showDebugMenu() {
        val on = SersRuntime.simulate
        AlertDialog.Builder(this)
            .setTitle("Debug")
            .setMessage(
                "Simulate mode is ${if (on) "ON (SimBackend)" else "OFF (Bluetooth)"}.\n\n" +
                    "Switching cancels any running set and restarts the app."
            )
            .setPositiveButton(if (on) "Use Bluetooth" else "Use simulator") { _, _ -> switchMode(!on) }
            .setNegativeButton("Close", null)
            .show()
    }

    private fun switchMode(simulate: Boolean) {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean(KEY_SIMULATE, simulate).commit()
        SersRuntime.pool.execute {
            SersRuntime.shutdown(10.0)
            runOnUiThread {
                // Python's worker is per process: restart the process to apply the mode.
                startActivity(Intent.makeRestartActivityTask(componentName))
                exitProcess(0)
            }
        }
    }

    private companion object {
        const val PAGE_URL = "https://appassets.androidplatform.net/assets/web/index.html"
        const val PREFS = "sers"
        const val KEY_SIMULATE = "simulate"
    }
}
