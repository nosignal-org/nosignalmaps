# NoSignalMaps UHD 1m LiDAR Cloud Overlay — Technical Specification

> **Status:** Canonical Specification (Public-Clean)
> **Audit Baseline:** Verified against `uhd_lidar_coverage_audit.json` (2026-12-23)
> **Scope:** Modular USGS 3DEP 1m bare-earth LiDAR overlay packs (`z16` and `z16+z17`), strict 1m-only source guard, lossless WebP `method=6, quality=100` encoding, BLAKE3/SHA-256 chunk checkpointing and 30s preemption recovery, Google Drive → Primary/Replica Seeder NAS → Cloudflare R2 → Iroh delivery pipeline, `nosignal.catalog.v1` overlay schema, and multi-ZIM viewer protocol contract.
> **Companion Docs:** [`UHD_LIDAR_CLOUD_PLAN.md`](UHD_LIDAR_CLOUD_PLAN.md) · [`UHD_LIDAR_CLOUD_VALIDATION_SPEC.md`](UHD_LIDAR_CLOUD_VALIDATION_SPEC.md) · [`UHD_LIDAR_USER_AND_APP_GUIDE.md`](UHD_LIDAR_USER_AND_APP_GUIDE.md) · [`CORPUS_OPTIMIZATION_SPEC.md`](CORPUS_OPTIMIZATION_SPEC.md) · [`UPDATE_PIPELINE_SPEC.md`](UPDATE_PIPELINE_SPEC.md)
> **Schema Versions:** `nosignal.catalog.v1` · `terrazim.zim-idx.v1` · `terrazim.map-config.v1` · `nosignal.uhd-chunk-manifest.v1`

---

## 1. Canonical 27-Pack UHD LiDAR Registry Specification

### 1.1 Naming, Packaging & Totals

Every staged UHD LiDAR overlay pack uses the canonical immutable filename pattern:

```text
nosignal_terrain_uhd_<id>.zim
nosignal_terrain_uhd_<id>.zim.idx
nosignal_terrain_uhd_<id>.zim.outboard
```

where `<id>` is the **exact** site `id` slug from `uhd_lidar_coverage_audit.json` (underscore-delimited, lowercase ASCII). All UHD packs are built as **`data_only=True`** overlay archives (`pack_zim_archive(..., data_only=True)` in `terrazim/zim/pack.py`) containing strictly native 1m LiDAR `z16` (or `z16+z17`) tiles under `tiles/terrain-lidar/{z}/{x}/{y}.webp`, plus a compact `< 4096 B` HTML stub, `map-config.json`, and mandatory `.zim.idx` sidecar. They **do not** duplicate `z8–z15` base state tiles or `terrain-30m-compare` tiles.

| Group | Staged Packs | `z16` Packs | `z16+z17` Packs | Covered Area (km²) | Slope-Eff. Area (km²) | `z16` Tiles | `z17` Potential Tiles | Rec-Tier Tiles | Rec. Size (`m1`, GB) | Rec. Size (`m6`, GB) | All-`z16` (`m6`, GB) | All-`z16+z17` (`m6`, GB) | TNM GeoTIFFs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Original Targets** | 10 | 5 | 5 | 196,706.7 | 139,925.5 | 645,925 | 2,583,707 | 1,299,132 | 19.85 | **17.47** | 9.87 | 38.66 | 4,555 |
| **Additional Staged** *(East/Midwest, Canyons/Overland, West Alpine)* | 17 | 7 | 10 | 197,704.3 | 149,388.2 | 702,064 | 2,808,255 | 1,977,686 | 28.37 | **24.97** | 10.70 | 41.91 | 4,349 |
| **Combined Staged Total** | **27** | **12** | **15** | **394,411.0** | **289,313.7** | **1,347,989** | **5,391,962** | **3,276,818** | **48.22** | **42.44** | **20.57** | **80.57** | **8,904** |
| **Deferred (Alaska raw LPC)** | 1 *(excluded)* | 0 | 0 | 0.0 | 0.0 | 0 | 0 | 0 | 0.00 | **0.00** | 0.00 | 0.00 | 0 *(8,330 LPC)* |

> **Audit JSON reconciliation note:** `uhd_lidar_coverage_audit.json` aggregates under keys `additional_18` and `all_28`, which include `ak_chugach_juneau` (`0.0 km²`, `0` GeoTIFFs, `0` tiles, `0.0 GB`). Numerically, `additional_17` staged == `additional_18` and `staged_27` == `all_28`. All 27 staged packs share **`selective_lidar_slope_deg = 8.0`** (matching the state-wave convention in `terrazim/regions.py`).

### 1.2 Full 27-Pack Staged Registry (+ 1 Deferred Alaska Entry)

Bounding boxes are exact `[west, south, east, north]` WGS84 tuples (EPSG:4326) copied verbatim from `uhd_lidar_coverage_audit.json`. Multi-box packs list every disjoint sub-box; their envelope is the outer min/max bounds. Parent base-state packs list the matching `terrazim/regions.py` (`REGIONS`) state slugs whose base `z8–z15` pack intersects the UHD boxes (primary host state(s) listed first; bbox-edge overlaps noted in parentheses).

