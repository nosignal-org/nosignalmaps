import Foundation
import NoSignalLoopbackCore
#if canImport(Network)
import Network
#endif
#if canImport(NetworkExtension) && os(iOS)
import NetworkExtension
#endif
#if canImport(MultipeerConnectivity)
import MultipeerConnectivity
#endif
#if canImport(UIKit) && os(iOS)
import UIKit
#endif
#if canImport(LocalAuthentication)
import LocalAuthentication
#endif

public struct DropBiometricAuthResult: Sendable, Codable {
    public let authenticated: Bool
    public let method: String
    public let error: String?

    public init(authenticated: Bool, method: String, error: String? = nil) {
        self.authenticated = authenticated
        self.method = method
        self.error = error
    }

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "authenticated": authenticated,
            "method": method
        ]
        if let error { dict["error"] = error }
        return dict
    }
}

public struct DropHotspotJoinResult: Sendable, Codable {
    public let joined: Bool
    public let ssid: String
    public let joinOnce: Bool
    public let method: String
    public let error: String?

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "joined": joined,
            "ssid": ssid,
            "joinOnce": joinOnce,
            "method": method
        ]
        if let error { dict["error"] = error }
        return dict
    }
}

public struct DropMultipeerState: Sendable, Codable {
    public let active: Bool
    public let serviceType: String
    public let missionName: String?
    public let manifestRoot: String?
    public let peerCount: Int
    public let connectedPeers: [String]
    public let bytesTransferred: UInt64

    public func toDictionary() -> [String: Any] {
        var dict: [String: Any] = [
            "active": active,
            "serviceType": serviceType,
            "peerCount": peerCount,
            "connectedPeers": connectedPeers,
            "bytesTransferred": bytesTransferred
        ]
        if let missionName { dict["missionName"] = missionName }
        if let manifestRoot { dict["manifestRoot"] = manifestRoot }
        return dict
    }
}

public struct DropTransportState: Sendable, Codable {
    public let onSharedLan: Bool
    public let hasCellSignal: Bool
    public let transport: String
    public let discovery: String
    public let requiresHotspot: Bool
    public let embedWifiTuple: Bool
    public let supportsOneScanQr: Bool
    public let stockCameraFallback: Bool
    public let fallbackHttpPath: String
    public let multipeerActive: Bool
    public let peerCount: Int

    public func toDictionary() -> [String: Any] {
        [
            "onSharedLan": onSharedLan,
            "hasCellSignal": hasCellSignal,
            "transport": transport,
            "discovery": discovery,
            "requiresHotspot": requiresHotspot,
            "embedWifiTuple": embedWifiTuple,
            "supportsOneScanQr": supportsOneScanQr,
            "stockCameraFallback": stockCameraFallback,
            "fallbackHttpPath": fallbackHttpPath,
            "multipeerActive": multipeerActive,
            "peerCount": peerCount
        ]
    }
}

public struct DropBatteryState: Sendable, Codable {
    public let batteryPct: Double
    public let charging: Bool
    public let idleSeconds: Double
    public let allowSeeding: Bool
    public let shouldStop: Bool
    public let reasons: [String]
    public let warnings: [String]
    public let idleLimitSeconds: Double
    public let minBatteryPct: Double
    public let keepAwakeActive: Bool

    public func toDictionary() -> [String: Any] {
        [
            "batteryPct": batteryPct,
            "charging": charging,
            "idleSeconds": idleSeconds,
            "allowSeeding": allowSeeding,
            "shouldStop": shouldStop,
            "reasons": reasons,
            "warnings": warnings,
            "idleLimitSeconds": idleLimitSeconds,
            "minBatteryPct": minBatteryPct,
            "keepAwakeActive": keepAwakeActive
        ]
    }
}

/// Manages iOS native NoSignalDrop transport:
/// - `NEHotspotConfigurationManager` 1-scan auto-join (`joinOnce = true`)
/// - `NWPathMonitor` LAN vs cellular/off-grid detection
/// - `MultipeerConnectivity` (`serviceType: "nosignaldrop"`) zero-cell iOS ↔ iOS peer discovery & chunk streaming
/// - `UIApplication.isIdleTimerDisabled` keep-awake & `UIDevice` battery guardrail watcher (`600 s` idle, `< 20%` unplugged)
public final class NoSignalDropManager: NSObject, @unchecked Sendable {
    public static let shared = NoSignalDropManager()
    public static let multipeerServiceType = "nosignaldrop"

