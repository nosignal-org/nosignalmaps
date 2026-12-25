import Foundation
#if canImport(Compression)
import Compression
#endif
#if canImport(Security)
import Security
#endif

public enum MissionDropConstants {
    public static let maxQrUriBytes = 520
    public static let inlineQrPivotBytes = 260
    public static let maxManifestBytes = 4096

    public static let manifestSchema = "nosignalmaps.mission-manifest.v1"
    public static let manifestShareScope = "manifest_only"

    public static let qrSchemePrimary = "nosignalmaps://m?v=1&d="
    public static let qrSchemeLegacy = "terrazim://m?v=1&d="

    public static let baoChunkGroupBytes = 16 * 1024
    public static let mobileIdleAutoStopSeconds: Double = 600
    public static let mobileMinBatteryPct: Double = 20

    public static let allowedWifiSecurity: Set<String> = ["WPA2", "WPA3", "WPA", "nopass"]
    public static let allowedAoiModes: Set<String> = ["full_pack", "polygon", "pace_bullseye"]
    public static let allowedPackFormats: Set<String> = ["zim", "mbtiles", "tak_zip", "gpx", "kml"]
    public static let fallbackHttpPath = "/drop"
}

public enum MissionDropError: Error, LocalizedError, Equatable {
    case invalidWifiSsid(String)
    case invalidWifiPassword(String)
    case unsupportedWifiSecurity(String)
    case invalidWifiTuple(String)
    case invalidQrScheme
    case invalidBase64Url
    case zlibError(String)
    case invalidJson(String)
    case invalidField(String)
    case qrBudgetExceeded(actual: Int, limit: Int)
    case manifestBudgetExceeded(actual: Int, limit: Int)
    case unsupportedPlatform(String)
    case forbiddenPackFilename(String)
    case expiredManifest(String)

    public var errorDescription: String? {
        switch self {
        case .invalidWifiSsid(let msg): return "Invalid Wi-Fi SSID: \(msg)"
        case .invalidWifiPassword(let msg): return "Invalid Wi-Fi password: \(msg)"
        case .unsupportedWifiSecurity(let sec): return "Unsupported Wi-Fi security: \(sec)"
        case .invalidWifiTuple(let msg): return "Invalid Wi-Fi tuple: \(msg)"
        case .invalidQrScheme: return "URI must start with \(MissionDropConstants.qrSchemePrimary) or legacy \(MissionDropConstants.qrSchemeLegacy)"
        case .invalidBase64Url: return "Invalid base64url QR payload"
        case .zlibError(let msg): return "Zlib error: \(msg)"
        case .invalidJson(let msg): return "Invalid JSON: \(msg)"
        case .invalidField(let msg): return "Invalid field: \(msg)"
        case .qrBudgetExceeded(let actual, let limit): return "Mission QR URI exceeds hard budget: \(actual) > \(limit) bytes"
        case .manifestBudgetExceeded(let actual, let limit): return "Mission manifest JSON exceeds \(limit) bytes: \(actual) bytes"
        case .unsupportedPlatform(let plat): return "Unsupported platform: \(plat)"
        case .forbiddenPackFilename(let name): return "Forbidden pack filename in manifest: \(name)"
        case .expiredManifest(let ts): return "Mission manifest expired at \(ts)"
        }
    }
}

enum MissionDropValidation {
    static func isValidHex64(_ value: String) -> Bool {
        guard value.utf8.count == 64 else { return false }
        return value.utf8.allSatisfy { byte in
            (byte >= 48 && byte <= 57) || // 0-9
            (byte >= 65 && byte <= 70) || // A-F
            (byte >= 97 && byte <= 102)   // a-f
        }
    }

    static func hasDisallowedWifiChars(_ value: String) -> Bool {
        value.unicodeScalars.contains { scalar in
            scalar.value < 32 || scalar.value == 127 || scalar.value == 59 // ';'
        }
    }

    static func escapeWifiQrField(_ value: String) -> String {
        value
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: ",", with: "\\,")
            .replacingOccurrences(of: ":", with: "\\:")
    }

    static func isForbiddenPackFilename(_ name: String) -> Bool {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty
            || trimmed.contains("/")
            || trimmed.contains("\\")
            || trimmed.contains("..")
            || trimmed.unicodeScalars.contains(where: { $0.value == 0 })
        {
            return true
        }
        return trimmed.lowercased().hasPrefix("personal_tracks")
    }

    static func parseIsoUtc(_ value: String) -> Date? {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        let fracFmt = ISO8601DateFormatter()
        fracFmt.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fracFmt.date(from: trimmed) {
            return date
        }
        let stdFmt = ISO8601DateFormatter()
        stdFmt.formatOptions = [.withInternetDateTime]
        return stdFmt.date(from: trimmed)
    }
}

// MARK: - Ephemeral Wi-Fi Hotspot Credentials

/// Ephemeral field hotspot credentials embedded in Mission QR `w`.
public struct WifiHotspotSpec: Sendable, Equatable, Codable {
    public let ssid: String
    public let password: String
    public let security: String

    public init(ssid: String, password: String = "", security: String = "WPA2") {
        self.ssid = ssid
        self.password = password
        self.security = security
    }

