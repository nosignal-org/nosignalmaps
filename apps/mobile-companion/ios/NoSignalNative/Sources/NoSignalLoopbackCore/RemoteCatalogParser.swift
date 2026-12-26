import Foundation

public struct RemoteCatalogPack: Sendable, Equatable, Codable {
    public let filename: String
    public let url: String
    public let idxUrl: String?
    public let sizeBytes: UInt64?
    public let region: String
    public let title: String
    public let project: String
    public let bounds: [Double]?
    public let tileCount: Int?
    public let tiers: [String]?
    public let blake3Root: String?
    public let layerKind: String?
    public let hasRouting: Bool?
    public let routingModes: [String]?
    public let tierZooms: [String: [Int]]?
    public let uhdCoverageBoxes: [[Double]]?
    public let overlaysBasePacks: [String]?
    public let r2Key: String?
    public let sliceable: Bool?

    public init(
        filename: String,
        url: String,
        idxUrl: String? = nil,
        sizeBytes: UInt64? = nil,
        region: String,
        title: String,
        project: String,
        bounds: [Double]? = nil,
        tileCount: Int? = nil,
        tiers: [String]? = nil,
        blake3Root: String? = nil,
        layerKind: String? = nil,
        hasRouting: Bool? = nil,
        routingModes: [String]? = nil,
        tierZooms: [String: [Int]]? = nil,
        uhdCoverageBoxes: [[Double]]? = nil,
        overlaysBasePacks: [String]? = nil,
        r2Key: String? = nil,
        sliceable: Bool? = nil
    ) {
        self.filename = filename
        self.url = url
        self.idxUrl = idxUrl
        self.sizeBytes = sizeBytes
        self.region = region
        self.title = title
        self.project = project
        self.bounds = bounds
        self.tileCount = tileCount
        self.tiers = tiers
        self.blake3Root = blake3Root
        self.layerKind = layerKind
        self.hasRouting = hasRouting
        self.routingModes = routingModes
        self.tierZooms = tierZooms
        self.uhdCoverageBoxes = uhdCoverageBoxes
        self.overlaysBasePacks = overlaysBasePacks
        self.r2Key = r2Key
        self.sliceable = sliceable
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "filename": filename,
            "url": url,
            "region": region,
            "title": title,
            "project": project
        ]
        if let idxUrl { dict["idxUrl"] = idxUrl }
        if let sizeBytes { dict["sizeBytes"] = sizeBytes }
        if let bounds { dict["bounds"] = bounds }
        if let tileCount { dict["tileCount"] = tileCount }
        if let tiers { dict["tiers"] = tiers }
        if let blake3Root { dict["blake3Root"] = blake3Root }
        if let layerKind { dict["layerKind"] = layerKind }
        if let hasRouting { dict["hasRouting"] = hasRouting }
        if let routingModes { dict["routingModes"] = routingModes }
        if let tierZooms { dict["tierZooms"] = tierZooms }
        if let uhdCoverageBoxes { dict["uhdCoverageBoxes"] = uhdCoverageBoxes }
        if let overlaysBasePacks { dict["overlaysBasePacks"] = overlaysBasePacks }
        if let r2Key { dict["r2Key"] = r2Key }
        if let sliceable { dict["sliceable"] = sliceable }
        return dict
    }
}

public enum RemoteCatalogParser {
    /// Normalizes a user-supplied base URL string by trimming whitespace and trailing slashes.
    public static func normalizeBaseURL(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while s.hasSuffix("/") {
            s.removeLast()
        }
        return s
    }

