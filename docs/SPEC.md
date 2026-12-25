# NoSignalMaps *(formerly TerraZIM)* — Technical Specification (SPEC)

> **Brand Alignment:** Canonical naming, URI schemes, and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical v0.1
- **Target Runtime:** Air-gapped browser (`MapLibre GL JS` + WebGL/Canvas + Web Workers) hosted via Kiwix Desktop / `kiwix-serve` / Project N.O.M.A.D. or static HTTP/PMTiles
- **Companion Docs:** [Product Requirements Document (`PRD.md`)](PRD.md) · [Mesh API Plan (`MESH_API_PLAN.md`)](MESH_API_PLAN.md) · [Mesh API Spec (`MESH_API_SPEC.md`)](MESH_API_SPEC.md) · [Mesh Validation Spec (`MESH_VALIDATION_SPEC.md`)](MESH_VALIDATION_SPEC.md) · [Storage Estimates & Ecosystem Comparison (`STORAGE_ESTIMATES.md`)](STORAGE_ESTIMATES.md)

---

## 1. System Architecture Overview

TerraZIM splits into an **offline Python build toolchain** (`terrazim/`) and a **zero-network client runtime** (`viewer/`):

1. **Fetch (`terrazim/fetch/dem.py`):** Windowed `/vsicurl/` COG/GeoTIFF clipping (with streaming HTTP fallback) expanded by `PILOT_PAD_DEG = 0.015°` so edge tiles never clip source pixels, plus deterministic `backcountry_pois.geojson` generation with 5-digit MGRS coordinates.
2. **Tile Compilation (`terrazim/tiles/`):** Three-tier Web Mercator (`EPSG:3857`) reprojection, `BUF=260` 2-pixel halo buffering, priority compositing, lossless WebP Mapbox Terrain-RGB encoding, and PMTiles v3 packing (`pmtiles` library).
3. **ZIM Packing (`terrazim/zim/`):** Single-file `libzim` (ZIM 6.3) archive assembly with `TileAliaser` BLAKE2b-88bit deduplication, `FRONT_ARTICLE` HTML-only rules, and uncompressed cluster segmentation.
4. **Client Field Viewer (`viewer/`):** Static HTML/JS/TS bundle containing self-hosted MapLibre GL JS, custom `terrazim-relief://` GPU/Canvas shading engine, 3D terrain extrusion, LOS & 1st Fresnel Zone ray-marcher, MGRS/WMM2025 geodesy HUD, optional StreetZIM composability, and pure-JS SQLite3 `.mbtiles` ATAK exporter.

---

## 2. Elevation Tiers, `BUF=260` Halo & Terrain-RGB Pipeline

### 2.1 Elevation Tier Table

| Tier | Source Dataset | Native Spacing | Target Zooms (Global / Pilot) | Tile Stream Path | Fallback / Priority Rule |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Tier 1 (Baseline)** | Copernicus GLO-30 DEM (`Copernicus_DSM_COG_10`) | `~30 m` (1 arc-sec) | `z0–z11` (Pilot: `z8–z11`) | `tiles/terrain-base/{z}/{x}/{y}.webp` | Global coverage; also emitted as `tiles/terrain-30m-compare/{z}/{x}/{y}.webp` (`z14–z15`) for A/B comparison |
| **Tier 2 (Regional)** | USGS 3DEP 1/3 arc-second (`USGS_13_*`) | `~10 m` | `z12–z13` | `tiles/terrain-base/{z}/{x}/{y}.webp` | Composites over Copernicus 30m where available; seamless 30m fallback outside CONUS |
| **Tier 3 (HD Bare-Earth)** | USGS 3DEP 1-meter Bare-Earth LiDAR (`USGS_1M_*`) | `1.0 m` | `z14–z15` (viewer overzoom to `z16+`) | `tiles/terrain-lidar/{z}/{x}/{y}.webp` | Highest priority (`1m -> 10m -> 30m` per-pixel composite) guaranteeing zero nodata holes |

### 2.2 `BUF=260` 2-Pixel Halo Algorithm

Hillshading (`Horn 3×3` finite difference) and slope extraction at tile pixel `(0, 0)` or `(255, 255)` require neighboring elevation values across tile boundaries. Without a pixel halo, reprojecting independent `256×256` tiles introduces boundary clamping errors and visible `1px` seams.

TerraZIM resolves this using a **2-pixel buffered reprojection window (`BUF = 260`)**:

1. Given tile `(z, x, y)` with Web Mercator (`EPSG:3857`) bounding box `[w, s, e, n]` and nominal resolution:
   $$\Delta = \frac{e - w}{256} = \frac{n - s}{256}$$
