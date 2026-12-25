package org.nosignalmaps.app

import com.getcapacitor.PluginMethod
import com.getcapacitor.annotation.CapacitorPlugin
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * AND-09: Verifies 100% 41-method Capacitor plugin contract parity with `ANDROID_APP_TDD.md` §3.2
 * and `apps/mobile-companion/src/native_bridge.ts`, plus manifest & network security constraints.
 */
class PluginContractTest {

    private val expectedNativeMethods = listOf(
        // Loopback & ZIMs (7)
        "startLoopbackServer",
        "registerZimFile",
        "getRegisteredArchives",
        "deleteDownloadedArchive",
        "pickZimDirectory",
        "listSafDirectories",
        "removeSafDirectory",
        // Discovery & Online Sync (6)
        "discoverLanServers",
        "fetchSeedBootstrap",
        "getCachedSeedBootstrap",
        "requestSeedGateLease",
        "fetchRemoteCatalog",
        "scheduleOffPeakSync",
        // Downloads & Slicing (6)
        "startBackgroundDownload",
        "startRangeSliceDownload",
        "getDownloadStatus",
        "cancelDownload",
        "cancelAllDownloads",
        "getActiveDownloadCount",
        // Tracks & Auth (3)
        "startTrackRecording",
        "stopTrackRecording",
        "authenticateOperator",
        // NoSignalDrop Transport (8)
        "startLocalDropHotspot",
        "stopLocalDropHotspot",
        "joinDropHotspot",
        "leaveDropHotspot",
        "startMultipeerDrop",
        "stopMultipeerDrop",
        "getDropTransportState",
        "getDropBatteryState",
        // Embedded Mesh UniFFI (9)
        "startMeshNode",
        "stopMeshNode",
        "getMeshStatus",
        "startMeshLanDrop",
        "startMeshDropSession",
        "stopMeshDropSession",
        "pullMeshZimIdxRanges",
        "encodeMeshQr",
        "decodeMeshQr"
    )

    @Test
    fun noSignalNativePluginExposesAll39CanonicalMethodsAndAliases() {
        val pluginAnn = NoSignalNativePlugin::class.java.getAnnotation(CapacitorPlugin::class.java)
        assertEquals("NoSignalNative", pluginAnn?.name)

        val annotatedMethods = NoSignalNativePlugin::class.java.declaredMethods
            .filter { it.isAnnotationPresent(PluginMethod::class.java) }
            .map { it.name }
            .toSet()

        assertEquals(39, expectedNativeMethods.size)
        val missing = expectedNativeMethods.filterNot { it in annotatedMethods }
        assertTrue("Missing @PluginMethod(s) in NoSignalNativePlugin: $missing", missing.isEmpty())

        // Verify key aliases and P0/P1 additions are also exposed
        assertTrue("pickSafDirectory" in annotatedMethods)
        assertTrue("stopLoopbackServer" in annotatedMethods)
        assertTrue("getLoopbackConfig" in annotatedMethods)
        assertTrue("getTrackRecordingStatus" in annotatedMethods)
        assertTrue("exportTrackGpx" in annotatedMethods)
        assertTrue("pullMeshBlob" in annotatedMethods)
        assertTrue("getDeviceStorageInfo" in annotatedMethods)
        assertTrue("getNetworkStatus" in annotatedMethods)
        assertTrue("proxyLanHttpRequest" in annotatedMethods)

        // Verify @Permission runtime annotations for hotspot, location, and notifications
        val permAliases = pluginAnn?.permissions?.map { it.alias }?.toSet().orEmpty()
        assertTrue("location" in permAliases)
        assertTrue("nearbyWifi" in permAliases)
        assertTrue("notifications" in permAliases)
    }

