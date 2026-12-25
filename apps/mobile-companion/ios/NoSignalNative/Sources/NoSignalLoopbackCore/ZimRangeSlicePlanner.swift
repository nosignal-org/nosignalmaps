import Foundation

public struct SlicePaceRing: Sendable, Equatable, Codable {
    public let id: String
    public let radiusMi: Double
    public let minZoom: Int
    public let maxZoom: Int

    public init(id: String, radiusMi: Double, minZoom: Int, maxZoom: Int) {
        self.id = id
        self.radiusMi = radiusMi
        self.minZoom = minZoom
        self.maxZoom = maxZoom
    }
}

public struct AreaSliceSpec: Sendable, Equatable, Codable {
    public let paceCenterLon: Double?
    public let paceCenterLat: Double?
    public let paceRings: [SlicePaceRing]
    public let polygon: [[Double]]?
    public let bbox: [Double]?
    public let allowedTiers: [String]?

    public init(
        paceCenterLon: Double? = nil,
        paceCenterLat: Double? = nil,
        paceRings: [SlicePaceRing] = [],
        polygon: [[Double]]? = nil,
        bbox: [Double]? = nil,
        allowedTiers: [String]? = nil
    ) {
        self.paceCenterLon = paceCenterLon
        self.paceCenterLat = paceCenterLat
        self.paceRings = paceRings
        self.polygon = polygon
        self.bbox = bbox
        self.allowedTiers = allowedTiers
    }
}

public struct PlannedSliceTile: Sendable, Equatable {
    public let tier: String
    public let z: Int
    public let x: Int
    public let y: Int
    public let offset: UInt64
    public let length: UInt64

    public init(tier: String, z: Int, x: Int, y: Int, offset: UInt64, length: UInt64) {
        self.tier = tier
        self.z = z
        self.x = x
        self.y = y
        self.offset = offset
        self.length = length
    }
}

public struct CoalescedByteSpan: Sendable, Equatable {
    public let start: UInt64
    public let endInclusive: UInt64
    public let tiles: [PlannedSliceTile]

    public var byteLength: UInt64 {
        endInclusive >= start ? (endInclusive - start + 1) : 0
    }

    public init(start: UInt64, endInclusive: UInt64, tiles: [PlannedSliceTile]) {
        self.start = start
        self.endInclusive = endInclusive
        self.tiles = tiles
    }
}

public struct ZimIdxHeaderInfo: Sendable, Equatable {
    public let zimFilename: String?
    public let title: String?
    public let region: String?
    public let sizeBytes: UInt64?
    public let bounds: [Double]?
    public let tileCount: Int?
    public let layerKind: String?
    public let uhdCoverageBoxes: [[Double]]?

    public init(
        zimFilename: String? = nil,
        title: String? = nil,
        region: String? = nil,
        sizeBytes: UInt64? = nil,
        bounds: [Double]? = nil,
        tileCount: Int? = nil,
        layerKind: String? = nil,
        uhdCoverageBoxes: [[Double]]? = nil
    ) {
        self.zimFilename = zimFilename
        self.title = title
        self.region = region
        self.sizeBytes = sizeBytes
        self.bounds = bounds
        self.tileCount = tileCount
        self.layerKind = layerKind
        self.uhdCoverageBoxes = uhdCoverageBoxes
    }
}

public struct ZimSlicePlan: Sendable, Equatable {
    public let header: ZimIdxHeaderInfo
    public let totalArchiveTiles: Int
    public let selectedTileCount: Int
    public let selectedTileBytes: UInt64
    public let coalescedTransferBytes: UInt64
    public let tightBounds: [Double]?
    public let spans: [CoalescedByteSpan]

    public init(
        header: ZimIdxHeaderInfo,
        totalArchiveTiles: Int,
        selectedTileCount: Int,
        selectedTileBytes: UInt64,
        coalescedTransferBytes: UInt64,
        tightBounds: [Double]?,
        spans: [CoalescedByteSpan]
    ) {
        self.header = header
        self.totalArchiveTiles = totalArchiveTiles
        self.selectedTileCount = selectedTileCount
        self.selectedTileBytes = selectedTileBytes
        self.coalescedTransferBytes = coalescedTransferBytes
        self.tightBounds = tightBounds
        self.spans = spans
    }

