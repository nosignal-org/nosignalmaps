package org.nosignalmaps.app

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Build
import android.os.StatFs
import android.util.Log
import androidx.activity.result.ActivityResult
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import com.getcapacitor.JSArray
import com.getcapacitor.JSObject
import com.getcapacitor.Plugin
import com.getcapacitor.PluginCall
import com.getcapacitor.PluginMethod
import com.getcapacitor.annotation.ActivityCallback
import com.getcapacitor.annotation.CapacitorPlugin
import com.getcapacitor.annotation.Permission
import com.getcapacitor.annotation.PermissionCallback
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.Locale

/**
 * Primary Capacitor native bridge (`NoSignalNative`) for the NoSignalMaps & NoSignalMesh Android app.
 *
 * Implements the complete `NoSignalNative` contract (`ANDROID_APP_TDD.md` §3.2 + P0/P1/P2 E2E
 * additions in `apps/mobile-companion/src/native_bridge.ts`), routing all ZIM parsing, loopback
 * HTTP serving, Iroh QUIC P2P mesh, signed bootstrap/catalog verification, Seed-Gate leases,
 * and BYO-Cloud range slicing through the in-process Rust core (`libopenmapzim_iroh.so` via
 * [NoSignalMeshBridge]).
 */
@CapacitorPlugin(
    name = "NoSignalNative",
    permissions = [
        Permission(
            alias = "location",
            strings = [
                Manifest.permission.ACCESS_FINE_LOCATION,
                Manifest.permission.ACCESS_COARSE_LOCATION
            ]
        ),
        Permission(
            alias = "nearbyWifi",
            strings = [Manifest.permission.NEARBY_WIFI_DEVICES]
        ),
        Permission(
            alias = "notifications",
            strings = [Manifest.permission.POST_NOTIFICATIONS]
        )
    ]
)
class NoSignalNativePlugin : Plugin() {

    private val pluginScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val hotspotManager by lazy { NoSignalDropHotspotManager(context) }
    private val dropReceiver by lazy { NoSignalDropReceiver(context) }
    private val lanDiscovery by lazy { LanDiscoveryManager(context) }

    @Volatile
    private var dropTelemetryJob: Job? = null

    @Volatile
    private var liveDropPeerCount: Int = 0

    @Volatile
    private var liveDropVerifiedBytesPerSec: Long = 0L

    override fun load() {
        super.load()
        hotspotManager.onAutoStopped = { reason ->
            stopDropTelemetryMonitor()
            NoSignalMeshBridge.stopDropHttpListener()
            NoSignalMeshBridge.stopDropSession()
            NoSignalDropForegroundService.stop(context, reason)
        }
        NoSignalDropForegroundService.registerStopCallback { reason ->
            stopDropTelemetryMonitor()
            NoSignalMeshBridge.stopDropHttpListener()
            NoSignalMeshBridge.stopDropSession()
            hotspotManager.stopHotspot(reason)
        }
        // Warm up the Rust loopback server & auto-scan internal/external/microSD ZIMs on IO thread
        // so cold-launch logcat and loopback requests are ready immediately without blocking UI.
        pluginScope.launch {
            runCatching {
                NoSignalMeshBridge.startLoopbackServer(context, 0)
                SafZimStorageManager.autoScanLocalAndMicroSdDirs(context, NoSignalMeshBridge)
            }.onFailure { err ->
                Log.w(TAG, "Deferred loopback warmup skipped: ${err.message}")
            }
        }
    }

    override fun handleOnDestroy() {
        stopDropTelemetryMonitor()
        NoSignalDropForegroundService.registerStopCallback(null)
        NoSignalDropForegroundService.stop(context, "plugin_destroyed")
        hotspotManager.release()
        dropReceiver.leaveHotspot()
        NoSignalMeshBridge.stopDropHttpListener()
        pluginScope.cancel()
        super.handleOnDestroy()
    }

    // -------------------------------------------------------------------------
    // Loopback & ZIM Archive Registry (7 canonical + 2 helpers)
    // -------------------------------------------------------------------------

    @PluginMethod
    fun startLoopbackServer(call: PluginCall) {
        val preferredPort = call.getInt("preferredPort", 0) ?: 0
        pluginScope.launch {
            try {
                val status = NoSignalMeshBridge.startLoopbackServer(context, preferredPort)
                SafZimStorageManager.autoScanLocalAndMicroSdDirs(context, NoSignalMeshBridge)
                val archives = NoSignalMeshBridge.listRegisteredZims(context)
                val arr = JSArray().apply {
                    archives.forEach { put(NoSignalMeshBridge.archiveSummaryToJs(it)) }
                }
                val ret = JSObject()
                    .put("loopbackBaseUrl", status.baseUrl)
                    .put("port", status.port.toInt())
                    .put("archiveCount", archives.size)
                    .put("libzimLinked", false)
                    .put("rustZimEngine", status.rustZimEngine)
                    .put("archives", arr)
                call.resolve(ret)
            } catch (t: Throwable) {
                call.reject("Failed to start Rust loopback server: ${t.message}", "LOOPBACK_START_FAILED")
            }
        }
    }

    @PluginMethod
    fun stopLoopbackServer(call: PluginCall) {
        pluginScope.launch {
            NoSignalMeshBridge.stopLoopbackServer()
            call.resolve(JSObject().put("stopped", true))
        }
    }

    @PluginMethod
    fun getLoopbackConfig(call: PluginCall) {
        val status = NoSignalMeshBridge.getLastLoopbackStatus()
        val ret = JSObject()
            .put("running", status != null)
            .put("loopbackBaseUrl", status?.baseUrl ?: "")
            .put("port", status?.port?.toInt() ?: 0)
            .put("rustZimEngine", true)
            .put("libzimLinked", false)
        call.resolve(ret)
    }

    @PluginMethod
    fun registerZimFile(call: PluginCall) {
        val path = call.getString("path")?.trim()
        if (path.isNullOrBlank()) {
            call.reject("Missing ZIM path", "INVALID_PATH")
            return
        }
        val idxPath = call.getString("idxPath")?.takeIf { it.isNotBlank() }
        val storageOrigin = call.getString("storageOrigin") ?: "internal"
        pluginScope.launch {
            try {
                SafZimStorageManager.clearBundledArchiveDeleted(context, File(path).nameWithoutExtension)
                val summary = NoSignalMeshBridge.registerZimPath(context, path, idxPath, storageOrigin)
                call.resolve(
                    NoSignalMeshBridge.archiveSummaryToJs(summary)
                        .put("archiveId", summary.archiveId)
                        .put("filename", summary.filename)
                )
            } catch (t: Throwable) {
                call.reject("Failed to register ZIM file: ${t.message}", "REGISTER_ZIM_FAILED")
            }
        }
    }

    @PluginMethod
    fun getRegisteredArchives(call: PluginCall) {
        pluginScope.launch {
            try {
                SafZimStorageManager.autoScanLocalAndMicroSdDirs(context, NoSignalMeshBridge)
                val archives = NoSignalMeshBridge.listRegisteredZims(context)
                val arr = JSArray().apply {
                    archives.forEach { put(NoSignalMeshBridge.archiveSummaryToJs(it)) }
                }
                call.resolve(JSObject().put("archives", arr))
            } catch (t: Throwable) {
                call.reject("Failed to list registered archives: ${t.message}", "LIST_ARCHIVES_FAILED")
            }
        }
    }

    @PluginMethod
    fun deleteDownloadedArchive(call: PluginCall) {
        val archiveId = call.getString("archiveId")?.trim()
        if (archiveId.isNullOrBlank()) {
            call.reject("Missing archiveId", "INVALID_ARCHIVE_ID")
            return
        }
        pluginScope.launch {
            val registeredPath = NoSignalMeshBridge.getRegisteredPath(archiveId)
            val unregistered = NoSignalMeshBridge.unregisterZim(archiveId)
            val deletedFiles = SafZimStorageManager.deleteAllAppOwnedCopies(
                context = context,
                archiveId = archiveId,
                registeredPath = registeredPath
            )
            call.resolve(
                JSObject()
                    .put("deleted", unregistered || deletedFiles > 0)
                    .put("deletedFileCount", deletedFiles)
            )
        }
    }

    // -------------------------------------------------------------------------
    // Android SAF microSD / USB Directory Management (3 canonical + 1 alias)
    // -------------------------------------------------------------------------

    @PluginMethod
    fun pickZimDirectory(call: PluginCall) {
        val intent = SafZimStorageManager.buildOpenDocumentTreeIntent()
        startActivityForResult(call, intent, "onSafDirectoryPicked")
    }

    @PluginMethod
    fun pickSafDirectory(call: PluginCall) {
        pickZimDirectory(call)
    }

    @ActivityCallback
    private fun onSafDirectoryPicked(call: PluginCall?, result: ActivityResult) {
        if (call == null) return
        val treeUri = result.data?.data
        if (result.resultCode != Activity.RESULT_OK || treeUri == null) {
            call.resolve(
                JSObject()
                    .put("picked", false)
                    .put("cancelled", true)
                    .put("registeredCount", 0)
            )
            return
        }
        pluginScope.launch {
            try {
                val mount = SafZimStorageManager.persistAndMountTree(context, treeUri, NoSignalMeshBridge)
                val ret = JSObject()
                    .put("picked", true)
                    .put("cancelled", false)
                    .put("directory", mount.directory.toJSObject())
                    .put("registeredCount", mount.registeredCount)
                    .put("isFat32", mount.isFat32)
                if (mount.warning != null) {
                    ret.put("warning", mount.warning)
                }
                call.resolve(ret)
            } catch (t: Throwable) {
                call.resolve(
                    JSObject()
                        .put("picked", false)
                        .put("cancelled", false)
                        .put("registeredCount", 0)
                        .put("error", t.message ?: "Failed to mount SAF directory")
                )
            }
        }
    }

    @PluginMethod
    fun listSafDirectories(call: PluginCall) {
        val dirs = SafZimStorageManager.listPersistedDirectories(context)
        val arr = JSArray().apply { dirs.forEach { put(it.toJSObject()) } }
        call.resolve(JSObject().put("directories", arr))
    }

