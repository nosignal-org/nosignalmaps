# NoSignalMaps iOS — App Store Review, TOS & Security Audit

**Audit date:** 2026-12-20  
**Worktree / branch:** `feat/ios-testflight-client` (`b2b05a5` + `c77ee8d`)  
**Audited artifact:** `/tmp/NoSignalMaps.xcarchive/Products/Applications/App.app` (`org.nosignalmaps.app`, v0.1.0 build 1, `arm64`, min iOS `15.0`)  
**Overall status:** **PASS WITH WARNINGS (0 hard blockers for TestFlight; 3 pre-public-App-Store actions noted)**

---

## Summary Table

| # | Audit Area | Guideline / Ref | Status | Summary |
| --- | --- | --- | --- | --- |
| 1 | Private API & Linked Frameworks (`otool -L`) | 2.5.1 | **PASS** | Zero private Apple frameworks linked; zero disallowed private API selectors in first-party Swift. |
| 2 | Privacy Manifest (`PrivacyInfo.xcprivacy`) | 5.1.1 / Required Reason APIs | **PASS** | Valid plist in `App.app`; `NSPrivacyTracking = false`, `NSPrivacyCollectedDataTypes = []`, all 4 used categories declared with valid codes. |
| 3 | Permissions & Usage Descriptions | 5.1.1 | **PASS** | Plain-English strings, zero legacy jargon, zero silent startup prompts; in-app Privacy & Offline modal links to `https://nosignalmaps.com/privacy`. |
| 4 | Background Modes & Location Gating | 2.5.4 | **PASS** (WARN) | `allowsBackgroundLocationUpdates` + `showsBackgroundLocationIndicator` enabled strictly during active track recording and reset on stop. `NSLocationAlwaysAndWhenInUseUsageDescription` present though only When-In-Use is requested (see Note 3.1). |
| 5 | App Completeness & Offline Out-of-the-Box | 2.1, 4.2 | **PASS** | Bundled `overview_z0_6.pmtiles` (56.9 KB), `us_gazetteer.json` (25.2 KB), and full MapLibre GL bundle render offline; zero startup network requests; Archive.org/LAN 503s degrade gracefully. |
| 6 | WebView Security, Dynamic Code & ATS | 2.5.2 / ATS | **PASS** | All `innerHTML` writes use `escapeHtml()`; zero `eval`/`new Function`; no remote executable code download; `NSAllowsArbitraryLoads = false`, `NSAllowsLocalNetworking = true`. |
| 7 | Loopback & `personal_tracks*` Isolation | Security | **PASS** (WARN) | `LoopbackZimServer` binds strictly `127.0.0.1` (`.ipv4(.loopback)`); `LoopbackRequestGuard` rejects RFC1918/`0.0.0.0`; `personal_tracks*` hard-blocked across JS, Swift, and Rust. Defense-in-depth check inside `LoopbackZimServer.handleDownload` recommended (see Note 4.1). |
| 8 | Entitlements (`HotspotConfiguration`) & Signing | 2.5.1 | **WARN** | `com.apple.developer.networking.HotspotConfiguration` justified for 1-scan NoSignalDrop join (`joinOnce = true`). Audited archive is Development-signed (`get-task-allow = true`); re-sign with `Apple Distribution` for TestFlight/App Store. |
| 9 | Export Compliance (US EAR / `ITSAppUsesNonExemptEncryption`) | US EAR 15 CFR §740.17 | **WARN** | `Info.plist` sets `ITSAppUsesNonExemptEncryption = false`, but `NoSignalMeshFFI` statically links non-Apple Rust crypto (`rustls 0.23.49`, `ring 0.17.14`, `iroh 1.7.0`, `aes-gcm 0.11.1`, `ed25519-dalek`). Must confirm BIS exemption / self-classification report before public App Store release (see Section 5). |
| 10 | Legacy Brand Leak Scan (`terrazim` / `openmapzim`) | Brand / Consistency | **PASS** (WARN) | Zero legacy filenames or UI/plist leaks. Intentional decode-only compat aliases & negative test assertions documented; `public/data/us_gazetteer.json` keeps `"schema": "terrazim.us-gazetteer.v1"` pinned by `test_m7_mobile_and_iroh.py` (see Section 6). |
| 11 | AppIcon & Binary Packaging | Asset Spec | **PASS** | `AppIcon-512@2x.png` (`1024x1024`, `hasAlpha: no`), `AppIcon60x60@2x.png` (`120x120`, `hasAlpha: no`), `AppIcon76x76@2x~ipad.png` (`152x152`, `hasAlpha: no`). |
| 12 | Live Privacy Policy URL | 5.1.1(i) | **WARN** | Verify `https://nosignalmaps.com/privacy` returns HTTP 200 with matching offline/zero-tracking policy prior to App Review submission. |

