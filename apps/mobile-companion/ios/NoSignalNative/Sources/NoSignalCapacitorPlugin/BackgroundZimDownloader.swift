import Foundation

public struct BackgroundDownloadProgress: Sendable, Codable {
    public let id: String
    public let filename: String
    public let url: String
    public let bytesWritten: Int64
    public let totalBytes: Int64
    public let state: String
    public let localPath: String?
    public let error: String?
}

/// Streams multi-GB `.zim` downloads directly to disk via `URLSessionDownloadTask`,
/// optionally fetching the `.zim.idx` sidecar first so `ZimIdxClusterFallbackReader`
/// serves all tile tiers immediately upon completion.
public final class BackgroundZimDownloader: NSObject, URLSessionDownloadDelegate, @unchecked Sendable {
    public static let shared = BackgroundZimDownloader()

    private let lock = NSLock()
    private var session: URLSession!
    private var unmeteredSession: URLSession!
    private var sidecarSession: URLSession!
    private var unmeteredSidecarSession: URLSession!
    private var tasks: [Int: (id: String, destURL: URL, url: String, filename: String)] = [:]
    private var sidecarTasks: [String: URLSessionDataTask] = [:]
    private var cancelledIds: Set<String> = []
    private var statuses: [String: BackgroundDownloadProgress] = [:]
    private var resumeStore: [String: Data] = [:]
    private var registerHandlers: [String: (URL) throws -> Void] = [:]
    private var completionHandlers: [String: (Result<URL, Error>) -> Void] = [:]

    public override init() {
        super.init()
        #if os(iOS) && !targetEnvironment(simulator)
        let config = URLSessionConfiguration.background(withIdentifier: "org.nosignalmaps.app.zimdownload")
        config.isDiscretionary = false
        config.sessionSendsLaunchEvents = true
        #else
        let config = URLSessionConfiguration.default
        #endif
        config.waitsForConnectivity = true
        config.allowsExpensiveNetworkAccess = true
        self.session = URLSession(configuration: config, delegate: self, delegateQueue: nil)

        #if os(iOS) && !targetEnvironment(simulator)
        let unmeteredConfig = URLSessionConfiguration.background(withIdentifier: "org.nosignalmaps.app.zimdownload.unmetered")
        unmeteredConfig.isDiscretionary = false
        unmeteredConfig.sessionSendsLaunchEvents = true
        #else
        let unmeteredConfig = URLSessionConfiguration.default
        #endif
        unmeteredConfig.waitsForConnectivity = true
        unmeteredConfig.allowsExpensiveNetworkAccess = false
        unmeteredConfig.allowsConstrainedNetworkAccess = false
        self.unmeteredSession = URLSession(configuration: unmeteredConfig, delegate: self, delegateQueue: nil)

        let sidecarConfig = URLSessionConfiguration.default
        sidecarConfig.waitsForConnectivity = true
        sidecarConfig.timeoutIntervalForRequest = 60
        sidecarConfig.allowsExpensiveNetworkAccess = true
        self.sidecarSession = URLSession(configuration: sidecarConfig)

        let unmeteredSidecarConfig = URLSessionConfiguration.default
        unmeteredSidecarConfig.waitsForConnectivity = true
        unmeteredSidecarConfig.timeoutIntervalForRequest = 60
        unmeteredSidecarConfig.allowsExpensiveNetworkAccess = false
        unmeteredSidecarConfig.allowsConstrainedNetworkAccess = false
        self.unmeteredSidecarSession = URLSession(configuration: unmeteredSidecarConfig)
    }