    @PluginMethod
    fun removeSafDirectory(call: PluginCall) {
        val treeUri = call.getString("treeUri")?.trim()
        if (treeUri.isNullOrBlank()) {
            call.reject("Missing treeUri", "INVALID_URI")
            return
        }
        pluginScope.launch {
            val (removed, unregisteredCount) = SafZimStorageManager.removePersistedDirectory(
                context = context,
                treeUriString = treeUri,
                bridge = NoSignalMeshBridge
            )
            call.resolve(
                JSObject()
                    .put("removed", removed)
                    .put("unregisteredCount", unregisteredCount)
            )
        }
    }

    // -------------------------------------------------------------------------
    // LAN Discovery & Online-Optional Sync (6 canonical)
    // -------------------------------------------------------------------------

    @PluginMethod
    fun discoverLanServers(call: PluginCall) {
        val timeoutSeconds = call.getDouble("timeoutSeconds", 3.5) ?: 3.5
        pluginScope.launch {
            try {
                val servers = lanDiscovery.discover(timeoutSeconds)
                val arr = JSArray().apply { servers.forEach { put(it.toJSObject()) } }
                call.resolve(
                    JSObject()
                        .put("count", servers.size)
                        .put("servers", arr)
                )
            } catch (t: Throwable) {
                Log.w(TAG, "discoverLanServers failed: ${t.message}")
                call.resolve(
                    JSObject()
                        .put("count", 0)
                        .put("servers", JSArray())
                        .put("error", t.message ?: "LAN discovery error")
                )
            }
        }
    }

    @PluginMethod
    fun fetchSeedBootstrap(call: PluginCall) {
        val bootstrapUrl = call.getString("bootstrapUrl")?.trim()
        if (bootstrapUrl.isNullOrBlank()) {
            call.reject("Missing bootstrapUrl", "INVALID_URL")
            return
        }
        val trustedKeys = mutableListOf<String>()
        call.getString("trustedPubkeyHex")?.takeIf { it.isNotBlank() }?.let { trustedKeys.add(it.trim()) }
        call.getArray("trustedPubkeyHexes")?.let { arr ->
            for (i in 0 until arr.length()) {
                arr.optString(i)?.takeIf { it.isNotBlank() }?.let { trustedKeys.add(it.trim()) }
            }
        }
        if (trustedKeys.isEmpty() && isOfficialBootstrapUrl(bootstrapUrl)) {
            trustedKeys.add(OFFICIAL_BOOTSTRAP_PUBKEY_HEX)
        }
        pluginScope.launch {
            try {
                val verifiedRaw = NoSignalMeshBridge.verifyAndFetchBootstrap(
                    context = context,
                    bootstrapUrl = bootstrapUrl,
                    trustedPubkeysHex = trustedKeys.distinct()
                )
                val parsed = JSONObject(verifiedRaw)
                val bootstrapObj = normalizeBootstrapToJs(parsed)
                val catalogUrl = bootstrapObj.optString("catalogUrl", "").takeIf { it.isNotBlank() }
                val catalogPacks = JSArray()
                var catalogError: String? = null
                if (catalogUrl != null) {
                    try {
                        val catJson = NoSignalMeshBridge.fetchRemoteCatalogJson(context, catalogUrl)
                        extractCatalogPacks(
                            catalog = JSONObject(catJson),
                            sourceUrl = catalogUrl,
                            isOriginServer = false
                        ).forEach { catalogPacks.put(it) }
                    } catch (catErr: Throwable) {
                        catalogError = catErr.message ?: catErr.javaClass.simpleName
                        Log.w(TAG, "Bootstrap verified, but catalog fetch from $catalogUrl failed: $catalogError", catErr)
                    }
                }
                val ret = JSObject()
                    .put("bootstrapUrl", bootstrapUrl)
                    .put("bootstrap", bootstrapObj)
                    .put("catalogPacks", catalogPacks)
                if (catalogError != null) {
                    ret.put("catalogError", catalogError)
                }
                call.resolve(ret)
            } catch (t: Throwable) {
                Log.w(TAG, "fetchSeedBootstrap failed for $bootstrapUrl: ${t.message}", t)
                call.reject("Bootstrap verification failed: ${t.message}", "BOOTSTRAP_VERIFY_FAILED")
            }
        }
    }

    @PluginMethod
    fun getCachedSeedBootstrap(call: PluginCall) {
        pluginScope.launch {
            val cached = NoSignalMeshBridge.getCachedBootstrap(context)
            if (cached == null) {
                call.resolve(JSObject().put("cached", false))
            } else {
                val raw = cached.optJSONObject("raw")
                val ret = JSObject()
                    .put("cached", raw != null)
                    .put("bootstrapUrl", cached.optString("bootstrapUrl", ""))
                if (raw != null) {
                    ret.put("bootstrap", normalizeBootstrapToJs(raw))
                }
                call.resolve(ret)
            }
        }
    }

    @PluginMethod
    fun requestSeedGateLease(call: PluginCall) {
        val seedGateUrl = call.getString("seedGateUrl")?.trim()
        val filename = call.getString("filename")?.trim()
        val blake3Root = call.getString("blake3Root")?.trim().orEmpty()
        if (seedGateUrl.isNullOrBlank() || filename.isNullOrBlank()) {
            call.reject("Missing seedGateUrl or filename", "INVALID_LEASE_REQUEST")
            return
        }
        val reqObj = JSONObject()
            .put("seed_gate_url", seedGateUrl)
            .put("requested_filename", filename)
            .put("requested_blake3_root", blake3Root)
            .apply {
                call.getString("inviteToken")?.takeIf { it.isNotBlank() }?.let { put("invite_token", it) }
                call.getString("relayUrl")?.takeIf { it.isNotBlank() }?.let { put("relay_url", it) }
            }

        pluginScope.launch {
            try {
                val respRaw = NoSignalMeshBridge.requestSeedGateLeaseJson(context, reqObj.toString())
                val resp = JSONObject(respRaw)
                val activePeers = JSArray()
                resp.optJSONArray("active_peers")?.let { peers ->
                    for (i in 0 until peers.length()) {
                        val p = peers.optJSONObject(i) ?: continue
                        activePeers.put(
                            JSObject()
                                .put("endpointId", p.optString("endpoint_id", p.optString("endpointId", "")))
                                .put("relayUrl", p.optString("relay_url", p.optString("relayUrl", "")))
                                .put("role", p.optString("role", "peer"))
                        )
                    }
                }
                val ret = JSObject()
                    .put("status", resp.optString("status", "granted"))
                    .put("activePeers", activePeers)
                resp.optString("presigned_url", resp.optString("presignedUrl", ""))
                    .takeIf { it.isNotBlank() }?.let { ret.put("presignedUrl", it) }
                if (resp.has("expires_in_seconds") || resp.has("expiresInSeconds")) {
                    ret.put("expiresInSeconds", resp.optInt("expires_in_seconds", resp.optInt("expiresInSeconds", 0)))
                }
                resp.optString("stage", "").takeIf { it.isNotBlank() }?.let { ret.put("stage", it) }
                resp.optString("lease_id", resp.optString("leaseId", ""))
                    .takeIf { it.isNotBlank() }?.let { ret.put("leaseId", it) }
                resp.optString("reason", "").takeIf { it.isNotBlank() }?.let { ret.put("reason", it) }
                resp.optString("message", "").takeIf { it.isNotBlank() }?.let { ret.put("message", it) }
                call.resolve(ret)
            } catch (t: Throwable) {
                call.resolve(
                    JSObject()
                        .put("status", "denied")
                        .put("reason", "lease_error")
                        .put("message", t.message ?: "Seed-Gate request failed")
                        .put("activePeers", JSArray())
                )
            }
        }
    }

    @PluginMethod
    fun fetchRemoteCatalog(call: PluginCall) {
        val baseUrl = call.getString("baseUrl")?.trim()
        if (baseUrl.isNullOrBlank()) {
            call.reject("Missing baseUrl", "INVALID_URL")
            return
        }
        pluginScope.launch {
            try {
                lanDiscovery.rememberLanServerUrl(baseUrl)
                val raw = NoSignalMeshBridge.fetchRemoteCatalogJson(context, baseUrl)
                val isOrigin = !isCatalogDocumentUrl(baseUrl)
                val packs = JSArray()
                extractCatalogPacks(JSONObject(raw), baseUrl, isOriginServer = isOrigin).forEach { packs.put(it) }
                call.resolve(JSObject().put("packs", packs))
            } catch (t: Throwable) {
                Log.w(TAG, "fetchRemoteCatalog failed for $baseUrl: ${t.message}", t)
                call.reject("Remote catalog fetch failed: ${t.message}", "CATALOG_FETCH_FAILED")
            }
        }
    }

    @PluginMethod
    fun scheduleOffPeakSync(call: PluginCall) {
        val earliestSec = call.getLong("earliestBeginEpochSeconds")
            ?: ((System.currentTimeMillis() / 1000L) + 3600L)
        val requiresPower = call.getBoolean("requiresExternalPower", true) ?: true
        val requiresUnmetered = call.getBoolean("requiresUnmeteredNetwork", true) ?: true
        val url = call.getString("url")?.trim()?.takeIf { it.isNotBlank() }
        val filename = call.getString("filename")?.trim()?.takeIf { it.isNotBlank() }
        val idxUrl = call.getString("idxUrl")?.trim()?.takeIf { it.isNotBlank() }
        val queuedItem = if (url != null && filename != null) {
            ZimDownloadWorker.OffPeakQueueItem(
                id = call.getString("id") ?: "offpeak_${System.currentTimeMillis()}",
                url = url,
                filename = filename,
                idxUrl = idxUrl
            )
        } else {
            null
        }
        val (taskId, pendingCount) = ZimDownloadWorker.scheduleOffPeakSync(
            context = context,
            earliestBeginEpochSeconds = earliestSec,
            requiresExternalPower = requiresPower,
            requiresUnmeteredNetwork = requiresUnmetered,
            queuedItem = queuedItem
        )
        call.resolve(
            JSObject()
                .put("scheduled", true)
                .put("taskIdentifier", taskId)
                .put("pendingCount", pendingCount)
        )
    }

    // -------------------------------------------------------------------------
    // Downloads, Iroh P2P Mesh Blob Pull & Range Slicing (7 methods)
    // -------------------------------------------------------------------------