| # | Filename (`nosignal_terrain_uhd_<id>.zim`) | Group | Tier (`min–max z`) | Exact `boxes` `[W, S, E, N]` | Cov km² (`%`) | Eff km² | Rec Tiles | Rec `m1` (GB) | Rec `m6` (GB) | TNM TIFFs / Proj | Slope Gate | Parent Base-State Pack(s) (`REGIONS`) |
| ---: | :--- | :--- | :---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :--- |
| 1 | `nosignal_terrain_uhd_hi_all.zim` | Original Targets | `z16+z17` | `[-160.3, 18.85, -154.75, 22.3]` | 14,091.4 (84.7%) | 10,145.8 | 154,782 | 2.343 | **2.062** | 360 / 3 | `8.0°` | `us-hi` |
| 2 | `nosignal_terrain_uhd_smokies_pisgah.zim` | Original Targets | `z16+z17` | `[-84.1, 35.1, -82.1, 36.15]` | 21,088.8 (99.9%) | 15,816.6 | 320,094 | 4.514 | **3.973** | 440 / 6 | `8.0°` | `us-nc`, `us-tn` *(edge: `us-sc`)* |
| 3 | `nosignal_terrain_uhd_ozarks_ouachitas.zim` | Original Targets | `z16` | `[-94.6, 34.3, -91.8, 36.7]` | 67,512.8 (99.8%) | 40,507.7 | 163,447 | 2.944 | **2.591** | 1,395 / 29 | `8.0°` | `us-ar`, `us-mo` *(edge: `us-ok`, `us-tx-east`)* |
| 4 | `nosignal_terrain_uhd_pnw_cascades_olympics.zim` | Original Targets | `z16` | `[-124.75, 47.4, -123.0, 48.2]`, `[-122.4, 45.8, -120.2, 49.0]` | 48,835.1 (69.0%) | 38,091.4 | 224,042 | 3.672 | **3.232** | 1,155 / 15 | `8.0°` | `us-wa` *(edge: `us-or`)* |
| 5 | `nosignal_terrain_uhd_rockies_front_range.zim` | Original Targets | `z16` | `[-105.9, 39.5, -105.15, 40.55]` | 7,463.8 (100.0%) | 5,971.0 | 27,231 | 0.476 | **0.419** | 264 / 9 | `8.0°` | `us-co` |
| 6 | `nosignal_terrain_uhd_rockies_tetons_yellowstone.zim` | Original Targets | `z16` | `[-111.1, 43.35, -110.0, 44.65]` | 12,749.6 (100.0%) | 9,944.7 | 51,397 | 0.870 | **0.766** | 268 / 8 | `8.0°` | `us-wy` *(edge: `us-id`, `us-mt`)* |
| 7 | `nosignal_terrain_uhd_rockies_wasatch.zim` | Original Targets | `z16` | `[-111.95, 40.25, -111.3, 41.05]` | 4,737.5 (97.0%) | 3,553.1 | 16,507 | 0.287 | **0.253** | 179 / 8 | `8.0°` | `us-ut` |
| 8 | `nosignal_terrain_uhd_ca_yosemite.zim` | Original Targets | `z16+z17` | `[-119.9, 37.5, -119.2, 38.18]` | 4,650.5 (100.0%) | 4,092.4 | 87,742 | 1.220 | **1.073** | 118 / 3 | `8.0°` | `us-ca` *(bbox edge: `us-nv`)* |
| 9 | `nosignal_terrain_uhd_ut_zion_bryce.zim` | Original Targets | `z16+z17` | `[-113.2, 37.1, -112.05, 37.75]` | 7,340.5 (100.0%) | 5,872.4 | 124,506 | 1.736 | **1.527** | 200 / 7 | `8.0°` | `us-ut` |
| 10 | `nosignal_terrain_uhd_ut_moab_canyonlands.zim` | Original Targets | `z16+z17` | `[-110.15, 38.05, -109.15, 38.9]` | 8,236.7 (100.0%) | 5,930.4 | 129,384 | 1.791 | **1.576** | 176 / 6 | `8.0°` | `us-ut` |
| 11 | `nosignal_terrain_uhd_nh_white_mtns.zim` | East & Midwest Canopy | `z16+z17` | `[-71.85, 43.85, -70.95, 44.55]` | 5,594.6 (100.0%) | 4,363.8 | 113,531 | 1.504 | **1.323** | 227 / 9 | `8.0°` | `us-nh-vt-me` |
| 12 | `nosignal_terrain_uhd_me_katahdin_acadia.zim` | East & Midwest Canopy | `z16+z17` | `[-69.25, 45.75, -68.7, 46.2]`, `[-68.45, 44.2, -68.1, 44.48]` | 2,827.9 (94.3%) | 1,923.0 | 51,711 | 0.679 | **0.598** | 44 / 2 | `8.0°` | `us-nh-vt-me` |
| 13 | `nosignal_terrain_uhd_wv_nrg_monongahela.zim` | East & Midwest Canopy | `z16+z17` | `[-81.2, 37.7, -79.2, 39.15]` | 28,097.0 (100.0%) | 22,477.6 | 489,645 | 6.780 | **5.966** | 419 / 7 | `8.0°` | `us-wv`, `us-va` *(edge: `us-md-de-dc`, `us-oh`)* |
| 14 | `nosignal_terrain_uhd_ny_adk_catskills.zim` | East & Midwest Canopy | `z16` | `[-74.45, 43.95, -73.6, 44.45]`, `[-74.65, 41.9, -74.0, 42.35]` | 6,459.7 (100.0%) | 4,844.8 | 24,352 | 0.415 | **0.365** | 174 / 7 | `8.0°` | `us-ny` |
| 15 | `nosignal_terrain_uhd_ky_tn_rrg_bsf.zim` | East & Midwest Canopy | `z16+z17` | `[-83.8, 37.65, -83.45, 37.9]`, `[-84.9, 36.25, -84.4, 36.75]` | 3,332.3 (99.7%) | 2,499.2 | 52,589 | 0.734 | **0.646** | 96 / 4 | `8.0°` | `us-ky`, `us-tn` *(edge: `us-va`)* |
| 16 | `nosignal_terrain_uhd_va_shenandoah.zim` | East & Midwest Canopy | `z16` | `[-79.6, 37.5, -78.05, 38.95]` | 21,837.9 (100.0%) | 15,723.3 | 68,135 | 1.205 | **1.061** | 467 / 11 | `8.0°` | `us-va`, `us-wv` *(edge: `us-md-de-dc`)* |
| 17 | `nosignal_terrain_uhd_midwest_driftless_up.zim` | East & Midwest Canopy | `z16` | `[-91.65, 42.9, -90.4, 44.1]`, `[-90.05, 46.65, -89.5, 46.88]`, `[-86.7, 46.38, -86.0, 46.68]` | 15,968.1 (97.7%) | 9,580.9 | 52,341 | 0.874 | **0.769** | 337 / 14 | `8.0°` | `us-wi`, `us-ia`, `us-mn`, `us-mi` |
| 18 | `nosignal_terrain_uhd_az_grand_canyon_sedona.zim` | Canyons & Overland | `z16+z17` | `[-112.7, 35.95, -111.75, 36.45]`, `[-112.0, 34.7, -111.6, 35.05]` | 5,892.3 (95.7%) | 4,713.9 | 95,191 | 1.343 | **1.182** | 224 / 11 | `8.0°` | `us-az` |
| 19 | `nosignal_terrain_uhd_ut_escalante_swell.zim` | Canyons & Overland | `z16` | `[-111.8, 37.2, -110.4, 39.2]` | 27,222.7 (100.0%) | 19,600.3 | 84,877 | 1.502 | **1.322** | 528 / 16 | `8.0°` | `us-ut` |
| 20 | `nosignal_terrain_uhd_co_san_juans.zim` | Canyons & Overland | `z16+z17` | `[-108.15, 37.55, -107.15, 38.2]` | 6,347.5 (100.0%) | 5,712.7 | 122,615 | 1.704 | **1.500** | 180 / 5 | `8.0°` | `us-co` |
| 21 | `nosignal_terrain_uhd_tx_big_bend_guadalupe.zim` | Canyons & Overland | `z16+z17` | `[-103.85, 29.05, -102.85, 29.65]`, `[-105.05, 31.75, -104.65, 32.05]` | 7,295.4 (94.5%) | 5,106.8 | 92,206 | 1.338 | **1.177** | 191 / 3 | `8.0°` | `us-tx-west`, `us-nm` |
| 22 | `nosignal_terrain_uhd_sd_black_hills_badlands.zim` | Canyons & Overland | `z16+z17` | `[-104.1, 43.45, -101.85, 44.5]` | 21,041.2 (99.9%) | 13,676.8 | 353,128 | 4.686 | **4.124** | 419 / 4 | `8.0°` | `us-sd` *(edge: `us-wy`, `us-mt`)* |
| 23 | `nosignal_terrain_uhd_ca_sierra_core.zim` | West Alpine & Coastal | `z16` | `[-120.45, 38.75, -119.85, 39.35]`, `[-119.0, 36.35, -118.1, 37.35]` | 12,367.2 (100.0%) | 10,512.1 | 45,211 | 0.801 | **0.705** | 280 / 10 | `8.0°` | `us-ca`, `us-nv` |
| 24 | `nosignal_terrain_uhd_or_gorge_hood_crater.zim` | West Alpine & Coastal | `z16+z17` | `[-122.4, 45.2, -121.4, 45.75]`, `[-122.3, 42.8, -121.65, 44.3]` | 7,569.4 (55.9%) | 5,904.1 | 155,240 | 2.051 | **1.805** | 151 / 12 | `8.0°` | `us-or`, `us-wa` |
| 25 | `nosignal_terrain_uhd_ca_big_sur_lost_coast.zim` | West Alpine & Coastal | `z16+z17` | `[-121.95, 35.8, -121.3, 36.45]`, `[-124.4, 39.95, -123.95, 40.4]` | 3,609.1 (58.8%) | 3,176.0 | 68,671 | 0.953 | **0.838** | 60 / 2 | `8.0°` | `us-ca` |
| 26 | `nosignal_terrain_uhd_id_sawtooth_hells.zim` | West Alpine & Coastal | `z16` | `[-115.25, 43.8, -114.6, 44.35]`, `[-117.1, 44.85, -116.4, 45.95]` | 9,880.5 (100.0%) | 8,694.8 | 46,087 | 0.775 | **0.682** | 250 / 15 | `8.0°` | `us-id`, `us-or` *(edge: `us-wa`)* |
| 27 | `nosignal_terrain_uhd_mt_glacier_beartooth.zim` | West Alpine & Coastal | `z16` | `[-114.48, 48.23, -113.24, 49.0]`, `[-110.15, 44.75, -109.1, 45.35]` | 12,361.5 (92.6%) | 10,878.1 | 62,156 | 1.026 | **0.903** | 302 / 9 | `8.0°` | `us-mt`, `us-wy` *(edge: `us-id`)* |
| — | `ak_chugach_juneau` **(DEFERRED)** | West Alpine & Coastal | `z16+z17` *(target)* | `[-150.3, 60.5, -148.5, 61.9]`, `[-135.0, 58.15, -134.0, 58.65]` | **0.0 (0.0%)** | 0.0 | 0 | 0.000 | **0.000** | 0 / 0 *(8,330 raw LPC)* | `8.0°` | `us-ak-southcentral`, `us-ak-southeast` |

