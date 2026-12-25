# NoSignalMaps & NoSignalMesh Android Mobile App — Technical Design Document (TDD)

> **Status:** Canonical Technical Design Document v1.0
> **Worktree:** `<worktree-root>` (`terrazim-android-wt`) | **Branch:** `feat/android-mobile-app` | **Base:** `origin/main` (`d5f5067ccf3128e3ba78685c8940f690e842359a`)
> **Package / UniFFI:** `org.nosignalmaps.app` · `org.nosignalmesh.ffi` · `libopenmapzim_iroh.so` (`arm64-v8a`)
> **Companion Docs:** [`ANDROID_APP_PLAN.md`](ANDROID_APP_PLAN.md) · [`ANDROID_APP_SPEC.md`](ANDROID_APP_SPEC.md) · [`ANDROID_APP_VALIDATION_SPEC.md`](ANDROID_APP_VALIDATION_SPEC.md) · [`MOBILE_CONTROL_PLANE_SECURITY_SPEC.md`](MOBILE_CONTROL_PLANE_SECURITY_SPEC.md)

---

## 1. End-to-End System Architecture

```mermaid
flowchart TB
 subgraph WebView["Android System WebView (Capacitor 6 — assets/public/ ~1.6 MB)"]
 UI["NoSignalMaps Companion UI\n(MapLibre GL JS v5 WebGL2,\nUI Profiles, PACE/Polygon, CoT, Drop UI)"]
 UIMOUNT["Optional Mounted UI .zim\n(http://127.0.0.1:<port>/ui/<id>/\nHAM-UI, Marine, 2D Topo, Core Viewer)"]
 NB["NoSignalNativeBridge (native_bridge.ts)"]
 end

 subgraph Kotlin["Thin Kotlin OS Layer (org.nosignalmaps.app)"]
 MAIN["MainActivity.kt"]
 NP["NoSignalNativePlugin.kt (36+ methods)"]
 GEO["NoSignalGeolocationPlugin.kt\n(LocationManager GNSS)"]
 BAR["NoSignalBarcodePlugin.kt\n(CameraX + zxing:core)"]
 SAF["SafZimStorageManager.kt\n(ACTION_OPEN_DOCUMENT_TREE -> dup fd)"]
 HOT["NoSignalDropHotspotManager.kt\n& NoSignalDropReceiver.kt"]
 FGS["NoSignalDropForegroundService.kt\n& TrackForegroundService.kt"]
 BIO["NoSignalBiometricGuard.kt\n(BiometricPrompt + LoopbackSessionGuard)"]
 NSD["LanDiscoveryManager.kt (NsdManager)\n& ZimDownloadWorker.kt (WorkManager)"]
 MB["NoSignalMeshBridge.kt (UniFFI Wrapper)"]
 end

 subgraph Rust["In-Process Rust Core (libopenmapzim_iroh.so — org.nosignalmesh.ffi)"]
 UNI["uniffi_api.rs (NoSignalMeshNode +\nMobileLoopbackHandle + Cloud/Bootstrap FFI)"]
 ZIM["zim_reader.rs\n(Pure-Rust OpenZIM 6.2/6.3, comp=1/5 Zstd,\npositioned-io pread over path/RawFd)"]
 MHTTP["mobile_http.rs\n127.0.0.1:<port> (Tiles/UI/Catalog + Token)\n0.0.0.0:<drop_port> (Read-Only /drop 206)"]
 IROH["router.rs + blob_store.rs + lan_drop.rs\n(Iroh QUIC, 16 KiB BAO, ShareScopeAcl)"]
 CLOUD["remote_range.rs + write_minimal_zim\n+ ticket.rs (Ed25519) + seed_gate.rs\n+ private_sync.rs"]
 end

 subgraph Storage["Android Storage"]
 INT["Internal filesDir/{zims,tracks,mesh}"]
 SD["1 TB microSDXC\n(SAF ParcelFileDescriptor -> RawFd\n& getExternalFilesDirs(null)[1]/zims)"]
 end

 UI <--> NB
 UI -- "HTTP/1.1 200/206\n(127.0.0.1)" --> MHTTP
 UIMOUNT -- "HTTP/1.1\n(127.0.0.1)" --> MHTTP
 NB <--> NP & GEO & BAR
 MAIN --> NP & GEO & BAR
 NP --> MB & SAF & HOT & FGS & BIO & NSD
 SAF -- "detach/dup POSIX fd" --> MB
 MB -- "JNA / UniFFI 0.33" --> UNI
 UNI --> ZIM & MHTTP & IROH & CLOUD
 ZIM --> INT & SD
 IROH --> INT & SD
```