    public var savingsPct: Double {
        guard let total = header.sizeBytes, total > 0, coalescedTransferBytes < total else {
            return 0
        }
        return (1.0 - Double(coalescedTransferBytes) / Double(total)) * 100.0
    }
}

/// Memory-safe streaming `.zim.idx` spatial slice planner.
/// Scans multi-hundred-MB `.zim.idx` JSON files in 256 KiB chunks so iOS never loads
/// the full index AST into RAM, selects only tiles matching PACE ring zoom-tiers and/or
/// custom Polygon / bbox geometry, and coalesces adjacent tile byte offsets into HTTP
/// `Range` spans (<= 4 MiB, max 64 KiB gap).
public enum ZimRangeSlicePlanner {
    public static let defaultMaxGapBytes: UInt64 = 65_536
    public static let defaultMaxSpanBytes: UInt64 = 4_194_304
    private static let streamChunkSize: Int = 262_144

    public static func tileBounds(z: Int, x: Int, y: Int) -> (w: Double, s: Double, e: Double, n: Double) {
        let nTiles = pow(2.0, Double(max(0, z)))
        let w = (Double(x) / nTiles) * 360.0 - 180.0
        let e = (Double(x + 1) / nTiles) * 360.0 - 180.0
        let latRadNorth = atan(sinh(Double.pi * (1.0 - 2.0 * Double(y) / nTiles)))
        let latRadSouth = atan(sinh(Double.pi * (1.0 - 2.0 * Double(y + 1) / nTiles)))
        let n = latRadNorth * 180.0 / Double.pi
        let s = latRadSouth * 180.0 / Double.pi
        return (w, s, e, n)
    }

    public static func haversineMiles(lon1: Double, lat1: Double, lon2: Double, lat2: Double) -> Double {
        let r = 3958.7613
        let dLat = (lat2 - lat1) * Double.pi / 180.0
        let dLon = (lon2 - lon1) * Double.pi / 180.0
        let phi1 = lat1 * Double.pi / 180.0
        let phi2 = lat2 * Double.pi / 180.0
        let sinLat = sin(dLat / 2.0)
        let sinLon = sin(dLon / 2.0)
        let a = sinLat * sinLat + cos(phi1) * cos(phi2) * sinLon * sinLon
        let clamped = min(1.0, max(0.0, a))
        return 2.0 * r * atan2(sqrt(clamped), sqrt(1.0 - clamped))
    }

    public static func minDistanceMilesToTile(
        lon: Double,
        lat: Double,
        tile: (w: Double, s: Double, e: Double, n: Double)
    ) -> Double {
        let clampedLon = min(tile.e, max(tile.w, lon))
        let clampedLat = min(tile.n, max(tile.s, lat))
        return haversineMiles(lon1: lon, lat1: lat, lon2: clampedLon, lat2: clampedLat)
    }

    public static func pointInPolygon(lon: Double, lat: Double, polygon: [[Double]]) -> Bool {
        guard polygon.count >= 3 else { return false }
        var inside = false
        var j = polygon.count - 1
        for i in 0..<polygon.count {
            let pi = polygon[i]
            let pj = polygon[j]
            if pi.count >= 2 && pj.count >= 2 {
                let xi = pi[0], yi = pi[1]
                let xj = pj[0], yj = pj[1]
                let intersects = ((yi > lat) != (yj > lat)) &&
                    (lon < (xj - xi) * (lat - yi) / ((yj - yi) == 0 ? 1e-12 : (yj - yi)) + xi)
                if intersects {
                    inside.toggle()
                }
            }
            j = i
        }
        return inside
    }

    public static func tileMatchesSpec(z: Int, x: Int, y: Int, spec: AreaSliceSpec) -> Bool {
        let tb = tileBounds(z: z, x: x, y: y)
        return tileMatchesSpec(z: z, tile: tb, spec: spec, polyBbox: computePolygonBbox(spec.polygon))
    }

