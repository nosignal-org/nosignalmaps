# HamZIM Bundle & HAM-UI — Product Requirements Document (PRD)

> **Status:** Draft Proposal (Public-Clean Specification)
> **Domain:** Amateur Radio / EmComm / RF Field Mapping (`layerKind: "ham"`)
> **Target Runtime:** Air-Gapped Web Viewer, Kiwix WebView, OpenMapZIM Mobile Companion (iOS/Android), ATAK/iTAK Handoff

---

## 1. Executive Summary & Vision

Amateur radio operators working portable activations (**POTA**, **SOTA**), **EmComm / ARES / AUXCOMM**, **VHF/UHF roving**, **AREDN / Meshtastic** mesh deployment, **ARDF foxhunting**, and **HF DX / satellite / EME** face the same systemic gap: existing mapping apps either stop working without cellular coverage, ignore real-world terrain/RF physics, or scatter critical tools across four to six disconnected apps.

This PRD defines two decoupled, composable deliverables built on top of TerraZIM's existing 1 m bare-earth LiDAR tiles, Web Worker viewshed/Fresnel engine, WMM2025 geomagnetic evaluator, and solar ephemeris module:

1. **HamZIM Data Bundle (`layerKind: "ham"`):** Modular, legally redistributable, volatility-tiered open-data packs (`ham_live_<region>.zim`, `ham_callsigns_us.zim`, `ham_static_<region>.zim`, optional `rf_clutter_<region>.zim`, plus a companion signed `ham_db.sqlite` and tiny `.hamdelta.json.gz` incremental feed for mobile clients). Zero satellite imagery or elevation raster duplication—HamZIM layers cleanly over immutable regional TerraZIM, StreetZIM, Trails, Public Lands/Boundaries, and Global Basemap archives.
2. **HAM-UI (`openmapzim.ui-profile.v1` + `openmapzim_ui_ham.zim`):** A dedicated, radio-operator-first user interface delivered both as a **zero-code declarative UI profile** (100% App-Store safe) and as a **standalone `< 2.0 MB` community web UI `.zim` pack** featuring a Red-Light OLED night mode, gloved touch targets, a live RF telemetry strip, and a five-tab RF workbench.

---

## 2. Non-Negotiable Invariants

All HamZIM data pipelines and HAM-UI implementations MUST satisfy these invariants:

1. **100% Air-Gapped Field Operation:** Zero external HTTP calls, zero CDN scripts, zero telemetry beacons, and zero online font/tile fetches (`external_requests == []` under offline verification). Every map, lookup, RF calculation, and export runs locally.
2. **Lean Bundle Budget:** The base offline map viewer (`viewer/dist/`) remains unaffected (`< 1.5 MB`). The standalone `openmapzim_ui_ham.zim` web UI pack MUST stay strictly **`< 2.0 MB`** uncompressed web payload (`< 1.5 MB` typical). No multi-MB 3D/GIS frameworks (e.g., Cesium) or proprietary runtime engines.
3. **Open-Data Licensing & Legal Redistributability:** Every record bundled in published HamZIM archives or SQLite snapshots MUST come from public-domain, CC0/CC-BY, or explicitly open-redistributable community feeds. **Proprietary/TOS-restricted databases (specifically RepeaterBook) are explicitly excluded from redistribution**; users may locally import their own exported CHIRP/RepeaterBook CSV files via client-side drag-and-drop without any data leaving their device.
4. **Night-Vision / Red-Light OLED Discipline:** Support a true `#000000` OLED black mode with blue-light-free crimson typography and borders, disabling `backdrop-filter: blur(...)` in OLED/battery-saver mode to preserve battery packs and dark-adapted vision during overnight EmComm nets and Field Day.
5. **Accessibility & Field Ergonomics:** Enforce WCAG AA contrast (`>= 4.5:1` body text, `>= 3:1` UI chrome), minimum **`44 × 44 px`** touch targets in standard handheld mode, and **`>= 56 × 56 px`** touch targets in gloved/vehicle field mode, with thumb-reachable bottom-sheet/rail primary controls.
6. **Immutable Base Maps:** Base terrain (`terrazim_*.zim`), street, trail, boundary, and imagery archives are never mutated or repacked to ship ham data updates.

