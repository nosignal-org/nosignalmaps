# NoSignalMaps Corpus Optimization — Technical Specification

> **Status:** Canonical Specification (Public-Clean)
> **Baseline Verified:** 2026-12-23
> **Scope:** Cross-pack deduplication (polygon-clipping & spatial grid sharding), lossless codec optimization, optional non-LiDAR `z15` quantization, zero-rerender `.zim + .zim.idx` repacking, MarineZIM 3-pack split overlap reduction, benchmark contracts, and atomic cutover across TerraZIM / OpenMapZIM and MarineZIM.
> **Companion Docs:** [`UPDATE_PIPELINE_SPEC.md`](UPDATE_PIPELINE_SPEC.md) · [`CORPUS_OPTIMIZATION_PLAN.md`](CORPUS_OPTIMIZATION_PLAN.md) · [`CORPUS_OPTIMIZATION_VALIDATION_SPEC.md`](CORPUS_OPTIMIZATION_VALIDATION_SPEC.md) · [`../marinezim/docs/pack-split-and-updates.md`](../marinezim/docs/pack-split-and-updates.md)
> **Schema Versions:** `nosignal.optimize-report.v1` · `nosignal.optimize-benchmark.v1` · `nosignal.catalog.v1` · `terrazim.zim-idx.v1` · `openmapzim.rf-clutter-config.v1`

---

## 1. Executive Verdict & Verified Baseline (2026-12-23)

### 1.1 Executive Verdict

**Keep `.zim + .zim.idx` as the canonical container format.** Measured container overhead across 587.378 GB of tile-bearing packs is only **2.354 GB (0.40%)**. Switching containers to PMTiles unclipped yields ~0% savings on the full corpus because **148.636 GB (25.3% of measured tile packs)** is cross-pack duplicate tile overlap caused by rectangular bounding boxes, and **not** container bloat.

Eliminating duplicate bbox overlap (Priority 1A polygon-clip with a 2-tile halo), tightening lossless encodings (Priority 2: Terrain-RGB WebP effort, Landcover 4-bit indexed grayscale-palette PNG, Imagery `z0–z7` stripping), and cleaning up MarineZIM overlaps + 3-pack splits (Priority 4) reduces the corpus by **~180–205 GB (~23% total)** while keeping `.zim + .zim.idx`, offline Kiwix compatibility, `TileAliaser` redirects, HTTP `206` byte-range slicing, and Iroh `16 KiB` BAO swarming completely intact. An opt-in Priority 3 (`z15` non-LiDAR `0.5 m` quantization behind a strict LiDAR mask) provides additional optional savings pending explicit sign-off.

### 1.2 Fleet & Catalog Totals

| Store / Endpoint | `.zim` Files | `.zim` Size | `.zim.idx` Files | `.zim.idx` Size | Combined Size |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **Primary Seeder NAS & Replica NAS** *(byte-for-byte identical)* | 205 | 810.098 GB (754.462 GiB) | 179 | 1.331 GB (1.240 GiB) | **811.429 GB** (755.702 GiB, `811,429,139,643` B) |
| **Live Catalog** (`https://bootstrap.nosignalmaps.com/v1/catalog.json`, `nosignal.catalog.v1`) | 204 | 809.017 GB | 179 | 1.331 GB | **810.348 GB** |

- **MarineZIM inclusion in live catalog:** 28 MarineZIM packs (18 regional + 10 US S-102 UHD, **48.536 GB** across 38 files), verified 3-way identical across Cloudflare R2, Primary Seeder NAS, and Replica NAS, with **384 blobs** on both Iroh seeders.
- **High-level split:** Map/geospatial subset = **655.01 GB (80.7%)**; Non-map Knowledge + UI Viewers = **156.42 GB (19.3%, always stays `.zim`)**.

### 1.3 Category Breakdown (Primary Seeder NAS & Replica NAS)

| Category | Pattern | `.zim` Count | `.zim` Size | `.idx` Count | `.idx` Size | Combined Size |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **Terrain** | `terrazim_*` | 56 | 521.687 GB | 56 | 0.921 GB | 522.607 GB |
| **Knowledge** *(Wikipedia, Field Manual, iFixit, Wikivoyage)* | *(non-map)* | 5 | 156.415 GB | 0 | 0.000 GB | 156.415 GB |
| **Streets** | `streetzim_*` | 1 | 34.884 GB | 0 | 0.000 GB | 34.884 GB |
| **MarineZIM — Regional** *(8 Global + 10 US)* | `marinezim_*` | 18 | 31.408 GB | 0 | 0.000 GB | 31.408 GB |
| **Imagery** | `nosignal_imagery_*` | 56 | 30.241 GB | 56 | 0.140 GB | 30.381 GB |
| **Landcover** | `nosignal_landcover_*` | 56 | 18.467 GB | 56 | 0.126 GB | 18.593 GB |
| **MarineZIM — US S-102 UHD** | `marinezim_*s102*` | 10 | 16.983 GB | 10 | 0.145 GB | 17.128 GB |
| **World Basemap** | `openmapzim_world_base.zim` | 1 | 0.012 GB | 1 | < 0.001 GB | 0.012 GB |
| **UI Viewers** | `openmapzim_viewer.zim`, `nosignal_ui_topo.zim` | 2 | 0.001 GB | 0 | 0.000 GB | 0.001 GB |
| **Total** | | **205** | **810.098 GB** | **179** | **1.331 GB** | **811.429 GB** |

*(Note: The rounded Combined column sums to 811.429 GB and `.zim` sums to 810.098 GB; the rounded `.idx` display values sum to 1.332 GB vs exact unrounded 1.331 GB due to rounding `< 0.001 GB`. Exact fleet total is `811,429,139,643` B / 811.429 GB.)*

### 1.4 Cross-Pack Duplicate Tile Overlap & Container Overhead

Across the 70 `REGIONS` definitions in `terrazim/regions.py`, pairwise bounding-box overlap accounts for **49.5% of total bbox area** across **232 overlapping pairs** (verified programmatically against `terrazim.regions.list_regions()`). Measured on the live 587.378 GB raster/tile-indexed subset:

| Layer Group (Packs) | Disk Size | Raw Tiles Size | ZIM Overhead | Total Tiles | Unique Tiles | Duplicate Tiles | Wasted Bytes | Dup Share |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Terrain (56)** | 521.687 GB | 519.915 GB | 1.772 GB (0.34%) | 26,810,598 | 20,337,965 | 6,472,633 | **136.224 GB** | 26.2% |
| **Imagery (56)** | 30.241 GB | 30.010 GB | 0.231 GB (0.77%) | 4,362,634 | 3,347,927 | 1,014,707 | **7.564 GB** | 25.2% |
| **Landcover (56)** | 18.467 GB | 18.378 GB | 0.089 GB (0.48%) | 4,042,721 | 3,053,818 | 988,903 | **4.689 GB** | 25.5% |
| **Marine S-102 UHD (10)** | 16.983 GB | 16.722 GB | 0.262 GB (1.54%) | 4,229,432 | 4,177,747 | 51,685 | **0.159 GB** | 1.0% |
| **Measured Total (178)** | **587.378 GB** | **585.025 GB** | **2.354 GB (0.40%)** | **39,445,385** | **30,917,457** | **8,527,928** | **148.636 GB** | **25.3%** |

