# NoSignalMaps Mobile & ZIM UI Critical User Journeys (CUJ) Specification

**Status:** Verified (Phase 3 mobile `390×844` screenshot UX review complete; all UX/clipping polish items resolved in `e9782a4` & `da623d2`)
**Target Branch:** `feat/ios-testflight-client`
**Brand Reference:** [BRAND_ARCHITECTURE.md](BRAND_ARCHITECTURE.md) · **Profile Schema:** [UI_PROFILES_SPEC.md](UI_PROFILES_SPEC.md) · **Drop Protocol:** [FIELD_MISSION_DROP_SPEC.md](FIELD_MISSION_DROP_SPEC.md)

This document defines the canonical **non-technical consumer & field-operator Critical User Journeys (CUJs)**, **ergonomic UI/UX design rules**, and **CUJ-to-UI Verification Matrix** for:
- The **NoSignalMaps iOS Mobile App** (`org.nosignalmaps.app`, `apps/mobile-companion/`)
- All **shipped ZIM UI packs & declarative UI profiles** (`openmapzim.ui-profile.v1`):
  - `nosignal_viewer_core.zim` (Main 3D Field Viewer / Core & Tactical)
  - `nosignal_ui_ridgeline_backcountry.zim` (`ridgeline-backcountry`)
  - `nosignal_ui_trailrig_overland.zim` (`trailrig-overland`)
  - `nosignal_ui_ham.zim` & `nosignal_ui_ham_field.zim` (`ham-field`)
  - `nosignal_ui_helm_marine.zim` (`helm-marine`, added in `bd45218`)

> **Design North Star:** *Open straight to the map. Ask nothing upfront. Hide protocol plumbing. Work completely offline.* A first-time hiker, off-roader, sailor, or ham operator must be able to find a trailhead, grab an offline area, share it with a friend via QR, and see their team pins without ever seeing the words `PMTiles`, `Iroh`, `EndpointId`, `BAO`, `QUIC`, `ALPN`, or `LAN URL`.

---

## 1. Core Universal CUJs (Non-Technical User)

### `CUJ-1`: Cold Launch → Immediate Full-Screen Base Map
- **Goal:** User opens NoSignalMaps in airplane mode or zero-cell terrain and immediately sees a usable map with zero onboarding friction.
- **Entry State:** Fresh install, no downloaded regional `.zim` packs yet, no network.
- **Steps:**
  1. App launches edge-to-edge (`100dvh`, `viewport-fit=cover`) directly onto the bundled offline base map (`overview_z0_6.pmtiles`).
  2. Top floating overlay shows **only** a rounded offline **Search Pill** (`us_gazetteer.json`) and a compact **Activity Profile Pill** (`Hiking` / `Off-Road` / `HAM RF` / `Marine` / `Tactical`).
  3. Right-edge floating map rail provides 4 single-tap controls: **Locate Me**, **3D / Globe**, **Red-Light OLED**, and **Record Track**.
  4. Bottom 4-tab dock (**Maps**, **Share**, **Team**, **More**) renders with its sheet **CLOSED by default**, maximizing unobstructed map area.
  5. User types `"Zion"`, `"Yosemite"`, `"Pisgah"`, or `"UT"` in the Search Pill and taps a result → map smoothly flies to the area with zero network requests.
- **Acceptance Criteria:**
  - Zero technical jargon on the launch viewport (`PMTiles`, `Iroh`, `EndpointId`, `BAO`, `LAN URL`, `Archive.org`, `HTTP 503`).
  - Zero silent OS permission prompts (Location, Camera, Face ID, Local Network) on startup; each is requested only on explicit tap (App Store Guideline 5.1.1).
  - Zero `pageerror`, zero external network requests, zero `404` console spam when offline or static-hosted.
  - Unreachable optional remote catalogs (e.g., Archive.org HTTP 503) never block startup or show raw status codes.

### `CUJ-2`: Area Selection → Layer Selection → High-Detail Offline Download
- **Goal:** User selects a geographic area before losing cell service, picks plain-English layers, sees storage impact, and downloads offline maps.
- **Entry State:** User on base map, taps **`Maps`** tab in bottom dock.
- **Steps:**
  1. User chooses one of two area modes:
     - **Draw Polygon:** Tap-to-drop vertices directly on the map, with **Undo / Clear / Finish** controls.
     - **PACE Rings:** Tap the map to drop concentric Primary/Alternate/Contingency/Emergency rings (`1 / 5 / 25 / 100 mi` radii).
  2. User toggles plain-English layer switches: **3D Terrain**, **Trails**, **Satellite**, **Marine Charts**, **HAM Repeaters**, **Streets** (plus optional *"Include viewer for Kiwix"* toggle for standalone exports).
  3. Sheet displays a **live estimated download size** (MB/GB) and available-space confidence indicator before downloading.
  4. User taps primary CTA **`Download High-Detail Map`**.
  5. Progress displays in-sheet with cancel/resume safety; completed areas appear in **Downloaded Offline Areas** with quick actions (**Open**, **Share**, **Export to iTAK**).