    public func validate() throws {
        if ssid.isEmpty {
            throw MissionDropError.invalidWifiSsid("Wi-Fi SSID must be non-empty")
        }
        if ssid.count > 32 || ssid.utf8.count > 32 {
            throw MissionDropError.invalidWifiSsid("Wi-Fi SSID must be <= 32 characters/bytes")
        }
        if MissionDropValidation.hasDisallowedWifiChars(ssid) {
            throw MissionDropError.invalidWifiSsid("Wi-Fi SSID contains disallowed control characters or semicolon")
        }
        if MissionDropValidation.hasDisallowedWifiChars(password) {
            throw MissionDropError.invalidWifiPassword("Wi-Fi password contains disallowed control characters or semicolon")
        }
        guard MissionDropConstants.allowedWifiSecurity.contains(security) else {
            throw MissionDropError.unsupportedWifiSecurity(security)
        }
        if security == "nopass" {
            if !password.isEmpty {
                throw MissionDropError.invalidWifiPassword("Wi-Fi password must be empty when security is 'nopass'")
            }
        } else {
            let pwLen = password.count
            if pwLen != 0 && !(8...63).contains(pwLen) {
                throw MissionDropError.invalidWifiPassword("Wi-Fi password must be empty or 8..63 characters")
            }
        }
    }

    public func toCompactTuple(includeSecurity: Bool = true) throws -> [String] {
        try validate()
        if includeSecurity {
            return [ssid, password, security]
        }
        return [ssid, password]
    }

    public static func fromCompactTuple(_ raw: [String]) throws -> WifiHotspotSpec {
        guard raw.count == 2 || raw.count == 3 else {
            throw MissionDropError.invalidWifiTuple("Wi-Fi hotspot tuple `w` must have 2 or 3 elements")
        }
        let sec = raw.count == 3 ? raw[2] : "WPA2"
        let spec = WifiHotspotSpec(ssid: raw[0], password: raw[1], security: sec)
        try spec.validate()
        return spec
    }

    /// Formats a stock-camera compatible `WIFI:T:...;S:...;P:...;;` fallback QR string.
    public func formatWifiQrString() throws -> String {
        try validate()
        let secToken = security == "nopass" ? "nopass" : "WPA"
        let escSsid = MissionDropValidation.escapeWifiQrField(ssid)
        if secToken == "nopass" {
            return "WIFI:T:nopass;S:\(escSsid);;"
        }
        let escPass = MissionDropValidation.escapeWifiQrField(password)
        return "WIFI:T:\(secToken);S:\(escSsid);P:\(escPass);;"
    }
}

// MARK: - RFC 1950 Zlib + Base64URL Codec

