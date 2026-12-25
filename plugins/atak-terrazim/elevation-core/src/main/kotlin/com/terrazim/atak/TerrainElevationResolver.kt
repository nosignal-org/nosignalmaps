package com.terrazim.atak

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.PI
import kotlin.math.asinh
import kotlin.math.floor
import kotlin.math.roundToInt
import kotlin.math.tan

/**
 * Axis-aligned geographic bounding box in WGS84 degrees `[west, south, east, north]`.
 */
data class GeoBBox(
    val west: Double,
    val south: Double,
    val east: Double,
    val north: Double
) {
    fun contains(lat: Double, lon: Double): Boolean {
        if (!lat.isFinite() || !lon.isFinite()) return false
        val normLon = TerrainElevationResolver.normalizeLongitude(lon)
        return normLon >= west && normLon <= east && lat >= south && lat <= north
    }

    val area: Double
        get() = maxOf(0.0, east - west) * maxOf(0.0, north - south)
}

enum class TerrainTileLayer {
    LIDAR,
    BASE
}

data class TilePixelLookup(
    val entryPath: String,
    val tileX: Int,
    val tileY: Int,
    val pixelX: Int,
    val pixelY: Int,
    val zoom: Int
)

/**
 * Parsed `map-config.json` and coverage metadata for a mounted TerraZIM or UHD overlay `.zim`.
 */