2. Expand the target reprojection bounds by `2` pixels on all four sides:
   $$w_{\text{buf}} = w - 2\Delta, \quad s_{\text{buf}} = s - 2\Delta, \quad e_{\text{buf}} = e + 2\Delta, \quad n_{\text{buf}} = n + 2\Delta$$
3. Reproject (`rasterio.warp.reproject`, `Resampling.cubic` for continuous DEM surfaces, fallback `bilinear` on edge masks) into a `float32` grid of shape `(260, 260)` using persistent per-worker VRT handles (`GDAL_CACHEMAX=256`).
4. **Priority Compositing (`1m -> 10m -> 30m`):** Initialize the `(260, 260)` buffer with Tier 1 (`cop30`), overwrite valid (`!= NODATA_ELEV` and `> -1000.0`) pixels from Tier 2 (`usgs10m`), and overwrite valid pixels from Tier 3 (`usgs1m`) at `z14–z15`. Any residual nodata cells are filled via parent-tier interpolation, guaranteeing **zero nodata holes**.
5. Crop the inner `[2:258, 2:258]` core to produce the final `(256, 256)` tile array. Because the outer 2px ring was evaluated in continuous `EPSG:3857` space, adjacent tiles share consistent cubic spline derivatives across borders.

### 2.3 Lossless WebP Terrain-RGB Formula

Elevation values $h$ (in meters, clamped to $[-10000.0, +1667721.5]$) are quantized at **$0.1\text{ m}$ vertical resolution** into 24-bit unsigned integer steps and packed into RGB channels:

$$\text{code} = \text{round}\big((h + 10000.0) \times 10\big)$$

$$R = (\text{code} \gg 16) \ \& \ \text{0xFF}, \qquad G = (\text{code} \gg 8) \ \& \ \text{0xFF}, \qquad B = \text{code} \ \& \ \text{0xFF}$$

Inverse client-side decode into `Float32Array`:

$$h(R, G, B) = -10000.0 + (R \times 65536 + G \times 256 + B) \times 0.1$$

- **Encoding Format:** Pillow lossless WebP (`format="WEBP"`, `lossless=True`, `method=4` or `6`).
- **Why Lossless:** Lossy WebP or JPEG compression corrupts least-significant bits in `B` (`0.1 m` steps) and `G` (`25.6 m` steps), creating terraced ringing artifacts in Horn `3×3` gradients and false cliff spikes in LOS ray-marching. Lossless WebP preserves bit-exact `0.1 m` heights at ~35–55% smaller size than uncompressed PNG.

---

## 3. ZIM 6.3 Container Layout & Deduplication

TerraZIM compiles self-contained offline packages using `python-libzim` (`libzim >= 3.6`, ZIM specification 6.3).

### 3.1 Namespace & `FRONT_ARTICLE` Rules

- **Main Entry:** `MAIN_PAGE = "index.html"` (`C` namespace via `libzim.writer.Creator`).
- **`FRONT_ARTICLE` HTML-Only Rule:** Only user-browsable HTML documents (`index.html` and optional companion documentation pages) set `Hint.FRONT_ARTICLE: True`. All binary tile payloads (`tiles/**/*.webp`, `.pbf`), GeoJSON (`data/*.geojson`), JS/CSS bundles, fonts (`fonts/*.woff2`), sprites, and glyphs set `Hint.FRONT_ARTICLE: False`. This prevents Kiwix full-text search and random-article pickers from indexing raw tile URLs.

### 3.2 `TileAliaser` BLAKE2b-88bit Deduplication

Large terrain regions contain flat alluvial floors, water surfaces, or uniform ocean/boundary padding where thousands of tiles carry identical elevation pixels.

1. Before adding a tile payload `data: bytes` at path `path` (e.g., `tiles/terrain-lidar/15/5502/12699.webp`), `TileAliaser` computes a **BLAKE2b 11-byte (88-bit) digest**:
   ```python
   digest = hashlib.blake2b(data, digest_size=11).digest()
   ```
2. If `digest` has already been written at canonical entry `target_path`, `TileAliaser` emits a ZIM **redirect entry** (`creator.add_redirection(path, title, target_path)`) rather than storing duplicate bytes.
3. If unseen, `TileAliaser` stores the canonical blob and records `digest -> path`.

### 3.3 Compression & Cluster Sizing Rules