enum MissionQrCodec {
    static func base64UrlEncode(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func base64UrlDecode(_ string: String) throws -> Data {
        var b64 = string
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        let remainder = b64.count % 4
        if remainder == 1 {
            throw MissionDropError.invalidBase64Url
        }
        if remainder > 0 {
            b64.append(String(repeating: "=", count: 4 - remainder))
        }
        guard let decoded = Data(base64Encoded: b64) else {
            throw MissionDropError.invalidBase64Url
        }
        return decoded
    }

    static func adler32(_ bytes: Data) -> UInt32 {
        let mod: UInt32 = 65521
        var a: UInt32 = 1
        var b: UInt32 = 0
        for byte in bytes {
            a = (a + UInt32(byte)) % mod
            b = (b + a) % mod
        }
        return (b << 16) | a
    }

    /// Encodes `data` into RFC 1950 zlib format using Apple's `Compression` raw deflate
    /// (with RFC 1951 stored-block fallback when unavailable or incompressible).
    static func zlibCompress(_ data: Data) -> Data {
        var out = Data()
        let checksum = adler32(data)

        #if canImport(Compression)
        if !data.isEmpty {
            let maxDst = max(data.count + 64, 128)
            var dst = [UInt8](repeating: 0, count: maxDst)
            let encodedCount = data.withUnsafeBytes { srcRaw -> Int in
                guard let srcPtr = srcRaw.bindMemory(to: UInt8.self).baseAddress else { return 0 }
                return compression_encode_buffer(
                    &dst,
                    maxDst,
                    srcPtr,
                    data.count,
                    nil,
                    COMPRESSION_ZLIB
                )
            }
            if encodedCount > 0 && encodedCount < data.count + 5 {
                // CMF=0x78 (deflate, 32K window), FLG=0x9C (default compression, FCHECK valid: 0x789C % 31 == 0)
                out.append(0x78)
                out.append(0x9C)
                out.append(contentsOf: dst[0..<encodedCount])
                appendBigEndianUInt32(checksum, to: &out)
                return out
            }
        }
        #endif

        // Stored-block RFC 1950 zlib (CMF=0x78, FLG=0x01; 0x7801 % 31 == 0)
        out.append(0x78)
        out.append(0x01)
        var offset = 0
        let total = data.count
        if total == 0 {
            out.append(0x01) // BFINAL=1, BTYPE=00
            out.append(contentsOf: [0x00, 0x00, 0xFF, 0xFF])
        } else {
            while offset < total {
                let blockLen = min(65535, total - offset)
                let isFinal = (offset + blockLen) == total
                out.append(isFinal ? 0x01 : 0x00)
                let len = UInt16(blockLen)
                let nlen = ~len
                out.append(UInt8(len & 0xFF))
                out.append(UInt8((len >> 8) & 0xFF))
                out.append(UInt8(nlen & 0xFF))
                out.append(UInt8((nlen >> 8) & 0xFF))
                out.append(data.subdata(in: offset..<(offset + blockLen)))
                offset += blockLen
            }
        }
        appendBigEndianUInt32(checksum, to: &out)
        return out
    }

    /// Decodes RFC 1950 zlib data (handles both deflated and stored RFC 1951 streams).
    static func zlibDecompress(_ compressed: Data) throws -> Data {
        guard compressed.count >= 6 else {
            throw MissionDropError.zlibError("Stream too short for RFC 1950 zlib")
        }
        let cmf = compressed[compressed.startIndex]
        let flg = compressed[compressed.startIndex + 1]
        let headerWord = (UInt16(cmf) << 8) | UInt16(flg)
        guard (cmf & 0x0F) == 8, (headerWord % 31) == 0, (flg & 0x20) == 0 else {
            throw MissionDropError.zlibError("Invalid RFC 1950 zlib header")
        }

        let payloadStart = compressed.startIndex + 2
        let trailerStart = compressed.endIndex - 4
        let rawDeflate = compressed[payloadStart..<trailerStart]
        let expectedChecksum = readBigEndianUInt32(compressed, at: trailerStart)

        let inflated: Data
        if let stored = tryDecompressStoredBlocks(Data(rawDeflate)) {
            inflated = stored
        } else {
            #if canImport(Compression)
            inflated = try inflateWithCompression(Data(rawDeflate))
            #else
            throw MissionDropError.zlibError("Compressed deflate stream requires Compression framework")
            #endif
        }

        let actualChecksum = adler32(inflated)
        guard actualChecksum == expectedChecksum else {
            throw MissionDropError.zlibError("Adler-32 checksum mismatch")
        }
        return inflated
    }

    private static func tryDecompressStoredBlocks(_ deflate: Data) -> Data? {
        var result = Data()
        var idx = 0
        let bytes = [UInt8](deflate)
        while idx < bytes.count {
            let header = bytes[idx]
            let isFinal = (header & 0x01) != 0
            let btype = (header >> 1) & 0x03
            guard btype == 0 else { return nil }
            idx += 1
            guard idx + 4 <= bytes.count else { return nil }
            let len = UInt16(bytes[idx]) | (UInt16(bytes[idx + 1]) << 8)
            let nlen = UInt16(bytes[idx + 2]) | (UInt16(bytes[idx + 3]) << 8)
            guard (len ^ nlen) == 0xFFFF else { return nil }
            idx += 4
            let count = Int(len)
            guard idx + count <= bytes.count else { return nil }
            result.append(contentsOf: bytes[idx..<(idx + count)])
            idx += count
            if isFinal {
                return idx == bytes.count ? result : nil
            }
        }
        return nil
    }

    #if canImport(Compression)
    private static func inflateWithCompression(_ rawDeflate: Data) throws -> Data {
        var dstSize = max(rawDeflate.count * 4, 1024)
        let maxAllowed = 1024 * 1024 // 1 MiB safety cap for QR payloads
        while dstSize <= maxAllowed {
            var dst = [UInt8](repeating: 0, count: dstSize)
            let decodedCount = rawDeflate.withUnsafeBytes { srcRaw -> Int in
                guard let srcPtr = srcRaw.bindMemory(to: UInt8.self).baseAddress else { return 0 }
                return compression_decode_buffer(
                    &dst,
                    dstSize,
                    srcPtr,
                    rawDeflate.count,
                    nil,
                    COMPRESSION_ZLIB
                )
            }
            if decodedCount == 0 {
                throw MissionDropError.zlibError("Failed to inflate zlib deflate payload")
            }
            if decodedCount < dstSize {
                return Data(dst[0..<decodedCount])
            }
            dstSize *= 2
        }
        throw MissionDropError.zlibError("Decompressed payload exceeds safety cap")
    }
    #endif

    private static func appendBigEndianUInt32(_ value: UInt32, to data: inout Data) {
        data.append(UInt8((value >> 24) & 0xFF))
        data.append(UInt8((value >> 16) & 0xFF))
        data.append(UInt8((value >> 8) & 0xFF))
        data.append(UInt8(value & 0xFF))
    }

    private static func readBigEndianUInt32(_ data: Data, at index: Data.Index) -> UInt32 {
        (UInt32(data[index]) << 24)
            | (UInt32(data[index + 1]) << 16)
            | (UInt32(data[index + 2]) << 8)
            | UInt32(data[index + 3])
    }
}

// MARK: - Mission QR Payload v1

/// Compact Offline Mission QR payload (`nosignalmaps://m?v=1&d=<base64url(zlib-JSON)>`,
/// legacy `terrazim://m?v=1&d=` accepted on decode).
public struct MissionQrPayload: Sendable, Equatable, Codable {
    public var iroh: String
    public var m: String?
    public var n: String?
    public var b: [Double]?
    public var g: String?
    public var p: [[Double]]?
    public var l: [String]?
    public var z: UInt8?
    public var r: String?
    public var w: [String]?
    public var s: String?
    public var t: String?