data class TerrainArchiveMetadata(
    val archiveId: String,
    val fileName: String,
    val isUhdOverlay: Boolean,
    val bounds: GeoBBox?,
    val uhdBounds: GeoBBox?,
    val boxes: List<GeoBBox>,
    val hasLidar: Boolean,
    val lidarMinZoom: Int,
    val lidarMaxZoom: Int,
    val uhdLidarMaxZoom: Int?,
    val maxZoom: Int?,
    val baseZoom: Int,
    val hasBaseTerrain: Boolean,
    val lidarTilePrefix: String = TerrainElevationResolver.DEFAULT_LIDAR_PREFIX,
    val lidarTileExt: String = TerrainElevationResolver.DEFAULT_TILE_EXT,
    val baseTilePrefix: String = TerrainElevationResolver.DEFAULT_BASE_PREFIX,
    val baseTileExt: String = TerrainElevationResolver.DEFAULT_TILE_EXT,
    val mountOrder: Long = 0L
) {
    /**
     * Checks whether `(lat, lon)` falls inside UHD coverage.
     *
     * Multi-box `boxes` take precedence over the outer envelope `uhdBounds` so disjoint
     * mountain ranges (e.g. Cascades + Olympics) do not claim UHD coverage in the gap between
     * boxes.
     */
    fun coversUhdPoint(lat: Double, lon: Double): Boolean {
        if (boxes.isNotEmpty()) {
            return boxes.any { it.contains(lat, lon) }
        }
        if (uhdBounds != null) {
            return uhdBounds.contains(lat, lon)
        }
        if (bounds != null) {
            return bounds.contains(lat, lon)
        }
        return true
    }

    fun coversBasePoint(lat: Double, lon: Double): Boolean {
        if (isUhdOverlay) {
            return coversUhdPoint(lat, lon)
        }
        if (bounds != null) {
            return bounds.contains(lat, lon)
        }
        if (boxes.isNotEmpty()) {
            return boxes.any { it.contains(lat, lon) }
        }
        return true
    }

    fun matchingCoverageArea(lat: Double, lon: Double): Double {
        if (boxes.isNotEmpty()) {
            val matched = boxes.filter { it.contains(lat, lon) }
            if (matched.isNotEmpty()) {
                return matched.minOf { it.area }
            }
            if (isUhdOverlay) {
                return Double.POSITIVE_INFINITY
            }
        }
        if (isUhdOverlay && uhdBounds != null) {
            return uhdBounds.area
        }
        if (bounds != null) {
            return bounds.area
        }
        if (uhdBounds != null) {
            return uhdBounds.area
        }
        return Double.POSITIVE_INFINITY
    }

    /**
     * Returns descending candidate `terrain-lidar` zoom levels (`z17 -> z16 -> z15`, or `z14`
     * if an archive is capped at `14`) valid at `(lat, lon)`.
     */
    fun effectiveLidarZoomsAt(lat: Double, lon: Double): List<Int> {
        if (!hasLidar) return emptyList()

        if (isUhdOverlay) {
            if (!coversUhdPoint(lat, lon)) return emptyList()
            val maxZ = listOfNotNull(uhdLidarMaxZoom, lidarMaxZoom, maxZoom)
                .maxOrNull()
                ?.coerceIn(TerrainElevationResolver.UHD_LIDAR_MIN_ZOOM, TerrainElevationResolver.MAX_UHD_ZOOM)
                ?: TerrainElevationResolver.MAX_UHD_ZOOM
            val minZ = lidarMinZoom.coerceIn(TerrainElevationResolver.DEFAULT_LIDAR_MIN_ZOOM, maxZ)
            return buildLidarZoomLadder(minZ, maxZ)
        }

        if (!coversBasePoint(lat, lon)) return emptyList()

        val hasExplicitUhdRegion = boxes.isNotEmpty() || uhdBounds != null
        val insideUhdRegion = hasExplicitUhdRegion && coversUhdPoint(lat, lon)
        val baseLidarMax = lidarMaxZoom.coerceIn(
            TerrainElevationResolver.DEFAULT_LIDAR_MIN_ZOOM,
            TerrainElevationResolver.MAX_UHD_ZOOM
        )
        val effectiveMax = when {
            insideUhdRegion -> listOfNotNull(uhdLidarMaxZoom, maxZoom, baseLidarMax)
                .maxOrNull()!!
                .coerceIn(TerrainElevationResolver.DEFAULT_LIDAR_MIN_ZOOM, TerrainElevationResolver.MAX_UHD_ZOOM)
            !hasExplicitUhdRegion -> listOfNotNull(uhdLidarMaxZoom, maxZoom, baseLidarMax)
                .maxOrNull()!!
                .coerceIn(TerrainElevationResolver.DEFAULT_LIDAR_MIN_ZOOM, TerrainElevationResolver.MAX_UHD_ZOOM)
            else -> baseLidarMax
        }
        val minZ = lidarMinZoom.coerceIn(TerrainElevationResolver.DEFAULT_LIDAR_MIN_ZOOM, effectiveMax)
        return buildLidarZoomLadder(minZ, effectiveMax)
    }

    fun effectiveBaseZoomAt(lat: Double, lon: Double): Int? {
        if (!hasBaseTerrain) return null
        if (!coversBasePoint(lat, lon)) return null
        return baseZoom.coerceIn(TerrainElevationResolver.MIN_BASE_ZOOM, TerrainElevationResolver.BASE_ZOOM)
    }

    private fun buildLidarZoomLadder(minZ: Int, maxZ: Int): List<Int> {
        val zooms = mutableListOf<Int>()
        for (z in TerrainElevationResolver.MAX_UHD_ZOOM downTo TerrainElevationResolver.DEFAULT_LIDAR_MIN_ZOOM) {
            if (z in minZ..maxZ) {
                zooms.add(z)
            }
        }
        return zooms
    }
}

data class ElevationCandidate(
    val archiveId: String,
    val metadata: TerrainArchiveMetadata,
    val layer: TerrainTileLayer,
    val lookup: TilePixelLookup
)

data class ElevationSample(
    val elevationMeters: Double,
    val zoom: Int,
    val archiveId: String,
    val layer: TerrainTileLayer,
    val entryPath: String
)

fun interface TilePixelProvider {
    fun getTilePixels(archiveId: String, entryPath: String): IntArray?
}

/**
 * Pure-Kotlin dynamic elevation resolution engine for TerraZIM ATAK 5.3+.
 *
 * Resolves `z17 -> z16 -> z15 -> z13` across one or more mounted `.zim` archives, giving
 * sibling `nosignal_terrain_uhd_*.zim` UHD overlays priority inside their multi-box coverage
 * footprints (`boxes` / `uhdBounds`) while seamlessly falling back to `z15` / `z13` base state
 * archives outside UHD coverage or on missing/nodata pixels.
 *
 * Terrain-RGB decoding formula (matches `terrazim/tiles/terrain_rgb.py` & `SPEC.md` §2.3):
 *     height_m = -10000.0 + (R * 65536 + G * 256 + B) * 0.1
 */
