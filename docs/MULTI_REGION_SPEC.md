# NoSignalMaps Forge *(formerly TerraZIM)* — Multi-Region Build, Streaming & Cloud Scaling Specification

> **Brand Alignment:** Canonical naming (`nosignalmaps-forge`, `nosignal_terrain_*.zim`) and legacy aliases (`terrazim`, `terrazim_*.zim`) are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical v0.1
- **Scope:** Scaling TerraZIM beyond the Yosemite Valley pilot (`117.4 km²`) to National Forests (`3,500–8,000 km²`), US States (`150,000 km²`), Multi-State Waves, and full CONUS (`8.0M km²`).
- **Companion Docs:** [Technical Specification (`SPEC.md`)](SPEC.md) · [Storage Estimates (`STORAGE_ESTIMATES.md`)](STORAGE_ESTIMATES.md) · [Product Requirements (`PRD.md`)](PRD.md)

---

## 1. Dynamic Multi-Source Elevation Discovery & Deduplication

Hardcoded GeoTIFF URLs in `terrazim/config.py` suffice only for the Yosemite pilot. Multi-region builds resolve all three elevation tiers dynamically from a region bounding box `(west, south, east, north)` expanded by `PAD_DEG = 0.015°` so `BUF = 260` 2-pixel halos never clip at boundary edges.

### 1.1 Copernicus GLO-30 DEM (`~30 m`, `1° × 1°` Dynamic Resolver)

- **Bucket & Grid:** Public AWS Open Data COG bucket `https://copernicus-dem-30m.s3.amazonaws.com/`.
- **Cell Enumeration:** For integer degrees $\lambda_{\text{sw}} \in [\lfloor W \rfloor, \lfloor E \rfloor]$ and $\phi_{\text{sw}} \in [\lfloor S \rfloor, \lfloor N \rfloor]$, construct the canonical `1° × 1°` Copernicus tile key:
  ```text
  Copernicus_DSM_COG_10_{N|S}{abs(lat):02d}_00_{E|W}{abs(lon):03d}_00_DEM/
  Copernicus_DSM_COG_10_{N|S}{abs(lat):02d}_00_{E|W}{abs(lon):03d}_00_DEM.tif
  ```
  Example (`us-nc-pisgah`, `(-82.90, 35.22, -82.68, 35.38)`): resolves `N35_00_W083_00`.
- **Handling Ocean / Missing Cells:** Open-ocean or void `1° × 1°` cells return `HTTP 404` on `/vsicurl/` `HEAD` probe and are skipped gracefully (zero-elevation ocean mask fallback).

### 1.2 USGS TNM API (`~10 m` & `1 m` LiDAR Discovery + Newest-Revision Deduplication)

Both CONUS high-resolution tiers are discovered dynamically via the USGS National Map Access API (`https://tnmaccess.nationalmap.gov/api/v1/products`) filtered by `bbox=w,s,e,n` and `prodFormats=GeoTIFF`, paginated (`max=100`, `offset=...`):

| Tier | TNM Dataset Name | Grid Unit | Deduplication Key | Newest-Revision Selection |
| :--- | :--- | :--- | :--- | :--- |
| **Tier 2 (`~10 m`)** | `National Elevation Dataset (NED) 1/3 arc-second` / `1/3 arc-second DEM` | `1° × 1°` cell (`n{N:02d}w{W:03d}`) | `(grid_lat, grid_lon)` parsed from `title`/`downloadURL` | Sort by `(publicationDate, lastUpdated, filename_date)` descending; keep only the newest GeoTIFF per `1° × 1°` cell. |
| **Tier 3 (`1 m`)** | `Digital Elevation Model (DEM) 1 meter` (`USGS_1M_*`) | `10 km × 10 km` UTM tile (`{utm_zone}_x{XX}y{YYY}`) | `(utm_zone, x_tile, y_tile)` + IoU footprint check (`>= 0.90` overlap) | Overlapping historical vs. recent 3DEP QL1/QL2 projects are ranked by `publicationDate` / project year (`YYYY`) descending so newer bare-earth collects supersede older surveys without duplicate tile reads. |

- **Access Pattern:** GeoTIFFs are queried via GDAL `/vsicurl/` (`GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR`, `GDAL_HTTP_TIMEOUT=30`, `GDAL_HTTP_MAX_RETRY=3`, `GDAL_CACHEMAX=256`, `MAX_OPEN_HANDLES=64`) or clipped per-chunk to local scratch and unlinked immediately after tile encoding.

---

## 2. Chunked Streaming Builder (`0.12°`–`0.25°` Windows, `< 4 GiB` Scratch Ceiling)

