package org.nosignalmaps.app

import android.content.Context
import android.net.ConnectivityManager
import android.net.DnsResolver
import android.net.Network
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.CancellationSignal
import android.util.Log
import com.getcapacitor.JSObject
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.net.Inet4Address
import java.net.Inet6Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.net.URI
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executor
import java.util.concurrent.Executors
import javax.net.ssl.SSLSocket
import javax.net.ssl.SSLSocketFactory
import kotlin.coroutines.resume

/**
 * Discovers local-network NoSignalMesh / OpenMapZIM / NOMAD servers using 100% generic,
 * standards-based local discovery with zero hardcoded hostnames or magic subnet IPs:
 *
 * 1. **mDNS / Bonjour (`NsdManager` + `WifiManager.MulticastLock`)** for `_nosignalmesh._tcp.`
 *    and `_openmapzim._tcp.` (picks up `nosignalmesh-node` Rust mDNS broadcasts automatically).
 * 2. **Unicast DNS-SD via active network's DHCP search domain**
 *    (`ConnectivityManager.getLinkProperties(activeNetwork)?.domains`):
 *    - Queries `_nosignalmesh._tcp.<domain>` and `_openmapzim._tcp.<domain>` SRV records via
 *      Android `DnsResolver.rawQuery` (API 29+) and strictly RFC1918-gates resolved targets.
 *    - Probes generic RFC1918-gated `nosignalmesh.local` and `nosignalmesh.<domain>` on
 *      standard ports (`8093`, `8094`, `443`).
 * 3. **Remembered LAN servers** explicitly saved or scanned by the user.
 *
 * When a user has no local NAS/server, discovery cleanly returns `[]` so downloads flow directly
 * to the Iroh QUIC P2P swarm, public HTTP mirrors, and R2 Seed-Gate.
 *
 * Raw sockets are used for cleartext RFC1918 probes so Android's loopback-only
 * `network_security_config.xml` remains strictly enforced for WebView and platform HTTP clients.
 */
class LanDiscoveryManager(context: Context) {

    data class DiscoveredServer(
        val baseUrl: String,
        val host: String,
        val port: Int,
        val label: String,
        val source: String,
        val kind: String,
        val authRequired: Boolean
    ) {
        fun toJSObject(): JSObject = JSObject()
            .put("baseUrl", baseUrl)
            .put("host", host)
            .put("port", port)
            .put("label", label)
            .put("source", source)
            .put("kind", kind)
            .put("authRequired", authRequired)
    }

    data class ProbeTarget(
        val scheme: String,
        val host: String,
        val connectIp: String,
        val port: Int,
        val label: String,
        val source: String
    )

    data class HttpProbeResponse(
        val statusCode: Int,
        val bodySnippet: String
    )

    data class SrvRecord(
        val priority: Int,
        val weight: Int,
        val port: Int,
        val target: String
    )

    private val appContext = context.applicationContext
    private val nsdManager: NsdManager? =
        appContext.getSystemService(Context.NSD_SERVICE) as? NsdManager
    private val wifiManager: WifiManager? =
        appContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
    private val connectivityManager: ConnectivityManager? =
        appContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager

    data class LanHttpProxyResponse(
        val status: Int,
        val statusText: String,
        val headers: Map<String, String>,
        val bodyBytes: ByteArray
    )

    fun rememberLanServerUrl(rawUrl: String) {
        val uri = runCatching { URI(rawUrl.trim()) }.getOrNull() ?: return
        val host = stripScopeId(uri.host?.trim().orEmpty()).lowercase(Locale.US)
        if (host.isEmpty()) return
        val searchDomains = getActiveSearchDomains()
        val isLocal = isRfc1918Ip(host) ||
            isLocalOrPrivateIpv6(host) ||
            host == "localhost" ||
            host == "127.0.0.1" ||
            host.endsWith(".local") ||
            host.endsWith(".lan") ||
            host.endsWith(".home.arpa") ||
            isHostInSearchDomains(host, searchDomains)
        if (!isLocal) return
        val normalized = rawUrl.trim().trimEnd('/')
        val prefs = appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val existing = prefs.getStringSet(KEY_REMEMBERED_URLS, emptySet()).orEmpty().toMutableSet()
        existing.add(normalized)
        prefs.edit().putStringSet(KEY_REMEMBERED_URLS, existing.take(8).toSet()).apply()
    }

