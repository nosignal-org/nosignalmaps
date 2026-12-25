# NoSignalMaps *(formerly TerraZIM / OpenMapZIM)* — Global Base Map ZIM Validation Specification

> **Brand Alignment:** Canonical naming and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical v1.0
- **Scope:** Verification matrix, automated unit/builder/slicer/E2E gates, Self-Hosted Seeder live checks, and `R4` invariant assertions for (`openmapzim_world_base.zim`, `layerKind: "basemap"`).
- **Canonical Verification Commands:**
  - Viewer Typecheck, Build & `< 1.5 MB` Gate:
    ```bash
    cd ./viewer && npm run typecheck && npm run build && \
    cd . && .venv/bin/python -c "from pathlib import Path; sz=sum(p.stat().st_size for p in Path('viewer/dist').rglob('*') if p.is_file()); print('viewer/dist bytes:', sz); assert sz < 1_500_000"
    ```
  - Full Python & Playwright Suite:
    ```bash
    cd . && .venv/bin/pytest -v
    ```
  - Docker Compose Validation:
    ```bash
    cd . && docker compose -f deploy/seeder-node/docker-compose.yml config --quiet
    ```

---

## 1. Requirements-to-Verification Matrix

| Requirement / ID | Invariant / Behavior Under Test | Automated Test Suite & Assertions |
|---|---|---|
| **R1 — Backlog, Plan & Specs** | `BACKLOG.md` & `IMPLEMENTATION_PLAN.md` document (Options A `relief`, B `satellite`, C `hybrid`) while preserving , `W1 — MVP`, `W4 — MVP`, `W5 — MVP`, `Post-MVP (\`v1.2\`)`; `BASEMAP_PLAN.md`, `BASEMAP_SPEC.md`, `BASEMAP_VALIDATION_SPEC.md` exist. | `tests/test_mesh_api_and_deploy.py`, `tests/test_basemap_builder.py` |
| **R2 — Option A (`relief`), Option B (`satellite`), Option C (`hybrid`) Builders** | `terrazim build-basemap --tier relief\|satellite\|hybrid` produces valid `--data-only` `openmapzim_world_base.zim` + `.zim.idx` offline using mocked/pre-staged tiles/DEMs/vectors with zero `tippecanoe`/`gdalwarp`/GCP VMs. | `tests/test_basemap_builder.py` |
| **R2 — ZIM 6.3 Container & Zero `.pmtiles`** | `MAIN_PAGE == "index.html"` (`< 4096 B` stub when `--data-only`), `FRONT_ARTICLE == True` only on HTML, `Compression.none` on `.webp`, `Compression.zstd` on JSON/GeoJSON/PBF, `0` `.pmtiles` entries, `openmapzim.basemap-config.v1` schema, valid `.zim.idx`, and `TileAliaser` dedup. | `tests/test_basemap_builder.py` |
| **R2 — Dependency & Thread-Safety Isolation** | Zero top-level `rasterio`/`pyproj`/`gdal` imports in `terrazim/mission/{slicer,bullseye,server}.py`, `terrazim/mesh/*`, `terrazim/fetch/basemap.py`, and `terrazim/zim/basemap_pack.py`. | `tests/test_basemap_builder.py`, `tests/test_m5_m7_api_and_alerts.py` |
| **R2 — Mesh Inventory & Global Slicing / Bullseye** | `_infer_project("openmapzim_world_base.zim") == "basemap"`; PACE Bullseye (`terrazim/mission/bullseye.py`) and Mission Slicer (`/api/mission/{estimate,slice}`, `slicer.py`) succeed anywhere on the global basemap without `HTTP 400` or `.mbtiles` crash when Terrain-RGB is absent. | `tests/test_basemap_builder.py`, `tests/test_mission_slicer.py`, `tests/test_m6_bullseye.py` |
| **R2 — Viewer Bottom-of-Stack & `z0–z19` Mercator / 3D Globe** | `CatalogComposer` classifies `basemap`; `terrazim-basemap-*` layers sit immediately after `bg-dark` and strictly beneath `terrazim-relief-layer`, `Imagery`, `Trails`, `StreetZIM`, and tracks even after toggling regional packs; `minZoom == 0`, `maxZoom == 19` in Mercator & 3D Globe; `hybrid` DEM yields to regional `TerraZIM` DEM; `Focus` on basemap preserves regional terrain context; Bullseye/bbox selection works anywhere on basemap. | `tests/test_basemap_viewer_e2e.py`, `tests/test_viewer_v11_v12_e2e.py`, `tests/test_viewer_e2e.py` |
| **R3 — Artifacts & Self-Hosted Seeder Deployment** | Real `dist/openmapzim_world_base.zim` + `.zim.idx` and `dist/openmapzim_viewer.zim` built cleanly; `deploy/seeder-node/docker-compose.yml` mounts `/data/openmapzim_world_base.zim` in `terrazim-kiwix`; live `https://seeder.example.org/content/openmapzim_viewer/` and `https://kiwix.seeder.example.org/content/openmapzim_viewer/` verified in headless Playwright. | `tests/test_mesh_api_and_deploy.py`, `docker compose config --quiet`, live Seeder Playwright verification |
| **R4 — Air-Gapped, Size, Probe Lock & Cloud Guardrail** | `external_requests == []` in all Playwright runs; `viewer/dist/ < 1,500,000` bytes and separated from `site/mesh/`; `/openmapzim/bwprobe/1` returns `409 Conflict` in restricted modes; zero billable GCP VMs created. | `tests/test_basemap_viewer_e2e.py`, `tests/test_mesh_api_and_deploy.py`, `tests/test_mesh_dashboard_e2e.py` |

---

