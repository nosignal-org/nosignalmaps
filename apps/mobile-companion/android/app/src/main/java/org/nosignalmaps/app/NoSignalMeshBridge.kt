package org.nosignalmaps.app

import android.content.Context
import android.util.Log
import com.getcapacitor.JSArray
import com.getcapacitor.JSObject
import org.json.JSONArray
import org.json.JSONObject
import org.nosignalmesh.ffi.ArchiveSummaryFfi
import org.nosignalmesh.ffi.CloudSliceResultFfi
import org.nosignalmesh.ffi.DropHttpStatusFfi
import org.nosignalmesh.ffi.DropSessionInfo
import org.nosignalmesh.ffi.EncodedMissionQr
import org.nosignalmesh.ffi.GuardrailDecision
import org.nosignalmesh.ffi.HttpDownloadResultFfi
import org.nosignalmesh.ffi.LanDropResult
import org.nosignalmesh.ffi.LoopbackStatusFfi
import org.nosignalmesh.ffi.MeshBlobPullResultFfi
import org.nosignalmesh.ffi.NoSignalMeshNode
import org.nosignalmesh.ffi.RangePullResult
import org.nosignalmesh.ffi.TransportRecommendation
import org.nosignalmesh.ffi.decodeMissionQrFfi
import org.nosignalmesh.ffi.encodeMissionQrFfi
import org.nosignalmesh.ffi.evaluateGuardrailsFfi
import org.nosignalmesh.ffi.selectTransportFfi
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Thread-safe singleton bridge wrapping the in-process Rust core (`libopenmapzim_iroh.so` /
 * `org.nosignalmesh.ffi.NoSignalMeshNode`).
 *
 * Manages:
 * - Pure-Rust OpenZIM 6.2/6.3 reader & loopback HTTP server (`127.0.0.1:<port>`)
 * - Read-only NoSignalDrop HTTP listener (`0.0.0.0:<drop_port>`) & `ShareScopeAcl`
 * - Embedded Iroh QUIC P2P mesh node (`relay_mode = "disabled"` air-gapped default)
 * - Online-optional signed bootstrap/catalog (Ed25519), Seed-Gate leases, and BYO Cloud range slicing
 */
object NoSignalMeshBridge {
    private const val TAG = "NoSignalMeshBridge"
    private const val STATE_SUBDIR = "nosignal/mesh/state"
    private const val BLOBS_SUBDIR = "nosignal/mesh/blobs"
    private const val CACHED_BOOTSTRAP_FILE = "cached_bootstrap.json"

    private val lock = Any()
    private val androidContextInitialized = AtomicBoolean(false)

    @JvmStatic
    private external fun nativeInitAndroidContext(context: Context)

    private fun ensureAndroidContextInitialized(context: Context) {
        if (androidContextInitialized.compareAndSet(false, true)) {
            try {
                System.loadLibrary("openmapzim_iroh")
                nativeInitAndroidContext(context.applicationContext)
                Log.i(TAG, "Initialized Rust ndk-context via JNI")
            } catch (t: Throwable) {
                androidContextInitialized.set(false)
                throw t
            }
        }
    }

    data class MeshBlobPullOutcome(
        val outputPath: String,
        val bytesWritten: Long,
        val blake3Root: String,
        val transportPath: String,
        val peerEndpointId: String? = null,
        val elapsedMs: Long = 0L
    )

    @Volatile
    var meshBlobPullHandler: (
        (
            context: Context,
            transferId: String,
            blake3Root: String,
            expectedSize: Long,
            seedPeersJson: String,
            outputPath: String,
            onProgress: (written: Long, total: Long, transportPath: String?) -> Unit
        ) -> MeshBlobPullOutcome
    )? = null

    @Volatile
    private var node: NoSignalMeshNode? = null

    @Volatile
    private var currentRelayMode: String = "disabled"

    @Volatile
    private var lastLoopbackStatus: LoopbackStatusFfi? = null