    private static func classifyProjectToken(_ raw: String?) -> String? {
        guard let raw else { return nil }
        let t = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !t.isEmpty else { return nil }

        if t == "terrain-uhd" || t == "terrain_uhd" { return "terrain" }
        if t == "marine-uhd" || t == "marine_uhd" || t == "marine-s102-uhd" || t == "marine_s102_uhd" || t == "s102-uhd" || t == "s102_uhd" {
            return "marinezim"
        }
        if t == "basemap" || t == "world_base" || t == "world-base" { return "basemap" }
        if t == "viewer" || t == "ui" || t == "ui_pack" || t == "ui-pack" || t == "apps" { return "viewer" }
        if t == "knowledge" || t == "wiki" || t == "kiwix" { return "knowledge" }
        if t == "routing" || t == "routing-szci" || t == "routing_szci" || t == "szci-routing" || t == "szci_routing" || t == "szci" || t.hasPrefix("routing-") || t.hasPrefix("routing_") {
            return "routing"
        }
        if t == "addresses" || t == "address" || t == "overture-addresses" || t == "overture_addresses" || t == "addresses-overture" || t == "addresses_overture" || t.contains("address") {
            return "addresses"
        }
        if t == "streetzim" || t == "streets" || t == "streets-vector" || t == "streets_vector" || t.hasPrefix("streets-") || t.hasPrefix("streets_") {
            return "streetzim"
        }
        if t == "pois" || t == "poi" || t == "pois_core" || t == "pois_osm" || t.hasPrefix("pois_") || t.hasPrefix("pois-") {
            return "pois"
        }
        if t == "boundaries" || t == "boundary" || t == "lands" || t == "public-lands" || t == "public_lands" || t == "parcels" {
            return "boundaries"
        }
        if t == "landcover" || t == "land-cover" || t == "land_cover" || t == "rf_clutter" || t == "rf-clutter" {
            return "landcover"
        }
        if t == "ham" || t == "hamzim" || t == "rf" { return "ham" }
        if t == "trails" || t == "trail" || t == "trailzim" || t.hasPrefix("trails_") || t.hasPrefix("trails-") {
            return "trails"
        }
        if t == "imagery" || t == "naip" || t == "satellite" || t == "ortho" { return "imagery" }
        if t == "marinezim" || t == "marine" || t.hasPrefix("marine") { return "marinezim" }
        if t == "terrain" || t == "terrazim" { return "terrain" }
        return nil
    }

    /// Normalizes a catalog pack's `project` field across R2 manifests (`"streets"`, `"lands"`,
    /// `"routing"`, `"addresses"`, ...) and LAN mesh servers (`"streetzim"`, `"marinezim"`, ...),
    /// falling back to `layerKind` and then `filename` whenever `rawProject` is missing or generic.
    public static func normalizeProject(_ rawProject: String?, layerKind: String?, filename: String) -> String {
        let fromProj = classifyProjectToken(rawProject)
        let fromLk = classifyProjectToken(layerKind)
        let fromFn = inferProject(filename: filename)

        if fromProj == "knowledge" || fromFn == "knowledge" { return "knowledge" }
        if let fromProj, fromProj != "terrain" { return fromProj }
        if let fromLk, fromLk != "terrain" { return fromLk }
        if fromFn != "terrain" { return fromFn }
        return fromProj ?? fromLk ?? "terrain"
    }

    public static func inferProject(filename: String) -> String {
        let lower = filename.lowercased()
        if lower.contains("world_base") || lower.contains("basemap") { return "basemap" }
        if lower.contains("viewer") || lower.contains("_ui_") { return "viewer" }
        let knowledgeHints = [
            "ifixit", "wikipedia", "wiktionary", "wikivoyage", "wikibooks",
            "wikimed", "gutenberg", "field_manual", "field-manual", "vault",
            "zimgit", "kiwix", "khan", "mdwiki", "medical", "medicine",
            "stack", "survival", "ted_", "appr"
        ]
        if knowledgeHints.contains(where: { lower.contains($0) }) { return "knowledge" }
        if lower.contains("imagery") || lower.contains("naip") || lower.contains("ortho") || lower.contains("satellite") || lower.contains("aerial") {
            return "imagery"
        }
        if lower.contains("trails") { return "trails" }
        if lower.contains("marinezim") || lower.contains("marine") { return "marinezim" }
        if lower.hasPrefix("nosignal_routing") || lower.hasPrefix("routing_") || lower.contains("_routing_") {
            return "routing"
        }
        if lower.hasPrefix("nosignal_addresses")
            || lower.hasPrefix("addresses_")
            || lower.hasPrefix("overture_addresses")
            || lower.contains("_addresses_")
        {
            return "addresses"
        }
        if lower.hasPrefix("nosignal_streets")
            || lower.hasPrefix("osm-")
            || lower.contains("streetzim")
            || lower.contains("_streets_")
            || lower.contains("streets")
        {
            return "streetzim"
        }
        if lower.hasPrefix("nosignal_pois") || lower.hasPrefix("pois_") || lower.contains("_pois_") {
            return "pois"
        }
        if lower.hasPrefix("nosignal_lands")
            || lower.hasPrefix("nosignal_boundaries")
            || lower.contains("_lands_")
            || lower.contains("_boundaries_")
        {
            return "boundaries"
        }
        if lower.hasPrefix("nosignal_landcover")
            || lower.hasPrefix("landcover_")
            || lower.hasPrefix("rf_clutter")
            || lower.contains("_landcover_")
            || lower.contains("rf_clutter")
        {
            return "landcover"
        }
        if lower.hasPrefix("ham_") || lower.hasPrefix("hamzim_") || lower.hasPrefix("nosignal_ham") {
            return "ham"
        }
        return "terrain"
    }

