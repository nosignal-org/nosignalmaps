# NoSignalMaps *(formerly TerraZIM / OpenMapZIM)* — Global Base Map ZIM Technical Specification

> **Brand Alignment:** Canonical naming and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical v1.0 (`openmapzim.basemap-config.v1`)
- **Covers:** (`openmapzim_world_base.zim`, `layerKind: "basemap"`) across CLI (`terrazim build-basemap`), OpenZIM 6.3 `--data-only` archive layout, `CatalogComposer` & MapLibre bottom-of-stack compositing, `hybrid` Terrain-RGB precedence, global PACE Bullseye / Mission slicing, and `R4` invariants.

---

## 1. CLI Contract: `terrazim build-basemap`

Registered in `terrazim/cli.py`, invoking `terrazim.fetch.basemap.build_basemap_assets(...)` and `terrazim.zim.basemap_pack.pack_basemap_zim(...)`.

| Option | Type / Choices | Default | Description |
|---|---|---|---|
| `--tier` | `relief \| satellite \| hybrid` | `relief` | Selects Option A (`relief`), Option B (`satellite`), or Option C (`hybrid`). |
| `--min-zoom` | `int` | `0` | Minimum Web Mercator tile zoom (`>= 0`). |
| `--max-zoom` | `int \| None` | `None` (resolves to `6`) | Maximum raster/DEM zoom (`z0–z6` = `5,461` tiles; `z0–z7` = `21,845` tiles). |
| `--webp-quality` | `int` | `75` | Lossy WebP quality (`1..100`) for raster basemap tiles (Terrain-RGB DEM always uses lossless WebP). |
| `--workers` | `int` | `8` | Worker threads for tile reprojection / transcoding. |
| `--dist-dir` | `Path` | `DIST_DIR / "basemap"` | Staging directory for generated tiles, compacted GeoJSON, and `map-config.json`. |
| `--output`, `-o`, `--zim-path` | `Path` | `DIST_DIR / "openmapzim_world_base.zim"` | Output `.zim` archive path. |
| `--cache-dir` | `Path \| None` | `DATA_DIR / "basemap_cache"` | Cache directory for downloaded Natural Earth zips/GeoJSONs. |
| `--tiles-dir` | `Path \| None` | `None` | Optional pre-staged `{z}/{x}/{y}.webp` (or `.png`/`.jpg`) raster basemap tiles. |
| `--dem-tiles-dir` | `Path \| None` | `None` | Optional pre-staged `{z}/{x}/{y}.webp` Terrain-RGB DEM tiles (used by `--tier hybrid`). |
| `--vectors-dir` | `Path \| None` | `None` | Optional pre-staged Natural Earth GeoJSONs or OSM/Protomaps `{z}/{x}/{y}.pbf` MVT tile tree. |
| `--data-only / --bundle-viewer` | `bool` | `True` (`--data-only`) | Emits `< 4096 B` stub `index.html` by default; `--bundle-viewer` embeds `--viewer-dir` (`< 1.5 MB`). |
| `--viewer-dir` | `Path` | `VIEWER_DIR / "dist"` | Viewer dist directory (used only when `--bundle-viewer` is enabled). |
| `--build-idx / --no-idx` | `bool` | `True` | Emits `<output>.idx` (`openmapzim_world_base.zim.idx`) via `build_zim_spatial_index`. |

**Stdout JSON Contract:** Returns `{ tier, zim_path, idx_path, size_bytes, idx_bytes, data_only, min_zoom, max_zoom, counts: { raster_tiles, terrain_tiles, vector_tiles, vector_features }, tile_alias, map_config }`.

---

## 2. Tier Pipelines & Pure-Python Constraints

### 2.1 Dependency & Container Safety Rules
- **No external GIS binaries:** Zero calls to `tippecanoe`, `gdalwarp`, `gdal_translate`, `pmtiles` Go CLI, or `zimwriterfs`.
- **Lazy `rasterio` isolation:** `terrazim/fetch/basemap.py` MUST lazy-import `rasterio` only inside the GeoTIFF tile-reprojection helper and MUST open per-thread `DatasetReader` handles via `threading.local()` (never sharing one `DatasetReader` across worker threads).
- **Zero `rasterio`/`pyproj`/`gdal` in runtime/pack modules:** `terrazim/mission/{slicer,bullseye,server}.py`, `terrazim/mesh/*`, and `terrazim/zim/basemap_pack.py` MUST NOT import `rasterio`, `pyproj`, or `terrazim.fetch.basemap` at module top level.