> **Why `ak_chugach_juneau` is deferred:** TNM audit verified **0 staged USGS 3DEP 1m GeoTIFF DEMs** inside the Chugach/Turnagain/Hatcher and Juneau boxes (`cov_source: "tnm_verified_0_staged_1m_dem_8330_lpc"`), while **8,330 raw LAZ/LPC point-cloud tiles** exist. Under the strict 1m-only invariant (§2.1), `ak_chugach_juneau` **MUST NOT** be synthesized from 5m Alaska IfSAR or 30m Copernicus GLO-30. It ships only in a future Phase 2 pipeline that classifies/grinds the 8,330 raw LPC tiles into bare-earth 1m COGs (e.g., PDAL ground classification + TIN/IDW rasterization).

### 1.3 Hawaii Main-Island Sub-Coverage Reference (`hi_all`)

`hi_all` uses a single ocean-spanning outer bbox (`221,096.1 km²`); coverage % is computed against **`16,635.0 km²`** land area (`14,091.4 km²` / `84.7%` staged 1m LiDAR):

| Island | Sub-Box `[W, S, E, N]` | Land (km²) | Covered (km²) | Cov % | TNM TIFFs | USGS 3DEP Project(s) |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| Oahu | `[-158.3, 21.24, -157.64, 21.72]` | 1,545.0 | 1,286.7 | 83.3% | 28 | `HI_NOAAMauiOahu_2020_B20` |
| Kauai | `[-159.82, 21.86, -159.28, 22.25]` | 1,431.0 | 1,321.4 | 92.3% | 24 | `HI_FEMAR9Kauai_2019_D19` |
| Maui | `[-156.71, 20.57, -155.97, 21.05]` | 1,883.0 | 1,423.1 | 75.6% | 55 | `HI_NOAAMauiOahu_2020_B20` |
| Big Island (Hawaii) | `[-156.08, 18.88, -154.79, 20.29]` | 10,433.0 | 10,433.0 | 100.0% | 226 | `HI_Hawaii_Island_Lidar_NOAA_2017_B17`, `HI_NOAAMauiOahu_2020_B20` |
| Molokai + Lanai | `[-157.33, 20.72, -156.7, 21.23]` | 1,035.0 | 1,039.0 | 100.0% | 26 | `HI_NOAAMauiOahu_2020_B20` |

### 1.4 Legacy Sub-Region & Focal Overlap Notes

Existing small pilot/sub-region slugs in `terrazim/regions.py` (`us-ca-yosemite`, `us-nc-pisgah`, `us-co-front-range`, `us-ut-moab`, `us-wy-tetons`, `us-ut-zion`, `us-ut-bryce`, `us-wa-olympic`, `us-ut-wasatch`) are geographically contained within their corresponding UHD packs. Two legacy slugs (`us-ut-zion` and `us-ut-bryce`) carry `focal_uhd_bbox` definitions in `terrazim/regions.py` rendered during standard builds; UHD overlay packs supersede them cleanly via the multi-ZIM priority rule (§5.3) without modifying `terrazim/regions.py`.

---

## 2. Strict 1m-Only Source & Lossless Encoding Invariant

### 2.1 Prohibition on Upsampling 10m / 30m DEMs into `z16–z17`

> [!IMPORTANT]
> In the existing state-pack builder (`terrazim/tiles/chunked_builder.py`), `terrain-lidar` (`z14–z15`) composites `[*cop_clips, *u10_clips, *u1_clips]` (Copernicus GLO-30 → USGS 10m NED → USGS 1m LiDAR) to guarantee gapless coverage. **UHD overlay packs (`z16–z17`) MUST NEVER reuse that fallback chain.**

Hard rules for every `z ∈ {16, 17}` tile emitted into `nosignal_terrain_uhd_<id>.zim`:

1. **Exclusive source allowlist:** Only staged USGS 3DEP **`DATASET_USGS_1M`** (`"Digital Elevation Model (DEM) 1 meter"`) GeoTIFF COGs discovered via `discover_usgs_tnm_products` / `discover_usgs_1m_index_fallback` and deduplicated newest-first via `deduplicate_tnm_items(..., kind="1m")` (`terrazim/fetch/region_dem.py`) may be passed to `composite_sources_into_buffer` (`terrazim/tiles/terrain_rgb.py`).
2. **Hard rejection guard:** The UHD builder MUST validate every source URL/path before opening any raster and raise `ValueError` immediately if any source matches Copernicus GLO-30 (`copernicus-dem-30m`, `Copernicus_DSM_COG_10_`), USGS 10m NED (`DATASET_USGS_10M`, `/Elevation/13/`, `USGS_13_`), or non-1m Alaska 5m IfSAR.
3. **Skip on zero 1m data:** If `u1_clips` for a chunk is empty, or if `composite_sources_into_buffer` returns `any_data == False` for a `(z, x, y)` tile's `260×260` halo buffer, **no tile is written**. The viewer automatically falls back to the parent base-state pack (`z15 → z13`).
4. **Source provenance recording:** Every pack's `manifest.json` and `map-config.json` records `sourceResolutionM: 1.0`, `sourceDataset: "USGS_3DEP_1M"`, and the deduplicated list of USGS 3DEP project names and GeoTIFF counts.

### 2.2 Footprint / Valid-Data Clipping (Zero Ocean & Nodata Tile Bloat)

Large coastal and partial-coverage bboxes contain substantial ocean, lake, or uncovered land where 1m GeoTIFFs are absent or masked with nodata:

- `hi_all`: `221,096.1 km²` bbox vs `16,635.0 km²` land (`14,091.4 km²` / `84.7%` covered) — **~93.6% of bbox is open ocean**.
- `or_gorge_hood_crater`: `55.9%` covered; `ca_big_sur_lost_coast`: `58.8%` covered; `pnw_cascades_olympics`: `69.0%` covered.
- `me_katahdin_acadia`: `94.3%` covered; `tx_big_bend_guadalupe`: `94.5%` covered; `az_grand_canyon_sedona`: `95.7%` covered; `midwest_driftless_up`: `97.7%` covered.

Tile emission rules:
1. **Multi-box iteration:** Tile enumeration iterates strictly over the union of `boxes` defined for `<id>` (never the outer convex envelope when multiple boxes exist, preventing Puget Sound, Lake Superior, or inter-corridor tile bloat).
2. **Real-data footprint test (RGB-only Terrain-RGB compatibility):** Standard Mapbox Terrain-RGB is 3-channel RGB (`mode="RGB"`, no alpha channel). Because missing pixels cannot be encoded as transparent alpha in RGB tiles, a candidate tile is emitted **only when `valid_fraction >= 0.99` across the `256×256` interior** (with `<= 1%` isolated single-pixel voids filled via `_fill_border_nodata` in `terrazim/tiles/terrain_rgb.py`). Any tile with `valid_fraction < 0.99` — including ocean tiles, open-water margins, and partial project-boundary edge tiles — is **dropped before encoding** so zero `0.0 m` synthetic ocean flats or artificial boundary cliff walls overwrite the underlying `z15` base state terrain.
3. **Selective slope gate (`selective_lidar_slope_deg = 8.0`):** Reuses `compute_buf_max_slope_deg(elev_buf, z, center_lat)` (`terrazim/tiles/chunked_builder.py`, using central differences inside the `BUF = 260` buffer around the `TILE_SIZE = 256` interior with `HALO = 2`). If `max_slope < 8.0°`, the tile is omitted and counted under `skipped_flat_lidar_tiles`, allowing clients to fall back seamlessly to the base `z15` pack over flat valley floors, plains, and reservoirs.

### 2.3 Exact `Terrain-RGB` Lossless WebP (`method=6, quality=100`) Encoding Contract

| Parameter | Value / Formula | Source Reference |
| :--- | :--- | :--- |
| **Color scheme** | Mapbox Terrain-RGB (`uint8` `(256, 256, 3)`, `mode="RGB"`) | `terrazim/tiles/terrain_rgb.py` (`TILE_SIZE = 256`, `HALO = 2`, `BUF = 260`) |
| **Vertical encoding** | `TERRAIN_OFFSET = -10000.0 m`, `TERRAIN_STEP = 0.1 m` | `encode_terrain_rgb`: `round((clip(e, -10000, 1667721.5) + 10000) / 0.1)` |
| **Vertical decoding** | `e = -10000.0 + (R * 65536 + G * 256 + B) * 0.1` | `decode_terrain_rgb` & `viewer/src/protocol/terrain_relief_proto.ts` (`decodeTerrainBlob`) |
| **Physical validity bounds** | `-500.0 <= e <= 9000.0 m`, finite, `!= NODATA_ELEV (-9999.0)` | `LAND_MIN_ELEV`, `LAND_MAX_ELEV`, `NODATA_ELEV` in `terrazim/tiles/terrain_rgb.py` |
| **Resampling (reproject to EPSG:3857)** | `Resampling.cubic` | `composite_sources_into_buffer` default |
| **WebP codec settings** | `format="WEBP", lossless=True, quality=100, method=6` | Upgrade from `chunked_builder.py` fast path (`method=1, quality=50`) and `terrain_rgb.py` (`quality=100`, default method) |
| **Roundtrip error bound** | **`max_abs_error == 0.0 m`** (bit-exact `RGB` and quantized `0.1 m` elevation) | Verified per validation Gate 1 (`UHD_LIDAR_CLOUD_VALIDATION_SPEC.md`) |
| **Compression inside ZIM** | **`Hint.COMPRESS = 0` (`Compression.none`)** | `_NO_COMPRESS_EXTS` in `terrazim/zim/pack.py` (enables zero-copy `.zim.idx` HTTP `206` slicing) |

> **Why `method=6, quality=100`:** Benchmark savings vs existing `chunked_builder.py` fast encoding (`method=1, quality=50`) yield **~12% smaller** archives with identical lossless output (`42.44 GB` vs `48.22 GB` across all 27 recommended-tier packs), saving **5.78 GB** of permanent storage, R2 egress, and mobile download footprint.

---

## 3. Chunk Checkpoint, BLAKE3/SHA-256 Staging & Preemption-Resume Protocol

### 3.1 Deterministic Chunk IDs & Tile Assignment

To make every build reproducible, resumable across Spot/preemptible VM replacements, and verifiable bit-for-bit:

1. **Chunk grid:** Each box `b_idx` (`0..len(boxes)-1`) in a pack's `boxes` list is partitioned using `split_bbox_into_chunks(box, chunk_deg)` (`terrazim/tiles/chunked_builder.py`) with **`chunk_deg = 0.15°`** default (matching `terrazim/regions.py` regional high-res builds; configurable per-run, immutable once a checkpoint exists).
2. **Deterministic chunk ID:**
   - Single-box packs: `b00_c{idx:04d}` where `idx` is the zero-based row-major index returned by `split_bbox_into_chunks` (south→north, west→east).
   - Multi-box packs: `b{b_idx:02d}_c{idx:04d}`.
   - Each chunk ID maps 1-to-1 to a fixed rounded `[w, s, e, n]` sub-bbox (`round(..., 10)`).
3. **Unique tile ownership:** Web Mercator tiles `(z, x, y)` for `z ∈ zooms` are assigned to **exactly one** chunk by tile centroid using `assign_tiles_to_chunks(box, chunks, zooms)` (`terrazim/tiles/chunked_builder.py`). Cross-box overlaps inside a single multi-box pack are deduplicated globally by `(z, x, y)` in ascending `(b_idx, z, x, y)` order so no tile is rendered twice.
4. **Canonical ordering:** Within every chunk `.tar` and final `.zim`, tile paths are sorted lexicographically in POSIX format (`tiles/terrain-lidar/{z}/{x}/{y}.webp`), guaranteeing identical byte-level inputs to `pack_zim_archive` regardless of worker scheduling order.

### 3.2 Directory & Remote Object Schema