    private static func requestedBbox(for spec: AreaSliceSpec) -> [Double]? {
        var w = Double.infinity
        var s = Double.infinity
        var e = -Double.infinity
        var n = -Double.infinity
        var hasArea = false

        if let cLon = spec.paceCenterLon, let cLat = spec.paceCenterLat, !spec.paceRings.isEmpty {
            let maxR = max(0.25, spec.paceRings.map(\.radiusMi).max() ?? 0)
            let dLat = maxR / 69.047
            let cosLat = max(0.1, cos(cLat * Double.pi / 180.0))
            let dLon = maxR / (69.047 * cosLat)
            w = min(w, max(-180.0, cLon - dLon))
            e = max(e, min(180.0, cLon + dLon))
            s = min(s, max(-85.0, cLat - dLat))
            n = max(n, min(85.0, cLat + dLat))
            hasArea = true
        }

        if let pb = computePolygonBbox(spec.polygon) {
            w = min(w, max(-180.0, pb.w))
            e = max(e, min(180.0, pb.e))
            s = min(s, max(-85.0, pb.s))
            n = max(n, min(85.0, pb.n))
            hasArea = true
        }

        if hasArea && w < e && s < n {
            return [w, s, e, n]
        }
        if let bbox = spec.bbox, bbox.count == 4, bbox[0] < bbox[2], bbox[1] < bbox[3] {
            return bbox
        }
        return nil
    }

    private static func computePolygonBbox(_ polygon: [[Double]]?) -> (w: Double, s: Double, e: Double, n: Double)? {
        guard let polygon, polygon.count >= 3 else { return nil }
        var w = Double.infinity
        var s = Double.infinity
        var e = -Double.infinity
        var n = -Double.infinity
        var valid = 0
        for pt in polygon where pt.count >= 2 {
            w = min(w, pt[0])
            e = max(e, pt[0])
            s = min(s, pt[1])
            n = max(n, pt[1])
            valid += 1
        }
        return valid >= 3 ? (w, s, e, n) : nil
    }

    private static func tileMatchesSpec(
        z: Int,
        tile tb: (w: Double, s: Double, e: Double, n: Double),
        spec: AreaSliceSpec,
        polyBbox: (w: Double, s: Double, e: Double, n: Double)?
    ) -> Bool {
        let hasPace = spec.paceCenterLon != nil && spec.paceCenterLat != nil && !spec.paceRings.isEmpty
        let hasPoly = polyBbox != nil && (spec.polygon?.count ?? 0) >= 3

        var paceMatched = false
        if hasPace, let cLon = spec.paceCenterLon, let cLat = spec.paceCenterLat {
            let minRingZoom = spec.paceRings.map(\.minZoom).min() ?? 0
            let maxRingZoom = spec.paceRings.map(\.maxZoom).max() ?? 20
            let maxRadiusMi = spec.paceRings.map(\.radiusMi).max() ?? 0
            let distMi = minDistanceMilesToTile(lon: cLon, lat: cLat, tile: tb)
            if z < minRingZoom {
                paceMatched = distMi <= maxRadiusMi
            } else if let matchingRadius = spec.paceRings.filter({ $0.maxZoom >= z }).map(\.radiusMi).max() {
                paceMatched = distMi <= matchingRadius
            } else if z == maxRingZoom + 1, let innerRadius = spec.paceRings.map(\.radiusMi).min() {
                paceMatched = distMi <= innerRadius
            }
        }

        var polyMatched = false
        if hasPoly, let pb = polyBbox, let poly = spec.polygon {
            if !(tb.e < pb.w || tb.w > pb.e || tb.n < pb.s || tb.s > pb.n) {
                let cLon = (tb.w + tb.e) / 2.0
                let cLat = (tb.s + tb.n) / 2.0
                if pointInPolygon(lon: cLon, lat: cLat, polygon: poly) ||
                    pointInPolygon(lon: tb.w, lat: tb.s, polygon: poly) ||
                    pointInPolygon(lon: tb.e, lat: tb.s, polygon: poly) ||
                    pointInPolygon(lon: tb.e, lat: tb.n, polygon: poly) ||
                    pointInPolygon(lon: tb.w, lat: tb.n, polygon: poly) {
                    polyMatched = true
                } else {
                    for pt in poly where pt.count >= 2 {
                        if pt[0] >= tb.w && pt[0] <= tb.e && pt[1] >= tb.s && pt[1] <= tb.n {
                            polyMatched = true
                            break
                        }
                    }
                }
            }
        }

        if hasPace || hasPoly {
            return paceMatched || polyMatched
        }

        if let bbox = spec.bbox, bbox.count == 4 {
            return !(tb.e < bbox[0] || tb.w > bbox[2] || tb.n < bbox[1] || tb.s > bbox[3])
        }
        return true
    }

