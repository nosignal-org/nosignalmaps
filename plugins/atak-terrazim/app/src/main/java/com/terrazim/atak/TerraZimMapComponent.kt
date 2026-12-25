package com.terrazim.atak

import android.content.Context
import android.content.Intent
import com.atakmap.android.dropdown.DropDownMapComponent
import com.atakmap.android.ipc.AtakBroadcast
import com.atakmap.android.maps.MapView
import com.atakmap.coremap.log.Log
import com.atakmap.map.elevation.ElevationSourceManager
import java.io.File

/**
 * Core ATAK MapComponent managing:
 * 1. TerraZimDropDownReceiver (offline WebView 3D LiDAR + LOS viewer backed by libzim)
 * 2. TerraZimElevationSource (registers 1m Terrain-RGB elevation queries into ATAK ElevationManager)
 * 3. MissionPackageZimListener (watches /atak/tools/datapackage/ & Import Manager for .zim mission packs)
 */
class TerraZimMapComponent(
    private val pluginContext: Context
) : DropDownMapComponent() {

    companion object {
        private const val TAG = "TerraZimMapComponent"
        const val ACTION_SHOW_VIEWER = "com.terrazim.atak.SHOW_VIEWER"
        const val ACTION_ZIM_LOADED = "com.terrazim.atak.ZIM_LOADED"
        const val EXTRA_ZIM_PATH = "zim_path"
    }

    private var dropDownReceiver: TerraZimDropDownReceiver? = null
    private var elevationSource: TerraZimElevationSource? = null
    private var missionPackageListener: MissionPackageZimListener? = null

    override fun onCreate(context: Context, intent: Intent?, view: MapView) {
        super.onCreate(context, intent, view)
        Log.i(TAG, "Initializing TerraZIM ATAK 5.x MapComponent")

        val receiver = TerraZimDropDownReceiver(view, pluginContext)
        dropDownReceiver = receiver
        val showFilter = AtakBroadcast.DocumentedIntentFilter().apply {
            addAction(ACTION_SHOW_VIEWER, "Show TerraZIM offline 3D LiDAR and LOS viewer")
            addAction(ACTION_ZIM_LOADED, "Load newly discovered TerraZIM .zim archive")
        }
        registerDropDownReceiver(receiver, showFilter)

        val elevSource = TerraZimElevationSource()
        elevationSource = elevSource
        ElevationSourceManager.attach(elevSource)

        val pkgListener = MissionPackageZimListener(pluginContext) { zimFile ->
            onMissionZimActivated(zimFile)
        }
        missionPackageListener = pkgListener
        pkgListener.register(view.context)

        // Auto-load all .zim archives already present in TerraZIM and ATAK datapackage directories
        // so sibling nosignal_terrain_uhd_*.zim overlays mount alongside base state archives.
        val existingZims = pkgListener.scanExistingMissionZims()
        if (existingZims.isNotEmpty()) {
            elevSource.mountArchives(existingZims)
            receiver.mountArchives(existingZims)
            val viewerPrimary = existingZims.firstOrNull { !MissionPackageZimListener.isUhdOverlayFile(it) }
                ?: existingZims.first()
            receiver.loadArchive(viewerPrimary)
        }
    }

    override fun onDestroyImpl(context: Context, view: MapView) {
        missionPackageListener?.unregister(view.context)
        missionPackageListener = null

        elevationSource?.let {
            ElevationSourceManager.detach(it)
            it.close()
        }
        elevationSource = null

        dropDownReceiver?.let {
            AtakBroadcast.getInstance().unregisterReceiver(it)
            it.dispose()
        }
        dropDownReceiver = null
        super.onDestroyImpl(context, view)
    }

    private fun onMissionZimActivated(zimFile: File) {
        Log.i(TAG, "Activating TerraZIM archive: ${zimFile.absolutePath}")
        val siblings = missionPackageListener?.findSiblingUhdArchives(zimFile).orEmpty()
        val allArchives = listOf(zimFile) + siblings
        elevationSource?.mountArchives(allArchives)
        dropDownReceiver?.mountArchives(allArchives)
        val isDataOnlyUhd = MissionPackageZimListener.isUhdOverlayFile(zimFile)
        if (!isDataOnlyUhd || dropDownReceiver?.hasActiveArchive() != true) {
            dropDownReceiver?.loadArchive(zimFile)
        }
    }
}
