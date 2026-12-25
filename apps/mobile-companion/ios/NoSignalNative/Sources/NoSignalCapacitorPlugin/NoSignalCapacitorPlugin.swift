import Foundation
import NoSignalLoopbackCore
#if canImport(Capacitor)
import Capacitor
#endif
#if canImport(UIKit)
import UIKit
#endif
#if canImport(NetworkExtension) && os(iOS)
import NetworkExtension
#endif

public struct NoSignalNativeStatus: Sendable, Codable {
    public let loopbackBaseUrl: String
    public let archiveCount: Int
    public let libzimLinked: Bool
    public let rustZimEngine: Bool
    public let archives: [ZimCatalogSummary]

    public init(
        loopbackBaseUrl: String,
        archiveCount: Int,
        libzimLinked: Bool,
        rustZimEngine: Bool = false,
        archives: [ZimCatalogSummary] = []
    ) {
        self.loopbackBaseUrl = loopbackBaseUrl
        self.archiveCount = archiveCount
        self.libzimLinked = libzimLinked
        self.rustZimEngine = rustZimEngine
        self.archives = archives
    }

    public func toDictionary() -> [String: Any] {
        [
            "loopbackBaseUrl": loopbackBaseUrl,
            "archiveCount": archiveCount,
            "libzimLinked": libzimLinked,
            "rustZimEngine": rustZimEngine,
            "archives": archives.map { $0.toDictionary() }
        ]
    }
}

public enum LoopbackRecoveryResult: Sendable, Equatable {
    case notApplicable
    case healthy(port: UInt16)
    case restarted(previousPort: UInt16, newPort: UInt16, reregisteredCount: Int, usedSwiftFallback: Bool)
    case failed(String)
}

public struct TrackRecordingStopResult: Sendable, Codable {
    public let recording: Bool
    public let gpxPath: String?
}

public struct LocalDropHotspotState: Sendable, Codable {
    public let active: Bool
    public let transport: String
    public let error: String?

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "active": active,
            "transport": transport
        ]
        if let error { dict["error"] = error }
        return dict
    }
}

/// Bridge facade exposed to Capacitor `NoSignalNative` plugin on iOS.
/// When compiled inside Capacitor iOS (`canImport(Capacitor)`), wraps CAPPlugin;
/// compiles cleanly on macOS as a pure Swift bridge for verification.
public final class NoSignalNativeBridge: NSObject, @unchecked Sendable {
    public static let shared = NoSignalNativeBridge()
    public static let loopbackRecoveredNotification = Notification.Name("NoSignalNativeBridgeLoopbackRecovered")

    public let server = LoopbackZimServer()
    public let dropManager = NoSignalDropManager.shared

    /// Optional callback invoked when iOS foreground recovery restarts the loopback socket.
    public var onLoopbackRecovered: (@Sendable (_ status: NoSignalNativeStatus, _ previousPort: UInt16, _ portChanged: Bool) -> Void)?

    /// Optional test hook overriding `NoSignalMeshBridge.pullMeshBlobToFile` for SwiftPM tests.
    public var meshBlobPullExecutor: ((_ id: String, _ blake3Root: String, _ expectedSize: UInt64, _ seedPeersJson: String, _ outputPath: String, _ onProgress: @escaping @Sendable (Int64, Int64) -> Void) throws -> MeshBlobPullResult)?

    private let lock = NSLock()
    private let loopbackRecoveryQueue = DispatchQueue(label: "org.nosignalmaps.loopback.recovery", qos: .userInitiated)
    private let meshPullQueue = DispatchQueue(label: "org.nosignalmaps.app.mesh.pull", qos: .userInitiated, attributes: .concurrent)
    private var archivePaths: [String: URL] = [:]
    private var trackedZimPaths: [String: String] = [:]
    private var bundledArchiveIds: Set<String> = []
    private var lastJoinedHotspotSsid: String?
    private var meshNode: NoSignalMeshBridge?
    private var meshRelayMode: String = "disabled"
    private var meshPullStatuses: [String: BackgroundDownloadProgress] = [:]
    private var meshPullTransferKeys: [String: [String]] = [:]
    private var meshPullCancelledIds: Set<String> = []
    private var rustLoopback: NoSignalStandaloneLoopbackBridge?
    private var usingRustLoopback: Bool = false
    private var activeLoopbackPort: UInt16 = 0
    private var activeOriginAllowlist: [String] = NoSignalStandaloneLoopbackBridge.defaultOriginAllowlist
    private var foregroundObserver: NSObjectProtocol?

    public override init() {
        super.init()
    }

    deinit {
        if let observer = foregroundObserver {
            NotificationCenter.default.removeObserver(observer)
        }
    }

    public var isUsingRustLoopback: Bool {
        lock.lock()
        defer { lock.unlock() }
        return usingRustLoopback
    }

    public func startLoopbackServer(
        preferredPort: UInt16 = 0,
        originAllowlist: [String] = NoSignalStandaloneLoopbackBridge.defaultOriginAllowlist
    ) throws -> NoSignalNativeStatus {
        #if canImport(Libzim)
        let libzimLinked = true
        #else
        let libzimLinked = false
        #endif

        // Prefer the zero-Iroh Rust StandaloneLoopbackServer (`mobile_http.rs` + `ruzstd`)
        // whenever `NoSignalMeshFFI.xcframework` is linked on iOS, falling back cleanly
        // to Swift `LoopbackZimServer` on macOS tests or if Rust bind fails.
        if NoSignalStandaloneLoopbackBridge.isAvailable {
            do {
                let rustBridge: NoSignalStandaloneLoopbackBridge
                lock.lock()
                if let existing = rustLoopback {
                    rustBridge = existing
                } else {
                    let created = try NoSignalStandaloneLoopbackBridge()
                    rustLoopback = created
                    rustBridge = created
                }
                lock.unlock()

                let rustStatus = try rustBridge.start(
                    port: preferredPort,
                    originAllowlist: originAllowlist
                )
                lock.lock()
                usingRustLoopback = true
                activeLoopbackPort = rustStatus.port
                activeOriginAllowlist = originAllowlist
                lock.unlock()

                installForegroundRecoveryObserverIfNeeded()
                scanAndRegisterLocalArchives()
                let summaries = listRegisteredZims()
                return NoSignalNativeStatus(
                    loopbackBaseUrl: rustStatus.baseUrl,
                    archiveCount: summaries.count,
                    libzimLinked: libzimLinked,
                    rustZimEngine: true,
                    archives: summaries
                )
            } catch {
                lock.lock()
                usingRustLoopback = false
                lock.unlock()
                // Fall through cleanly to Swift LoopbackZimServer fallback below.
            }
        }

        let boundPort = try server.start(preferredPort: preferredPort)
        lock.lock()
        usingRustLoopback = false
        activeLoopbackPort = boundPort
        activeOriginAllowlist = originAllowlist
        lock.unlock()

        scanAndRegisterLocalArchives()
        let summaries = server.registeredSummaries()
        return NoSignalNativeStatus(
            loopbackBaseUrl: server.baseURLString,
            archiveCount: summaries.count,
            libzimLinked: libzimLinked,
            rustZimEngine: false,
            archives: summaries
        )
    }

    public func stopLoopbackServer() {
        lock.lock()
        let rust = rustLoopback
        usingRustLoopback = false
        activeLoopbackPort = 0
        lock.unlock()

        rust?.stop()
        server.stop()
    }

    @discardableResult
    public func scanAndRegisterLocalArchives() -> Int {
        var candidates: [URL] = []
        let fm = FileManager.default

        var count = 0
        if let bundledDir = Bundle.main.resourceURL?.appendingPathComponent("BundledMaps", isDirectory: true),
           let items = try? fm.contentsOfDirectory(at: bundledDir, includingPropertiesForKeys: nil) {
            for url in items.filter({ $0.pathExtension.lowercased() == "zim" }).sorted(by: { $0.path < $1.path }) {
                if let summary = try? registerZimFile(at: url.path) {
                    lock.lock()
                    bundledArchiveIds.insert(summary.archiveId)
                    lock.unlock()
                    count += 1
                }
            }
        }

        if let missionsDir = try? BackgroundZimDownloader.shared.missionsDirectory(),
           let items = try? fm.contentsOfDirectory(at: missionsDir, includingPropertiesForKeys: nil) {
            candidates.append(contentsOf: items.filter { $0.pathExtension.lowercased() == "zim" })
        }

        if let docsDir = fm.urls(for: .documentDirectory, in: .userDomainMask).first {
            let nosignalDir = docsDir.appendingPathComponent("NoSignalMaps", isDirectory: true)
            if fm.fileExists(atPath: nosignalDir.path),
               let enumerator = fm.enumerator(at: nosignalDir, includingPropertiesForKeys: [.isRegularFileKey]) {
                for case let url as URL in enumerator where url.pathExtension.lowercased() == "zim" {
                    candidates.append(url)
                }
            }
        }

        for url in candidates.sorted(by: { $0.path < $1.path }) {
            if (try? registerZimFile(at: url.path)) != nil {
                count += 1
            }
        }
        return count
    }