```text
# Local VM NVMe scratch (ephemeral; wiped on VM delete)
/tmp/terrazim_uhd_<id>/
├── _scratch/chunk_<chunk_id>/          # transient clipped 1m COGs; deleted immediately after chunk completes
├── tiles/terrain-lidar/{z}/{x}/{y}.webp
├── checkpoints/
│   ├── checkpoint_state.json           # global build-compatibility & completed_chunks summary
│   ├── chunks/
│   │   ├── <chunk_id>.tar              # uncompressed POSIX tar of tiles/terrain-lidar/...webp
│   │   ├── <chunk_id>.blake3           # 64-hex lowercase BLAKE3 digest of <chunk_id>.tar + filename
│   │   ├── <chunk_id>.sha256           # 64-hex lowercase SHA-256 digest of <chunk_id>.tar + filename
│   │   └── <chunk_id>.manifest.json    # per-chunk manifest (schema: nosignal.uhd-chunk-manifest.v1)
│   └── staging/                        # active *.tmp files (never uploaded or trusted on resume)
├── map-config.json
├── manifest.json
├── nosignal_terrain_uhd_<id>.zim
├── nosignal_terrain_uhd_<id>.zim.idx
└── nosignal_terrain_uhd_<id>.zim.outboard

# Primary hot Spot checkpoint store (regional GCS; 7-day auto-expire lifecycle)
gs://<uhd-staging-bucket>/uhd/<release-tag>/<id>/
├── checkpoint_state.json
└── chunks/
    ├── <chunk_id>.tar
    ├── <chunk_id>.blake3
    ├── <chunk_id>.sha256
    └── <chunk_id>.manifest.json

# Fallback checkpoint mirror (Google Drive; identical schema; deleted only after verified final pair upload)
gdrive:TerraZIM/checkpoints/terrain-uhd/<id>/
├── checkpoint_state.json
└── chunks/
    ├── <chunk_id>.tar
    ├── <chunk_id>.blake3
    ├── <chunk_id>.sha256
    └── <chunk_id>.manifest.json
```

*(Note: Compatibility with existing `terrazim/tiles/chunked_builder.py` `_write_checkpoint_tar` / `_safe_extract_checkpoint_tar` and `scripts/gcp_fleet_build.sh` `sync_checkpoints` is preserved: uncompressed `.tar` archives store only relative `tiles/...` regular files and reject absolute paths, `..` traversal, symlinks, or paths outside `tiles/`.)*

### 3.3 Atomic `.tmp` → Rename Contract

Every persistent artifact written locally (tiles, chunk tarballs, `.blake3`/`.sha256` sidecars, manifest JSONs, `.zim.idx`, `.zim`, `.outboard`) obeys strict two-phase atomic commit:

1. Write full payload to `<target>.tmp.<pid>` (or `<target>.tmp` for single-writer coordinator paths, matching `_atomic_write_json` and `_write_checkpoint_tar` in `terrazim/tiles/chunked_builder.py`).
2. `flush()` + `os.fsync()` the file descriptor for chunk tarballs, manifests, and final archives before closing.
3. Commit via POSIX same-directory `os.replace(tmp_path, target_path)`.
4. In a `finally` block, unlink any leftover `.tmp` file on failure.
5. **Commit order for a completed chunk:** `<chunk_id>.tar` → `<chunk_id>.blake3` → `<chunk_id>.sha256` → `<chunk_id>.manifest.json` → update `checkpoint_state.json`. A chunk is considered **committed** if and only if all four per-chunk files exist, are non-empty, and both digests match `<chunk_id>.tar`.
6. **Commit order for the final pack pair:** `<pack>.zim.idx.tmp` → `<pack>.zim.idx`, **then** `<pack>.zim.tmp` → `<pack>.zim` (matching `publish_one_file` ordering in `scripts/sync_drive_to_nas_and_r2.sh` so a `.zim` is never visible without its matching `.idx`).

### 3.4 Per-Chunk Manifest JSON Schema (`nosignal.uhd-chunk-manifest.v1`)

`blake3` (`>= 0.4`, verified available in the TerraZIM virtualenv) computes the primary content-addressed chunk digest; `sha256` (`hashlib.sha256`) provides universal cross-tooling verification.

```json
{
  "schema": "nosignal.uhd-chunk-manifest.v1",
  "pack_id": "nosignal_terrain_uhd_co_san_juans",
  "slug": "co_san_juans",
  "chunk_id": "b00_c0014",
  "box_index": 0,
  "bbox": [-107.7, 37.7, -107.55, 37.85],
  "chunk_deg": 0.15,
  "zooms": [16, 17],
  "selective_lidar_slope_deg": 8.0,
  "encoding": {
    "scheme": "mapbox-terrain-rgb",
    "format": "webp-lossless",
    "method": 6,
    "quality": 100,
    "offset_m": -10000.0,
    "step_m": 0.1,
    "tile_size": 256,
    "halo_px": 2
  },
  "source_policy": "usgs_3dep_1m_only",
  "source_tiffs_used": 6,
  "tiles": {
    "assigned": 4812,
    "written": 4190,
    "skipped_no_1m": 184,
    "skipped_partial_edge": 26,
    "skipped_flat_slope": 412,
    "by_zoom": {
      "16": 838,
      "17": 3352
    }
  },
  "artifact": {
    "tar_filename": "b00_c0014.tar",
    "tar_bytes": 62148608,
    "blake3": "<64-hex-lowercase-blake3>",
    "sha256": "<64-hex-lowercase-sha256>"
  },
  "completed_at": "2026-12-23T16:12:44Z"
}
```

### 3.5 30-Second GCP Spot Preemption Flush & Resume Contract

Aligned with `scripts/gcp_fleet_build.sh` (`on_preempt`, `sync_checkpoints`, `trap on_preempt TERM INT`):

| Phase | Time Budget | Exact Required Action |
| :--- | :---: | :--- |
| **`SIGTERM` / `SIGINT` received** | `t = 0 s` | Set `STAGE="preempted"`; stop accepting new chunks immediately. |
| **Graceful worker stop** | `t = 0–5 s` | Signal container/worker pool (`docker stop -t 2`, `SIGTERM` + `wait`); let any chunk already inside `os.replace()` finish; discard any active `.tmp` files. |
| **Stop background sync loop** | `t = 5–7 s` | Terminate periodic `CKPT_SYNC_PID` and `wait` so no parallel `rclone` races the final flush. |
| **Final checkpoint push** | `t = 7–28 s` | Run `rclone copy "${CKPT_DIR}/" "${ckpt_remote}/"` including `*.tar`, `*.blake3`, `*.sha256`, `*.manifest.json`, and `checkpoint_state.json`, excluding `*.tmp*` and `staging/**`. |
| **Exit** | `t <= 30 s` | Exit `143` (128 + `SIGTERM`). VM self-deletes cleanly; no partial final `.zim` is uploaded. |

**Resume contract on replacement VM:**
1. Pull `${ckpt_remote}/` into `${CKPT_DIR}/` (`rclone copy ... --transfers 8`).
2. Validate `checkpoint_state.json` compatibility: exact match on `slug`, `boxes`, `chunk_deg`, `zooms`, `selective_lidar_slope_deg`, `source_policy == "usgs_3dep_1m_only"`, and `encoding` (`method=6, quality=100`). Any mismatch aborts with a clear error (never silently mixes incompatible chunks).
3. For every `<chunk_id>.manifest.json`, verify `<chunk_id>.tar` exists, matches `tar_bytes`, and matches **both** `.blake3` and `.sha256` sidecars.
   - **Verified chunk:** Safe-extract via `_safe_extract_checkpoint_tar` (`terrazim/tiles/chunked_builder.py`) and add to `completed_chunks` (skipped during rendering).
   - **Missing / corrupt / truncated chunk:** Quarantine/delete its local files and leave `<chunk_id>` uncompleted so the builder recomputes strictly that chunk.
4. Once all chunks complete, proceed to deterministic assembly (§3.6). Only delete `${ckpt_remote}/` **after** final `.zim`, `.zim.idx`, and `.outboard` pass remote verification.

### 3.6 Deterministic Final `.zim` + `.zim.idx` Assembly