    public func missionsDirectory() throws -> URL {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let dir = appSupport.appendingPathComponent("nosignalmaps/missions", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    public func startDownload(
        id: String,
        sourceURL: URL,
        filename: String,
        idxURL: URL? = nil,
        requiresUnmetered: Bool = false,
        registerHandler: ((URL) throws -> Void)? = nil,
        completion: ((Result<URL, Error>) -> Void)? = nil
    ) throws -> BackgroundDownloadProgress {
        let safeName = (filename as NSString).lastPathComponent.replacingOccurrences(of: "..", with: "_")
        let destURL = try missionsDirectory().appendingPathComponent(safeName)

        let initial = BackgroundDownloadProgress(
            id: id,
            filename: safeName,
            url: sourceURL.absoluteString,
            bytesWritten: 0,
            totalBytes: -1,
            state: idxURL != nil ? "downloading_index" : "downloading",
            localPath: nil,
            error: nil
        )
        lock.lock()
        cancelledIds.remove(id)
        statuses[id] = initial
        if let registerHandler {
            registerHandlers[id] = registerHandler
        } else {
            registerHandlers.removeValue(forKey: id)
        }
        if let completion {
            completionHandlers[id] = completion
        } else {
            completionHandlers.removeValue(forKey: id)
        }
        lock.unlock()

        if let idxURL {
            var idxRequest = URLRequest(url: idxURL)
            idxRequest.allowsExpensiveNetworkAccess = !requiresUnmetered
            idxRequest.allowsConstrainedNetworkAccess = !requiresUnmetered
            let idxDestURL = URL(fileURLWithPath: destURL.path + ".idx")

            let activeSidecarSession = requiresUnmetered ? unmeteredSidecarSession! : sidecarSession!
            let idxTask = activeSidecarSession.dataTask(with: idxRequest) { [weak self] data, response, error in
                guard let self else { return }
                self.lock.lock()
                self.sidecarTasks.removeValue(forKey: id)
                let wasCancelled = self.cancelledIds.contains(id)
                self.lock.unlock()
                if wasCancelled || (error as NSError?)?.code == NSURLErrorCancelled {
                    self.markCancelled(id: id, filename: safeName, url: sourceURL.absoluteString, destURL: destURL)
                    return
                }
                // `.zim.idx` is optional for full `.zim` downloads (Rust ZimArchive & Libzim read `.zim` directly).
                // On 404 or non-2xx sidecar response, proceed straight to downloading the `.zim` archive.
                // Only abort early if the host itself is unreachable (e.g. connection refused / DNS failure).
                if let error {
                    let code = (error as NSError).code
                    if code == NSURLErrorCannotConnectToHost
                        || code == NSURLErrorCannotFindHost
                        || code == NSURLErrorDNSLookupFailed
                        || code == NSURLErrorNetworkConnectionLost
                        || code == NSURLErrorNotConnectedToInternet {
                        self.markFailed(id: id, filename: safeName, url: sourceURL.absoluteString, error: "Server unreachable: \(error.localizedDescription)")
                        return
                    }
                    NSLog("[BackgroundZimDownloader] Optional .zim.idx skipped for %@: %@", safeName, error.localizedDescription)
                } else if let http = response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
                    NSLog("[BackgroundZimDownloader] Optional .zim.idx HTTP %d for %@ — proceeding with full .zim download", http.statusCode, safeName)
                } else if let data, !data.isEmpty {
                    do {
                        try data.write(to: idxDestURL, options: [.atomic])
                    } catch {
                        NSLog("[BackgroundZimDownloader] Failed saving optional .zim.idx for %@: %@", safeName, error.localizedDescription)
                    }
                }
                self.enqueueZimTask(
                    id: id,
                    sourceURL: sourceURL,
                    safeName: safeName,
                    destURL: destURL,
                    requiresUnmetered: requiresUnmetered
                )
            }
            lock.lock()
            sidecarTasks[id] = idxTask
            lock.unlock()
            idxTask.resume()
        } else {
            enqueueZimTask(
                id: id,
                sourceURL: sourceURL,
                safeName: safeName,
                destURL: destURL,
                requiresUnmetered: requiresUnmetered
            )
        }

        return initial
    }

    private func enqueueZimTask(
        id: String,
        sourceURL: URL,
        safeName: String,
        destURL: URL,
        requiresUnmetered: Bool
    ) {
        var request = URLRequest(url: sourceURL)
        request.allowsExpensiveNetworkAccess = !requiresUnmetered
        request.allowsConstrainedNetworkAccess = !requiresUnmetered

        let task: URLSessionDownloadTask
        lock.lock()
        if cancelledIds.contains(id) {
            lock.unlock()
            markCancelled(id: id, filename: safeName, url: sourceURL.absoluteString, destURL: destURL)
            return
        }
        let activeSession = requiresUnmetered ? unmeteredSession! : session!
        if let resumeData = resumeStore.removeValue(forKey: id) {
            task = activeSession.downloadTask(withResumeData: resumeData)
        } else {
            task = activeSession.downloadTask(with: request)
        }
        statuses[id] = BackgroundDownloadProgress(
            id: id,
            filename: safeName,
            url: sourceURL.absoluteString,
            bytesWritten: 0,
            totalBytes: -1,
            state: "downloading",
            localPath: nil,
            error: nil
        )
        tasks[task.taskIdentifier] = (id, destURL, sourceURL.absoluteString, safeName)
        lock.unlock()
        task.resume()
    }

    private func markCancelled(id: String, filename: String, url: String, destURL: URL?) {
        if let destURL, !FileManager.default.fileExists(atPath: destURL.path) {
            let idxURL = URL(fileURLWithPath: destURL.path + ".idx")
            try? FileManager.default.removeItem(at: idxURL)
        }
        lock.lock()
        resumeStore.removeValue(forKey: id)
        registerHandlers.removeValue(forKey: id)
        statuses[id] = BackgroundDownloadProgress(
            id: id,
            filename: filename,
            url: url,
            bytesWritten: statuses[id]?.bytesWritten ?? 0,
            totalBytes: statuses[id]?.totalBytes ?? -1,
            state: "cancelled",
            localPath: nil,
            error: "Cancelled by user"
        )
        let cb = completionHandlers.removeValue(forKey: id)
        lock.unlock()
        let err = NSError(domain: NSURLErrorDomain, code: NSURLErrorCancelled, userInfo: [NSLocalizedDescriptionKey: "Cancelled by user"])
        cb?(.failure(err))
    }

    public func cancelDownload(id: String) -> Bool {
        lock.lock()
        cancelledIds.insert(id)
        let sidecar = sidecarTasks.removeValue(forKey: id)
        let existing = statuses[id]
        let matchingTaskIds = tasks.filter { $0.value.id == id }.map(\.key)
        lock.unlock()

        var didCancel = false
        if let sidecar {
            sidecar.cancel()
            didCancel = true
        }
        if !matchingTaskIds.isEmpty {
            didCancel = true
            let idSet = Set(matchingTaskIds)
            session.getAllTasks { allTasks in
                for t in allTasks where idSet.contains(t.taskIdentifier) {
                    t.cancel()
                }
            }
            unmeteredSession.getAllTasks { allTasks in
                for t in allTasks where idSet.contains(t.taskIdentifier) {
                    t.cancel()
                }
            }
        }
        if let existing, existing.state == "downloading" || existing.state == "downloading_index" || existing.state == "queued" {
            didCancel = true
            let destURL = try? missionsDirectory().appendingPathComponent(existing.filename)
            markCancelled(id: id, filename: existing.filename, url: existing.url, destURL: destURL)
        }
        return didCancel
    }

    public func cancelAllDownloads(completion: (@Sendable (Int) -> Void)? = nil) {
        lock.lock()
        let activeSidecars = Array(sidecarTasks.values)
        sidecarTasks.removeAll()
        let allIds = Set(statuses.keys)
        cancelledIds.formUnion(allIds)
        resumeStore.removeAll()
        var pendingCancel: [(String, String, String)] = []
        for (id, st) in statuses where st.state == "downloading" || st.state == "downloading_index" || st.state == "queued" {
            pendingCancel.append((id, st.filename, st.url))
        }
        lock.unlock()

        for task in activeSidecars {
            task.cancel()
        }
        for (id, fname, url) in pendingCancel {
            let destURL = try? missionsDirectory().appendingPathComponent(fname)
            markCancelled(id: id, filename: fname, url: url, destURL: destURL)
        }

        let group = DispatchGroup()
        let countBox = CancelCounter()
        countBox.add(activeSidecars.count)

        group.enter()
        sidecarSession.getAllTasks { allTasks in
            for t in allTasks {
                t.cancel()
                countBox.add(1)
            }
            group.leave()
        }
        group.enter()
        unmeteredSidecarSession.getAllTasks { allTasks in
            for t in allTasks {
                t.cancel()
                countBox.add(1)
            }
            group.leave()
        }
        group.enter()
        session.getAllTasks { allTasks in
            for t in allTasks {
                t.cancel()
                countBox.add(1)
            }
            group.leave()
        }
        group.enter()
        unmeteredSession.getAllTasks { allTasks in
            for t in allTasks {
                t.cancel()
                countBox.add(1)
            }
            group.leave()
        }
        group.notify(queue: .global(qos: .utility)) {
            completion?(max(countBox.value, pendingCancel.count))
        }
    }

    public func getActiveDownloadCount(completion: @escaping @Sendable (Int) -> Void) {
        let group = DispatchGroup()
        let countBox = CancelCounter()

        group.enter()
        sidecarSession.getAllTasks { allTasks in
            let running = allTasks.filter { $0.state == .running || $0.state == .suspended }.count
            countBox.add(running)
            group.leave()
        }
        group.enter()
        unmeteredSidecarSession.getAllTasks { allTasks in
            let running = allTasks.filter { $0.state == .running || $0.state == .suspended }.count
            countBox.add(running)
            group.leave()
        }
        group.enter()
        session.getAllTasks { allTasks in
            let running = allTasks.filter { $0.state == .running || $0.state == .suspended }.count
            countBox.add(running)
            group.leave()
        }
        group.enter()
        unmeteredSession.getAllTasks { allTasks in
            let running = allTasks.filter { $0.state == .running || $0.state == .suspended }.count
            countBox.add(running)
            group.leave()
        }
        group.notify(queue: .global(qos: .utility)) {
            completion(countBox.value)
        }
    }

    private final class CancelCounter: @unchecked Sendable {
        private let lock = NSLock()
        private var count = 0
        func add(_ n: Int) {
            lock.lock()
            count += n
            lock.unlock()
        }
        var value: Int {
            lock.lock()
            defer { lock.unlock() }
            return count
        }
    }

    private func markFailed(id: String, filename: String, url: String, error message: String) {
        lock.lock()
        statuses[id] = BackgroundDownloadProgress(
            id: id,
            filename: filename,
            url: url,
            bytesWritten: statuses[id]?.bytesWritten ?? 0,
            totalBytes: statuses[id]?.totalBytes ?? -1,
            state: "failed",
            localPath: nil,
            error: message
        )
        let cb = completionHandlers.removeValue(forKey: id)
        lock.unlock()
        let err = NSError(domain: "NoSignalDownloads", code: -1, userInfo: [NSLocalizedDescriptionKey: message])
        cb?(.failure(err))
    }

    public func status(for id: String) -> BackgroundDownloadProgress? {
        lock.lock()
        defer { lock.unlock() }
        return statuses[id]
    }

    public func allStatuses() -> [BackgroundDownloadProgress] {
        lock.lock()
        defer { lock.unlock() }
        return Array(statuses.values)
    }

    public func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didWriteData bytesWritten: Int64,
        totalBytesWritten: Int64,
        totalBytesExpectedToWrite: Int64
    ) {
        lock.lock()
        guard let meta = tasks[downloadTask.taskIdentifier] else {
            lock.unlock()
            return
        }
        statuses[meta.id] = BackgroundDownloadProgress(
            id: meta.id,
            filename: meta.filename,
            url: meta.url,
            bytesWritten: totalBytesWritten,
            totalBytes: totalBytesExpectedToWrite,
            state: "downloading",
            localPath: nil,
            error: nil
        )
        lock.unlock()
    }