- **Acceptance Criteria:**
  - Area picker remains clearly visible above the bottom sheet (map does not disappear beneath an opaque full-screen form).
  - Layer names are user-friendly (no `terrazim_*`, `NAIP ZIM`, `openmapzim_world_base`, or `MVUM SQLite`).
  - Mobile download guardrails respect unplugged low-battery warning (`< 20%`) and charging override.
  - Downloaded regional packs preserve immutable `.zim` integrity (`personal_tracks*` strictly separated).

### `CUJ-3`: Offline Peer Map Share & Receiver 1-Scan Join
- **Goal:** User transfers a downloaded or planned map to a teammate off-grid without cell service or internet.
- **Entry State:** Sender opens **`Share`** tab; Receiver opens **`Share`** tab (or stock camera).
- **Sender Steps:**
  1. Select a downloaded or planned area in **Share a Map**.
  2. App immediately renders a crisp, high-contrast **scannable QR Code SVG** (`nosignalmaps://m?v=1&d=...`, auto-pivoting at `260 B` inline → manifest mode, hard cap `520 B`).
  3. User chooses a transfer channel using plain labels:
     - **Show QR Code** (face-to-face scan, zero setup)
     - **Send via Text / AirDrop** (native iOS Share Sheet / `@capacitor/share` with `nosignalmaps://` URI)
     - **Enable Local Transfer** (peer-to-peer Multipeer / Personal Hotspot guide / embedded mesh P2P, plus optional *"Stock-Camera 2-QR Fallback"* showing Wi-Fi QR + `/drop` URL for friends without the app yet)
- **Receiver Steps:**
  1. Tap **`Scan QR Code`** (triggers Camera permission on demand) OR paste a text link into **Receive / Join Map**.
  2. App decodes mission metadata (`nosignalmaps://` canonical or legacy `terrazim://` read-compat) and displays a **storage-aware layer checklist** so the receiver can **opt out** of heavy layers (e.g., uncheck Satellite to save GBs).
  3. User taps **`Download to Phone`** → verified BLAKE3 chunk pull over local transport (`206 Partial Content` on `/drop` fallback), resuming cleanly after disconnects and skipping already-owned chunks.
- **Acceptance Criteria:**
  - Zero `.zip` re-packing on the peer-to-peer wire for virtual polygon/PACE pulls.
  - Hard-blocks `personal_tracks*` from all peer shares and `/drop` endpoints (HTTP `403`).
  - QR code is visually crisp and scannable at phone screen brightness (sufficient quiet zone & contrast). Note: in Red-Light OLED mode, QR container must still scan reliably (high-contrast monochrome or explicit scan-brightness hint).
  - Protocol details (`EndpointId`, `BLAKE3 root`, `Iroh relay mode`) stay tucked under **`More` → Mesh & Advanced Sources**.

### `CUJ-4`: Join Mission & Live Team / Swarm CoT Map Pins
- **Goal:** User joins a mission/convoy and sees live teammate locations on the map regardless of off-grid transport.
- **Entry State:** User opens **`Team`** tab.
- **Steps:**
  1. User configures **Callsign** (e.g., `Truck 1`, `Alpine-2`, `K6ABC`, `SV Horizon`) and **Role** (`Hiker` / `Vehicle` / `Boat` / `HAM` / `SAR`).
  2. User toggles **`Share My Location`** (explicit check-in toggle; triggers Location permission only when toggled on).
  3. Live **Cursor-on-Target (CoT) pins** render directly on the map with:
     - Callsign label
     - Role / MIL-STD-2525 affiliation icon & color (`friendly` `#38bdf8`, `neutral` `#2fd180`, `unknown` `#f2b234`, `hostile` `#ef5350`, `waypoint` `#e06d3b`)
     - Distance & bearing from user/map center
     - Last-seen age (e.g., `12s ago`, `4m ago`, stale indicator)
     - **Transport badge:** `Wi-Fi` / `NoSignalMesh` / `Multipeer` / `BLE` *(future native BLE Mesh CoT)*
  4. Tapping a pin or team list row smoothly flies the map to that teammate.
  5. **`Load Demo Convoy`** button populates 4 simulated teammates so users and App Store reviewers can inspect live CoT swarm rendering immediately offline.
  6. Users can also import read-only `.cot` / `.xml` / `.kml` snapshots.