1. **Pure data-only ZIM:** Invoke `pack_zim_archive(..., data_only=True, viewer_staging_dir=None, terrain_base_dir=None, terrain_lidar_dir=lidar_dir, terrain_compare_dir=None, pmtiles_path=None, workers=eff_workers)` (`terrazim/zim/pack.py`).
2. **Metadata constraints (`ZimMetadata`):**
   - `Name`: `nosignal_terrain_uhd_<id>`
   - `Title`: concise human title, strictly `1..30` chars (`MAX_TITLE_LEN = 30` in `terrazim/zim/pack.py`)
   - `Description`: strictly `1..80` chars (`MAX_DESC_LEN = 80`)
   - `Language`: `"eng"` (3-char ISO 639-3)
   - `Tags`: `"terrain;lidar;uhd;1m;elevation;dem;3dep;offline;maps;terrazim"`
   - `Source`: `"USGS 3DEP 1m Bare-Earth LiDAR DEM"`
   - `FRONT_ARTICLE = 1` on `index.html` stub only; `Hint.COMPRESS = 0` (`Compression.none`) on all `.webp` tile blobs; `Hint.COMPRESS = 1` (`Compression.zstd`) on `index.html` and `map-config.json`.
3. **Deduplication & Determinism:** `TileAliaser` (`terrazim/zim/tile_alias.py`) runs over lexicographically sorted `tiles/terrain-lidar/...webp` paths (handled automatically by `_iter_files` / `sorted(troot.rglob(...))` inside `pack_zim_archive`). Identical inputs produce identical tile sets, identical `TileAliaser` canonical mappings, and reproducible pixel outputs.
4. **Spatial index sidecar:** Immediately call `build_zim_spatial_index(resolved_zim_path, tmp_idx)` (`terrazim/zim/zim_index.py`), verify `schema == "terrazim.zim-idx.v1"`, `zim_filename == resolved_zim_path.name`, `tile_count == expected_kept_tiles`, and atomically rename `tmp_idx -> <zim_path>.idx`.
5. **Pre-upload checksums:** Compute full-file lowercase 64-hex `sha256` and `blake3` (plus `blake3_root` / `.outboard` for Iroh `16 KiB` BAO) for both `.zim` and `.zim.idx` before uploading to Google Drive.

---

## 4. Delivery & Sync Pipeline Specification

### 4.1 End-to-End Artifact Flow

```text
GCP Spot Builder (VM)
  └── builds nosignal_terrain_uhd_<id>.{zim,zim.idx} + .blake3/.sha256 + manifest.json
        │  rclone copy (--drive-chunk-size 128M, checksum verify)
        ▼
Google Drive Remote (gdrive:TerraZIM/releases/<YYYY-MM>/terrain-uhd/<id>/)
        │  scripts/sync_drive_to_nas_and_r2.sh --layer terrain-uhd --version-tag <YYYY-MM>
        ├──► Primary Seeder NAS (/mnt/seeder-a/nosignal/downloads/)
        ├──► Replica Seeder NAS (/mnt/seeder-b/nosignal/downloads/)
        └──► Cloudflare R2 (r2:nosignalmesh-seed-private/packs/maps/terrain-uhd/<YYYY-MM>/)
                │  import-dir / BlobStore::import_file() -> 16 KiB BAO .outboard
                ▼
         Iroh Seeders (both hosts) + Signed nosignal.catalog.v1
```

### 4.2 Google Drive Remote Path Layout & `rclone` Transfer Contract

- **Release artifacts:** `gdrive:TerraZIM/releases/<YYYY-MM>/terrain-uhd/<id>/`
  - Contains: `nosignal_terrain_uhd_<id>.zim`, `nosignal_terrain_uhd_<id>.zim.idx`, `nosignal_terrain_uhd_<id>.zim.outboard` (when generated pre-upload), `manifest.json`, `build_status.json`, `build_tail.log`, and optional `<pack>.blake3` / `<pack>.sha256`.
- **Checkpoints (transient):** `gdrive:TerraZIM/checkpoints/terrain-uhd/<id>/` (purged only after release-pair `rclone check` passes).
- **Mandatory upload flags** (extending `RCLONE_UPLOAD_FLAGS` in `scripts/gcp_fleet_build.sh`):
  ```bash
  rclone --config /root/rclone.conf copy \
    --drive-chunk-size 128M \
    --retries 15 \
    --low-level-retries 30 \
    --retries-sleep 15s \
    --transfers 2 \
    "${OUT_BASE}/nosignal_terrain_uhd_${SLUG}.zim.idx" \
    "gdrive:TerraZIM/releases/${VERSION_TAG}/terrain-uhd/${SLUG}/"

  rclone --config /root/rclone.conf copy \
    --drive-chunk-size 128M \
    --retries 15 \
    --low-level-retries 30 \
    --retries-sleep 15s \
    --transfers 2 \
    "${OUT_BASE}/nosignal_terrain_uhd_${SLUG}.zim" \
    "gdrive:TerraZIM/releases/${VERSION_TAG}/terrain-uhd/${SLUG}/"
  ```
- **Post-upload verification:** Run `rclone check --one-way --checksum --include 'nosignal_terrain_uhd_*.zim*' "${OUT_BASE}" "gdrive:TerraZIM/releases/${VERSION_TAG}/terrain-uhd/${SLUG}/"` (or size+MD5 comparison supported natively by Google Drive, plus local vs downloaded SHA-256 verification on pull). **Upload `.zim.idx` before `.zim`** so pullers never see an orphaned `.zim`.

### 4.3 `scripts/sync_drive_to_nas_and_r2.sh` Extensions for `terrain-uhd`

Existing `scripts/sync_drive_to_nas_and_r2.sh` already implements atomic hardlink/copy publishing (`.tmp.$$` → `mv -f`), `.idx`-before-`.zim` ordering, `.outboard` mirroring, `--r2-shard`, and env-only R2 credentials (`CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_R2_ACCESS_KEY_ID`, `CLOUDFLARE_R2_SECRET_ACCESS_KEY` passed via `RCLONE_CONFIG_R2_*`). Only the **`terrain-uhd`** layer selector needs to be added:

1. **CLI `--layer` help text (usage block):** Add `terrain-uhd` to `terrain|terrain-uhd|marine|imagery|trails|lands|pois|ham|landcover|basemap|deltas|apps`.
2. **`case "${LAYER}"` routing block:**
   ```bash
   case "${LAYER}" in
     terrain|terrain-uhd|marine|imagery|trails|lands|pois|ham|landcover|basemap|deltas)
       R2_PREFIX="packs/maps/${LAYER}/${VERSION_TAG}"
       ;;
     apps)
       R2_PREFIX="packs/apps/${VERSION_TAG}"
       ;;
   ```
   This routes `--layer terrain-uhd --version-tag YYYY-MM` directly to `packs/maps/terrain-uhd/YYYY-MM/`.
3. **Mandatory `.zim.idx` invariant:** Do **NOT** add `nosignal_terrain_uhd_*.zim` to `is_idx_optional_pack()` — every UHD pack MUST have a non-empty companion `.zim.idx` before publishing or uploading to R2.
4. **Checksum parity flag:** When pulling from Google Drive or pushing to R2 during release cutover, run `rclone check --checksum` (or compare full-file `blake3` / `sha256` manifests) after the sync cycle before registering packs in `nosignal.catalog.v1`.
5. **No secrets in CLI or logs:** Continue passing R2 credentials exclusively through environment variables (`RCLONE_CONFIG_R2_ACCESS_KEY_ID`, `RCLONE_CONFIG_R2_SECRET_ACCESS_KEY`, `RCLONE_CONFIG_R2_ENDPOINT`); never embed credentials in scripts, specs, or `rclone.conf` committed to git.

