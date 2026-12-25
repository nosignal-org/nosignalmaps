package com.terrazim.atak

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Build
import android.os.Environment
import android.os.FileObserver
import android.os.StatFs
import com.atakmap.android.ipc.AtakBroadcast
import com.atakmap.coremap.filesystem.FileSystemUtils
import com.atakmap.coremap.log.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import java.io.BufferedInputStream
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.zip.ZipInputStream

/**
 * Watches ATAK's Data Package directory (`/atak/tools/datapackage/` including `files/`,
 * `incoming/`, and `transfer/` subdirectories) and ATAK Import Manager broadcasts for TAK Server
 * Mission `.zip` Data Packages containing `*.zim` archives.
 *
 * Also provides a pre-mission `POST /api/mission/slice` client so field leads on Wi-Fi or
 * Starlink staging can request an AOI-bounded Data Package directly from the TerraZIM Mission
 * Slicer appliance without waiting for a manual desktop build.
 */
class MissionPackageZimListener(
    private val pluginContext: Context,
    private val onZimDiscovered: (File) -> Unit
) {

    companion object {
        private const val TAG = "MissionPackageZim"
        const val ACTION_IMPORT_COMPLETE = "com.atakmap.android.importexport.IMPORT_COMPLETE"
        const val ACTION_MISSION_PACKAGE_RECEIVED = "com.atakmap.android.missionpackage.PACKAGE_RECEIVED"
        const val MIN_SLICE_ZOOM = 8
        const val MAX_SLICE_ZOOM = 17
        const val DEFAULT_MAX_ZOOM = 17
        private const val ATAK_DATAPACKAGE_REL = "tools/datapackage"
        private const val ATAK_TERRAZIM_REL = "terrazim"
        private const val LEGACY_DATAPACKAGE_REL = "atak/tools/datapackage"
        private const val LEGACY_TERRAZIM_REL = "atak/terrazim"
        private const val MAX_SCAN_DEPTH = 3
        private val DATAPACKAGE_SUBDIRS = listOf("files", "incoming", "transfer")

        fun isUhdOverlayFile(file: File): Boolean {
            return AtakArchiveCatalog.isDataOnlyUhdFileName(file.name)
        }

        internal fun sanitizeZipEntryFileName(rawEntryName: String): String? {
            return AtakSecurityGuard.sanitizeZipEntryFileName(rawEntryName)
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val observers = ConcurrentHashMap<String, FileObserver>()
    private val processedFingerprints = ConcurrentHashMap<String, String>()
    private val inFlightZips = ConcurrentHashMap.newKeySet<String>()

    private val importReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val path = intent.getStringExtra("filepath")
                ?: intent.getStringExtra("path")
                ?: return
            handleDiscoveredPath(File(path))
        }
    }

    fun register(hostContext: Context) {
        val filter = AtakBroadcast.DocumentedIntentFilter().apply {
            addAction(ACTION_IMPORT_COMPLETE, "ATAK import completed for .zip/.zim mission package")
            addAction(ACTION_MISSION_PACKAGE_RECEIVED, "TAK Server mission package received")
        }
        AtakBroadcast.getInstance().registerReceiver(importReceiver, filter)

        val pkgDir = getDataPackageDir()
        if (!pkgDir.exists()) {
            pkgDir.mkdirs()
        }
        watchDirectoryTree(pkgDir)
    }

    fun unregister(hostContext: Context) {
        try {
            AtakBroadcast.getInstance().unregisterReceiver(importReceiver)
        } catch (_: Exception) {
        }
        for (obs in observers.values) {
            try {
                obs.stopWatching()
            } catch (_: Exception) {
            }
        }
        observers.clear()
        inFlightZips.clear()
        scope.cancel()
    }

    fun getDataPackageDir(): File {
        return try {
            FileSystemUtils.getItem(ATAK_DATAPACKAGE_REL)
        } catch (_: Throwable) {
            File(Environment.getExternalStorageDirectory(), LEGACY_DATAPACKAGE_REL)
        }
    }

    fun getTerraZimStorageDir(): File {
        val dir = try {
            FileSystemUtils.getItem(ATAK_TERRAZIM_REL)
        } catch (_: Throwable) {
            File(Environment.getExternalStorageDirectory(), LEGACY_TERRAZIM_REL)
        }
        return dir.apply { mkdirs() }
    }

    fun scanExistingMissionZims(): List<File> {
        val byCanonicalPath = LinkedHashMap<String, File>()
        listOf(getTerraZimStorageDir(), getDataPackageDir()).forEach { rootDir ->
            collectMatchingFiles(rootDir, MAX_SCAN_DEPTH) { it.extension.equals("zim", ignoreCase = true) }
                .forEach { file ->
                    byCanonicalPath.putIfAbsent(canonicalKey(file), file)
                }
        }
        return byCanonicalPath.values.sortedByDescending { it.lastModified() }
    }

    /**
     * Discovers sibling `nosignal_terrain_uhd_*.zim` UHD 1m LiDAR overlay archives alongside
     * `zimFile` and recursively inside ATAK's TerraZIM / Data Package directories.
     */
    fun findSiblingUhdArchives(zimFile: File): List<File> {
        val byCanonicalPath = LinkedHashMap<String, File>()
        val searchDirs = listOfNotNull(
            zimFile.parentFile,
            getTerraZimStorageDir(),
            getDataPackageDir()
        )
        for (dir in searchDirs) {
            collectMatchingFiles(dir, MAX_SCAN_DEPTH) { isUhdOverlayFile(it) }.forEach { file ->
                byCanonicalPath.putIfAbsent(canonicalKey(file), file)
            }
        }
        return byCanonicalPath.values.toList()
    }

    /**
     * Atomically extracts `*.zim` entries from a TAK Data Package `.zip` using `.tmp` -> rename
     * (avoiding `SIGBUS` when overwriting an already mmap'd `libzim` archive) with deduplication
     * and Zip-Slip path sanitization, then notifies `TerraZimMapComponent` via [onZimDiscovered].
     */
    fun extractZimsFromDataPackage(zipFile: File): List<File> {
        if (!zipFile.isFile) return emptyList()
        val zipKey = canonicalKey(zipFile)
        val fingerprint = "${zipFile.length()}:${zipFile.lastModified()}"
        if (processedFingerprints[zipKey] == fingerprint) {
            return emptyList()
        }
        if (!inFlightZips.add(zipKey)) {
            return emptyList()
        }

        val extracted = mutableListOf<File>()
        val staged = mutableListOf<Pair<File, File>>()
        val destDir = getTerraZimStorageDir()
        var entryCount = 0
        var totalExtractedBytes = 0L

        try {
            ZipInputStream(BufferedInputStream(zipFile.inputStream())).use { zis ->
                var entry = zis.nextEntry
                while (entry != null) {
                    entryCount += 1
                    if (entryCount > AtakSecurityGuard.MAX_ZIP_ENTRIES) {
                        throw ZipSecurityException(
                            "Data Package ${zipFile.name} exceeded max entry cap (${AtakSecurityGuard.MAX_ZIP_ENTRIES})"
                        )
                    }
                    if (!AtakSecurityGuard.isSafeZipEntryPath(entry.name)) {
                        throw ZipSecurityException("Blocked Zip-Slip entry path: ${entry.name}")
                    }
                    if (!entry.isDirectory && entry.name.endsWith(".zim", ignoreCase = true)) {
                        val safeName = sanitizeZipEntryFileName(entry.name)
                            ?: throw ZipSecurityException("Rejected unsafe .zim entry name: ${entry.name}")
                        val outFile = AtakSecurityGuard.resolveSafeChildFile(destDir, safeName)
                            ?: throw ZipSecurityException("Blocked Zip-Slip target outside destination: ${entry.name}")

                        val declaredSize = entry.size
                        if (declaredSize > AtakSecurityGuard.MAX_SINGLE_ZIM_BYTES ||
                            (declaredSize > 0L && totalExtractedBytes + declaredSize > AtakSecurityGuard.MAX_TOTAL_EXTRACTED_BYTES)
                        ) {
                            throw ZipSecurityException(
                                "ZIP entry ${entry.name} declared size ($declaredSize bytes) exceeds safety cap"
                            )
                        }

                        val remainingTotal = (AtakSecurityGuard.MAX_TOTAL_EXTRACTED_BYTES - totalExtractedBytes)
                            .coerceAtLeast(0L)
                        val entryCap = minOf(AtakSecurityGuard.MAX_SINGLE_ZIM_BYTES, remainingTotal)
                        val tmpFile = File(destDir, ".${safeName}.${UUID.randomUUID()}.tmp")
                        staged.add(tmpFile to outFile)
                        val written = FileOutputStream(tmpFile).use { fos ->
                            val count = AtakSecurityGuard.copyBounded(zis, fos, entryCap)
                            fos.fd.sync()
                            count
                        }
                        totalExtractedBytes += written
                    }
                    zis.closeEntry()
                    entry = zis.nextEntry
                }
            }
            for ((tmpFile, outFile) in staged) {
                if (!tmpFile.renameTo(outFile)) {
                    // Fallback atomic swap if target exists on strict filesystems
                    outFile.delete()
                    if (!tmpFile.renameTo(outFile)) {
                        error("Atomic rename failed for ${outFile.name}")
                    }
                }
                extracted.add(outFile)
            }
            // Activate base/viewer archives before data-only UHD overlays so the viewer
            // loads index.html from the primary pack and mounts UHD overlays alongside it.
            // Route strictly through onZimDiscovered -> TerraZimMapComponent without double-broadcasting.
            val ordered = extracted.sortedBy { if (isUhdOverlayFile(it)) 1 else 0 }
            for (outFile in ordered) {
                onZimDiscovered(outFile)
            }
            processedFingerprints[zipKey] = fingerprint
        } catch (ex: ZipSecurityException) {
            for ((tmpFile, _) in staged) {
                tmpFile.delete()
            }
            Log.w(TAG, "Rejected unsafe Data Package ${zipFile.name}: ${ex.message}")
            extracted.clear()
        } catch (ex: Exception) {
            for ((tmpFile, _) in staged) {
                tmpFile.delete()
            }
            Log.e(TAG, "Failed extracting .zim from Data Package ${zipFile.name}", ex)
        } finally {
            inFlightZips.remove(zipKey)
        }
        return extracted
    }

    fun probeStorageSnapshot(): PreflightStorageSnapshot {
        return try {
            val dir = getTerraZimStorageDir()
            val stat = StatFs(dir.absolutePath)
            PreflightStorageSnapshot(
                availableBytes = stat.availableBytes,
                totalBytes = stat.totalBytes,
                isFat32 = false,
                volumeLabel = "ATAK Storage"
            )
        } catch (ex: Exception) {
            Log.w(TAG, "StatFs storage probe failed; using conservative fallback", ex)
            PreflightStorageSnapshot(availableBytes = 0L, totalBytes = 0L, isFat32 = false, volumeLabel = "ATAK Storage")
        }
    }

    fun probeNetworkSnapshot(slicerBaseUrl: String): PreflightNetworkSnapshot {
        val isLan = PreflightGuard.isLanUrl(slicerBaseUrl)
        return try {
            val cm = pluginContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
                ?: return PreflightNetworkSnapshot(
                    connectionType = "unknown",
                    isMetered = false,
                    isConstrained = false,
                    isLanTarget = isLan
                )
            val active = cm.activeNetwork
            val caps = active?.let { cm.getNetworkCapabilities(it) }
            val connected = active != null && caps != null &&
                caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            val connectionType = when {
                !connected -> "none"
                caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true -> "wifi"
                caps?.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) == true -> "ethernet"
                caps?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) == true -> "cellular"
                else -> "unknown"
            }
            val notMetered = caps?.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED) == true
            val isMetered = connected && (!notMetered || cm.isActiveNetworkMetered || connectionType == "cellular")
            val isConstrained = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                cm.restrictBackgroundStatus == ConnectivityManager.RESTRICT_BACKGROUND_STATUS_ENABLED
            } else {
                false
            }
            PreflightNetworkSnapshot(
                connectionType = connectionType,
                isMetered = isMetered,
                isConstrained = isConstrained,
                isLanTarget = isLan
            )
        } catch (ex: Exception) {
            Log.w(TAG, "ConnectivityManager probe failed", ex)
            PreflightNetworkSnapshot(
                connectionType = "unknown",
                isMetered = false,
                isConstrained = false,
                isLanTarget = isLan
            )
        }
    }

    /**
     * Dry-run `POST /api/mission/estimate` + local `StatFs` capacity + `ConnectivityManager`
     * metered cellular check before committing to a Mission Data Package download.
     */
    fun estimateMissionSlice(
        slicerBaseUrl: String,
        bbox: DoubleArray,
        areaMode: String = "current_view",
        layers: List<PreflightLayerSpec>? = null,
        maxZoom: Int = DEFAULT_MAX_ZOOM,
        allowMeteredOverride: Boolean = false
    ): Pair<PreflightEstimateResult, PreflightVerdict> {
        if (!AtakSecurityGuard.isAllowedSlicerBaseUrl(slicerBaseUrl)) {
            error("Rejected non-HTTPS / non-loopback Mission Slicer URL: $slicerBaseUrl")
        }
        val requestedMaxZoom = maxZoom.coerceIn(MIN_SLICE_ZOOM, MAX_SLICE_ZOOM)
        val url = URL("${slicerBaseUrl.trimEnd('/')}/api/mission/estimate")
        val conn = (url.openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            doOutput = true
            instanceFollowRedirects = false
            connectTimeout = 10_000
            readTimeout = 30_000
            setRequestProperty("Content-Type", "application/json")
            setRequestProperty("Accept", "application/json")
        }
        try {
            val payload = PreflightGuard.buildEstimateRequestJson(
                areaMode = areaMode,
                bbox = bbox,
                layers = layers,
                maxZoom = requestedMaxZoom,
                includeMbtiles = true
            )
            conn.outputStream.use { os ->
                os.write(payload.toString().toByteArray(Charsets.UTF_8))
            }
            val status = conn.responseCode
            if (status !in 200..299) {
                error("Mission estimate returned HTTP $status")
            }
            val raw = conn.inputStream.use { input ->
                AtakSecurityGuard.readBoundedUtf8(input, AtakSecurityGuard.MAX_ESTIMATE_RESPONSE_BYTES)
            }
            val estimate = PreflightGuard.parseEstimateResponseJson(raw)
            val verdict = PreflightGuard.evaluate(
                estimate = estimate,
                storage = probeStorageSnapshot(),
                network = probeNetworkSnapshot(slicerBaseUrl),
                allowMeteredOverride = allowMeteredOverride
            )
            return estimate to verdict
        } finally {
            conn.disconnect()
        }
    }

    /**
     * Pre-mission downloader calling TerraZIM Mission Slicer `POST /api/mission/slice` with a
     * GeoJSON bounding box or polygon, optional Layer Store `layers` + `area_mode`, running
     * `PreflightGuard` (`POST /api/mission/estimate` + `StatFs` + `ConnectivityManager` metered
     * cellular guardrails), atomically writing the returned Data Package `.zip`
     * (containing `.mbtiles` + `.kml` + `.zim`), and unpacking the `.zim` for offline ATAK 3D/LOS use.
     */
    fun requestMissionSlice(
        slicerBaseUrl: String,
        missionName: String,
        bbox: DoubleArray,
        maxZoom: Int = DEFAULT_MAX_ZOOM,
        layers: List<PreflightLayerSpec>? = null,
        areaMode: String = "current_view",
        allowMeteredOverride: Boolean = false,
        runPreflight: Boolean = true,
        onComplete: (Result<File>) -> Unit
    ) {
        scope.launch {
            val result = runCatching {
                val requestedMaxZoom = maxZoom.coerceIn(MIN_SLICE_ZOOM, MAX_SLICE_ZOOM)
                if (runPreflight) {
                    val (_, verdict) = estimateMissionSlice(
                        slicerBaseUrl = slicerBaseUrl,
                        bbox = bbox,
                        areaMode = areaMode,
                        layers = layers,
                        maxZoom = requestedMaxZoom,
                        allowMeteredOverride = allowMeteredOverride
                    )
                    if (!verdict.canProceedImmediately) {
                        val detail = verdict.reasons.joinToString("; ")
                            .ifBlank { "Blocked by preflight (${verdict.capacityStatus}, ${verdict.cellularTier})" }
                        error("Preflight blocked mission download: $detail")
                    }
                    if (verdict.capacityStatus == CapacityStatus.LOW_SPACE_WARNING ||
                        verdict.cellularTier == CellularTier.TIER_1_SOFT_CAUTION
                    ) {
                        Log.w(TAG, "Preflight advisory: ${verdict.reasons.joinToString("; ")}")
                    }
                }

                if (!AtakSecurityGuard.isAllowedSlicerBaseUrl(slicerBaseUrl)) {
                    error("Rejected non-HTTPS / non-loopback Mission Slicer URL: $slicerBaseUrl")
                }
                val url = URL("${slicerBaseUrl.trimEnd('/')}/api/mission/slice")
                val conn = (url.openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"
                    doOutput = true
                    instanceFollowRedirects = false
                    connectTimeout = 15_000
                    readTimeout = 300_000
                    setRequestProperty("Content-Type", "application/json")
                    setRequestProperty("Accept", "application/zip")
                }

                try {
                    val payload = PreflightGuard.buildSliceRequestJson(
                        missionName = missionName,
                        areaMode = areaMode,
                        bbox = bbox,
                        layers = layers,
                        maxZoom = requestedMaxZoom,
                        includeZim = true,
                        includeMbtiles = true
                    )

                    conn.outputStream.use { os ->
                        os.write(payload.toString().toByteArray(Charsets.UTF_8))
                    }

                    val status = conn.responseCode
                    if (status !in 200..299) {
                        error("Mission Slicer returned HTTP $status")
                    }

                    val safeMission = missionName.replace(Regex("[^A-Za-z0-9._-]"), "_")
                    val pkgDir = getDataPackageDir().apply { mkdirs() }
                    val tmpZip = File(pkgDir, ".${safeMission}.${UUID.randomUUID()}.zip.tmp")
                    val outZip = File(pkgDir, "$safeMission.zip")

                    try {
                        conn.inputStream.use { input ->
                            FileOutputStream(tmpZip).use { output ->
                                AtakSecurityGuard.copyBounded(
                                    input,
                                    output,
                                    AtakSecurityGuard.MAX_MISSION_ZIP_DOWNLOAD_BYTES
                                )
                                output.fd.sync()
                            }
                        }
                        if (!tmpZip.renameTo(outZip)) {
                            outZip.delete()
                            if (!tmpZip.renameTo(outZip)) {
                                error("Atomic rename failed for mission zip ${outZip.name}")
                            }
                        }
                    } catch (ioEx: Exception) {
                        tmpZip.delete()
                        throw ioEx
                    }

                    extractZimsFromDataPackage(outZip)
                    outZip
                } finally {
                    conn.disconnect()
                }
            }
            onComplete(result)
        }
    }

    private fun handleDiscoveredPath(target: File) {
        if (!target.isFile || target.name.endsWith(".tmp", ignoreCase = true)) return
        when {
            target.extension.equals("zip", ignoreCase = true) -> {
                scope.launch { extractZimsFromDataPackage(target) }
            }
            target.extension.equals("zim", ignoreCase = true) -> {
                val key = canonicalKey(target)
                val fp = "${target.length()}:${target.lastModified()}"
                if (processedFingerprints.put(key, fp) != fp) {
                    onZimDiscovered(target)
                }
            }
        }
    }

    private fun watchDirectoryTree(rootDir: File, depthRemaining: Int = MAX_SCAN_DEPTH) {
        if (!rootDir.isDirectory || depthRemaining < 0) return
        watchSingleDirectory(rootDir, depthRemaining)
        if (depthRemaining == 0) return
        val seen = HashSet<String>()
        for (sub in DATAPACKAGE_SUBDIRS) {
            val subDir = File(rootDir, sub)
            if (subDir.isDirectory && seen.add(canonicalKey(subDir))) {
                watchDirectoryTree(subDir, depthRemaining - 1)
            }
        }
        rootDir.listFiles()?.filter { it.isDirectory }?.forEach { child ->
            if (seen.add(canonicalKey(child))) {
                watchDirectoryTree(child, depthRemaining - 1)
            }
        }
    }

    private fun watchSingleDirectory(dir: File, depthRemaining: Int = MAX_SCAN_DEPTH) {
        val key = canonicalKey(dir)
        if (observers.containsKey(key) || !dir.isDirectory) return
        val mask = FileObserver.CLOSE_WRITE or FileObserver.MOVED_TO or FileObserver.CREATE
        val observer = createFileObserver(dir, mask) { event, relPath ->
            val rel = relPath ?: return@createFileObserver
            val target = File(dir, rel)
            if ((event and FileObserver.CREATE) != 0 && target.isDirectory && depthRemaining > 0) {
                // ATAK extracts TAK Server packages to datapackage/files/<manifest-uid>/*.zim;
                // watch the new subdir recursively AND scan immediately for files written before watch attached.
                watchDirectoryTree(target, depthRemaining - 1)
                collectMatchingFiles(target, depthRemaining - 1) {
                    it.extension.equals("zim", ignoreCase = true) ||
                        it.extension.equals("zip", ignoreCase = true)
                }.forEach { handleDiscoveredPath(it) }
                return@createFileObserver
            }
            if ((event and (FileObserver.CLOSE_WRITE or FileObserver.MOVED_TO)) != 0) {
                handleDiscoveredPath(target)
            }
        }
        if (observers.putIfAbsent(key, observer) == null) {
            observer.startWatching()
        }
    }

    private fun createFileObserver(
        dir: File,
        mask: Int,
        callback: (event: Int, path: String?) -> Unit
    ): FileObserver {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            object : FileObserver(dir, mask) {
                override fun onEvent(event: Int, path: String?) = callback(event, path)
            }
        } else {
            @Suppress("DEPRECATION")
            object : FileObserver(dir.path, mask) {
                override fun onEvent(event: Int, path: String?) = callback(event, path)
            }
        }
    }

    private fun collectMatchingFiles(
        dir: File,
        depthRemaining: Int,
        predicate: (File) -> Boolean
    ): List<File> {
        if (!dir.isDirectory || depthRemaining < 0) return emptyList()
        val out = mutableListOf<File>()
        dir.listFiles()?.forEach { child ->
            if (child.isFile && predicate(child)) {
                out.add(child)
            } else if (child.isDirectory && depthRemaining > 0) {
                out.addAll(collectMatchingFiles(child, depthRemaining - 1, predicate))
            }
        }
        return out
    }

    private fun canonicalKey(file: File): String {
        return try {
            file.canonicalPath
        } catch (_: Exception) {
            file.absolutePath
        }
    }
}