    private let lock = NSLock()
    private var onSharedLan = false
    private var hasCellSignal = false
    private var networkSatisfied = true
    private var networkConnectionType = "unknown"
    private var networkIsExpensive = false
    private var networkIsConstrained = false
    private var pathMonitorStarted = false

    private var multipeerActive = false
    private var activeMissionName: String?
    private var activeManifestRoot: String?
    private var connectedPeerNames: [String] = []
    private var bytesTransferred: UInt64 = 0
    private var lastActivityDate = Date()
    private var keepAwakeActive = false
    private var guardrailTimer: DispatchSourceTimer?

    public var onChunkReceived: ((String, Data) -> Void)?
    public var onGuardrailStop: ((MobileShareGuardrailStatus) -> Void)?

    #if canImport(Network)
    private let pathMonitor = NWPathMonitor()
    private let pathQueue = DispatchQueue(label: "org.nosignalmaps.app.drop.path")
    #endif

    #if canImport(MultipeerConnectivity)
    private var peerID: MCPeerID?
    private var session: MCSession?
    private var advertiser: MCNearbyServiceAdvertiser?
    private var browser: MCNearbyServiceBrowser?
    #endif

    private let timerQueue = DispatchQueue(label: "org.nosignalmaps.app.drop.guardrails")

    public override init() {
        super.init()
        startPathMonitoringIfNeeded()
    }

    // MARK: - Network Path Monitoring (`lan_direct` vs off-grid)

    public func startPathMonitoringIfNeeded() {
        lock.lock()
        guard !pathMonitorStarted else {
            lock.unlock()
            return
        }
        pathMonitorStarted = true
        lock.unlock()

        #if canImport(Network)
        pathMonitor.pathUpdateHandler = { [weak self] path in
            guard let self else { return }
            let wifi = path.usesInterfaceType(.wifi)
            let ethernet = path.usesInterfaceType(.wiredEthernet)
            let cellular = path.usesInterfaceType(.cellular)
            let satisfied = path.status == .satisfied
            let connType: String
            if !satisfied {
                connType = "none"
            } else if wifi {
                connType = "wifi"
            } else if ethernet {
                connType = "ethernet"
            } else if cellular {
                connType = "cellular"
            } else {
                connType = "unknown"
            }
            let expensive = path.isExpensive || cellular
            let constrained = path.isConstrained
            self.lock.lock()
            self.onSharedLan = satisfied && (wifi || ethernet)
            self.hasCellSignal = satisfied && cellular
            self.networkSatisfied = satisfied
            self.networkConnectionType = connType
            self.networkIsExpensive = expensive
            self.networkIsConstrained = constrained
            self.lock.unlock()
        }
        pathMonitor.start(queue: pathQueue)
        #endif
    }

    public func currentNetworkStatus() -> DeviceNetworkStatus {
        startPathMonitoringIfNeeded()
        #if canImport(Network)
        let livePath = pathMonitor.currentPath
        let satisfied = livePath.status == .satisfied
        let wifi = livePath.usesInterfaceType(.wifi)
        let ethernet = livePath.usesInterfaceType(.wiredEthernet)
        let cellular = livePath.usesInterfaceType(.cellular)
        if livePath.status != .unsatisfied || wifi || ethernet || cellular {
            let connType: String
            if !satisfied {
                connType = "none"
            } else if wifi {
                connType = "wifi"
            } else if ethernet {
                connType = "ethernet"
            } else if cellular {
                connType = "cellular"
            } else {
                connType = "unknown"
            }
            let expensive = livePath.isExpensive || cellular
            let constrained = livePath.isConstrained
            return DeviceNetworkStatus(
                connectionType: connType,
                isExpensive: expensive,
                isConstrained: constrained,
                isMetered: expensive || constrained,
                connected: satisfied
            )
        }
        #endif
        lock.lock()
        let conn = networkConnectionType
        let expensive = networkIsExpensive
        let constrained = networkIsConstrained
        let satisfiedCached = networkSatisfied
        lock.unlock()
        return DeviceNetworkStatus(
            connectionType: conn,
            isExpensive: expensive,
            isConstrained: constrained,
            isMetered: expensive || constrained || conn == "cellular",
            connected: satisfiedCached && conn != "none"
        )
    }