---

## 1. Private API & Linked Frameworks (`otool -L`) — PASS

Inspected `/tmp/NoSignalMaps.xcarchive/Products/Applications/App.app/App` (Mach-O `arm64`, 22.19 MB) and all 4 embedded frameworks (`Capacitor.framework`, `CapacitorFilesystem.framework`, `CapacitorShare.framework`, `Cordova.framework`).

- **Public Apple frameworks linked by `App`:** `WebKit`, `SystemConfiguration`, `Foundation`, `AVFoundation`, `BackgroundTasks`, `CoreFoundation`, `CoreLocation`, `LocalAuthentication`, `MultipeerConnectivity`, `Network`, `NetworkExtension`, `Security`, `UIKit`.
- **Standard system dylibs:** `libresolv.9.dylib`, `libobjc.A.dylib`, `libSystem.B.dylib`, `libc++.1.dylib`, `libcompression.dylib`, and standard `/usr/lib/swift/libswift*.dylib` runtime libraries.
- **Private Apple frameworks:** **0** found in `App` or any embedded framework.
- **Disallowed private API patterns in first-party Swift (`NoSignalNative/Sources/`, `ios/App/App/`):** **0** occurrences of `dlopen`, `dlsym`, `performSelector`, `NSClassFromString`, `method_exchangeImplementations`, `LSApplicationWorkspace`, `advertisingIdentifier`, `ASIdentifierManager`, or `uniqueIdentifier`.
- **Expected undefined runtime symbols in linked binary:** `_dlopen`, `_dlsym`, `_dlclose`, `_dlerror`, `_sysctl`, `_sysctlbyname`, `_stat`, `_fstat`, `_clock_gettime` originate from Swift runtime / Rust `std` / `ring` / `tokio` (in `libopenmapzim_iroh.a`, the only OS symbol among these is `_sysctlbyname` for CPU feature detection / sysinfo). None invoke private APIs.

---

## 2. Privacy Manifest (`PrivacyInfo.xcprivacy`) — PASS

Verified built `/tmp/NoSignalMaps.xcarchive/Products/Applications/App.app/PrivacyInfo.xcprivacy` with `plutil -p`:

- `NSPrivacyTracking`: **`false`**
- `NSPrivacyTrackingDomains`: **`[]`**
- `NSPrivacyCollectedDataTypes`: **`[]`** (no analytics, ads, crash SDKs, or cloud data collection)
- `NSPrivacyAccessedAPITypes`:
  - `NSPrivacyAccessedAPICategoryUserDefaults` — **`CA92.1`** (app-local preferences)
  - `NSPrivacyAccessedAPICategoryFileTimestamp` — **`C617.1`**, **`DDA9.1`** (covers `FileManager.attributesOfItem` in `NoSignalNative` and `@capacitor/filesystem` reading `.creationDate` / `.modificationDate`)
  - `NSPrivacyAccessedAPICategoryDiskSpace` — **`E174.1`**, **`85F4.1`** (storage budget / free-space checks before downloading `.zim` packs)
  - `NSPrivacyAccessedAPICategorySystemBootTime` — **`35F9.1`** (monotonic timing in networking / runtime)
- `NSPrivacyAccessedAPICategoryActiveKeyboards`: **Not used** (0 symbols or references in `App`, `NoSignalMeshFFI`, Swift, or TS).
- **Embedded SDK manifests:** Both `Capacitor.framework/PrivacyInfo.xcprivacy` and `Cordova.framework/PrivacyInfo.xcprivacy` declare `NSPrivacyTracking = false`, `NSPrivacyCollectedDataTypes = []`, `NSPrivacyAccessedAPITypes = []`. `CapacitorFilesystem.framework` and `CapacitorShare.framework` do not ship separate manifests; their file-timestamp calls are covered by the host app's `PrivacyInfo.xcprivacy`.

