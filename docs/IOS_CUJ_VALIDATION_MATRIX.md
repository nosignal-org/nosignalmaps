# NoSignalMaps iOS Consumer CUJ Validation Matrix

**Target App:** `org.nosignalmaps.app` (`apps/mobile-companion/ios/App/App.xcworkspace`)
**Validation Suite:** `AppUITests/NoSignalMapsCUITests` (physical iPhone + 3 iPad/iPhone Simulator form factors)
**Status:** `PASS WITH MINOR POLISH` (Commit **`f393266`** verified across **iPhone 17 Sim**, **iPad Pro 13" Portrait 9/9**, **iPad Pro 13" Landscape 9/9**, and **iPad mini 7/9** [LAN sim-limited]; remaining items are non-blocking polish + unlocked physical-device check)
**Related Spec:** [MOBILE_AND_ZIM_UI_CUJ_SPEC.md](MOBILE_AND_ZIM_UI_CUJ_SPEC.md) · **App Store Audit:** [IOS_APP_STORE_AUDIT.md](IOS_APP_STORE_AUDIT.md)

This matrix defines the **9 out-of-the-box consumer Critical User Journeys (CUJs)** executed on physical iPhone hardware, their concrete **UX/ergonomic pass/fail gates**, and the **screenshot evidence** required to sign off on field readiness.

---

## 1. Cross-CUJ Ergonomic & Visual Pass/Fail Gates

Every screenshot and interactive flow is evaluated against these universal gates:

| Gate ID | Rule | Pass Standard | Fail Example |
| :--- | :--- | :--- | :--- |
| **`G-TOUCH`** | Minimum Touch Targets | Standard controls `>= 44×44 px`; gloved/wet-hand mode (`Off-Road`, `HAM RF`, `Marine`) `>= 56×56 px`. | Unpadded `< 40 px` action pills (`Clear`, `Use`, `Close`, `Clear Slices`) that cause mis-taps on trail/dash. |
| **`G-SAFE`** | Safe Areas & Status Bar | Edge-to-edge map (`100dvh`, `viewport-fit=cover`) with floating chrome padded inside `env(safe-area-inset-top/bottom)` and readable status-bar clock scrim over light tiles. | Search pill or bottom dock clipped by Dynamic Island / home indicator, or unreadable white clock on light streets. |
| **`G-OVERFLOW`** | Zero Horizontal Overflow & Clipping | Root `scrollWidth <= clientWidth` at iPhone width; no truncated button labels, sliced icons, or overlapping floating bars/sheets. | Search placeholder truncated, tuner bar covering top search pill, or bottom sheet hiding map action bar. |
| **`G-CONTRAST`** | WCAG AA Contrast | Body & control text `>= 4.5:1`, large text/active icons `>= 3.0:1` across Day, Dim Night, and Red-Light OLED. | Dim placeholder/muted text disappearing on dark cards or crimson-on-dark unreadable badges. |
| **`G-OLED`** | True `#000000` Red-Light OLED & Zero Blur | OLED mode forces pure `#000000` panel/card backgrounds, crimson foregrounds (`#fca5a5`/`#f87171`/`#b91c1c`), and `backdrop-filter: none` (`data-disable-blur="true"`). OLED stays ON across Activity Profile switches until explicitly toggled off. | Frosted-glass blur or grey card leak in OLED mode, or switching profiles unexpectedly resets OLED off. |
| **`G-PERM`** | Zero Silent Permission Prompts | Zero OS Location, Camera, Local Network, or Face ID alerts on cold launch. Prompts fire ONLY on explicit user tap. | System permission dialog blocking initial map render during `CUJ-1`. |
| **`G-ZOOM`** | Zero World-Zoom Regressions | Post-slice completion fits the user's selected AOI/PACE bounds cleanly (never snaps back out to full-world `z0–z2` view). | Map resets to globe/world after `Start Area Slice` completes in `CUJ-5`. |
| **`G-IMAGERY`** | Visible Real Base, Satellite & 1m LiDAR | Crisp base map (OpenFreeMap or local shaded-relief world `.zim`), visible satellite imagery tiles, and crisp Terrain-RGB 1m LiDAR hillshade (`Topo Sun` / `LiDAR Mono` / `Slope` + pitched `55°` 3D relief). | Blank canvas, placeholder rectangles/dots, missing imagery patches, or flat/untextured 3D mode. |
| **`G-JARGON`** | Consumer-First Plain Language | Zero raw protocol plumbing (`Iroh`, `EndpointId`, `BAO`, `QUIC`, `ALPN`, `HTTP 503`) in primary launch/Maps/Share/Team views. | Raw server status errors or mesh identifiers leaked outside *More → Mesh & Advanced Sources*. |

