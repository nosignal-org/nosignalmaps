import Foundation
import NoSignalLoopbackCore

#if canImport(Libzim)
import Libzim

/// Day-1 iOS OpenZIM reader backed by `Libzim.xcframework` (`ZIMArchive`).
/// Handles LZMA/Zstd compressed clusters, full-text search, and TileAliaser redirects.
public final class LibzimArchiveBridge: ZimArchiveReader, @unchecked Sendable {
    public let summary: ZimCatalogSummary
    private let archive: ZIMArchive
    private let zimURL: URL
    private let lock = NSLock()

    public init(zimURL: URL) throws {
        self.zimURL = zimURL
        self.archive = try ZIMArchive(fileURL: zimURL)
        let attrs = try FileManager.default.attributesOfItem(atPath: zimURL.path)
        let fileSize = (attrs[.size] as? NSNumber)?.uint64Value ?? 0
        let stem = zimURL.deletingPathExtension().lastPathComponent
        let title = (try? archive.getMetadata("Title")) ?? stem
        let region = (try? archive.getMetadata("Name")) ?? stem
        let hasIdx = FileManager.default.fileExists(atPath: zimURL.path + ".idx")
        let inspected = ZimMetadataInspector.inspect(
            hasEntry: { path in
                let clean = path.hasPrefix("/") ? String(path.dropFirst()) : path
                return archive.hasEntry(path: clean)
            },
            readEntryData: { path in
                let clean = path.hasPrefix("/") ? String(path.dropFirst()) : path
                return try? archive.getEntry(path: clean).getItem(followRedirect: true).data
            }
        )
        self.summary = ZimCatalogSummary(
            archiveId: stem,
            filename: zimURL.lastPathComponent,
            title: inspected.title ?? title,
            region: inspected.region ?? region,
            sizeBytes: fileSize,
            bounds: inspected.bounds,
            hasSpatialIndex: hasIdx,
            tiers: inspected.tiers,
            tierZooms: inspected.tierZooms.isEmpty ? nil : inspected.tierZooms,
            layerKind: inspected.layerKind,
            coverageUrl: inspected.coverageUrl,
            uhdCoverageBoxes: inspected.uhdCoverageBoxes
        )
    }

    public func hasEntry(path: String) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        let clean = path.hasPrefix("/") ? String(path.dropFirst()) : path
        return archive.hasEntry(path: clean)
    }

    public func readEntry(path: String) throws -> ZimEntryPayload? {
        lock.lock()
        defer { lock.unlock() }
        let clean = path.hasPrefix("/") ? String(path.dropFirst()) : path
        guard let item = try? archive.getEntry(path: clean).getItem(followRedirect: true) else {
            return nil
        }
        let mime = item.mimeType.isEmpty ? ZimIdxClusterFallbackReader.guessMimeType(path: clean) : item.mimeType
        return ZimEntryPayload(path: clean, mimeType: mime, data: item.data)
    }

    public func readRawRange(offset: UInt64, length: UInt64) throws -> Data? {
        guard length > 0, offset < summary.sizeBytes else { return nil }
        let clamped = min(length, summary.sizeBytes - offset)
        let handle = try FileHandle(forReadingFrom: zimURL)
        defer { try? handle.close() }
        try handle.seek(toOffset: offset)
        return try handle.read(upToCount: Int(clamped))
    }
}
#endif

public enum ZimArchiveFactory {
    public static func open(zimURL: URL) throws -> any ZimArchiveReader {
        #if canImport(Libzim)
        if let reader = try? LibzimArchiveBridge(zimURL: zimURL) {
            return reader
        }
        #endif
        return try ZimIdxClusterFallbackReader(zimURL: zimURL)
    }
}
