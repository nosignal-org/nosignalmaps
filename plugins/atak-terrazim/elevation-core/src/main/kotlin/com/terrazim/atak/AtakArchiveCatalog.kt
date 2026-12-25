package com.terrazim.atak

import org.json.JSONArray
import org.json.JSONObject
import java.net.URLDecoder

/**
 * Lightweight descriptor for a mounted `.zim` archive exposed via the ATAK WebView's
 * virtual `/api/catalog.json` and `/content/<archiveId>/...` endpoints.
 */
data class AtakCatalogEntry(
    val archiveId: String,
    val fileName: String,
    val sizeBytes: Long = 0L,
    val isUhdOverlay: Boolean = false,
    val isMarineUhdOverlay: Boolean = false,
    val dataOnly: Boolean = false,
    val bounds: GeoBBox? = null,
    val uhdCoverageBoxes: List<GeoBBox> = emptyList()
)

/**
 * Pure-Kotlin helpers for ATAK multi-archive ZIM catalog serving and UHD viewer guards.
 * Kept in `elevation-core` so JVM unit tests verify behavior without Android SDK stubs.
 */
object AtakArchiveCatalog {

    private val NON_ID_CHARS = Regex("[^A-Za-z0-9._-]+")
    private val MARINE_UHD_REGEX = Regex(
        "^(?:marinezim_s102_uhd_|nosignal_marine_(?:s102|bathy)_uhd_)",
        RegexOption.IGNORE_CASE
    )

    fun sanitizeArchiveId(fileName: String): String {
        val stem = fileName
            .substringAfterLast('/')
            .substringAfterLast('\\')
            .replace(Regex("\\.zim$", RegexOption.IGNORE_CASE), "")
        val cleaned = stem.replace(NON_ID_CHARS, "_").trim('_')
        return cleaned.ifEmpty { "archive" }
    }

    fun isMarineUhdFileName(fileName: String): Boolean {
        val base = fileName.substringAfterLast('/').substringAfterLast('\\')
        return MARINE_UHD_REGEX.containsMatchIn(base)
    }

    fun isDataOnlyUhdFileName(fileName: String): Boolean {
        return TerrainElevationResolver.isUhdOverlayFileName(fileName) || isMarineUhdFileName(fileName)
    }

    /**
     * Prevents a data-only UHD overlay `.zim` (which ships no `index.html`) from clobbering
     * an already-loaded viewer archive when a Mission Data Package broadcasts `ACTION_ZIM_LOADED`.
     */
    fun shouldReplaceViewerArchive(
        fileName: String,
        hasActiveViewer: Boolean,
        isDataOnly: Boolean = false
    ): Boolean {
        if (!hasActiveViewer) return true
        return !(isDataOnly || isDataOnlyUhdFileName(fileName))
    }

    /**
     * Parses `content/<archiveId>/<entryPath>` (leading slash already trimmed).
     * Returns `null` if the path is not a `/content/...` route or contains path traversal.
     */
    fun parseContentRequestPath(rawPath: String): Pair<String, String>? {
        val trimmed = rawPath.trimStart('/')
        if (!trimmed.startsWith("content/")) return null
        val rest = trimmed.removePrefix("content/")
        val slashIdx = rest.indexOf('/')
        val rawArchiveId = if (slashIdx >= 0) rest.substring(0, slashIdx) else rest
        val rawEntry = if (slashIdx >= 0) rest.substring(slashIdx + 1) else ""
        if (rawArchiveId.isBlank()) return null

        val archiveId = try {
            URLDecoder.decode(rawArchiveId, "UTF-8")
        } catch (_: Exception) {
            rawArchiveId
        }
        val entryPath = (try {
            URLDecoder.decode(rawEntry, "UTF-8")
        } catch (_: Exception) {
            rawEntry
        }).trimStart('/').ifEmpty { "index.html" }

        if (archiveId.contains("..") || archiveId.contains('/') || entryPath.split('/').any { it == ".." }) {
            return null
        }
        return archiveId to entryPath
    }

    /**
     * Builds the `/api/catalog.json` payload consumed by `viewer/src/tools/catalog_composer.ts`.
     */
    fun buildCatalogJson(entries: List<AtakCatalogEntry>): String {
        val archives = JSONArray()
        for (entry in entries.sortedBy { it.archiveId }) {
            val layerKind = when {
                entry.isMarineUhdOverlay || isMarineUhdFileName(entry.fileName) -> "marine-s102-uhd"
                entry.isUhdOverlay || TerrainElevationResolver.isUhdOverlayFileName(entry.fileName) -> "terrain-uhd"
                else -> "terrazim"
            }
            val obj = JSONObject().apply {
                put("id", entry.archiveId)
                put("filename", entry.fileName)
                put("title", entry.archiveId)
                put("content_base", "/content/${entry.archiveId}/")
                put("size_bytes", entry.sizeBytes)
                put("layer_kind", layerKind)
                put("data_only", entry.dataOnly || entry.isUhdOverlay || entry.isMarineUhdOverlay)
                entry.bounds?.let { b ->
                    put("bounds", JSONArray().apply {
                        put(b.west)
                        put(b.south)
                        put(b.east)
                        put(b.north)
                    })
                }
                if (entry.uhdCoverageBoxes.isNotEmpty()) {
                    put("uhd_coverage_boxes", JSONArray().apply {
                        for (b in entry.uhdCoverageBoxes) {
                            put(JSONArray().apply {
                                put(b.west)
                                put(b.south)
                                put(b.east)
                                put(b.north)
                            })
                        }
                    })
                }
            }
            archives.put(obj)
        }
        return JSONObject().apply {
            put("archives", archives)
        }.toString()
    }
}