object TerrainElevationResolver {
    const val TILE_SIZE = 256
    const val MAX_UHD_ZOOM = 17
    const val UHD_LIDAR_MIN_ZOOM = 16
    const val DEFAULT_LIDAR_ZOOM = 15
    const val DEFAULT_LIDAR_MIN_ZOOM = 14
    const val BASE_ZOOM = 13
    const val MIN_BASE_ZOOM = 8
    const val NODATA_ELEVATION_M = -10000.0
    const val NODATA_THRESHOLD_M = -9999.0
    const val DEFAULT_LIDAR_PREFIX = "tiles/terrain-lidar"
    const val DEFAULT_BASE_PREFIX = "tiles/terrain-base"
    const val DEFAULT_TILE_EXT = "webp"
    const val UHD_FILENAME_PREFIX = "nosignal_terrain_uhd_"

    private val TILE_TEMPLATE_REGEX = Regex("""^(.+?)/\{z\}/\{x\}/\{y\}\.([A-Za-z0-9]+)$""")

    fun isUhdOverlayFileName(fileName: String): Boolean {
        return fileName.startsWith(UHD_FILENAME_PREFIX, ignoreCase = true)
    }

    fun decodeTerrainRgbArgb(argb: Int): Double {
        val r = (argb ushr 16) and 0xFF
        val g = (argb ushr 8) and 0xFF
        val b = argb and 0xFF
        return NODATA_ELEVATION_M + (r * 65536 + g * 256 + b) * 0.1
    }

    fun encodeTerrainRgbArgb(elevationMeters: Double): Int {
        val raw = ((elevationMeters - NODATA_ELEVATION_M) * 10.0).roundToInt().coerceIn(0, 0xFFFFFF)
        return (0xFF shl 24) or raw
    }

    fun isValidElevation(elevationMeters: Double): Boolean {
        return elevationMeters.isFinite() && elevationMeters > NODATA_THRESHOLD_M
    }

    fun normalizeLongitude(lon: Double): Double {
        if (!lon.isFinite()) return lon
        if (lon in -180.0..180.0) return lon
        var wrapped = ((lon + 180.0) % 360.0 + 360.0) % 360.0 - 180.0
        if (wrapped == -180.0 && lon > 0.0) wrapped = 180.0
        return wrapped
    }

    fun tilePathForCoord(
        prefix: String,
        lat: Double,
        lon: Double,
        zoom: Int,
        ext: String = DEFAULT_TILE_EXT
    ): TilePixelLookup {
        val clampedZoom = zoom.coerceIn(0, 22)
        val normLon = normalizeLongitude(lon)
        val n = (1 shl clampedZoom).toDouble()
        val xFloat = ((normLon + 180.0) / 360.0) * n
        val latRad = Math.toRadians(lat.coerceIn(-85.05112878, 85.05112878))
        val yFloat = (1.0 - asinh(tan(latRad)) / PI) / 2.0 * n

        val maxTile = (1 shl clampedZoom) - 1
        val tileX = floor(xFloat).toInt().coerceIn(0, maxTile)
        val tileY = floor(yFloat).toInt().coerceIn(0, maxTile)
        val px = ((xFloat - tileX) * TILE_SIZE).toInt().coerceIn(0, TILE_SIZE - 1)
        val py = ((yFloat - tileY) * TILE_SIZE).toInt().coerceIn(0, TILE_SIZE - 1)

        val cleanPrefix = prefix.trimEnd('/')
        return TilePixelLookup(
            entryPath = "$cleanPrefix/$clampedZoom/$tileX/$tileY.$ext",
            tileX = tileX,
            tileY = tileY,
            pixelX = px,
            pixelY = py,
            zoom = clampedZoom
        )
    }