### 1.5 Terrain Per-Zoom Breakdown (56 Packs)

| Zoom | Disk Tiles Size | Total Tiles | Unique Tiles Size | Duplicate Size | Dup Share |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `z8` | 0.218 GB | 4,174 | 0.142 GB | 0.076 GB | 35.1% |
| `z9` | 0.767 GB | 15,219 | 0.529 GB | 0.238 GB | 31.1% |
| `z10` | 2.648 GB | 57,746 | 1.888 GB | 0.760 GB | 28.7% |
| `z11` | 8.997 GB | 225,555 | 6.509 GB | 2.487 GB | 27.6% |
| `z12` | 27.262 GB | 824,023 | 19.852 GB | 7.410 GB | 27.2% |
| `z13` | 75.027 GB | 3,275,709 | 54.464 GB | 20.563 GB | 27.4% |
| `z14` | 105.381 GB | 4,624,254 | 78.137 GB | 27.244 GB | 25.9% |
| `z15` | 299.614 GB | 17,783,918 | 222.169 GB | 77.445 GB | 25.8% |

### 1.6 Additional Measured Overlaps

- **Imagery `z0–z7` global coarse tiles (all 56 packs):** Duplication rates are `z0–z1` **98.2%**, `z2` **95.9%**, `z3` **92.2%**, `z4` **86.5%**, `z5` **76.4%**, `z6` **59.5%**, `z7` **45.0%** (**~0.03 GB** total, redundant with `openmapzim_world_base.zim`).
- **MarineZIM regional bbox overlaps (18 regions, 23 overlapping pairs):** Verified against `../marinezim/marinezim/regions.py`; e.g., `na-canada-mexico` overlaps 100% of 8 US packs, `eu-atlantic-med` overlaps 100% of `eu-inland` (**~1–2 GB** estimated savings).

### 1.7 Container Format Verdict (`.zim` vs `.pmtiles` — 18 MarineZIM Regions)

| Scope / Region | `.zim` Size | `.pmtiles` Size | `.pmtiles` % of `.zim` | Notes |
| :--- | ---: | ---: | ---: | :--- |
| **All 18 MarineZIM Regions** | **31.408 GB** | **28.782 GB** | **91.6%** | 2.626 GB diff = companion assets (Coast Pilot, Light List, tides, routing, viewer HTML) |
| `eu-atlantic-med` | 3.634 GB | 3.443 GB | 94.8% | Zstd `.pbf` inside ZIM vs gzip in PMTiles |
| `us-alaska` | 5.079 GB | 4.815 GB | 94.8% | Large companion assets + bathymetry |
| `us-west` | 3.772 GB | 3.812 GB | 101.1% | `.zim` is *smaller* due to Zstd on `.pbf` |
| `us-se-fl-keys` | 0.661 GB | 0.681 GB | 103.0% | `.zim` is *smaller* due to Zstd on `.pbf` |

### 1.8 Corpus Format Comparison Matrix

| Option | Map/Geospatial Subset | Full Corpus Size | Delta vs Baseline | Key Trade-offs |
| :--- | ---: | ---: | ---: | :--- |
| **`.zim + .zim.idx` (Baseline)** | ~655 GB | ~811 GB | 0 GB (0%) | Current production; Kiwix + Iroh + HTTP `206` ready; 148.6 GB wasted in bbox overlap |
| **PMTiles (unclipped)** | ~651–658 GB | ~807–814 GB | ~0 GB (~0%) | Loses bundled companion assets, HTML viewers, Zstd `.pbf`, and Kiwix compatibility |
| **MBTiles (SQLite)** | +15–40 GB vs baseline | +15–40 GB vs baseline | +15 to +40 GB | SQLite B-tree/page overhead, poor streaming range characteristics, loses ZIM features |
| **`.zim + .zim.idx` (clipped + lossless)** *(Recommended)* | **~450–475 GB** | **~606–631 GB** | **-180 to -205 GB (-23%)** | Preserves all ZIM, Kiwix, `.zim.idx`, Iroh, and lossless elevation/class invariants |
| **PMTiles (deduped + lossless)** | ~445–470 GB | ~601–626 GB | -185 to -210 GB (-24%) | Only ~5 GB smaller than clipped ZIM; breaks Kiwix and requires sidecar companion archive |
| **COG rasters-only** | ~330–380 GB | ~486–536 GB | -275 to -325 GB | Incompatible with current browser/Kiwix/MapLibre tile-stacking runtime without major rewrite |

---

## 2. Exact Repo Touchpoints (Source-Verified)