### 2.2 Tier Behavior
1. **Option A — `relief` (`~25–50 MB` at `z0–z6`):**
   - Fetches/caches Natural Earth 50m Shaded Relief (`NE1_50M_SR_W.zip`, CC0), reprojects EPSG:4326 -> Web Mercator `z0..max_zoom` (`256×256` RGB) using `Resampling.bilinear`, encodes lossy WebP (`quality=webp_quality, method=4`).
   - Compacts Natural Earth `50m`/`10m` GeoJSONs into `data/basemap_vectors.geojson` (Section 2.3).
2. **Option B — `satellite` (`~50–70 MB` `z0–z6`, `~180–220 MB` `z0–z7`):**
   - Fetches EOX Sentinel-2 Cloudless 2023 WMTS (`s2cloudless-2023_3857/default/GoogleMapsCompatible/{z}/{y}/{x}.jpg`, CC-BY 4.0) or pre-staged `--tiles-dir`, transcodes JPEG -> lossy WebP via `transcode_to_webp` (`terrazim/fetch/imagery.py`).
   - Includes compacted Natural Earth `data/basemap_vectors.geojson` (borders, major highways, cities, park labels) for seamless satellite-to-satellite transitions into NAIP regional imagery.
3. **Option C — `hybrid` (`~200–450 MB`):**
   - **Terrain-RGB DEM (`tiles/terrain-base/{z}/{x}/{y}.webp`):** Fetches `z0..max_zoom` Mapzen/Tilezen Terrarium PNGs (`elevation-tiles-prod/terrarium/{z}/{x}/{y}.png`, or `--dem-tiles-dir`), decodes `elev_m = (R * 256 + G + B / 256) - 32768`, and encodes lossless Mapbox Terrain-RGB WebP via `encode_terrain_rgb`.
   - **Raster base (`tiles/basemap/{z}/{x}/{y}.webp`):** Packs `--tiles-dir` when provided, or synthesizes a subtle hypsometric shaded base directly from the elevation grid when omitted.
   - **Vector basemap (`vectorMaxZoom: 8`):** Pure-Python default emits compacted Natural Earth `10m`/`50m` GeoJSON (`data/basemap_vectors.geojson`, `vectorMaxZoom: 8`) with zero external binaries; when `--vectors-dir` contains `{z}/{x}/{y}.pbf` MVT tiles (OSM/Protomaps `z0–z8`), packs them under `tiles/basemap-vector/{z}/{x}/{y}.pbf` and sets `sources.basemapMvt`.

### 2.3 Vector Compaction Schema (`data/basemap_vectors.geojson`)
To keep MapLibre GeoJSON worker memory minimal and archive size compact (`< 3 MB` raw, `< 900 KB` zstd-compressed):
- Coordinates are rounded to `4` decimal places (`~11 m`).
- Highways (`ne_10m_roads.geojson`) are filtered to `scalerank <= 5` / `Major Highway` / `Interstate` unless a custom GeoJSON is staged.
- Only three properties are retained per feature:
  - `layer`: `"country" | "state" | "river" | "lake" | "highway" | "city" | "park"`
  - `name`: string (trimmed, optional)
  - `scalerank` / `class`: integer or short string rank/category

---

## 3. `map-config.json` (`openmapzim.basemap-config.v1`) & ZIM 6.3 Layout

### 3.1 `map-config.json` Schema
```json
{
  "schema": "openmapzim.basemap-config.v1",
  "project": "basemap",
  "layerKind": "basemap",
  "tier": "relief",
  "region": "world-base",
  "title": "World Base Map (Relief + Vectors)",
  "bounds": [-180.0, -85.0511, 180.0, 85.0511],
  "center": [-98.5795, 39.8283],
  "zoom": 3.0,
  "minZoom": 0,
  "maxZoom": 6,
  "vectorMaxZoom": 6,
  "tileSize": 256,
  "format": "webp",
  "webpQuality": 75,
  "dataOnly": true,
  "attribution": "Natural Earth (CC0)",
  "generated_at": "2026-12-17T00:00:00+00:00",
  "counts": {
    "raster_tiles": 5461,
    "terrain_tiles": 0,
    "vector_tiles": 0,
    "vector_features": 4200
  },
  "sources": {
    "basemap": "tiles/basemap/{z}/{x}/{y}.webp",
    "basemapVectors": "data/basemap_vectors.geojson"
  }
}
```
- For `tier == "hybrid"`: `"vectorMaxZoom": 8`, `"hasTerrainDem": true` (when `terrain_tiles > 0`), `"terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp"`, `"terrainMinZoom": minZoom`, `"terrainMaxZoom": maxZoom`, and `"datums": {"elevation": "EGM96", "encoding": "mapbox-terrain-rgb"}`.
- When MVT `.pbf` tiles are packed: `"basemapMvt": "tiles/basemap-vector/{z}/{x}/{y}.pbf"`.