### Key Design Invariants
1. **Zero `libkiwix` / Zero C++ JNI:** Removing `org.kiwix:libkiwix:2.7.0` removes `53.4 MB` of native `.so` binaries and `libc++_shared.so`. All ZIM parsing, Zstd decompression, HTTP Range tile serving, and `map-config.json`/`.zim.idx` metadata inspection execute inside `libopenmapzim_iroh.so`.
2. **Split Listener Security in One Rust Process:** `mobile_http.rs` binds two strictly separate Axum listeners:
 - **Loopback (`127.0.0.1:<ephemeral>`):** Serves `/zim/{archive_id}/{path}`, `/ui/{archive_id}/{path}`, `/api/catalog.json`, and token-protected control routes (requiring constant-time `Authorization: Bearer <32B-ephemeral-token>` + `127.0.0.1`/`::1` peer IP).
 - **Ephemeral Drop Listener (`0.0.0.0:<drop_port>`, active ONLY during NoSignalDrop):** Mounts exclusively read-only `build_drop_only_router` (`/drop`, `/drop/{root}`, `/drop/file/{root}/{filename}`, `/api/mesh/manifests/{root}`, `/api/mesh/blobs/{root}/range`, `/api/mesh/addr`, `/api/mesh/health`). Admin/control routes return `404`; `personal_tracks*` and traversal segments return `403`.
3. **Tightened Loopback-Only Cleartext Policy in WebView:** Current `network_security_config.xml` permits cleartext on `127.0.0.1`, `localhost`, `local`, `192.168.4.1`, and `172.16.0.1`. In Phase 3, **tighten `network_security_config.xml` to loopback-only (`127.0.0.1` and `localhost`)** while keeping `<base-config cleartextTrafficPermitted="false">`. All peer LAN/hotspot HTTP transfers (e.g., `192.168.43.1:<drop_port>`, `10.x.x.x:8095`) execute inside Rust `reqwest` (never directly from WebView or OkHttp), supporting arbitrary dynamic hotspot subnets without exposing WebView to non-loopback plaintext HTTP.

---

## 2. Rust Crate Architecture (`rust/openmapzim-iroh`)

### 2.1 `Cargo.toml` Release Size Profile & Feature Gates

Currently `rust/openmapzim-iroh/Cargo.toml` has no `[profile.release]`, unconditionally links server-only modules into the mobile `cdylib` (`37 MB` unstripped), and defines 3 `[[bin]]` targets without `required-features`. Update `Cargo.toml` with explicit `required-features` and `#[cfg(feature = "server")]` module gating:

```toml
[[bin]]
name = "openmapzim-iroh"
path = "src/main.rs"
required-features = ["server"]

[[bin]]
name = "nosignalmesh-node"
path = "src/main.rs"
required-features = ["server"]

[[bin]]
name = "uniffi-bindgen"
path = "src/bin/uniffi_bindgen.rs"
required-features = ["bindgen"]

[features]
default = ["server", "bindgen"]
server = ["dep:redb", "dep:chrono-tz"]
bindgen = ["uniffi/cli"]
mobile = []

[dependencies]
# Core deps (uniffi CLI feature gated behind `bindgen` so mobile .so omits clap):
uniffi = "0.33"
# Server-only deps gated behind `server`:
redb = { version = "4.6", optional = true }
chrono-tz = { version = "0.10", optional = true }
# Pure-Rust decode-only Zstd for OpenZIM comp=5 clusters (zero C compiler / libc++ dep):
ruzstd = "0.7"
# Existing positioned-io = "0.3" provides cross-platform pread (RandomAccessFile) on File / RawFd

[profile.release]
opt-level = "z"
lto = true
codegen-units = 1
panic = "abort"
strip = "symbols"
```

**Required `#[cfg(feature = "server")]` Gates for Clean `--no-default-features --features mobile` Compilation:**
- **`src/lib.rs`:** Gate server-only modules (`#[cfg(feature = "server")] pub mod auth;`, `leaderboard`, `metrics_db`, `sidecar`) so mobile builds compile only core mesh/ZIM/range/sync modules (`blob_store`, `lan_drop`, `mobile_http`, `policy`, `private_sync`, `qr_svg`, `remote_range`, `router`, `seed_gate`, `ticket`, `uniffi_api`, `zim_reader`).
- **`src/policy.rs`:** Gate `chrono_tz::Tz` (`L16`) and `crate::metrics_db::MetricsDb` (`L23`) behind `#[cfg(feature = "server")]`; under `#[cfg(not(feature = "server"))]`, `PolicyEngine` uses a lightweight in-memory atomic counter fallback for metrics and UTC-only schedule evaluation (mobile off-peak scheduling is handled natively by Android `WorkManager`).
- **`src/router.rs`:** Gate `crate::leaderboard` imports, `LeaderboardContext`, and the leaderboard receipt handler behind `#[cfg(feature = "server")]` so `MeshRouter` compiles cleanly for mobile without `redb`/leaderboard state.
- **`src/ticket.rs` (Existing Crypto — Zero Duplication):** Reuse the already-shipped `SignedBootstrapCatalog`, `verify_bootstrap_catalog_with_trust`, `SignedReleaseCatalog`, `verify_release_catalog`, and `CatalogTrustPolicy` directly from `src/ticket.rs` (wired into `uniffi_api.rs` HTTP fetch helpers alongside `seed_gate.rs`).
- **`tokio` feature trim:** Replace `tokio = { version = "1", features = ["full"] }` with the exact required subset (`["rt-multi-thread", "net", "io-util", "time", "sync", "fs", "macros", "signal"]`) to eliminate unused runtime code (`process`, `io-std`, etc.) from the mobile `.so`.