## 2. Detailed Test Suite Breakdown

### 2.1 `tests/test_basemap_builder.py` (Pure-Python Builder, ZIM Layout, Inventory & Slicing)
1. **Option A (`relief`) Build & ZIM Validation:**
   - Generates a synthetic GeoTIFF or pre-staged `z0–z2` tiles + mocked Natural Earth GeoJSONs; runs `terrazim build-basemap --tier relief --max-zoom 2 --data-only` via `CliRunner`.
   - Asserts `libzim.Archive` opens cleanly, `MAIN_PAGE == "index.html"` (`< 4096 B`), `FRONT_ARTICLE == True` only on HTML, `0` `.pmtiles` entries, `openmapzim.basemap-config.v1` JSON schema (`layerKind: "basemap"`, `tier: "relief"`, `dataOnly: true`), valid `.zim.idx`, and `TileAliaser` redirect coverage.
2. **Option B (`satellite`) Build & Transcode:**
   - Mocks EOX JPEG tile responses via `session` / pre-staged tiles + Natural Earth labels/borders; verifies WebP transcoding, `tier: "satellite"`, and CC-BY 4.0 + CC0 attribution metadata.
3. **Option C (`hybrid`) Build (Terrain-RGB + Vectors / Optional MVT):**
   - Feeds synthetic Terrarium PNGs -> verifies Mapbox Terrain-RGB lossless WebP transcoding in `tiles/terrain-base/{z}/{x}/{y}.webp` and `hasTerrainDem: true`, `vectorMaxZoom: 8` GeoJSON default, plus optional `--vectors-dir` `.pbf` MVT packing (`tiles/basemap-vector/{z}/{x}/{y}.pbf`, `sources.basemapMvt`).
4. **Module Import Hygiene:**
   - Inspects AST / `sys.modules` to confirm `terrazim.zim.basemap_pack`, `terrazim.mission.{slicer,bullseye,server}`, and `terrazim.mesh.inventory` have zero top-level `rasterio`/`pyproj`/`gdal` imports.
5. **Mesh Inventory & Global Slicer / Bullseye Extraction:**
   - Asserts `_infer_project("openmapzim_world_base.zim") == "basemap"`.
   - Calls `estimate_mission_package`, `build_tak_mission_package`, and `POST /api/mission/{estimate,slice}` for an arbitrary non-regional global coordinate (e.g., Tokyo or Patagonia bbox) with `openmapzim_world_base.zim` + `.zim.idx` present -> asserts HTTP `200`, extracted `tiles/basemap/*.webp`, and graceful `.mbtiles` skip when Terrain-RGB is absent.
   - Calls `estimate_bullseye_slice` / `build_bullseye_package` with `"basemap"` active on a global coordinate -> asserts `basemap_tiles > 0`.

### 2.2 `tests/test_basemap_viewer_e2e.py` (Offline Playwright E2E)
1. Serves `viewer/dist/` + synthetic `/api/catalog.json` containing `openmapzim_world_base` (`layerKind: "basemap"`), regional `TerraZIM` (`terrazim`), `Imagery` (`imagery`), `Trails` (`trails`), and `StreetZIM` (`streetzim`) over `127.0.0.1` with a strict route interceptor asserting `external_requests == []`.
2. Asserts `0` console errors and `0` page errors.
3. **Bottom-of-Stack Z-Order Invariant:** Inspects `window.__TERRAZIM_DEMO__.getLayerOrder()` on initial load AND after toggling regional `TerraZIM` / `Imagery` / `Trails` / `StreetZIM` checkboxes -> asserts all `terrazim-basemap-*` layers remain immediately after `bg-dark` and strictly before `terrazim-relief-layer` and all regional layers.
4. **Mercator & 3D Globe `z0–z19`:** Switches between `mercator` and `globe` projections, zooms across `z0`..`z19`, and asserts `map.getMinZoom() === 0` and `map.getMaxZoom() === 19` in both modes.
5. **Basemap-Only & `Focus` Non-Clobbering:** Verifies `Focus` on the basemap row in `#layer-composer-list` pans/fits camera without clobbering `activeTerrainEntry` or regional Mission Slicer defaults; verifies basemap-only startup centers on `[-98.58, 39.83]` at `z3`.
6. **Global PACE Bullseye & Mission Bbox Selection:** Pans to an out-of-region coordinate (e.g., Europe / Alaska), triggers `Use Current View` / Bullseye pin placement, and verifies `POST /api/mission/estimate` receives the global coordinates and `"basemap"` in `layers` without clamping back to Yosemite/Pisgah.

### 2.3 Self-Hosted Seeder & `R4` Deployment Gate
1. `docker compose -f deploy/seeder-node/docker-compose.yml config --quiet` exits `0` and `terrazim-kiwix` command includes `/data/openmapzim_world_base.zim`.
2. `viewer/dist/` total file size `< 1,500,000` bytes and `site/mesh/` remains isolated.
3. `/openmapzim/bwprobe/1` returns `409 Conflict` in `RelayMode::Disabled`, `airgapped`, `lan_mdns`, and `metered` modes (`tests/test_mesh_api_and_deploy.py`).
4. Live Self-Hosted Seeder browser verification against `https://seeder.example.org/content/openmapzim_viewer/` and `https://kiwix.seeder.example.org/content/openmapzim_viewer/` confirms `openmapzim_world_base` discovery, bottom-of-stack rendering beneath Zion/Bryce/Pisgah/Yosemite packs, `z0–z19` Mercator & 3D Globe, global Bullseye/bbox selection, and `0` console/page errors.
5. Zero billable GCP VMs created (`scripts/gcp_fleet_build.sh --confirm-billable` never invoked).