---

## 3. Target Personas & Core Pain Points Solved

| Persona | Primary Field Pain Point | How HamZIM + HAM-UI Solves It |
| :--- | :--- | :--- |
| **SOTA & POTA Activator** | POTA publishes point pins rather than official park boundaries; SOTA requires staying within **25 vertical meters** of the true summit, which 2D/30 m maps approximate poorly. | Cross-links POTA IDs to open public-land polygons (`BLM SMA` / `USGS PAD-US`), and flood-fills an on-the-fly **1 m LiDAR 25 m Activation Zone** polygon around any peak directly from cached tiles. |
| **EmComm / ARES / AUXCOMM Operator** | Cell-dependent repeater directories, Winlink lists, and online viewshed tools fail during disasters; teams lack a single offline pane to site temporary relays. | Bundles offline HearHam/OSM repeaters, Winlink RMS gateways, NOAA NWR transmitters, and FCC ASR towers; provides 1-tap **Reachable from Here** Fresnel/LOS ranking, **Dual-Site Relay Bridge** ridge siting, and ATAK/iTAK/CHIRP export. |
| **VHF/UHF Rover & Contester** | No offline topo map displays 6-digit Maidenhead subsquare borders, 4-corner intersections, counties, and ARRL/RAC sections without GPS jitter confusion. | Renders procedural 2/4/6/8-char Maidenhead grid lines, a live **distance-to-nearest-edge / 4-corner HUD**, county & ARRL/RAC section boundaries, and WMM2025 True + Magnetic headings. |
| **AREDN / Meshtastic / Microwave Link Planner** | Bare-earth optical LOS misses Fresnel obstruction, knife-edge diffraction over sharp ridges, link fade margin, and forest/urban foliage attenuation. | Expands path analysis & 360° viewsheds across ham/ISM/microwave bands (`50 MHz` to `10.368 GHz`), computes **ITU-R P.526 knife-edge diffraction** + link budget fade margin, and supports optional `NLCD` foliage/urban clutter. |
| **ARDF / Foxhunter & Jammer Tracker** | Plotting true vs. magnetic bearings offline without cell data—and filtering canyon/ridge multipath reflections—is error-prone in existing apps. | Plots WMM2025-corrected bearing rays with adjustable beamwidth wedges, computes a weighted intersection hotspot, and optionally masks terrain-blocked false bearings against the 1 m viewshed. |
| **HF DXer / Satellite / EME Operator** | Building local 360° horizon masks for **Gpredict / SatPC32 / SkyRoof** or 5° radial `.PRO` terrain profiles for **N6BV HFTA / OpenHFTA** requires legacy Windows/MicroDEM pipelines. | Exports 1-click **360° Polar Horizon Masks** (`Gpredict`, `SatPC32`, `SkyRoof`, CSV) and **HFTA `.PRO`** radials directly from cached 1 m LiDAR, paired with a live **Solar Greyline Terminator** and FCC M3 ground conductivity layer. |

---

## 4. Functional Requirements

### FR-1: Pluggable HAM-UI Profile & Standalone Web UI Pack
- **Declarative Profile (`openmapzim.ui-profile.v1`):** Zero-code JSON/CSS configuration defining the radio-operator HUD strip (live 6/8-char grid square, elevation MSL, magnetic declination, nearest edge distance, active RF band), tool toggles, touch-target tier (`44 px` / `56 px`), and OLED Red-Light palette. Shareable via QR or mesh in a few KB and 100% Apple App Store Guideline 2.5.2 compliant.
- **Standalone Web UI Archive (`openmapzim_ui_ham.zim`, `< 2.0 MB`):** Full MapLibre/HTML/TS experience targeting the same `CatalogComposer` + same-origin `/api/catalog.json` / `/catalog/v2/entries` discovery contract, exposing a dedicated **5-tab RF Workbench**: *(1) RF Path & Relay, (2) Horizon & HF, (3) Grids & Parks, (4) Stations & Lookup, (5) Foxhunt & I/O*. Unrestricted on Web, Kiwix, desktop, and Android; loadable on iOS strictly as a user-opened `.zim` document (never as a downloadable plugin store).

