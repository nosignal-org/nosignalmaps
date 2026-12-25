# NoSignalMaps & NoSignalMesh Android Mobile App — Implementation & Rollout Plan

> **Status:** Canonical Implementation Plan (Phase 1 Architecture Complete — Ready for User Decision Sign-Off & Phase 2 Build)
> **Baseline Verified:** 2026-12-23 | **Worktree:** `<worktree-root>` (`terrazim-android-wt`) | **Branch:** `feat/android-mobile-app`
> **Git Base Commit:** `origin/main` @ `d5f5067ccf3128e3ba78685c8940f690e842359a` (`d5f5067`)
> **Target Device:** Sonim XP10 (`arm64-v8a`, Snapdragon 480 5G, Adreno 619, 6 GB RAM, 5.5" IPS LCD, 1 TB microSDXC, Android 12/13) — Sideload-First Release APK
> **Companion Docs:** [`ANDROID_APP_SPEC.md`](ANDROID_APP_SPEC.md) · [`ANDROID_APP_TDD.md`](ANDROID_APP_TDD.md) · [`ANDROID_APP_VALIDATION_SPEC.md`](ANDROID_APP_VALIDATION_SPEC.md) · [`FIELD_MISSION_DROP_SPEC.md`](FIELD_MISSION_DROP_SPEC.md) · [`MOBILE_CONTROL_PLANE_SECURITY_SPEC.md`](MOBILE_CONTROL_PLANE_SECURITY_SPEC.md) · [`BYO_CLOUD_RANGE_SPEC.md`](BYO_CLOUD_RANGE_SPEC.md) · [`UI_PROFILES_SPEC.md`](UI_PROFILES_SPEC.md)
> **Schemas:** `nosignal.catalog.v1` · `nosignal.bootstrap.v1` · `nosignal.deltas.v1` · `nosignalmaps.mission-manifest.v1` · `openmapzim.ui-profile.v1` · `terrazim.zim-idx.v1` · `openmapzim.map-config.v1`

---

## 1. Executive Summary & Verified Baseline (2026-12-23)

### 1.1 Strategic Objective

Deliver a **100% offline-capable, small-footprint (`<= 20 MB` default release APK), Rust-first Android application (`org.nosignalmaps.app`)** unifying the full **NoSignalMaps** multi-ZIM 3D offline mapping stack and the embedded **NoSignalMesh** Iroh P2P / NoSignalDrop engine, tailored for rugged field sideloading on the **Sonim XP10** (`arm64-v8a`) with zero Google Play Services dependency and zero external network requests on cold launch.

### 1.2 Verified Codebase & APK Size Smoking Gun

An audit of `<main-repo>` (read-only; main working copy is dirty at `2a525ef` and MUST NOT be touched) and sibling worktrees (`terrazim-ios-wt`, `terrazim-mesh-bin-wt`, `terrazim-qa-wt`) revealed three decisive architectural findings:

1. **Current Android debug APK is `59 MB` (`65.2 MB` uncompressed) *before* adding Rust:**
 - `org.kiwix:libkiwix:2.7.0` alone consumes **`53.4 MB` uncompressed** (`libkiwix.so` 28.3 MB + `libzim.so` 18.4 MB + `libzim_wrapper.so` 2.8 MB + `libkiwix_wrapper.so` 2.1 MB + `libc++_shared.so` 1.8 MB), stored uncompressed under `useLegacyPackaging = false` for 16 KB page alignment.
 - Debug `classes.dex` is `9.2 MB` because `isMinifyEnabled = false`.
2. **Prebuilt unstripped Rust `libopenmapzim_iroh.so` is `37 MB` (+ ~`6 MB` stray `libiroh*/libirpc*.so`):**
 - `rust/openmapzim-iroh/Cargo.toml` currently defines **no `[profile.release]`** size/LTO/strip flags and compiles server-only dependencies (`webui`, `leaderboard`, `redb`, Axum admin dashboard) into the mobile `.so`.
 - Adding a naive Rust integration on top of `libkiwix` would produce an unacceptable **`~96–105 MB` APK**.
3. **Eliminating `libkiwix` in favor of a pure-Rust OpenZIM 6.2/6.3 reader + Rust mobile release profile + R8 cuts the APK by ~80%:**
 - Replacing `org.kiwix:libkiwix:2.7.0` with a pure-Rust ZIM reader inside `libopenmapzim_iroh.so` removes **`-53.4 MB`** immediately (mirroring the proven iOS `ZimArchiveReader.swift` + `CZstd` pattern), while enabling direct POSIX `fd` `pread()` over Android SAF microSD files.
 - Adding `[profile.release]` (`opt-level = "z"`, `lto = true`, `codegen-units = 1`, `panic = "abort"`, `strip = "symbols"`) and Cargo `--no-default-features --features mobile` shrinks `libopenmapzim_iroh.so` from `37 MB` to an estimated **`~10–14 MB`** (`arm64-v8a` only, stripping all stray `.so` files).
 - Reusing the iOS-validated Capacitor 6 + MapLibre GL JS v5 companion UI (`apps/mobile-companion/dist/` = **`1.6 MB`**) + enabling R8 (`isMinifyEnabled = true`, `isShrinkResources = true`) yields a **complete, release-signed `arm64-v8a` APK of `~14–20 MB`** (`standard` flavor) or **`~26–32 MB`** (`withWorldBasemap` flavor bundling the `11.9 MB` `nosignal_basemap_world.zim`).

### 1.3 Verified Git Baseline & Selective Branch Reconciliation

| Repository / Worktree | Branch | Commit | Relevant Assets & Status |
| :--- | :--- | :--- | :--- |
| `<main-repo>` *(DO NOT TOUCH — dirty)* | `main` | `2a525ef` (dirty) | Main working copy with unrelated uncommitted changes. Read-only reference only. |
| **`origin/main`** *(Selected Base)* | `origin/main` | **`d5f5067ccf3128e3ba78685c8940f690e842359a`** (`d5f5067`) | Latest `okf/`, signed catalogs/deltas (`e06d7e1`), Garmin `.kmz` (`82cae90`), ODbL/Fed POIs & Trails (`ed6a39f`), FieldNotes v2 (`6ff43e1`), latest `rust/openmapzim-iroh/` (`+2,908` LOC newer than `ios-wt`, 79 offline Rust tests), Android `.gitignore` (`92479f1`). |
| `<sibling>/terrazim-ios-wt` | `feat/ios-testflight-client` | `86a3d2e` | Full 18,678-LOC consumer map-first companion (`apps/mobile-companion/src/`, `1.6 MB` dist), updated `viewer/` (S-102 UHD, CMOR, HAM-UI), Android `NoSignalNativePlugin.kt` rename. **0 Rust conflicts** vs `origin/main` (only 4 minor text conflicts in `background_sync.ts`, `BACKLOG.md`, `mvp-cutline-and-backlog.md`, `trails_pack.py`). |
| `<sibling>/terrazim-mesh-bin-wt` | `feat/nosignalmesh-cross-binary` | `3d40dc1` | Standalone `nosignalmesh-node` (`bootstrap_client.rs`, `webui.rs`). Has 4 Rust conflicts against `origin/main`; **do not merge directly** — port only needed Ed25519 bootstrap verification helpers if missing from `origin/main`. |
| `<sibling>/terrazim-qa-wt` | `test/ios-mesh-and-zim-ui-validation` | `cc6ebea` | 3 offline QA suites (`test_ios_phone_to_phone_simulation.py`, `test_zim_uis_and_companion_validation.py`, `test_ble_mesh_cot_simulation.py`). Reusable patterns for Android Playwright & protocol validation. |
| **`<worktree-root>` (`terrazim-android-wt`)** *(Active Build Worktree)* | **`feat/android-mobile-app`** | **`d5f5067`** *(created)* | Isolated worktree branched cleanly from `origin/main`. Phase 2 will selectively merge/cherry-pick shared `apps/mobile-companion/src/`, `viewer/`, and `NoSignalNativePlugin.kt` updates from `86a3d2e` on top of `d5f5067`. |

---

## 2. Outstanding Decisions & Recommended Approaches

All architectural decisions below carry a concrete **RECOMMENDED** approach so Phase 2 implementation can proceed immediately upon user sign-off (or with any requested overrides):

| # | Decision | Options Considered | APK / UX / Engineering Impact | **RECOMMENDED Approach** |
| :-: | :--- | :--- | :--- | :--- |
| **D1** | **Android UI Shell & Map Engine** | **(A)** Reuse Capacitor 6 + Android WebView (`apps/mobile-companion`) vs **(B)** New pure Kotlin/Jetpack Compose + MapLibre Native Android SDK | **(A)** Reuses 18.7k LOC iOS-validated MapLibre GL JS v5 custom WebGL2 shaders (Terrain-RGB hillshade, NOAA cast shadows, slope/aspect bands, CMOR S-102 bathy, HAM-UI, swappable UI profiles, Custom UI `.zim` mounting) at only `1.6 MB` web asset cost.<br>**(B)** MapLibre Native Android lacks custom Terrain-RGB CPU/WebGL2 hillshade, cast-shadow, and CMOR shader parity and cannot execute decoupled `nosignal_ui_*.zim` HTML/JS packs. | **(A) Capacitor 6 + WebView (`org.nosignalmaps.app`).** Keep WebView hardware-accelerated and push all heavy binary/network/ZIM/P2P logic to Rust. |
| **D2** | **ZIM Archive Reader Engine** | **(A)** Pure-Rust OpenZIM 6.2/6.3 reader (`zim_reader.rs`: `comp=1` uncompressed + `comp=5` Zstd) inside `libopenmapzim_iroh.so` vs **(B)** Keep `org.kiwix:libkiwix:2.7.0` | **(A)** Eliminates **`53.4 MB`** of uncompressed C++ `.so` bloat (`libkiwix`, `libzim`, `libc++_shared`), enables direct POSIX `fd` `pread()` on Android SAF microSD files, and unifies ZIM reading + loopback HTTP + Iroh BAO in one Rust crate.<br>**(B)** Forces APK `>= 75 MB` even before Rust. | **(A) Pure-Rust OpenZIM 6.2/6.3 reader in `rust/openmapzim-iroh`.** Remove `org.kiwix:libkiwix:2.7.0` completely. |
| **D3** | **Bundled World Basemap in APK** | **(A)** `standard` flavor bundles `56 KB` `overview_z0_6.pmtiles` + `25 KB` `us_gazetteer.json` only (`~15.8 MB <= 22 MB` APK) vs **(B)** `withWorldBasemap` flavor also embeds `11.9 MB` `openmapzim_world_base.zim` (`~27.7 MB <= 32 MB` APK, auto-provisioned into `filesDir/zims/` on first launch with zero `adb push`) | **(A)** Meets ultra-small APK target (`<= 22 MB`) while booting straight to an offline overview map + US search with zero network.<br>**(B)** Turnkey zero-setup global z0–z7 basemap out of the box on first boot at `+11.9 MB` APK cost (uncompressed `noCompress += "zim"` for fast extraction). | **(B) APPROVED: `withWorldBasemap` flavor as the turnkey Sonim XP10 sideload build** (`<= 32 MB`, bundling `assets/bundled_zims/openmapzim_world_base.zim` with idempotent first-boot provisioning), while keeping the lean **`standard`** flavor (`<= 22 MB`) built and verified in parallel. |
| **D4** | **microSD `.zim` Storage Access** | **(A)** Android SAF (`ACTION_OPEN_DOCUMENT_TREE` + persistable URI + `ParcelFileDescriptor` -> Rust `dup` `fd` `pread`) + app-private microSD auto-scan (`getExternalFilesDirs(null)[1]`) vs **(B)** `MANAGE_EXTERNAL_STORAGE` (sideload-only) | **(A)** Works identically for sideload AND future Google Play distribution, reads multi-GB `.zim` files in-place on 1 TB microSDXC with **zero copy to internal storage**, and supports USB/PC drag-and-drop into `Android/data/org.nosignalmaps.app/files/zims/`.<br>**(B)** Triggers Play Store rejection and requires manual Settings toggle. | **(A) SAF + `ParcelFileDescriptor` -> Rust `fd` + app-private microSD auto-scan.** Warn user if FAT32 `4 GB` file limit is detected on card. |
| **D5** | **Advanced Viewer Tools (`viewshed`, `LOS`, `A*`, `HAM-UI`, `Garmin KMZ`)** | **(A)** Mount decoupled `< 2 MB` UI `.zim` packs (`openmapzim_viewer.zim`, `nosignal_ui_ham.zim`, `nosignal_ui_marine.zim`, `nosignal_ui_topo.zim`) on `127.0.0.1` alongside the companion app vs **(B)** Bundle all `viewer/dist` inline in APK | **(A)** Keeps APK small and preserves NoSignalMaps' decoupled UI `.zim` architecture so users can drop updated UI packs onto microSD and launch them 100% offline inside the app.<br>**(B)** Adds `+1.4 MB` per bundled viewer and couples UI updates to APK rebuilds. | **(A) Dual-capable:** Ship companion map-first UI (`1.6 MB`) + auto-mount any installed `nosignal_ui_*.zim` / `openmapzim_viewer.zim` on `127.0.0.1` (optional `+1.4 MB` embedded fallback viewer flag if requested). |
| **D6** | **Offline QR Scanner Library** | **(A)** AndroidX CameraX + pure-Java `com.google.zxing:core:3.5.3` (`~550 KB`, Apache-2.0, zero Play Services) vs **(B)** Google ML Kit Barcode Scanning (`~4–8 MB` bundled or Play Services dynamic download) | **(A)** Guaranteed 100% offline on de-Googled or air-gapped Sonim XP10 units; `<= 600 KB` APK footprint; scans V1–V15 `<= 520 B` Mission QRs reliably.<br>**(B)** Fails offline if unbundled, or adds `4–8 MB` native `.so` bloat if bundled. | **(A) CameraX + `com.google.zxing:core:3.5.3`.** Zero Google Play Services (`com.google.android.gms`) anywhere in the APK. |
| **D7** | **Default Network Posture** | **(A)** Strict **Offline / Air-Gap Default** (`strictOfflineAirGap = true` until user explicitly enables Online/Sync) vs **(B)** Hybrid auto-fetch of OpenFreeMap / remote catalog when internet is present | **(A)** Guarantees `external_requests == []` on cold launch even when Wi-Fi/5G is enabled on the phone; user explicitly opts into Online Mode, Bootstrap/Seed-Gate sync, BYO Cloud, or WAN Iroh relay.<br>**(B)** Risks accidental background telemetry/requests in field/EmComm use. | **(A) Strict Offline Default.** All online features remain 1-tap opt-in when connected. |
| **D8** | **Git Worktree Base & Shared Code Sync** | **(A)** Branch `feat/android-mobile-app` from `origin/main` (`d5f5067`) and selectively sync shared `apps/mobile-companion/src/`, `viewer/`, and `NoSignalNativePlugin.kt` from `feat/ios-testflight-client` (`86a3d2e`) vs **(B)** Branch directly from `86a3d2e` | **(A)** Cleanest PR against `main`; retains latest `okf/`, `rust/openmapzim-iroh/` (`+2,908` LOC), signed catalog & export, and Android `.gitignore`, with **0 Rust conflicts**.<br>**(B)** Misses 14 `origin/main` commits and causes Rust drift. | **(A) Base on `origin/main` (`d5f5067`)** + clean selective merge of `86a3d2e` companion/viewer/Android-rename changes (worktree already created at `d5f5067`). |
| **D9** | **v1 Sideload Scope vs Post-v1 Roadmap (, H4, Play Store)** | **(A)** Ship full NoSignalMaps + NoSignalMesh + NoSignalDrop + SAF microSD + Offline QR + Biometrics + BYO Cloud in v1 sideload APK; sequence native BLE Mesh CoT & H4 native SQLite in Phase 2 vs **(B)** Block v1 APK on BLE Mesh & H4 SQLite | **(A)** Delivers a battle-ready Sonim XP10 APK rapidly (pure-ZIM HAM-UI & Wi-Fi/Iroh CoT already work in v1 without H4 or BLE).<br>**(B)** Delays first hardware APK by weeks for orthogonal native subsystems. | **(A) Focused v1 sideload APK first,** with BLE Mesh CoT and H4 native SQLite cleanly scheduled post-v1. |

---

## 3. Release APK Size Budget (`arm64-v8a`)

Target: **`standard` Release APK `<= 20 MB`** (hard CI gate `<= 22 MB`), **`withWorldBasemap` Release APK `<= 32 MB`** (hard CI gate `<= 34 MB`).

| APK Component | Current Debug Baseline (No Rust) | Naive Unoptimized + Rust | **Target `standard` Release APK** | Optimization Lever |
| :--- | ---: | ---: | ---: | :--- |
| `libkiwix.so` + `libzim.so` + wrappers + `libc++_shared.so` | 53.4 MB | 53.4 MB | **0.0 MB** | Remove `org.kiwix:libkiwix:2.7.0`; use pure-Rust `zim_reader.rs` |
| `libopenmapzim_iroh.so` (`arm64-v8a`, uncompressed for 16 KB align) | 0.0 MB | 37.0 MB | **9.5 – 13.5 MB** | `[profile.release]` (`opt-level="z"`, `lto=true`, `codegen-units=1`, `panic="abort"`, `strip="symbols"`), `--no-default-features --features mobile` (drops `webui`/`redb`/`leaderboard`), `llvm-strip` |
| Stray `libiroh*.so` / `libirpc*.so` artifacts | 0.0 MB | 6.0 MB | **0.0 MB** | Copy **only** `libopenmapzim_iroh.so` into `jniLibs/arm64-v8a/` |
| `libjnidispatch.so` (JNA `arm64-v8a` for UniFFI) | 0.0 MB | 0.2 MB | **0.15 MB** | `net.java.dev.jna:jna:5.15.0@aar` filtered to `arm64-v8a` only |
| `classes.dex` (Capacitor + Kotlin + CameraX + `zxing:core` + Biometric + WorkManager) | 9.2 MB | 9.5 MB | **1.8 – 2.5 MB** | R8 `isMinifyEnabled = true`, `isShrinkResources = true`; remove `okhttp3` if Rust handles all HTTP |
| `assets/public/` (`apps/mobile-companion/dist/` + `overview_z0_6.pmtiles` + `us_gazetteer.json`) | 1.6 MB | 1.6 MB | **1.6 – 1.8 MB** | Vite production minification, self-hosted WOFF2 subset, zero source maps |
| Android resources (`res/`, `resources.arsc`, manifest) | 1.0 MB | 1.0 MB | **0.4 – 0.6 MB** | `isShrinkResources = true`, vector drawables only |
| **Total (`standard` flavor, `arm64-v8a` release APK)** | **~59 MB** *(65.2 MB raw)* | **~96–105 MB** | **~14 – 19 MB** | **~75–82% reduction vs naive; `< 20 MB` target** |
| Optional `nosignal_basemap_world.zim` (`withWorldBasemap` flavor) | — | — | **+11.9 MB** *(~26–31 MB total)* | Gradle `productFlavors`: `standard` vs `withWorldBasemap` |

> [!TIP]
> Because `packaging.jniLibs.useLegacyPackaging = false` stores `.so` files **uncompressed** inside the APK for Android 15+ 16 KB page alignment and zero-extraction mmap loading, every MB trimmed from `libopenmapzim_iroh.so` translates 1:1 into final APK size savings.

---

## 4. Rust vs. Kotlin Architectural Boundary

**"Rust for everything portable, binary, cryptographic, spatial, or networked; thin Kotlin strictly for Android OS hardware, storage permissions, and lifecycle APIs."**

| Layer / Concern | Owner | Exact Location | Rationale |
| :--- | :--- | :--- | :--- |
| **OpenZIM 6.2/6.3 Reader** (`comp=1` raw, `comp=5` Zstd, `TileAliaser` redirects, Base+Addendum, SAF `RawFd` `pread`) | **Rust** | `rust/openmapzim-iroh/src/zim_reader.rs` | Replaces 53.4 MB `libkiwix`; zero-copy `pread` over SAF microSD file descriptors; shared across Android/iOS/desktop. |
| **Loopback HTTP/1.1 Range Server (`127.0.0.1`) & Read-Only Drop Listener (`0.0.0.0:<drop_port>`)** | **Rust** | `rust/openmapzim-iroh/src/mobile_http.rs` | Single in-process Axum/hyper server shares `ZimRegistry`, `BlobStore`, `ShareScopeAcl`, and `LoopbackSessionGuard` token; avoids duplicating HTTP Range/MIME parsing in Kotlin and enforces `404` on admin routes / `403` on `personal_tracks*`. |
| **Iroh QUIC P2P Mesh, BLAKE3/BAO `16 KiB` Swarm, `ShareScopeAcl`, NoSignalDrop QR & Manifest v1** | **Rust** | `rust/openmapzim-iroh/src/{router,blob_store,lan_drop,ticket,qr_svg,uniffi_api}.rs` | Already built and tested (79 offline Rust tests on `origin/main`); exposed via UniFFI `org.nosignalmesh.ffi`. |
| **BYO Personal Cloud `RemoteRangeReader`, PACE Span Coalescing, Pure-Rust `write_minimal_zim`** | **Rust** | `rust/openmapzim-iroh/src/remote_range.rs` | Replaces 1,300+ LOC of platform-specific download/slicer code; works over dynamic LAN/hotspot IPs without weakening Android WebView `network_security_config`. |
| **Signed Bootstrap/Catalog/Delta Verification, Seed-Gate Client, Private Track Merge & `TZB1` Beacons** | **Rust** | `rust/openmapzim-iroh/src/{ticket,seed_gate,private_sync,uniffi_api}.rs` | Reuses existing `SignedBootstrapCatalog`, `verify_bootstrap_catalog_with_trust`, `SignedReleaseCatalog`, `verify_release_catalog`, and `CatalogTrustPolicy` in `ticket.rs` across all platforms. |
| **Capacitor Bridge & Plugin Dispatch** | **Kotlin (Thin)** | `MainActivity.kt`, `NoSignalNativePlugin.kt`, `NoSignalMeshBridge.kt` | Translates JS `PluginCall` to async Kotlin coroutines calling UniFFI `org.nosignalmesh.ffi` and Android managers. |
| **SAF microSD Folder Picker & `ParcelFileDescriptor` Lifecycle** | **Kotlin (Thin)** | `SafZimStorageManager.kt` | Android Scoped Storage requires `ACTION_OPEN_DOCUMENT_TREE` + `ContentResolver.openFileDescriptor(..., "r")` -> passes `dup` POSIX `fd` into Rust. |
| **Local-Only Hotspot, `WifiNetworkSpecifier`, Foreground Services, WakeLock, Battery Guardrails** | **Kotlin (Thin)** | `NoSignalDropHotspotManager.kt`, `NoSignalDropReceiver.kt`, `NoSignalDropForegroundService.kt`, `TrackForegroundService.kt` | Requires Android `WifiManager`, `ConnectivityManager`, `Service.startForeground` (`connectedDevice` / `location`), `PowerManager`, and `BatteryManager`. |
| **Offline Biometrics, GNSS Location, Offline QR Camera, mDNS/NSD, Background Work** | **Kotlin (Thin)** | `NoSignalBiometricGuard.kt`, `NoSignalGeolocationPlugin.kt`, `NoSignalBarcodePlugin.kt`, `LanDiscoveryManager.kt`, `ZimDownloadWorker.kt` | Native OS hardware APIs (`BiometricPrompt`, `LocationManager`, CameraX + `zxing:core`, `NsdManager`, `WorkManager`). |
| **MapLibre GL JS v5 3D Viewer, UI Profiles, PACE/Polygon Slicer, CoT Overlay, NoSignalDrop UI** | **TypeScript / WebView** | `apps/mobile-companion/src/` (+ optional mounted `nosignal_ui_*.zim`) | Shared 1:1 with iOS; compiled bundle is only `1.6 MB` with zero external requests. |

---

## 5. Offline-First & Zero-CDN Guarantees

1. **Strict Air-Gap Default (`strictOfflineAirGap = true`):** Cold startup in Airplane Mode (or with Wi-Fi/5G enabled) MUST execute **`0` external DNS/HTTP/HTTPS requests** (`external_requests == []`). All fonts (`Archivo`, `IBM Plex Sans`, `JetBrains Mono` WOFF2), MapLibre GL JS v5, `overview_z0_6.pmtiles`, and `us_gazetteer.json` are local inside `assets/public/`.
2. **Zero Google Play Services (`com.google.android.gms`):** GNSS uses Android framework `LocationManager` (`GPS_PROVIDER` / `FUSED_PROVIDER` fallback), QR scanning uses CameraX + pure-Java `zxing:core`, biometrics use `androidx.biometric`, and background sync uses `androidx.work`. The APK works identically on de-Googled or air-gapped Sonim XP10 handsets.
3. **Offline Iroh Default (`RelayMode::Disabled`):** Embedded `NoSignalMeshNode` boots in `NetworkMode::LanMdns` + `RelayModeConfig::Disabled`, performing zero outbound relay handshakes unless the operator explicitly enables Online/WAN Mesh mode.
4. **Offline Operator Unlock:** `BiometricPrompt` uses `BIOMETRIC_STRONG | DEVICE_CREDENTIAL` purely against Android Keystore with zero cloud passkey/WebAuthn dependency.
5. **Online Capabilities Explicitly Gated:** OpenFreeMap online basemap toggle, bootstrap/catalog refresh, Seed-Gate waterfall, BYO Cloud range slicing, and WAN Iroh relay activate **only** on explicit operator action when the user enables Online Sync.

---

## 6. Sonim XP10 Hardware Tailoring Summary

| Hardware Attribute | Sonim XP10 Spec | Architectural Adaptation |
| :--- | :--- | :--- |
| **SoC & ABI** | Qualcomm Snapdragon 480 5G (`SM4350 Pro`, `arm64-v8a`, 2×A76 + 6×A55) | `abiFilters += "arm64-v8a"`, Rust `aarch64-linux-android` release LTO binary, bounded Tokio worker threads (`2–4` threads) to avoid thermal throttling. |
| **GPU** | Adreno 619 (WebGL2 via System WebView) | Bounded tile caches (`MAX_HORIZON_CACHE = 64`, `MAX_IMAGERY_CACHE = 96`, `2048 px` KML texture cap), on-demand rendering (`repaint` only on interaction/GPS tick, zero idle 60 fps spin). |
| **RAM** | 6 GB LPDDR4X | Rust ZIM reader uses direct `pread` + bounded LRU cluster cache (`<= 32 MiB`) instead of mmap'ing whole multi-GB archives; total app RSS budget `<= 380 MB` in 3D mode. |
| **Storage** | 128 GB internal + **microSDXC up to 1 TB** | SAF `ACTION_OPEN_DOCUMENT_TREE` + `ParcelFileDescriptor` `pread` in Rust (zero copy to internal flash); auto-scan app-private microSD path; FAT32 `4 GB` file-limit warning. |
| **Display & Touch** | 5.5" `1080×2160` FHD+ **IPS LCD**, Gorilla Glass Victus, wet/glove mode | **High-Contrast Daylight** default theme for IPS outdoor readability (`>= 4.5:1`), plus Dim-Night & true `#000000` Red-Light Night Ops; **`>= 56dp` gloved touch targets** (`glovedMode: true` default); Volume-key zoom & optional Sonim programmable side-key intent. |
| **Battery & OS** | 5,000 mAh removable; Android 12/13 (AER) | `minSdk = 26`, `targetSdk = 34`, `POST_NOTIFICATIONS` (API 33+), API 31–32 vs API 33+ `LocalOnlyHotspot` permission branch, `600 s` idle & `< 20%` unplugged hotspot auto-stop. |

---

## 7. Phased Execution Plan & Rollout DAG

```mermaid
flowchart TD
 P0["Phase 0: Worktree & Toolchain Baseline\n(d5f5067 + env verification + decisions D1-D9)"]
 P1["Phase 1: Rust Mobile Core\n(zim_reader.rs + mobile_http.rs + mobile feature\n+ release size profile + expanded UniFFI)"]
 P2["Phase 2: Shared Companion UI & Viewer Sync\n(Selective merge of 86a3d2e companion/viewer\n+ strict air-gap default + >=56dp rugged defaults)"]
 P3["Phase 3: Thin Kotlin Hardware & Bridge Layer\n(36-method NoSignalNativePlugin + NoSignalMeshBridge\n+ SAF microSD + CameraX/ZXing QR + GNSS + NSD + FGS)"]
 P4["Phase 4: APK Packaging, Size Audit & Signing\n(Remove libkiwix + R8 + arm64-v8a + 16KB align\n+ standard & withWorldBasemap flavors + release keystore)"]
 P5["Phase 5: Automated Validation, Emulator & XP10 Sideload\n(AND-01..AND-28 gates + Forgejo PR + release checksums)"]

 P0 --> P1
 P0 --> P2
 P1 --> P3
 P2 --> P3
 P3 --> P4
 P4 --> P5
```

### Workstream Breakdown & Concrete Exit Criteria

| Phase | Workstream | Owned Files / Targets | Concrete Exit Criteria |
| :--- | :--- | :--- | :--- |
| **Phase 0** | Worktree, Docs & Decisions | `docs/ANDROID_APP_*.md` | Isolated worktree on `feat/android-mobile-app` (`d5f5067`), all 4 docs verified by `verifier`, user confirms/adjusts `D1`–`D9`. |
| **Phase 1** | Rust Mobile Core & Size Profile | `rust/openmapzim-iroh/{Cargo.toml,src/lib.rs,src/policy.rs,src/router.rs,src/zim_reader.rs,src/mobile_http.rs,src/uniffi_api.rs}`, `scripts/build_mobile_uniffi.sh` | `cargo test --no-default-features --features mobile` & full `cargo test` pass 100%; `build_mobile_uniffi.sh --android` produces stripped `arm64-v8a/libopenmapzim_iroh.so <= 14 MB` (0 stray `.so`s) + generated `org.nosignalmesh.ffi` Kotlin bindings. |
| **Phase 2** | Shared Companion Web & Viewer Sync | `apps/mobile-companion/src/`, `apps/mobile-companion/package.json`, `viewer/` | Selective port of `86a3d2e` companion UI & viewer improvements onto `d5f5067` with 0 Rust conflicts; `npm ci && npm run build` produces `dist/ <= 2.0 MB`; Playwright air-gap check (`tests/test_android_companion_airgap.py`) confirms `external_requests == []`. |
| **Phase 3** | Thin Kotlin Bridge & Android Hardware APIs | `apps/mobile-companion/android/app/src/main/{AndroidManifest.xml,res/xml/network_security_config.xml,java/org/nosignalmaps/app/*.kt}`, `tests/{test_mobile_and_plugin_scaffolds.py,test_m7_mobile_and_iroh.py}` | All 36 `NoSignalNative` methods + 3 SAF methods + `NoSignalGeolocation` + `NoSignalBarcode` implemented; `libkiwix`, `LoopbackZimServer.kt`, and `okhttp3` removed; repo scaffold tests updated for pure-Rust engine; `./gradlew testDebugUnitTest` passes 100%. |
| **Phase 4** | R8, Flavors, 16 KB Align & Signing | `apps/mobile-companion/android/app/build.gradle.kts`, **new** `apps/mobile-companion/android/app/proguard-rules.pro`, `scripts/verify_android_apk.py` | `./gradlew assembleStandardRelease` builds cleanly; `verify_android_apk.py` passes `AND-15`–`AND-19` (`<= 20 MB` target / `<= 22 MB` gate, `arm64-v8a` only, 16 KB ELF align, zero `libkiwix`, zero `gms`, valid v2/v3 signature). |
| **Phase 5** | Emulator E2E, XP10 Sideload & Forgejo PR | `tests/test_android_companion_airgap.py`, `tests/test_android_emulator_e2e.py`, `Pixel_7_Pro_API35_Play` AVD, Sonim XP10 hardware | `AND-01`–`AND-24` pass automated in CI/Mac; `AND-25`–`AND-28` verified on Sonim XP10 hardware; PR opened on Forgejo targeting `main`. |

---

## 8. Forgejo PR & Release Tracking Plan

- **Remote:** Configured `origin` Forgejo/Git repository (credentials stored outside repo in `~/.git-credentials` — never print or commit tokens).
- **Branch & Commit Hygiene:**
 - All work occurs strictly in the isolated `terrazim-android-wt` worktree on `feat/android-mobile-app` (never touching the main checkout).
 - Commit Phase 1 design docs first after `verifier` approval, then commit each Phase 2 build workstream atomically with passing test evidence.
 - Keep generated `jniLibs/*.so`, `kotlin/org/nosignalmesh/ffi/`, `dist/`, and `.jks` keystores out of git (enforced by `.gitignore` from `92479f1`).
- **Opening the PR:**
 - Push `feat/android-mobile-app` to `origin` only when explicitly requested by the user, then create PR against `main` via Forgejo REST API (`POST /api/v1/repos/<owner>/<repo>/pulls` using `curl` + `jq`, or `tea pr create` if `tea` is installed).
- **Sideload Release Artifacts:**
 - `NoSignalMaps-<version>-arm64-v8a-standard-release.apk` (`<= 20 MB`) + `.sha256` + `release-manifest.json` entry (`verification_status: "verified_on_emulator"` until Sonim XP10 hardware pass upgrades it to `"verified_on_hardware"`).
 - Optional `NoSignalMaps-<version>-arm64-v8a-withWorldBasemap-release.apk` (`<= 32 MB`) + `.sha256`.