Materializing an entire state's raw 1m LiDAR GeoTIFFs simultaneously would require `80–350 GiB` of disk—exceeding the build host's **`57 GiB` free `/` partition** and inflating cloud boot-disk costs. TerraZIM therefore executes builds in **bounded geographic streaming chunks**:

1. **Chunk Partitioning:** Split the target region bbox into non-overlapping core tiles of **`0.12°` to `0.25°`** per side:
   - **`0.12° × 0.12°`** (`~13 km × 11 km` at `38° N`): Dense 1m LiDAR mountain corridors (Pisgah NF, Yosemite, Front Range).
   - **`0.20° × 0.20°`** (`~22 km × 17 km`): Mixed state terrain with selective LiDAR.
   - **`0.25° × 0.25°`** (`~28 km × 22 km`): Arid/plains/30m-only regions.
2. **Overlap Padding (`0.015°`):** Each chunk fetch window expands by `PAD_DEG = 0.015°` so `BUF = 260` 2-pixel cubic halos and Horn `3×3` gradients remain bit-identical across chunk seams.
3. **Deterministic Streaming Lifecycle (Per Chunk):**
   ```text
   [1. Clip/VRT chunk DEMs] -> [2. Render z12–z15 WebP Terrain-RGB + BUF=260]
         -> [3. Stream into PMTiles/ZIM staging + TileAliaser BLAKE2b-88bit]
         -> [4. Unlink chunk scratch GeoTIFFs] -> [5. Advance to next chunk]
   ```
4. **Overview Pyramid Pass (`z0–z11`):** Executed once over Copernicus `30 m` COGs directly in memory/streaming window (`< 256 MiB` scratch), decoupled from `z12–z15` chunk storage.
5. **Hard Scratch Ceiling (`< 4 GiB`):** At most `1` active chunk's clipped GeoTIFFs (`150–650 MiB` peak) plus worker GDAL caches (`16 workers × 256 MiB` RAM, zero disk spill) exist at any moment. Total ephemeral scratch stays strictly **`< 4 GiB`**, leaving `> 50 GiB` free on the remote build host's `57 GiB` `/` filesystem even during multi-hour state builds.

---

## 3. Selective 1m LiDAR Ruggedness Mask (`--selective-lidar-slope-deg`)

Full-state 1m LiDAR (`z14–z15`) emits ~1.34 tiles/km² (`~51.5 KB/km²`), which dominates multi-state and CONUS archive sizes even across flat agricultural plains, salt flats, or open water where `10 m` DEM (`z13`) already captures all navigational relief.

### 3.1 Slope-Gated Masking & Parent-Zoom Fallback

- **CLI Flag:** `--selective-lidar-slope-deg <float>` (default `0.0` for full 1m LiDAR on pilot/NF builds; recommended `5.0°`–`8.0°` for full states and CONUS waves).
- **Pre-Pass Evaluation:** For every `z14` tile footprint `(14, x, y)` in the active chunk:
  1. Compute local slope $\sigma_{\text{deg}}$ from the **Tier 2 `10 m` DEM** (or Tier 1 `30 m` outside CONUS) using Horn `3×3` central differences (`SPEC.md` §5.2).
  2. Dilate the active mask by **1 `z14` tile neighbor** in all 8 directions so ridge crests, cliff rims, canyon lips, and valley floor transitions retain full `1 m` boundary continuity.
  3. **Gate Decision:**
     - If `max(slope_deg) >= --selective-lidar-slope-deg` (or `--selective-lidar-slope-deg == 0`): render `z14` and all `4` child `z15` tiles in `tiles/terrain-lidar/{z}/{x}/{y}.webp` using `1m -> 10m -> 30m` priority compositing.
     - Otherwise: skip `z14–z15` generation for that tile and record a parent-fallback coverage bitmask in `manifest.json`.
- **Viewer Runtime Behavior:** MapLibre GL's `terrain-lidar` / `terrazim-relief://` pipeline checks tile availability and seamlessly **overzooms `z13` `10 m` `terrain-base`** tiles (or `z11` `30 m` outside CONUS) in flat areas, eliminating `60–85%` of `z14–z15` storage with zero visual seams or nodata holes.

---

## 4. StreetZIM Sibling OpenMapTiles MVT Draping Contract

TerraZIM is an **elevation-first** terrain compiler and explicitly **MUST NOT** re-parse OpenStreetMap PBF extracts, compile duplicate OpenMapTiles vector layers, or build duplicate OSRM/Valhalla routing graphs (already shipped in StreetZIM at `137 MB` DC / `2.93 GB` CA / `34.88 GB` CONUS).

