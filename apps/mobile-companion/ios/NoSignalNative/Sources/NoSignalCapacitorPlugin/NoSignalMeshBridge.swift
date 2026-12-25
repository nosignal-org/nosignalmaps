import Foundation
import NoSignalLoopbackCore

#if canImport(NoSignalMeshFFI)
import NoSignalMeshFFI
#endif

public enum NoSignalMeshBridgeError: Error, LocalizedError {
    case frameworkUnavailable
    case nodeNotRunning
    case nodeError(String)

    public var errorDescription: String? {
        switch self {
        case .frameworkUnavailable:
            return "NoSignalMeshFFI.xcframework is not linked on this platform/build."
        case .nodeNotRunning:
            return "NoSignalMesh embedded node is not running. Start it first."
        case .nodeError(let message):
            return message
        }
    }
}

public struct MeshGuardrailResult: Sendable, Equatable, Codable {
    public let shouldStop: Bool
    public let reason: String

    public init(shouldStop: Bool, reason: String) {
        self.shouldStop = shouldStop
        self.reason = reason
    }
}

public struct MeshTransportRecommendation: Sendable, Equatable, Codable {
    public let mode: String
    public let promptHotspot: Bool
    public let supportsOneScanQr: Bool
    public let fallbackMode: String

    public init(mode: String, promptHotspot: Bool, supportsOneScanQr: Bool, fallbackMode: String) {
        self.mode = mode
        self.promptHotspot = promptHotspot
        self.supportsOneScanQr = supportsOneScanQr
        self.fallbackMode = fallbackMode
    }
}

public struct MeshEncodedQrResult: Sendable, Equatable, Codable {
    public let uri: String
    public let bytes: UInt32
    public let mode: String
    public let qrSvg: String

    public init(uri: String, bytes: UInt32, mode: String, qrSvg: String) {
        self.uri = uri
        self.bytes = bytes
        self.mode = mode
        self.qrSvg = qrSvg
    }

    public func toDictionary() -> [String: Any] {
        [
            "uri": uri,
            "bytes": bytes,
            "mode": mode,
            "qrSvg": qrSvg
        ]
    }
}

public struct MeshLanDropOffer: Sendable, Equatable, Codable {
    public let blake3Root: String
    public let sizeBytes: UInt64
    public let blobTicket: String
    public let compactUri: String
    public let qrUri: String

    public func toDictionary() -> [String: Any] {
        [
            "blake3Root": blake3Root,
            "sizeBytes": sizeBytes,
            "blobTicket": blobTicket,
            "compactUri": compactUri,
            "qrUri": qrUri
        ]
    }
}

public struct MeshRangePullSummary: Sendable, Equatable, Codable {
    public let blake3Root: String
    public let tilesExtracted: UInt32
    public let bytesExtracted: UInt64
    public let outDir: String

    public func toDictionary() -> [String: Any] {
        [
            "blake3Root": blake3Root,
            "tilesExtracted": tilesExtracted,
            "bytesExtracted": bytesExtracted,
            "outDir": outDir
        ]
    }
}

public struct MeshBlobPullResult: Sendable, Equatable, Codable {
    public let outputPath: String
    public let bytesWritten: UInt64
    public let blake3Root: String
    public let transportPath: String
    public let peerEndpointId: String
    public let elapsedMs: UInt64

    public init(
        outputPath: String,
        bytesWritten: UInt64,
        blake3Root: String,
        transportPath: String,
        peerEndpointId: String,
        elapsedMs: UInt64
    ) {
        self.outputPath = outputPath
        self.bytesWritten = bytesWritten
        self.blake3Root = blake3Root
        self.transportPath = transportPath
        self.peerEndpointId = peerEndpointId
        self.elapsedMs = elapsedMs
    }

    public func toDictionary() -> [String: Any] {
        [
            "outputPath": outputPath,
            "bytesWritten": bytesWritten,
            "blake3Root": blake3Root,
            "transportPath": transportPath,
            "peerEndpointId": peerEndpointId,
            "elapsedMs": elapsedMs
        ]
    }
}

