# HamZIM Bundle & HAM-UI — Technical Specification

> **Status:** Draft Proposal (Public-Clean Technical Spec)
> **Brand Alignment:** Canonical naming (`NoSignalMaps`, `NoSignalMesh`, `nosignal_ui_ham.zim`) and legacy aliases (`openmapzim_ui_ham.zim`) are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).
> **Companion PRD:** [`HAMZIM_PRD.md`](HAMZIM_PRD.md)
> **Schema Versions:** `openmapzim.ui-profile.v1` · `openmapzim.ham-config.v1` · `openmapzim.ham-delta.v1`

---

## 1. System Architecture Overview

HamZIM cleanly separates **immutable high-volume terrain/imagery archives** from **frequently updated tabular/vector ham datasets**, and decouples **data packaging** from **client storage engines** so pure-ZIM web/Kiwix clients and native iOS/Android devices run the exact same **HAM-UI** code.

```mermaid
flowchart TD
    subgraph Sources["Upstream Open / Public-Domain Feeds"]
        W["Winlink RMS + AllStarLink + BrandMeister"]
        H["HearHam + OSM Repeaters"]
        M["Meshtastic MQTT + AREDN + MeshCore"]
        SAT["CelesTrak amateur.txt + SatNOGS DB"]
        P["POTA + WWFF + ARLHS / IOTA"]
        N["NOAA NWR + FCC ASR + Broadcast RFI/NRQZ"]
        HIF["DHS HIFLD (EOC/Hospitals/Fire/Shelters)"]
        U["FCC ULS + ISED Canada Callsigns"]
        S["SOTA + NCDXF/VHF Beacons"]
        B["US Census / ARRL / CQ / ITU / M3 / Aurora"]
        C["Optional: NLCD / WorldCover Clutter"]
    end

    subgraph Runner["Automated Batch Builder (CPU-Only, $0 GPU)"]
        ING["Ingest + Normalize + Sanity Gates\n(abort on >15% row drop / bad coords)"]
        SIGN["Ed25519 Signer\n(catalog + deltas + manifests)"]
        ING --> ZB["ZIM Builders\nham_live / ham_callsigns_na / ham_static"]
        ING --> DB["SQLite Builder\nham_db.sqlite (R*Tree + FTS5)"]
        ING --> DL["Delta Differ\n.hamdelta.json.gz (<150 KB)"]
        ZB --> SIGN
        DB --> SIGN
        DL --> SIGN
    end

    Sources --> ING

    subgraph Dist["Distribution Plane (Immutable Content-Addressed)"]
        IROH["Iroh + BLAKE3 (16 KiB BAO)\n+ Mesh Mirrors"]
        OBJ["Archive.org / Object Storage\n(HTTP 206 Range + Direct HTTPS)"]
    end

    SIGN --> IROH
    SIGN --> OBJ

    subgraph Clients["Dual Client Runtime (Identical HAM-UI Code)"]
        WEB["Web / Kiwix / Desktop\nPure .zim (prefix-sharded JSON\n+ vector GeoJSON/MVT)"]
        MOB["iOS / Android Mobile Companion\n127.0.0.1 Loopback API (/api/ham/*)\nNative SQLite3 + .hamdelta.json.gz\n+ Immutable TerraZIM .zim Tiles"]
        TAK["ATAK / iTAK / Radios\n.mbtiles / .kml / .gpx / CHIRP CSV\n/ HFTA .PRO / Gpredict Mask"]
    end

    IROH --> WEB
    OBJ --> MOB
    MOB --> TAK
    WEB --> TAK
```

---

## 2. HAM-UI & `CatalogComposer` Integration

### 2.1 Layer Classification Extension
Extend `CatalogLayerKind` in [`viewer/src/tools/catalog_composer.ts`](../viewer/src/tools/catalog_composer.ts) to classify HamZIM and companion boundary/clutter overlays alongside existing kinds:

```ts
export type CatalogLayerKind =
  | 'basemap'
  | 'terrazim'
  | 'streetzim'
  | 'trails'
  | 'imagery'
  | 'marinezim'
  | 'boundaries' // BLM SMA / USGS PAD-US / open cadastral / admin & maritime
  | 'ham'        // ham_live, ham_callsigns_na, ham_static
  | 'rf_clutter' // optional 4-bit foliage/urban attenuation raster tiles
  | 'viewer';
```

- `classifyLayerKind()` recognizes `schema` prefixes `ham-config`, `boundaries-config`, and `rf-clutter-config`.
- Layer z-order stack (bottom → top): `bg-dark` → `basemap` → `terrazim` (relief/DEM) → `imagery` → `marinezim` → `rf_clutter` (semi-transparent toggle) → `boundaries` (public lands, counties, ARRL sections) → `trails` → `streetzim` → `ham` (stations, grids, greyline, viewshed, RDF wedges, SOTA AZ) → user tracks.

### 2.2 Declarative Profile Schema (`openmapzim.ui-profile.v1`)
The zero-code profile is App-Store safe (pure JSON + CSS custom properties, ~3–6 KB, shareable via QR or mesh):

```json
{
  "schema": "openmapzim.ui-profile.v1",
  "id": "ham-field",
  "title": "HAM-UI Field Operator",
  "touchTargetMinPx": 44,
  "glovedTouchTargetMinPx": 56,
  "defaultTheme": "night-oled",
  "themes": {
    "night-oled": {
      "bg": "#000000",
      "surface": "#0a0202",
      "border": "#4a1212",
      "textPrimary": "#ff4d4d",
      "textMuted": "#b83232",
      "accent": "#ff2e2e",
      "backdropBlur": "none"
    },
    "day": {
      "bg": "#0d131a",
      "surface": "#121a24",
      "border": "#263547",
      "textPrimary": "#f0f4f8",
      "textMuted": "#9fb1c4",
      "accent": "#22c55e",
      "backdropBlur": "blur(8px)"
    }
  },
  "hudStrip": [
    "maidenhead-8",
    "elevation-msl",
    "mag-declination",
    "grid-edge-distance",
    "active-rf-band"
  ],
  "enabledLayers": ["basemap", "terrazim", "boundaries", "trails", "ham"],
  "enabledTools": [
    "maidenhead-grid",
    "rf-path-diffraction",
    "dual-site-relay",
    "horizon-mask-export",
    "great-circle-greyline",
    "rdf-foxhunt",
    "sota-az-25m",
    "reachable-stations",
    "callsign-lookup",
    "chirp-io"
  ],
  "defaultBandMhz": 146.0
}
```

