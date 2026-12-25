# NoSignalMaps & NoSignalMesh Android Mobile App — Product & Functional Specification

> **Status:** Canonical Product & Functional Specification v1.0
> **Target Package:** `org.nosignalmaps.app` (`minSdk = 26`, `targetSdk = 34`, `arm64-v8a`)
> **Target Hardware:** Sonim XP10 (primary rugged sideload target) & standard Android 8.0–15 `arm64-v8a` phones/tablets
> **Companion Docs:** [`ANDROID_APP_PLAN.md`](ANDROID_APP_PLAN.md) · [`ANDROID_APP_TDD.md`](ANDROID_APP_TDD.md) · [`ANDROID_APP_VALIDATION_SPEC.md`](ANDROID_APP_VALIDATION_SPEC.md) · [`FIELD_MISSION_DROP_SPEC.md`](FIELD_MISSION_DROP_SPEC.md) · [`MOBILE_CONTROL_PLANE_SECURITY_SPEC.md`](MOBILE_CONTROL_PLANE_SECURITY_SPEC.md) · [`BYO_CLOUD_RANGE_SPEC.md`](BYO_CLOUD_RANGE_SPEC.md) · [`UI_PROFILES_SPEC.md`](UI_PROFILES_SPEC.md) · [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md)

---

## 1. Product North Star & Brand Alignment

> **"Open straight to the map. Ask nothing upfront. Hide protocol plumbing. Work completely offline."**

The Android app unifies **NoSignalMaps** (offline multi-ZIM 3D topographic, nautical, overland, and amateur-radio mapping) and **NoSignalMesh** (embedded Iroh QUIC + BLAKE3 peer-to-peer mesh & NoSignalDrop trailhead sharing) into one compact, sideloadable, Google-Play-Services-free Android application.

### 1.1 Canonical Naming & URI Discipline
- **Application ID / Display Name:** `org.nosignalmaps.app` / **NoSignalMaps**
- **Canonical Deep-Link Schemes (Emit & Accept):** `nosignalmaps://m?v=1&d=...`, `nosignalmesh://blob/...`, `nosignalmesh://node/...`
- **Legacy Read-Only Aliases (Accept on Decode, Never Emit):** `terrazim://m?v=1&d=...`, `openmapzim://...`, `iroh://...`
- **Consumer-Facing Jargon Rule:** The launch screen and primary tabs (**Maps**, **Share**, **Team**, **More**) MUST NEVER surface raw internal strings (`PMTiles`, `Iroh`, `EndpointId`, `BAO`, `QUIC`, `ALPN`, `terrazim_*`, `HTTP 503`, `Archive.org`). Technical diagnostics and mesh controls live exclusively under **`More` → Mesh & Advanced Sources**.

---

## 2. NoSignalMaps Functional Specification (100% Offline Multi-ZIM)

### 2.1 Cold-Launch Offline Map & Search
- **Zero-Network First Frame:** Launches edge-to-edge (`100dvh`, `viewport-fit=cover`) directly onto the bundled offline base map (`overview_z0_6.pmtiles`, `56 KB` — or full `nosignal_basemap_world.zim` in the `withWorldBasemap` flavor) with offline gazetteer search (`us_gazetteer.json`, `25 KB`).
- **On-Demand Permissions Only:** Zero OS permission dialogs (Location, Camera, Notifications, Nearby Wi-Fi Devices, Storage/SAF) fire on cold launch. Every permission is requested strictly when the user taps the corresponding action.
- **Map Chrome Layout:**
 - Top floating overlay: rounded offline **Search Pill** + compact **Activity Profile Pill** (`Hiking` / `Off-Road` / `HAM RF` / `Marine` / `Tactical`).
 - Right-edge floating action rail (`>= 56dp` targets in gloved mode): **Locate Me**, **3D / Globe**, **Night / Red-Light**, **Record Track**.
 - Bottom 4-tab dock (**Maps**, **Share**, **Team**, **More**) starts **collapsed** to maximize unobstructed map area.

