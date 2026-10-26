package ch.sers.android

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.Intent
import android.content.res.Configuration
import android.os.Build
import android.os.Bundle
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.JsResult
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import android.window.OnBackInvokedDispatcher
import androidx.core.content.FileProvider
import androidx.webkit.WebViewAssetLoader
import java.io.File
import kotlin.system.exitProcess

/**
 * The SERS page (`web/`, packaged as assets) in a WebView, talking to the Python core
 * through [SersBridge]. Debug builds can switch simulate mode (Device tab).
 *
 * Closing the app (back) shuts the core down and closes the Bluetooth link, after asking
 * if a set is running. The screen stays on while the MIRA is connected.
 */
class MainActivity : Activity() {

    private lateinit var web: WebView
    private lateinit var root: FrameLayout
    private lateinit var bridge: SersBridge
    private val stateListener: (String) -> Unit = { state -> runOnUiThread { keepScreenOn(state) } }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val simulate = simulatePref()
        SersRuntime.init(this, simulate)
        if (!simulate && checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) != PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.BLUETOOTH_CONNECT), REQ_BT)
        }

        val assets = WebViewAssetLoader.AssetsPathHandler(this)
        val loader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", assets)
            // The page references /static/... as on the PC: serve those from assets/web/.
            .addPathHandler("/static/") { path -> assets.handle("web/$path") }
            .build()
        web = WebView(this)
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true // the page keeps small UI choices in localStorage
        web.webChromeClient = AppDialogs() // confirm() / alert() as app dialogs (no page URL)
        web.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(
                view: WebView, request: WebResourceRequest,
            ): WebResourceResponse? = loader.shouldInterceptRequest(request.url)
        }
        bridge = SersBridge(web, this)
        web.addJavascriptInterface(bridge, "SersBridge")

        root = FrameLayout(this)
        // Android 15+ draws edge-to-edge: keep the page clear of the status and navigation bars.
        root.setOnApplyWindowInsetsListener { v, insets ->
            val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            WindowInsets.CONSUMED
        }
        root.addView(web)
        setContentView(root)
        paintBars()

        SersRuntime.onDeviceState = stateListener
        keepScreenOn(SersRuntime.deviceState)
        if (Build.VERSION.SDK_INT >= 33) {
            onBackInvokedDispatcher.registerOnBackInvokedCallback(
                OnBackInvokedDispatcher.PRIORITY_DEFAULT
            ) { onBack() }
        }
        web.loadUrl(PAGE_URL)
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        paintBars() // light/dark switched while the app is open (uiMode is in configChanges)
    }

    /** Behind the status / navigation bars: the page's background colour (styles.css --page). */
    private fun paintBars() {
        val night = resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK ==
            Configuration.UI_MODE_NIGHT_YES
        root.setBackgroundColor(if (night) 0xFF0D0D0D.toInt() else 0xFFF9F9F7.toInt())
        // Dark bar icons on the light page, light icons on the dark page.
        val light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
            WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
        if (Build.VERSION.SDK_INT >= 30) {
            window.insetsController?.setSystemBarsAppearance(if (night) 0 else light, light)
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = if (night) 0 else
                View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
        }
    }

    @Deprecated("Android < 13 only; newer versions use the OnBackInvokedCallback")
    @SuppressLint("GestureBackNavigation")
    override fun onBackPressed() = onBack()

    override fun onRequestPermissionsResult(code: Int, permissions: Array<out String>, results: IntArray) {
        if (code == REQ_BT && results.firstOrNull() == PERMISSION_GRANTED) SersRuntime.detectAgain()
    }

    override fun onStop() {
        super.onStop()
        if (!isChangingConfigurations && SersRuntime.deviceState == "measuring") {
            Toast.makeText(
                this, "A set is running - keep the SERS app open until it finishes.", Toast.LENGTH_LONG,
            ).show()
        }
    }

    override fun onDestroy() {
        if (SersRuntime.onDeviceState === stateListener) SersRuntime.onDeviceState = null
        bridge.close()
        web.destroy()
        // Closed by the user (not a configuration change): free the MIRA.
        if (isFinishing) SersRuntime.shutdown(SHUTDOWN_TIMEOUT_S)
        super.onDestroy()
    }

    /**
     * The page's `confirm()` / `alert()` as plain app dialogs. WebView's default shows
     * "The page at https://appassets… says:", which means nothing to the user.
     * A confirm whose text starts with "Delete" gets a "Delete" button instead of "OK".
     */
    private inner class AppDialogs : WebChromeClient() {
        override fun onJsConfirm(view: WebView, url: String, message: String, result: JsResult): Boolean {
            val (title, body) = splitMessage(message)
            AlertDialog.Builder(this@MainActivity)
                .setTitle(title)
                .setMessage(body)
                .setPositiveButton(if (message.startsWith("Delete")) "Delete" else "OK") { _, _ -> result.confirm() }
                .setNegativeButton("Cancel") { _, _ -> result.cancel() }
                .setOnCancelListener { result.cancel() }
                .show()
            return true
        }

        override fun onJsAlert(view: WebView, url: String, message: String, result: JsResult): Boolean {
            AlertDialog.Builder(this@MainActivity)
                .setMessage(message)
                .setPositiveButton("OK") { _, _ -> result.confirm() }
                .setOnCancelListener { result.confirm() }
                .show()
            return true
        }

        /** First paragraph = title, the rest = message. */
        private fun splitMessage(message: String): Pair<String, String?> {
            val parts = message.split("\n\n", limit = 2)
            return parts[0] to parts.getOrNull(1)
        }
    }

    /** Back: the page first (dialog, set screen, other tab → Measure); otherwise close the app. */
    private fun onBack() {
        web.evaluateJavascript("(window.__sersBack ? window.__sersBack() : false)") { handled ->
            if (handled != "true") closeApp()
        }
    }

    /** Close the app; ask first while a set is running. */
    private fun closeApp() {
        if (SersRuntime.deviceState != "measuring") { finish(); return }
        AlertDialog.Builder(this)
            .setTitle("Measurement running")
            .setMessage("Cancel the set and close the app?")
            .setPositiveButton("Cancel set and close") { _, _ -> finish() }
            .setNegativeButton("Keep measuring", null)
            .show()
    }

    /** FLAG_KEEP_SCREEN_ON while connected: Android may drop Bluetooth when the phone sleeps. */
    private fun keepScreenOn(state: String) {
        if (state in CONNECTED_STATES) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    private fun simulatePref(): Boolean =
        BuildConfig.DEBUG && getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean(KEY_SIMULATE, true)

    // ------------------------------------------------------------------ choosing the MIRA

    /** Native list of the bonded MIRAs; the choice is remembered and the worker re-detects. */
    fun chooseMira() {
        val transport = SersRuntime.transport ?: return
        val miras = transport.bondedMiras()
        if (miras.isEmpty()) {
            Toast.makeText(this, "No paired MIRA (or Bluetooth off / permission missing).", Toast.LENGTH_LONG).show()
            return
        }
        val names = miras.map { "${it.name} (${it.address})" }.toTypedArray()
        val checked = miras.indexOfFirst { it.address == transport.chosenAddress() }
        AlertDialog.Builder(this)
            .setTitle("Choose MIRA")
            .setSingleChoiceItems(names, checked) { dialog, which ->
                transport.choose(miras[which].address)
                dialog.dismiss()
                SersRuntime.detectAgain()
            }
            .setNegativeButton("Close", null)
            .show()
    }

    // ------------------------------------------------------------------ share / export

    /**
     * Share a zip made by `/api/sets/{folder}/export` or `/api/export`. Only files in
     * `SERS_App/exports/` are accepted; the receiving app gets temporary read access.
     */
    fun shareZip(path: String) {
        val exports = File(getExternalFilesDir(null), "SERS_App/exports").canonicalFile
        val file = File(path).canonicalFile
        if (file.parentFile != exports || !file.isFile || file.extension != "zip") {
            Toast.makeText(this, "Nothing to share.", Toast.LENGTH_LONG).show()
            return
        }
        val uri = FileProvider.getUriForFile(this, "$packageName.exports", file)
        val send = Intent(Intent.ACTION_SEND).apply {
            type = "application/zip"
            putExtra(Intent.EXTRA_STREAM, uri)
            putExtra(Intent.EXTRA_SUBJECT, "SERS data: ${file.nameWithoutExtension}")
            putExtra(Intent.EXTRA_TEXT, "SERS App (MIRA DS) data: ${file.name}")
            clipData = ClipData.newRawUri(file.name, uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        startActivity(Intent.createChooser(send, "Share ${file.name}"))
    }

    // ------------------------------------------------------------------ debug menu

    /** Debug builds only (button on the Device tab): switch simulate mode. */
    fun showDebugMenu() {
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
        SersRuntime.shutdown(SHUTDOWN_TIMEOUT_S) {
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
        const val REQ_BT = 1
        const val PERMISSION_GRANTED = android.content.pm.PackageManager.PERMISSION_GRANTED
        const val SHUTDOWN_TIMEOUT_S = 10.0
        val CONNECTED_STATES = setOf("idle", "measuring", "initializing")
    }
}