### 2.3 Standalone `openmapzim_ui_ham.zim` (`< 2.0 MB`)
- Packaged via the same `--data-only`-aware UI build pattern as `openmapzim_viewer.zim`, reusing MapLibre GL and TerraZIM's protocol adapter (`terrain_relief_proto.ts`) without duplicating map data.
- **Hard size budget:** Total uncompressed web bundle `< 2.0 MB` (target `~1.3–1.6 MB`), verified in CI.
- **Layout:** Top RF telemetry strip (`40 px` compact / `48 px` gloved) + collapsible thumb-reachable bottom sheet (mobile) or docked left rail (desktop) with **5 tabs**:
  1. **RF Path & Relay:** Band picker, TX/RX AGL & link budget, Fresnel + knife-edge diffraction profile SVG, Dual-Site Relay A↔B ridge overlap.
  2. **Horizon & HF:** 360° SVG polar horizon mask, HFTA `.PRO` / Gpredict / SatPC32 / SkyRoof export buttons, Greyline scrubber, FCC M3 conductivity toggle.
  3. **Grids & Parks:** Maidenhead 2/4/6/8-char toggle, edge/4-corner rover distance readout, SOTA 25 m Activation Zone flood-fill, POTA ↔ public-lands badge.
  4. **Stations & Lookup:** "Reachable from Here" LOS-ranked table (repeaters, Winlink RMS, NOAA NWR, BYO CHIRP), offline FCC ULS callsign search box, FCC ASR tower inspect.
  5. **Foxhunt & I/O:** Bearing entry (True/Mag), beamwidth wedge, terrain-mask toggle, intersection hotspot, CHIRP CSV import/export, KML/GPX/ATAK `.zip` export.
- **Apple App Store Guideline 2.5.2 Compliance:** Inside the iOS Mobile Companion, the declarative `openmapzim.ui-profile.v1` JSON ships built-in (zero downloaded executable code). Standalone `openmapzim_ui_ham.zim` is loaded solely as a user-opened local `.zim` document (like a document in Kiwix iOS), never fetched from an in-app code/plugin marketplace.

---

## 3. RF Physics & Geodesy Modules (`viewer/src/tools/ham/`)

All modules run 100% offline with zero external dependencies and extend TerraZIM's existing primitives:
- [`viewer/src/protocol/terrain_relief_proto.ts`](../viewer/src/protocol/terrain_relief_proto.ts) (`sampleElevationAndSlope`, `collectElevationPatchForBounds`)
- [`viewer/src/tools/los_profile.ts`](../viewer/src/tools/los_profile.ts) (baseline Fresnel profile)
- [`viewer/src/tools/viewshed_core.ts`](../viewer/src/tools/viewshed_core.ts) (Web Worker 360°–720° radial ray-march)
- [`viewer/src/tools/mgrs_wmm.ts`](../viewer/src/tools/mgrs_wmm.ts) (WGS84/MGRS & WMM2025 declination)
- [`viewer/src/tools/solar.ts`](../viewer/src/tools/solar.ts) (solar azimuth/elevation/twilight)

### 3.1 `maidenhead.ts`
- Pure WGS84 encoder/decoder supporting **2, 4, 6, 8, and 10-character** Maidenhead locators:
  - Field (2 chars): `20° lon × 10° lat` (`A–R`)
  - Square (4 chars): `2° lon × 1° lat` (`0–9`)
  - Subsquare (6 chars): `5' lon × 2.5' lat` (`a–x`)
  - Extended (8 chars): `30" lon × 15" lat` (`0–9`)
  - Deep (10 chars): `1.25" lon × 0.625" lat` (`a–x`)
- `generateViewportGrid(bounds, level)` emits GeoJSON `LineString` + label `Point` features, capped at `<= 400` visible lines per frame for 60 fps panning.
- `distanceToEdgesAndCorner(lat, lon, level)` returns `{ northM, southM, eastM, westM, nearestCorner: [lon, lat], nearestCornerM, hysteresisWarn }` using WGS84 meridional/parallel arc lengths.

### 3.2 `rf_physics.ts`
- **Band Presets (`MHz`):** `50.1` (6m), `146.0` (2m), `162.5` (NOAA NWR), `222.0` (1.25m), `440.0` (70cm), `915.0` (33cm/LoRa), `1296.0` (23cm), `2412.0` (AREDN 2.4G), `3400.0` (AREDN 3.4G), `5800.0` (AREDN 5.8G), `10368.0` (3cm), plus custom `30–24000 MHz`.
- **Earth Curvature Bulge:** Configurable $k$-factor (default $k = 4/3$, $R_{\text{eff}} = k \cdot 6{,}371{,}000\text{ m} = 8{,}494{,}667\text{ m}$):
  $$h_{\text{bulge}}(d_1, d_2) = \frac{d_1 d_2}{2 R_{\text{eff}}}$$
- **First Fresnel Radius ($F_1$):** With wavelength $\lambda = c / f_{\text{Hz}}$:
  $$F_1(d_1, d_2) = \sqrt{\frac{\lambda d_1 d_2}{d_1 + d_2}}$$
- **Free-Space Path Loss (FSPL, dB):** With $d$ in km and $f$ in MHz:
  $$L_{\text{FSPL}} = 32.44 + 20\log_{10}(d_{\text{km}}) + 20\log_{10}(f_{\text{MHz}})$$
- **ITU-R P.526 Single Knife-Edge Diffraction:**
  - Fresnel-Kirchhoff diffraction parameter $v = h \sqrt{\frac{2(d_1 + d_2)}{\lambda d_1 d_2}}$ where $h > 0$ when terrain pierces the LOS chord (positive obstruction) and $h < 0$ when clear.
  - For $v > -0.78$:
    $$J(v) = 6.9 + 20\log_{10}\!\left(\sqrt{(v - 0.1)^2 + 1} + v - 0.1\right)\;\text{dB}$$
  - For $v \le -0.78$: $J(v) = 0\text{ dB}$.
- **Multi-Ridge Paths (Epstein-Peterson):** Iteratively pick the dominant obstructing peak $(v_{\max})$, recursively split the path into left/right sub-paths when secondary ridges also exceed $v > -0.78$, and sum edge diffraction losses (capped to prevent runaway noise on dense 1 m DEMs; minimum ridge separation `50 m`).
- **Optional Clutter Loss (ITU-R P.833):** When `rf_clutter_*.zim` is mounted, sample foliage/urban class along non-free-space segments and add frequency- and depth-dependent attenuation (capped by over-canopy diffraction ceiling).
- **Link Budget & Margin:**
  $$P_{\text{rx}} = P_{\text{tx}} - L_{\text{coax,tx}} + G_{\text{tx}} - \left(L_{\text{FSPL}} + L_{\text{diff}} + L_{\text{clutter}}\right) + G_{\text{rx}} - L_{\text{coax,rx}}$$
  $$\text{Margin} = P_{\text{rx}} - S_{\text{rx}}$$
- **Dual-Site Relay Intersection (Web Worker):** Runs `computeViewshedBitmap()` for Site A and Site B over the shared bounding box grid, then computes bitwise visibility `vis(x, y) = visA(x, y) && visB(x, y)` into an amber/cyan draped `ImageData` overlay highlighting mutual-visibility relay ridges.

