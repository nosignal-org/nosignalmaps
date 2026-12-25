# NoSignalMaps Mobile App (iOS & Android) — `org.nosignalmaps.app`

Offline-first **iOS** and **Android** mobile application for **NoSignalMaps** and **NoSignalMesh** (embedded Iroh QUIC P2P + pure-Rust/Swift OpenZIM loopback serving).

Built with Capacitor 6, MapLibre GL JS, a shared TypeScript UI (`src/`), SwiftPM `NoSignalNative` (iOS), and a pure-Rust UniFFI native core (`rust/openmapzim-iroh` -> `libopenmapzim_iroh.so` / `NoSignalMeshFFI.xcframework`).

---

## Key Capabilities (0.1.0)

- **100% Offline Map & Terrain Rendering**: Streams tiles locally from `.zim` archives over `127.0.0.1` (zero external network calls required in strict offline/air-gap mode).
- **Modular Layer Stacking**:
  - World Base (`nosignal_basemap_world.zim`, `z0–z6`)
  - Base Terrain (`nosignal_terrain_<region>.zim`, `z8–z15` 30 m + 1 m LiDAR)
  - **1m UHD Bare-Earth LiDAR Add-Ons** (`nosignal_terrain_uhd_<area>.zim`, `z16–z17`, multi-box footprint support, live `1m UHD · z16/z17` HUD badge, dashed coverage outline, parent-state pairing hints)
  - **Marine Bathymetry & S-102 UHD** (`marinezim_*.zim`, `z16–z17` additive overlays, CMOR shaders, ENC vector contours/soundings)
  - Satellite Imagery, Trails & USFS MVUM, Offline Streets (`streetzim`), Landcover / RF Clutter, and Custom Declarative UI Profiles.
- **4-Tier Smart Download Waterfall**: Local LAN (`_nosignalmesh._tcp` / `_openmapzim._tcp` mDNS + DNS-SD) -> Embedded Iroh QUIC P2P Swarm -> Public HTTP Mirrors -> R2 Seed-Gate leases, verified against the pinned official Ed25519 bootstrap key (overridable in Settings for self-hosted meshes).
- **NoSignalDrop (Phone-to-Phone Field Sharing)**: Offline hotspot/Wi-Fi transfer and compact QR tickets (`nosignalmaps://m?v=1&d=...`) with hard-blocked `personal_tracks*` privacy isolation.
- **Storage & Field Ergonomics**: Android SAF microSD card mounting (zero-copy `pread` over POSIX FDs), iOS Files app / Finder sideloading (`UIFileSharingEnabled`), offline CameraX+ZXing QR scanner (zero Google Play Services), locked-screen GPS track recording + GPX/KML/ATAK/iTAK Share Sheet export.

---

## Prerequisites

| Tool | Required For | Version |
| :--- | :--- | :--- |
| **Node.js & npm** | Shared web bundle (`src/`) | Node 20+ |
| **Rust (`rustup` + `cargo`)** | Embedded `nosignalmesh` UniFFI native core | Rust 1.80+ |
| **Xcode** (macOS only) | iOS build, Simulator, TestFlight archive | Xcode 15.4+ / iOS 15+ |
| **JDK 17 + Android SDK** | Android Gradle build & APK packaging | JDK 17, API 34, NDK r26+ |
| **`cargo-ndk`** | Android `arm64-v8a` Rust cross-compile | Latest (`cargo install cargo-ndk`) |

---

## 1. Build the Shared Web Bundle

```bash
cd apps/mobile-companion
npm install
npm run build
```

Type-check only:

```bash
npx tsc --noEmit
```

---

## 2. Build the Rust UniFFI Native Core (`NoSignalMesh`)

From the **repository root**:

```bash
# Verify Rust + Android NDK + Xcode toolchain readiness
./scripts/build_mobile_uniffi.sh --check

# Android (arm64-v8a .so + Kotlin UniFFI bindings -> build/mobile-uniffi/android/ + apps/mobile-companion/android/)
./scripts/build_mobile_uniffi.sh --android --sync-android

# iOS (device + simulator XCFramework + wrapped Swift bindings -> build/mobile-uniffi/ios/ + ios/NoSignalNative/)
./scripts/build_mobile_uniffi.sh --ios --sync-ios
```

> **Note:** On iOS, `NoSignalNative/Package.swift` conditionally links `NoSignalMeshFFI.xcframework` when present. Without it staged, `swift test` and offline ZIM viewing still compile and run cleanly using `ZimIdxClusterFallbackReader` + vendored BSD `CZstd`.

---

## 3. Android: Build, Sign & Sideload APK

### 3.1 Configure Android SDK

Create `apps/mobile-companion/android/local.properties` (gitignored):

```properties
sdk.dir=/path/to/Android/sdk
```

### 3.2 Sync Web Assets & Run Unit Tests

```bash
cd apps/mobile-companion
npm run build
npx cap sync android

cd android
./gradlew testStandardDebugUnitTest
```

### 3.3 Build Debug or Release APKs

Two product flavors are provided:
- **`standard`**: Lean APK (~20–30 MB); downloads or imports `.zim` packs after install.
- **`withWorldBasemap`**: Bundles `nosignal_basemap_world.zim` (or legacy `openmapzim_world_base.zim`) inside APK assets for first-boot offline basemap provisioning.

```bash
cd apps/mobile-companion/android

# Standard debug APK (sideload immediately via ADB)
./gradlew assembleStandardDebug

# Bundled world basemap flavor (pass path or place file in repo dist/nosignal_basemap_world.zim)
./gradlew assembleWithWorldBasemapDebug -PworldBasemapPath=/path/to/nosignal_basemap_world.zim
```

### 3.4 Release Signing (Open-Source Safe — No Hardcoded Keystore Paths)

