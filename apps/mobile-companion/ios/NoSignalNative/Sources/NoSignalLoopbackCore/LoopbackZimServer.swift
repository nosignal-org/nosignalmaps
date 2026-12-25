import Foundation
import Network

public enum LoopbackServerError: Error, LocalizedError {
    case failedToBind(String)
    case timedOut

    public var errorDescription: String? {
        switch self {
        case .failedToBind(let msg): return "LoopbackZimServer failed to bind 127.0.0.1: \(msg)"
        case .timedOut: return "LoopbackZimServer startup timed out"
        }
    }
}

/// Strictly `127.0.0.1` loopback HTTP/1.1 server for air-gapped mobile ZIM rendering.
/// Supports `/api/catalog.json`, `/content/<id>/<path>`, and `/downloads/<filename>` with HTTP 206 Range.
public final class LoopbackZimServer: @unchecked Sendable {
    private let queue = DispatchQueue(label: "org.nosignalmaps.loopback", qos: .userInitiated)
    private let archivesLock = NSLock()
    private var archives: [String: any ZimArchiveReader] = [:]
    private var listener: NWListener?

    /// Bounded chunk size (512 KiB) for streaming `/downloads/` over NWConnection so multi-GB packs stay constant-RAM.
    public static let downloadStreamChunkSize: UInt64 = 512 * 1024

    /// Strict loopback-only Content-Security-Policy applied to mounted UI `.zim` packs (matches `mobile_http.rs`).
    public static let uiZimCsp = "default-src 'self' http://127.0.0.1:* data: blob: 'unsafe-inline' 'unsafe-eval'"

    private enum RouteAction {
        case buffered(Data)
        case streamDownload(
            headerData: Data,
            reader: any ZimArchiveReader,
            startOffset: UInt64,
            totalLength: UInt64
        )
    }

    /// Strict CORS origin allowlist for local WebView / Capacitor / loopback callers only.
    /// Rejects external websites, `"null"`, userinfo, backslashes, and non-origin paths.
    public static func isAllowedCorsOrigin(_ origin: String) -> Bool {
        let trimmed = origin.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              trimmed.lowercased() != "null",
              !trimmed.contains("\r"),
              !trimmed.contains("\n"),
              !trimmed.contains("\\"),
              !trimmed.contains("@"),
              let components = URLComponents(string: trimmed),
              components.user == nil,
              components.password == nil,
              components.path.isEmpty,
              components.query == nil,
              components.fragment == nil,
              let scheme = components.scheme?.lowercased(),
              let host = components.host?.lowercased(),
              !host.isEmpty
        else {
            return false
        }
        if scheme == "capacitor" || scheme == "ionic" {
            return host == "localhost" && components.port == nil
        }
        if scheme == "http" || scheme == "https" {
            return host == "localhost" || host == "127.0.0.1" || host == "::1" || host == "[::1]"
        }
        return false
    }

    public private(set) var port: UInt16 = 0

    public var baseURLString: String {
        "http://127.0.0.1:\(port)"
    }

    public init() {}

    deinit {
        stop()
    }

    public func registerArchive(_ reader: any ZimArchiveReader) {
        archivesLock.lock()
        archives[reader.summary.archiveId] = reader
        archivesLock.unlock()
    }

    public func unregisterArchive(id: String) {
        archivesLock.lock()
        archives.removeValue(forKey: id)
        archivesLock.unlock()
    }

    public func registeredSummaries() -> [ZimCatalogSummary] {
        archivesLock.lock()
        let list = archives.values.map(\.summary).sorted { $0.filename < $1.filename }
        archivesLock.unlock()
        return list
    }

    @discardableResult
    public func start(preferredPort: UInt16 = 0) throws -> UInt16 {
        if listener != nil, port > 0 {
            return port
        }

        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true
        let nwPort: NWEndpoint.Port = preferredPort == 0 ? .any : (NWEndpoint.Port(rawValue: preferredPort) ?? .any)
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: nwPort)

        let nwListener = try NWListener(using: params)
        let readySem = DispatchSemaphore(value: 0)
        var startupError: Error?

