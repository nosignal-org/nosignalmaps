import Foundation
import NoSignalLoopbackCore

private struct SlicedZimIdxDocument: Encodable {
    let schema: String
    let zim_filename: String
    let zim_version: String
    let size_bytes: UInt64
    let region: String
    let title: String
    let bounds: [Double]?
    let tile_count: Int
    let layer_kind: String?
    let uhd_coverage_boxes: [[Double]]?
    let tiers: [String: [String: [UInt64]]]
}

private enum RangeSliceError: LocalizedError, Equatable {
    case cancelled
    case noMatchingTiles
    case serverIgnoredRange(Int)
    case httpStatus(Int)
    case invalidSliceBounds

    var errorDescription: String? {
        switch self {
        case .cancelled:
            return "Cancelled by user"
        case .noMatchingTiles:
            return "No tiles in this pack intersect your selected area."
        case .serverIgnoredRange(let code):
            return "Server returned HTTP \(code) instead of 206 Partial Content; refusing to download full archive."
        case .httpStatus(let code):
            return "Range request failed with HTTP \(code)."
        case .invalidSliceBounds:
            return "Server returned shorter range payload than expected."
        }
    }
}

/// Executes a single HTTP `Range` GET while rejecting non-206 responses on headers
/// so a misbehaving server returning HTTP 200 can never stream an 8+ GB body into RAM.
private final class StrictRangeFetchOperation: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    private let semaphore = DispatchSemaphore(value: 0)
    private let lock = NSLock()
    private var session: URLSession?
    private var activeTask: URLSessionDataTask?
    private var buffer = Data()
    private var capturedError: Error?
    private var completed = false

    func run(
        request: URLRequest,
        expectedLength: Int,
        onTaskCreated: (URLSessionDataTask) -> Void
    ) -> Result<Data, Error> {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 120
        config.allowsExpensiveNetworkAccess = request.allowsExpensiveNetworkAccess
        config.allowsConstrainedNetworkAccess = request.allowsConstrainedNetworkAccess
        let s = URLSession(configuration: config, delegate: self, delegateQueue: nil)
        let task = s.dataTask(with: request)

        lock.lock()
        self.session = s
        self.activeTask = task
        if expectedLength > 0 && expectedLength <= 8_388_608 {
            self.buffer.reserveCapacity(expectedLength)
        }
        lock.unlock()

        onTaskCreated(task)
        task.resume()
        semaphore.wait()

        s.finishTasksAndInvalidate()
        lock.lock()
        defer { lock.unlock() }
        if let err = capturedError {
            return .failure(err)
        }
        return .success(buffer)
    }

    func cancel() {
        lock.lock()
        let task = activeTask
        lock.unlock()
        task?.cancel()
    }

    func urlSession(
        _ session: URLSession,
        dataTask: URLSessionDataTask,
        didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code != 206 {
            lock.lock()
            if code == 200 {
                capturedError = RangeSliceError.serverIgnoredRange(code)
            } else {
                capturedError = RangeSliceError.httpStatus(code)
            }
            lock.unlock()
            completionHandler(.cancel)
            return
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        lock.lock()
        buffer.append(data)
        lock.unlock()
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        lock.lock()
        if !completed {
            completed = true
            if capturedError == nil, let error {
                let nsErr = error as NSError
                if nsErr.code == NSURLErrorCancelled {
                    capturedError = RangeSliceError.cancelled
                } else {
                    capturedError = error
                }
            }
        }
        lock.unlock()
        semaphore.signal()
    }
}

/// Downloads ONLY the tiles intersecting a user's selected PACE/Polygon area via coalesced
/// HTTP `Range: bytes=start-end` requests using `.zim.idx`, writing a compact local
/// `NSMSLIC1` `.zim` archive + remapped `.zim.idx` that `ZimIdxClusterFallbackReader`
/// and `LoopbackZimServer` serve immediately.
public final class ZimRangeSliceDownloader: @unchecked Sendable {
    public static let shared = ZimRangeSliceDownloader()
    public static let magicHeader = Data("NSMSLIC1".utf8)

    private let lock = NSLock()
    private let workQueue = DispatchQueue(label: "org.nosignalmaps.app.rangeslice", qos: .userInitiated, attributes: .concurrent)
    private var statuses: [String: BackgroundDownloadProgress] = [:]
    private var cancelledIds: Set<String> = []
    private var activeTasks: [String: URLSessionTask] = [:]
    private var activeRangeOps: [String: StrictRangeFetchOperation] = [:]

    private init() {}

    public func status(for id: String) -> BackgroundDownloadProgress? {
        lock.lock()
        defer { lock.unlock() }
        return statuses[id]
    }