### 3.3 `horizon_mask.ts`
Reuses `viewshed_core.ts`'s polar sweep (`azCount = 360` or `720`) to output:
```ts
export interface HorizonSample {
  azDeg: number;   // 0..359 (true north)
  elevDeg: number; // max terrain angle above local horizontal (4/3 Earth adjusted)
  distM: number;   // distance to limiting ridge
  peakElevM: number;
}
```
Exporters & Built-In Offline Calculators:
- **N6BV HFTA / OpenHFTA `.PRO`:** Emits ASCII distance/elevation radial pairs (`feet` or `meters` flag; 5° increments = 72 radials, plus single-azimuth `.PRO` export with `0 ft` origin anchored at `obsElevM + obsHeightM`).
- **Gpredict (`.hrz` / JSON)** & **SatPC32 / SkyRoof:** `(azDeg, elevDeg)` CSV/space-delimited obstruction tables resampled cleanly to `1°` or `5°` steps.
- **Offline Terrain-Clipped SGP4 Satellite Pass Predictor (`~15 KB`):** Propagates bundled **CelesTrak `amateur.txt`** TLEs against **SatNOGS DB** (`CC-BY-SA`) transponder metadata and clips AOS / MAX / LOS transitions to the linearly interpolated clearing elevation from `HorizonSample[]` (rather than a flat `0°` mask), computing real-time uplink/downlink Doppler shift with zero network access (valid 1–2 weeks per sync).
- **NCDXF/IARU 10-Second UTC Beacon Clock:** Pure deterministic schedule table for all 18 global HF beacons (`14.100`, `18.110`, `21.150`, `24.930`, `28.200 MHz`) computing the currently transmitting station from UTC seconds modulo `180 s`, rendered with Great-Circle arc and Greyline overlay.

### 3.4 `great_circle_greyline.ts`
- Uses spherical law of cosines / Vincenty-style formulas for geodesic distance, initial True Short-Path azimuth $\theta_{\text{SP}}$, Long-Path azimuth $(\theta_{\text{SP}} + 180^\circ) \bmod 360^\circ$, and `64`-vertex great-circle polyline generation (splitting cleanly at the ±180° antimeridian).
- Applies local `WMM2025` magnetic declination (`mgrs_wmm.ts`) to compute **Magnetic Heading** $= (\theta_{\text{True}} - \delta_{\text{mag}} + 360^\circ) \bmod 360^\circ$ (east declination positive convention verified in unit tests).
- Generates the **Solar Terminator** polygon (`solar.ts`) for `elev = 0°` (day/night) and `-6°` (civil twilight greyline ribbon), updated cleanly from UTC scrubber inputs.
- **Static Geomagnetic / Auroral Oval Contours (`< 100 KB`):** Toggleable WMM2025/IGRF-derived geomagnetic latitude rings and auroral oval reference bands assisting 6 m / 2 m auroral scatter aiming and polar HF path absorption awareness.

### 3.5 `rdf_foxhunt.ts`
- Bearing model: `{ id, lon, lat, bearingDeg, isMagnetic, beamwidthDeg, weight, heightM }`.
- Evaluates a local bounding-box grid (`128 × 128` to `256 × 256`) accumulating Gaussian angular likelihood $\exp(-0.5 (\Delta\theta / \sigma)^2) \cdot w_i$ with $\sigma = \text{beamwidthDeg} / 2$.
- **Terrain-Mask Option:** Multiplies cell contribution for observer $i$ by `1.0` if unobstructed in observer $i$'s cached viewshed (or `0.15` attenuated residual when `allowDiffractionResidual` is enabled).
- Emits peak-probability centroid `[lon, lat]`, 1-sigma covariance ellipse GeoJSON, and KML/GPX export.

### 3.6 `sota_az.ts`
- Given summit `[lon, lat]` (or clicking any terrain point; optionally snapping to local maximum within a `150 m` radius), reads a `512 × 512` 1 m DEM patch via `collectElevationPatchForBounds()`.
- Runs a 4-connected BFS flood-fill starting from the peak pixel where `elev >= peakElevM - 25.0`.
- Runs marching squares over the binary mask to emit a compact GeoJSON `Polygon` + calculated area (`m²` / `acres`) and lowest contour elevation.

### 3.7 `rf_fresnel_3d_layer.ts` (Zero-Dependency MapLibre v5 WebGL2 Custom Layer)
Implements MapLibre GL JS v5's `CustomLayerInterface` (`renderingMode: '3d'`) directly inside the viewer's native WebGL2 context—adding **`< 10 KB`** minified TypeScript with **zero Three.js or external 3D dependencies** and **`< 0.15 ms/frame`** steady-state GPU cost on mobile WebViews.

- **Depth-Buffer Terrain Occlusion:**
  - Shares MapLibre's live terrain depth buffer with `gl.DEPTH_TEST` enabled (`LEQUAL`).
  - Pass 1 (opaque, `depthMask(true)`): Vertical TX/RX antenna masts (`elev` → `elev + AGL`), crisp center LOS chord, and the **knife-edge diffraction pinch ring** centered at the dominant obstructing ridge point.
  - Pass 2 (translucent, `depthMask(false)`, additive/alpha blend with Fresnel rim-glow fragment shader): **60%** and **100% 1st-Fresnel ellipsoid tube** (`~64 × 16` vertices ≈ `2,000` triangles) so 3D terrain naturally slices and occludes the beam wherever a spur or ridge penetrates it.
- **Static VBO Lifecycle:** Geometry is baked into one interleaved VBO (`pos`, `normal`, `ringFrac`, `passId`) and rebuilt **only** when Pin A/B coordinates, band frequency, AGL heights, $k$-factor, or terrain exaggeration change—never per frame.
- **Exact Vertical Alignment & `k = 4/3` Earth Bulge:**
  - Convert every vertex via `MercatorCoordinate.fromLngLat([lon, lat], altExag)` where `exag = trueScaleLock ? 1.0 : (map.getTerrain()?.exaggeration ?? 1.0)`.
  - Multiply terrain elevation, antenna AGL, and vertical Fresnel radius $F_{1,\perp}$ by `exag` so mast bases sit flush on the 3D ground and visual ridge clearance matches `rf_physics.ts` 1-for-1 (while keeping horizontal radius scaled in meters).
  - On long paths (`20–120 km`), subtract the curvature bulge `h_bulge(d1, d2) * exag` from intermediate chord/ring centers so 3D beam clearance over distant ridges remains mathematically consistent with the 2D elevation profile and ITU-R P.526 diffraction loss readout.
- **MapLibre v5 Projection Matrix:** Use `render(gl, args)` reading `args.defaultProjectionData.mainMatrix` (never legacy v4 positional matrix args) so the 3D layer works cleanly across both 3D Mercator and Globe projections.
- **Theme Adaptation:** Fragment shader uniforms read active theme mode; **Red-Light OLED** renders pure crimson wire/rim-glow (`#ff2e2e` / `#ff5c5c`) with zero bright white/blue pixels or blur passes.
- **Optional 3D Overlays Sharing the Same Pipeline:**
  - **3D SOTA 25 m Activation Zone Collar:** Ribbon extruded `0–12 m` above the marching-squares polygon contour hugging the summit crest.
  - **3D Foxhunt Bearing Curtains:** Vertical translucent planes along observer bearing rays from terrain height up to `+800 m` AGL to visually inspect canyon multipath intersections.
  - **3D Horizon Sky-Dome:** Translucent 360° clearing-elevation wireframe around QTH derived from `horizon_mask.ts`.