    /**
     * Parses a TerraZIM `map-config.json` payload (or falls back to filename heuristics if absent).
     */
    fun parseMapConfigJson(
        jsonText: String?,
        archiveId: String,
        fileName: String,
        mountOrder: Long = 0L
    ): TerrainArchiveMetadata {
        val fileLooksUhd = isUhdOverlayFileName(fileName)
        if (jsonText.isNullOrBlank()) {
            return defaultMetadata(
                archiveId = archiveId,
                fileName = fileName,
                isUhdOverlay = fileLooksUhd,
                mountOrder = mountOrder
            )
        }

        val obj = try {
            JSONObject(jsonText)
        } catch (_: Exception) {
            return defaultMetadata(
                archiveId = archiveId,
                fileName = fileName,
                isUhdOverlay = fileLooksUhd,
                mountOrder = mountOrder
            )
        }

        val tier = obj.optString("tier", "")
        val layerType = obj.optString("layerType", "")
        val dataOnly = obj.optBoolean("dataOnly", false)
        val rawUhdMax = optIntOrNull(obj, "uhdLidarMaxZoom")
        val rawLidarMax = optIntOrNull(obj, "lidarMaxZoom")
        val rawMaxZoom = optIntOrNull(obj, "maxZoom")
        val rawLidarMin = optIntOrNull(obj, "lidarMinZoom")
        val rawMinZoom = optIntOrNull(obj, "minZoom")
        val rawTerrainMin = optIntOrNull(obj, "terrainMinZoom")
        val rawTerrainMax = optIntOrNull(obj, "terrainMaxZoom")

        val sources = obj.optJSONObject("sources")
        val lidarTemplate = sources?.optString("terrainLidar", "")?.takeIf { it.isNotBlank() }
            ?: obj.optString("tilePathTemplate", "").takeIf { it.isNotBlank() }
        val baseTemplate = sources?.optString("terrainBase", "")?.takeIf { it.isNotBlank() }

        val (lidarPrefix, lidarExt) = parseTileTemplate(lidarTemplate, DEFAULT_LIDAR_PREFIX, DEFAULT_TILE_EXT)
        val (basePrefix, baseExt) = parseTileTemplate(baseTemplate, DEFAULT_BASE_PREFIX, DEFAULT_TILE_EXT)

        val highestDeclaredZoom = listOfNotNull(rawUhdMax, rawLidarMax, rawMaxZoom).maxOrNull()
        val isUhdOverlay = fileLooksUhd ||
            tier.equals("terrain-uhd", ignoreCase = true) ||
            layerType.equals("terrain-uhd", ignoreCase = true) ||
            (dataOnly && (highestDeclaredZoom ?: 0) >= UHD_LIDAR_MIN_ZOOM && baseTemplate == null)

        val bounds = parseBBox(obj.optJSONArray("bounds"))
        val uhdBounds = parseBBox(obj.optJSONArray("uhdBounds"))
        val boxes = parseBoxes(obj.optJSONArray("boxes"))
        val hasLidar = if (obj.has("hasLidar") && !obj.isNull("hasLidar")) {
            obj.optBoolean("hasLidar", true)
        } else {
            true
        }

        val resolvedLidarMax = if (isUhdOverlay) {
            (listOfNotNull(rawUhdMax, rawLidarMax, rawMaxZoom).maxOrNull() ?: MAX_UHD_ZOOM)
                .coerceIn(UHD_LIDAR_MIN_ZOOM, MAX_UHD_ZOOM)
        } else {
            (rawLidarMax ?: rawMaxZoom ?: DEFAULT_LIDAR_ZOOM)
                .coerceIn(DEFAULT_LIDAR_MIN_ZOOM, MAX_UHD_ZOOM)
        }

        val resolvedUhdMax = when {
            rawUhdMax != null -> rawUhdMax.coerceIn(DEFAULT_LIDAR_MIN_ZOOM, MAX_UHD_ZOOM)
            isUhdOverlay -> resolvedLidarMax
            else -> null
        }

        val resolvedLidarMin = if (isUhdOverlay) {
            (rawLidarMin ?: rawMinZoom ?: UHD_LIDAR_MIN_ZOOM)
                .coerceIn(DEFAULT_LIDAR_MIN_ZOOM, resolvedLidarMax)
        } else {
            val defaultBaseMin = minOf(DEFAULT_LIDAR_ZOOM, resolvedLidarMax)
            (rawLidarMin ?: defaultBaseMin)
                .coerceIn(DEFAULT_LIDAR_MIN_ZOOM, maxOf(resolvedLidarMax, resolvedUhdMax ?: resolvedLidarMax))
        }

        val terrainRangeInvalid = rawTerrainMin != null && rawTerrainMax != null && rawTerrainMin > rawTerrainMax
        val hasBaseTerrain = if (isUhdOverlay) {
            baseTemplate != null && !terrainRangeInvalid
        } else {
            !terrainRangeInvalid
        }

        val resolvedBaseZoom = (rawTerrainMax ?: BASE_ZOOM).coerceIn(MIN_BASE_ZOOM, BASE_ZOOM)

        return TerrainArchiveMetadata(
            archiveId = archiveId,
            fileName = fileName,
            isUhdOverlay = isUhdOverlay,
            bounds = bounds,
            uhdBounds = uhdBounds,
            boxes = boxes,
            hasLidar = hasLidar,
            lidarMinZoom = resolvedLidarMin,
            lidarMaxZoom = resolvedLidarMax,
            uhdLidarMaxZoom = resolvedUhdMax,
            maxZoom = rawMaxZoom?.coerceIn(MIN_BASE_ZOOM, MAX_UHD_ZOOM),
            baseZoom = resolvedBaseZoom,
            hasBaseTerrain = hasBaseTerrain,
            lidarTilePrefix = lidarPrefix,
            lidarTileExt = lidarExt,
            baseTilePrefix = basePrefix,
            baseTileExt = baseExt,
            mountOrder = mountOrder
        )
    }

