package org.nosignalmaps.app

import android.content.Context
import android.os.SystemClock
import android.util.Log
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.Data
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.getcapacitor.JSObject
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URI
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/**
 * WorkManager background downloader for `.zim` archives, Rust BYO-Cloud / PACE range slices,
 * and shared progress/cancel registry for Iroh QUIC P2P mesh blob pulls.
 *
 * - Standardized write target: primary external `getExternalFilesDir(null)/zims`
 *   (`/sdcard/Android/data/org.nosignalmaps.app/files/zims/`), falling back to `filesDir/zims`
 *   only when external storage is unavailable.
 * - Throttles WorkManager `setProgressAsync` to `>= 500ms` or `>= 1 MiB` delta.
 * - Handles HTTP 416 stale `.part` reset automatically and supports Rust `download_http_to_file`
 *   for cleartext LAN/hotspot HTTP downloads without relaxing WebView `network_security_config.xml`.
 */
class ZimDownloadWorker(
    appContext: Context,
    params: WorkerParameters
) : CoroutineWorker(appContext, params) {

    data class DownloadRecord(
        val id: String,
        val filename: String,
        val url: String?,
        val bytesWritten: Long,
        val totalBytes: Long,
        val state: String,
        val localPath: String? = null,
        val error: String? = null,
        val transportPath: String? = null
    ) {
        fun toJSObject(): JSObject = JSObject()
            .put("id", id)
            .put("filename", filename)
            .put("url", url ?: "")
            .put("bytesWritten", bytesWritten)
            .put("totalBytes", totalBytes)
            .put("state", state)
            .apply {
                if (localPath != null) put("localPath", localPath)
                if (error != null) put("error", error)
                if (transportPath != null) put("transportPath", transportPath)
            }
    }

    data class OffPeakQueueItem(
        val id: String,
        val url: String,
        val filename: String,
        val idxUrl: String? = null
    )

    override suspend fun doWork(): Result {
        val mode = inputData.getString(KEY_MODE) ?: MODE_FULL_DOWNLOAD
        if (mode == MODE_OFFPEAK_QUEUE) {
            return runOffPeakQueueWork()
        }

        val id = inputData.getString(KEY_ID) ?: "dl_${System.currentTimeMillis()}"
        val rawFilename = inputData.getString(KEY_FILENAME) ?: "mission.zim"
        val filename = sanitizeFilename(rawFilename)
        val url = inputData.getString(KEY_URL)

        if (SafZimStorageManager.isPersonalTracksFilename(filename)) {
            updateRecord(id, filename, url, 0L, 0L, "failed", error = "Disallowed filename")
            return Result.failure()
        }

        val (outDir, storageOrigin) = SafZimStorageManager.primaryZimsDir(applicationContext)
        val finalFile = File(outDir, filename)

        return if (mode == MODE_RANGE_SLICE) {
            runRangeSliceWork(id, filename, url, finalFile, storageOrigin)
        } else {
            runFullDownloadWork(id, filename, url, outDir, finalFile, storageOrigin)
        }
    }

    private suspend fun runOffPeakQueueWork(): Result {
        val pending = loadOffPeakQueue(applicationContext)
        if (pending.isEmpty()) {
            Log.i(TAG, "Off-peak sync window triggered with 0 queued downloads")
            return Result.success()
        }
        val (outDir, storageOrigin) = SafZimStorageManager.primaryZimsDir(applicationContext)
        val remaining = mutableListOf<OffPeakQueueItem>()
        for (item in pending) {
            if (isStopped) {
                remaining.add(item)
                continue
            }
            val safeName = sanitizeFilename(item.filename)
            if (SafZimStorageManager.isPersonalTracksFilename(safeName)) continue
            val finalFile = File(outDir, safeName)
            val res = runFullDownloadWork(
                id = item.id,
                filename = safeName,
                url = item.url,
                outDir = outDir,
                finalFile = finalFile,
                storageOrigin = storageOrigin,
                overrideIdxUrl = item.idxUrl
            )
            if (res !is Result.Success) {
                remaining.add(item)
            }
        }
        saveOffPeakQueue(applicationContext, remaining)
        return if (remaining.isEmpty()) Result.success() else Result.retry()
    }

    private suspend fun runRangeSliceWork(
        id: String,
        filename: String,
        url: String?,
        finalFile: File,
        storageOrigin: String
    ): Result {
        val reqJson = inputData.getString(KEY_SLICE_REQ_JSON)
        if (reqJson.isNullOrBlank()) {
            updateRecord(id, filename, url, 0L, 0L, "failed", error = "Missing range slice request")
            return Result.failure()
        }
        updateRecord(id, filename, url, 0L, 0L, "downloading_index", transportPath = "range_slice")
        return try {
            val res = NoSignalMeshBridge.pullRemoteRangeSlice(
                context = applicationContext,
                reqJson = reqJson,
                outputZimPath = finalFile.absolutePath
            )
            SafZimStorageManager.clearBundledArchiveDeleted(applicationContext, finalFile.nameWithoutExtension)
            try {
                NoSignalMeshBridge.registerZimPath(
                    context = applicationContext,
                    path = finalFile.absolutePath,
                    idxPath = null,
                    storageOrigin = storageOrigin
                )
            } catch (regErr: Throwable) {
                Log.e(TAG, "Range slice succeeded but failed to register ${finalFile.absolutePath}", regErr)
                updateRecord(
                    id = id,
                    filename = filename,
                    url = url,
                    bytesWritten = res.zimSizeBytes.toLong(),
                    totalBytes = res.zimSizeBytes.toLong(),
                    state = "failed",
                    localPath = finalFile.absolutePath,
                    error = "Downloaded slice but failed to register ZIM: ${regErr.message}",
                    transportPath = "range_slice"
                )
                return Result.failure()
            }
            val bytes = res.zimSizeBytes.toLong()
            updateRecord(
                id = id,
                filename = filename,
                url = url,
                bytesWritten = bytes,
                totalBytes = bytes,
                state = "completed",
                localPath = finalFile.absolutePath,
                transportPath = "range_slice"
            )
            Result.success(
                Data.Builder()
                    .putString(KEY_LOCAL_PATH, finalFile.absolutePath)
                    .putString(KEY_FILENAME, filename)
                    .build()
            )
        } catch (t: Throwable) {
            val state = if (isStopped) "cancelled" else "failed"
            Log.e(TAG, "Range slice failed for $filename: ${t.message}", t)
            updateRecord(
                id = id,
                filename = filename,
                url = url,
                bytesWritten = 0L,
                totalBytes = 0L,
                state = state,
                error = t.message ?: t.javaClass.simpleName,
                transportPath = "range_slice"
            )
            Result.failure()
        }
    }

    private suspend fun runFullDownloadWork(
        id: String,
        filename: String,
        url: String?,
        outDir: File,
        finalFile: File,
        storageOrigin: String,
        overrideIdxUrl: String? = null
    ): Result {
        if (url.isNullOrBlank()) {
            updateRecord(id, filename, url, 0L, 0L, "failed", error = "Missing download url")
            return Result.failure()
        }
        val transportPath = inferHttpTransportPath(url)
        val partFile = File(outDir, "$filename.part")
        val existingBytes = if (partFile.exists()) partFile.length() else 0L
        updateRecord(id, filename, url, existingBytes, -1L, "downloading", transportPath = transportPath)

        // Route all HTTP/HTTPS downloads through Rust `download_http_to_file` (`reqwest`),
        // enabling cleartext LAN/hotspot HTTP (e.g. http://192.168.x.y:... and http://10.x.x.y:...)
        // without relaxing WebView's loopback-only network_security_config.xml, with automatic
        // HTTP 206 .part resume, HTTP 416 stale-.part reset, and throttled progress reporting.
        return try {
            val outcome = coroutineScope {
                val progressJob = launch(Dispatchers.IO) {
                    var lastEmitMs = 0L
                    var lastEmitBytes = existingBytes
                    while (isActive) {
                        delay(250L)
                        if (isStopped) {
                            NoSignalMeshBridge.cancelTransfer(id)
                            break
                        }
                        val snap = NoSignalMeshBridge.getActiveTransferProgressJson(id)
                            ?: NoSignalMeshBridge.getActiveTransferProgressJson(finalFile.absolutePath)
                            ?: continue
                        val written = snap.optLong("bytes_done", existingBytes)
                        val total = snap.optLong("bytes_total", -1L).let { if (it > 0L) it else -1L }
                        val liveTransport = snap.optString("transport_path", "").ifBlank { transportPath }
                        updateRecord(id, filename, url, written, total, "downloading", transportPath = liveTransport)
                        val nowMs = SystemClock.elapsedRealtime()
                        if (shouldEmitProgressUpdate(lastEmitMs, nowMs, lastEmitBytes, written)) {
                            lastEmitMs = nowMs
                            lastEmitBytes = written
                            setProgressAsync(
                                Data.Builder()
                                    .putLong(KEY_BYTES_WRITTEN, written)
                                    .putLong(KEY_TOTAL_BYTES, total)
                                    .build()
                            )
                        }
                    }
                }
                try {
                    val overrideHandler = rustHttpDownloader
                    if (overrideHandler != null) {
                        overrideHandler.invoke(
                            applicationContext,
                            url,
                            finalFile.absolutePath,
                            id,
                            transportPath
                        ) { written, total ->
                            updateRecord(id, filename, url, written, total, "downloading", transportPath = transportPath)
                            emitThrottledProgress(written, total)
                        }
                    } else {
                        val rustRes = NoSignalMeshBridge.downloadHttpToFile(
                            context = applicationContext,
                            url = url,
                            outputPath = finalFile.absolutePath,
                            transferId = id
                        )
                        RustHttpDownloadOutcome(
                            bytesWritten = rustRes.bytesWritten.toLong(),
                            totalBytes = rustRes.totalBytes.toLong(),
                            transportPath = transportPath
                        )
                    }
                } finally {
                    progressJob.cancel()
                }
            }

            if (isStopped || getStatus(id)?.state == "cancelled") {
                updateRecord(
                    id = id,
                    filename = filename,
                    url = url,
                    bytesWritten = outcome.bytesWritten,
                    totalBytes = outcome.totalBytes,
                    state = "cancelled",
                    transportPath = outcome.transportPath ?: transportPath
                )
                return Result.failure()
            }

            finalizeAndRegisterDownloadedZim(
                id = id,
                filename = filename,
                url = url,
                outDir = outDir,
                finalFile = finalFile,
                storageOrigin = storageOrigin,
                transportPath = outcome.transportPath ?: transportPath,
                idxUrl = overrideIdxUrl ?: inputData.getString(KEY_IDX_URL)
            )
        } catch (t: Throwable) {
            val wasCancelled = isStopped || getStatus(id)?.state == "cancelled"
            val state = if (wasCancelled) "cancelled" else "failed"
            Log.e(TAG, "Rust HTTP download ended ($state) for $url: ${t.message}", t)
            updateRecord(
                id = id,
                filename = filename,
                url = url,
                bytesWritten = getStatus(id)?.bytesWritten ?: existingBytes,
                totalBytes = getStatus(id)?.totalBytes ?: -1L,
                state = state,
                error = if (wasCancelled) null else (t.message ?: t.javaClass.simpleName),
                transportPath = transportPath
            )
            Result.failure()
        }
    }

    private var lastWorkerProgressMs = 0L
    private var lastWorkerProgressBytes = 0L

    private fun emitThrottledProgress(written: Long, total: Long) {
        val nowMs = SystemClock.elapsedRealtime()
        if (shouldEmitProgressUpdate(lastWorkerProgressMs, nowMs, lastWorkerProgressBytes, written)) {
            lastWorkerProgressMs = nowMs
            lastWorkerProgressBytes = written
            setProgressAsync(
                Data.Builder()
                    .putLong(KEY_BYTES_WRITTEN, written)
                    .putLong(KEY_TOTAL_BYTES, total)
                    .build()
            )
        }
    }

    private fun finalizeAndRegisterDownloadedZim(
        id: String,
        filename: String,
        url: String,
        outDir: File,
        finalFile: File,
        storageOrigin: String,
        transportPath: String,
        idxUrl: String?
    ): Result {
        // Optional companion .zim.idx download
        var idxFile: File? = null
        if (!idxUrl.isNullOrBlank()) {
            val candidateIdx = File(outDir, "$filename.idx")
            if (downloadSmallFile(idxUrl, candidateIdx)) {
                idxFile = candidateIdx
            }
        }

        SafZimStorageManager.clearBundledArchiveDeleted(applicationContext, finalFile.nameWithoutExtension)
        val finalSize = finalFile.length()
        try {
            NoSignalMeshBridge.registerZimPath(
                context = applicationContext,
                path = finalFile.absolutePath,
                idxPath = idxFile?.absolutePath,
                storageOrigin = storageOrigin
            )
        } catch (regErr: Throwable) {
            Log.e(TAG, "Downloaded $filename ($finalSize B) but failed to register ZIM", regErr)
            updateRecord(
                id = id,
                filename = filename,
                url = url,
                bytesWritten = finalSize,
                totalBytes = finalSize,
                state = "failed",
                localPath = finalFile.absolutePath,
                error = "Downloaded archive failed ZIM verification/registration: ${regErr.message}",
                transportPath = transportPath
            )
            return Result.failure()
        }

        updateRecord(
            id = id,
            filename = filename,
            url = url,
            bytesWritten = finalSize,
            totalBytes = finalSize,
            state = "completed",
            localPath = finalFile.absolutePath,
            transportPath = transportPath
        )
        return Result.success(
            Data.Builder()
                .putString(KEY_LOCAL_PATH, finalFile.absolutePath)
                .putString(KEY_FILENAME, filename)
                .build()
        )
    }

    private fun downloadSmallFile(url: String, dest: File): Boolean {
        val rustHandler = rustHttpDownloader
        return runCatching {
            if (rustHandler != null) {
                rustHandler.invoke(
                    applicationContext,
                    url,
                    dest.absolutePath,
                    "idx_${dest.name}",
                    inferHttpTransportPath(url)
                ) { _, _ -> }
            } else {
                NoSignalMeshBridge.downloadHttpToFile(
                    context = applicationContext,
                    url = url,
                    outputPath = dest.absolutePath,
                    transferId = "idx_${dest.name}"
                )
            }
            dest.isFile && dest.length() > 0L
        }.onFailure { err ->
            Log.w(TAG, "Rust companion .idx download failed for $url: ${err.message}")
        }.getOrDefault(false)
    }

    data class RustHttpDownloadOutcome(
        val bytesWritten: Long,
        val totalBytes: Long,
        val transportPath: String? = null
    )

    companion object {
        private const val TAG = "ZimDownloadWorker"
        private const val PREFS_OFFPEAK = "nosignal_offpeak_queue"
        private const val KEY_OFFPEAK_ITEMS = "pending_items_v1"

        const val KEY_MODE = "mode"
        const val KEY_ID = "id"
        const val KEY_URL = "url"
        const val KEY_IDX_URL = "idx_url"
        const val KEY_FILENAME = "filename"
        const val KEY_SLICE_REQ_JSON = "slice_req_json"
        const val KEY_LOCAL_PATH = "local_path"
        const val KEY_BYTES_WRITTEN = "bytes_written"
        const val KEY_TOTAL_BYTES = "total_bytes"

        const val MODE_FULL_DOWNLOAD = "full_download"
        const val MODE_RANGE_SLICE = "range_slice"
        const val MODE_OFFPEAK_QUEUE = "offpeak_queue"
        private const val WORK_TAG_DOWNLOAD = "nosignal_download"
        private const val OFFPEAK_TASK_ID = "nosignal_offpeak_sync"

        const val PROGRESS_THROTTLE_INTERVAL_MS = 500L
        const val PROGRESS_THROTTLE_MIN_BYTES = 1024L * 1024L // 1 MiB

        private val registry = ConcurrentHashMap<String, DownloadRecord>()
        private val externalCancelCallbacks = ConcurrentHashMap<String, () -> Unit>()

        /**
         * Hook populated when Rust UniFFI `download_http_to_file` is available, routing all
         * HTTP/HTTPS downloads (including cleartext LAN/hotspot HTTP) through Rust `reqwest`.
         */
        @Volatile
        var rustHttpDownloader: (
            (
                context: Context,
                url: String,
                outputPath: String,
                transferId: String,
                transportPath: String,
                onProgress: (written: Long, total: Long) -> Unit
            ) -> RustHttpDownloadOutcome
        )? = null

        fun sanitizeFilename(raw: String): String =
            raw.trim().replace(Regex("[^A-Za-z0-9._-]"), "_").ifEmpty { "mission.zim" }

        fun shouldEmitProgressUpdate(
            lastEmitMs: Long,
            nowMs: Long,
            lastEmitBytes: Long,
            currentBytes: Long
        ): Boolean {
            if (lastEmitMs == 0L) return true
            val dt = nowMs - lastEmitMs
            val db = currentBytes - lastEmitBytes
            return dt >= PROGRESS_THROTTLE_INTERVAL_MS || db >= PROGRESS_THROTTLE_MIN_BYTES
        }

        fun inferHttpTransportPath(url: String): String {
            val host = runCatching { URI(url).host?.lowercase() }.getOrNull().orEmpty()
            return if (
                host == "127.0.0.1" ||
                host == "localhost" ||
                host.endsWith(".local") ||
                host.endsWith(".lan") ||
                host.endsWith(".home.arpa") ||
                LanDiscoveryManager.isRfc1918Ip(host)
            ) {
                "lan_direct"
            } else {
                "http_mirror"
            }
        }

        fun updateRecord(
            id: String,
            filename: String,
            url: String?,
            bytesWritten: Long,
            totalBytes: Long,
            state: String,
            localPath: String? = null,
            error: String? = null,
            transportPath: String? = null
        ) {
            val prev = registry[id]
            registry[id] = DownloadRecord(
                id = id,
                filename = filename,
                url = url,
                bytesWritten = bytesWritten,
                totalBytes = totalBytes,
                state = state,
                localPath = localPath ?: prev?.localPath,
                error = error,
                transportPath = transportPath ?: prev?.transportPath
            )
        }

        fun registerExternalCancelCallback(id: String, onCancel: () -> Unit) {
            externalCancelCallbacks[id] = onCancel
        }

        fun clearExternalCancelCallback(id: String) {
            externalCancelCallbacks.remove(id)
        }

        fun getStatus(id: String): DownloadRecord? = registry[id]

        fun getActiveCount(): Int = registry.values.count {
            it.state == "queued" ||
                it.state == "starting" ||
                it.state == "running" ||
                it.state == "downloading" ||
                it.state == "downloading_index"
        }

        fun enqueue(
            context: Context,
            id: String,
            url: String,
            filename: String,
            idxUrl: String? = null,
            requireUnmetered: Boolean = false,
            requireCharging: Boolean = false,
            initialDelaySeconds: Long = 0L
        ): DownloadRecord {
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(
                    if (requireUnmetered) NetworkType.UNMETERED else NetworkType.CONNECTED
                )
                .setRequiresCharging(requireCharging)
                .build()

            val data = Data.Builder()
                .putString(KEY_MODE, MODE_FULL_DOWNLOAD)
                .putString(KEY_ID, id)
                .putString(KEY_URL, url)
                .putString(KEY_FILENAME, filename)
                .apply {
                    if (!idxUrl.isNullOrBlank()) putString(KEY_IDX_URL, idxUrl)
                }
                .build()

            val req = OneTimeWorkRequestBuilder<ZimDownloadWorker>()
                .addTag(WORK_TAG_DOWNLOAD)
                .addTag("dl_$id")
                .setConstraints(constraints)
                .setInputData(data)
                .apply {
                    if (initialDelaySeconds > 0L) {
                        setInitialDelay(initialDelaySeconds, TimeUnit.SECONDS)
                    }
                }
                .build()

            val record = DownloadRecord(
                id = id,
                filename = filename,
                url = url,
                bytesWritten = 0L,
                totalBytes = -1L,
                state = "queued",
                transportPath = inferHttpTransportPath(url)
            )
            registry[id] = record
            WorkManager.getInstance(context)
                .enqueueUniqueWork("nosignal_dl_$id", ExistingWorkPolicy.REPLACE, req)
            return record
        }

        fun enqueueRangeSlice(
            context: Context,
            id: String,
            url: String,
            sliceFilename: String,
            sliceReqJson: String,
            requireUnmetered: Boolean = false
        ): DownloadRecord {
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(
                    if (requireUnmetered) NetworkType.UNMETERED else NetworkType.CONNECTED
                )
                .build()

            val data = Data.Builder()
                .putString(KEY_MODE, MODE_RANGE_SLICE)
                .putString(KEY_ID, id)
                .putString(KEY_URL, url)
                .putString(KEY_FILENAME, sliceFilename)
                .putString(KEY_SLICE_REQ_JSON, sliceReqJson)
                .build()

            val req = OneTimeWorkRequestBuilder<ZimDownloadWorker>()
                .addTag(WORK_TAG_DOWNLOAD)
                .addTag("dl_$id")
                .setConstraints(constraints)
                .setInputData(data)
                .build()

            val record = DownloadRecord(
                id = id,
                filename = sliceFilename,
                url = url,
                bytesWritten = 0L,
                totalBytes = 0L,
                state = "queued",
                transportPath = "range_slice"
            )
            registry[id] = record
            WorkManager.getInstance(context)
                .enqueueUniqueWork("nosignal_dl_$id", ExistingWorkPolicy.REPLACE, req)
            return record
        }

        fun enqueueOffPeakItem(context: Context, item: OffPeakQueueItem): Int {
            val existing = loadOffPeakQueue(context).filterNot { it.id == item.id }.toMutableList()
            existing.add(item)
            saveOffPeakQueue(context, existing)
            return existing.size
        }

        fun loadOffPeakQueue(context: Context): List<OffPeakQueueItem> {
            val prefs = context.applicationContext.getSharedPreferences(PREFS_OFFPEAK, Context.MODE_PRIVATE)
            val raw = prefs.getString(KEY_OFFPEAK_ITEMS, null) ?: return emptyList()
            return runCatching {
                val arr = JSONArray(raw)
                val out = mutableListOf<OffPeakQueueItem>()
                for (i in 0 until arr.length()) {
                    val o = arr.optJSONObject(i) ?: continue
                    val url = o.optString("url", "")
                    val filename = o.optString("filename", "")
                    if (url.isBlank() || filename.isBlank()) continue
                    out.add(
                        OffPeakQueueItem(
                            id = o.optString("id", "offpeak_$i"),
                            url = url,
                            filename = filename,
                            idxUrl = o.optString("idxUrl", "").takeIf { it.isNotBlank() }
                        )
                    )
                }
                out
            }.getOrDefault(emptyList())
        }

        private fun saveOffPeakQueue(context: Context, items: List<OffPeakQueueItem>) {
            val arr = JSONArray()
            for (item in items) {
                arr.put(
                    JSONObject()
                        .put("id", item.id)
                        .put("url", item.url)
                        .put("filename", item.filename)
                        .apply { if (!item.idxUrl.isNullOrBlank()) put("idxUrl", item.idxUrl) }
                )
            }
            context.applicationContext
                .getSharedPreferences(PREFS_OFFPEAK, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_OFFPEAK_ITEMS, arr.toString())
                .apply()
        }

        /**
         * Persists optional off-peak download item(s) and schedules a constrained WorkManager
         * `MODE_OFFPEAK_QUEUE` task. Never enqueues a broken `MODE_FULL_DOWNLOAD` with a null URL.
         */
        fun scheduleOffPeakSync(
            context: Context,
            earliestBeginEpochSeconds: Long,
            requiresExternalPower: Boolean,
            requiresUnmeteredNetwork: Boolean,
            queuedItem: OffPeakQueueItem? = null
        ): Pair<String, Int> {
            if (queuedItem != null) {
                enqueueOffPeakItem(context, queuedItem)
            }
            val pendingCount = loadOffPeakQueue(context).size
            val nowSec = System.currentTimeMillis() / 1000L
            val delaySec = (earliestBeginEpochSeconds - nowSec).coerceAtLeast(0L)
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(
                    if (requiresUnmeteredNetwork) NetworkType.UNMETERED else NetworkType.CONNECTED
                )
                .setRequiresCharging(requiresExternalPower)
                .build()

            val req = OneTimeWorkRequestBuilder<ZimDownloadWorker>()
                .addTag(OFFPEAK_TASK_ID)
                .setConstraints(constraints)
                .setInitialDelay(delaySec, TimeUnit.SECONDS)
                .setInputData(Data.Builder().putString(KEY_MODE, MODE_OFFPEAK_QUEUE).build())
                .build()

            WorkManager.getInstance(context)
                .enqueueUniqueWork(OFFPEAK_TASK_ID, ExistingWorkPolicy.REPLACE, req)
            return OFFPEAK_TASK_ID to pendingCount
        }

        fun cancel(context: Context, id: String?): Int {
            if (id.isNullOrBlank()) {
                return cancelAll(context)
            }
            runCatching { WorkManager.getInstance(context).cancelUniqueWork("nosignal_dl_$id") }
            externalCancelCallbacks.remove(id)?.let { cb -> runCatching { cb.invoke() } }
            val prev = registry[id]
            if (prev != null && prev.state != "completed") {
                registry[id] = prev.copy(state = "cancelled")
            }
            NoSignalMeshBridge.cancelTransfer(id)
            if (prev?.url?.startsWith("iroh://") == true) {
                NoSignalMeshBridge.cancelTransfer(prev.url.removePrefix("iroh://"))
            }
            if (!prev?.localPath.isNullOrBlank()) {
                NoSignalMeshBridge.cancelTransfer(prev!!.localPath!!)
            }
            return if (prev != null) 1 else 0
        }

        fun cancelAll(context: Context): Int {
            runCatching { WorkManager.getInstance(context).cancelAllWorkByTag(WORK_TAG_DOWNLOAD) }
            val callbacks = externalCancelCallbacks.values.toList()
            externalCancelCallbacks.clear()
            callbacks.forEach { cb -> runCatching { cb.invoke() } }
            var count = 0
            for ((k, v) in registry) {
                if (v.state == "queued" ||
                    v.state == "starting" ||
                    v.state == "running" ||
                    v.state == "downloading" ||
                    v.state == "downloading_index"
                ) {
                    registry[k] = v.copy(state = "cancelled")
                    count += 1
                }
            }
            count += NoSignalMeshBridge.cancelActiveTransfers()
            return count
        }
    }
}