### 2.2 New Module: `src/zim_reader.rs` (Pure-Rust OpenZIM 6.2/6.3 Reader)

Supports both standard filesystem `Path` and duplicated Android SAF POSIX `RawFd` (`#[cfg(unix)] std::os::unix::io::FromRawFd`), using `positioned_io::RandomAccessFile` for thread-safe, lock-free `pread()` without mutating seek offsets:

- **Header & Directory Parsing:**
 - Validates 80-byte ZIM magic (`ZIM\x04` = `0x044D495A` LE), `major_version == 6`, `entry_count`, `cluster_count`, `url_ptr_pos`, `cluster_ptr_pos`, `mime_list_pos`, `checksum_pos`.
 - Parses `\0`-terminated MIME list up to `\0\0`.
 - Binary-searches `url_ptr_pos` (`entry_count × u64`) directly via `pread` (`O(log N)` disk reads, zero full directory RAM load — critical for 34.88 GB CONUS `streetzim` on 6 GB RAM!).
 - Supports both Content entries (`mimetype != 0xFFFF`) and `TileAliaser` Redirect entries (`mimetype == 0xFFFF`, `redirect_index: u32`, max redirect depth `8`).
- **Cluster Decoding & Bounded Cache:**
 - Reads cluster info byte (`flags = info & 0x0F`, `extended = (info & 0x10) != 0` for 64-bit offsets on `>= 4 GiB` archives):
 - `comp == 0` / `comp == 1` (uncompressed — used for all `.webp`, `.png`, `.jpg`, `.woff2`, `.pmtiles` raster/tile entries): **zero-copy direct `pread`** of exact `[blob_offset .. blob_end]` slice (supports `HTTP 206` sub-range slicing directly inside uncompressed blobs!).
 - `comp == 5` (Zstd — used for `.pbf` vector tiles, `.html`, `.js`, `.css`, `.json`): decompresses cluster via `ruzstd::StreamingDecoder` into a **bounded LRU cluster cache (`<= 32 MiB` total byte budget)** so adjacent vector tiles inside a cluster hit RAM without exhausting Snapdragon 480 memory.
 - Rejects unsupported legacy LZMA (`comp == 4`) cleanly with `ZimError::UnsupportedCompression(4)` (all NoSignalMaps/MarineZIM/StreetZIM/HamZIM archives use `comp=1` or `comp=5`).
- **Archive Metadata & Catalog Discovery:**
 - Reads `M/Title`, `M/Name`, `M/Description`, `C/map-config.json` (`openmapzim.map-config.v1`), and optional companion `<path>.idx` (`terrazim.zim-idx.v1`) to populate full `LoopbackArchiveSummary`: `archive_id`, `filename`, `title`, `region`, `size_bytes`, `bounds`, `tile_count`, `has_spatial_index`, `tiers`, `tier_zooms`, `layer_kind`, `coverage_url`, `uhd_coverage_boxes`, `is_ui_pack`, `addendum_of`, `addendum_seq`, `storage_origin` (`internal` / `microsd_saf` / `microsd_app`).
 - Resolves **Base + Addendum** precedence: when `addendum_of` matches a base archive ID, requests consult the highest `addendum_seq` first and fall through to base on `404`.
 - **Private Track Isolation:** Any filename matching `personal_tracks*` is tagged `is_private = true`, excluded from public `/api/catalog.json` drop listings, and strictly denied on `/drop*` and QUIC `ShareScopeAcl`.

### 2.3 New Module: `src/mobile_http.rs` (Loopback + Ephemeral Read-Only Drop)

1. **`MobileLoopbackServer` (`127.0.0.1:<preferred_or_ephemeral>`):**
 - `GET /api/catalog.json` — Returns full `LoopbackArchiveSummary[]` + mounted UI packs (`Cache-Control: no-store`).
 - `GET /zim/{archive_id}/{*entry_path}` — Serves ZIM entry with exact MIME type, `Accept-Ranges: bytes`, `ETag`, `Cache-Control: public, max-age=86400, immutable`, and full RFC 9110 `Range: bytes=start-end` (`206 Partial Content` / `416 Range Not Satisfiable`).
 - `GET /ui/{archive_id}/{*entry_path}` — Mounts decoupled UI `.zim` packs (`openmapzim_viewer.zim`, `nosignal_ui_ham.zim`, `nosignal_ui_marine.zim`, `nosignal_ui_topo.zim`) with directory index fallback (`index.html`) and strict `Content-Security-Policy` blocking external network loads (`default-src 'self' http://127.0.0.1:* data: blob: 'unsafe-inline' 'unsafe-eval'`).
 - `GET /api/health` — Returns `{ "ok": true, "archive_count": N, "engine": "rust_openzim" }`.
 - Control routes (`/api/control/*`) — Enforces `LoopbackSessionGuard`: verifies peer socket is loopback (`127.0.0.1`/`::1`) AND constant-time matches `Authorization: Bearer <token>` against the 32-byte ephemeral launch token.
