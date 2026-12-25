import Foundation
import XCTest

/// Real End-to-End Mobile CUJ Validation Suite for NoSignalMaps (`org.nosignalmaps.app`).
///
/// Exercises the compiled iOS app inside the iOS Simulator against a live local
/// `nosignalmesh-node` (via Bonjour mDNS or configured `CUJ_LAN_SERVER_URL`) with
/// zero mocks. Designed to be orchestrated by `scripts/run_mobile_cuj_validation.py`
/// or invoked directly via `xcodebuild test -only-testing:AppUITests/MobileCujUITests`.
///
/// Environment variables (forwarded via `TEST_RUNNER_<NAME>` in `xcodebuild test`):
/// - `CUJ_LAN_SERVER_URL`: Optional explicit LAN/mesh server base URL (e.g. `http://127.0.0.1:8095`)
/// - `CUJ_TEST_PACK_QUERY`: Optional offline gazetteer query for CUJ-3 area slice (default: `"Zion"`)
/// - `CUJ_FULL_PACK_FILTER`: Optional pack title/filename substring for CUJ-4 full `.zim` download
/// - `CUJ_SKIP_OFFLAN_R2`: Set `"1"` to skip off-LAN R2 checks
/// - `CUJ_REQUIRE_LAN`: Set `"1"` to fail CUJ-2/3/4 if no LAN/Bonjour server is reachable
final class MobileCujUITests: XCTestCase {
    private var app: XCUIApplication!
    private var permissionMonitor: NSObjectProtocol?
    private var allowPermissionAlerts = false

    // MARK: - Environment Configuration

    private func env(_ key: String) -> String? {
        let map = ProcessInfo.processInfo.environment
        for candidate in [key, "TEST_RUNNER_\(key)"] {
            if let value = map[candidate]?.trimmingCharacters(in: .whitespacesAndNewlines), !value.isEmpty {
                return value
            }
        }
        return nil
    }

    private var lanServerUrl: String? { env("CUJ_LAN_SERVER_URL") }
    private var packQuery: String { env("CUJ_TEST_PACK_QUERY") ?? "Zion" }
    private var fullPackFilter: String? { env("CUJ_FULL_PACK_FILTER") }
    private var skipOfflanR2: Bool { env("CUJ_SKIP_OFFLAN_R2") == "1" }
    private var requireLanServer: Bool { env("CUJ_REQUIRE_LAN") == "1" || lanServerUrl != nil }

    // MARK: - Lifecycle

    override func setUpWithError() throws {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .portrait
        app = XCUIApplication(bundleIdentifier: "org.nosignalmaps.app")
        allowPermissionAlerts = false

        permissionMonitor = addUIInterruptionMonitor(withDescription: "iOS System Permission Alerts") { [weak self] alert in
            guard self?.allowPermissionAlerts == true else { return false }
            let allow = alert.buttons.matching(
                NSPredicate(format: "label IN {'Allow', 'Allow While Using App', 'OK', 'Allow Once'}")
            ).firstMatch
            if allow.exists {
                allow.tap()
                return true
            }
            return false
        }
    }

    override func tearDownWithError() throws {
        if let monitor = permissionMonitor {
            removeUIInterruptionMonitor(monitor)
            permissionMonitor = nil
        }
    }

    // MARK: - Telemetry & Screenshots

