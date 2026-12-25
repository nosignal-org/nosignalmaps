package com.terrazim.atak

import android.content.Context
import android.content.Intent
import com.atak.plugins.impl.PluginContextProvider
import com.atakmap.android.ipc.AtakBroadcast
import com.atakmap.android.maps.MapView
import com.atakmap.coremap.log.Log
import gov.tak.api.commons.graphics.Bitmap
import gov.tak.api.plugin.IPlugin
import gov.tak.api.plugin.IServiceController
import gov.tak.api.ui.IHostUIService
import gov.tak.api.ui.ToolbarItem
import gov.tak.api.ui.ToolbarItemAdapter
import gov.tak.platform.marshal.MarshalManager
import org.kiwix.libkiwix.JNIKiwix

/**
 * ATAK 5.x SPI entrypoint declared in assets/plugin.xml.
 *
 * Resolves the plugin context via [PluginContextProvider], initializes [PluginNativeLoader]
 * and explicitly loads `c++_shared`, `zim`, and `zim_wrapper` (required because
 * `org.kiwix.libzim.Archive` has no static `loadLibrary` block), mounts [TerraZimMapComponent],
 * and registers a toolbar launcher button via [IHostUIService] that opens the offline 3D terrain
 * viewer.
 */
class TerraZimPluginLifecycle(
    private val serviceController: IServiceController
) : IPlugin {

    companion object {
        private const val TAG = "TerraZimPlugin"
        private const val TOOLBAR_ITEM_ID = "com.terrazim.atak.toolbar.launcher"
        private val REQUIRED_NATIVE_LIBS = listOf("c++_shared", "zim", "zim_wrapper")
    }

    private var mapComponent: TerraZimMapComponent? = null
    private var pluginContext: Context? = null
    private var uiService: IHostUIService? = null
    private var toolbarItem: ToolbarItem? = null

    override fun onStart() {
        val ctxProvider = serviceController.getService(PluginContextProvider::class.java)
        val ctx = ctxProvider?.pluginContext ?: return
        pluginContext = ctx
        uiService = serviceController.getService(IHostUIService::class.java)

        loadNativeZimLibraries(ctx)

        val mapView = MapView.getMapView() ?: return
        val component = TerraZimMapComponent(ctx)
        component.onCreate(ctx, Intent(), mapView)
        mapComponent = component

        registerToolbarLauncher(ctx)
    }

    override fun onStop() {
        unregisterToolbarLauncher()

        val ctx = pluginContext
        val mapView = MapView.getMapView()
        if (ctx != null && mapView != null) {
            mapComponent?.onDestroy(ctx, mapView)
        }
        mapComponent = null
        uiService = null
        pluginContext = null
    }

    /**
     * Loads the 16 KB-aligned native libraries required by `org.kiwix.libzim.Archive`.
     * `Archive` does not contain a static `System.loadLibrary` initializer, so calling
     * `Archive(path)` without loading `c++_shared`, `zim`, and `zim_wrapper` throws
     * `UnsatisfiedLinkError` on Android devices.
     */
    private fun loadNativeZimLibraries(ctx: Context) {
        PluginNativeLoader.init(ctx)
        var loadedViaPluginLoader = true
        for (lib in REQUIRED_NATIVE_LIBS) {
            try {
                PluginNativeLoader.loadLibrary(lib)
            } catch (ex: UnsatisfiedLinkError) {
                loadedViaPluginLoader = false
                Log.w(TAG, "PluginNativeLoader failed for lib$lib.so; will fall back to JNIKiwix", ex)
                break
            }
        }
        if (!loadedViaPluginLoader) {
            try {
                JNIKiwix(ctx)
            } catch (ex: Throwable) {
                Log.e(TAG, "Failed to initialize native libzim via JNIKiwix fallback", ex)
            }
        }
    }

    private fun registerToolbarLauncher(ctx: Context) {
        val hostUi = uiService
        if (hostUi == null) {
            Log.w(TAG, "IHostUIService unavailable; skipping toolbar launcher registration")
            return
        }

        val drawable = ctx.getDrawable(R.drawable.ic_terrazim_plugin)
        val iconBitmap: Bitmap? = if (drawable != null) {
            MarshalManager.marshal(
                drawable,
                android.graphics.drawable.Drawable::class.java,
                Bitmap::class.java
            )
        } else {
            null
        }

        val item = ToolbarItem.Builder(
            ctx.getString(R.string.app_name),
            iconBitmap
        )
            .setIdentifier(TOOLBAR_ITEM_ID)
            .setFullButtonIcon(true)
            .setListener(object : ToolbarItemAdapter() {
                override fun onClick(item: ToolbarItem) {
                    AtakBroadcast.getInstance().sendBroadcast(
                        Intent(TerraZimMapComponent.ACTION_SHOW_VIEWER)
                    )
                }
            })
            .build()

        hostUi.addToolbarItem(item)
        toolbarItem = item
    }

    private fun unregisterToolbarLauncher() {
        val item = toolbarItem ?: return
        uiService?.removeToolbarItem(item)
        toolbarItem = null
    }
}