    /**
     * Executes a strictly LAN/local HTTP/1.1 request over raw sockets (or SSLSocket for HTTPS) so
     * Android WebView (`https://localhost`, `allowMixedContent=false`) and loopback-only
     * `network_security_config.xml` can communicate with local `nosignalmesh-node` / NOMAD /
     * Mission Slicer servers without permitting cleartext traffic to public internet hosts.
     */
    fun executeLanHttpProxy(
        rawUrl: String,
        method: String = "GET",
        headers: Map<String, String> = emptyMap(),
        bodyBytes: ByteArray? = null,
        timeoutMs: Int = 10_000,
        maxResponseBytes: Int = MAX_PROXY_RESPONSE_BYTES
    ): LanHttpProxyResponse {
        val uri = URI(rawUrl.trim())
        val scheme = (uri.scheme ?: "").lowercase(Locale.US)
        require(scheme == "http" || scheme == "https") { "Unsupported scheme: $scheme" }
        val rawHost = uri.host?.trim().orEmpty()
        require(rawHost.isNotEmpty()) { "Missing host in URL" }
        val cleanHost = stripScopeId(rawHost).lowercase(Locale.US)
        val port = if (uri.port > 0) uri.port else if (scheme == "https") 443 else 80
        require(port in 1..65535) { "Invalid port: $port" }

        val searchDomains = getActiveSearchDomains()
        val hostAllowed = isRfc1918Ip(cleanHost) ||
            isLocalOrPrivateIpv6(cleanHost) ||
            cleanHost == "localhost" ||
            cleanHost == "127.0.0.1" ||
            cleanHost.endsWith(".local") ||
            cleanHost.endsWith(".lan") ||
            cleanHost.endsWith(".home.arpa") ||
            isHostInSearchDomains(cleanHost, searchDomains)
        require(hostAllowed) { "LAN HTTP proxy blocks non-local host: $cleanHost" }

        val connectAddr: InetAddress = when {
            isRfc1918Ip(cleanHost) || cleanHost == "127.0.0.1" || isLocalOrPrivateIpv6(cleanHost) -> {
                InetAddress.getByName(cleanHost)
            }
            else -> {
                val resolved = InetAddress.getAllByName(cleanHost)
                resolved.firstOrNull { isAllowedLocalInetAddress(it) }
                    ?: throw IllegalArgumentException("Host $cleanHost did not resolve to a local/LAN IP address")
            }
        }
        require(isAllowedLocalInetAddress(connectAddr)) {
            "Refusing to connect to non-local IP ${connectAddr.hostAddress}"
        }

        val upperMethod = method.trim().uppercase(Locale.US)
        require(upperMethod in setOf("GET", "POST", "HEAD", "PUT", "DELETE", "OPTIONS")) {
            "Unsupported HTTP method: $upperMethod"
        }

        val pathPart = uri.rawPath?.takeIf { it.isNotEmpty() } ?: "/"
        val queryPart = uri.rawQuery?.let { "?$it" } ?: ""
        val requestTarget = "$pathPart$queryPart"
        val urlHost = formatHostForUrl(cleanHost)
        val hostHeader = if ((scheme == "http" && port == 80) || (scheme == "https" && port == 443)) {
            urlHost
        } else {
            "$urlHost:$port"
        }

        val boundedTimeout = timeoutMs.coerceIn(1_000, 60_000)
        val rawSocket = Socket()
        rawSocket.connect(InetSocketAddress(connectAddr, port), boundedTimeout.coerceAtMost(5_000))
        rawSocket.soTimeout = boundedTimeout
        val socket: Socket = if (scheme == "https") {
            val sslFactory = SSLSocketFactory.getDefault() as SSLSocketFactory
            (sslFactory.createSocket(rawSocket, cleanHost, port, true) as SSLSocket).apply {
                soTimeout = boundedTimeout
                startHandshake()
            }
        } else {
            rawSocket
        }

        socket.use { s ->
            val reqBuf = StringBuilder()
            reqBuf.append("$upperMethod $requestTarget HTTP/1.1\r\n")
            reqBuf.append("Host: $hostHeader\r\n")
            reqBuf.append("User-Agent: NoSignalMaps-Android/0.1.0\r\n")
            reqBuf.append("Connection: close\r\n")
            var hasAccept = false
            for ((k, v) in headers) {
                val lk = k.trim().lowercase(Locale.US)
                if (lk.isEmpty() || lk == "host" || lk == "connection" || lk == "content-length") continue
                if (k.contains('\r') || k.contains('\n') || v.contains('\r') || v.contains('\n')) continue
                if (lk == "accept") hasAccept = true
                reqBuf.append("${k.trim()}: ${v.trim()}\r\n")
            }
            if (!hasAccept) {
                reqBuf.append("Accept: */*\r\n")
            }
            if (bodyBytes != null && bodyBytes.isNotEmpty()) {
                reqBuf.append("Content-Length: ${bodyBytes.size}\r\n")
            } else if (upperMethod == "POST" || upperMethod == "PUT") {
                reqBuf.append("Content-Length: 0\r\n")
            }
            reqBuf.append("\r\n")

            val out = s.getOutputStream()
            out.write(reqBuf.toString().toByteArray(Charsets.UTF_8))
            if (bodyBytes != null && bodyBytes.isNotEmpty()) {
                out.write(bodyBytes)
            }
            out.flush()

            val input = BufferedInputStream(s.getInputStream())
            val headerBytes = readHttpHeaderBytes(input)
            val headerText = String(headerBytes, Charsets.ISO_8859_1)
            val lines = headerText.split("\r\n")
            val statusLine = lines.firstOrNull().orEmpty()
            val statusParts = statusLine.split(" ", limit = 3)
            require(statusParts.size >= 2 && statusParts[0].startsWith("HTTP/")) {
                "Malformed HTTP status line from $hostHeader"
            }
            val statusCode = statusParts[1].toIntOrNull()
                ?: throw IllegalStateException("Invalid HTTP status code: $statusLine")
            val statusText = if (statusParts.size >= 3) statusParts[2] else ""

            val respHeaders = linkedMapOf<String, String>()
            for (line in lines.drop(1)) {
                val idx = line.indexOf(':')
                if (idx <= 0) continue
                val hk = line.substring(0, idx).trim().lowercase(Locale.US)
                val hv = line.substring(idx + 1).trim()
                respHeaders[hk] = hv
            }

            if (upperMethod == "HEAD" || statusCode == 204 || statusCode == 304) {
                return LanHttpProxyResponse(statusCode, statusText, respHeaders, ByteArray(0))
            }

            val isChunked = respHeaders["transfer-encoding"]?.lowercase(Locale.US)?.contains("chunked") == true
            val contentLength = respHeaders["content-length"]?.toLongOrNull()
            val respBody = if (isChunked) {
                readChunkedBody(input, maxResponseBytes)
            } else if (contentLength != null && contentLength >= 0) {
                require(contentLength <= maxResponseBytes) {
                    "LAN proxy response exceeds cap ($contentLength > $maxResponseBytes)"
                }
                readFixedLengthBody(input, contentLength.toInt())
            } else {
                readUntilEofBody(input, maxResponseBytes)
            }

            return LanHttpProxyResponse(statusCode, statusText, respHeaders, respBody)
        }
    }