---

## 3. Permissions, Background Modes & Privacy Notice — PASS (with Note 3.1)

### `Info.plist` Usage Descriptions
| Key | Value (verbatim from built `App.app/Info.plist`) |
| --- | --- |
| `NSCameraUsageDescription` | `Used only when you tap Scan QR to import a NoSignalDrop or NoSignalMesh map transfer ticket.` |
| `NSFaceIDUsageDescription` | `Used to unlock local NoSignalMaps operator and map-sharing controls on your device.` |
| `NSLocalNetworkUsageDescription` | `Used only when you explicitly scan or connect to local NoSignalMesh, NOMAD, or peer devices on your Wi-Fi network.` |
| `NSLocationWhenInUseUsageDescription` | `Centers the offline terrain map on your GPS position and previews elevation.` |
| `NSLocationAlwaysAndWhenInUseUsageDescription` | `Records continuous personal GPS tracks to local device storage while your screen is locked during an active track recording.` |

- **Zero legacy jargon:** No `TerraZIM` or `OpenMapZIM` references in any usage description.
- **Zero silent startup permission prompts:** Verified `AppDelegate.swift`, `NoSignalBridgeViewController.swift`, and `src/main.ts` (`initCompanionApp()`) do **not** call `requestWhenInUseAuthorization`, `requestAlwaysAuthorization`, `AVCaptureDevice.requestAccess`, `LAContext.evaluatePolicy`, or `startMeshNode` on launch. Prompts fire strictly on explicit user tap.
- **Background location gating (Guideline 2.5.4):** `BackgroundTrackRecorder.swift` sets `allowsBackgroundLocationUpdates = true` and `showsBackgroundLocationIndicator = true` only inside `startRecording(trackId:)` (lines 42–43) and resets both to `false` inside `stopRecording()` (lines 64–65). The UI updates the toggle label to `"Stop Track (Recording GPS…)"` and displays `"Background GPS track recording active (stored locally on device)."` while recording.
- **In-app Privacy & Offline Info notice (Guideline 5.1.1(i)):** `#btn-privacy-info` footer button in `index.html` opens `#privacy-modal` detailing zero tracking/analytics, 100% on-device storage, `personal_tracks*` hard-block, on-demand permissions, and link to `https://nosignalmaps.com/privacy`.
- **Note 3.1 (WARN — minor):** Both `BackgroundTrackRecorder.swift:45` and `NoSignalGeolocationPlugin` (`NoSignalBridgePlugin.swift:410`) request `When In Use` only (leveraging the iOS blue background indicator pill rather than escalating to `Always`). Leaving `NSLocationAlwaysAndWhenInUseUsageDescription` is valid but reviewers may note it isn't prompted — explain this in Review Notes or remove the key (updating `InfoPlistComplianceValidator` if removed) in a future cleanup.
- **Note 3.2 (Info):** `UIFileSharingEnabled = true` and `LSSupportsOpeningDocumentsInPlace = true` plus `org.openzim.zim` (`UTImportedTypeDeclarations`) enable user-initiated offline `.zim` sideloading via Finder / Files app. Explain clearly in Review Notes.
- **Note 3.3 (Info):** `UIBackgroundModes` contains `["location", "fetch", "processing"]`, paired with `BGTaskSchedulerPermittedIdentifiers = ["org.nosignalmaps.app.offpeaksync", "org.nosignalmaps.app.zimdownload"]`.

---

## 4. App Completeness, WebView Security & Isolation — PASS (with Note 4.1)

- **Offline out-of-the-box functionality (Guidelines 2.1, 4.2):** Confirmed inside `App.app/public/`:
  - `data/overview_z0_6.pmtiles` (56,940 B)
  - `data/us_gazetteer.json` (25,206 B)
  - `assets/index-BaUJNy9A.js` (1,174,681 B), `assets/index-Twyd4PtP.css` (69,961 B)
  - `index.html` (12,482 B)
  - Startup calls zero external HTTP endpoints. Archive.org pack list renders from local metadata; clicking Stream on unreachable LAN/Archive.org URLs catches `503|Failed to fetch|NetworkError|Load failed` and displays friendly offline guidance rather than a raw error or blank screen.