### 4.1 `map-config.json` Composability Contract (`terrazim.map-config.v1`)

1. **Sibling MVT Discovery (`mode: "sibling_probe"`, default for multi-region builds):**
   - TerraZIM writes `"streetzim": { "mode": "sibling_probe", "sibling_candidates": ["../streetzim_<region>/map-config.json", "../streetzim/map-config.json", "/content/streetzim/map-config.json"], "vectorMaxZoom": 14 }`.
   - At runtime inside `kiwix-serve` / Kiwix Desktop / Project N.O.M.A.D., the air-gapped viewer probes only same-origin `localhost` / Kiwix mount sibling URLs (`0` external requests).
   - When a sibling StreetZIM archive is mounted, MapLibre attaches StreetZIM's OpenMapTiles MVT vector source (`tiles/{z}/{x}/{y}.pbf`) **draped directly over TerraZIM's `3D terrain-dem` mesh and `terrazim-relief://` hillshade/slope layer** (roads, trails, hydrology, contour/peak labels, buildings).
   - When no sibling StreetZIM archive is present, TerraZIM renders terrain + bundled `data/backcountry_pois.geojson` cleanly with zero errors.
2. **Bundled Vector (`mode: "bundled"`):** Optional `--bundle-streetzim` / `--vector-tiles-dir` embeds lightweight clipped trail/road MVT tiles for standalone NF/tactical `.zim` packs.
3. **Hybrid (`mode: "hybrid"`):** One shared regional `streetzim_*.zim` serves vectors for dozens of modular `terrazim_*.zim` National Forest / backcountry packs without duplicating `1` byte of OSM geometry.

---

## 5. Compute Ladder, Hardware Profiles & Cost/Time Estimates

TerraZIM scales across three execution tiers using the exact same `terrazim build-region` container/CLI contract:

| Tier | Compute Target | Hardware Spec | Cost | Best Workload | Scratch / Disk Discipline |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Tier 0** | Local Dev (`macOS`) | Apple Silicon laptop | `$0` | Yosemite pilot (`117 km²`), unit tests, Playwright E2E | Local `data/` + `dist/` |
| **Tier 1** | **Remote Build Host** (`builder.example.org`) | AMD Ryzen 9 7950X (`16C/32T`), **`124 GiB` RAM**, **`57 GiB` `/` free** | `$0` (owned) | National Forests (`2,500–8,000 km²`) & `1–2` US States (with `--selective-lidar-slope-deg`) | Docker `/out` bind mount + `< 4 GiB` streaming scratch |
| **Tier 2** | **GCP Spot Fleet** (`scripts/gcp_fleet_build.sh`) | `c4d-standard-48-lssd` (`48` AMD EPYC Turin vCPUs, local NVMe) / `n4d-standard-48` fallback | `~$0.38–$0.75/hr` per VM (Spot) | Multi-state waves (`west`, `east`) & CONUS (`8.0M km²`) across 8 US GCP regions | Ephemeral Spot VMs (`--instance-termination-action=DELETE`), strict `--confirm-billable` guardrail, `$0/hr` idle |

### 5.1 Calibrated Workload Estimates

Estimates below derive from measured Yosemite pilot throughput (`~35–60 tiles/s` across `16` workers on the remote build host; `~110–170 tiles/s` on `48`-vCPU `c4d-standard-48-lssd`, including `/vsicurl/` DEM fetch and lossless WebP encoding) and `docs/storage_estimates.json` byte densities:

| Region / Wave | Example | Area (`km²`) | Selective Slope | Est. Tiles | Est. `.zim` Size | Remote Build (16w) | GCP Spot (`48w`) | Est. Spot USD |
| :--- | :--- | ---: | :---: | ---: | ---: | ---: | ---: | :---: |
| **Pilot** | `us-ca-yosemite` | `117` | `0°` (100% 1m) | `~236` | `~7.1 MB` | `< 1 min` | `< 1 min` | `< $0.02` |
| **National Forest** | `us-nc-pisgah` | `~356` (core) / `~2,750` (district) | `0°` (100% 1m) | `~550–3,700` | `~0.02–0.11 GB` | `~2–6 min` | `~1.5–2.0 min` | `$0.01–$0.03` |
| **Mountain Corridor** | `us-co-front-range` | `~2,369` | `0°` (100% 1m) | `~3,650` | `~0.11 GB` | `~4–8 min` | `~2.0 min` | `$0.01–$0.03` |
| **Single State (Full 1m)** | `us-nc` | `~139,000` | `0°` (100% 1m) | `~255,000` | `~7.6 GB` | `~2.5–4.0 hr` | `~45–75 min` | `$0.40–$0.95` |
| **Single State (Selective)** | `us-co` (`>= 5°`) | `~270,000` | `5°` (~35% 1m) | `~235,000` | `~6.9 GB` | `~2.0–3.5 hr` | `~40–65 min` | `$0.35–$0.85` |
| **US West / East Wave** | `11–12` states | `~3.0M–4.5M` | `5°–8°` | `~2.8M–4.2M` | `~22–34 GB` | `N/A (use Fleet)` | `~2.5–4.5 hr` (8 VMs) | `$8.00–$18.00` |
| **Full CONUS Wave** | `48` states | `~8.0M` | `8°` (~15% 1m) | `~5.2M` | `~51–65 GB` | `N/A (use Fleet)` | `~4.0–6.5 hr` (8 VMs) | `$16.00–$32.00` |

