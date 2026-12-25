import Foundation
#if canImport(CryptoKit)
import CryptoKit
#endif
#if canImport(Darwin)
import Darwin
#endif

public struct BootstrapMeshSeed: Sendable, Equatable, Codable {
    public let endpointId: String
    public let relayUrl: String?
    public let role: String

    enum CodingKeys: String, CodingKey {
        case endpointId = "endpoint_id"
        case relayUrl = "relay_url"
        case role
    }

    public init(endpointId: String, relayUrl: String? = nil, role: String = "seed") {
        self.endpointId = endpointId
        self.relayUrl = relayUrl
        self.role = role
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "endpointId": endpointId,
            "role": role
        ]
        if let relayUrl { dict["relayUrl"] = relayUrl }
        return dict
    }
}

public struct BootstrapSeedGate: Sendable, Equatable, Codable {
    public let url: String
    public let requiresToken: Bool

    enum CodingKeys: String, CodingKey {
        case url
        case requiresToken = "requires_token"
    }

    public init(url: String, requiresToken: Bool = false) {
        self.url = url
        self.requiresToken = requiresToken
    }

    public func toDictionary() -> [String: Any] {
        [
            "url": url,
            "requiresToken": requiresToken
        ]
    }
}

public struct BootstrapHttpMirror: Sendable, Equatable, Codable {
    public let id: String
    public let label: String
    public let url: String
    public let priority: Int

    public init(id: String, label: String, url: String, priority: Int) {
        self.id = id
        self.label = label
        self.url = url
        self.priority = priority
    }

    public func toDictionary() -> [String: Any] {
        [
            "id": id,
            "label": label,
            "url": url,
            "priority": priority
        ]
    }
}

public struct BootstrapTransferPolicy: Sendable, Equatable, Codable {
    public let p2pPieceSizeBytes: Int
    public let wanMaxPerPeerInflight: Int
    public let lanMaxPerPeerInflight: Int
    public let lanPreferHttpRange: Bool
    public let lanMaxRttMs: Int
    public let hybridR2WebseedEnabled: Bool
    public let r2RangeChunkBytes: Int
    public let r2MaxConcurrentStreams: Int
    public let stallTimeoutS: Int
    public let allowR2ForMetered: Bool

    enum CodingKeys: String, CodingKey {
        case p2pPieceSizeBytes = "p2p_piece_size_bytes"
        case wanMaxPerPeerInflight = "wan_max_per_peer_inflight"
        case lanMaxPerPeerInflight = "lan_max_per_peer_inflight"
        case lanPreferHttpRange = "lan_prefer_http_range"
        case lanMaxRttMs = "lan_max_rtt_ms"
        case hybridR2WebseedEnabled = "hybrid_r2_webseed_enabled"
        case r2RangeChunkBytes = "r2_range_chunk_bytes"
        case r2MaxConcurrentStreams = "r2_max_concurrent_streams"
        case stallTimeoutS = "stall_timeout_s"
        case allowR2ForMetered = "allow_r2_for_metered"
    }

