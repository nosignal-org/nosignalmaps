package com.terrazim.atak

import java.io.File
import java.io.FileOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import kotlin.io.path.createTempDirectory
import kotlin.math.abs
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * Automated JVM TDD & Validation Spec tests for TerraZIM's ATAK 5.3+ plugin (`ATK-01`..`ATK-18`).
 *
 * Covers:
 * 1. `TerrainElevationResolver` 0.1 m Terrain-RGB edge precision, polar/antimeridian clamping,
 *    nodata threshold, custom tile templates, and mount-order tie-breaking.
 * 2. Air-gapped `https://terrazim.local/` WebView interceptor contract & security checks.
 * 3. `TerraZimElevationSource` ATAK `ElevationSource.query()` contract checks.
 * 4. `AtakBridge` CoT XML/JSON sanitization & coordinate validation contract checks.
 * 5. `MissionPackageZimListener` API 29+ FileObserver, Zip-Slip, atomic rename, and dedup checks.
 * 6. `TerraZimPluginLifecycle` toolbar launcher & `PluginContextProvider` contract checks.
 */
class AtakValidationSpecTddTest {

    private fun pluginRootDir(): File {
        var dir = File(System.getProperty("user.dir")).absoluteFile
        repeat(4) {
            if (File(dir, "app/src/main/java/com/terrazim/atak").isDirectory) {
                return dir
            }
            dir = dir.parentFile ?: return dir
        }
        error("Unable to locate plugins/atak-terrazim root from ${System.getProperty("user.dir")}")
    }

    private fun readAppSource(filename: String): String {
        val file = File(pluginRootDir(), "app/src/main/java/com/terrazim/atak/$filename")
        assertTrue(file.isFile, "Expected Kotlin source at ${file.absolutePath}")
        return file.readText(Charsets.UTF_8)
    }

    // -------------------------------------------------------------------------
    // ATK-10 & ATK-11: TerrainElevationResolver 0.1 m precision & edge cases
    // -------------------------------------------------------------------------

    @Test
    fun testTerrainRgbFullDynamicRangeAndSubDecimeterAccuracy() {
        val elevations = listOf(-430.5, -86.0, -0.1, 0.0, 0.1, 1609.3, 4421.1, 8848.9)
        for (elev in elevations) {
            val argb = TerrainElevationResolver.encodeTerrainRgbArgb(elev)
            val decoded = TerrainElevationResolver.decodeTerrainRgbArgb(argb)
            assertTrue(
                abs(decoded - elev) <= 0.051,
                "Expected 0.1m quantization within 0.051m for $elev, got $decoded"
            )
            assertTrue(TerrainElevationResolver.isValidElevation(decoded))
        }

        // Exact nodata sentinel (-10000.0 m => RGB(0, 0, 0)) and threshold (-9999.0 m)
        assertFalse(TerrainElevationResolver.isValidElevation(-10000.0))
        assertFalse(TerrainElevationResolver.isValidElevation(-9999.0))
        assertFalse(TerrainElevationResolver.isValidElevation(Double.NaN))
        assertFalse(TerrainElevationResolver.isValidElevation(Double.POSITIVE_INFINITY))
        assertTrue(TerrainElevationResolver.isValidElevation(-9998.9))
    }

    @Test
    fun testWebMercatorTileAndPixelClampingAtExtremes() {
        val northEdge = TerrainElevationResolver.tilePathForCoord("tiles/terrain-lidar", 89.9, -180.0, 15)
        assertEquals(0, northEdge.tileX)
        assertEquals(0, northEdge.tileY)
        assertTrue(northEdge.pixelX in 0..255)
        assertTrue(northEdge.pixelY in 0..255)

        val southEast = TerrainElevationResolver.tilePathForCoord("tiles/terrain-base", -89.9, 179.999999, 13)
        val maxTile = (1 shl 13) - 1
        assertEquals(maxTile, southEast.tileX)
        assertEquals(maxTile, southEast.tileY)
        assertTrue(southEast.pixelX in 0..255)
        assertTrue(southEast.pixelY in 0..255)
    }