    public init(
        iroh: String = "",
        m: String? = nil,
        n: String? = nil,
        b: [Double]? = nil,
        g: String? = nil,
        p: [[Double]]? = nil,
        l: [String]? = nil,
        z: UInt8? = nil,
        r: String? = nil,
        w: [String]? = nil,
        s: String? = nil,
        t: String? = nil
    ) {
        self.iroh = iroh
        self.m = m
        self.n = n
        self.b = b
        self.g = g
        self.p = p
        self.l = l
        self.z = z
        self.r = r
        self.w = w
        self.s = s
        self.t = t
    }

    private enum CodingKeys: String, CodingKey {
        case iroh, m, n, b, g, p, l, z, r, w, s, t
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.iroh = try c.decodeIfPresent(String.self, forKey: .iroh) ?? ""
        self.m = try c.decodeIfPresent(String.self, forKey: .m)
        self.n = try c.decodeIfPresent(String.self, forKey: .n)
        self.b = try c.decodeIfPresent([Double].self, forKey: .b)
        self.g = try c.decodeIfPresent(String.self, forKey: .g)
        self.p = try c.decodeIfPresent([[Double]].self, forKey: .p)
        self.l = try c.decodeIfPresent([String].self, forKey: .l)
        self.z = try c.decodeIfPresent(UInt8.self, forKey: .z)
        self.r = try c.decodeIfPresent(String.self, forKey: .r)
        self.w = try c.decodeIfPresent([String].self, forKey: .w)
        self.s = try c.decodeIfPresent(String.self, forKey: .s)
        self.t = try c.decodeIfPresent(String.self, forKey: .t)
    }

    public var hotspotSpec: WifiHotspotSpec? {
        guard let w else { return nil }
        return try? WifiHotspotSpec.fromCompactTuple(w)
    }

    public func validateFields() throws {
        if let m {
            guard MissionDropValidation.isValidHex64(m) else {
                throw MissionDropError.invalidField("Mission manifest root `m` must be 64 hex characters")
            }
        }
        if let b {
            guard b.count == 4 else {
                throw MissionDropError.invalidField("Bounds `b` must have 4 elements [west, south, east, north]")
            }
        }
        if let p {
            for pin in p {
                guard pin.count == 4 else {
                    throw MissionDropError.invalidField("Each PACE pin in `p` must have 4 elements [role_idx, lat, lon, rings_bitmask]")
                }
                let role = pin[0]
                let lat = pin[1]
                let lon = pin[2]
                guard role >= 0, role <= 3, role.rounded() == role else {
                    throw MissionDropError.invalidField("PACE role_idx must be integer 0..3")
                }
                guard (-90.0...90.0).contains(lat), (-180.0...180.0).contains(lon) else {
                    throw MissionDropError.invalidField("PACE pin coordinates out of range")
                }
            }
        }
        if let w {
            _ = try WifiHotspotSpec.fromCompactTuple(w)
        }
    }

    public func encodeUri(enforceBudget: Bool = true) throws -> String {
        try validateFields()
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.withoutEscapingSlashes, .sortedKeys]
        let jsonData = try encoder.encode(self)
        let compressed = MissionQrCodec.zlibCompress(jsonData)
        let b64 = MissionQrCodec.base64UrlEncode(compressed)
        let uri = MissionDropConstants.qrSchemePrimary + b64
        let byteCount = uri.utf8.count
        if enforceBudget && byteCount > MissionDropConstants.maxQrUriBytes {
            throw MissionDropError.qrBudgetExceeded(actual: byteCount, limit: MissionDropConstants.maxQrUriBytes)
        }
        return uri
    }

    public func validateQrBudget() throws -> Int {
        let uri = try encodeUri(enforceBudget: true)
        return uri.utf8.count
    }

    public static func decodeUri(_ uri: String) throws -> MissionQrPayload {
        let trimmed = uri.trimmingCharacters(in: .whitespacesAndNewlines)
        let b64: String
        if trimmed.hasPrefix(MissionDropConstants.qrSchemePrimary) {
            b64 = String(trimmed.dropFirst(MissionDropConstants.qrSchemePrimary.count))
        } else if trimmed.hasPrefix(MissionDropConstants.qrSchemeLegacy) {
            b64 = String(trimmed.dropFirst(MissionDropConstants.qrSchemeLegacy.count))
        } else {
            throw MissionDropError.invalidQrScheme
        }

        let compressed = try MissionQrCodec.base64UrlDecode(b64)
        let jsonData = try MissionQrCodec.zlibDecompress(compressed)
        let payload: MissionQrPayload
        do {
            payload = try JSONDecoder().decode(MissionQrPayload.self, from: jsonData)
        } catch {
            throw MissionDropError.invalidJson(error.localizedDescription)
        }
        try payload.validateFields()
        return payload
    }
}

// MARK: - Mission Manifest v1

public struct PacePinSpec: Sendable, Equatable, Codable {
    public let roleIdx: Int
    public let lat: Double
    public let lon: Double
    public let ringsBitmask: Int
    public let label: String?