- **Uncompressed WebP Cluster Rule:** Binary pre-compressed assets (`.webp`, `.png`, `.pbf`, `.woff2`) MUST set `Hint.COMPRESS: False` (`store_compressed = False`). Applying Zstandard/LZMA cluster compression over lossless WebP yields `< 1%` savings while adding CPU decompression latency on every tile pan/zoom.
- **`>= 200 MB` Binary Raw Cluster Rule:** Uncompressed binary blobs are packed into raw ZIM clusters targeting `>= 200 MB` per cluster (or bounded by archive size on pilot builds) via libzim's cluster size configuration (`set_cluster_size` / uncompressed cluster grouping), minimizing seek amplification on low-IOPS microSD cards and USB flash drives.
- **Text/JSON/HTML/JS Assets:** HTML, CSS, JS, JSON (`map-config.json`), and GeoJSON (`backcountry_pois.geojson`) use standard Zstd-compressed ZIM clusters (`Hint.COMPRESS: True`).

---

## 4. StreetZIM Composability Contract

TerraZIM is elevation-first by design and pairs cleanly with **StreetZIM** (OSM vector tiles, road/trail network, buildings, and named POIs) under three supported profiles configured in `map-config.json`:

| Mode | Configuration Contract | Runtime Behavior |
| :--- | :--- | :--- |
| **1. Sibling Discovery (`sibling`)** | `map-config.json` includes `"streetzim": { "mode": "sibling", "candidateUrls": ["../streetzim_*/", "/streetzim/"], "tileTemplate": "tiles/{z}/{x}/{y}.pbf" }`. | TerraZIM probes sibling Kiwix mount paths at startup (strictly `localhost` / same-origin). If detected, it mounts StreetZIM's vector source above TerraZIM's hillshade layer (`road`, `path`, `water`, `place` labels). If absent, it gracefully falls back to bundled `backcountryPois`. |
| **2. Bundled Vector/POI Layer (`bundled`)** | Build-time CLI flag (`--bundle-streetzim <pmtiles\|mbtiles>`) embeds clipped OSM trail/road/water PBFs or `backcountry_pois.geojson` directly inside `terrazim_*.zim`. | Single `.zim` file contains both 1m Terrain-RGB and vector trail/road overlays with zero sibling dependency. |
| **3. Hybrid Profile (`hybrid`)** | External `terrazim_*_terrain.pmtiles` + `streetzim_*.zim` (or `streetzim.pmtiles`) wired via `map-config.json` `sources` block. | Allows sharing one multi-state StreetZIM road/POI pack across multiple high-resolution 1m LiDAR TerraZIM valley/county packs without duplicating vector geometry. |

---

## 5. Client-Side `terrazim-relief://` Shader & 3D Extrusion Spec

The browser viewer registers a custom MapLibre GL protocol `terrazim-relief://{mode}/{az}/{el}/{exag}/{minE}/{maxE}/{multi}/{z}/{x}/{y}` (or decodes cached `Float32Array` grids directly into an offscreen/WebGL canvas tile).

### 5.1 Tile Decode & Float32 LRU Cache

- Incoming `256×256` lossless WebP tiles are decoded via `createImageBitmap` / OffscreenCanvas into RGBA bytes, converted via the Terrain-RGB formula into a `Float32Array(256 * 256)` meter array, and stored in an **LRU cache** (`maxEntries >= 256` tiles, `~64 MB` RAM budget).
- Neighboring 1-pixel edge strips (from adjacent cached tiles when available, or edge-clamped at bounds) feed the `3×3` stencil so shader updates (`az`, `el`, `exag`, `mode`, `minE`, `maxE`) recompute pixels directly from memory in `< 16 ms` without touching ZIM/PMTiles storage.

### 5.2 Horn 3×3 Gradient & Multi-Directional Hillshade

For pixel $(i, j)$ with 8-connected elevation neighborhood $z_{0..8}$ (`z4` center) and Web Mercator ground sample distance at tile zoom $z$ and center latitude $\phi$:

$$\text{gsd} = \frac{40075016.686 \cdot \cos(\phi)}{256 \cdot 2^z}$$

Using **Horn's weighted central difference** scaled by user **Z-Exaggeration** $E \in [1, 25]$:

$$\frac{\partial z}{\partial x} = E \cdot \frac{(z_2 + 2z_5 + z_8) - (z_0 + 2z_3 + z_6)}{8 \cdot \text{gsd}}, \qquad \frac{\partial z}{\partial y} = E \cdot \frac{(z_6 + 2z_7 + z_8) - (z_0 + 2z_1 + z_2)}{8 \cdot \text{gsd}}$$