> **Cost Guardrail:** `scripts/gcp_fleet_build.sh` defaults to blocking live VM creation. Running without `--dry-run` **refuses to invoke `gcloud compute instances create`** unless `--confirm-billable` is explicitly passed.

---

## 6. Validation Plan & Mandatory Pass/Fail Gates

No cloud Spot fleet (`--confirm-billable`) may be launched until Gates 1 through 4 pass sequentially:

### Gate 1 — Automated Test Suite (`pytest`)
- **Command:** `.venv/bin/pytest -v`
- **Pass Criteria:** `100%` pass across `test_terrain_rgb.py`, `test_zim_and_pmtiles.py`, `test_storage_model.py`, `test_mission_slicer.py`, `test_viewer_e2e.py`, `test_mobile_and_plugin_scaffolds.py`, and `test_multi_region_ops.py` (`bash -n` syntax checks, `--dry-run` fleet output verification, `--confirm-billable` block verification, `Dockerfile.builder` & spec checks). Zero skipped or relaxed assertions.

### Gate 2 — Remote Build Host Pisgah National Forest Docker Build (`us-nc-pisgah`)
- **Command:** `./scripts/build_region_remote.sh us-nc-pisgah 16 0 user@builder.example.org`
- **Pass Criteria:**
  1. `terrazim-builder` image builds cleanly on the remote build host (`linux/amd64`).
  2. `df -h /` reports `< 4 GiB` scratch delta during chunk streaming and healthy free space after completion.
  3. `/out/us-nc-pisgah/manifest.json` reports zero `NODATA_ELEV` leaks, contiguous `z8–z15` tile coverage, and valid `BUF=260` WebP Terrain-RGB tiles.
  4. `/out/terrazim_us_nc_pisgah.zim` passes `libzim.Archive` open, `MAIN_PAGE == "index.html"`, and HTML-only `FRONT_ARTICLE` checks.

### Gate 3 — Self-Hosted Seeder Deployment (`deploy/seeder-node/`)
- **Target:** Deploy `terrazim_us_nc_pisgah.zim` + extracted tiles/PMTiles to Self-Hosted Seeder (`kiwix-serve` / Mission Slicer `docker-compose.yml` on port `8092`).
- **Pass Criteria:**
  1. `GET /api/mission/health` returns `200 OK` with `"status": "ok"`.
  2. `POST /api/mission/slice` over a Pisgah AOI (e.g., Looking Glass Rock / Shining Rock Wilderness) produces a valid ATAK `.zip` Data Package (`MANIFEST/manifest.xml` v2 + `.mbtiles` + `.zim` + `.kml`).
  3. Sibling `streetzim` `.zim` mount coexists cleanly in the same Kiwix library directory.

### Gate 4 — Live `/browser` Air-Gapped Verification (Pre-Cloud Gate)
- **Target:** Open the served Pisgah NF TerraZIM viewer in live browser (`/browser` or Playwright) under offline/same-origin conditions.
- **Pass Criteria:**
  1. `0` console errors, `0` uncaught page errors, `0` external network requests.
  2. Sun azimuth/elevation shading, `slope` safety heatmap, `mono` bare-earth LiDAR, and `3D` terrain extrusion render smoothly over Pisgah ridges.
  3. StreetZIM sibling MVT draping (trails/roads/labels) aligns with 1m LiDAR terrain when sibling StreetZIM is mounted, and gracefully uses bundled POIs when absent.
  4. Pure-JS Fresnel LOS profiler and `.mbtiles` ATAK exporter produce a valid SQLite3 MBTiles file (`PRAGMA integrity_check == ok`).