Release APKs require explicit signing parameters via environment variables or `local.properties` (never committed to git):

```bash
export NOSIGNAL_KEYSTORE_PATH=/path/to/your-release.jks
export NOSIGNAL_KEYSTORE_PASSWORD='...'
export NOSIGNAL_KEY_ALIAS='nosignal'
export NOSIGNAL_KEY_PASSWORD='...'

./gradlew assembleStandardRelease
# Or build an unsigned release APK for verification/CI:
./gradlew assembleStandardRelease -PunsignedRelease=true
```

### 3.5 Sideload onto an Android Device

```bash
adb install -r apps/mobile-companion/android/app/build/outputs/apk/standard/debug/app-standard-debug.apk
```

Or copy the `.apk` directly to your device and install via the system package installer. To add offline `.zim` maps from a microSD card or `Downloads/`, open **More -> Storage -> Mount Folder (SAF)** inside the app.

---

## 4. iOS: Build, Test & TestFlight Archive

### 4.1 Run SwiftPM Unit Tests (macOS)

```bash
cd apps/mobile-companion/ios/NoSignalNative
swift test
```

### 4.2 Sync Web Assets & CocoaPods

```bash
cd apps/mobile-companion
npm run build
npx cap sync ios
```

### 4.3 Optional: Stage Bundled World Basemap

To bundle `nosignal_basemap_world.zim` (and `.zim.idx`) into the iOS app bundle:

```bash
# Auto-discovers dist/nosignal_basemap_world.zim{,.idx} or dist/openmapzim_world_base.zim{,.idx}
./scripts/stage_ios_bundled_basemap.sh

# Or specify a custom source directory containing the world basemap files:
./scripts/stage_ios_bundled_basemap.sh --src /path/to/dir-containing-basemap
```

### 4.4 Configure Local Signing (No Personal Team ID Committed)

`App.xcodeproj` reads `DEVELOPMENT_TEAM` from `$(NOSIGNAL_DEVELOPMENT_TEAM)` so no personal Apple Team ID is checked into git.

- **Option A (Xcode GUI):** Open `apps/mobile-companion/ios/App/App.xcworkspace`, select the **App** target -> **Signing & Capabilities**, and choose your Apple Developer Team (and a custom Bundle Identifier if sideloading with a free Apple ID).
- **Option B (CLI / `LocalSigning.xcconfig`):** Pass `NOSIGNAL_DEVELOPMENT_TEAM` directly on the `xcodebuild` command line, or copy `ios/App/LocalSigning.xcconfig.example` to `ios/App/LocalSigning.xcconfig` (gitignored) and pass `-xcconfig apps/mobile-companion/ios/App/LocalSigning.xcconfig`:

```bash
xcodebuild \
  -workspace apps/mobile-companion/ios/App/App.xcworkspace \
  -scheme App \
  -configuration Release \
  -archivePath build/NoSignalMaps.xcarchive \
  NOSIGNAL_DEVELOPMENT_TEAM=YOUR_TEAM_ID \
  archive
```

To upload to **TestFlight**, archive with an `Apple Distribution` certificate & App Store provisioning profile (with **Hotspot Configuration** capability enabled for NoSignalDrop) and distribute via Xcode Organizer or Apple Transporter. See `docs/IOS_APP_STORE_AUDIT.md` for Privacy Manifest and US EAR export-compliance notes.

---

## 5. Sideloading `.zim` Map Packs Without Internet

- **iOS**: Connect via USB (Finder) or open the **Files** app -> **On My iPhone -> NoSignalMaps** and drop `.zim` (and optional `.zim.idx`) files directly into the folder, or tap any `.zim` file and choose **Open in NoSignalMaps**.
- **Android**: Use **More -> Storage -> Mount Folder (SAF)** to grant read access to any folder on internal storage or a microSD card containing `.zim` files, or use `adb push <pack>.zim /sdcard/Android/data/org.nosignalmaps.app/files/zims/`.
- **LAN Auto-Discovery**: Run `nosignalmesh-node` on your laptop/NAS; both iOS and Android automatically discover `_nosignalmesh._tcp` and `_openmapzim._tcp` over mDNS.

---

## Architecture & Module Map

- **`src/main.ts` / `index.html`**: Map-first Capacitor companion shell, Layers & 3D Bathy/Topo controls, PACE/Polygon Area Slicer, 4-tier download queue, and Custom UI profile manager.
- **`src/picker_map.ts`**: MapLibre GL canvas, multi-archive loopback ZIM mounting (`terrain`, `terrain-uhd`, `marinezim`, `marine-s102-uhd`, `imagery`, `trails`, `streets`, `rf-clutter`), dashed UHD coverage outlines, and PACE rings (`z7–z17`).
- **`src/native_bridge.ts`**: Unified TypeScript bridge to iOS (`NoSignalBridgePlugin.swift` + `NoSignalNative`) and Android (`NoSignalNativePlugin.kt` + `NoSignalMeshBridge.kt`).
- **`ios/NoSignalNative/`**: Pure-Swift `NoSignalLoopbackCore` (OpenZIM reader + BSD `CZstd`, HTTP 206 loopback server, Bonjour/LAN discovery, Ed25519 bootstrap verifier, range-slice planner) and `NoSignalCapacitorPlugin`.
- **`android/app/src/main/java/org/nosignalmaps/app/`**: Pure-Rust UniFFI bridge (`NoSignalMeshBridge.kt`), SAF microSD storage (`SafZimStorageManager.kt`), WorkManager downloader (`ZimDownloadWorker.kt`), mDNS/DNS-SD discovery (`LanDiscoveryManager.kt`), offline CameraX+ZXing QR (`QrScannerActivity.kt`), and foreground GPS/Drop services.