    public func registerZimPath(archiveId: String = "", path: String) throws -> ZimCatalogSummary {
        let url = URL(fileURLWithPath: path)
        lock.lock()
        let useRust = usingRustLoopback
        let rust = rustLoopback
        lock.unlock()

        if useRust, let rust {
            let summary = try rust.registerZimPath(archiveId: archiveId, path: path)
            lock.lock()
            archivePaths[summary.archiveId] = url
            trackedZimPaths[summary.archiveId] = path
            lock.unlock()
            return summary
        }

        let reader = try ZimArchiveFactory.open(zimURL: url)
        server.registerArchive(reader)
        lock.lock()
        archivePaths[reader.summary.archiveId] = url
        trackedZimPaths[reader.summary.archiveId] = path
        lock.unlock()
        return reader.summary
    }

    public func registerZimFile(at path: String) throws -> ZimCatalogSummary {
        try registerZimPath(archiveId: "", path: path)
    }

    @discardableResult
    public func unregisterZim(archiveId: String) -> Bool {
        let cleanId = archiveId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanId.isEmpty else { return false }

        lock.lock()
        let useRust = usingRustLoopback
        let rust = rustLoopback
        archivePaths.removeValue(forKey: cleanId)
        trackedZimPaths.removeValue(forKey: cleanId)
        lock.unlock()

        if useRust, let rust {
            return rust.unregisterZim(archiveId: cleanId)
        }
        let existed = server.registeredSummaries().contains { $0.archiveId == cleanId }
        server.unregisterArchive(id: cleanId)
        return existed
    }

    public func listRegisteredZims() -> [ZimCatalogSummary] {
        lock.lock()
        let useRust = usingRustLoopback
        let rust = rustLoopback
        lock.unlock()

        if useRust, let rust {
            return rust.listRegisteredZims()
        }
        return server.registeredSummaries()
    }

    public func getRegisteredArchives() -> [ZimCatalogSummary] {
        listRegisteredZims()
    }

    /// Probes `GET http://127.0.0.1:<port>/api/health` with a short timeout to detect whether
    /// iOS reclaimed the POSIX listener socket while the app was suspended in the background.
    public static func probeLoopbackHealth(port: UInt16, timeoutSeconds: TimeInterval = 1.5) -> Bool {
        guard port > 0, let url = URL(string: "http://127.0.0.1:\(port)/api/health") else {
            return false
        }
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = timeoutSeconds
        config.timeoutIntervalForResource = timeoutSeconds
        config.waitsForConnectivity = false
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        let session = URLSession(configuration: config)
        defer { session.finishTasksAndInvalidate() }

        let sem = DispatchSemaphore(value: 0)
        var healthy = false
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeoutSeconds)
        req.httpMethod = "GET"
        session.dataTask(with: req) { _, response, error in
            if error == nil, let http = response as? HTTPURLResponse, http.statusCode == 200 {
                healthy = true
            }
            sem.signal()
        }.resume()

