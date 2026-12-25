package com.terrazim.atak

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import com.atakmap.coremap.log.Log
import com.atakmap.coremap.maps.conversion.EGM96
import com.atakmap.map.elevation.ElevationChunk
import com.atakmap.map.elevation.ElevationData
import com.atakmap.map.elevation.ElevationSource
import com.atakmap.map.layer.feature.geometry.Envelope
import com.atakmap.map.layer.feature.geometry.LineString
import com.atakmap.map.layer.feature.geometry.Polygon
import org.kiwix.libzim.Archive
import java.io.File
import java.util.concurrent.CopyOnWriteArraySet
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.locks.ReentrantReadWriteLock
import kotlin.concurrent.read
import kotlin.concurrent.write

/**
 * Registers TerraZIM's 1m USGS 3DEP bare-earth LiDAR (`z17`–`z15`) & 10m/30m (`z13`) Terrain-RGB
 * WebP pyramids directly into ATAK's `ElevationManager` so cursor elevation, DTED tools, and route
 * profiles benefit from sub-meter bare-earth LiDAR across one or more mounted `.zim` archives.
 *
 * Supports multi-archive UHD overlay composition: sibling `nosignal_terrain_uhd_*.zim` archives
 * automatically take priority inside their `boxes` / `uhdBounds` coverage footprints using dynamic
 * `z17 -> z16 -> z15 -> z13` resolution while preserving `z15` / `z13` base-state fallback outside
 * UHD coverage.
 *
 * Decoding formula (matches `terrazim/tiles/terrain_rgb.py` & `SPEC.md` Section 2.3):
 *     height_m = -10000.0 + (R * 65536 + G * 256 + B) * 0.1
 *
 * Orthometric MSL heights decoded from Terrain-RGB are converted to WGS84 HAE via [EGM96.getHAE]
 * before returning to ATAK's `ElevationManager` / `ElevationChunk` consumers.
 */
class TerraZimElevationSource : ElevationSource() {

    companion object {
        private const val TAG = "TerraZimElevation"
        private const val SOURCE_NAME = "TerraZIM 1m UHD LiDAR Terrain-RGB"
        private const val CHUNK_TYPE = "TerraZIM Terrain-RGB"
        private const val TILE_SIZE = TerrainElevationResolver.TILE_SIZE
        private const val MAP_CONFIG_PATH = "map-config.json"
        private const val TILE_CACHE_MAX_ENTRIES = 256
        private const val UHD_RESOLUTION_M = 1.0
        private const val BASE_RESOLUTION_M = 10.0
        private val MISSING_TILE = IntArray(0)
    }

    private data class MountedArchive(
        val canonicalPath: String,
        val archive: Archive,
        val metadata: TerrainArchiveMetadata
    )

    private val archiveLock = ReentrantReadWriteLock()
    private val mountCounter = AtomicLong(0L)
    private val mountedByPath = LinkedHashMap<String, MountedArchive>()
    private val listeners = CopyOnWriteArraySet<OnContentChangedListener>()