| File | Symbol / Line(s) | Current Behavior & Optimization Relevance |
| :--- | :--- | :--- |
| `terrazim/regions.py` | `class RegionSpec` (L50), `REGIONS` (L108, L428), `get_region` (L431), `list_regions` (L439) | 70 rectangular bbox definitions (232 overlapping pairs). Source of bbox overlap; polygon clipping operates strictly downstream of `REGIONS`. |
| `terrazim/tiles/chunked_builder.py` | `split_bbox_into_chunks` (L71), `assign_tiles_to_chunks` (L97), `compute_buf_max_slope_deg` (L139), `_worker_render_chunk_batch` (L164), `img.save(..., lossless=True, quality=50, method=1)` (L224), `build_region_chunked` (L437), `build_zim_spatial_index(` (L1057) | Production terrain tiles were encoded with **fast WebP (`method=1, quality=50`)**, creating significant lossless re-encoding headroom via `method=4, quality=90` or `method=6, quality=100` without DEM re-rendering. |
| `terrazim/tiles/terrain_rgb.py` | `TERRAIN_OFFSET = -10000.0` (L45), `TERRAIN_STEP = 0.1` (L46), `encode_terrain_rgb` (L110), `decode_terrain_rgb` (L120), `render_terrain_tile` (L223), `img.save(..., lossless=True, quality=100)` (L265), `render_tiered_terrain_tiles` (L305) | Defines exact Terrain-RGB encoding (`-10000.0 m + (R*65536 + G*256 + B) * 0.1 m`). Used by `codecs.py` for exact `max_abs_error == 0.0 m` verification and optional `z15` non-LiDAR quantization. |
| `terrazim/zim/pack.py` | `_NO_COMPRESS_EXTS` (L29), `class ZimMetadata` (L74), `should_compress_entry` (L123), `pack_zim_archive` (L209), `aliaser = TileAliaser()` (L283), `add_redirection(` (L487) | Keeps `.webp`, `.png`, `.jpg`, `.jpeg`, `.woff2`, `.gz`, `.pmtiles` uncompressed (`Hint.COMPRESS = 0`) for `.zim.idx` range slicing; deduplicates small uniform tiles via `TileAliaser` redirects. |
| `terrazim/zim/ham_pack.py` | `RF_CLUTTER_CLASSES` (L476), `build_rf_clutter_zim` (L489, `mode="L"` at L554), `build_rf_clutter_zim_streaming` (L576) | Stores classes `0..8` as 8-bit grayscale PNG (`mode="L"`, `compress_level=6`). Preserves legacy `rf_clutter_*` naming/schema (`openmapzim.rf-clutter-config.v1`). |
| `terrazim/fetch/landcover.py` | `CLUTTER_CLASSES` (L40), `ESA_TO_CLUTTER_LUT` (L54), `UNIFORM_PNGS` (L103), `resolve_landcover_wave` (L106), `encode_clutter_png` (L308), `iter_worldcover_region_tiles` (L480), `build_worldcover_region_zim` (L566) | Encodes landcover tiles as `mode="L"`, `compress_level=4` (`Image.fromarray(arr, mode="L").save(...)`). Switching to 4-bit indexed PNG or lossless WebP `method=6` shrinks bytes while staying exact. |
| `terrazim/zim/imagery_pack.py` | `build_imagery_zim` (L155), `min_zoom: int = 0` (L162), `split_zoom: int = 12` (L164), `build_zim_spatial_index(` (L396) | Defaults to `min_zoom=0`, embedding duplicate global `z0–z7` tiles in all 56 imagery packs. |
| `terrazim/zim/zim_index.py` | `_TILE_RE` (L15), `_IMAGERY_TILE_RE` (L16), `_LAND_TILE_RE` (L17), `_TERRAIN_MARINE_RE` (L18), `_S102_MARINE_RE` (L19), `build_zim_spatial_index` (L47), `"zim_filename": zim_path.name` (L206), `read_tile_by_zim_index` (L222) | Parses openZIM 6.3 directory + uncompressed cluster offsets, resolves `TileAliaser` redirects, and writes `"zim_filename"`. Must be rebuilt after repack or rename. |
| `terrazim/zim/tile_alias.py` | `VECTOR_MAX_ALIAS_BYTES` (L8), `RASTER_MAX_ALIAS_BYTES` (L9), `class TileAliaser` (L13), `digest_key` (L27), `register` (L31), `stats` (L58) | 88-bit BLAKE2b + byte-length deduplication for small vector (`<=128 B`) and raster (`<=640 B`) tiles. Repacker must preserve canonical/alias relationships across clipped tile subsets. |
| `viewer/src/protocol/terrain_relief_proto.ts` | `maskGridToBounds` (L184), `decodeTerrainBlob` (L220), `registerTerrainArchives` (L1241), `terrazim-dem` (L1247–L1250), `terrazim-relief` (L1308–L1312) | Decodes WebP/PNG Terrain-RGB blobs via `createImageBitmap` + canvas `getImageData`; merges overlapping archives in `resolveComposedElevationGrid`. Clipped neighbors fall through cleanly on HTTP 404. |
| `viewer/src/protocol/landcover_proto.ts` | `LUT_PAPER` (L31), `decodeGrayscaleTile` (L122), `registerLandcoverArchives` (L187), `terrazim-clutter` (L199–L201), `const size = 256` (L219) | **Critical constraint:** `decodeGrayscaleTile` reads `rgba[p]` (the **Red channel** of `getImageData`). Any 4-bit indexed PNG (`mode="P"`) **MUST** use an identity grayscale palette `(c, c, c)` for `c=0..15` so `createImageBitmap()` decodes exact class indices `0..8`. |
| `scripts/sync_drive_to_nas_and_r2.sh` | `R2_PREFIX=` (L24, L214–L217), `is_idx_optional_pack` (L226), `publish_one_file` (L308), `build_r2_target` (L344) | Atomic hardlink/copy publishing (`.tmp.$$` -> `mv -f`), `.idx` published before `.zim`, optional `.outboard` sync, and multi-prefix R2 routing. |
| `../marinezim/marinezim/regions.py` | `class RegionSpec` (L9), `REGIONS` (L65), `get_region` (L484), `list_regions` (L492) | 18 MarineZIM regional bbox definitions (23 overlapping pairs). |
| `../marinezim/docs/pack-split-and-updates.md` | Sections 1–6 (L1–L98) | Canonical MarineZIM 3-pack split (`nosignal_ui_marine.zim`, `marine_charts`, `marine_bathy` + `.zim.idx`) and `blake3_root` provenance contract. |

---

## 3. Target Module Contracts (`terrazim/optimize/`)

All new optimization logic lives under a clean, isolated subpackage `terrazim/optimize/`. No production packs, NAS paths, or R2 buckets are ever mutated implicitly.

### 3.1 `terrazim/optimize/__init__.py`

Constants and public re-exports:

```python
OPTIMIZE_REPORT_SCHEMA: str = "nosignal.optimize-report.v1"
OPTIMIZE_BENCHMARK_SCHEMA: str = "nosignal.optimize-benchmark.v1"
DEFAULT_HALO_TILES: int = 2
DEFAULT_TERRAIN_CODEC: str = "webp_lossless_m4_q90"
DEFAULT_LANDCOVER_CODEC: str = "png_indexed4_oxipng"
```

Re-exports:
- From `terrazim.optimize.clip`: `PolygonClipConfig`, `load_region_polygon`, `tile_in_polygon_halo`, `compute_kept_tiles_for_polygon`, `tile_to_shard_key`, `compute_residual_overlap_stats`, `verify_cross_border_seam`
- From `terrazim.optimize.codecs`: `TERRAIN_CODECS`, `LANDCOVER_CODECS`, `CodecResult`, `reencode_terrain_webp`, `reencode_landcover_tile`, `should_strip_coarse_tile`, `quantize_non_lidar_z15`, `reencode_quantized_terrain_z15`
- From `terrazim.optimize.repack`: `RepackOptions`, `repack_zim_polygon_clip`, `validate_optimize_report`
- From `terrazim.optimize.benchmark`: `benchmark_pack`, `estimate_pack_savings_from_idx`, `validate_optimize_benchmark`

### 3.2 `terrazim/optimize/clip.py`

