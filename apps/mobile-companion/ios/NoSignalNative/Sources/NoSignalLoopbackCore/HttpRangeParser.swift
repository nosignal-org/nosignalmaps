import Foundation

public enum HttpByteRangeResult: Equatable, Sendable {
    case full
    case partial(start: UInt64, end: UInt64)
    case unsatisfiable(totalSize: UInt64)
}

public enum HttpRangeParser {
    /// Parses RFC 9110 single byte-range headers (`bytes=start-end`, `bytes=start-`, `bytes=-suffix`).
    public static func parse(rangeHeader: String?, totalSize: UInt64) -> HttpByteRangeResult {
        guard let raw = rangeHeader?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else {
            return .full
        }
        guard totalSize > 0 else {
            return .unsatisfiable(totalSize: 0)
        }
        let lower = raw.lowercased()
        guard lower.hasPrefix("bytes=") else {
            return .unsatisfiable(totalSize: totalSize)
        }
        let spec = String(lower.dropFirst("bytes=".count)).trimmingCharacters(in: .whitespacesAndNewlines)
        // Multi-range requests are rejected cleanly with 416 or handled as unsatisfiable
        guard !spec.contains(","), let dashIdx = spec.firstIndex(of: "-") else {
            return .unsatisfiable(totalSize: totalSize)
        }
        let left = String(spec[..<dashIdx]).trimmingCharacters(in: .whitespaces)
        let right = String(spec[spec.index(after: dashIdx)...]).trimmingCharacters(in: .whitespaces)

        if left.isEmpty {
            // Suffix byte range: bytes=-N
            guard let suffixLen = UInt64(right), suffixLen > 0 else {
                return .unsatisfiable(totalSize: totalSize)
            }
            let count = min(suffixLen, totalSize)
            let start = totalSize - count
            let end = totalSize - 1
            return .partial(start: start, end: end)
        }

        guard let start = UInt64(left), start < totalSize else {
            return .unsatisfiable(totalSize: totalSize)
        }

        if right.isEmpty {
            return .partial(start: start, end: totalSize - 1)
        }

        guard let parsedEnd = UInt64(right), parsedEnd >= start else {
            return .unsatisfiable(totalSize: totalSize)
        }
        let clampedEnd = min(parsedEnd, totalSize - 1)
        return .partial(start: start, end: clampedEnd)
    }

    public static func contentRangeHeader(start: UInt64, end: UInt64, totalSize: UInt64) -> String {
        "bytes \(start)-\(end)/\(totalSize)"
    }
}