- **WebView XSS & Dynamic Code (Guideline 2.5.2):**
  - Every dynamic `innerHTML` assignment in `src/main.ts` (lines 206, 416, 606, 743) passes untrusted/data strings through `escapeHtml()`.
  - Zero `eval()`, `new Function()`, `outerHTML`, or `document.write()` calls in `apps/mobile-companion/src/`.
  - `capacitor.config.json` serves strictly bundled local `webDir: "dist"` over `iosScheme: "capacitor"`; no remote executable JS downloads.
- **ATS:** `NSAllowsArbitraryLoads = false`, `NSAllowsLocalNetworking = true`.
- **Loopback isolation:** `LoopbackZimServer.swift:64` binds strictly `requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: nwPort)` (`127.0.0.1`). `LoopbackRequestGuard` (`MissionDropCore.swift:1076-1083`) permits only `127.0.0.1`, `::1`, and `localhost`, rejecting RFC1918 addresses and `0.0.0.0`.
- **`personal_tracks*` hard-block:** Enforced in `MissionDropCore.swift:99`, `src/mission_drop_client.ts:217,653`, `src/origin_catalog.ts:432`, and Rust (`ticket.rs:198`, `sidecar.rs:707,3091`, `storage_mgr.rs:277`, `zim_scan.rs:120`).
- **Note 4.1 (WARN — defense-in-depth):** `LoopbackZimServer.handleDownload` rejects empty names, `/`, and `..`, and only serves archives explicitly registered via `registerArchive`, but adding an explicit `personal_tracks*` rejection inside `handleDownload` / `registerArchive` is recommended as defense-in-depth.

---

## 5. Entitlements, Signing & US EAR Export Compliance — WARN

### `HotspotConfiguration` Entitlement
- Built `App.app` entitlement: `com.apple.developer.networking.HotspotConfiguration = true`.
- **Justification:** Used strictly by `NoSignalDropManager.swift` (`NEHotspotConfigurationManager` with `joinOnce = true`) when a user scans a field `NoSignalDrop` QR ticket to temporarily join a peer/station local Wi-Fi hotspot in zero-cell environments and pull offline `.zim` map packs.

### Code Signing State
- Local development archives use `Apple Development` signing (so embedded entitlements include `get-task-allow = true`); `project.pbxproj` uses `$(NOSIGNAL_DEVELOPMENT_TEAM)` so no personal Apple Team ID is committed to source control.
- **Action for TestFlight / App Store:** Configure `NOSIGNAL_DEVELOPMENT_TEAM` (or `LocalSigning.xcconfig`), create an `Apple Distribution` certificate and App Store provisioning profile for `org.nosignalmaps.app` (with Hotspot Configuration enabled), re-archive, and verify `get-task-allow` is absent / `false` before uploading via Transporter/Xcode.

### US EAR Export Compliance (`ITSAppUsesNonExemptEncryption` + Rust Crypto)
- Built `Info.plist` currently declares **`ITSAppUsesNonExemptEncryption = false`**.
- **Third-party (non-Apple) cryptography statically linked via `NoSignalMeshFFI.xcframework` (`rust/openmapzim-iroh/Cargo.lock`):**
  - `iroh 1.7.0` / `iroh-relay 1.7.0` (QUIC transport)
  - `rustls 0.23.49` + `ring 0.17.14` (TLS 1.3 handshake, AEAD record protection)
  - `aes-gcm 0.11.1` (transitive / standard AEAD crate)
  - `ed25519-dalek 2.2.0` / `3.0.0` (Ed25519 signatures / node identity)
  - `blake3 1.8.9` and `sha2 0.10` (content hashing / integrity only — not confidentiality encryption)