Implements **Priority 1A** (polygon-clipped state/province packs with `halo_tiles: int = 2`) using public-domain boundary polygons (**US Census Cartographic Boundary Files**, **Statistics Canada Boundary Files**, **Natural Earth 10m Admin-1**), and **Priority 1B** (optional non-overlapping `z5`/`z6` spatial grid shard mapping).

```python
@dataclass(frozen=True)
class PolygonClipConfig:
    region_slug: str
    polygon_geojson_path: Path | None = None
    halo_tiles: int = 2
    shard_grid_zoom: int | None = None  # 5 or 6 for Option 1B
    shard_id: str | None = None         # e.g. "z6_14_23"

def load_region_polygon(
    region_slug: str,
    *,
    polygon_source: Path | None = None,
) -> BaseGeometry: ...

def tile_in_polygon_halo(
    z: int,
    x: int,
    y: int,
    polygon_geom: Any,
    *,
    halo_tiles: int = 2,
) -> bool: ...

def compute_kept_tiles_for_polygon(
    tiles: Iterable[tuple[int, int, int]],
    polygon_geom: Any,
    *,
    halo_tiles: int = 2,
) -> set[tuple[int, int, int]]: ...

def tile_to_shard_key(
    z: int,
    x: int,
    y: int,
    *,
    shard_zoom: int = 6,
) -> str: ...

def compute_residual_overlap_stats(
    pack_tile_sets: dict[str, set[tuple[int, int, int]]],
) -> dict[str, Any]: ...

def verify_cross_border_seam(
    zim_a: Path,
    zim_b: Path,
    border_geom: Any,
    *,
    layer: str = "terrain",
) -> dict[str, Any]: ...
```

**Behavioral contracts:**
- `load_region_polygon` returns a valid EPSG:4326 Shapely geometry (`shapely.validation.make_valid`). Multi-state slugs (e.g., `us-nh-vt-me`, `us-ma-ct-ri`, `us-md-de-dc`, `ca-sk-mb`, `ca-atlantic`, `ca-yt-nt`) return the deterministic `unary_union` of member administrative polygons. Raises `FileNotFoundError` if `polygon_source` is missing or `KeyError` if `region_slug` is absent from the source file.
- `tile_in_polygon_halo` / `compute_kept_tiles_for_polygon` keep a tile `(z, x, y)` if its Web Mercator bounds intersect `polygon_geom` **or** if its `(x, y)` tile coordinate is within Chebyshev distance `<= halo_tiles` of any intersecting tile at the same zoom `z`. `halo_tiles == 0` keeps strictly intersecting tiles; `halo_tiles < 0` raises `ValueError`.
- `tile_to_shard_key` supports Option 1B (`shard_zoom` in `{5, 6}`): shifts `(x, y)` right by `z - shard_zoom` when `z >= shard_zoom` returning `f"z{shard_zoom}_{px}_{py}"`, else `f"global_z{z}"`.
- `compute_residual_overlap_stats` returns `{"total_tiles": int, "unique_tiles": int, "duplicate_tiles": int, "overlap_pct": float, "overlapping_pairs": int}`.
- `verify_cross_border_seam` inspects all tiles intersecting `border_geom` across zoom levels shared by `zim_a` and `zim_b`, following `TileAliaser` redirects safely. For `layer="terrain"`, compares decoded `decode_terrain_rgb` elevations (`max_abs_error_m`). For `layer="landcover"`, compares decoded RGBA Red-channel class indices (`mismatched_pixels`). For other layers (e.g., `"imagery"`), compares decoded RGB pixels (`mismatched_pixels`). Returns `{"ok": bool, "shared_seam_tiles": int, "missing_in_a": int, "missing_in_b": int, "byte_mismatches": int, "max_abs_error_m": float, "mismatched_pixels": int, "layer": str}` where `ok` requires `shared_seam_tiles > 0`, zero missing tiles on either side, `max_abs_error_m == 0.0`, and `mismatched_pixels == 0`.

### 3.3 `terrazim/optimize/codecs.py`

Implements **Priority 2** (lossless Terrain-RGB WebP/`oxipng`, lossless Landcover 4-bit indexed grayscale-palette PNG / `oxipng -o 4` / lossless WebP `method=6`, Imagery `z0–z7` stripping) and **Priority 3** (opt-in `z15` non-LiDAR `0.5 m` quantization with strict LiDAR mask).

```python
TERRAIN_CODECS: tuple[str, ...] = (
    "keep",
    "webp_lossless_m4_q90",
    "webp_lossless_m6_q100",
    "oxipng",
)
LANDCOVER_CODECS: tuple[str, ...] = (
    "keep",
    "png_indexed4",
    "png_indexed4_oxipng",
    "webp_lossless_m6",
)

@dataclass(frozen=True)
class CodecResult:
    data: bytes
    ext: str
    mimetype: str
    codec: str
    bytes_before: int
    bytes_after: int
    max_abs_error_m: float = 0.0
    mismatched_pixels: int = 0

def reencode_terrain_webp(
    raw_bytes: bytes,
    *,
    codec: str = "webp_lossless_m4_q90",
    src_ext: str = ".webp",
    verify_exact: bool = True,
) -> CodecResult: ...

def reencode_landcover_tile(
    raw_bytes: bytes,
    *,
    codec: str = "png_indexed4_oxipng",
    verify_exact: bool = True,
) -> CodecResult: ...

def should_strip_coarse_tile(
    z: int,
    *,
    strip_coarse_z_below: int | None = None,
) -> bool: ...

def quantize_non_lidar_z15(
    elev_m: np.ndarray,
    lidar_mask: np.ndarray | None,
    *,
    z: int,
    step_m: float = 0.5,
    enabled: bool = False,
) -> tuple[np.ndarray, dict[str, float]]: ...

def reencode_quantized_terrain_z15(
    raw_bytes: bytes,
    lidar_mask: np.ndarray,
    *,
    step_m: float = 0.5,
    codec: str = "webp_lossless_m4_q90",
    enabled: bool = False,
) -> CodecResult: ...
```

**Behavioral contracts:**
- **Terrain-RGB lossless (`reencode_terrain_webp`):**
  - `webp_lossless_m4_q90` saves `PIL.Image` RGB with `format="WEBP", lossless=True, quality=90, method=4`.
  - `webp_lossless_m6_q100` saves with `format="WEBP", lossless=True, quality=100, method=6`.
  - `oxipng` writes PNG then invokes `oxipng -o 4` if installed (falling back cleanly to Pillow `optimize=True, compress_level=9`).
  - When `verify_exact=True`, decodes original and candidate via `decode_terrain_rgb()` and asserts `max_abs_error_m == 0.0`; raises `ValueError` on any mismatch.
  - Size guard: if `codec != "keep"` and `len(candidate) >= len(raw_bytes)` (same extension), retains `raw_bytes` so re-encoding never inflates tiles.
