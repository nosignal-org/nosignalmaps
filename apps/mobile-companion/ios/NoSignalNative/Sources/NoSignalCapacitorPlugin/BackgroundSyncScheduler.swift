import Foundation
#if canImport(BackgroundTasks) && os(iOS)
import BackgroundTasks
#endif

public struct OffPeakSyncRequest: Sendable, Codable {
    public let taskIdentifier: String
    public let earliestBeginEpochSeconds: TimeInterval
    public let requiresExternalPower: Bool
    public let requiresUnmeteredNetwork: Bool
}

/// Schedules iOS `BGProcessingTask` off-peak sync jobs aligned to `/api/mesh/config` windows.
public final class BackgroundSyncScheduler: @unchecked Sendable {
    public static let taskIdentifier = "org.nosignalmaps.app.offpeaksync"
    public static let shared = BackgroundSyncScheduler()

    public init() {}

    public func registerTaskHandler(_ handler: @escaping @Sendable () async -> Bool) {
        #if canImport(BackgroundTasks) && os(iOS)
        BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.taskIdentifier, using: nil) { task in
            guard let processingTask = task as? BGProcessingTask else {
                task.setTaskCompleted(success: false)
                return
            }
            let work = Task {
                let ok = await handler()
                processingTask.setTaskCompleted(success: ok)
            }
            processingTask.expirationHandler = {
                work.cancel()
            }
        }
        #else
        _ = handler
        #endif
    }

    public func scheduleOffPeakSync(
        earliestBeginDate: Date,
        requiresExternalPower: Bool,
        requiresNetworkConnectivity: Bool = true
    ) throws -> OffPeakSyncRequest {
        #if canImport(BackgroundTasks) && os(iOS)
        let req = BGProcessingTaskRequest(identifier: Self.taskIdentifier)
        req.earliestBeginDate = earliestBeginDate
        req.requiresExternalPower = requiresExternalPower
        req.requiresNetworkConnectivity = requiresNetworkConnectivity
        try BGTaskScheduler.shared.submit(req)
        #endif
        return OffPeakSyncRequest(
            taskIdentifier: Self.taskIdentifier,
            earliestBeginEpochSeconds: earliestBeginDate.timeIntervalSince1970,
            requiresExternalPower: requiresExternalPower,
            requiresUnmeteredNetwork: requiresNetworkConnectivity
        )
    }
}