    public init(
        p2pPieceSizeBytes: Int = 4 * 1024 * 1024,
        wanMaxPerPeerInflight: Int = 8,
        lanMaxPerPeerInflight: Int = 16,
        lanPreferHttpRange: Bool = true,
        lanMaxRttMs: Int = 15,
        hybridR2WebseedEnabled: Bool = true,
        r2RangeChunkBytes: Int = 128 * 1024 * 1024,
        r2MaxConcurrentStreams: Int = 4,
        stallTimeoutS: Int = 90,
        allowR2ForMetered: Bool = false
    ) {
        self.p2pPieceSizeBytes = p2pPieceSizeBytes
        self.wanMaxPerPeerInflight = wanMaxPerPeerInflight
        self.lanMaxPerPeerInflight = lanMaxPerPeerInflight
        self.lanPreferHttpRange = lanPreferHttpRange
        self.lanMaxRttMs = lanMaxRttMs
        self.hybridR2WebseedEnabled = hybridR2WebseedEnabled
        self.r2RangeChunkBytes = r2RangeChunkBytes
        self.r2MaxConcurrentStreams = r2MaxConcurrentStreams
        self.stallTimeoutS = stallTimeoutS
        self.allowR2ForMetered = allowR2ForMetered
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.p2pPieceSizeBytes = try c.decodeIfPresent(Int.self, forKey: .p2pPieceSizeBytes) ?? (4 * 1024 * 1024)
        self.wanMaxPerPeerInflight = try c.decodeIfPresent(Int.self, forKey: .wanMaxPerPeerInflight) ?? 8
        self.lanMaxPerPeerInflight = try c.decodeIfPresent(Int.self, forKey: .lanMaxPerPeerInflight) ?? 16
        self.lanPreferHttpRange = try c.decodeIfPresent(Bool.self, forKey: .lanPreferHttpRange) ?? true
        self.lanMaxRttMs = try c.decodeIfPresent(Int.self, forKey: .lanMaxRttMs) ?? 15
        self.hybridR2WebseedEnabled = try c.decodeIfPresent(Bool.self, forKey: .hybridR2WebseedEnabled) ?? true
        self.r2RangeChunkBytes = try c.decodeIfPresent(Int.self, forKey: .r2RangeChunkBytes) ?? (128 * 1024 * 1024)
        self.r2MaxConcurrentStreams = try c.decodeIfPresent(Int.self, forKey: .r2MaxConcurrentStreams) ?? 4
        self.stallTimeoutS = try c.decodeIfPresent(Int.self, forKey: .stallTimeoutS) ?? 90
        self.allowR2ForMetered = try c.decodeIfPresent(Bool.self, forKey: .allowR2ForMetered) ?? false
    }

    public func toDictionary() -> [String: Any] {
        [
            "p2p_piece_size_bytes": p2pPieceSizeBytes,
            "wan_max_per_peer_inflight": wanMaxPerPeerInflight,
            "lan_max_per_peer_inflight": lanMaxPerPeerInflight,
            "lan_prefer_http_range": lanPreferHttpRange,
            "lan_max_rtt_ms": lanMaxRttMs,
            "hybrid_r2_webseed_enabled": hybridR2WebseedEnabled,
            "r2_range_chunk_bytes": r2RangeChunkBytes,
            "r2_max_concurrent_streams": r2MaxConcurrentStreams,
            "stall_timeout_s": stallTimeoutS,
            "allow_r2_for_metered": allowR2ForMetered
        ]
    }
}

public struct BootstrapClientVersionPolicy: Sendable, Equatable, Codable {
    public let latest: String
    public let minRecommended: String
    public let minSeedGate: String
    public let releaseUrl: String?
    public let manifestUrl: String?
    public let notes: String?

    enum CodingKeys: String, CodingKey {
        case latest
        case minRecommended = "min_recommended"
        case minSeedGate = "min_seed_gate"
        case releaseUrl = "release_url"
        case manifestUrl = "manifest_url"
        case notes
    }

    public init(
        latest: String,
        minRecommended: String,
        minSeedGate: String,
        releaseUrl: String? = nil,
        manifestUrl: String? = nil,
        notes: String? = nil
    ) {
        self.latest = latest
        self.minRecommended = minRecommended
        self.minSeedGate = minSeedGate
        self.releaseUrl = releaseUrl
        self.manifestUrl = manifestUrl
        self.notes = notes
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "latest": latest,
            "min_recommended": minRecommended,
            "min_seed_gate": minSeedGate
        ]
        if let releaseUrl { dict["release_url"] = releaseUrl }
        if let manifestUrl { dict["manifest_url"] = manifestUrl }
        if let notes { dict["notes"] = notes }
        return dict
    }
}

public struct BootstrapClientVersions: Sendable, Equatable, Codable {
    public let meshNode: BootstrapClientVersionPolicy?
    public let mapIos: BootstrapClientVersionPolicy?
    public let mapAndroid: BootstrapClientVersionPolicy?

    enum CodingKeys: String, CodingKey {
        case meshNode = "mesh_node"
        case mapIos = "map_ios"
        case mapAndroid = "map_android"
    }