- **Compliance determination (review before public App Store release):**
  - Because `rustls`/`ring`/`iroh` is **third-party (non-OS)** encryption rather than solely Apple's `URLSession`/`Security.framework`, setting `ITSAppUsesNonExemptEncryption = false` relies on qualifying for a **US EAR exemption** (such as standard HTTPS/TLS-equivalent transport security / authentication / integrity checking under Category 5, Part 2 Note 4 or Mass Market encryption under 15 CFR §740.17(b)(1)).
  - **Before public App Store release** (and external TestFlight if prompted by App Store Connect):
    1. Confirm whether the app uses *only* standard encryption for authentication/integrity/TLS transport (no custom ciphers, no end-to-end encrypted user messaging). Note: `private_sync` uses `EndpointId` allowlisting over standard TLS 1.3/QUIC.
    2. If claiming EAR §740.17(b)(1) / §742.15(b) **self-classification** (rather than Apple OS-only exemption), you must answer **Yes** to "Does your app use encryption?" in App Store Connect, select the appropriate exemption category for standard/mass-market encryption, and file the **annual self-classification report** with BIS & NSA (by February 1 each year, referencing ECCN `5D992.c` as applicable).
    3. Consult export-compliance counsel before changing `ITSAppUsesNonExemptEncryption` or distributing publicly worldwide (especially to embargoed/restricted jurisdictions, e.g., France previously required separate declaration documentation for certain non-exempt apps).

---

## 6. Legacy Name Leak Scan (`terrazim` / `openmapzim`) — PASS (with Documented Compat Items)

Ran case-insensitive grep and filename scan across `apps/mobile-companion/` (excluding `node_modules`, `Pods`, `build`, `dist`, `Frameworks`, `.build`, `DerivedData`, `assets`, `.swiftpm`, `package-lock.json`, `Podfile.lock`).

- **Legacy filenames:** **0** found.
- **User-facing UI, `Info.plist`, Bonjour, URL schemes:** **0** leaks.
  - `CFBundleDisplayName` / `CFBundleName`: `NoSignalMaps`
  - `CFBundleIdentifier`: `org.nosignalmaps.app`
  - `NSBonjourServices`: `["_nosignaldrop._tcp", "_nosignalmesh._tcp", "_openmapzim._tcp"]` (interoperates with `nosignalmesh-node` mDNS-SD broadcaster)
  - `CFBundleURLTypes`: `["nosignalmaps", "nosignalmesh"]` (no `terrazim`)
- **Intentional backward-compatibility aliases (kept for decoding existing tickets/catalogs; never emitted):**
  - `ios/NoSignalNative/Sources/NoSignalLoopbackCore/MissionDropCore.swift:18,393` — `qrSchemeLegacy = "terrazim://m?v=1&d="` (decode-only)
  - `src/mission_drop_client.ts:12,33,387,393,400,808` — legacy `terrazim://` QR URI decode-only
  - `src/origin_catalog.ts:289,295,299,300` — legacy pack-name recognition (`openmapzim_viewer`, `terrazim_trails`, `terrazim_imagery`) for external catalogs
  - `android/app/src/main/java/org/nosignalmaps/app/LoopbackZimServer.kt:116` — `openmapzim_viewer` fallback lookup
- **Negative assertions (tests/validators intentionally referencing forbidden names):**
  - `InfoPlistComplianceValidator.swift:93-106`, `MissionDropCoreTests.swift:287-293`
- **Gitignored FFI / Rust crate internal symbols (not user-facing):**
  - `NoSignalMesh.generated.swift` (`ffi_openmapzim_iroh_*` / `uniffi_openmapzim_iroh_*` C ABI names)
  - Compiled ALPN/crate strings inside `libopenmapzim_iroh.a` (`/openmapzim/bao-range/1`, `/openmapzim/bwprobe/1`, `openmapzim_iroh::metrics_db`, `openmapzim_iroh::policy`)
- **WARN — Bundled internal JSON (`public/data/us_gazetteer.json`, copied into `App.app/public/data/us_gazetteer.json`):**
  - Contains `"schema": "terrazim.us-gazetteer.v1"` and `recommendedPacks` IDs like `"terrazim_us-ut-zion"`. **Not displayed to users** (`src/main.ts` renders only `h.name` and `h.state`). Currently pinned by `tests/test_m7_mobile_and_iroh.py:179`; migrate schema + test together in a follow-up PR.

### Additional Release Notes (Non-Blocking)
- **Upstream `libzim` note:** `./scripts/fetch_libzim_xcframework.sh` returns HTTP 404 on `libzim_xcframework-9.2.3.tar.gz`. TestFlight v1 uses `ZimIdxClusterFallbackReader` (uncompressed `.zim.idx` clusters). Compressed `.zim` clusters require migrating to `CoreKiwix.xcframework` (`libkiwix_xcframework-14.2.1-2.tar.gz`).
- **Companion follow-up:** `test_android_native_shell_libzim_and_security` and `viewer/dist/` budget tests noted in Phase 2 remain separate non-iOS items.