2. **`MobileDropHttpServer` (`0.0.0.0:<drop_port>`, spawned only during active NoSignalDrop):**
 - Reuses `build_drop_only_router` semantics: mounts ONLY `GET /drop`, `GET /drop/{root}`, `GET /drop/file/{root}/{filename}` (HTTP `206` Range), `GET /api/mesh/manifests/{root}`, `GET /api/mesh/blobs/{root}/range`, `GET /api/mesh/addr`, `GET /api/mesh/health`.
 - Enforces `ShareScopeAcl` (`manifest_only`), hard-blocks `personal_tracks*` (`403 Forbidden`), and returns `404 Not Found` for all `/mesh/`, `/api/mesh/{auth,config,files,summary,storage}`, and `/sidecar/*` routes.

### 2.4 Expanded UniFFI Surface (`src/uniffi_api.rs` — `org.nosignalmesh.ffi`)

Retains all existing exported functions & `NoSignalMeshNode` methods (`encode_mission_qr_ffi`, `decode_mission_qr_ffi`, `evaluate_guardrails_ffi`, `select_transport_ffi`, `get_endpoint_id`, `get_private_sync_endpoint_id`, `start_lan_drop`, `pull_zim_idx_ranges`, `sync_private_tracks`, `send_live_beacon`, `build_and_store_manifest`, `start_drop_session`, `stop_drop_session`) and adds:

```rust
#[derive(Debug, Clone, Serialize, Deserialize, uniffi::Record)]
pub struct ArchiveSummaryFfi {
 pub archive_id: String,
 pub filename: String,
 pub title: String,
 pub region: String,
 pub size_bytes: u64,
 pub bounds_json: Option<String>,
 pub tile_count: Option<u64>,
 pub has_spatial_index: bool,
 pub tiers: Vec<String>,
 pub tier_zooms_json: Option<String>,
 pub layer_kind: Option<String>,
 pub coverage_url: Option<String>,
 pub uhd_coverage_boxes_json: Option<String>,
 pub is_ui_pack: bool,
 pub storage_origin: String, // "internal" | "microsd_saf" | "microsd_app"
}

#[derive(Debug, Clone, Serialize, Deserialize, uniffi::Record)]
pub struct LoopbackStatusFfi {
 pub base_url: String,
 pub port: u16,
 pub archive_count: u32,
 pub rust_zim_engine: bool,
 pub archives: Vec<ArchiveSummaryFfi>,
}

#[derive(Debug, Clone, Serialize, Deserialize, uniffi::Record)]
pub struct DropHttpStatusFfi {
 pub active: bool,
 pub port: u16,
 pub manifest_root: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, uniffi::Record)]
pub struct CloudSliceResultFfi {
 pub output_path: String,
 pub zim_size_bytes: u64,
 pub tiles_pulled: u32,
 pub span_count: u32,
 pub raw_tile_bytes: u64,
 pub coalesced_transfer_bytes: u64,
 pub quota_warning_15gb: bool,
}

#[uniffi::export]
impl NoSignalMeshNode {
 // --- Pure-Rust ZIM Registry & Loopback Server ---
 pub fn start_loopback_server(&self, preferred_port: u16, session_token: String) -> Result<LoopbackStatusFfi, IrohFfiError>;
 pub fn stop_loopback_server(&self);
 pub fn register_zim_path(&self, path: String, idx_path: Option<String>, storage_origin: String) -> Result<ArchiveSummaryFfi, IrohFfiError>;
 pub fn register_zim_fd(&self, fd: i32, filename: String, idx_fd: Option<i32>, storage_origin: String) -> Result<ArchiveSummaryFfi, IrohFfiError>;
 pub fn unregister_zim(&self, archive_id: String) -> bool;
 pub fn list_registered_zims(&self) -> Vec<ArchiveSummaryFfi>;

 // --- Read-Only Hotspot Drop HTTP Listener (0.0.0.0:<port>) ---
 pub fn start_drop_http_listener(&self, port: u16, manifest_root: String) -> Result<DropHttpStatusFfi, IrohFfiError>;
 pub fn stop_drop_http_listener(&self);

 // --- Online-Optional: Signed Bootstrap/Catalog + Seed-Gate + BYO Cloud ---
 pub fn verify_and_fetch_bootstrap(&self, bootstrap_url: String, trusted_pubkeys_hex: Vec<String>) -> Result<String, IrohFfiError>;
 pub fn fetch_remote_catalog_json(&self, base_url: String) -> Result<String, IrohFfiError>;
 pub fn request_seed_gate_lease_json(&self, req_json: String) -> Result<String, IrohFfiError>;
 pub fn pull_remote_range_slice(&self, req_json: String, output_zim_path: String) -> Result<CloudSliceResultFfi, IrohFfiError>;
 pub fn cancel_active_transfers(&self) -> u32;
}
```

> **POSIX `fd` Ownership Safety (`register_zim_fd`):** Kotlin duplicates the `ParcelFileDescriptor` via `pfd.detachFd()` **only after** transferring ownership to Rust `File::from_raw_fd(fd)` inside `register_zim_fd`, ensuring zero double-close and automatic kernel FD release on `unregister_zim()` or `Drop`.

---

## 3. Android Module Structure & Complete Capacitor Plugin Map

### 3.1 Kotlin Source Tree (`apps/mobile-companion/android/app/src/main/java/org/nosignalmaps/app/`)

