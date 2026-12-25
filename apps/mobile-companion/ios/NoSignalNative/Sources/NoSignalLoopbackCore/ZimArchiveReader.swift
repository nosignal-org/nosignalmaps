import CZstd
import Foundation

public struct ZimEntryPayload: Sendable, Equatable {
    public let path: String
    public let mimeType: String
    public let data: Data

    public init(path: String, mimeType: String, data: Data) {
        self.path = path
        self.mimeType = mimeType
        self.data = data
    }
}

public struct ZimCatalogSummary: Sendable, Equatable, Codable {
    public let archiveId: String
    public let filename: String
    public let title: String
    public let region: String
    public let sizeBytes: UInt64
    public let bounds: [Double]?
    public let tileCount: Int?
    public let sha256: String?
    public let hasSpatialIndex: Bool
    public let tiers: [String]
    public let tierZooms: [String: [Int]]?
    public let layerKind: String?
    public let coverageUrl: String?
    public let uhdCoverageBoxes: [[Double]]?
    public let overlaysBasePacks: [String]?
    public let isUiPack: Bool
    public let storageOrigin: String?
    public let addendumOf: String?
    public let addendumSeq: UInt64?
    public let hasRouting: Bool?
    public let routingModes: [String]?

    public init(
        archiveId: String,
        filename: String,
        title: String,
        region: String,
        sizeBytes: UInt64,
        bounds: [Double]? = nil,
        tileCount: Int? = nil,
        sha256: String? = nil,
        hasSpatialIndex: Bool = false,
        tiers: [String] = [],
        tierZooms: [String: [Int]]? = nil,
        layerKind: String? = nil,
        coverageUrl: String? = nil,
        uhdCoverageBoxes: [[Double]]? = nil,
        overlaysBasePacks: [String]? = nil,
        isUiPack: Bool = false,
        storageOrigin: String? = nil,
        addendumOf: String? = nil,
        addendumSeq: UInt64? = nil,
        hasRouting: Bool? = nil,
        routingModes: [String]? = nil
    ) {
        self.archiveId = archiveId
        self.filename = filename
        self.title = title
        self.region = region
        self.sizeBytes = sizeBytes
        self.bounds = bounds
        self.tileCount = tileCount
        self.sha256 = sha256
        self.hasSpatialIndex = hasSpatialIndex
        self.tiers = tiers
        self.tierZooms = tierZooms
        self.layerKind = layerKind
        self.coverageUrl = coverageUrl
        self.uhdCoverageBoxes = uhdCoverageBoxes
        self.overlaysBasePacks = overlaysBasePacks
        self.isUiPack = isUiPack
        self.storageOrigin = storageOrigin
        self.addendumOf = addendumOf
        self.addendumSeq = addendumSeq
        self.hasRouting = hasRouting
        self.routingModes = routingModes
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "archiveId": archiveId,
            "filename": filename,
            "title": title,
            "region": region,
            "sizeBytes": sizeBytes,
            "hasSpatialIndex": hasSpatialIndex,
            "tiers": tiers,
            "isUiPack": isUiPack,
            "contentBase": "/content/\(archiveId)/"
        ]
        if let bounds { dict["bounds"] = bounds }
        if let tileCount { dict["tileCount"] = tileCount }
        if let sha256 { dict["sha256"] = sha256 }
        if let tierZooms { dict["tierZooms"] = tierZooms }
        if let layerKind { dict["layerKind"] = layerKind }
        if let coverageUrl { dict["coverageUrl"] = coverageUrl }
        if let uhdCoverageBoxes { dict["uhdCoverageBoxes"] = uhdCoverageBoxes }
        if let overlaysBasePacks, !overlaysBasePacks.isEmpty { dict["overlaysBasePacks"] = overlaysBasePacks }
        if let storageOrigin, !storageOrigin.isEmpty { dict["storageOrigin"] = storageOrigin }
        if let addendumOf, !addendumOf.isEmpty { dict["addendumOf"] = addendumOf }
        if let addendumSeq { dict["addendumSeq"] = addendumSeq }
        if let hasRouting { dict["hasRouting"] = hasRouting }
        if let routingModes, !routingModes.isEmpty { dict["routingModes"] = routingModes }
        return dict
    }
}

public protocol ZimArchiveReader: AnyObject, Sendable {
    var summary: ZimCatalogSummary { get }
    func hasEntry(path: String) -> Bool
    func readEntry(path: String) throws -> ZimEntryPayload?
    func readRawRange(offset: UInt64, length: UInt64) throws -> Data?
}

public enum ZimReaderError: Error, LocalizedError, Equatable {
    case invalidZimMagic
    case truncatedHeader
    case fileNotFound(String)
    case compressedClusterUnsupported

    public var errorDescription: String? {
        switch self {
        case .invalidZimMagic:
            return "Invalid openZIM magic header"
        case .truncatedHeader:
            return "Truncated ZIM header"
        case .fileNotFound(let p):
            return "ZIM file not found: \(p)"
        case .compressedClusterUnsupported:
            return "Compressed ZIM cluster requires Libzim.xcframework"
        }
    }
}

private struct ZimIdxDocument: Decodable {
    let schema: String?
    let zim_filename: String?
    let size_bytes: UInt64?
    let sha256: String?
    let region: String?
    let title: String?
    let bounds: [Double]?
    let tile_count: Int?
    let layer_kind: String?
    let coverage_url: String?
    let coverage_boxes: [[Double]]?
    let uhd_coverage_boxes: [[Double]]?
    let has_routing: Bool?
    let routing_modes: [String]?
    let tiers: [String: [String: [UInt64]]]?
}

public struct ZimInspectedMetadata: Sendable, Equatable {
    public let title: String?
    public let region: String?
    public let bounds: [Double]?
    public let tiers: [String]
    public let tierZooms: [String: [Int]]
    public let layerKind: String?
    public let coverageUrl: String?
    public let uhdCoverageBoxes: [[Double]]?
    public let hasRouting: Bool?
    public let routingModes: [String]?

    public init(
        title: String?,
        region: String?,
        bounds: [Double]?,
        tiers: [String],
        tierZooms: [String: [Int]],
        layerKind: String? = nil,
        coverageUrl: String? = nil,
        uhdCoverageBoxes: [[Double]]? = nil,
        hasRouting: Bool? = nil,
        routingModes: [String]? = nil
    ) {
        self.title = title
        self.region = region
        self.bounds = bounds
        self.tiers = tiers
        self.tierZooms = tierZooms
        self.layerKind = layerKind
        self.coverageUrl = coverageUrl
        self.uhdCoverageBoxes = uhdCoverageBoxes
        self.hasRouting = hasRouting
        self.routingModes = routingModes
    }
}

/// Inspects `map-config.json`, `data/trails_roads.geojson`, and known tile prefixes
/// so both `LibzimArchiveBridge` and `ZimIdxClusterFallbackReader` detect tiers/bounds
/// even when no `.zim.idx` sidecar is present.
public enum ZimMetadataInspector {
    private static let tileTierPrefixes = ["terrain-lidar", "terrain-base", "imagery", "basemap"]