Surface **slope angle** (in radians / degrees):

$$\sigma = \arctan\left(\sqrt{\left(\frac{\partial z}{\partial x}\right)^2 + \left(\frac{\partial z}{\partial y}\right)^2}\right), \qquad \sigma_{\text{deg}} = \sigma \cdot \frac{180}{\pi}$$

Surface **aspect** $\alpha$ and illumination intensity $I$ for sun zenith $\theta_z = 90^\circ - \text{sunElev}$ and azimuth $\theta_a$ (clockwise from North, converted to math angle):

$$I(\theta_a, \theta_z) = \text{clamp}_{[0,1]}\Big(\cos(\theta_z)\cos(\sigma) + \sin(\theta_z)\sin(\sigma)\cos(\theta_a - \alpha)\Big)$$

When **Multi-Directional Hillshade** is enabled, four weighted solar azimuths ($\theta_a, \theta_a - 45^\circ, \theta_a + 45^\circ, \theta_a + 180^\circ$) are blended (`0.55, 0.20, 0.20, 0.05`) to prevent deep north-wall canyons (e.g., Tenaya Canyon or Upper Yosemite Falls) from crushing into featureless black shadow while preserving primary directional relief.

### 5.3 Rendering Modes & 3D Mesh Extrusion

1. **Topographic Relief (`relief`):** Normalizes $h$ against user-adjustable $[h_{\min}, h_{\max}]$ elevation stretch across a terrain-calibrated hypsometric ramp (valley meadow olive -> granite buff -> alpine slate -> summit snow-grey) modulated by hillshade $I$.
2. **Slope Angle (`slope`):** Maps $\sigma_{\text{deg}}$ directly to field safety bands: `< 10°` flat campable/drivable (emerald/sage), `10°–25°` moderate grade (amber), `25°–35°` steep scree/avalanche threshold (orange-red), `> 35°` cliff/technical wall (crimson/magenta), blended lightly with hillshade for micro-ledge legibility.
3. **Bare-Earth Mono (`mono`):** Pure high-contrast grayscale LiDAR micro-relief highlighting subtle gullies, talus fans, old road cuts, and drainage channels.
4. **3D Mesh Extrusion:** MapLibre's `map.setTerrain({ source: 'terrain-dem', exaggeration })` consumes the same `terrain-rgb` source at `maxPitch: 75–80°`, while draping the live `terrazim-relief://` raster layer and `backcountry_pois.geojson` labels over the 3D surface.

---

## 6. Client-Side Line-of-Sight (LOS) & 1st Fresnel Zone Profiler

The offline LOS tool (`viewer/src/tools/los.ts`) executes **pure client-side ray-marching** over the cached/decoded Terrain-RGB Float32 elevation grid between Observer $A(\lambda_A, \phi_A, h_{\text{AGL},A})$ and Target $B(\lambda_B, \phi_B, h_{\text{AGL},B})$:

1. **Geodesic / Mercator Sampling:** Computes total path distance $D$ (meters, Haversine/WGS84) and samples $N = \text{clamp}(256, \lceil D / 5\text{ m}\rceil, 1024)$ evenly spaced points $d_k \in [0, D]$.
2. **Effective Earth Curvature ($k = 4/3$ RF refraction):** At distance $d_k$ from $A$, atmospheric refraction and Earth bulge introduce an apparent terrain rise:
   $$\Delta h_{\text{earth}}(d_k) = \frac{d_k (D - d_k)}{2 \cdot k \cdot R_e}, \qquad k = \frac{4}{3}, \; R_e = 6{,}371{,}000\text{ m}$$
   Effective terrain elevation: $h_{\text{eff}}(d_k) = h_{\text{DEM}}(d_k) + \Delta h_{\text{earth}}(d_k)$.
3. **Direct Ray Elevation:**
   $$h_{\text{ray}}(d_k) = (h_A + h_{\text{AGL},A}) + \frac{d_k}{D}\big((h_B + h_{\text{AGL},B}) - (h_A + h_{\text{AGL},A})\big)$$
4. **1st Fresnel Zone Radius ($r_1$):** For carrier frequency $f_{\text{Hz}}$ ($\lambda = c / f_{\text{Hz}}$):
   $$r_1(d_k) = \sqrt{\frac{\lambda \cdot d_k \cdot (D - d_k)}{D}}$$