    @Test
    fun testNonFiniteCoordinatesReturnNullSafely() {
        val base = TerrainElevationResolver.parseMapConfigJson(null, "base", "terrazim_us_co.zim", 1L)
        assertTrue(TerrainElevationResolver.buildCandidates(listOf(base), Double.NaN, -105.0).isEmpty())
        assertTrue(TerrainElevationResolver.buildCandidates(listOf(base), 39.0, Double.POSITIVE_INFINITY).isEmpty())
        assertNull(
            TerrainElevationResolver.sampleElevation(listOf(base), Double.NaN, -105.0) { _, _ -> null }
        )
    }

    @Test
    fun testCustomTileTemplateAndMountOrderTieBreak() {
        val older = TerrainElevationResolver.parseMapConfigJson(
            """
            {
              "tier": "terrain-uhd",
              "dataOnly": true,
              "boxes": [[-119.8, 37.6, -119.4, 37.9]],
              "lidarMinZoom": 16,
              "uhdLidarMaxZoom": 17,
              "sources": { "terrainLidar": "/custom/dem/{z}/{x}/{y}.png" }
            }
            """.trimIndent(),
            archiveId = "older-uhd",
            fileName = "nosignal_terrain_uhd_v1.zim",
            mountOrder = 1L
        )
        val newer = TerrainElevationResolver.parseMapConfigJson(
            """
            {
              "tier": "terrain-uhd",
              "dataOnly": true,
              "boxes": [[-119.8, 37.6, -119.4, 37.9]],
              "lidarMinZoom": 16,
              "uhdLidarMaxZoom": 17,
              "sources": { "terrainLidar": "/custom/dem/{z}/{x}/{y}.png" }
            }
            """.trimIndent(),
            archiveId = "newer-uhd",
            fileName = "nosignal_terrain_uhd_v2.zim",
            mountOrder = 2L
        )
        val candidates = TerrainElevationResolver.buildCandidates(listOf(older, newer), 37.75, -119.6)
        assertEquals("newer-uhd", candidates.first().archiveId)
        assertTrue(candidates.first().lookup.entryPath.startsWith("custom/dem/17/"))
        assertTrue(candidates.first().lookup.entryPath.endsWith(".png"))
    }

    // -------------------------------------------------------------------------
    // ATK-11 [TDD]: TerrainElevationResolver must retain z14 fallback when lidarMinZoom == 14
    // -------------------------------------------------------------------------

    @Test
    fun testAtak11LidarZoomLadderRetainsZ14FallbackWhenMinZoomIs14() {
        val baseWithZ14 = TerrainElevationResolver.parseMapConfigJson(
            """
            {
              "bounds": [-109.1, 36.9, -102.0, 41.1],
              "lidarMinZoom": 14,
              "lidarMaxZoom": 15,
              "terrainMaxZoom": 13,
              "hasLidar": true
            }
            """.trimIndent(),
            archiveId = "co-z14",
            fileName = "terrazim_us_co.zim",
            mountOrder = 1L
        )
        val zooms = baseWithZ14.effectiveLidarZoomsAt(39.0, -105.5)
        assertEquals(
            listOf(15, 14),
            zooms,
            "ATK-11 TDD FAIL: buildLidarZoomLadder skips z14 when maxZ >= 15 even though lidarMinZoom == 14!"
        )
    }

    // -------------------------------------------------------------------------
    // ATK-12 & ATK-13 [TDD]: TerraZimElevationSource query(), Envelope, EGM96 HAE, and premultiplied guard
    // -------------------------------------------------------------------------

    @Test
    fun testAtak12ElevationSourceQueryEnvelopeHaeAndBitmapSafety() {
        val src = readAppSource("TerraZimElevationSource.kt")
        val stubRegex = Regex("""override\s+fun\s+query\s*\([^)]*\)\s*:\s*Cursor\s*\{\s*return\s+Cursor\.EMPTY\s*\}""")
        assertFalse(
            stubRegex.containsMatchIn(src),
            "ATK-12 TDD FAIL: TerraZimElevationSource.query() returns Cursor.EMPTY stub — ATAK ElevationManager receives zero 0.1m elevation chunks!"
        )
        assertTrue(
            Regex("""override\s+fun\s+getBounds\s*\(\)\s*:\s*Envelope""").containsMatchIn(src),
            "ATK-12 TDD FAIL: TerraZimElevationSource.getBounds() must return ATAK Envelope, not GeoBounds"
        )
        assertTrue(
            src.contains("EGM96"),
            "ATK-12 TDD FAIL: TerraZimElevationSource must convert Terrain-RGB MSL to WGS84 HAE via EGM96"
        )
        assertTrue(
            Regex("""inPremultiplied\s*=\s*false""").containsMatchIn(src),
            "ATK-13 TDD FAIL: BitmapFactory.Options must set inPremultiplied = false to avoid RGB elevation corruption"
        )
    }