    public static func coalesceTiles(
        _ tiles: [PlannedSliceTile],
        maxGapBytes: UInt64 = defaultMaxGapBytes,
        maxSpanBytes: UInt64 = defaultMaxSpanBytes
    ) -> [CoalescedByteSpan] {
        guard !tiles.isEmpty else { return [] }
        let sorted = tiles.sorted {
            if $0.offset != $1.offset { return $0.offset < $1.offset }
            return $0.length < $1.length
        }

        var spans: [CoalescedByteSpan] = []
        var curStart = sorted[0].offset
        var curEnd = sorted[0].offset &+ max(1, sorted[0].length) &- 1
        var curTiles: [PlannedSliceTile] = [sorted[0]]

        for tile in sorted.dropFirst() where tile.length > 0 {
            let tStart = tile.offset
            let tEnd = tile.offset &+ tile.length &- 1
            let gap = tStart > curEnd ? (tStart - curEnd - 1) : 0
            let mergedEnd = max(curEnd, tEnd)
            let mergedLen = mergedEnd >= curStart ? (mergedEnd - curStart + 1) : UInt64.max
            if gap <= maxGapBytes && mergedLen <= maxSpanBytes {
                curEnd = mergedEnd
                curTiles.append(tile)
            } else {
                spans.append(CoalescedByteSpan(start: curStart, endInclusive: curEnd, tiles: curTiles))
                curStart = tStart
                curEnd = tEnd
                curTiles = [tile]
            }
        }
        spans.append(CoalescedByteSpan(start: curStart, endInclusive: curEnd, tiles: curTiles))
        return spans
    }