    public func currentTransportState() -> DropTransportState {
        startPathMonitoringIfNeeded()
        lock.lock()
        let lan = onSharedLan
        let cell = hasCellSignal
        let mpActive = multipeerActive
        let peers = connectedPeerNames.count
        lock.unlock()

        let plan = (try? FieldTransportSelector.select(
            platform: "ios",
            onSharedLan: lan,
            hasCellSignal: cell
        )) ?? FieldTransportPlan(
            platform: "ios",
            transport: "ios_guided_hotspot_or_multipeer",
            discovery: "multipeer_or_guided_wifi",
            hotspotApi: "NEHotspotConfigurationManager",
            peerFallback: "MultipeerConnectivity",
            requiresCellSignal: false,
            requiresHotspot: true,
            embedWifiTuple: true,
            personalHotspotAvailable: cell,
            supportsOneScanQr: true,
            fallbackHttpPath: MissionDropConstants.fallbackHttpPath,
            stockCameraFallback: true,
            hasCellSignal: cell
        )

        return DropTransportState(
            onSharedLan: lan,
            hasCellSignal: cell,
            transport: plan.transport,
            discovery: plan.discovery,
            requiresHotspot: plan.requiresHotspot,
            embedWifiTuple: plan.embedWifiTuple,
            supportsOneScanQr: plan.supportsOneScanQr,
            stockCameraFallback: plan.stockCameraFallback,
            fallbackHttpPath: plan.fallbackHttpPath,
            multipeerActive: mpActive,
            peerCount: peers
        )
    }

    // MARK: - 1-Scan Wi-Fi Auto-Join (`NEHotspotConfigurationManager`)

    public func joinDropHotspot(
        ssid: String,
        password: String,
        security: String = "WPA2",
        completion: @escaping @Sendable (DropHotspotJoinResult) -> Void
    ) {
        let spec = WifiHotspotSpec(ssid: ssid, password: password, security: security)
        do {
            try spec.validate()
        } catch {
            completion(
                DropHotspotJoinResult(
                    joined: false,
                    ssid: ssid,
                    joinOnce: true,
                    method: "NEHotspotConfigurationManager",
                    error: error.localizedDescription
                )
            )
            return
        }

        #if canImport(NetworkExtension) && os(iOS)
        let config: NEHotspotConfiguration
        if spec.security == "nopass" || spec.password.isEmpty {
            config = NEHotspotConfiguration(ssid: spec.ssid)
        } else {
            config = NEHotspotConfiguration(ssid: spec.ssid, passphrase: spec.password, isWEP: false)
        }
        config.joinOnce = true

        NEHotspotConfigurationManager.shared.apply(config) { error in
            if let nsErr = error as NSError? {
                let alreadyJoined = (nsErr.domain == NEHotspotConfigurationErrorDomain &&
                    nsErr.code == NEHotspotConfigurationError.alreadyAssociated.rawValue)
                completion(
                    DropHotspotJoinResult(
                        joined: alreadyJoined,
                        ssid: spec.ssid,
                        joinOnce: true,
                        method: "NEHotspotConfigurationManager",
                        error: alreadyJoined ? nil : nsErr.localizedDescription
                    )
                )
                return
            }
            completion(
                DropHotspotJoinResult(
                    joined: true,
                    ssid: spec.ssid,
                    joinOnce: true,
                    method: "NEHotspotConfigurationManager",
                    error: nil
                )
            )
        }
        #else
        completion(
            DropHotspotJoinResult(
                joined: false,
                ssid: spec.ssid,
                joinOnce: true,
                method: "unsupported_platform",
                error: "NEHotspotConfigurationManager is only available on iOS"
            )
        )
        #endif
    }

    // MARK: - MultipeerConnectivity (`serviceType: "nosignaldrop"`)