    @Volatile
    private var activeDropSession: DropSessionInfo? = null

    @Volatile
    private var dropHttpStatus: DropHttpStatusFfi? = null

    @Volatile
    private var registeredPathsByArchiveId = mutableMapOf<String, String>()

    fun stateDir(context: Context): File =
        File(context.applicationContext.filesDir, STATE_SUBDIR).apply { mkdirs() }

    fun blobsDir(context: Context): File =
        File(context.applicationContext.filesDir, BLOBS_SUBDIR).apply { mkdirs() }

    fun isRunning(): Boolean = synchronized(lock) { node != null }

    fun getRelayMode(): String = synchronized(lock) {
        runCatching { node?.getRelayMode() }.getOrNull() ?: currentRelayMode
    }

    fun getActiveDropSession(): DropSessionInfo? = activeDropSession

    fun getDropHttpStatus(): DropHttpStatusFfi? = dropHttpStatus

    fun getLastLoopbackStatus(): LoopbackStatusFfi? = lastLoopbackStatus

    fun getRegisteredPath(archiveId: String): String? =
        synchronized(lock) { registeredPathsByArchiveId[archiveId] }

    fun resolveRegisteredZimPath(pathOrArchiveId: String): String {
        val trimmed = pathOrArchiveId.trim()
        if (trimmed.isEmpty()) return trimmed
        val directFile = File(trimmed)
        if (directFile.isFile) return directFile.absolutePath
        synchronized(lock) {
            registeredPathsByArchiveId[trimmed]?.let { return it }
            val stem = trimmed.removeSuffix(".zim").removeSuffix(".ZIM")
            registeredPathsByArchiveId[stem]?.let { return it }
            registeredPathsByArchiveId.entries.firstOrNull { (id, path) ->
                id.equals(stem, ignoreCase = true) || File(path).name.equals(trimmed, ignoreCase = true)
            }?.value?.let { return it }
        }
        return trimmed
    }

    /**
     * Ensures the embedded Rust node is started. Defaults to `relayMode = "disabled"`
     * (strict offline/air-gap mode, zero external relay traffic).
     */
    fun ensureNode(context: Context, relayMode: String = "disabled"): NoSignalMeshNode {
        val normalizedRelay = when (relayMode.trim().lowercase()) {
            "default", "public_relay" -> "default"
            else -> "disabled"
        }
        synchronized(lock) {
            val existing = node
            if (existing != null && currentRelayMode == normalizedRelay) {
                return existing
            }
            if (existing != null && currentRelayMode != normalizedRelay) {
                Log.i(TAG, "Hot-swapping NoSignalMeshNode relayMode=$currentRelayMode -> $normalizedRelay")
                val applied = existing.setRelayMode(normalizedRelay)
                currentRelayMode = applied
                Log.i(
                    TAG,
                    "Hot-swapped relayMode=$applied without disturbing loopback (${lastLoopbackStatus?.baseUrl}) or ${registeredPathsByArchiveId.size} registered ZIMs"
                )
                return existing
            }
            ensureAndroidContextInitialized(context)
            val sDir = stateDir(context).absolutePath
            val bDir = blobsDir(context).absolutePath
            val created = NoSignalMeshNode(sDir, bDir, normalizedRelay)
            node = created
            currentRelayMode = normalizedRelay
            Log.i(
                TAG,
                "libopenmapzim_iroh.so loaded; NoSignalMeshNode ready (relayMode=$normalizedRelay, endpointId=${created.getEndpointId().take(16)}...)"
            )
            return created
        }
    }

