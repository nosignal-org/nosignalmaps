package com.terrazim.atak

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.net.Uri
import android.os.Build
import android.os.Looper
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import com.atakmap.android.cot.CotMapComponent
import com.atakmap.android.dropdown.DropDown
import com.atakmap.android.dropdown.DropDownReceiver
import com.atakmap.android.maps.MapGroup
import com.atakmap.android.maps.MapItem
import com.atakmap.android.maps.MapView
import com.atakmap.android.maps.PointMapItem
import com.atakmap.coremap.cot.event.CotEvent
import com.atakmap.coremap.log.Log
import com.atakmap.coremap.maps.coords.GeoPoint
import org.json.JSONArray
import org.json.JSONObject
import org.kiwix.libzim.Archive
import java.io.ByteArrayInputStream
import java.io.File
import java.net.URLConnection
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import java.util.concurrent.locks.ReentrantReadWriteLock
import kotlin.concurrent.read
import kotlin.concurrent.write

/**
 * Hosts the offline TerraZIM WebGL 3D terrain, slope, and Fresnel LOS viewer inside an ATAK
 * DropDownReceiver. Serves all HTML, JS, CSS, GeoJSON, PMTiles (via HTTP 206 Range), and lossless
 * WebP Terrain-RGB tiles directly from the active `.zim` container via `org.kiwix.libzim.Archive`
 * (zero HTTP server and zero external network calls).
 */