    public func startMultipeerDrop(
        missionName: String? = nil,
        manifestRoot: String? = nil
    ) -> DropMultipeerState {
        let battery = currentBatteryState()
        guard battery.allowSeeding else {
            return currentMultipeerState()
        }

        lock.lock()
        activeMissionName = missionName
        activeManifestRoot = manifestRoot
        lastActivityDate = Date()
        bytesTransferred = 0
        multipeerActive = true
        lock.unlock()

        setKeepAwake(true)
        startGuardrailWatcher()

        #if canImport(MultipeerConnectivity)
        let displayName = Self.localPeerDisplayName()
        let peer = MCPeerID(displayName: displayName)
        let mcSession = MCSession(peer: peer, securityIdentity: nil, encryptionPreference: .required)
        mcSession.delegate = self

        var discoveryInfo: [String: String] = ["v": "1"]
        if let missionName, !missionName.isEmpty {
            discoveryInfo["n"] = String(missionName.prefix(32))
        }
        if let manifestRoot, manifestRoot.count == 64 {
            discoveryInfo["m"] = String(manifestRoot.prefix(16))
        }

        let adv = MCNearbyServiceAdvertiser(
            peer: peer,
            discoveryInfo: discoveryInfo,
            serviceType: Self.multipeerServiceType
        )
        adv.delegate = self

        let brw = MCNearbyServiceBrowser(
            peer: peer,
            serviceType: Self.multipeerServiceType
        )
        brw.delegate = self

        lock.lock()
        self.peerID = peer
        self.session = mcSession
        self.advertiser = adv
        self.browser = brw
        lock.unlock()

        adv.startAdvertisingPeer()
        brw.startBrowsingForPeers()
        #endif

        return currentMultipeerState()
    }

    public func stopMultipeerDrop() -> DropMultipeerState {
        #if canImport(MultipeerConnectivity)
        lock.lock()
        let adv = advertiser
        let brw = browser
        let sess = session
        advertiser = nil
        browser = nil
        session = nil
        peerID = nil
        connectedPeerNames = []
        multipeerActive = false
        lock.unlock()

        adv?.stopAdvertisingPeer()
        brw?.stopBrowsingForPeers()
        sess?.disconnect()
        #else
        lock.lock()
        connectedPeerNames = []
        multipeerActive = false
        lock.unlock()
        #endif

        stopGuardrailWatcher()
        setKeepAwake(false)
        return currentMultipeerState()
    }

    /// Streams a raw chunk payload to all connected MultipeerConnectivity peers.
    @discardableResult
    public func broadcastChunk(_ data: Data) -> Bool {
        #if canImport(MultipeerConnectivity)
        lock.lock()
        guard let sess = session, !sess.connectedPeers.isEmpty else {
            lock.unlock()
            return false
        }
        let targets = sess.connectedPeers
        lock.unlock()

        do {
            try sess.send(data, toPeers: targets, with: .reliable)
            recordTransferActivity(bytes: UInt64(data.count))
            return true
        } catch {
            return false
        }
        #else
        _ = data
        return false
        #endif
    }

    public func currentMultipeerState() -> DropMultipeerState {
        lock.lock()
        defer { lock.unlock() }
        return DropMultipeerState(
            active: multipeerActive,
            serviceType: Self.multipeerServiceType,
            missionName: activeMissionName,
            manifestRoot: activeManifestRoot,
            peerCount: connectedPeerNames.count,
            connectedPeers: connectedPeerNames,
            bytesTransferred: bytesTransferred
        )
    }

    public func recordTransferActivity(bytes: UInt64) {
        lock.lock()
        lastActivityDate = Date()
        bytesTransferred += bytes
        lock.unlock()
    }

    // MARK: - Offline Operator Biometric Authentication