### 4.4 Primary & Replica Seeder NAS Parity Contract

Both production NAS hosts publish flat verified pairs into their canonical download directories:

| Host Role | Staging Directory | Flat Published Downloads Directory | Parity Requirement |
| :--- | :--- | :--- | :--- |
| **Primary Seeder NAS** | `<nas-staging>/terrain-uhd/<YYYY-MM>/` | `/mnt/seeder-a/nosignal/downloads/` | Byte-for-byte identical `.zim`, `.zim.idx`, and `.outboard` (matching `blake3` & `sha256`) |
| **Replica Seeder NAS** | `<nas-staging>/terrain-uhd/<YYYY-MM>/` | `/mnt/seeder-b/nosignal/downloads/` | Byte-for-byte identical `.zim`, `.zim.idx`, and `.outboard` (matching `blake3` & `sha256`) |

Example sync invocation (run with credentials injected from the operator environment, never hardcoded):

```bash
./scripts/sync_drive_to_nas_and_r2.sh \
  --source "gdrive:TerraZIM/releases/2026-12/terrain-uhd" \
  --staging-dir "/mnt/seeder-b/nosignal/_drive_staging/terrain-uhd/2026-12" \
  --downloads-dir "/mnt/seeder-b/nosignal/downloads" \
  --layer terrain-uhd \
  --version-tag 2026-12 \
  --transfers 4 \
  --push-r2
```

*(On the Primary Seeder NAS, pass `--downloads-dir /mnt/seeder-a/nosignal/downloads` and omit `--push-r2` once R2 is populated from the designated uploader host.)*

### 4.5 Cloudflare R2 Key Layout & Iroh Seeder Blob Import

- **R2 bucket:** `nosignalmesh-seed-private`
- **R2 key prefix:** `packs/maps/terrain-uhd/YYYY-MM/`
- **Per-pack objects:**
  - `packs/maps/terrain-uhd/YYYY-MM/nosignal_terrain_uhd_<id>.zim`
  - `packs/maps/terrain-uhd/YYYY-MM/nosignal_terrain_uhd_<id>.zim.idx`
  - `packs/maps/terrain-uhd/YYYY-MM/nosignal_terrain_uhd_<id>.zim.outboard` (`16 KiB` BAO outboard, ~0.39% overhead per `UPDATE_PIPELINE_SPEC.md` §4)
- **Iroh seeder import:**
  1. Run `import-dir` (calling `BlobStore::import_file()`) on **both** Primary Seeder NAS and Replica Seeder NAS seeders against the staged directory containing the verified `.zim` and `.zim.idx` pairs.
  2. Export/verify each generated `<filename>.outboard` matches the `blake3_root` recorded in `nosignal.catalog.v1` and ensure `<filename>.outboard` is uploaded alongside `<filename>` in R2 for HTTP `206` verified partial-range resume.
  3. Confirm `complete == true` and expected blob count delta (`+2 * 27 = +54` blobs for 27 `.zim` + 27 `.zim.idx` files, plus outboards) on both seeders **before** promoting the signed catalog.
- **4-Way Parity Gate:** Release promotion requires exact matching 64-hex `blake3` (and `sha256`) across **(1) Google Drive**, **(2) Primary Seeder NAS**, **(3) Replica Seeder NAS**, and **(4) Cloudflare R2** for every staged `.zim` and `.zim.idx`.

### 4.6 `nosignal.catalog.v1` JSON Entry Schema (UHD Overlay Pack)

Each UHD pack is appended to the Ed25519-signed `nosignal.catalog.v1` manifest (`catalog_seq` strictly monotonic, signed offline per `UPDATE_PIPELINE_SPEC.md` §3.1):

```json
{
  "id": "nosignal_terrain_uhd_co_san_juans_2026-12",
  "slug": "co_san_juans",
  "filename": "nosignal_terrain_uhd_co_san_juans.zim",
  "title": "San Juans / Alpine Loop UHD 1m",
  "category": "terrain-uhd",
  "layer_type": "terrain-uhd",
  "layer_kind": "terrazim",
  "data_only": true,
  "version": "2026-12",
  "region": "co_san_juans",
  "overlays_base_packs": [
    "us-co"
  ],
  "bounds": [-108.15, 37.55, -107.15, 38.2],
  "boxes": [
    [-108.15, 37.55, -107.15, 38.2]
  ],
  "min_zoom": 16,
  "max_zoom": 17,
  "source_resolution_m": 1.0,
  "source_dataset": "USGS_3DEP_1M",
  "selective_lidar_slope_deg": 8.0,
  "coverage_km2": 6347.5,
  "coverage_pct": 100.0,
  "tile_count": 122615,
  "encoding": "terrain-rgb-webp-lossless-m6-q100",
  "size_bytes": 1610612736,
  "blake3": "<64-hex-lowercase-blake3>",
  "blake3_root": "<64-hex-lowercase-blake3>",
  "sha256": "<64-hex-lowercase-sha256>",
  "object_key": "packs/maps/terrain-uhd/2026-12/nosignal_terrain_uhd_co_san_juans.zim",
  "url": "https://<cdn-or-r2-gateway>/packs/maps/terrain-uhd/2026-12/nosignal_terrain_uhd_co_san_juans.zim",
  "idx_filename": "nosignal_terrain_uhd_co_san_juans.zim.idx",
  "idx_object_key": "packs/maps/terrain-uhd/2026-12/nosignal_terrain_uhd_co_san_juans.zim.idx",
  "idx_url": "https://<cdn-or-r2-gateway>/packs/maps/terrain-uhd/2026-12/nosignal_terrain_uhd_co_san_juans.zim.idx",
  "idx_size_bytes": 4194304,
  "idx_blake3": "<64-hex-lowercase-blake3>",
  "idx_sha256": "<64-hex-lowercase-sha256>",
  "outboard_object_key": "packs/maps/terrain-uhd/2026-12/nosignal_terrain_uhd_co_san_juans.zim.outboard",
  "supersedes": null
}
```

*(Note: `size_bytes` and `idx_size_bytes` in the example above are illustrative placeholder integers; real release entries carry exact measured byte lengths and real 64-hex digests. Multi-state packs list every primary base-state `REGIONS` slug in `overlays_base_packs`, e.g., `["us-wv", "us-va"]` for `wv_nrg_monongahela`.)*

---

## 5. Viewer & Multi-ZIM Overlay Protocol Contract

### 5.1 Tile Path & `map-config.json` Contract Inside Each UHD Pack

Inside every `nosignal_terrain_uhd_<id>.zim`:

| Entry Path | Format / Compression | Required | Notes |
| :--- | :--- | :---: | :--- |
| `index.html` | HTML stub (`< 4096 B`, Zstd, `FRONT_ARTICLE=1`) | Yes | Emitted by `build_data_only_stub_html` (`terrazim/zim/viewer_pack.py`) |
| `map-config.json` | JSON (`terrazim.map-config.v1`, Zstd) | Yes | Declares `dataOnly: true`, `layerKind: "terrazim"`, `uhdBounds`, `uhdLidarMaxZoom` (`16` or `17`), `boxes`, `sources.terrainLidar` |
| `tiles/terrain-lidar/{z}/{x}/{y}.webp` | Lossless WebP `m6, q100` (`Compression.none`) | Yes | Matched directly by `_TILE_RE` in `terrazim/zim/zim_index.py` |
| `tiles/terrain-base/...` | — | **Omitted** | Supplied by parent base-state pack (`z8–z15`) |
| `tiles/terrain-30m-compare/...` | — | **Omitted** | Zero duplication inside overlay packs |