    @PluginMethod
    fun startBackgroundDownload(call: PluginCall) {
        val id = call.getString("id") ?: "dl_${System.currentTimeMillis()}"
        val url = call.getString("url")?.trim()
        val filename = call.getString("filename") ?: "mission.zim"
        val idxUrl = call.getString("idxUrl")?.takeIf { it.isNotBlank() }
        val requireUnmetered = call.getBoolean("requiresUnmetered", false) ?: false
        val requireCharging = call.getBoolean("requiresCharging", false) ?: false
        val delaySeconds = (call.getInt("initialDelaySeconds", 0) ?: 0).toLong()
        if (url.isNullOrBlank()) {
            call.reject("Missing download url", "INVALID_URL")
            return
        }
        val rec = ZimDownloadWorker.enqueue(
            context = context,
            id = id,
            url = url,
            filename = filename,
            idxUrl = idxUrl,
            requireUnmetered = requireUnmetered,
            requireCharging = requireCharging,
            initialDelaySeconds = delaySeconds
        )
        call.resolve(rec.toJSObject())
    }

    @PluginMethod
    fun pullMeshBlob(call: PluginCall) {
        val id = call.getString("id")?.trim()?.takeIf { it.isNotBlank() }
            ?: "mesh_${System.currentTimeMillis()}"
        val blake3Root = call.getString("blake3Root")?.trim()
        val rawFilename = call.getString("filename")?.trim()
        val sizeBytes = call.getLong("sizeBytes") ?: call.getInt("sizeBytes")?.toLong() ?: 0L
        val seedsArr = call.getArray("meshSeeds")

        if (blake3Root.isNullOrBlank() || rawFilename.isNullOrBlank()) {
            call.reject("Missing blake3Root or filename for pullMeshBlob", "INVALID_MESH_PULL_ARGS")
            return
        }
        val filename = ZimDownloadWorker.sanitizeFilename(rawFilename)
        if (SafZimStorageManager.isPersonalTracksFilename(filename)) {
            call.reject("Disallowed filename for pullMeshBlob", "INVALID_FILENAME")
            return
        }

        val normalizedSeeds = JSONArray()
        if (seedsArr != null) {
            for (i in 0 until seedsArr.length()) {
                val s = seedsArr.optJSONObject(i) ?: continue
                val endpointId = s.optString("endpointId", s.optString("endpoint_id", "")).trim()
                if (endpointId.isEmpty()) continue
                val seedObj = JSONObject().put("endpoint_id", endpointId)
                val relayUrl = s.optString("relayUrl", s.optString("relay_url", "")).trim()
                if (relayUrl.isNotEmpty()) {
                    seedObj.put("relay_url", relayUrl)
                }
                val directAddrs = s.optJSONArray("directAddrs") ?: s.optJSONArray("direct_addrs")
                if (directAddrs != null && directAddrs.length() > 0) {
                    val addrsOut = JSONArray()
                    for (j in 0 until directAddrs.length()) {
                        directAddrs.optString(j)?.trim()?.takeIf { it.isNotEmpty() }?.let { addrsOut.put(it) }
                    }
                    if (addrsOut.length() > 0) {
                        seedObj.put("direct_addrs", addrsOut)
                    }
                }
                normalizedSeeds.put(seedObj)
            }
        }
        if (normalizedSeeds.length() == 0) {
            call.reject("At least one mesh seed peer is required for pullMeshBlob", "NO_MESH_SEEDS")
            return
        }

        val (outDir, storageOrigin) = SafZimStorageManager.primaryZimsDir(context)
        val finalFile = File(outDir, filename)

        ZimDownloadWorker.updateRecord(
            id = id,
            filename = filename,
            url = "iroh://$blake3Root",
            bytesWritten = 0L,
            totalBytes = if (sizeBytes > 0L) sizeBytes else -1L,
            state = "starting",
            transportPath = "iroh_p2p"
        )

        val job = pluginScope.launch(Dispatchers.IO) {
            val progressPoller = launch(Dispatchers.IO) {
                while (isActive) {
                    delay(250L)
                    if (ZimDownloadWorker.getStatus(id)?.state == "cancelled") {
                        NoSignalMeshBridge.cancelTransfer(blake3Root)
                        NoSignalMeshBridge.cancelTransfer(finalFile.absolutePath)
                        break
                    }
                    val snap = NoSignalMeshBridge.getActiveTransferProgressJson(blake3Root)
                        ?: NoSignalMeshBridge.getActiveTransferProgressJson(finalFile.absolutePath)
                        ?: continue
                    val written = snap.optLong("bytes_done", 0L)
                    val total = snap.optLong("bytes_total", sizeBytes).let { if (it > 0L) it else sizeBytes }
                    val livePath = snap.optString("transport_path", "").ifBlank { "iroh_p2p" }
                    ZimDownloadWorker.updateRecord(
                        id = id,
                        filename = filename,
                        url = "iroh://$blake3Root",
                        bytesWritten = written,
                        totalBytes = if (total > 0L) total else -1L,
                        state = "downloading",
                        transportPath = livePath
                    )
                }
            }
            try {
                ZimDownloadWorker.updateRecord(
                    id = id,
                    filename = filename,
                    url = "iroh://$blake3Root",
                    bytesWritten = 0L,
                    totalBytes = if (sizeBytes > 0L) sizeBytes else -1L,
                    state = "downloading",
                    transportPath = "iroh_p2p"
                )
                val overrideHandler = NoSignalMeshBridge.meshBlobPullHandler
                val outcome = if (overrideHandler != null) {
                    overrideHandler.invoke(
                        context,
                        id,
                        blake3Root,
                        sizeBytes.coerceAtLeast(0L),
                        normalizedSeeds.toString(),
                        finalFile.absolutePath
                    ) { written, total, transportPath ->
                        ZimDownloadWorker.updateRecord(
                            id = id,
                            filename = filename,
                            url = "iroh://$blake3Root",
                            bytesWritten = written,
                            totalBytes = if (total > 0L) total else sizeBytes,
                            state = "downloading",
                            transportPath = transportPath ?: "iroh_p2p"
                        )
                    }
                } else {
                    val rustRes = NoSignalMeshBridge.pullMeshBlobToFile(
                        context = context,
                        blake3Root = blake3Root,
                        expectedSize = sizeBytes.coerceAtLeast(0L),
                        seedPeersJson = normalizedSeeds.toString(),
                        outputPath = finalFile.absolutePath
                    )
                    NoSignalMeshBridge.MeshBlobPullOutcome(
                        outputPath = rustRes.outputPath,
                        bytesWritten = rustRes.bytesWritten.toLong(),
                        blake3Root = rustRes.blake3Root,
                        transportPath = rustRes.transportPath.ifBlank { "iroh_p2p" },
                        peerEndpointId = rustRes.peerEndpointId,
                        elapsedMs = rustRes.elapsedMs.toLong()
                    )
                }

                if (!isActive || ZimDownloadWorker.getStatus(id)?.state == "cancelled") {
                    ZimDownloadWorker.updateRecord(
                        id = id,
                        filename = filename,
                        url = "iroh://$blake3Root",
                        bytesWritten = outcome.bytesWritten,
                        totalBytes = if (sizeBytes > 0L) sizeBytes else outcome.bytesWritten,
                        state = "cancelled",
                        transportPath = outcome.transportPath
                    )
                    return@launch
                }

                SafZimStorageManager.clearBundledArchiveDeleted(context, finalFile.nameWithoutExtension)
                NoSignalMeshBridge.registerZimPath(
                    context = context,
                    path = finalFile.absolutePath,
                    idxPath = null,
                    storageOrigin = storageOrigin
                )
                val finalSize = finalFile.length().takeIf { it > 0L } ?: outcome.bytesWritten
                ZimDownloadWorker.updateRecord(
                    id = id,
                    filename = filename,
                    url = "iroh://$blake3Root",
                    bytesWritten = finalSize,
                    totalBytes = finalSize,
                    state = "completed",
                    localPath = finalFile.absolutePath,
                    transportPath = outcome.transportPath
                )
            } catch (t: Throwable) {
                val wasCancelled = !isActive || ZimDownloadWorker.getStatus(id)?.state == "cancelled"
                val state = if (wasCancelled) "cancelled" else "failed"
                Log.w(TAG, "pullMeshBlob($id, $filename) ended with state=$state: ${t.message}", t)
                ZimDownloadWorker.updateRecord(
                    id = id,
                    filename = filename,
                    url = "iroh://$blake3Root",
                    bytesWritten = ZimDownloadWorker.getStatus(id)?.bytesWritten ?: 0L,
                    totalBytes = if (sizeBytes > 0L) sizeBytes else -1L,
                    state = state,
                    error = if (wasCancelled) null else (t.message ?: t.javaClass.simpleName),
                    transportPath = ZimDownloadWorker.getStatus(id)?.transportPath ?: "iroh_p2p"
                )
            } finally {
                progressPoller.cancel()
                ZimDownloadWorker.clearExternalCancelCallback(id)
            }
        }

        ZimDownloadWorker.registerExternalCancelCallback(id) {
            NoSignalMeshBridge.cancelTransfer(blake3Root)
            NoSignalMeshBridge.cancelTransfer(finalFile.absolutePath)
            job.cancel()
        }

        call.resolve(
            JSObject()
                .put("id", id)
                .put("status", "starting")
                .put("state", "starting")
                .put("filename", filename)
                .put("transportPath", "iroh_p2p")
        )
    }

    @PluginMethod
    fun startRangeSliceDownload(call: PluginCall) {
        val id = call.getString("id") ?: "slice_${System.currentTimeMillis()}"
        val url = call.getString("url")?.trim()
        val idxUrl = call.getString("idxUrl")?.trim()
        val sliceFilename = call.getString("sliceFilename") ?: "slice_${System.currentTimeMillis()}.zim"
        val sliceTitle = call.getString("sliceTitle") ?: sliceFilename
        val requireUnmetered = call.getBoolean("requiresUnmetered", false) ?: false

        if (url.isNullOrBlank() || idxUrl.isNullOrBlank()) {
            call.reject("Missing url or idxUrl for range slice download", "INVALID_SLICE_REQUEST")
            return
        }

        val reqObj = buildRangeSliceRequestJson(
            url = url,
            idxUrl = idxUrl,
            sliceFilename = sliceFilename,
            sliceTitle = sliceTitle,
            bbox = call.getArray("bbox"),
            polygon = call.getArray("polygon"),
            maxZoom = call.getInt("maxZoom") ?: call.getInt("max_zoom"),
            paceCenter = call.getObject("paceCenter"),
            paceRings = call.getArray("paceRings")
        )

        val rec = ZimDownloadWorker.enqueueRangeSlice(
            context = context,
            id = id,
            url = url,
            sliceFilename = sliceFilename,
            sliceReqJson = reqObj.toString(),
            requireUnmetered = requireUnmetered
        )
        call.resolve(rec.toJSObject())
    }