    private fun readHttpHeaderBytes(input: BufferedInputStream): ByteArray {
        val out = ByteArrayOutputStream()
        var matched = 0
        while (out.size() < 65_536) {
            val b = input.read()
            if (b < 0) break
            out.write(b)
            matched = when {
                matched == 0 && b == '\r'.code -> 1
                matched == 1 && b == '\n'.code -> 2
                matched == 2 && b == '\r'.code -> 3
                matched == 3 && b == '\n'.code -> 4
                b == '\r'.code -> 1
                else -> 0
            }
            if (matched == 4) {
                val arr = out.toByteArray()
                return arr.copyOf(arr.size - 4)
            }
        }
        return out.toByteArray()
    }

    private fun readFixedLengthBody(input: BufferedInputStream, length: Int): ByteArray {
        val out = ByteArray(length)
        var offset = 0
        while (offset < length) {
            val read = input.read(out, offset, length - offset)
            if (read <= 0) break
            offset += read
        }
        return if (offset == length) out else out.copyOf(offset)
    }

    private fun readUntilEofBody(input: BufferedInputStream, maxBytes: Int): ByteArray {
        val out = ByteArrayOutputStream()
        val buf = ByteArray(16_384)
        while (true) {
            val read = input.read(buf)
            if (read <= 0) break
            require(out.size() + read <= maxBytes) { "LAN proxy response exceeded $maxBytes bytes" }
            out.write(buf, 0, read)
        }
        return out.toByteArray()
    }

    private fun readChunkedBody(input: BufferedInputStream, maxBytes: Int): ByteArray {
        val out = ByteArrayOutputStream()
        while (true) {
            val line = readAsciiLine(input) ?: break
            val sizeHex = line.substringBefore(';').trim()
            if (sizeHex.isEmpty()) continue
            val chunkSize = sizeHex.toIntOrNull(16) ?: break
            if (chunkSize <= 0) break
            require(out.size() + chunkSize <= maxBytes) { "LAN chunked response exceeded $maxBytes bytes" }
            val chunk = readFixedLengthBody(input, chunkSize)
            out.write(chunk)
            // Consume trailing CRLF after chunk payload
            readAsciiLine(input)
        }
        return out.toByteArray()
    }

    private fun readAsciiLine(input: BufferedInputStream): String? {
        val out = ByteArrayOutputStream()
        while (out.size() < 4096) {
            val b = input.read()
            if (b < 0) {
                return if (out.size() == 0) null else String(out.toByteArray(), Charsets.ISO_8859_1)
            }
            if (b == '\n'.code) {
                val bytes = out.toByteArray()
                val len = if (bytes.isNotEmpty() && bytes.last() == '\r'.code.toByte()) bytes.size - 1 else bytes.size
                return String(bytes, 0, len, Charsets.ISO_8859_1)
            }
            out.write(b)
        }
        return String(out.toByteArray(), Charsets.ISO_8859_1)
    }

    fun getRememberedLanServerUrls(): List<String> {
        val prefs = appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        return prefs.getStringSet(KEY_REMEMBERED_URLS, emptySet()).orEmpty().toList()
    }