    public init(roleIdx: Int, lat: Double, lon: Double, ringsBitmask: Int, label: String? = nil) {
        self.roleIdx = roleIdx
        self.lat = lat
        self.lon = lon
        self.ringsBitmask = ringsBitmask
        self.label = label
    }

    private enum CodingKeys: String, CodingKey {
        case roleIdx = "role_idx"
        case lat
        case lon
        case ringsBitmask = "rings_bitmask"
        case label
    }
}

public struct MissionManifestAoi: Sendable, Equatable, Codable {
    public let mode: String
    public let bounds: [Double]?
    public let paceLocations: [PacePinSpec]?

    public init(mode: String, bounds: [Double]? = nil, paceLocations: [PacePinSpec]? = nil) {
        self.mode = mode
        self.bounds = bounds
        self.paceLocations = paceLocations
    }

    private enum CodingKeys: String, CodingKey {
        case mode
        case bounds
        case paceLocations = "pace_locations"
    }
}

public struct MissionManifestPack: Sendable, Equatable, Codable {
    public let filename: String
    public let layer: String
    public let format: String
    public let blake3Root: String
    public let sizeBytes: UInt64
    public let idxBlake3Root: String?
    public let idxSizeBytes: UInt64?
    public let required: Bool

    public init(
        filename: String,
        layer: String,
        format: String,
        blake3Root: String,
        sizeBytes: UInt64,
        idxBlake3Root: String? = nil,
        idxSizeBytes: UInt64? = nil,
        required: Bool = true
    ) {
        self.filename = filename
        self.layer = layer
        self.format = format
        self.blake3Root = blake3Root
        self.sizeBytes = sizeBytes
        self.idxBlake3Root = idxBlake3Root
        self.idxSizeBytes = idxSizeBytes
        self.required = required
    }

    private enum CodingKeys: String, CodingKey {
        case filename
        case layer
        case format
        case blake3Root = "blake3_root"
        case sizeBytes = "size_bytes"
        case idxBlake3Root = "idx_blake3_root"
        case idxSizeBytes = "idx_size_bytes"
        case required
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.filename = try c.decode(String.self, forKey: .filename)
        self.layer = try c.decode(String.self, forKey: .layer)
        self.format = try c.decode(String.self, forKey: .format)
        self.blake3Root = try c.decode(String.self, forKey: .blake3Root)
        self.sizeBytes = try c.decode(UInt64.self, forKey: .sizeBytes)
        self.idxBlake3Root = try c.decodeIfPresent(String.self, forKey: .idxBlake3Root)
        self.idxSizeBytes = try c.decodeIfPresent(UInt64.self, forKey: .idxSizeBytes)
        self.required = try c.decodeIfPresent(Bool.self, forKey: .required) ?? true
    }
}

/// Mission Manifest v1 (`nosignalmaps.mission-manifest.v1`, `manifest_only`, `<= 4096 B` JSON).
public struct MissionManifestV1: Sendable, Equatable, Codable {
    public let schema: String
    public let manifestVersion: Int
    public let missionName: String
    public let createdAt: String
    public let expiresAt: String?
    public let shareScope: String
    public let aoi: MissionManifestAoi
    public let packs: [MissionManifestPack]
    public let fallbackHttpUrl: String?

    public init(
        schema: String = MissionDropConstants.manifestSchema,
        manifestVersion: Int = 1,
        missionName: String,
        createdAt: String,
        expiresAt: String? = nil,
        shareScope: String = MissionDropConstants.manifestShareScope,
        aoi: MissionManifestAoi,
        packs: [MissionManifestPack],
        fallbackHttpUrl: String? = nil
    ) {
        self.schema = schema
        self.manifestVersion = manifestVersion
        self.missionName = missionName
        self.createdAt = createdAt
        self.expiresAt = expiresAt
        self.shareScope = shareScope
        self.aoi = aoi
        self.packs = packs
        self.fallbackHttpUrl = fallbackHttpUrl
    }

    private enum CodingKeys: String, CodingKey {
        case schema
        case manifestVersion = "manifest_version"
        case missionName = "mission_name"
        case createdAt = "created_at"
        case expiresAt = "expires_at"
        case shareScope = "share_scope"
        case aoi
        case packs
        case fallbackHttpUrl = "fallback_http_url"
    }