`map-config.json` fields emitted by `build_map_config` (`terrazim/zim/streetzim_merge.py`) extended for UHD overlays:
- `"dataOnly": true`
- `"project": "terrazim"`
- `"tier": "terrain-uhd"`
- `"overlaysBasePacks": ["us-co"]`
- `"bounds": [outer_w, outer_s, outer_e, outer_n]`
- `"boxes": [[w, s, e, n], ...]`
- `"uhdBounds": [outer_w, outer_s, outer_e, outer_n]`
- `"uhdLidarMaxZoom": 16` or `17`
- `"terrainMinZoom": 16`
- `"terrainMaxZoom": 15` *(explicitly signals zero base tiles; prevents viewer fetching `terrain-base` from this overlay)*
- `"lidarMinZoom": 16`
- `"lidarMaxZoom": 16` or `17`
- `"hasLidar": true`
- `"hasCompare30m": false`
- `"sources": { "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp" }`

### 5.2 Exact `terrain_relief_proto.ts` Interface & Multi-ZIM Composition

Source-verified contract in [`viewer/src/protocol/terrain_relief_proto.ts`](../viewer/src/protocol/terrain_relief_proto.ts) and [`viewer/src/tools/catalog_composer.ts`](../viewer/src/tools/catalog_composer.ts):

- **Archive registration (`registerTerrainArchives(archives: TerrainProtocolOpts[])`):**
  Every installed terrain ZIM (world base, state base packs, and UHD overlay packs) is passed into `registerTerrainArchives()`. Key `TerrainProtocolOpts` fields:
  - `baseUrl`: mounted HTTP/ZIM root URL for the archive
  - `bounds`: `[W, S, E, N]` outer envelope
  - `lidarUrl`: `'tiles/terrain-lidar/{z}/{x}/{y}.webp'`
  - `lidarMinZoom`: `16` for UHD overlay packs (`14` for base state packs)
  - `lidarMaxZoom`: `16` or `17` for UHD overlay packs (`15` for base state packs)
  - `uhdBounds`: `[W, S, E, N]` footprint enabling zoom above `lidarMaxZoom`
  - `uhdLidarMaxZoom`: `16` or `17` (wired end-to-end through `catalog_composer.ts` `CatalogLayerEntry` / `PrimaryTerrainSelection`, `viewer/src/main.ts`, `viewer/src/tools/ham/ham_main.ts`, and `terrain_relief_proto.ts` `toResolvedOpts`)
  - `minZoom`: `16` for UHD overlay packs (`8` for base state packs)
  - `baseMaxZoom`: `15` (no base tiles stored; `terrazim-dem` / `resolveElevationGrid` skips base lookup when `z >= 16` and falls through to base archives)
- **Custom protocols:**
  - `terrazim-dem://{z}/{x}/{y}?tier=1m&v=<ver>`: serves raw Terrain-RGB WebP/PNG to MapLibre GL 3D terrain mesh.
  - `terrazim-relief://{z}/{x}/{y}?mode=<topo_sun|topo_paper|slope_grade|elev_band|lidar_mono>&tier=<1m|30m>&...`: renders client-side hillshade, slope passability, elevation bands, and bare-earth `lidar_mono` relief PNGs.
- **Overlapping archive composition (`resolveComposedElevationGrid`):**
  1. Filters `activeTerrainArchives` to archives where `z >= opts.minZoom && tileIntersectsBounds(z, x, y, opts.bounds)`.
  2. Resolves each candidate in parallel, clipping returned grids with `maskGridToBounds(res.grid, z, x, y, opts.bounds)`.
  3. Sorts valid results **ascending by `tileZoom`**, tie-breaking **larger `bboxArea(bounds)` first** — so smaller, higher-zoom UHD packs (`z17` → `z16`) unconditionally overwrite larger, lower-zoom base state packs (`z15` → `z13`) wherever valid pixels exist (`!isNodata(g[i])`).
  4. Non-covered ocean/flat/edge tiles return HTTP `404` → `fetchElevTile` caches `null` → lower-zoom base archive fills every missing pixel cleanly with zero holes.

### 5.3 Deterministic Fallback Resolution Chain

For any requested viewport tile `(z, x, y)` (both 2D relief and 3D DEM):

```text
1. UHD Overlay Pack   z17  (1m bare-earth LiDAR, ~0.9–1.1 m/px; 15 z16+z17 packs only)
        │  miss (404 / slope-omitted / outside UHD footprint / pack not installed)
        ▼
2. UHD Overlay Pack   z16  (1m bare-earth LiDAR, ~1.6–2.2 m/px; all 27 staged packs)
        │  miss (404 / slope-omitted / outside UHD footprint / pack not installed)
        ▼
3. Base State Pack    z15  (state terrain-lidar: slope-gated 1m LiDAR / 10m fallback)
        │  miss
        ▼
4. Base State Pack    z14  (state terrain-lidar)
        │  miss
        ▼
5. Base State Pack    z13  (state terrain-base: USGS 10m NED / Copernicus GLO-30)
        │  miss
        ▼
6. Base State / World z12 → z8  (Copernicus GLO-30 / openmapzim_world_base.zim)
```

Upsampling of parent tiles occurs **solely at runtime in the browser** via `upsampleParentTile()` (bilinear interpolation) when a user zooms past the highest installed native tile — never baked into UHD `.zim` archives on disk.

### 5.4 Known Implementation Hardening Points (Viewer Follow-Up)

Direct audit of [`viewer/src/protocol/terrain_relief_proto.ts`](../viewer/src/protocol/terrain_relief_proto.ts) identified three minor guards to keep in sync when wiring standalone UHD overlay packs in the viewer:

1. **`toResolvedOpts` `baseMaxZoom` check:** A standalone UHD overlay pack has no `tiles/terrain-base/` directory. In `resolveElevationGrid()`, when `z >= 16` misses `terrain-lidar` on the UHD overlay, it attempts `baseMaxZoom` down to `minZoom` (`16`). Setting `minZoom: 16` and `baseMaxZoom: 15` (so the loop executes zero iterations) avoids wasted 404 fetches against the overlay archive.
2. **`sampleElevationSync` zoom cap:** `sampleElevationSync()` currently loops from `opts.lidarMaxZoom` rather than `Math.max(opts.lidarMaxZoom, opts.uhdLidarMaxZoom)` when inside `uhdBounds` (unlike `sampleElevationAndSlope()` and `resolveElevationGrid()`, which already respect `uhdLidarMaxZoom`). Registering UHD packs with `lidarMaxZoom: 16` or `17` directly avoids this gap immediately.
3. **`terrazim-dem` fast path (`matching.length === 1`):** Because a UHD overlay pack always overlaps its parent base-state pack, `matching.length >= 2` is normally true and routes through `resolveComposedElevationGrid()`. If a user ever mounts a UHD pack *without* its base-state pack (`matching.length === 1`), `terrazim-dem` checks `tileContainedInBounds(...)` and `maxNativeLidarZ`, serving `z16–z17` directly and falling back to `flatZeroDemPng()` outside coverage.
