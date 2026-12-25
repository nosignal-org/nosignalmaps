import Capacitor
import UIKit

/// Custom Capacitor bridge view controller registering NoSignalMaps native plugins
/// and forwarding `nosignalmaps://`, `nosignalmesh://`, and legacy `terrazim://`
/// deep links into the WebView via `window` event `nosignalDeepLink` (matching Android `MainActivity.kt`).
class NoSignalBridgeViewController: CAPBridgeViewController {
    private let obsidianForest = UIColor(red: 0.067, green: 0.082, blue: 0.075, alpha: 1.0)
    static let webBridgeReadyNotification = Notification.Name("org.nosignalmaps.webBridgeReady")
    private static let allowedDeepLinkSchemes: Set<String> = ["nosignalmaps", "nosignalmesh", "terrazim"]
    private static weak var activeInstance: NoSignalBridgeViewController?
    private static var pendingDeepLinkUri: String?
    private var webBridgeReady = false

    override open var preferredStatusBarStyle: UIStatusBarStyle {
        .lightContent
    }

    override open func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = obsidianForest
        webView?.isOpaque = false
        webView?.backgroundColor = obsidianForest
        webView?.scrollView.backgroundColor = obsidianForest
        webView?.scrollView.contentInsetAdjustmentBehavior = .never
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleWebBridgeReady),
            name: Self.webBridgeReadyNotification,
            object: nil
        )
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
    }

    override open func capacitorDidLoad() {
        super.capacitorDidLoad()
        Self.activeInstance = self
        bridge?.registerPluginInstance(NoSignalBridgePlugin())
        bridge?.registerPluginInstance(NoSignalGeolocationPlugin())
        bridge?.registerPluginInstance(NoSignalBarcodePlugin())
    }

    override open func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        Self.activeInstance = self
        if webBridgeReady {
            flushPendingDeepLinkIfReady()
        }
    }

    @objc private func handleWebBridgeReady() {
        DispatchQueue.main.async {
            self.webBridgeReady = true
            self.flushPendingDeepLinkIfReady()
        }
    }

    static func enqueueDeepLink(_ url: URL) {
        guard let scheme = url.scheme?.lowercased(), allowedDeepLinkSchemes.contains(scheme) else {
            return
        }
        let uriStr = url.absoluteString
        DispatchQueue.main.async {
            pendingDeepLinkUri = uriStr
            activeInstance?.flushPendingDeepLinkIfReady()
        }
    }

    private func flushPendingDeepLinkIfReady() {
        guard webBridgeReady,
              let bridge = self.bridge,
              bridge.webView != nil,
              let uri = Self.pendingDeepLinkUri else {
            return
        }
        Self.pendingDeepLinkUri = nil
        let payloadObj: [String: String] = ["uri": uri]
        guard let data = try? JSONSerialization.data(withJSONObject: payloadObj, options: []),
              let jsonStr = String(data: data, encoding: .utf8) else {
            return
        }
        bridge.triggerWindowJSEvent(eventName: "nosignalDeepLink", data: jsonStr)
    }
}