    public init(
        meshNode: BootstrapClientVersionPolicy? = nil,
        mapIos: BootstrapClientVersionPolicy? = nil,
        mapAndroid: BootstrapClientVersionPolicy? = nil
    ) {
        self.meshNode = meshNode
        self.mapIos = mapIos
        self.mapAndroid = mapAndroid
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [:]
        if let meshNode { dict["mesh_node"] = meshNode.toDictionary() }
        if let mapIos { dict["map_ios"] = mapIos.toDictionary() }
        if let mapAndroid { dict["map_android"] = mapAndroid.toDictionary() }
        return dict
    }
}

public struct SeedNetworkBootstrap: Sendable, Equatable, Codable {
    public let schema: String
    public let channel: String
    public let catalogSeq: Int
    public let issuedAt: String
    public let expiresAt: String
    public let meshSeeds: [BootstrapMeshSeed]
    public let seedGate: BootstrapSeedGate?
    public let httpMirrors: [BootstrapHttpMirror]
    public let catalogUrl: String?
    public let transferPolicy: BootstrapTransferPolicy?
    public let clientVersions: BootstrapClientVersions?
    public let publisherPubkey: String
    public let signatureAlg: String
    public let signature: String

    enum CodingKeys: String, CodingKey {
        case schema
        case channel
        case catalogSeq = "catalog_seq"
        case issuedAt = "issued_at"
        case expiresAt = "expires_at"
        case meshSeeds = "mesh_seeds"
        case seedGate = "seed_gate"
        case httpMirrors = "http_mirrors"
        case catalogUrl = "catalog_url"
        case transferPolicy = "transfer_policy"
        case clientVersions = "client_versions"
        case publisherPubkey = "publisher_pubkey"
        case signatureAlg = "signature_alg"
        case signature
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "schema": schema,
            "channel": channel,
            "catalogSeq": catalogSeq,
            "issuedAt": issuedAt,
            "expiresAt": expiresAt,
            "meshSeeds": meshSeeds.map { $0.toDictionary() },
            "httpMirrors": httpMirrors.map { $0.toDictionary() },
            "publisherPubkey": publisherPubkey,
            "signatureAlg": signatureAlg,
            "signature": signature
        ]
        if let seedGate { dict["seedGate"] = seedGate.toDictionary() }
        if let catalogUrl { dict["catalogUrl"] = catalogUrl }
        if let transferPolicy { dict["transferPolicy"] = transferPolicy.toDictionary() }
        if let clientVersions { dict["clientVersions"] = clientVersions.toDictionary() }
        return dict
    }
}

public struct SeedGateLeaseResult: Sendable, Equatable, Codable {
    public let status: String
    public let presignedUrl: String?
    public let expiresInSeconds: Int?
    public let stage: String?
    public let leaseId: String?
    public let reason: String?
    public let message: String?
    public let activePeers: [BootstrapMeshSeed]

    public init(
        status: String,
        presignedUrl: String? = nil,
        expiresInSeconds: Int? = nil,
        stage: String? = nil,
        leaseId: String? = nil,
        reason: String? = nil,
        message: String? = nil,
        activePeers: [BootstrapMeshSeed] = []
    ) {
        self.status = status
        self.presignedUrl = presignedUrl
        self.expiresInSeconds = expiresInSeconds
        self.stage = stage
        self.leaseId = leaseId
        self.reason = reason
        self.message = message
        self.activePeers = activePeers
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "status": status,
            "activePeers": activePeers.map { $0.toDictionary() }
        ]
        if let presignedUrl { dict["presignedUrl"] = presignedUrl }
        if let expiresInSeconds { dict["expiresInSeconds"] = expiresInSeconds }
        if let stage { dict["stage"] = stage }
        if let leaseId { dict["leaseId"] = leaseId }
        if let reason { dict["reason"] = reason }
        if let message { dict["message"] = message }
        return dict
    }
}

public enum SeedBootstrapError: Error, LocalizedError, Equatable {
    case invalidJson
    case unsupportedSchema(String)
    case unsupportedSignatureAlg(String)
    case rollbackDetected(seq: Int, minSeq: Int)
    case expired(expiresAt: String)
    case invalidPublicKey
    case untrustedPublisher
    case invalidSignatureFormat
    case signatureVerificationFailed
    case zeroIpViolation(String)
    case forbiddenRawR2Url(String)
    case invalidUrl(String)
    case cryptoUnavailable