- **Landcover lossless (`reencode_landcover_tile`):**
  - `png_indexed4` / `png_indexed4_oxipng` converts `0..15` class tile to `mode="P"` (4-bit indexed PNG) with **strict identity grayscale palette**: entry `i -> (i, i, i)` for `i in range(16)` (remaining palette entries `(0, 0, 0)`). This guarantees `viewer/src/protocol/landcover_proto.ts` `decodeGrayscaleTile()` (`createImageBitmap` -> `canvas.getImageData` -> `rgba[p]`) reads the **exact** class index `0..8` across Chromium, Safari/WebKit, and Firefox.
  - `png_indexed4_oxipng` runs `oxipng -o 4` on the 4-bit indexed PNG if `oxipng` is available on `PATH`; otherwise emits Pillow-optimized 4-bit indexed PNG.
  - `webp_lossless_m6` encodes RGB `(c, c, c)` (or grayscale expanded to RGB) with `format="WEBP", lossless=True, quality=100, method=6` so `rgba[p] == c` identically.
  - When `verify_exact=True`, verifies `mismatched_pixels == 0` on the decoded Red channel (`arr_out[..., 0] == arr_in`); raises `ValueError` on any pixel mismatch or out-of-range class value (`> 15`).
  - Note: changing landcover extension (e.g., `.png` -> `.webp`) requires updating `map-config.json` `sources.rfClutter` and keeping `viewer/src/protocol/landcover_proto.ts` `tileTemplate` synchronized; `png_indexed4` / `png_indexed4_oxipng` keep `.png` for 100% zero-viewer-change drop-in compatibility.
- **Imagery coarse stripping (`should_strip_coarse_tile`):** Returns `True` iff `strip_coarse_z_below is not None and z < strip_coarse_z_below`. Passing `8` removes `z0–z7` from imagery packs; viewers fall back to `openmapzim_world_base.zim`.
- **Priority 3 opt-in quantization (`quantize_non_lidar_z15`):**
  - Strictly opt-in (`enabled=False` by default). When `not enabled` or `z != 15`, returns `(elev_m, {"lidar_max_abs_error_m": 0.0, "non_lidar_max_abs_error_m": 0.0, "quantized_pixels": 0})`.
  - When `enabled=True` and `z == 15`: **requires** a boolean `lidar_mask` matching `elev_m.shape` (raises `ValueError` if `lidar_mask is None` or shape mismatches, or if `step_m <= 0`).
  - Pixels where `lidar_mask == True` are **never modified** (`lidar_max_abs_error_m == 0.0`).
  - Pixels where `lidar_mask == False` are rounded to nearest `step_m` grid (`np.round(elev / step_m) * step_m`), bounding error to `non_lidar_max_abs_error_m <= step_m / 2.0 + 1e-6` (`<= 0.25 m` for `step_m = 0.5`).

### 3.4 `terrazim/optimize/repack.py`

Zero-rerender streaming `.zim + .zim.idx` repacker preserving `TileAliaser` redirects, companion assets, `map-config.json`, metadata, and `Hint.COMPRESS = 0` on uncompressed tile clusters.

```python
@dataclass(frozen=True)
class RepackOptions:
    halo_tiles: int = 2
    polygon_source: Path | None = None
    shard_grid_zoom: int | None = None
    terrain_codec: str = "keep"
    landcover_codec: str = "keep"
    strip_coarse_z_below: int | None = None
    quantize_non_lidar_z15_m: float | None = None
    lidar_mask_path: Path | None = None
    emit_idx: bool = True
    compute_blake3: bool = True
    dry_run: bool = False
    workers: int = 4
    cluster_size: int = 2 * 1024 * 1024
    supersedes: str | None = None
    strict_lossless: bool = True

def repack_zim_polygon_clip(
    src_zim: Path,
    dst_zim: Path,
    *,
    region_slug: str,
    polygon_geom: Any | None = None,
    halo_tiles: int = 2,
    terrain_codec: str = "keep",
    landcover_codec: str = "keep",
    strip_coarse_z_below: int | None = None,
    quantize_non_lidar_z15_m: float | None = None,
    lidar_mask_by_tile: dict[tuple[int, int, int], np.ndarray] | None = None,
    emit_idx: bool = True,
    compute_blake3: bool = True,
    dry_run: bool = False,
    workers: int = 4,
    cluster_size: int = 2 * 1024 * 1024,
    supersedes: str | None = None,
    strict_lossless: bool = True,
) -> dict[str, Any]: ...

def validate_optimize_report(report: dict[str, Any]) -> list[str]: ...
```

**Behavioral contracts:**
1. **Zero-rerender streaming:** Reads entries directly from `src_zim` via `libzim.reader.Archive` without downloading DEMs or re-rendering terrain.
2. **Entry preservation:** Copies all ZIM metadata (`Name`, `Title`, `Description`, `LongDescription`, `Creator`, `Publisher`, `Language`, `Date`, `Tags`, `Source`), `Illustration_48x48@1`, `index.html`, `map-config.json`, viewer assets, and companion data files verbatim (preserving `should_compress_entry` hints: `Hint.COMPRESS = 0` for `.webp/.png/.jpg/.woff2/.pmtiles` and entries `>= 200 MiB`, `Hint.COMPRESS = 1` for text/JSON/PBF/HTML under `200 MiB`).
3. **Safe `TileAliaser` redirect handling:** If a redirect's original canonical target tile is clipped out while the alias tile is kept, the repacker **promotes the first kept alias tile to canonical** and redirects all remaining kept aliases to that new canonical path — zero dangling redirects.
4. **Atomic writes:** Writes `<dst_zim>.tmp` and `<dst_zim>.idx.tmp`; renames `.idx.tmp -> .idx` first and `.tmp -> <dst_zim>` second via `os.replace()`. Cleans up `.tmp` files on any exception.
5. **Dry-run safety:** When `dry_run=True`, performs full tile classification/filtering counts and writes **zero** output or `.tmp` files.
6. **Exact `.zim.idx` parity:** Calls `build_zim_spatial_index(dst_zim, tmp_idx)` so `"zim_filename"` matches `dst_zim.name`, `"sha256"` matches the new archive, and every kept tile (including redirected aliases) has a valid `[offset, length]`.
7. **Provenance:** Computes 64-char lowercase hex `sha256` and `blake3_root` (`blake3>=0.4`) when `compute_blake3=True`.
8. **Deterministic output:** Sorts entries and redirects deterministically and disables non-deterministic temp metadata.
9. **Opt-in quantization & `strict_lossless` guard:** `strict_lossless` defaults to `True`. When `strict_lossless=True`, passing any non-`None` `quantize_non_lidar_z15_m` immediately raises `ValueError` (even when `dry_run=True`), blocking near-lossless Option 3 quantization unless callers explicitly opt out with `strict_lossless=False`. Additionally, if `quantize_non_lidar_z15_m is not None` and `lidar_mask_by_tile is None`, raises `ValueError` immediately before opening output files.

