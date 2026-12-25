import Foundation
#if canImport(Darwin)
import Darwin
#endif
#if canImport(Network)
import Network
#endif

public struct DiscoveredLanServer: Sendable, Equatable, Codable {
    public let baseUrl: String
    public let host: String
    public let port: Int
    public let label: String
    public let source: String
    public let kind: String
    public let packCount: Int?
    public let authRequired: Bool

    public init(
        baseUrl: String,
        host: String,
        port: Int,
        label: String,
        source: String,
        kind: String,
        packCount: Int? = nil,
        authRequired: Bool = false
    ) {
        self.baseUrl = baseUrl
        self.host = host
        self.port = port
        self.label = label
        self.source = source
        self.kind = kind
        self.packCount = packCount
        self.authRequired = authRequired
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "baseUrl": baseUrl,
            "host": host,
            "port": port,
            "label": label,
            "source": source,
            "kind": kind,
            "authRequired": authRequired
        ]
        if let packCount {
            dict["packCount"] = packCount
        }
        return dict
    }
}

public struct PrivateIPv4Subnet: Sendable, Equatable {
    public let interfaceName: String
    public let localIp: String
    public let prefix: String

    public init(interfaceName: String, localIp: String, prefix: String) {
        self.interfaceName = interfaceName
        self.localIp = localIp
        self.prefix = prefix
    }
}

public enum LanServerProbeClassifier {
    private static let fingerprintTokens: [String] = [
        "x-nosignal-manifest-root",
        "x-nosignal-drop-url",
        "x-nosignal-transport",
        "x-nosignal-qr-uri",
        "x-terrazim-blake3-root",
        "x-terrazim-exempt-lan"
    ]

    public static func isPrivateRFC1918(_ ip: String) -> Bool {
        let parts = ip.split(separator: ".").compactMap { Int($0) }
        guard parts.count == 4, parts.allSatisfy({ (0...255).contains($0) }) else {
            return false
        }
        if parts[0] == 10 { return true }
        if parts[0] == 172 && (16...31).contains(parts[1]) { return true }
        if parts[0] == 192 && parts[1] == 168 { return true }
        return false
    }

    public static func hasNoSignalSignature(headers: [String: String]) -> Bool {
        for (k, v) in headers {
            let lk = k.lowercased()
            let lv = v.lowercased()
            if fingerprintTokens.contains(where: { lk.contains($0) || lv.contains($0) }) {
                return true
            }
        }
        return false
    }