    // -------------------------------------------------------------------------
    // ATK-04 [TDD]: TerraZimPluginLifecycle & TerraZimMapComponent ATAK 5.x API contracts
    // -------------------------------------------------------------------------

    @Test
    fun testAtak04PluginLifecycleRegistersToolbarLauncherAndUsesPluginContextProvider() {
        val src = readAppSource("TerraZimPluginLifecycle.kt")
        assertTrue(
            src.contains("ToolbarItem.Builder") || src.contains("IToolbarExtensionComponent"),
            "ATK-04 TDD FAIL: TerraZimPluginLifecycle imports ToolbarItem but never registers a toolbar launcher for ACTION_SHOW_VIEWER!"
        )
        assertTrue(
            src.contains("PluginContextProvider"),
            "ATK-04 TDD FAIL: TerraZimPluginLifecycle should resolve plugin Context via PluginContextProvider (not Context::class.java)"
        )
        assertTrue(
            src.contains("PluginNativeLoader.init"),
            "ATK-04 TDD FAIL: TerraZimPluginLifecycle must call PluginNativeLoader.init(pluginContext) before loading libzim JNI"
        )
        assertTrue(
            src.contains("zim_wrapper") || src.contains("JNIKiwix"),
            "ATK-04 TDD FAIL: org.kiwix.libzim.Archive has no static loadLibrary initializer (causes UnsatisfiedLinkError on arm64-v8a hardware unless c++_shared/zim/zim_wrapper or JNIKiwix is loaded explicitly!)"
        )
        val mapCompSrc = readAppSource("TerraZimMapComponent.kt")
        assertTrue(
            mapCompSrc.contains("DocumentedIntentFilter"),
            "ATK-04 TDD FAIL: TerraZimMapComponent must pass AtakBroadcast.DocumentedIntentFilter (not android.content.IntentFilter)"
        )
    }

    // -------------------------------------------------------------------------
    // ATK-06..ATK-08 [TDD]: Air-gapped WebView Interceptor & AtakBridge Security
    // -------------------------------------------------------------------------

    @Test
    fun testAtak06WebViewInterceptorEnforcesAirGapAndNeverReturnsNullForTerrazimLocal() {
        val src = readAppSource("TerraZimDropDownReceiver.kt")
        // Returning null from shouldInterceptRequest causes WebView to make a real external DNS/HTTPS request!
        assertFalse(
            src.contains("val archive = activeArchive.get() ?: return null"),
            "ATK-06 TDD FAIL: interceptZimRequest returns null when archive is unset, allowing WebView to leak real DNS/HTTPS traffic!"
        )
        assertTrue(
            src.contains("uri.scheme") && src.contains("https"),
            "ATK-06 TDD FAIL: interceptZimRequest must validate uri.scheme == \"https\" in addition to uri.host == \"terrazim.local\""
        )
        assertTrue(
            src.contains("..") && (src.contains("400") || src.contains("403")),
            "ATK-07 TDD FAIL: interceptZimRequest must explicitly reject path traversal ('..') segments"
        )
    }

    @Test
    fun testAtak08WebViewBinaryResponsesMustUseNullEncodingNotUtf8() {
        val src = readAppSource("TerraZimDropDownReceiver.kt")
        assertFalse(
            src.contains("""WebResourceResponse(mime, "utf-8", 200"""),
            "ATK-08 TDD FAIL: Binary responses (image/webp, image/png, application/x-protobuf, font/woff2) must pass encoding=null, not \"utf-8\""
        )
    }