    /// Validates schema, scope, AOI, pack integrity/security rules, expiry, and `<= 4096 B` JSON cap.
    /// Returns the compact JSON byte size.
    @discardableResult
    public func validate(now: Date? = nil, checkExpiry: Bool = false) throws -> Int {
        guard schema == MissionDropConstants.manifestSchema else {
            throw MissionDropError.invalidField(
                "Unsupported manifest schema: \(schema) (expected \(MissionDropConstants.manifestSchema))"
            )
        }
        guard manifestVersion == 1 else {
            throw MissionDropError.invalidField("Unsupported manifest_version: \(manifestVersion)")
        }
        guard shareScope == MissionDropConstants.manifestShareScope else {
            throw MissionDropError.invalidField(
                "Invalid share_scope: \(shareScope) (expected \(MissionDropConstants.manifestShareScope))"
            )
        }
        guard !missionName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw MissionDropError.invalidField("mission_name must be a non-empty string")
        }
        guard MissionDropConstants.allowedAoiModes.contains(aoi.mode) else {
            throw MissionDropError.invalidField("Invalid aoi.mode: \(aoi.mode)")
        }
        if let bounds = aoi.bounds, bounds.count != 4 {
            throw MissionDropError.invalidField("aoi.bounds must have 4 elements")
        }
        if let pins = aoi.paceLocations {
            guard pins.count <= 4 else {
                throw MissionDropError.invalidField("aoi.pace_locations supports at most 4 PACE pins")
            }
            for pin in pins {
                guard (0...3).contains(pin.roleIdx) else {
                    throw MissionDropError.invalidField("Invalid PACE role_idx: \(pin.roleIdx)")
                }
                guard (-90.0...90.0).contains(pin.lat), (-180.0...180.0).contains(pin.lon) else {
                    throw MissionDropError.invalidField("PACE pin coordinates out of range: (\(pin.lat), \(pin.lon))")
                }
            }
        }
        guard !packs.isEmpty else {
            throw MissionDropError.invalidField("Mission manifest must include at least one pack")
        }
        for pack in packs {
            if MissionDropValidation.isForbiddenPackFilename(pack.filename) {
                throw MissionDropError.forbiddenPackFilename(pack.filename)
            }
            guard MissionDropConstants.allowedPackFormats.contains(pack.format) else {
                throw MissionDropError.invalidField("Unsupported pack format: \(pack.format)")
            }
            guard MissionDropValidation.isValidHex64(pack.blake3Root) else {
                throw MissionDropError.invalidField("Pack \(pack.filename) blake3_root must be 64 hex characters")
            }
            if let idxRoot = pack.idxBlake3Root, !MissionDropValidation.isValidHex64(idxRoot) {
                throw MissionDropError.invalidField("Pack \(pack.filename) idx_blake3_root must be 64 hex characters")
            }
        }

        if let expiresAt {
            guard let expiresDate = MissionDropValidation.parseIsoUtc(expiresAt) else {
                throw MissionDropError.invalidField("Invalid expires_at timestamp: \(expiresAt)")
            }
            if !createdAt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
               let createdDate = MissionDropValidation.parseIsoUtc(createdAt),
               expiresDate <= createdDate
            {
                throw MissionDropError.invalidField("Mission manifest expires_at must be after created_at")
            }
            if checkExpiry || now != nil {
                let reference = now ?? Date()
                if expiresDate < reference {
                    throw MissionDropError.expiredManifest(expiresAt)
                }
            }
        }

        let encoder = JSONEncoder()
        encoder.outputFormatting = [.withoutEscapingSlashes, .sortedKeys]
        let encoded = try encoder.encode(self)
        if encoded.count > MissionDropConstants.maxManifestBytes {
            throw MissionDropError.manifestBudgetExceeded(
                actual: encoded.count,
                limit: MissionDropConstants.maxManifestBytes
            )
        }
        return encoded.count
    }

    public static func validate(jsonData: Data, now: Date? = nil, checkExpiry: Bool = false) throws -> MissionManifestV1 {
        let manifest: MissionManifestV1
        do {
            manifest = try JSONDecoder().decode(MissionManifestV1.self, from: jsonData)
        } catch {
            throw MissionDropError.invalidJson(error.localizedDescription)
        }
        _ = try manifest.validate(now: now, checkExpiry: checkExpiry)
        // Enforce raw serialized JSON budget too (prevents whitespace/extra-field inflation).
        if jsonData.count > MissionDropConstants.maxManifestBytes {
            throw MissionDropError.manifestBudgetExceeded(
                actual: jsonData.count,
                limit: MissionDropConstants.maxManifestBytes
            )
        }
        return manifest
    }
}

// MARK: - Guided Field Transport Selector

public struct FieldTransportPlan: Sendable, Equatable, Codable {
    public let platform: String
    public let transport: String
    public let discovery: String
    public let hotspotApi: String?
    public let peerFallback: String?
    public let requiresCellSignal: Bool?
    public let requiresHotspot: Bool
    public let embedWifiTuple: Bool
    public let personalHotspotAvailable: Bool?
    public let supportsOneScanQr: Bool
    public let fallbackHttpPath: String
    public let stockCameraFallback: Bool
    public let hasCellSignal: Bool

    public init(
        platform: String,
        transport: String,
        discovery: String,
        hotspotApi: String? = nil,
        peerFallback: String? = nil,
        requiresCellSignal: Bool? = nil,
        requiresHotspot: Bool,
        embedWifiTuple: Bool,
        personalHotspotAvailable: Bool? = nil,
        supportsOneScanQr: Bool,
        fallbackHttpPath: String,
        stockCameraFallback: Bool,
        hasCellSignal: Bool
    ) {
        self.platform = platform
        self.transport = transport
        self.discovery = discovery
        self.hotspotApi = hotspotApi
        self.peerFallback = peerFallback
        self.requiresCellSignal = requiresCellSignal
        self.requiresHotspot = requiresHotspot
        self.embedWifiTuple = embedWifiTuple
        self.personalHotspotAvailable = personalHotspotAvailable
        self.supportsOneScanQr = supportsOneScanQr
        self.fallbackHttpPath = fallbackHttpPath
        self.stockCameraFallback = stockCameraFallback
        self.hasCellSignal = hasCellSignal
    }