### 3.2 OpenZIM 6.3 Container Rules (`terrazim/zim/basemap_pack.py`)
- **Metadata:** `Name = "openmapzim_world_base"`, `Title = "OpenMapZIM World Base"` (`<= 30` chars), `Description <= 80` chars, `Tags = "basemap;world;global;relief;satellite;natural-earth;eox;openmapzim;terrazim"`, `48×48` PNG illustration.
- **Entry rules:**
  - `MAIN_PAGE = "index.html"` (`build_data_only_stub_html(project="basemap", ...)` `< 4096 B` when `data_only=True`).
  - `Hint.FRONT_ARTICLE = 1` **ONLY** on `.html` / `.htm` entries; `0` on all tiles/JSON/GeoJSON/PBF.
  - `Compression.none` (`Hint.COMPRESS = 0`) on all `.webp`, `.png`, `.jpg` tiles (required for `.zim.idx` direct byte-range slicing).
  - `Compression.zstd` (`Hint.COMPRESS = 1`) on `index.html`, `map-config.json`, `data/*.geojson`, `*.pbf`.
  - **Zero `.pmtiles`** entries anywhere in the `.zim`.
  - **`TileAliaser` deduplication:** Uniform ocean/polar tiles `<= 640 B` are deduplicated via `creator.add_redirection` after canonical items.
  - **Spatial sidecar:** `openmapzim_world_base.zim.idx` emitted via `build_zim_spatial_index` indexing `tiles/basemap/*` and `tiles/terrain-base/*`.

---

## 4. Inventory, Catalog & Viewer Compositing Contract

### 4.1 Mesh Inventory & Catalog Classification
- **`terrazim/mesh/inventory.py`:** `_infer_project(filename)` classifies `openmapzim_world_base*`, `openmapzim_basemap*`, or `*basemap*` as `"basemap"`.
- **`viewer/src/tools/catalog_composer.ts`:**
  - `CatalogLayerKind` includes `'basemap'` in `VALID_KINDS`.
  - `CatalogLayerEntry` adds optional `tier?: string`.
  - `classifyLayerKind(hints)` checks `hints.layerKind` -> `hints.project` -> `hints.schema` (`basemap-config`) -> `id/filename/title` (`openmapzim_world_base`, `world_base`, `world base`, `basemap`) -> `sources` (`basemap`, `basemapVectors`, `basemapMvt`).
  - `selectPrimaryTerrainArchive` continues filtering `e.layerKind === 'terrazim'` so regional 1m LiDAR packs always remain the primary terrain archive when present.

### 4.2 Viewer Bottom-of-Stack Z-Order, `z0–z19` & 3D Globe (`viewer/src/main.ts`)
1. **Strict Layer Stack Order:**
   1. `'bg-dark'`
   2. `'terrazim-basemap-raster-layer'` (`terrazim-basemap-raster`)
   3. Vector GeoJSON layers (`terrazim-basemap-vectors`): `'terrazim-basemap-water-fill'`, `'terrazim-basemap-parks-fill'`, `'terrazim-basemap-waterway'`, `'terrazim-basemap-roads'`, `'terrazim-basemap-borders'`, `'terrazim-basemap-places-label'`
   4. Optional MVT layers (`terrazim-basemap-mvt`): `'terrazim-basemap-mvt-water'`, `'terrazim-basemap-mvt-roads'`, `'terrazim-basemap-mvt-boundaries'`
   5. `'terrazim-relief-layer'` (and `'terrazim-footprints-fill'`, `'terrazim-imagery-layer*'`, `'terrazim-marine-*'`, `'terrazim-hydro-*'`, `'terrazim-trails-*'`, `'streetzim-*'`, `'terrazim-planned-route-*'`, `'terrazim-personal-tracks-*'`, `'los-*'`, `'terrazim-tak-cot-*'`)
   - `rebuildReliefAndDemSources()` computes `beforeId` by skipping BOTH `'bg-dark'` and all `'terrazim-basemap-*'` layers so toggling regional `TerraZIM` packs never inserts `'terrazim-relief-layer'` below the basemap.
