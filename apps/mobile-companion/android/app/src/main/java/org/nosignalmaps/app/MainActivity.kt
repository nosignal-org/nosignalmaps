package org.nosignalmaps.app

import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import com.getcapacitor.BridgeActivity
import org.json.JSONObject

/**
 * Main Capacitor host activity for NoSignalMaps & NoSignalMesh Android.
 *
 * - Registers all 3 custom plugins (`NoSignalNative`, `NoSignalGeolocation`, `NoSignalBarcode`).
 * - Handles canonical `nosignalmaps://`, `nosignalmesh://`, and legacy `terrazim://` deep links.
 * - Supports Sonim XP10 rugged hardware enhancements: hardware-accelerated WebView, dark
 *   splash surface (`#111513`), programmable side-key forwarding, and optional keep-screen-on.
 */
class MainActivity : BridgeActivity() {

    private var pendingDeepLinkUri: String? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        registerPlugin(NoSignalNativePlugin::class.java)
        registerPlugin(NoSignalGeolocationPlugin::class.java)
        registerPlugin(NoSignalBarcodePlugin::class.java)
        super.onCreate(savedInstanceState)

        window.decorView.setBackgroundColor(Color.parseColor("#111513"))
        bridge?.webView?.apply {
            setBackgroundColor(Color.parseColor("#111513"))
            setLayerType(View.LAYER_TYPE_HARDWARE, null)
            settings.mediaPlaybackRequiresUserGesture = false
        }

        captureDeepLink(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        captureDeepLink(intent)
    }

    override fun onResume() {
        super.onResume()
        pendingDeepLinkUri?.let { uri ->
            pendingDeepLinkUri = null
            forwardDeepLinkToWebView(uri)
        }
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (event.action == KeyEvent.ACTION_DOWN) {
            when (event.keyCode) {
                // Sonim XP10 programmable yellow/PTT side keys (F1–F4 / HEADSETHOOK)
                KeyEvent.KEYCODE_F1,
                KeyEvent.KEYCODE_F2,
                KeyEvent.KEYCODE_F3,
                KeyEvent.KEYCODE_F4 -> {
                    emitHardwareKeyEvent("side_key_${event.keyCode}")
                    return true
                }
            }
        }
        return super.dispatchKeyEvent(event)
    }

    fun setKeepScreenOn(enabled: Boolean) {
        runOnUiThread {
            if (enabled) {
                window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            } else {
                window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            }
        }
    }

    private fun captureDeepLink(intent: Intent?) {
        val data = intent?.data ?: return
        val scheme = data.scheme?.lowercase() ?: return
        if (scheme == "nosignalmaps" || scheme == "nosignalmesh" || scheme == "terrazim") {
            val uriStr = data.toString()
            if (bridge?.webView != null) {
                forwardDeepLinkToWebView(uriStr)
            } else {
                pendingDeepLinkUri = uriStr
            }
        }
    }

    private fun forwardDeepLinkToWebView(uri: String) {
        val payload = JSONObject().put("uri", uri).toString()
        bridge?.triggerWindowJSEvent("nosignalDeepLink", payload)
    }

    private fun emitHardwareKeyEvent(keyName: String) {
        val payload = JSONObject().put("key", keyName).toString()
        bridge?.triggerWindowJSEvent("nosignalHardwareKey", payload)
    }
}