    public func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didFinishDownloadingTo location: URL
    ) {
        lock.lock()
        guard let meta = tasks[downloadTask.taskIdentifier] else {
            lock.unlock()
            return
        }
        lock.unlock()

        if let http = downloadTask.response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
            lock.lock()
            tasks.removeValue(forKey: downloadTask.taskIdentifier)
            lock.unlock()
            markFailed(id: meta.id, filename: meta.filename, url: meta.url, error: "Download HTTP \(http.statusCode)")
            return
        }

        do {
            if FileManager.default.fileExists(atPath: meta.destURL.path) {
                try FileManager.default.removeItem(at: meta.destURL)
            }
            try FileManager.default.moveItem(at: location, to: meta.destURL)
            let attrs = try FileManager.default.attributesOfItem(atPath: meta.destURL.path)
            let size = (attrs[.size] as? NSNumber)?.int64Value ?? 0

            lock.lock()
            let registerFn = registerHandlers.removeValue(forKey: meta.id)
            lock.unlock()

            // Register downloaded archive into the loopback server BEFORE marking "completed"
            // so JS polling never races ahead of registration and mount errors are surfaced cleanly.
            if let registerFn {
                try registerFn(meta.destURL)
            }

            lock.lock()
            statuses[meta.id] = BackgroundDownloadProgress(
                id: meta.id,
                filename: meta.filename,
                url: meta.url,
                bytesWritten: size,
                totalBytes: size,
                state: "completed",
                localPath: meta.destURL.path,
                error: nil
            )
            let cb = completionHandlers.removeValue(forKey: meta.id)
            tasks.removeValue(forKey: downloadTask.taskIdentifier)
            lock.unlock()
            cb?(.success(meta.destURL))
        } catch {
            lock.lock()
            registerHandlers.removeValue(forKey: meta.id)
            statuses[meta.id] = BackgroundDownloadProgress(
                id: meta.id,
                filename: meta.filename,
                url: meta.url,
                bytesWritten: 0,
                totalBytes: -1,
                state: "failed",
                localPath: nil,
                error: error.localizedDescription
            )
            let cb = completionHandlers.removeValue(forKey: meta.id)
            tasks.removeValue(forKey: downloadTask.taskIdentifier)
            lock.unlock()
            cb?(.failure(error))
        }
    }

    public func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        didCompleteWithError error: Error?
    ) {
        guard let error else { return }
        let nsErr = error as NSError
        lock.lock()
        guard let meta = tasks.removeValue(forKey: task.taskIdentifier) else {
            lock.unlock()
            return
        }
        let isCancelled = nsErr.code == NSURLErrorCancelled || cancelledIds.contains(meta.id)
        if isCancelled {
            resumeStore.removeValue(forKey: meta.id)
            lock.unlock()
            markCancelled(id: meta.id, filename: meta.filename, url: meta.url, destURL: meta.destURL)
            return
        }
        if let resumeData = nsErr.userInfo[NSURLSessionDownloadTaskResumeData] as? Data {
            resumeStore[meta.id] = resumeData
        }
        statuses[meta.id] = BackgroundDownloadProgress(
            id: meta.id,
            filename: meta.filename,
            url: meta.url,
            bytesWritten: statuses[meta.id]?.bytesWritten ?? 0,
            totalBytes: statuses[meta.id]?.totalBytes ?? -1,
            state: "failed",
            localPath: nil,
            error: error.localizedDescription
        )
        let cb = completionHandlers.removeValue(forKey: meta.id)
        registerHandlers.removeValue(forKey: meta.id)
        lock.unlock()
        cb?(.failure(error))
    }
}