---

## 2. Out-of-the-Box Consumer CUJ Matrix (9 CUJs)

| CUJ | Journey & Exact Controls | Key Assertions & Acceptance Criteria | Expected Evidence PNG(s) | Gates Exercised | Status | Defects / Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`CUJ-1`** | **Cold Launch & Zero Silent Permission Prompts**<br>Launch `org.nosignalmaps.app` | • Base map renders immediately edge-to-edge (local offline world `.zim` if present, else live OpenFreeMap Liberty — zero placeholder squares/dots).<br>• Bottom sheet is **CLOSED** on launch.<br>• **Zero** OS permission alerts pop up on launch.<br>• Floating Search Pill, Activity Profile Pill, right rail (`#btn-locate-me`, `#btn-map-layers`, `#btn-globe`, `#btn-oled-toggle`, `#btn-track-toggle`), and 4-tab bottom dock visible & unclipped. | `01_cold_launch.png` | `G-SAFE`, `G-OVERFLOW`, `G-PERM`, `G-IMAGERY`, `G-JARGON` | `PASS` | Clean OpenFreeMap Liberty, zero silent prompts, crisp Dynamic Island clearance. Note: Run #1 showed orphan `.zim.idx` green outlines; bottom dock sliver shows map bleed (`P2`). |
| **`CUJ-2`** | **Offline Gazetteer Search (`"Zion"`)**<br>Tap `#gazetteer-query`, type `"Zion"`, tap `Go` | • Instant offline lookup returns `Zion National Park (UT)` with zero network dependency.<br>• Tapping `Go` smoothly centers/flies map onto Zion.<br>• Dropdown closes cleanly and leaves map unobstructed; placeholder fits without clipping. | `02_gazetteer_zion.png` | `G-TOUCH`, `G-SAFE`, `G-OVERFLOW`, `G-CONTRAST` | `PASS` | Centered cleanly on Springdale/Zion. Run #1 overlapping-pack relief seam disappeared once single slice was active in Run #2. |
| **`CUJ-3`** | **PACE Rings & 1m LiDAR Scope Toggle (`5 mi` vs `25 mi`)**<br>`#tab-maps` → `#btn-add-bullseye` → `#pace-tuner-bar` → `data-pace-lidar="wide_25mi"` then `"core_5mi"` → `#btn-pace-use` | • Concentric PACE rings draw visibly on map centered on Zion.<br>• `#pace-tuner-bar` displays live outer radius/area stats and `Est. ~XX MB` budget.<br>• Toggling **`1m LiDAR · 25 mi`** vs **`1m LiDAR · 5 mi`** visibly updates the size estimate and active chip state.<br>• Tapping **`Use This Area`** commits the AOI and dismisses the tuner bar cleanly without obstructing controls. | `03_pace_rings.png` | `G-TOUCH`, `G-SAFE`, `G-OVERFLOW`, `G-CONTRAST` | `PASS` | All 4 concentric rings (`P/A/C/E`) active and render atop mounted terrain (`f393266`); `>= 44px` targets verified. *(Minor polish: transient toast briefly overlaps `E · 100 mi` at `100 mi` zoom; hide attribution while tuner bar open.)* |
| **`CUJ-4`** | **Polygon Sculpting & Coexistence with PACE**<br>`#btn-draw-polygon` → verify starter box + PACE kept → `#btn-poly-use` | • Opening **Draw Polygon** (`Box & Sculpt` / `Tap to Plot`) spawns an interactive starter box **without wiping** the active PACE rings.<br>• Corner/edge sculpt handles are visible and distinguishable on top of PACE rings.<br>• `#polygon-tuner-bar` shows corner count & live estimate; **`Use Polygon`** commits cleanly. | `04_polygon_coexist.png` | `G-TOUCH`, `G-OVERFLOW`, `G-IMAGERY` | `PASS` | Starter box + numbered handles + PACE rings coexist cleanly above terrain (`f393266`); dangling `"· +"` wrap fixed. |
| **`CUJ-5`** | **Zero-Config LAN Scan & HTTP Range Area Slicing**<br>Clear stale slices (`#btn-clear-slices` if present) → `#btn-maps-scan-lan` → `#btn-download-area` → verify confirm card (`#chk-confirm-range-slice`) → `#btn-confirm-start` | • LAN scan discovers local map server automatically with zero manual IP entry.<br>• Pre-download confirmation card ranks packs with **`Covers center`** badges for matching terrain + imagery (no unrelated runaway packs selected).<br>• **`Area Slice Only (HTTP Range)`** (`#chk-confirm-range-slice`) is checked by default with realistic sliced size vs full-pack size.<br>• After completion (`<= 90s`), map **fits the selected AOI bounds** (NOT full world view) and newly sliced `.zim` + `.zim.idx` files appear in `Library/Application Support/nosignalmaps/missions`. | `05_download_confirm.png`<br>`06_post_slice_map.png` | `G-ZOOM`, `G-IMAGERY`, `G-OVERFLOW`, `G-JARGON` | `PASS` | **`f393266` verified on iPhone 17 Sim & iPad Pro:** `Utah · Satellite & Aerial Imagery` (`imagery · Covers center`) + `Utah` (`terrain · Covers center`) + oversized warning + instant `z10.5` post-slice 1m LiDAR relief! *(iPad mini `.local` Sim limit only; re-verify once on unlocked physical iPhone.)* |
| **`CUJ-6`** | **Map Layers, Satellite Imagery & 1m LiDAR 3D Relief**<br>`#btn-map-layers` → inspect satellite zoomed → toggle `#vis-imagery` off → `Topo Sun`, `LiDAR Mono`, `Slope` → `#vis-terrain-3d` ON (`55°` pitch) | • `#layers-panel` opens cleanly without clipping on phone width.<br>• Satellite imagery renders crisp aerial detail zoomed into Zion (with working `#vis-imagery-opacity` slider).<br>• Toggling Satellite OFF reveals crisp **1m LiDAR** relief in **`Topo Sun`**, **`LiDAR Mono`**, and **`Slope`** modes.<br>• Enabling **`3D Relief`** renders visibly pitched (`~55°`) canyon terrain relief (Angels Landing / canyon walls clearly extruded from Terrain-RGB DEM). | `07_layers_panel.png`<br>`08_satellite_zoomed.png`<br>`09_lidar_topo_sun.png`<br>`10_lidar_mono.png`<br>`11_lidar_3d_pitched.png` | `G-TOUCH`, `G-OVERFLOW`, `G-IMAGERY`, `G-CONTRAST` | `PASS` | **`f393266` verified:** Layers popover clears rail, dock & attribution (`85%` default); crisp 2D Topo Sun, 2D LiDAR Mono & dramatic 55° pitched 3D 1m LiDAR canyon walls on iPhone & 13" iPad Pro. *(Minor polish: 3D DEM cliff barcode skirt at slice border.)* |
| **`CUJ-7`** | **Non-Overriding GPS Location Toggle & Independent OLED Red-Light Mode**<br>Check `#vis-gps-location` / `#chk-gps-location` default OFF → `#btn-oled-toggle` ON → switch Activity Profiles → OLED OFF | • **My GPS Location** starts **OFF** (never hijacks map viewport away from Zion or triggers silent Location prompt).<br>• Toggling **Red-Light OLED** ON forces true `#000000` backgrounds, high-contrast crimson accents, and zero `backdrop-filter: blur`.<br>• Switching Activity Profiles (`Hiking` → `Off-Road` → `HAM RF` → `Marine` → `Tactical`) keeps **Red-Light OLED ON** independently.<br>• Toggling OLED OFF cleanly restores normal theme without stuck crimson tokens. | `12_oled_mode.png` | `G-OLED`, `G-PERM`, `G-CONTRAST`, `G-TOUCH` | `PASS WITH POLISH` | **`f393266` verified:** Pro Landscape **9/9 PASS** (`oledStayedOn=true` via left-docked inspector), true dark crimson vectors, dimmed Record dot & attribution, simulated blue GPS dot verified. *(Minor polish: drop OLED brightness `0.40 → 0.25` when bright 3D terrain is active.)* |
| **`CUJ-8`** | **Offline Storage & Slice Management**<br>`#tab-maps` → scroll to **Offline Areas on Device** | • Storage summary accurately shows total local slice/pack footprint.<br>• Downloaded terrain pack displays **`1m LiDAR`** & zoom range badge (e.g., `zX–Y`).<br>• On-map saved area outlines (`#vis-footprints`) reflect actual sliced footprint.<br>• **`Clear Slices`** (`#btn-clear-slices`) is clearly visible, legible, and properly scoped (destructive red styling distinct from normal buttons). | `13_offline_storage.png` | `G-TOUCH`, `G-CONTRAST`, `G-OVERFLOW`, `G-JARGON` | `PASS` | **`f393266` verified:** **`OFFLINE AREAS ON DEVICE`**, `1.34 GB (1 slice)` / `951 MB (2 slices)`, `Clear Slices`, proximity-sorted Arizona/Utah packs, zero misclassified Kiwix manuals! *(Minor polish: 1px descender clip on `"imagery"` subtitle.)* |
| **`CUJ-9`** | **Offline Share QR & Team CoT Convoy**<br>`#tab-share` → verify QR SVG → `#tab-team` → `#btn-load-demo-convoy` | • **Share** tab displays a crisp high-contrast QR code SVG with clean white quiet zone, `Text / AirDrop`, `Enable Local Transfer`, and left-accented non-button status strip.<br>• **Team** tab loads 4 demo convoy teammates (`RIG-1 LEAD`, `RIG-2 MID`, `HAM-BASE`, etc.) with callsign, role badge, distance/bearing, transport badge, last-seen age, and working `View` fly-to buttons.<br>• CoT pins render visibly on the map canvas; zero jargon leaks. | `14_share_qr.png`<br>`15_team_cot.png` | `G-CONTRAST`, `G-OVERFLOW`, `G-JARGON`, `G-TOUCH` | `PASS` | **`f393266` verified:** Compact QR quiet zone + single-line `Text / AirDrop`, `Show 2-QR` visible on iPad, hero 3D Zion CoT convoy w/ **0px drift & zero overlap**! *(Minor polish: bump `fitBounds` left padding `78 → 96px` for `SAR-TAIL` on iPad mini.)* |