    public static func inferRegion(filename: String) -> String {
        var stem = filename
        if stem.lowercased().hasSuffix(".zim") {
            stem = String(stem.dropLast(4))
        }
        let prefixes = [
            "nosignal_terrain_",
            "nosignal_imagery_",
            "nosignal_trails_",
            "nosignal_basemap_",
            "nosignal_streets_",
            "nosignal_routing_",
            "nosignal_addresses_",
            "nosignal_ui_",
            "openmapzim_",
            "terrazim_imagery_",
            "terrazim_trails_",
            "terrazim_",
            "overture_addresses_",
            "streetzim_",
            "routing_",
            "addresses_",
            "marinezim_"
        ]
        for prefix in prefixes {
            if stem.lowercased().hasPrefix(prefix) {
                stem = String(stem.dropFirst(prefix.count))
                break
            }
        }
        return stem
    }

    public static func inferTitle(filename: String) -> String {
        let lower = filename.lowercased()
        if lower.contains("world_base") {
            return "Offline World Base Map"
        }
        let region = inferRegion(filename: filename)
            .replacingOccurrences(of: "_", with: " ")
            .replacingOccurrences(of: "-", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if region.isEmpty {
            return filename
        }
        return region
            .split(separator: " ")
            .map { part in
                let s = String(part)
                if s.count == 2 && s.allSatisfy({ $0.isLetter }) {
                    return s.uppercased()
                }
                return s.prefix(1).uppercased() + s.dropFirst()
            }
            .joined(separator: " ")
    }

    /// Returns `true` when `baseURL` points to a static bootstrap catalog manifest (e.g.
    /// `https://bootstrap.nosignalmaps.com/v1/catalog.json`) that hosts metadata only and
    /// does not serve `.zim` binaries at `/downloads/<filename>`.
    public static func isStaticBootstrapCatalogURL(_ baseURL: String) -> Bool {
        guard let parsed = URL(string: normalizeBaseURL(baseURL)) else { return false }
        let host = (parsed.host ?? "").lowercased()
        let path = parsed.path.lowercased()
        if path.hasSuffix("/api/catalog.json") {
            return false
        }
        return host == "bootstrap.nosignalmaps.com" || path.hasSuffix("/catalog.json")
    }

    /// Parses `/api/catalog.json` supporting either top-level `packs` or `archives` arrays.
    public static func parseCatalogJSON(data: Data, baseURL: String) -> [RemoteCatalogPack]? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return nil
        }
        let items = (obj["packs"] as? [[String: Any]]) ?? (obj["archives"] as? [[String: Any]])
        guard let items else { return nil }