    public static func classifyHttpProbe(
        baseUrl: String,
        host: String,
        port: Int,
        path: String,
        statusCode: Int,
        headers: [String: String],
        bodyData: Data?,
        source: String
    ) -> DiscoveredLanServer? {
        let normalizedBase = RemoteCatalogParser.normalizeBaseURL(baseUrl)

        // Fast-path: any NoSignalMesh / TerraZIM auth-gated endpoint identifies itself immediately via headers
        if statusCode == 401 && hasNoSignalSignature(headers: headers) {
            return DiscoveredLanServer(
                baseUrl: normalizedBase,
                host: host,
                port: port,
                label: "NoSignalMesh Node (Auth Required)",
                source: source,
                kind: "mesh_node",
                packCount: nil,
                authRequired: true
            )
        }

        if path == "/api/catalog.json" && (200...299).contains(statusCode), let bodyData {
            if let packs = RemoteCatalogParser.parseCatalogJSON(data: bodyData, baseURL: normalizedBase) {
                return DiscoveredLanServer(
                    baseUrl: normalizedBase,
                    host: host,
                    port: port,
                    label: "NoSignalMesh Server (\(packs.count) maps)",
                    source: source,
                    kind: "catalog",
                    packCount: packs.count,
                    authRequired: false
                )
            }
            return nil
        }

        if path == "/downloads/" && (200...299).contains(statusCode), let bodyData {
            let html = String(data: bodyData, encoding: .utf8) ?? String(data: bodyData, encoding: .isoLatin1) ?? ""
            let packs = RemoteCatalogParser.parseDownloadsDirectoryHTML(html: html, baseURL: normalizedBase)
            if !packs.isEmpty {
                return DiscoveredLanServer(
                    baseUrl: normalizedBase,
                    host: host,
                    port: port,
                    label: "NoSignalMaps Downloads (\(packs.count) maps)",
                    source: source,
                    kind: "downloads",
                    packCount: packs.count,
                    authRequired: false
                )
            }
            return nil
        }

        if path == "/api/mesh/addr" && (200...299).contains(statusCode), let bodyData {
            if let parsed = RemoteCatalogParser.parseMeshAddrJSON(data: bodyData, baseURL: normalizedBase) {
                let count = parsed.packs.count
                return DiscoveredLanServer(
                    baseUrl: normalizedBase,
                    host: host,
                    port: port,
                    label: count > 0 ? "NoSignalMesh Node (\(count) maps)" : "NoSignalMesh Node",
                    source: source,
                    kind: "mesh_node",
                    packCount: count > 0 ? count : nil,
                    authRequired: false
                )
            }
            return nil
        }

        if path == "/api/mesh/health" || path == "/api/node/health" {
            let hasSig = hasNoSignalSignature(headers: headers)
            if statusCode == 401 && (hasSig || path == "/api/mesh/health") {
                return DiscoveredLanServer(
                    baseUrl: normalizedBase,
                    host: host,
                    port: port,
                    label: "NoSignalMesh Node (Auth Required)",
                    source: source,
                    kind: "mesh_node",
                    packCount: nil,
                    authRequired: true
                )
            }
            if (200...299).contains(statusCode) {
                let text = bodyData.flatMap { String(data: $0, encoding: .utf8) }?.lowercased() ?? ""
                if hasSig || text.contains("\"status\"") || text.contains("\"ok\"") || text.contains("\"mesh\"") || text.contains("\"node_connected\"") || text.contains("\"site_name\"") || text.contains("nosignal") || text.contains("openmapzim") {
                    return DiscoveredLanServer(
                        baseUrl: normalizedBase,
                        host: host,
                        port: port,
                        label: "NoSignalMesh Node",
                        source: source,
                        kind: "mesh_node",
                        packCount: nil,
                        authRequired: false
                    )
                }
            }
        }

        return nil
    }

    public static func sortServers(_ servers: [DiscoveredLanServer]) -> [DiscoveredLanServer] {
        let rank: (DiscoveredLanServer) -> Int = { s in
            if !s.authRequired && s.kind == "catalog" { return 0 }
            if !s.authRequired && s.kind == "downloads" { return 1 }
            if !s.authRequired && s.kind == "mesh_node" { return 2 }
            if s.kind == "bonjour" { return 3 }
            return 4
        }
        return servers.sorted { a, b in
            let ra = rank(a)
            let rb = rank(b)
            if ra != rb { return ra < rb }
            let pa = a.packCount ?? -1
            let pb = b.packCount ?? -1
            if pa != pb { return pa > pb }
            if a.host != b.host { return a.host < b.host }
            return a.port < b.port
        }
    }

    public static func extractPrivateIPv4Subnets() -> [PrivateIPv4Subnet] {
        var result: [PrivateIPv4Subnet] = []
        var ifaddrPtr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddrPtr) == 0, let first = ifaddrPtr else {
            return []
        }
        defer { freeifaddrs(first) }