---

## 4. Volatility-Tiered `HamZIM` Bundle Schema & Licensing Matrix

### 4.1 Archive Split (Volatility-Tiered)

| Archive | Approx Size | Rebuild Cadence | Contents & Internal Layout |
| :--- | :--- | :--- | :--- |
| **`ham_live_<region>.zim`** | **9–12 MB** (US/NA) | **Weekly** | Winlink RMS Gateways, HearHam + OSM Repeaters, **AllStarLink & BrandMeister DMR** nodes (`~1–2 MB`), **CelesTrak `amateur.txt` + SatNOGS DB** satellite TLEs/transponders (`~200 KB`), fixed **Meshtastic** (`ROUTER`/`REPEATER`/`CLIENT_BASE`), **AREDN** (`2.4/3.4/5.8 GHz` nodes + active RF links), **MeshCore** repeaters/room servers, POTA `all_parks_ext.csv` (linked to `boundaries` public-land IDs), NOAA NWR transmitters + SAME codes. Stored as compact tiled GeoJSON (`tiles/{z}/{x}/{y}.geojson`) + `satellites/amateur.json` + searchable index (`index/stations.json`). |
| **`ham_callsigns_na.zim`** | **28–38 MB** | **Weekly** | Active **North America** amateur records: **FCC ULS** (`HD.dat` + `EN.dat` + `AM.dat`, `~25–35 MB`) + **ISED Canada** (`amateur_delim.zip`, `~3–4 MB`, ~100k callsigns). **Prefix-sharded JSON** (`uls/{c0}/{c1}{c2}.json` using callsign chars, ~2–6 KB/shard) so pure-ZIM/Kiwix lookups complete in `< 5 ms` with zero SQLite/WASM bloat. Global expansion adds CC-BY 4.0 regional packs (`ACMA RRL`, `NZ RSM`, `~2–3 MB` each). |
| **`ham_static_<region>.zim`** | **44–68 MB** | **Quarterly** | SOTA `summitslist.csv`, **WWFF + ARLHS Lighthouses / IOTA** (`~2–3 MB`, bridging MarineZIM), **NOAA/USCG Marine HF Radiofax & NAVTEX (`518 kHz`)** (`< 50 KB`), **DHS HIFLD** EmComm facilities (**EOCs, Hospitals, Fire Stations, NSS Shelters**, `~3–6 MB`), **HIFLD High-Voltage Power Lines (`69–765 kV`) & Substations** (`~4–8 MB`, RFI avoidance), **FAA Daily Digital Obstacle File (`DDOF`)** (`~12–18 MB`, `>= 200 ft` AGL microwave clutter), **AD1C `cty.dat` + CISA NIFOG / FCC Part 97/95/80 Band Plans** (`< 150 KB`), **NCDXF + VHF/UHF/uW Beacons** (`~150 KB`), **FCC ASR Towers**, **FCC AM/FM/TV Broadcast Towers + NRQZ / Line A–C coordination zones** (`~2–4 MB`), US Counties (Census TIGER), ARRL/RAC Sections, CQ/ITU Zones, DXCC Entities, FCC M3 Ground Conductivity polygons, and **Geomagnetic / Auroral Oval** reference contours (`< 100 KB`). |
| **`rf_cell_deadzones_<region>.zim`** *(optional)* | **10–30 MB/state** | **Semi-Annual** | **FCC National Broadband Map** (BDC Shapefile/H3) mobile coverage dead zones for off-grid Meshtastic, Winlink, and SAR relay siting. |
| **`rf_clutter_<region>.zim`** *(optional)* | **30–100 MB** | **Multi-Year** | Regional 4-bit class raster tiles (`USGS NLCD` 30 m + `USFS Tree Canopy Cover`, or `ESA WorldCover` 10 m) mapping open/water/forest/shrub/suburban/urban classes for `ITU-R P.833` clutter attenuation. |

- Every archive ships as `--data-only` (no bundled viewer bloat), carries a `config/ham_config.json` (`schema: "openmapzim.ham-config.v1"`), and emits a paired `<name>.zim.idx` byte-offset sidecar where tile trees exist.

### 4.2 Data Sources & Legal Redistribution Matrix