5. **Clearance Verdict:**
   - **Clear Optical + RF:** $h_{\text{ray}}(d_k) - 0.6 \cdot r_1(d_k) > h_{\text{eff}}(d_k)$ across all interior samples (`60%` 1st Fresnel clearance rule).
   - **Marginal (Optical Clear, RF Grazing):** $h_{\text{ray}}(d_k) > h_{\text{eff}}(d_k)$ everywhere, but terrain penetrates $0.6 \cdot r_1(d_k)$.
   - **Obstructed:** $\exists k: h_{\text{eff}}(d_k) \ge h_{\text{ray}}(d_k)$; reports worst obstruction coordinates, MGRS, distance from $A$, and required mast height increase.

---

## 7. Offline Pure-JS SQLite3 `.mbtiles` ATAK Exporter Binary Spec

To eliminate T.REX Map Server and online MOBAC scraping, TerraZIM embeds a zero-dependency pure-JS/TS SQLite3 file builder (`viewer/src/tools/mbtiles-exporter.ts` or equivalent module) that constructs a valid **SQLite format 3** database in an `ArrayBuffer`/`Uint8Array` directly in browser memory:

### 7.1 SQLite3 Binary Format & Schema

- **Header (`100 bytes`):** `"SQLite format 3\0"` magic header, page size (`4096` bytes), format write/read versions (`1`, `1`), UTF-8 encoding (`1`), and valid B-tree interior/leaf page serialization (`0x0D` table leaf, `0x05` table interior, `0x0A` index leaf for `tile_index` / `metadata` PKs) passing standard `sqlite3` `PRAGMA integrity_check`.
- **Required MBTiles 1.3 Tables:**
  - `CREATE TABLE metadata (name text, value text);`
  - `CREATE TABLE tiles (zoom_level integer, tile_column integer, tile_row integer, tile_data blob);`
  - `CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row);`

### 7.2 Mandatory `metadata` Rows & TMS Y-Flip

| Metadata Key | Example Value |
| :--- | :--- |
| `name` | `TerraZIM Yosemite Valley (1m Relief)` |
| `type` | `baselayer` |
| `version` | `1.3` |
| `description` | `Offline 1m LiDAR hillshade/slope export from TerraZIM` |
| `format` | `png` (or `webp` for ATAK >= 4.x) |
| `bounds` | `-119.65,37.70,-119.50,37.78` |
| `center` | `-119.585,37.738,14` |
| `minzoom` | `12` |
| `maxzoom` | `15` |

- **TMS Y-Flip Rule:** Slippy-map XYZ tile coordinates `(z, x, y_xyz)` MUST be flipped to MBTiles TMS `tile_row`:
  $$\text{tile\_row} = (2^z - 1) - y_{\text{xyz}}, \qquad \text{tile\_column} = x$$
- **Rendered Payloads:** Each exported tile is rendered client-side using the user's active shader settings (sun azimuth, elevation, mode, optional StreetZIM/POI labels) into crisp `256×256` RGBA PNG/WebP blobs so ATAK EUDs display exact micro-terrain relief natively without requiring ATAK to run a terrain shader.

---

## 8. Automated Verification & CI Gate Specification

All commits must pass the four automated verification gates in `tests/`:

1. **Terrain-RGB & Halo Integrity (`tests/test_terrain_rgb.py`):**
   - Verifies `-10000.0 + (R*65536 + G*256 + B)*0.1` encode/decode error `<= 0.05 m` across `[-400 m, +6000 m]`.
   - Verifies `BUF=260` adjacent tile edge continuity and zero `NODATA_ELEV` leaks after 3-tier priority compositing.
   - Confirms lossless WebP bit-exactness.
2. **ZIM 6.3 & PMTiles Packing (`tests/test_zim_and_pmtiles.py`):**
   - Verifies `pmtiles` v3 reader lookup for pilot tiles (`terrain-base`, `terrain-lidar`, `terrain-30m-compare`).
   - Opens `.zim` via `libzim.Archive`, verifies `main_entry == "index.html"`, asserts zero non-HTML entries are marked `FRONT_ARTICLE`, and confirms `TileAliaser` BLAKE2b-88bit redirects deduplicate identical tiles.
3. **Storage Sizing Model (`tests/test_storage_model.py`):**
   - Verifies all 5 geographic scales (`500 km²`, `3,500 km²`, `150,000 km²`, `1,200,000 km²`, `8,000,000 km²`), monotonic scaling invariants, and pilot calibration consistency with `docs/storage_estimates.json`.