        var ptr: UnsafeMutablePointer<ifaddrs>? = first
        while let current = ptr {
            defer { ptr = current.pointee.ifa_next }
            let flags = Int32(current.pointee.ifa_flags)
            guard (flags & IFF_UP) != 0, (flags & IFF_LOOPBACK) == 0 else { continue }
            guard let addr = current.pointee.ifa_addr, addr.pointee.sa_family == UInt8(AF_INET) else { continue }
            let name = String(cString: current.pointee.ifa_name)
            // Only Wi-Fi / Ethernet LAN interfaces; never cellular (pdp_ip*) or VPN/Tailscale (utun*)
            guard name.hasPrefix("en") || name.hasPrefix("eth") else { continue }

            var hostBuf = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            let err = getnameinfo(
                addr,
                socklen_t(addr.pointee.sa_len),
                &hostBuf,
                socklen_t(hostBuf.count),
                nil,
                0,
                NI_NUMERICHOST
            )
            guard err == 0 else { continue }
            let ip = String(cString: hostBuf)
            guard isPrivateRFC1918(ip) else { continue }
            let octets = ip.split(separator: ".")
            guard octets.count == 4 else { continue }
            let prefix = "\(octets[0]).\(octets[1]).\(octets[2])"
            if !result.contains(where: { $0.prefix == prefix }) {
                result.append(PrivateIPv4Subnet(interfaceName: name, localIp: ip, prefix: prefix))
            }
        }
        return result
    }
}

/// Strictly on-demand LAN NoSignalMesh server discovery combining Bonjour (`NWBrowser`)
/// for `_nosignalmesh._tcp` / `_nosignaldrop._tcp`, mDNS `.local` hostname checks, and
/// a fast non-blocking TCP + HTTP probe across the active RFC1918 `/24` Wi-Fi subnet.
public final class LanServerDiscovery: @unchecked Sendable {
    private final class OnceFlag: @unchecked Sendable {
        private let lock = NSLock()
        private var done = false

        func claim() -> Bool {
            lock.lock()
            defer { lock.unlock() }
            if done { return false }
            done = true
            return true
        }
    }

    private final class DiscoveryState: @unchecked Sendable {
        private let lock = NSLock()
        private var found: [String: DiscoveredLanServer] = [:]
        private var completed = false
        private var activeBrowsers: [Any] = []

        func addBrowser(_ browser: Any) {
            lock.lock()
            activeBrowsers.append(browser)
            lock.unlock()
        }

        func record(_ server: DiscoveredLanServer) {
            let key = "\(server.host.lowercased()):\(server.port)"
            lock.lock()
            if let existing = found[key] {
                if existing.kind == "bonjour" || (existing.packCount == nil && server.packCount != nil) {
                    found[key] = server
                }
            } else {
                found[key] = server
            }
            lock.unlock()
        }

        func finish() -> [DiscoveredLanServer]? {
            lock.lock()
            guard !completed else {
                lock.unlock()
                return nil
            }
            completed = true
            let snapshot = Array(found.values)
            let browsers = activeBrowsers
            activeBrowsers.removeAll()
            lock.unlock()
            #if canImport(Network)
            for item in browsers {
                if let browser = item as? NWBrowser {
                    browser.cancel()
                }
            }
            #endif
            return snapshot
        }
    }

    public static let shared = LanServerDiscovery()
    public static let defaultProbePorts: [Int] = [8094, 8093, 8092, 8095, 8111, 8113, 8091, 8090, 443]
    public static let defaultMdnsHosts: [String] = ["nosignalmesh.local", "openmapzim.local", "nomad.local"]
    public static let bonjourServiceTypes: [String] = ["_nosignalmesh._tcp", "_openmapzim._tcp", "_nosignaldrop._tcp"]

    public init() {}