### 2.2 Multi-ZIM Dynamic Layer Composition
Multiple decoupled `--data-only` `.zim` archives mount simultaneously over the in-process Rust loopback server (`127.0.0.1:<port>`) with zero tile duplication and deterministic overlay precedence (Base + Addendum `addendumOf`/`addendumSeq`):

| Layer Category | Canonical Archive Pattern | Offline Capabilities on Android |
| :--- | :--- | :--- |
| **World Basemap** | `openmapzim_world_base.zim` / `overview_z0_6.pmtiles` | Bottom-of-stack z0–z7 vector/raster anchor so zoomed-out panning never shows empty voids. |
| **3D Terrain & LiDAR** | `terrazim_<region>.zim` (+ `.zim.idx`) | `0.1 m` vertical-step lossless WebP Terrain-RGB (`z8–z13` 30m/10m + `z14–z15` 1m USGS 3DEP LiDAR), WebGL2 hillshade, live NOAA solar cast shadows, `27–45°+` slope/avalanche hazard bands, contour intervals, elevation query. |
| **Satellite Imagery** | `nosignal_imagery_<region>.zim` (+ `.zim.idx`) | Offline high-res satellite/NAIP imagery (`z8–z19`) blended cleanly under vector/trail labels. |
| **Trails (Strict ODbL Separation)** | `nosignal_trails_fed_<region>.zim`, `nosignal_trails_osm_<region>.zim` | USFS/NPS/BLM federal trails & MVUM seasonal vehicle filters cleanly separated from OSM trails at the archive boundary. |
| **Streets & 3D Buildings** | `streetzim_<region>.zim` | Vector roads, addresses, POIs, and 3D building extrusions. |
| **Public Lands & Parcels** | `nosignal_lands_<region>.zim` | Federal/state land stewardship, wilderness boundaries, and parcel overlays. |
| **Marine / Nautical (`MarineZIM`)** | `nosignal_marine_charts_*.zim`, `nosignal_marine_bathy_*.zim`, `marinezim_s102_uhd_*.zim` | ENC nautical vector charts, soundings, Coast Pilot/Light List metadata, dual-scale underwater bathymetry, and S-102 UHD shaded relief with CMOR color-ramp presets. |
| **Amateur Radio / RF (HamZIM)** | `ham_live_*.zim`, `ham_callsigns_*.zim`, `ham_static_*.zim`, `rf_clutter_*.zim`, `nosignal_landcover_*.zim` | POTA/SOTA summits & 25 m activation zones, repeaters, Maidenhead grid, WMM25 declination, offline callsign lookup, and ITU-R P.833 clutter/landcover attenuation for Fresnel LOS. |
| **POIs & Personal Tracks** | `nosignal_pois_{core,osm}_*.zim`, `personal_tracks.zim` | Offline POI search; private GPS tracks strictly isolated from public catalogs and peer sharing. |

### 2.3 Swappable UI Profiles & Mounted Decoupled UI `.zim` Packs
1. **Declarative UI Profiles (`openmapzim.ui-profile.v1` / `nosignalmaps.ui-profile.v1`):**
 - Built-in profiles switchable with 1 tap:
 - **`ridgeline-backcountry`** (*Hiking*): `slope_grade` land mode, `27–45°+` hazard legend, NOAA sun/shadow shortcut, trail summary card, battery saver.
 - **`trailrig-overland`** (*Off-Road*): `>= 56dp` gloved mode, live Pitch/Roll inclinometer, MVUM chips (`All`, `4x4`, `High Clr`, `Moto`, `Open Now`), Convoy CoT toggle, RF LOS shortcut, Red-Light Night Ops.
 - **`helm-marine`** (*Marine*): `>= 56dp` wet-hand mode, depth/hazard card, WMM25 compass, VHF Ch 16 shortcut, vessel CoT pins, night-watch Red-Light mode.
 - **`ham-field`** (*HAM RF*): `>= 56dp` gloved mode, Fresnel LOS shortcut, Maidenhead/WMM25 telemetry strip, solar greyline, Red-Light mode.
 - **`tactical`** (*Core / SAR*): 4-ring PACE Bullseye slicer, MIL-STD-2525 CoT swarm, ATAK/iTAK/Garmin export.
 - Custom JSON/QR profiles (`custom_ui_registry.ts`) validated strictly against air-gap security rules (rejects `http://`, `https://`, `//`, `@import`, `<script`, `javascript:`, targets `< 44px`).