4. **Air-Gapped End-to-End Viewer & ATAK Export (`tests/test_viewer_e2e.py`):**
   - Serves built viewer locally over `127.0.0.1` in headless Chromium (`Playwright`) with a route blocker denying every non-localhost URL (`0` external requests, `0` console/page errors).
   - Drives sun azimuth/elevation/mode/3D controls, executes an LOS + Fresnel profile check (e.g., Sentinel Dome -> Camp 4 / Half Dome), asserts MGRS/WMM2025 HUD updates, triggers the offline pure-JS `.mbtiles` export download, and opens the downloaded `.mbtiles` file with Python `sqlite3` to verify `PRAGMA integrity_check == ok`, `metadata` rows, and TMS-flipped `tiles` blobs.
5. **ATAK 5.x Plugin & Mobile Companion Scaffolds (`tests/test_mobile_and_plugin_scaffolds.py`):**
   - Parses `plugins/atak-terrazim/app/src/main/AndroidManifest.xml` and `assets/plugin.xml` via `xml.etree.ElementTree`, asserting `com.atakmap.app@5.3.0.CIV` and `com.terrazim.atak.TerraZimPluginLifecycle`.
   - Verifies Gradle `org.kiwix:libzim`, `arm64-v8a`, `useLegacyPackaging = false`, JDK 17, and TAK.gov signing config; checks all 5 Kotlin classes and `apps/mobile-companion` `package.json`, `capacitor.config.ts`, and TypeScript modules.
6. **BLAKE3 Integrity & Mesh Bandwidth Policy Engine (`tests/test_mesh_blake3_and_policy.py`):**
   - Verifies official BLAKE3 test vectors, 1 KiB chunk Merkle tree verification, compact `iroh_ticket` format, `effective_ip` LAN/mDNS exemption & WAN spoofing guard, token-bucket caps, rolling daily/monthly quotas, `ZoneInfo` overnight schedules & same-day overlap rejection, LEDBAT RTT/AIMD guard, and `/openmapzim/bwprobe/1` policy lock.
7. **Self-Hosted Mesh Container API & Deploy Gate (`tests/test_mesh_api_and_deploy.py`):**
   - Exercises `/api/mesh/*` across `openmapzim-node` (`:8093`) and `terrazim-slicer` (`:8092` paired proxy + standalone embedded modes), raw binary `206` range passthrough, `400`/`404`/`409`/`416`/`422`/`429`/`502` validation, persistence across restart, `deploy/seeder-node/` Compose/nginx validation (`docker compose config --quiet`), and R1 documentation consistency.
8. **Offline Operator Dashboard Playwright E2E (`tests/test_mesh_dashboard_e2e.py`):**
   - Serves `site/mesh/` + live `/api/mesh/*` over `127.0.0.1` with strict non-localhost request blocking (`0` external requests, `0` console/page errors, `0` broken images, `0` horizontal overflow at `1440×900` & `390×844`), verifying live telemetry, BLAKE3 chunk verification, runtime control persistence across reload, and locked `bwprobe` feedback.

---

## 9. Mission Slicer REST API (`/api/mission/*`)

The Mission Slicer service slices an operator-defined AOI (`bbox` or GeoJSON `polygon`) out of pre-compiled regional/CONUS `Terrain-RGB` stores into field-ready `.zip` Data Packages without re-fetching upstream USGS/Copernicus COGs:

| Method & Path | Request Payload / Query | Response & Behavior |
| :--- | :--- | :--- |
| `GET /api/mission/health` | — | Returns `200 OK` JSON `{ "status": "ok", "tiers": ["30m","10m","1m"], "max_area_km2": 2500, "tak_connected": true }` confirming available terrain datasets and TAK Server Marti connectivity. |
| `POST /api/mission/estimate` | `{ "mission_name": str, "bbox": [w, s, e, n], "polygon"?: [[lon,lat]...], "max_zoom": 15 }` | Returns JSON byte/time budget `{ "tile_count", "estimated_zim_bytes", "estimated_mbtiles_bytes", "estimated_zip_bytes", "estimated_build_seconds" }` prior to slicing. |
| `POST /api/mission/slice` | `{ "mission_name": str, "bbox": [w, s, e, n], "polygon"?: [...], "max_zoom": 15, "shader_mode"?: "topo_sun"\|"slope"\|"bare_mono", "include_zim": true, "include_mbtiles": true }` | Streams `application/zip` (`Content-Disposition: attachment; filename="<mission>.zip"`) containing `MANIFEST/manifest.xml` (v2), `<mission>.zim`, `<mission>_relief.mbtiles`, and `overlays/<mission>_pois.kml`. |
| `POST /api/mission/push-tak` | `{ "mission_name": str, "tak_mission": str, "bbox": [w, s, e, n], "channels"?: [str], ... }` | Slices the mission Data Package on the server and uploads the resulting `.zip` via TAK Server Marti API (`POST /Marti/sync/missionupload` + `PUT /Marti/api/missions/{name}/contents`), returning the SHA-256 content hash for EUD Mission Sync. |

