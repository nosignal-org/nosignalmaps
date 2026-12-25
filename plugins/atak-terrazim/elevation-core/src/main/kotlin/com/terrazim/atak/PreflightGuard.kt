package com.terrazim.atak

import org.json.JSONArray
import org.json.JSONObject
import java.net.URI
import kotlin.math.ceil

data class PreflightLayerSpec(
    val id: String,
    val maxZoom: Int? = null,
    val paceRings: List<String>? = null
)

data class PreflightStorageSnapshot(
    val availableBytes: Long,
    val totalBytes: Long,
    val isFat32: Boolean = false,
    val volumeLabel: String = "ATAK Storage"
)

data class PreflightNetworkSnapshot(
    val connectionType: String, // "wifi" | "cellular" | "ethernet" | "none" | "unknown"
    val isMetered: Boolean,
    val isConstrained: Boolean = false,
    val isLanTarget: Boolean = false
)

data class PreflightEstimateResult(
    val areaMode: String,
    val areaKm2: Double,
    val totalBytes: Long,
    val estimatedZipBytes: Long,
    val maxSingleLayerBytes: Long,
    val dedupSavedBytes: Long,
    val warningCodes: List<String>
)

enum class CapacityStatus {
    OK,
    LOW_SPACE_WARNING,
    HARD_BLOCK
}

enum class CellularTier {
    TIER_0_CLEAR,
    TIER_1_SOFT_CAUTION,
    TIER_2_BLOCKING_CONFIRM
}

data class PreflightVerdict(
    val capacityStatus: CapacityStatus,
    val cellularTier: CellularTier,
    val requiredDiskBytes: Long,
    val safeReserveBytes: Long,
    val canProceedImmediately: Boolean,
    val requiresWifiRecommended: Boolean,
    val reasons: List<String>
)

/**
 * Pure-Kotlin preflight guard for ATAK Mission Slicer requests (`POST /api/mission/estimate` +
 * `StatFs` disk capacity + `ConnectivityManager` metered cellular guardrails).
 */
object PreflightGuard {
    const val FAT32_MAX_SINGLE_FILE_BYTES: Long = 4_294_967_295L
    const val MIN_SAFE_RESERVE_BYTES: Long = 500L * 1024L * 1024L
    const val MAX_SAFE_RESERVE_BYTES: Long = 2L * 1024L * 1024L * 1024L
    const val HARD_FLOOR_BYTES: Long = 200L * 1024L * 1024L

    const val CELLULAR_SOFT_THRESHOLD_BYTES: Long = 50L * 1024L * 1024L
    const val CELLULAR_HARD_THRESHOLD_BYTES: Long = 250L * 1024L * 1024L
    const val CONSTRAINED_THRESHOLD_BYTES: Long = 25L * 1024L * 1024L
    const val WIFI_LARGE_ADVISORY_BYTES: Long = 2L * 1024L * 1024L * 1024L

    fun computeSafeReserveBytes(totalBytes: Long): Long {
        if (totalBytes <= 0L) return MIN_SAFE_RESERVE_BYTES
        return (totalBytes / 10L).coerceIn(MIN_SAFE_RESERVE_BYTES, MAX_SAFE_RESERVE_BYTES)
    }

    fun isLanUrl(urlString: String): Boolean {
        val host = try {
            URI(urlString.trim()).host?.lowercase().orEmpty()
        } catch (_: Exception) {
            ""
        }
        if (host.isEmpty()) return false
        if (host == "localhost" || host == "127.0.0.1" || host == "::1" || host.endsWith(".local")) {
            return true
        }
        if (host.startsWith("10.") || host.startsWith("192.168.")) {
            return true
        }
        if (host.startsWith("172.")) {
            val parts = host.split('.')
            val second = parts.getOrNull(1)?.toIntOrNull()
            if (second != null && second in 16..31) return true
        }
        return false
    }

    fun buildEstimateRequestJson(
        areaMode: String = "current_view",
        bbox: DoubleArray,
        layers: List<PreflightLayerSpec>? = null,
        maxZoom: Int = 17,
        includeMbtiles: Boolean = true
    ): JSONObject {
        val obj = JSONObject().apply {
            put("area_mode", areaMode)
            put("bbox", JSONArray().apply { bbox.forEach { put(it) } })
            put("max_zoom", maxZoom)
            put("include_mbtiles", includeMbtiles)
        }
        if (!layers.isNullOrEmpty()) {
            val arr = JSONArray()
            for (layer in layers) {
                val item = JSONObject().put("id", layer.id)
                layer.maxZoom?.let { item.put("max_zoom", it) }
                if (!layer.paceRings.isNullOrEmpty()) {
                    item.put("pace_rings", JSONArray().apply { layer.paceRings.forEach { put(it) } })
                }
                arr.put(item)
            }
            obj.put("layers", arr)
        }
        return obj
    }

    fun buildSliceRequestJson(
        missionName: String,
        areaMode: String = "current_view",
        bbox: DoubleArray,
        layers: List<PreflightLayerSpec>? = null,
        maxZoom: Int = 17,
        includeZim: Boolean = true,
        includeMbtiles: Boolean = true
    ): JSONObject {
        val obj = JSONObject().apply {
            put("mission_name", missionName)
            put("area_mode", areaMode)
            put("bbox", JSONArray().apply { bbox.forEach { put(it) } })
            put("max_zoom", maxZoom)
            put("include_zim", includeZim)
            put("include_mbtiles", includeMbtiles)
        }
        if (!layers.isNullOrEmpty()) {
            val arr = JSONArray()
            for (layer in layers) {
                val item = JSONObject().put("id", layer.id)
                layer.maxZoom?.let { item.put("max_zoom", it) }
                if (!layer.paceRings.isNullOrEmpty()) {
                    item.put("pace_rings", JSONArray().apply { layer.paceRings.forEach { put(it) } })
                }
                arr.put(item)
            }
            obj.put("layers", arr)
        }
        return obj
    }