    public func discover(
        timeoutSeconds: Double = 3.5,
        completion: @escaping @Sendable ([DiscoveredLanServer]) -> Void
    ) {
        let clampedTimeout = max(1.0, min(8.0, timeoutSeconds))
        let state = DiscoveryState()

        let recordServer: @Sendable (DiscoveredLanServer) -> Void = { server in
            state.record(server)
        }

        let finishOnce: @Sendable () -> Void = {
            guard let snapshot = state.finish() else { return }
            completion(LanServerProbeClassifier.sortServers(snapshot))
        }

        let workGroup = DispatchGroup()

        // Stage 1: Bonjour browse on allowed NSBonjourServices (no Info.plist additions needed)
        #if canImport(Network)
        let browserQueue = DispatchQueue(label: "org.nosignalmaps.lan.bonjour", qos: .utility)
        for svcType in Self.bonjourServiceTypes {
            let params = NWParameters.tcp
            params.includePeerToPeer = false
            let browser = NWBrowser(for: .bonjour(type: svcType, domain: "local."), using: params)
            browser.browseResultsChangedHandler = { results, _ in
                for res in results {
                    guard case let .service(name, type, _, _) = res.endpoint else { continue }
                    self.resolveBonjourEndpoint(endpoint: res.endpoint, name: name, type: type, queue: browserQueue) { server in
                        if let server {
                            recordServer(server)
                        }
                    }
                }
            }
            state.addBrowser(browser)
            browser.start(queue: browserQueue)
        }
        #endif

        // Stage 2a: Direct mDNS hostname probes (+ Simulator localhost probes)
        workGroup.enter()
        DispatchQueue.global(qos: .utility).async {
            defer { workGroup.leave() }
            let mdnsGroup = DispatchGroup()
            for host in Self.defaultMdnsHosts {
                for port in [8094, 8093, 8092, 8095, 443, 8091, 8090] {
                    mdnsGroup.enter()
                    self.verifyHttpHost(host: host, port: port, source: "mdns_host") { server in
                        if let server {
                            recordServer(server)
                        }
                        mdnsGroup.leave()
                    }
                }
            }
            #if targetEnvironment(simulator)
            for port in [8094, 8093, 8092, 8095] {
                mdnsGroup.enter()
                self.verifyHttpHost(host: "127.0.0.1", port: port, source: "simulator_localhost") { server in
                    if let server {
                        recordServer(server)
                    }
                    mdnsGroup.leave()
                }
            }
            #endif
            _ = mdnsGroup.wait(timeout: .now() + min(2.5, clampedTimeout))
        }

        // Stage 2b: Fast non-blocking TCP sweep across ALL active Wi-Fi/Ethernet RFC1918 /24 subnets
        // Streams HTTP verification immediately per batch so open hosts finish well before deadline.
        workGroup.enter()
        DispatchQueue.global(qos: .utility).async {
            defer { workGroup.leave() }
            let subnets = LanServerProbeClassifier.extractPrivateIPv4Subnets()
            guard !subnets.isEmpty else { return }

            let wave1Set = Set((1...50).map { $0 } + [100, 150, 200, 250, 254])
            let wave1Hosts = Array(wave1Set).sorted()
            let wave2Hosts = (51...253).filter { !wave1Set.contains($0) }

            let totalDeadline = Date().addingTimeInterval(clampedTimeout)
            let sweepDeadline = Date().addingTimeInterval(max(1.0, min(clampedTimeout - 1.0, 2.2)))
            let verifyGroup = DispatchGroup()

            let verifyOpenHost: @Sendable (String, Int) -> Void = { host, port in
                verifyGroup.enter()
                self.verifyHttpHost(host: host, port: port, source: "lan_probe") { server in
                    if let server {
                        recordServer(server)
                    }
                    verifyGroup.leave()
                }
            }

            for subnet in subnets where Date() < sweepDeadline {
                Self.tcpSweep(
                    prefix: subnet.prefix,
                    localIp: subnet.localIp,
                    lastOctets: wave1Hosts,
                    ports: Self.defaultProbePorts,
                    timeoutMs: 150,
                    batchSize: 64,
                    deadline: sweepDeadline,
                    onOpen: verifyOpenHost
                )
            }

            if Date() < sweepDeadline {
                for subnet in subnets where Date() < sweepDeadline {
                    Self.tcpSweep(
                        prefix: subnet.prefix,
                        localIp: subnet.localIp,
                        lastOctets: wave2Hosts,
                        ports: [8094, 8093, 8092, 8095, 8113, 8091, 443],
                        timeoutMs: 120,
                        batchSize: 64,
                        deadline: sweepDeadline,
                        onOpen: verifyOpenHost
                    )
                }
            }

            let remaining = max(0.8, totalDeadline.timeIntervalSinceNow)
            _ = verifyGroup.wait(timeout: .now() + remaining)
        }

        DispatchQueue.global(qos: .utility).async {
            _ = workGroup.wait(timeout: .now() + clampedTimeout + 0.8)
            finishOnce()
        }
    }