- **Acceptance Criteria:**
  - Compact `TZB1` beacon framing (`<= 128 B`) MUST maintain byte-for-byte Rust/TypeScript wire parity (fixes PR #2 mismatch between `private_sync_client.ts` and `private_sync.rs`).
  - Stale teammates visually dim without disappearing abruptly; transport badge clearly communicates active link (without claiming native BLE radio is active until native BLE Mesh CoT ships).
  - Unauthenticated/spoofed convoy beacons are rejected once AEAD group keys are active (future native BLE Mesh CoT).

### `CUJ-5`: Offline Track Recording & Export (GPX / KML / iTAK / ATAK)
- **Goal:** User records a personal GPS track with the screen locked offline and exports it cleanly to navigation or TAK apps.
- **Entry State:** User taps **Record Track** on the right-edge map rail (or via **`Maps`** / **`More`**).
- **Steps:**
  1. App requests `When In Use` location permission on demand; begins recording into local device storage (`Documents/NoSignalMaps/tracks/`).
  2. `allowsBackgroundLocationUpdates` and `showsBackgroundLocationIndicator` turn `true` **strictly while recording** (App Store Guideline 2.5.4).
  3. Record button transitions to an unambiguous **active pulsing red indicator** so the user always knows GPS logging is running.
  4. User taps **Stop Recording** → background location flags immediately reset to `false`; track summary is saved locally.
  5. User exports via native Share Sheet to **`.gpx`**, **`.kml`**, **`.geojson`**, **iTAK**, or **ATAK `.zip`** (Mission Pack / Data Package).
- **Acceptance Criteria:**
  - Personal tracks are strictly local (`personal_tracks*` hard-blocked from peer sharing).
  - Recording button visually distinguishes Idle vs. Active Recording (`>= 4.5:1` contrast, pulsing state, `aria-pressed`).
  - Zero background location indicator shown when not actively recording.

---

## 2. Domain / Persona CUJs (Mapped to Initial ZIM Pack UIs & Profiles)

### `CUJ-H`: Hiking / Backcountry (`ridgeline-backcountry` → `nosignal_ui_ridgeline_backcountry.zim`)
- **Persona:** Day hiker, backpacker, or backcountry skier using one thumb on a phone without gloves (`44×44 px` min target, `day` default theme, `batterySaver: true`, `oledMode: true`, `disableBackdropBlur: true`).
- **Key Workflow:**
  1. Trailhead download (`CUJ-2`): selects trail corridor via polygon or PACE rings, checks *3D Terrain* + *Trails*.
  2. Opens **`ridgeline-backcountry`** profile → map switches to `slope_grade` land mode with expandable **Active Sector Summary (`trail_card`)**.
  3. Checks **`27–45°+` Slope / Avalanche Hazard legend** (`hazard_legend`): `<27°`, `27–30°`, `30–35°`, `35–45°`, `>45°`.
  4. Taps **`Sun / Shadow`** shortcut (`solar_shortcut`) to scrub solar time & inspect cast mountain shadows across aspect/ridgelines.
  5. Uses **Offline A\* Route Planner** (`route-drawer`) to snap waypoints to trails, avoid `>40°` cliffs/water, inspect elevation gain/loss profile chart, and export `.gpx`/`.kml`.
  6. Checks **`cache_pill`** and toggles **`OLED Saver`** (`oled_battery_saver`) for multi-day battery life (`#000000` background, zero blur, 3D disabled).
- **Widget Set:** `trail_card`, `hazard_legend`, `solar_shortcut`, `cache_pill`, `oled_battery_saver`.

### `CUJ-O`: Off-Road / Overlanding (`trailrig-overland` → `nosignal_ui_trailrig_overland.zim`)
- **Persona:** Dash-mounted 4x4/overland driver operating with dusty/gloved hands at night (`56×56 px` min target, `glovedMode: true`, `red-light` default theme, true `#000000` OLED, `disableBackdropBlur: true`).
- **Key Workflow:**
  1. Selects **`trailrig-overland`** profile → UI switches immediately to true `#000000` background + high-contrast crimson (`#fca5a5` / `#f87171` / `#b91c1c`), `56×56 px` hit targets.
  2. Uses **`mvum_chips`** (`All`, `4x4`, `High Clr`, `Moto`, `Open Now`) to filter USFS Motor Vehicle Use Map routes, gates, and seasonal closures.
  3. Toggles **`convoy_toggle`** to show live convoy CoT pins (**`Truck 1–4`**) on the map with bearing/distance/age (`CUJ-4`).
  4. Monitors live **Pitch / Roll `inclinometer`** (`OpenMapZimNative.getAttitude()` → `DeviceOrientationEvent` → level sim fallback) with trail difficulty swatches (`Easy`, `Mod`, `Hard`, `Ext`).
  5. Uses 1-tap **`rf_los_shortcut`** to check ridge radio/Meshtastic clearance between basecamp and lead rig, and **`oled_red_light`** to preserve cab night vision.
- **Widget Set:** `inclinometer`, `mvum_chips`, `convoy_toggle`, `rf_los_shortcut`, `oled_red_light`.

### `CUJ-R`: HAM / RF Field Operator (`ham-field` → `nosignal_ui_ham_field.zim` & `nosignal_ui_ham.zim`)
- **Persona:** POTA/SOTA activator, VHF/UHF rover, or EmComm relay operator working at night/cold with gloves (`56×56 px` min target, `glovedMode: true`, `red-light` OLED, `disableBackdropBlur: true`).
- **Key Workflow:**
  1. Activates summit/park with **POTA / SOTA** boundary check (`25 m` Activation Zone) and **Maidenhead grid** overlay (4/6/8-char subsquare) + **WMM25 magnetic declination** readout in top telemetry strip.
  2. In `nosignal_ui_ham.zim` (`viewer/ham.html`), switches cleanly across 5 gloved workbench tabs: **RF Path**, **Horizon & HF**, **Grids & Parks**, **Stations**, **Foxhunt & I/O**.
  3. Runs 1-tap **VHF (`146 MHz`) / UHF / `915 MHz` Meshtastic Fresnel LOS** & **3D Fresnel** / **Dual-Site Relay** link budget (FSPL, diffraction, optional ITU-R P.833 clutter loss) and **360° Horizon / Viewshed** (`HFTA .PRO`, `Gpredict .hrz` export).
  4. Runs **Reachable from Here** station LOS ranking, offline callsign lookup (ULS/ISED/BYO CSV), NCDXF beacon clock, SGP4 terrain-clipped satellite passes, ARDF Foxhunt triangulation.
  5. Coordinates **EmComm CoT check-ins** and exports **CHIRP `.csv`**, **ATAK `.zip`**, or **GPX**.
- **Widget Set (`ham-field` profile):** `rf_los_shortcut`, `oled_red_light`, `solar_shortcut`, `cache_pill`, `oled_battery_saver`.
- **Ergonomic Guardrail:** At `390×844` gloved `56px` mode, `.ham-tablist` MUST have `flex-shrink: 0` with horizontal scroll/safe padding so NO tab label is ever vertically crushed/sliced, and `#ham-strip` telemetry chips MUST scroll/wrap cleanly without clipping `WMM25`/`EDGE`/`BAND`.

### `CUJ-M`: Marine / Coastal & Offshore (`helm-marine` → `nosignal_ui_helm_marine.zim`)
- **Persona:** Coastal cruiser, sailor, or offshore watchkeeper operating with wet hands on a dark helm (`56×56 px` min target, `glovedMode: true`, `red-light` OLED night-watch default, `disableBackdropBlur: true`).
- **Key Workflow:**
  1. Pre-departure coastal passage/anchorage selection via **Polygon** or **PACE Rings** (`CUJ-2`) checking **Marine Charts** (*bathymetry/depth contours & marine sanctuary boundaries*).
  2. Switches to **`helm-marine`** profile (`56×56 px` wet-hand targets, true `#000000` Red-Light OLED night-watch mode preserving dark adaptation).
  3. Monitors **VHF Ch 16 / vessel CoT pins** (`convoy_toggle` / Team tab with `Boat` role badge), **compass / WMM25 declination**, **depth/anchorage hazards**, and **solar twilight/greyline** (`solar_shortcut`).
  4. Shares passage packs offshore peer-to-peer (`CUJ-3`) or exports GPX waypoints for chartplotters/iTAK.
- **Widget Set (`helm-marine`, shipped in `bd45218`):** `marine_depth_card`, `compass_wmm25`, `vhf_ch16_shortcut`, `convoy_toggle` (rendered as *Vessel Pins*), `oled_red_light`, `cache_pill`.

### `CUJ-T`: Tactical / SAR (`nosignal_viewer_core.zim` + iOS `Tactical` Profile)
- **Persona:** Search-and-rescue, wildland fire support, or TAK team lead needing rapid rally distribution and ATAK/iTAK interoperability.
- **Key Workflow:**
  1. Drops a **4-ring PACE Bullseye** (`1 / 5 / 25 / 100 mi`) or custom AOI polygon in **Mission Pack Slicer** (`mission-drawer`) / iOS **`Maps`** tab.
  2. Optionally toggles *Include NIFC/USFS Pre-Mission Alerts* and *Bundle standalone viewer (+1.3 MB) for Kiwix Mobile*.
  3. Initiates **NoSignalDrop QR Rally Swarm** (`CUJ-3`) — peers scan one QR (`nosignalmaps://m?v=1&d=...`) and pull only missing `.zim.idx` byte ranges across a multi-peer swarm without re-zipping.
  4. Tracks **MIL-STD-2525 CoT Swarm** (`a-f-` friendly, `a-n-` neutral, `a-u-` unknown, `a-h-` hostile, `b-m-p-` waypoint) in 2D/3D (including 3D Airspace & ROZ cylinders and 360° Viewshed).
  5. 1-tap export to **iTAK / ATAK `.zip`**, **`.mbtiles`**, **`.kmz`**, **`.kml`**, or **`.gpx`**.

---

## 3. UI/UX Design Rules & Ergonomics

| Rule | Standard | Rationale / Enforcement |
| :--- | :--- | :--- |
| **Map-First Layout** | Map fills `100dvh` (`position: fixed; inset: 0`), `viewport-fit=cover`, safe-area insets applied. Bottom sheet **CLOSED by default** on launch. | Non-technical users orient instantly on the map without navigating a developer sidebar or dashboard wall. |
| **Progressive Disclosure** | Primary UI uses plain English (*Maps*, *Share*, *Team*, *More*, *3D Terrain*, *Trails*, *Download High-Detail Map*). **Hide** `PMTiles`, `Iroh`, `EndpointId`, `BAO`, `QUIC`, `ALPN`, `LAN URL`, `NOMAD`, `Archive.org`, and relay mode under **`More` → Mesh & Advanced Sources**. | Prevents cognitive overload & jargon bounce for consumers while preserving full power-user/operator capability. |
| **Contrast (WCAG AA)** | `>= 4.5:1` for normal body/control text and `>= 3.0:1` for large text / active UI icons across **Day**, **Dim Night**, and **Red-Light OLED** modes. | Field readability in bright alpine glare and dark-adapted cockpits/helms. Verify `#fca5a5` / `#f87171` on `#000000` (`#f87171` on `#000000` = `7.6:1`; `#fca5a5` on `#000000` = `10.9:1`). |
| **Touch Target Sizes** | **Standard handheld:** `>= 44×44 px` (`ridgeline-backcountry`, default Day mode). **Gloved / Wet-hand / Dash-mount:** `>= 56×56 px` (`trailrig-overland`, `ham-field`, `helm-marine`). | Apple HIG minimum + usable with winter/mechanics gloves or wet helm screens. Runtime clamps `glovedMode: true` to `>= 56 px`. |
| **True `#000000` OLED Red-Light Mode** | `bgPanel: "#000000"`, `bgElevated: "#000000"`, crimson borders (`#b91c1c`) and text (`#fca5a5` / `#f87171`). **ZERO `backdrop-filter: blur`** whenever `oledMode`, `red-light`, `batterySaver`, or `disableBackdropBlur` is active (`data-disable-blur="true"`). | Zero sub-pixel glow preserves night vision, eliminates OLED panel power waste, and prevents WebView GPU compositor stalls/battery drain. |
| **Zero Clipping & Zero Overlap** | At **`390×844`** (iPhone portrait) and **`1024×1366`** (iPad): root `scrollWidth <= clientWidth`, zero sliced tabs (`flex-shrink: 0`), zero HUD-over-header overlap, readable telemetry bars (scroll or condense). | Guarantees usability on the smallest primary iOS viewport as well as dash-mounted iPads. |
| **On-Demand Permissions & Air-Gap** | Zero startup OS permission prompts; zero startup external HTTP requests; zero `404` console errors on static ZIM hosts; all `innerHTML` escaped; `personal_tracks*` hard-blocked from sharing. | Apple App Store Review compliance (Guidelines 2.1, 2.5.2, 2.5.4, 5.1.1) and zero-cell reliability. |
| **Declarative UI Profiles Only** | Profiles conform to `openmapzim.ui-profile.v1`; reject `http(s)://`, `//`, `@import`, `url(`, `<script`, `javascript:`. `map-config.json["title"]` MUST NOT be truncated to openZIM's 30-char metadata limit. | App Store Guideline 2.5.2 compliance and clean user-visible pack titles. |
| **Size Budgets** | `viewer/dist/` `< 1,500,000 B` · `nosignal_ui_ham.zim` `< 2,000,000 B` · standalone UI profile `.zim` `< 2,097,152 B`. | Fast peer-to-peer NoSignalDrop QR sharing and low-end device compatibility. |

---

## 4. CUJ-to-UI Verification Matrix

> **Status Key:** `PENDING` (awaiting Phase 3 screenshot/test verification) · `PASS` (verified at `390×844` + tests) · `PASS WITH GAP` (UI works, known backlog/hardware gap flagged) · `FAIL` (UX/layout/functional bug sent back to author).

| CUJ | Title | iOS App (`apps/mobile-companion/`) | Main Viewer (`nosignal_viewer_core.zim`) | RidgeLine (`ridgeline-backcountry`) | TrailRig (`trailrig-overland`) | HAM-UI (`ham-field` / `nosignal_ui_ham.zim`) | Helm Marine (`helm-marine`) | Status | Hardware / Backlog Gaps |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`CUJ-1`** | Cold Launch → Full-Screen Base Map & Search | Full-screen `100dvh` PMTiles + Search Pill + Profile Pill + closed sheet (`d64cc31`, `e9782a4`) | Full-viewport MapLibre canvas + offline config (`bd45218`) | Day theme, `batterySaver: true` | Red-Light `#000000` OLED (`da623d2`) | Red-Light `#000000` OLED + wrapped 2-row RF strip (`bd45218`) | Red-Light `#000000` OLED night-watch (`da623d2`) | `PASS WITH GAP` | Compressed `.zim` reading requires `CoreKiwix.xcframework` migration (`libzim_xcframework-9.2.3.tar.gz` HTTP 404; v1 uses `.zim.idx` fallback) |
| **`CUJ-2`** | Area Selection (Polygon / PACE) → Layer → Download | `Maps` tab: Draw Polygon, PACE `1/5/25/100 mi`, plain layers, size est., download (`d64cc31`) | `mission-drawer`: Draw Polygon, PACE Bullseye, size est., slice | Slope/Trails focus | MVUM/Trails focus | Coverage/Horizon area | Coastal passage/anchorage area | `PASS WITH GAP` | `CoreKiwix.xcframework` for compressed multi-ZIM cluster reads; live cell/S3 seed gate depends on deployment |
| **`CUJ-3`** | Offline Peer Share (QR / Text / Hotspot) & 1-Scan Join | `Share` tab: QR SVG (`qr_lite.ts`), Text/AirDrop (`@capacitor/share`), Local Transfer, 2-QR fallback, layer opt-out, left-accent status strip (`d64cc31`, `e9782a4`) | `mission-drawer`: QR SVG + Copy URI + 2-QR Wi-Fi/`/drop` fallback | Profile QR (`nosignalmaps://ui`) | Profile QR (`nosignalmaps://ui`) | Profile QR (`nosignalmaps://ui`) | Profile QR (`nosignalmaps://ui`) | `PASS WITH GAP` | **`FMD-V14` hardware-gated:** live `NEHotspotConfigurationManager` join prompt, Android `LocalOnlyHotspot`, 2-device off-grid AWDL `MultipeerConnectivity` |
| **`CUJ-4`** | Mission Join & Live Team / Swarm CoT Pins | `Team` tab: callsign/role, Share Location, Demo Convoy, CoT pins w/ dist/brg/age/transport badge (`d64cc31`, `e9782a4`) | CoT/KML overlay preview + `convoy_toggle` | Optional pins | `convoy_toggle` (`Truck 1–4`, `da623d2`) | EmComm station check-ins | VHF Ch 16 / `Vessel Pins` (`bd45218`, `da623d2`) | `PASS WITH GAP` | **Backlog & hardware-gated (native BLE Mesh CoT):** native iOS `CoreBluetooth` / Android BLE radio + trailhead QR AEAD convoy key exchange unimplemented (iOS Sim lacks BT). `TZB1` Rust/TS wire parity fixed in `d64cc31` |
| **`CUJ-5`** | Offline Track Recording & Export | Rail Record button (pulsing red active state) + GPX/KML/iTAK/ATAK export (`d64cc31`) | `tracks-drawer` + `route-drawer` + ATAK `.mbtiles` / `.zip` | GPX/KML route export | GPX/ATAK export | CHIRP `.csv` / ATAK `.zip` / GPX | GPX / KML / iTAK passage export | `PASS WITH GAP` | Background GPS lock-screen verification on physical iPhone (`FBI`); `personal_tracks*` hard-blocked from peer shares |
| **`CUJ-H`** | Hiking / Backcountry | `Hiking` Activity Profile Pill (`44px`, Day) | `slope_grade` + solar + A* route planner | Primary ZIM UI (`trail_card`, `hazard_legend`, `solar_shortcut`, `cache_pill`, `oled_battery_saver`) | — | — | — | `PASS` | `viewer/dist/` = `1,477,666 B` (`22,334 B` headroom under `1.5 MB` budget) |
| **`CUJ-O`** | Off-Road / Overlanding | `Off-Road` Activity Profile Pill (`56px`, Red OLED, `e9782a4`) | MVUM + inclinometer + convoy pins | — | Primary ZIM UI (`inclinometer`, `mvum_chips`, 3-up `Convoy Pins / RF LOS / Red OLED` row, `da623d2`) | — | — | `PASS` | PR #2 31px HUD overlap, top-right zoom sliver, and bottom border clip all fixed & visually verified |
| **`CUJ-R`** | HAM / RF Field Operator | `HAM RF` Activity Profile Pill (`56px`, Red OLED) | `los-drawer` + `viewshed-drawer` + WMM25 | — | — | Primary ZIM UI (`ham-field` 2×2 row `da623d2` + `viewer/ham.html` wrapped 2-row tablist/strip `bd45218`) | — | `PASS` | PR #2 `#ham-tablist` crush & `#ham-strip` overflow fixed & visually verified |
| **`CUJ-M`** | Marine / Coastal & Offshore | `Marine` Activity Profile Pill (`56px`, Red OLED) | Bathymetry/vessel/WMM25 base support | — | — | — | Primary ZIM UI (`helm-marine` 3-up `VHF Ch 16 / Vessel Pins / Red OLED` row, `bd45218`, `da623d2`) | `PASS WITH GAP` | Marine ENC/bathymetry ZIM pack build pipeline is separate data pack work |
| **`CUJ-T`** | Tactical / SAR | `Tactical` Activity Profile Pill + PACE + CoT + iTAK | Primary ZIM UI (`mission-drawer`, PACE, 3D Airspace, Viewshed, MIL-STD-2525, `bd45218`) | — | — | EmComm relay support | Maritime SAR support | `PASS` | Static-host `/api/*` 404 console spam fixed on `file:` protocol (`bd45218`); full `map-config.json` titles preserved |

---

## 5. Outstanding Known Backlog / Hardware Gaps (For Forgejo Review)

1. **Native BLE Mesh CoT Radio (`CoreBluetooth` / Android BLE):**
   - Software framing (`TZB1` `<= 128 B` beacon), `iroh-gossip` over IP, and virtual 4-truck convoy relay/dedup/AEAD simulations are covered in `tests/test_ble_mesh_cot_simulation.py`.
   - Native iOS `CBCentralManager` / `CBPeripheralManager`, `bluetooth-central`/`bluetooth-peripheral` background modes, Android `BluetoothLeAdvertiser` / `BluetoothLeScanner`, and trailhead QR AEAD convoy key exchange remain **unimplemented (`Backlog`)** and **hardware-gated** on iOS (Simulator has no Bluetooth radio).
   - Cross-runtime `TZB1` Rust/TS wire-layout mismatch flagged in PR #2 (`private_sync_client.ts::encodeCompactBeaconFrame` vs `private_sync.rs::LiveBeacon`) was **resolved in `d64cc31`**.
2. **`CoreKiwix.xcframework` Migration (Compressed `.zim` Reading on iOS):**
   - Upstream `https://download.kiwix.org/release/libzim/libzim_xcframework-9.2.3.tar.gz` returns HTTP `404`.
   - TestFlight v1 uses `ZimIdxClusterFallbackReader` for uncompressed `.zim.idx` clusters. Reading zstd/compressed `.zim` clusters natively requires migrating to `CoreKiwix.xcframework` (`libkiwix_xcframework-14.2.1-2.tar.gz`, C++ `kiwix/` + `zim/` headers via Obj-C++/C++ interop).
3. **`FMD-V14` — Physical Off-Grid Hotspot & AWDL Verification:**
   - Live `NEHotspotConfigurationManager` Wi-Fi join prompt, Android `LocalOnlyHotspot` / `WifiNetworkSpecifier`, and 2-device off-grid AWDL `MultipeerConnectivity` transfer require physical devices.
4. **App Store / TestFlight Signing & Export Compliance (`docs/IOS_APP_STORE_AUDIT.md`):**
   - Public TestFlight/App Store submission requires re-archiving with an `Apple Distribution` certificate + App Store profile, confirming US EAR ECCN `5D992.c` self-classification for statically linked Rust crypto (`iroh`, `rustls`, `ring`, `aes-gcm`, `ed25519-dalek`), and verifying `https://nosignalmaps.com/privacy` returns HTTP `200`.

---

## 6. Phase 3 Mobile `390×844` Screenshot UX Review Log

Every Phase 3 mobile `390×844` screenshot from `@ios-shell` (iPhone Simulator) and `@zim-ui-qa` (Playwright WebKit/Chromium) was visually inspected via `read_file` against Sections 1–3.

| Surface | Viewport | Screenshot File | UX Review Verdict | Issues Sent Back & Verified Resolution |
| :--- | :--- | :--- | :--- | :--- |
| iOS App — Launch Base Map | `390×844` | `p3_sim_launch.png` | `PASS` | Clean edge-to-edge base map behind iOS status bar, Search Pill + `Hiking` Pill, 4-button rail, closed bottom dock, zero jargon |
| iOS App — `Maps` Sheet (Polygon / PACE) | `390×844` | `p3_maps_sheet.png` | `PASS` | Plain-English `Offline Maps`, `Draw Polygon` / `PACE Rings`, 2×3 layers, `Est. ~61 MB`, `Download High-Detail Map` CTA. Search placeholder truncation resolved in `e9782a4` |
| iOS App — `Share` Sheet (QR / Text / Hotspot) | `390×844` | `p3_share_sheet.png` | `PASS` | `#29` sent to `@ios-shell`: shortened placeholder to `"Search places offline…"` & restyled status banner to left-accented non-button strip → **re-verified in `e9782a4`** |
| iOS App — `Team` Sheet (Live CoT Swarm) | `390×844` | `p3_team_swarm.png` | `PASS` | Clean callsign/role check-in, 4 demo CoT pins w/ dist/brg/transport/age & `View` fly-to; `KML: 0` replaced with `Overlays: 0` in `e9782a4` |
| iOS App — Off-Road / Red-Light OLED Gloved | `390×844` | `p3_offroad_oled.png` | `PASS` | `#29` sent to `@ios-shell`: `"Search parks, trails, towns offlin"` clip fixed to `"Search places offline…"` → **re-verified in `e9782a4`**; true `#000000` OLED, zero blur, `56px` targets, PACE rings & 4 convoy pins |
| Mobile Companion Web Launch (Playwright) | `390×844` | `mobile_companion_390x844.png` | `PASS` | Map-first launch, live `"Zion"` offline gazetteer result (`Zion National Park (UT)` + `Go`), 0 overflow, 0 errors |
| Main Viewer (`openmapzim_viewer.zim`) | `390×844` | `viewer_default_390x844.png` | `PASS` | Clean header & 2-row wrapped telemetry bar (all 6 fields readable, zero clipping) |
| RidgeLine Backcountry (`ridgeline-backcountry`) | `390×844` | `viewer_ridgeline_backcountry_390x844.png` | `PASS` | `#27` zoom `+` white corner sliver fixed by hiding `.maplibregl-ctrl-top-right` when HUD visible (`da623d2`) |
| TrailRig Overland (`trailrig-overland`) | `390×844` | `viewer_trailrig_overland_390x844.png` | `PASS` | `#27` sent to `@zim-ui-qa`: zoom `+` corner sliver + clipped bottom button borders → **re-verified in `da623d2`** (3-up `Convoy Pins / RF LOS / Red OLED` row fits 100% unclipped) |
| HAM-UI Field Operator (`ham-field`) | `390×844` | `viewer_ham_field_390x844.png` | `PASS` | `#27` zoom `+` corner sliver fixed; clean 2×2 gloved `56px` row (`RF LOS`, `Sun / Shadow`, `Red OLED`, `OLED Saver`) **re-verified in `da623d2`** |
| HAM-UI Standalone (`nosignal_ui_ham.zim`) | `390×844` | `ham_ui_390x844.png` | `PASS` | Wrapped 2-row `#ham-strip` & wrapped 2-row `#ham-tablist` (`3 + 2`) with full vertical height, zero sliced labels, true `#000000` OLED |
| Helm Marine (`helm-marine`) | `390×844` | `viewer_helm_marine_390x844.png` | `PASS` | `#27` zoom `+` corner sliver fixed; `Bathymetry & Anchorage`, `Compass & WMM25`, 3-up wet-hand `56px` row (`VHF Ch 16 / Vessel Pins / Red OLED`) **re-verified in `da623d2`** |

### Non-Blocking v1.1 Polish Ideas (Out of Scope for TestFlight v1)
- Render compact callsign labels next to CoT map pins on the iOS base map at zoom `>= 10`.
- Default-collapse `#sidebar` on narrow mobile viewports (`<= 640px`) in standalone `openmapzim_viewer.zim` for even more initial map area.
- Style the native WebKit search clear (`×`) button on dark surfaces in Chromium/Playwright for higher contrast.