### FR-2: Maidenhead Grid Overlay & Rover Proximity HUD
- Render crisp, viewport-culled procedural grid lines and centered labels for **2-char Field**, **4-char Grid**, **6-char Subsquare**, and **8-char Extended Subsquare** (auto-scaled by zoom or manually pinned).
- Display live cursor/GPS coordinates as **Lat/Lon + MGRS + 8/10-char Maidenhead** (extending the existing WGS84/MGRS/WMM2025 utility).
- Compute and display real-time **meters/km to the N/S/E/W boundaries** and nearest **4-corner grid intersection** with a configurable hysteresis warning band (e.g., `±50 m`) to alert rovers to GPS boundary jitter.

### FR-3: Multi-Band RF Path Analysis, Diffraction, Link Budget & Dual-Site Relay
- Support preset bands: **6 m (50 MHz)**, **2 m (146 MHz)**, **NOAA NWR (162.5 MHz)**, **1.25 m (222 MHz)**, **70 cm (440 MHz)**, **33 cm / LoRa (915 MHz)**, **23 cm (1296 MHz)**, **AREDN 2.4 / 3.4 / 5.8 GHz**, **3 cm (10.368 GHz)**, and custom frequency (`30–24000 MHz`).
- Configurable atmospheric refractivity $k$-factor (default $k = 4/3$, $R_{\text{eff}} = 8{,}495\text{ km}$; selectable flat/standard/ducting presets).
- Compute **Free-Space Path Loss (FSPL)**, **60% 1st-Fresnel clearance %, ITU-R P.526 single knife-edge and Epstein-Peterson multi-ridge diffraction loss (dB)**, optional **ITU-R P.833 clutter loss (dB)** when `rf_clutter_*.zim` is mounted, and **TX/RX Link Budget** (TX power dBm/W, feedline loss, antenna gains dBi, RX sensitivity dBm -> received signal strength & **fade margin dB**).
- **Dual-Site Relay / Repeater Siting ("Bridge A ↔ B"):** Intersect two Web Worker viewshed bitmaps (Observer A and Observer B, each with independent AGL height and band) to highlight **mutual-visibility ridge zones** where a single relay, digipeater, or AREDN/Meshtastic node sees both endpoints.

### FR-4: 360° Polar Horizon Mask & External Tracker Exporters
- Reuse the radial ray-marching sweep (`360°–720°` azimuths) to record the maximum terrain elevation angle `(azDeg, elevDeg, distM)` per azimuth around a placed station pin + antenna height AGL.
- Display an interactive SVG **Polar Horizon Chart** (azimuth `0–359°`, elevation `0–45°+`, minimum clearing angle readout, shaded blocked sectors).
- Provide 1-click offline downloads for:
  - **N6BV HFTA / OpenHFTA `.PRO`** radial terrain profiles (5° increments, 72 radials or single selected azimuth, distance/elevation formatted strictly to spec).
  - **Gpredict / SatPC32 / SkyRoof** local horizon obstruction mask tables.
  - **Generic CSV / JSON** horizon export.

### FR-5: Great-Circle Beam Heading & Live Greyline Terminator
- Draw **Short Path** and **Long Path** great-circle geodesic arcs between QTH and target coordinates/grid square/callsign.
- Display geodesic distance (`km` / `mi` / `nm`), **True bearing**, and **WMM2025 Magnetic bearing** (Short & Long Path) for accurate portable Yagi/beam aiming.
- Render a live/time-scrubbable **Solar Terminator / Greyline** band (civil/nautical/astronomical twilight edges) reusing the existing solar ephemeris module, with a **Now** button and UTC date/time scrubber.

### FR-6: Terrain-Masked ARDF / Foxhunting RDF Triangulation
- Allow operators to drop multiple observer bearings (from GPS or map click) specifying **azimuth**, **True vs. Magnetic** reference (auto-normalized via WMM2025), **±beamwidth wedge** (default `±5°`), and **confidence weight**.
- Compute and render an offline **angular-likelihood intersection heatmap** + centroid estimate with error ellipse.
- **Terrain-Mask Toggle:** Multiply likelihood scores by the observer's cached 1 m terrain viewshed so canyon/ridge-blocked line-of-sight rays can be flagged as likely multipath reflections (toggleable for diffraction hunts).
- Export foxhunt bearings and estimated target pins as **KML / GPX / GeoJSON**.