    public var errorDescription: String? {
        switch self {
        case .invalidJson: return "Invalid bootstrap JSON payload"
        case .unsupportedSchema(let s): return "Unsupported bootstrap schema: \(s)"
        case .unsupportedSignatureAlg(let a): return "Unsupported signature algorithm: \(a)"
        case .rollbackDetected(let seq, let minSeq): return "Bootstrap rollback rejected (seq \(seq) < \(minSeq))"
        case .expired(let exp): return "Bootstrap manifest expired at \(exp)"
        case .invalidPublicKey: return "Invalid Ed25519 publisher public key"
        case .untrustedPublisher: return "Bootstrap signed by untrusted publisher key"
        case .invalidSignatureFormat: return "Invalid Ed25519 signature format"
        case .signatureVerificationFailed: return "Ed25519 signature verification failed"
        case .zeroIpViolation(let msg): return "Zero-IP bootstrap invariant violated: \(msg)"
        case .forbiddenRawR2Url(let host): return "Raw R2 host forbidden in public bootstrap: \(host)"
        case .invalidUrl(let u): return "Invalid bootstrap HTTPS URL: \(u)"
        case .cryptoUnavailable: return "Ed25519 verification unavailable on this platform"
        }
    }
}

public enum SeedBootstrapVerifier {
    /// Pinned official NoSignalMaps Ed25519 bootstrap publisher key (matches DNS TXT `_nosignalmesh.nosignalmaps.com`).
    public static let defaultOfficialPubkeyHex =
        "8ac279054ac5f08f94328fdd5aac058a05aff1a33f081aae2d594afff7561545"

    public static func isOfficialBootstrapURL(_ urlString: String) -> Bool {
        guard let host = URL(string: urlString)?.host?.lowercased() else { return false }
        return host == "bootstrap.nosignalmaps.com"
    }

    private static let forbiddenR2Suffixes = [".r2.cloudflarestorage.com", ".r2.dev"]

    public static func hexToData(_ hex: String) -> Data? {
        let lower = hex.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard lower.count % 2 == 0 else { return nil }
        var bytes = Data(capacity: lower.count / 2)
        var idx = lower.startIndex
        while idx < lower.endIndex {
            let next = lower.index(idx, offsetBy: 2)
            guard let byte = UInt8(lower[idx..<next], radix: 16) else { return nil }
            bytes.append(byte)
            idx = next
        }
        return bytes
    }

    public static func dataToHex(_ data: Data) -> String {
        data.map { String(format: "%02x", $0) }.joined()
    }

    public static func isHex64(_ value: String) -> Bool {
        value.count == 64 && value.allSatisfy { $0.isHexDigit && !$0.isUppercase }
    }

    public static func isHex128(_ value: String) -> Bool {
        value.count == 128 && value.allSatisfy { $0.isHexDigit && !$0.isUppercase }
    }

    public static func hostIsIpLiteral(_ host: String) -> Bool {
        let cleaned = host.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        var v4 = in_addr()
        if cleaned.withCString({ inet_pton(AF_INET, $0, &v4) }) == 1 { return true }
        var v6 = in6_addr()
        if cleaned.withCString({ inet_pton(AF_INET6, $0, &v6) }) == 1 { return true }
        return false
    }

    public static func validateNonPrivateR2HttpsUrl(_ rawUrl: String) throws {
        guard let parsed = URL(string: rawUrl),
              parsed.scheme?.lowercased() == "https",
              let host = parsed.host?.lowercased(),
              !host.isEmpty else {
            throw SeedBootstrapError.invalidUrl(rawUrl)
        }
        for suffix in forbiddenR2Suffixes {
            if host == String(suffix.dropFirst()) || host.hasSuffix(suffix) {
                throw SeedBootstrapError.forbiddenRawR2Url(host)
            }
        }
    }