    /**
     * Builds the deterministically ordered candidate tile lookups across all mounted archives
     * for `(lat, lon)`.
     *
     * Priority order:
     * 1. Highest zoom first (`z17 -> z16 -> z15 -> z13`)
     * 2. `terrain-lidar` before `terrain-base` at equal zoom
     * 3. UHD overlay archives (`nosignal_terrain_uhd_*.zim`) before base archives at equal zoom
     * 4. Smaller / tighter coverage box area first (specific overlay over regional pack)
     * 5. Most recently mounted archive first on identical bounds
     */
    fun buildCandidates(
        archives: List<TerrainArchiveMetadata>,
        lat: Double,
        lon: Double
    ): List<ElevationCandidate> {
        if (archives.isEmpty() || !lat.isFinite() || !lon.isFinite()) return emptyList()

        val candidates = mutableListOf<ElevationCandidate>()
        for (meta in archives) {
            for (zoom in meta.effectiveLidarZoomsAt(lat, lon)) {
                candidates.add(
                    ElevationCandidate(
                        archiveId = meta.archiveId,
                        metadata = meta,
                        layer = TerrainTileLayer.LIDAR,
                        lookup = tilePathForCoord(
                            prefix = meta.lidarTilePrefix,
                            lat = lat,
                            lon = lon,
                            zoom = zoom,
                            ext = meta.lidarTileExt
                        )
                    )
                )
            }
            val baseZ = meta.effectiveBaseZoomAt(lat, lon)
            if (baseZ != null) {
                candidates.add(
                    ElevationCandidate(
                        archiveId = meta.archiveId,
                        metadata = meta,
                        layer = TerrainTileLayer.BASE,
                        lookup = tilePathForCoord(
                            prefix = meta.baseTilePrefix,
                            lat = lat,
                            lon = lon,
                            zoom = baseZ,
                            ext = meta.baseTileExt
                        )
                    )
                )
            }
        }

        return candidates.sortedWith(
            compareByDescending<ElevationCandidate> { it.lookup.zoom }
                .thenBy { if (it.layer == TerrainTileLayer.LIDAR) 0 else 1 }
                .thenBy { if (it.metadata.isUhdOverlay) 0 else 1 }
                .thenBy { it.metadata.matchingCoverageArea(lat, lon) }
                .thenByDescending { it.metadata.mountOrder }
                .thenBy { it.archiveId }
        )
    }

    /**
     * Samples Terrain-RGB elevation across all mounted archives using dynamic `z17 -> z16 -> z15 -> z13`
     * priority and transparent fallback on missing tiles or `-10000.0` nodata pixels.
     */
    fun sampleElevation(
        archives: List<TerrainArchiveMetadata>,
        lat: Double,
        lon: Double,
        tileProvider: TilePixelProvider
    ): ElevationSample? {
        val candidates = buildCandidates(archives, lat, lon)
        for (candidate in candidates) {
            val pixels = tileProvider.getTilePixels(candidate.archiveId, candidate.lookup.entryPath)
                ?: continue
            val idx = candidate.lookup.pixelY * TILE_SIZE + candidate.lookup.pixelX
            if (idx !in pixels.indices) continue
            val elev = decodeTerrainRgbArgb(pixels[idx])
            if (!isValidElevation(elev)) continue
            return ElevationSample(
                elevationMeters = elev,
                zoom = candidate.lookup.zoom,
                archiveId = candidate.archiveId,
                layer = candidate.layer,
                entryPath = candidate.lookup.entryPath
            )
        }
        return null
    }