### FR-7: On-the-Fly SOTA 25 m Activation Zone & POTA Boundary Cross-Link
- Clicking any summit pin (or arbitrary map peak) executes a bounded 2D flood-fill across cached 1 m LiDAR `Float32Array` elevation tiles where `elev >= peakElev - 25.0 m` and renders the resulting **Activation Zone polygon** (`marching squares`) alongside area and lowest boundary contour.
- Cross-link **POTA** park references (`all_parks_ext.csv`) to open federal/state protected-area polygons (`BLM SMA` / `USGS PAD-US`) so activators can verify offline whether their station sits inside legal park boundaries. Where no matching polygon exists, clearly badge the pin as `Point-Only (Verify Locally)` to prevent false confidence.

### FR-8: Volatility-Tiered `HamZIM` Packs & "Reachable from Here" Ranking
- Ship HamZIM data strictly as modular, volatility-tiered archives (`ham_live`, `ham_callsigns_us`, `ham_static`, optional `rf_clutter`) so frequent updates never rewrite gigabytes or static quarterly layers.
- Include offline **US Callsign Lookup** (FCC ULS active amateur records: callsign, name, license class, city/state/ZIP, Maidenhead grid approximation, club indicator) working identically via prefix-sharded `.zim` JSON lookups (Kiwix/Web) or SQLite `FTS5` (mobile companion).
- Provide a **"Reachable from Here"** analyzer: given an observer location + height AGL + band/filter (Analog FM, DMR, D-STAR, C4FM, Winlink VARA FM/Packet, NOAA NWR), automatically evaluate cached terrain LOS + 60% 1st Fresnel against nearby stations within configurable radius (e.g., `10–150 km`) and return a sorted reachability table with distance, True/Mag bearing, offset/tone, and `CLEAR / DIFFRACTION / BLOCKED` status.

### FR-9: Client-Side BYO Import & Field Export
- **CHIRP CSV & Personal RepeaterBook CSV Importer:** Drag-and-drop / file-picker parser running 100% locally in browser/device storage (IndexedDB on web, local SQLite overlay table on mobile). Merges imported channels into the map and "Reachable from Here" ranking, tagged `Source: Local BYO` and **excluded from any outbound sync or public pack**.
- **Exports:** Filtered reachable repeaters -> **CHIRP-compatible CSV** (ready to flash into handheld radios in the field), stations/tracks/viewsheds/foxhunt -> **KML/KMZ/GPX/GeoJSON**, and tactical packages -> **ATAK/iTAK `.zip` Data Packages** (`.mbtiles` + `.kml`).

### FR-10: Automated Batch Update Pipeline, Signed Deltas & Mobile Storage Parity
- **Automated Batch Updates:** Support an automated, zero-GPU scheduled batch runner producing weekly rebuilt volatile packs (`ham_live`, `ham_callsigns_us`, `ham_db.sqlite`), quarterly static packs (`ham_static`), and optional daily/weekly **signed delta patches (`.hamdelta.json.gz`, `< 150 KB`)**—with automated pre-publish sanity gates (row-count drop guard, schema validation, coordinate bounds check, Ed25519 signature).
- **Non-ZIM Mobile Parity:** Because `.zim` archives are read-only and optimized for static document trees rather than mutable spatial/FTS queries, the **iOS/Android Mobile Companion** MUST support running the HamZIM tabular dataset **outside `.zim`** in a native **SQLite (`R*Tree` + `FTS5`)** database (`ham_db.sqlite`) patched incrementally via `.hamdelta.json.gz`, while keeping the **exact same HAM-UI** talking to a unified `/api/ham/*` contract (served over `127.0.0.1` loopback on mobile and adapted to static prefix-sharded `.zim` fetches on pure Kiwix/Web).

---

## 5. Explicit Non-Goals (v1)