2. **Mounted Standalone UI `.zim` Packs (`< 2 MB` each):**
 - When the user adds decoupled UI `.zim` archives (`openmapzim_viewer.zim`, `nosignal_ui_ham.zim`, `nosignal_ui_marine.zim`, `nosignal_ui_topo.zim`) on internal storage or microSD, the loopback server automatically mounts them under `http://127.0.0.1:<port>/ui/<archive_id>/` so the full advanced viewer workbench (360° Viewshed, `k=4/3` & 3D Fresnel LOS, Dual-Site Relay, offline A\* route planner, 11-module HAM-UI, Garmin `.kmz` export, KML/KMZ draping) launches 100% offline inside the app with zero code duplication.

### 2.4 ZIM Library & microSD Storage Management (SAF + Auto-Scan)
- **Zero-Copy microSD Mounting (Primary):** User taps **`Maps` → Add Map Folder (microSD / USB)** → launches Android Storage Access Framework (`Intent.ACTION_OPEN_DOCUMENT_TREE`), persists read/write URI permission across reboots, enumerates all `*.zim` and companion `*.zim.idx` files, and opens read-only `ParcelFileDescriptor` handles passed directly to Rust `pread` — **never copying multi-GB `.zim` files into internal storage**.
- **Zero-Prompt App-Private microSD Auto-Scan:** On launch and refresh, automatically scans both internal `filesDir/zims/` and removable microSD app-private `getExternalFilesDirs(null)[1]/zims/` (enabling effortless USB/PC drag-and-drop without even opening SAF).
- **FAT32 vs. exFAT Guardrail:** When a mounted microSD volume is detected as FAT32 (or an attempted download/write exceeds `4 GiB`), display an actionable warning recommending **exFAT** formatting for full-state/CONUS `.zim` packs (`> 4 GB`).
- **Pack Metadata & Lifecycle:** Each registered `.zim` displays human title, region, layer type, file size, storage location (`Internal` / `microSD`), presence of `.zim.idx`, and actions (**Fly To**, **Share via NoSignalDrop**, **Delete** behind Biometric confirmation).

---

## 3. NoSignalMesh Functional Specification (Embedded Rust Core)

### 3.1 Embedded P2P Node & Cryptographic Integrity
- **In-Process Rust Engine (`libopenmapzim_iroh.so`):** Runs Iroh QUIC (`iroh 1`, `iroh-blobs`, `iroh-gossip`, `iroh-docs`), `16 KiB` BLAKE3/BAO streaming verification, and `.bitfield` chunk-level resume directly inside the app process via UniFFI (`org.nosignalmesh.ffi`).
- **Air-Gapped Default:** Boots in `RelayMode::Disabled` (`NetworkMode::LanMdns`) with zero external relay traffic. Users may opt into `RelayMode::Default` when online and explicitly requesting WAN mesh swarming.
- **Chunk Deduplication & Resume:** Interrupted peer pulls resume from the exact verified `16 KiB` BAO chunk boundary and skip chunks already owned locally.

### 3.2 NoSignalDrop — Off-Grid Trailhead Sharing
1. **Two Zero-Regeneration Share Modes:**
 - **Mode A (Instant Re-Share, `0 s` build):** Shares any existing `.zim` immediately using its precomputed 32-byte BLAKE3 root + BAO tree.
 - **Mode B (Virtual PACE / Polygon Range-Pull):** Shares a custom polygon or 1–4 concentric PACE rings (`1 / 5 / 25 / 100 mi`) directly out of a regional `.zim` + `.zim.idx`. Receiver pulls only missing `16 KiB` BAO ranges and assembles a valid local `.zim` via Rust `write_minimal_zim` — **zero sender `.zip` re-packing, zero `2×` disk spike**.
