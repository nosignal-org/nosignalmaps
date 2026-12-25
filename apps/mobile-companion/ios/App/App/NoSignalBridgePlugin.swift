import AVFoundation
import Capacitor
import CoreLocation
import Foundation
import UIKit
import NoSignalCapacitorPlugin
import NoSignalLoopbackCore

/// Capacitor 6 bridge plugin compiled inside the iOS App target (where CocoaPods `Capacitor` is linked)
/// delegating directly to the SwiftPM `NoSignalNativeBridge` facade.
@objc(NoSignalNative)
public class NoSignalBridgePlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "NoSignalNative"
    public let jsName = "NoSignalNative"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "startLoopbackServer", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopLoopbackServer", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "registerZimFile", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "registerZimPath", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "unregisterZim", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "listRegisteredZims", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getRegisteredArchives", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "deleteDownloadedArchive", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "discoverLanServers", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "fetchSeedBootstrap", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getCachedSeedBootstrap", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestSeedGateLease", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "fetchRemoteCatalog", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startBackgroundDownload", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startRangeSliceDownload", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "pullMeshBlob", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getDownloadStatus", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "cancelDownload", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "cancelAllDownloads", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getActiveDownloadCount", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getDeviceStorageInfo", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getNetworkStatus", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startTrackRecording", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopTrackRecording", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getTrackRecordingStatus", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "exportTrackGpx", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "scheduleOffPeakSync", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startLocalDropHotspot", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopLocalDropHotspot", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "joinDropHotspot", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "leaveDropHotspot", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startMultipeerDrop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopMultipeerDrop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getDropTransportState", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getDropBatteryState", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "authenticateOperator", returnType: CAPPluginReturnPromise),
        // Embedded NoSignalMesh (Iroh P2P) UniFFI methods
        CAPPluginMethod(name: "startMeshNode", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopMeshNode", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getMeshStatus", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startMeshLanDrop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "startMeshDropSession", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stopMeshDropSession", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "pullMeshZimIdxRanges", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "encodeMeshQr", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "decodeMeshQr", returnType: CAPPluginReturnPromise)
    ]

    private let bridgeFacade = NoSignalNativeBridge.shared
    private let meshQueue = DispatchQueue(label: "org.nosignalmaps.app.mesh.bridge", qos: .userInitiated)
    private var loopbackRecoveryObserver: NSObjectProtocol?

    public override func load() {
        super.load()
        loopbackRecoveryObserver = NotificationCenter.default.addObserver(
            forName: NoSignalNativeBridge.loopbackRecoveredNotification,
            object: bridgeFacade,
            queue: .main
        ) { [weak self] note in
            guard let self, let payload = note.userInfo as? [String: Any] else { return }
            self.notifyListeners("loopbackRecovered", data: payload)
        }
    }

    deinit {
        if let observer = loopbackRecoveryObserver {
            NotificationCenter.default.removeObserver(observer)
        }
    }

    @objc public func startLoopbackServer(_ call: CAPPluginCall) {
        let port = UInt16(call.getInt("preferredPort") ?? 0)
        let allowlist = call.getArray("originAllowlist", String.self)
            ?? NoSignalStandaloneLoopbackBridge.defaultOriginAllowlist
        do {
            let status = try bridgeFacade.startLoopbackServer(
                preferredPort: port,
                originAllowlist: allowlist
            )
            NotificationCenter.default.post(
                name: NoSignalBridgeViewController.webBridgeReadyNotification,
                object: nil
            )
            call.resolve(status.toDictionary())
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func stopLoopbackServer(_ call: CAPPluginCall) {
        bridgeFacade.stopLoopbackServer()
        call.resolve(["stopped": true])
    }

    @objc public func registerZimFile(_ call: CAPPluginCall) {
        guard let path = call.getString("path"), !path.isEmpty else {
            call.reject("path is required")
            return
        }
        do {
            let summary = try bridgeFacade.registerZimFile(at: path)
            call.resolve(summary.toDictionary())
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func registerZimPath(_ call: CAPPluginCall) {
        guard let path = call.getString("path"), !path.isEmpty else {
            call.reject("path is required")
            return
        }
        let archiveId = call.getString("archiveId") ?? ""
        do {
            let summary = try bridgeFacade.registerZimPath(archiveId: archiveId, path: path)
            call.resolve(summary.toDictionary())
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func unregisterZim(_ call: CAPPluginCall) {
        guard let archiveId = call.getString("archiveId"), !archiveId.isEmpty else {
            call.reject("archiveId is required")
            return
        }
        let removed = bridgeFacade.unregisterZim(archiveId: archiveId)
        call.resolve([
            "unregistered": removed,
            "archiveCount": bridgeFacade.listRegisteredZims().count
        ])
    }

    @objc public func listRegisteredZims(_ call: CAPPluginCall) {
        let archives = bridgeFacade.listRegisteredZims().map { $0.toDictionary() }
        call.resolve(["archives": archives])
    }

    @objc public func getRegisteredArchives(_ call: CAPPluginCall) {
        let archives = bridgeFacade.getRegisteredArchives().map { $0.toDictionary() }
        call.resolve(["archives": archives])
    }

    @objc public func deleteDownloadedArchive(_ call: CAPPluginCall) {
        guard let archiveId = call.getString("archiveId"), !archiveId.isEmpty else {
            call.reject("archiveId is required")
            return
        }
        do {
            let deleted = try bridgeFacade.deleteDownloadedArchive(archiveId: archiveId)
            call.resolve([
                "deleted": deleted,
                "archiveCount": bridgeFacade.getRegisteredArchives().count
            ])
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func discoverLanServers(_ call: CAPPluginCall) {
        let timeoutSeconds = call.getDouble("timeoutSeconds") ?? 3.5
        bridgeFacade.discoverLanServers(timeoutSeconds: timeoutSeconds) { servers in
            call.resolve([
                "count": servers.count,
                "servers": servers.map { $0.toDictionary() }
            ])
        }
    }

    @objc public func fetchSeedBootstrap(_ call: CAPPluginCall) {
        guard let bootstrapUrl = call.getString("bootstrapUrl"), !bootstrapUrl.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            call.reject("bootstrapUrl is required")
            return
        }
        var trusted: [String] = []
        if let single = call.getString("trustedPubkeyHex"), !single.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            trusted.append(single.trimmingCharacters(in: .whitespacesAndNewlines))
        }
        if let list = call.getArray("trustedPubkeyHexes", String.self) {
            trusted.append(contentsOf: list)
        }
        bridgeFacade.fetchSeedBootstrap(bootstrapUrl: bootstrapUrl, trustedPubkeys: trusted) { result in
            switch result {
            case .success(let payload):
                call.resolve([
                    "bootstrap": payload.bootstrap.toDictionary(),
                    "bootstrapUrl": bootstrapUrl,
                    "catalogPacks": payload.catalogPacks.map { $0.toDictionary() }
                ])
            case .failure(let error):
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func getCachedSeedBootstrap(_ call: CAPPluginCall) {
        guard let cached = bridgeFacade.getCachedSeedBootstrap() else {
            call.resolve(["cached": false])
            return
        }
        call.resolve([
            "cached": true,
            "bootstrapUrl": cached.bootstrapUrl,
            "bootstrap": cached.bootstrap.toDictionary()
        ])
    }

    @objc public func requestSeedGateLease(_ call: CAPPluginCall) {
        guard let seedGateUrl = call.getString("seedGateUrl"), !seedGateUrl.isEmpty,
              let filename = call.getString("filename"), !filename.isEmpty,
              let blake3Root = call.getString("blake3Root"), !blake3Root.isEmpty else {
            call.reject("seedGateUrl, filename, and blake3Root are required")
            return
        }
        let inviteToken = call.getString("inviteToken")
        let relayUrl = call.getString("relayUrl")
        bridgeFacade.requestSeedGateLease(
            seedGateUrl: seedGateUrl,
            filename: filename,
            blake3Root: blake3Root,
            inviteToken: inviteToken,
            relayUrl: relayUrl
        ) { result in
            switch result {
            case .success(let lease):
                call.resolve(lease.toDictionary())
            case .failure(let error):
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func fetchRemoteCatalog(_ call: CAPPluginCall) {
        guard let baseUrl = call.getString("baseUrl"), !baseUrl.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            call.reject("baseUrl is required")
            return
        }
        let normalized = RemoteCatalogParser.normalizeBaseURL(baseUrl)
        bridgeFacade.fetchRemoteCatalog(baseUrlString: normalized) { result in
            switch result {
            case .success(let payload):
                call.resolve([
                    "baseUrl": normalized,
                    "source": payload.source,
                    "count": payload.packs.count,
                    "packs": payload.packs.map { $0.toDictionary() }
                ])
            case .failure(let error):
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func startBackgroundDownload(_ call: CAPPluginCall) {
        guard let url = call.getString("url"), !url.isEmpty else {
            call.reject("url is required")
            return
        }
        let id = call.getString("id") ?? "dl_\(Int(Date().timeIntervalSince1970))"
        let filename = call.getString("filename") ?? "mission.zim"
        let idxUrl = call.getString("idxUrl")
        let requiresUnmetered = call.getBool("requiresUnmetered") ?? false
        do {
            let progress = try bridgeFacade.startBackgroundDownload(
                id: id,
                urlString: url,
                filename: filename,
                idxUrlString: idxUrl,
                requiresUnmetered: requiresUnmetered
            )
            call.resolve(NoSignalNativeBridge.downloadProgressDictionary(progress))
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func startRangeSliceDownload(_ call: CAPPluginCall) {
        guard let url = call.getString("url"), !url.isEmpty,
              let idxUrl = call.getString("idxUrl"), !idxUrl.isEmpty,
              let sliceFilename = call.getString("sliceFilename"), !sliceFilename.isEmpty else {
            call.reject("url, idxUrl, and sliceFilename are required")
            return
        }
        let id = call.getString("id") ?? "slice_\(Int(Date().timeIntervalSince1970))"
        let sliceTitle = call.getString("sliceTitle") ?? sliceFilename
        let requiresUnmetered = call.getBool("requiresUnmetered") ?? false

        var paceLon: Double?
        var paceLat: Double?
        if let pc = call.getObject("paceCenter") {
            paceLon = (pc["lon"] as? NSNumber)?.doubleValue
            paceLat = (pc["lat"] as? NSNumber)?.doubleValue
        }

        var rings: [SlicePaceRing] = []
        if let rawRings = call.getArray("paceRings", JSObject.self) {
            for r in rawRings {
                let rid = (r["id"] as? String) ?? "E"
                let rad = (r["radiusMi"] as? NSNumber)?.doubleValue ?? 0
                let minZ = (r["minZoom"] as? NSNumber)?.intValue ?? 0
                let maxZ = (r["maxZoom"] as? NSNumber)?.intValue ?? 16
                if rad > 0 {
                    rings.append(SlicePaceRing(id: rid, radiusMi: rad, minZoom: minZ, maxZoom: maxZ))
                }
            }
        }

        var polygon: [[Double]]?
        if let rawPoly = call.getArray("polygon") as? [[Any]] {
            let parsed = rawPoly.compactMap { pair -> [Double]? in
                guard pair.count >= 2,
                      let lon = (pair[0] as? NSNumber)?.doubleValue,
                      let lat = (pair[1] as? NSNumber)?.doubleValue else { return nil }
                return [lon, lat]
            }
            if parsed.count >= 3 {
                polygon = parsed
            }
        }

        var bbox: [Double]?
        if let rawBbox = call.getArray("bbox") as? [Any] {
            let parsed = rawBbox.compactMap { ($0 as? NSNumber)?.doubleValue }
            if parsed.count == 4 {
                bbox = parsed
            }
        }

        let spec = AreaSliceSpec(
            paceCenterLon: paceLon,
            paceCenterLat: paceLat,
            paceRings: rings,
            polygon: polygon,
            bbox: bbox
        )
        do {
            let progress = try bridgeFacade.startRangeSliceDownload(
                id: id,
                urlString: url,
                idxUrlString: idxUrl,
                sliceFilename: sliceFilename,
                sliceTitle: sliceTitle,
                spec: spec,
                requiresUnmetered: requiresUnmetered
            )
            call.resolve(NoSignalNativeBridge.downloadProgressDictionary(progress))
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func pullMeshBlob(_ call: CAPPluginCall) {
        let id = call.getString("id") ?? "mesh_\(Int(Date().timeIntervalSince1970))"
        let blake3Root = call.getString("blake3Root") ?? ""
        let filename = call.getString("filename") ?? "mission.zim"
        let sizeBytes = UInt64(max(0, call.getInt("sizeBytes") ?? 0))
        let meshSeeds: [[String: Any]] = (call.getArray("meshSeeds", JSObject.self) ?? []).map { obj in
            var dict: [String: Any] = [:]
            for (k, v) in obj {
                dict[k] = v
            }
            return dict
        }
        call.resolve(bridgeFacade.pullMeshBlob(
            id: id,
            blake3Root: blake3Root,
            filename: filename,
            sizeBytes: sizeBytes,
            meshSeeds: meshSeeds
        ))
    }

    @objc public func getDownloadStatus(_ call: CAPPluginCall) {
        guard let id = call.getString("id"), !id.isEmpty,
              let progress = bridgeFacade.getDownloadStatus(id: id) else {
            call.resolve()
            return
        }
        call.resolve(NoSignalNativeBridge.downloadProgressDictionary(progress))
    }

    @objc public func cancelDownload(_ call: CAPPluginCall) {
        if let id = call.getString("id"), !id.isEmpty {
            let cancelled = bridgeFacade.cancelDownload(id: id)
            call.resolve(["cancelled": cancelled])
        } else {
            bridgeFacade.cancelAllDownloads { count in
                call.resolve(["cancelled": count > 0, "count": count])
            }
        }
    }

    @objc public func cancelAllDownloads(_ call: CAPPluginCall) {
        bridgeFacade.cancelAllDownloads { count in
            call.resolve(["cancelled": true, "count": count])
        }
    }

    @objc public func getActiveDownloadCount(_ call: CAPPluginCall) {
        bridgeFacade.getActiveDownloadCount { count in
            call.resolve(["count": count])
        }
    }

    @objc public func startTrackRecording(_ call: CAPPluginCall) {
        let trackId = call.getString("trackId") ?? "track_\(Int(Date().timeIntervalSince1970))"
        let res = bridgeFacade.startTrackRecording(trackId: trackId)
        call.resolve([
            "trackId": res.trackId,
            "recording": res.recording
        ])
    }

    @objc public func stopTrackRecording(_ call: CAPPluginCall) {
        let res = bridgeFacade.stopTrackRecording()
        var out: [String: Any] = ["recording": res.recording]
        if let gpxPath = res.gpxPath { out["gpxPath"] = gpxPath }
        call.resolve(out)
    }

    @objc public func getTrackRecordingStatus(_ call: CAPPluginCall) {
        call.resolve(bridgeFacade.getTrackRecordingStatus())
    }

    @objc public func exportTrackGpx(_ call: CAPPluginCall) {
        let trackId = call.getString("trackId")
        call.resolve(bridgeFacade.exportTrackGpx(trackId: trackId))
    }

    @objc public func scheduleOffPeakSync(_ call: CAPPluginCall) {
        let earliest = call.getDouble("earliestBeginEpochSeconds") ?? 0
        let requiresPower = call.getBool("requiresExternalPower") ?? false
        let requiresUnmetered = call.getBool("requiresUnmeteredNetwork") ?? true
        do {
            let req = try bridgeFacade.scheduleOffPeakSync(
                earliestBeginEpochSeconds: earliest,
                requiresExternalPower: requiresPower,
                requiresUnmeteredNetwork: requiresUnmetered
            )
            call.resolve([
                "scheduled": true,
                "taskIdentifier": req.taskIdentifier
            ])
        } catch {
            call.resolve([
                "scheduled": false,
                "taskIdentifier": BackgroundSyncScheduler.taskIdentifier
            ])
        }
    }

    @objc public func startLocalDropHotspot(_ call: CAPPluginCall) {
        call.resolve(bridgeFacade.startLocalDropHotspot().toDictionary())
    }

    @objc public func stopLocalDropHotspot(_ call: CAPPluginCall) {
        call.resolve(["active": bridgeFacade.stopLocalDropHotspot().active])
    }

    @objc public func joinDropHotspot(_ call: CAPPluginCall) {
        guard let ssid = call.getString("ssid"), !ssid.isEmpty else {
            call.reject("ssid is required")
            return
        }
        let password = call.getString("password") ?? ""
        let security = call.getString("security") ?? "WPA2"
        bridgeFacade.joinDropHotspot(ssid: ssid, password: password, security: security) { result in
            call.resolve(NoSignalNativeBridge.joinResultDictionary(result, security: security))
        }
    }

    @objc public func leaveDropHotspot(_ call: CAPPluginCall) {
        call.resolve(["joined": bridgeFacade.leaveDropHotspot()])
    }

    @objc public func startMultipeerDrop(_ call: CAPPluginCall) {
        let missionName = call.getString("missionName")
        let manifestRoot = call.getString("manifestRoot")
        let state = bridgeFacade.startMultipeerDrop(missionName: missionName, manifestRoot: manifestRoot)
        call.resolve(NoSignalNativeBridge.multipeerStateDictionary(state))
    }

    @objc public func stopMultipeerDrop(_ call: CAPPluginCall) {
        let state = bridgeFacade.stopMultipeerDrop()
        call.resolve(NoSignalNativeBridge.multipeerStateDictionary(state))
    }

    @objc public func getDropTransportState(_ call: CAPPluginCall) {
        call.resolve(NoSignalNativeBridge.transportStateDictionary(bridgeFacade.getDropTransportState()))
    }

    @objc public func getDropBatteryState(_ call: CAPPluginCall) {
        call.resolve(NoSignalNativeBridge.batteryStateDictionary(bridgeFacade.getDropBatteryState()))
    }

    @objc public func authenticateOperator(_ call: CAPPluginCall) {
        let reason = call.getString("reason") ?? "Authenticate to unlock local map controls"
        bridgeFacade.authenticateOperator(reason: reason) { result in
            call.resolve(result.toDictionary())
        }
    }

    @objc public func getDeviceStorageInfo(_ call: CAPPluginCall) {
        call.resolve(bridgeFacade.getDeviceStorageInfo().toDictionary())
    }

    @objc public func getNetworkStatus(_ call: CAPPluginCall) {
        call.resolve(bridgeFacade.getNetworkStatus().toDictionary())
    }

    // MARK: - Embedded NoSignalMesh (Iroh P2P)

    private static func mapRelayMode(_ raw: String?) -> String {
        switch (raw ?? "disabled").trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "default", "public_relay", "internet", "internet_mesh":
            return "default"
        default:
            return "disabled"
        }
    }

    private static func meshStatusDictionary(_ status: MeshNodeStatus) -> [String: Any] {
        var dict: [String: Any] = [
            "available": status.available,
            "running": status.running,
            "relayMode": status.relayMode == "default" ? "public_relay" : status.relayMode,
            "activeDropSession": status.activeDropSession != nil
        ]
        if let endpointId = status.endpointId { dict["endpointId"] = endpointId }
        if let privateId = status.privateSyncEndpointId { dict["privateSyncEndpointId"] = privateId }
        return dict
    }

    @objc public func startMeshNode(_ call: CAPPluginCall) {
        let mode = Self.mapRelayMode(call.getString("relayMode"))
        meshQueue.async { [weak self] in
            guard let self else { return }
            do {
                let status = try self.bridgeFacade.startMeshNode(relayMode: mode)
                call.resolve(Self.meshStatusDictionary(status))
            } catch {
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func stopMeshNode(_ call: CAPPluginCall) {
        meshQueue.async { [weak self] in
            guard let self else { return }
            let status = self.bridgeFacade.stopMeshNode()
            call.resolve(Self.meshStatusDictionary(status))
        }
    }

    @objc public func getMeshStatus(_ call: CAPPluginCall) {
        let status = bridgeFacade.getMeshStatus()
        call.resolve(Self.meshStatusDictionary(status))
    }

    @objc public func startMeshLanDrop(_ call: CAPPluginCall) {
        guard let zimPath = call.getString("zimPath"), !zimPath.isEmpty else {
            call.reject("zimPath is required")
            return
        }
        let missionName = call.getString("missionName")
        meshQueue.async { [weak self] in
            guard let self else { return }
            do {
                let resolvedPath = Self.resolveLocalPath(zimPath)
                let offer = try self.bridgeFacade.startMeshLanDrop(zimPath: resolvedPath, missionName: missionName)
                call.resolve([
                    "blake3Root": offer.blake3Root,
                    "sizeBytes": offer.sizeBytes,
                    "blobTicket": offer.blobTicket,
                    "compactUri": offer.compactUri,
                    "qrUri": offer.qrUri
                ])
            } catch {
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func startMeshDropSession(_ call: CAPPluginCall) {
        guard let manifestRoot = call.getString("manifestRoot"), !manifestRoot.isEmpty else {
            call.reject("manifestRoot is required")
            return
        }
        let idleTimeout = UInt64(max(60, call.getInt("idleTimeoutSecs") ?? 600))
        let minBatt = UInt8(max(0, min(100, call.getInt("minBatteryPct") ?? 20)))
        meshQueue.async { [weak self] in
            guard let self else { return }
            do {
                _ = try self.bridgeFacade.startMeshDropSession(
                    manifestRoot: manifestRoot,
                    idleTimeoutSecs: idleTimeout,
                    minBatteryPct: minBatt
                )
                call.resolve([
                    "active": true,
                    "manifestRoot": manifestRoot
                ])
            } catch {
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func stopMeshDropSession(_ call: CAPPluginCall) {
        meshQueue.async { [weak self] in
            guard let self else { return }
            self.bridgeFacade.stopMeshDropSession()
            call.resolve(["active": false])
        }
    }

    @objc public func pullMeshZimIdxRanges(_ call: CAPPluginCall) {
        guard let ticketOrUri = call.getString("ticketOrUri"), !ticketOrUri.isEmpty else {
            call.reject("ticketOrUri is required")
            return
        }
        let zimIdxJson = call.getString("zimIdxJson") ?? "{}"
        let west = call.getDouble("west") ?? -180.0
        let south = call.getDouble("south") ?? -90.0
        let east = call.getDouble("east") ?? 180.0
        let north = call.getDouble("north") ?? 90.0
        let maxZoom = call.getInt("maxZoom").map { UInt32(max(0, $0)) }
        let outDir = call.getString("outDir")

        meshQueue.async { [weak self] in
            guard let self else { return }
            do {
                let summary = try self.bridgeFacade.pullMeshZimIdxRanges(
                    ticketOrUri: ticketOrUri,
                    zimIdxJson: zimIdxJson,
                    west: west,
                    south: south,
                    east: east,
                    north: north,
                    maxZoom: maxZoom,
                    outDir: outDir
                )
                call.resolve([
                    "blake3Root": summary.blake3Root,
                    "tilesExtracted": summary.tilesExtracted,
                    "bytesExtracted": summary.bytesExtracted,
                    "outDir": summary.outDir
                ])
            } catch {
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc public func encodeMeshQr(_ call: CAPPluginCall) {
        guard let payloadJson = call.getString("payloadJson"), !payloadJson.isEmpty else {
            call.reject("payloadJson is required")
            return
        }
        do {
            let encoded = try bridgeFacade.encodeMeshQr(payloadJson: payloadJson)
            call.resolve([
                "uri": encoded.uri,
                "bytes": encoded.bytes,
                "mode": encoded.mode,
                "qrSvg": encoded.qrSvg
            ])
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    @objc public func decodeMeshQr(_ call: CAPPluginCall) {
        guard let uri = call.getString("uri"), !uri.isEmpty else {
            call.reject("uri is required")
            return
        }
        do {
            let payloadJson = try bridgeFacade.decodeMeshQr(uri: uri)
            call.resolve(["payloadJson": payloadJson])
        } catch {
            call.reject(error.localizedDescription)
        }
    }

    private static func resolveLocalPath(_ rawPath: String) -> String {
        if rawPath.hasPrefix("/") {
            return rawPath
        }
        let docs = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        return docs.appendingPathComponent("NoCloud/\(rawPath)").path
    }
}

// MARK: - CoreLocation Single-Fix Plugin (`NoSignalGeolocation`)

@objc(NoSignalGeolocation)
public class NoSignalGeolocationPlugin: CAPPlugin, CAPBridgedPlugin, CLLocationManagerDelegate {
    public let identifier = "NoSignalGeolocation"
    public let jsName = "NoSignalGeolocation"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "getCurrentPosition", returnType: CAPPluginReturnPromise)
    ]

    private var locationManager: CLLocationManager?
    private var pendingCalls: [CAPPluginCall] = []

    @objc public func getCurrentPosition(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            self.pendingCalls.append(call)
            let mgr = self.locationManager ?? CLLocationManager()
            mgr.delegate = self
            mgr.desiredAccuracy = kCLLocationAccuracyBest
            self.locationManager = mgr

            switch mgr.authorizationStatus {
            case .notDetermined:
                mgr.requestWhenInUseAuthorization()
            case .restricted, .denied:
                self.rejectPending("Location permission denied")
            case .authorizedWhenInUse, .authorizedAlways:
                mgr.requestLocation()
            @unknown default:
                mgr.requestLocation()
            }
        }
    }

    public func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        guard !pendingCalls.isEmpty else { return }
        switch manager.authorizationStatus {
        case .authorizedWhenInUse, .authorizedAlways:
            manager.requestLocation()
        case .restricted, .denied:
            rejectPending("Location permission denied")
        case .notDetermined:
            break
        @unknown default:
            rejectPending("Location authorization unavailable")
        }
    }

    public func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let loc = locations.last else {
            rejectPending("No location fix available")
            return
        }
        let fmt = ISO8601DateFormatter()
        let payload: [String: Any] = [
            "lat": loc.coordinate.latitude,
            "lon": loc.coordinate.longitude,
            "altM": loc.verticalAccuracy >= 0 ? loc.altitude : NSNull(),
            "accuracyM": max(0, loc.horizontalAccuracy),
            "speedMps": loc.speed >= 0 ? loc.speed : NSNull(),
            "timestampIso": fmt.string(from: loc.timestamp)
        ]
        let calls = pendingCalls
        pendingCalls.removeAll()
        for c in calls {
            c.resolve(payload)
        }
    }

    public func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        rejectPending(error.localizedDescription)
    }

    private func rejectPending(_ message: String) {
        let calls = pendingCalls
        pendingCalls.removeAll()
        for c in calls {
            c.reject(message)
        }
    }
}

// MARK: - AVFoundation QR Scanner Plugin (`NoSignalBarcode`)

@objc(NoSignalBarcode)
public class NoSignalBarcodePlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "NoSignalBarcode"
    public let jsName = "NoSignalBarcode"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "scanQrTicket", returnType: CAPPluginReturnPromise)
    ]

    @objc public func scanQrTicket(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            #if targetEnvironment(simulator)
            call.reject("Camera QR scanner is unavailable in iOS Simulator; paste a ticket URI instead.")
            return
            #else
            guard let device = AVCaptureDevice.default(for: .video) else {
                call.reject("No camera available on this device.")
                return
            }
            let authStatus = AVCaptureDevice.authorizationStatus(for: .video)
            let presentScanner = {
                guard let presenter = self.bridge?.viewController else {
                    call.reject("Bridge view controller unavailable")
                    return
                }
                let scanner = QrScannerViewController(device: device) { result in
                    switch result {
                    case .success(let value):
                        call.resolve(["rawValue": value])
                    case .failure(let error):
                        call.reject(error.localizedDescription)
                    }
                }
                scanner.modalPresentationStyle = .fullScreen
                presenter.present(scanner, animated: true)
            }
            switch authStatus {
            case .authorized:
                presentScanner()
            case .notDetermined:
                AVCaptureDevice.requestAccess(for: .video) { granted in
                    DispatchQueue.main.async {
                        if granted {
                            presentScanner()
                        } else {
                            call.reject("Camera permission denied")
                        }
                    }
                }
            default:
                call.reject("Camera permission denied")
            }
            #endif
        }
    }
}

#if !targetEnvironment(simulator)
private final class QrScannerViewController: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
    private let device: AVCaptureDevice
    private let completion: (Result<String, Error>) -> Void
    private var captureSession: AVCaptureSession?
    private var previewLayer: AVCaptureVideoPreviewLayer?
    private var didFinish = false

    init(device: AVCaptureDevice, completion: @escaping (Result<String, Error>) -> Void) {
        self.device = device
        self.completion = completion
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) {
        return nil
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor(red: 0.067, green: 0.082, blue: 0.075, alpha: 1.0)

        let session = AVCaptureSession()
        do {
            let input = try AVCaptureDeviceInput(device: device)
            guard session.canAddInput(input) else {
                finish(.failure(NSError(domain: "NoSignalBarcode", code: 1, userInfo: [NSLocalizedDescriptionKey: "Cannot attach camera input"])))
                return
            }
            session.addInput(input)

            let output = AVCaptureMetadataOutput()
            guard session.canAddOutput(output) else {
                finish(.failure(NSError(domain: "NoSignalBarcode", code: 2, userInfo: [NSLocalizedDescriptionKey: "Cannot attach QR metadata output"])))
                return
            }
            session.addOutput(output)
            output.setMetadataObjectsDelegate(self, queue: .main)
            output.metadataObjectTypes = [.qr]

            let preview = AVCaptureVideoPreviewLayer(session: session)
            preview.videoGravity = .resizeAspectFill
            preview.frame = view.bounds
            view.layer.addSublayer(preview)
            self.previewLayer = preview
            self.captureSession = session

            addCancelButton()
            DispatchQueue.global(qos: .userInitiated).async {
                session.startRunning()
            }
        } catch {
            finish(.failure(error))
        }
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
    }

    private func addCancelButton() {
        let button = UIButton(type: .system)
        button.setTitle("Cancel", for: .normal)
        button.setTitleColor(.white, for: .normal)
        button.backgroundColor = UIColor.black.withAlphaComponent(0.65)
        button.layer.cornerRadius = 10
        button.translatesAutoresizingMaskIntoConstraints = false
        button.addTarget(self, action: #selector(handleCancel), for: .touchUpInside)
        view.addSubview(button)
        NSLayoutConstraint.activate([
            button.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 16),
            button.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor, constant: -16),
            button.widthAnchor.constraint(equalToConstant: 88),
            button.heightAnchor.constraint(equalToConstant: 40)
        ])
    }

    @objc private func handleCancel() {
        finish(.failure(NSError(domain: "NoSignalBarcode", code: 3, userInfo: [NSLocalizedDescriptionKey: "QR scan cancelled"])))
    }

    func metadataOutput(_ output: AVCaptureMetadataOutput, didOutput metadataObjects: [AVMetadataObject], from connection: AVCaptureConnection) {
        guard let obj = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
              let value = obj.stringValue,
              !value.isEmpty else { return }
        finish(.success(value))
    }

    private func finish(_ result: Result<String, Error>) {
        guard !didFinish else { return }
        didFinish = true
        captureSession?.stopRunning()
        dismiss(animated: true) {
            self.completion(result)
        }
    }
}
#endif