1. **No Embedded HF Ionospheric / NVIS Skywave Engine:** Full VOACAP / ITURHFProp prediction depends on live solar flux (`SFI`), sunspot number (`SSN`), and geomagnetic indices (`Kp`/`foF2`) rather than bare-earth terrain. TerraZIM stays focused on terrain/local horizon geometry and exports `.PRO` / horizon masks for external HF/satellite software.
2. **No Proprietary Repeater Database Redistribution:** RepeaterBook bulk exports are never scraped, mirrored, or redistributed in public HamZIM archives or delta feeds.
3. **No Internet-Dependent Spotting Network:** Live POTA/SOTA internet spotting clusters and PSK Reporter feeds are excluded from the air-gapped viewer core.
4. **No Full TDOA Hyperbolic Multilateration Backend:** TDOA requires nanosecond-synchronized distributed SDR IQ capture outside the scope of a standalone field map; v1 covers angular RDF triangulation and manual waypoint import.
5. **No Native Hardware Radio Control (CAT/PTT):** CHIRP CSV import/export bridges radio programming; direct serial/USB rig control is deferred.

---

## 6. Phased Delivery Roadmap & Objective Acceptance Criteria

| Phase | Scope | Exit Criteria |
| :--- | :--- | :--- |
| **H1 — Zero-Data RF & HAM-UI Core** | `maidenhead.ts`, expanded `rf_physics.ts` (bands, knife-edge diffraction, link budget, dual-site relay), `horizon_mask.ts` (`.PRO`/Gpredict/SatPC32/SkyRoof), `great_circle_greyline.ts`, `rdf_foxhunt.ts`, `sota_az.ts`, `ham-field` `openmapzim.ui-profile.v1`, and `openmapzim_ui_ham.zim` (`< 2.0 MB`). | `tsc --noEmit` clean; `openmapzim_ui_ham.zim < 2.0 MB`; offline Playwright `external_requests == []`; Red-Light OLED & `44/56 px` touch-target checks pass; diffraction & HFTA `.PRO` unit tests match reference fixtures within `±0.5 dB` / `±0.1°`. |
| **H2 — Open-Data `HamZIM` Builders & BYO Importer** | Python builders for `ham_live`, `ham_callsigns_us` (prefix-sharded), and `ham_static`; client-side CHIRP/personal CSV importer + CHIRP CSV exporter; "Reachable from Here" LOS ranking; POTA ↔ public-lands cross-link. | Offline pytest builder validation; zero RepeaterBook/proprietary data in output manifests; FCC ULS callsign prefix lookup `< 5 ms` locally; CHIRP CSV round-trip passes. |
| **H3 — Automated Batch Runner & Delta Pipeline** | Daily/weekly/quarterly container/CI batch runner, automated sanity gates (`> 15%` drop abort), Ed25519 manifest/delta signing, `.hamdelta.json.gz` generator, and `ham_db.sqlite` (`R*Tree` + `FTS5`) artifact builder. | Dry-run batch completes in `< 5 min` on CPU-only runner; simulated bad upstream feed aborts cleanly without publishing; delta patch applies identically to `ham_db.sqlite` snapshot (`row-for-row` match). |
| **H4 — iOS / Android Non-ZIM SQLite Parity & Background Sync** | Native `libsqlite3` / Android SQLite loader over `127.0.0.1` `/api/ham/*` loopback, incremental `.hamdelta.json.gz` applier, Wi-Fi/off-peak `BGAppRefreshTask` / `WorkManager` sync, read-write BYO CHIRP overlay, and Share Sheet handoff to iTAK/ATAK. | Cold-start query `< 5 ms` over 800k+ ULS records; peak WebView + SQLite RAM overhead `< 40 MB` added; Airplane Mode test passes 100%; Apple Guideline 2.5.2 compliance check passes. |
| **H5 — Optional RF Clutter Layer** | Regional `rf_clutter_<region>.zim` (`NLCD` / `ESA WorldCover` 4-bit tiles) + `ITU-R P.833` foliage/urban clutter attenuation toggle in `rf_physics.ts`. | Opt-in toggle adds repeatable dB attenuation delta on forested test paths with zero impact when clutter pack is absent. |
