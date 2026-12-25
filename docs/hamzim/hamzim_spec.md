# HamZIM Bundle & HAM-UI — Technical Specification

> **Status:** Draft Proposal (Public-Clean Technical Spec)
> **Companion PRD:** [`hamzim_prd.md`](hamzim_prd.md)
> **Schema Versions:** `openmapzim.ui-profile.v1` · `openmapzim.ham-config.v1` · `openmapzim.ham-delta.v1`

---

## 1. System Architecture Overview

HamZIM cleanly separates **immutable high-volume terrain/imagery archives** from **frequently updated tabular/vector ham datasets**, and decouples **data packaging** from **client storage engines** so pure-ZIM web/Kiwix clients and native iOS/Android devices run the exact same **HAM-UI** code.

```mermaid
flowchart TD
    subgraph Sources["Upstream Open / Public-Domain Feeds"]
        W["Winlink RMS JSON / Feed"]
        H["HearHam + OSM Repeaters"]
        P["POTA all_parks_ext.csv"]
        N["NOAA NWR + FCC ASR"]
        U["FCC ULS (HD/EN/AM .dat)"]
        S["SOTA summitslist.csv"]
        B["US Census / ARRL / CQ / ITU / M3"]
        C["Optional: NLCD / WorldCover Clutter"]
    end

    subgraph Runner["Automated Batch Builder (CPU-Only, $0 GPU)"]
        ING["Ingest + Normalize + Sanity Gates\n(abort on >15% row drop / bad coords)"]
        SIGN["Ed25519 Signer\n(catalog + deltas + manifests)"]
        ING --> ZB["ZIM Builders\nham_live / ham_callsigns_us / ham_static"]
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
  | 'ham'        // ham_live, ham_callsigns_us, ham_static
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
Exporters:
- **N6BV HFTA / OpenHFTA `.PRO`:** Emits ASCII distance/elevation radial pairs (`feet` or `meters` flag; 5° increments = 72 radials, plus single-azimuth `.PRO` export with `0 ft` origin anchored at `obsElevM + obsHeightM`).
- **Gpredict (`.hrz` / JSON)** & **SatPC32 / SkyRoof:** `(azDeg, elevDeg)` CSV/space-delimited obstruction tables resampled cleanly to `1°` or `5°` steps.

### 3.4 `great_circle_greyline.ts`
- Uses spherical law of cosines / Vincenty-style formulas for geodesic distance, initial True Short-Path azimuth $\theta_{\text{SP}}$, Long-Path azimuth $(\theta_{\text{SP}} + 180^\circ) \bmod 360^\circ$, and `64`-vertex great-circle polyline generation (splitting cleanly at the ±180° antimeridian).
- Applies local `WMM2025` magnetic declination (`mgrs_wmm.ts`) to compute **Magnetic Heading** $= (\theta_{\text{True}} - \delta_{\text{mag}} + 360^\circ) \bmod 360^\circ$ (east declination positive convention verified in unit tests).
- Generates the **Solar Terminator** polygon (`solar.ts`) for `elev = 0°` (day/night) and `-6°` (civil twilight greyline ribbon), updated cleanly from UTC scrubber inputs.

### 3.5 `rdf_foxhunt.ts`
- Bearing model: `{ id, lon, lat, bearingDeg, isMagnetic, beamwidthDeg, weight, heightM }`.
- Evaluates a local bounding-box grid (`128 × 128` to `256 × 256`) accumulating Gaussian angular likelihood $\exp(-0.5 (\Delta\theta / \sigma)^2) \cdot w_i$ with $\sigma = \text{beamwidthDeg} / 2$.
- **Terrain-Mask Option:** Multiplies cell contribution for observer $i$ by `1.0` if unobstructed in observer $i$'s cached viewshed (or `0.15` attenuated residual when `allowDiffractionResidual` is enabled).
- Emits peak-probability centroid `[lon, lat]`, 1-sigma covariance ellipse GeoJSON, and KML/GPX export.

### 3.6 `sota_az.ts`
- Given summit `[lon, lat]` (or clicking any terrain point; optionally snapping to local maximum within a `150 m` radius), reads a `512 × 512` 1 m DEM patch via `collectElevationPatchForBounds()`.
- Runs a 4-connected BFS flood-fill starting from the peak pixel where `elev >= peakElevM - 25.0`.
- Runs marching squares over the binary mask to emit a compact GeoJSON `Polygon` + calculated area (`m²` / `acres`) and lowest contour elevation.

---

## 4. Volatility-Tiered `HamZIM` Bundle Schema & Licensing Matrix

### 4.1 Archive Split (Volatility-Tiered)

| Archive | Approx Size | Rebuild Cadence | Contents & Internal Layout |
| :--- | :--- | :--- | :--- |
| **`ham_live_<region>.zim`** | **5–8 MB** (US/NA) | **Weekly** | Winlink RMS Gateways, HearHam + OSM Repeaters, POTA `all_parks_ext.csv` (linked to `boundaries` public-land IDs), NOAA NWR transmitters + SAME codes. Stored as compact tiled GeoJSON (`tiles/{z}/{x}/{y}.geojson`) + searchable index (`index/stations.json`). |
| **`ham_callsigns_us.zim`** | **25–35 MB** | **Weekly** | Active US FCC ULS amateur records (`HD.dat` + `EN.dat` + `AM.dat`). **Prefix-sharded JSON** (`uls/{c0}/{c1}{c2}.json` using callsign chars, ~2–6 KB/shard) so pure-ZIM/Kiwix lookups complete in `< 5 ms` with zero SQLite/WASM bloat. |
| **`ham_static_<region>.zim`** | **20–30 MB** | **Quarterly** | SOTA `summitslist.csv`, FCC ASR Towers, US Counties (Census TIGER), ARRL/RAC Sections, CQ/ITU Zones, DXCC Entities, FCC M3 Ground Conductivity polygons. |
| **`rf_clutter_<region>.zim`** *(optional)* | **30–100 MB** | **Multi-Year** | Regional 4-bit class raster tiles (`USGS NLCD` 30 m + `USFS Tree Canopy Cover`, or `ESA WorldCover` 10 m) mapping open/water/forest/shrub/suburban/urban classes for `ITU-R P.833` clutter attenuation. |

- Every archive ships as `--data-only` (no bundled viewer bloat), carries a `config/ham_config.json` (`schema: "openmapzim.ham-config.v1"`), and emits a paired `<name>.zim.idx` byte-offset sidecar where tile trees exist.

### 4.2 Data Sources & Legal Redistribution Matrix

| Dataset | Source | License / Legal Status | Public HamZIM Redistribution? |
| :--- | :--- | :--- | :--- |
| **FCC ULS Amateur** | `fcc.gov` weekly/daily ZIP (`HD`, `EN`, `AM`) | U.S. Government Public Domain | **YES** (exclude inactive/expired by default) |
| **FCC ASR Towers** | `fcc.gov` weekly antenna structure registration | U.S. Government Public Domain | **YES** |
| **FCC M3 Ground Conductivity** | `fcc.gov` `m3.seq` / derived polygons | U.S. Government Public Domain | **YES** |
| **NOAA Weather Radio (NWR)** | NWS transmitter inventory + SAME codes | U.S. Government Public Domain | **YES** |
| **US Counties / Public Lands** | Census TIGER, BLM SMA, USGS PAD-US | U.S. Government Public Domain | **YES** |
| **USGS NLCD / Tree Canopy** | MRLC / USGS / USFS | U.S. Government Public Domain | **YES** (optional `rf_clutter`) |
| **ESA WorldCover 10 m** | ESA WorldCover | CC-BY 4.0 | **YES** (with attribution) |
| **OpenStreetMap Repeaters** | OSM (`communication:amateur_radio=yes`) | ODbL 1.0 | **YES** (with ODbL attribution) |
| **HearHam Repeaters** | `hearham.com` open JSON/CSV | Open community feed | **YES** (verify terms at build time; attribute) |
| **SOTA Summits** | `sotadata.org.uk` `summitslist.csv` | Community reference feed | **YES** (with SOTA attribution) |
| **POTA Parks** | `pota.app/all_parks_ext.csv` | Community reference feed | **YES** (with POTA attribution) |
| **Winlink RMS Gateways** | `winlink.org` gateway feed | Community reference feed | **YES** (with Winlink attribution) |
| **ARRL/RAC Sections, CQ/ITU Zones** | Community GeoJSON polygons | Verify per-file open license (MIT/CC0/CC-BY) | **YES** (only verified open files) |
| **RepeaterBook** | `repeaterbook.com` API/exports | **Proprietary / TOS-restricted** | **NO — NEVER REDISTRIBUTE.** Supported strictly via local user BYO CHIRP/CSV import. |

### 4.3 Client-Side BYO CHIRP / RepeaterBook CSV Import Schema
- Accepts standard CHIRP CSV headers (`Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,DtcsCode,DtcsPolarity,Mode,TStep,Skip,Comment,URCALL,RPT1CALL,RPT2CALL,DVCODE`) plus optional `Latitude,Longitude` columns.
- Rows lacking coordinates can be manually geocoded via map pin-drop or matched locally against callsign/site name in `ham_db.sqlite` / `ham_live`.
- Stored strictly in local read-write storage (`IndexedDB` on Web; `user_chirp_channels` table on Mobile Companion), flagged `source = "local_byo"`, and **never synced outward or bundled into public ZIMs**.

---

## 5. Automated Batch Update Pipeline & `zimdiff` Tradeoff Analysis

### 5.1 Why `zimdiff` Is NOT the Primary Update Mechanism
A common assumption is to run `zimdiff` / `zimpatch` on daily or weekly `.zim` rebuilds. For HamZIM, **`zimdiff` is actively counterproductive** as the primary update mechanism for four concrete architectural reasons:

1. **Breaks `16 KiB` BAO Alignment & BLAKE3 Roots:** OpenMapZIM mesh distribution (`iroh-blobs` + BAO outboards) authenticates immutable archives by their 32-byte BLAKE3 root hash. Rebuilding with `zimpatch` produces a brand-new root hash and breaks chunk-group alignment across compressed `.zim` clusters—forcing every mesh peer to re-hash and re-seed anyway.
2. **Compressed Cluster Amplification:** Inside a compressed ZIM archive, changing a single repeater or callsign row shifts offsets across its entire compressed cluster, often causing `zimdiff` outputs for a `30 MB` callsign ZIM to balloon to **3–10 MB**—larger than transferring a structured JSON delta by an order of magnitude.
3. **2× Storage & I/O on Mobile:** Applying `zimpatch` locally requires holding the old `.zim`, the patch, and writing a complete new `.zim` simultaneously (`~2×` file size peak disk I/O), which drains batteries and stresses constrained phone storage.
4. **Small Whole-File Footprints:** Because HamZIM volatile packs are tiny (`ham_live` = `5–8 MB`, `ham_callsigns_us` = `25–35 MB`), replacing the whole `.zim` once a week on broadband/Wi-Fi takes seconds and keeps content-addressed BLAKE3 roots cleanly versioned.

### 5.2 Recommended 3-Track Update Architecture

| Track | Schedule | Compute Cost | Artifacts Emitted | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Track 1 — Daily Fast-Lane** *(Optional)* | Daily `06:00 UTC` (Mon–Sat) | `$0/mo` (Git/CI cron or small Docker cron, `< 60 s`) | `ham_delta_YYYYMMDD.hamdelta.json.gz` (`< 150 KB`, Ed25519-signed) | Captures Winlink RMS status changes and FCC ULS **daily transaction ZIPs** (`l_amat` / daily diffs) for mobile SQLite clients & narrowband/HF links. |
| **Track 2 — Weekly Full Batch** | Sunday `08:00 UTC` (after FCC weekly dump) | `$0/mo` (CPU-only, `~3–5 min`, **zero GPU/Spot VMs**) | `ham_live_<region>.zim`, `ham_callsigns_us.zim`, `ham_db.sqlite` (`.zst` compressed ~18–25 MB), cumulative weekly `.hamdelta.json.gz`, signed `catalog.json` | Canonical weekly baseline for Kiwix/Web pure-ZIM users, Iroh mesh seeders, and fresh mobile installs. |
| **Track 3 — Quarterly Static Batch** | Jan/Apr/Jul/Oct `01` | `$0/mo` (CPU-only, `~5 min`) | `ham_static_<region>.zim` (+ updated static tables in `ham_db.sqlite`) | Low-churn SOTA summits, FCC ASR towers, counties, ARRL/CQ/ITU zones, FCC M3 polygons. |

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
  "sources": ["fcc_uls_daily", "winlink_rms", "hearham"],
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
  id TEXT PRIMARY KEY,          -- e.g. 'hh:12345', 'wl:W1AW-10', 'sota:W4C/CM-001', 'pota:US-0001', 'nwr:KHB36', 'asr:1042100'
  kind TEXT NOT NULL,           -- 'repeater' | 'winlink_rms' | 'sota' | 'pota' | 'nwr' | 'asr_tower'
  callsign TEXT,
  name TEXT NOT NULL,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  elev_m REAL,
  freq_mhz REAL,
  offset_mhz REAL,
  tone_ctcss REAL,
  mode TEXT,                    -- 'FM' | 'DMR' | 'DSTAR' | 'C4FM' | 'VARA_FM' | 'PACKET' | ...
  source TEXT NOT NULL,         -- 'hearham' | 'osm' | 'winlink' | 'sota' | 'pota' | 'nwr' | 'fcc_asr'
  meta_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE stations_rtree USING rtree(
  rowid, min_lon, max_lon, min_lat, max_lat
);

CREATE TABLE callsigns (
  callsign TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  license_class TEXT,           -- 'T' | 'G' | 'E' | 'A' | 'N' | 'C' (club)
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
```