    suspend fun discover(timeoutSeconds: Double = 3.5): List<DiscoveredServer> = withContext(Dispatchers.IO) {
        val found = ConcurrentHashMap<String, DiscoveredServer>()
        val listeners = mutableListOf<NsdManager.DiscoveryListener>()
        val resolverExecutor = Executors.newCachedThreadPool()
        val waitMs = (timeoutSeconds.coerceIn(0.5, 10.0) * 1000.0).toLong()

        val multicastLock = runCatching {
            wifiManager?.createMulticastLock(MULTICAST_LOCK_TAG)?.apply {
                setReferenceCounted(false)
                acquire()
            }
        }.onFailure { err ->
            Log.w(TAG, "Unable to acquire WifiManager.MulticastLock: ${err.message}")
        }.getOrNull()

        try {
            // 1. mDNS / Bonjour discovery (`_nosignalmesh._tcp.` and `_openmapzim._tcp.`)
            val mgr = nsdManager
            if (mgr != null) {
                for (serviceType in SERVICE_TYPES) {
                    val listener = object : NsdManager.DiscoveryListener {
                        override fun onDiscoveryStarted(regType: String) {}
                        override fun onDiscoveryStopped(serviceType: String) {}
                        override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                            Log.w(TAG, "NSD start failed for $serviceType (code=$errorCode)")
                        }
                        override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) {}
                        override fun onServiceLost(serviceInfo: NsdServiceInfo) {}

                        override fun onServiceFound(serviceInfo: NsdServiceInfo) {
                            resolveDiscoveredService(mgr, serviceInfo, serviceType, resolverExecutor, found)
                        }
                    }
                    val started = runCatching {
                        mgr.discoverServices(serviceType, NsdManager.PROTOCOL_DNS_SD, listener)
                        true
                    }.getOrDefault(false)
                    if (started) {
                        listeners.add(listener)
                    }
                }
            }