2. **Zoom Range (`z0–z19`) & Projection:**
   - Whenever a `basemap` layer is active, `minZoom` stays `0` and `maxZoom` stays `19` in **both** `mercator` and `globe` projections (MapLibre overzooms `z0–z6` tiles cleanly to `z19`).
   - If regional `terrazim` entries exist, initial camera centers on the primary regional `terrazim` pack (preserving existing regional UX); if only `basemap` is mounted, camera initializes to `basemap` `center` (`[-98.58, 39.83]`) and `zoom` (`3.0`).
3. **`hybrid` Terrain-RGB Precedence (`viewer/src/protocol/terrain_relief_proto.ts`):**
   - `resolveComposedElevationGrid()` sorts `valid` elevation candidates by `tileZoom` ascending (tie-breaking by larger bbox area first) so regional high-zoom DEMs (`z8–z15` `1m`/`10m`/`30m`) ALWAYS overwrite low-res `z0–z6` `hybrid` Terrain-RGB in `merged`.
   - `pickArchiveForCoord(lon, lat)` prefers the matching archive with highest `Math.max(lidarMaxZoom, baseMaxZoom)` (tie-breaking by smallest bbox area).
   - `hybrid` basemap registration sets `lidarMinZoom: 99, lidarMaxZoom: 0` (no spurious `lidarUrl` fetches) and keeps `'terrazim-dem'` active with `bounds: [-180, -85.0511, 180, 85.0511]` even when `0` regional `terrazim` packs are checked, enabling global 3D Globe terrain extrusion everywhere.
4. **Themes, Layer Composer & `Focus`:**
   - `applyThemeMode` dims/desaturates `'terrazim-basemap-raster-layer'` and subdues vector opacities in `dim-night` and `red-light` modes.
   - Basemap appears in `#layer-composer-list` (`data-testid="composer-layer-<id>"`, badge `"basemap"`). Clicking `Focus` on a `basemap` entry only fits/pans camera and MUST NOT overwrite `activeTerrainEntry`, `activeRegion`, `activeLosPresets`, or regional `missionSlicer` defaults.
5. **Global Demo/Test Hooks (`window.__TERRAZIM_DEMO__`):**
   - `getBasemapInfo()` -> `{ loaded, active, id, tier, layerIds, minZoom, maxZoom }`
   - `getLayerOrder()` -> `map.getStyle().layers.map((l) => l.id)`

---

## 5. Global PACE Bullseye & Mission Slicer Support

- **`viewer/src/tools/mission_slicer_ui.ts`:** Adds `selectionBounds?: BBox4` (`[-180, -85.0511, 180, 85.0511]` when basemap is active) for `Use Current View`, `refreshEstimate()`, `Draw Polygon`, and `BullseyeController.addPin`, while keeping `datasetBounds` as the regional `Reset Sector` target. `getSelectedLayers()` includes `'basemap'` when active.
- **`terrazim/mission/bullseye.py`:** Skips `openmapzim_world_base*` from default regional high-res seed scanning unless `"basemap"` is requested/needed, and extracts `"basemap"` `z0–z6` tiles under each PACE ring into `tiles/basemap/{z}/{x}/{y}.webp` when `"basemap"` is active.
- **`terrazim/mission/slicer.py` & `server.py`:** Auto-discovers `openmapzim_world_base.zim` + `.zim.idx` when `"basemap"` is in `layers` or regional `terrain-base` + `terrain-lidar` overlap is `0`; extracts intersecting `z0–z6` basemap (and `hybrid` `terrain-base`) tiles via `read_tile_by_zim_index()`, skips `.mbtiles` cleanly when `0` Terrain-RGB tiles exist, and only raises `400` when both regional and basemap tiles are empty.

---

## 6. Non-Negotiable Invariants (`R4`)

- **Air-Gapped Execution:** `external_requests == []` across all viewer, catalog, basemap, and mission flows.
- **Bundle Footprint & Isolation:** `viewer/dist/` strictly `< 1,500,000` bytes and completely separated from `site/mesh/`.
- **Bandwidth Probe Lock:** `/openmapzim/bwprobe/1` returns `409 Conflict` in `RelayMode::Disabled`, `airgapped`, `lan_mdns`, and `metered` modes.
- **Zero `.pmtiles` Inside `.zim` & Zero Billable GCP VMs:** Enforced by builder tests and `scripts/gcp_fleet_build.sh`.