        let base = normalizeBaseURL(baseURL)
        let staticManifestOnly = isStaticBootstrapCatalogURL(base)
        var packs: [RemoteCatalogPack] = []
        for item in items {
            guard let filename = (item["filename"] as? String) ?? (item["name"] as? String),
                  !filename.isEmpty,
                  filename.lowercased().hasSuffix(".zim") else {
                continue
            }
            let explicitRawUrl = ((item["url"] as? String) ?? (item["download_url"] as? String))?
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let resolvedUrl: String
            if let explicitRawUrl, !explicitRawUrl.isEmpty {
                resolvedUrl = resolveURL(explicitRawUrl, baseURL: base)
            } else if staticManifestOnly {
                // Avoid fabricating a 404 `https://bootstrap.nosignalmaps.com/downloads/<filename>` URL;
                // callers resolve downloads cleanly from `http_mirrors` + `r2Key` or `filename`.
                resolvedUrl = ""
            } else {
                resolvedUrl = resolveURL("/downloads/\(filename)", baseURL: base)
            }
            let rawIdx = ((item["idx_url"] as? String) ?? (item["idxUrl"] as? String))?
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let resolvedIdx = (rawIdx?.isEmpty == false) ? rawIdx.map { resolveURL($0, baseURL: base) } : nil
            let rawR2Key = ((item["r2_key"] as? String) ?? (item["r2Key"] as? String))?
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let normalizedR2Key: String? = {
                guard var k = rawR2Key, !k.isEmpty else { return nil }
                while k.hasPrefix("/") { k.removeFirst() }
                return k.isEmpty ? nil : k
            }()
            let sliceable: Bool? = {
                if let flag = item["sliceable"] as? Bool {
                    return flag
                }
                if let sidecarBytes = (item["sidecar_bytes"] as? NSNumber)?.intValue, sidecarBytes > 0 {
                    return true
                }
                return nil
            }()
            let sizeNum = (item["size_bytes"] as? NSNumber) ?? (item["sizeBytes"] as? NSNumber)
            let sizeBytes = sizeNum?.uint64Value
            let region = (item["region"] as? String) ?? inferRegion(filename: filename)
            let title = (item["title"] as? String) ?? inferTitle(filename: filename)
            let rawProject = item["project"] as? String
            let bounds = (item["bounds"] as? [NSNumber])?.map(\.doubleValue)
            let tileCount = ((item["tile_count"] as? NSNumber) ?? (item["tileCount"] as? NSNumber))?.intValue
            let tiers = item["tiers"] as? [String]
            let blake3Root = (item["blake3_root"] as? String) ?? (item["blake3Root"] as? String)
            let hasRouting = (item["has_routing"] as? Bool) ?? (item["hasRouting"] as? Bool)
            let routingModes = (item["routing_modes"] as? [String]) ?? (item["routingModes"] as? [String])
            let rawLayerType = ((item["layer_type"] as? String) ?? (item["layerType"] as? String))?.lowercased()
            let explicitLayerKind = (item["layer_kind"] as? String)
                ?? (item["layerKind"] as? String)
                ?? (item["layer_type"] as? String)
                ?? (item["layerType"] as? String)
            let lowFilename = filename.lowercased()
            let layerKind: String? = {
                if rawLayerType == "terrain-uhd" || rawLayerType == "terrain_uhd" {
                    return "terrain-uhd"
                }
                if rawLayerType == "marine-s102-uhd" || rawLayerType == "marine_s102_uhd" || rawLayerType == "s102-uhd" {
                    return "marine-s102-uhd"
                }
                if lowFilename.hasPrefix("nosignal_terrain_uhd_"),
                   (explicitLayerKind == nil || explicitLayerKind?.lowercased() == "terrazim" || explicitLayerKind?.lowercased() == "terrain") {
                    return "terrain-uhd"
                }
                if (lowFilename.hasPrefix("marinezim_s102_uhd_")
                    || lowFilename.hasPrefix("nosignal_marine_s102_uhd_")
                    || lowFilename.hasPrefix("nosignal_marine_bathy_uhd_")),
                   (explicitLayerKind == nil || explicitLayerKind?.lowercased() == "marinezim") {
                    return "marine-s102-uhd"
                }
                return explicitLayerKind
            }()
            let project = normalizeProject(rawProject, layerKind: layerKind, filename: filename)
            let tierZooms: [String: [Int]]? = {
                guard let raw = (item["tier_zooms"] as? [String: [NSNumber]]) ?? (item["tierZooms"] as? [String: [NSNumber]]) else {
                    return nil
                }
                var out: [String: [Int]] = [:]
                for (k, arr) in raw where arr.count == 2 {
                    out[k] = arr.map(\.intValue)
                }
                return out.isEmpty ? nil : out
            }()
            let uhdCoverageBoxes: [[Double]]? = {
                if let raw = (item["uhd_coverage_boxes"] as? [[NSNumber]])
                    ?? (item["coverage_boxes"] as? [[NSNumber]])
                    ?? (item["uhdCoverageBoxes"] as? [[NSNumber]])
                    ?? (item["boxes"] as? [[NSNumber]])
                    ?? (item["uhdBounds"] as? [[NSNumber]])
                    ?? (item["uhd_bounds"] as? [[NSNumber]]) {
                    let valid = raw.filter { $0.count == 4 }.map { $0.map(\.doubleValue) }
                    return valid.isEmpty ? nil : valid
                }
                if let single = (item["uhdBounds"] as? [NSNumber])
                    ?? (item["uhd_bounds"] as? [NSNumber]),
                    single.count == 4 {
                    return [single.map(\.doubleValue)]
                }
                return nil
            }()
            let overlaysBasePacks = (item["overlays_base_packs"] as? [String])
                ?? (item["overlaysBasePacks"] as? [String])
                ?? (item["parent_states"] as? [String])

            packs.append(
                RemoteCatalogPack(
                    filename: filename,
                    url: resolvedUrl,
                    idxUrl: resolvedIdx,
                    sizeBytes: sizeBytes,
                    region: region,
                    title: title,
                    project: project,
                    bounds: bounds,
                    tileCount: tileCount,
                    tiers: tiers,
                    blake3Root: blake3Root,
                    layerKind: layerKind,
                    hasRouting: hasRouting,
                    routingModes: routingModes,
                    tierZooms: tierZooms,
                    uhdCoverageBoxes: uhdCoverageBoxes,
                    overlaysBasePacks: overlaysBasePacks,
                    r2Key: normalizedR2Key,
                    sliceable: sliceable
                )
            )
        }
        return packs
    }

    /// Parses an HTML directory listing (`/downloads/`) for `<a href="...">` links,
    /// pairing every `*.zim` with its matching `*.zim.idx` sidecar when listed.
    public static func parseDownloadsDirectoryHTML(html: String, baseURL: String) -> [RemoteCatalogPack] {
        let base = normalizeBaseURL(baseURL)
        let dirBase = base.hasSuffix("/downloads") ? base : "\(base)/downloads"
        let pattern = #"href\s*=\s*["']([^"']+)["']"#
        guard let regex = try? NSRegularExpression(pattern: pattern, options: [.caseInsensitive]) else {
            return []
        }

        let ns = html as NSString
        let matches = regex.matches(in: html, options: [], range: NSRange(location: 0, length: ns.length))
        var zimHrefs: [String: String] = [:]
        var idxNames: Set<String> = []

        for match in matches where match.numberOfRanges >= 2 {
            let rawHref = ns.substring(with: match.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
            if rawHref.isEmpty || rawHref.hasPrefix("?") || rawHref.hasPrefix("#") || rawHref == "../" {
                continue
            }
            let cleanPath = rawHref.split(separator: "?", maxSplits: 1).first.map(String.init) ?? rawHref
            let lastComponent = URL(string: cleanPath)?.lastPathComponent ?? (cleanPath as NSString).lastPathComponent
            let decodedName = lastComponent.removingPercentEncoding ?? lastComponent
            let lower = decodedName.lowercased()
            if lower.hasSuffix(".zim.idx") {
                idxNames.insert(decodedName)
            } else if lower.hasSuffix(".zim") {
                zimHrefs[decodedName] = rawHref
            }
        }

        var packs: [RemoteCatalogPack] = []
        for filename in zimHrefs.keys.sorted() {
            let rawHref = zimHrefs[filename]!
            let fullUrl: String
            if rawHref.lowercased().hasPrefix("http://") || rawHref.lowercased().hasPrefix("https://") {
                fullUrl = rawHref
            } else if rawHref.hasPrefix("/") {
                fullUrl = resolveURL(rawHref, baseURL: base)
            } else {
                fullUrl = "\(dirBase)/\(rawHref)"
            }
            let idxName = "\(filename).idx"
            let idxUrl: String?
            if idxNames.contains(idxName) {
                idxUrl = "\(fullUrl).idx"
            } else {
                idxUrl = nil
            }
            packs.append(
                RemoteCatalogPack(
                    filename: filename,
                    url: fullUrl,
                    idxUrl: idxUrl,
                    sizeBytes: nil,
                    region: inferRegion(filename: filename),
                    title: inferTitle(filename: filename),
                    project: inferProject(filename: filename)
                )
            )
        }
        return packs
    }

    /// Parses auth-exempt `GET /api/mesh/addr` JSON (`seeded_blobs[]`) so mobile clients
    /// can list maps even on older nodes whose `/api/catalog.json` requires auth.
    public static func parseMeshAddrJSON(data: Data, baseURL: String) -> (endpointId: String?, packs: [RemoteCatalogPack])? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let blobs = obj["seeded_blobs"] as? [[String: Any]] else {
            return nil
        }
        let base = normalizeBaseURL(baseURL)
        let endpointId = obj["endpoint_id"] as? String
        var idxNames: Set<String> = []
        var zims: [[String: Any]] = []

        for blob in blobs {
            guard let name = blob["filename"] as? String, !name.isEmpty else { continue }
            let low = name.lowercased()
            if low.hasPrefix("personal_tracks") { continue }
            if low.hasSuffix(".zim.idx") {
                idxNames.insert(name)
            } else if low.hasSuffix(".zim") {
                zims.append(blob)
            }
        }

        let sorted = zims.sorted {
            (($0["filename"] as? String) ?? "").lowercased() < (($1["filename"] as? String) ?? "").lowercased()
        }
        let packs: [RemoteCatalogPack] = sorted.compactMap { item in
            guard let filename = item["filename"] as? String else { return nil }
            let sizeBytes = (item["size_bytes"] as? NSNumber)?.uint64Value
            let blake3Root = item["blake3_root"] as? String
            let encoded = filename.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? filename
            let dlUrl = "\(base)/downloads/\(encoded)"
            let idxUrl = idxNames.contains("\(filename).idx") ? "\(dlUrl).idx" : nil
            return RemoteCatalogPack(
                filename: filename,
                url: dlUrl,
                idxUrl: idxUrl,
                sizeBytes: sizeBytes,
                region: inferRegion(filename: filename),
                title: inferTitle(filename: filename),
                project: inferProject(filename: filename),
                blake3Root: blake3Root
            )
        }
        return (endpointId: endpointId, packs: packs)
    }

    /// Formats a host literal for use in an RFC 3986 URL authority (strips `%scope` zone IDs
    /// and brackets raw IPv6 literals such as `fd00::1` -> `[fd00::1]`).
    public static func formatHostForURL(_ rawHost: String) -> String {
        var host = rawHost.trimmingCharacters(in: .whitespacesAndNewlines)
        if host.hasPrefix("[") && host.hasSuffix("]") && host.count >= 2 {
            host = String(host.dropFirst().dropLast())
        }
        if let pct = host.firstIndex(of: "%") {
            host = String(host[..<pct])
        }
        if host.contains(":") {
            return "[\(host)]"
        }
        return host
    }

    public static func resolveURL(_ raw: String, baseURL: String) -> String {
        if raw.lowercased().hasPrefix("http://") || raw.lowercased().hasPrefix("https://") {
            return raw
        }
        let base = normalizeBaseURL(baseURL)
        guard let root = URL(string: base),
              let scheme = root.scheme,
              let host = root.host else {
            return raw.hasPrefix("/") ? "\(base)\(raw)" : "\(base)/\(raw)"
        }
        let urlHost = formatHostForURL(host)
        let portPart = root.port.map { ":\($0)" } ?? ""
        let origin = "\(scheme)://\(urlHost)\(portPart)"
        if raw.hasPrefix("/") {
            return "\(origin)\(raw)"
        }
        return "\(base)/\(raw)"
    }
}