class TerraZimDropDownReceiver(
    mapView: MapView,
    private val pluginContext: Context
) : DropDownReceiver(mapView), DropDown.OnStateListener {

    companion object {
        private const val TAG = "TerraZimDropDown"
        private const val VIRTUAL_SCHEME = AtakSecurityGuard.VIRTUAL_SCHEME
        private const val VIRTUAL_HOST = AtakSecurityGuard.VIRTUAL_HOST
        private const val VIRTUAL_ORIGIN = AtakSecurityGuard.VIRTUAL_ORIGIN_ROOT
        private const val UI_SNAPSHOT_TIMEOUT_MS = 500L
        private const val BRIDGE_NAME = "AtakBridge"
        private const val SECURITY_PREFS_NAME = "terrazim_atak_security_prefs"
        const val PREF_ALLOW_COT_BRIDGE_READ = "allow_cot_bridge_read"
        const val PREF_ALLOW_COT_BRIDGE_PUBLISH = "allow_cot_bridge_publish"
        private val RANGE_REGEX = Regex("""^bytes=(\d*)-(\d*)$""", RegexOption.IGNORE_CASE)
    }

    private val archiveLock = ReentrantReadWriteLock()
    private val mountedArchivesById = ConcurrentHashMap<String, Archive>()
    private val mountedFilesById = ConcurrentHashMap<String, File>()
    private val mountedCatalogEntriesById = ConcurrentHashMap<String, AtakCatalogEntry>()
    private val activeArchiveId = AtomicReference<String?>(null)
    private val activeZimPath = AtomicReference<String?>(null)
    private val verifiedOriginActive = AtomicBoolean(false)
    private val bridgeAttached = AtomicBoolean(false)
    private var webView: WebView? = null

    /**
     * Explicit operator opt-in gate for exposing live ATAK CoT markers (`getCotMarkersGeoJson`)
     * to the embedded WebView JS runtime. Defaults to `false` (fail-closed) so untrusted ZIM
     * archives cannot silently harvest tactical positions/callsigns without user consent.
     */
    fun isCotBridgeReadEnabled(): Boolean {
        return try {
            pluginContext.getSharedPreferences(SECURITY_PREFS_NAME, Context.MODE_PRIVATE)
                .getBoolean(PREF_ALLOW_COT_BRIDGE_READ, false)
        } catch (_: Exception) {
            false
        }
    }

    fun setCotBridgeReadEnabled(enabled: Boolean) {
        try {
            pluginContext.getSharedPreferences(SECURITY_PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putBoolean(PREF_ALLOW_COT_BRIDGE_READ, enabled)
                .apply()
        } catch (ex: Exception) {
            Log.w(TAG, "Failed updating CoT bridge read preference", ex)
        }
    }

    /**
     * Explicit operator opt-in gate for dispatching CoT XML from WebView (`publishCotXml`) into
     * ATAK's internal dispatcher. Defaults to `false` (fail-closed) to prevent untrusted ZIM
     * content from injecting forged tactical markers.
     */
    fun isCotBridgePublishEnabled(): Boolean {
        return try {
            pluginContext.getSharedPreferences(SECURITY_PREFS_NAME, Context.MODE_PRIVATE)
                .getBoolean(PREF_ALLOW_COT_BRIDGE_PUBLISH, false)
        } catch (_: Exception) {
            false
        }
    }

    fun setCotBridgePublishEnabled(enabled: Boolean) {
        try {
            pluginContext.getSharedPreferences(SECURITY_PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putBoolean(PREF_ALLOW_COT_BRIDGE_PUBLISH, enabled)
                .apply()
        } catch (ex: Exception) {
            Log.w(TAG, "Failed updating CoT bridge publish preference", ex)
        }
    }

    fun hasActiveArchive(): Boolean = archiveLock.read {
        val id = activeArchiveId.get() ?: return@read false
        mountedArchivesById.containsKey(id)
    }

    /**
     * Mounts a `.zim` archive into the multi-archive registry exposed to the embedded WebView
     * via `/api/catalog.json` and `/content/<archiveId>/...` without replacing the active viewer
     * archive. Used for sibling `nosignal_terrain_uhd_*.zim` and `marinezim_s102_uhd_*.zim` packs.
     */
    fun mountArchive(zimFile: File): String? {
        if (!zimFile.isFile) return null
        val archiveId = AtakArchiveCatalog.sanitizeArchiveId(zimFile.name)
        val alreadyMounted = archiveLock.read {
            val existingFile = mountedFilesById[archiveId]
            existingFile != null &&
                existingFile.absolutePath == zimFile.absolutePath &&
                mountedArchivesById.containsKey(archiveId)
        }
        if (alreadyMounted) {
            return archiveId
        }
        return try {
            val archive = Archive(zimFile.absolutePath)
            val mapConfigJson = readUtf8Entry(archive, "map-config.json")
            val parsedMeta = TerrainElevationResolver.parseMapConfigJson(
                jsonText = mapConfigJson,
                archiveId = archiveId,
                fileName = zimFile.name
            )
            val isMarineUhd = AtakArchiveCatalog.isMarineUhdFileName(zimFile.name)
            val dataOnly = parsedMeta.isUhdOverlay || isMarineUhd || !hasEntry(archive, "index.html")
            val entry = AtakCatalogEntry(
                archiveId = archiveId,
                fileName = zimFile.name,
                sizeBytes = zimFile.length(),
                isUhdOverlay = parsedMeta.isUhdOverlay,
                isMarineUhdOverlay = isMarineUhd,
                dataOnly = dataOnly,
                bounds = parsedMeta.bounds ?: parsedMeta.uhdBounds,
                uhdCoverageBoxes = if (parsedMeta.boxes.isNotEmpty()) {
                    parsedMeta.boxes
                } else {
                    listOfNotNull(parsedMeta.uhdBounds)
                }
            )
            val prev: Archive? = archiveLock.write {
                val old = mountedArchivesById.put(archiveId, archive)
                mountedFilesById[archiveId] = zimFile
                mountedCatalogEntriesById[archiveId] = entry
                old
            }
            // Safe: no WebView IO reader holds a reference to `prev` after write-lock release
            if (prev != null && prev !== archive) {
                prev.dispose()
            }
            archiveId
        } catch (ex: Exception) {
            Log.e(TAG, "Failed to mount ZIM archive ${zimFile.absolutePath}", ex)
            null
        }
    }

    fun mountArchives(files: Collection<File>) {
        var addedAny = false
        for (file in files) {
            val before = archiveLock.read {
                mountedFilesById[AtakArchiveCatalog.sanitizeArchiveId(file.name)]?.absolutePath
            }
            val mountedId = mountArchive(file)
            if (mountedId != null && before != file.absolutePath) {
                addedAny = true
            }
        }
        if (addedAny && hasActiveArchive()) {
            mapView.post {
                webView?.evaluateJavascript(
                    "window.dispatchEvent(new CustomEvent('terrazim:catalog-updated'));",
                    null
                )
            }
        }
    }

    fun loadArchive(zimFile: File) {
        if (!zimFile.isFile) return
        val archiveId = mountArchive(zimFile) ?: return
        val entry = archiveLock.read { mountedCatalogEntriesById[archiveId] }
        val canReplace = AtakArchiveCatalog.shouldReplaceViewerArchive(
            fileName = zimFile.name,
            hasActiveViewer = hasActiveArchive(),
            isDataOnly = entry?.dataOnly == true
        )
        if (!canReplace) {
            Log.i(TAG, "Mounted data-only UHD overlay ${zimFile.name} without replacing active viewer")
            mapView.post {
                webView?.evaluateJavascript(
                    "window.dispatchEvent(new CustomEvent('terrazim:catalog-updated'));",
                    null
                )
            }
            return
        }
        archiveLock.write {
            activeArchiveId.set(archiveId)
            activeZimPath.set(zimFile.absolutePath)
        }
        mapView.post {
            webView?.let { wv ->
                loadVerifiedViewerEntrypoint(wv)
            }
        }
    }

    private fun hasEntry(archive: Archive, path: String): Boolean {
        val candidates = if (path.startsWith("A/")) listOf(path) else listOf(path, "A/$path")
        for (candidate in candidates) {
            try {
                archive.getEntryByPath(candidate)
                return true
            } catch (_: Exception) {
                // Try next namespace candidate
            }
        }
        return false
    }

    private fun readUtf8Entry(archive: Archive, path: String): String? {
        val loaded = readZimEntryBytes(archive, path) ?: return null
        return String(loaded.first, Charsets.UTF_8)
    }

    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            TerraZimMapComponent.ACTION_ZIM_LOADED -> {
                intent.getStringExtra(TerraZimMapComponent.EXTRA_ZIM_PATH)?.let { path ->
                    loadArchive(File(path))
                }
            }
            TerraZimMapComponent.ACTION_SHOW_VIEWER -> {
                ensureWebView()
                showDropDown(
                    webView,
                    HALF_WIDTH,
                    FULL_HEIGHT,
                    FULL_WIDTH,
                    HALF_HEIGHT,
                    false,
                    this
                )
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    @Suppress("DEPRECATION")
    private fun ensureWebView(): WebView {
        webView?.let { return it }

        val wv = WebView(mapView.context).apply {
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                allowFileAccess = false
                allowContentAccess = false
                allowFileAccessFromFileURLs = false
                allowUniversalAccessFromFileURLs = false
                setGeolocationEnabled(false)
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    safeBrowsingEnabled = false
                }
                cacheMode = WebSettings.LOAD_NO_CACHE
                mediaPlaybackRequiresUserGesture = false
            }
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(
                    view: WebView,
                    request: WebResourceRequest
                ): Boolean {
                    val allowed = isAllowedVirtualUri(request.url)
                    if (!allowed) {
                        Log.w(TAG, "Blocked external WebView navigation: ${request.url}")
                    }
                    return !allowed
                }

                override fun shouldInterceptRequest(
                    view: WebView,
                    request: WebResourceRequest
                ): WebResourceResponse {
                    return interceptZimRequest(request)
                }

                override fun onPageStarted(view: WebView, url: String?, favicon: Bitmap?) {
                    super.onPageStarted(view, url, favicon)
                    val verified = AtakSecurityGuard.isAllowedVirtualUrlString(url) && hasActiveArchive()
                    verifiedOriginActive.set(verified)
                    if (!verified && bridgeAttached.compareAndSet(true, false)) {
                        view.removeJavascriptInterface(BRIDGE_NAME)
                    }
                }

                override fun onPageFinished(view: WebView, url: String?) {
                    super.onPageFinished(view, url)
                    val verified = AtakSecurityGuard.isAllowedVirtualUrlString(url) && hasActiveArchive()
                    verifiedOriginActive.set(verified)
                    if (verified) {
                        pushAtakStateToViewer()
                    }
                }
            }
        }

        if (hasActiveArchive()) {
            loadVerifiedViewerEntrypoint(wv)
        }
        webView = wv
        return wv
    }

    /**
     * Attaches `AtakBridge` ONLY when loading the verified virtual viewer entrypoint
     * (`https://terrazim.local/index.html`) backed by an active non-data-only ZIM archive.
     */
    private fun loadVerifiedViewerEntrypoint(wv: WebView) {
        if (!hasActiveArchive()) {
            verifiedOriginActive.set(false)
            if (bridgeAttached.compareAndSet(true, false)) {
                wv.removeJavascriptInterface(BRIDGE_NAME)
            }
            return
        }
        if (bridgeAttached.compareAndSet(false, true)) {
            wv.addJavascriptInterface(AtakBridge(mapView), BRIDGE_NAME)
        }
        verifiedOriginActive.set(true)
        wv.loadUrl("${VIRTUAL_ORIGIN}index.html")
    }

    private fun isAllowedVirtualUri(uri: Uri?): Boolean {
        if (uri == null) return false
        return AtakSecurityGuard.isAllowedVirtualOrigin(
            scheme = uri.scheme,
            host = uri.host,
            port = uri.port,
            userInfo = uri.userInfo
        )
    }

    /**
     * Resolves virtual `https://terrazim.local/...` requests directly against ZIM 6.3 entries
     * using `org.kiwix.libzim.Archive`, enforcing strict air-gap sovereignty (scheme + host +
     * default port), path-traversal rejection, strict offline CSP + `nosniff` headers, HTTP 206
     * byte-range serving, proper binary charset handling, and JNI safety.
     */
    private fun interceptZimRequest(request: WebResourceRequest): WebResourceResponse {
        val uri: Uri = request.url
        if (!VIRTUAL_SCHEME.equals(uri.scheme, ignoreCase = true) ||
            !VIRTUAL_HOST.equals(uri.host, ignoreCase = true) ||
            !isAllowedVirtualUri(uri)
        ) {
            // Enforce air-gapped sovereignty: deny all external network calls from the 3D WebView
            return offlineErrorResponse(403, "Offline Only")
        }

        if ("OPTIONS".equals(request.method, ignoreCase = true)) {
            val preflightHeaders = AtakSecurityGuard.buildOfflineSecurityHeaders(
                mapOf(
                    "Access-Control-Allow-Methods" to "GET, HEAD, OPTIONS",
                    "Access-Control-Allow-Headers" to "Range, Content-Type"
                )
            )
            return WebResourceResponse("text/plain", null, 204, "No Content", preflightHeaders, ByteArrayInputStream(ByteArray(0)))
        }

        if (!"GET".equals(request.method, ignoreCase = true) &&
            !"HEAD".equals(request.method, ignoreCase = true)
        ) {
            return offlineErrorResponse(405, "Method Not Allowed", mapOf("Allow" to "GET, HEAD, OPTIONS"))
        }

        val normalizedPath = sanitizeVirtualPath(uri.path)
            ?: return offlineErrorResponse(400, "Bad Request")

        if (normalizedPath == "api/catalog.json") {
            val entries = archiveLock.read { mountedCatalogEntriesById.values.toList() }
            val json = AtakArchiveCatalog.buildCatalogJson(entries)
            val jsonBytes = json.toByteArray(Charsets.UTF_8)
            val headers = AtakSecurityGuard.buildOfflineSecurityHeaders(
                mapOf("Content-Length" to jsonBytes.size.toString())
            )
            return WebResourceResponse("application/json", "utf-8", 200, "OK", headers, ByteArrayInputStream(jsonBytes))
        }

        val rangeHeader = request.requestHeaders?.entries
            ?.firstOrNull { it.key.equals("Range", ignoreCase = true) }
            ?.value

        val isContentRoute = normalizedPath.startsWith("content/")
        val contentRoute = if (isContentRoute) {
            AtakArchiveCatalog.parseContentRequestPath(normalizedPath)
                ?: return offlineErrorResponse(400, "Bad Request")
        } else {
            null
        }

        val resolvedPath = contentRoute?.second ?: normalizedPath
        val loaded: Pair<ByteArray, String>? = archiveLock.read {
            val archive = if (contentRoute != null) {
                mountedArchivesById[contentRoute.first] ?: return@read null
            } else {
                val activeId = activeArchiveId.get() ?: return@read null
                mountedArchivesById[activeId] ?: return@read null
            }
            readZimEntryBytes(archive, resolvedPath)
        }

        if (loaded == null) {
            return if (contentRoute == null && !hasActiveArchive()) {
                // Never return null: returning null lets WebView leak DNS/HTTPS traffic externally
                offlineErrorResponse(503, "No ZIM Archive Loaded")
            } else {
                offlineErrorResponse(404, "Not Found")
            }
        }

        val (bytes, zimMime) = loaded
        val mime = guessMimeType(resolvedPath, zimMime)
        val encoding = charsetForMime(mime)

        if (!rangeHeader.isNullOrBlank()) {
            return buildRangeResponse(bytes, rangeHeader, mime, encoding)
        }

        val headers = AtakSecurityGuard.buildOfflineSecurityHeaders(
            mapOf(
                "Accept-Ranges" to "bytes",
                "Content-Length" to bytes.size.toString()
            )
        )
        return WebResourceResponse(mime, encoding, 200, "OK", headers, ByteArrayInputStream(bytes))
    }

    private fun readZimEntryBytes(archive: Archive, rawPath: String): Pair<ByteArray, String>? {
        val candidates = if (rawPath.startsWith("A/")) listOf(rawPath) else listOf(rawPath, "A/$rawPath")
        for (candidate in candidates) {
            try {
                var entry = archive.getEntryByPath(candidate)
                if (entry.isRedirect) {
                    entry = entry.redirectEntry
                }
                val item = entry.getItem(true)
                val blob = item.data
                val copy = try {
                    blob.data.copyOf()
                } finally {
                    blob.dispose()
                }
                return copy to (item.mimetype ?: "")
            } catch (_: Exception) {
                // Try next namespace candidate
            }
        }
        Log.d(TAG, "ZIM entry miss: $rawPath")
        return null
    }

    private fun sanitizeVirtualPath(rawUriPath: String?): String? {
        val raw = rawUriPath ?: "/"
        if (raw.contains('\u0000') || raw.contains('\\')) return null
        val trimmed = raw.trimStart('/')
        val resolved = when {
            trimmed.isEmpty() -> "index.html"
            trimmed.endsWith('/') -> "${trimmed}index.html"
            else -> trimmed
        }
        val segments = resolved.split('/')
        if (segments.any { it == ".." || it == "." || it.isEmpty() }) {
            return null
        }
        return resolved
    }

    private fun buildRangeResponse(
        bytes: ByteArray,
        rangeHeader: String,
        mime: String,
        encoding: String?
    ): WebResourceResponse {
        val total = bytes.size
        val match = RANGE_REGEX.matchEntire(rangeHeader.trim())
            ?: return offlineErrorResponse(416, "Range Not Satisfiable", mapOf("Content-Range" to "bytes */$total"))

        if (total == 0) {
            return offlineErrorResponse(416, "Range Not Satisfiable", mapOf("Content-Range" to "bytes */0"))
        }

        val startStr = match.groupValues[1]
        val endStr = match.groupValues[2]
        val start: Int
        val end: Int

        if (startStr.isEmpty() && endStr.isNotEmpty()) {
            val suffix = endStr.toIntOrNull() ?: return offlineErrorResponse(416, "Range Not Satisfiable")
            if (suffix <= 0) return offlineErrorResponse(416, "Range Not Satisfiable")
            start = maxOf(0, total - suffix)
            end = total - 1
        } else if (startStr.isNotEmpty()) {
            start = startStr.toIntOrNull() ?: return offlineErrorResponse(416, "Range Not Satisfiable")
            end = if (endStr.isEmpty()) total - 1 else minOf(total - 1, endStr.toIntOrNull() ?: (total - 1))
        } else {
            return offlineErrorResponse(416, "Range Not Satisfiable")
        }

        if (start < 0 || start >= total || end < start) {
            return offlineErrorResponse(416, "Range Not Satisfiable", mapOf("Content-Range" to "bytes */$total"))
        }

        val slice = bytes.copyOfRange(start, end + 1)
        val headers = AtakSecurityGuard.buildOfflineSecurityHeaders(
            mapOf(
                "Accept-Ranges" to "bytes",
                "Content-Range" to "bytes $start-$end/$total",
                "Content-Length" to slice.size.toString()
            )
        )
        return WebResourceResponse(mime, encoding, 206, "Partial Content", headers, ByteArrayInputStream(slice))
    }

    private fun offlineErrorResponse(
        status: Int,
        reason: String,
        extraHeaders: Map<String, String> = emptyMap()
    ): WebResourceResponse {
        val headers = AtakSecurityGuard.buildOfflineSecurityHeaders(extraHeaders)
        return WebResourceResponse("text/plain", "utf-8", status, reason, headers, ByteArrayInputStream(ByteArray(0)))
    }

    private fun guessMimeType(path: String, zimMime: String?): String {
        val lower = path.lowercase()
        return when {
            lower.endsWith(".html") || lower.endsWith(".htm") -> "text/html"
            lower.endsWith(".js") || lower.endsWith(".mjs") -> "application/javascript"
            lower.endsWith(".css") -> "text/css"
            lower.endsWith(".json") -> "application/json"
            lower.endsWith(".geojson") -> "application/geo+json"
            lower.endsWith(".svg") -> "image/svg+xml"
            lower.endsWith(".xml") -> "application/xml"
            lower.endsWith(".kml") -> "application/vnd.google-earth.kml+xml"
            lower.endsWith(".gpx") -> "application/gpx+xml"
            lower.endsWith(".webp") -> "image/webp"
            lower.endsWith(".png") -> "image/png"
            lower.endsWith(".jpg") || lower.endsWith(".jpeg") -> "image/jpeg"
            lower.endsWith(".pbf") || lower.endsWith(".mvt") -> "application/x-protobuf"
            lower.endsWith(".woff2") -> "font/woff2"
            lower.endsWith(".wasm") -> "application/wasm"
            lower.endsWith(".pmtiles") -> "application/octet-stream"
            !zimMime.isNullOrBlank() -> zimMime
            else -> URLConnection.guessContentTypeFromName(path) ?: "application/octet-stream"
        }
    }

    private fun charsetForMime(mime: String): String? {
        val normalized = mime.substringBefore(';').trim().lowercase()
        return if (normalized.startsWith("text/") ||
            normalized == "application/javascript" ||
            normalized == "application/json" ||
            normalized == "application/geo+json" ||
            normalized == "application/xml" ||
            normalized == "image/svg+xml" ||
            normalized.endsWith("+xml") ||
            normalized.endsWith("+json")
        ) {
            "utf-8"
        } else {
            null
        }
    }

    override fun onDropDownSelectionRemoved() = Unit

    override fun onDropDownVisible(isVisible: Boolean) {
        if (isVisible) {
            pushAtakStateToViewer()
        }
    }

    override fun onDropDownSizeChanged(width: Double, height: Double) = Unit

    override fun onDropDownClose() = Unit

    override fun disposeImpl() {
        verifiedOriginActive.set(false)
        val destroyAction = {
            if (bridgeAttached.compareAndSet(true, false)) {
                webView?.removeJavascriptInterface(BRIDGE_NAME)
            }
            webView?.destroy()
            webView = null
        }
        if (Looper.myLooper() == Looper.getMainLooper()) {
            destroyAction()
        } else {
            mapView.post(destroyAction)
        }
        val toClose = archiveLock.write {
            activeArchiveId.set(null)
            activeZimPath.set(null)
            val archives = mountedArchivesById.values.toList()
            mountedArchivesById.clear()
            mountedFilesById.clear()
            mountedCatalogEntriesById.clear()
            archives
        }
        toClose.forEach { it.dispose() }
    }

    private fun pushAtakStateToViewer() {
        val bridge = AtakBridge(mapView)
        val stateJson = bridge.getMissionOverlayStateJson()
        val quoted = JSONObject.quote(stateJson)
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        webView?.post {
            webView?.evaluateJavascript(
                "window.dispatchEvent(new CustomEvent('terrazim:atak-sync', { detail: JSON.parse($quoted) }));",
                null
            )
        }
    }

    /**
     * Bidirectional WebView <-> ATAK JS bridge exposed as `window.AtakBridge`.
     *
     * Minimal-privilege security model:
     * - Attached ONLY when loading the verified virtual viewer entrypoint (`https://terrazim.local/index.html`).
     * - Every `@JavascriptInterface` method verifies `verifiedOriginActive` and active WebView URL.
     * - `panAtakTo` strictly bounds finite WGS84 coordinates (and optional zoom).
     * - Sensitive tactical CoT reads (`getCotMarkersGeoJson`) and writes (`publishCotXml`) are gated
     *   behind explicit operator opt-in preferences (`PREF_ALLOW_COT_BRIDGE_READ`, `PREF_ALLOW_COT_BRIDGE_PUBLISH`),
     *   defaulting to `false` (fail-closed).
     */
    inner class AtakBridge(private val view: MapView) {

        private fun isBridgeCallerAuthorized(): Boolean {
            if (!verifiedOriginActive.get() || !hasActiveArchive()) return false
            return runOnUiSnapshot(false) {
                AtakSecurityGuard.isAllowedVirtualUrlString(webView?.url)
            }
        }

        private fun <T> runOnUiSnapshot(fallback: T, block: () -> T): T {
            if (Looper.myLooper() == Looper.getMainLooper()) {
                return try {
                    block()
                } catch (_: Exception) {
                    fallback
                }
            }
            val resultRef = AtomicReference(fallback)
            val latch = CountDownLatch(1)
            view.post {
                try {
                    resultRef.set(block())
                } catch (_: Exception) {
                    // Keep fallback
                } finally {
                    latch.countDown()
                }
            }
            latch.await(UI_SNAPSHOT_TIMEOUT_MS, TimeUnit.MILLISECONDS)
            return resultRef.get()
        }

        @JavascriptInterface
        fun getMapCenterJson(): String {
            if (!isBridgeCallerAuthorized()) return "{}"
            return runOnUiSnapshot("{}") {
                val center = view.centerPoint?.get()
                val res = view.mapResolution
                JSONObject().apply {
                    if (center != null && center.isValid &&
                        center.latitude.isFinite() && center.longitude.isFinite()
                    ) {
                        put("lat", center.latitude)
                        put("lon", center.longitude)
                        val altValid = GeoPoint.isAltitudeValid(center.altitude) && center.altitude.isFinite()
                        put("haeM", if (altValid) center.altitude else JSONObject.NULL)
                    } else {
                        put("lat", JSONObject.NULL)
                        put("lon", JSONObject.NULL)
                        put("haeM", JSONObject.NULL)
                    }
                    put("mapResolutionMpp", if (res.isFinite()) res else JSONObject.NULL)
                    put("zoom", if (res.isFinite()) res else JSONObject.NULL)
                    // Expose only sanitized archive ID, never raw filesystem path
                    put("archiveId", activeArchiveId.get() ?: "")
                }.toString()
            }
        }

        @JavascriptInterface
        fun getCotMarkersGeoJson(): String {
            val emptyFc = """{"type":"FeatureCollection","features":[]}"""
            if (!isBridgeCallerAuthorized() || !isCotBridgeReadEnabled()) {
                return emptyFc
            }
            return runOnUiSnapshot(emptyFc) {
                val features = JSONArray()
                val rootGroup: MapGroup? = view.rootGroup
                val items = mutableListOf<PointMapItem>()
                rootGroup?.deepForEachItem { item ->
                    if (item is PointMapItem && item.type != null) {
                        items.add(item)
                    }
                    false
                }
                for (ptItem in items.take(500)) {
                    val pt = ptItem.point
                    if (!pt.isValid || !pt.latitude.isFinite() || !pt.longitude.isFinite()) continue
                    val altValid = GeoPoint.isAltitudeValid(pt.altitude) && pt.altitude.isFinite()
                    val props = JSONObject().apply {
                        put("uid", ptItem.uid)
                        put("callsign", ptItem.getMetaString("callsign", ptItem.title ?: ptItem.uid))
                        put("cotType", ptItem.type)
                        put("haeM", if (altValid) pt.altitude else JSONObject.NULL)
                    }
                    val geom = JSONObject().apply {
                        put("type", "Point")
                        put("coordinates", JSONArray().apply {
                            put(pt.longitude)
                            put(pt.latitude)
                        })
                    }
                    features.put(JSONObject().apply {
                        put("type", "Feature")
                        put("properties", props)
                        put("geometry", geom)
                    })
                }
                JSONObject().apply {
                    put("type", "FeatureCollection")
                    put("features", features)
                }.toString()
            }
        }

        @JavascriptInterface
        fun getMissionOverlayStateJson(): String {
            if (!isBridgeCallerAuthorized()) {
                return """{"center":{},"cotMarkers":{"type":"FeatureCollection","features":[]},"cotSyncEnabled":false}"""
            }
            return JSONObject().apply {
                put("center", JSONObject(getMapCenterJson()))
                put("cotMarkers", JSONObject(getCotMarkersGeoJson()))
                put("cotSyncEnabled", isCotBridgeReadEnabled())
            }.toString()
        }

        @JavascriptInterface
        fun panAtakTo(lat: Double, lon: Double) {
            if (!isBridgeCallerAuthorized()) return
            if (!lat.isFinite() || !lon.isFinite() || lat !in -90.0..90.0 || lon !in -180.0..180.0 ||
                !AtakSecurityGuard.isValidPanCoordinates(lat, lon)
            ) {
                Log.w(TAG, "Ignoring invalid panAtakTo coordinates: lat=$lat, lon=$lon")
                return
            }
            view.post {
                view.mapController.panTo(GeoPoint(lat, lon), true)
            }
        }

        @JavascriptInterface
        fun panAtakToWithZoom(lat: Double, lon: Double, zoom: Double) {
            if (!isBridgeCallerAuthorized()) return
            if (!AtakSecurityGuard.isValidPanCoordinates(lat, lon) || !AtakSecurityGuard.isValidPanZoom(zoom)) {
                Log.w(TAG, "Ignoring invalid panAtakToWithZoom args: lat=$lat, lon=$lon, zoom=$zoom")
                return
            }
            view.post {
                view.mapController.panTo(GeoPoint(lat, lon), true)
            }
        }

        @JavascriptInterface
        fun publishCotXml(cotXml: String): Boolean {
            if (!isBridgeCallerAuthorized() || !isCotBridgePublishEnabled()) {
                Log.w(TAG, "Blocked publishCotXml: bridge origin unauthorized or opt-in preference disabled")
                return false
            }
            if (!AtakSecurityGuard.isSafeCotXmlPayload(cotXml)) {
                Log.w(TAG, "Rejected unsafe or oversized CoT XML payload from WebView bridge")
                return false
            }
            return try {
                val event = CotEvent.parse(cotXml)
                if (event == null || !event.isValid) return false
                CotMapComponent.getInternalDispatcher().dispatch(event)
                true
            } catch (ex: Exception) {
                Log.w(TAG, "Failed dispatching CoT XML from WebView bridge", ex)
                false
            }
        }
    }
}