        nwListener.stateUpdateHandler = { [weak self] state in
            switch state {
            case .ready:
                self?.port = nwListener.port?.rawValue ?? 0
                readySem.signal()
            case .failed(let err):
                startupError = err
                readySem.signal()
            case .cancelled:
                readySem.signal()
            default:
                break
            }
        }

        nwListener.newConnectionHandler = { [weak self] conn in
            self?.handleConnection(conn)
        }

        self.listener = nwListener
        nwListener.start(queue: queue)

        if readySem.wait(timeout: .now() + 5.0) == .timedOut {
            nwListener.cancel()
            throw LoopbackServerError.timedOut
        }
        if let err = startupError {
            nwListener.cancel()
            throw LoopbackServerError.failedToBind(err.localizedDescription)
        }
        guard self.port > 0 else {
            nwListener.cancel()
            throw LoopbackServerError.failedToBind("Port remained 0")
        }
        return self.port
    }

    public func stop() {
        listener?.cancel()
        listener = nil
        port = 0
    }

    private func handleConnection(_ conn: NWConnection) {
        conn.start(queue: queue)
        receiveHTTPRequest(conn: conn, buffer: Data())
    }

    private func receiveHTTPRequest(conn: NWConnection, buffer: Data) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] data, _, isComplete, error in
            guard let self else {
                conn.cancel()
                return
            }
            var acc = buffer
            if let data {
                acc.append(data)
            }
            if let headerEnd = acc.range(of: Data("\r\n\r\n".utf8)) {
                let headerData = acc[..<headerEnd.lowerBound]
                let action = self.routeAction(headerData: headerData)
                self.dispatchAction(conn: conn, action: action)
                return
            }
            if isComplete || error != nil || acc.count > 65536 {
                let resp = self.httpResponse(
                    status: 400,
                    reason: "Bad Request",
                    headers: ["Content-Type": "text/plain"],
                    body: Data("Malformed HTTP request".utf8),
                    allowedOrigin: nil
                )
                self.sendResponse(conn: conn, response: resp)
                return
            }
            self.receiveHTTPRequest(conn: conn, buffer: acc)
        }
    }

    private func dispatchAction(conn: NWConnection, action: RouteAction) {
        switch action {
        case .buffered(let response):
            sendResponse(conn: conn, response: response)
        case .streamDownload(let headerData, let reader, let startOffset, let totalLength):
            conn.send(content: headerData, completion: .contentProcessed { [weak self] err in
                guard err == nil, let self else {
                    conn.cancel()
                    return
                }
                self.sendNextDownloadChunk(
                    conn: conn,
                    reader: reader,
                    offset: startOffset,
                    remaining: totalLength
                )
            })
        }
    }

    private func sendNextDownloadChunk(
        conn: NWConnection,
        reader: any ZimArchiveReader,
        offset: UInt64,
        remaining: UInt64
    ) {
        guard remaining > 0 else {
            conn.cancel()
            return
        }
        let chunkLen = min(remaining, Self.downloadStreamChunkSize)
        guard let chunk = try? reader.readRawRange(offset: offset, length: chunkLen), !chunk.isEmpty else {
            conn.cancel()
            return
        }
        let sent = UInt64(chunk.count)
        let nextRemaining = remaining > sent ? remaining - sent : 0
        conn.send(content: chunk, completion: .contentProcessed { [weak self] err in
            guard err == nil, let self else {
                conn.cancel()
                return
            }
            self.sendNextDownloadChunk(
                conn: conn,
                reader: reader,
                offset: offset + sent,
                remaining: nextRemaining
            )
        })
    }

    private func sendResponse(conn: NWConnection, response: Data) {
        conn.send(content: response, completion: .contentProcessed { _ in
            conn.cancel()
        })
    }

    public func routeRequest(headerData: Data) -> Data {
        switch routeAction(headerData: headerData) {
        case .buffered(let data):
            return data
        case .streamDownload(let headerData, let reader, let startOffset, let totalLength):
            var out = headerData
            var offset = startOffset
            var remaining = totalLength
            while remaining > 0 {
                let chunkLen = min(remaining, Self.downloadStreamChunkSize)
                guard let chunk = try? reader.readRawRange(offset: offset, length: chunkLen), !chunk.isEmpty else {
                    break
                }
                out.append(chunk)
                let sent = UInt64(chunk.count)
                offset += sent
                remaining = remaining > sent ? remaining - sent : 0
            }
            return out
        }
    }

    private func routeAction(headerData: Data) -> RouteAction {
        guard let raw = String(data: headerData, encoding: .utf8) else {
            return .buffered(httpResponse(status: 400, reason: "Bad Request", headers: [:], body: Data(), allowedOrigin: nil))
        }
        let lines = raw.components(separatedBy: "\r\n")
        guard let requestLine = lines.first else {
            return .buffered(httpResponse(status: 400, reason: "Bad Request", headers: [:], body: Data(), allowedOrigin: nil))
        }
        let parts = requestLine.split(separator: " ").map(String.init)
        guard parts.count >= 2 else {
            return .buffered(httpResponse(status: 400, reason: "Bad Request", headers: [:], body: Data(), allowedOrigin: nil))
        }
        let method = parts[0].uppercased()
        let rawTarget = parts[1]
        let pathOnly = rawTarget.split(separator: "?", maxSplits: 1).first.map(String.init) ?? rawTarget

        var reqHeaders: [String: String] = [:]
        for line in lines.dropFirst() {
            guard let colon = line.firstIndex(of: ":") else { continue }
            let k = line[..<colon].trimmingCharacters(in: .whitespaces).lowercased()
            let v = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            reqHeaders[k] = v
        }

        let allowedOrigin: String?
        if let rawOrigin = reqHeaders["origin"] {
            let trimmedOrigin = rawOrigin.trimmingCharacters(in: .whitespacesAndNewlines)
            guard Self.isAllowedCorsOrigin(trimmedOrigin) else {
                return .buffered(httpResponse(
                    status: 403,
                    reason: "Forbidden",
                    headers: ["Content-Type": "application/json"],
                    body: Data(#"{"error":"Origin not allowed"}"#.utf8),
                    allowedOrigin: nil
                ))
            }
            allowedOrigin = trimmedOrigin
        } else {
            allowedOrigin = nil
        }

        if method == "OPTIONS" {
            return .buffered(httpResponse(
                status: 204,
                reason: "No Content",
                headers: [:],
                body: Data(),
                allowedOrigin: allowedOrigin
            ))
        }
        guard method == "GET" || method == "HEAD" else {
            return .buffered(httpResponse(
                status: 405,
                reason: "Method Not Allowed",
                headers: ["Content-Type": "application/json"],
                body: Data(#"{"error":"Method not allowed"}"#.utf8),
                allowedOrigin: allowedOrigin
            ))
        }

        if pathOnly == "/api/health" {
            return .buffered(handleHealth(headOnly: method == "HEAD", allowedOrigin: allowedOrigin))
        }

        if pathOnly == "/api/catalog.json" {
            return .buffered(handleCatalog(headOnly: method == "HEAD", allowedOrigin: allowedOrigin))
        }

        if pathOnly.hasPrefix("/content/") {
            return .buffered(handleContent(
                prefix: "/content/",
                pathOnly: pathOnly,
                rangeHeader: reqHeaders["range"],
                headOnly: method == "HEAD",
                allowedOrigin: allowedOrigin,
                extraHeaders: [:]
            ))
        }

        if pathOnly.hasPrefix("/zim/") {
            return .buffered(handleContent(
                prefix: "/zim/",
                pathOnly: pathOnly,
                rangeHeader: reqHeaders["range"],
                headOnly: method == "HEAD",
                allowedOrigin: allowedOrigin,
                extraHeaders: [:]
            ))
        }

        if pathOnly.hasPrefix("/ui/") {
            let rel = String(pathOnly.dropFirst("/ui/".count))
            if !rel.isEmpty && !rel.contains("/") {
                if rel.contains("..") || rel.contains("\\") || rel.contains("\0") {
                    return .buffered(httpResponse(status: 403, reason: "Forbidden", headers: [:], body: Data(), allowedOrigin: allowedOrigin))
                }
                return .buffered(httpResponse(
                    status: 302,
                    reason: "Found",
                    headers: ["Location": "/ui/\(rel)/"],
                    body: Data(),
                    headOnly: method == "HEAD",
                    allowedOrigin: allowedOrigin
                ))
            }
            return .buffered(handleContent(
                prefix: "/ui/",
                pathOnly: pathOnly,
                rangeHeader: reqHeaders["range"],
                headOnly: method == "HEAD",
                allowedOrigin: allowedOrigin,
                extraHeaders: ["Content-Security-Policy": Self.uiZimCsp]
            ))
        }

        if pathOnly.hasPrefix("/downloads/") {
            return handleDownloadAction(
                pathOnly: pathOnly,
                rangeHeader: reqHeaders["range"],
                headOnly: method == "HEAD",
                allowedOrigin: allowedOrigin
            )
        }

        return .buffered(httpResponse(
            status: 404,
            reason: "Not Found",
            headers: ["Content-Type": "application/json"],
            body: Data(#"{"error":"Unknown endpoint"}"#.utf8),
            allowedOrigin: allowedOrigin
        ))
    }

    private func handleHealth(headOnly: Bool, allowedOrigin: String?) -> Data {
        let count = registeredSummaries().count
        let payload: [String: Any] = [
            "ok": true,
            "archive_count": count,
            "engine": "swift_loopback"
        ]
        let body = (try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys])) ?? Data("{}".utf8)
        return httpResponse(
            status: 200,
            reason: "OK",
            headers: [
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store"
            ],
            body: body,
            headOnly: headOnly,
            allowedOrigin: allowedOrigin
        )
    }

    private static func isUiPackSummary(_ summary: ZimCatalogSummary) -> Bool {
        let fn = summary.filename.lowercased()
        let aid = summary.archiveId.lowercased()
        return fn.hasPrefix("nosignal_ui_")
            || fn.hasPrefix("openmapzim_viewer")
            || fn.hasPrefix("nosignal_viewer")
            || aid.hasPrefix("nosignal_ui_")
            || aid.hasPrefix("openmapzim_viewer")
            || aid.hasPrefix("nosignal_viewer")
    }

    private static func resolvePrimaryUiViewerUrl(_ summaries: [ZimCatalogSummary]) -> String? {
        let uiPacks = summaries.filter { isUiPackSummary($0) }
        guard !uiPacks.isEmpty else { return nil }
        let preferred = uiPacks.first {
            $0.archiveId == "openmapzim_viewer" || $0.archiveId.hasPrefix("nosignal_viewer")
        }
            ?? uiPacks.first { $0.archiveId == "nosignal_ui_topo" }
            ?? uiPacks.first { $0.archiveId == "nosignal_ui_marine" }
            ?? uiPacks.first
        guard let preferred else { return nil }
        return "/ui/\(preferred.archiveId)/"
    }

    private func handleCatalog(headOnly: Bool, allowedOrigin: String?) -> Data {
        let summaries = registeredSummaries()
        let primaryUiUrl = Self.resolvePrimaryUiViewerUrl(summaries)
        let packs: [[String: Any]] = summaries.map { s in
            let isUi = Self.isUiPackSummary(s)
            let viewerUrl = isUi
                ? "/ui/\(s.archiveId)/"
                : (primaryUiUrl ?? "/content/\(s.archiveId)/index.html")
            let resolvedProject: String = {
                let lk = s.layerKind?.lowercased() ?? ""
                if lk == "routing" {
                    return "routing"
                }
                if lk == "addresses" {
                    return "addresses"
                }
                if lk == "streets" || lk == "streetzim"
                    || (s.tiers.contains("streets") && !s.tiers.contains(where: { $0.hasPrefix("terrain") }))
                {
                    return "streetzim"
                }
                return Self.inferProject(filename: s.filename)
            }()
            let resolvedLayerKind: String? = {
                if let lk = s.layerKind, !lk.isEmpty {
                    return lk
                }
                if resolvedProject == "routing" { return "routing" }
                if resolvedProject == "addresses" { return "addresses" }
                if resolvedProject == "streetzim" { return "streets" }
                return nil
            }()
            var item: [String: Any] = [
                "archive_id": s.archiveId,
                "archiveId": s.archiveId,
                "filename": s.filename,
                "size_bytes": s.sizeBytes,
                "sizeBytes": s.sizeBytes,
                "url": "/downloads/\(s.filename)",
                "region": s.region,
                "title": s.title,
                "project": resolvedProject,
                "tiers": s.tiers,
                "is_ui_pack": isUi,
                "isUiPack": isUi,
                "content_base": "/content/\(s.archiveId)/",
                "zim_base": "/zim/\(s.archiveId)/",
                "viewer_url": viewerUrl
            ]
            if isUi {
                item["ui_base"] = "/ui/\(s.archiveId)/"
            }
            if s.hasSpatialIndex {
                item["idx_url"] = "/downloads/\(s.filename).idx"
            }
            if let bounds = s.bounds {
                item["bounds"] = bounds
            }
            if let tileCount = s.tileCount {
                item["tile_count"] = tileCount
            }
            if let sha256 = s.sha256 {
                item["sha256"] = sha256
            }
            if let tierZooms = s.tierZooms {
                item["tier_zooms"] = tierZooms
            }
            if let layerKind = resolvedLayerKind {
                item["layer_kind"] = layerKind
                item["layerKind"] = layerKind
            }
            if let hasRouting = s.hasRouting {
                item["has_routing"] = hasRouting
                item["hasRouting"] = hasRouting
            }
            if let routingModes = s.routingModes, !routingModes.isEmpty {
                item["routing_modes"] = routingModes
                item["routingModes"] = routingModes
            }
            if let coverageUrl = s.coverageUrl {
                let lowerCov = coverageUrl.lowercased()
                if lowerCov.hasPrefix("http://") || lowerCov.hasPrefix("https://") || coverageUrl.hasPrefix("/") {
                    item["coverage_url"] = coverageUrl
                } else {
                    item["coverage_url"] = "/content/\(s.archiveId)/\(coverageUrl)"
                }
            }
            if let uhdCoverageBoxes = s.uhdCoverageBoxes {
                item["coverage_boxes"] = uhdCoverageBoxes
                item["uhd_coverage_boxes"] = uhdCoverageBoxes
            }
            return item
        }
        let uiPacks = packs.filter { ($0["is_ui_pack"] as? Bool) == true }
        var payload: [String: Any] = [
            "schema": "nosignal.catalog.v1",
            "generated_at": ISO8601DateFormatter().string(from: Date()),
            "loopback_only": true,
            "archive_count": packs.count,
            "packs": packs,
            "archives": packs,
            "ui_packs": uiPacks
        ]
        if let primaryUiUrl {
            payload["viewer_url"] = primaryUiUrl
        }
        let body = (try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys])) ?? Data("{}".utf8)
        return httpResponse(
            status: 200,
            reason: "OK",
            headers: [
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store"
            ],
            body: body,
            headOnly: headOnly,
            allowedOrigin: allowedOrigin
        )
    }

    private func handleContent(
        prefix: String,
        pathOnly: String,
        rangeHeader: String?,
        headOnly: Bool,
        allowedOrigin: String?,
        extraHeaders: [String: String]
    ) -> Data {
        let rel = String(pathOnly.dropFirst(prefix.count))
        let components = rel.split(separator: "/", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
        guard let archiveId = components.first,
              !archiveId.isEmpty,
              !archiveId.contains(".."),
              !archiveId.contains("/"),
              !archiveId.contains("\\")
        else {
            return httpResponse(status: 404, reason: "Not Found", headers: [:], body: Data(), allowedOrigin: allowedOrigin)
        }
        let rawEntryPath = (components.count > 1 && !components[1].isEmpty) ? components[1] : "index.html"
        let decodedPath = rawEntryPath.removingPercentEncoding ?? rawEntryPath
        if decodedPath.contains("..") || decodedPath.contains("\\") || decodedPath.contains("\0") {
            return httpResponse(status: 403, reason: "Forbidden", headers: [:], body: Data(), allowedOrigin: allowedOrigin)
        }

        archivesLock.lock()
        let reader = archives[archiveId]
        archivesLock.unlock()
        guard let reader else {
            return httpResponse(
                status: 404,
                reason: "Not Found",
                headers: ["Content-Type": "application/json"],
                body: Data(#"{"error":"Archive not registered"}"#.utf8),
                allowedOrigin: allowedOrigin
            )
        }

        do {
            guard let payload = try reader.readEntry(path: decodedPath) else {
                return httpResponse(
                    status: 404,
                    reason: "Not Found",
                    headers: ["Content-Type": "application/json"],
                    body: Data(#"{"error":"Entry not found"}"#.utf8),
                    allowedOrigin: allowedOrigin
                )
            }
            let lowerPath = decodedPath.lowercased()
            let isVectorTile = lowerPath.hasSuffix(".pbf")
                || lowerPath.hasSuffix(".mvt")
                || payload.mimeType.lowercased() == "application/x-protobuf"
                || payload.mimeType.lowercased() == "application/vnd.mapbox-vector-tile"
            let isGzipPayload = isVectorTile
                && payload.data.count >= 2
                && payload.data[payload.data.startIndex] == 0x1F
                && payload.data[payload.data.index(after: payload.data.startIndex)] == 0x8B
            let totalSize = UInt64(payload.data.count)
            switch HttpRangeParser.parse(rangeHeader: rangeHeader, totalSize: totalSize) {
            case .full:
                var hdrs = extraHeaders
                hdrs["Content-Type"] = payload.mimeType
                hdrs["Accept-Ranges"] = "bytes"
                hdrs["Cache-Control"] = "no-store"
                if isGzipPayload {
                    hdrs["Content-Encoding"] = "gzip"
                }
                return httpResponse(
                    status: 200,
                    reason: "OK",
                    headers: hdrs,
                    body: payload.data,
                    headOnly: headOnly,
                    allowedOrigin: allowedOrigin
                )
            case .partial(let start, let end):
                let slice = payload.data[Int(start)...Int(end)]
                var hdrs = extraHeaders
                hdrs["Content-Type"] = payload.mimeType
                hdrs["Accept-Ranges"] = "bytes"
                hdrs["Content-Range"] = HttpRangeParser.contentRangeHeader(start: start, end: end, totalSize: totalSize)
                hdrs["Cache-Control"] = "no-store"
                return httpResponse(
                    status: 206,
                    reason: "Partial Content",
                    headers: hdrs,
                    body: Data(slice),
                    headOnly: headOnly,
                    allowedOrigin: allowedOrigin
                )
            case .unsatisfiable(let total):
                return httpResponse(
                    status: 416,
                    reason: "Range Not Satisfiable",
                    headers: [
                        "Accept-Ranges": "bytes",
                        "Content-Range": "bytes */\(total)"
                    ],
                    body: Data(),
                    allowedOrigin: allowedOrigin
                )
            }
        } catch {
            return httpResponse(
                status: 500,
                reason: "Internal Server Error",
                headers: ["Content-Type": "application/json"],
                body: Data(#"{"error":"ZIM read error"}"#.utf8),
                allowedOrigin: allowedOrigin
            )
        }
    }

    private func handleDownloadAction(
        pathOnly: String,
        rangeHeader: String?,
        headOnly: Bool,
        allowedOrigin: String?
    ) -> RouteAction {
        let rawFilename = String(pathOnly.dropFirst("/downloads/".count))
        let filename = rawFilename.removingPercentEncoding ?? rawFilename
        if filename.isEmpty || filename.contains("/") || filename.contains("\\") || filename.contains("..") || filename.contains("\0") {
            return .buffered(httpResponse(status: 403, reason: "Forbidden", headers: [:], body: Data(), allowedOrigin: allowedOrigin))
        }
        archivesLock.lock()
        let reader = archives.values.first { $0.summary.filename == filename }
        archivesLock.unlock()
        guard let reader else {
            return .buffered(httpResponse(status: 404, reason: "Not Found", headers: [:], body: Data(), allowedOrigin: allowedOrigin))
        }

        let totalSize = reader.summary.sizeBytes
        switch HttpRangeParser.parse(rangeHeader: rangeHeader, totalSize: totalSize) {
        case .full:
            let headers = [
                "Content-Type": "application/octet-stream",
                "Accept-Ranges": "bytes"
            ]
            let headData = httpHeaderData(
                status: 200,
                reason: "OK",
                headers: headers,
                contentLength: totalSize,
                allowedOrigin: allowedOrigin
            )
            if headOnly || totalSize == 0 {
                return .buffered(headData)
            }
            return .streamDownload(
                headerData: headData,
                reader: reader,
                startOffset: 0,
                totalLength: totalSize
            )
        case .partial(let start, let end):
            let len = (end - start) + 1
            let headers = [
                "Content-Type": "application/octet-stream",
                "Accept-Ranges": "bytes",
                "Content-Range": HttpRangeParser.contentRangeHeader(start: start, end: end, totalSize: totalSize)
            ]
            let headData = httpHeaderData(
                status: 206,
                reason: "Partial Content",
                headers: headers,
                contentLength: len,
                allowedOrigin: allowedOrigin
            )
            if headOnly || len == 0 {
                return .buffered(headData)
            }
            return .streamDownload(
                headerData: headData,
                reader: reader,
                startOffset: start,
                totalLength: len
            )
        case .unsatisfiable(let total):
            return .buffered(httpResponse(
                status: 416,
                reason: "Range Not Satisfiable",
                headers: [
                    "Accept-Ranges": "bytes",
                    "Content-Range": "bytes */\(total)"
                ],
                body: Data(),
                allowedOrigin: allowedOrigin
            ))
        }
    }

    private func httpHeaderData(
        status: Int,
        reason: String,
        headers: [String: String],
        contentLength: UInt64,
        allowedOrigin: String?
    ) -> Data {
        var allHeaders: [String: String] = [
            "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
            "Access-Control-Allow-Headers": "Range, Content-Type",
            "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges, Content-Length, ETag",
            "Content-Length": "\(contentLength)",
            "Connection": "close",
            "Vary": "Origin",
            "X-Content-Type-Options": "nosniff"
        ]
        if let allowedOrigin {
            allHeaders["Access-Control-Allow-Origin"] = allowedOrigin
        }
        for (k, v) in headers {
            allHeaders[k] = v
        }
        var head = "HTTP/1.1 \(status) \(reason)\r\n"
        for (k, v) in allHeaders.sorted(by: { $0.key < $1.key }) {
            head += "\(k): \(v)\r\n"
        }
        head += "\r\n"
        return Data(head.utf8)
    }

    private func httpResponse(
        status: Int,
        reason: String,
        headers: [String: String],
        body: Data,
        headOnly: Bool = false,
        allowedOrigin: String? = nil
    ) -> Data {
        var out = httpHeaderData(
            status: status,
            reason: reason,
            headers: headers,
            contentLength: UInt64(body.count),
            allowedOrigin: allowedOrigin
        )
        if !headOnly && !body.isEmpty {
            out.append(body)
        }
        return out
    }

    private static func inferProject(filename: String) -> String {
        let lower = filename.lowercased()
        if lower.hasPrefix("nosignal_viewer") || lower.hasPrefix("openmapzim_viewer") || lower.hasPrefix("nosignal_ui_") {
            return "viewer"
        }
        if lower.hasPrefix("nosignal_trails") { return "trails" }
        if lower.hasPrefix("nosignal_imagery") { return "imagery" }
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
        if lower.hasPrefix("streetzim") || lower.hasPrefix("osm-") || lower.hasPrefix("nosignal_streets") || lower.contains("_streets_") { return "streetzim" }
        if lower.hasPrefix("marinezim") || lower.hasPrefix("nosignal_marine") { return "marinezim" }
        return "nosignalmaps"
    }
}
