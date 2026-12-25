package com.terrazim.atak

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class TerrainElevationResolverTest {

    private fun solidTile(elevationMeters: Double): IntArray {
        val argb = TerrainElevationResolver.encodeTerrainRgbArgb(elevationMeters)
        return IntArray(TerrainElevationResolver.TILE_SIZE * TerrainElevationResolver.TILE_SIZE) { argb }
    }

    private fun tileWithPixelAt(
        lookup: TilePixelLookup,
        pixelElevationMeters: Double,
        fillElevationMeters: Double = TerrainElevationResolver.NODATA_ELEVATION_M
    ): IntArray {
        val fillArgb = TerrainElevationResolver.encodeTerrainRgbArgb(fillElevationMeters)
        val tile = IntArray(TerrainElevationResolver.TILE_SIZE * TerrainElevationResolver.TILE_SIZE) { fillArgb }
        tile[lookup.pixelY * TerrainElevationResolver.TILE_SIZE + lookup.pixelX] =
            TerrainElevationResolver.encodeTerrainRgbArgb(pixelElevationMeters)
        return tile
    }

    private val coloradoBaseConfig = """
        {
          "schema": "terrazim.map-config.v1",
          "region": "us-co",
          "bounds": [-109.1, 36.9, -102.0, 41.1],
          "terrainMinZoom": 8,
          "terrainMaxZoom": 13,
          "lidarMinZoom": 14,
          "lidarMaxZoom": 15,
          "hasLidar": true,
          "sources": {
            "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
            "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp"
          }
        }
    """.trimIndent()

    private val sanJuansUhdZ17Config = """
        {
          "schema": "terrazim.map-config.v1",
          "packId": "nosignal_terrain_uhd_co_san_juans",
          "layerType": "terrain-uhd",
          "tier": "terrain-uhd",
          "dataOnly": true,
          "bounds": [-108.3, 37.3, -107.1, 38.2],
          "uhdBounds": [-108.3, 37.3, -107.1, 38.2],
          "boxes": [[-108.3, 37.3, -107.1, 38.2]],
          "minZoom": 16,
          "maxZoom": 17,
          "terrainMinZoom": 16,
          "terrainMaxZoom": 15,
          "lidarMinZoom": 16,
          "lidarMaxZoom": 17,
          "uhdLidarMaxZoom": 17,
          "hasLidar": true,
          "sources": {
            "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp"
          }
        }
    """.trimIndent()

    @Test
    fun testTerrainRgbEncodeDecodeAndNodata() {
        val samples = listOf(-86.0, 0.0, 1234.5, 4302.3)
        for (expected in samples) {
            val encoded = TerrainElevationResolver.encodeTerrainRgbArgb(expected)
            val decoded = TerrainElevationResolver.decodeTerrainRgbArgb(encoded)
            assertEquals(expected, decoded, 0.051)
            assertTrue(TerrainElevationResolver.isValidElevation(decoded))
        }

        val nodata = TerrainElevationResolver.decodeTerrainRgbArgb(0xFF000000.toInt())
        assertEquals(-10000.0, nodata, 1e-6)
        assertFalse(TerrainElevationResolver.isValidElevation(nodata))
    }

    @Test
    fun testDynamicZoomResolutionZ17ThenZ16ThenZ15ThenZ13() {
        val baseMeta = TerrainElevationResolver.parseMapConfigJson(
            jsonText = coloradoBaseConfig,
            archiveId = "co-base",
            fileName = "terrazim_us_co.zim",
            mountOrder = 1L
        )
        val uhdMeta = TerrainElevationResolver.parseMapConfigJson(
            jsonText = sanJuansUhdZ17Config,
            archiveId = "co-san-juans-uhd",
            fileName = "nosignal_terrain_uhd_co_san_juans.zim",
            mountOrder = 2L
        )
        assertTrue(uhdMeta.isUhdOverlay)
        assertFalse(uhdMeta.hasBaseTerrain)
        assertFalse(baseMeta.isUhdOverlay)
        assertTrue(baseMeta.hasBaseTerrain)

        val lat = 37.8123
        val lon = -107.6641
        val archives = listOf(baseMeta, uhdMeta)

        val candidates = TerrainElevationResolver.buildCandidates(archives, lat, lon)
        assertEquals(listOf(17, 16, 15, 14, 13), candidates.map { it.lookup.zoom })
        assertEquals(
            listOf("co-san-juans-uhd", "co-san-juans-uhd", "co-base", "co-base", "co-base"),
            candidates.map { it.archiveId }
        )

        val z17Lookup = TerrainElevationResolver.tilePathForCoord("tiles/terrain-lidar", lat, lon, 17)
        val z16Lookup = TerrainElevationResolver.tilePathForCoord("tiles/terrain-lidar", lat, lon, 16)
        val z15Lookup = TerrainElevationResolver.tilePathForCoord("tiles/terrain-lidar", lat, lon, 15)
        val z13Lookup = TerrainElevationResolver.tilePathForCoord("tiles/terrain-base", lat, lon, 13)

        val tiles = mutableMapOf<Pair<String, String>, IntArray>(
            ("co-san-juans-uhd" to z17Lookup.entryPath) to tileWithPixelAt(z17Lookup, 3912.4),
            ("co-san-juans-uhd" to z16Lookup.entryPath) to tileWithPixelAt(z16Lookup, 3910.2),
            ("co-base" to z15Lookup.entryPath) to tileWithPixelAt(z15Lookup, 3905.8),
            ("co-base" to z13Lookup.entryPath) to tileWithPixelAt(z13Lookup, 3899.1)
        )
        val provider = TilePixelProvider { archiveId, entryPath -> tiles[archiveId to entryPath] }

        // 1. z17 wins inside UHD coverage box
        val s17 = TerrainElevationResolver.sampleElevation(archives, lat, lon, provider)
        assertNotNull(s17)
        assertEquals(17, s17.zoom)
        assertEquals("co-san-juans-uhd", s17.archiveId)
        assertEquals(TerrainTileLayer.LIDAR, s17.layer)
        assertEquals(3912.4, s17.elevationMeters, 0.051)

        // 2. Removing z17 falls back to z16 in UHD overlay
        tiles.remove("co-san-juans-uhd" to z17Lookup.entryPath)
        val s16 = TerrainElevationResolver.sampleElevation(archives, lat, lon, provider)
        assertNotNull(s16)
        assertEquals(16, s16.zoom)
        assertEquals("co-san-juans-uhd", s16.archiveId)
        assertEquals(3910.2, s16.elevationMeters, 0.051)

        // 3. Removing z16 falls back to z15 in base state archive
        tiles.remove("co-san-juans-uhd" to z16Lookup.entryPath)
        val s15 = TerrainElevationResolver.sampleElevation(archives, lat, lon, provider)
        assertNotNull(s15)
        assertEquals(15, s15.zoom)
        assertEquals("co-base", s15.archiveId)
        assertEquals(TerrainTileLayer.LIDAR, s15.layer)
        assertEquals(3905.8, s15.elevationMeters, 0.051)

        // 4. Removing z15 falls back to z13 terrain-base in base state archive
        tiles.remove("co-base" to z15Lookup.entryPath)
        val s13 = TerrainElevationResolver.sampleElevation(archives, lat, lon, provider)
        assertNotNull(s13)
        assertEquals(13, s13.zoom)
        assertEquals("co-base", s13.archiveId)
        assertEquals(TerrainTileLayer.BASE, s13.layer)
        assertEquals(3899.1, s13.elevationMeters, 0.051)
    }

    @Test
    fun testZ16OnlyUhdPackHonorsMaxZoomWithoutProbingZ17() {
        val ozarksUhdZ16Config = """
            {
              "schema": "terrazim.map-config.v1",
              "tier": "terrain-uhd",
              "dataOnly": true,
              "bounds": [-94.6, 34.3, -91.8, 36.7],
              "uhdBounds": [-94.6, 34.3, -91.8, 36.7],
              "boxes": [[-94.6, 34.3, -91.8, 36.7]],
              "minZoom": 16,
              "maxZoom": 16,
              "terrainMinZoom": 16,
              "terrainMaxZoom": 15,
              "lidarMinZoom": 16,
              "lidarMaxZoom": 16,
              "uhdLidarMaxZoom": 16,
              "hasLidar": true,
              "sources": {
                "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp"
              }
            }
        """.trimIndent()
        val arBaseConfig = """
            {
              "bounds": [-94.8, 33.0, -89.6, 36.6],
              "terrainMaxZoom": 13,
              "lidarMaxZoom": 15,
              "hasLidar": true
            }
        """.trimIndent()

        val uhd = TerrainElevationResolver.parseMapConfigJson(
            ozarksUhdZ16Config, "ozarks-uhd", "nosignal_terrain_uhd_ozarks_ouachitas.zim", 2L
        )
        val base = TerrainElevationResolver.parseMapConfigJson(
            arBaseConfig, "ar-base", "terrazim_us_ar.zim", 1L
        )

        val lat = 35.95
        val lon = -93.20
        val candidates = TerrainElevationResolver.buildCandidates(listOf(base, uhd), lat, lon)
        assertEquals(listOf(16, 15, 13), candidates.map { it.lookup.zoom })

        val probed = mutableListOf<String>()
        val z16Lookup = TerrainElevationResolver.tilePathForCoord("tiles/terrain-lidar", lat, lon, 16)
        val sample = TerrainElevationResolver.sampleElevation(listOf(base, uhd), lat, lon) { archiveId, path ->
            probed.add("$archiveId:$path")
            if (archiveId == "ozarks-uhd" && path == z16Lookup.entryPath) solidTile(642.7) else null
        }

        assertNotNull(sample)
        assertEquals(16, sample.zoom)
        assertEquals("ozarks-uhd", sample.archiveId)
        assertEquals(642.7, sample.elevationMeters, 0.051)
        assertEquals(listOf("ozarks-uhd:${z16Lookup.entryPath}"), probed)
    }

    @Test
    fun testMultiBoxDisjointCoverageSkipsGapBetweenBoxes() {
        val pnwUhdConfig = """
            {
              "schema": "terrazim.map-config.v1",
              "tier": "terrain-uhd",
              "dataOnly": true,
              "bounds": [-124.75, 45.8, -120.2, 49.0],
              "uhdBounds": [-124.75, 45.8, -120.2, 49.0],
              "boxes": [
                [-124.75, 47.4, -123.0, 48.2],
                [-122.4, 45.8, -120.2, 49.0]
              ],
              "lidarMinZoom": 16,
              "lidarMaxZoom": 16,
              "uhdLidarMaxZoom": 16,
              "terrainMinZoom": 16,
              "terrainMaxZoom": 15,
              "hasLidar": true
            }
        """.trimIndent()
        val waBaseConfig = """
            {
              "bounds": [-124.9, 45.5, -116.9, 49.1],
              "terrainMaxZoom": 13,
              "lidarMaxZoom": 15,
              "hasLidar": true
            }
        """.trimIndent()

        val uhd = TerrainElevationResolver.parseMapConfigJson(
            pnwUhdConfig, "pnw-uhd", "nosignal_terrain_uhd_pnw_cascades_olympics.zim", 2L
        )
        val base = TerrainElevationResolver.parseMapConfigJson(
            waBaseConfig, "wa-base", "terrazim_us_wa.zim", 1L
        )
        val archives = listOf(base, uhd)

        // Box 1 (Olympics) -> z16 UHD
        val olympicsLat = 47.80
        val olympicsLon = -123.70
        val olympicsCandidates = TerrainElevationResolver.buildCandidates(archives, olympicsLat, olympicsLon)
        assertEquals(listOf(16, 15, 13), olympicsCandidates.map { it.lookup.zoom })
        assertEquals("pnw-uhd", olympicsCandidates.first().archiveId)

        // Box 2 (Cascades) -> z16 UHD
        val cascadesLat = 47.45
        val cascadesLon = -121.40
        val cascadesCandidates = TerrainElevationResolver.buildCandidates(archives, cascadesLat, cascadesLon)
        assertEquals(listOf(16, 15, 13), cascadesCandidates.map { it.lookup.zoom })
        assertEquals("pnw-uhd", cascadesCandidates.first().archiveId)

        // Gap between Olympics and Cascades (inside outer uhdBounds, outside both boxes!)
        val gapLat = 47.65
        val gapLon = -122.65
        val gapCandidates = TerrainElevationResolver.buildCandidates(archives, gapLat, gapLon)
        assertEquals(listOf(15, 13), gapCandidates.map { it.lookup.zoom })
        assertTrue(gapCandidates.all { it.archiveId == "wa-base" })

        val gapZ15 = TerrainElevationResolver.tilePathForCoord("tiles/terrain-lidar", gapLat, gapLon, 15)
        val probedArchives = mutableSetOf<String>()
        val gapSample = TerrainElevationResolver.sampleElevation(archives, gapLat, gapLon) { archiveId, path ->
            probedArchives.add(archiveId)
            if (archiveId == "wa-base" && path == gapZ15.entryPath) solidTile(118.4) else null
        }
        assertNotNull(gapSample)
        assertEquals(15, gapSample.zoom)
        assertEquals("wa-base", gapSample.archiveId)
        assertEquals(118.4, gapSample.elevationMeters, 0.051)
        assertEquals(setOf("wa-base"), probedArchives)
    }

    @Test
    fun testOutsideUhdBoundsPreservesBaseZ15AndZ13Fallback() {
        val base = TerrainElevationResolver.parseMapConfigJson(
            coloradoBaseConfig, "co-base", "terrazim_us_co.zim", 1L
        )
        val uhd = TerrainElevationResolver.parseMapConfigJson(
            sanJuansUhdZ17Config, "co-san-juans-uhd", "nosignal_terrain_uhd_co_san_juans.zim", 2L
        )

        // Denver (inside CO base bounds, far outside San Juans UHD box; coloradoBaseConfig declares lidarMinZoom=14)
        val lat = 39.7392
        val lon = -104.9903
        val candidates = TerrainElevationResolver.buildCandidates(listOf(base, uhd), lat, lon)
        assertEquals(listOf(15, 14, 13), candidates.map { it.lookup.zoom })
        assertTrue(candidates.all { it.archiveId == "co-base" })

        val z13Lookup = TerrainElevationResolver.tilePathForCoord("tiles/terrain-base", lat, lon, 13)
        val sample = TerrainElevationResolver.sampleElevation(listOf(base, uhd), lat, lon) { archiveId, path ->
            if (archiveId == "co-base" && path == z13Lookup.entryPath) solidTile(1609.3) else null
        }
        assertNotNull(sample)
        assertEquals(13, sample.zoom)
        assertEquals("co-base", sample.archiveId)
        assertEquals(1609.3, sample.elevationMeters, 0.051)
    }

    @Test
    fun testNodataPixelAtZ17FallsThroughToZ16AndBase() {
        val base = TerrainElevationResolver.parseMapConfigJson(
            coloradoBaseConfig, "co-base", "terrazim_us_co.zim", 1L
        )
        val uhd = TerrainElevationResolver.parseMapConfigJson(
            sanJuansUhdZ17Config, "co-san-juans-uhd", "nosignal_terrain_uhd_co_san_juans.zim", 2L
        )
        val lat = 37.80
        val lon = -107.65
        val z17 = TerrainElevationResolver.tilePathForCoord("tiles/terrain-lidar", lat, lon, 17)
        val z16 = TerrainElevationResolver.tilePathForCoord("tiles/terrain-lidar", lat, lon, 16)
        val z15 = TerrainElevationResolver.tilePathForCoord("tiles/terrain-lidar", lat, lon, 15)

        // z17 has nodata (-10000.0) at the queried pixel; z16 is missing; z15 base is valid
        val sample = TerrainElevationResolver.sampleElevation(listOf(base, uhd), lat, lon) { archiveId, path ->
            when (archiveId to path) {
                "co-san-juans-uhd" to z17.entryPath -> solidTile(TerrainElevationResolver.NODATA_ELEVATION_M)
                "co-san-juans-uhd" to z16.entryPath -> null
                "co-base" to z15.entryPath -> solidTile(3415.6)
                else -> null
            }
        }
        assertNotNull(sample)
        assertEquals(15, sample.zoom)
        assertEquals("co-base", sample.archiveId)
        assertEquals(3415.6, sample.elevationMeters, 0.051)
    }

    @Test
    fun testBaseArchiveWithEmbeddedUhdBoundsAndMaxZoomKey() {
        // Single archive with embedded UHD inset
        val embeddedConfig = """
            {
              "bounds": [-109.1, 36.9, -102.0, 41.1],
              "uhdBounds": [-108.0, 37.5, -107.5, 38.0],
              "lidarMaxZoom": 15,
              "uhdLidarMaxZoom": 17,
              "terrainMaxZoom": 13,
              "hasLidar": true
            }
        """.trimIndent()
        val embedded = TerrainElevationResolver.parseMapConfigJson(
            embeddedConfig, "embedded", "terrazim_co_hybrid.zim", 1L
        )

        val insideCandidates = TerrainElevationResolver.buildCandidates(listOf(embedded), 37.75, -107.75)
        assertEquals(listOf(17, 16, 15, 13), insideCandidates.map { it.lookup.zoom })

        val outsideInsetCandidates = TerrainElevationResolver.buildCandidates(listOf(embedded), 39.5, -105.5)
        assertEquals(listOf(15, 13), outsideInsetCandidates.map { it.lookup.zoom })

        // Mission slice declaring only maxZoom=17 (no uhdLidarMaxZoom or lidarMaxZoom)
        val missionSliceConfig = """
            {
              "bounds": [-83.0, 35.2, -82.5, 35.6],
              "maxZoom": 17,
              "hasLidar": true
            }
        """.trimIndent()
        val slice = TerrainElevationResolver.parseMapConfigJson(
            missionSliceConfig, "mission-slice", "terrazim_pisgah_mission.zim", 2L
        )
        val sliceCandidates = TerrainElevationResolver.buildCandidates(listOf(slice), 35.4, -82.75)
        assertEquals(listOf(17, 16, 15, 13), sliceCandidates.map { it.lookup.zoom })
    }

    @Test
    fun testOverlappingUhdArchivesPreferHigherZoomThenSmallerBox() {
        val wideZ16 = TerrainElevationResolver.parseMapConfigJson(
            """
            {
              "tier": "terrain-uhd",
              "dataOnly": true,
              "boxes": [[-109.0, 37.0, -106.0, 39.0]],
              "lidarMinZoom": 16,
              "uhdLidarMaxZoom": 16
            }
            """.trimIndent(),
            "wide-z16",
            "nosignal_terrain_uhd_wide.zim",
            1L
        )
        val tightZ16 = TerrainElevationResolver.parseMapConfigJson(
            """
            {
              "tier": "terrain-uhd",
              "dataOnly": true,
              "boxes": [[-108.0, 37.5, -107.5, 38.0]],
              "lidarMinZoom": 16,
              "uhdLidarMaxZoom": 16
            }
            """.trimIndent(),
            "tight-z16",
            "nosignal_terrain_uhd_tight.zim",
            1L
        )
        val tightZ17 = TerrainElevationResolver.parseMapConfigJson(
            """
            {
              "tier": "terrain-uhd",
              "dataOnly": true,
              "boxes": [[-107.9, 37.6, -107.6, 37.9]],
              "lidarMinZoom": 16,
              "uhdLidarMaxZoom": 17
            }
            """.trimIndent(),
            "tight-z17",
            "nosignal_terrain_uhd_peak.zim",
            1L
        )

        val candidates = TerrainElevationResolver.buildCandidates(
            listOf(wideZ16, tightZ16, tightZ17),
            37.75,
            -107.75
        )
        assertEquals(
            listOf(
                "tight-z17" to 17,
                "tight-z17" to 16,
                "tight-z16" to 16,
                "wide-z16" to 16
            ),
            candidates.map { it.archiveId to it.lookup.zoom }
        )
    }

    @Test
    fun testMissingMapConfigFallbackAndUnionBounds() {
        val uhdNoCfg = TerrainElevationResolver.parseMapConfigJson(
            jsonText = null,
            archiveId = "uhd-fallback",
            fileName = "nosignal_terrain_uhd_custom.zim",
            mountOrder = 2L
        )
        val baseNoCfg = TerrainElevationResolver.parseMapConfigJson(
            jsonText = "{not valid json",
            archiveId = "base-fallback",
            fileName = "terrazim_legacy.zim",
            mountOrder = 1L
        )

        assertTrue(uhdNoCfg.isUhdOverlay)
        assertFalse(uhdNoCfg.hasBaseTerrain)
        assertFalse(baseNoCfg.isUhdOverlay)
        assertTrue(baseNoCfg.hasBaseTerrain)

        val candidates = TerrainElevationResolver.buildCandidates(listOf(baseNoCfg, uhdNoCfg), 35.5, -82.5)
        assertEquals(listOf(17, 16, 15, 13), candidates.map { it.lookup.zoom })
        assertNull(TerrainElevationResolver.computeUnionBounds(listOf(uhdNoCfg, baseNoCfg)))

        val coBase = TerrainElevationResolver.parseMapConfigJson(
            coloradoBaseConfig, "co-base", "terrazim_us_co.zim", 1L
        )
        val union = TerrainElevationResolver.computeUnionBounds(listOf(coBase))
        assertNotNull(union)
        assertEquals(-109.1, union.west, 1e-6)
        assertEquals(36.9, union.south, 1e-6)
        assertEquals(-102.0, union.east, 1e-6)
        assertEquals(41.1, union.north, 1e-6)
    }

    @Test
    fun testAtakArchiveCatalogGuardsAndMultiArchiveRouting() {
        assertEquals("nosignal_terrain_uhd_co_san_juans", AtakArchiveCatalog.sanitizeArchiveId("nosignal_terrain_uhd_co_san_juans.zim"))
        assertTrue(AtakArchiveCatalog.isDataOnlyUhdFileName("nosignal_terrain_uhd_co_san_juans.zim"))
        assertTrue(AtakArchiveCatalog.isDataOnlyUhdFileName("marinezim_s102_uhd_fl_keys.zim"))
        assertTrue(AtakArchiveCatalog.isDataOnlyUhdFileName("nosignal_marine_bathy_uhd_us_se.zim"))
        assertFalse(AtakArchiveCatalog.isDataOnlyUhdFileName("terrazim_us_co.zim"))

        // Data-only UHD overlay must NOT replace an already-active viewer archive
        assertFalse(AtakArchiveCatalog.shouldReplaceViewerArchive("nosignal_terrain_uhd_co_san_juans.zim", hasActiveViewer = true))
        assertFalse(AtakArchiveCatalog.shouldReplaceViewerArchive("marinezim_s102_uhd_fl_keys.zim", hasActiveViewer = true))
        // When no active viewer is mounted yet, or for a non-UHD viewer archive, loading is allowed
        assertTrue(AtakArchiveCatalog.shouldReplaceViewerArchive("nosignal_terrain_uhd_co_san_juans.zim", hasActiveViewer = false))
        assertTrue(AtakArchiveCatalog.shouldReplaceViewerArchive("terrazim_us_co.zim", hasActiveViewer = true))

        // /content/<archiveId>/<entryPath> routing & path traversal protection
        assertEquals(
            "nosignal_terrain_uhd_co_san_juans" to "tiles/terrain-lidar/17/26328/50312.webp",
            AtakArchiveCatalog.parseContentRequestPath("content/nosignal_terrain_uhd_co_san_juans/tiles/terrain-lidar/17/26328/50312.webp")
        )
        assertEquals(
            "terrazim_us_co" to "index.html",
            AtakArchiveCatalog.parseContentRequestPath("content/terrazim_us_co/")
        )
        assertNull(AtakArchiveCatalog.parseContentRequestPath("tiles/terrain-lidar/15/1/2.webp"))
        assertNull(AtakArchiveCatalog.parseContentRequestPath("content/../etc/passwd"))
        assertNull(AtakArchiveCatalog.parseContentRequestPath("content/terrazim_us_co/../../secret"))

        // Multi-archive /api/catalog.json emission
        val catalogStr = AtakArchiveCatalog.buildCatalogJson(
            listOf(
                AtakCatalogEntry(
                    archiveId = "terrazim_us_co",
                    fileName = "terrazim_us_co.zim",
                    sizeBytes = 1000L,
                    isUhdOverlay = false,
                    bounds = GeoBBox(-109.1, 36.9, -102.0, 41.1)
                ),
                AtakCatalogEntry(
                    archiveId = "nosignal_terrain_uhd_co_san_juans",
                    fileName = "nosignal_terrain_uhd_co_san_juans.zim",
                    sizeBytes = 2000L,
                    isUhdOverlay = true,
                    dataOnly = true,
                    bounds = GeoBBox(-108.3, 37.3, -107.1, 38.2),
                    uhdCoverageBoxes = listOf(GeoBBox(-108.3, 37.3, -107.1, 38.2))
                )
            )
        )
        val root = org.json.JSONObject(catalogStr)
        val archives = root.getJSONArray("archives")
        assertEquals(2, archives.length())
        val first = archives.getJSONObject(0)
        assertEquals("nosignal_terrain_uhd_co_san_juans", first.getString("id"))
        assertEquals("/content/nosignal_terrain_uhd_co_san_juans/", first.getString("content_base"))
        assertEquals("terrain-uhd", first.getString("layer_kind"))
        assertEquals(1, first.getJSONArray("uhd_coverage_boxes").length())
    }

    @Test
    fun testLongitudeNormalizationAtAntimeridian() {
        assertEquals(-179.5, TerrainElevationResolver.normalizeLongitude(180.5), 1e-9)
        assertEquals(179.5, TerrainElevationResolver.normalizeLongitude(-180.5), 1e-9)
        assertEquals(-180.0, TerrainElevationResolver.normalizeLongitude(-180.0), 1e-9)
        assertEquals(180.0, TerrainElevationResolver.normalizeLongitude(180.0), 1e-9)

        val bbox = GeoBBox(-180.0, 50.0, -170.0, 55.0)
        assertTrue(bbox.contains(52.0, 185.0)) // wraps to -175.0
        val wrapped = TerrainElevationResolver.tilePathForCoord("tiles/terrain-base", 52.0, 185.0, 13)
        val direct = TerrainElevationResolver.tilePathForCoord("tiles/terrain-base", 52.0, -175.0, 13)
        assertEquals(direct, wrapped)
    }
}