### 3.5 `terrazim/optimize/benchmark.py`

Non-destructive single-state benchmark runner projecting full-corpus wall-clock and byte savings before bulk repacking.

```python
def benchmark_pack(
    src_zim: Path,
    *,
    region_slug: str,
    work_dir: Path,
    polygon_geom: Any | None = None,
    halo_tiles: int = 2,
    terrain_codecs: tuple[str, ...] = ("keep", "webp_lossless_m4_q90", "webp_lossless_m6_q100"),
    landcover_codecs: tuple[str, ...] = ("keep", "png_indexed4", "png_indexed4_oxipng", "webp_lossless_m6"),
    strip_coarse_z_below: int | None = None,
    corpus_tile_count: int = 39_445_385,
    corpus_disk_bytes: int = 587_378_000_000,
    workers: int = 4,
) -> dict[str, Any]: ...

def validate_optimize_benchmark(payload: dict[str, Any]) -> list[str]: ...

def estimate_pack_savings_from_idx(
    idx_path: Path,
    zim_size_bytes: int,
    polygon_geom: Any,
    *,
    halo_tiles: int = 2,
    strip_coarse_z_below: int | None = None,
) -> dict[str, Any]: ...
```

- `estimate_pack_savings_from_idx` reads a `.zim.idx` JSON sidecar without touching the `.zim` archive, deduplicates shared canonical `(offset, length)` spans so `TileAliaser` redirects are never double-counted, promotes any span referenced by a kept alias tile, and enforces exact conservation: `raw_kept_bytes + clip_saved_bytes + strip_saved_bytes == raw_input_bytes`. Returns `{"input_tiles", "kept_tiles", "clipped_tiles", "stripped_coarse_tiles", "raw_input_bytes", "raw_kept_bytes", "clip_saved_bytes", "strip_saved_bytes", "est_post_bytes", "zim_overhead_bytes", "by_zoom_kept_bytes", "by_zoom_clipped_bytes"}`.

---

## 4. CLI Contracts (`terrazim/cli.py`)

Follows existing Click conventions in `terrazim/cli.py` (`build-rf-clutter`, `build-rf-clutter-wave`, `pack-zim`): JSON summary to stdout, progress logs to stderr, `--dry-run` performing zero mutations.

### 4.1 `optimize-pack`

```text
nosignalmaps-forge optimize-pack INPUT_ZIM [OPTIONS]
```

| Flag | Type / Choice | Default | Description |
| :--- | :--- | :--- | :--- |
| `INPUT_ZIM` | positional path | required | Source `.zim` archive (read-only) |
| `-o`, `--output` | path | required unless `--dry-run` | Output `.zim` path |
| `--region` | string | required | Canonical region slug (e.g., `us-co`, `us-nc`) |
| `--polygon-source` | path | `None` | PD GeoJSON/GPKG boundary dataset (Census / StatCan / NE) |
| `--halo-tiles` | int | `2` | Tile-grid halo buffer around region polygon (`>= 0`) |
| `--shard-grid-zoom` | choice `5`, `6` | `None` | Enable Option 1B spatial grid sharding at `z5` or `z6` |
| `--terrain-codec` | choice `keep`, `webp_lossless_m4_q90`, `webp_lossless_m6_q100`, `oxipng` | `keep` | Lossless Terrain-RGB tile re-encode mode |
| `--landcover-codec` | choice `keep`, `png_indexed4`, `png_indexed4_oxipng`, `webp_lossless_m6` | `keep` | Lossless landcover class tile re-encode mode |
| `--strip-coarse-z-below` | int | `None` | Drop tiles with `z < N` (e.g., `8` strips imagery `z0–z7`) |
| `--quantize-non-lidar-z15-m` | float | `None` | Opt-in Priority 3 non-LiDAR `z15` step (e.g., `0.5`); requires `--lidar-mask-dir` |
| `--lidar-mask-dir` | path | `None` | Per-tile boolean LiDAR mask directory required when quantizing |
| `--build-idx / --no-idx` | bool | `True` | Rebuild companion `<output>.idx` sidecar |
| `--supersedes` | string | `None` | Previous pack ID / filename for `nosignal.catalog.v1` |
| `--report-json` | path | `None` | Write `nosignal.optimize-report.v1` JSON to file |
| `--workers` | int | `4` | Worker threads/processes for codec & libzim packing |
| `--dry-run` | flag | `False` | Compute counts & report without writing `.zim`, `.idx`, or `.tmp` |

### 4.2 `optimize-wave`

```text
nosignalmaps-forge optimize-wave --input-dir DIR --output-dir DIR [OPTIONS]
```

| Flag | Type / Choice | Default | Description |
| :--- | :--- | :--- | :--- |
| `--input-dir` | path | required | Directory containing source `.zim` packs |
| `--output-dir` | path | required | Staging directory for repacked `.zim + .zim.idx` |
| `--layer` | choice `terrain`, `imagery`, `landcover`, `marine_bathy`, `all` | `all` | Filter which pack layer(s) to repack |
| `--regions` | string | `None` | Comma-separated region slugs (default: all matching packs) |
| `--polygon-source` | path | `None` | PD boundary polygon source |
| `--halo-tiles` | int | `2` | Tile-grid halo buffer |
| `--shard-grid-zoom` | choice `5`, `6` | `None` | Optional Option 1B shard zoom |
| `--terrain-codec` | choice (same as `optimize-pack`) | `keep` | Lossless Terrain-RGB re-encode mode |
| `--landcover-codec` | choice (same as `optimize-pack`) | `keep` | Lossless landcover re-encode mode |
| `--strip-coarse-z-below` | int | `None` | Drop tiles with `z < N` |
| `--quantize-non-lidar-z15-m` | float | `None` | Opt-in Priority 3 step |
| `--lidar-mask-dir` | path | `None` | Required if `--quantize-non-lidar-z15-m` is set |
| `--build-idx / --no-idx` | bool | `True` | Emit `.zim.idx` sidecars |
| `--parallel-packs` | int | `2` | Concurrent pack repacks (LPT largest-first scheduling) |
| `--workers-per-pack` | int | `4` | Workers per pack repack |
| `--summary-json` | path | `None` | Wave summary JSON containing per-pack `nosignal.optimize-report.v1` entries |
| `--dry-run` | flag | `False` | Plan wave without modifying disk |

### 4.3 `benchmark-pack`