    @PluginMethod
    fun getDownloadStatus(call: PluginCall) {
        val id = call.getString("id")?.trim()
        if (id.isNullOrBlank()) {
            call.resolve(JSObject())
            return
        }
        val rec = ZimDownloadWorker.getStatus(id)
        if (rec == null) {
            call.resolve(JSObject())
        } else {
            call.resolve(rec.toJSObject())
        }
    }

    @PluginMethod
    fun cancelDownload(call: PluginCall) {
        val id = call.getString("id")
        val count = ZimDownloadWorker.cancel(context, id)
        call.resolve(
            JSObject()
                .put("cancelled", count > 0)
                .put("count", count)
        )
    }

    @PluginMethod
    fun cancelAllDownloads(call: PluginCall) {
        val count = ZimDownloadWorker.cancelAll(context)
        call.resolve(
            JSObject()
                .put("cancelled", count > 0)
                .put("count", count)
        )
    }

    @PluginMethod
    fun getActiveDownloadCount(call: PluginCall) {
        call.resolve(JSObject().put("count", ZimDownloadWorker.getActiveCount()))
    }

    @PluginMethod
    fun getDeviceStorageInfo(call: PluginCall) {
        try {
            val (zimsDir, origin) = SafZimStorageManager.primaryZimsDir(context)
            val stat = StatFs(zimsDir.absolutePath)
            val availableBytes = stat.availableBytes
            val totalBytes = stat.totalBytes
            val safDirs = runCatching { SafZimStorageManager.listPersistedDirectories(context) }.getOrDefault(emptyList())
            val anyFat32Saf = safDirs.any { it.isFat32 }
            val volumeLabel = if (origin == "internal") "Internal Storage" else origin
            val payload = buildDeviceStorageInfo(
                availableBytes = availableBytes,
                totalBytes = totalBytes,
                isFat32 = anyFat32Saf && origin != "internal",
                volumeLabel = volumeLabel,
                storageOrigin = origin
            )
            call.resolve(payload)
        } catch (t: Throwable) {
            Log.w(TAG, "getDeviceStorageInfo failed: ${t.message}", t)
            call.resolve(
                buildDeviceStorageInfo(
                    availableBytes = 0L,
                    totalBytes = 0L,
                    isFat32 = false,
                    volumeLabel = "Internal Storage",
                    storageOrigin = "internal",
                    source = "fallback"
                )
            )
        }
    }