    public static func validateRelayUrl(_ rawUrl: String) throws {
        guard let parsed = URL(string: rawUrl),
              parsed.scheme?.lowercased() == "https",
              let host = parsed.host?.lowercased(),
              !host.isEmpty else {
            throw SeedBootstrapError.invalidUrl(rawUrl)
        }
        if hostIsIpLiteral(host) {
            throw SeedBootstrapError.zeroIpViolation("relay_url must not use IP literal \(host)")
        }
    }

    public static func parseIsoDate(_ raw: String) -> Date? {
        let f1 = ISO8601DateFormatter()
        f1.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = f1.date(from: raw) { return d }
        let f2 = ISO8601DateFormatter()
        f2.formatOptions = [.withInternetDateTime]
        return f2.date(from: raw)
    }

    public static func canonicalPayloadBytes(from rawJsonData: Data) throws -> Data {
        guard let obj = try JSONSerialization.jsonObject(with: rawJsonData, options: []) as? [String: Any] else {
            throw SeedBootstrapError.invalidJson
        }
        var filtered = obj
        filtered.removeValue(forKey: "signature_alg")
        filtered.removeValue(forKey: "signature")
        if #available(iOS 13.0, macOS 10.15, *) {
            return try JSONSerialization.data(
                withJSONObject: filtered,
                options: [.sortedKeys, .withoutEscapingSlashes]
            )
        }
        return try JSONSerialization.data(withJSONObject: filtered, options: [.sortedKeys])
    }

    public static func verify(
        rawJsonData: Data,
        trustedPubkeyHexes: [String],
        minCatalogSeq: Int = 0,
        now: Date = Date()
    ) throws -> SeedNetworkBootstrap {
        let decoded: SeedNetworkBootstrap
        do {
            decoded = try JSONDecoder().decode(SeedNetworkBootstrap.self, from: rawJsonData)
        } catch {
            throw SeedBootstrapError.invalidJson
        }

        guard decoded.schema == "nosignal.bootstrap.v1" else {
            throw SeedBootstrapError.unsupportedSchema(decoded.schema)
        }
        guard decoded.signatureAlg == "ed25519" else {
            throw SeedBootstrapError.unsupportedSignatureAlg(decoded.signatureAlg)
        }
        guard decoded.catalogSeq >= minCatalogSeq else {
            throw SeedBootstrapError.rollbackDetected(seq: decoded.catalogSeq, minSeq: minCatalogSeq)
        }
        guard let expiresDate = parseIsoDate(decoded.expiresAt), now <= expiresDate else {
            throw SeedBootstrapError.expired(expiresAt: decoded.expiresAt)
        }

        let pubHex = decoded.publisherPubkey.lowercased()
        guard isHex64(pubHex), let pubData = hexToData(pubHex), pubData.count == 32 else {
            throw SeedBootstrapError.invalidPublicKey
        }
        let trusted = trustedPubkeyHexes
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
            .filter { !$0.isEmpty }
        if !trusted.isEmpty && !trusted.contains(pubHex) {
            throw SeedBootstrapError.untrustedPublisher
        }

        let sigHex = decoded.signature.lowercased()
        guard isHex128(sigHex), let sigData = hexToData(sigHex), sigData.count == 64 else {
            throw SeedBootstrapError.invalidSignatureFormat
        }

        for seed in decoded.meshSeeds {
            if !isHex64(seed.endpointId.lowercased()) {
                throw SeedBootstrapError.zeroIpViolation("invalid endpoint_id")
            }
            if let relay = seed.relayUrl, !relay.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                try validateRelayUrl(relay)
            }
        }
        if let catalogUrl = decoded.catalogUrl, !catalogUrl.isEmpty {
            try validateNonPrivateR2HttpsUrl(catalogUrl)
        }
        if let seedGate = decoded.seedGate {
            try validateNonPrivateR2HttpsUrl(seedGate.url)
        }
        for mirror in decoded.httpMirrors {
            try validateNonPrivateR2HttpsUrl(mirror.url)
        }
        if let versions = decoded.clientVersions {
            for policy in [versions.meshNode, versions.mapIos, versions.mapAndroid].compactMap({ $0 }) {
                if let releaseUrl = policy.releaseUrl, !releaseUrl.isEmpty {
                    try validateNonPrivateR2HttpsUrl(releaseUrl)
                }
                if let manifestUrl = policy.manifestUrl, !manifestUrl.isEmpty {
                    try validateNonPrivateR2HttpsUrl(manifestUrl)
                }
            }
        }

        let canonical = try canonicalPayloadBytes(from: rawJsonData)
        #if canImport(CryptoKit)
        guard let key = try? Curve25519.Signing.PublicKey(rawRepresentation: pubData) else {
            throw SeedBootstrapError.invalidPublicKey
        }
        guard key.isValidSignature(sigData, for: canonical) else {
            throw SeedBootstrapError.signatureVerificationFailed
        }
        #else
        throw SeedBootstrapError.cryptoUnavailable
        #endif

        return decoded
    }
}

