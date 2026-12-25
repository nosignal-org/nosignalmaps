import Foundation

public struct DeviceStorageInfo: Sendable, Codable, Equatable {
    public static let fat32MaxSingleFileBytes: Int64 = 4_294_967_295
    public static let minSafeReserveBytes: Int64 = 500 * 1024 * 1024
    public static let maxSafeReserveBytes: Int64 = 2 * 1024 * 1024 * 1024

    public let availableBytes: Int64
    public let totalBytes: Int64
    public let safeReserveBytes: Int64
    public let isFat32: Bool
    public let maxSingleFileBytes: Int64
    public let volumeLabel: String
    public let storageOrigin: String
    public let source: String

    public init(
        availableBytes: Int64,
        totalBytes: Int64,
        safeReserveBytes: Int64,
        isFat32: Bool,
        maxSingleFileBytes: Int64,
        volumeLabel: String,
        storageOrigin: String = "internal",
        source: String = "ios_important_usage"
    ) {
        self.availableBytes = max(0, availableBytes)
        self.totalBytes = max(0, totalBytes)
        self.safeReserveBytes = max(0, safeReserveBytes)
        self.isFat32 = isFat32
        self.maxSingleFileBytes = maxSingleFileBytes
        self.volumeLabel = volumeLabel
        self.storageOrigin = storageOrigin
        self.source = source
    }

    public static func computeSafeReserveBytes(totalBytes: Int64) -> Int64 {
        guard totalBytes > 0 else { return minSafeReserveBytes }
        let tenPercent = totalBytes / 10
        return min(maxSafeReserveBytes, max(minSafeReserveBytes, tenPercent))
    }

    public func toDictionary() -> [String: Any] {
        [
            "availableBytes": availableBytes,
            "totalBytes": totalBytes,
            "safeReserveBytes": safeReserveBytes,
            "isFat32": isFat32,
            "maxSingleFileBytes": maxSingleFileBytes,
            "volumeLabel": volumeLabel,
            "storageOrigin": storageOrigin,
            "source": source
        ]
    }
}

public struct DeviceNetworkStatus: Sendable, Codable, Equatable {
    public let connectionType: String // "wifi" | "cellular" | "ethernet" | "none" | "unknown"
    public let isExpensive: Bool
    public let isConstrained: Bool
    public let isMetered: Bool
    public let connected: Bool

    public init(
        connectionType: String,
        isExpensive: Bool,
        isConstrained: Bool,
        isMetered: Bool? = nil,
        connected: Bool? = nil
    ) {
        self.connectionType = connectionType
        self.isExpensive = isExpensive
        self.isConstrained = isConstrained
        self.isMetered = isMetered ?? (isExpensive || isConstrained || connectionType == "cellular")
        self.connected = connected ?? (connectionType != "none")
    }

    public func toDictionary() -> [String: Any] {
        [
            "connectionType": connectionType,
            "isExpensive": isExpensive,
            "isConstrained": isConstrained,
            "isMetered": isMetered,
            "connected": connected
        ]
    }
}

public enum DeviceStorageProbe {
    /// Probes free and total volume capacity for `directoryURL` using Apple's recommended
    /// `volumeAvailableCapacityForImportantUsageKey` (accounting for purgeable OS caches on iOS/macOS).
    public static func probe(directoryURL: URL) -> DeviceStorageInfo {
        let keys: Set<URLResourceKey> = [
            .volumeAvailableCapacityForImportantUsageKey,
            .volumeAvailableCapacityKey,
            .volumeTotalCapacityKey,
            .volumeNameKey,
            .volumeLocalizedFormatDescriptionKey
        ]
        let values = try? directoryURL.resourceValues(forKeys: keys)

        let importantAvail: Int64? = values?.volumeAvailableCapacityForImportantUsage
        let standardAvail: Int64? = values?.volumeAvailableCapacity.map { Int64($0) }
        var availableBytes = importantAvail ?? standardAvail ?? 0
        var totalBytes = values?.volumeTotalCapacity.map { Int64($0) } ?? 0

        if availableBytes <= 0 || totalBytes <= 0 {
            if let attrs = try? FileManager.default.attributesOfFileSystem(forPath: directoryURL.path) {
                if availableBytes <= 0, let freeNum = attrs[.systemFreeSize] as? NSNumber {
                    availableBytes = freeNum.int64Value
                }
                if totalBytes <= 0, let totalNum = attrs[.systemSize] as? NSNumber {
                    totalBytes = totalNum.int64Value
                }
            }
        }

        let formatDesc = (values?.volumeLocalizedFormatDescription ?? "").lowercased()
        let isFat32 = formatDesc.contains("fat32") || formatDesc.contains("ms-dos")
        let volumeLabel = (values?.volumeName?.isEmpty == false)
            ? (values?.volumeName ?? "Device Storage")
            : "Device Storage"
        let reserve = DeviceStorageInfo.computeSafeReserveBytes(totalBytes: totalBytes)
        let maxSingle = isFat32
            ? DeviceStorageInfo.fat32MaxSingleFileBytes
            : max(totalBytes, 1_099_511_627_776)

        return DeviceStorageInfo(
            availableBytes: availableBytes,
            totalBytes: totalBytes,
            safeReserveBytes: reserve,
            isFat32: isFat32,
            maxSingleFileBytes: maxSingle,
            volumeLabel: volumeLabel,
            storageOrigin: "internal",
            source: importantAvail != nil ? "ios_important_usage" : "fallback"
        )
    }
}