| File | Status | Responsibility |
| :--- | :--- | :--- |
| `MainActivity.kt` | **Update** | Registers `NoSignalNativePlugin`, `NoSignalGeolocationPlugin`, `NoSignalBarcodePlugin`; handles `nosignalmaps://` & `terrazim://` deep-link intents; handles optional Volume-key zoom & Sonim programmable side-key events. |
| `NoSignalNativePlugin.kt` | **Upgrade** *(renamed from `TerraZimNativePlugin.kt` on `main`)* | Implements **all 36 `NoSignalNative` methods** from `native_bridge.ts` + 3 Android SAF methods (`pickZimDirectory`, `listSafDirectories`, `removeSafDirectory`) via `CoroutineScope(Dispatchers.IO)` — zero blocking calls on main thread. |
| `NoSignalMeshBridge.kt` | **New** | Thread-safe singleton wrapping UniFFI `org.nosignalmesh.ffi.NoSignalMeshNode`, managing `state_dir`/`blobs_dir`, ephemeral 32B loopback token, and clean shutdown. |
| `SafZimStorageManager.kt` | **New** | Handles `ACTION_OPEN_DOCUMENT_TREE`, `takePersistableUriPermission`, `DocumentFile` recursive `.zim`/`.zim.idx` discovery, `openFileDescriptor(..., "r").detachFd()` -> Rust `register_zim_fd`, app-private microSD auto-scan (`getExternalFilesDirs(null)[1]/zims/`), and FAT32 `4 GiB` volume check via `StatFs`/filesystem heuristics. |
| `LanDiscoveryManager.kt` | **New** | Android `NsdManager` discovery for `_nosignalmesh._tcp.` and `_openmapzim._tcp.` + local subnet health probe via Rust `fetch_remote_catalog_json`. |
| `NoSignalGeolocationPlugin.kt` | **New** | Offline GNSS fix via Android framework `LocationManager` (`GPS_PROVIDER` / `FUSED_PROVIDER` on API 31+), zero Google Play Services, on-demand permission prompt. |
| `NoSignalBarcodePlugin.kt` | **New** | Full-screen offline QR scanner Activity using AndroidX CameraX (`1.3.4`) + pure-Java `com.google.zxing:core:3.5.3` (`QR_CODE` format only for fast V1–V15 decode), torch toggle for night field scans, zero Play Services. |
| `NoSignalDropHotspotManager.kt` | **Retain / Refine** | `WifiManager.startLocalOnlyHotspot` (API 33+ `NEARBY_WIFI_DEVICES` vs API 31–32 `ACCESS_FINE_LOCATION`), extracts SSID/pass/gateway IP, coordinates Rust `start_drop_http_listener` + `start_drop_session`. |
| `NoSignalDropReceiver.kt` | **Update (Drop `okhttp3`)** | `WifiNetworkSpecifier.Builder` + `ConnectivityManager.requestNetwork` (`NET_CAPABILITY_NOT_RESTRICTED`, removing `NET_CAPABILITY_INTERNET`) + `bindProcessToNetwork` scoped strictly to active drop transfer so Iroh QUIC / Rust `reqwest` routes over the ephemeral AP without cellular hijack, unbinding cleanly on `leaveDropHotspot()`. **Remove `okhttp3` import (`L10`) and `buildBoundOkHttpClient()` (`L203`)** since Rust handles all bound HTTP/QUIC transfers over the process-bound network. |
| `NoSignalDropForegroundService.kt` | **Update** | `connectedDevice` FGS, `POST_NOTIFICATIONS` check on API 33+, bounded `PARTIAL_WAKE_LOCK` + `WIFI_MODE_FULL_LOW_LATENCY`, 30 s timer invoking Rust `evaluate_guardrails_ffi(idleSecs, batteryPct, charging)` to auto-stop at `600 s` idle or `< 20%` unplugged. |
| `TrackForegroundService.kt` | **Retain / Refine** | `location` FGS strictly active during track recording, `LocationManager` GNSS logging to `filesDir/tracks/<trackId>.gpx`, stops FGS immediately on `stopTrackRecording()`. |
| `NoSignalBiometricGuard.kt` | **Retain / Refine** | `BiometricPrompt` (`BIOMETRIC_STRONG \| DEVICE_CREDENTIAL`) + `LoopbackSessionGuard` (32B CSPRNG token generator passed to Rust `start_loopback_server`). |
| `ZimDownloadWorker.kt` | **Update (Drop `okhttp3`)** | `WorkManager` `CoroutineWorker` driving Rust `NoSignalMeshBridge` (`pull_remote_range_slice` / streaming `.zim` downloads) with `NetworkType.UNMETERED` & `requiresCharging` constraints for `scheduleOffPeakSync`. **Remove `okhttp3` imports (`L12–13`) and `OkHttpClient`** so `com.squareup.okhttp3:okhttp:4.12.0` can be removed cleanly from `build.gradle.kts`. |
| `LoopbackZimServer.kt` | **Delete / Replace** | Replaced entirely by Rust `mobile_http.rs` + `zim_reader.rs` (eliminates `libkiwix` and duplicate HTTP parser). |

### 3.2 Complete Capacitor Bridge Method Contract (39 `NoSignalNative` + 2 Auxiliary = 41 Methods)