public final class SeedBootstrapStore: @unchecked Sendable {
    public static let shared = SeedBootstrapStore()

    private struct CachedRecord: Codable {
        let bootstrapUrl: String
        let rawJsonBase64: String
        let bootstrap: SeedNetworkBootstrap
        let fetchedAt: String
    }

    private let lock = NSLock()
    private let cacheURL: URL?

    public init(cacheURL: URL? = nil) {
        if let cacheURL {
            self.cacheURL = cacheURL
        } else {
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            self.cacheURL = appSupport?.appendingPathComponent("nosignalmaps/bootstrap_cache.json")
        }
    }

    public func loadCached() -> (bootstrap: SeedNetworkBootstrap, bootstrapUrl: String)? {
        lock.lock()
        defer { lock.unlock() }
        guard let cacheURL, let data = try? Data(contentsOf: cacheURL),
              let rec = try? JSONDecoder().decode(CachedRecord.self, from: data) else {
            return nil
        }
        return (rec.bootstrap, rec.bootstrapUrl)
    }

    public func saveCached(bootstrap: SeedNetworkBootstrap, bootstrapUrl: String, rawJsonData: Data) {
        lock.lock()
        defer { lock.unlock() }
        guard let cacheURL else { return }
        try? FileManager.default.createDirectory(at: cacheURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        let f = ISO8601DateFormatter()
        let rec = CachedRecord(
            bootstrapUrl: bootstrapUrl,
            rawJsonBase64: rawJsonData.base64EncodedString(),
            bootstrap: bootstrap,
            fetchedAt: f.string(from: Date())
        )
        if let encoded = try? JSONEncoder().encode(rec) {
            try? encoded.write(to: cacheURL, options: .atomic)
        }
    }

    public func fetchAndVerifyBootstrap(
        urlString: String,
        trustedPubkeyHexes: [String],
        completion: @escaping @Sendable (Result<(bootstrap: SeedNetworkBootstrap, catalogPacks: [RemoteCatalogPack]), Error>) -> Void
    ) {
        let cleanUrl = RemoteCatalogParser.normalizeBaseURL(urlString)
        guard let url = URL(string: cleanUrl), url.scheme?.lowercased() == "https" || url.scheme?.lowercased() == "http" else {
            completion(.failure(SeedBootstrapError.invalidUrl(urlString)))
            return
        }

        let effectiveTrusted = trustedPubkeyHexes.isEmpty && SeedBootstrapVerifier.isOfficialBootstrapURL(cleanUrl)
            ? [SeedBootstrapVerifier.defaultOfficialPubkeyHex]
            : trustedPubkeyHexes

        var minSeq = 0
        if let cached = loadCached() {
            let normalizedTrusted = Set(effectiveTrusted.map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }.filter { !$0.isEmpty })
            if normalizedTrusted.isEmpty || normalizedTrusted.contains(cached.bootstrap.publisherPubkey.lowercased()) {
                minSeq = cached.bootstrap.catalogSeq
            }
        }

        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 10
        config.timeoutIntervalForResource = 20
        let session = URLSession(configuration: config)

        session.dataTask(with: url) { data, response, error in
            if let error {
                session.finishTasksAndInvalidate()
                completion(.failure(error))
                return
            }
            if let http = response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
                session.finishTasksAndInvalidate()
                completion(.failure(NSError(
                    domain: "NoSignalBootstrap",
                    code: http.statusCode,
                    userInfo: [NSLocalizedDescriptionKey: "Bootstrap server returned HTTP \(http.statusCode)"]
                )))
                return
            }
            guard let data else {
                session.finishTasksAndInvalidate()
                completion(.failure(SeedBootstrapError.invalidJson))
                return
            }

            let verified: SeedNetworkBootstrap
            do {
                verified = try SeedBootstrapVerifier.verify(
                    rawJsonData: data,
                    trustedPubkeyHexes: effectiveTrusted,
                    minCatalogSeq: minSeq
                )
            } catch {
                session.finishTasksAndInvalidate()
                completion(.failure(error))
                return
            }

            self.saveCached(bootstrap: verified, bootstrapUrl: cleanUrl, rawJsonData: data)

            guard let catUrlStr = verified.catalogUrl, let catUrl = URL(string: catUrlStr) else {
                session.finishTasksAndInvalidate()
                completion(.success((bootstrap: verified, catalogPacks: [])))
                return
            }

            session.dataTask(with: catUrl) { catData, catResp, _ in
                defer { session.finishTasksAndInvalidate() }
                if let http = catResp as? HTTPURLResponse,
                   (200...299).contains(http.statusCode),
                   let catData,
                   let parsed = RemoteCatalogParser.parseCatalogJSON(data: catData, baseURL: catUrlStr) {
                    completion(.success((bootstrap: verified, catalogPacks: parsed)))
                } else {
                    completion(.success((bootstrap: verified, catalogPacks: [])))
                }
            }.resume()
        }.resume()
    }
}

