# NoSignalMaps *(formerly TerraZIM / OpenMapZIM)* — Global Base Map ZIM Execution Plan

> **Brand Alignment:** Canonical naming (`nosignal_basemap_*.zim`) and legacy aliases (`openmapzim_world_base.zim`) are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical v1.0 (`v1.1` / `M5` Extension)
- **Scope:** — Modular, `--data-only` Global Base Map ZIM (`openmapzim_world_base.zim`, `layerKind: "basemap"`) across three tiers (`relief`, `satellite`, `hybrid`), pure-Python builder CLI (`terrazim build-basemap`), bottom-of-stack compositing inside `openmapzim_viewer.zim`, global PACE Bullseye / Mission Slicer support, and Self-Hosted Seeder `/data/openmapzim_world_base.zim` deployment.
- **Companion Docs:** [Implementation Plan (`IMPLEMENTATION_PLAN.md`)](IMPLEMENTATION_PLAN.md) · [Feature Backlog (`BACKLOG.md`)](BACKLOG.md) · [Basemap Technical Spec (`BASEMAP_SPEC.md`)](BASEMAP_SPEC.md) · [Basemap Validation Spec (`BASEMAP_VALIDATION_SPEC.md`)](BASEMAP_VALIDATION_SPEC.md) · [Mesh API Plan (`MESH_API_PLAN.md`)](MESH_API_PLAN.md) · [Multi-Region Spec (`MULTI_REGION_SPEC.md`)](MULTI_REGION_SPEC.md)

---

## 1. Problem Statement & Architectural Strategy

TerraZIM's decoupled `openmapzim_viewer.zim` and simultaneous multi-region ZIM composer mount high-detail regional archives (`TerraZIM` 1m LiDAR, `Imagery` NAIP, `Trails`, `StreetZIM`, `MarineZIM`) over a shared WebGL canvas. Without a global basemap layer:
1. Zooming out to continental/regional scale or panning between disconnected parks (e.g., Zion, Bryce, Yosemite, Pisgah) reveals only a solid dark background (`bg-dark`), giving operators zero geographic context between areas of responsibility.
2. PACE Bullseye and Mission Slicer (`terrazim/mission/slicer.py`) bounding-box selections remain constrained to pre-loaded regional footprints rather than working anywhere on Earth.

solves this with a single, immutable, `--data-only` global base archive—**`openmapzim_world_base.zim`** (+ `.zim.idx`)—built once and discovered dynamically alongside regional ZIMs via same-origin `/api/catalog.json` or `/catalog/v2/entries`:
- **Bottom-of-stack `layerKind: "basemap"`:** Rendered strictly above `bg-dark` and strictly beneath every regional terrain relief, NAIP imagery, hydrography, trails, StreetZIM vector, and personal GPS track layer across `z0–z19` Mercator and 3D Globe views.
- **Immutable seed compatibility (`M5`–`M10`):** Upgrades to `openmapzim_viewer.zim` or additions of regional packs never mutate `openmapzim_world_base.zim` or alter its 32-byte **BLAKE3** / `16 KiB` BAO swarm root, while `terrazim/mesh/inventory.py` indexes it under `"project": "basemap"`.
- **Zero external runtime dependencies (`R4`):** 100% air-gapped `.zim` / Kiwix / `libzim` execution (`external_requests == []`), zero `.pmtiles` inside `.zim`, `< 1.5 MB` `viewer/dist/` isolated from `site/mesh/`, `/openmapzim/bwprobe/1` locked (`409` Conflict) in restricted modes, and zero billable GCP VMs.

---

## 2. Three-Tier Basemap Options & Data Licensing

Operators select the global basemap footprint/capability profile at build time via `terrazim build-basemap --tier relief|satellite|hybrid`:

| Option / CLI Tier | Target Size Budget | Raster / DEM Coverage | Vector Coverage | Primary Data Sources & Licenses | Best Use Case |
|---|---|---|---|---|---|
| **Option A (`--tier relief`)** *(Default)* | **`~25–50 MB`** | Global `z0–z6` (`5,461` WebP tiles) shaded relief (`NE1_50M_SR_W` / `HYP_50M_SR_W`) | Natural Earth `1:10m` / `1:50m` compacted GeoJSON (continents, countries, US states, highways, rivers, lakes, cities, National Parks) | Natural Earth Raster & Vector (**CC0 / Public Domain**) | Fast air-gapped global context, minimal disk/mobile footprint, clean contrast under 1m LiDAR hillshade & trails |
| **Option B (`--tier satellite`)** | **`~50–70 MB`** (`z0–z6`) / **`~180–220 MB`** (`z0–z7`) | Global `z0–z6` (`5,461` tiles) or `z0–z7` (`21,845` tiles) EOX Sentinel-2 Cloudless mosaic (WebP) | Natural Earth borders, major highways, cities, and park labels | EOX Sentinel-2 Cloudless 2023 WMTS (**CC-BY 4.0**) + Natural Earth (**CC0**) | Seamless satellite-to-satellite visual blend into Zion, Bryce, and Pisgah NAIP imagery |
| **Option C (`--tier hybrid`)** | **`~200–450 MB`** | Global `z0–z6` Mapbox Terrain-RGB WebP elevation (`tiles/terrain-base/{z}/{x}/{y}.webp`) + complementary hypsometric/raster base | `z0–z8` global vectors (`vectorMaxZoom: 8` compacted Natural Earth `10m`/`50m` GeoJSON pure-Python default, plus optional `--vectors-dir` OSM/Protomaps MVT `{z}/{x}/{y}.pbf`) | Mapzen/Tilezen Terrarium / Copernicus GLO-30 / ETOPO (**Public Domain / CC-BY**) + Natural Earth (**CC0**) / optional OpenStreetMap/Protomaps (**ODbL**) | Full 3D Globe elevation extrusion everywhere on Earth + road-level regional navigation between high-res parks |

### Attribution Hygiene
All attribution strings are recorded directly inside `map-config.json` (`attribution` field) and `.zim` `Source`/`Description` metadata so offline viewers surface accurate CC0 / CC-BY 4.0 / ODbL credits without external network requests.

---

## 3. Pure-Python Build Pipeline (Zero `tippecanoe` / `gdalwarp` / GCP VMs)

Host environments (`macOS` dev workstations and `deploy/seeder-node/Dockerfile.slicer` / `Dockerfile.openmapzim`) do **not** require `tippecanoe`, `gdalwarp`, `gdal_translate`, or `zimwriterfs`, and no billable GCP VMs are spun up.

1. **Pure-Python Fetching & Tile Generation (`terrazim/fetch/basemap.py`):**
   - **Offline-testable interfaces:** All network/disk paths accept injected `session`, `source_urls`, `cache_dir`, `tiles_dir`, `dem_tiles_dir`, and `vectors_dir` parameters.
   - **Thread-safe lazy `rasterio` reprojection (`relief`):** `rasterio` (`1.5.2`) is lazy-imported strictly inside the GeoTIFF tile-reprojection helper (`NE1_50M_SR_W.tif` EPSG:4326 -> EPSG:3857 WebP `256×256` tiles via thread-local `rasterio.open` handles), keeping module top-level imports clean and preserving zero-GDAL/rasterio invariants in `terrazim/mission/{slicer,bullseye,server}.py`, `terrazim/mesh/*`, and `terrazim/zim/basemap_pack.py`.
   - **EOX JPEG -> WebP transcoding (`satellite`):** Reuses `transcode_to_webp` from `terrazim/fetch/imagery.py` across `--workers` worker threads.
   - **Terrarium -> Terrain-RGB transcoding (`hybrid`):** Decodes Mapzen Terrarium PNGs (`elev_m = (R * 256 + G + B / 256) - 32768`) in NumPy and encodes lossless Mapbox Terrain-RGB WebPs (`encode_terrain_rgb`).
   - **Vector compaction & optional MVT `.pbf`:** Normalizes Natural Earth `50m`/`10m` GeoJSONs in pure Python, filtering roads to major highways (`scalerank <= 5`), rounding coordinates to `4` decimal places, and stripping unused attributes down to `layer`, `name`, and `scalerank`/`class` (`< 3 MB` raw, `< 900 KB` zstd-compressed in ZIM). When `--vectors-dir` supplies pre-built `{z}/{x}/{y}.pbf` OSM/Protomaps MVT tiles, packs them directly into `tiles/basemap-vector/{z}/{x}/{y}.pbf`.