| Plugin | JS Methods (`native_bridge.ts` + Android SAF) | Android Implementation |
| :--- | :--- | :--- |
| **`NoSignalNative`** (Loopback & ZIMs, 7) | `startLoopbackServer`, `registerZimFile`, `getRegisteredArchives`, `deleteDownloadedArchive`, `pickZimDirectory`, `listSafDirectories`, `removeSafDirectory` *(last 3 are Android SAF extensions)* | `NoSignalMeshBridge` -> Rust `start_loopback_server` / `register_zim_path` / `register_zim_fd` / `list_registered_zims` / `unregister_zim` + `SafZimStorageManager` (delete gated by `NoSignalBiometricGuard`). |
| **`NoSignalNative`** (Discovery & Online Sync, 6) | `discoverLanServers`, `fetchSeedBootstrap`, `getCachedSeedBootstrap`, `requestSeedGateLease`, `fetchRemoteCatalog`, `scheduleOffPeakSync` | `LanDiscoveryManager` (`NsdManager`) + Rust `verify_and_fetch_bootstrap` / `request_seed_gate_lease_json` / `fetch_remote_catalog_json` + `ZimDownloadWorker` (`WorkManager`). |
| **`NoSignalNative`** (Downloads & Slicing, 6) | `startBackgroundDownload`, `startRangeSliceDownload`, `getDownloadStatus`, `cancelDownload`, `cancelAllDownloads`, `getActiveDownloadCount` | `ZimDownloadWorker` + Rust `pull_remote_range_slice` / `cancel_active_transfers` writing `.zim` atomically (`.tmp` -> `rename`) into internal or SAF microSD destination. |
| **`NoSignalNative`** (Tracks & Auth, 3) | `startTrackRecording`, `stopTrackRecording`, `authenticateOperator` | `TrackForegroundService` + `NoSignalBiometricGuard`. |
| **`NoSignalNative`** (NoSignalDrop Transport, 8) | `startLocalDropHotspot`, `stopLocalDropHotspot`, `joinDropHotspot`, `leaveDropHotspot`, `startMultipeerDrop`, `stopMultipeerDrop`, `getDropTransportState`, `getDropBatteryState` | `NoSignalDropHotspotManager`, `NoSignalDropReceiver`, `NoSignalDropForegroundService` (`startMultipeerDrop`/`stopMultipeerDrop` return clean Android capability response `{ active: false, transport: "android_local_only_hotspot" }` guiding to `startLocalDropHotspot`). |
| **`NoSignalNative`** (Embedded Mesh UniFFI, 9) | `startMeshNode`, `stopMeshNode`, `getMeshStatus`, `startMeshLanDrop`, `startMeshDropSession`, `stopMeshDropSession`, `pullMeshZimIdxRanges`, `encodeMeshQr`, `decodeMeshQr` | Direct async dispatch to `NoSignalMeshBridge` -> `org.nosignalmesh.ffi.NoSignalMeshNode`. |
| **`NoSignalGeolocation`** (1) | `getCurrentPosition` | `NoSignalGeolocationPlugin` (`LocationManager` GNSS fix). |
| **`NoSignalBarcode`** (1) | `scanQrTicket` | `NoSignalBarcodePlugin` (CameraX + `zxing:core` offline QR scan). |

---

## 4. Build Graph, Gradle/NDK Configuration & Toolchain Recipe

### 4.1 Verified Local Mac Toolchain Environment

Every build/test command MUST export this exact environment so `~/.cargo/bin` (`rustc 1.99.1`, `cargo-ndk 4.1.2`) shadows Homebrew Rust (`1.96.0`) and `JAVA_HOME` points to Homebrew OpenJDK 17 (`17.0.20.1`):

```bash
export PATH="$HOME/.cargo/bin:/opt/homebrew/opt/openjdk@17/bin:$HOME/Library/Android/sdk/platform-tools:$HOME/Library/Android/sdk/emulator:$PATH"
export JAVA_HOME="/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home"
export ANDROID_HOME="$HOME/Library/Android/sdk"
export ANDROID_NDK_HOME="$HOME/Library/Android/sdk/ndk/27.2.12479018"
# Always invoke ./gradlew (Gradle 8.9 wrapper), NEVER bare /opt/homebrew/bin/gradle (9.9.4)
```

### 4.2 Rust -> Android UniFFI Build Script (`scripts/build_mobile_uniffi.sh --android`)

Updates required in `scripts/build_mobile_uniffi.sh` for small APK builds:
1. Build with `--no-default-features --features mobile` and `--release --lib` (`cargo ndk -t arm64-v8a -P 26 -o "${jni_out}" build --release --lib --no-default-features --features mobile`; add `-t x86_64` only when `--all-abis` is passed for x86_64 emulators — note local AVD `Pixel_7_Pro_API35_Play` is `arm64-v8a`, so `arm64-v8a` covers BOTH emulator and Sonim XP10!).
2. Strip with `${ANDROID_NDK_HOME}/toolchains/llvm/prebuilt/darwin-x86_64/bin/llvm-strip --strip-unneeded` and copy **ONLY** `libopenmapzim_iroh.so` into `apps/mobile-companion/android/app/src/main/jniLibs/arm64-v8a/` (discarding any stray `libiroh*.so` / `libirpc*.so`).
3. Run workspace `uniffi-bindgen` via `cargo run --bin uniffi-bindgen --features bindgen -- generate --library "${arm64_so}" --language kotlin --out-dir "${kt_out}"` and copy generated Kotlin bindings directly into `apps/mobile-companion/android/app/src/main/java/org/nosignalmesh/ffi/`.
4. Verify 16 KB ELF page alignment (`p_align == 0x4000` on `PT_LOAD` segments via `RUSTFLAGS="-C link-arg=-Wl,-z,max-page-size=16384"`).