    /// Streams `idxFileURL` in 256 KiB chunks and returns the compact coalesced slice plan.
    public static func planSlice(
        idxFileURL: URL,
        spec: AreaSliceSpec,
        maxGapBytes: UInt64 = defaultMaxGapBytes,
        maxSpanBytes: UInt64 = defaultMaxSpanBytes
    ) throws -> ZimSlicePlan {
        let handle = try FileHandle(forReadingFrom: idxFileURL)
        defer { try? handle.close() }

        // 1. Parse header metadata from first 8 KiB prefix
        let prefixData = (try handle.read(upToCount: 8192)) ?? Data()
        let headerText = String(decoding: prefixData, as: UTF8.self)
        let header = parseHeaderPrefix(headerText)

        // 2. Rewind and stream byte-by-byte through `"tiers": { "<tier>": { "z/x/y": [off, len], ... } }`
        try handle.seek(toOffset: 0)

        let allowedSet: Set<String>? = spec.allowedTiers.map { Set($0) }
        let polyBbox = computePolygonBbox(spec.polygon)

        var totalArchiveTiles = 0
        var selectedTiles: [PlannedSliceTile] = []
        var selectedTileBytes: UInt64 = 0
        var minW = Double.infinity
        var minS = Double.infinity
        var maxE = -Double.infinity
        var maxN = -Double.infinity
        var detailMinW = Double.infinity
        var detailMinS = Double.infinity
        var detailMaxE = -Double.infinity
        var detailMaxN = -Double.infinity
        var hasDetailBounds = false

        // Incremental JSON scanner state
        enum ScanPhase {
            case seekingTiersKey
            case seekingTiersOpenBrace
            case insideTiersSeekingTierName
            case seekingTierOpenBrace
            case insideTierEntries
            case done
        }

        var phase: ScanPhase = .seekingTiersKey
        var currentTier = ""
        var tierAllowed = true
        var buffer = Data()
        buffer.reserveCapacity(streamChunkSize + 1024)

        let quoteByte: UInt8 = 0x22       // "
        let backslashByte: UInt8 = 0x5C   // \
        let openBraceByte: UInt8 = 0x7B   // {
        let closeBraceByte: UInt8 = 0x7D  // }
        let colonByte: UInt8 = 0x3A       // :
        let openBracketByte: UInt8 = 0x5B // [
        let closeBracketByte: UInt8 = 0x5D // ]
        let commaByte: UInt8 = 0x2C       // ,
        let tiersToken = Array("\"tiers\"".utf8)

        func isWS(_ b: UInt8) -> Bool {
            b == 0x20 || b == 0x09 || b == 0x0A || b == 0x0D
        }

        func readQuotedString(in bytes: [UInt8], from idx: Int, limit: Int) -> (String, Int)? {
            guard idx < limit, bytes[idx] == quoteByte else { return nil }
            var i = idx + 1
            var out: [UInt8] = []
            while i < limit {
                let b = bytes[i]
                if b == backslashByte {
                    guard i + 1 < limit else { return nil }
                    out.append(bytes[i + 1])
                    i += 2
                    continue
                }
                if b == quoteByte {
                    return (String(decoding: out, as: UTF8.self), i + 1)
                }
                out.append(b)
                i += 1
            }
            return nil
        }

        func skipWS(in bytes: [UInt8], from idx: Int, limit: Int) -> Int {
            var i = idx
            while i < limit && isWS(bytes[i]) { i += 1 }
            return i
        }

        func readUInt64(in bytes: [UInt8], from idx: Int, limit: Int) -> (UInt64, Int)? {
            var i = skipWS(in: bytes, from: idx, limit: limit)
            guard i < limit, bytes[i] >= 0x30 && bytes[i] <= 0x39 else { return nil }
            var val: UInt64 = 0
            while i < limit {
                let b = bytes[i]
                if b >= 0x30 && b <= 0x39 {
                    val = val &* 10 &+ UInt64(b - 0x30)
                    i += 1
                } else {
                    break
                }
            }
            return (val, i)
        }

        func parseZxy(_ key: String) -> (Int, Int, Int)? {
            let parts = key.split(separator: "/")
            guard parts.count == 3,
                  let z = Int(parts[0]),
                  let x = Int(parts[1]),
                  let y = Int(parts[2]),
                  z >= 0, z <= 22, x >= 0, y >= 0 else {
                return nil
            }
            return (z, x, y)
        }

        while phase != .done {
            let chunk = try handle.read(upToCount: streamChunkSize) ?? Data()
            let isEOF = chunk.isEmpty
            if !isEOF {
                buffer.append(chunk)
            }
            if buffer.isEmpty {
                break
            }

            let bytes = [UInt8](buffer)
            let count = bytes.count
            // Keep a small tail margin until EOF so tokens split across chunk boundaries wait for next chunk
            let safeLimit = isEOF ? count : max(0, count - 128)
            var pos = 0

            while pos < safeLimit && phase != .done {
                switch phase {
                case .seekingTiersKey:
                    if pos + tiersToken.count <= count {
                        var matched = true
                        for k in 0..<tiersToken.count {
                            if bytes[pos + k] != tiersToken[k] {
                                matched = false
                                break
                            }
                        }
                        if matched {
                            pos += tiersToken.count
                            phase = .seekingTiersOpenBrace
                            continue
                        }
                    }
                    pos += 1

                case .seekingTiersOpenBrace:
                    let i = skipWS(in: bytes, from: pos, limit: count)
                    if i >= count {
                        if isEOF { phase = .done }
                        break
                    }
                    if bytes[i] == colonByte || isWS(bytes[i]) {
                        pos = i + 1
                    } else if bytes[i] == openBraceByte {
                        pos = i + 1
                        phase = .insideTiersSeekingTierName
                    } else {
                        pos = i + 1
                    }

                case .insideTiersSeekingTierName:
                    let i = skipWS(in: bytes, from: pos, limit: safeLimit)
                    if i >= safeLimit {
                        pos = i
                        if isEOF { phase = .done }
                        break
                    }
                    let b = bytes[i]
                    if b == commaByte {
                        pos = i + 1
                    } else if b == closeBraceByte {
                        pos = i + 1
                        phase = .done
                    } else if b == quoteByte {
                        guard let (tierName, afterStr) = readQuotedString(in: bytes, from: i, limit: count) else {
                            pos = i
                            if isEOF { phase = .done }
                            break
                        }
                        currentTier = tierName
                        tierAllowed = allowedSet == nil || allowedSet!.contains(tierName)
                        pos = afterStr
                        phase = .seekingTierOpenBrace
                    } else {
                        pos = i + 1
                    }

                case .seekingTierOpenBrace:
                    let i = skipWS(in: bytes, from: pos, limit: count)
                    if i >= count {
                        if isEOF { phase = .done }
                        break
                    }
                    if bytes[i] == openBraceByte {
                        pos = i + 1
                        phase = .insideTierEntries
                    } else {
                        pos = i + 1
                    }

                case .insideTierEntries:
                    let i = skipWS(in: bytes, from: pos, limit: safeLimit)
                    if i >= safeLimit {
                        pos = i
                        if isEOF { phase = .done }
                        break
                    }
                    let b = bytes[i]
                    if b == commaByte {
                        pos = i + 1
                        continue
                    }
                    if b == closeBraceByte {
                        pos = i + 1
                        phase = .insideTiersSeekingTierName
                        continue
                    }
                    if b == quoteByte {
                        guard let (key, afterKey) = readQuotedString(in: bytes, from: i, limit: count) else {
                            pos = i
                            if isEOF { phase = .done }
                            break
                        }
                        var cur = skipWS(in: bytes, from: afterKey, limit: count)
                        guard cur < count, bytes[cur] == colonByte else {
                            pos = i
                            if isEOF { phase = .done }
                            break
                        }
                        cur = skipWS(in: bytes, from: cur + 1, limit: count)
                        guard cur < count, bytes[cur] == openBracketByte else {
                            pos = i
                            if isEOF { phase = .done }
                            break
                        }
                        guard let (off, afterOff) = readUInt64(in: bytes, from: cur + 1, limit: count) else {
                            pos = i
                            if isEOF { phase = .done }
                            break
                        }
                        cur = skipWS(in: bytes, from: afterOff, limit: count)
                        guard cur < count, bytes[cur] == commaByte else {
                            pos = i
                            if isEOF { phase = .done }
                            break
                        }
                        guard let (len, afterLen) = readUInt64(in: bytes, from: cur + 1, limit: count) else {
                            pos = i
                            if isEOF { phase = .done }
                            break
                        }
                        cur = skipWS(in: bytes, from: afterLen, limit: count)
                        guard cur < count, bytes[cur] == closeBracketByte else {
                            pos = i
                            if isEOF { phase = .done }
                            break
                        }

                        pos = cur + 1
                        totalArchiveTiles += 1
                        if tierAllowed, len > 0, let (z, x, y) = parseZxy(key) {
                            let tb = tileBounds(z: z, x: x, y: y)
                            if tileMatchesSpec(z: z, tile: tb, spec: spec, polyBbox: polyBbox) {
                                selectedTiles.append(
                                    PlannedSliceTile(tier: currentTier, z: z, x: x, y: y, offset: off, length: len)
                                )
                                selectedTileBytes &+= len
                                minW = min(minW, tb.w)
                                minS = min(minS, tb.s)
                                maxE = max(maxE, tb.e)
                                maxN = max(maxN, tb.n)
                                if z >= 8 {
                                    detailMinW = min(detailMinW, tb.w)
                                    detailMinS = min(detailMinS, tb.s)
                                    detailMaxE = max(detailMaxE, tb.e)
                                    detailMaxN = max(detailMaxN, tb.n)
                                    hasDetailBounds = true
                                }
                            }
                        }
                    } else {
                        pos = i + 1
                    }

                case .done:
                    break
                }
            }

            if pos > 0 {
                if pos >= count {
                    buffer.removeAll(keepingCapacity: true)
                } else {
                    buffer = Data(bytes[pos..<count])
                }
            } else if isEOF {
                break
            }
        }

        let spans = coalesceTiles(selectedTiles, maxGapBytes: maxGapBytes, maxSpanBytes: maxSpanBytes)
        let transferBytes = spans.reduce(UInt64(0)) { $0 &+ $1.byteLength }
        let reqBox = requestedBbox(for: spec)
        let detailBounds: [Double]? = hasDetailBounds ? [detailMinW, detailMinS, detailMaxE, detailMaxN] : nil
        let allBounds: [Double]? = selectedTiles.isEmpty ? nil : [minW, minS, maxE, maxN]
        let tightBounds: [Double]? = {
            if selectedTiles.isEmpty { return nil }
            let raw = detailBounds ?? reqBox ?? allBounds
            guard let base = raw else { return nil }
            if let r = reqBox {
                let cw = max(base[0], r[0])
                let cs = max(base[1], r[1])
                let ce = min(base[2], r[2])
                let cn = min(base[3], r[3])
                if cw < ce && cs < cn {
                    return [cw, cs, ce, cn]
                }
                return r
            }
            return base
        }()

        return ZimSlicePlan(
            header: header,
            totalArchiveTiles: totalArchiveTiles,
            selectedTileCount: selectedTiles.count,
            selectedTileBytes: selectedTileBytes,
            coalescedTransferBytes: transferBytes,
            tightBounds: tightBounds,
            spans: spans
        )
    }