---

## App Store Connect — Ready-to-Paste Review Notes

```text
NoSignalMaps is an offline-first terrain map viewer and local field map-sharing utility designed for backcountry, emergency, and zero-cell environments.

OFFLINE OUT-OF-THE-BOX:
- No account or login is required.
- Launch works completely offline using the bundled world overview map (overview_z0_6.pmtiles) and offline US Gazetteer (us_gazetteer.json). Type "Zion", "Yosemite", or "Pisgah" in the search bar to jump to a region immediately.
- Optional LAN/NOMAD and Archive.org catalog entries are only fetched when the user taps "LAN" or "Stream" and degrade gracefully with a friendly status message when offline.

PERMISSIONS (ALL ON-DEMAND, ZERO STARTUP PROMPTS):
- Location (When In Use): Requested only when centering on GPS or starting a track recording.
- Background Location (UIBackgroundModes: location): Enabled strictly while a user-initiated GPS track recording is active; displays the blue iOS background location indicator pill and resets to disabled immediately when "Stop Track" is tapped. Tracks remain strictly local on device (never uploaded or shared).
- Camera: Requested only when tapping "Scan" to import a NoSignalDrop/NoSignalMesh QR transfer ticket. (On Simulator or without camera, users can paste a URI directly.)
- Local Network & Bonjour (_nosignaldrop._tcp, _nosignalmesh._tcp): Used only when the user explicitly scans/connects to local Wi-Fi peers or starts the embedded peer node.
- Hotspot Configuration (NEHotspotConfigurationManager, joinOnce=true): Used only after scanning a peer's NoSignalDrop QR code to temporarily join an ad-hoc field hotspot and download offline .zim map archives.
- Face ID (NSFaceIDUsageDescription): Optional local unlock for operator/map-sharing controls.
- Files Sharing (UIFileSharingEnabled, LSSupportsOpeningDocumentsInPlace, org.openzim.zim): Lets users sideload offline .zim map archives directly via the Files app or Finder.

PRIVACY & SECURITY:
- Zero tracking, zero analytics, zero ads, and zero third-party ad/telemetry SDKs.
- Tap "Privacy & Offline Info" in the app footer (or visit https://nosignalmaps.com/privacy) for full details.
- Files named personal_tracks* are hard-blocked from peer/LAN sharing.
- Local embedded HTTP viewer server binds strictly to loopback (127.0.0.1).

HARDWARE NOTE:
- Physical peer-to-peer hotspot join (NEHotspotConfigurationManager), AWDL MultipeerConnectivity, and camera QR scanning require two physical iOS devices. All other map browsing, gazetteer search, PACE Bullseye AOI selection, and offline UI controls work on a single device with no external hardware or server.
```

---

## App Store Connect — Export Compliance Notes (Ready to Paste)

```text
Encryption Summary:
NoSignalMaps links standard open-source Rust networking libraries (iroh 1.7.0, rustls 0.23.49, ring 0.17.14, ed25519-dalek, blake3, sha2, aes-gcm) solely for:
1. Standard TLS 1.3 / QUIC transport encryption for optional peer-to-peer offline map archive (.zim) transfers (NoSignalMesh).
2. Ed25519 node identity authentication and BLAKE3/SHA-256 content-integrity verification.
The app does not implement proprietary/custom cryptographic algorithms and does not provide general-purpose end-to-end encrypted messaging.

Pre-Release Checklist for Publisher:
- Verify whether your distribution qualifies under US EAR Category 5, Part 2 Note 4 (authentication/integrity/limited-to-transport) or Mass Market §740.17(b)(1) self-classification (ECCN 5D992.c).
- If non-Apple crypto (`rustls`/`ring`) triggers the "Yes" answer in App Store Connect's Export Compliance questionnaire, submit the appropriate BIS/NSA annual self-classification report by February 1 each year and retain confirmation on file.
- Re-archive with an Apple Distribution certificate (confirming `get-task-allow` is absent) before uploading to TestFlight / App Store Connect.
```