public final class SeedGateLeaseClient: @unchecked Sendable {
    public static let shared = SeedGateLeaseClient()
    private let lock = NSLock()
    private let identityURL: URL?

    public init(identityURL: URL? = nil) {
        if let identityURL {
            self.identityURL = identityURL
        } else {
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            self.identityURL = appSupport?.appendingPathComponent("nosignalmaps/seed_gate_identity.json")
        }
    }

    #if canImport(CryptoKit)
    private struct StoredIdentity: Codable {
        let seedHex: String
        let endpointId: String
    }

    public func loadOrCreatePrivateKey() throws -> Curve25519.Signing.PrivateKey {
        lock.lock()
        defer { lock.unlock() }
        if let identityURL,
           let data = try? Data(contentsOf: identityURL),
           let stored = try? JSONDecoder().decode(StoredIdentity.self, from: data),
           let raw = SeedBootstrapVerifier.hexToData(stored.seedHex),
           let key = try? Curve25519.Signing.PrivateKey(rawRepresentation: raw) {
            return key
        }
        let fresh = Curve25519.Signing.PrivateKey()
        let pubHex = SeedBootstrapVerifier.dataToHex(fresh.publicKey.rawRepresentation)
        let seedHex = SeedBootstrapVerifier.dataToHex(fresh.rawRepresentation)
        if let identityURL {
            try? FileManager.default.createDirectory(at: identityURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            let rec = StoredIdentity(seedHex: seedHex, endpointId: pubHex)
            if let encoded = try? JSONEncoder().encode(rec) {
                try? encoded.write(to: identityURL, options: .atomic)
                try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: identityURL.path)
            }
        }
        return fresh
    }