            // 2. Unicast DNS-SD (DHCP search domain SRV + generic RFC1918 hostnames) &
            // 3. Remembered user LAN servers — run in parallel with mDNS discovery.
            coroutineScope {
                val probeJob = launch {
                    withTimeoutOrNull(waitMs.coerceAtMost(3_200L)) {
                        runUnicastDnsSdAndRememberedProbes(found, resolverExecutor)
                    }
                }
                delay(waitMs)
                probeJob.cancel()
            }
        } finally {
            for (listener in listeners) {
                runCatching { nsdManager?.stopServiceDiscovery(listener) }
            }
            resolverExecutor.shutdownNow()
            runCatching {
                if (multicastLock?.isHeld == true) {
                    multicastLock.release()
                }
            }
        }

        found.values.sortedWith(
            compareBy<DiscoveredServer>(
                { it.authRequired },
                { if (it.kind == "catalog" || it.kind == "downloads") 0 else 1 },
                { it.label.lowercase(Locale.US) }
            )
        )
    }

    private suspend fun runUnicastDnsSdAndRememberedProbes(
        found: ConcurrentHashMap<String, DiscoveredServer>,
        dnsExecutor: Executor
    ) = coroutineScope {
        val targets = linkedMapOf<String, ProbeTarget>()

        fun addTarget(t: ProbeTarget) {
            val key = "${t.scheme}://${t.host.lowercase(Locale.US)}:${t.port}"
            targets.putIfAbsent(key, t)
        }

        // A. Remembered LAN servers explicitly saved/scanned by the user (strictly RFC1918-gated)
        for (url in getRememberedLanServerUrls()) {
            val uri = runCatching { URI(url) }.getOrNull() ?: continue
            val host = uri.host?.takeIf { it.isNotBlank() } ?: continue
            val scheme = (uri.scheme ?: "http").lowercase(Locale.US)
            val port = if (uri.port > 0) uri.port else if (scheme == "https") 443 else 80
            val resolvedIp = if (isRfc1918Ip(host)) {
                host
            } else {
                resolveRfc1918Host(host) ?: continue
            }
            addTarget(
                ProbeTarget(
                    scheme = scheme,
                    host = host,
                    connectIp = resolvedIp,
                    port = port,
                    label = host,
                    source = "lan_remembered"
                )
            )
        }

        // B. Generic Unicast DNS-SD via active network's DHCP search domain(s)
        val activeNetwork = runCatching { connectivityManager?.activeNetwork }.getOrNull()
        val searchDomains = getActiveSearchDomains(activeNetwork)

        // B1. DNS-SD SRV queries: `_nosignalmesh._tcp.<domain>` and `_openmapzim._tcp.<domain>`
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && searchDomains.isNotEmpty()) {
            val srvQueries = searchDomains.flatMap { domain ->
                SERVICE_TYPES.map { svc -> "${svc.trimEnd('.')}.$domain" }
            }
            val srvResults = srvQueries.map { qname ->
                async(Dispatchers.IO) {
                    qname to querySrvRecords(activeNetwork, qname, dnsExecutor)
                }
            }.awaitAll()

            for ((_, records) in srvResults) {
                for (rec in records.sortedWith(compareBy<SrvRecord>({ it.priority }, { -it.weight }))) {
                    val resolvedIp = if (isRfc1918Ip(rec.target)) {
                        rec.target
                    } else {
                        resolveRfc1918Host(rec.target) ?: continue
                    }
                    val scheme = if (rec.port == 443) "https" else "http"
                    addTarget(
                        ProbeTarget(
                            scheme = scheme,
                            host = rec.target,
                            connectIp = resolvedIp,
                            port = rec.port,
                            label = "DNS-SD (${rec.target}:${rec.port})",
                            source = "dns_sd_srv"
                        )
                    )
                }
            }
        }

        // B2. Generic RFC1918-gated `nosignalmesh.local` and `nosignalmesh.<domain>` on standard ports
        val genericHostnames = buildGenericLocalHostnames(searchDomains)
        val resolvedGenerics = genericHostnames.map { hostname ->
            async(Dispatchers.IO) {
                hostname to resolveRfc1918Host(hostname)
            }
        }.awaitAll()

        for ((hostname, ip) in resolvedGenerics) {
            if (ip == null) continue
            for (port in STANDARD_PROBE_PORTS) {
                val scheme = if (port == 443) "https" else "http"
                addTarget(
                    ProbeTarget(
                        scheme = scheme,
                        host = hostname,
                        connectIp = ip,
                        port = port,
                        label = "LAN ($hostname)",
                        source = "lan_dns_sd"
                    )
                )
            }
        }

        targets.values.map { target ->
            async(Dispatchers.IO) {
                probeTarget(target)?.let { server ->
                    val key = server.baseUrl.lowercase(Locale.US)
                    // Preserve mDNS discovery record if it already found this endpoint.
                    found.putIfAbsent(key, server)
                }
            }
        }.awaitAll()
    }

    private fun getActiveSearchDomains(network: Network? = null): List<String> {
        val cm = connectivityManager ?: return emptyList()
        val net = network ?: runCatching { cm.activeNetwork }.getOrNull() ?: return emptyList()
        val rawDomains = runCatching { cm.getLinkProperties(net)?.domains }.getOrNull()
        return parseSearchDomains(rawDomains)
    }

    private suspend fun querySrvRecords(
        network: Network?,
        qname: String,
        executor: Executor
    ): List<SrvRecord> {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return emptyList()
        return withTimeoutOrNull<List<SrvRecord>>(DNS_SRV_TIMEOUT_MS) {
            suspendCancellableCoroutine<List<SrvRecord>> { cont ->
                val cancelSignal = CancellationSignal()
                cont.invokeOnCancellation { runCatching { cancelSignal.cancel() } }
                try {
                    DnsResolver.getInstance().rawQuery(
                        network,
                        qname,
                        DnsResolver.CLASS_IN,
                        DNS_TYPE_SRV,
                        DnsResolver.FLAG_EMPTY,
                        executor,
                        cancelSignal,
                        object : DnsResolver.Callback<ByteArray> {
                            override fun onAnswer(answer: ByteArray, rcode: Int) {
                                if (!cont.isActive) return
                                if (rcode == 0) {
                                    cont.resume(parseDnsSrvResponse(answer))
                                } else {
                                    cont.resume(emptyList())
                                }
                            }

                            override fun onError(error: DnsResolver.DnsException) {
                                if (cont.isActive) {
                                    cont.resume(emptyList())
                                }
                            }
                        }
                    )
                } catch (_: Throwable) {
                    if (cont.isActive) {
                        cont.resume(emptyList())
                    }
                }
            }
        }.orEmpty()
    }

    private fun probeTarget(target: ProbeTarget): DiscoveredServer? {
        val baseUrl = buildBaseUrl(target.scheme, target.host, target.port)

        // Probe /api/mesh/health first (fast, lightweight)
        val meshHealth = executeSocketHttpGet(target, "/api/mesh/health")
        if (meshHealth != null) {
            when (meshHealth.statusCode) {
                in 200..299 -> {
                    val body = meshHealth.bodySnippet.lowercase(Locale.US)
                    if (body.contains("status") || body.contains("ok") || body.contains("nosignal") ||
                        body.contains("openmapzim") || body.contains("terrazim") || body.contains("endpoint")
                    ) {
                        val kind = if (target.port == 8094) "mesh_node" else "catalog"
                        return DiscoveredServer(
                            baseUrl = baseUrl,
                            host = target.host,
                            port = target.port,
                            label = target.label,
                            source = target.source,
                            kind = kind,
                            authRequired = false
                        )
                    }
                }
                401, 403 -> {
                    val body = meshHealth.bodySnippet.lowercase(Locale.US)
                    if (body.contains("auth") || body.contains("nosignal") || body.contains("openmapzim") || target.port == 8094) {
                        return DiscoveredServer(
                            baseUrl = baseUrl,
                            host = target.host,
                            port = target.port,
                            label = target.label,
                            source = target.source,
                            kind = "mesh_node",
                            authRequired = true
                        )
                    }
                }
            }
        }

        // Probe /api/mission/health (TerraZIM mission slicer)
        val missionHealth = executeSocketHttpGet(target, "/api/mission/health")
        if (missionHealth != null && missionHealth.statusCode in 200..299) {
            return DiscoveredServer(
                baseUrl = baseUrl,
                host = target.host,
                port = target.port,
                label = target.label,
                source = target.source,
                kind = "catalog",
                authRequired = false
            )
        }

        // Probe /downloads/ (static/slicer ZIM mirror directory)
        val downloads = executeSocketHttpGet(target, "/downloads/")
        if (downloads != null) {
            if (downloads.statusCode in 200..299) {
                val body = downloads.bodySnippet.lowercase(Locale.US)
                if (body.contains(".zim") || body.contains("terrazim") || body.contains("openmapzim") || body.contains("nosignal")) {
                    return DiscoveredServer(
                        baseUrl = baseUrl,
                        host = target.host,
                        port = target.port,
                        label = target.label,
                        source = target.source,
                        kind = "downloads",
                        authRequired = false
                    )
                }
            } else if (downloads.statusCode == 401 && target.port == 8094) {
                return DiscoveredServer(
                    baseUrl = baseUrl,
                    host = target.host,
                    port = target.port,
                    label = target.label,
                    source = target.source,
                    kind = "mesh_node",
                    authRequired = true
                )
            }
        }
        return null
    }

    private fun executeSocketHttpGet(target: ProbeTarget, path: String): HttpProbeResponse? {
        return runCatching {
            val rawSocket = Socket()
            rawSocket.connect(InetSocketAddress(target.connectIp, target.port), CONNECT_TIMEOUT_MS)
            rawSocket.soTimeout = READ_TIMEOUT_MS
            val socket: Socket = if (target.scheme == "https") {
                val sslFactory = SSLSocketFactory.getDefault() as SSLSocketFactory
                (sslFactory.createSocket(rawSocket, target.host, target.port, true) as SSLSocket).apply {
                    soTimeout = READ_TIMEOUT_MS
                    startHandshake()
                }
            } else {
                rawSocket
            }
            socket.use { s ->
                val urlHost = formatHostForUrl(target.host)
                val hostHeader = if ((target.scheme == "http" && target.port == 80) ||
                    (target.scheme == "https" && target.port == 443)
                ) {
                    urlHost
                } else {
                    "$urlHost:${target.port}"
                }
                val request = "GET $path HTTP/1.1\r\n" +
                    "Host: $hostHeader\r\n" +
                    "User-Agent: NoSignalMaps-Android/1.1\r\n" +
                    "Accept: application/json, text/html;q=0.8\r\n" +
                    "Connection: close\r\n\r\n"
                s.getOutputStream().write(request.toByteArray(Charsets.US_ASCII))
                s.getOutputStream().flush()

                val buf = ByteArray(4096)
                val input = BufferedInputStream(s.getInputStream())
                val sb = StringBuilder()
                var total = 0
                while (total < buf.size) {
                    val read = input.read(buf, total, buf.size - total)
                    if (read <= 0) break
                    total += read
                }
                if (total <= 0) return null
                sb.append(String(buf, 0, total, Charsets.UTF_8))
                parseHttpProbeResponse(sb.toString())
            }
        }.getOrNull()
    }

    private fun resolveRfc1918Host(hostname: String): String? {
        return runCatching {
            val addrs = InetAddress.getAllByName(hostname)
            addrs.firstOrNull { addr ->
                addr is Inet4Address && isRfc1918Ip(addr.hostAddress.orEmpty())
            }?.hostAddress
        }.getOrNull()
    }

    private fun resolveDiscoveredService(
        mgr: NsdManager,
        serviceInfo: NsdServiceInfo,
        serviceType: String,
        executor: Executor,
        out: ConcurrentHashMap<String, DiscoveredServer>
    ) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            runCatching {
                val cb = object : NsdManager.ServiceInfoCallback {
                    override fun onServiceInfoCallbackRegistrationFailed(errorCode: Int) {}
                    override fun onServiceLost() {}
                    override fun onServiceInfoCallbackUnregistered() {}
                    override fun onServiceUpdated(updated: NsdServiceInfo) {
                        val addr = updated.hostAddresses
                            .firstOrNull { it is Inet4Address && !it.isLoopbackAddress }
                            ?: updated.hostAddresses.firstOrNull()
                        val host = addr?.hostAddress?.let { stripScopeId(it) } ?: return
                        recordServer(updated.serviceName, host, updated.port, serviceType, out)
                        runCatching { mgr.unregisterServiceInfoCallback(this) }
                    }
                }
                mgr.registerServiceInfoCallback(serviceInfo, executor, cb)
            }
        } else {
            @Suppress("DEPRECATION")
            runCatching {
                mgr.resolveService(
                    serviceInfo,
                    object : NsdManager.ResolveListener {
                        override fun onResolveFailed(info: NsdServiceInfo, errorCode: Int) {}
                        override fun onServiceResolved(resolved: NsdServiceInfo) {
                            @Suppress("DEPRECATION")
                            val host = resolved.host?.hostAddress?.let { stripScopeId(it) } ?: return
                            recordServer(resolved.serviceName, host, resolved.port, serviceType, out)
                        }
                    }
                )
            }
        }
    }

    private fun recordServer(
        serviceName: String?,
        host: String,
        port: Int,
        serviceType: String,
        out: ConcurrentHashMap<String, DiscoveredServer>
    ) {
        if (host.isBlank() || port <= 0) return
        val baseUrl = buildBaseUrl("http", host, port)
        val key = baseUrl.lowercase(Locale.US)
        val isMesh = serviceType.contains("nosignalmesh", ignoreCase = true)
        out[key] = DiscoveredServer(
            baseUrl = baseUrl,
            host = host,
            port = port,
            label = serviceName?.takeIf { it.isNotBlank() } ?: host,
            source = "android_nsd",
            kind = if (isMesh) "mesh_node" else "catalog",
            authRequired = false
        )
    }

    companion object {
        private const val TAG = "LanDiscoveryManager"
        private const val PREFS_NAME = "nosignal_lan_discovery"
        private const val KEY_REMEMBERED_URLS = "remembered_lan_urls_v1"
        private const val MULTICAST_LOCK_TAG = "nosignal:mdns_discovery"
        private const val CONNECT_TIMEOUT_MS = 650
        private const val READ_TIMEOUT_MS = 900
        private const val DNS_SRV_TIMEOUT_MS = 1_500L
        private const val MAX_PROXY_RESPONSE_BYTES = 32 * 1024 * 1024
        const val DNS_TYPE_SRV = 33

        const val GENERIC_SERVICE_HOST_PREFIX = "nosignalmesh"
        val SERVICE_TYPES = listOf("_nosignalmesh._tcp.", "_openmapzim._tcp.")
        val STANDARD_PROBE_PORTS = listOf(8093, 8094, 443)

        fun stripScopeId(rawHost: String): String {
            var h = rawHost.trim()
            if (h.startsWith("[") && h.endsWith("]") && h.length >= 2) {
                h = h.substring(1, h.length - 1)
            }
            val pct = h.indexOf('%')
            return if (pct >= 0) h.substring(0, pct) else h
        }

        fun formatHostForUrl(rawHost: String): String {
            val clean = stripScopeId(rawHost)
            return if (clean.contains(':')) "[$clean]" else clean
        }

        fun isLocalOrPrivateIpv6(rawHost: String): Boolean {
            val h = stripScopeId(rawHost).lowercase(Locale.US)
            if (!h.contains(':')) return false
            if (h == "::1") return true
            if (h.startsWith("fc") || h.startsWith("fd") || h.startsWith("fe8") ||
                h.startsWith("fe9") || h.startsWith("fea") || h.startsWith("feb")
            ) {
                return true
            }
            if (h.startsWith("::ffff:")) {
                val mapped = h.removePrefix("::ffff:")
                return mapped == "127.0.0.1" || isRfc1918Ip(mapped)
            }
            return false
        }

        fun isAllowedLocalInetAddress(addr: InetAddress): Boolean {
            if (addr.isLoopbackAddress || addr.isSiteLocalAddress || addr.isLinkLocalAddress) {
                return true
            }
            val host = stripScopeId(addr.hostAddress.orEmpty())
            if (addr is Inet4Address) {
                return host == "127.0.0.1" || isRfc1918Ip(host)
            }
            if (addr is Inet6Address) {
                return isLocalOrPrivateIpv6(host)
            }
            return false
        }

        fun isRfc1918Ip(ip: String): Boolean {
            val parts = ip.trim().split('.')
            if (parts.size != 4) return false
            val nums = parts.map { it.toIntOrNull() ?: return false }
            if (nums.any { it !in 0..255 }) return false
            val (a, b, _, _) = nums
            return a == 10 || (a == 172 && b in 16..31) || (a == 192 && b == 168)
        }

        fun parseSearchDomains(rawDomains: String?): List<String> {
            if (rawDomains.isNullOrBlank()) return emptyList()
            val out = linkedSetOf<String>()
            for (token in rawDomains.split(',', ' ', '\t', ';')) {
                val cleaned = token.trim().trim('.').lowercase(Locale.US)
                if (cleaned.isEmpty() || cleaned.length > 253) continue
                if (!cleaned.matches(Regex("^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$"))) continue
                out.add(cleaned)
                if (out.size >= 4) break
            }
            return out.toList()
        }

        fun buildGenericLocalHostnames(searchDomains: List<String>): List<String> {
            val out = linkedSetOf("$GENERIC_SERVICE_HOST_PREFIX.local")
            for (domain in searchDomains) {
                val clean = domain.trim().trim('.').lowercase(Locale.US)
                if (clean.isEmpty() || clean == "local") continue
                out.add("$GENERIC_SERVICE_HOST_PREFIX.$clean")
            }
            return out.toList()
        }

        fun isHostInSearchDomains(host: String, searchDomains: List<String>): Boolean {
            val h = host.trim().trimEnd('.').lowercase(Locale.US)
            if (h.isEmpty()) return false
            return searchDomains.any { domain ->
                val d = domain.trim().trim('.').lowercase(Locale.US)
                d.isNotEmpty() && (h == d || h.endsWith(".$d"))
            }
        }

        /**
         * Parses an RFC 1035 / RFC 2782 wire-format DNS response packet and extracts all valid
         * `SRV` (type 33) records, supporting DNS name compression pointers safely.
         */
        fun parseDnsSrvResponse(packet: ByteArray): List<SrvRecord> {
            if (packet.size < 12) return emptyList()
            val flags = readU16(packet, 2)
            val rcode = flags and 0x0F
            if (rcode != 0) return emptyList()

            val qdCount = readU16(packet, 4)
            val anCount = readU16(packet, 6)
            var offset = 12

            for (i in 0 until qdCount) {
                val nameRes = readDnsName(packet, offset) ?: return emptyList()
                offset = nameRes.second + 4 // QTYPE (2) + QCLASS (2)
                if (offset > packet.size) return emptyList()
            }

            val records = mutableListOf<SrvRecord>()
            for (i in 0 until anCount) {
                val nameRes = readDnsName(packet, offset) ?: break
                offset = nameRes.second
                if (offset + 10 > packet.size) break
                val type = readU16(packet, offset)
                val rdLength = readU16(packet, offset + 8)
                offset += 10
                if (offset + rdLength > packet.size) break
                if (type == DNS_TYPE_SRV && rdLength >= 7) {
                    val priority = readU16(packet, offset)
                    val weight = readU16(packet, offset + 2)
                    val port = readU16(packet, offset + 4)
                    val targetRes = readDnsName(packet, offset + 6)
                    val target = targetRes?.first?.trimEnd('.')?.lowercase(Locale.US).orEmpty()
                    if (target.isNotEmpty() && port in 1..65535) {
                        records.add(
                            SrvRecord(
                                priority = priority,
                                weight = weight,
                                port = port,
                                target = target
                            )
                        )
                    }
                }
                offset += rdLength
            }
            return records
        }

        private fun readU16(buf: ByteArray, offset: Int): Int {
            return ((buf[offset].toInt() and 0xFF) shl 8) or (buf[offset + 1].toInt() and 0xFF)
        }

        private fun readDnsName(packet: ByteArray, startOffset: Int): Pair<String, Int>? {
            val labels = mutableListOf<String>()
            var pos = startOffset
            var nextOffset = -1
            var jumps = 0

            while (pos < packet.size) {
                val len = packet[pos].toInt() and 0xFF
                if (len == 0) {
                    if (nextOffset == -1) nextOffset = pos + 1
                    break
                }
                if ((len and 0xC0) == 0xC0) {
                    if (pos + 1 >= packet.size) return null
                    val ptr = ((len and 0x3F) shl 8) or (packet[pos + 1].toInt() and 0xFF)
                    if (ptr >= packet.size) return null
                    if (nextOffset == -1) nextOffset = pos + 2
                    pos = ptr
                    jumps += 1
                    if (jumps > 16) return null
                } else {
                    if ((len and 0xC0) != 0) return null
                    pos += 1
                    if (pos + len > packet.size) return null
                    labels.add(String(packet, pos, len, Charsets.US_ASCII))
                    pos += len
                }
            }
            if (nextOffset == -1) return null
            return labels.joinToString(".") to nextOffset
        }

        fun parseHttpProbeResponse(rawResponse: String): HttpProbeResponse? {
            val firstLine = rawResponse.lineSequence().firstOrNull()?.trim() ?: return null
            val parts = firstLine.split(Regex("\\s+"))
            if (parts.size < 2 || !parts[0].startsWith("HTTP/")) return null
            val code = parts[1].toIntOrNull() ?: return null
            val bodyIdx = rawResponse.indexOf("\r\n\r\n")
            val body = if (bodyIdx >= 0) rawResponse.substring(bodyIdx + 4) else ""
            return HttpProbeResponse(statusCode = code, bodySnippet = body)
        }

        fun buildBaseUrl(scheme: String, host: String, port: Int): String {
            val urlHost = formatHostForUrl(host)
            return if ((scheme == "http" && port == 80) || (scheme == "https" && port == 443)) {
                "$scheme://$urlHost"
            } else {
                "$scheme://$urlHost:$port"
            }
        }
    }
}