2. **Data-Only ZIM + `.zim.idx` Packaging (`terrazim/zim/basemap_pack.py`):**
   - Uses `libzim.writer.Creator` (OpenZIM 6.3), `TileAliaser` for uniform ocean/polar tile deduplication, `Compression.none` on `.webp`/`.png`/`.jpg`, `Compression.zstd` on JSON/GeoJSON/HTML/PBF, `< 4096 B` `build_data_only_stub_html()` `index.html`, zero `.pmtiles` entries, and `build_zim_spatial_index()` to emit `openmapzim_world_base.zim.idx`.

---

## 4. Simultaneous Multi-Region Compositing & Global Slicing Plan

1. **Viewer Catalog & Bottom-of-Stack Compositing (`viewer/src/`):**
   - `CatalogComposer` (`catalog_composer.ts`) classifies `basemap` archives alongside `terrazim`, `imagery`, `trails`, `streetzim`, and `marinezim` via same-origin `/api/catalog.json` or `/catalog/v2/entries`.
   - `main.ts` guarantees strict layer order (`bg-dark` -> `terrazim-basemap-*` -> `terrazim-relief-layer` -> regional overlays), maintains `minZoom: 0`, `maxZoom: 19` in both Mercator and 3D Globe when a basemap is active, applies night/red-light dimming, and keeps `Focus` on basemap strictly a camera pan/fit without clobbering active regional terrain/LOS presets.
   - `terrain_relief_proto.ts` enforces high-zoom regional DEM precedence (`z8–z15` 1m/10m/30m `TerraZIM`) over `hybrid` `z0–z6` global Terrain-RGB.
2. **Global PACE Bullseye & Mission Slicer (`terrazim/mission/`, `viewer/src/tools/mission_slicer_ui.ts`):**
   - `mission_slicer_ui.ts` uses `selectionBounds = [-180, -85.0511, 180, 85.0511]` when a basemap is active so `Use Current View`, `Draw Polygon`, and multi-pin `Bullseye` work anywhere on the globe.
   - `bullseye.py`, `slicer.py`, and `server.py` fall back cleanly to `openmapzim_world_base.zim` + `.zim.idx` when `"basemap"` is requested or regional tiles have zero overlap, cleanly skipping `.mbtiles` generation when Terrain-RGB tiles are absent.

---

## 5. Self-Hosted Seeder Deployment & `M5`–`M10` Alignment

- **Local Artifact Build:** `.venv/bin/terrazim build-basemap --tier relief --max-zoom 6 --output dist/openmapzim_world_base.zim` + `.venv/bin/terrazim pack-viewer --output dist/openmapzim_viewer.zim` (`viewer/dist/ < 1.5 MB`, separated from `site/mesh/`).
- **Self-Hosted Seeder (`operator@seeder.example.org:/srv/terrazim/`):**
  - Mount `/data/openmapzim_world_base.zim` in `deploy/seeder-node/docker-compose.yml` under `terrazim-kiwix` `command:` alongside `/data/openmapzim_viewer.zim` and regional packs (`zion`, `bryce`, `pisgah`, `yosemite`, `trails`, `imagery`).
  - `terrazim-slicer` and `openmapzim-node` discover `openmapzim_world_base.zim` + `.zim.idx` in `/srv/downloads` (`"project": "basemap"`), compute its 32-byte BLAKE3 root, and expose it in `/api/catalog.json` and `/api/mesh/inventory`.
  - Live endpoints `https://seeder.example.org/content/openmapzim_viewer/` and `https://kiwix.seeder.example.org/content/openmapzim_viewer/` render the global basemap beneath regional ZIMs completely offline.
- **Alignment with `v1.1` / `v1.2` (`M5`–`M10`):**
  - `M5` + Decoupled viewer + global basemap compositing.
  - `M6`: PACE Bullseye extraction seamlessly spans regional high-res packs and `openmapzim_world_base.zim` `z0–z6` global context.
  - `M7`–`M8`: `openmapzim_world_base.zim` + `.zim.idx` is served as an immutable `.data`/`.outboard`/`.bitfield` blob over Iroh LAN Drop and WAN swarming with zero re-pack churn.
  - `M9`–`M10`: Personal GPS tracks overlay cleanly atop `basemap` + regional packs without mutating `openmapzim_world_base.zim`.