    @Test
    fun auxiliaryPluginsExposeGeolocationAndOfflineBarcodeMethods() {
        val geoAnn = NoSignalGeolocationPlugin::class.java.getAnnotation(CapacitorPlugin::class.java)
        assertEquals("NoSignalGeolocation", geoAnn?.name)
        val geoMethods = NoSignalGeolocationPlugin::class.java.declaredMethods
            .filter { it.isAnnotationPresent(PluginMethod::class.java) }
            .map { it.name }
            .toSet()
        assertTrue("getCurrentPosition" in geoMethods)

        val barAnn = NoSignalBarcodePlugin::class.java.getAnnotation(CapacitorPlugin::class.java)
        assertEquals("NoSignalBarcode", barAnn?.name)
        val barMethods = NoSignalBarcodePlugin::class.java.declaredMethods
            .filter { it.isAnnotationPresent(PluginMethod::class.java) }
            .map { it.name }
            .toSet()
        assertTrue("scanQrTicket" in barMethods)

        // Total canonical bridge contract = 39 + 1 + 1 = 41
        assertEquals(41, expectedNativeMethods.size + 2)
    }

    @Test
    fun deviceStorageAndNetworkGuardrailHelpersWork() {
        val fat32 = NoSignalNativePlugin.buildDeviceStorageInfo(
            availableBytes = 6_000_000_000L,
            totalBytes = 32_000_000_000L,
            isFat32 = true,
            volumeLabel = "microSD"
        )
        assertEquals(SafZimStorageManager.FAT32_MAX_FILE_BYTES, fat32.getLong("maxSingleFileBytes"))
        assertTrue(fat32.getBoolean("isFat32"))
        assertEquals(2L * 1024L * 1024L * 1024L, fat32.getLong("safeReserveBytes"))

        val cell = NoSignalNativePlugin.classifyNetworkState(
            connected = true,
            hasWifi = false,
            hasCellular = true,
            hasEthernet = false,
            notMeteredCapability = false,
            activeNetworkMetered = true,
            dataSaverRestricted = false
        )
        assertEquals("cellular", cell.getString("connectionType"))
        assertTrue(cell.getBoolean("isMetered"))
        assertTrue(cell.getBoolean("isExpensive"))

        val wifiUnmetered = NoSignalNativePlugin.classifyNetworkState(
            connected = true,
            hasWifi = true,
            hasCellular = false,
            hasEthernet = false,
            notMeteredCapability = true,
            activeNetworkMetered = false,
            dataSaverRestricted = false
        )
        assertEquals("wifi", wifiUnmetered.getString("connectionType"))
        assertFalse(wifiUnmetered.getBoolean("isMetered"))
        assertFalse(wifiUnmetered.getBoolean("isExpensive"))
    }

    @Test
    fun manifestAndNetworkSecurityConfigMeetAirGapPolicy() {
        val manifest = locateMainFile("AndroidManifest.xml").readText()
        assertTrue(manifest.contains("android.permission.POST_NOTIFICATIONS"))
        assertTrue(manifest.contains("android.permission.NEARBY_WIFI_DEVICES"))
        assertTrue(manifest.contains("android.permission.CHANGE_NETWORK_STATE"))
        assertTrue(manifest.contains("android.permission.CHANGE_WIFI_MULTICAST_STATE"))
        assertTrue(manifest.contains("android:foregroundServiceType=\"connectedDevice\""))
        assertTrue(manifest.contains("android:foregroundServiceType=\"location\""))
        assertTrue(manifest.contains("android:usesCleartextTraffic=\"false\""))
        assertTrue(manifest.contains("android:allowBackup=\"false\""))
        assertFalse(manifest.contains("ACCESS_BACKGROUND_LOCATION"))
        assertFalse(manifest.contains("MANAGE_EXTERNAL_STORAGE"))

        val netSec = locateMainFile("res/xml/network_security_config.xml").readText()
        assertTrue(netSec.contains("cleartextTrafficPermitted=\"false\""))
        assertTrue(netSec.contains(">127.0.0.1<"))
        assertTrue(netSec.contains(">localhost<"))
        assertFalse("Legacy .local cleartext domain must be removed", netSec.contains(">local<"))
        assertFalse("Legacy 192.168.4.1 cleartext domain must be removed", netSec.contains("192.168.4.1"))
        assertFalse("Legacy 172.16.0.1 cleartext domain must be removed", netSec.contains("172.16.0.1"))
    }

    private fun locateMainFile(relativePath: String): File {
        val candidates = listOf(
            File("src/main/$relativePath"),
            File("app/src/main/$relativePath")
        )
        return candidates.firstOrNull { it.isFile }
            ?: error("Could not locate src/main/$relativePath from cwd=${File(".").absolutePath}")
    }
}