    fun startMeshNode(context: Context, relayMode: String = "disabled"): JSObject {
        return try {
            val n = ensureNode(context, relayMode)
            JSObject()
                .put("available", true)
                .put("running", true)
                .put("endpointId", n.getEndpointId())
                .put("privateSyncEndpointId", n.getPrivateSyncEndpointId())
                .put("relayMode", currentRelayMode)
                .put("activeDropSession", activeDropSession?.active == true)
        } catch (t: Throwable) {
            Log.e(TAG, "startMeshNode failed", t)
            JSObject()
                .put("available", false)
                .put("running", false)
                .put("relayMode", relayMode)
                .put("activeDropSession", false)
                .put("error", t.message ?: t.javaClass.simpleName)
        }
    }

    fun stopMeshNode(): JSObject {
        synchronized(lock) {
            shutdownLocked()
        }
        return JSObject()
            .put("available", true)
            .put("running", false)
            .put("relayMode", "disabled")
            .put("activeDropSession", false)
    }

    fun getMeshStatus(): JSObject {
        val n = synchronized(lock) { node }
        return if (n != null) {
            JSObject()
                .put("available", true)
                .put("running", true)
                .put("endpointId", n.getEndpointId())
                .put("privateSyncEndpointId", n.getPrivateSyncEndpointId())
                .put("relayMode", currentRelayMode)
                .put("activeDropSession", activeDropSession?.active == true)
        } else {
            JSObject()
                .put("available", true)
                .put("running", false)
                .put("relayMode", currentRelayMode)
                .put("activeDropSession", false)
        }
    }

    fun startLoopbackServer(context: Context, preferredPort: Int = 0): LoopbackStatusFfi {
        val n = ensureNode(context, currentRelayMode)
        val clampedPort = preferredPort.coerceIn(0, 65535).toUShort()
        val token = LoopbackSessionGuard.shared.token
        val status = n.startLoopbackServer(clampedPort, token)
        lastLoopbackStatus = status
        Log.i(
            TAG,
            "Rust loopback server listening on ${status.baseUrl} (port=${status.port}, archives=${status.archiveCount}, rust_zim_engine=${status.rustZimEngine})"
        )
        return status
    }

    fun stopLoopbackServer() {
        synchronized(lock) {
            runCatching { node?.stopLoopbackServer() }
            lastLoopbackStatus = null
        }
    }

    fun registerZimPath(
        context: Context,
        path: String,
        idxPath: String? = null,
        storageOrigin: String = "internal"
    ): ArchiveSummaryFfi {
        val n = ensureNode(context, currentRelayMode)
        val resolvedIdx = idxPath ?: "$path.idx".takeIf { File(it).isFile }
        val summary = n.registerZimPath(path, resolvedIdx, storageOrigin)
        synchronized(lock) {
            registeredPathsByArchiveId[summary.archiveId] = path
        }
        return summary
    }

    fun registerZimFd(
        context: Context,
        fd: Int,
        filename: String,
        idxFd: Int? = null,
        storageOrigin: String = "microsd_saf"
    ): ArchiveSummaryFfi {
        val n = ensureNode(context, currentRelayMode)
        return n.registerZimFd(fd, filename, idxFd, storageOrigin)
    }

    fun unregisterZim(archiveId: String): Boolean {
        synchronized(lock) {
            registeredPathsByArchiveId.remove(archiveId)
            return node?.unregisterZim(archiveId) ?: false
        }
    }

    fun listRegisteredZims(context: Context): List<ArchiveSummaryFfi> {
        val n = synchronized(lock) { node } ?: ensureNode(context, currentRelayMode)
        return n.listRegisteredZims()
    }

    fun startDropHttpListener(context: Context, port: Int, manifestRoot: String): DropHttpStatusFfi {
        val n = ensureNode(context, currentRelayMode)
        val status = n.startDropHttpListener(port.coerceIn(0, 65535).toUShort(), manifestRoot)
        dropHttpStatus = status
        return status
    }

    fun stopDropHttpListener() {
        synchronized(lock) {
            runCatching { node?.stopDropHttpListener() }
            dropHttpStatus = null
        }
    }