| Dataset | Source | License / Legal Status | Public HamZIM Redistribution? |
| :--- | :--- | :--- | :--- |
| **FCC ULS Amateur** | `fcc.gov` weekly/daily ZIP (`HD`, `EN`, `AM`) | U.S. Government Public Domain | **YES** (exclude inactive/expired by default) |
| **ISED Canada Amateur** | `ic.gc.ca` `amateur_delim.zip` | Open Government Licence – Canada | **YES** (with Open Gov attribution) |
| **ACMA RRL / NZ RSM (Global Tier)** | Australia ACMA RRL & New Zealand RSM registries | CC-BY 4.0 | **YES** (with CC-BY attribution) |
| **DHS HIFLD EmComm & Power Grid** | HIFLD Open / FEMA (`EOCs`, `Hospitals`, `Fire`, `Shelters`, `69–765 kV` lines, `Substations`) | U.S. Government Public Domain | **YES** (EmComm + RFI noise avoidance) |
| **FAA Daily Digital Obstacle File (`DDOF`)** | `faa.gov` Daily DOF CSV (`>= 200 ft` AGL structures) | U.S. Government Public Domain | **YES** (microwave/AREDN vertical clutter) |
| **FCC Broadband Map (Mobile Dead Zones)** | `broadbandmap.fcc.gov` BDC Shapefile / H3 | U.S. Government Public Domain | **YES** (optional regional overlay) |
| **CISA NIFOG & FCC Part 97/95/80 Plans** | CISA NIFOG + FCC federal band allocations | U.S. Government Public Domain | **YES** (mutual-aid & Wilderness Protocol card) |
| **NOAA / USCG Radiofax & NAVTEX** | NWS / USCG HF Weather Fax & `518 kHz` NAVTEX schedules | U.S. Government Public Domain | **YES** (HamZIM ↔ MarineZIM bridge) |
| **AD1C `cty.dat` Country Files** | `country-files.com` DXCC / CQ / ITU prefix table | Free community standard | **YES** (attribute AD1C; non-commercial) |
| **FCC ASR Towers** | `fcc.gov` weekly antenna structure registration | U.S. Government Public Domain | **YES** |
| **FCC Broadcast Towers & NRQZ** | `fcc.gov` AM/FM/TV engineering DB + NRQZ / Line A–C polygons | U.S. Government Public Domain | **YES** (RFI/desense & quiet-zone alerts) |
| **FCC M3 Ground Conductivity** | `fcc.gov` `m3.seq` / derived polygons | U.S. Government Public Domain | **YES** |
| **Geomagnetic / Auroral Oval** | Derived from WMM2025 / IGRF coefficients | U.S. Government Public Domain | **YES** |
| **NOAA Weather Radio (NWR)** | NWS transmitter inventory + SAME codes | U.S. Government Public Domain | **YES** |
| **CelesTrak `amateur.txt` TLEs** | `celestrak.org` amateur satellite orbital elements | Open public feed | **YES** (attribute CelesTrak) |
| **SatNOGS DB Transponders** | `db.satnogs.org` REST API (frequencies, modes, baud) | CC-BY-SA | **YES** (with CC-BY-SA attribution) |
| **US Counties / Public Lands** | Census TIGER, BLM SMA, USGS PAD-US | U.S. Government Public Domain | **YES** |
| **USGS NLCD / Tree Canopy** | MRLC / USGS / USFS | U.S. Government Public Domain | **YES** (optional `rf_clutter`) |
| **ESA WorldCover 10 m** | ESA WorldCover | CC-BY 4.0 | **YES** (with attribution) |
| **OpenStreetMap Repeaters** | OSM (`communication:amateur_radio=yes`) | ODbL 1.0 | **YES** (with ODbL attribution) |
| **HearHam Repeaters** | `hearham.com` open JSON/CSV | Open community feed | **YES** (verify terms at build time; attribute) |
| **AllStarLink & BrandMeister DMR** | `allstarlink.org` nodelist + BrandMeister `/status/list.json` | Open community feeds | **YES** (verify terms at build time; attribute) |
| **NCDXF/IARU & VHF/uW Beacons** | `ncdxf.org` IBP (18 HF sites) + open VHF/uW beacon CSVs | Open community feeds | **YES** (attribute NCDXF/IARU & compilers) |
| **SOTA Summits** | `sotadata.org.uk` `summitslist.csv` | Community reference feed | **YES** (with SOTA attribution) |
| **POTA Parks** | `pota.app/all_parks_ext.csv` | Community reference feed | **YES** (with POTA attribution) |
| **WWFF & ARLHS Lighthouses / IOTA** | `wwff.co` daily CSV + ARLHS WLOL / coastal open extracts | Open community / public maritime feeds | **YES** (verify per-file license; attribute) |
| **Winlink RMS Gateways** | `winlink.org` gateway feed | Community reference feed | **YES** (with Winlink attribution) |
| **Meshtastic Fixed Infrastructure** | Public MQTT `mqtt.meshtastic.org` (`msh/US/#` via `meshtastic-mqtt-json`) | Open broadcast telemetry (opt-in `ok_to_mqtt=true`) | **YES — filtered** (fixed `ROUTER`/`ROUTER_LATE`/`REPEATER`/`CLIENT_BASE` only; exclude moving `CLIENT` handhelds; render `precision_bits` uncertainty ring) |
| **AREDN Backbone Nodes & Links** | `worldmap.arednmesh.org` (`CSV/KML/JSON` exports) | Operator-submitted open amateur mesh feed | **YES** (with AREDN / OSM attribution) |
| **MeshCore Fixed Repeaters** | `map.meshcore.io` public repeater directory | Open community repeater feed | **YES** (fixed repeaters & room servers only; attribute) |
| **ARRL/RAC Sections, CQ/ITU Zones** | Community GeoJSON polygons | Verify per-file open license (MIT/CC0/CC-BY) | **YES** (only verified open files) |
| **RepeaterBook** | `repeaterbook.com` API/exports | **Proprietary / TOS-restricted** | **NO — NEVER REDISTRIBUTE.** Supported strictly via local user BYO CHIRP/CSV import. |
| **RadioID.net (`user.csv` / `rptrs.json`)** | `radioid.net` DMR / NXDN / D-STAR numeric IDs | **Permission-gated** (free personal use; no unauthorized bulk mirror) | **NO — PENDING WRITTEN PERMISSION.** Exclude from automated builds until non-commercial community approval is granted; supported strictly via local user BYO `user.csv` import. |

### 4.3 Client-Side BYO CHIRP / RepeaterBook CSV & RadioID `user.csv` Import Schema
- Accepts standard CHIRP CSV headers (`Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,DtcsCode,DtcsPolarity,Mode,TStep,Skip,Comment,URCALL,RPT1CALL,RPT2CALL,DVCODE`) plus optional `Latitude,Longitude` columns.
- Accepts optional user-supplied **RadioID `user.csv`** (`RADIO_ID,CALLSIGN,FIRST_NAME,LAST_NAME,CITY,STATE,COUNTRY`) stored strictly in the local read-write `user_dmr_ids` table (`IndexedDB` on Web), excluded from outbound sync and public packs.
- Rows lacking coordinates can be manually geocoded via map pin-drop or matched locally against callsign/site name in `ham_db.sqlite` / `ham_live`.
- Stored strictly in local read-write storage (`IndexedDB` on Web; `user_chirp_channels` table on Mobile Companion), flagged `source = "local_byo"`, and **never synced outward or bundled into public ZIMs**.

---

## 5. Automated Batch Update Pipeline & `zimdiff` Tradeoff Analysis

### 5.1 Why `zimdiff` Is NOT the Primary Update Mechanism
A common assumption is to run `zimdiff` / `zimpatch` on daily or weekly `.zim` rebuilds. For HamZIM, **`zimdiff` is actively counterproductive** as the primary update mechanism for four concrete architectural reasons:

1. **Breaks `16 KiB` BAO Alignment & BLAKE3 Roots:** OpenMapZIM mesh distribution (`iroh-blobs` + BAO outboards) authenticates immutable archives by their 32-byte BLAKE3 root hash. Rebuilding with `zimpatch` produces a brand-new root hash and breaks chunk-group alignment across compressed `.zim` clusters—forcing every mesh peer to re-hash and re-seed anyway.
2. **Compressed Cluster Amplification:** Inside a compressed ZIM archive, changing a single repeater or callsign row shifts offsets across its entire compressed cluster, often causing `zimdiff` outputs for a `30 MB` callsign ZIM to balloon to **3–10 MB**—larger than transferring a structured JSON delta by an order of magnitude.
3. **2× Storage & I/O on Mobile:** Applying `zimpatch` locally requires holding the old `.zim`, the patch, and writing a complete new `.zim` simultaneously (`~2×` file size peak disk I/O), which drains batteries and stresses constrained phone storage.
4. **Small Whole-File Footprints:** Because HamZIM volatile packs are tiny (`ham_live` = `9–12 MB`, `ham_callsigns_na` = `28–38 MB`), replacing the whole `.zim` once a week on broadband/Wi-Fi takes seconds and keeps content-addressed BLAKE3 roots cleanly versioned.

### 5.2 Recommended 3-Track Update Architecture & Batch Runner Hosting