    fun parseEstimateResponseJson(rawJson: String): PreflightEstimateResult {
        val obj = JSONObject(rawJson)
        val areaMode = obj.optString("area_mode", "current_view")
        val areaKm2 = obj.optDouble("area_km2", 0.0)
        val totalBytes = obj.optLong("total_bytes", obj.optLong("estimated_zim_bytes", 0L))
        val estimatedZipBytes = obj.optLong("estimated_zip_bytes", totalBytes)
        val maxSingleLayerBytes = obj.optLong("max_single_layer_bytes", totalBytes)
        val dedupSavedBytes = obj.optLong("dedup_saved_bytes", 0L)
        val warnCodes = mutableListOf<String>()
        val rawWarnings = obj.optJSONArray("warnings")
        if (rawWarnings != null) {
            for (i in 0 until rawWarnings.length()) {
                val w = rawWarnings.optJSONObject(i)
                val code = w?.optString("code", "").orEmpty()
                if (code.isNotEmpty()) warnCodes.add(code)
            }
        }
        return PreflightEstimateResult(
            areaMode = areaMode,
            areaKm2 = areaKm2,
            totalBytes = totalBytes,
            estimatedZipBytes = estimatedZipBytes,
            maxSingleLayerBytes = maxSingleLayerBytes,
            dedupSavedBytes = dedupSavedBytes,
            warningCodes = warnCodes
        )
    }

    /**
     * Evaluates capacity (with 2.1x `.zip` unpack headroom + OS reserve + FAT32 4 GiB check)
     * and cellular/metered network guardrails for an ATAK Mission Data Package download.
     */
    fun evaluate(
        estimate: PreflightEstimateResult,
        storage: PreflightStorageSnapshot,
        network: PreflightNetworkSnapshot,
        allowMeteredOverride: Boolean = false
    ): PreflightVerdict {
        val reasons = mutableListOf<String>()
        val downloadBytes = maxOf(estimate.estimatedZipBytes, estimate.totalBytes).coerceAtLeast(0L)
        // Mission .zip requires archive + extracted .zim/.mbtiles headroom (2.1x)
        val requiredDiskBytes = ceil(downloadBytes.toDouble() * 2.10).toLong()
        val safeReserve = computeSafeReserveBytes(storage.totalBytes)

        val fat32Blocked = storage.isFat32 && estimate.maxSingleLayerBytes > FAT32_MAX_SINGLE_FILE_BYTES
        val capacityStatus = when {
            fat32Blocked -> {
                reasons.add("Single layer exceeds FAT32 4 GiB file limit on ${storage.volumeLabel}.")
                CapacityStatus.HARD_BLOCK
            }
            requiredDiskBytes > (storage.availableBytes - HARD_FLOOR_BYTES).coerceAtLeast(0L) -> {
                reasons.add(
                    "Insufficient storage on ${storage.volumeLabel}: need ${requiredDiskBytes / 1_048_576} MiB, " +
                        "only ${storage.availableBytes / 1_048_576} MiB available."
                )
                CapacityStatus.HARD_BLOCK
            }
            requiredDiskBytes > (storage.availableBytes - safeReserve).coerceAtLeast(0L) -> {
                reasons.add("Download dips into device safety reserve on ${storage.volumeLabel}.")
                CapacityStatus.LOW_SPACE_WARNING
            }
            else -> CapacityStatus.OK
        }

        val isMeteredRemote = !network.isLanTarget && (network.isMetered || network.connectionType == "cellular")
        val isConstrainedRemote = !network.isLanTarget && network.isConstrained
        val cellularTier = when {
            network.connectionType == "none" -> {
                reasons.add("No active network connection.")
                CellularTier.TIER_2_BLOCKING_CONFIRM
            }
            (isMeteredRemote && downloadBytes > CELLULAR_HARD_THRESHOLD_BYTES) ||
                (isConstrainedRemote && downloadBytes > CONSTRAINED_THRESHOLD_BYTES) ||
                (!network.isLanTarget && downloadBytes > WIFI_LARGE_ADVISORY_BYTES) -> {
                reasons.add(
                    "Large download (${downloadBytes / 1_048_576} MiB) over ${network.connectionType} " +
                        "(metered=$isMeteredRemote, constrained=$isConstrainedRemote). Wi-Fi recommended."
                )
                CellularTier.TIER_2_BLOCKING_CONFIRM
            }
            isMeteredRemote && downloadBytes >= CELLULAR_SOFT_THRESHOLD_BYTES -> {
                reasons.add(
                    "Metered ${network.connectionType} transfer (${downloadBytes / 1_048_576} MiB). Consider Wi-Fi."
                )
                CellularTier.TIER_1_SOFT_CAUTION
            }
            else -> CellularTier.TIER_0_CLEAR
        }

        val blockedByCapacity = capacityStatus == CapacityStatus.HARD_BLOCK
        val blockedByNetwork = (network.connectionType == "none") ||
            (cellularTier == CellularTier.TIER_2_BLOCKING_CONFIRM && !allowMeteredOverride)
        val requiresWifiRecommended = isMeteredRemote && downloadBytes >= CELLULAR_SOFT_THRESHOLD_BYTES

        return PreflightVerdict(
            capacityStatus = capacityStatus,
            cellularTier = cellularTier,
            requiredDiskBytes = requiredDiskBytes,
            safeReserveBytes = safeReserve,
            canProceedImmediately = !blockedByCapacity && !blockedByNetwork,
            requiresWifiRecommended = requiresWifiRecommended,
            reasons = reasons
        )
    }
}