### 4.3 Gradle Configuration (`apps/mobile-companion/android/app/build.gradle.kts`)

- **SDK / AGP / Kotlin:** Gradle `8.9` wrapper, AGP `8.5.2`, Kotlin `1.9.24`, `compileSdk = 34`, `targetSdk = 34`, `minSdk = 26`, `JavaVersion.VERSION_17`.
- **ABI & Packaging:** `ndk { abiFilters += "arm64-v8a" }`, `packaging { jniLibs { useLegacyPackaging = false } }`.
- **Product Flavors (`dimension = "basemap"`):**
 - `standard`: Default ultra-small APK (`assets/public/` carries `56 KB` `overview_z0_6.pmtiles` + `25 KB` `us_gazetteer.json`, `<= 20 MB` target).
 - `withWorldBasemap`: Additionally copies `nosignal_basemap_world.zim` (`11.9 MB`) into `src/withWorldBasemap/assets/zims/` (`<= 32 MB` target).
- **Release Optimization:** `isMinifyEnabled = true`, `isShrinkResources = true`, `proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")`.
- **Exact Dependencies (NO `libkiwix`, NO `com.google.android.gms`):**
 ```kotlin
 dependencies {
 implementation(project(":capacitor-android"))
 implementation("androidx.core:core-ktx:1.13.1")
 implementation("androidx.appcompat:appcompat:1.7.0")
 implementation("androidx.biometric:biometric:1.1.0")
 implementation("androidx.work:work-runtime-ktx:2.9.1")
 implementation("androidx.documentfile:documentfile:1.0.1")
 implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
 // UniFFI Kotlin JNA runtime (arm64-v8a native slice filtered by abiFilters)
 implementation("net.java.dev.jna:jna:5.15.0@aar")
 // 100% Offline QR scanner (zero Google Play Services)
 implementation("androidx.camera:camera-core:1.3.4")
 implementation("androidx.camera:camera-camera2:1.3.4")
 implementation("androidx.camera:camera-lifecycle:1.3.4")
 implementation("androidx.camera:camera-view:1.3.4")
 implementation("com.google.zxing:core:3.5.3")
 // Unit testing
 testImplementation("junit:junit:4.13.2")
 testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.8.1")
 }
 ```
- **ProGuard / R8 Rules (create new `apps/mobile-companion/android/app/proguard-rules.pro` — does not yet exist on `d5f5067`):**
 ```proguard
 -keep class com.sun.jna.** { *; }
 -keep class * implements com.sun.jna.** { *; }
 -keep class org.nosignalmesh.ffi.** { *; }
 -keep @com.getcapacitor.annotation.CapacitorPlugin class * { *; }
 -keepclassmembers class * {
 @com.getcapacitor.PluginMethod <methods>;
 }
 -dontwarn com.sun.jna.**
 ```

### 4.4 `AndroidManifest.xml` & `network_security_config.xml` Updates
- **Add** `<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />` (required on Android 13/14+ so `NoSignalDropForegroundService` and `TrackForegroundService` notifications render visibly).
- **Remove** `<uses-permission android:name="android.permission.ACCESS_BACKGROUND_LOCATION" />` (currently declared in `AndroidManifest.xml`, but **not required** for `FOREGROUND_SERVICE_LOCATION` started from the foreground when the user taps Record Track; removing it simplifies sideload/Play privacy review and prevents unnecessary "Allow all the time" location prompts).
- **Add** deep-link `<intent-filter>` on `MainActivity` for `nosignalmaps://m` and legacy `terrazim://m`.
- **Set** `android:hardwareAccelerated="true"` and `android:configChanges="orientation|keyboardHidden|keyboard|screenSize|smallestScreenSize|locale|layoutDirection|fontScale|screenLayout|density|uiMode"` on `MainActivity` so screen rotation does not destroy the WebView or interrupt active downloads/map state.
- **Keep** `android:allowBackup="false"` and `android:usesCleartextTraffic="false"`.
- **Tighten `res/xml/network_security_config.xml`:** Remove the legacy `local`, `192.168.4.1`, and `172.16.0.1` cleartext domain entries, retaining **only** `127.0.0.1` and `localhost` (since Rust `reqwest` handles all peer LAN/hotspot HTTP transfers outside WebView).

---

## 5. ForegroundService, Hotspot & Lifecycle State Machines