| Track | Schedule | Compute Cost | Artifacts Emitted | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Track 1 — Daily Fast-Lane** *(Optional)* | Daily `06:00 UTC` (Mon–Sat) | `$0/mo` (self-hosted Git runner or cron container, `< 60 s`) | `ham_delta_YYYYMMDD.hamdelta.json.gz` (`< 150 KB`, `< 50 KB` typical daily mesh churn, Ed25519-signed) | Captures Winlink RMS, Meshtastic/MeshCore fixed-node updates, CelesTrak TLE refreshes, and FCC ULS **daily transaction ZIPs** (`l_amat` / daily diffs) for mobile SQLite clients & narrowband/HF links. |
| **Track 2 — Weekly Full Batch** | Sunday `08:00 UTC` (after FCC weekly dump) | `$0/mo` (CPU-only, `~4–6 min`, **zero GPU/Spot VMs**) | `ham_live_<region>.zim`, `ham_callsigns_na.zim`, `ham_db.sqlite` (`.zst` compressed ~22–30 MB), cumulative weekly `.hamdelta.json.gz`, signed `catalog.json` | Canonical weekly baseline (FCC ULS, ISED Canada, Winlink, HearHam, AllStarLink/BrandMeister, CelesTrak+SatNOGS, Meshtastic/AREDN/MeshCore) for Kiwix/Web pure-ZIM users, Iroh mesh seeders, and fresh mobile installs. |
| **Track 3 — Quarterly Static Batch** | Jan/Apr/Jul/Oct `01` | `$0/mo` (CPU-only, `~5 min`) | `ham_static_<region>.zim` (+ updated static tables in `ham_db.sqlite`) | Low-churn SOTA summits, FCC ASR towers, counties, ARRL/CQ/ITU zones, FCC M3 polygons. |

**Recommended Runner Hosting:** Run the batch pipeline on a lightweight **self-hosted Linux/Docker Git Actions runner** (Forgejo Actions / GitHub Actions or scheduled cron container). The workload is **strictly CPU-only** (`< 2 GB` RAM, `~3–5 min` weekly wall time, zero GPU or cloud Spot VM dependencies), using only standard Python + `libzim`/SQLite tooling and outbound HTTPS fetch access to the open upstream feeds.

*(Optional `rf_clutter_<region>.zim` rebuilds only when USGS releases a new NLCD/WorldCover cycle — multi-year.)*

### 5.3 Mandatory Pre-Publish Sanity Gates
Before signing or publishing any new archive or delta, the batch runner MUST enforce:
1. **Row-Count Drift Guard:** Abort (do not publish, retain previous release) if any dataset drops `> 15%` or surges `> 200%` versus the previous manifest (guards against upstream API outages, rate-limit HTML pages, or partial CSV truncations).
2. **Schema & Type Validation:** Verify required columns, valid WGS84 ranges (`-90 <= lat <= 90`, `-180 <= lon <= 180`), and non-empty primary keys.
3. **License Allowlist Gate:** Reject any source identifier not on the open-data allowlist (explicitly blocks accidental `repeaterbook` ingestion).
4. **Ed25519 Manifest Signing:** Sign `catalog.json` and every `.hamdelta.json.gz` payload with the publisher's release signing key so clients reject tampered or truncated updates even over untrusted mirrors or HF/Winlink transports.
5. **Narrowband / HF Compatibility:** Because signed `.hamdelta.json.gz` patches are `< 150 KB` (often `10–60 KB` daily), they fit inside a **single Winlink / VARA HF email attachment** or low-bandwidth tether—something `zimdiff` cannot match.

### 5.4 Signed Delta Schema (`openmapzim.ham-delta.v1`)

```json
{
  "schema": "openmapzim.ham-delta.v1",
  "baseVersion": "2026-12-13",
  "targetVersion": "2026-12-18",
  "sequence": 42,
  "generatedAt": "2026-12-18T06:00:00Z",
  "sources": ["fcc_uls_daily", "ised_ca", "winlink_rms", "hearham", "allstar", "brandmeister", "celestrak_tle", "satnogs", "meshtastic_mqtt", "aredn", "meshcore"],
  "ops": {
    "stations": {
      "upsert": [
        {
          "id": "wl:W1AW-10",
          "kind": "winlink_rms",
          "callsign": "W1AW-10",
          "lat": 41.7147,
          "lon": -72.7272,
          "elevM": 19,
          "freqMhz": 145.05,
          "mode": "VARA FM",
          "metaJson": "{\"grid\":\"FN31pr\",\"baud\":\"9600\"}"
        }
      ],
      "delete": ["wl:OLD1-10"]
    },
    "callsigns": {
      "upsert": [
        {
          "callsign": "K1TEST",
          "name": "EXAMPLE LICENSEE",
          "licenseClass": "E",
          "city": "NEWINGTON",
          "state": "CT",
          "zip": "06111",
          "grid4": "FN31",
          "status": "A"
        }
      ],
      "delete": ["N0EXP"]
    }
  },
  "sha256": "<hex>",
  "sigEd25519": "<base64>"
}
```

---

## 6. Mobile (iOS & Android) Architecture — Inside ZIM vs. Outside ZIM

### 6.1 Side-by-Side Storage Comparison

| Dimension | **(A) Pure `.zim` Only** (Kiwix iOS/Android & Web) | **(B) Hybrid: Native SQLite + Immutable `.zim`** *(Recommended for Mobile Companion)* | **(C) Tactical Exports** (iTAK / ATAK / Radios) |
| :--- | :--- | :--- | :--- |
| **Terrain / Imagery / Trails** | Inside `.zim` | **Inside immutable `.zim`** (zero duplication, `127.0.0.1` loopback) | Shaded `.mbtiles` slice via Share Sheet |
| **Ham Stations & ULS Callsigns** | Prefix-sharded JSON inside `.zim` | **Outside `.zim` in `ham_db.sqlite`** (`R*Tree` + `FTS5`) | `.kml` / `.gpx` / CHIRP CSV snapshot |
| **Spatial Bounding-Box Query** | Coarse tile JSON load (`~20–80 ms`) | **Native `R*Tree` (`< 1 ms`)** | Native app layer |
| **Callsign Search (800k+ ULS)** | Exact/prefix shard fetch (`< 5 ms`, no fuzzy name search) | **Native `FTS5` (`< 2 ms`, callsign + name + city/state)** | N/A |
| **Update Payload Size** | Weekly whole `.zim` (`5–35 MB`) | **Daily/weekly `.hamdelta.json.gz` (`< 150 KB`)** | Re-export snapshot |
| **RAM Pressure on iOS WebView** | Higher if parsing big JSON in JS | **Low (`< 5 MB` native SQLite C cursor)** — avoids iOS `WKWebView` OOM kills | Handled natively by iTAK/ATAK |
| **User BYO CHIRP Merge** | Browser `IndexedDB` only | **Read-write SQLite overlay table** merged automatically in queries | Imported directly into radio/app |
| **Extra Native Dependencies** | None (Kiwix handles `.zim`) | **Zero** (`libsqlite3.tbd` built into iOS; `android.database.sqlite` built into Android) | None (existing `@capacitor/share`) |