    public static func inspect(
        hasEntry: (String) -> Bool,
        readEntryData: (String) -> Data?,
        knownEntryPaths: [String] = []
    ) -> ZimInspectedMetadata {
        var foundTitle: String?
        var foundRegion: String?
        var foundBounds: [Double]?
        var foundLayerKind: String?
        var foundCoverageUrl: String?
        var foundCoverageBoxes: [[Double]]?
        var foundHasRouting: Bool?
        var foundRoutingModes: [String]?
        var tierSet = Set<String>()
        var zoomMap: [String: (minZ: Int, maxZ: Int)] = [:]

        func mergeZoom(tier: String, z: Int) {
            if let existing = zoomMap[tier] {
                zoomMap[tier] = (min(existing.minZ, z), max(existing.maxZ, z))
            } else {
                zoomMap[tier] = (z, z)
            }
        }

        if hasEntry("map-config.json"),
           let cfgData = readEntryData("map-config.json"),
           let obj = try? JSONSerialization.jsonObject(with: cfgData) as? [String: Any] {
            if let t = obj["title"] as? String, !t.isEmpty { foundTitle = t }
            if let r = obj["region"] as? String, !r.isEmpty { foundRegion = r }
            if let b = obj["bounds"] as? [NSNumber], b.count == 4 {
                foundBounds = b.map(\.doubleValue)
            }
            let rawLayerType = ((obj["layerType"] as? String) ?? (obj["layer_type"] as? String))?
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let rawLayerTypeLower = (rawLayerType ?? "").lowercased()
            if rawLayerTypeLower == "terrain-uhd" || rawLayerTypeLower == "terrain_uhd" {
                foundLayerKind = "terrain-uhd"
            } else if rawLayerTypeLower == "marine-s102-uhd" || rawLayerTypeLower == "marine_s102_uhd" || rawLayerTypeLower == "s102-uhd" {
                foundLayerKind = "marine-s102-uhd"
            } else if let lk = ((obj["layerKind"] as? String)
                ?? (obj["layer_kind"] as? String)
                ?? rawLayerType)?
                .trimmingCharacters(in: .whitespacesAndNewlines),
               !lk.isEmpty {
                foundLayerKind = lk
            }
            if let cu = ((obj["coverageUrl"] as? String) ?? (obj["coverage_url"] as? String))?
                .trimmingCharacters(in: .whitespacesAndNewlines),
               !cu.isEmpty {
                foundCoverageUrl = cu
            }
            if let rawBoxes = (obj["uhdCoverageBoxes"] as? [[NSNumber]])
                ?? (obj["uhd_coverage_boxes"] as? [[NSNumber]])
                ?? (obj["coverage_boxes"] as? [[NSNumber]])
                ?? (obj["coverageBoxes"] as? [[NSNumber]])
                ?? (obj["boxes"] as? [[NSNumber]])
                ?? (obj["uhdBounds"] as? [[NSNumber]])
                ?? (obj["uhd_bounds"] as? [[NSNumber]]) {
                let parsedBoxes = rawBoxes.filter { $0.count == 4 }.map { $0.map(\.doubleValue) }
                if !parsedBoxes.isEmpty {
                    foundCoverageBoxes = parsedBoxes
                }
            } else if let singleBox = (obj["uhdBounds"] as? [NSNumber])
                ?? (obj["uhd_bounds"] as? [NSNumber]),
                singleBox.count == 4 {
                foundCoverageBoxes = [singleBox.map(\.doubleValue)]
            }
            let proj = ((obj["project"] as? String) ?? (obj["layerKind"] as? String) ?? (obj["layer_kind"] as? String) ?? "").lowercased()
            let layerKindLower = (foundLayerKind ?? "").lowercased()
            let schema = ((obj["schema"] as? String) ?? "").lowercased()
            if let hr = (obj["hasRouting"] as? Bool) ?? (obj["has_routing"] as? Bool) {
                foundHasRouting = hr
            }
            if let rawModes = (obj["routingModes"] as? [String]) ?? (obj["routing_modes"] as? [String]) {
                let cleaned = rawModes
                    .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                    .filter { !$0.isEmpty }
                if !cleaned.isEmpty {
                    foundRoutingModes = cleaned
                }
            }
            let hasS102Flag = (obj["hasS102"] as? Bool) == true
            let datums = obj["datums"] as? [String: Any]
            let hasDepthDatum = datums?["depths"] != nil
            let sources = obj["sources"] as? [String: Any]
            let isMarineS102Uhd = layerKindLower == "marine-s102-uhd"
            let isMarine = proj == "marinezim"
                || isMarineS102Uhd
                || schema.contains("marinezim")
                || hasS102Flag
                || hasDepthDatum
                || sources?["terrainS102"] != nil
            let isAddresses = proj == "addresses" || layerKindLower == "addresses"
            let isStreets = !isAddresses && (proj == "streetzim" || proj == "streets" || layerKindLower == "streets" || layerKindLower == "streetzim")
            let isRouting = proj == "routing"
                || layerKindLower == "routing"
                || (!isStreets && !isAddresses && !isMarine && !isMarineS102Uhd && foundHasRouting == true)

            if isRouting {
                if foundLayerKind == nil { foundLayerKind = "routing" }
                tierSet.insert("routing")
            }
            if isAddresses {
                if foundLayerKind == nil { foundLayerKind = "addresses" }
                tierSet.insert("addresses")
            }
            if isStreets {
                if foundLayerKind == nil { foundLayerKind = "streets" }
                tierSet.insert("streets")
                if let mn = (obj["minZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "streets", z: mn) }
                if let mx = (obj["maxZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "streets", z: mx) }
            }

            if proj == "trails" || schema.contains("trails-config") { tierSet.insert("trails") }
            if proj == "imagery" || schema.contains("imagery-config") {
                tierSet.insert("imagery")
                if let mn = (obj["minZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "imagery", z: mn) }
                if let mx = (obj["maxZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "imagery", z: mx) }
            }
            if proj == "basemap" || schema.contains("basemap-config") {
                tierSet.insert("basemap")
                if let mn = (obj["minZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "basemap", z: mn) }
                if let mx = (obj["maxZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "basemap", z: mx) }
            }

            if isMarine {
                if isMarineS102Uhd || hasS102Flag || sources?["terrainS102"] != nil {
                    tierSet.insert("marine-s102")
                    let defaultMin = isMarineS102Uhd ? 16 : 14
                    let defaultMax = isMarineS102Uhd ? 17 : 15
                    if let mn = (obj["s102MinZoom"] as? NSNumber)?.intValue ?? (isMarineS102Uhd ? nil : defaultMin) {
                        mergeZoom(tier: "marine-s102", z: mn)
                    }
                    if let mx = (obj["s102MaxZoom"] as? NSNumber)?.intValue ?? (isMarineS102Uhd ? nil : defaultMax) {
                        mergeZoom(tier: "marine-s102", z: mx)
                    }
                }
                if sources?["terrain"] != nil || (hasDepthDatum && !isMarineS102Uhd) {
                    tierSet.insert("marine-bathy")
                    let mn = (obj["minZoom"] as? NSNumber)?.intValue ?? 0
                    let mx = (obj["terrainMaxZoom"] as? NSNumber)?.intValue ?? 13
                    mergeZoom(tier: "marine-bathy", z: mn)
                    mergeZoom(tier: "marine-bathy", z: mx)
                }
                if sources?["vector"] != nil {
                    tierSet.insert("marine-enc")
                    let mn = (obj["minZoom"] as? NSNumber)?.intValue ?? 0
                    let mx = (obj["vectorMaxZoom"] as? NSNumber)?.intValue ?? 15
                    mergeZoom(tier: "marine-enc", z: mn)
                    mergeZoom(tier: "marine-enc", z: mx)
                }
            }

            if let sources {
                if sources["trails"] != nil || sources["trailsGraph"] != nil {
                    tierSet.insert("trails")
                }
                if sources["imagery"] != nil {
                    tierSet.insert("imagery")
                    if let mn = (obj["minZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "imagery", z: mn) }
                    if let mx = (obj["maxZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "imagery", z: mx) }
                }
                if sources["basemap"] != nil {
                    tierSet.insert("basemap")
                    if let mn = (obj["minZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "basemap", z: mn) }
                    if let mx = (obj["maxZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "basemap", z: mx) }
                }
                if sources["terrainBase"] != nil {
                    tierSet.insert("terrain-base")
                    if let mn = (obj["minZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "terrain-base", z: mn) }
                    if let mx = (obj["baseMaxZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "terrain-base", z: mx) }
                }
                if sources["terrainLidar"] != nil {
                    tierSet.insert("terrain-lidar")
                    if let mn = (obj["lidarMinZoom"] as? NSNumber)?.intValue
                        ?? (sources["terrainBase"] == nil ? (obj["minZoom"] as? NSNumber)?.intValue : nil) {
                        mergeZoom(tier: "terrain-lidar", z: mn)
                    }
                    if let mx = (obj["lidarMaxZoom"] as? NSNumber)?.intValue { mergeZoom(tier: "terrain-lidar", z: mx) }
                    if let uhdMx = (obj["uhdLidarMaxZoom"] as? NSNumber)?.intValue
                        ?? (obj["uhd_lidar_max_zoom"] as? NSNumber)?.intValue {
                        mergeZoom(tier: "terrain-lidar", z: uhdMx)
                    }
                    if sources["terrainBase"] == nil, let mx = (obj["maxZoom"] as? NSNumber)?.intValue {
                        mergeZoom(tier: "terrain-lidar", z: mx)
                    }
                }
            }

            let hasLidarFlag = (obj["hasLidar"] as? Bool) == true || (obj["has_lidar"] as? Bool) == true
            let tileTemplate = ((obj["tilePathTemplate"] as? String) ?? (obj["tile_path_template"] as? String) ?? "").lowercased()
            let uhdMaxZoomNum = (obj["uhdLidarMaxZoom"] as? NSNumber)?.intValue
                ?? (obj["uhd_lidar_max_zoom"] as? NSNumber)?.intValue
            let isTerrainUhd = layerKindLower == "terrain-uhd"
                || layerKindLower == "terrain_uhd"
                || (hasLidarFlag && sources?["terrainBase"] == nil && (uhdMaxZoomNum != nil || ((obj["minZoom"] as? NSNumber)?.intValue ?? 0) >= 16))
            if isTerrainUhd {
                foundLayerKind = "terrain-uhd"
                tierSet.insert("terrain-lidar")
                let mn = (obj["lidarMinZoom"] as? NSNumber)?.intValue
                    ?? (obj["minZoom"] as? NSNumber)?.intValue
                    ?? 16
                let mx = uhdMaxZoomNum
                    ?? (obj["lidarMaxZoom"] as? NSNumber)?.intValue
                    ?? (obj["maxZoom"] as? NSNumber)?.intValue
                    ?? 17
                mergeZoom(tier: "terrain-lidar", z: mn)
                mergeZoom(tier: "terrain-lidar", z: mx)
            } else if !isMarine && (hasLidarFlag || tileTemplate.contains("terrain-lidar")) {
                tierSet.insert("terrain-lidar")
                let mn = (obj["lidarMinZoom"] as? NSNumber)?.intValue ?? 14
                let mx = max(
                    (obj["lidarMaxZoom"] as? NSNumber)?.intValue ?? 15,
                    uhdMaxZoomNum ?? 15
                )
                mergeZoom(tier: "terrain-lidar", z: mn)
                mergeZoom(tier: "terrain-lidar", z: mx)
            }
        }

        if hasEntry("data/trails_roads.geojson") {
            tierSet.insert("trails")
        }
        if foundCoverageUrl == nil && hasEntry("coverage.geojson") {
            foundCoverageUrl = "coverage.geojson"
        }

        var sawMarineBathyPath = false
        var sawVectorPbfPath = false
        for rawPath in knownEntryPaths {
            let clean = rawPath.hasPrefix("/") ? String(rawPath.dropFirst()) : rawPath
            if clean == "data/trails_roads.geojson" {
                tierSet.insert("trails")
                continue
            }
            if clean.hasPrefix("terrain-s102/") {
                let parts = clean.split(separator: "/").map(String.init)
                if parts.count >= 4, let z = Int(parts[1]) {
                    tierSet.insert("marine-s102")
                    mergeZoom(tier: "marine-s102", z: z)
                }
                continue
            }
            if clean.hasPrefix("terrain/") {
                let parts = clean.split(separator: "/").map(String.init)
                if parts.count >= 4, let z = Int(parts[1]) {
                    sawMarineBathyPath = true
                    tierSet.insert("marine-bathy")
                    mergeZoom(tier: "marine-bathy", z: z)
                }
                continue
            }
            if clean.hasPrefix("tiles/") {
                let parts = clean.split(separator: "/").map(String.init)
                if parts.count >= 5 {
                    let tier = parts[1]
                    if tileTierPrefixes.contains(tier) {
                        tierSet.insert(tier)
                        if let z = Int(parts[2]) {
                            mergeZoom(tier: tier, z: z)
                        }
                    }
                } else if parts.count == 4, let z = Int(parts[1]) {
                    if clean.lowercased().hasSuffix(".pbf") {
                        sawVectorPbfPath = true
                        if sawMarineBathyPath || tierSet.contains("marine-s102") || tierSet.contains("marine-bathy") {
                            tierSet.insert("marine-enc")
                            mergeZoom(tier: "marine-enc", z: z)
                        }
                    } else {
                        // 4-segment `tiles/{z}/{x}/{y}.webp` imagery archives (e.g. standalone imagery packs)
                        tierSet.insert("imagery")
                        mergeZoom(tier: "imagery", z: z)
                    }
                }
            }
        }
        if sawVectorPbfPath && (sawMarineBathyPath || tierSet.contains("marine-s102") || tierSet.contains("marine-bathy")) {
            tierSet.insert("marine-enc")
        }

        var finalZooms: [String: [Int]] = [:]
        for (k, v) in zoomMap {
            finalZooms[k] = [v.minZ, v.maxZ]
        }

        return ZimInspectedMetadata(
            title: foundTitle,
            region: foundRegion,
            bounds: foundBounds,
            tiers: tierSet.sorted(),
            tierZooms: finalZooms,
            layerKind: foundLayerKind,
            coverageUrl: foundCoverageUrl,
            uhdCoverageBoxes: foundCoverageBoxes,
            hasRouting: foundHasRouting,
            routingModes: foundRoutingModes
        )
    }
}

/// Thread-safe LRU cache for decompressed Zstd ZIM clusters.
private final class ZimClusterCache: @unchecked Sendable {
    private let maxEntries: Int
    private let maxTotalBytes: Int
    private let lock = NSLock()
    private var entries: [Int: Data] = [:]
    private var lruOrder: [Int] = [] // oldest at index 0, newest at end
    private var totalBytes = 0

    init(maxEntries: Int = 12, maxTotalBytes: Int = 24 * 1024 * 1024) {
        self.maxEntries = maxEntries
        self.maxTotalBytes = maxTotalBytes
    }

    func get(_ clusterIndex: Int) -> Data? {
        lock.lock()
        defer { lock.unlock() }
        guard let data = entries[clusterIndex] else { return nil }
        if let idx = lruOrder.firstIndex(of: clusterIndex) {
            lruOrder.remove(at: idx)
            lruOrder.append(clusterIndex)
        }
        return data
    }

    func put(_ clusterIndex: Int, data: Data) {
        // Skip caching oversized clusters to avoid evicting hot entries or risking iOS OOM.
        guard data.count <= maxTotalBytes else { return }
        lock.lock()
        defer { lock.unlock() }
        if let existing = entries.removeValue(forKey: clusterIndex) {
            totalBytes -= existing.count
            if let idx = lruOrder.firstIndex(of: clusterIndex) {
                lruOrder.remove(at: idx)
            }
        }
        while !lruOrder.isEmpty && (entries.count >= maxEntries || totalBytes + data.count > maxTotalBytes) {
            let oldest = lruOrder.removeFirst()
            if let removed = entries.removeValue(forKey: oldest) {
                totalBytes -= removed.count
            }
        }
        entries[clusterIndex] = data
        lruOrder.append(clusterIndex)
        totalBytes += data.count
    }
}

private struct ParsedZimDirectory {
    let mimeTypes: [String]
    let urlPtrs: [UInt64]
    let clusterPtrs: [UInt64]
    let sortedClusterOffsets: [UInt64]
    let contentEndPos: UInt64
    let fileSize: UInt64
}

private enum ParsedDirEntry {
    case content(url: String, mimeIdx: UInt16, cnum: Int, bnum: Int)
    case redirect(url: String, targetIdx: Int)
    case ignored
}

/// Pure-Foundation ZIM reader supporting `.zim.idx` spatial byte-offset sidecars,
/// uncompressed (`comp=0/1`) and BSD-3-Clause Zstd (`comp=5`) openZIM 6.3 clusters
/// (both 32-bit and extended 64-bit blob offset tables), and O(log N) binary search
/// for huge archives (e.g., 600+ MB MarineZIM).
public final class ZimIdxClusterFallbackReader: ZimArchiveReader, @unchecked Sendable {
    public static let maxClusterDecompressBytes = 32 * 1024 * 1024

    public let summary: ZimCatalogSummary
    public let zimURL: URL
    private let idxTiers: [String: [String: (UInt64, UInt64)]]
    private let clusterEntries: [String: (mime: String, offset: UInt64, length: UInt64)]
    private let directory: ParsedZimDirectory?
    private let clusterCache = ZimClusterCache(maxEntries: 12, maxTotalBytes: 24 * 1024 * 1024)
    private let lock = NSLock()

    public init(zimURL: URL, idxURL: URL? = nil) throws {
        guard FileManager.default.fileExists(atPath: zimURL.path) else {
            throw ZimReaderError.fileNotFound(zimURL.path)
        }
        self.zimURL = zimURL

        let attrs = try FileManager.default.attributesOfItem(atPath: zimURL.path)
        let fileSize = (attrs[.size] as? NSNumber)?.uint64Value ?? 0

        let resolvedIdxURL = idxURL ?? URL(fileURLWithPath: zimURL.path + ".idx")
        var parsedIdx: ZimIdxDocument?
        var tierMap: [String: [String: (UInt64, UInt64)]] = [:]
        var tierZoomMap: [String: [Int]] = [:]
        if FileManager.default.fileExists(atPath: resolvedIdxURL.path) {
            let rawIdx = try Data(contentsOf: resolvedIdxURL)
            let doc = try JSONDecoder().decode(ZimIdxDocument.self, from: rawIdx)
            parsedIdx = doc
            if let rawTiers = doc.tiers {
                for (tierName, tiles) in rawTiers {
                    var mapped: [String: (UInt64, UInt64)] = [:]
                    var minZ = Int.max
                    var maxZ = Int.min
                    for (zxy, pair) in tiles where pair.count == 2 {
                        mapped[zxy] = (pair[0], pair[1])
                        if let slashIdx = zxy.firstIndex(of: "/"), let zVal = Int(zxy[..<slashIdx]) {
                            if zVal < minZ { minZ = zVal }
                            if zVal > maxZ { maxZ = zVal }
                        }
                    }
                    tierMap[tierName] = mapped
                    if minZ <= maxZ {
                        tierZoomMap[tierName] = [minZ, maxZ]
                    }
                }
            }
        }
        self.idxTiers = tierMap

        // Parse openZIM 6.3 header, MIME table, URL pointer table, and cluster table
        let parsedDir = Self.parseZimDirectory(zimURL: zimURL, fileSize: fileSize)
        self.directory = parsedDir

        // Upfront full entry scan only for modest archives; huge archives use O(log N) binary search
        var upfrontEntries: [String: (mime: String, offset: UInt64, length: UInt64)] = [:]
        var scannedPaths: [String] = []
        if let dir = parsedDir, dir.urlPtrs.count <= 20_000,
           let handle = try? FileHandle(forReadingFrom: zimURL) {
            defer { try? handle.close() }
            scannedPaths.reserveCapacity(dir.urlPtrs.count)
            var clusterOffsetsCache: [Int: [UInt64]] = [:]
            for ptr in dir.urlPtrs {
                guard let parsed = Self.readDirectoryEntry(handle: handle, ptr: ptr, fileSize: fileSize) else {
                    continue
                }
                switch parsed {
                case .content(let url, let mimeIdx, let cnum, let bnum):
                    scannedPaths.append(url)
                    if let (off, len) = Self.uncompressedBlobRange(
                        handle: handle,
                        dir: dir,
                        cnum: cnum,
                        bnum: bnum,
                        cache: &clusterOffsetsCache
                    ) {
                        let mime = Int(mimeIdx) < dir.mimeTypes.count
                            ? dir.mimeTypes[Int(mimeIdx)]
                            : Self.guessMimeType(path: url)
                        upfrontEntries[url] = (mime, off, len)
                    }
                case .redirect(let url, _):
                    scannedPaths.append(url)
                case .ignored:
                    break
                }
            }
        }
        self.clusterEntries = upfrontEntries

        let cacheRef = self.clusterCache
        let localLock = self.lock
        let hasEntryClosure: (String) -> Bool = { path in
            let clean = Self.normalizePath(path)
            if upfrontEntries[clean] != nil { return true }
            if Self.resolveIdxRange(path: clean, tiers: tierMap) != nil { return true }
            guard let dir = parsedDir else { return false }
            localLock.lock()
            defer { localLock.unlock() }
            guard let handle = try? FileHandle(forReadingFrom: zimURL) else { return false }
            defer { try? handle.close() }
            return Self.findDirectoryEntry(handle: handle, dir: dir, targetUrl: clean) != nil
        }

        let readEntryDataClosure: (String) -> Data? = { path in
            let clean = Self.normalizePath(path)
            if let entry = upfrontEntries[clean],
               entry.length > 0,
               entry.offset < fileSize,
               let handle = try? FileHandle(forReadingFrom: zimURL) {
                defer { try? handle.close() }
                try? handle.seek(toOffset: entry.offset)
                return try? handle.read(upToCount: Int(min(entry.length, fileSize - entry.offset)))
            }
            guard let dir = parsedDir else { return nil }
            localLock.lock()
            defer { localLock.unlock() }
            return try? Self.readViaDirectory(
                zimURL: zimURL,
                dir: dir,
                targetUrl: clean,
                clusterCache: cacheRef
            )?.data
        }

        // For huge archives, probe known prefixes in O(log N) so tiers are still detected without scanning 300K entries
        if scannedPaths.isEmpty, let dir = parsedDir,
           let handle = try? FileHandle(forReadingFrom: zimURL) {
            defer { try? handle.close() }
            for prefix in [
                "terrain-s102/14/",
                "terrain-s102/15/",
                "terrain-s102/16/",
                "terrain-s102/17/",
                "terrain-s102/",
                "terrain/",
                "tiles/",
                "data/trails_roads.geojson"
            ] {
                if let sample = Self.findFirstUrlWithPrefix(handle: handle, dir: dir, prefix: prefix) {
                    scannedPaths.append(sample)
                }
            }
        }

        let inspected = ZimMetadataInspector.inspect(
            hasEntry: hasEntryClosure,
            readEntryData: readEntryDataClosure,
            knownEntryPaths: scannedPaths
        )

        let filename = zimURL.lastPathComponent
        let stem = zimURL.deletingPathExtension().lastPathComponent
        var tierSetMerged = Set(tierMap.keys).union(inspected.tiers)
        var mergedTierZooms = inspected.tierZooms
        for (k, v) in tierZoomMap {
            mergedTierZooms[k] = v
            if k == "terrain-s102" {
                tierSetMerged.insert("marine-s102")
                if mergedTierZooms["marine-s102"] == nil {
                    mergedTierZooms["marine-s102"] = v
                }
            } else if k == "terrain" && (parsedIdx?.layer_kind?.lowercased().contains("marine") == true || filename.lowercased().contains("marine")) {
                tierSetMerged.insert("marine-bathy")
                if mergedTierZooms["marine-bathy"] == nil {
                    mergedTierZooms["marine-bathy"] = v
                }
            }
        }
        let mergedTiers = Array(tierSetMerged).sorted()
        let idxCoverageBoxes: [[Double]]? = {
            guard let raw = parsedIdx?.uhd_coverage_boxes ?? parsedIdx?.coverage_boxes else { return nil }
            let valid = raw.filter { $0.count == 4 }
            return valid.isEmpty ? nil : valid
        }()
        let inferredLayerKind: String? = {
            if let lk = parsedIdx?.layer_kind ?? inspected.layerKind {
                return lk
            }
            let lowerName = filename.lowercased()
            if lowerName.hasPrefix("nosignal_routing") || lowerName.hasPrefix("routing_") || lowerName.contains("_routing_") {
                return "routing"
            }
            if lowerName.hasPrefix("nosignal_addresses")
                || lowerName.hasPrefix("addresses_")
                || lowerName.hasPrefix("overture_addresses")
                || lowerName.contains("_addresses_")
            {
                return "addresses"
            }
            if (tierSetMerged.contains("streets") && !tierSetMerged.contains("terrain-base"))
                || lowerName.hasPrefix("nosignal_streets")
                || lowerName.hasPrefix("streetzim")
                || lowerName.hasPrefix("osm-")
                || lowerName.contains("_streets_")
            {
                return "streets"
            }
            return nil
        }()
        self.summary = ZimCatalogSummary(
            archiveId: stem,
            filename: filename,
            title: parsedIdx?.title ?? inspected.title ?? stem,
            region: parsedIdx?.region ?? inspected.region ?? stem,
            sizeBytes: fileSize,
            bounds: parsedIdx?.bounds ?? inspected.bounds,
            tileCount: parsedIdx?.tile_count,
            sha256: parsedIdx?.sha256,
            hasSpatialIndex: !tierMap.isEmpty,
            tiers: mergedTiers,
            tierZooms: mergedTierZooms.isEmpty ? nil : mergedTierZooms,
            layerKind: inferredLayerKind,
            coverageUrl: parsedIdx?.coverage_url ?? inspected.coverageUrl,
            uhdCoverageBoxes: idxCoverageBoxes ?? inspected.uhdCoverageBoxes,
            hasRouting: inspected.hasRouting ?? parsedIdx?.has_routing,
            routingModes: inspected.routingModes ?? parsedIdx?.routing_modes
        )
    }

    public func hasEntry(path: String) -> Bool {
        let clean = Self.normalizePath(path)
        if clusterEntries[clean] != nil {
            return true
        }
        if Self.resolveIdxRange(path: clean, tiers: idxTiers) != nil {
            return true
        }
        guard let dir = directory else { return false }
        lock.lock()
        defer { lock.unlock() }
        guard let handle = try? FileHandle(forReadingFrom: zimURL) else { return false }
        defer { try? handle.close() }
        return Self.findDirectoryEntry(handle: handle, dir: dir, targetUrl: clean) != nil
    }

    public func readEntry(path: String) throws -> ZimEntryPayload? {
        let clean = Self.normalizePath(path)
        if let entry = clusterEntries[clean] {
            guard let data = try readRawRange(offset: entry.offset, length: entry.length) else {
                return nil
            }
            return ZimEntryPayload(path: clean, mimeType: entry.mime, data: data)
        }
        if let dir = directory {
            lock.lock()
            var found = try Self.readViaDirectory(
                zimURL: zimURL,
                dir: dir,
                targetUrl: clean,
                clusterCache: clusterCache
            )
            if found == nil {
                for alt in Self.tilePathAliases(clean) {
                    if let hit = try Self.readViaDirectory(
                        zimURL: zimURL,
                        dir: dir,
                        targetUrl: alt,
                        clusterCache: clusterCache
                    ) {
                        found = hit
                        break
                    }
                }
            }
            lock.unlock()
            if let found {
                return found
            }
        }
        if let (offset, length) = Self.resolveIdxRange(path: clean, tiers: idxTiers) {
            guard let data = try readRawRange(offset: offset, length: length) else {
                return nil
            }
            return ZimEntryPayload(path: clean, mimeType: Self.guessMimeType(path: clean), data: data)
        }
        return nil
    }

    /// Reads the raw compressed+header size in bytes of the cluster containing `path` (diagnostic helper).
    public func clusterStats(for path: String) -> (compression: UInt8, extended: Bool, compressedBytes: UInt64, decompressedBytes: Int)? {
        let clean = Self.normalizePath(path)
        guard let dir = directory else { return nil }
        lock.lock()
        defer { lock.unlock() }
        guard let handle = try? FileHandle(forReadingFrom: zimURL) else { return nil }
        defer { try? handle.close() }
        guard let resolved = Self.resolveContentEntry(handle: handle, dir: dir, targetUrl: clean) else { return nil }
        guard resolved.cnum >= 0, resolved.cnum < dir.clusterPtrs.count else { return nil }
        let cpos = dir.clusterPtrs[resolved.cnum]
        let cend = Self.clusterEndOffset(cpos: cpos, dir: dir)
        guard cend > cpos + 1 else { return nil }
        try? handle.seek(toOffset: cpos)
        guard let hdr = try? handle.read(upToCount: 1), let info = hdr.first else { return nil }
        let comp = info & 0x0F
        let ext = (info & 0x10) != 0
        let compBytes = cend - cpos - 1
        var decBytes = Int(compBytes)
        if comp == 5 {
            if let cached = clusterCache.get(resolved.cnum) {
                decBytes = cached.count
            } else if let dec = try? Self.decompressZstdCluster(handle: handle, payloadOffset: cpos + 1, payloadLength: compBytes) {
                clusterCache.put(resolved.cnum, data: dec)
                decBytes = dec.count
            }
        }
        return (comp, ext, compBytes, decBytes)
    }

    public func readRawRange(offset: UInt64, length: UInt64) throws -> Data? {
        guard length > 0, offset < summary.sizeBytes else {
            return nil
        }
        let clampedLen = min(length, summary.sizeBytes - offset)
        lock.lock()
        defer { lock.unlock() }
        let handle = try FileHandle(forReadingFrom: zimURL)
        defer { try? handle.close() }
        try handle.seek(toOffset: offset)
        return try handle.read(upToCount: Int(clampedLen))
    }

    private static func normalizePath(_ path: String) -> String {
        var s = path
        while s.hasPrefix("/") {
            s.removeFirst()
        }
        return s.isEmpty ? "index.html" : s
    }

    private static func tilePathAliases(_ clean: String) -> [String] {
        var alts: [String] = []
        if clean.hasPrefix("tiles/terrain-uhd/") {
            alts.append("tiles/terrain-lidar/" + clean.dropFirst("tiles/terrain-uhd/".count))
            return alts
        }
        if clean.hasPrefix("tiles/terrain-lidar/") {
            alts.append("tiles/terrain-uhd/" + clean.dropFirst("tiles/terrain-lidar/".count))
            return alts
        }
        let parts = clean.split(separator: "/").map(String.init)
        if parts.count == 5, parts[0] == "tiles", parts[1] == "streets" {
            let z = parts[2], x = parts[3], yRaw = parts[4]
            let lower = yRaw.lowercased()
            if lower.hasSuffix(".pbf") {
                let stem = String(yRaw.dropLast(4))
                alts.append("tiles/\(z)/\(x)/\(yRaw)")
                alts.append("tiles/\(z)/\(x)/\(stem).mvt")
                alts.append("tiles/streets/\(z)/\(x)/\(stem).mvt")
            } else if lower.hasSuffix(".mvt") {
                let stem = String(yRaw.dropLast(4))
                alts.append("tiles/\(z)/\(x)/\(yRaw)")
                alts.append("tiles/\(z)/\(x)/\(stem).pbf")
                alts.append("tiles/streets/\(z)/\(x)/\(stem).pbf")
            }
        } else if parts.count == 4, parts[0] == "tiles", Int(parts[1]) != nil {
            let z = parts[1], x = parts[2], yRaw = parts[3]
            let lower = yRaw.lowercased()
            if lower.hasSuffix(".pbf") {
                let stem = String(yRaw.dropLast(4))
                alts.append("tiles/streets/\(z)/\(x)/\(yRaw)")
                alts.append("tiles/\(z)/\(x)/\(stem).mvt")
                alts.append("tiles/streets/\(z)/\(x)/\(stem).mvt")
            } else if lower.hasSuffix(".mvt") {
                let stem = String(yRaw.dropLast(4))
                alts.append("tiles/streets/\(z)/\(x)/\(yRaw)")
                alts.append("tiles/\(z)/\(x)/\(stem).pbf")
                alts.append("tiles/streets/\(z)/\(x)/\(stem).pbf")
            }
        }
        return alts
    }

    private static func resolveIdxRange(
        path: String,
        tiers: [String: [String: (UInt64, UInt64)]]
    ) -> (UInt64, UInt64)? {
        // Match tiles/<tier>/<z>/<x>/<y>.<ext>, tiles/<z>/<x>/<y>.<ext>,
        // land-tiles/<z>/<x>/<y>.pbf, terrain-s102/<z>/<x>/<y>.webp, or terrain/<z>/<x>/<y>.webp
        let parts = path.split(separator: "/").map(String.init)
        if parts.count == 5, parts[0] == "tiles" {
            let tier = parts[1]
            let z = parts[2]
            let x = parts[3]
            let yRaw = parts[4]
            let y = yRaw.split(separator: ".").first.map(String.init) ?? yRaw
            let key = "\(z)/\(x)/\(y)"
            if let hit = tiers[tier]?[key] {
                return hit
            }
            switch tier {
            case "terrain-uhd":
                return tiers["terrain-lidar"]?[key]
            case "terrain-lidar":
                return tiers["terrain-uhd"]?[key]
            case "streets":
                return tiers["streetzim"]?[key]
            case "streetzim":
                return tiers["streets"]?[key]
            case "marine-s102", "marine-s102-uhd":
                return tiers["terrain-s102"]?[key] ?? tiers["marine-s102"]?[key]
            case "marine-bathy":
                return tiers["terrain"]?[key]
            default:
                return nil
            }
        }
        if parts.count == 4, parts[0] == "tiles", Int(parts[1]) != nil {
            let z = parts[1]
            let x = parts[2]
            let yRaw = parts[3]
            let y = yRaw.split(separator: ".").first.map(String.init) ?? yRaw
            let key = "\(z)/\(x)/\(y)"
            let lowerY = yRaw.lowercased()
            if lowerY.hasSuffix(".pbf") || lowerY.hasSuffix(".mvt") {
                return tiers["streets"]?[key]
                    ?? tiers["streetzim"]?[key]
                    ?? tiers["marine-enc"]?[key]
                    ?? tiers["imagery"]?[key]
            }
            return tiers["imagery"]?[key]
        }
        if parts.count == 4, parts[0] == "terrain-s102", Int(parts[1]) != nil {
            let z = parts[1]
            let x = parts[2]
            let yRaw = parts[3]
            let y = yRaw.split(separator: ".").first.map(String.init) ?? yRaw
            return tiers["terrain-s102"]?["\(z)/\(x)/\(y)"]
        }
        if parts.count == 4, parts[0] == "terrain", Int(parts[1]) != nil {
            let z = parts[1]
            let x = parts[2]
            let yRaw = parts[3]
            let y = yRaw.split(separator: ".").first.map(String.init) ?? yRaw
            return tiers["terrain"]?["\(z)/\(x)/\(y)"] ?? tiers["marine-bathy"]?["\(z)/\(x)/\(y)"]
        }
        if parts.count == 4, parts[0] == "land-tiles" {
            let z = parts[1]
            let x = parts[2]
            let yRaw = parts[3]
            let y = yRaw.split(separator: ".").first.map(String.init) ?? yRaw
            return tiers["land-tiles"]?["\(z)/\(x)/\(y)"]
        }
        return nil
    }

    public static func guessMimeType(path: String) -> String {
        let lower = path.lowercased()
        if lower.hasSuffix(".html") || lower.hasSuffix(".htm") { return "text/html; charset=utf-8" }
        if lower.hasSuffix(".js") || lower.hasSuffix(".mjs") { return "application/javascript; charset=utf-8" }
        if lower.hasSuffix(".css") { return "text/css; charset=utf-8" }
        if lower.hasSuffix(".json") || lower.hasSuffix(".geojson") { return "application/json; charset=utf-8" }
        if lower.hasSuffix(".webp") { return "image/webp" }
        if lower.hasSuffix(".png") { return "image/png" }
        if lower.hasSuffix(".jpg") || lower.hasSuffix(".jpeg") { return "image/jpeg" }
        if lower.hasSuffix(".pbf") || lower.hasSuffix(".mvt") { return "application/x-protobuf" }
        if lower.hasSuffix(".svg") { return "image/svg+xml" }
        if lower.hasSuffix(".woff2") { return "font/woff2" }
        return "application/octet-stream"
    }

    private static func parseZimDirectory(zimURL: URL, fileSize: UInt64) -> ParsedZimDirectory? {
        guard fileSize >= 80, let handle = try? FileHandle(forReadingFrom: zimURL) else { return nil }
        defer { try? handle.close() }
        guard let hdr = try? handle.read(upToCount: 80), hdr.count == 80 else { return nil }
        let magic = readUInt32LE(hdr, 0)
        guard magic == 0x044D_495A else { return nil } // "ZIM\x04"

        let entryCount = Int(readUInt32LE(hdr, 24))
        let clusterCount = Int(readUInt32LE(hdr, 28))
        let urlPtrPos = readUInt64LE(hdr, 32)
        let clusterPtrPos = readUInt64LE(hdr, 48)
        let mimeListPos = readUInt64LE(hdr, 56)
        let checksumPos = readUInt64LE(hdr, 72)
        let contentEndPos = (checksumPos > 80 && checksumPos <= fileSize) ? checksumPos : fileSize

        // Read MIME table (null-terminated strings ending with empty string)
        var mimeTypes: [String] = []
        if mimeListPos < urlPtrPos && mimeListPos < fileSize {
            try? handle.seek(toOffset: mimeListPos)
            let mimeLen = Int(min(65536, urlPtrPos - mimeListPos))
            if let mimeData = try? handle.read(upToCount: mimeLen) {
                var idx = 0
                while idx < mimeData.count {
                    guard let nul = mimeData[idx...].firstIndex(of: 0) else { break }
                    if nul == idx { break }
                    let s = String(data: mimeData[idx..<nul], encoding: .utf8) ?? "application/octet-stream"
                    mimeTypes.append(s)
                    idx = nul + 1
                }
            }
        }

        // Read URL pointer table
        var urlPtrs: [UInt64] = []
        if entryCount > 0 && urlPtrPos + UInt64(entryCount) * 8 <= fileSize {
            try? handle.seek(toOffset: urlPtrPos)
            if let data = try? handle.read(upToCount: entryCount * 8), data.count == entryCount * 8 {
                urlPtrs.reserveCapacity(entryCount)
                data.withUnsafeBytes { raw in
                    let base = raw.bindMemory(to: UInt64.self)
                    for i in 0..<entryCount {
                        urlPtrs.append(UInt64(littleEndian: base[i]))
                    }
                }
            }
        }

        // Read Cluster pointer table
        var clusterPtrs: [UInt64] = []
        if clusterCount > 0 && clusterPtrPos + UInt64(clusterCount) * 8 <= fileSize {
            try? handle.seek(toOffset: clusterPtrPos)
            if let data = try? handle.read(upToCount: clusterCount * 8), data.count == clusterCount * 8 {
                clusterPtrs.reserveCapacity(clusterCount)
                data.withUnsafeBytes { raw in
                    let base = raw.bindMemory(to: UInt64.self)
                    for i in 0..<clusterCount {
                        clusterPtrs.append(UInt64(littleEndian: base[i]))
                    }
                }
            }
        }

        let sortedClusterOffsets = clusterPtrs.sorted()
        return ParsedZimDirectory(
            mimeTypes: mimeTypes,
            urlPtrs: urlPtrs,
            clusterPtrs: clusterPtrs,
            sortedClusterOffsets: sortedClusterOffsets,
            contentEndPos: contentEndPos,
            fileSize: fileSize
        )
    }

    private static func readRawDirectoryKey(
        handle: FileHandle,
        ptr: UInt64,
        fileSize: UInt64
    ) -> (ns: UInt8, url: String)? {
        guard ptr + 12 <= fileSize else { return nil }
        try? handle.seek(toOffset: ptr)
        guard let chunk = try? handle.read(upToCount: 512), chunk.count >= 12 else { return nil }
        let mimeIdx = readUInt16LE(chunk, 0)
        let ns = chunk[3]
        if mimeIdx == 0xFFFF {
            return (ns, readCStr(chunk, start: 12))
        } else if mimeIdx == 0xFFFE || mimeIdx == 0xFFFD {
            return (ns, readCStr(chunk, start: 12))
        } else if chunk.count >= 16 {
            return (ns, readCStr(chunk, start: 16))
        }
        return nil
    }

    private static func readDirectoryEntry(
        handle: FileHandle,
        ptr: UInt64,
        fileSize: UInt64
    ) -> ParsedDirEntry? {
        guard ptr + 12 <= fileSize else { return nil }
        try? handle.seek(toOffset: ptr)
        guard let chunk = try? handle.read(upToCount: 512), chunk.count >= 12 else { return nil }
        let mimeIdx = readUInt16LE(chunk, 0)
        let ns = chunk[3]
        if mimeIdx == 0xFFFF {
            let targetIdx = Int(readUInt32LE(chunk, 8))
            let url = readCStr(chunk, start: 12)
            return ns == UInt8(ascii: "C") ? .redirect(url: url, targetIdx: targetIdx) : .ignored
        } else if mimeIdx == 0xFFFE || mimeIdx == 0xFFFD {
            return .ignored
        } else if chunk.count >= 16 {
            let cnum = Int(readUInt32LE(chunk, 8))
            let bnum = Int(readUInt32LE(chunk, 12))
            let url = readCStr(chunk, start: 16)
            return ns == UInt8(ascii: "C") ? .content(url: url, mimeIdx: mimeIdx, cnum: cnum, bnum: bnum) : .ignored
        }
        return nil
    }

    /// O(log N) binary search over openZIM URL pointer table (`(namespace, url)` lexicographical order).
    private static func findDirectoryEntry(
        handle: FileHandle,
        dir: ParsedZimDirectory,
        targetUrl: String
    ) -> ParsedDirEntry? {
        let targetNs = UInt8(ascii: "C")
        var lo = 0
        var hi = dir.urlPtrs.count - 1
        while lo <= hi {
            let mid = (lo + hi) >> 1
            let ptr = dir.urlPtrs[mid]
            guard let key = readRawDirectoryKey(handle: handle, ptr: ptr, fileSize: dir.fileSize) else {
                return nil
            }
            if key.ns < targetNs || (key.ns == targetNs && key.url < targetUrl) {
                lo = mid + 1
            } else if key.ns > targetNs || key.url > targetUrl {
                hi = mid - 1
            } else {
                return readDirectoryEntry(handle: handle, ptr: ptr, fileSize: dir.fileSize)
            }
        }
        return nil
    }

    private static func findFirstUrlWithPrefix(
        handle: FileHandle,
        dir: ParsedZimDirectory,
        prefix: String
    ) -> String? {
        let targetNs = UInt8(ascii: "C")
        var lo = 0
        var hi = dir.urlPtrs.count
        while lo < hi {
            let mid = (lo + hi) >> 1
            guard let key = readRawDirectoryKey(handle: handle, ptr: dir.urlPtrs[mid], fileSize: dir.fileSize) else {
                return nil
            }
            if key.ns < targetNs || (key.ns == targetNs && key.url < prefix) {
                lo = mid + 1
            } else {
                hi = mid
            }
        }
        guard lo < dir.urlPtrs.count,
              let key = readRawDirectoryKey(handle: handle, ptr: dir.urlPtrs[lo], fileSize: dir.fileSize),
              key.ns == targetNs,
              key.url.hasPrefix(prefix) else {
            return nil
        }
        return key.url
    }

    private static func resolveContentEntry(
        handle: FileHandle,
        dir: ParsedZimDirectory,
        targetUrl: String
    ) -> (mimeIdx: UInt16, cnum: Int, bnum: Int)? {
        guard let initial = findDirectoryEntry(handle: handle, dir: dir, targetUrl: targetUrl) else {
            return nil
        }
        var current = initial
        var hops = 0
        while case .redirect(_, let targetIdx) = current, hops < 8 {
            guard targetIdx >= 0, targetIdx < dir.urlPtrs.count,
                  let next = readDirectoryEntry(handle: handle, ptr: dir.urlPtrs[targetIdx], fileSize: dir.fileSize) else {
                return nil
            }
            current = next
            hops += 1
        }
        if case .content(_, let mimeIdx, let cnum, let bnum) = current {
            return (mimeIdx, cnum, bnum)
        }
        return nil
    }

    private static func clusterEndOffset(cpos: UInt64, dir: ParsedZimDirectory) -> UInt64 {
        // Binary search sortedClusterOffsets for the first offset strictly greater than cpos
        let arr = dir.sortedClusterOffsets
        var lo = 0
        var hi = arr.count
        while lo < hi {
            let mid = (lo + hi) >> 1
            if arr[mid] <= cpos {
                lo = mid + 1
            } else {
                hi = mid
            }
        }
        let next = lo < arr.count ? arr[lo] : dir.contentEndPos
        return min(next, dir.fileSize)
    }

    private static func uncompressedBlobRange(
        handle: FileHandle,
        dir: ParsedZimDirectory,
        cnum: Int,
        bnum: Int,
        cache: inout [Int: [UInt64]]
    ) -> (UInt64, UInt64)? {
        guard cnum >= 0 && cnum < dir.clusterPtrs.count else { return nil }
        let cpos = dir.clusterPtrs[cnum]
        let offsets: [UInt64]
        if let cached = cache[cnum] {
            offsets = cached
        } else {
            guard cpos + 9 < dir.fileSize else { return nil }
            try? handle.seek(toOffset: cpos)
            guard let head = try? handle.read(upToCount: 9), head.count >= 5 else { return nil }
            let info = head[0]
            let comp = info & 0x0F
            guard comp == 0 || comp == 1 else {
                cache[cnum] = []
                return nil
            }
            let ext = (info & 0x10) != 0
            let esz = ext ? 8 : 4
            let firstOff = ext ? readUInt64LE(head, 1) : UInt64(readUInt32LE(head, 1))
            let count = Int(firstOff / UInt64(esz))
            guard count >= 2 else {
                cache[cnum] = []
                return nil
            }
            try? handle.seek(toOffset: cpos + 1)
            guard let tableData = try? handle.read(upToCount: count * esz), tableData.count == count * esz else {
                return nil
            }
            var parsed: [UInt64] = []
            parsed.reserveCapacity(count)
            for i in 0..<count {
                parsed.append(ext ? readUInt64LE(tableData, i * 8) : UInt64(readUInt32LE(tableData, i * 4)))
            }
            cache[cnum] = parsed
            offsets = parsed
        }
        guard bnum >= 0 && bnum + 1 < offsets.count else { return nil }
        let off = cpos + 1 + offsets[bnum]
        let len = offsets[bnum + 1] &- offsets[bnum]
        guard len > 0, off + len <= dir.fileSize else { return nil }
        return (off, len)
    }

    private static func decompressZstdCluster(
        handle: FileHandle,
        payloadOffset: UInt64,
        payloadLength: UInt64
    ) throws -> Data {
        guard payloadLength > 0, payloadLength <= UInt64(maxClusterDecompressBytes) else {
            throw ZimReaderError.compressedClusterUnsupported
        }
        try handle.seek(toOffset: payloadOffset)
        guard let compressed = try handle.read(upToCount: Int(payloadLength)), compressed.count == Int(payloadLength) else {
            throw ZimReaderError.truncatedHeader
        }
        var outPtr: UnsafeMutablePointer<UInt8>?
        var outSize = 0
        let rc = compressed.withUnsafeBytes { raw -> Int32 in
            guard let base = raw.baseAddress else { return -1 }
            return nsm_zstd_decompress_bounded(base, compressed.count, maxClusterDecompressBytes, &outPtr, &outSize)
        }
        guard rc == 0, let buf = outPtr else {
            throw ZimReaderError.compressedClusterUnsupported
        }
        defer { nsm_zstd_free(buf) }
        return Data(bytes: buf, count: outSize)
    }

    private static func extractBlobFromClusterData(_ clusterData: Data, extended: Bool, bnum: Int) -> Data? {
        let esz = extended ? 8 : 4
        guard clusterData.count >= esz * 2 else { return nil }
        let firstOff = extended ? readUInt64LE(clusterData, 0) : UInt64(readUInt32LE(clusterData, 0))
        guard firstOff >= UInt64(esz * 2), firstOff <= UInt64(clusterData.count) else { return nil }
        let count = Int(firstOff / UInt64(esz))
        guard bnum >= 0, bnum + 1 < count else { return nil }
        let start = extended ? readUInt64LE(clusterData, bnum * 8) : UInt64(readUInt32LE(clusterData, bnum * 4))
        let end = extended ? readUInt64LE(clusterData, (bnum + 1) * 8) : UInt64(readUInt32LE(clusterData, (bnum + 1) * 4))
        guard end >= start, end <= UInt64(clusterData.count) else { return nil }
        let s = Int(start)
        let e = Int(end)
        return clusterData.subdata(in: s..<e)
    }

    private static func readViaDirectory(
        zimURL: URL,
        dir: ParsedZimDirectory,
        targetUrl: String,
        clusterCache: ZimClusterCache
    ) throws -> ZimEntryPayload? {
        guard let handle = try? FileHandle(forReadingFrom: zimURL) else { return nil }
        defer { try? handle.close() }
        guard let entry = resolveContentEntry(handle: handle, dir: dir, targetUrl: targetUrl) else {
            return nil
        }
        guard entry.cnum >= 0, entry.cnum < dir.clusterPtrs.count else { return nil }
        let cpos = dir.clusterPtrs[entry.cnum]
        guard cpos + 1 < dir.fileSize else { return nil }
        try handle.seek(toOffset: cpos)
        guard let head = try handle.read(upToCount: 9), head.count >= 5 else { return nil }
        let info = head[0]
        let comp = info & 0x0F
        let ext = (info & 0x10) != 0
        let mime = entry.mimeIdx < dir.mimeTypes.count
            ? dir.mimeTypes[Int(entry.mimeIdx)]
            : guessMimeType(path: targetUrl)

        if comp == 0 || comp == 1 {
            var tmpCache: [Int: [UInt64]] = [:]
            guard let (off, len) = uncompressedBlobRange(
                handle: handle,
                dir: dir,
                cnum: entry.cnum,
                bnum: entry.bnum,
                cache: &tmpCache
            ) else {
                return nil
            }
            try handle.seek(toOffset: off)
            guard let data = try handle.read(upToCount: Int(len)) else { return nil }
            return ZimEntryPayload(path: targetUrl, mimeType: mime, data: data)
        }

        if comp == 5 {
            let decoded: Data
            if let cached = clusterCache.get(entry.cnum) {
                decoded = cached
            } else {
                let cend = clusterEndOffset(cpos: cpos, dir: dir)
                guard cend > cpos + 1 else { return nil }
                decoded = try decompressZstdCluster(handle: handle, payloadOffset: cpos + 1, payloadLength: cend - cpos - 1)
                clusterCache.put(entry.cnum, data: decoded)
            }
            guard let blob = extractBlobFromClusterData(decoded, extended: ext, bnum: entry.bnum) else {
                return nil
            }
            return ZimEntryPayload(path: targetUrl, mimeType: mime, data: blob)
        }

        throw ZimReaderError.compressedClusterUnsupported
    }

    private static func readUInt16LE(_ data: Data, _ offset: Int) -> UInt16 {
        UInt16(data[offset]) | (UInt16(data[offset + 1]) << 8)
    }

    private static func readUInt32LE(_ data: Data, _ offset: Int) -> UInt32 {
        UInt32(data[offset])
            | (UInt32(data[offset + 1]) << 8)
            | (UInt32(data[offset + 2]) << 16)
            | (UInt32(data[offset + 3]) << 24)
    }

    private static func readUInt64LE(_ data: Data, _ offset: Int) -> UInt64 {
        var val: UInt64 = 0
        for i in 0..<8 {
            val |= UInt64(data[offset + i]) << (UInt64(i) * 8)
        }
        return val
    }

    private static func readCStr(_ data: Data, start: Int) -> String {
        guard start < data.count else { return "" }
        if let nul = data[start...].firstIndex(of: 0) {
            return String(data: data[start..<nul], encoding: .utf8) ?? ""
        }
        return String(data: data[start...], encoding: .utf8) ?? ""
    }
}