2. **Unified Mission QR v1 (`nosignalmaps://m?v=1&d=...`):**
 - 12-field RFC 1950 zlib-9 + URL-safe Base64 payload (`iroh`, `m`, `n`, `b`, `g`, `p`, `l`, `z`, `r`, `w`, `s`, `t`).
 - Auto-pivots from inline mode to **Mission Manifest v1** (`nosignalmaps.mission-manifest.v1`, `<= 4096 B`) at `INLINE_QR_PIVOT_BYTES = 260 B`; hard cap `MAX_QR_URI_BYTES = 520 B` (QR Version `<= 15`, ECC-L).
 - **Red-Light Scanability Rule:** In Red-Light OLED mode, the rendered QR card renders with high-contrast monochrome quiet zones (or temporary scan-contrast toggle) so teammate cameras scan reliably in darkness.
3. **Android Off-Grid Transport Choreography:**
 - **Shared LAN / Camp Wi-Fi (`lan_mdns`):** Discovers local `nosignalmesh-node` / phones via Android `NsdManager` (`_nosignalmesh._tcp`, `_openmapzim._tcp`) and transfers directly over LAN QUIC.
 - **1-Scan Ephemeral Hotspot (No Wi-Fi / No Cell):**
 - **Sender:** Starts `NoSignalDropForegroundService` (`connectedDevice`) → `WifiManager.startLocalOnlyHotspot()` → binds read-only Rust `/drop` HTTP listener (`0.0.0.0:<drop_port>`) + Iroh QUIC `ShareScopeAcl` (`manifest_only`) → embeds ephemeral `[ssid, password, security]` tuple `w` into the Mission QR.
 - **Receiver (In-App Scanner):** Scans single QR via offline CameraX + `zxing:core` → parses `w` → calls `ConnectivityManager.requestNetwork(WifiNetworkSpecifier)` to join the ephemeral AP without altering saved home Wi-Fi → displays storage-aware layer checklist → pulls verified `16 KiB` BAO ranges over QUIC (falling back to `/drop` HTTP `206` if UDP is restricted).
 - **Stock-Camera 2-QR Fallback (Teammates Without App):** 1-tap toggle renders (1) standard OS `WIFI:T:WPA2;S:<ssid>;P:<pass>;;` QR and (2) `http://<ap-ip>:<drop_port>/drop/<manifest_root>` QR serving a lightweight captive HTML download page with direct `.zim` / `.zim.idx` HTTP `206` links.
4. **Power & Idle Guardrails:**
 - `evaluate_guardrails_ffi`: Auto-stops active Local-Only Hotspot after **`600 s` idle** (no peer traffic) or when unplugged battery drops **`< 20%`** (overridden if charging).

### 3.3 Live Team / Convoy CoT Pins & Track Recording
- **Team / CoT Pins (`CUJ-4`):** Callsign + role (`Hiker` / `Vehicle` / `Boat` / `HAM` / `SAR`), explicit opt-in **`Share My Location`** toggle, MIL-STD-2525 colored pins with distance/bearing/age/transport badge (`LAN Wi-Fi` / `NoSignalMesh` / `Demo`), `Load Demo Convoy` offline verification mode, read-only `.cot`/`.xml`/`.kml` import, and byte-exact `TZB1` (`<= 128 B`) Rust/TypeScript beacon framing.
- **Background GPS Track Recording (`CUJ-5`):** Runs `TrackForegroundService` (`location` FGS) **strictly while recording** with persistent notification and pulsing active indicator; immediately stops FGS on tap-to-stop; writes exclusively to private local storage (`filesDir/tracks/`); exports via Android Share Sheet to **`.gpx`**, **`.kml`**, **`.geojson`**, **ATAK `.zip`**, and **Garmin `.kmz`**.