    #if canImport(Network)
    private func resolveBonjourEndpoint(
        endpoint: NWEndpoint,
        name: String,
        type: String,
        queue: DispatchQueue,
        completion: @escaping @Sendable (DiscoveredLanServer?) -> Void
    ) {
        let conn = NWConnection(to: endpoint, using: .tcp)
        let once = OnceFlag()
        let resolvedFlag = OnceFlag()
        let finish: @Sendable (DiscoveredLanServer?) -> Void = { server in
            guard once.claim() else { return }
            conn.cancel()
            completion(server)
        }

        conn.stateUpdateHandler = { state in
            switch state {
            case .ready:
                guard resolvedFlag.claim() else { return }
                if let remote = conn.currentPath?.remoteEndpoint,
                   case let .hostPort(host, port) = remote {
                    let hostStr = Self.stripInterfaceSuffix("\(host)")
                    let urlHost = RemoteCatalogParser.formatHostForURL(hostStr)
                    let portInt = Int(port.rawValue)
                    let scheme = portInt == 443 ? "https" : "http"
                    let fallbackUrl = (scheme == "https" && portInt == 443) || (scheme == "http" && portInt == 80)
                        ? "\(scheme)://\(urlHost)"
                        : "\(scheme)://\(urlHost):\(portInt)"
                    let bonjourFallback = DiscoveredLanServer(
                        baseUrl: fallbackUrl,
                        host: hostStr,
                        port: portInt,
                        label: "\(name) (\(type))",
                        source: "bonjour",
                        kind: "bonjour",
                        packCount: nil,
                        authRequired: false
                    )
                    // Close the probe TCP socket immediately now that host/port are resolved,
                    // then allow up to 2.5s for HTTP verification (falling back to the resolved Bonjour hit).
                    conn.cancel()
                    queue.asyncAfter(deadline: .now() + 2.5) {
                        finish(bonjourFallback)
                    }
                    self.verifyHttpHost(host: hostStr, port: portInt, source: "bonjour") { verified in
                        finish(verified ?? bonjourFallback)
                    }
                } else {
                    finish(nil)
                }
            case .failed, .cancelled:
                if resolvedFlag.claim() {
                    finish(nil)
                }
            default:
                break
            }
        }
        conn.start(queue: queue)
        // Separate 1.5s timeout for TCP/Bonjour address resolution only (never cancels HTTP verify).
        queue.asyncAfter(deadline: .now() + 1.5) {
            if resolvedFlag.claim() {
                finish(nil)
            }
        }
    }

    private static func stripInterfaceSuffix(_ rawHost: String) -> String {
        if let pct = rawHost.firstIndex(of: "%") {
            return String(rawHost[..<pct])
        }
        return rawHost
    }
    #endif

