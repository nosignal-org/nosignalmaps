import Foundation
#if canImport(CoreLocation)
import CoreLocation
#endif

public struct RecordedTrackPoint: Sendable, Codable {
    public let lat: Double
    public let lon: Double
    public let altM: Double
    public let accuracyM: Double
    public let speedMps: Double
    public let timestampIso: String
}

public struct TrackRecordingStatusSnapshot: Sendable {
    public let recording: Bool
    public let trackId: String?
    public let pointCount: Int
    public let durationSeconds: Double
    public let distanceMeters: Double
    public let gpxPath: String?
}

public struct TrackExportSnapshot: Sendable {
    public let trackId: String
    public let points: [RecordedTrackPoint]
    public let gpxPath: String?
    public let gpxXml: String?
}

/// Records field GPS breadcrumbs via `CoreLocation` (when running on iOS)
/// into `Documents/NoSignalMaps/tracks/` without touching immutable base `.zim` archives.
public final class BackgroundTrackRecorder: NSObject, @unchecked Sendable {
    public static let shared = BackgroundTrackRecorder()

    private let lock = NSLock()
    private var isRecording = false
    private var activeTrackId: String?
    private var startedAt: Date?
    private var totalDistanceMeters: Double = 0.0
    private var points: [RecordedTrackPoint] = []
    private var lastExport: TrackExportSnapshot?

    #if canImport(CoreLocation) && os(iOS)
    private var manager: CLLocationManager?
    #endif

    public func startRecording(trackId: String) {
        lock.lock()
        isRecording = true
        activeTrackId = trackId
        startedAt = Date()
        totalDistanceMeters = 0.0
        points = []
        lock.unlock()

        #if canImport(CoreLocation) && os(iOS)
        DispatchQueue.main.async {
            let mgr = self.manager ?? CLLocationManager()
            mgr.delegate = self
            mgr.desiredAccuracy = kCLLocationAccuracyBest
            mgr.distanceFilter = 5.0
            mgr.allowsBackgroundLocationUpdates = true
            mgr.showsBackgroundLocationIndicator = true
            mgr.pausesLocationUpdatesAutomatically = false
            mgr.requestWhenInUseAuthorization()
            mgr.startUpdatingLocation()
            self.manager = mgr
        }
        #endif
    }

    public func appendPoint(_ pt: RecordedTrackPoint) {
        lock.lock()
        if isRecording {
            if let prev = points.last {
                totalDistanceMeters += Self.haversineMeters(
                    lat1: prev.lat, lon1: prev.lon,
                    lat2: pt.lat, lon2: pt.lon
                )
            }
            points.append(pt)
        }
        lock.unlock()
    }

    public func stopRecording() -> (trackId: String?, points: [RecordedTrackPoint]) {
        #if canImport(CoreLocation) && os(iOS)
        DispatchQueue.main.async {
            self.manager?.stopUpdatingLocation()
            self.manager?.allowsBackgroundLocationUpdates = false
            self.manager?.showsBackgroundLocationIndicator = false
        }
        #endif
        lock.lock()
        isRecording = false
        let tid = activeTrackId
        let out = points
        lock.unlock()
        return (tid, out)
    }

    public func recordCompletedExport(
        trackId: String,
        points: [RecordedTrackPoint],
        gpxPath: String?,
        gpxXml: String?
    ) {
        lock.lock()
        lastExport = TrackExportSnapshot(
            trackId: trackId,
            points: points,
            gpxPath: gpxPath,
            gpxXml: gpxXml
        )
        lock.unlock()
    }

    public func activeTrackData() -> (trackId: String?, points: [RecordedTrackPoint]) {
        lock.lock()
        defer { lock.unlock() }
        return (activeTrackId, points)
    }

    public func latestExport(matchingTrackId trackId: String? = nil) -> TrackExportSnapshot? {
        lock.lock()
        defer { lock.unlock() }
        guard let exp = lastExport else { return nil }
        if let req = trackId, !req.isEmpty, exp.trackId != req {
            return exp
        }
        return exp
    }

    public func currentSnapshot() -> (recording: Bool, trackId: String?, pointCount: Int) {
        lock.lock()
        defer { lock.unlock() }
        return (isRecording, activeTrackId, points.count)
    }

    public func statusSnapshot() -> TrackRecordingStatusSnapshot {
        lock.lock()
        defer { lock.unlock() }
        let dur: Double
        if isRecording, let startedAt {
            dur = max(0.0, Date().timeIntervalSince(startedAt))
        } else {
            dur = 0.0
        }
        return TrackRecordingStatusSnapshot(
            recording: isRecording,
            trackId: activeTrackId ?? lastExport?.trackId,
            pointCount: isRecording ? points.count : (lastExport?.points.count ?? points.count),
            durationSeconds: dur,
            distanceMeters: totalDistanceMeters,
            gpxPath: lastExport?.gpxPath
        )
    }

    private static func haversineMeters(lat1: Double, lon1: Double, lat2: Double, lon2: Double) -> Double {
        let r = 6_371_000.0
        let dLat = (lat2 - lat1) * .pi / 180.0
        let dLon = (lon2 - lon1) * .pi / 180.0
        let a = sin(dLat / 2.0) * sin(dLat / 2.0)
            + cos(lat1 * .pi / 180.0) * cos(lat2 * .pi / 180.0)
            * sin(dLon / 2.0) * sin(dLon / 2.0)
        let c = 2.0 * atan2(sqrt(a), sqrt(max(0.0, 1.0 - a)))
        return r * c
    }
}

#if canImport(CoreLocation) && os(iOS)
extension BackgroundTrackRecorder: CLLocationManagerDelegate {
    public func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        let fmt = ISO8601DateFormatter()
        for loc in locations {
            guard loc.horizontalAccuracy >= 0 else { continue }
            appendPoint(
                RecordedTrackPoint(
                    lat: loc.coordinate.latitude,
                    lon: loc.coordinate.longitude,
                    altM: loc.altitude,
                    accuracyM: loc.horizontalAccuracy,
                    speedMps: max(0, loc.speed),
                    timestampIso: fmt.string(from: loc.timestamp)
                )
            )
        }
    }
}
#endif