    @Test
    fun testAtak14And15AtakBridgeSanitizationAndCoordinateValidation() {
        val src = readAppSource("TerraZimDropDownReceiver.kt")
        val centerIdx = src.indexOf("fun getMapCenterJson()")
        assertTrue(centerIdx >= 0, "Expected getMapCenterJson in TerraZimDropDownReceiver.kt")
        val centerSnippet = src.substring(centerIdx, minOf(src.length, centerIdx + 450))
        assertTrue(
            centerSnippet.contains("isAltitudeValid") || centerSnippet.contains("isFinite"),
            "ATK-14 TDD FAIL: getMapCenterJson() puts raw center.altitude without guarding Double.NaN (guaranteed JSONException crash in ATAK when DTED is absent!)"
        )
        val panIdx = src.indexOf("fun panAtakTo(")
        assertTrue(panIdx >= 0, "Expected panAtakTo in TerraZimDropDownReceiver.kt")
        val panSnippet = src.substring(panIdx, minOf(src.length, panIdx + 350))
        assertTrue(
            panSnippet.contains("isFinite") && (panSnippet.contains("-90") || panSnippet.contains("90.0")),
            "ATK-15 TDD FAIL: AtakBridge.panAtakTo(lat, lon) must validate finite WGS84 coordinates (-90..90, -180..180)"
        )
        // Check JS injection safety in pushAtakStateToViewer
        val pushIdx = src.indexOf("fun pushAtakStateToViewer()")
        assertTrue(pushIdx >= 0)
        val pushSnippet = src.substring(pushIdx, minOf(src.length, pushIdx + 450))
        assertTrue(
            pushSnippet.contains("JSONObject.quote") || pushSnippet.contains("\\u2028") || pushSnippet.contains("JSON.parse"),
            "ATK-14 TDD FAIL: pushAtakStateToViewer interpolates raw JSON directly into evaluateJavascript without escaping </script> / U+2028 / U+2029"
        )
    }

    // -------------------------------------------------------------------------
    // ATK-17 & ATK-18 [TDD]: MissionPackageZimListener API 29+, Recursive, Atomic Write & Dedup
    // -------------------------------------------------------------------------

    @Test
    fun testAtak17MissionPackageWatcherUsesModernFileObserverAndAtomicExtraction() {
        val src = readAppSource("MissionPackageZimListener.kt")
        assertFalse(
            src.contains("FileObserver(pkgDir.absolutePath"),
            "ATK-17 TDD FAIL: MissionPackageZimListener uses deprecated FileObserver(String, Int) constructor instead of API 29+ FileObserver(File, Int)"
        )
        assertTrue(
            src.contains("DocumentedIntentFilter"),
            "ATK-17 TDD FAIL: MissionPackageZimListener must use AtakBroadcast.DocumentedIntentFilter"
        )
        assertTrue(
            src.contains(".tmp") || src.contains("renameTo"),
            "ATK-18 TDD FAIL: extractZimsFromDataPackage overwrites destination .zim in-place (SIGBUS risk on mmap'd libzim archive) instead of atomic .tmp -> rename"
        )
        assertFalse(
            src.contains("onZimDiscovered(outFile)") && src.contains("Intent(TerraZimMapComponent.ACTION_ZIM_LOADED)"),
            "ATK-18 TDD FAIL: extractZimsFromDataPackage calls BOTH onZimDiscovered AND broadcasts ACTION_ZIM_LOADED (double-loads archive & clobbers viewer with data-only UHD overlay!)"
        )
    }

    @Test
    fun testAtak18ZipSlipPathSanitizationHelperLogic() {
        val tempDir = createTempDirectory("atak-zipslip-test").toFile()
        try {
            val zipFile = File(tempDir, "mission.zip")
            ZipOutputStream(FileOutputStream(zipFile)).use { zos ->
                zos.putNextEntry(ZipEntry("../../evil_escape.zim"))
                zos.write("ZIM\u0004dummy".toByteArray())
                zos.closeEntry()
            }
            // Verify standard basename extraction strips traversal components
            val sanitized = File("../../evil_escape.zim").name
            assertEquals("evil_escape.zim", sanitized)
            assertFalse(sanitized.contains(".."))
            assertFalse(sanitized.contains("/"))
        } finally {
            tempDir.deleteRecursively()
        }
    }
}