    @PluginMethod
    fun getNetworkStatus(call: PluginCall) {
        try {
            val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            if (cm == null) {
                call.resolve(
                    classifyNetworkState(
                        connected = false,
                        hasWifi = false,
                        hasCellular = false,
                        hasEthernet = false,
                        notMeteredCapability = false,
                        activeNetworkMetered = false,
                        dataSaverRestricted = false
                    )
                )
                return
            }
            val activeNetwork = cm.activeNetwork
            val caps = activeNetwork?.let { cm.getNetworkCapabilities(it) }
            val connected = activeNetwork != null && caps != null &&
                caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            val hasWifi = caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
            val hasCellular = caps?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) == true
            val hasEthernet = caps?.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) == true
            val notMeteredCap = caps?.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED) == true
            val activeMetered = cm.isActiveNetworkMetered
            val dataSaverRestricted = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                cm.restrictBackgroundStatus == ConnectivityManager.RESTRICT_BACKGROUND_STATUS_ENABLED
            } else {
                false
            }
            val downlinkMbps = caps?.linkDownstreamBandwidthKbps?.takeIf { it > 0 }?.let { it / 1000.0 }
            call.resolve(
                classifyNetworkState(
                    connected = connected,
                    hasWifi = hasWifi,
                    hasCellular = hasCellular,
                    hasEthernet = hasEthernet,
                    notMeteredCapability = notMeteredCap,
                    activeNetworkMetered = activeMetered,
                    dataSaverRestricted = dataSaverRestricted,
                    downlinkMbps = downlinkMbps
                )
            )
        } catch (t: Throwable) {
            Log.w(TAG, "getNetworkStatus failed: ${t.message}", t)
            call.resolve(
                classifyNetworkState(
                    connected = true,
                    hasWifi = false,
                    hasCellular = false,
                    hasEthernet = false,
                    notMeteredCapability = true,
                    activeNetworkMetered = false,
                    dataSaverRestricted = false
                )
            )
        }
    }

    // -------------------------------------------------------------------------
    // Tracks & Biometric Auth (3 canonical + 3 helpers/aliases)
    // -------------------------------------------------------------------------

    @PluginMethod
    fun startTrackRecording(call: PluginCall) {
        val hasFine = ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_FINE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED
        if (!hasFine) {
            requestPermissionForAlias("location", call, "onTrackLocationPermissionResult")
            return
        }
        proceedStartTrackRecording(call)
    }

    @PermissionCallback
    private fun onTrackLocationPermissionResult(call: PluginCall) {
        val hasLocation =
            ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_FINE_LOCATION) ==
                PackageManager.PERMISSION_GRANTED ||
                ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_COARSE_LOCATION) ==
                PackageManager.PERMISSION_GRANTED
        if (!hasLocation) {
            call.reject("Location permission denied for GPS track recording", "PERMISSION_DENIED")
            return
        }
        proceedStartTrackRecording(call)
    }

    private fun proceedStartTrackRecording(call: PluginCall) {
        val trackId = call.getString("trackId") ?: "track_${System.currentTimeMillis()}"
        val intent = Intent(context, TrackForegroundService::class.java).apply {
            putExtra(TrackForegroundService.EXTRA_TRACK_ID, trackId)
        }
        try {
            context.startForegroundService(intent)
            call.resolve(JSObject().put("trackId", trackId).put("recording", true))
        } catch (se: SecurityException) {
            Log.e(TAG, "Failed to start TrackForegroundService: ${se.message}", se)
            call.reject("Location foreground service permission denied: ${se.message}", "PERMISSION_DENIED")
        } catch (t: Throwable) {
            Log.e(TAG, "Failed to start TrackForegroundService: ${t.message}", t)
            call.reject("Failed to start track recording: ${t.message}", "TRACK_START_FAILED")
        }
    }

    @PluginMethod
    fun stopTrackRecording(call: PluginCall) {
        val gpxPath = TrackForegroundService.lastGpxPath
        val intent = Intent(context, TrackForegroundService::class.java)
        context.stopService(intent)
        val ret = JSObject()
            .put("recording", false)
            .put("pointCount", TrackForegroundService.getPointCount())
            .put("durationSeconds", TrackForegroundService.getDurationSeconds())
            .put("distanceMeters", TrackForegroundService.getDistanceMeters())
        if (gpxPath != null) {
            ret.put("gpxPath", gpxPath)
        }
        call.resolve(ret)
    }

    @PluginMethod
    fun getTrackRecordingStatus(call: PluginCall) {
        val ret = JSObject()
            .put("recording", TrackForegroundService.isRecording())
            .put("pointCount", TrackForegroundService.getPointCount())
            .put("durationSeconds", TrackForegroundService.getDurationSeconds())
            .put("distanceMeters", TrackForegroundService.getDistanceMeters())
        TrackForegroundService.activeTrackId?.let { ret.put("trackId", it) }
        TrackForegroundService.lastGpxPath?.let { ret.put("gpxPath", it) }
        call.resolve(ret)
    }

    @PluginMethod
    fun exportTrackGpx(call: PluginCall) {
        val trackId = call.getString("trackId") ?: TrackForegroundService.activeTrackId
        val candidate = when {
            !trackId.isNullOrBlank() -> File(File(context.filesDir, "tracks"), "${TrackForegroundService.sanitizeTrackId(trackId)}.gpx")
            TrackForegroundService.lastGpxPath != null -> File(TrackForegroundService.lastGpxPath!!)
            else -> null
        }
        if (candidate == null || !candidate.isFile) {
            call.resolve(
                JSObject()
                    .put("ok", false)
                    .put("error", "No recorded GPX track found")
            )
            return
        }
        val gpxXml = TrackForegroundService.readGpxXmlSnapshot(candidate)
        call.resolve(
            JSObject()
                .put("ok", true)
                .put("gpxPath", candidate.absolutePath)
                .put("gpx", gpxXml)
                .put("gpxXml", gpxXml)
                .put("pointCount", TrackForegroundService.getPointCount())
        )
    }

    @PluginMethod
    fun authenticateOperator(call: PluginCall) {
        val hostActivity = activity as? FragmentActivity
        if (hostActivity == null) {
            call.resolve(
                JSObject()
                    .put("authenticated", false)
                    .put("method", NoSignalBiometricGuard.METHOD_NAME)
                    .put("error", "Host activity unavailable for biometric prompt")
            )
            return
        }
        val reason = call.getString("reason") ?: "Authenticate to unlock local map controls"
        val title = call.getString("title") ?: "Operator Authentication"
        val subtitle = call.getString("subtitle")
        val requireEnrolled = call.getBoolean("requireEnrolledCredential", false) ?: false

        NoSignalBiometricGuard.authenticateOperator(
            activity = hostActivity,
            reason = reason,
            title = title,
            subtitle = subtitle,
            allowUnlockedDevice = !requireEnrolled
        ) { result ->
            val ret = JSObject()
                .put("authenticated", result.authenticated)
                .put("method", result.method)
            if (result.error != null) ret.put("error", result.error)
            if (result.errorCode != null) ret.put("errorCode", result.errorCode)
            if (result.warning != null) ret.put("warning", result.warning)
            call.resolve(ret)
        }
    }

    @PluginMethod
    fun authenticateBiometric(call: PluginCall) {
        authenticateOperator(call)
    }

    // -------------------------------------------------------------------------
    // NoSignalDrop Transport (8 canonical + 4 aliases)
    // -------------------------------------------------------------------------

    @PluginMethod
    fun startLocalDropHotspot(call: PluginCall) {
        val requiredPermission = NoSignalDropHotspotManager.requiredHotspotPermission()
        val granted = ContextCompat.checkSelfPermission(context, requiredPermission) ==
            PackageManager.PERMISSION_GRANTED
        if (!granted) {
            val alias = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                "nearbyWifi"
            } else {
                "location"
            }
            requestPermissionForAlias(alias, call, "onHotspotPermissionResult")
            return
        }
        proceedStartLocalDropHotspot(call)
    }

    @PermissionCallback
    private fun onHotspotPermissionResult(call: PluginCall) {
        val requiredPermission = NoSignalDropHotspotManager.requiredHotspotPermission()
        val granted = ContextCompat.checkSelfPermission(context, requiredPermission) ==
            PackageManager.PERMISSION_GRANTED
        if (!granted) {
            call.reject(
                "Missing required Wi-Fi permission ($requiredPermission) to start LocalOnlyHotspot",
                "PERMISSION_REQUIRED"
            )
            return
        }
        proceedStartLocalDropHotspot(call)
    }

    private fun proceedStartLocalDropHotspot(call: PluginCall) {
        val missionName = call.getString("missionName") ?: "Field Drop"
        hotspotManager.startHotspot(
            onStarted = { info ->
                NoSignalDropForegroundService.start(
                    context = context,
                    missionName = missionName,
                    ssid = info.ssid,
                    peerCount = 0,
                    verifiedBytesPerSec = 0L
                )
                val manifestRoot = call.getString("manifestRoot")
                    ?: NoSignalMeshBridge.getActiveDropSession()?.manifestRoot
                var dropPort = NoSignalMeshBridge.getDropHttpStatus()?.port?.toInt() ?: 0
                if (dropPort <= 0 && !manifestRoot.isNullOrBlank()) {
                    try {
                        val dropStatus = NoSignalMeshBridge.startDropHttpListener(context, 0, manifestRoot)
                        dropPort = dropStatus.port.toInt()
                    } catch (err: Throwable) {
                        Log.w(TAG, "startDropHttpListener failed for manifestRoot=$manifestRoot: ${err.message}")
                    }
                }
                startDropTelemetryMonitor(info.gatewayIp)
                val tuple = JSArray().apply { info.wifiTuple.forEach { put(it) } }
                val ret = JSObject()
                    .put("active", true)
                    .put("transport", "android_local_only_hotspot")
                    .put("ssid", info.ssid)
                    .put("password", info.password)
                    .put("security", info.security)
                    .put("gatewayIp", info.gatewayIp)
                    .put("dropPort", dropPort)
                    .put("wifiTuple", tuple)
                    .put("wifiQrString", info.wifiQrString)
                    .put("idleLimitSeconds", NoSignalDropHotspotManager.IDLE_AUTO_STOP_SECONDS)
                    .put("minBatteryPct", NoSignalDropHotspotManager.MIN_BATTERY_PCT)
                    .put("requiresCellSignal", false)
                call.resolve(ret)
            },
            onError = { code, message ->
                call.reject(message, code)
            }
        )
    }

    @PluginMethod
    fun startLocalHotspot(call: PluginCall) {
        startLocalDropHotspot(call)
    }

    @PluginMethod
    fun stopLocalDropHotspot(call: PluginCall) {
        val reason = call.getString("reason") ?: "user_stopped"
        stopDropTelemetryMonitor()
        NoSignalMeshBridge.stopDropHttpListener()
        hotspotManager.stopHotspot(reason)
        NoSignalDropForegroundService.stop(context, reason)
        call.resolve(
            JSObject()
                .put("active", false)
                .put("reason", reason)
        )
    }

    @PluginMethod
    fun stopLocalHotspot(call: PluginCall) {
        stopLocalDropHotspot(call)
    }

    @PluginMethod
    fun joinDropHotspot(call: PluginCall) {
        val ssid = call.getString("ssid")
        val password = call.getString("password") ?: ""
        val security = call.getString("security") ?: "WPA2"
        val timeoutMs = call.getInt("timeoutMs", NoSignalDropReceiver.DEFAULT_JOIN_TIMEOUT_MS)
            ?: NoSignalDropReceiver.DEFAULT_JOIN_TIMEOUT_MS

        if (ssid.isNullOrBlank()) {
            call.reject("Missing hotspot ssid", "INVALID_WIFI_CREDENTIALS")
            return
        }

        dropReceiver.joinHotspot(
            ssid = ssid,
            password = password,
            security = security,
            timeoutMs = timeoutMs,
            onJoined = { info ->
                val ret = JSObject()
                    .put("joined", true)
                    .put("ssid", info.ssid)
                    .put("security", info.security)
                    .put("transport", "android_wifi_network_specifier")
                    .put("bound", info.bound)
                    .put("preservesCellular", info.preservesCellular)
                if (info.gatewayIp != null) {
                    ret.put("gatewayIp", info.gatewayIp)
                }
                call.resolve(ret)
            },
            onError = { code, message ->
                call.reject(message, code)
            }
        )
    }

    @PluginMethod
    fun connectToHotspot(call: PluginCall) {
        joinDropHotspot(call)
    }

    @PluginMethod
    fun leaveDropHotspot(call: PluginCall) {
        dropReceiver.leaveHotspot()
        call.resolve(
            JSObject()
                .put("joined", false)
                .put("bound", false)
        )
    }

    @PluginMethod
    fun disconnectFromHotspot(call: PluginCall) {
        leaveDropHotspot(call)
    }

    @PluginMethod
    fun startMultipeerDrop(call: PluginCall) {
        call.resolve(
            JSObject()
                .put("active", false)
                .put("serviceType", "nosignaldrop")
                .put("missionName", call.getString("missionName") ?: "")
                .put("manifestRoot", call.getString("manifestRoot") ?: "")
                .put("peerCount", 0)
                .put("transport", "android_local_only_hotspot")
        )
    }

    @PluginMethod
    fun stopMultipeerDrop(call: PluginCall) {
        call.resolve(JSObject().put("active", false))
    }

    @PluginMethod
    fun getDropTransportState(call: PluginCall) {
        val netState = hotspotManager.getNetworkState()
        val session = hotspotManager.getActiveSession()
        val joined = dropReceiver.getJoinedInfo()
        val dropHttp = NoSignalMeshBridge.getDropHttpStatus()
        val onSharedLan = netState.onSharedLan
        val transport = if (onSharedLan && session == null) {
            "lan_direct"
        } else {
            "android_local_only_hotspot"
        }
        val peerCount = if (session != null) liveDropPeerCount else 0
        val bytesPerSec = if (session != null) liveDropVerifiedBytesPerSec else 0L

        val ret = JSObject()
            .put("platform", "android")
            .put("transport", transport)
            .put("hotspotActive", session != null)
            .put("multipeerActive", false)
            .put("peerCount", peerCount)
            .put("receiverJoined", joined != null)
            .put("onSharedLan", onSharedLan)
            .put("hasCellSignal", netState.hasCellSignal)
            .put("requiresHotspot", !onSharedLan || session != null)
            .put("embedWifiTuple", !onSharedLan || session != null)
            .put("supportsOneScanQr", true)
            .put("stockCameraFallback", !onSharedLan || session != null)
            .put("fallbackHttpPath", "/drop")
            .put("dropPort", dropHttp?.port?.toInt() ?: 0)
            .put("activePeers", peerCount)
            .put("verifiedBytesPerSec", bytesPerSec)

        if (session != null) {
            val tuple = JSArray().apply { session.wifiTuple.forEach { put(it) } }
            ret.put("ssid", session.ssid)
            ret.put("gatewayIp", session.gatewayIp)
            ret.put("wifiTuple", tuple)
            ret.put("wifiQrString", session.wifiQrString)
        } else if (joined != null) {
            ret.put("ssid", joined.ssid)
            if (joined.gatewayIp != null) {
                ret.put("gatewayIp", joined.gatewayIp)
            }
        }
        call.resolve(ret)
    }

    @PluginMethod
    fun getDropBatteryState(call: PluginCall) {
        val state = hotspotManager.evaluateCurrentGuardrails()
        val reasons = JSArray().apply { state.reasons.forEach { put(it) } }
        val warnings = JSArray().apply { state.warnings.forEach { put(it) } }
        val ret = JSObject()
            .put("batteryPct", state.batteryPct)
            .put("charging", state.isCharging)
            .put("isCharging", state.isCharging)
            .put("idleSeconds", state.idleSeconds)
            .put("idleLimitSeconds", NoSignalDropHotspotManager.IDLE_AUTO_STOP_SECONDS)
            .put("minBatteryPct", NoSignalDropHotspotManager.MIN_BATTERY_PCT)
            .put("lowBatteryWarning", state.batteryPct < NoSignalDropHotspotManager.MIN_BATTERY_PCT)
            .put("shouldStopSharing", state.shouldStop)
            .put("shouldStop", state.shouldStop)
            .put("allowSeeding", state.allowSeeding)
            .put("reasons", reasons)
            .put("warnings", warnings)
        call.resolve(ret)
    }

    private fun startDropTelemetryMonitor(gatewayIp: String) {
        stopDropTelemetryMonitor()
        val subnetPrefix = gatewayIp.substringBeforeLast('.', "")
        dropTelemetryJob = pluginScope.launch(Dispatchers.IO) {
            var lastPeerCount = -1
            var lastBytesPerSec = -1L
            var lastTxBytes = readApTxBytes()
            var lastSampleMs = System.currentTimeMillis()
            while (isActive && hotspotManager.isActive()) {
                delay(3_000L)
                val nowMs = System.currentTimeMillis()
                val elapsedMs = (nowMs - lastSampleMs).coerceAtLeast(1L)
                val curTxBytes = readApTxBytes()
                val deltaBytes = (curTxBytes - lastTxBytes).coerceAtLeast(0L)
                val rate = (deltaBytes * 1000L) / elapsedMs
                lastTxBytes = curTxBytes
                lastSampleMs = nowMs

                val peers = countReachableHotspotPeers(subnetPrefix, gatewayIp)
                liveDropPeerCount = peers
                liveDropVerifiedBytesPerSec = rate
                if (peers > 0 || rate > 0L) {
                    hotspotManager.recordActivity()
                }
                if (peers != lastPeerCount || rate != lastBytesPerSec) {
                    lastPeerCount = peers
                    lastBytesPerSec = rate
                    NoSignalDropForegroundService.updateStats(context, peers, rate)
                }
            }
        }
    }

    private fun stopDropTelemetryMonitor() {
        dropTelemetryJob?.cancel()
        dropTelemetryJob = null
        liveDropPeerCount = 0
        liveDropVerifiedBytesPerSec = 0L
    }

    private fun countReachableHotspotPeers(subnetPrefix: String, gatewayIp: String): Int {
        if (subnetPrefix.isEmpty()) return 0
        return runCatching {
            val arp = File("/proc/net/arp")
            if (!arp.isFile) return 0
            arp.readLines()
                .drop(1)
                .count { line ->
                    val cols = line.trim().split(Regex("\\s+"))
                    cols.size >= 4 &&
                        cols[0].startsWith("$subnetPrefix.") &&
                        cols[0] != gatewayIp &&
                        cols[2] != "0x0"
                }
        }.getOrDefault(0)
    }

    private fun readApTxBytes(): Long {
        return runCatching {
            val netDev = File("/proc/net/dev")
            if (!netDev.isFile) return 0L
            var total = 0L
            for (line in netDev.readLines().drop(2)) {
                val colon = line.indexOf(':')
                if (colon <= 0) continue
                val iface = line.substring(0, colon).trim().lowercase(Locale.US)
                if (!iface.startsWith("ap") && !iface.startsWith("swlan") && !iface.startsWith("softap") && iface != "wlan1") {
                    continue
                }
                val stats = line.substring(colon + 1).trim().split(Regex("\\s+"))
                // /proc/net/dev column 8 (0-indexed after iface:) is TX bytes
                val txBytes = stats.getOrNull(8)?.toLongOrNull() ?: 0L
                total += txBytes
            }
            total
        }.getOrDefault(0L)
    }

    // -------------------------------------------------------------------------
    // Embedded NoSignalMesh UniFFI Methods (9 canonical)
    // -------------------------------------------------------------------------

    @PluginMethod
    fun startMeshNode(call: PluginCall) {
        val relayMode = call.getString("relayMode") ?: "disabled"
        pluginScope.launch {
            call.resolve(NoSignalMeshBridge.startMeshNode(context, relayMode))
        }
    }

    @PluginMethod
    fun stopMeshNode(call: PluginCall) {
        pluginScope.launch {
            call.resolve(NoSignalMeshBridge.stopMeshNode())
        }
    }

    @PluginMethod
    fun getMeshStatus(call: PluginCall) {
        call.resolve(NoSignalMeshBridge.getMeshStatus())
    }

    @PluginMethod
    fun startMeshLanDrop(call: PluginCall) {
        val zimPath = call.getString("zimPath")?.trim()
        val missionName = call.getString("missionName")?.takeIf { it.isNotBlank() }
        if (zimPath.isNullOrBlank()) {
            call.reject("Missing zimPath", "INVALID_PATH")
            return
        }
        pluginScope.launch {
            try {
                val res = NoSignalMeshBridge.startLanDrop(context, zimPath, missionName)
                call.resolve(
                    JSObject()
                        .put("blake3Root", res.blake3Root)
                        .put("sizeBytes", res.sizeBytes.toLong())
                        .put("blobTicket", res.blobTicket)
                        .put("compactUri", res.compactUri)
                        .put("qrUri", res.qrUri)
                )
            } catch (t: Throwable) {
                call.reject("startMeshLanDrop failed: ${t.message}", "MESH_LAN_DROP_FAILED")
            }
        }
    }

    @PluginMethod
    fun startMeshDropSession(call: PluginCall) {
        val manifestRoot = call.getString("manifestRoot")?.trim()
        val idleTimeoutSecs = (call.getInt("idleTimeoutSecs", 600) ?: 600).toLong()
        val minBatteryPct = call.getInt("minBatteryPct", 20) ?: 20
        if (manifestRoot.isNullOrBlank()) {
            call.reject("Missing manifestRoot", "INVALID_MANIFEST_ROOT")
            return
        }
        pluginScope.launch {
            try {
                val info = NoSignalMeshBridge.startDropSession(
                    context = context,
                    manifestRoot = manifestRoot,
                    idleTimeoutSecs = idleTimeoutSecs,
                    minBatteryPct = minBatteryPct
                )
                var dropPort = 0
                try {
                    val httpStatus = NoSignalMeshBridge.startDropHttpListener(context, 0, info.manifestRoot)
                    dropPort = httpStatus.port.toInt()
                } catch (err: Throwable) {
                    Log.w(TAG, "startDropHttpListener failed in startMeshDropSession: ${err.message}")
                }
                call.resolve(
                    JSObject()
                        .put("active", info.active)
                        .put("sessionId", info.sessionId)
                        .put("manifestRoot", info.manifestRoot)
                        .put("allowedRootsCount", info.allowedRootsCount.toInt())
                        .put("dropPort", dropPort)
                )
            } catch (t: Throwable) {
                call.resolve(
                    JSObject()
                        .put("active", false)
                        .put("manifestRoot", manifestRoot)
                        .put("error", t.message ?: "startMeshDropSession failed")
                )
            }
        }
    }

    @PluginMethod
    fun stopMeshDropSession(call: PluginCall) {
        pluginScope.launch {
            stopDropTelemetryMonitor()
            NoSignalMeshBridge.stopDropSession()
            call.resolve(JSObject().put("active", false))
        }
    }

    @PluginMethod
    fun pullMeshZimIdxRanges(call: PluginCall) {
        val ticketOrUri = call.getString("ticketOrUri")?.trim()
        val zimIdxJson = call.getString("zimIdxJson")
        val west = call.getDouble("west")
        val south = call.getDouble("south")
        val east = call.getDouble("east")
        val north = call.getDouble("north")
        val maxZoom = call.getInt("maxZoom")
        val outDir = call.getString("outDir")
            ?: File(context.filesDir, "nosignal/pulls/${System.currentTimeMillis()}").absolutePath

        if (ticketOrUri.isNullOrBlank() || zimIdxJson.isNullOrBlank() ||
            west == null || south == null || east == null || north == null
        ) {
            call.reject("Missing required pullMeshZimIdxRanges arguments", "INVALID_PULL_ARGS")
            return
        }

        pluginScope.launch {
            try {
                val res = NoSignalMeshBridge.pullZimIdxRanges(
                    context = context,
                    ticketOrUri = ticketOrUri,
                    zimIdxJson = zimIdxJson,
                    west = west,
                    south = south,
                    east = east,
                    north = north,
                    maxZoom = maxZoom,
                    outDir = outDir
                )
                call.resolve(
                    JSObject()
                        .put("blake3Root", res.blake3Root)
                        .put("tilesExtracted", res.tilesExtracted.toInt())
                        .put("bytesExtracted", res.bytesExtracted.toLong())
                        .put("outDir", res.outDir)
                )
            } catch (t: Throwable) {
                call.reject("pullMeshZimIdxRanges failed: ${t.message}", "MESH_RANGE_PULL_FAILED")
            }
        }
    }

    @PluginMethod
    fun encodeMeshQr(call: PluginCall) {
        val payloadJson = call.getString("payloadJson")
        if (payloadJson.isNullOrBlank()) {
            call.reject("Missing payloadJson", "INVALID_QR_PAYLOAD")
            return
        }
        pluginScope.launch {
            try {
                val encoded = NoSignalMeshBridge.encodeMissionQr(payloadJson)
                call.resolve(
                    JSObject()
                        .put("uri", encoded.uri)
                        .put("bytes", encoded.bytes.toInt())
                        .put("mode", encoded.mode)
                        .put("qrSvg", encoded.qrSvg)
                )
            } catch (t: Throwable) {
                call.reject("encodeMeshQr failed: ${t.message}", "ENCODE_QR_FAILED")
            }
        }
    }

    @PluginMethod
    fun decodeMeshQr(call: PluginCall) {
        val uri = call.getString("uri")
        if (uri.isNullOrBlank()) {
            call.reject("Missing uri", "INVALID_QR_URI")
            return
        }
        pluginScope.launch {
            try {
                val payloadJson = NoSignalMeshBridge.decodeMissionQr(uri)
                call.resolve(JSObject().put("payloadJson", payloadJson))
            } catch (t: Throwable) {
                call.reject("decodeMeshQr failed: ${t.message}", "DECODE_QR_FAILED")
            }
        }
    }

    /**
     * Strictly LAN/local HTTP/1.1 proxy executed over raw sockets/SSLSocket so Android WebView
     * (`https://localhost`, `allowMixedContent=false`) and loopback-only `network_security_config.xml`
     * can talk to local NoSignalMesh / NOMAD / Mission Slicer nodes without permitting cleartext
     * traffic to public internet hosts.
     */
    @PluginMethod
    fun proxyLanHttpRequest(call: PluginCall) {
        val url = call.getString("url")?.trim()
        if (url.isNullOrBlank()) {
            call.reject("Missing url", "INVALID_URL")
            return
        }
        val method = call.getString("method") ?: "GET"
        val bodyStr = call.getString("body")
        val timeoutMs = call.getInt("timeoutMs", 10_000) ?: 10_000
        val binary = call.getBoolean("binary", false) ?: false
        val headersMap = linkedMapOf<String, String>()
        call.getObject("headers")?.let { hdrObj ->
            val keys = hdrObj.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                val v = hdrObj.optString(k, "")
                if (k.isNotBlank() && v.isNotBlank()) {
                    headersMap[k] = v
                }
            }
        }
        pluginScope.launch {
            try {
                val resp = lanDiscovery.executeLanHttpProxy(
                    rawUrl = url,
                    method = method,
                    headers = headersMap,
                    bodyBytes = bodyStr?.toByteArray(Charsets.UTF_8),
                    timeoutMs = timeoutMs
                )
                val hdrJs = JSObject()
                resp.headers.forEach { (k, v) -> hdrJs.put(k, v) }
                val ret = JSObject()
                    .put("status", resp.status)
                    .put("statusText", resp.statusText)
                    .put("ok", resp.status in 200..299)
                    .put("headers", hdrJs)
                if (binary) {
                    ret.put(
                        "bodyBase64",
                        android.util.Base64.encodeToString(resp.bodyBytes, android.util.Base64.NO_WRAP)
                    )
                } else {
                    ret.put("bodyText", String(resp.bodyBytes, Charsets.UTF_8))
                }
                call.resolve(ret)
            } catch (t: Throwable) {
                call.reject("LAN HTTP proxy failed: ${t.message}", "LAN_HTTP_PROXY_FAILED")
            }
        }
    }

    companion object {
        private const val TAG = "NoSignalNativePlugin"
        const val OFFICIAL_BOOTSTRAP_PUBKEY_HEX =
            "8ac279054ac5f08f94328fdd5aac058a05aff1a33f081aae2d594afff7561545"

        internal fun isOfficialBootstrapUrl(url: String): Boolean {
            val host = runCatching { java.net.URI(url.trim()).host?.lowercase(Locale.US) }.getOrNull()
            return host == "bootstrap.nosignalmaps.com"
        }

        internal fun isCatalogDocumentUrl(url: String): Boolean {
            val clean = url.substringBefore('?').substringBefore('#').trim().lowercase(Locale.US)
            return clean.endsWith(".json")
        }

        internal fun normalizeBootstrapToJs(raw: JSONObject): JSObject {
            val payload = raw.optJSONObject("payload") ?: raw
            val seedsOut = JSArray()
            val seeds = payload.optJSONArray("mesh_seeds") ?: payload.optJSONArray("meshSeeds")
            if (seeds != null) {
                for (i in 0 until seeds.length()) {
                    val s = seeds.optJSONObject(i) ?: continue
                    val seedJs = JSObject()
                        .put("endpointId", s.optString("endpoint_id", s.optString("endpointId", "")))
                        .put("relayUrl", s.optString("relay_url", s.optString("relayUrl", "")))
                        .put("role", s.optString("role", "seed"))
                    val directAddrs = s.optJSONArray("direct_addrs") ?: s.optJSONArray("directAddrs")
                    if (directAddrs != null && directAddrs.length() > 0) {
                        val jsAddrs = JSArray()
                        for (j in 0 until directAddrs.length()) {
                            directAddrs.optString(j)?.takeIf { it.isNotBlank() }?.let { jsAddrs.put(it) }
                        }
                        if (jsAddrs.length() > 0) {
                            seedJs.put("directAddrs", jsAddrs)
                        }
                    }
                    seedsOut.put(seedJs)
                }
            }
            val mirrorsOut = JSArray()
            val mirrors = payload.optJSONArray("http_mirrors") ?: payload.optJSONArray("httpMirrors")
            if (mirrors != null) {
                for (i in 0 until mirrors.length()) {
                    val m = mirrors.optJSONObject(i) ?: continue
                    mirrorsOut.put(
                        JSObject()
                            .put("id", m.optString("id", "mirror_$i"))
                            .put("label", m.optString("label", m.optString("id", "Mirror")))
                            .put("url", m.optString("url", ""))
                            .put("priority", m.optInt("priority", i))
                    )
                }
            }
            val out = JSObject()
                .put("schema", payload.optString("schema", "nosignal.bootstrap.v1"))
                .put("channel", payload.optString("channel", "stable"))
                .put("catalogSeq", payload.optLong("catalog_seq", payload.optLong("catalogSeq", 0L)))
                .put("issuedAt", payload.optString("issued_at", payload.optString("issuedAt", "")))
                .put("expiresAt", payload.optString("expires_at", payload.optString("expiresAt", "")))
                .put("meshSeeds", seedsOut)
                .put("httpMirrors", mirrorsOut)
                .put("publisherPubkey", raw.optString("publisher_pubkey", raw.optString("publisherPubkey", "")))
                .put("signatureAlg", raw.optString("signature_alg", raw.optString("signatureAlg", "ed25519")))
                .put("signature", raw.optString("signature", ""))

            val gate = payload.optJSONObject("seed_gate") ?: payload.optJSONObject("seedGate")
            if (gate != null) {
                out.put(
                    "seedGate",
                    JSObject()
                        .put("url", gate.optString("url", ""))
                        .put("requiresToken", gate.optBoolean("requires_token", gate.optBoolean("requiresToken", false)))
                )
            }
            val catalogUrl = payload.optString("catalog_url", payload.optString("catalogUrl", ""))
            if (catalogUrl.isNotBlank()) {
                out.put("catalogUrl", catalogUrl)
            }
            return out
        }

        internal fun normalizeCatalogProject(
            rawProject: String?,
            layerKind: String?,
            filename: String
        ): String {
            fun classify(raw: String?): String? {
                val t = raw?.trim()?.lowercase(Locale.US) ?: return null
                if (t.isEmpty()) return null
                return when {
                    t == "terrain-uhd" || t == "terrain_uhd" -> "terrain"
                    t == "marine-uhd" || t == "marine_uhd" || t == "marine-s102-uhd" || t == "marine_s102_uhd" || t == "s102-uhd" -> "marinezim"
                    t == "basemap" || t == "world_base" || t == "world-base" -> "basemap"
                    t == "viewer" || t == "ui" || t == "ui_pack" || t == "apps" -> "viewer"
                    t == "knowledge" || t == "wiki" || t == "kiwix" -> "knowledge"
                    t == "routing" || t == "routing-szci" || t == "routing_szci" || t == "szci-routing" || t == "szci_routing" || t == "szci" || t.startsWith("routing-") || t.startsWith("routing_") -> "routing"
                    t == "addresses" || t == "address" || t.contains("address") -> "addresses"
                    t == "streetzim" || t == "streets" || t == "streets-vector" || t == "streets_vector" || t.startsWith("streets-") || t.startsWith("streets_") -> "streetzim"
                    t == "pois" || t == "poi" || t.startsWith("pois_") || t.startsWith("pois-") -> "pois"
                    t == "boundaries" || t == "boundary" || t == "lands" || t == "public-lands" || t == "public_lands" -> "boundaries"
                    t == "landcover" || t == "land-cover" || t == "land_cover" || t == "rf_clutter" || t == "rf-clutter" -> "landcover"
                    t == "ham" || t == "hamzim" || t == "rf" -> "ham"
                    t == "trails" || t == "trail" || t == "trailzim" || t.startsWith("trails_") || t.startsWith("trails-") -> "trails"
                    t == "imagery" || t == "naip" || t == "satellite" || t == "ortho" -> "imagery"
                    t == "marinezim" || t == "marine" || t.startsWith("marine") -> "marinezim"
                    t == "terrain" || t == "terrazim" -> "terrain"
                    else -> null
                }
            }
            val fn = filename.lowercase(Locale.US)
            val fromFn = when {
                fn.contains("world_base") || fn.contains("basemap") -> "basemap"
                fn.contains("viewer") || fn.contains("_ui_") -> "viewer"
                fn.startsWith("nosignal_routing") || fn.startsWith("routing_") || fn.contains("_routing_") -> "routing"
                fn.startsWith("nosignal_addresses") || fn.startsWith("addresses_") || fn.startsWith("overture_addresses") || fn.contains("_addresses_") -> "addresses"
                fn.startsWith("nosignal_streets") || fn.startsWith("streetzim") || fn.contains("_streets_") -> "streetzim"
                fn.startsWith("nosignal_pois") || fn.contains("_pois_") -> "pois"
                fn.startsWith("nosignal_lands") || fn.startsWith("nosignal_boundaries") -> "boundaries"
                fn.startsWith("nosignal_landcover") || fn.startsWith("rf_clutter") -> "landcover"
                fn.startsWith("ham_") || fn.startsWith("hamzim_") || fn.startsWith("nosignal_ham") -> "ham"
                fn.contains("trails") -> "trails"
                fn.contains("imagery") || fn.contains("naip") -> "imagery"
                fn.contains("marine") -> "marinezim"
                else -> "terrain"
            }
            val fromProj = classify(rawProject)
            val fromLk = classify(layerKind)
            if (fromProj == "knowledge") return "knowledge"
            if (fromProj != null && fromProj != "terrain") return fromProj
            if (fromLk != null && fromLk != "terrain") return fromLk
            if (fromFn != "terrain") return fromFn
            return fromProj ?: fromLk ?: "terrain"
        }

        /**
         * Parses `nosignal.bootstrap.v1` / `catalog.json` or HTTP origin `/api/catalog.json`
         * pack entries cleanly WITHOUT fabricating broken `/v1/catalog.json/downloads/<file>` URLs.
         */
        internal fun extractCatalogPacks(
            catalog: JSONObject,
            sourceUrl: String,
            isOriginServer: Boolean = !isCatalogDocumentUrl(sourceUrl)
        ): List<JSObject> {
            val cleanBase = sourceUrl.trim().trimEnd('/')
            val allowOriginRelative = isOriginServer && !isCatalogDocumentUrl(sourceUrl) && cleanBase.isNotEmpty()
            val arr = catalog.optJSONArray("packs")
                ?: catalog.optJSONObject("payload")?.optJSONArray("packs")
                ?: return emptyList()
            val result = mutableListOf<JSObject>()
            for (i in 0 until arr.length()) {
                val p = arr.optJSONObject(i) ?: continue
                val filename = p.optString("filename", "").trim()
                if (filename.isBlank() || SafZimStorageManager.isPersonalTracksFilename(filename)) continue

                val explicitUrl = p.optString("url", "").trim()
                val resolvedUrl = when {
                    explicitUrl.startsWith("http://") || explicitUrl.startsWith("https://") -> explicitUrl
                    explicitUrl.isNotEmpty() && allowOriginRelative -> "$cleanBase/${explicitUrl.trimStart('/')}"
                    explicitUrl.isEmpty() && allowOriginRelative -> "$cleanBase/downloads/$filename"
                    else -> ""
                }

                val category = p.optString("category", "").trim()
                val explicitLayerKind = listOf("layer_kind", "layerKind", "layer_type", "layerType")
                    .firstNotNullOfOrNull { key -> p.optString(key, "").trim().takeIf { it.isNotEmpty() } }
                val inferredLayerKind = explicitLayerKind
                    ?: if (filename.lowercase(Locale.US).startsWith("nosignal_terrain_uhd_")) "terrain-uhd" else null
                val rawProject = p.optString("project", "").trim().ifEmpty { category }
                val project = normalizeCatalogProject(rawProject, inferredLayerKind, filename)
                val id = p.optString("id", "").trim().ifEmpty { filename.removeSuffix(".zim") }
                val title = p.optString("title", "").trim().ifEmpty { filename }
                val region = p.optString("region", "").trim().ifEmpty { filename.removeSuffix(".zim") }
                val regionGroup = p.optString("region_group", p.optString("regionGroup", "")).trim()

                val obj = JSObject()
                    .put("id", id)
                    .put("filename", filename)
                    .put("title", title)
                    .put("region", region)
                    .put("project", project)
                    .put("url", resolvedUrl)
                    .put("sizeBytes", p.optLong("size_bytes", p.optLong("sizeBytes", 0L)))
                    .put("sourceKind", if (allowOriginRelative) "lan" else "bootstrap")

                if (category.isNotEmpty()) obj.put("category", category)
                if (regionGroup.isNotEmpty()) obj.put("regionGroup", regionGroup)
                if (p.has("sliceable")) obj.put("sliceable", p.optBoolean("sliceable", false))

                val rawIdx = p.optString("idx_url", p.optString("idxUrl", "")).trim()
                if (rawIdx.isNotBlank()) {
                    val resolvedIdx = when {
                        rawIdx.startsWith("http://") || rawIdx.startsWith("https://") -> rawIdx
                        allowOriginRelative -> "$cleanBase/${rawIdx.trimStart('/')}"
                        else -> ""
                    }
                    if (resolvedIdx.isNotEmpty()) obj.put("idxUrl", resolvedIdx)
                }

                p.optString("blake3_root", p.optString("blake3Root", ""))
                    .trim().takeIf { it.isNotEmpty() }?.let { obj.put("blake3Root", it) }
                inferredLayerKind?.let { obj.put("layerKind", it) }
                if (p.has("has_routing") || p.has("hasRouting")) {
                    obj.put("hasRouting", p.optBoolean("has_routing", p.optBoolean("hasRouting", false)))
                }
                (p.optJSONArray("routing_modes") ?: p.optJSONArray("routingModes"))?.let { modes ->
                    val jsModes = JSArray()
                    for (j in 0 until modes.length()) {
                        modes.optString(j)?.trim()?.takeIf { it.isNotEmpty() }?.let { jsModes.put(it) }
                    }
                    if (jsModes.length() > 0) obj.put("routingModes", jsModes)
                }

                val rawUhdBoxes = p.optJSONArray("uhd_coverage_boxes")
                    ?: p.optJSONArray("uhdCoverageBoxes")
                    ?: p.optJSONArray("coverage_boxes")
                    ?: p.optJSONArray("boxes")
                    ?: p.optJSONArray("uhdBounds")
                    ?: p.optJSONArray("uhd_bounds")
                if (rawUhdBoxes != null && rawUhdBoxes.length() > 0) {
                    val jsBoxes = JSArray()
                    if (rawUhdBoxes.length() == 4 && rawUhdBoxes.optJSONArray(0) == null) {
                        val singleBox = JSArray()
                        for (j in 0 until 4) singleBox.put(rawUhdBoxes.optDouble(j))
                        jsBoxes.put(singleBox)
                    } else {
                        for (j in 0 until rawUhdBoxes.length()) {
                            val b = rawUhdBoxes.optJSONArray(j) ?: continue
                            if (b.length() == 4) {
                                val jsBox = JSArray()
                                for (k in 0 until 4) jsBox.put(b.optDouble(k))
                                jsBoxes.put(jsBox)
                            }
                        }
                    }
                    if (jsBoxes.length() > 0) obj.put("uhdCoverageBoxes", jsBoxes)
                }

                (p.optJSONArray("overlays_base_packs")
                    ?: p.optJSONArray("overlaysBasePacks")
                    ?: p.optJSONArray("parent_states"))?.let { parents ->
                    val jsParents = JSArray()
                    for (j in 0 until parents.length()) {
                        parents.optString(j)?.trim()?.takeIf { it.isNotEmpty() }?.let { jsParents.put(it) }
                    }
                    if (jsParents.length() > 0) obj.put("overlaysBasePacks", jsParents)
                }

                (p.optJSONArray("seeded_sites") ?: p.optJSONArray("seededSites"))?.let { sites ->
                    val jsSites = JSArray()
                    for (j in 0 until sites.length()) {
                        sites.optString(j)?.trim()?.takeIf { it.isNotEmpty() }?.let { jsSites.put(it) }
                    }
                    obj.put("seededSites", jsSites)
                }

                p.optJSONArray("tiers")?.let { tiers ->
                    val jsTiers = JSArray()
                    for (j in 0 until tiers.length()) {
                        tiers.optString(j)?.trim()?.takeIf { it.isNotEmpty() }?.let { jsTiers.put(it) }
                    }
                    obj.put("tiers", jsTiers)
                }

                (p.optJSONObject("tier_zooms") ?: p.optJSONObject("tierZooms"))?.let { tz ->
                    runCatching { JSObject(tz.toString()) }.getOrNull()?.let { obj.put("tierZooms", it) }
                }

                p.optJSONArray("bounds")?.let { b ->
                    val jsB = JSArray()
                    for (j in 0 until b.length()) jsB.put(b.optDouble(j))
                    obj.put("bounds", jsB)
                }

                result.add(obj)
            }
            return result
        }

        private const val MIN_SAFE_RESERVE_BYTES: Long = 500L * 1024L * 1024L
        private const val MAX_SAFE_RESERVE_BYTES: Long = 2L * 1024L * 1024L * 1024L

        internal fun computeSafeReserveBytes(totalBytes: Long): Long {
            if (totalBytes <= 0L) return MIN_SAFE_RESERVE_BYTES
            val tenPct = totalBytes / 10L
            return tenPct.coerceIn(MIN_SAFE_RESERVE_BYTES, MAX_SAFE_RESERVE_BYTES)
        }

        internal fun buildDeviceStorageInfo(
            availableBytes: Long,
            totalBytes: Long,
            isFat32: Boolean,
            volumeLabel: String,
            storageOrigin: String = "internal",
            source: String = "android_statfs"
        ): JSObject {
            val safeAvail = availableBytes.coerceAtLeast(0L)
            val safeTotal = totalBytes.coerceAtLeast(0L)
            val reserve = computeSafeReserveBytes(safeTotal)
            val maxSingle = if (isFat32) {
                SafZimStorageManager.FAT32_MAX_FILE_BYTES
            } else {
                maxOf(safeTotal, 1_099_511_627_776L)
            }
            return JSObject()
                .put("availableBytes", safeAvail)
                .put("totalBytes", safeTotal)
                .put("safeReserveBytes", reserve)
                .put("isFat32", isFat32)
                .put("maxSingleFileBytes", maxSingle)
                .put("volumeLabel", volumeLabel)
                .put("storageOrigin", storageOrigin)
                .put("source", source)
        }

        internal fun classifyNetworkState(
            connected: Boolean,
            hasWifi: Boolean,
            hasCellular: Boolean,
            hasEthernet: Boolean,
            notMeteredCapability: Boolean,
            activeNetworkMetered: Boolean,
            dataSaverRestricted: Boolean,
            downlinkMbps: Double? = null
        ): JSObject {
            val connectionType = when {
                !connected -> "none"
                hasWifi -> "wifi"
                hasEthernet -> "ethernet"
                hasCellular -> "cellular"
                else -> "unknown"
            }
            val isMetered = connected && (!notMeteredCapability || activeNetworkMetered || hasCellular)
            val isExpensive = connected && (hasCellular || isMetered)
            val isConstrained = dataSaverRestricted
            return JSObject()
                .put("connectionType", connectionType)
                .put("isExpensive", isExpensive)
                .put("isConstrained", isConstrained)
                .put("isMetered", isMetered || isConstrained)
                .put("connected", connected)
                .apply {
                    if (downlinkMbps != null && downlinkMbps.isFinite()) {
                        put("downlinkMbps", downlinkMbps)
                    }
                }
        }

        /**
         * Builds the Rust `CloudSliceRequestJson` payload matching `RemoteSourceConfig::S3Compatible`
         * (`provider: "s3_compatible"`, `presigned_url`, `idx_presigned_url`).
         */
        internal fun buildRangeSliceRequestJson(
            url: String,
            idxUrl: String,
            sliceFilename: String,
            sliceTitle: String,
            bbox: JSONArray? = null,
            polygon: JSONArray? = null,
            maxZoom: Int? = null,
            paceCenter: JSONObject? = null,
            paceRings: JSONArray? = null
        ): JSONObject {
            val sourceObj = JSONObject()
                .put("provider", "s3_compatible")
                .put("presigned_url", url)
                .put("idx_presigned_url", idxUrl)

            val reqObj = JSONObject()
                .put("source", sourceObj)
                .put(
                    "metadata",
                    JSONObject()
                        .put("name", sliceFilename.removeSuffix(".zim"))
                        .put("title", sliceTitle)
                )

            if (bbox != null && bbox.length() == 4) {
                reqObj.put(
                    "bbox",
                    JSONArray()
                        .put(bbox.optDouble(0))
                        .put(bbox.optDouble(1))
                        .put(bbox.optDouble(2))
                        .put(bbox.optDouble(3))
                )
            }

            if (polygon != null && polygon.length() >= 3) {
                val polyOut = JSONArray()
                var minLon = Double.POSITIVE_INFINITY
                var minLat = Double.POSITIVE_INFINITY
                var maxLon = Double.NEGATIVE_INFINITY
                var maxLat = Double.NEGATIVE_INFINITY
                for (i in 0 until polygon.length()) {
                    val pt = polygon.optJSONArray(i) ?: continue
                    if (pt.length() < 2) continue
                    val lon = pt.optDouble(0)
                    val lat = pt.optDouble(1)
                    if (!lon.isFinite() || !lat.isFinite()) continue
                    polyOut.put(JSONArray().put(lon).put(lat))
                    if (lon < minLon) minLon = lon
                    if (lat < minLat) minLat = lat
                    if (lon > maxLon) maxLon = lon
                    if (lat > maxLat) maxLat = lat
                }
                if (polyOut.length() >= 3) {
                    reqObj.put("polygon", polyOut)
                    if (!reqObj.has("bbox") && minLon.isFinite() && maxLat.isFinite()) {
                        reqObj.put("bbox", JSONArray().put(minLon).put(minLat).put(maxLon).put(maxLat))
                    }
                }
            }

            if (maxZoom != null && maxZoom >= 0) {
                reqObj.put("max_zoom", maxZoom)
            }

            if (paceCenter != null && paceRings != null && paceRings.length() > 0) {
                val ringsJson = JSONArray()
                for (i in 0 until paceRings.length()) {
                    val r = paceRings.optJSONObject(i) ?: continue
                    ringsJson.put(
                        JSONObject()
                            .put("id", r.optString("id", "ring_$i"))
                            .put("radius_mi", r.optDouble("radiusMi", r.optDouble("radius_mi", 5.0)))
                            .put("min_zoom", r.optInt("minZoom", r.optInt("min_zoom", 8)))
                            .put("max_zoom", r.optInt("maxZoom", r.optInt("max_zoom", 14)))
                    )
                }
                val loc = JSONObject()
                    .put("lon", paceCenter.optDouble("lon", 0.0))
                    .put("lat", paceCenter.optDouble("lat", 0.0))
                    .put("rings", ringsJson)
                reqObj.put("bullseye_locations", JSONArray().put(loc))
            }

            return reqObj
        }
    }
}