### 6.3 Unified Loopback API Contract (`/api/ham/*`)
HAM-UI calls same-origin `/api/ham/*`. On Mobile Companion / Desktop, the native `127.0.0.1` loopback server answers from `ham_db.sqlite` (`+ user_chirp_channels`). On pure Kiwix/Web (no SQLite backend), a lightweight client adapter (`ham_source_zim.ts`) fulfills the exact same TypeScript interface by fetching `ham_live` tile JSONs and `ham_callsigns_us` prefix shards from the sibling `.zim` via `CatalogComposer`.

| Endpoint | Parameters | Response / SLA |
| :--- | :--- | :--- |
| `GET /api/ham/status` | — | Installed pack versions, `last_delta_seq`, record counts, BYO channel count, staleness flag. |
| `GET /api/ham/stations` | `bbox=minLon,minLat,maxLon,maxLat`, `kinds=...`, `modes=...`, `include_byo=true`, `limit=500` | GeoJSON `FeatureCollection` from `stations_rtree` unioned with `user_chirp_channels` (`< 2 ms` native). |
| `GET /api/ham/callsign` | `q=<prefix_or_text>`, `limit=25` | Matches from `callsigns_fts` (prefix match prioritized; `< 2 ms` native, `< 5 ms` sharded ZIM). |
| `POST /api/ham/byo/chirp` | CHIRP CSV payload | Parses locally, validates rows, replaces or merges into `user_chirp_channels` (never outbound). |
| `GET /api/ham/byo/export.chirp.csv` | `ids=...` | Streams valid CHIRP-formatted CSV ready for radio programming. |

### 6.4 Mobile Background Sync Lifecycle
- **iOS:** Register `BGAppRefreshTask` (daily/weekly Wi-Fi + AC preferred) checking the signed `catalog.json` manifest:
  - If `delta_seq` gap `<= 14` days: download and verify `.hamdelta.json.gz` (`< 150 KB`), apply in a single SQLite `BEGIN IMMEDIATE` transaction, commit `last_delta_seq`.
  - If gap `> 14` days or schema major bump: queue full `ham_db.sqlite.zst` (`~18–25 MB`) download on unmetered Wi-Fi (`URLSessionDownloadTask` background session) and atomically swap DB handle.
- **Android:** Mirror identical logic via `WorkManager` (`NetworkType.UNMETERED` default, optional user toggle for metered/cellular).
- **Offline Grace:** Never interrupt field use if unreachable; show subtle age badge in HAM-UI (`Data age: 9d`).
- **App Store Compliance:** Updating a signed SQLite data file (`ham_db.sqlite` / `.hamdelta.json.gz`) and rendering declarative `openmapzim.ui-profile.v1` JSON contain **zero executable code** and fully comply with Apple App Store Guideline 2.5.2.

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