### 3.4 Online-Optional Capabilities (Strictly Opt-In)
Activated **only** when the user disables Strict Air-Gap Mode or explicitly initiates an online sync:
1. **Signed Catalog & Delta Updates:** Fetches `nosignal.bootstrap.v1`, `nosignal.catalog.v1`, and `nosignal.deltas.v1`; Rust verifies Ed25519 signature against pinned publisher pubkey(s) and enforces strict anti-rollback monotonic `catalog_seq`.
2. **R2 Seed-Gate & Multi-Origin Waterfall:** Resolves LAN/NOMAD -> Iroh P2P Swarm -> Seed-Gate presigned R2 lease -> Archive.org HTTP mirrors, with `WorkManager` off-peak/unmetered/charging scheduling.
3. **BYO Personal Cloud Range Slicing:** Pulls only bbox or PACE Bullseye tile spans via `HTTP 206` coalescing (`64 KiB` max gap, `4 MiB` max span, `<= 5` redirect hops stripping cross-origin auth, failing closed on `HTTP 200`) from:
 - **S3-Compatible** (AWS S3, Cloudflare R2, Backblaze B2, MinIO, Wasabi — presigned URL or SigV4),
 - **Google Drive** (strictly CASA-safe `drive.file` scope; `drive.readonly` hard-rejected; `15 GB` quota warning),
 - **OneDrive** (Microsoft Graph 2-step `downloadUrl` + pre-auth CDN `Range`).

---

## 4. Security, Privacy & Air-Gap Contract