    private func verifyHttpHost(
        host: String,
        port: Int,
        source: String,
        completion: @escaping @Sendable (DiscoveredLanServer?) -> Void
    ) {
        let urlHost = RemoteCatalogParser.formatHostForURL(host)
        let baseUrl = port == 443 ? "https://\(urlHost)" : "http://\(urlHost):\(port)"
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 1.8
        config.timeoutIntervalForResource = 2.5
        config.waitsForConnectivity = false
        let session = URLSession(configuration: config)

        let paths = ["/api/mesh/health", "/api/catalog.json", "/api/mesh/addr", "/downloads/", "/api/node/health"]
        let probeGroup = DispatchGroup()
        let hitsLock = NSLock()
        var hits: [DiscoveredLanServer] = []

        for path in paths {
            guard let url = URL(string: "\(baseUrl)\(path)") else { continue }
            probeGroup.enter()
            var req = URLRequest(url: url)
            req.httpMethod = "GET"
            req.timeoutInterval = 1.8
            session.dataTask(with: req) { data, response, _ in
                defer { probeGroup.leave() }
                guard let http = response as? HTTPURLResponse else { return }
                var hdrs: [String: String] = [:]
                for (k, v) in http.allHeaderFields {
                    hdrs[String(describing: k)] = String(describing: v)
                }
                if let hit = LanServerProbeClassifier.classifyHttpProbe(
                    baseUrl: baseUrl,
                    host: host,
                    port: port,
                    path: path,
                    statusCode: http.statusCode,
                    headers: hdrs,
                    bodyData: data,
                    source: source
                ) {
                    hitsLock.lock()
                    hits.append(hit)
                    hitsLock.unlock()
                }
            }.resume()
        }

        probeGroup.notify(queue: DispatchQueue.global(qos: .utility)) {
            session.finishTasksAndInvalidate()
            hitsLock.lock()
            let snapshot = hits
            hitsLock.unlock()
            completion(LanServerProbeClassifier.sortServers(snapshot).first)
        }
    }

    private static func tcpSweep(
        prefix: String,
        localIp: String,
        lastOctets: [Int],
        ports: [Int],
        timeoutMs: Int32,
        batchSize: Int,
        deadline: Date,
        onOpen: @Sendable (String, Int) -> Void
    ) {
        var targets: [(String, Int)] = []
        targets.reserveCapacity(lastOctets.count * ports.count)
        for octet in lastOctets {
            let ip = "\(prefix).\(octet)"
            if ip == localIp { continue }
            for port in ports {
                targets.append((ip, port))
            }
        }

        var idx = 0
        while idx < targets.count && Date() < deadline {
            let end = min(targets.count, idx + max(1, batchSize))
            let batch = targets[idx..<end]
            idx = end

            var pending: [(fd: Int32, host: String, port: Int)] = []
            pending.reserveCapacity(batch.count)
            var pfds: [pollfd] = []
            pfds.reserveCapacity(batch.count)

            for (host, port) in batch {
                let fd = socket(AF_INET, SOCK_STREAM, 0)
                if fd < 0 { continue }
                let flags = fcntl(fd, F_GETFL, 0)
                _ = fcntl(fd, F_SETFL, flags | O_NONBLOCK)

                var addr = sockaddr_in()
                addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
                addr.sin_family = sa_family_t(AF_INET)
                addr.sin_port = in_port_t(port).bigEndian
                let parsed = host.withCString { inet_pton(AF_INET, $0, &addr.sin_addr) }
                if parsed != 1 {
                    close(fd)
                    continue
                }

                let rc = withUnsafePointer(to: &addr) {
                    $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                        connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
                    }
                }
                if rc == 0 {
                    close(fd)
                    onOpen(host, port)
                } else if errno == EINPROGRESS {
                    pending.append((fd: fd, host: host, port: port))
                    pfds.append(pollfd(fd: fd, events: Int16(POLLOUT), revents: 0))
                } else {
                    close(fd)
                }
            }

            if !pfds.isEmpty {
                let ready = poll(&pfds, nfds_t(pfds.count), timeoutMs)
                if ready > 0 {
                    for i in 0..<pfds.count {
                        let rev = pfds[i].revents
                        if (rev & Int16(POLLOUT)) != 0 {
                            var soErr: Int32 = 0
                            var soLen = socklen_t(MemoryLayout<Int32>.size)
                            if getsockopt(pfds[i].fd, SOL_SOCKET, SO_ERROR, &soErr, &soLen) == 0 && soErr == 0 {
                                onOpen(pending[i].host, pending[i].port)
                            }
                        }
                    }
                }
                for item in pending {
                    close(item.fd)
                }
            }
        }
    }
}