        _ = sem.wait(timeout: .now() + timeoutSeconds + 0.25)
        return healthy
    }

    /// Checks whether the Rust loopback POSIX socket survived iOS background suspension;
    /// if reclaimed, automatically restarts on the same port (or a fresh ephemeral port) and
    /// re-registers all tracked ZIM paths, notifying JS/observers if recovery occurred.
    @discardableResult
    public func recoverLoopbackIfNeeded(
        timeoutSeconds: TimeInterval = 1.5,
        healthProbe: ((UInt16, TimeInterval) -> Bool)? = nil
    ) -> LoopbackRecoveryResult {
        lock.lock()
        let useRust = usingRustLoopback
        let currentPort = activeLoopbackPort
        let rust = rustLoopback
        let allowlist = activeOriginAllowlist
        let trackedSnapshot = trackedZimPaths
        lock.unlock()

        guard useRust, currentPort > 0, let rust else {
            return .notApplicable
        }

        let probe = healthProbe ?? Self.probeLoopbackHealth
        if probe(currentPort, timeoutSeconds) {
            return .healthy(port: currentPort)
        }

        #if canImport(Libzim)
        let libzimLinked = true
        #else
        let libzimLinked = false
        #endif

        // Socket was reclaimed by iOS while suspended: stop stale handle and respawn.
        rust.stop()

        let restartedRust: StandaloneLoopbackStatus?
        if let samePort = try? rust.start(port: currentPort, originAllowlist: allowlist) {
            restartedRust = samePort
        } else if let freshPort = try? rust.start(port: 0, originAllowlist: allowlist) {
            restartedRust = freshPort
        } else {
            restartedRust = nil
        }

        if let restartedRust {
            var reregistered = 0
            for (archiveId, path) in trackedSnapshot.sorted(by: { $0.key < $1.key }) {
                guard FileManager.default.fileExists(atPath: path) else { continue }
                if (try? rust.registerZimPath(archiveId: archiveId, path: path)) != nil {
                    reregistered += 1
                }
            }

            lock.lock()
            activeLoopbackPort = restartedRust.port
            lock.unlock()

            let summaries = rust.listRegisteredZims()
            let updatedStatus = NoSignalNativeStatus(
                loopbackBaseUrl: restartedRust.baseUrl,
                archiveCount: summaries.count,
                libzimLinked: libzimLinked,
                rustZimEngine: true,
                archives: summaries
            )
            let portChanged = restartedRust.port != currentPort
            notifyLoopbackRecovered(
                status: updatedStatus,
                previousPort: currentPort,
                newPort: restartedRust.port,
                portChanged: portChanged
            )
            return .restarted(
                previousPort: currentPort,
                newPort: restartedRust.port,
                reregisteredCount: reregistered,
                usedSwiftFallback: false
            )
        }

        // Last-resort automatic fallback to Swift NWListener LoopbackZimServer.
        server.stop()
        do {
            let fallbackPort: UInt16
            if let samePort = try? server.start(preferredPort: currentPort) {
                fallbackPort = samePort
            } else {
                fallbackPort = try server.start(preferredPort: 0)
            }
            lock.lock()
            usingRustLoopback = false
            activeLoopbackPort = fallbackPort
            lock.unlock()

            var reregistered = 0
            for (_, path) in trackedSnapshot.sorted(by: { $0.key < $1.key }) {
                guard FileManager.default.fileExists(atPath: path) else { continue }
                if let reader = try? ZimArchiveFactory.open(zimURL: URL(fileURLWithPath: path)) {
                    server.registerArchive(reader)
                    reregistered += 1
                }
            }

            let summaries = server.registeredSummaries()
            let updatedStatus = NoSignalNativeStatus(
                loopbackBaseUrl: server.baseURLString,
                archiveCount: summaries.count,
                libzimLinked: libzimLinked,
                rustZimEngine: false,
                archives: summaries
            )
            let portChanged = fallbackPort != currentPort
            notifyLoopbackRecovered(
                status: updatedStatus,
                previousPort: currentPort,
                newPort: fallbackPort,
                portChanged: portChanged
            )
            return .restarted(
                previousPort: currentPort,
                newPort: fallbackPort,
                reregisteredCount: reregistered,
                usedSwiftFallback: true
            )
        } catch {
            return .failed(error.localizedDescription)
        }
    }

    private func notifyLoopbackRecovered(
        status: NoSignalNativeStatus,
        previousPort: UInt16,
        newPort: UInt16,
        portChanged: Bool
    ) {
        var userInfo = status.toDictionary()
        userInfo["previousPort"] = previousPort
        userInfo["port"] = newPort
        userInfo["portChanged"] = portChanged
        NotificationCenter.default.post(
            name: Self.loopbackRecoveredNotification,
            object: self,
            userInfo: userInfo
        )
        onLoopbackRecovered?(status, previousPort, portChanged)
    }

    private func installForegroundRecoveryObserverIfNeeded() {
        #if canImport(UIKit)
        lock.lock()
        let alreadyInstalled = foregroundObserver != nil
        lock.unlock()
        guard !alreadyInstalled else { return }

        let observer = NotificationCenter.default.addObserver(
            forName: UIApplication.willEnterForegroundNotification,
            object: nil,
            queue: nil
        ) { [weak self] _ in
            guard let self else { return }
            self.loopbackRecoveryQueue.async {
                _ = self.recoverLoopbackIfNeeded(timeoutSeconds: 1.5)
            }
        }

        lock.lock()
        if foregroundObserver == nil {
            foregroundObserver = observer
        } else {
            NotificationCenter.default.removeObserver(observer)
        }
        lock.unlock()
        #endif
    }

    public func deleteDownloadedArchive(archiveId: String) throws -> Bool {
        let cleanId = archiveId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanId.isEmpty, !cleanId.contains("/"), !cleanId.contains(".."), !cleanId.contains("\\") else {
            return false
        }

        lock.lock()
        let isBundled = bundledArchiveIds.contains(cleanId)
        let trackedURL = archivePaths[cleanId]
        lock.unlock()
        if isBundled {
            return false
        }

        _ = unregisterZim(archiveId: cleanId)

        let fm = FileManager.default
        var removedAny = false
        var targets: [URL] = []

        if let trackedURL {
            targets.append(trackedURL)
        }
        if let missionsDir = try? BackgroundZimDownloader.shared.missionsDirectory() {
            let filename = cleanId.lowercased().hasSuffix(".zim") ? cleanId : "\(cleanId).zim"
            targets.append(missionsDir.appendingPathComponent(filename))
        }

        for url in targets {
            if fm.fileExists(atPath: url.path) {
                try fm.removeItem(at: url)
                removedAny = true
            }
            let idxURL = URL(fileURLWithPath: url.path + ".idx")
            if fm.fileExists(atPath: idxURL.path) {
                try fm.removeItem(at: idxURL)
                removedAny = true
            }
        }
        return removedAny
    }

    public func discoverLanServers(
        timeoutSeconds: Double = 3.5,
        completion: @escaping @Sendable ([DiscoveredLanServer]) -> Void
    ) {
        LanServerDiscovery.shared.discover(timeoutSeconds: timeoutSeconds, completion: completion)
    }

    public func fetchSeedBootstrap(
        bootstrapUrl: String,
        trustedPubkeys: [String],
        completion: @escaping @Sendable (Result<(bootstrap: SeedNetworkBootstrap, catalogPacks: [RemoteCatalogPack]), Error>) -> Void
    ) {
        SeedBootstrapStore.shared.fetchAndVerifyBootstrap(
            urlString: bootstrapUrl,
            trustedPubkeyHexes: trustedPubkeys,
            completion: completion
        )
    }

    public func getCachedSeedBootstrap() -> (bootstrap: SeedNetworkBootstrap, bootstrapUrl: String)? {
        SeedBootstrapStore.shared.loadCached()
    }

    public func requestSeedGateLease(
        seedGateUrl: String,
        filename: String,
        blake3Root: String,
        inviteToken: String?,
        relayUrl: String?,
        completion: @escaping @Sendable (Result<SeedGateLeaseResult, Error>) -> Void
    ) {
        SeedGateLeaseClient.shared.requestLease(
            seedGateUrl: seedGateUrl,
            filename: filename,
            blake3Root: blake3Root,
            inviteToken: inviteToken,
            relayUrl: relayUrl,
            completion: completion
        )
    }

    public func fetchRemoteCatalog(
        baseUrlString: String,
        completion: @escaping @Sendable (Result<(source: String, packs: [RemoteCatalogPack]), Error>) -> Void
    ) {
        let normalized = RemoteCatalogParser.normalizeBaseURL(baseUrlString)
        guard !normalized.isEmpty,
              let catalogURL = URL(string: "\(normalized)/api/catalog.json"),
              let downloadsURL = URL(string: normalized.hasSuffix("/downloads") ? "\(normalized)/" : "\(normalized)/downloads/") else {
            completion(.failure(URLError(.badURL)))
            return
        }

        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 30
        let session = URLSession(configuration: config)

        let fallbackToMeshAddr: (Error) -> Void = { originalError in
            guard let addrURL = URL(string: "\(normalized)/api/mesh/addr") else {
                session.finishTasksAndInvalidate()
                completion(.failure(originalError))
                return
            }
            session.dataTask(with: URLRequest(url: addrURL)) { data, response, _ in
                defer { session.finishTasksAndInvalidate() }
                if let http = response as? HTTPURLResponse,
                   (200...299).contains(http.statusCode),
                   let data,
                   let parsed = RemoteCatalogParser.parseMeshAddrJSON(data: data, baseURL: normalized) {
                    completion(.success((source: "mesh_addr", packs: parsed.packs)))
                    return
                }
                completion(.failure(originalError))
            }.resume()
        }

        let fallbackToDownloads: () -> Void = {
            let req = URLRequest(url: downloadsURL)
            session.dataTask(with: req) { data, response, error in
                if let error {
                    fallbackToMeshAddr(error)
                    return
                }
                if let http = response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
                    let err = NSError(
                        domain: "NoSignalCatalog",
                        code: http.statusCode,
                        userInfo: [NSLocalizedDescriptionKey: "Map server returned HTTP \(http.statusCode)"]
                    )
                    fallbackToMeshAddr(err)
                    return
                }
                guard let data, let html = String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1) else {
                    fallbackToMeshAddr(URLError(.cannotDecodeContentData))
                    return
                }
                let packs = RemoteCatalogParser.parseDownloadsDirectoryHTML(html: html, baseURL: normalized)
                session.finishTasksAndInvalidate()
                completion(.success((source: "downloads_html", packs: packs)))
            }.resume()
        }

        let req = URLRequest(url: catalogURL)
        session.dataTask(with: req) { data, response, _ in
            if let http = response as? HTTPURLResponse,
               (200...299).contains(http.statusCode),
               let data,
               let parsed = RemoteCatalogParser.parseCatalogJSON(data: data, baseURL: normalized) {
                session.finishTasksAndInvalidate()
                completion(.success((source: "catalog_json", packs: parsed)))
                return
            }
            fallbackToDownloads()
        }.resume()
    }

    public func startBackgroundDownload(
        id: String,
        urlString: String,
        filename: String,
        idxUrlString: String? = nil,
        requiresUnmetered: Bool = false
    ) throws -> BackgroundDownloadProgress {
        guard let url = URL(string: urlString) else {
            throw URLError(.badURL)
        }
        let idxURL: URL?
        if let idxUrlString, !idxUrlString.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            guard let parsedIdx = URL(string: idxUrlString) else {
                throw URLError(.badURL)
            }
            idxURL = parsedIdx
        } else {
            idxURL = nil
        }
        return try BackgroundZimDownloader.shared.startDownload(
            id: id,
            sourceURL: url,
            filename: filename,
            idxURL: idxURL,
            requiresUnmetered: requiresUnmetered,
            registerHandler: { [weak self] localURL in
                guard let self else { return }
                _ = try self.registerZimFile(at: localURL.path)
            }
        )
    }

    public func startRangeSliceDownload(
        id: String,
        urlString: String,
        idxUrlString: String,
        sliceFilename: String,
        sliceTitle: String,
        spec: AreaSliceSpec,
        requiresUnmetered: Bool = false
    ) throws -> BackgroundDownloadProgress {
        guard let url = URL(string: urlString),
              let idxURL = URL(string: idxUrlString) else {
            throw URLError(.badURL)
        }
        return try ZimRangeSliceDownloader.shared.startRangeSliceDownload(
            id: id,
            sourceURL: url,
            idxURL: idxURL,
            sliceFilename: sliceFilename,
            sliceTitle: sliceTitle,
            spec: spec,
            requiresUnmetered: requiresUnmetered,
            registerHandler: { [weak self] localURL in
                guard let self else { return }
                _ = try self.registerZimFile(at: localURL.path)
            }
        )
    }

    public func getDownloadStatus(id: String) -> BackgroundDownloadProgress? {
        lock.lock()
        let meshStatus = meshPullStatuses[id]
        lock.unlock()
        if let meshStatus {
            return meshStatus
        }
        return ZimRangeSliceDownloader.shared.status(for: id) ?? BackgroundZimDownloader.shared.status(for: id)
    }

    public func cancelDownload(id: String) -> Bool {
        lock.lock()
        let hadMesh = meshPullStatuses[id] != nil
        let keys = meshPullTransferKeys[id] ?? []
        let node = meshNode
        if hadMesh {
            meshPullCancelledIds.insert(id)
            if let cur = meshPullStatuses[id],
               cur.state == "downloading" || cur.state == "starting" || cur.state == "queued" {
                meshPullStatuses[id] = BackgroundDownloadProgress(
                    id: id,
                    filename: cur.filename,
                    url: cur.url,
                    bytesWritten: cur.bytesWritten,
                    totalBytes: cur.totalBytes,
                    state: "cancelled",
                    localPath: nil,
                    error: "Cancelled by user"
                )
            }
        }
        lock.unlock()

        for key in keys {
            _ = node?.cancelTransfer(transferId: key)
        }

        let sliced = ZimRangeSliceDownloader.shared.cancelDownload(id: id)
        let full = BackgroundZimDownloader.shared.cancelDownload(id: id)
        return hadMesh || sliced || full
    }

    public func cancelAllDownloads(completion: @escaping @Sendable (Int) -> Void) {
        lock.lock()
        let node = meshNode
        var meshCancelled = 0
        var keysToCancel: [String] = []
        for (id, cur) in meshPullStatuses where cur.state == "downloading" || cur.state == "starting" || cur.state == "queued" {
            meshCancelled += 1
            meshPullCancelledIds.insert(id)
            meshPullStatuses[id] = BackgroundDownloadProgress(
                id: id,
                filename: cur.filename,
                url: cur.url,
                bytesWritten: cur.bytesWritten,
                totalBytes: cur.totalBytes,
                state: "cancelled",
                localPath: nil,
                error: "Cancelled by user"
            )
            if let keys = meshPullTransferKeys[id] {
                keysToCancel.append(contentsOf: keys)
            }
        }
        lock.unlock()

        for key in keysToCancel {
            _ = node?.cancelTransfer(transferId: key)
        }

        let cancelledMeshCount = meshCancelled
        let slicedCount = ZimRangeSliceDownloader.shared.cancelAllDownloads()
        BackgroundZimDownloader.shared.cancelAllDownloads { fullCount in
            completion(cancelledMeshCount + slicedCount + fullCount)
        }
    }

    public func getActiveDownloadCount(completion: @escaping @Sendable (Int) -> Void) {
        lock.lock()
        let meshActive = meshPullStatuses.values.filter {
            $0.state == "downloading" || $0.state == "starting" || $0.state == "queued"
        }.count
        lock.unlock()

        let slicedCount = ZimRangeSliceDownloader.shared.activeDownloadCount()
        BackgroundZimDownloader.shared.getActiveDownloadCount { fullCount in
            completion(meshActive + slicedCount + fullCount)
        }
    }

    public func getDeviceStorageInfo() -> DeviceStorageInfo {
        let targetDir = (try? BackgroundZimDownloader.shared.missionsDirectory())
            ?? FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        return DeviceStorageProbe.probe(directoryURL: targetDir)
    }

    public func getNetworkStatus() -> DeviceNetworkStatus {
        dropManager.currentNetworkStatus()
    }

    public func startTrackRecording(trackId: String) -> (trackId: String, recording: Bool) {
        let effectiveId = trackId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? "track_\(Int(Date().timeIntervalSince1970))"
            : trackId
        BackgroundTrackRecorder.shared.startRecording(trackId: effectiveId)
        return (trackId: effectiveId, recording: true)
    }

    public func stopTrackRecording() -> TrackRecordingStopResult {
        let result = BackgroundTrackRecorder.shared.stopRecording()
        guard let trackId = result.trackId, !result.points.isEmpty else {
            return TrackRecordingStopResult(recording: false, gpxPath: nil)
        }
        let gpxXml = Self.renderGpxXml(trackId: trackId, points: result.points)
        let gpxPath = try? Self.writeGpxTrack(trackId: trackId, gpxXml: gpxXml)
        BackgroundTrackRecorder.shared.recordCompletedExport(
            trackId: trackId,
            points: result.points,
            gpxPath: gpxPath,
            gpxXml: gpxXml
        )
        return TrackRecordingStopResult(recording: false, gpxPath: gpxPath)
    }

    public func getTrackRecordingStatus() -> [String: Any] {
        let snap = BackgroundTrackRecorder.shared.statusSnapshot()
        var out: [String: Any] = [
            "recording": snap.recording,
            "pointCount": snap.pointCount,
            "durationSeconds": snap.durationSeconds,
            "distanceMeters": snap.distanceMeters
        ]
        if let trackId = snap.trackId { out["trackId"] = trackId }
        if let gpxPath = snap.gpxPath { out["gpxPath"] = gpxPath }
        return out
    }

    public func exportTrackGpx(trackId: String? = nil) -> [String: Any] {
        let active = BackgroundTrackRecorder.shared.activeTrackData()
        if !active.points.isEmpty, let activeId = active.trackId,
           (trackId == nil || trackId?.isEmpty == true || trackId == activeId) {
            let gpxXml = Self.renderGpxXml(trackId: activeId, points: active.points)
            let gpxPath = try? Self.writeGpxTrack(trackId: activeId, gpxXml: gpxXml)
            BackgroundTrackRecorder.shared.recordCompletedExport(
                trackId: activeId,
                points: active.points,
                gpxPath: gpxPath,
                gpxXml: gpxXml
            )
            var out: [String: Any] = [
                "ok": true,
                "gpx": gpxXml,
                "gpxXml": gpxXml,
                "pointCount": active.points.count
            ]
            if let gpxPath { out["gpxPath"] = gpxPath }
            return out
        }

        if let latest = BackgroundTrackRecorder.shared.latestExport(matchingTrackId: trackId) {
            var out: [String: Any] = [
                "ok": true,
                "pointCount": latest.points.count
            ]
            if let gpxXml = latest.gpxXml {
                out["gpx"] = gpxXml
                out["gpxXml"] = gpxXml
            } else if let gpxPath = latest.gpxPath,
                      let diskXml = try? String(contentsOfFile: gpxPath, encoding: .utf8) {
                out["gpx"] = diskXml
                out["gpxXml"] = diskXml
            }
            if let gpxPath = latest.gpxPath { out["gpxPath"] = gpxPath }
            return out
        }

        return [
            "ok": false,
            "error": "No recorded GPX track available on device."
        ]
    }

    private static func normalizeMeshSeedsJson(_ rawSeeds: [[String: Any]]) -> String? {
        var normalized: [[String: Any]] = []
        for seed in rawSeeds {
            let endpointId = ((seed["endpointId"] as? String) ?? (seed["endpoint_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !endpointId.isEmpty else { continue }

            var entry: [String: Any] = ["endpoint_id": endpointId]
            if let relayUrl = ((seed["relayUrl"] as? String) ?? (seed["relay_url"] as? String))?
                .trimmingCharacters(in: .whitespacesAndNewlines),
               !relayUrl.isEmpty {
                entry["relay_url"] = relayUrl
            }
            if let rawAddrs = (seed["directAddrs"] as? [String]) ?? (seed["direct_addrs"] as? [String]) {
                let cleanAddrs = rawAddrs
                    .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                    .filter { !$0.isEmpty }
                if !cleanAddrs.isEmpty {
                    entry["direct_addrs"] = cleanAddrs
                }
            }
            normalized.append(entry)
        }
        guard !normalized.isEmpty,
              let data = try? JSONSerialization.data(withJSONObject: normalized, options: []),
              let json = String(data: data, encoding: .utf8) else {
            return nil
        }
        return json
    }

    public func pullMeshBlob(
        id: String,
        blake3Root: String,
        filename: String,
        sizeBytes: UInt64,
        meshSeeds: [[String: Any]] = []
    ) -> [String: Any] {
        let executor = meshBlobPullExecutor
        guard NoSignalMeshBridge.isAvailable || executor != nil else {
            return [
                "id": id,
                "status": "unsupported_ios"
            ]
        }

        let cleanRoot = blake3Root.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard cleanRoot.count == 64,
              cleanRoot.unicodeScalars.allSatisfy({
                  ($0.value >= 48 && $0.value <= 57) || ($0.value >= 97 && $0.value <= 102)
              }) else {
            return [
                "id": id,
                "status": "failed",
                "error": "Invalid BLAKE3 root for Iroh P2P pull."
            ]
        }

        let rawLeaf = (filename as NSString).lastPathComponent
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: "..", with: "_")
            .replacingOccurrences(of: "\\", with: "_")
        guard !rawLeaf.isEmpty else {
            return [
                "id": id,
                "status": "failed",
                "error": "Missing filename for Iroh P2P pull."
            ]
        }
        let lowerLeaf = rawLeaf.lowercased()
        if lowerLeaf.contains("personal_tracks") || lowerLeaf.contains("private-tracks") {
            return [
                "id": id,
                "status": "failed",
                "error": "Disallowed filename for Iroh P2P pull."
            ]
        }
        let safeName = lowerLeaf.hasSuffix(".zim") ? rawLeaf : "\(rawLeaf).zim"

        guard let seedsJson = Self.normalizeMeshSeedsJson(meshSeeds) else {
            return [
                "id": id,
                "status": "failed",
                "error": "At least one valid mesh seed peer is required for Iroh P2P pull."
            ]
        }

        let destURL: URL
        do {
            destURL = try BackgroundZimDownloader.shared.missionsDirectory().appendingPathComponent(safeName)
        } catch {
            return [
                "id": id,
                "status": "failed",
                "error": error.localizedDescription
            ]
        }

        let totalBytes = sizeBytes > 0 ? Int64(min(sizeBytes, UInt64(Int64.max))) : -1
        let transferURL = "iroh://\(cleanRoot)"
        let initial = BackgroundDownloadProgress(
            id: id,
            filename: safeName,
            url: transferURL,
            bytesWritten: 0,
            totalBytes: totalBytes,
            state: "downloading",
            localPath: nil,
            error: nil
        )

        lock.lock()
        meshPullCancelledIds.remove(id)
        meshPullStatuses[id] = initial
        meshPullTransferKeys[id] = [cleanRoot, destURL.path]
        lock.unlock()

        meshPullQueue.async { [weak self] in
            guard let self else { return }

            let isCancelled: @Sendable () -> Bool = { [weak self] in
                guard let self else { return true }
                self.lock.lock()
                defer { self.lock.unlock() }
                return self.meshPullCancelledIds.contains(id)
            }

            let updateProgress: @Sendable (Int64, Int64, String, String?, String?) -> Void = { [weak self] written, total, state, localPath, error in
                guard let self else { return }
                self.lock.lock()
                if state == "cancelled" || !self.meshPullCancelledIds.contains(id) {
                    self.meshPullStatuses[id] = BackgroundDownloadProgress(
                        id: id,
                        filename: safeName,
                        url: transferURL,
                        bytesWritten: max(0, written),
                        totalBytes: total,
                        state: state,
                        localPath: localPath,
                        error: error
                    )
                }
                self.lock.unlock()
            }

            var poller: DispatchSourceTimer?
            defer {
                poller?.cancel()
            }

            do {
                let pullResult: MeshBlobPullResult
                if let executor {
                    pullResult = try executor(id, cleanRoot, sizeBytes, seedsJson, destURL.path) { written, total in
                        guard !isCancelled() else { return }
                        updateProgress(written, total > 0 ? total : totalBytes, "downloading", nil, nil)
                    }
                } else {
                    // Lazily start/upgrade NoSignalMeshNode ONLY when the user triggers a P2P pull
                    // (zero Iroh/UDP/Local Network prompt at cold launch).
                    let node = try self.getOrStartMeshNode(relayMode: "default")
                    if isCancelled() {
                        updateProgress(0, totalBytes, "cancelled", nil, "Cancelled by user")
                        return
                    }

                    let timer = DispatchSource.makeTimerSource(queue: self.meshPullQueue)
                    timer.schedule(deadline: .now() + .milliseconds(250), repeating: .milliseconds(250))
                    timer.setEventHandler {
                        if isCancelled() {
                            _ = node.cancelTransfer(transferId: cleanRoot)
                            _ = node.cancelTransfer(transferId: destURL.path)
                            return
                        }
                        guard let rawJson = node.getActiveTransferProgressJson(transferId: cleanRoot)
                            ?? node.getActiveTransferProgressJson(transferId: destURL.path),
                              let data = rawJson.data(using: .utf8),
                              let snap = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                            return
                        }
                        let done = (snap["bytes_done"] as? NSNumber)?.int64Value ?? 0
                        let tot = (snap["bytes_total"] as? NSNumber)?.int64Value ?? totalBytes
                        updateProgress(done, tot > 0 ? tot : totalBytes, "downloading", nil, nil)
                    }
                    poller = timer
                    timer.resume()

                    pullResult = try node.pullMeshBlobToFile(
                        blake3Root: cleanRoot,
                        expectedSize: sizeBytes,
                        seedPeersJson: seedsJson,
                        outputPath: destURL.path
                    )
                }

                poller?.cancel()
                poller = nil

                if isCancelled() {
                    try? FileManager.default.removeItem(at: destURL)
                    updateProgress(Int64(min(pullResult.bytesWritten, UInt64(Int64.max))), totalBytes, "cancelled", nil, "Cancelled by user")
                    return
                }

                // Register with loopback server BEFORE marking state as "completed" so callers
                // polling `state === "completed"` immediately see the mounted archive (and mount
                // failures transition cleanly to "failed" with the real error).
                _ = try self.registerZimFile(at: destURL.path)

                let finalSize: Int64
                if let attrs = try? FileManager.default.attributesOfItem(atPath: destURL.path),
                   let diskSize = (attrs[.size] as? NSNumber)?.int64Value, diskSize > 0 {
                    finalSize = diskSize
                } else {
                    finalSize = Int64(min(pullResult.bytesWritten, UInt64(Int64.max)))
                }
                updateProgress(finalSize, finalSize > 0 ? finalSize : totalBytes, "completed", destURL.path, nil)
            } catch {
                poller?.cancel()
                poller = nil
                if isCancelled() {
                    updateProgress(0, totalBytes, "cancelled", nil, "Cancelled by user")
                } else {
                    updateProgress(0, totalBytes, "failed", nil, error.localizedDescription)
                }
            }
        }

        return [
            "id": id,
            "status": "started",
            "filename": safeName,
            "transportPath": "iroh_p2p"
        ]
    }

    public func scheduleOffPeakSync(
        earliestBeginEpochSeconds: TimeInterval,
        requiresExternalPower: Bool,
        requiresUnmeteredNetwork: Bool
    ) throws -> OffPeakSyncRequest {
        let beginDate = earliestBeginEpochSeconds > 0
            ? Date(timeIntervalSince1970: earliestBeginEpochSeconds)
            : Date().addingTimeInterval(60)
        return try BackgroundSyncScheduler.shared.scheduleOffPeakSync(
            earliestBeginDate: beginDate,
            requiresExternalPower: requiresExternalPower,
            requiresNetworkConnectivity: requiresUnmeteredNetwork
        )
    }

    // MARK: - Embedded NoSignalMesh (Iroh P2P)

    private static func meshStateDirectory() -> URL {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        return appSupport.appendingPathComponent("nosignalmesh/state", isDirectory: true)
    }

    private static func meshBlobsDirectory() -> URL {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        return docs.appendingPathComponent("NoSignalMaps/blobs", isDirectory: true)
    }

    private static func meshPullsDirectory() -> URL {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        return docs.appendingPathComponent("NoSignalMaps/mesh_pulls", isDirectory: true)
    }

    private static func normalizedRelayMode(_ raw: String) -> String {
        switch raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "default", "internet", "internet_mesh":
            return "default"
        default:
            return "disabled"
        }
    }

    private func getOrStartMeshNode(relayMode: String = "disabled") throws -> NoSignalMeshBridge {
        let normalized = Self.normalizedRelayMode(relayMode)
        lock.lock()
        let existing = meshNode
        let currentMode = meshRelayMode
        lock.unlock()

        if let existing {
            if currentMode == normalized {
                return existing
            }
            let updated = try existing.setRelayMode(normalized)
            lock.lock()
            meshRelayMode = updated
            lock.unlock()
            return existing
        }

        let created = try NoSignalMeshBridge(
            stateDir: Self.meshStateDirectory(),
            blobsDir: Self.meshBlobsDirectory(),
            relayMode: normalized
        )
        lock.lock()
        meshNode = created
        meshRelayMode = normalized
        lock.unlock()
        return created
    }

    private func requireRunningMeshNode() throws -> NoSignalMeshBridge {
        lock.lock()
        let existing = meshNode
        lock.unlock()
        guard let existing else {
            throw NoSignalMeshBridgeError.nodeNotRunning
        }
        return existing
    }

    public func startMeshNode(relayMode: String = "disabled") throws -> MeshNodeStatus {
        let normalized = Self.normalizedRelayMode(relayMode)
        guard NoSignalMeshBridge.isAvailable else {
            return MeshNodeStatus(
                available: false,
                running: false,
                endpointId: nil,
                privateSyncEndpointId: nil,
                relayMode: normalized,
                activeDropSession: nil
            )
        }
        let node = try getOrStartMeshNode(relayMode: normalized)
        return MeshNodeStatus(
            available: true,
            running: true,
            endpointId: try node.endpointId(),
            privateSyncEndpointId: try node.privateSyncEndpointId(),
            relayMode: node.relayMode,
            activeDropSession: node.activeDropSession
        )
    }

    public func stopMeshNode() -> MeshNodeStatus {
        lock.lock()
        let existing = meshNode
        meshNode = nil
        meshRelayMode = "disabled"
        lock.unlock()
        existing?.stopDropSession()
        return getMeshStatus()
    }

    public func getMeshStatus() -> MeshNodeStatus {
        lock.lock()
        let existing = meshNode
        let mode = meshRelayMode
        lock.unlock()

        guard NoSignalMeshBridge.isAvailable else {
            return MeshNodeStatus(
                available: false,
                running: false,
                endpointId: nil,
                privateSyncEndpointId: nil,
                relayMode: mode,
                activeDropSession: nil
            )
        }
        guard let existing else {
            return MeshNodeStatus(
                available: true,
                running: false,
                endpointId: nil,
                privateSyncEndpointId: nil,
                relayMode: mode,
                activeDropSession: nil
            )
        }
        return MeshNodeStatus(
            available: true,
            running: true,
            endpointId: try? existing.endpointId(),
            privateSyncEndpointId: try? existing.privateSyncEndpointId(),
            relayMode: existing.relayMode,
            activeDropSession: existing.activeDropSession
        )
    }

    public func startMeshLanDrop(zimPath: String, missionName: String? = nil) throws -> MeshLanDropOffer {
        let node = try getOrStartMeshNode(relayMode: meshRelayMode)
        return try node.startLanDrop(zimPath: zimPath, missionName: missionName)
    }

    public func startMeshDropSession(
        manifestRoot: String,
        idleTimeoutSecs: UInt64 = 600,
        minBatteryPct: UInt8 = 20
    ) throws -> MeshDropSession {
        let node = try getOrStartMeshNode(relayMode: meshRelayMode)
        return try node.startDropSession(
            manifestRoot: manifestRoot,
            idleTimeoutSecs: idleTimeoutSecs,
            minBatteryPct: minBatteryPct
        )
    }

    public func stopMeshDropSession() {
        lock.lock()
        let existing = meshNode
        lock.unlock()
        existing?.stopDropSession()
    }

    public func pullMeshZimIdxRanges(
        ticketOrUri: String,
        zimIdxJson: String,
        west: Double,
        south: Double,
        east: Double,
        north: Double,
        maxZoom: UInt32? = nil,
        outDir: String? = nil
    ) throws -> MeshRangePullSummary {
        let node = try getOrStartMeshNode(relayMode: meshRelayMode)
        let targetDir: String
        if let outDir, !outDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            targetDir = outDir
        } else {
            let runDir = Self.meshPullsDirectory().appendingPathComponent("pull_\(Int(Date().timeIntervalSince1970))", isDirectory: true)
            targetDir = runDir.path
        }
        try FileManager.default.createDirectory(atPath: targetDir, withIntermediateDirectories: true)
        let summary = try node.pullZimIdxRanges(
            ticketOrUri: ticketOrUri,
            zimIdxJson: zimIdxJson,
            west: west,
            south: south,
            east: east,
            north: north,
            maxZoom: maxZoom,
            outDir: targetDir
        )
        // Auto-register any resulting .zim archive in the pull directory with the loopback server.
        let outURL = URL(fileURLWithPath: summary.outDir, isDirectory: true)
        if let items = try? FileManager.default.contentsOfDirectory(at: outURL, includingPropertiesForKeys: nil) {
            for item in items where item.pathExtension.lowercased() == "zim" {
                _ = try? registerZimFile(at: item.path)
            }
        }
        return summary
    }

    public func encodeMeshQr(payloadJson: String) throws -> MeshEncodedQrResult {
        try NoSignalMeshBridge.encodeMissionQr(payloadJson: payloadJson)
    }

    public func decodeMeshQr(uri: String) throws -> String {
        try NoSignalMeshBridge.decodeMissionQr(uri: uri)
    }

    // MARK: - Field Mission Drop (NoSignalDrop)

    /// iOS does not expose an equivalent to Android `WifiManager.startLocalOnlyHotspot`.
    /// Report a clean fallback state directing callers to MultipeerConnectivity or Personal Hotspot + `/drop`.
    public func startLocalDropHotspot() -> LocalDropHotspotState {
        LocalDropHotspotState(
            active: false,
            transport: "ios_guided_hotspot_or_multipeer",
            error: "iOS does not allow apps to start a local-only Wi-Fi hotspot; use MultipeerConnectivity or enable Personal Hotspot with the /drop fallback."
        )
    }

    public func stopLocalDropHotspot() -> LocalDropHotspotState {
        _ = dropManager.stopMultipeerDrop()
        return LocalDropHotspotState(active: false, transport: "ios_guided_hotspot_or_multipeer", error: nil)
    }

    public func joinDropHotspot(
        ssid: String,
        password: String,
        security: String = "WPA2",
        completion: @escaping @Sendable (DropHotspotJoinResult) -> Void
    ) {
        dropManager.joinDropHotspot(ssid: ssid, password: password, security: security) { [weak self] result in
            if result.joined {
                self?.lock.lock()
                self?.lastJoinedHotspotSsid = result.ssid
                self?.lock.unlock()
            }
            completion(result)
        }
    }

    public func leaveDropHotspot() -> Bool {
        lock.lock()
        let ssid = lastJoinedHotspotSsid
        lastJoinedHotspotSsid = nil
        lock.unlock()

        #if canImport(NetworkExtension) && os(iOS)
        if let ssid, !ssid.isEmpty {
            NEHotspotConfigurationManager.shared.removeConfiguration(forSSID: ssid)
        }
        #else
        _ = ssid
        #endif
        return false
    }

    public func startMultipeerDrop(
        missionName: String? = nil,
        manifestRoot: String? = nil
    ) -> DropMultipeerState {
        dropManager.startMultipeerDrop(missionName: missionName, manifestRoot: manifestRoot)
    }

    public func stopMultipeerDrop() -> DropMultipeerState {
        dropManager.stopMultipeerDrop()
    }

    public func getDropTransportState() -> DropTransportState {
        dropManager.currentTransportState()
    }

    public func getDropBatteryState() -> DropBatteryState {
        dropManager.currentBatteryState()
    }

    public func authenticateOperator(
        reason: String = "Authenticate to unlock local map controls",
        completion: @escaping @Sendable (DropBiometricAuthResult) -> Void
    ) {
        dropManager.authenticateOperator(reason: reason, completion: completion)
    }

    // MARK: - Helpers

    public static func downloadProgressDictionary(_ progress: BackgroundDownloadProgress) -> [String: Any] {
        var dict: [String: Any] = [
            "id": progress.id,
            "filename": progress.filename,
            "url": progress.url,
            "bytesWritten": progress.bytesWritten,
            "totalBytes": progress.totalBytes,
            "state": progress.state
        ]
        if let localPath = progress.localPath { dict["localPath"] = localPath }
        if let error = progress.error { dict["error"] = error }
        return dict
    }

    public static func joinResultDictionary(_ result: DropHotspotJoinResult, security: String) -> [String: Any] {
        var dict = result.toDictionary()
        dict["security"] = security
        dict["transport"] = result.method
        return dict
    }

    public static func multipeerStateDictionary(_ state: DropMultipeerState) -> [String: Any] {
        var dict = state.toDictionary()
        dict["transport"] = "multipeer_connectivity"
        return dict
    }

    public static func transportStateDictionary(_ state: DropTransportState) -> [String: Any] {
        var dict = state.toDictionary()
        dict["platform"] = "ios"
        dict["hotspotActive"] = false
        return dict
    }

    public static func batteryStateDictionary(_ state: DropBatteryState) -> [String: Any] {
        var dict = state.toDictionary()
        dict["lowBatteryWarning"] = state.batteryPct < state.minBatteryPct
        dict["shouldStopSharing"] = state.shouldStop
        return dict
    }

    private static func renderGpxXml(trackId: String, points: [RecordedTrackPoint]) -> String {
        let safeId = trackId.replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "..", with: "_")
        var xml = """
        <?xml version="1.0" encoding="UTF-8"?>
        <gpx version="1.1" creator="NoSignalMaps iOS" xmlns="http://www.topografix.com/GPX/1/1">
          <trk>
            <name>\(escapeXml(safeId))</name>
            <trkseg>
        """
        for pt in points {
            xml += "\n      <trkpt lat=\"\(pt.lat)\" lon=\"\(pt.lon)\"><ele>\(pt.altM)</ele><time>\(escapeXml(pt.timestampIso))</time></trkpt>"
        }
        xml += "\n    </trkseg>\n  </trk>\n</gpx>\n"
        return xml
    }

    private static func writeGpxTrack(trackId: String, gpxXml: String) throws -> String {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let tracksDir = docs.appendingPathComponent("NoSignalMaps/tracks", isDirectory: true)
        try FileManager.default.createDirectory(at: tracksDir, withIntermediateDirectories: true)
        let safeId = trackId.replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "..", with: "_")
        let dest = tracksDir.appendingPathComponent("\(safeId).gpx")
        try gpxXml.write(to: dest, atomically: true, encoding: .utf8)
        return dest.path
    }

    private static func escapeXml(_ raw: String) -> String {
        raw
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }
}