public struct MeshDropSession: Sendable, Equatable, Codable {
    public let sessionId: String
    public let manifestRoot: String
    public let active: Bool
    public let allowedRootsCount: UInt32
    public let idleTimeoutSecs: UInt64
    public let minBatteryPct: UInt8

    public func toDictionary() -> [String: Any] {
        [
            "sessionId": sessionId,
            "manifestRoot": manifestRoot,
            "active": active,
            "allowedRootsCount": allowedRootsCount,
            "idleTimeoutSecs": idleTimeoutSecs,
            "minBatteryPct": minBatteryPct
        ]
    }
}

public struct MeshNodeStatus: Sendable, Equatable, Codable {
    public let available: Bool
    public let running: Bool
    public let endpointId: String?
    public let privateSyncEndpointId: String?
    public let relayMode: String
    public let activeDropSession: MeshDropSession?

    public init(
        available: Bool,
        running: Bool,
        endpointId: String?,
        privateSyncEndpointId: String?,
        relayMode: String,
        activeDropSession: MeshDropSession? = nil
    ) {
        self.available = available
        self.running = running
        self.endpointId = endpointId
        self.privateSyncEndpointId = privateSyncEndpointId
        self.relayMode = relayMode
        self.activeDropSession = activeDropSession
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "available": available,
            "running": running,
            "relayMode": relayMode
        ]
        if let endpointId { dict["endpointId"] = endpointId }
        if let privateSyncEndpointId { dict["privateSyncEndpointId"] = privateSyncEndpointId }
        if let activeDropSession {
            dict["activeDropSession"] = activeDropSession.toDictionary()
        } else {
            dict["activeDropSession"] = NSNull()
        }
        return dict
    }
}

public struct StandaloneLoopbackStatus: Sendable, Equatable, Codable {
    public let baseUrl: String
    public let port: UInt16
    public let archiveCount: Int
    public let rustZimEngine: Bool
    public let archives: [ZimCatalogSummary]

    public init(
        baseUrl: String,
        port: UInt16,
        archiveCount: Int,
        rustZimEngine: Bool,
        archives: [ZimCatalogSummary] = []
    ) {
        self.baseUrl = baseUrl
        self.port = port
        self.archiveCount = archiveCount
        self.rustZimEngine = rustZimEngine
        self.archives = archives
    }

    public func toDictionary() -> [String: Any] {
        [
            "baseUrl": baseUrl,
            "loopbackBaseUrl": baseUrl,
            "port": port,
            "archiveCount": archiveCount,
            "rustZimEngine": rustZimEngine,
            "archives": archives.map { $0.toDictionary() }
        ]
    }
}

/// Safe Swift wrapper around the zero-Iroh Rust UniFFI `StandaloneLoopbackServer` handle.
/// Binds strictly to `127.0.0.1` via Rust `mobile_http.rs` + `ruzstd` without touching
/// `iroh::Endpoint`, `netwatch`, or UDP sockets (App Store Guideline 5.1.1 compliant).
/// Compiles cleanly on macOS tests and without `NoSignalMeshFFI.xcframework` staged.
public final class NoSignalStandaloneLoopbackBridge: @unchecked Sendable {
    public static var isAvailable: Bool {
        #if canImport(NoSignalMeshFFI)
        return true
        #else
        return false
        #endif
    }

    public static let defaultOriginAllowlist: [String] = [
        "capacitor://localhost",
        "ionic://localhost",
        "http://localhost",
        "https://localhost",
        "http://127.0.0.1",
        "http://[::1]"
    ]

    #if canImport(NoSignalMeshFFI)
    private let server: StandaloneLoopbackServer
    #endif