    public static func buildSignedLeaseRequestBody(
        privateKey: Curve25519.Signing.PrivateKey,
        filename: String,
        blake3Root: String,
        inviteToken: String? = nil,
        relayUrl: String? = nil,
        now: Date = Date(),
        nonce: String? = nil
    ) throws -> Data {
        let endpointId = SeedBootstrapVerifier.dataToHex(privateKey.publicKey.rawRepresentation)
        let isoFormatter = ISO8601DateFormatter()
        isoFormatter.formatOptions = [.withInternetDateTime]
        let ts = isoFormatter.string(from: now)
        let effectiveNonce = nonce ?? UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()

        var payload: [String: Any] = [
            "endpoint_id": endpointId,
            "timestamp_utc": ts,
            "nonce": effectiveNonce,
            "network_mode": "internet_mesh",
            "relay_mode": "default",
            "requested_filename": filename,
            "requested_blake3_root": blake3Root.lowercased()
        ]
        if let inviteToken = inviteToken?.trimmingCharacters(in: .whitespacesAndNewlines), !inviteToken.isEmpty {
            payload["invite_token"] = inviteToken
        }
        if let relayUrl = relayUrl?.trimmingCharacters(in: .whitespacesAndNewlines), !relayUrl.isEmpty {
            try SeedBootstrapVerifier.validateRelayUrl(relayUrl)
            payload["relay_url"] = relayUrl
        }

        let canonical: Data
        if #available(iOS 13.0, macOS 10.15, *) {
            canonical = try JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys, .withoutEscapingSlashes])
        } else {
            canonical = try JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys])
        }
        let signature = try privateKey.signature(for: canonical)
        payload["signature_alg"] = "ed25519"
        payload["signature"] = SeedBootstrapVerifier.dataToHex(signature)
        if #available(iOS 13.0, macOS 10.15, *) {
            return try JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys, .withoutEscapingSlashes])
        }
        return try JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys])
    }
    #endif

    public func requestLease(
        seedGateUrl: String,
        filename: String,
        blake3Root: String,
        inviteToken: String? = nil,
        relayUrl: String? = nil,
        completion: @escaping @Sendable (Result<SeedGateLeaseResult, Error>) -> Void
    ) {
        let base = RemoteCatalogParser.normalizeBaseURL(seedGateUrl)
        guard let url = URL(string: "\(base)/api/seed-gate/lease") else {
            completion(.failure(SeedBootstrapError.invalidUrl(seedGateUrl)))
            return
        }
        #if canImport(CryptoKit)
        let body: Data
        do {
            let key = try loadOrCreatePrivateKey()
            body = try Self.buildSignedLeaseRequestBody(
                privateKey: key,
                filename: filename,
                blake3Root: blake3Root,
                inviteToken: inviteToken,
                relayUrl: relayUrl
            )
        } catch {
            completion(.failure(error))
            return
        }

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body

        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 12
        config.timeoutIntervalForResource = 20
        let session = URLSession(configuration: config)
        session.dataTask(with: req) { data, response, error in
            defer { session.finishTasksAndInvalidate() }
            if let error {
                completion(.failure(error))
                return
            }
            guard let data, let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
                let code = (response as? HTTPURLResponse)?.statusCode ?? 0
                completion(.success(SeedGateLeaseResult(status: "denied", reason: "invalid_response", message: "Seed-Gate HTTP \(code)")))
                return
            }
            let statusStr = (obj["status"] as? String) ?? "denied"
            let reason = obj["reason"] as? String
            let message = obj["message"] as? String
            let activePeersRaw = obj["active_peers"] as? [[String: Any]] ?? []
            let activePeers: [BootstrapMeshSeed] = activePeersRaw.compactMap { p in
                guard let eid = p["endpoint_id"] as? String else { return nil }
                return BootstrapMeshSeed(endpointId: eid, relayUrl: p["relay_url"] as? String, role: "seed")
            }

            if statusStr == "granted", let presignedUrl = obj["presigned_url"] as? String {
                completion(.success(SeedGateLeaseResult(
                    status: "granted",
                    presignedUrl: presignedUrl,
                    expiresInSeconds: (obj["expires_in_seconds"] as? NSNumber)?.intValue,
                    stage: obj["stage"] as? String,
                    leaseId: obj["lease_id"] as? String,
                    reason: reason,
                    message: message,
                    activePeers: activePeers
                )))
                return
            }
            if reason == "swarm_healthy" {
                completion(.success(SeedGateLeaseResult(
                    status: "swarm_healthy",
                    reason: reason,
                    message: message,
                    activePeers: activePeers
                )))
                return
            }
            completion(.success(SeedGateLeaseResult(
                status: "denied",
                reason: reason,
                message: message,
                activePeers: activePeers
            )))
        }.resume()
        #else
        completion(.failure(SeedBootstrapError.cryptoUnavailable))
        #endif
    }
}