**Architectural Verdict:** Outside-of-ZIM **SQLite (`ham_db.sqlite`)** is strictly superior on iOS and Android for tabular, queryable, mutable ham data, while **raster elevation/imagery/vectors stay inside immutable `.zim` archives**. Both runtimes expose the same local HTTP contract to HAM-UI, so zero UI forks are needed.

### 6.2 `ham_db.sqlite` Schema (DDL)

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE meta_versions (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
); -- base_version, last_delta_seq, schema_version

CREATE TABLE stations (
  id TEXT PRIMARY KEY,          -- e.g. 'hh:12345', 'wl:W1AW-10', 'asl:51234', 'bm:310001', 'mt:!a1b2c3d4', 'mc:RPT1', 'ar:K7EX-HAP', 'sota:W4C/CM-001', 'pota:US-0001', 'wwff:KFF-0001', 'arlhs:USA-001', 'eoc:1042', 'sub:8821', 'dof:06-12345', 'fax:NMG', 'bcn:W6WX', 'rfi:FM123', 'nwr:KHB36', 'asr:1042100'
  kind TEXT NOT NULL,           -- 'repeater' | 'allstar' | 'bm_dmr' | 'winlink_rms' | 'meshtastic_router' | 'meshcore_repeater' | 'aredn_node' | 'emcomm_eoc' | 'emcomm_hospital' | 'emcomm_fire' | 'emcomm_shelter' | 'power_substation' | 'faa_obstacle' | 'radiofax_navtex' | 'beacon_hf' | 'beacon_vhf' | 'broadcast_rfi' | 'sota' | 'pota' | 'wwff' | 'arlhs_lighthouse' | 'iota_island' | 'nwr' | 'asr_tower'
  callsign TEXT,
  name TEXT NOT NULL,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  elev_m REAL,
  freq_mhz REAL,
  offset_mhz REAL,
  tone_ctcss REAL,
  mode TEXT,                    -- 'FM' | 'DMR' | 'DSTAR' | 'C4FM' | 'ALLSTAR' | 'VARA_FM' | 'PACKET' | 'LORA_915' | 'AREDN_2G' | 'AREDN_3G' | 'AREDN_5G' | ...
  source TEXT NOT NULL,         -- 'hearham' | 'osm' | 'allstar' | 'brandmeister' | 'winlink' | 'meshtastic_mqtt' | 'meshcore' | 'aredn' | 'hifld' | 'faa_ddof' | 'noaa_fax' | 'ncdxf' | 'fcc_broadcast' | 'sota' | 'pota' | 'wwff' | 'arlhs' | 'nwr' | 'fcc_asr'
  meta_json TEXT NOT NULL,      -- includes role/precision_bits (Meshtastic), active links[] (AREDN), ERP kW (broadcast_rfi), voltage kV (power_substation), agl_ft (faa_obstacle), UTC schedule (radiofax_navtex)
  updated_at TEXT NOT NULL
);