    private enum CodingKeys: String, CodingKey {
        case platform
        case transport
        case discovery
        case hotspotApi = "hotspot_api"
        case peerFallback = "peer_fallback"
        case requiresCellSignal = "requires_cell_signal"
        case requiresHotspot = "requires_hotspot"
        case embedWifiTuple = "embed_wifi_tuple"
        case personalHotspotAvailable = "personal_hotspot_available"
        case supportsOneScanQr = "supports_one_scan_qr"
        case fallbackHttpPath = "fallback_http_path"
        case stockCameraFallback = "stock_camera_fallback"
        case hasCellSignal = "has_cell_signal"
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "platform": platform,
            "transport": transport,
            "discovery": discovery,
            "requires_hotspot": requiresHotspot,
            "embed_wifi_tuple": embedWifiTuple,
            "supports_one_scan_qr": supportsOneScanQr,
            "fallback_http_path": fallbackHttpPath,
            "stock_camera_fallback": stockCameraFallback,
            "has_cell_signal": hasCellSignal
        ]
        if let hotspotApi { dict["hotspot_api"] = hotspotApi }
        if let peerFallback { dict["peer_fallback"] = peerFallback }
        if let requiresCellSignal { dict["requires_cell_signal"] = requiresCellSignal }
        if let personalHotspotAvailable { dict["personal_hotspot_available"] = personalHotspotAvailable }
        return dict
    }
}

public enum FieldTransportSelector {
    /// Returns the canonical guided transport plan matching the Python mission_drop contract bit-for-bit.
    public static func select(
        platform: String,
        onSharedLan: Bool = false,
        hasCellSignal: Bool = false
    ) throws -> FieldTransportPlan {
        let plat = platform.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if plat == "server" || onSharedLan {
            guard plat == "server" || plat == "android" || plat == "ios" else {
                throw MissionDropError.unsupportedPlatform(platform)
            }
            return FieldTransportPlan(
                platform: plat,
                transport: "lan_direct",
                discovery: "lan_mdns",
                hotspotApi: nil,
                peerFallback: nil,
                requiresCellSignal: nil,
                requiresHotspot: false,
                embedWifiTuple: false,
                personalHotspotAvailable: nil,
                supportsOneScanQr: true,
                fallbackHttpPath: MissionDropConstants.fallbackHttpPath,
                stockCameraFallback: false,
                hasCellSignal: hasCellSignal
            )
        }
        if plat == "android" {
            return FieldTransportPlan(
                platform: "android",
                transport: "android_local_only_hotspot",
                discovery: "wifi_network_specifier",
                hotspotApi: "WifiManager.startLocalOnlyHotspot",
                peerFallback: nil,
                requiresCellSignal: false,
                requiresHotspot: true,
                embedWifiTuple: true,
                personalHotspotAvailable: nil,
                supportsOneScanQr: true,
                fallbackHttpPath: MissionDropConstants.fallbackHttpPath,
                stockCameraFallback: true,
                hasCellSignal: hasCellSignal
            )
        }
        if plat == "ios" {
            return FieldTransportPlan(
                platform: "ios",
                transport: "ios_guided_hotspot_or_multipeer",
                discovery: "multipeer_or_guided_wifi",
                hotspotApi: "NEHotspotConfigurationManager",
                peerFallback: "MultipeerConnectivity",
                requiresCellSignal: false,
                requiresHotspot: true,
                embedWifiTuple: true,
                personalHotspotAvailable: hasCellSignal,
                supportsOneScanQr: true,
                fallbackHttpPath: MissionDropConstants.fallbackHttpPath,
                stockCameraFallback: true,
                hasCellSignal: hasCellSignal
            )
        }
        throw MissionDropError.unsupportedPlatform(platform)
    }
}

// MARK: - Mobile Share Guardrails

public struct MobileShareGuardrailStatus: Sendable, Equatable, Codable {
    public let allowSeeding: Bool
    public let shouldStop: Bool
    public let reasons: [String]
    public let warnings: [String]
    public let idleSeconds: Double
    public let batteryPct: Double
    public let charging: Bool
    public let idleLimitSeconds: Double
    public let minBatteryPct: Double

    public init(
        allowSeeding: Bool,
        shouldStop: Bool,
        reasons: [String],
        warnings: [String],
        idleSeconds: Double,
        batteryPct: Double,
        charging: Bool,
        idleLimitSeconds: Double,
        minBatteryPct: Double
    ) {
        self.allowSeeding = allowSeeding
        self.shouldStop = shouldStop
        self.reasons = reasons
        self.warnings = warnings
        self.idleSeconds = idleSeconds
        self.batteryPct = batteryPct
        self.charging = charging
        self.idleLimitSeconds = idleLimitSeconds
        self.minBatteryPct = minBatteryPct
    }

    private enum CodingKeys: String, CodingKey {
        case allowSeeding = "allow_seeding"
        case shouldStop = "should_stop"
        case reasons
        case warnings
        case idleSeconds = "idle_seconds"
        case batteryPct = "battery_pct"
        case charging
        case idleLimitSeconds = "idle_limit_seconds"
        case minBatteryPct = "min_battery_pct"
    }