```text
nosignalmaps-forge benchmark-pack INPUT_ZIM --region SLUG --work-dir DIR [OPTIONS]
```

| Flag | Type / Choice | Default | Description |
| :--- | :--- | :--- | :--- |
| `INPUT_ZIM` | positional path | required | Single-state source `.zim` (read-only) |
| `--region` | string | required | Region slug (e.g., `us-co` or `us-nc`) |
| `--work-dir` | path | required | Temporary scratch directory (isolated from production) |
| `--polygon-source` | path | `None` | PD boundary polygon source |
| `--halo-tiles` | int | `2` | Halo buffer to evaluate |
| `--terrain-codec` | multiple string | `keep`, `webp_lossless_m4_q90`, `webp_lossless_m6_q100` | Terrain codec variants to compare |
| `--landcover-codec` | multiple string | `keep`, `png_indexed4`, `png_indexed4_oxipng`, `webp_lossless_m6` | Landcover codec variants to compare |
| `--strip-coarse-z-below` | int | `None` | Optional coarse zoom strip test |
| `--workers` | int | `4` | Worker count for timing calibration |
| `--output-json` | path | `None` | Write `nosignal.optimize-benchmark.v1` JSON |
| `--dry-run` | flag | `False` | Report candidate matrix without running re-encodes |

---

## 5. JSON Schemas & Catalog Transition Contract

### 5.1 `nosignal.optimize-report.v1`

Emitted by `repack_zim_polygon_clip()` and `optimize-pack`. Required top-level fields:
`schema`, `generated_at`, `region`, `src_zim`, `dst_zim`, `dry_run`, `options`, `tiles`, `bytes`, `integrity`, `wall_clock_seconds`.

```json
{
  "schema": "nosignal.optimize-report.v1",
  "generated_at": "2026-12-23T12:00:00Z",
  "region": "us-co",
  "src_zim": "terrazim_us_co.zim",
  "dst_zim": "terrazim_us_co_opt.zim",
  "dry_run": false,
  "supersedes": "terrazim_us_co",
  "options": {
    "halo_tiles": 2,
    "shard_grid_zoom": null,
    "terrain_codec": "webp_lossless_m4_q90",
    "landcover_codec": "keep",
    "strip_coarse_z_below": null,
    "quantize_non_lidar_z15_m": null,
    "strict_lossless": true
  },
  "tiles": {
    "input_total": 420000,
    "kept_total": 318450,
    "clipped_out": 101550,
    "stripped_coarse": 0,
    "aliased_preserved": 14200,
    "aliases_promoted_to_canonical": 312,
    "by_zoom_kept": { "8": 64, "15": 210400 }
  },
  "bytes": {
    "src_zim_bytes": 9123456789,
    "dst_zim_bytes": 6234567890,
    "dst_idx_bytes": 11234567,
    "bytes_saved": 2888888899,
    "savings_pct": 31.66
  },
  "integrity": {
    "archive_check_ok": true,
    "idx_tile_count": 318450,
    "idx_filename_matches": true,
    "max_abs_error_m": 0.0,
    "lidar_max_abs_error_m": 0.0,
    "non_lidar_max_abs_error_m": 0.0,
    "mismatched_pixels": 0,
    "sha256": "<64-hex>",
    "blake3_root": "<64-hex>"
  },
  "wall_clock_seconds": 142.8
}
```

### 5.2 `nosignal.optimize-benchmark.v1`

Emitted by `benchmark_pack()` and `benchmark-pack`. Required top-level fields:
`schema`, `generated_at`, `region`, `src_zim`, `baseline_bytes`, `baseline_tile_count`, `variants`, `projection`, `workers`.

```json
{
  "schema": "nosignal.optimize-benchmark.v1",
  "generated_at": "2026-12-23T11:30:00Z",
  "region": "us-co",
  "src_zim": "terrazim_us_co.zim",
  "baseline_bytes": 9123456789,
  "baseline_tile_count": 420000,
  "workers": 16,
  "variants": [
    {
      "name": "clip_h2_keep",
      "halo_tiles": 2,
      "terrain_codec": "keep",
      "landcover_codec": "keep",
      "strip_coarse_z_below": null,
      "kept_tiles": 318450,
      "output_bytes": 6812345678,
      "savings_bytes": 2311111111,
      "savings_pct": 25.33,
      "max_abs_error_m": 0.0,
      "mismatched_pixels": 0,
      "wall_clock_seconds": 48.2,
      "tiles_per_sec": 6606.8
    },
    {
      "name": "clip_h2_webp_m4_q90",
      "halo_tiles": 2,
      "terrain_codec": "webp_lossless_m4_q90",
      "landcover_codec": "keep",
      "strip_coarse_z_below": null,
      "kept_tiles": 318450,
      "output_bytes": 6234567890,
      "savings_bytes": 2888888899,
      "savings_pct": 31.66,
      "max_abs_error_m": 0.0,
      "mismatched_pixels": 0,
      "wall_clock_seconds": 184.6,
      "tiles_per_sec": 1725.1
    }
  ],
  "projection": {
    "corpus_tile_count": 39445385,
    "corpus_disk_bytes": 587378000000,
    "recommended_variant": "clip_h2_webp_m4_q90",
    "projected_corpus_bytes": 401400000000,
    "projected_savings_bytes": 185978000000,
    "projected_wall_clock_hours": 6.35
  }
}
```

### 5.3 `nosignal.catalog.v1` `supersedes` Transition Contract

When an optimized pack replaces a live pack in `https://bootstrap.nosignalmaps.com/v1/catalog.json` (`nosignal.catalog.v1`):
- The new entry carries a distinct immutable `id` / `filename` (e.g., version suffix or `_opt` tag), its new `blake3_root`, `size_bytes`, `idx_filename`, `idx_blake3_root`, `outboard_object_key`, and **`"supersedes": "<previous-pack-id>"`**.
- The previous pack entry remains readable on R2 and NAS during the cutover drain window so in-flight clients never receive `HTTP 404` on mid-download byte ranges.
- `CatalogComposer` hides any pack whose `id` is referenced by a newer active pack's `supersedes` field once the replacement is verified installed.
- Rollback flips the catalog back to `catalog_seq + 1` referencing the retained previous `id` and `blake3_root` (strictly monotonic `catalog_seq`, never decrementing `catalog_seq`, preserving anti-rollback guarantees from `UPDATE_PIPELINE_SPEC.md` §3.1).

---

## 6. Priority 4: MarineZIM 3-Pack Split & 23 Overlapping Regional Pairs

Per canonical spec [`../marinezim/docs/pack-split-and-updates.md`](../marinezim/docs/pack-split-and-updates.md) and registry [`../marinezim/marinezim/regions.py`](../marinezim/marinezim/regions.py):