    private static func parseHeaderPrefix(_ prefix: String) -> ZimIdxHeaderInfo {
        let headSlice: String
        if let tiersRange = prefix.range(of: "\"tiers\"") {
            headSlice = String(prefix[..<tiersRange.lowerBound])
        } else {
            headSlice = prefix
        }

        func stringField(_ key: String) -> String? {
            let pattern = "\"\(key)\"\\s*:\\s*\"((?:\\\\.|[^\"])*)\""
            guard let regex = try? NSRegularExpression(pattern: pattern),
                  let m = regex.firstMatch(in: headSlice, range: NSRange(headSlice.startIndex..., in: headSlice)),
                  let r = Range(m.range(at: 1), in: headSlice) else {
                return nil
            }
            return String(headSlice[r])
                .replacingOccurrences(of: "\\\"", with: "\"")
                .replacingOccurrences(of: "\\\\", with: "\\")
        }

        func uint64Field(_ key: String) -> UInt64? {
            let pattern = "\"\(key)\"\\s*:\\s*(\\d+)"
            guard let regex = try? NSRegularExpression(pattern: pattern),
                  let m = regex.firstMatch(in: headSlice, range: NSRange(headSlice.startIndex..., in: headSlice)),
                  let r = Range(m.range(at: 1), in: headSlice) else {
                return nil
            }
            return UInt64(headSlice[r])
        }

        var bounds: [Double]?
        if let regex = try? NSRegularExpression(pattern: "\"bounds\"\\s*:\\s*\\[([^\\]]+)\\]"),
           let m = regex.firstMatch(in: headSlice, range: NSRange(headSlice.startIndex..., in: headSlice)),
           let r = Range(m.range(at: 1), in: headSlice) {
            let nums = headSlice[r]
                .split(separator: ",")
                .compactMap { Double($0.trimmingCharacters(in: .whitespacesAndNewlines)) }
            if nums.count == 4 {
                bounds = nums
            }
        }

        var uhdBoxes: [[Double]]?
        if let regex = try? NSRegularExpression(pattern: "\"(?:uhd_coverage_boxes|coverage_boxes)\"\\s*:\\s*\\[(\\[.*?\\])\\]"),
           let m = regex.firstMatch(in: headSlice, range: NSRange(headSlice.startIndex..., in: headSlice)),
           let r = Range(m.range(at: 1), in: headSlice) {
            let wrapped = "[\(headSlice[r])]"
            if let data = wrapped.data(using: .utf8),
               let arr = try? JSONSerialization.jsonObject(with: data) as? [[NSNumber]] {
                let valid = arr.filter { $0.count == 4 }.map { $0.map(\.doubleValue) }
                if !valid.isEmpty { uhdBoxes = valid }
            }
        }

        return ZimIdxHeaderInfo(
            zimFilename: stringField("zim_filename"),
            title: stringField("title"),
            region: stringField("region"),
            sizeBytes: uint64Field("size_bytes"),
            bounds: bounds,
            tileCount: uint64Field("tile_count").map { Int($0) },
            layerKind: stringField("layer_kind") ?? stringField("layerKind"),
            uhdCoverageBoxes: uhdBoxes
        )
    }
}