    /// Prompts offline Face ID / Touch ID with automatic device passcode fallback.
    public func authenticateOperator(
        reason: String = "Authenticate to unlock local map controls",
        completion: @escaping @Sendable (DropBiometricAuthResult) -> Void
    ) {
        let trimmedReason = reason.trimmingCharacters(in: .whitespacesAndNewlines)
        let effectiveReason = trimmedReason.isEmpty
            ? "Authenticate to unlock local map controls"
            : trimmedReason

        #if canImport(LocalAuthentication)
        let context = LAContext()
        var authError: NSError?
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &authError) else {
            completion(
                DropBiometricAuthResult(
                    authenticated: false,
                    method: "LAContext.deviceOwnerAuthentication",
                    error: authError?.localizedDescription ?? "Device authentication is unavailable"
                )
            )
            return
        }

        context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: effectiveReason) { success, evalError in
            if success {
                completion(
                    DropBiometricAuthResult(
                        authenticated: true,
                        method: "LAContext.deviceOwnerAuthentication",
                        error: nil
                    )
                )
            } else {
                completion(
                    DropBiometricAuthResult(
                        authenticated: false,
                        method: "LAContext.deviceOwnerAuthentication",
                        error: evalError?.localizedDescription ?? "Operator authentication failed"
                    )
                )
            }
        }
        #else
        completion(
            DropBiometricAuthResult(
                authenticated: false,
                method: "unsupported_platform",
                error: "LocalAuthentication is unavailable on this platform"
            )
        )
        #endif
    }

    // MARK: - Keep-Awake & Battery Guardrails (`600 s` idle, `< 20%` unplugged)

    public func currentBatteryState() -> DropBatteryState {
        var batteryPct = 100.0
        var isCharging = true

        #if canImport(UIKit) && os(iOS)
        let readBlock = { () -> (Double, Bool) in
            let device = UIDevice.current
            if !device.isBatteryMonitoringEnabled {
                device.isBatteryMonitoringEnabled = true
            }
            let level = device.batteryLevel
            let pct = level < 0 ? 100.0 : Double(level * 100.0)
            let charging = (device.batteryState == .charging || device.batteryState == .full)
            return (min(100.0, max(0.0, pct)), charging)
        }
        if Thread.isMainThread {
            (batteryPct, isCharging) = readBlock()
        } else {
            DispatchQueue.main.sync {
                (batteryPct, isCharging) = readBlock()
            }
        }
        #endif

        lock.lock()
        let idleSeconds = max(0.0, Date().timeIntervalSince(lastActivityDate))
        let awake = keepAwakeActive
        lock.unlock()

        let status = (try? MobileShareGuardrails.evaluate(
            idleSeconds: idleSeconds,
            batteryPct: batteryPct,
            isCharging: isCharging
        )) ?? MobileShareGuardrailStatus(
            allowSeeding: false,
            shouldStop: true,
            reasons: ["guardrail_eval_error"],
            warnings: [],
            idleSeconds: idleSeconds,
            batteryPct: batteryPct,
            charging: isCharging,
            idleLimitSeconds: MissionDropConstants.mobileIdleAutoStopSeconds,
            minBatteryPct: MissionDropConstants.mobileMinBatteryPct
        )

        return DropBatteryState(
            batteryPct: status.batteryPct,
            charging: status.charging,
            idleSeconds: status.idleSeconds,
            allowSeeding: status.allowSeeding,
            shouldStop: status.shouldStop,
            reasons: status.reasons,
            warnings: status.warnings,
            idleLimitSeconds: status.idleLimitSeconds,
            minBatteryPct: status.minBatteryPct,
            keepAwakeActive: awake
        )
    }

    private func setKeepAwake(_ enabled: Bool) {
        lock.lock()
        keepAwakeActive = enabled
        lock.unlock()
        #if canImport(UIKit) && os(iOS)
        DispatchQueue.main.async {
            UIApplication.shared.isIdleTimerDisabled = enabled
        }
        #endif
    }

    private func startGuardrailWatcher() {
        stopGuardrailWatcher()
        let timer = DispatchSource.makeTimerSource(queue: timerQueue)
        timer.schedule(deadline: .now() + 15, repeating: 15)
        timer.setEventHandler { [weak self] in
            guard let self else { return }
            let state = self.currentBatteryState()
            if state.shouldStop {
                _ = self.stopMultipeerDrop()
                if let status = try? MobileShareGuardrails.evaluate(
                    idleSeconds: state.idleSeconds,
                    batteryPct: state.batteryPct,
                    isCharging: state.charging
                ) {
                    self.onGuardrailStop?(status)
                }
            }
        }
        lock.lock()
        guardrailTimer = timer
        lock.unlock()
        timer.resume()
    }

    private func stopGuardrailWatcher() {
        lock.lock()
        let timer = guardrailTimer
        guardrailTimer = nil
        lock.unlock()
        timer?.cancel()
    }

    #if canImport(MultipeerConnectivity)
    private static func localPeerDisplayName() -> String {
        #if canImport(UIKit) && os(iOS)
        if Thread.isMainThread {
            return String(UIDevice.current.name.prefix(32))
        }
        var name = "NoSignalDrop-iOS"
        DispatchQueue.main.sync {
            name = String(UIDevice.current.name.prefix(32))
        }
        return name
        #else
        return String((Host.current().localizedName ?? "NoSignalDrop-macOS").prefix(32))
        #endif
    }
    #endif
}