    fun startLanDrop(context: Context, zimPath: String, missionName: String?): LanDropResult {
        val n = ensureNode(context, currentRelayMode)
        val resolvedPath = resolveRegisteredZimPath(zimPath)
        return n.startLanDrop(resolvedPath, missionName)
    }

    fun startDropSession(
        context: Context,
        manifestRoot: String,
        idleTimeoutSecs: Long = 600L,
        minBatteryPct: Int = 20
    ): DropSessionInfo {
        val n = ensureNode(context, currentRelayMode)
        val info = n.startDropSession(
            manifestRoot = manifestRoot,
            idleTimeoutSecs = idleTimeoutSecs.coerceAtLeast(30L).toULong(),
            minBatteryPct = minBatteryPct.coerceIn(0, 100).toUByte()
        )
        activeDropSession = info
        return info
    }

    fun stopDropSession() {
        synchronized(lock) {
            runCatching { node?.stopDropSession() }
            runCatching { node?.stopDropHttpListener() }
            activeDropSession = null
            dropHttpStatus = null
        }
    }

    fun pullZimIdxRanges(
        context: Context,
        ticketOrUri: String,
        zimIdxJson: String,
        west: Double,
        south: Double,
        east: Double,
        north: Double,
        maxZoom: Int?,
        outDir: String
    ): RangePullResult {
        val n = ensureNode(context, currentRelayMode)
        return n.pullZimIdxRanges(
            ticketOrUri = ticketOrUri,
            zimIdxJson = zimIdxJson,
            west = west,
            south = south,
            east = east,
            north = north,
            maxZoom = maxZoom?.takeIf { it >= 0 }?.toUInt(),
            outDir = outDir
        )
    }

    fun verifyAndFetchBootstrap(
        context: Context,
        bootstrapUrl: String,
        trustedPubkeysHex: List<String>
    ): String {
        val n = ensureNode(context, currentRelayMode)
        val verifiedJson = n.verifyAndFetchBootstrap(bootstrapUrl, trustedPubkeysHex)
        runCatching {
            val cache = JSONObject()
                .put("bootstrapUrl", bootstrapUrl)
                .put("raw", JSONObject(verifiedJson))
            File(stateDir(context), CACHED_BOOTSTRAP_FILE).writeText(cache.toString())
        }
        return verifiedJson
    }

    fun getCachedBootstrap(context: Context): JSONObject? {
        val file = File(stateDir(context), CACHED_BOOTSTRAP_FILE)
        if (!file.isFile) return null
        return runCatching { JSONObject(file.readText()) }.getOrNull()
    }

    fun fetchRemoteCatalogJson(context: Context, baseUrl: String): String {
        val n = ensureNode(context, currentRelayMode)
        return n.fetchRemoteCatalogJson(baseUrl)
    }

    fun requestSeedGateLeaseJson(context: Context, reqJson: String): String {
        val n = ensureNode(context, currentRelayMode)
        return n.requestSeedGateLeaseJson(reqJson)
    }

    fun pullRemoteRangeSlice(
        context: Context,
        reqJson: String,
        outputZimPath: String
    ): CloudSliceResultFfi {
        val n = ensureNode(context, currentRelayMode)
        return n.pullRemoteRangeSlice(reqJson, outputZimPath)
    }

    fun pullMeshBlobToFile(
        context: Context,
        blake3Root: String,
        expectedSize: Long,
        seedPeersJson: String,
        outputPath: String
    ): MeshBlobPullResultFfi {
        val n = ensureNode(context, currentRelayMode)
        return n.pullMeshBlobToFile(
            blake3Root = blake3Root,
            expectedSize = expectedSize.coerceAtLeast(0L).toULong(),
            seedPeersJson = seedPeersJson,
            outputPath = outputPath
        )
    }

    fun downloadHttpToFile(
        context: Context,
        url: String,
        outputPath: String,
        transferId: String
    ): HttpDownloadResultFfi {
        val n = ensureNode(context, currentRelayMode)
        return n.downloadHttpToFile(url = url, outputPath = outputPath, transferId = transferId)
    }