1. **3-Pack Split (eliminates 2.626 GB viewer/asset duplication & decouples weekly churn):**
   - `nosignal_ui_marine.zim` (`layerKind: "marine_viewer"`, `< 2.0 MB`, Zstd, no `.idx`)
   - `nosignal_marine_charts_<region>_<YYYY-MM>.zim` (`layerKind: "marine_charts"`, `dataOnly: true`, Zstd `.pbf` + Coast Pilot / Light List / tides / routing, idx-optional; **~2.19 GB** across all 10 US regions)
   - `nosignal_marine_bathy_<region>_<YYYY-MM>.zim` (`layerKind: "marine_bathy"`, `dataOnly: true`, `Compression.none` WebP `terrain/` + `terrain-s102/`, **mandatory `.zim.idx`**)
   - Monolithic fallback (`--pack-mode monolithic`) retained on-demand for standalone Kiwix iOS sandboxes.
2. **23 Overlapping Regional Pairs (`~1–2 GB` est. savings):**
   - Clip `na-canada-mexico` (`(-141, 14.5, -52, 62)`) against US EEZ/coastline polygons so it no longer overlaps 100% of 8 US regional packs.
   - Clip `eu-atlantic-med` (`(-12, 34, 36, 66)`) against `eu-inland` (`(-5, 45, 17.5, 55.5)`) where non-overlapping marine/inland boundaries apply.
   - Preserve MarineZIM US S-102 UHD overlap at **`<= 1.5%`** (baseline measured: **1.0%**, 0.159 GB across 4,229,432 tiles).

---

## 7. Atomic Cutover Contract

1. **Isolated Staging:** Build all repacked artifacts into a separate staging directory on Homelab Builder NVMe scratch; never overwrite live NAS directories in place.
2. **`.zim.idx` Rebuild & Parity:** Rebuild every `<pack>.zim.idx` via `build_zim_spatial_index()` updating `"zim_filename"`, `"size_bytes"`, `"sha256"`, and every tile `[offset, length]`. Verify `Archive.check() == True` and 100% tile read parity across direct and `TileAliaser`-redirected entries.
3. **3-Way BLAKE3 Parity:** Compute 64-hex `blake3_root` for every `.zim`, `.zim.idx`, and `.outboard`. Upload to Cloudflare R2 (`nosignalmesh-seed-private`, multi-prefix `packs/maps/<layer>/<version-tag>/`) and sync to Primary Seeder NAS and Replica NAS via `scripts/sync_drive_to_nas_and_r2.sh` (publishing `.idx` before `.zim`). Confirm **3-way identical BLAKE3 digests** across Primary Seeder NAS, Replica NAS, and Cloudflare R2.
4. **Iroh Seeder Registration:** Run `import-dir` on both Iroh seeders against the staged release directory, verify `complete == true` and expected blob counts before exposing the new catalog.
5. **Signed `nosignal.catalog.v1` Promotion:** Increment `catalog_seq`, attach `supersedes` pointers on all replaced packs, sign offline with the pinned Ed25519 Release Signing Key, and atomically swap `v1/catalog.json` on `https://bootstrap.nosignalmaps.com/v1/catalog.json`. Retain superseded baselines on NAS/R2 until rollback drill & drain window complete.

---

## 8. Non-Goals, Invariants & Compatibility Matrix

### 8.1 Non-Goals
- No conversion away from `.zim + .zim.idx` to PMTiles, MBTiles, or COG-only archives.
- No modification or recompression of the 5 non-map Knowledge ZIMs (156.415 GB) or 2 UI Viewer ZIMs (0.001 GB).
- No lossy Terrain-RGB quantization without explicit user sign-off (`--quantize-non-lidar-z15-m` defaults to `None` / disabled).
- No DEM re-downloading or re-rendering during Priorities 1–2 (purely zero-rerender repacks).
- No modification of `terrazim/regions.py` bbox definitions (clipping is downstream; bbox metadata stays intact for coarse lookup).

### 8.2 Hard Invariants
- **Elevation fidelity (Priorities 1 & 2):** `max_abs_error_m == 0.0` (exact `0.1 m` Terrain-RGB roundtrip).
- **Elevation fidelity (Priority 3 opt-in):** `lidar_max_abs_error_m == 0.0`; `non_lidar_max_abs_error_m <= 0.25` (at `step_m = 0.5`).
- **Landcover fidelity:** `mismatched_pixels == 0` across classes `0..8`; 4-bit indexed PNG palette MUST remain identity grayscale `(c, c, c)` for `c=0..15`.
- **Offline viewer purity:** `external_requests == []` across all bundled viewers and stubs.
- **Uncompressed tile clusters:** `Hint.COMPRESS = 0` (`Compression.none`) on `.webp`/`.png`/`.jpg`/`.woff2` and any entry `>= 200 MiB` so `.zim.idx` HTTP `206 Range` slicing stays exact.
- **Public-release hygiene:** Zero private IPs, personal usernames, absolute user-home paths, or credentials in committed specs, code, or logs.

### 8.3 Compatibility Matrix

| Consumer / Contract | Compatibility Impact | Required Action |
| :--- | :--- | :--- |
| **`rf_clutter_*` legacy aliases & `openmapzim.rf-clutter-config.v1`** | 100% backwards-compatible | Keep `rf_clutter` `layerKind`, class IDs `0..8`, and `.png` tile extension (with `png_indexed4` / `png_indexed4_oxipng`). |
| **Kiwix Desktop / Android / iOS** | 100% backwards-compatible | `.zim` container, `MAIN_PAGE = index.html`, `FRONT_ARTICLE = 1` on HTML only, and valid metadata/illustration unchanged. |
| **NoSignalMaps Web Viewer (`terrain_relief_proto.ts`, `landcover_proto.ts`)** | 100% backwards-compatible | `halo_tiles=2` avoids edge artifacts; identity grayscale palette preserves `decodeGrayscaleTile`; imagery falls back cleanly to `openmapzim_world_base.zim` for `z < 8`. |
| **NoSignalMesh / Iroh `16 KiB` BAO & HTTP `206` Seed-Gate** | Immutable new roots | Every repacked `.zim` produces a new `blake3_root` + `.outboard` + `.zim.idx` referenced via `nosignal.catalog.v1` `supersedes`. |
| **Mission Slicer / ATAK MBTiles Exporter** | 100% backwards-compatible | Reads rebuilt `.zim.idx` byte offsets identically; zero Android plugin changes required. |
| **MarineZIM `MarineWorkerBridge`** | Aligned to 3-pack split | Per `../marinezim/docs/pack-split-and-updates.md` §5, resolves `viewerBaseUrl`, `chartsBaseUrl`, and `bathyBaseUrls` via same-origin catalog discovery. |