    public init() throws {
        #if canImport(NoSignalMeshFFI)
        self.server = try StandaloneLoopbackServer()
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func start(
        port: UInt16 = 0,
        originAllowlist: [String] = NoSignalStandaloneLoopbackBridge.defaultOriginAllowlist
    ) throws -> StandaloneLoopbackStatus {
        #if canImport(NoSignalMeshFFI)
        let st = try server.start(port: port, originAllowlist: originAllowlist)
        return Self.convertStatus(st)
        #else
        _ = (port, originAllowlist)
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func stop() {
        #if canImport(NoSignalMeshFFI)
        server.stop()
        #endif
    }

    public func status() -> StandaloneLoopbackStatus {
        #if canImport(NoSignalMeshFFI)
        return Self.convertStatus(server.status())
        #else
        return StandaloneLoopbackStatus(
            baseUrl: "",
            port: 0,
            archiveCount: 0,
            rustZimEngine: false,
            archives: []
        )
        #endif
    }

    public func registerZimPath(archiveId: String = "", path: String) throws -> ZimCatalogSummary {
        #if canImport(NoSignalMeshFFI)
        let summary = try server.registerZimPath(archiveId: archiveId, path: path)
        return Self.convertSummary(summary)
        #else
        _ = (archiveId, path)
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func unregisterZim(archiveId: String) -> Bool {
        #if canImport(NoSignalMeshFFI)
        return server.unregisterZim(archiveId: archiveId)
        #else
        _ = archiveId
        return false
        #endif
    }

    public func listRegisteredZims() -> [ZimCatalogSummary] {
        #if canImport(NoSignalMeshFFI)
        return server.listRegisteredZims().map(Self.convertSummary)
        #else
        return []
        #endif
    }

    #if canImport(NoSignalMeshFFI)
    private static func convertStatus(_ ffi: LoopbackStatusFfi) -> StandaloneLoopbackStatus {
        let archives = ffi.archives.map(convertSummary)
        return StandaloneLoopbackStatus(
            baseUrl: ffi.baseUrl,
            port: ffi.port,
            archiveCount: Int(ffi.archiveCount),
            rustZimEngine: ffi.rustZimEngine,
            archives: archives
        )
    }

    private static func convertSummary(_ ffi: ArchiveSummaryFfi) -> ZimCatalogSummary {
        let decoder = JSONDecoder()
        let bounds: [Double]? = ffi.boundsJson
            .flatMap { $0.data(using: .utf8) }
            .flatMap { try? decoder.decode([Double].self, from: $0) }
        let tierZooms: [String: [Int]]? = ffi.tierZoomsJson
            .flatMap { $0.data(using: .utf8) }
            .flatMap { try? decoder.decode([String: [Int]].self, from: $0) }
        let uhdCoverageBoxes: [[Double]]? = ffi.uhdCoverageBoxesJson
            .flatMap { $0.data(using: .utf8) }
            .flatMap { data -> [[Double]]? in
                if let boxes = try? decoder.decode([[Double]].self, from: data), !boxes.isEmpty {
                    return boxes
                }
                if let single = try? decoder.decode([Double].self, from: data), single.count == 4 {
                    return [single]
                }
                return nil
            }
        let normalizedCoverageUrl: String? = ffi.coverageUrl.flatMap { raw in
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { return nil }
            let lower = trimmed.lowercased()
            if lower.hasPrefix("http://") || lower.hasPrefix("https://") || trimmed.hasPrefix("/") {
                return trimmed
            }
            return "/content/\(ffi.archiveId)/\(trimmed)"
        }
        let overlaysBasePacks: [String]? = ffi.overlaysBasePacks.isEmpty ? nil : ffi.overlaysBasePacks

        return ZimCatalogSummary(
            archiveId: ffi.archiveId,
            filename: ffi.filename,
            title: ffi.title,
            region: ffi.region,
            sizeBytes: ffi.sizeBytes,
            bounds: bounds,
            tileCount: ffi.tileCount.map { Int($0) },
            sha256: nil,
            hasSpatialIndex: ffi.hasSpatialIndex,
            tiers: ffi.tiers,
            tierZooms: tierZooms,
            layerKind: ffi.layerKind,
            coverageUrl: normalizedCoverageUrl,
            uhdCoverageBoxes: uhdCoverageBoxes,
            overlaysBasePacks: overlaysBasePacks,
            isUiPack: ffi.isUiPack,
            storageOrigin: ffi.storageOrigin,
            addendumOf: ffi.addendumOf,
            addendumSeq: ffi.addendumSeq
        )
    }
    #endif
}

/// Safe Swift wrapper around generated `NoSignalMesh` UniFFI bindings.
/// Compiles cleanly on macOS tests and without `NoSignalMeshFFI.xcframework` staged.
public final class NoSignalMeshBridge: @unchecked Sendable {
    public static var isAvailable: Bool {
        #if canImport(NoSignalMeshFFI)
        return true
        #else
        return false
        #endif
    }

    private var _relayMode: String
    private let lock = NSLock()
    private var _activeDropSession: MeshDropSession?

    #if canImport(NoSignalMeshFFI)
    private let node: NoSignalMeshNode
    #endif

    public var relayMode: String {
        lock.lock()
        defer { lock.unlock() }
        return _relayMode
    }

    public init(stateDir: URL, blobsDir: URL, relayMode: String = "disabled") throws {
        self._relayMode = relayMode
        #if canImport(NoSignalMeshFFI)
        try FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: blobsDir, withIntermediateDirectories: true)
        self.node = try NoSignalMeshNode(
            stateDir: stateDir.path,
            blobsDir: blobsDir.path,
            relayMode: relayMode
        )
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public var activeDropSession: MeshDropSession? {
        lock.lock()
        defer { lock.unlock() }
        return _activeDropSession
    }

    public static func encodeMissionQr(payloadJson: String) throws -> MeshEncodedQrResult {
        #if canImport(NoSignalMeshFFI)
        let encoded = try encodeMissionQrFfi(payloadJson: payloadJson)
        return MeshEncodedQrResult(
            uri: encoded.uri,
            bytes: encoded.bytes,
            mode: encoded.mode,
            qrSvg: encoded.qrSvg
        )
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public static func decodeMissionQr(uri: String) throws -> String {
        #if canImport(NoSignalMeshFFI)
        return try decodeMissionQrFfi(uri: uri)
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public static func evaluateGuardrails(
        idleSecs: UInt64,
        batteryPct: UInt8,
        charging: Bool
    ) -> MeshGuardrailResult {
        #if canImport(NoSignalMeshFFI)
        let decision = evaluateGuardrailsFfi(
            idleSecs: idleSecs,
            batteryPct: batteryPct,
            charging: charging
        )
        return MeshGuardrailResult(shouldStop: decision.shouldStop, reason: decision.reason)
        #else
        if idleSecs >= 600 {
            return MeshGuardrailResult(shouldStop: true, reason: "idle_timeout_600s")
        }
        if !charging && batteryPct < 20 {
            return MeshGuardrailResult(shouldStop: true, reason: "low_battery_under_20pct")
        }
        if charging && batteryPct < 20 {
            return MeshGuardrailResult(shouldStop: false, reason: "low_battery_charging")
        }
        return MeshGuardrailResult(shouldStop: false, reason: "ok")
        #endif
    }

    public static func selectTransport(
        platform: String,
        onSharedLan: Bool,
        hasCellSignal: Bool
    ) throws -> MeshTransportRecommendation {
        #if canImport(NoSignalMeshFFI)
        let rec = selectTransportFfi(
            platform: platform,
            onSharedLan: onSharedLan,
            hasCellSignal: hasCellSignal
        )
        return MeshTransportRecommendation(
            mode: rec.mode,
            promptHotspot: rec.promptHotspot,
            supportsOneScanQr: rec.supportsOneScanQr,
            fallbackMode: rec.fallbackMode
        )
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func endpointId() throws -> String {
        #if canImport(NoSignalMeshFFI)
        return node.getEndpointId()
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func privateSyncEndpointId() throws -> String {
        #if canImport(NoSignalMeshFFI)
        return node.getPrivateSyncEndpointId()
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func startLanDrop(zimPath: String, missionName: String? = nil) throws -> MeshLanDropOffer {
        #if canImport(NoSignalMeshFFI)
        let offer = try node.startLanDrop(zimPath: zimPath, missionName: missionName)
        return MeshLanDropOffer(
            blake3Root: offer.blake3Root,
            sizeBytes: offer.sizeBytes,
            blobTicket: offer.blobTicket,
            compactUri: offer.compactUri,
            qrUri: offer.qrUri
        )
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func startDropSession(
        manifestRoot: String,
        idleTimeoutSecs: UInt64 = 600,
        minBatteryPct: UInt8 = 20
    ) throws -> MeshDropSession {
        #if canImport(NoSignalMeshFFI)
        let info = try node.startDropSession(
            manifestRoot: manifestRoot,
            idleTimeoutSecs: idleTimeoutSecs,
            minBatteryPct: minBatteryPct
        )
        let session = MeshDropSession(
            sessionId: info.sessionId,
            manifestRoot: info.manifestRoot,
            active: info.active,
            allowedRootsCount: info.allowedRootsCount,
            idleTimeoutSecs: info.idleTimeoutSecs,
            minBatteryPct: info.minBatteryPct
        )
        lock.lock()
        _activeDropSession = session
        lock.unlock()
        return session
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func stopDropSession() {
        #if canImport(NoSignalMeshFFI)
        node.stopDropSession()
        #endif
        lock.lock()
        _activeDropSession = nil
        lock.unlock()
    }

    public func pullZimIdxRanges(
        ticketOrUri: String,
        zimIdxJson: String,
        west: Double,
        south: Double,
        east: Double,
        north: Double,
        maxZoom: UInt32? = nil,
        outDir: String
    ) throws -> MeshRangePullSummary {
        #if canImport(NoSignalMeshFFI)
        let res = try node.pullZimIdxRanges(
            ticketOrUri: ticketOrUri,
            zimIdxJson: zimIdxJson,
            west: west,
            south: south,
            east: east,
            north: north,
            maxZoom: maxZoom,
            outDir: outDir
        )
        return MeshRangePullSummary(
            blake3Root: res.blake3Root,
            tilesExtracted: res.tilesExtracted,
            bytesExtracted: res.bytesExtracted,
            outDir: res.outDir
        )
        #else
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    @discardableResult
    public func setRelayMode(_ relayMode: String) throws -> String {
        #if canImport(NoSignalMeshFFI)
        let updated = try node.setRelayMode(relayMode: relayMode)
        lock.lock()
        _relayMode = updated
        lock.unlock()
        return updated
        #else
        _ = relayMode
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func pullMeshBlobToFile(
        blake3Root: String,
        expectedSize: UInt64,
        seedPeersJson: String,
        outputPath: String
    ) throws -> MeshBlobPullResult {
        #if canImport(NoSignalMeshFFI)
        let res = try node.pullMeshBlobToFile(
            blake3Root: blake3Root,
            expectedSize: expectedSize,
            seedPeersJson: seedPeersJson,
            outputPath: outputPath
        )
        return MeshBlobPullResult(
            outputPath: res.outputPath,
            bytesWritten: res.bytesWritten,
            blake3Root: res.blake3Root,
            transportPath: res.transportPath,
            peerEndpointId: res.peerEndpointId,
            elapsedMs: res.elapsedMs
        )
        #else
        _ = (blake3Root, expectedSize, seedPeersJson, outputPath)
        throw NoSignalMeshBridgeError.frameworkUnavailable
        #endif
    }

    public func getActiveTransferProgressJson(transferId: String) -> String? {
        #if canImport(NoSignalMeshFFI)
        return node.getActiveTransferProgressJson(transferId: transferId)
        #else
        _ = transferId
        return nil
        #endif
    }

    @discardableResult
    public func cancelTransfer(transferId: String) -> Bool {
        #if canImport(NoSignalMeshFFI)
        return node.cancelTransfer(transferId: transferId)
        #else
        _ = transferId
        return false
        #endif
    }
}