    public func activeDownloadCount() -> Int {
        lock.lock()
        defer { lock.unlock() }
        return statuses.values.filter {
            $0.state == "downloading" || $0.state == "downloading_index" || $0.state == "queued"
        }.count
    }

    public func cancelDownload(id: String) -> Bool {
        lock.lock()
        let existed = statuses[id] != nil
        cancelledIds.insert(id)
        let task = activeTasks.removeValue(forKey: id)
        let op = activeRangeOps.removeValue(forKey: id)
        if let cur = statuses[id], cur.state == "downloading" || cur.state == "downloading_index" || cur.state == "queued" {
            statuses[id] = BackgroundDownloadProgress(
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
        lock.unlock()
        task?.cancel()
        op?.cancel()
        return existed || task != nil || op != nil
    }

    public func cancelAllDownloads() -> Int {
        lock.lock()
        let ids = Array(statuses.keys)
        cancelledIds.formUnion(ids)
        let tasks = Array(activeTasks.values)
        activeTasks.removeAll()
        let ops = Array(activeRangeOps.values)
        activeRangeOps.removeAll()
        var cancelledCount = 0
        for (id, cur) in statuses where cur.state == "downloading" || cur.state == "downloading_index" || cur.state == "queued" {
            cancelledCount += 1
            statuses[id] = BackgroundDownloadProgress(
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
        lock.unlock()
        for t in tasks { t.cancel() }
        for o in ops { o.cancel() }
        return max(cancelledCount, tasks.count + ops.count)
    }

    private func isCancelled(_ id: String) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return cancelledIds.contains(id)
    }

    private func updateStatus(_ progress: BackgroundDownloadProgress) {
        lock.lock()
        if !cancelledIds.contains(progress.id) || progress.state == "cancelled" {
            statuses[progress.id] = progress
        }
        lock.unlock()
    }

    public func startRangeSliceDownload(
        id: String,
        sourceURL: URL,
        idxURL: URL,
        sliceFilename: String,
        sliceTitle: String,
        spec: AreaSliceSpec,
        requiresUnmetered: Bool = false,
        registerHandler: ((URL) throws -> Void)? = nil,
        completion: ((Result<URL, Error>) -> Void)? = nil
    ) throws -> BackgroundDownloadProgress {
        let safeNameRaw = (sliceFilename as NSString).lastPathComponent.replacingOccurrences(of: "..", with: "_")
        let safeName = safeNameRaw.lowercased().hasSuffix(".zim") ? safeNameRaw : "\(safeNameRaw).zim"
        let missionsDir = try BackgroundZimDownloader.shared.missionsDirectory()
        let destURL = missionsDir.appendingPathComponent(safeName)

        let initial = BackgroundDownloadProgress(
            id: id,
            filename: safeName,
            url: sourceURL.absoluteString,
            bytesWritten: 0,
            totalBytes: -1,
            state: "downloading_index",
            localPath: nil,
            error: nil
        )
        lock.lock()
        cancelledIds.remove(id)
        statuses[id] = initial
        lock.unlock()

        workQueue.async { [weak self] in
            guard let self else { return }
            self.executeSlicePipeline(
                id: id,
                sourceURL: sourceURL,
                idxURL: idxURL,
                destURL: destURL,
                safeName: safeName,
                sliceTitle: sliceTitle,
                spec: spec,
                requiresUnmetered: requiresUnmetered,
                registerHandler: registerHandler,
                completion: completion
            )
        }

        return initial
    }

    private func downloadIdxToTemp(id: String, idxURL: URL, requiresUnmetered: Bool) -> Result<URL, Error> {
        let semaphore = DispatchSemaphore(value: 0)
        final class Box: @unchecked Sendable {
            var tempURL: URL?
            var error: Error?
        }
        let box = Box()

        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 60
        config.timeoutIntervalForResource = 300
        config.allowsExpensiveNetworkAccess = !requiresUnmetered
        config.allowsConstrainedNetworkAccess = !requiresUnmetered
        let session = URLSession(configuration: config)
        var req = URLRequest(url: idxURL)
        req.allowsExpensiveNetworkAccess = !requiresUnmetered
        req.allowsConstrainedNetworkAccess = !requiresUnmetered

        let task = session.downloadTask(with: req) { location, response, error in
            defer { semaphore.signal() }
            if let error {
                let nsErr = error as NSError
                box.error = nsErr.code == NSURLErrorCancelled ? RangeSliceError.cancelled : error
                return
            }
            if let http = response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
                box.error = RangeSliceError.httpStatus(http.statusCode)
                return
            }
            guard let location else {
                box.error = URLError(.cannotOpenFile)
                return
            }
            let outURL = FileManager.default.temporaryDirectory
                .appendingPathComponent("nsm_slice_\(UUID().uuidString).zim.idx")
            do {
                try? FileManager.default.removeItem(at: outURL)
                try FileManager.default.moveItem(at: location, to: outURL)
                box.tempURL = outURL
            } catch {
                box.error = error
            }
        }

        lock.lock()
        activeTasks[id] = task
        lock.unlock()
        task.resume()
        semaphore.wait()

        lock.lock()
        activeTasks.removeValue(forKey: id)
        lock.unlock()
        session.finishTasksAndInvalidate()

        if isCancelled(id) {
            if let u = box.tempURL { try? FileManager.default.removeItem(at: u) }
            return .failure(RangeSliceError.cancelled)
        }
        if let err = box.error {
            return .failure(err)
        }
        guard let tempURL = box.tempURL else {
            return .failure(URLError(.cannotOpenFile))
        }
        return .success(tempURL)
    }

    public static func makeRangeRequest(
        url: URL,
        start: UInt64,
        endInclusive: UInt64,
        requiresUnmetered: Bool
    ) -> URLRequest {
        var req = URLRequest(url: url)
        req.setValue("bytes=\(start)-\(endInclusive)", forHTTPHeaderField: "Range")
        // Prevent intermediaries or URLSession from attempting transparent content decoding on raw byte ranges.
        req.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
        req.allowsExpensiveNetworkAccess = !requiresUnmetered
        req.allowsConstrainedNetworkAccess = !requiresUnmetered
        return req
    }

    private func executeSlicePipeline(
        id: String,
        sourceURL: URL,
        idxURL: URL,
        destURL: URL,
        safeName: String,
        sliceTitle: String,
        spec: AreaSliceSpec,
        requiresUnmetered: Bool,
        registerHandler: ((URL) throws -> Void)?,
        completion: ((Result<URL, Error>) -> Void)?
    ) {
        let fm = FileManager.default
        let partURL = URL(fileURLWithPath: destURL.path + ".part")
        let idxDestURL = URL(fileURLWithPath: destURL.path + ".idx")
        var tempIdxURL: URL?

        defer {
            if let u = tempIdxURL { try? fm.removeItem(at: u) }
            lock.lock()
            activeTasks.removeValue(forKey: id)
            activeRangeOps.removeValue(forKey: id)
            lock.unlock()
        }

        func fail(_ err: Error) {
            try? fm.removeItem(at: partURL)
            lock.lock()
            let curBytes = statuses[id]?.bytesWritten ?? 0
            let curTotal = statuses[id]?.totalBytes ?? -1
            let wasCancelled = cancelledIds.contains(id)
            lock.unlock()
            if wasCancelled || (err as? RangeSliceError) == .cancelled {
                updateStatus(BackgroundDownloadProgress(
                    id: id,
                    filename: safeName,
                    url: sourceURL.absoluteString,
                    bytesWritten: curBytes,
                    totalBytes: curTotal,
                    state: "cancelled",
                    localPath: nil,
                    error: "Cancelled by user"
                ))
                completion?(.failure(RangeSliceError.cancelled))
            } else {
                updateStatus(BackgroundDownloadProgress(
                    id: id,
                    filename: safeName,
                    url: sourceURL.absoluteString,
                    bytesWritten: curBytes,
                    totalBytes: curTotal,
                    state: "failed",
                    localPath: nil,
                    error: err.localizedDescription
                ))
                completion?(.failure(err))
            }
        }

        // 1. Download remote `.zim.idx` to temp file (removed in defer)
        switch downloadIdxToTemp(id: id, idxURL: idxURL, requiresUnmetered: requiresUnmetered) {
        case .success(let url):
            tempIdxURL = url
        case .failure(let err):
            fail(err)
            return
        }

        guard let idxFile = tempIdxURL else {
            fail(URLError(.cannotOpenFile))
            return
        }

        // 2. Stream-plan intersecting tiles & coalesced HTTP Range spans
        let plan: ZimSlicePlan
        do {
            plan = try ZimRangeSlicePlanner.planSlice(idxFileURL: idxFile, spec: spec)
        } catch {
            fail(error)
            return
        }

        if isCancelled(id) {
            fail(RangeSliceError.cancelled)
            return
        }
        guard plan.selectedTileCount > 0, !plan.spans.isEmpty else {
            fail(RangeSliceError.noMatchingTiles)
            return
        }

        // 3. Create compact local slice archive starting with 8-byte "NSMSLIC1" magic header
        do {
            try? fm.removeItem(at: partURL)
            try Self.magicHeader.write(to: partURL, options: [.atomic])
            let handle = try FileHandle(forWritingTo: partURL)
            defer { try? handle.close() }
            try handle.seekToEnd()

            var nextLocalOffset = UInt64(Self.magicHeader.count)
            var remappedTiers: [String: [String: [UInt64]]] = [:]
            var bytesTransferred: Int64 = 0
            let totalTransferBytes = Int64(plan.coalescedTransferBytes)

            updateStatus(BackgroundDownloadProgress(
                id: id,
                filename: safeName,
                url: sourceURL.absoluteString,
                bytesWritten: 0,
                totalBytes: totalTransferBytes,
                state: "downloading",
                localPath: nil,
                error: nil
            ))

            for span in plan.spans {
                if isCancelled(id) {
                    throw RangeSliceError.cancelled
                }
                let req = Self.makeRangeRequest(
                    url: sourceURL,
                    start: span.start,
                    endInclusive: span.endInclusive,
                    requiresUnmetered: requiresUnmetered
                )

                let op = StrictRangeFetchOperation()
                lock.lock()
                activeRangeOps[id] = op
                lock.unlock()

                let result = op.run(request: req, expectedLength: Int(span.byteLength)) { [weak self] task in
                    guard let self else { return }
                    self.lock.lock()
                    self.activeTasks[id] = task
                    self.lock.unlock()
                }

                lock.lock()
                activeRangeOps.removeValue(forKey: id)
                activeTasks.removeValue(forKey: id)
                lock.unlock()

                if isCancelled(id) {
                    throw RangeSliceError.cancelled
                }

                let spanData: Data
                switch result {
                case .success(let d):
                    spanData = d
                case .failure(let err):
                    throw err
                }

                for tile in span.tiles {
                    guard tile.offset >= span.start else {
                        throw RangeSliceError.invalidSliceBounds
                    }
                    let relStart = Int(tile.offset - span.start)
                    let relEnd = relStart + Int(tile.length)
                    guard relStart >= 0, relEnd <= spanData.count else {
                        throw RangeSliceError.invalidSliceBounds
                    }
                    let tileData = spanData.subdata(in: relStart..<relEnd)
                    try handle.write(contentsOf: tileData)

                    var tierDict = remappedTiers[tile.tier] ?? [:]
                    tierDict["\(tile.z)/\(tile.x)/\(tile.y)"] = [nextLocalOffset, tile.length]
                    remappedTiers[tile.tier] = tierDict
                    nextLocalOffset &+= tile.length
                }

                bytesTransferred += Int64(span.byteLength)
                updateStatus(BackgroundDownloadProgress(
                    id: id,
                    filename: safeName,
                    url: sourceURL.absoluteString,
                    bytesWritten: min(bytesTransferred, totalTransferBytes),
                    totalBytes: totalTransferBytes,
                    state: "downloading",
                    localPath: nil,
                    error: nil
                ))
            }

            try handle.close()

            // 4. Atomically finalize `.zim` + remapped `.zim.idx`
            if fm.fileExists(atPath: destURL.path) {
                try fm.removeItem(at: destURL)
            }
            try fm.moveItem(at: partURL, to: destURL)

            let stem = destURL.deletingPathExtension().lastPathComponent
            let resolvedLayerKind = plan.header.layerKind
                ?? (remappedTiers["streets"] != nil && remappedTiers["terrain-base"] == nil ? "streets" : nil)
            let idxDoc = SlicedZimIdxDocument(
                schema: "terrazim.zim-idx.v1",
                zim_filename: safeName,
                zim_version: "6.3",
                size_bytes: nextLocalOffset,
                region: plan.header.region ?? stem,
                title: sliceTitle,
                bounds: plan.tightBounds,
                tile_count: plan.selectedTileCount,
                layer_kind: resolvedLayerKind,
                uhd_coverage_boxes: plan.header.uhdCoverageBoxes ?? (plan.tightBounds.map { [$0] }),
                tiers: remappedTiers
            )
            let encoder = JSONEncoder()
            let idxData = try encoder.encode(idxDoc)
            try idxData.write(to: idxDestURL, options: [.atomic])

            // Register sliced archive into loopback BEFORE setting state = "completed";
            // any registration error throws into `catch { fail(error) }` so UI sees the real failure.
            if let registerHandler {
                try registerHandler(destURL)
            }

            updateStatus(BackgroundDownloadProgress(
                id: id,
                filename: safeName,
                url: sourceURL.absoluteString,
                bytesWritten: totalTransferBytes,
                totalBytes: totalTransferBytes,
                state: "completed",
                localPath: destURL.path,
                error: nil
            ))
            completion?(.success(destURL))
        } catch {
            fail(error)
        }
    }
}