Per [`MOBILE_CONTROL_PLANE_SECURITY_SPEC.md`](MOBILE_CONTROL_PLANE_SECURITY_SPEC.md):
1. **Layer 1 — Split Control vs. Data/Drop Plane:**
 - Control routes (`/api/mesh/config/*`, `/api/mesh/files/*`, `/api/control/*`) bind **strictly to `127.0.0.1`** and require `LoopbackSessionGuard`: remote host `127.0.0.1`/`::1` AND constant-time verification of a **32-byte ephemeral per-launch bearer token** held solely in memory.
 - The hotspot-facing drop listener (`0.0.0.0:<drop_port>`) mounts **only** read-only `/drop`, `/drop/{root}`, `/drop/file/{root}/{filename}`, `/api/mesh/manifests/{root}`, `/api/mesh/blobs/{root}/range`, `/api/mesh/addr`, `/api/mesh/health`. Any request to `/mesh/`, `/api/mesh/auth/*`, `/api/mesh/config*`, `/api/mesh/files*`, or `/sidecar/*` returns **`404 Not Found`**.
 - **Hard Private-Track Block:** Filenames matching `personal_tracks*` (case-insensitive) and path traversal (`..`, `/`, `\`) return **`403 Forbidden`** across HTTP `/drop`, QUIC `ShareScopeAcl`, and manifest builders.
2. **Layer 2 — Offline Native Biometrics (`BiometricPrompt`):**
 - Destructive/sensitive actions (delete `.zim` archive, start hotspot sharing, export diagnostic/key configs, clear tracks) invoke `NoSignalBiometricGuard` (`BIOMETRIC_STRONG | DEVICE_CREDENTIAL` — fingerprint/face with PIN/pattern/password fallback, 100% offline).
3. **Zero Secret Persistence in Logs/API:** BYO Cloud credentials, presigned URLs, and loopback bearer tokens are redacted in logs/errors and stored only in memory or Android Keystore-encrypted preferences when persisted.

---

## 5. Rugged Field & Sonim XP10 Ergonomics

- **Display Modes (IPS LCD + OLED Support):**
 - **High-Contrast Daylight (Default on Sonim XP10 IPS LCD):** Basal Slate `#111513` / Timberline `#181f1b` surfaces, Stone Chalk `#f2efe9` (`>= 9:1` contrast), Trail-Blaze Terracotta `#e06d3b` primary CTAs, Alpine Lichen Sage `#5ec296` verified/clear badges, Signal Ochre `#eab354` warnings, Bathymetric Cyan `#62b6cb` marine/RF telemetry.
 - **Dim-Night & Red-Light Night Ops (`#000000` + `#fca5a5`/`#b91c1c`, `disableBackdropBlur: true`):** Preserves human scotopic night vision on both IPS LCD (at minimum backlight) and OLED Android handsets.
- **Gloved & Wet-Hand Touch Targets:** Minimum **`56×56 dp`** hit targets across primary controls, map rail, profile chips, and HAM workbench tabs when `glovedMode: true` (default enabled for Android rugged profile), with zero horizontal overflow at `360×720` and `390×844` CSS viewports.
- **Physical Rugged Key Bindings:**
 - Hardware `KEYCODE_VOLUME_UP` / `KEYCODE_VOLUME_DOWN` optionally zoom map in/out when map is focused (configurable in `More → Rugged Controls` so media volume remains accessible).
 - Broadcast receiver / Activity hook for Sonim XP10 programmable side key (configurable: Drop Waypoint Pin, Toggle Track Recording, or Launch Quick NoSignalDrop QR).

---

## 6. Android Critical User Journeys (`CUJ-A1`–`CUJ-A10`)

| CUJ ID | Journey | Offline Requirement | Key Acceptance Criteria |
| :--- | :--- | :---: | :--- |
| **`CUJ-A1`** | Cold Launch in Airplane Mode → Immediate Base Map & Offline Search | 100% Offline | Opens to `overview_z0_6.pmtiles` in `< 2.5 s`; zero permission prompts; zero external requests; `"Yosemite"` / `"Zion"` search flies smoothly. |
| **`CUJ-A2`** | Mount microSD `.zim` Library via SAF (Zero Copy) | 100% Offline | `ACTION_OPEN_DOCUMENT_TREE` mounts `.zim` + `.zim.idx` on 1 TB microSD via Rust `pread`; `0` bytes duplicated to internal storage; persists across reboot; warns if FAT32 `> 4 GB`. |
| **`CUJ-A3`** | Multi-ZIM 3D Terrain + Imagery + Trails + Marine + HAM Stack | 100% Offline | Simultaneous Terrain-RGB 3D hillshade/shadows + trails + S-102 bathy + HAM layers served over `127.0.0.1` with Base+Addendum precedence and zero duplicate tiles. |
| **`CUJ-A4`** | Switch Activity Profiles & Launch Mounted UI `.zim` Pack | 100% Offline | 1-tap switching across Hiking/Off-Road/Marine/HAM/Tactical (`>= 56dp` gloved targets, zero clipping); launching `nosignal_ui_ham.zim` / `openmapzim_viewer.zim` opens full workbench offline. |
| **`CUJ-A5`** | PACE Rings / Polygon Area Selection & Offline/Online Download | Offline Plan / Online Pull | Live MB/GB estimate visible over map; plain-English layers; cancel/resume safe; respects `< 20%` battery guardrail. |
| **`CUJ-A6`** | NoSignalDrop Sender (Android Local-Only Hotspot + Mission QR) | 100% Offline | Biometric unlock -> FGS + `startLocalOnlyHotspot` + read-only `/drop` + QUIC `ShareScopeAcl` -> renders `<= 520 B` QR (`260 B` manifest pivot); auto-stops at `600 s` idle or `< 20%` unplugged. |
| **`CUJ-A7`** | NoSignalDrop Receiver (1-Scan CameraX/ZXing QR + Auto-Join + BAO Pull) | 100% Offline | Scans QR offline with zero Play Services -> `WifiNetworkSpecifier` joins AP -> layer opt-out checklist -> `16 KiB` BLAKE3/BAO pull + resume -> registers new `.zim` on loopback. |
| **`CUJ-A8`** | Stock-Camera 2-QR Captive `/drop` Browser Fallback | 100% Offline | Teammate without app scans `WIFI:` QR then `/drop` URL QR -> downloads `.zim` via HTTP `206`; `/mesh/` & `/api/mesh/config` return `404`; `personal_tracks*` returns `403`. |
| **`CUJ-A9`** | Team Convoy CoT Pins & Locked-Screen GPS Track Recording + Export | 100% Offline | `TZB1` byte-exact beacons render MIL-STD-2525 pins; `TrackForegroundService` logs GNSS with screen locked; exports `.gpx`, `.kml`, ATAK `.zip`, and Garmin `.kmz`. |
| **`CUJ-A10`** | Opt-In Online Sync (Signed Catalog & BYO Cloud Slice) | Online Opt-In | Ed25519 signature + anti-rollback verified in Rust; BYO S3/R2/Drive (`drive.file`)/OneDrive `HTTP 206` coalesced slice writes valid `.zim` readable immediately offline. |