---

## 10. TAK Data Package `MANIFEST/manifest.xml` v2 Schema

Every Mission Slicer `.zip` package ships a version-2 ATAK/iTAK `MissionPackageManifest` (`terrazim/mission/slicer.py:build_tak_manifest_xml`) with `onReceiveImport="true"` and `<Content ignore="false" zipEntry="..."/>` entries so TAK Server Mission Sync delivers `.mbtiles`, `.kml`, `.zim`, and `terrazim_mission.json` to EUDs cleanly:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<MissionPackageManifest version="2">
  <Configuration>
    <Parameter name="uid" value="terrazim-mission-yosemite-01"/>
    <Parameter name="name" value="TerraZIM Yosemite Valley"/>
    <Parameter name="onReceiveImport" value="true"/>
    <Parameter name="onReceiveDelete" value="false"/>
  </Configuration>
  <Contents>
    <Content ignore="false" zipEntry="yosemite.zim"/>
    <Content ignore="false" zipEntry="yosemite_relief.mbtiles"/>
    <Content ignore="false" zipEntry="yosemite_pois.kml"/>
    <Content ignore="false" zipEntry="terrazim_mission.json"/>
  </Contents>
</MissionPackageManifest>
```

---

## 11. Android ATAK 5.x Plugin SPI Wiring (`plugins/atak-terrazim/`)

- **SPI & Manifest Discovery:** `app/src/main/AndroidManifest.xml` declares `<meta-data android:name="plugin-api" android:value="com.atakmap.app@5.3.0.CIV"/>` and the `com.atakmap.app.component` discovery intent-filter. `app/src/main/assets/plugin.xml` binds `gov.tak.api.plugin.IPlugin` to `com.terrazim.atak.TerraZimPluginLifecycle`.
- **Native ABI & 16 KB Page Alignment:** `app/build.gradle.kts` targets JDK 17 (`minSdk = 26`, `targetSdk = 34`, `abiFilters += "arm64-v8a"`), enables `packaging { jniLibs { useLegacyPackaging = false } }` for Android 15+ 16 KB page alignment and `mmap` ZIM seeks, links `org.kiwix:libzim:4.1.0` (noting matching ABI/version alignment if `org.kiwix:libkiwix` is added), and defines the TAK.gov `atak-gradle-takdev` signing block.
- **In-Process ZIM WebView (`TerraZimDropDownReceiver`):** Intercepts `https://terrazim.local/...` requests via `WebViewClient.shouldInterceptRequest`, resolving entries (and `TileAliaser` redirects) directly from `org.kiwix.libzim.Archive` with external network access blocked (`HTTP 403`). Exposes `@JavascriptInterface AtakBridge` (`getMapCenterJson()`, `getCotMarkersGeoJson()`, `panAtakTo(lat, lon)`) to overlay live CoT team markers in 3D.
- **Native Elevation (`TerraZimElevationSource`):** Registers with `ElevationManager` to decode `tiles/terrain-lidar/15/{x}/{y}.webp` (fallback `tiles/terrain-base/13/{x}/{y}.webp`) using $-10000.0 + (R \times 65536 + G \times 256 + B) \times 0.1$.
- **Data Package Watcher (`MissionPackageZimListener`):** Monitors `/atak/tools/datapackage/` via `FileObserver` and ATAK `AtakBroadcast` (`IMPORT_COMPLETE` / `PACKAGE_RECEIVED`) to extract `*.zim` from incoming Mission `.zip` packages, and includes a `POST /api/mission/slice` client for pre-mission staging.

---

## 12. iOS / iTAK & Android Companion Workflow (`apps/mobile-companion/`)

Because Apple iOS prohibits third-party dynamic plugins inside **iTAK**, TerraZIM ships a cross-platform Capacitor + MapLibre GL companion (`org.terrazim.companion`) using `@capacitor/core`, `@capacitor/filesystem`, and `@capacitor/share`:

1. **Mission Discovery or Polygon Slice:** The operator either lists/downloads an active `.zip` Data Package from TAK Server Marti (`src/tak_marti_client.ts`) or selects a polygon on MapLibre GL to call `POST /api/mission/slice` (`src/mission_sync.ts`).
2. **Split Ingestion (`MissionSyncCoordinator`):** Unpacks the `.zip` archive in-memory via Web `DecompressionStream`:
   - `*.zim` is saved into `ZimStorageCatalog` (`Directory.Data/terrazim/missions/`) for offline 3D LiDAR, slope, and Fresnel LOS inside Companion (or handed off to **Kiwix iOS** via `Share.share`).
   - `*.mbtiles` and `*.kml` are written to `Directory.Documents/TerraZIM/` and pushed via the native **iOS Share Sheet** (or **Android Intent**) straight into **iTAK** / **ATAK** for native 2D tactical map & CoT overlay use.

---

## 13. `openmapzim-node` Mesh Control API & Operator Dashboard (`/mesh/`)

For self-hosted Self-Hosted Seeder / Project N.O.M.A.D. deployments (`deploy/seeder-node/docker-compose.yml`), TerraZIM pairs **`openmapzim-node`** (`:8093`, `terrazim/mesh/`, `Dockerfile.openmapzim`) with **`terrazim-slicer`** (`:8092`, `terrazim/mission/server.py`) and **`terrazim-web`** (`:8091 -> 80`, `nginx.conf`). See [`docs/MESH_API_SPEC.md`](MESH_API_SPEC.md) for the authoritative schemas and error contract (`docs/MESH_API_PLAN.md` for architecture/wave sequencing, `docs/MESH_VALIDATION_SPEC.md` for the verification matrix).

### 13.1 Service Topology & Interoperability
- **`openmapzim-node` (`:8093`):** Runs `MeshNodeService` over read-only `./downloads`, `./demo`, `./pisgah`, `./zion`, `./bryce`, and `./slicer-cache` mounts plus a read-write `./mesh-state:/srv/mesh-state` bind mount (`node_key.json`, `mesh_config.json`, `mesh_state.json`, `blake3_cache.json`). Defaults to `OPENMAPZIM_RELAY_MODE=disabled` and `OPENMAPZIM_NETWORK_MODE=lan_mdns`.
- **`terrazim-slicer` (`:8092`):** When `OPENMAPZIM_NODE_URL=http://openmapzim-node:8093` is set (paired mode), proxies `/api/mesh/*` upstream, enriches `summary`/`storage`/`stats` with `slicer_metrics`, executes raw binary `206` range passthrough on `/api/mesh/blobs/<blake3_root>/range`, and best-effort posts `.zip` slice telemetry to `POST /api/mesh/transfers/record` (returning `200` `status: "degraded"` on `/api/mesh/health` and `502 UPSTREAM_NODE_UNREACHABLE` elsewhere if upstream is down). When `openmapzim_node_url is None` (standalone mode), runs an in-process `MeshNodeService` with isolated state.
- **`terrazim-web` (`:8091`):** Routes `/mesh` -> `301 /mesh/`, `/mesh/` -> `/srv/site/mesh/` (`site/mesh/`), `/api/mesh/` -> `terrazim-slicer:8092`, `/api/node/` -> `openmapzim-node:8093/api/mesh/`, and `/api/` -> `terrazim-slicer:8092` with `X-Real-IP $remote_addr`.

### 13.2 Core Invariants
- **BLAKE3 Verification & Compact Tickets:** Archive roots use 32-byte (64-hex) BLAKE3 hashes verified in 1 KiB chunks outside the state `RLock` (`GET /api/mesh/blobs/<blake3_root>/verify`); tickets follow `iroh://<short_id>@<advertised_addr>/<blake3_root>`.
- **Reverse-Proxy-Aware LAN/mDNS Exemption:** Evaluates RFC1918/link-local/loopback status on `effective_ip` (resolving `X-Real-IP` / `X-Forwarded-For` when `client_address[0]` is loopback/Docker-bridge), preventing WAN clients from spoofing `X-TerraZIM-Transport: lan_mdns`.
- **Bandwidth & Probe Controls:** Enforces token-bucket caps, rolling daily/monthly WAN quotas (`429 QUOTA_EXHAUSTED`), `ZoneInfo` time-of-day schedules (with overnight wrap-around and same-day overlap `422` rejection), LEDBAT passive QUIC RTT/AIMD backoff, `P0`/`P1`/`P2` queues, and a strict **`409 Conflict`** lock on `/openmapzim/bwprobe/1` in `RelayMode::Disabled`, `airgapped`, `lan_mdns`, and `metered` modes.
- **Offline `.zim` Viewer Isolation:** The Operator Dashboard lives strictly in `site/mesh/` and never modifies `viewer/` or `viewer/dist/` (`< 1.5 MB`, `0` external network calls).