    fun getActiveTransferProgressJson(transferId: String): JSONObject? {
        val n = synchronized(lock) { node } ?: return null
        val raw = runCatching { n.getActiveTransferProgressJson(transferId) }.getOrNull() ?: return null
        return runCatching { JSONObject(raw) }.getOrNull()
    }

    fun cancelTransfer(transferId: String): Boolean {
        val n = synchronized(lock) { node } ?: return false
        return runCatching { n.cancelTransfer(transferId) }.getOrDefault(false)
    }

    fun cancelActiveTransfers(): Int {
        val n = synchronized(lock) { node } ?: return 0
        return runCatching { n.cancelActiveTransfers().toInt() }.getOrDefault(0)
    }

    fun encodeMissionQr(payloadJson: String): EncodedMissionQr =
        encodeMissionQrFfi(payloadJson)

    fun decodeMissionQr(uri: String): String =
        decodeMissionQrFfi(uri)

    fun evaluateGuardrails(idleSecs: Long, batteryPct: Int, charging: Boolean): GuardrailDecision =
        evaluateGuardrailsFfi(
            idleSecs.coerceAtLeast(0L).toULong(),
            batteryPct.coerceIn(0, 100).toUByte(),
            charging
        )

    fun selectTransport(
        platform: String,
        onSharedLan: Boolean,
        hasCellSignal: Boolean
    ): TransportRecommendation =
        selectTransportFfi(platform, onSharedLan, hasCellSignal)

    private fun shutdownLocked() {
        val existing = node
        node = null
        lastLoopbackStatus = null
        activeDropSession = null
        dropHttpStatus = null
        registeredPathsByArchiveId.clear()
        if (existing != null) {
            runCatching { existing.stopDropHttpListener() }
            runCatching { existing.stopDropSession() }
            runCatching { existing.stopLoopbackServer() }
            runCatching { existing.close() }
        }
    }

    fun archiveSummaryToJs(summary: ArchiveSummaryFfi): JSObject {
        val obj = JSObject()
            .put("archiveId", summary.archiveId)
            .put("filename", summary.filename)
            .put("title", summary.title)
            .put("region", summary.region)
            .put("sizeBytes", summary.sizeBytes.toLong())
            .put("hasSpatialIndex", summary.hasSpatialIndex)
            .put("tiers", JSArray().apply { summary.tiers.forEach { put(it) } })
            .put("isUiPack", summary.isUiPack)
            .put("storageOrigin", summary.storageOrigin)

        getRegisteredPath(summary.archiveId)?.takeIf { it.isNotBlank() }?.let {
            obj.put("localPath", it)
        }

        summary.tileCount?.let { obj.put("tileCount", it.toLong()) }
        summary.layerKind?.let { obj.put("layerKind", it) }
        summary.coverageUrl?.let { obj.put("coverageUrl", it) }

        summary.boundsJson?.let { raw ->
            runCatching { JSONArray(raw) }.getOrNull()?.let { arr ->
                val jsBounds = JSArray()
                for (i in 0 until arr.length()) jsBounds.put(arr.getDouble(i))
                obj.put("bounds", jsBounds)
            }
        }
        summary.tierZoomsJson?.let { raw ->
            runCatching { JSObject(raw) }.getOrNull()?.let { obj.put("tierZooms", it) }
        }
        summary.uhdCoverageBoxesJson?.let { raw ->
            runCatching { JSONArray(raw) }.getOrNull()?.let { arr ->
                val boxes = JSArray()
                for (i in 0 until arr.length()) {
                    val b = arr.optJSONArray(i) ?: continue
                    val jsBox = JSArray()
                    for (j in 0 until b.length()) jsBox.put(b.getDouble(j))
                    boxes.put(jsBox)
                }
                obj.put("uhdCoverageBoxes", boxes)
            }
        }
        return obj
    }
}