#if canImport(MultipeerConnectivity)
extension NoSignalDropManager: MCSessionDelegate {
    public func session(_ session: MCSession, peer peerID: MCPeerID, didChange state: MCSessionState) {
        lock.lock()
        let peers = session.connectedPeers.map(\.displayName)
        connectedPeerNames = peers
        if state == .connected {
            lastActivityDate = Date()
        }
        lock.unlock()
    }

    public func session(_ session: MCSession, didReceive data: Data, fromPeer peerID: MCPeerID) {
        recordTransferActivity(bytes: UInt64(data.count))
        onChunkReceived?(peerID.displayName, data)
    }

    public func session(
        _ session: MCSession,
        didReceive stream: InputStream,
        withName streamName: String,
        fromPeer peerID: MCPeerID
    ) {
        recordTransferActivity(bytes: 0)
        stream.open()
        defer { stream.close() }
        var buffer = [UInt8](repeating: 0, count: MissionDropConstants.baoChunkGroupBytes)
        while stream.hasBytesAvailable {
            let read = stream.read(&buffer, maxLength: buffer.count)
            if read <= 0 { break }
            let chunk = Data(buffer[0..<read])
            recordTransferActivity(bytes: UInt64(read))
            onChunkReceived?(peerID.displayName, chunk)
        }
    }

    public func session(
        _ session: MCSession,
        didStartReceivingResourceWithName resourceName: String,
        fromPeer peerID: MCPeerID,
        with progress: Progress
    ) {
        recordTransferActivity(bytes: 0)
    }

    public func session(
        _ session: MCSession,
        didFinishReceivingResourceWithName resourceName: String,
        fromPeer peerID: MCPeerID,
        at localURL: URL?,
        withError error: Error?
    ) {
        guard error == nil, let localURL else { return }
        if let attrs = try? FileManager.default.attributesOfItem(atPath: localURL.path),
           let size = attrs[.size] as? UInt64
        {
            recordTransferActivity(bytes: size)
        }
    }
}

extension NoSignalDropManager: MCNearbyServiceAdvertiserDelegate {
    public func advertiser(
        _ advertiser: MCNearbyServiceAdvertiser,
        didReceiveInvitationFromPeer peerID: MCPeerID,
        withContext context: Data?,
        invitationHandler: @escaping (Bool, MCSession?) -> Void
    ) {
        lock.lock()
        let sess = multipeerActive ? session : nil
        lock.unlock()
        invitationHandler(sess != nil, sess)
    }
}

extension NoSignalDropManager: MCNearbyServiceBrowserDelegate {
    public func browser(
        _ browser: MCNearbyServiceBrowser,
        foundPeer peerID: MCPeerID,
        withDiscoveryInfo info: [String: String]?
    ) {
        lock.lock()
        guard multipeerActive, let sess = session else {
            lock.unlock()
            return
        }
        lock.unlock()
        browser.invitePeer(peerID, to: sess, withContext: nil, timeout: 15)
    }

    public func browser(_ browser: MCNearbyServiceBrowser, lostPeer peerID: MCPeerID) {
        lock.lock()
        connectedPeerNames.removeAll { $0 == peerID.displayName }
        lock.unlock()
    }
}
#endif