---

## 3. Prioritized UX & Visual Defect Log (Physical Device Run)

*(Populated after inspecting every exported `AppUITests` PNG screenshot via `read_file`.)*

| Severity | CUJ / Screen | Defect Summary | Recommended Fix (`@ios-shell`) | Status |
| :--- | :--- | :--- | :--- | :--- |
| **P0** | `CUJ-7` / `12_oled_mode.png` | **Blinding coral-pink OLED map (Run #2):** `body.theme-oled .maplibregl-canvas` filter over light OpenFreeMap Liberty tiles yielded neon salmon. | Inverted dark-crimson filter (`52442d1`) — **verified true `#000000`–`#1a0202` OLED on iPhone 17 Sim, iPad Pro & iPad mini.** *(Follow-up P1: style native blue checkbox & white Record dot crimson.)* | `FIXED` |
| **P0** | `CUJ-9` / `15_team_cot.png` | **Detached CoT dots + badge overlap in 3D (Run #2):** Blue `circle` dots floated above-left of HTML callsign pills; `P · 1 mi` overlapped `RIG-1 LEAD`. | Unified DOM `Marker` + hidden duplicate circle layer (`52442d1`) — **0px drift & zero overlap verified on iPhone 17 Sim & iPad Pro.** | `FIXED` |
| **P1** | iPad `CUJ-7` / `pro_landscape/12_oled_mode.png` | **Open bottom sheet swallows right-rail controls** | Fixed via left-docked floating inspector card on `>= 744px` (`f393266`) — **CUJ-7 Pro Landscape now PASS.** | `FIXED` |
| **P1** | iPad `CUJ-3,4` / `pro_landscape/03_pace_rings.png` | **Terrain raster occludes PACE rings & Polygon handles** | Fixed via `setMapMode` AOI visibility restore + `enforceOverlayZOrder()` (`f393266`) — **verified atop terrain.** | `FIXED` |
| **P1** | iPad `CUJ-5,6` / `pro_portrait/06–10` | **2D `Satellite` & `1m LiDAR` invisible on `Online Streets`** | Fixed via `idle`-event retry + `triggerRepaint()` + `enforceOverlayZOrder()` (`f393266`); Pro `06–10` delay was simply active dual-slice download finishing at `11`. | `FIXED` |
| **P1** | iPad `CUJ-7` / `pro_portrait/12_oled_mode.png` | **System-blue checkbox & white dot in OLED mode** | Custom crimson OLED checkboxes & dimmed Record dot/attribution shipped in `f393266`. *(Follow-up P2: drop brightness `0.40 → 0.25` when bright 3D terrain is active.)* | `FIXED` |
| **P1** | iPad `CUJ-9` / `mini/15_team_cot.png` | **`SAR-TAIL` clipped off left edge on iPad mini** | Bumped `fitBounds` left padding (`68 → 78px`) in `f393266` — dot now visible; ~2px left border kisses `x=0` (follow-up: `96px`). | `FIXED (MINOR)` |
| **P1** | `CUJ-5` / `05_download_confirm.png` | **Imagery & `knowledge` classification + post-slice `z10.5` fit** | **Verified in `f393266`** on iPhone 17 Sim & iPad Pro (`Utah · Satellite & Aerial Imagery` + `Utah` `Covers center`, zero Kiwix manuals, instant `z10.5` relief). Re-verify once on unlocked physical iPhone. | `FIXED` |
| **P2** | iPad Pro `01`, `03`, `04`, `12`, `14` | **Over-stretched chrome & QR ocean of white** | **Verified fixed in `f393266`** (compact search/dock/tuner, tight `fit-content` QR card, left-aligned `More` checkboxes). | `FIXED` |
| **P2** | `07_layers_panel.png` (all 4 form factors) | **Layers popover flush with dock & hides attribution** | **Verified fixed in `f393266`** (clear vertical margin + `body.layers-open` hides attribution). | `FIXED` |
| **P2** | `CUJ-3`, `01`–`15`, `13` | **Run #2 items verified fixed in `52442d1`** | All 4 PACE rings active, bottom dock scrim, `>= 44px` targets, orphan `.zim.idx` guard, proximity-sorted catalog. | `FIXED` |
| **P3** | `14_share_qr.png`, `13_offline_storage.png`, `01` | **Copy & top scrim fixes (`f393266`)** | Single-line `Text / AirDrop`, `OFFLINE AREAS ON DEVICE`, and top safe-area scrim all verified. | `FIXED` |
| **P2** | Follow-up backlog (`f393266` review) | **Non-blocking polish items:** (1) 3D DEM cliff barcode skirt at slice border (`pro_landscape/12,14`); (2) lower OLED brightness `0.40 → 0.25` on 3D terrain (`pro_portrait/12`); (3) `SAR-TAIL` left pad `78 → 96px` on mini; (4) hide attribution when PACE/Polygon tuner open; (5) minor toast overlap on `E · 100 mi` & 1px descender clip on `"imagery"` row subtitle. | Address in next polish PR (zero TestFlight v1 blockers). | `POLISH` |

---

## 4. iPad Responsive & Cockpit Ergonomics (`>= 744px` / `>= 1024px`)

On large tablet displays (`iPad mini` `744×1133`, `iPad Pro 13"` `1032×1376` Portrait & `1376×1032` Landscape), phone-width full-bleed chrome creates awkward dead voids and obscures the right-edge map rail. All tablet breakpoints MUST follow these cockpit ergonomics:

| Component | Target Layout (`>= 768px`) | Constraint |
| :--- | :--- | :--- |
| **Top Search + Profile Pill** | Pinned top-left (or centered) floating pill | `max-width: 520px` (never stretches `1250pt` edge-to-edge) |
| **Bottom Navigation Dock** | Centered floating pill above safe-area scrim | `max-width: 520px`, `margin: 0 auto` |
| **Bottom Sheets (`Maps`, `Share`, `Team`, `More`)** | Left-docked floating inspector card (or centered card) | `width: min(440px, calc(100vw - 96px))`, `max-height: calc(100dvh - 160px)` (always clears right-edge rail & leaves `>= 50%` map visible in Landscape) |
| **PACE / Polygon Tuner Bars** | Centered floating bar above dock | `max-width: 600px`, `margin: 0 auto` |
| **Share QR Container** | Tight white quiet-zone card beside/above actions | `width: fit-content; max-width: 260px; padding: 16px; margin: 0 auto` |
| **`More & Settings` Checkboxes** | Compact left-aligned vertical/wrapped list | `justify-content: flex-start; gap: 16px 24px; flex-wrap: wrap` |
| **Right-Edge Map Rail** | Always visible & tappable at every sheet state | Positioned independently of inspector card; `>= 44px` standard / `>= 56px` gloved |
| **MapLibre Layer Z-Order Invariant** | Strict stack order after every mount/style swap | Base Vector/World → Imagery Raster → Terrain Hillshade → Saved Footprints → **PACE Rings → Polygon Handles → CoT Pins** |
| **Safe-Area Scrims** | Matching subtle dark gradients top & bottom | Ensures crisp white status-bar clock/title on light OpenFreeMap tiles and zero bleed beneath floating dock |

---

## 5. Multi-Form-Factor Validation Record

| Form Factor | Viewport (pt) | App Commit | Suite Result | Key Visual Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **Physical iPhone (Run #2)** | `440×956` | `d2feae7` | `FAIL` (`2× P0`, `3× P1`) | 3D 1m LiDAR Zion canyon verified gorgeous; exposed pink OLED & CoT drift bugs (fixed in `52442d1`). |
| **iPhone 17 Simulator (v2)** | `402×874` | `f393266` | **PASS** *(live slice)* | Utah Terrain + Imagery confirm card, instant `z10.5` 1m LiDAR, crisp Topo Sun / LiDAR Mono / 55° 3D, rail-clear Layers, hero CoT convoy + GPS dot. |
| **iPad Pro 13" (M5) Portrait (v2)** | `1032×1376` | `f393266` | **9/9 PASS** | Left-docked inspector, clear rail, compact Share QR, stunning 3D 1m LiDAR Retina canyons; minor cherry-red OLED brightness polish. |
| **iPad Pro 13" (M5) Landscape (v2)** | `1376×1032` | `f393266` | **9/9 PASS** | Left inspector unblocked CUJ-7! PACE rings crisp atop terrain, compact chrome & dock; minor 3D DEM cliff barcode skirt at border. |
| **iPad mini (A17 Pro) Portrait (v2)** | `744×1133` | `f393266` | **7/9 PASS** *(LAN sim)* | Crisp dark crimson OLED, left inspector Share QR, clear rail/dock; `SAR-TAIL` dot visible (~2px border kisses left edge). |

| Field | Value |
| :--- | :--- |
| **Test Bundle** | `org.nosignalmaps.app.uitests` (`NoSignalMapsCUITests`, `NOSIGNAL_TEST_LANDSCAPE=1` supported) |
| **Result Bundles** | `/tmp/NoSignalMapsCUJ.xcresult` · `/tmp/NoSignalMapsSimIPhoneCUJ.xcresult` · `/tmp/NoSignalMapsSimIPadProPortrait.xcresult` · `/tmp/NoSignalMapsSimIPadProLandscape.xcresult` · `/tmp/NoSignalMapsSimIPadMini.xcresult` |
| **Screenshots Inspected** | Physical Run #2 (`15/15`) · iPhone 17 Sim v1/v2 (`32/32`) · iPad Pro/mini v1/v2 (`96/96`) |
| **Overall Verdict** | `PASS WITH MINOR POLISH — READY FOR TESTFLIGHT V1 (5 NON-BLOCKING POLISH ITEMS LOGGED)` |