    private func captureStep(_ name: String) {
        let shot = XCUIScreen.main.screenshot()
        let attachment = XCTAttachment(screenshot: shot)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    private func emitCujResult(cuj: String, status: String, detail: String) {
        let payload: [String: String] = [
            "cuj": cuj,
            "status": status,
            "detail": detail,
        ]
        if let data = try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys]),
           let json = String(data: data, encoding: .utf8)
        {
            print("[CUJ_RESULT] \(json)")
        } else {
            print("[CUJ_RESULT] {\"cuj\":\"\(cuj)\",\"status\":\"\(status)\"}")
        }
    }

    // MARK: - Element Helpers

    private func waitForWebView(timeout: TimeInterval = 25) -> XCUIElement {
        let wv = app.webViews.firstMatch
        XCTAssertTrue(wv.waitForExistence(timeout: timeout), "WKWebView did not appear within \(timeout)s")
        return wv
    }

    private func anyElement(matching predicate: NSPredicate, root: XCUIElement? = nil) -> XCUIElement {
        let scope = root ?? app!
        return scope.descendants(matching: .any).matching(predicate).firstMatch
    }

    private func button(containing text: String) -> XCUIElement {
        let exact = app.buttons.matching(NSPredicate(format: "label == %@", text)).firstMatch
        if exact.exists { return exact }
        return app.buttons.matching(NSPredicate(format: "label CONTAINS[c] %@", text)).firstMatch
    }

    private func buttonByExactOrContains(_ candidates: [String]) -> XCUIElement {
        for candidate in candidates {
            let exact = app.buttons.matching(NSPredicate(format: "label == %@", candidate)).firstMatch
            if exact.exists { return exact }
        }
        for candidate in candidates {
            let partial = app.buttons.matching(NSPredicate(format: "label CONTAINS[c] %@", candidate)).firstMatch
            if partial.exists { return partial }
        }
        return app.buttons.matching(NSPredicate(format: "label CONTAINS[c] %@", candidates[0])).firstMatch
    }

    private func isOnScreen(_ el: XCUIElement) -> Bool {
        guard el.exists else { return false }
        let frame = el.frame
        let win = app.windows.firstMatch.frame
        guard !frame.isEmpty, !win.isEmpty else { return el.isHittable }
        return frame.minY >= win.minY + 40 && frame.maxY <= win.maxY - 24
    }

    private func toggleElement(containing text: String) -> XCUIElement {
        let sw = app.switches.matching(NSPredicate(format: "label CONTAINS[c] %@", text)).firstMatch
        if sw.exists { return sw }
        let chk = app.checkBoxes.matching(NSPredicate(format: "label CONTAINS[c] %@", text)).firstMatch
        if chk.exists { return chk }
        let lbl = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@", text)).firstMatch
        if lbl.exists { return lbl }
        return anyElement(matching: NSPredicate(format: "label CONTAINS[c] %@", text))
    }

    private func elementIsChecked(_ el: XCUIElement) -> Bool? {
        guard el.exists else { return nil }
        if let str = el.value as? String {
            let lower = str.lowercased()
            if ["1", "true", "on", "checked"].contains(lower) { return true }
            if ["0", "false", "off", "unchecked"].contains(lower) { return false }
        }
        if let num = el.value as? NSNumber {
            return num.boolValue
        }
        if el.isSelected { return true }
        return nil
    }

    @discardableResult
    private func ensureToggle(_ label: String, on desired: Bool) -> Bool {
        let el = toggleElement(containing: label)
        guard el.exists else { return false }
        if let current = elementIsChecked(el), current == desired {
            return true
        }
        tapSafely(el)
        usleep(450_000)
        return true
    }

    private func tapSafely(_ el: XCUIElement) {
        if el.isHittable {
            el.tap()
        } else {
            el.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        }
    }

    private func dismissPermissionAlertIfPresent(timeout: TimeInterval = 2.5) {
        let sb = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let alert = sb.alerts.firstMatch
        if alert.waitForExistence(timeout: timeout) {
            let allowBtn = alert.buttons.matching(
                NSPredicate(format: "label IN {'Allow', 'Allow While Using App', 'OK', 'Allow Once'}")
            ).firstMatch
            if allowBtn.exists {
                allowBtn.tap()
                usleep(500_000)
            }
        }
    }

    private func dismissKeyboardIfPresent() {
        for label in ["Done", "Return", "Go", "Search"] {
            let key = app.keyboards.buttons[label]
            if key.exists && key.isHittable {
                key.tap()
                usleep(300_000)
                return
            }
        }
    }

    private func dismissSetupBannerIfPresent() {
        let dismissBanner = buttonByExactOrContains(["Dismiss banner", "Dismiss update banner"])
        if dismissBanner.exists && dismissBanner.isHittable {
            tapSafely(dismissBanner)
            usleep(300_000)
        }
    }

    private func closeOverlaysIfOpen() {
        for label in ["Close map layers", "Close tactical tools", "Close FieldNotes", "Close panel"] {
            let btn = button(containing: label)
            if btn.exists && btn.isHittable {
                tapSafely(btn)
                usleep(350_000)
            }
        }
    }

    private func openDockTab(_ name: String) -> Bool {
        let closeLayers = button(containing: "Close map layers")
        if closeLayers.exists && closeLayers.isHittable {
            tapSafely(closeLayers)
            usleep(300_000)
        }
        let nav = anyElement(matching: NSPredicate(format: "label CONTAINS[c] 'Primary navigation'"))
        let tab = nav.exists ? nav.buttons[name].firstMatch : app.buttons[name].firstMatch
        if tab.waitForExistence(timeout: 8) {
            tapSafely(tab)
            usleep(600_000)
            return true
        }
        return false
    }

    private func scrollInBottomSheet(
        until predicate: () -> XCUIElement,
        maxSwipes: Int = 8,
        down: Bool = true
    ) -> XCUIElement {
        var el = predicate()
        if el.exists && el.isHittable && isOnScreen(el) { return el }
        let wv = app.webViews.firstMatch
        let startY: CGFloat = down ? 0.78 : 0.56
        let endY: CGFloat = down ? 0.48 : 0.80
        let start = wv.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: startY))
        let end = wv.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: endY))
        for _ in 0..<maxSwipes {
            start.press(forDuration: 0.05, thenDragTo: end)
            usleep(400_000)
            el = predicate()
            if el.exists && el.isHittable && isOnScreen(el) { return el }
        }
        return el
    }

    private func findSearchInput() -> XCUIElement {
        let sf = app.searchFields.firstMatch
        if sf.exists { return sf }
        let byPlaceholder = app.textFields.matching(
            NSPredicate(format: "placeholderValue CONTAINS[c] 'Search places'")
        ).firstMatch
        if byPlaceholder.exists { return byPlaceholder }
        return anyElement(matching: NSPredicate(format: "placeholderValue CONTAINS[c] 'Search places'"))
    }

    private func findMapServerUrlInput() -> XCUIElement {
        let byPlaceholder = app.textFields.matching(
            NSPredicate(format: "placeholderValue CONTAINS[c] 'Map Server URL'")
        ).firstMatch
        if byPlaceholder.exists { return byPlaceholder }
        let byValue = app.textFields.matching(
            NSPredicate(format: "value CONTAINS[c] 'http' OR value CONTAINS[c] 'nosignalmesh'")
        ).firstMatch
        if byValue.exists { return byValue }
        return anyElement(matching: NSPredicate(format: "placeholderValue CONTAINS[c] 'Map Server URL'"))
    }

    private func clearAndType(_ field: XCUIElement, text: String) {
        // Tap near the right edge so the caret lands at the end of existing text
        field.coordinate(withNormalizedOffset: CGVector(dx: 0.94, dy: 0.5)).tap()
        usleep(400_000)
        for _ in 0..<2 {
            guard let existing = field.value as? String, !existing.isEmpty else { break }
            if let ph = field.placeholderValue, existing == ph { break }
            let deletes = String(repeating: XCUIKeyboardKey.delete.rawValue, count: existing.count + 8)
            field.typeText(deletes)
            usleep(250_000)
            field.coordinate(withNormalizedOffset: CGVector(dx: 0.94, dy: 0.5)).tap()
            usleep(200_000)
        }
        field.typeText(text)
        usleep(300_000)
        dismissKeyboardIfPresent()
    }

    private func activeErrorToastText() -> String? {
        let errorPred = NSPredicate(
            format: "label CONTAINS[c] 'Download failed' OR label CONTAINS[c] 'Range slice failed' OR label CONTAINS[c] 'LAN scan failed' OR label CONTAINS[c] 'Map server unreachable' OR label CONTAINS[c] 'Error:'"
        )
        let hit = app.staticTexts.matching(errorPred).firstMatch
        if hit.exists && hit.isHittable {
            return hit.label
        }
        return nil
    }

    private func extractPackCountFromCatalogUI() -> Int {
        // Primary: status text "Found N offline map pack(s)" or "Loaded N available maps"
        let statusPred = NSPredicate(
            format: "label CONTAINS[c] 'offline map pack' OR label CONTAINS[c] 'available map' OR label CONTAINS[c] 'Connected to'"
        )
        for el in app.staticTexts.matching(statusPred).allElementsBoundByIndex {
            let text = el.label
            if let regex = try? NSRegularExpression(pattern: #"(?:Found|Loaded|\()\s*(\d+)\s+(?:offline\s+map|available\s+map|map)"#, options: [.caseInsensitive]),
               let match = regex.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)),
               let numRange = Range(match.range(at: 1), in: text),
               let count = Int(text[numRange])
            {
                return count
            }
        }
        // Fallback: count "Get" buttons inside #maps-catalog-list
        let getButtons = app.buttons.matching(NSPredicate(format: "label == 'Get'")).count
        return getButtons
    }

    private func connectMeshServerAndLoadCatalog(cujTag: String) -> (discoveredCount: Int, packCount: Int, usedUrl: String?) {
        allowPermissionAlerts = true
        let scanBtn = scrollInBottomSheet(until: { self.button(containing: "Scan LAN") }, maxSwipes: 8, down: true)
        var discoveredCount = 0

        if scanBtn.exists {
            tapSafely(scanBtn)
            dismissPermissionAlertIfPresent(timeout: 3.0)
            let scanDeadline = Date().addingTimeInterval(14)
            while Date() < scanDeadline {
                usleep(500_000)
                if !button(containing: "Scanning").exists {
                    break
                }
            }
            sleep(2)
            // Count discovered server chips in #maps-discovered-servers (chips include host:port + maps/Bonjour/LAN)
            let serverChipPred = NSPredicate(
                format: "label CONTAINS[c] ':809' OR label CONTAINS[c] 'Bonjour' OR label CONTAINS[c] ' maps'"
            )
            let chips = app.buttons.matching(serverChipPred)
            discoveredCount = chips.count
            captureStep("\(cujTag)_after_lan_scan")

            // Tap first discovered server chip if present and no manual override forced
            if lanServerUrl == nil && discoveredCount > 0 {
                let firstChip = chips.firstMatch
                if firstChip.exists && firstChip.isHittable {
                    tapSafely(firstChip)
                    sleep(3)
                }
            }
        }

        var usedUrl = lanServerUrl
        var packCount = extractPackCountFromCatalogUI()

        if let explicitUrl = lanServerUrl {
            let urlField = scrollInBottomSheet(until: { self.findMapServerUrlInput() }, maxSwipes: 6, down: false)
            if urlField.exists {
                clearAndType(urlField, text: explicitUrl)
            }
            let browseBtn = scrollInBottomSheet(until: { self.buttonByExactOrContains(["Browse"]) }, maxSwipes: 4, down: true)
            if browseBtn.exists {
                tapSafely(browseBtn)
                // Give Browse time to switch status to "Loading catalog from ..." and fetch large catalogs
                sleep(3)
                let loadingPred = NSPredicate(format: "label CONTAINS[c] 'Loading catalog'")
                let deadline = Date().addingTimeInterval(25)
                while Date() < deadline {
                    let stillLoading = app.staticTexts.matching(loadingPred).firstMatch.exists
                    packCount = extractPackCountFromCatalogUI()
                    if !stillLoading && packCount > 0 { break }
                    sleep(1)
                }
            }
        } else if packCount == 0 {
            let browseBtn = scrollInBottomSheet(until: { self.buttonByExactOrContains(["Browse"]) }, maxSwipes: 4, down: true)
            if browseBtn.exists {
                tapSafely(browseBtn)
                sleep(4)
                packCount = extractPackCountFromCatalogUI()
                usedUrl = findMapServerUrlInput().value as? String
            }
        }

        return (discoveredCount, packCount, usedUrl)
    }

    private func findDownloadAreaButton() -> XCUIElement {
        buttonByExactOrContains([
            "Download PACE Area",
            "Download Both Areas",
            "Download Polygon Area",
            "Download Current View",
            "Download High-Detail Map",
        ])
    }

    private func expandQuickAreaControlsIfNeeded() {
        let dlBtn = findDownloadAreaButton()
        if dlBtn.exists { return }
        let summary = scrollInBottomSheet(
            until: {
                let b = self.button(containing: "Quick Area & Layer Controls")
                if b.exists { return b }
                return self.anyElement(matching: NSPredicate(format: "label CONTAINS[c] 'Quick Area'"))
            },
            maxSwipes: 6,
            down: true
        )
        if summary.exists {
            tapSafely(summary)
            usleep(500_000)
        }
    }

    // MARK: - CUJ-1: Cold Launch & Bundled Offline World Map

    func testCUJ1_ColdLaunchAndBundledWorldMap() throws {
        XCTContext.runActivity(named: "CUJ-1 Cold Launch & Bundled Offline World Map") { _ in
            app.launch()
            let wv = waitForWebView(timeout: 25)
            // Allow MapLibre canvas & bundled offline world basemap tiles to render
            sleep(4)

            let sbAlert = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.firstMatch.exists
            let appAlert = app.alerts.firstMatch.exists
            let searchOk = findSearchInput().waitForExistence(timeout: 8)
            let mapsTabOk = app.buttons["Maps"].waitForExistence(timeout: 6)
            let shareTabOk = app.buttons["Share"].exists
            let teamTabOk = app.buttons["Team"].exists
            let moreTabOk = app.buttons["More"].exists
            let railOk = buttonByExactOrContains(["Toggle map layers panel", "Map Layers", "Locate Me"]).exists

            captureStep("cuj1_cold_launch")

            let ok = wv.exists && !sbAlert && !appAlert && searchOk && mapsTabOk && shareTabOk && teamTabOk && moreTabOk && railOk
            let detail = "webView=\(wv.exists), sbAlert=\(sbAlert), appAlert=\(appAlert), search=\(searchOk), dock=\(mapsTabOk && shareTabOk && teamTabOk && moreTabOk), rail=\(railOk)"
            emitCujResult(cuj: "CUJ-1", status: ok ? "PASS" : "FAIL", detail: detail)
            XCTAssertTrue(ok, "CUJ-1 failed: \(detail)")
        }
    }

    // MARK: - CUJ-2: LAN Scan & Manual Mesh Server Connection

    func testCUJ2_LanScanAndManualMeshServer() throws {
        try XCTContext.runActivity(named: "CUJ-2 LAN Scan & Manual Mesh Server Connection") { _ in
            app.launch()
            _ = waitForWebView(timeout: 25)
            sleep(2)
            dismissSetupBannerIfPresent()

            XCTAssertTrue(openDockTab("Maps"), "Could not open Maps dock tab")
            let (discovered, packCount, usedUrl) = connectMeshServerAndLoadCatalog(cujTag: "cuj2")
            captureStep("cuj2_catalog_loaded")

            let toastErr = activeErrorToastText()
            let ok = packCount > 0 && toastErr == nil
            let detail = "discovered=\(discovered), packCount=\(packCount), url=\(usedUrl ?? "auto"), errorToast=\(toastErr ?? "none")"
            emitCujResult(cuj: "CUJ-2", status: ok ? "PASS" : (requireLanServer ? "FAIL" : "BLOCKED"), detail: detail)
            if requireLanServer {
                XCTAssertTrue(ok, "CUJ-2 failed: \(detail)")
            } else if !ok {
                throw XCTSkip("CUJ-2 skipped/blocked (no live LAN server configured or discovered): \(detail)")
            }
        }
    }

    // MARK: - CUJ-3: Area-Sliced NSMSLIC1 Download + Mount + Tile Verify

    func testCUJ3_AreaSlicedDownloadAndMount() throws {
        try XCTContext.runActivity(named: "CUJ-3 Area-Sliced NSMSLIC1 Download + Mount") { _ in
            app.launch()
            _ = waitForWebView(timeout: 25)
            sleep(3)
            dismissSetupBannerIfPresent()

            // Center map via offline gazetteer so PACE slice targets a real pack footprint
            let search = findSearchInput()
            if search.waitForExistence(timeout: 6) {
                tapSafely(search)
                usleep(400_000)
                search.typeText(packQuery)
                sleep(2)
                let goBtn = buttonByExactOrContains(["Go"])
                if goBtn.waitForExistence(timeout: 5) {
                    tapSafely(goBtn)
                    sleep(2)
                } else {
                    dismissKeyboardIfPresent()
                }
            }
            captureStep("cuj3_area_centered")

            XCTAssertTrue(openDockTab("Maps"), "Could not open Maps dock tab")
            let (_, packCount, usedUrl) = connectMeshServerAndLoadCatalog(cujTag: "cuj3")
            if packCount == 0 {
                let detail = "No remote catalog packs loaded (url=\(usedUrl ?? "auto"))"
                emitCujResult(cuj: "CUJ-3", status: requireLanServer ? "FAIL" : "BLOCKED", detail: detail)
                if requireLanServer {
                    XCTFail("CUJ-3 failed: \(detail)")
                } else {
                    throw XCTSkip("CUJ-3 blocked: \(detail)")
                }
                return
            }

            // Expand Quick Area & Layer Controls and configure a compact Trail PACE ring
            _ = scrollInBottomSheet(until: { self.anyElement(matching: NSPredicate(format: "label CONTAINS[c] 'Quick Area'")) }, maxSwipes: 6, down: false)
            expandQuickAreaControlsIfNeeded()

            // Disambiguate Quick Area's "PACE Rings" button from the Layer Store "PACE / Rings" scope tab
            let findQuickPaceBtn: () -> XCUIElement = {
                let matches = self.app.buttons.matching(NSPredicate(format: "label == 'PACE Rings'"))
                let count = matches.count
                if count > 1 {
                    return matches.element(boundBy: count - 1)
                }
                return matches.firstMatch
            }
            let paceBtn = scrollInBottomSheet(until: findQuickPaceBtn, maxSwipes: 6, down: true)
            if paceBtn.exists {
                tapSafely(paceBtn)
                sleep(1)
                let trailPreset = button(containing: "Trail · 10mi")
                if trailPreset.waitForExistence(timeout: 4) {
                    tapSafely(trailPreset)
                    usleep(500_000)
                }
                let useArea = button(containing: "Use This Area")
                if useArea.waitForExistence(timeout: 5) {
                    tapSafely(useArea)
                    sleep(1)
                }
            }

            // `Use This Area` already reopens the Maps sheet via `openSheet('maps')`;
            // only tap the Maps dock tab if the bottom sheet is actually closed.
            if !button(containing: "Close panel").exists {
                _ = openDockTab("Maps")
            }
            expandQuickAreaControlsIfNeeded()

            var dlAreaBtn = scrollInBottomSheet(
                until: { self.findDownloadAreaButton() },
                maxSwipes: 6,
                down: true
            )
            if !dlAreaBtn.exists || !isOnScreen(dlAreaBtn) {
                dlAreaBtn = scrollInBottomSheet(
                    until: { self.findDownloadAreaButton() },
                    maxSwipes: 6,
                    down: false
                )
            }
            XCTAssertTrue(dlAreaBtn.exists, "Download Area CTA button not found")
            tapSafely(dlAreaBtn)

            let confirmHdr = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Confirm Download'")).firstMatch
            let confirmVisible = confirmHdr.waitForExistence(timeout: 20)
            let startSliceBtn = scrollInBottomSheet(
                until: {
                    let s1 = self.button(containing: "Start Area Slice")
                    if s1.exists { return s1 }
                    return self.button(containing: "Start Slice")
                },
                maxSwipes: 6,
                down: true
            )
            _ = ensureToggle("Area Slice Only", on: true)
            captureStep("cuj3_confirm_slice")

            guard confirmVisible && startSliceBtn.exists else {
                let detail = "confirmVisible=\(confirmVisible), startSliceBtn=\(startSliceBtn.exists) (server may lack .zim.idx packs covering '\(packQuery)')"
                emitCujResult(cuj: "CUJ-3", status: requireLanServer ? "FAIL" : "BLOCKED", detail: detail)
                if requireLanServer {
                    XCTFail("CUJ-3 failed: \(detail)")
                } else {
                    throw XCTSkip("CUJ-3 blocked: \(detail)")
                }
                return
            }

            tapSafely(startSliceBtn)

            // Wait up to 150s for range slice download + mount completion
            let deadline = Date().addingTimeInterval(150)
            var sliceCompleted = false
            var sawErrorToast: String? = nil
            while Date() < deadline {
                sleep(2)
                if let err = activeErrorToastText() {
                    sawErrorToast = err
                    break
                }
                let closeSheetBtn = button(containing: "Close panel")
                let cancelBtn = button(containing: "Cancel Download")
                if !closeSheetBtn.exists || !closeSheetBtn.isHittable {
                    sliceCompleted = true
                    break
                }
                if !cancelBtn.exists || !cancelBtn.isHittable {
                    let mountedText = app.staticTexts.matching(
                        NSPredicate(format: "label CONTAINS[c] 'Mounted' OR label CONTAINS[c] 'Ready'")
                    ).firstMatch
                    if mountedText.exists {
                        sliceCompleted = true
                        break
                    }
                }
            }
            sleep(3)
            captureStep("cuj3_post_slice_map")

            // Verify mounted slice appears in Offline Areas on Device
            if !button(containing: "Close panel").exists {
                _ = openDockTab("Maps")
            }
            let storageHdr = scrollInBottomSheet(
                until: { self.app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Offline Areas on Device'")).firstMatch },
                maxSwipes: 8,
                down: true
            )
            let clearSlices = scrollInBottomSheet(until: { self.button(containing: "Clear Slices") }, maxSwipes: 4, down: true)
            let nonZeroStorage = !app.staticTexts["0 offline areas"].exists
            captureStep("cuj3_offline_areas_verified")

            let ok = sliceCompleted && sawErrorToast == nil && storageHdr.exists && (clearSlices.exists || nonZeroStorage)
            let detail = "sliceCompleted=\(sliceCompleted), errorToast=\(sawErrorToast ?? "none"), clearSlices=\(clearSlices.exists), nonZeroStorage=\(nonZeroStorage)"
            emitCujResult(cuj: "CUJ-3", status: ok ? "PASS" : "FAIL", detail: detail)
            XCTAssertTrue(ok, "CUJ-3 failed: \(detail)")
        }
    }

    // MARK: - CUJ-4: Full-File .zim Download + Mount

    func testCUJ4_FullFileZimDownloadAndMount() throws {
        try XCTContext.runActivity(named: "CUJ-4 Full-File .zim Download + Mount") { _ in
            app.launch()
            _ = waitForWebView(timeout: 25)
            sleep(2)
            dismissSetupBannerIfPresent()

            XCTAssertTrue(openDockTab("Maps"), "Could not open Maps dock tab")
            let (_, packCount, usedUrl) = connectMeshServerAndLoadCatalog(cujTag: "cuj4")
            if packCount == 0 {
                let detail = "No remote catalog packs loaded (url=\(usedUrl ?? "auto"))"
                emitCujResult(cuj: "CUJ-4", status: requireLanServer ? "FAIL" : "BLOCKED", detail: detail)
                if requireLanServer {
                    XCTFail("CUJ-4 failed: \(detail)")
                } else {
                    throw XCTSkip("CUJ-4 blocked: \(detail)")
                }
                return
            }

            // Ensure range slice is NOT active when downloading full-file .zim:
            // Prefer tapping a small pack's direct "Get" button in #maps-catalog-list (which always runs full-file download),
            // or unchecking Area Slice Only in Confirm Download when using a filtered pack.
            var startedFullDownload = false
            var selectedPackDesc = "first-small-catalog-pack"

            if let filter = fullPackFilter {
                let matchingText = scrollInBottomSheet(
                    until: { self.app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@", filter)).firstMatch },
                    maxSwipes: 8,
                    down: true
                )
                if matchingText.exists {
                    selectedPackDesc = matchingText.label
                }
            }

            // Direct catalog list sorts world_base (small ~12 MB) first, followed by nearest packs.
            let getBtn = scrollInBottomSheet(
                until: { self.app.buttons.matching(NSPredicate(format: "label == 'Get'")).firstMatch },
                maxSwipes: 8,
                down: true
            )
            if getBtn.exists && getBtn.isHittable {
                captureStep("cuj4_before_full_download")
                tapSafely(getBtn)
                startedFullDownload = true
            } else {
                // Fallback via Confirm Download with Area Slice Only unchecked
                expandQuickAreaControlsIfNeeded()
                let dlAreaBtn = scrollInBottomSheet(
                    until: { self.findDownloadAreaButton() },
                    maxSwipes: 6,
                    down: false
                )
                if dlAreaBtn.exists {
                    tapSafely(dlAreaBtn)
                    let confirmHdr = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Confirm Download'")).firstMatch
                    if confirmHdr.waitForExistence(timeout: 15) {
                        _ = ensureToggle("Area Slice Only", on: false)
                        let startDl = scrollInBottomSheet(until: { self.button(containing: "Start Download") }, maxSwipes: 6, down: true)
                        captureStep("cuj4_confirm_full_download")
                        if startDl.exists {
                            tapSafely(startDl)
                            startedFullDownload = true
                            selectedPackDesc = startDl.label
                        }
                    }
                }
            }

            XCTAssertTrue(startedFullDownload, "Could not start full-file .zim download from catalog or confirm card")

            let deadline = Date().addingTimeInterval(120)
            var completed = false
            var sawErrorToast: String? = nil
            while Date() < deadline {
                sleep(2)
                if let err = activeErrorToastText() {
                    sawErrorToast = err
                    break
                }
                let cancelBtn = button(containing: "Cancel Download")
                let mountedText = app.staticTexts.matching(
                    NSPredicate(format: "label CONTAINS[c] 'Mounted' OR label CONTAINS[c] 'Offline World Base Map ready' OR label CONTAINS[c] 'mounted ('")
                ).firstMatch
                if mountedText.exists {
                    completed = true
                    break
                }
                if !cancelBtn.exists || !cancelBtn.isHittable {
                    // Confirm progress track is gone and no error appeared
                    completed = true
                    break
                }
            }
            sleep(2)

            let storageHdr = scrollInBottomSheet(
                until: { self.app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Offline Areas on Device'")).firstMatch },
                maxSwipes: 8,
                down: true
            )
            let nonZeroStorage = !app.staticTexts["0 offline areas"].exists
            captureStep("cuj4_full_download_mounted")

            let ok = completed && sawErrorToast == nil && storageHdr.exists && nonZeroStorage
            let detail = "pack=\(selectedPackDesc), completed=\(completed), errorToast=\(sawErrorToast ?? "none"), nonZeroStorage=\(nonZeroStorage)"
            emitCujResult(cuj: "CUJ-4", status: ok ? "PASS" : "FAIL", detail: detail)
            XCTAssertTrue(ok, "CUJ-4 failed: \(detail)")
        }
    }

    // MARK: - CUJ-6: Mobile Tactical Tools Live in WKWebView

    func testCUJ6_MobileTacticalToolsLive() throws {
        XCTContext.runActivity(named: "CUJ-6 Mobile Tactical Tools (LOS, Viewshed, Route)") { _ in
            app.launch()
            let wv = waitForWebView(timeout: 25)
            sleep(3)
            dismissSetupBannerIfPresent()
            closeOverlaysIfOpen()

            let toolsBtn = buttonByExactOrContains(["Open tactical tools", "Tools"])
            XCTAssertTrue(toolsBtn.waitForExistence(timeout: 8), "Tactical Tools rail button not found")
            tapSafely(toolsBtn)
            sleep(1)

            // 1. Fresnel LOS
            let losTab = buttonByExactOrContains(["LOS"])
            XCTAssertTrue(losTab.waitForExistence(timeout: 5), "LOS tab not visible")
            tapSafely(losTab)
            usleep(400_000)

            let pickLosBtn = button(containing: "Tap A")
            XCTAssertTrue(pickLosBtn.waitForExistence(timeout: 5), "LOS 'Tap A -> B on Map' button not found")
            tapSafely(pickLosBtn)
            usleep(500_000)

            // Tap Point A and Point B on the map; 2nd tap automatically reopens sheet with SVG chart
            wv.coordinate(withNormalizedOffset: CGVector(dx: 0.36, dy: 0.42)).tap()
            usleep(600_000)
            wv.coordinate(withNormalizedOffset: CGVector(dx: 0.64, dy: 0.50)).tap()

            let losResultPred = NSPredicate(format: "label CONTAINS[c] 'CLEAR' OR label CONTAINS[c] 'OBSTRUCTED'")
            let losOk = app.staticTexts.matching(losResultPred).firstMatch.waitForExistence(timeout: 15)
            let losFresnelOk = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Fresnel'")).firstMatch.exists
            let losErr = app.staticTexts["Error"].exists
            captureStep("cuj6_tactical_los")

            // 2. 360° Viewshed
            let vsTab = buttonByExactOrContains(["Viewshed"])
            XCTAssertTrue(vsTab.waitForExistence(timeout: 5), "Viewshed tab not visible")
            tapSafely(vsTab)
            usleep(400_000)

            let atCenterBtn = buttonByExactOrContains(["At Center"])
            XCTAssertTrue(atCenterBtn.waitForExistence(timeout: 5), "Viewshed 'At Center' button not found")
            tapSafely(atCenterBtn)

            let vsResultPred = NSPredicate(format: "label CONTAINS[c] 'Visible'")
            let vsOk = app.staticTexts.matching(vsResultPred).firstMatch.waitForExistence(timeout: 25)
            let vsErr = app.staticTexts["Error"].exists
            captureStep("cuj6_tactical_viewshed")

            // 3. Offline A* Route
            let routeTab = buttonByExactOrContains(["Route"])
            XCTAssertTrue(routeTab.waitForExistence(timeout: 5), "Route tab not visible")
            tapSafely(routeTab)
            usleep(400_000)

            let pickWpBtn = button(containing: "Tap Waypoints")
            XCTAssertTrue(pickWpBtn.waitForExistence(timeout: 5), "Route 'Tap Waypoints' button not found")
            tapSafely(pickWpBtn)
            usleep(500_000)

            wv.coordinate(withNormalizedOffset: CGVector(dx: 0.38, dy: 0.44)).tap()
            usleep(600_000)
            wv.coordinate(withNormalizedOffset: CGVector(dx: 0.60, dy: 0.52)).tap()
            usleep(800_000)

            let reopenSheetBtn = buttonByExactOrContains(["Sheet"])
            if reopenSheetBtn.waitForExistence(timeout: 5) {
                tapSafely(reopenSheetBtn)
            } else {
                tapSafely(toolsBtn)
            }

            let routeResultPred = NSPredicate(
                format: "label CONTAINS[c] 'A*' OR label CONTAINS[c] 'Direct Offline' OR label CONTAINS[c] 'ETA'"
            )
            let routeOk = app.staticTexts.matching(routeResultPred).firstMatch.waitForExistence(timeout: 18)
            let routeErr = app.staticTexts["Error"].exists
            captureStep("cuj6_tactical_route")

            let closeTactical = button(containing: "Close tactical tools")
            if closeTactical.exists { tapSafely(closeTactical) }

            let ok = losOk && losFresnelOk && !losErr && vsOk && !vsErr && routeOk && !routeErr
            let detail = "los=\(losOk && losFresnelOk && !losErr), viewshed=\(vsOk && !vsErr), route=\(routeOk && !routeErr)"
            emitCujResult(cuj: "CUJ-6", status: ok ? "PASS" : "FAIL", detail: detail)
            XCTAssertTrue(ok, "CUJ-6 failed: \(detail)")
        }
    }

    // MARK: - CUJ-7: FieldNotes v2.0 Live

    func testCUJ7_FieldNotesV2Live() throws {
        XCTContext.runActivity(named: "CUJ-7 FieldNotes v2.0 Signed Note Creation & Persistence") { _ in
            app.launch()
            _ = waitForWebView(timeout: 25)
            sleep(3)
            dismissSetupBannerIfPresent()
            closeOverlaysIfOpen()

            let notesBtn = buttonByExactOrContains(["Open FieldNotes v2.0 drawer", "Notes"])
            XCTAssertTrue(notesBtn.waitForExistence(timeout: 8), "FieldNotes rail button not found")
            tapSafely(notesBtn)

            let fnHeader = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'FieldNotes v2.0'")).firstMatch
            XCTAssertTrue(fnHeader.waitForExistence(timeout: 6), "FieldNotes drawer header did not appear")

            let newNoteBtn = button(containing: "+ New Note")
            XCTAssertTrue(newNoteBtn.waitForExistence(timeout: 5), "'+ New Note' button not found")
            tapSafely(newNoteBtn)
            usleep(400_000)

            let useCenterBtn = button(containing: "Use Map Center")
            if useCenterBtn.exists {
                tapSafely(useCenterBtn)
                usleep(350_000)
            }

            let uniqueTitle = "CUJ Signed FieldNote"
            let titleField = app.textFields.matching(
                NSPredicate(format: "placeholderValue CONTAINS[c] 'Washout' OR placeholderValue CONTAINS[c] 'creek'")
            ).firstMatch
            let fallbackTitle = titleField.exists ? titleField : app.textFields.firstMatch
            XCTAssertTrue(fallbackTitle.waitForExistence(timeout: 5), "FieldNotes title input not found")
            clearAndType(fallbackTitle, text: uniqueTitle)

            // Scroll FieldNotes drawer so the TextView is strictly on-screen before tapping & typing
            let bodyField = scrollInBottomSheet(
                until: { self.app.textViews.firstMatch },
                maxSwipes: 6,
                down: true
            )
            if bodyField.exists && isOnScreen(bodyField) {
                tapSafely(bodyField)
                usleep(350_000)
                bodyField.typeText("Signed offline verification note from CUJ-7.")
                dismissKeyboardIfPresent()
                usleep(300_000)
            }

            let saveBtn = scrollInBottomSheet(until: { self.button(containing: "Sign & Save Note") }, maxSwipes: 6, down: true)
            XCTAssertTrue(saveBtn.exists, "'Sign & Save Note' button not found")
            tapSafely(saveBtn)

            let savedNoteTitle = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@", uniqueTitle)).firstMatch
            let savedOk = savedNoteTitle.waitForExistence(timeout: 10)
            let sigBadgeOk = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Ed25519'")).firstMatch.exists
            captureStep("cuj7_fieldnote_created")

            // Close and reopen drawer to verify persistence
            let closeFnBtn = button(containing: "Close FieldNotes")
            if closeFnBtn.exists {
                tapSafely(closeFnBtn)
                usleep(500_000)
            }
            tapSafely(notesBtn)
            sleep(1)
            let persistedOk = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@", uniqueTitle)).firstMatch.waitForExistence(timeout: 8)
            captureStep("cuj7_fieldnote_persisted")

            if closeFnBtn.exists { tapSafely(closeFnBtn) }

            let ok = savedOk && sigBadgeOk && persistedOk
            let detail = "saved=\(savedOk), ed25519Badge=\(sigBadgeOk), persisted=\(persistedOk)"
            emitCujResult(cuj: "CUJ-7", status: ok ? "PASS" : "FAIL", detail: detail)
            XCTAssertTrue(ok, "CUJ-7 failed: \(detail)")
        }
    }

    // MARK: - CUJ-8: iOS Background -> Foreground Loopback Survival

    func testCUJ8_BackgroundForegroundLoopbackSurvival() throws {
        XCTContext.runActivity(named: "CUJ-8 iOS Background -> Foreground Loopback Survival") { _ in
            app.launch()
            let wv = waitForWebView(timeout: 25)
            sleep(3)
            dismissSetupBannerIfPresent()
            captureStep("cuj8_before_background")

            // Send app to background via Home button, wait 3s, and reactivate
            XCUIDevice.shared.press(.home)
            sleep(3)
            app.activate()

            let resumedWv = waitForWebView(timeout: 15)
            let mapsTabReady = app.buttons["Maps"].waitForExistence(timeout: 10)
            let appAlert = app.alerts.firstMatch.exists

            // Interact with map and Maps sheet to verify WKWebView & loopback server stay responsive
            let openedMaps = openDockTab("Maps")
            sleep(2)
            let storageAlive = scrollInBottomSheet(
                until: { self.app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Offline Areas on Device'")).firstMatch },
                maxSwipes: 6,
                down: true
            ).exists
            closeOverlaysIfOpen()

            // Pan map canvas slightly to confirm live rendering
            let start = wv.coordinate(withNormalizedOffset: CGVector(dx: 0.45, dy: 0.48))
            let end = wv.coordinate(withNormalizedOffset: CGVector(dx: 0.55, dy: 0.48))
            start.press(forDuration: 0.05, thenDragTo: end)
            sleep(1)

            let toastErr = activeErrorToastText()
            captureStep("cuj8_after_foreground")

            let ok = resumedWv.exists && mapsTabReady && !appAlert && openedMaps && storageAlive && toastErr == nil
            let detail = "resumedWebView=\(resumedWv.exists), mapsTab=\(mapsTabReady), alert=\(appAlert), storageAlive=\(storageAlive), errorToast=\(toastErr ?? "none")"
            emitCujResult(cuj: "CUJ-8", status: ok ? "PASS" : "FAIL", detail: detail)
            XCTAssertTrue(ok, "CUJ-8 failed: \(detail)")
        }
    }
}