    private val tileCache = object : LinkedHashMap<String, IntArray>(TILE_CACHE_MAX_ENTRIES, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, IntArray>?): Boolean {
            return size > TILE_CACHE_MAX_ENTRIES
        }
    }

    /**
     * Mounts `zimFile` (preserving any already-mounted archives) and automatically discovers
     * sibling `nosignal_terrain_uhd_*.zim` overlays in the same directory so UHD z16–z17 packs
     * layer transparently over base state packs.
     */
    fun loadArchive(zimFile: File) {
        if (!zimFile.isFile) return
        val toMount = LinkedHashSet<File>()
        toMount.add(zimFile)
        zimFile.parentFile?.listFiles()?.forEach { sibling ->
            if (sibling.isFile && TerrainElevationResolver.isUhdOverlayFileName(sibling.name)) {
                toMount.add(sibling)
            }
        }
        mountArchives(toMount)
    }

    fun mountArchive(zimFile: File) {
        mountArchives(listOf(zimFile))
    }

    fun mountArchives(zimFiles: Collection<File>) {
        var changed = false
        val seenCanonical = HashSet<String>()
        val toDispose = mutableListOf<Archive>()

        for (zimFile in zimFiles) {
            if (!zimFile.isFile) continue
            val canonical = try {
                zimFile.canonicalPath
            } catch (_: Exception) {
                zimFile.absolutePath
            }
            if (!seenCanonical.add(canonical)) continue
            try {
                val nextArchive = Archive(zimFile.absolutePath)
                val mapConfigJson = readMapConfigJson(nextArchive)
                val metadata = TerrainElevationResolver.parseMapConfigJson(
                    jsonText = mapConfigJson,
                    archiveId = canonical,
                    fileName = zimFile.name,
                    mountOrder = mountCounter.incrementAndGet()
                )
                val mounted = MountedArchive(
                    canonicalPath = canonical,
                    archive = nextArchive,
                    metadata = metadata
                )
                val previous = archiveLock.write {
                    mountedByPath.put(canonical, mounted)
                }
                previous?.archive?.let { toDispose.add(it) }
                changed = true
            } catch (ex: Exception) {
                Log.e(TAG, "Unable to mount ZIM elevation source: ${zimFile.absolutePath}", ex)
            }
        }

        // Safe to dispose replaced archives after releasing write lock
        for (old in toDispose) {
            old.dispose()
        }

        if (changed) {
            synchronized(tileCache) {
                tileCache.clear()
            }
            notifyContentChanged()
        }
    }

    fun unmountArchive(zimFile: File) {
        val canonical = try {
            zimFile.canonicalPath
        } catch (_: Exception) {
            zimFile.absolutePath
        }
        val removed = archiveLock.write {
            mountedByPath.remove(canonical)
        }
        if (removed != null) {
            removed.archive.dispose()
            synchronized(tileCache) {
                tileCache.clear()
            }
            notifyContentChanged()
        }
    }

    fun getMountedArchiveMetadata(): List<TerrainArchiveMetadata> {
        return archiveLock.read {
            mountedByPath.values.map { it.metadata }
        }
    }

    fun close() {
        val toDispose = archiveLock.write {
            val list = mountedByPath.values.map { it.archive }
            mountedByPath.clear()
            list
        }
        for (archive in toDispose) {
            archive.dispose()
        }
        synchronized(tileCache) {
            tileCache.clear()
        }
    }

    override fun getName(): String = SOURCE_NAME

    override fun getBounds(): Envelope {
        val union = TerrainElevationResolver.computeUnionBounds(getMountedArchiveMetadata())
        return if (union != null) {
            Envelope(union.west, union.south, Double.NaN, union.east, union.north, Double.NaN)
        } else {
            Envelope(-180.0, -85.0511, Double.NaN, 180.0, 85.0511, Double.NaN)
        }
    }

    override fun addOnContentChangedListener(listener: OnContentChangedListener) {
        listeners.add(listener)
    }

    override fun removeOnContentChangedListener(listener: OnContentChangedListener) {
        listeners.remove(listener)
    }

    /**
     * Supplies real [ElevationChunk] entries to ATAK's `ElevationManager` covering each mounted
     * `.zim` archive footprint that intersects `params.spatialFilter`.
     */
    override fun query(params: QueryParameters?): Cursor {
        val metadataSnapshot = getMountedArchiveMetadata()
        if (metadataSnapshot.isEmpty()) return Cursor.EMPTY

        val filterEnv = params?.spatialFilter?.envelope
        val matchingChunks = ArrayList<ElevationChunk>(metadataSnapshot.size)

        for (meta in metadataSnapshot) {
            val bbox = meta.uhdBounds ?: meta.bounds ?: meta.boxes.firstOrNull()
                ?: GeoBBox(-180.0, -85.0511, 180.0, 85.0511)
            if (filterEnv != null && !intersects(bbox, filterEnv)) {
                continue
            }
            val resolutionM = if (meta.hasLidar) UHD_RESOLUTION_M else BASE_RESOLUTION_M
            val ring = LineString(2).apply {
                addPoint(bbox.west, bbox.south)
                addPoint(bbox.east, bbox.south)
                addPoint(bbox.east, bbox.north)
                addPoint(bbox.west, bbox.north)
                addPoint(bbox.west, bbox.south)
            }
            val footprint = Polygon(ring)
            val chunk = ElevationChunk.Factory.create(
                CHUNK_TYPE,
                meta.archiveId,
                ElevationData.MODEL_TERRAIN,
                resolutionM,
                footprint,
                Double.NaN,
                Double.NaN,
                true,
                TerrainRgbSampler(this)
            )
            matchingChunks.add(chunk)
        }

        if (matchingChunks.isEmpty()) return Cursor.EMPTY
        return TerraZimElevationCursor(matchingChunks)
    }

    /**
     * Samples Terrain-RGB orthometric height in meters (MSL) at `(lat, lon)`.
     */
    fun sampleElevationMeters(lat: Double, lon: Double): Double? {
        return sampleElevation(lat, lon)?.elevationMeters
    }

    /**
     * Samples Terrain-RGB height and converts orthometric MSL to WGS84 HAE via [EGM96.getHAE]
     * for ATAK `ElevationManager` / `ElevationChunk` consumers.
     */
    fun sampleElevationHaeMeters(lat: Double, lon: Double): Double {
        val msl = sampleElevationMeters(lat, lon) ?: return Double.NaN
        return try {
            EGM96.getHAE(lat, lon, msl)
        } catch (_: Exception) {
            msl
        }
    }

    /**
     * Samples Terrain-RGB elevation and returns provenance (`zoom`, `archiveId`, `layer`, `entryPath`).
     * Holds the archive read lock for the duration of the ZIM tile read to prevent JNI UAF races.
     */
    fun sampleElevation(lat: Double, lon: Double): ElevationSample? {
        return archiveLock.read {
            if (mountedByPath.isEmpty()) return@read null
            val archivesById = HashMap<String, Archive>(mountedByPath.size)
            val metadataList = ArrayList<TerrainArchiveMetadata>(mountedByPath.size)
            for (item in mountedByPath.values) {
                archivesById[item.metadata.archiveId] = item.archive
                metadataList.add(item.metadata)
            }
            TerrainElevationResolver.sampleElevation(
                archives = metadataList,
                lat = lat,
                lon = lon,
                tileProvider = TilePixelProvider { archiveId, entryPath ->
                    val archive = archivesById[archiveId] ?: return@TilePixelProvider null
                    loadTilePixels(archiveId, archive, entryPath)
                }
            )
        }
    }

    internal fun decodeTerrainRgbArgb(argb: Int): Double {
        return TerrainElevationResolver.decodeTerrainRgbArgb(argb)
    }

    private fun intersects(bbox: GeoBBox, env: Envelope): Boolean {
        return bbox.east >= env.minX && bbox.west <= env.maxX &&
            bbox.north >= env.minY && bbox.south <= env.maxY
    }

    private fun readMapConfigJson(archive: Archive): String? {
        return try {
            var entry = archive.getEntryByPath(MAP_CONFIG_PATH)
            if (entry.isRedirect) {
                entry = entry.redirectEntry
            }
            val blob = entry.getItem(true).data
            val bytes = try {
                blob.data.copyOf()
            } finally {
                blob.dispose()
            }
            String(bytes, Charsets.UTF_8)
        } catch (_: Exception) {
            null
        }
    }

    private fun loadTilePixels(archiveId: String, archive: Archive, entryPath: String): IntArray? {
        val cacheKey = "$archiveId:$entryPath"
        synchronized(tileCache) {
            tileCache[cacheKey]?.let { cached ->
                return if (cached === MISSING_TILE) null else cached
            }
        }
        return try {
            var entry = archive.getEntryByPath(entryPath)
            if (entry.isRedirect) {
                entry = entry.redirectEntry
            }
            val blob = entry.getItem(true).data
            val bytes = try {
                blob.data.copyOf()
            } finally {
                blob.dispose()
            }
            val decodeOpts = BitmapFactory.Options().apply {
                inPreferredConfig = Bitmap.Config.ARGB_8888
                inPremultiplied = false
            }
            val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size, decodeOpts) ?: run {
                cacheTilePixels(cacheKey, MISSING_TILE)
                return null
            }
            try {
                if (bmp.width != TILE_SIZE || bmp.height != TILE_SIZE) {
                    Log.w(TAG, "Unexpected Terrain-RGB tile dimensions ${bmp.width}x${bmp.height} for $entryPath")
                    cacheTilePixels(cacheKey, MISSING_TILE)
                    return null
                }
                val pixels = IntArray(TILE_SIZE * TILE_SIZE)
                bmp.getPixels(pixels, 0, TILE_SIZE, 0, 0, TILE_SIZE, TILE_SIZE)
                cacheTilePixels(cacheKey, pixels)
                pixels
            } finally {
                bmp.recycle()
            }
        } catch (_: Exception) {
            cacheTilePixels(cacheKey, MISSING_TILE)
            null
        }
    }

    private fun cacheTilePixels(cacheKey: String, pixels: IntArray) {
        synchronized(tileCache) {
            tileCache[cacheKey] = pixels
        }
    }

    private fun notifyContentChanged() {
        for (listener in listeners) {
            listener.onContentChanged(this)
        }
    }

    private class TerrainRgbSampler(
        private val source: TerraZimElevationSource
    ) : ElevationChunk.Factory.Sampler() {
        override fun sample(latitude: Double, longitude: Double): Double {
            return source.sampleElevationHaeMeters(latitude, longitude)
        }

        override fun dispose() = Unit
    }

    private class TerraZimElevationCursor(
        private val chunks: List<ElevationChunk>
    ) : Cursor {
        private var index = -1
        private var closed = false

        override fun moveToNext(): Boolean {
            if (closed) return false
            index++
            return index < chunks.size
        }

        override fun close() {
            closed = true
        }

        override fun isClosed(): Boolean = closed

        override fun get(): ElevationChunk = chunks[index]

        override fun getResolution(): Double = chunks[index].resolution

        override fun isAuthoritative(): Boolean = chunks[index].isAuthoritative

        override fun getCE(): Double = chunks[index].ce

        override fun getLE(): Double = chunks[index].le

        override fun getUri(): String = chunks[index].uri

        override fun getType(): String = chunks[index].type

        override fun getBounds(): com.atakmap.map.layer.feature.geometry.Geometry = chunks[index].bounds

        override fun getFlags(): Int = chunks[index].flags
    }
}