    public func toDictionary() -> [String: Any] {
        [
            "allow_seeding": allowSeeding,
            "should_stop": shouldStop,
            "reasons": reasons,
            "warnings": warnings,
            "idle_seconds": idleSeconds,
            "battery_pct": batteryPct,
            "charging": charging,
            "idle_limit_seconds": idleLimitSeconds,
            "min_battery_pct": minBatteryPct
        ]
    }
}

public enum MobileShareGuardrails {
    /// Enforces mobile share idle auto-stop (`600 s`) and low-battery cutoff (`< 20%`).
    public static func evaluate(
        idleSeconds: Double,
        batteryPct: Double,
        isCharging: Bool = false
    ) throws -> MobileShareGuardrailStatus {
        guard idleSeconds >= 0 else {
            throw MissionDropError.invalidField("idle_seconds must be non-negative")
        }
        guard (0.0...100.0).contains(batteryPct) else {
            throw MissionDropError.invalidField("battery_pct must be between 0 and 100")
        }

        let idleStop = idleSeconds >= MissionDropConstants.mobileIdleAutoStopSeconds
        let lowBatteryStop = !isCharging && batteryPct < MissionDropConstants.mobileMinBatteryPct

        var reasons: [String] = []
        if idleStop { reasons.append("idle_timeout_600s") }
        if lowBatteryStop { reasons.append("low_battery_under_20pct") }

        let shouldStop = idleStop || lowBatteryStop
        var warnings: [String] = []
        if isCharging && batteryPct < MissionDropConstants.mobileMinBatteryPct {
            warnings.append("low_battery_charging")
        }

        return MobileShareGuardrailStatus(
            allowSeeding: !shouldStop,
            shouldStop: shouldStop,
            reasons: reasons,
            warnings: warnings,
            idleSeconds: idleSeconds,
            batteryPct: batteryPct,
            charging: isCharging,
            idleLimitSeconds: MissionDropConstants.mobileIdleAutoStopSeconds,
            minBatteryPct: MissionDropConstants.mobileMinBatteryPct
        )
    }
}

// MARK: - Loopback Control Plane Session Guard

/// Restricts local control-plane requests to strict loopback hosts (`127.0.0.1`, `::1`, `localhost`)
/// authenticated with a per-launch 32-byte random hex bearer token using constant-time comparison.
public final class LoopbackSessionGuard: Sendable {
    public static let shared = LoopbackSessionGuard()
    public static let tokenByteLength = 32

    public let token: String

    public init(token: String = LoopbackSessionGuard.generateToken()) {
        self.token = token
    }

    public var authorizationHeaderValue: String {
        "Bearer \(token)"
    }

    public static func generateToken() -> String {
        var bytes = [UInt8](repeating: 0, count: tokenByteLength)
        #if canImport(Security)
        let status = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
        if status != errSecSuccess {
            var rng = SystemRandomNumberGenerator()
            for idx in bytes.indices {
                bytes[idx] = UInt8.random(in: 0...255, using: &rng)
            }
        }
        #else
        var rng = SystemRandomNumberGenerator()
        for idx in bytes.indices {
            bytes[idx] = UInt8.random(in: 0...255, using: &rng)
        }
        #endif
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    /// Returns `true` only for literal loopback hosts (`127.0.0.1`, `::1`, `localhost`).
    /// Rejects RFC1918 LAN/hotspot addresses (e.g. `192.168.43.1`, `10.0.0.5`) and wildcards (`0.0.0.0`).
    public static func isLoopbackHost(_ host: String) -> Bool {
        var normalized = host.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if normalized.hasPrefix("[") && normalized.hasSuffix("]") {
            normalized = String(normalized.dropFirst().dropLast())
        }
        return normalized == "127.0.0.1" || normalized == "::1" || normalized == "localhost"
    }

    /// Authorizes a control-plane request only if `remoteHost` is strictly loopback
    /// and `authorizationHeader` contains a matching `Bearer <token>` compared in constant time.
    public func authorizeControlRequest(remoteHost: String, authorizationHeader: String?) -> Bool {
        guard Self.isLoopbackHost(remoteHost) else { return false }
        guard !token.isEmpty else { return false }
        guard let rawHeader = authorizationHeader else { return false }

        let trimmed = rawHeader.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let spaceIdx = trimmed.firstIndex(of: " ") else { return false }
        let scheme = trimmed[..<spaceIdx].lowercased()
        guard scheme == "bearer" else { return false }
        let presentedToken = trimmed[trimmed.index(after: spaceIdx)...]
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !presentedToken.isEmpty else { return false }

        return Self.constantTimeEquals(presentedToken, token)
    }

    private static func constantTimeEquals(_ lhs: String, _ rhs: String) -> Bool {
        let a = Array(lhs.utf8)
        let b = Array(rhs.utf8)
        let maxLen = max(a.count, b.count)
        var diff = a.count ^ b.count
        for idx in 0..<maxLen {
            let ab = idx < a.count ? Int(a[idx]) : 0
            let bb = idx < b.count ? Int(b[idx]) : 0
            diff |= ab ^ bb
        }
        return diff == 0
    }
}