#if canImport(Capacitor)
@objc(NoSignalNative)
public class NoSignalCapacitorPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "NoSignalNative"
    public let jsName = "NoSignalNative"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "startLoopbackServer", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopLoopbackServer", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "registerZimFile", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "registerZimPath", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "unregisterZim", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "listRegisteredZims", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getRegisteredArchives", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "deleteDownloadedArchive", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "discoverLanServers", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "fetchSeedBootstrap", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getCachedSeedBootstrap", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestSeedGateLease", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "fetchRemoteCatalog", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startBackgroundDownload", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startRangeSliceDownload", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "pullMeshBlob", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getDownloadStatus", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "cancelDownload", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "cancelAllDownloads", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getActiveDownloadCount", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getDeviceStorageInfo", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getNetworkStatus", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startTrackRecording", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopTrackRecording", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "scheduleOffPeakSync", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startMeshNode", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getMeshStatus", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startMeshLanDrop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startMeshDropSession", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopMeshDropSession", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "pullMeshZimIdxRanges", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "encodeMeshQr", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "decodeMeshQr", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startLocalDropHotspot", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopLocalDropHotspot", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "joinDropHotspot", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "leaveDropHotspot", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startMultipeerDrop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopMultipeerDrop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getDropTransportState", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getDropBatteryState", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "authenticateOperator", returnType: CAPPluginReturnPromise)
    ]

    private let bridgeFacade = NoSignalNativeBridge.shared
    private var loopbackRecoveryObserver: NSObjectProtocol?

    public override func load() {
        super.load()
        loopbackRecoveryObserver = NotificationCenter.default.addObserver(
            forName: NoSignalNativeBridge.loopbackRecoveredNotification,
            object: bridgeFacade,
            queue: .main
        ) { [weak self] note in
            guard let self, let payload = note.userInfo as? [String: Any] else { return }
            self.notifyListeners("loopbackRecovered", data: payload)
        }
    }

    deinit {
        if let observer = loopbackRecoveryObserver {
            NotificationCenter.default.removeObserver(observer)
        }
    }

    @objc public func startLoopbackServer(_ call: CAPPluginCall) {
        let port = UInt16(call.getInt("preferredPort") ?? 0)
        let allowlist = call.getArray("originAllowlist", String.self)
            ?? NoSignalStandaloneLoopbackBridge.defaultOriginAllowlist
        do {
            let status = try bridgeFacade.startLoopbackServer(
                preferredPort: port,
                originAllowlist: allowlist
            )
            call.resolve(status.toDictionary())
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func stopLoopbackServer(_ call: CAPPluginCall) {
        bridgeFacade.stopLoopbackServer()
        call.resolve(["stopped": true])
    }

    @objc public func registerZimFile(_ call: CAPPluginCall) {
        guard let path = call.getString("path"), !path.isEmpty else {
            call.reject("path is required")
            return
        }
        do {
            let summary = try bridgeFacade.registerZimFile(at: path)
            call.resolve(summary.toDictionary())
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func registerZimPath(_ call: CAPPluginCall) {
        guard let path = call.getString("path"), !path.isEmpty else {
            call.reject("path is required")
            return
        }
        let archiveId = call.getString("archiveId") ?? ""
        do {
            let summary = try bridgeFacade.registerZimPath(archiveId: archiveId, path: path)
            call.resolve(summary.toDictionary())
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func unregisterZim(_ call: CAPPluginCall) {
        guard let archiveId = call.getString("archiveId"), !archiveId.isEmpty else {
            call.reject("archiveId is required")
            return
        }
        let removed = bridgeFacade.unregisterZim(archiveId: archiveId)
        call.resolve([
            "unregistered": removed,
            "archiveCount": bridgeFacade.listRegisteredZims().count
        ])
    }

    @objc public func listRegisteredZims(_ call: CAPPluginCall) {
        let archives = bridgeFacade.listRegisteredZims().map { $0.toDictionary() }
        call.resolve(["archives": archives])
    }

    @objc public func getRegisteredArchives(_ call: CAPPluginCall) {
        let archives = bridgeFacade.getRegisteredArchives().map { $0.toDictionary() }
        call.resolve(["archives": archives])
    }

    @objc public func deleteDownloadedArchive(_ call: CAPPluginCall) {
        guard let archiveId = call.getString("archiveId"), !archiveId.isEmpty else {
            call.reject("archiveId is required")
            return
        }
        do {
            let deleted = try bridgeFacade.deleteDownloadedArchive(archiveId: archiveId)
            call.resolve([
                "deleted": deleted,
                "archiveCount": bridgeFacade.getRegisteredArchives().count
            ])
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func discoverLanServers(_ call: CAPPluginCall) {
        let timeoutSeconds = call.getDouble("timeoutSeconds") ?? 3.5
        bridgeFacade.discoverLanServers(timeoutSeconds: timeoutSeconds) { servers in
            call.resolve([
                "count": servers.count,
                "servers": servers.map { $0.toDictionary() }
            ])
        }
    }

    @objc public func fetchSeedBootstrap(_ call: CAPPluginCall) {
        guard let bootstrapUrl = call.getString("bootstrapUrl"), !bootstrapUrl.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            call.reject("bootstrapUrl is required")
            return
        }
        var trusted: [String] = []
        if let single = call.getString("trustedPubkeyHex"), !single.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            trusted.append(single.trimmingCharacters(in: .whitespacesAndNewlines))
        }
        if let list = call.getArray("trustedPubkeyHexes", String.self) {
            trusted.append(contentsOf: list)
        }
        bridgeFacade.fetchSeedBootstrap(bootstrapUrl: bootstrapUrl, trustedPubkeys: trusted) { result in
            switch result {
            case .success(let payload):
                call.resolve([
                    "bootstrap": payload.bootstrap.toDictionary(),
                    "bootstrapUrl": bootstrapUrl,
                    "catalogPacks": payload.catalogPacks.map { $0.toDictionary() }
                ])
            case .failure(let error):
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func getCachedSeedBootstrap(_ call: CAPPluginCall) {
        guard let cached = bridgeFacade.getCachedSeedBootstrap() else {
            call.resolve(["cached": false])
            return
        }
        call.resolve([
            "cached": true,
            "bootstrapUrl": cached.bootstrapUrl,
            "bootstrap": cached.bootstrap.toDictionary()
        ])
    }

    @objc public func requestSeedGateLease(_ call: CAPPluginCall) {
        guard let seedGateUrl = call.getString("seedGateUrl"), !seedGateUrl.isEmpty,
              let filename = call.getString("filename"), !filename.isEmpty,
              let blake3Root = call.getString("blake3Root"), !blake3Root.isEmpty else {
            call.reject("seedGateUrl, filename, and blake3Root are required")
            return
        }
        let inviteToken = call.getString("inviteToken")
        let relayUrl = call.getString("relayUrl")
        bridgeFacade.requestSeedGateLease(
            seedGateUrl: seedGateUrl,
            filename: filename,
            blake3Root: blake3Root,
            inviteToken: inviteToken,
            relayUrl: relayUrl
        ) { result in
            switch result {
            case .success(let lease):
                call.resolve(lease.toDictionary())
            case .failure(let error):
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func fetchRemoteCatalog(_ call: CAPPluginCall) {
        guard let baseUrl = call.getString("baseUrl"), !baseUrl.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            call.reject("baseUrl is required")
            return
        }
        let normalized = RemoteCatalogParser.normalizeBaseURL(baseUrl)
        bridgeFacade.fetchRemoteCatalog(baseUrlString: normalized) { result in
            switch result {
            case .success(let payload):
                call.resolve([
                    "baseUrl": normalized,
                    "source": payload.source,
                    "count": payload.packs.count,
                    "packs": payload.packs.map { $0.toDictionary() }
                ])
            case .failure(let error):
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func startBackgroundDownload(_ call: CAPPluginCall) {
        guard let url = call.getString("url"), !url.isEmpty else {
            call.reject("url is required")
            return
        }
        let id = call.getString("id") ?? "dl_\(Int(Date().timeIntervalSince1970))"
        let filename = call.getString("filename") ?? "mission.zim"
        let idxUrl = call.getString("idxUrl")
        let requiresUnmetered = call.getBool("requiresUnmetered") ?? false
        do {
            let progress = try bridgeFacade.startBackgroundDownload(
                id: id,
                urlString: url,
                filename: filename,
                idxUrlString: idxUrl,
                requiresUnmetered: requiresUnmetered
            )
            call.resolve(NoSignalNativeBridge.downloadProgressDictionary(progress))
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func startRangeSliceDownload(_ call: CAPPluginCall) {
        guard let url = call.getString("url"), !url.isEmpty,
              let idxUrl = call.getString("idxUrl"), !idxUrl.isEmpty,
              let sliceFilename = call.getString("sliceFilename"), !sliceFilename.isEmpty else {
            call.reject("url, idxUrl, and sliceFilename are required")
            return
        }
        let id = call.getString("id") ?? "slice_\(Int(Date().timeIntervalSince1970))"
        let sliceTitle = call.getString("sliceTitle") ?? sliceFilename
        let requiresUnmetered = call.getBool("requiresUnmetered") ?? false

        var paceLon: Double?
        var paceLat: Double?
        if let pc = call.getObject("paceCenter") {
            paceLon = (pc["lon"] as? NSNumber)?.doubleValue
            paceLat = (pc["lat"] as? NSNumber)?.doubleValue
        }

        var rings: [SlicePaceRing] = []
        if let rawRings = call.getArray("paceRings", JSObject.self) {
            for r in rawRings {
                let rid = (r["id"] as? String) ?? "E"
                let rad = (r["radiusMi"] as? NSNumber)?.doubleValue ?? 0
                let minZ = (r["minZoom"] as? NSNumber)?.intValue ?? 0
                let maxZ = (r["maxZoom"] as? NSNumber)?.intValue ?? 16
                if rad > 0 {
                    rings.append(SlicePaceRing(id: rid, radiusMi: rad, minZoom: minZ, maxZoom: maxZ))
                }
            }
        }

        var polygon: [[Double]]?
        if let rawPoly = call.getArray("polygon") as? [[Any]] {
            let parsed = rawPoly.compactMap { pair -> [Double]? in
                guard pair.count >= 2,
                      let lon = (pair[0] as? NSNumber)?.doubleValue,
                      let lat = (pair[1] as? NSNumber)?.doubleValue else { return nil }
                return [lon, lat]
            }
            if parsed.count >= 3 {
                polygon = parsed
            }
        }

        var bbox: [Double]?
        if let rawBbox = call.getArray("bbox") as? [Any] {
            let parsed = rawBbox.compactMap { ($0 as? NSNumber)?.doubleValue }
            if parsed.count == 4 {
                bbox = parsed
            }
        }

        let spec = AreaSliceSpec(
            paceCenterLon: paceLon,
            paceCenterLat: paceLat,
            paceRings: rings,
            polygon: polygon,
            bbox: bbox
        )
        do {
            let progress = try bridgeFacade.startRangeSliceDownload(
                id: id,
                urlString: url,
                idxUrlString: idxUrl,
                sliceFilename: sliceFilename,
                sliceTitle: sliceTitle,
                spec: spec,
                requiresUnmetered: requiresUnmetered
            )
            call.resolve(NoSignalNativeBridge.downloadProgressDictionary(progress))
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func pullMeshBlob(_ call: CAPPluginCall) {
        let id = call.getString("id") ?? "mesh_\(Int(Date().timeIntervalSince1970))"
        let blake3Root = call.getString("blake3Root") ?? ""
        let filename = call.getString("filename") ?? "mission.zim"
        let sizeBytes = UInt64(max(0, call.getInt("sizeBytes") ?? 0))
        let meshSeeds: [[String: Any]] = (call.getArray("meshSeeds", JSObject.self) ?? []).map { obj in
            var dict: [String: Any] = [:]
            for (k, v) in obj {
                dict[k] = v
            }
            return dict
        }
        call.resolve(bridgeFacade.pullMeshBlob(
            id: id,
            blake3Root: blake3Root,
            filename: filename,
            sizeBytes: sizeBytes,
            meshSeeds: meshSeeds
        ))
    }

    @objc public func getDownloadStatus(_ call: CAPPluginCall) {
        guard let id = call.getString("id"), !id.isEmpty else {
            call.resolve()
            return
        }
        guard let progress = bridgeFacade.getDownloadStatus(id: id) else {
            call.resolve()
            return
        }
        call.resolve(NoSignalNativeBridge.downloadProgressDictionary(progress))
    }

    @objc public func cancelDownload(_ call: CAPPluginCall) {
        if let id = call.getString("id"), !id.isEmpty {
            let cancelled = bridgeFacade.cancelDownload(id: id)
            call.resolve(["cancelled": cancelled])
        } else {
            bridgeFacade.cancelAllDownloads { count in
                call.resolve(["cancelled": count > 0, "count": count])
            }
        }
    }

    @objc public func cancelAllDownloads(_ call: CAPPluginCall) {
        bridgeFacade.cancelAllDownloads { count in
            call.resolve(["cancelled": true, "count": count])
        }
    }

    @objc public func getActiveDownloadCount(_ call: CAPPluginCall) {
        bridgeFacade.getActiveDownloadCount { count in
            call.resolve(["count": count])
        }
    }

    @objc public func getDeviceStorageInfo(_ call: CAPPluginCall) {
        call.resolve(bridgeFacade.getDeviceStorageInfo().toDictionary())
    }

    @objc public func getNetworkStatus(_ call: CAPPluginCall) {
        call.resolve(bridgeFacade.getNetworkStatus().toDictionary())
    }

    @objc public func startTrackRecording(_ call: CAPPluginCall) {
        let trackId = call.getString("trackId") ?? "track_\(Int(Date().timeIntervalSince1970))"
        let res = bridgeFacade.startTrackRecording(trackId: trackId)
        call.resolve([
            "trackId": res.trackId,
            "recording": res.recording
        ])
    }

    @objc public func stopTrackRecording(_ call: CAPPluginCall) {
        let res = bridgeFacade.stopTrackRecording()
        var out: [String: Any] = ["recording": res.recording]
        if let gpxPath = res.gpxPath { out["gpxPath"] = gpxPath }
        call.resolve(out)
    }

    @objc public func scheduleOffPeakSync(_ call: CAPPluginCall) {
        let earliest = call.getDouble("earliestBeginEpochSeconds") ?? 0
        let requiresPower = call.getBool("requiresExternalPower") ?? false
        let requiresUnmetered = call.getBool("requiresUnmeteredNetwork") ?? true
        do {
            let req = try bridgeFacade.scheduleOffPeakSync(
                earliestBeginEpochSeconds: earliest,
                requiresExternalPower: requiresPower,
                requiresUnmeteredNetwork: requiresUnmetered
            )
            call.resolve([
                "scheduled": true,
                "taskIdentifier": req.taskIdentifier
            ])
        } catch {
            call.resolve([
                "scheduled": false,
                "taskIdentifier": BackgroundSyncScheduler.taskIdentifier
            ])
        }
    }

    // MARK: - Embedded NoSignalMesh (Iroh P2P)

    @objc public func startMeshNode(_ call: CAPPluginCall) {
        let relayMode = call.getString("relayMode") ?? "disabled"
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let status = try self.bridgeFacade.startMeshNode(relayMode: relayMode)
                call.resolve(status.toDictionary())
            } catch {
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func getMeshStatus(_ call: CAPPluginCall) {
        call.resolve(bridgeFacade.getMeshStatus().toDictionary())
    }

    @objc public func startMeshLanDrop(_ call: CAPPluginCall) {
        guard let zimPath = call.getString("zimPath"), !zimPath.isEmpty else {
            call.reject("zimPath is required")
            return
        }
        let missionName = call.getString("missionName")
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let offer = try self.bridgeFacade.startMeshLanDrop(zimPath: zimPath, missionName: missionName)
                call.resolve(offer.toDictionary())
            } catch {
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func startMeshDropSession(_ call: CAPPluginCall) {
        guard let manifestRoot = call.getString("manifestRoot"), !manifestRoot.isEmpty else {
            call.reject("manifestRoot is required")
            return
        }
        let idleTimeoutSecs = UInt64(max(0, call.getInt("idleTimeoutSecs") ?? 600))
        let minBatteryPct = UInt8(max(0, min(100, call.getInt("minBatteryPct") ?? 20)))
        do {
            let session = try bridgeFacade.startMeshDropSession(
                manifestRoot: manifestRoot,
                idleTimeoutSecs: idleTimeoutSecs,
                minBatteryPct: minBatteryPct
            )
            call.resolve(session.toDictionary())
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func stopMeshDropSession(_ call: CAPPluginCall) {
        bridgeFacade.stopMeshDropSession()
        call.resolve(["active": false])
    }

    @objc public func pullMeshZimIdxRanges(_ call: CAPPluginCall) {
        guard let ticketOrUri = call.getString("ticketOrUri"), !ticketOrUri.isEmpty else {
            call.reject("ticketOrUri is required")
            return
        }
        guard let zimIdxJson = call.getString("zimIdxJson"), !zimIdxJson.isEmpty else {
            call.reject("zimIdxJson is required")
            return
        }
        let west = call.getDouble("west") ?? -180
        let south = call.getDouble("south") ?? -90
        let east = call.getDouble("east") ?? 180
        let north = call.getDouble("north") ?? 90
        let maxZoom = call.getInt("maxZoom").map { UInt32(max(0, $0)) }
        let outDir = call.getString("outDir")
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let summary = try self.bridgeFacade.pullMeshZimIdxRanges(
                    ticketOrUri: ticketOrUri,
                    zimIdxJson: zimIdxJson,
                    west: west,
                    south: south,
                    east: east,
                    north: north,
                    maxZoom: maxZoom,
                    outDir: outDir
                )
                call.resolve(summary.toDictionary())
            } catch {
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func encodeMeshQr(_ call: CAPPluginCall) {
        guard let payloadJson = call.getString("payloadJson"), !payloadJson.isEmpty else {
            call.reject("payloadJson is required")
            return
        }
        do {
            let encoded = try bridgeFacade.encodeMeshQr(payloadJson: payloadJson)
            call.resolve(encoded.toDictionary())
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func decodeMeshQr(_ call: CAPPluginCall) {
        guard let uri = call.getString("uri"), !uri.isEmpty else {
            call.reject("uri is required")
            return
        }
        do {
            let payloadJson = try bridgeFacade.decodeMeshQr(uri: uri)
            call.resolve(["payloadJson": payloadJson])
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    // MARK: - Field Mission Drop (NoSignalDrop)

    @objc public func startLocalDropHotspot(_ call: CAPPluginCall) {
        call.resolve(bridgeFacade.startLocalDropHotspot().toDictionary())
    }

    @objc public func stopLocalDropHotspot(_ call: CAPPluginCall) {
        call.resolve(["active": bridgeFacade.stopLocalDropHotspot().active])
    }

    @objc public func joinDropHotspot(_ call: CAPPluginCall) {
        guard let ssid = call.getString("ssid"), !ssid.isEmpty else {
            call.reject("ssid is required")
            return
        }
        let password = call.getString("password") ?? ""
        let security = call.getString("security") ?? "WPA2"
        bridgeFacade.joinDropHotspot(ssid: ssid, password: password, security: security) { result in
            call.resolve(NoSignalNativeBridge.joinResultDictionary(result, security: security))
        }
    }

    @objc public func leaveDropHotspot(_ call: CAPPluginCall) {
        call.resolve(["joined": bridgeFacade.leaveDropHotspot()])
    }

    @objc public func startMultipeerDrop(_ call: CAPPluginCall) {
        let missionName = call.getString("missionName")
        let manifestRoot = call.getString("manifestRoot")
        let state = bridgeFacade.startMultipeerDrop(missionName: missionName, manifestRoot: manifestRoot)
        call.resolve(NoSignalNativeBridge.multipeerStateDictionary(state))
    }

    @objc public func stopMultipeerDrop(_ call: CAPPluginCall) {
        let state = bridgeFacade.stopMultipeerDrop()
        call.resolve(NoSignalNativeBridge.multipeerStateDictionary(state))
    }

    @objc public func getDropTransportState(_ call: CAPPluginCall) {
        call.resolve(NoSignalNativeBridge.transportStateDictionary(bridgeFacade.getDropTransportState()))
    }

    @objc public func getDropBatteryState(_ call: CAPPluginCall) {
        call.resolve(NoSignalNativeBridge.batteryStateDictionary(bridgeFacade.getDropBatteryState()))
    }

    @objc public func authenticateOperator(_ call: CAPPluginCall) {
        let reason = call.getString("reason") ?? "Authenticate to unlock local map controls"
        bridgeFacade.authenticateOperator(reason: reason) { result in
            call.resolve(result.toDictionary())
        }
    }
}
#endif
