import XCTest

final class NoSignalMapsCUITests: XCTestCase {
    private var app: XCUIApplication!
    private var failures: [String] = []
    private var passes: [String] = []

    private let useLandscape = ProcessInfo.processInfo.environment["NOSIGNAL_TEST_LANDSCAPE"] == "1"

    override func setUpWithError() throws {
        continueAfterFailure = true
        app = XCUIApplication()
        XCUIDevice.shared.orientation = useLandscape ? .landscapeLeft : .portrait
    }

    private func capture(_ name: String) {
        let shot = XCUIScreen.main.screenshot()
        let attachment = XCTAttachment(screenshot: shot)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    private func recordPass(_ cuj: String, detail: String = "") {
        let msg = detail.isEmpty ? "PASS \(cuj)" : "PASS \(cuj): \(detail)"
        passes.append(msg)
        print("[CUJ] \(msg)")
    }

    private func recordFail(_ cuj: String, detail: String) {
        let msg = "FAIL \(cuj): \(detail)"
        failures.append(msg)
        print("[CUJ] \(msg)")
    }

    private func webView() -> XCUIElement {
        let wv = app.webViews.firstMatch
        _ = wv.waitForExistence(timeout: 20)
        return wv
    }

    private func anyElement(matching predicate: NSPredicate, root: XCUIElement? = nil) -> XCUIElement {
        let scope = root ?? app!
        return scope.descendants(matching: .any).matching(predicate).firstMatch
    }

    private func button(containing text: String) -> XCUIElement {
        let exact = app.buttons[text]
        if exact.exists { return exact }
        return app.buttons.matching(NSPredicate(format: "label CONTAINS[c] %@", text)).firstMatch
    }

    private func buttonByExactOrContains(_ candidates: [String]) -> XCUIElement {
        for c in candidates {
            let exact = app.buttons[c]
            if exact.exists { return exact }
        }
        for c in candidates {
            let partial = app.buttons.matching(NSPredicate(format: "label CONTAINS[c] %@", c)).firstMatch
            if partial.exists { return partial }
        }
        return app.buttons.matching(NSPredicate(format: "label CONTAINS[c] %@", candidates[0])).firstMatch
    }

    private func toggleElement(containing text: String) -> XCUIElement {
        let sw = app.switches.matching(NSPredicate(format: "label CONTAINS[c] %@", text)).firstMatch
        if sw.exists { return sw }
        let lbl = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@", text)).firstMatch
        if lbl.exists { return lbl }
        return anyElement(matching: NSPredicate(format: "label CONTAINS[c] %@", text))
    }

    private func elementIsChecked(_ el: XCUIElement) -> Bool? {
        guard el.exists else { return nil }
        if let str = el.value as? String {
            let lower = str.lowercased()
            if lower == "1" || lower == "true" || lower == "on" || lower == "checked" { return true }
            if lower == "0" || lower == "false" || lower == "off" || lower == "unchecked" { return false }
        }
        if let num = el.value as? NSNumber {
            return num.boolValue
        }
        if el.isSelected { return true }
        return nil
    }

    private func ensureToggle(_ label: String, on desired: Bool) -> Bool {
        let el = toggleElement(containing: label)
        guard el.exists else { return false }
        let current = elementIsChecked(el)
        if let current = current, current == desired {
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

    private func scrollInBottomSheet(until predicate: () -> XCUIElement, maxSwipes: Int = 6, down: Bool = true) -> XCUIElement {
        var el = predicate()
        if el.exists && el.isHittable { return el }
        let startY: CGFloat = down ? 0.80 : 0.58
        let endY: CGFloat = down ? 0.54 : 0.82
        let wv = webView()
        let start = wv.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: startY))
        let end = wv.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: endY))
        for _ in 0..<maxSwipes {
            start.press(forDuration: 0.05, thenDragTo: end)
            usleep(450_000)
            el = predicate()
            if el.exists && el.isHittable { return el }
        }
        return el
    }

    private func waitForSpringboardPermissionAlert(timeout: TimeInterval = 2.5) {
        let sb = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let alert = sb.alerts.firstMatch
        if alert.waitForExistence(timeout: timeout) {
            let allowBtn = alert.buttons.matching(NSPredicate(format: "label IN {'Allow', 'Allow While Using App', 'OK', 'Allow Once'}")).firstMatch
            if allowBtn.exists {
                allowBtn.tap()
                usleep(500_000)
            }
        }
    }

    private func closeSheetIfOpen() {
        let closeBtn = buttonByExactOrContains(["Close panel", "✕"])
        if closeBtn.exists && closeBtn.isHittable {
            tapSafely(closeBtn)
            usleep(400_000)
        }
    }

    private func closeLayersIfOpen() {
        let closeBtn = button(containing: "Close map layers")
        if closeBtn.exists && closeBtn.isHittable {
            tapSafely(closeBtn)
            usleep(350_000)
        }
    }

    private func openLayersPanel() -> Bool {
        let layersBtn = buttonByExactOrContains(["Toggle map layers panel", "Map Layers"])
        if layersBtn.exists && layersBtn.isHittable {
            tapSafely(layersBtn)
        } else if app.staticTexts["Map Layers"].exists {
            return true
        } else {
            // Fallback coordinate tap on right rail (2nd icon below Locate Me)
            let wv = webView()
            wv.coordinate(withNormalizedOffset: CGVector(dx: 0.91, dy: 0.42)).tap()
        }
        let header = app.staticTexts["Map Layers"]
        let ok = header.waitForExistence(timeout: 5)
        usleep(450_000)
        return ok
    }

    private func openDockTab(_ name: String) -> Bool {
        closeLayersIfOpen()
        let nav = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS[c] 'Primary navigation'")).firstMatch
        let tab = nav.exists ? nav.buttons[name].firstMatch : app.buttons[name].firstMatch
        if tab.waitForExistence(timeout: 6) {
            tapSafely(tab)
            usleep(600_000)
            return true
        }
        return false
    }

    private func dismissKeyboardIfPresent() {
        let doneKey = app.keyboards.buttons["Done"]
        let searchKey = app.keyboards.buttons["Search"]
        if doneKey.exists && doneKey.isHittable {
            doneKey.tap()
            usleep(300_000)
        } else if searchKey.exists && searchKey.isHittable {
            searchKey.tap()
            usleep(300_000)
        }
    }

    private func findSearchInput() -> XCUIElement {
        let sf = app.searchFields.firstMatch
        if sf.exists { return sf }
        let byPlaceholder = app.textFields.matching(NSPredicate(format: "placeholderValue CONTAINS[c] 'Search places'")).firstMatch
        if byPlaceholder.exists { return byPlaceholder }
        let anySearch = app.descendants(matching: .any).matching(NSPredicate(format: "placeholderValue CONTAINS[c] 'Search places'")).firstMatch
        if anySearch.exists { return anySearch }
        return app.textFields.firstMatch
    }

    private func debugDumpControls(_ tag: String) {
        let btns = app.buttons.allElementsBoundByIndex.prefix(25).map { "\($0.label)[\($0.isHittable ? "H" : "-")]" }
        let sws = app.switches.allElementsBoundByIndex.prefix(15).map { "\($0.label)=\($0.value ?? "nil")" }
        print("[DUMP \(tag)] buttons: \(btns.joined(separator: ", "))")
        print("[DUMP \(tag)] switches: \(sws.joined(separator: ", "))")
    }

    func testAllNineCUJs() {
        // Automatically accept Local Network / Location system dialogs ONLY after CUJ-1 finishes
        var allowPermissionDialogs = false
        let monitor = addUIInterruptionMonitor(withDescription: "iOS Permission Alerts") { alert in
            guard allowPermissionDialogs else { return false }
            let allow = alert.buttons.matching(NSPredicate(format: "label IN {'Allow', 'Allow While Using App', 'OK', 'Allow Once'}")).firstMatch
            if allow.exists {
                allow.tap()
                return true
            }
            return false
        }
        defer { removeUIInterruptionMonitor(monitor) }

        // ============================================================
        // CUJ-1: Cold Launch & Zero Silent Permission Prompts
        // ============================================================
        XCTContext.runActivity(named: "CUJ-1 Cold Launch") { _ in
            XCUIDevice.shared.orientation = useLandscape ? .landscapeLeft : .portrait
            app.launch()
            if useLandscape {
                XCUIDevice.shared.orientation = .landscapeLeft
                sleep(1)
            }
            let wv = webView()
            let wvOk = wv.exists
            // Give map tiles time to paint
            sleep(5)

            let sb = XCUIApplication(bundleIdentifier: "com.apple.springboard")
            let springboardAlert = sb.alerts.firstMatch.exists
            let inAppAlert = app.alerts.firstMatch.exists
            capture("01_cold_launch")
            debugDumpControls("CUJ-1")

            if wvOk && !springboardAlert && !inAppAlert {
                recordPass("CUJ-1", detail: "WKWebView rendered, zero permission alerts on launch")
            } else {
                recordFail("CUJ-1", detail: "webView=\(wvOk), springboardAlert=\(springboardAlert), inAppAlert=\(inAppAlert)")
            }
        }

        allowPermissionDialogs = true

        // ============================================================
        // CUJ-2: Offline Gazetteer Search ("Zion")
        // ============================================================
        XCTContext.runActivity(named: "CUJ-2 Gazetteer Search Zion") { _ in
            // Dismiss first-launch setup banner if it crowds the search dropdown
            let dismissBanner = button(containing: "Dismiss banner")
            if dismissBanner.exists && dismissBanner.isHittable {
                tapSafely(dismissBanner)
                usleep(300_000)
            }

            let searchInput = findSearchInput()
            if searchInput.waitForExistence(timeout: 8) {
                tapSafely(searchInput)
                usleep(600_000)
                searchInput.typeText("Zion")
                sleep(2)

                let goBtn = buttonByExactOrContains(["Go"])
                if goBtn.waitForExistence(timeout: 6) {
                    tapSafely(goBtn)
                    sleep(3)
                    capture("02_gazetteer_zion")
                    recordPass("CUJ-2", detail: "Typed Zion and tapped Go")
                } else {
                    capture("02_gazetteer_zion")
                    dismissKeyboardIfPresent()
                    debugDumpControls("CUJ-2-no-go")
                    recordFail("CUJ-2", detail: "No 'Go' result button appeared for 'Zion'")
                }
            } else {
                capture("02_gazetteer_zion")
                recordFail("CUJ-2", detail: "Search input not found")
            }
        }

        // ============================================================
        // CUJ-3: PACE Rings & 1m LiDAR Scope
        // ============================================================
        XCTContext.runActivity(named: "CUJ-3 PACE Rings & LiDAR Scope") { _ in
            guard openDockTab("Maps") else {
                capture("03_pace_rings")
                recordFail("CUJ-3", detail: "Could not open Maps tab")
                return
            }

            let paceBtn = button(containing: "PACE Rings")
            guard paceBtn.waitForExistence(timeout: 6) else {
                capture("03_pace_rings")
                debugDumpControls("CUJ-3-maps")
                recordFail("CUJ-3", detail: "PACE Rings button not found")
                return
            }
            tapSafely(paceBtn)
            sleep(2)

            let lidar25 = button(containing: "1m LiDAR · 25 mi")
            let lidar5 = button(containing: "1m LiDAR · 5 mi")
            let useBtn = button(containing: "Use This Area")
            let tunerVisible = useBtn.waitForExistence(timeout: 5)
            let has25 = lidar25.exists
            let has5 = lidar5.exists

            if has25 {
                tapSafely(lidar25)
                usleep(800_000)
            }
            if has5 {
                tapSafely(lidar5)
                usleep(800_000)
            }
            capture("03_pace_rings")

            if tunerVisible && has25 && has5 {
                tapSafely(useBtn)
                sleep(1)
                recordPass("CUJ-3", detail: "Tuner bar visible, toggled 25 mi -> 5 mi, tapped Use This Area")
            } else {
                recordFail("CUJ-3", detail: "tunerVisible=\(tunerVisible) has25=\(has25) has5=\(has5)")
            }
        }

        // ============================================================
        // CUJ-4: Polygon Coexistence
        // ============================================================
        XCTContext.runActivity(named: "CUJ-4 Polygon Coexistence") { _ in
            if !button(containing: "Draw Polygon").exists {
                _ = openDockTab("Maps")
            }
            let drawBtn = button(containing: "Draw Polygon")
            guard drawBtn.waitForExistence(timeout: 6) else {
                capture("04_polygon_coexist")
                recordFail("CUJ-4", detail: "Draw Polygon button not found")
                return
            }
            tapSafely(drawBtn)
            sleep(2)

            let usePoly = button(containing: "Use Polygon")
            let tunerOk = usePoly.waitForExistence(timeout: 5)
            let boxSculpt = button(containing: "Box & Sculpt").exists
            capture("04_polygon_coexist")

            if tunerOk {
                if usePoly.isEnabled {
                    tapSafely(usePoly)
                    sleep(1)
                    recordPass("CUJ-4", detail: "Starter box shown (boxSculpt=\(boxSculpt)), tapped Use Polygon")
                } else {
                    recordFail("CUJ-4", detail: "Use Polygon button is disabled")
                }
            } else {
                recordFail("CUJ-4", detail: "Polygon tuner bar did not appear")
            }
        }

        // ============================================================
        // CUJ-5: LAN Scan & HTTP Range Area Slicing
        // ============================================================
        XCTContext.runActivity(named: "CUJ-5 LAN Scan & Area Slicing") { _ in
            if !button(containing: "Scan LAN").exists && !button(containing: "Download").exists {
                _ = openDockTab("Maps")
            }

            // Clear old stale slices first if present so test starts clean
            let clearBtn = scrollInBottomSheet(until: { self.button(containing: "Clear Slices") }, maxSwipes: 3, down: true)
            if clearBtn.exists && clearBtn.isHittable {
                tapSafely(clearBtn)
                sleep(2)
                let confirmAlert = app.alerts.firstMatch
                if confirmAlert.waitForExistence(timeout: 2) {
                    let okBtn = confirmAlert.buttons.matching(NSPredicate(format: "label IN {'OK', 'Clear', 'Delete', 'Confirm'}")).firstMatch
                    if okBtn.exists { okBtn.tap(); sleep(2) }
                }
            }

            // Scroll back to top of Maps sheet to check Satellite checkbox & Scan LAN
            let findDownloadBtn: () -> XCUIElement = {
                let b1 = self.app.buttons.matching(NSPredicate(format: "label BEGINSWITH[c] 'Download ' AND label != 'Download Base Map'")).firstMatch
                if b1.exists { return b1 }
                return self.button(containing: "Download High-Detail Map")
            }
            _ = scrollInBottomSheet(until: findDownloadBtn, maxSwipes: 6, down: false)

            // Record whether Satellite layer checkbox starts OFF in Maps sheet, then enable it for Utah Imagery slice
            let satToggle = toggleElement(containing: "Satellite")
            let satStartedOn = elementIsChecked(satToggle)
            print("[CUJ-5] Satellite checkbox initial state in Maps sheet: \(String(describing: satStartedOn))")
            if satToggle.exists && satStartedOn == false {
                _ = ensureToggle("Satellite", on: true)
                usleep(300_000)
            }

            // Scroll down slightly to Scan LAN
            let scanBtn = scrollInBottomSheet(until: { self.button(containing: "Scan LAN") }, maxSwipes: 4, down: true)
            guard scanBtn.exists else {
                capture("05_download_confirm")
                capture("06_post_slice_map")
                recordFail("CUJ-5", detail: "Scan LAN button not found")
                return
            }
            tapSafely(scanBtn)
            waitForSpringboardPermissionAlert(timeout: 3.0)
            sleep(6)

            // Wait until scanning finishes
            let startWait = Date()
            while Date().timeIntervalSince(startWait) < 12 {
                if button(containing: "Scan LAN").exists && !button(containing: "Scanning").exists {
                    break
                }
                usleep(500_000)
            }
            // Give catalog load a moment after LAN discovery connects
            sleep(3)

            // Scroll back up to Download button and tap it
            let downloadBtn = scrollInBottomSheet(until: findDownloadBtn, maxSwipes: 6, down: false)
            guard downloadBtn.exists else {
                capture("05_download_confirm")
                capture("06_post_slice_map")
                debugDumpControls("CUJ-5-no-dl-btn")
                recordFail("CUJ-5", detail: "Download button not found in Maps sheet")
                return
            }
            let dlLabel = downloadBtn.label
            print("[CUJ-5] Tapping download CTA: '\(dlLabel)'")
            tapSafely(downloadBtn)
            sleep(3)

            // Wait for confirmation card
            let confirmHeader = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Confirm Download'")).firstMatch
            let confirmVisible = confirmHeader.waitForExistence(timeout: 18)
            // Scroll down to show the confirmation card & Start Area Slice CTA clearly
            _ = scrollInBottomSheet(until: { self.button(containing: "Start Area Slice") }, maxSwipes: 6, down: true)
            usleep(600_000)
            capture("05_download_confirm")

            let coversCenterCount = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Covers center'")).count
            let coversCenterExists = coversCenterCount > 0
                || anyElement(matching: NSPredicate(format: "label CONTAINS[c] 'Covers center'")).exists
            let sliceToggleEl = toggleElement(containing: "Area Slice Only")
            let sliceChecked = elementIsChecked(sliceToggleEl)
            let startSliceBtn = button(containing: "Start Area Slice")
            let startBtnAny = startSliceBtn.exists ? startSliceBtn : button(containing: "Start Download")

            guard confirmVisible && startBtnAny.exists else {
                capture("06_post_slice_map")
                debugDumpControls("CUJ-5-no-confirm")
                recordFail("CUJ-5", detail: "confirmVisible=\(confirmVisible), coversCenter=\(coversCenterExists) (n=\(coversCenterCount)), sliceBtn=\(startSliceBtn.exists), satStartedOn=\(String(describing: satStartedOn))")
                return
            }

            let isSliceButton = startSliceBtn.exists
            let startLabel = startBtnAny.label
            print("[CUJ-5] Confirm card visible: coversCenterCount=\(coversCenterCount), sliceChecked=\(String(describing: sliceChecked)), startLabel='\(startLabel)'")
            tapSafely(startBtnAny)

            // Wait up to 120s for slice completion (when sheet closes or toast/status reports mounted/complete)
            let deadline = Date().addingTimeInterval(120)
            var sliceCompleted = false
            while Date() < deadline {
                sleep(2)
                let sheetStillOpen = button(containing: "Close panel").exists && button(containing: "Close panel").isHittable
                let cancelStillVisible = button(containing: "Cancel Download").exists && button(containing: "Cancel Download").isHittable
                if !sheetStillOpen {
                    sliceCompleted = true
                    break
                }
                if !cancelStillVisible {
                    let statusText = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Mounted' OR label CONTAINS[c] 'Ready' OR label CONTAINS[c] 'saved' OR label CONTAINS[c] 'Sliced'")).firstMatch
                    if statusText.exists {
                        sliceCompleted = true
                        break
                    }
                }
            }
            sleep(4)
            closeSheetIfOpen()
            sleep(2)
            capture("06_post_slice_map")

            if sliceCompleted && isSliceButton && coversCenterExists {
                recordPass("CUJ-5", detail: "cta='\(dlLabel)', start='\(startLabel)', coversCenter=\(coversCenterCount), sliceChecked=\(String(describing: sliceChecked)), satStartedOn=\(String(describing: satStartedOn))")
            } else {
                recordFail("CUJ-5", detail: "sliceCompleted=\(sliceCompleted), isSliceButton=\(isSliceButton), coversCenter=\(coversCenterExists) (n=\(coversCenterCount)), sliceChecked=\(String(describing: sliceChecked)), satStartedOn=\(String(describing: satStartedOn))")
            }
        }

        // ============================================================
        // CUJ-6: Map Layers, Satellite Imagery & 1m LiDAR 3D Relief
        // ============================================================
        XCTContext.runActivity(named: "CUJ-6 Map Layers Satellite & LiDAR 3D") { _ in
            closeSheetIfOpen()
            let opened = openLayersPanel()
            capture("07_layers_panel")
            debugDumpControls("CUJ-6-layers")

            // Ensure Satellite Imagery ON, zoom in, inspect
            _ = ensureToggle("Satellite Imagery", on: true)
            closeLayersIfOpen()
            let wv = webView()
            wv.pinch(withScale: 2.6, velocity: 1.0)
            sleep(3)
            capture("08_satellite_zoomed")

            // Toggle Satellite OFF, switch Relief Style Topo Sun
            _ = openLayersPanel()
            _ = ensureToggle("Satellite Imagery", on: false)
            _ = ensureToggle("Terrain & 1m LiDAR", on: true)
            let topoBtn = button(containing: "Topo Sun")
            if topoBtn.exists { tapSafely(topoBtn) }
            usleep(600_000)
            closeLayersIfOpen()
            sleep(2)
            capture("09_lidar_topo_sun")

            // Switch Relief Style LiDAR Mono
            _ = openLayersPanel()
            let monoBtn = button(containing: "LiDAR Mono")
            if monoBtn.exists { tapSafely(monoBtn) }
            usleep(600_000)
            closeLayersIfOpen()
            sleep(2)
            capture("10_lidar_mono")

            // Enable 3D Relief (55 deg pitch) and zoom into Zion core
            _ = openLayersPanel()
            let relief3dOk = ensureToggle("3D Relief", on: true)
            let topoAgain = button(containing: "Topo Sun")
            if topoAgain.exists { tapSafely(topoAgain) }
            usleep(700_000)
            closeLayersIfOpen()
            sleep(2)
            wv.pinch(withScale: 1.8, velocity: 0.8)
            sleep(3)
            capture("11_lidar_3d_pitched")

            if opened && relief3dOk {
                recordPass("CUJ-6", detail: "Captured layers, satellite zoomed, Topo Sun, LiDAR Mono, and 3D Relief")
            } else {
                recordFail("CUJ-6", detail: "layersOpened=\(opened), relief3dToggle=\(relief3dOk)")
            }
        }

        // ============================================================
        // CUJ-7: Non-Overriding GPS Toggle & OLED Red-Light Mode
        // ============================================================
        XCTContext.runActivity(named: "CUJ-7 GPS Toggle & OLED Red-Light Mode") { _ in
            // Verify My GPS Location starts OFF, scroll inside layers panel so it is hittable, toggle ON (simulated GPS), verify non-override, then OFF
            _ = openLayersPanel()
            let layersHeader = app.staticTexts["Map Layers"]
            let scrollLayersForGps: () -> XCUIElement = {
                let el = self.toggleElement(containing: "My GPS Location")
                if el.exists && el.isHittable { return el }
                let anchor = layersHeader.exists ? layersHeader.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 4.5)) : self.webView().coordinate(withNormalizedOffset: CGVector(dx: 0.45, dy: 0.65))
                let end = layersHeader.exists ? layersHeader.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 1.0)) : self.webView().coordinate(withNormalizedOffset: CGVector(dx: 0.45, dy: 0.35))
                for _ in 0..<4 {
                    anchor.press(forDuration: 0.05, thenDragTo: end)
                    usleep(350_000)
                    let candidate = self.toggleElement(containing: "My GPS Location")
                    if candidate.exists && candidate.isHittable { return candidate }
                }
                return self.toggleElement(containing: "My GPS Location")
            }
            let gpsToggle = scrollLayersForGps()
            let gpsStartsOff = elementIsChecked(gpsToggle).map { !$0 }
            var gpsTurnedOn = false
            if gpsToggle.exists && gpsToggle.isHittable {
                tapSafely(gpsToggle)
                gpsTurnedOn = true
                waitForSpringboardPermissionAlert(timeout: 3.0)
                sleep(2)
                closeLayersIfOpen()
                capture("12a_gps_on")
                _ = openLayersPanel()
                let gpsOffToggle = scrollLayersForGps()
                if gpsOffToggle.exists && gpsOffToggle.isHittable && (elementIsChecked(gpsOffToggle) ?? true) {
                    tapSafely(gpsOffToggle)
                    usleep(400_000)
                }
            } else {
                closeLayersIfOpen()
                capture("12a_gps_on")
            }
            closeLayersIfOpen()

            // Toggle Red-Light OLED ON
            let oledBtn = buttonByExactOrContains(["Toggle Red-Light OLED mode", "Red-Light Night Mode"])
            var oledToggled = false
            if oledBtn.exists {
                tapSafely(oledBtn)
                oledToggled = true
                sleep(1)
            } else if openDockTab("More") {
                oledToggled = ensureToggle("Red-Light OLED", on: true)
                closeSheetIfOpen()
                sleep(1)
            }
            capture("12_oled_mode")

            // Switch Activity Profiles and verify OLED stays ON
            let profilePill = buttonByExactOrContains(["Switch activity profile", "Hiking", "Off-Road", "HAM RF", "Marine", "Tactical"])
            var profileSwitched = false
            if profilePill.exists {
                tapSafely(profilePill)
                usleep(700_000)
                tapSafely(profilePill)
                usleep(700_000)
                profileSwitched = true
            }

            // Verify OLED toggle still ON via More sheet checkbox
            var oledStayedOn: Bool? = nil
            if openDockTab("More") {
                let oledChk = toggleElement(containing: "Red-Light OLED")
                oledStayedOn = elementIsChecked(oledChk)
                // Turn OLED OFF cleanly
                if oledChk.exists {
                    _ = ensureToggle("Red-Light OLED", on: false)
                }
                closeSheetIfOpen()
                usleep(500_000)
            }

            if oledToggled && gpsTurnedOn && (gpsStartsOff ?? true) && (oledStayedOn ?? true) {
                recordPass("CUJ-7", detail: "gpsStartsOff=\(String(describing: gpsStartsOff)), gpsTurnedOn=\(gpsTurnedOn), profileSwitched=\(profileSwitched), oledStayedOn=\(String(describing: oledStayedOn))")
            } else {
                recordFail("CUJ-7", detail: "gpsStartsOff=\(String(describing: gpsStartsOff)), gpsTurnedOn=\(gpsTurnedOn), oledToggled=\(oledToggled), oledStayedOn=\(String(describing: oledStayedOn))")
            }
        }

        // ============================================================
        // CUJ-8: Offline Storage & Slice Management
        // ============================================================
        XCTContext.runActivity(named: "CUJ-8 Offline Storage & Slice Management") { _ in
            guard openDockTab("Maps") else {
                capture("13_offline_storage")
                recordFail("CUJ-8", detail: "Could not open Maps tab")
                return
            }

            let storageHdr = scrollInBottomSheet(until: {
                self.app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Offline Areas on Device' OR label CONTAINS[c] 'Offline Areas on Phone'")).firstMatch
            }, maxSwipes: 8, down: true)
            // Swipe past the card header to expose all downloaded rows + Clear Slices
            let wv = webView()
            for _ in 0..<2 {
                wv.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.80))
                    .press(forDuration: 0.05, thenDragTo: wv.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.50)))
                usleep(450_000)
            }
            capture("13_offline_storage")

            let hasSummary = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'downloaded area' OR label CONTAINS[c] 'offline area'")).firstMatch.exists
            let hasLidarBadge = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] '1m LiDAR'")).firstMatch.exists
                || anyElement(matching: NSPredicate(format: "label CONTAINS[c] '1m LiDAR'")).exists
            let hasClearSlices = button(containing: "Clear Slices").exists

            if storageHdr.exists && hasClearSlices {
                recordPass("CUJ-8", detail: "storageSummary=\(hasSummary), lidarBadge=\(hasLidarBadge), clearSlices=\(hasClearSlices)")
            } else {
                recordFail("CUJ-8", detail: "storageHdr=\(storageHdr.exists), summary=\(hasSummary), lidarBadge=\(hasLidarBadge), clearSlices=\(hasClearSlices)")
            }
        }

        // ============================================================
        // CUJ-9: Share QR & Team CoT Convoy
        // ============================================================
        XCTContext.runActivity(named: "CUJ-9 Share QR & Team CoT Convoy") { _ in
            let shareOk = openDockTab("Share")
            sleep(1)
            let qrVisible = anyElement(matching: NSPredicate(format: "label CONTAINS[c] 'QR code'")).exists
                || app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'Share a Map Offline'")).firstMatch.exists
            capture("14_share_qr")

            let teamOk = openDockTab("Team")
            usleep(600_000)
            let demoBtn = button(containing: "Load Demo Convoy")
            var convoyLoaded = false
            if demoBtn.waitForExistence(timeout: 5) {
                tapSafely(demoBtn)
                sleep(3)
                let sheetClosed = !button(containing: "Close panel").exists
                let hasPinsOrToast = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] '4 demo team pins' OR label CONTAINS[c] 'RIG-1 LEAD' OR label CONTAINS[c] 'HAM-BASE' OR label CONTAINS[c] 'SAR-TAIL'")).firstMatch.exists
                    || anyElement(matching: NSPredicate(format: "label CONTAINS[c] 'RIG-1 LEAD' OR label CONTAINS[c] '4 demo team pins'")).exists
                convoyLoaded = sheetClosed || hasPinsOrToast
            }
            capture("15_team_cot")

            if shareOk && qrVisible && teamOk && convoyLoaded {
                recordPass("CUJ-9", detail: "Share QR visible and Demo Convoy loaded")
            } else {
                recordFail("CUJ-9", detail: "shareOk=\(shareOk), qrVisible=\(qrVisible), teamOk=\(teamOk), convoyLoaded=\(convoyLoaded)")
            }
        }

        print("=== CUJ SUMMARY ===")
        for p in passes { print("  " + p) }
        for f in failures { print("  " + f) }
        print("===================")

        if !failures.isEmpty {
            XCTFail("Failed CUJs (\(failures.count)): \(failures.joined(separator: " | "))")
        }
    }
}