- **Approval Gate:** Only after Gates 1–4 pass may the operator run `scripts/gcp_fleet_build.sh --wave <west|east|conus> --confirm-billable`.

---

## 8. Canada High-Resolution Upgrade Path & Post-Build Operational Roadmap

### 8.1 Why Canada `v1` Builds at Native `z8–z13` (Copernicus 30m)
- The 7 `ca-*` regional packs initially ship with `min_zoom=8, max_zoom=13` and empty `terrain-lidar` range (`lidar_min_zoom=14, lidar_max_zoom=13, chunk_deg=1.0`).
- Because US-only USGS 3DEP (`1 m` / `10 m`) does not cover Canada, emitting `z14–z15` tiles upsampled from Copernicus 30m adds ~200–300 GiB of redundant archive size with **zero true terrain detail gain** over `z13`.
- Building `ca-*` at native `z8–z13` shrinks total Canadian pack size **~15×** (to ~10–15 GiB combined), completes in minutes instead of hours, avoids hitting daily cloud storage upload quotas (`750 GB / 24h` on Google Drive), and still **overzooms smoothly to `z19`** in the GPU viewer.

### 8.2 High-Resolution Upgrade Path for Canada & Arctic Regions
When adding true `< 10 m` terrain coverage north of the 49th parallel (and northern Alaska), layer these open-data sources behind **source-gated `z14–z15` rendering** (only emit `terrain-lidar` tiles for chunks intersected by real `< 10 m` rasters):
1. **NRCan HRDEM (`1 m` / `2 m` LiDAR — Open Government Licence — Canada):**
   - Query the official STAC API (`https://datacube.services.geo.ca/stac/api/search`, `hrdem-lidar` / `hrdem-mosaic-1m` COG assets) via a new `discover_nrcan_hrdem_urls(bbox)` helper in `terrazim/fetch/region_dem.py`.
2. **PGC ArcticDEM v4.1 (`2 m` stereo DEM COGs — CC-BY 4.0):**
   - Stream `s3://pgc-opendata-dems/arcticdem/mosaics/v4.1/2m/` over `/vsicurl/` for high-latitude mountain corridors across Yukon, Northwest Territories, Nunavut, and northern Alaska (`>= 60°N`).
3. **Provincial Open LiDAR Portals:**
   - Fill mountain gaps in western and eastern Canada using LidarBC, Alberta Open Data, Ontario Elevation Mapping, and Quebec Forêt Ouverte.
4. **Source-Gated `terrain-lidar` Rendering Rule:**
   - In `terrazim/tiles/chunked_builder.py`, gate `z14–z15` tile generation on the presence of at least one `< 10 m` raster clip (`u1_clips` or `hrdem_clips` / `arcticdem_clips`) so vast boreal/tundra areas stay compact at native 30m while peaks, canyons, and road corridors automatically get `1 m–2 m` detail.

### 8.3 Post-Build Operational Next Steps
1. **Dedicated Cloud Storage OAuth `client_id`:** Configure a private Google Cloud OAuth `client_id` in `rclone.conf` before rclone's shared public `client_id` is retired, eliminating `403 RATE_LIMIT_EXCEEDED` contention across parallel builders and sync nodes.
2. **Sync & Seed Finished Packs on Self-Hosted Iroh Nodes:** Pull completed `.zim` + `.zim.idx` archives from cloud archival storage into the self-hosted seeder (`deploy/seeder-node/`) via authenticated `rclone` and verify BLAKE3 root indexing + `openmapzim-iroh` swarm availability.
3. **Public Distribution Anchors:** Publish flagship regional `.zim` + `.zim.idx` packs and a signed `openmapzim.bootstrap.v1` catalog to **Internet Archive (`archive.org`)** and **Kiwix Library** (zero-egress public anchors) so community nodes and mobile clients can discover seeders without exposing private infrastructure.
4. **Public Repository Export Gate:** Run `scripts/export_public_repo.sh` and verify `tests/test_public_repo_hygiene.py` before pushing any public GitHub release tag.
5. **Client Packaging & Field Testing:** Finalize iOS/Android Mobile Companion architecture decisions (`Libzim.xcframework` vs. `.zim.idx` prototype, TestFlight vs. public Store), compile and sign the ATAK 5.3 Android plugin `.apk` (`plugins/atak-terrazim/`), and run Airplane Mode field validation.
6. **Optional Builder Fleet Tuning:** Consider adding `--boot-disk-size=100GB` for non-LSSD 16-vCPU workers (allows higher per-region Hyperdisk density under `500 GB` `HDB_TOTAL_GB` limits) while keeping `300 GB` disks for mega-regions like `us-ak-interior-west`.