```mermaid
stateDiagram-v2
 [*] --> Idle: Cold Launch (Air-Gap, 0 Permissions)
 Idle --> StartingFGS: User taps Share via Local Hotspot\n(BiometricPrompt OK)
 StartingFGS --> HotspotActive: FGS connectedDevice started\n+ startLocalOnlyHotspot OK\n+ Rust /drop + ShareScopeAcl active
 StartingFGS --> Idle: Permission denied or Hotspot failed
 HotspotActive --> HotspotActive: Peer pulls 16 KiB BAO / HTTP 206\n(resets idle timer)
 HotspotActive --> Stopping: idle_secs >= 600\nOR (!charging && battery < 20%)\nOR User taps Stop
 Stopping --> Idle: stop_drop_http_listener()\n+ stop_drop_session()\n+ reservation.close()\n+ release WakeLock/WifiLock\n+ stopForeground()
```

### Receiver `WifiNetworkSpecifier` Binding Lifecycle
1. `NoSignalDropReceiver.joinDropHotspot(ssid, password, security)` builds a `NetworkRequest` with `TRANSPORT_WIFI`, removes `NET_CAPABILITY_INTERNET`, and passes `WifiNetworkSpecifier`.
2. In `NetworkCallback.onAvailable(network)`, calls `connectivityManager.bindProcessToNetwork(network)` **only** for the duration of the drop transfer so Rust Iroh QUIC and `reqwest` route packets over the ephemeral AP even when cellular 5G is enabled.
3. On completion, cancellation, `onLost(network)`, or `leaveDropHotspot()`, calls `connectivityManager.bindProcessToNetwork(null)` and `unregisterNetworkCallback(callback)` so normal system connectivity is immediately restored.

---

## 6. Performance, Memory, Battery & Thermal Budget (Sonim XP10)

Target hardware: **Qualcomm Snapdragon 480 5G** (`2×Cortex-A76 @ 2.0 GHz + 6×Cortex-A55 @ 1.8 GHz`, Adreno 619, 6 GB LPDDR4X, 5,000 mAh).

| Resource | Hard Budget | Enforcement Mechanism |
| :--- | :--- | :--- |
| **Cold Launch to Interactive Base Map** | `<= 2.5 s` | `56 KB` `overview_z0_6.pmtiles` local asset; Rust loopback server binds on background IO thread (`< 150 ms`); lazy Iroh node start on first Share/Mesh action or background idle. |
| **Total Process Memory (RSS, 3D Terrain Active)** | `<= 380 MB` | Pure-Rust `pread` (zero multi-GB mmap); bounded `32 MiB` Zstd cluster LRU cache; MapLibre tile cache bounds (`MAX_HORIZON_CACHE = 64`, `MAX_IMAGERY_CACHE = 96`, `2048 px` KML texture cap). |
| **Rust Tokio Thread Pool** | `2` worker threads (`max_blocking_threads = 4`) | Explicit `tokio::runtime::Builder::new_multi_thread().worker_threads(2)` in `uniffi_api.rs` prevents thread oversubscription on 2+6 big.LITTLE cores. |
| **Idle Map Battery Drain (Screen On, Static)** | `< 1%` extra GPU load | MapLibre GL renders on-demand only (no idle `requestAnimationFrame` loop when camera/GPS is stationary). |
| **Locked-Screen GPS Track Recording Drain** | `<= 5% / hr` (`~250 mAh/hr`) | `TrackForegroundService` uses `LocationManager` `5 s` / `10 m` minimum update interval; WebView paused in background; zero WakeLock held continuously during GPS logging. |
| **NoSignalDrop Hotspot Thermal / Power Safety** | `<= 42°C` sustained, auto-cutoff `< 20%` battery / `600 s` idle | Bounded `PARTIAL_WAKE_LOCK` (`600 s` timeout cap) + `WIFI_MODE_FULL_LOW_LATENCY` released immediately when drop stops. |

---

## 7. Release Signing & Sideload Packaging

1. **Keystore Provisioning (Outside Git):**
 ```bash
 keytool -genkeypair -v -keystore "$HOME/.android/nosignal-release.jks" \
 -keyalg RSA -keysize 2048 -validity 10000 -alias nosignal
 ```
2. **Gradle Signing Injection (Zero Secrets in Repo):** `app/build.gradle.kts` reads `NOSIGNAL_KEYSTORE_PATH`, `NOSIGNAL_KEYSTORE_PASSWORD`, `NOSIGNAL_KEY_ALIAS`, `NOSIGNAL_KEY_PASSWORD` from environment variables (or untracked `local.properties`). Fails fast if release task is invoked without signing config unless `-PunsignedRelease=true` is explicitly passed for CI size checks.
3. **APK Signature Scheme v2 + v3:** Verified with `${ANDROID_HOME}/build-tools/34.0.0/apksigner verify --verbose --print-certs`.
4. **Sideload Artifact Outputs:**
 - `apps/mobile-companion/android/app/build/outputs/apk/standard/release/app-standard-release.apk` -> published as `NoSignalMaps-<ver>-arm64-v8a-standard-release.apk` (`<= 20 MB`).
 - `apps/mobile-companion/android/app/build/outputs/apk/withWorldBasemap/release/app-withWorldBasemap-release.apk` -> published as `NoSignalMaps-<ver>-arm64-v8a-withWorldBasemap-release.apk` (`<= 32 MB`).