    fun computeUnionBounds(archives: List<TerrainArchiveMetadata>): GeoBBox? {
        val allBoxes = mutableListOf<GeoBBox>()
        for (meta in archives) {
            meta.bounds?.let { allBoxes.add(it) }
            meta.uhdBounds?.let { allBoxes.add(it) }
            allBoxes.addAll(meta.boxes)
        }
        if (allBoxes.isEmpty()) return null
        return GeoBBox(
            west = allBoxes.minOf { it.west },
            south = allBoxes.minOf { it.south },
            east = allBoxes.maxOf { it.east },
            north = allBoxes.maxOf { it.north }
        )
    }

    private fun defaultMetadata(
        archiveId: String,
        fileName: String,
        isUhdOverlay: Boolean,
        mountOrder: Long
    ): TerrainArchiveMetadata {
        return if (isUhdOverlay) {
            TerrainArchiveMetadata(
                archiveId = archiveId,
                fileName = fileName,
                isUhdOverlay = true,
                bounds = null,
                uhdBounds = null,
                boxes = emptyList(),
                hasLidar = true,
                lidarMinZoom = UHD_LIDAR_MIN_ZOOM,
                lidarMaxZoom = MAX_UHD_ZOOM,
                uhdLidarMaxZoom = MAX_UHD_ZOOM,
                maxZoom = MAX_UHD_ZOOM,
                baseZoom = BASE_ZOOM,
                hasBaseTerrain = false,
                mountOrder = mountOrder
            )
        } else {
            TerrainArchiveMetadata(
                archiveId = archiveId,
                fileName = fileName,
                isUhdOverlay = false,
                bounds = null,
                uhdBounds = null,
                boxes = emptyList(),
                hasLidar = true,
                lidarMinZoom = DEFAULT_LIDAR_ZOOM,
                lidarMaxZoom = DEFAULT_LIDAR_ZOOM,
                uhdLidarMaxZoom = null,
                maxZoom = DEFAULT_LIDAR_ZOOM,
                baseZoom = BASE_ZOOM,
                hasBaseTerrain = true,
                mountOrder = mountOrder
            )
        }
    }

    private fun optIntOrNull(obj: JSONObject, key: String): Int? {
        if (!obj.has(key) || obj.isNull(key)) return null
        val v = obj.optDouble(key, Double.NaN)
        return if (v.isFinite()) v.roundToInt() else null
    }

    private fun parseBBox(arr: JSONArray?): GeoBBox? {
        if (arr == null || arr.length() < 4) return null
        val w = arr.optDouble(0, Double.NaN)
        val s = arr.optDouble(1, Double.NaN)
        val e = arr.optDouble(2, Double.NaN)
        val n = arr.optDouble(3, Double.NaN)
        if (!w.isFinite() || !s.isFinite() || !e.isFinite() || !n.isFinite()) return null
        if (w > e || s > n) return null
        return GeoBBox(w, s, e, n)
    }

    private fun parseBoxes(arr: JSONArray?): List<GeoBBox> {
        if (arr == null || arr.length() == 0) return emptyList()
        val out = mutableListOf<GeoBBox>()
        for (i in 0 until arr.length()) {
            parseBBox(arr.optJSONArray(i))?.let { out.add(it) }
        }
        return out
    }

    private fun parseTileTemplate(
        template: String?,
        defaultPrefix: String,
        defaultExt: String
    ): Pair<String, String> {
        if (template.isNullOrBlank()) return defaultPrefix to defaultExt
        val trimmed = template.trim().trimStart('/')
        val match = TILE_TEMPLATE_REGEX.matchEntire(trimmed)
        if (match != null) {
            return match.groupValues[1] to match.groupValues[2]
        }
        return defaultPrefix to defaultExt
    }
}