CREATE TABLE satellites (
  norad_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  tle_line1 TEXT NOT NULL,
  tle_line2 TEXT NOT NULL,
  epoch_iso TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE transponders (
  id TEXT PRIMARY KEY,
  norad_id INTEGER NOT NULL REFERENCES satellites(norad_id),
  description TEXT,
  uplink_mhz REAL,
  downlink_mhz REAL,
  mode TEXT,                    -- 'FM' | 'SSB' | 'CW' | 'AFSK' | 'BPSK' | 'GMSK'
  ctcss_hz REAL,
  invert INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'satnogs'
);

CREATE VIRTUAL TABLE stations_rtree USING rtree(
  rowid, min_lon, max_lon, min_lat, max_lat
);

CREATE TABLE callsigns (
  callsign TEXT PRIMARY KEY,
  country TEXT NOT NULL DEFAULT 'US', -- 'US' (FCC ULS) | 'CA' (ISED Canada)
  name TEXT NOT NULL,
  license_class TEXT,           -- 'T' | 'G' | 'E' | 'A' | 'N' | 'B' | 'C' (club/basic/advanced)
  city TEXT,
  state TEXT,
  zip TEXT,
  grid4 TEXT,
  status TEXT NOT NULL DEFAULT 'A',
  updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE callsigns_fts USING fts5(
  callsign, name, city, state,
  content='callsigns', content_rowid='rowid'
);

-- Strictly local, read-write BYO overlay (never touched by upstream delta updates)
CREATE TABLE user_chirp_channels (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel_no INTEGER,
  name TEXT NOT NULL,
  freq_mhz REAL NOT NULL,
  duplex TEXT,
  offset_mhz REAL,
  tone_mode TEXT,
  ctcss_tx REAL,
  ctcss_rx REAL,
  dtcs_code TEXT,
  mode TEXT,
  lat REAL,
  lon REAL,
  elev_m REAL,
  comment TEXT,
  source TEXT NOT NULL DEFAULT 'local_byo',
  imported_at TEXT NOT NULL
);

-- Strictly local, read-write BYO DMR ID overlay (pending RadioID.net non-commercial approval)
CREATE TABLE user_dmr_ids (
  radio_id INTEGER PRIMARY KEY,
  callsign TEXT NOT NULL,
  name TEXT,
  city TEXT,
  state TEXT,
  country TEXT,
  source TEXT NOT NULL DEFAULT 'local_byo',
  imported_at TEXT NOT NULL
);
```

### 6.3 Unified Loopback API Contract (`/api/ham/*`)
HAM-UI calls same-origin `/api/ham/*`. On Mobile Companion / Desktop, the native `127.0.0.1` loopback server answers from `ham_db.sqlite` (`+ user_chirp_channels`). On pure Kiwix/Web (no SQLite backend), a lightweight client adapter (`ham_source_zim.ts`) fulfills the exact same TypeScript interface by fetching `ham_live` tile JSONs and `ham_callsigns_na` prefix shards from the sibling `.zim` via `CatalogComposer`.

| Endpoint | Parameters | Response / SLA |
| :--- | :--- | :--- |
| `GET /api/ham/status` | — | Installed pack versions, `last_delta_seq`, record counts, BYO channel count, staleness flag. |
| `GET /api/ham/stations` | `bbox=minLon,minLat,maxLon,maxLat`, `kinds=...`, `modes=...`, `include_byo=true`, `limit=500` | GeoJSON `FeatureCollection` from `stations_rtree` unioned with `user_chirp_channels` (`< 2 ms` native). |
| `GET /api/ham/callsign` | `q=<prefix_or_text>`, `limit=25` | Matches from `callsigns_fts` (prefix match prioritized; `< 2 ms` native, `< 5 ms` sharded ZIM). |
| `POST /api/ham/byo/chirp` | CHIRP CSV payload | Parses locally, validates rows, replaces or merges into `user_chirp_channels` (never outbound). |
| `GET /api/ham/byo/export.chirp.csv` | `ids=...` | Streams valid CHIRP-formatted CSV ready for radio programming. |

### 6.4 iOS App Store & File-System Compliance Guardrails
Apple places **no restriction** on apps downloading and querying non-`.zim` offline data files (such as SQLite databases, JSON deltas, CSVs, or map tiles). To stay fully compliant with App Review and iOS storage rules, the Mobile Companion MUST enforce five guardrails:

1. **Guideline 2.5.2 (Data vs. Executable Code):** Downloading `.sqlite`, `.hamdelta.json.gz`, `.zim`, `.pmtiles`, `.mbtiles`, `.csv`, `.kml`, and `.gpx` **data files** is explicitly permitted. All HAM-UI application code (HTML/CSS/JS) ships natively bundled inside the App Store binary and is configured via pure-data `openmapzim.ui-profile.v1` JSON. Standalone community `.zim` web documents (`openmapzim_ui_ham.zim`) are opened strictly as user-selected local files via the iOS Files picker—never fetched from an in-app code or plugin store.
2. **iOS Data Storage Guidelines (`NSURLIsExcludedFromBackupKey`):** Store re-downloadable `ham_db.sqlite` and `.zim` archives in `Library/Application Support/OpenMapZIM/` with `URLResourceValues.isExcludedFromBackup = true`. This prevents iOS from silently purging offline maps under low-storage pressure (unlike `Library/Caches/`) while preventing App Review rejections for bloating users' iCloud backups. Keep only small user-authored data (`user_chirp_channels.sqlite`, recorded tracks, foxhunt logs) eligible for iCloud backup in `Documents/`.
3. **App Transport Security (ATS) & Loopback:** Enforce HTTPS/TLS 1.2+ for all remote manifests, `.hamdelta.json.gz` patches, and `ham_db.sqlite.zst` downloads. Local `WKWebView` ↔ native SQLite/ZIM traffic uses `http://127.0.0.1` loopback strictly on-device.
4. **Background Sync Lifecycle:** Register standard `BGAppRefreshTask` / `BGProcessingTask` on iOS (and `WorkManager` with `NetworkType.UNMETERED` on Android) to check the signed `catalog.json` manifest on Wi-Fi/AC power:
   - If `delta_seq` gap `<= 14` days: download and verify `.hamdelta.json.gz` (`< 150 KB`), apply in a single SQLite `BEGIN IMMEDIATE` transaction, commit `last_delta_seq`.
   - If gap `> 14` days or schema major bump: queue full `ham_db.sqlite.zst` (`~18–25 MB`) via a background `URLSessionDownloadTask` and atomically swap the DB handle.
   - Offline grace: never interrupt field use if unreachable; show a subtle age badge in HAM-UI (`Data age: 9d`).
5. **Sandboxed Document I/O:** Use `UIDocumentPickerViewController` for BYO CHIRP/RepeaterBook CSV imports and `UIActivityViewController` (iOS Share Sheet) for exporting `.mbtiles`, `.kml`, `.gpx`, and CHIRP CSV files to iTAK or radio-programming tools.

---

## 7. Verification & Validation Matrix

All checks run offline using local fixture data (zero live external API calls, zero billable cloud VMs):

| ID | Validation Target | Pass Criteria |
| :--- | :--- | :--- |
| **V1** | `maidenhead.ts` round-trip & edge math | Known test vectors (2/4/6/8/10-char, antimeridian, polar edge) match reference WGS84 coordinates within `<= 1 m`. |
| **V2** | `rf_physics.ts` Fresnel + ITU-R P.526 diffraction | FSPL, $F_1$ radius, $v$, and $J(v)$ match ITU-R P.526 reference table within `±0.5 dB` across `50 MHz–10.368 GHz`. Dual-site relay intersection matches brute-force pixel truth 100%. |
| **V3** | `horizon_mask.ts` & `.PRO` / tracker export | Synthetic cone/ridge DEM yields expected max elevation angle within `±0.1°`; HFTA `.PRO` output parses cleanly with monotonic radial distances and 72 × 5° radials. |
| **V4** | `great_circle_greyline.ts` | Short/Long path azimuths and WMM2025 Magnetic headings match reference geodesic/declination vectors within `±0.2°`; terminator divides day/night hemispheres at exact UTC equinox/solstice test dates. |
| **V5** | `rdf_foxhunt.ts` | Three synthetic bearings converge within `<= 100 m` of true transmitter; terrain-mask toggle suppresses blocked-LOS false bearing peak as expected. |
| **V6** | `sota_az.ts` 25 m Activation Zone | Synthetic Gaussian peak returns closed GeoJSON polygon whose boundary pixels satisfy `peak - 25.5 <= elev <= peak - 24.5` m. |
| **V7** | Bundle size & air-gap gate | `openmapzim_ui_ham.zim < 2.0 MB`; base `viewer/dist/ < 1.5 MB`; Playwright offline test records `external_requests == []` and zero console errors. |
| **V8** | OLED & touch-target audit | Night-OLED theme renders `#000000` background, zero `backdrop-filter: blur`, WCAG AA contrast, and `>= 44 px` / `>= 56 px` interactive targets. |
| **V9** | Licensing & hygiene gate | Builder rejects disallowed source `repeaterbook`; `test_public_repo_hygiene.py` passes with zero PII, private hostnames, or internal tracking IDs. |
| **V10** | Batch sanity gates & signing | Simulated `> 15%` row drop aborts publish cleanly; tampered `.hamdelta.json.gz` fails Ed25519 signature verification and rolls back transaction. |
| **V11** | SQLite delta parity | Applying `ham_delta` to `ham_db.sqlite` base snapshot matches full rebuild `row-for-row` for `stations` and `callsigns` while leaving `user_chirp_channels` completely untouched. |
| **V12** | Mobile query latency & RAM | Simulated 800k-row `callsigns_fts` prefix query `< 5 ms`; `stations_rtree` bbox query `< 2 ms`; pure-ZIM prefix shard lookup `< 5 ms`. |
| **V13** | 3D Fresnel WebGL custom layer | `rf_fresnel_3d_layer.ts` VBO geometry matches `rf_physics.ts` clearance heights (with `exaggeration` sync and `-h_bulge` on 20–120 km fixtures) within `±0.5 m`; adds `< 10 KB` minified; headless Playwright renders zero WebGL/shader errors while keeping `viewer/dist/ < 1.5 MB` and `openmapzim_ui_ham.zim < 2.0 MB`. |
| **V14** | Offline SGP4 satellite pass clip & NCDXF clock | Synthetic ISS/LEO TLE fixture matches reference AOS/MAX/LOS timestamps within `±2 s` and suppresses pass segments below a synthetic ridge `HorizonSample[]` mask; NCDXF UTC clock selects the exact active beacon for all 18 × `10 s` slots (`t mod 180 s`). |
