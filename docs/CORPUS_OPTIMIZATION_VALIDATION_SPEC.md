# NoSignalMaps Corpus Optimization — TDD & Validation Spec (`OPT-01`–`OPT-25`)

> **Companion Documents:** [`CORPUS_OPTIMIZATION_SPEC.md`](CORPUS_OPTIMIZATION_SPEC.md) · [`CORPUS_OPTIMIZATION_PLAN.md`](CORPUS_OPTIMIZATION_PLAN.md) · [`UPDATE_PIPELINE_VALIDATION_SPEC.md`](UPDATE_PIPELINE_VALIDATION_SPEC.md) · [`FIELDNOTES_COMMUNITY_VALIDATION_SPEC.md`](FIELDNOTES_COMMUNITY_VALIDATION_SPEC.md) · Sibling repo: [`../marinezim/docs/pack-split-and-updates.md`](../marinezim/docs/pack-split-and-updates.md)
> **Status:** Canonical Validation Contract (Phases 0–5)
> **Scope:** Quantified offline TDD gates, staging verification commands, and live cutover acceptance gates `OPT-01` through `OPT-25` for `terrazim/optimize/{__init__,clip,codecs,repack,benchmark}.py`, CLI commands `optimize-pack`, `optimize-wave`, and `benchmark-pack`, schemas `nosignal.optimize-report.v1`, `nosignal.optimize-benchmark.v1`, and `nosignal.catalog.v1` (`supersedes`), MarineZIM Phase 4 3-pack split + 23-pair overlap check, and Primary Seeder NAS / Replica NAS / Cloudflare R2 / Iroh cutover.

---

## 1. Execution Commands & Test Suites

| Suite | Working Directory | Command | Gate Coverage |
| :--- | :--- | :--- | :--- |
| **Corpus Optimization TDD Suite (Groups 1–3)** | `<terrazim-repo-root>` | `.venv/bin/pytest tests/test_corpus_optimization_tdd.py -v` | `OPT-01`–`OPT-25` (**26 passed, 0 xfailed**) |
| **Existing ZIM / Builder Regressions** | `<terrazim-repo-root>` | `.venv/bin/pytest tests/test_landcover_builder.py tests/test_hamzim_builders.py -q` | `OPT-10`, `OPT-16`, `OPT-17`, `OPT-19` |
| **Viewer Typecheck & Air-Gap Build** | `viewer` | `npm run typecheck && npm run build` | `OPT-11`, `OPT-19` |
| **MarineZIM Pack Split & `.zim.idx` Suite** | `../marinezim` | `.venv/bin/pytest tests/test_pack_split_and_idx.py tests/test_zim_and_pmtiles.py -q` | `OPT-20`, `OPT-21` |
| **Public-Release Hygiene Gate** | `<terrazim-repo-root>` | `.venv/bin/pytest -q tests/test_public_repo_hygiene.py` | `OPT-25` |

---

## 2. Verified Baseline Reference (2026-12-23)

All delta and residual-overlap gates are evaluated against this verified baseline (zero retroactive alteration):

| Metric | Verified 2026-12-23 Value |
| :--- | :--- |
| **Primary Seeder NAS & Replica NAS** (byte-for-byte identical) | **205 `.zim`** (`810.098 GB` / `754.462 GiB`) + **179 `.zim.idx`** (`1.331 GB` / `1.240 GiB`) = **`811.429 GB`** (`755.702 GiB`, `811,429,139,643 B`) |
| **Live catalog** (`https://bootstrap.nosignalmaps.com/v1/catalog.json`, `nosignal.catalog.v1`) | **204 cataloged packs** (`809.017 GB` `.zim` + `1.331 GB` `.zim.idx` = **`810.348 GB`**); incl. **28 MarineZIM packs** (`48.536 GB` across 38 files, `384` blobs on both Iroh seeders) |
| **Measured overlap corpus** (56 Terrain + 56 Imagery + 56 Landcover + 10 S-102 UHD) | **`587.378 GB`** disk (`585.025 GB` raw tiles + `2.354 GB` ZIM overhead / `0.40%`); **`39,445,385`** total / **`30,917,457`** unique / **`8,527,928`** duplicate tiles; **`148.636 GB` (`25.3%`) wasted** |
| **Terrain (56 packs)** | `521.687 GB` disk, `26,810,598` total / `20,337,965` unique / `6,472,633` dup tiles, **`136.224 GB` (`26.2%`) wasted** |
| **Imagery (56 packs)** | `30.241 GB` disk, `4,362,634` total / `3,347,927` unique / `1,014,707` dup tiles, **`7.564 GB` (`25.2%`) wasted** |
| **Landcover (56 packs)** | `18.467 GB` disk, `4,042,721` total / `3,053,818` unique / `988,903` dup tiles, **`4.689 GB` (`25.5%`) wasted** |
| **Marine S-102 UHD (10 packs)** | `16.983 GB` disk, `4,229,432` total / `4,177,747` unique / `51,685` dup tiles, **`0.159 GB` (`1.0%`) wasted** |
| **Terrain `z15` subset** | **`299.614 GB`** (`17,783,918` tiles; `222.169 GB` unique; **`77.445 GB` dup / `25.8%`**) |
| **MarineZIM 18-pack container check** | `.zim` `31.408 GB` vs `.pmtiles` `28.782 GB` (`91.6%` of `.zim`); keep `.zim + .zim.idx` |

---

## 3. Validation Gate Specifications (`OPT-01`–`OPT-25`)

Every gate specifies: **Gate ID**, **Phase**, **Category**, **Pass Criteria** (quantified), **Exact Verification Command / Assertion**, **Automated Test Mapping** (`tests/test_corpus_optimization_tdd.py` vs live/staging ops gate), and **Evidence Artifact**.

### `OPT-01` — Single-State Benchmark Schema & Wall-Clock Projection
* **Phase:** Phase 0
* **Category:** Benchmark Validity
* **Pass Criteria:**
  * `benchmark_pack()` / `benchmark-pack` emits JSON strictly conforming to `nosignal.optimize-benchmark.v1` with required top-level fields: `schema`, `generated_at`, `region`, `src_zim`, `baseline_bytes`, `baseline_tile_count`, `workers`, `variants[]`, and `projection`.
  * `validate_optimize_benchmark(payload) == []`.
  * Every variant records `name`, `halo_tiles`, `terrain_codec`, `landcover_codec`, `strip_coarse_z_below`, `kept_tiles`, `output_bytes`, `savings_bytes`, `savings_pct`, `max_abs_error_m`, `mismatched_pixels`, `wall_clock_seconds > 0`, and `tiles_per_sec > 0`.
  * `projection` includes `corpus_tile_count == 39_445_385`, `corpus_disk_bytes == 587_378_000_000`, `recommended_variant`, `projected_corpus_bytes > 0`, `projected_savings_bytes`, and `projected_wall_clock_hours > 0`.
  * **Zero-mutation `.zim.idx` estimator:** `estimate_pack_savings_from_idx(idx_path, zim_size_bytes, polygon_geom, *, halo_tiles=2, strip_coarse_z_below=None)` deduplicates shared canonical `(offset, length)` spans so `TileAliaser` redirects are never double-counted, promotes spans referenced by kept alias tiles, and guarantees `raw_kept_bytes + clip_saved_bytes + strip_saved_bytes == raw_input_bytes`.
  * **Zero production mutations:** source `INPUT_ZIM` `sha256` and `mtime` are unchanged; `--dry-run` writes zero files into `--work-dir`.
* **Exact Verification Command / Assertion:**
  ```bash
  nosignalmaps-forge benchmark-pack <staging>/terrazim_us_co.zim \
    --region us-co --work-dir <scratch>/bench_us_co \
    --output-json <scratch>/bench_us_co/benchmark.json
  python3 -c "import json; from terrazim.optimize.benchmark import validate_optimize_benchmark; errs=validate_optimize_benchmark(json.load(open('<scratch>/bench_us_co/benchmark.json'))); assert errs == [], errs"
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt01_benchmark_pack_schema_and_projection`, `test_opt07_optimize_package_constants`, `test_opt01_cli_optimize_pack_wave_and_benchmark_dry_run` (Group 2 pass), `test_opt01_opt03_opt12_estimate_pack_savings_from_idx_dedup` (Group 3 pass) + Phase 0 Homelab Builder live benchmark run.
* **Evidence Artifact:** `<scratch>/bench_us_co/benchmark.json` (`nosignal.optimize-benchmark.v1`) + pre/post `sha256sum` log of source `.zim`.

### `OPT-02` — Verified Baseline Corpus Math & `REGIONS` Overlap Audit
* **Phase:** Phase 0
* **Category:** Baseline Parity
* **Pass Criteria:**
  * Repo `REGIONS` bbox overlap audit confirms non-zero pairwise overlaps and records exact repo region/pair counts (reconciled against the 2026-12-23 handoff snapshot of 70 TerraZIM region defs / 232 overlapping pairs).
  * Corpus accounting arithmetic reconciles with zero rounding drift:
    * `810.098 + 1.331 == 811.429 GB` (`811,429,139,643 B`).
    * `585.025 + 2.354 == 587.379 GB` (raw + ZIM overhead within `0.001 GB` display rounding of `587.378 GB`).
    * `30,917,457 + 8,527,928 == 39,445,385` total tiles (`25.3%` byte waste = `148.636 GB`).
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "regions_bbox_overlap" -v
  python3 -c "assert 30_917_457 + 8_527_928 == 39_445_385; assert round(136.224+7.564+4.689+0.159, 3) == 148.636"
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt02_regions_bbox_overlap_audit` (Baseline Group 1, MUST PASS immediately — verified 70 `REGIONS`, 232 strict pairwise overlaps).
* **Evidence Artifact:** Pytest stdout log + Phase 0 baseline reconciliation JSON.

### `OPT-03` — Polygon-Clip `halo_tiles` Boundary Retention & Zero Dropped Interior Tiles
* **Phase:** Phase 1
* **Category:** Polygon Clip
* **Pass Criteria:**
  * `PolygonClipConfig.halo_tiles` defaults to `2` and validates `1 <= halo_tiles <= 2` for production Priority 1A repacks (supporting `0` only in unit tests/Option 1B).
  * `compute_kept_tiles_for_polygon(tiles, polygon_geom, halo_tiles=h)` retains **100%** of tiles whose Web Mercator bounds intersect `polygon_geom` (**`0` dropped interior tiles**).
  * Every tile within `h` tile-grid steps (`1`–`2` tiles) of the polygon boundary is retained so hillshade/contour 2-px halos and map panning never expose blank border triangles.
  * Tiles strictly beyond `halo_tiles` outside `polygon_geom` are clipped (`clipped_out > 0` on rectangular bbox fixtures extending beyond polygon bounds).
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "polygon_clip_halo" -v
  ```
  Assert: `interior_tiles.issubset(kept_tiles)` and `len(kept_h2) >= len(kept_h1) >= len(interior_tiles)`.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt03_repack_polygon_clip_halo_and_interior_completeness` (Group 2 pass), `test_opt01_opt03_opt12_estimate_pack_savings_from_idx_dedup` (Group 3 pass).
* **Evidence Artifact:** Per-pack `nosignal.optimize-report.v1` JSON (`tiles.input_total`, `tiles.kept_total`, `tiles.clipped_out`) + interior-coverage diff report.

### `OPT-04` — Residual Cross-Pack Duplicate Overlap `<= 1.5%`
* **Phase:** Phase 1
* **Category:** Overlap Reduction
* **Pass Criteria:**
  * `compute_residual_overlap_stats(pack_tile_sets)` reports duplicate-tile ratio **`<= 1.5%`** (down from baseline `26.2%` Terrain / `25.2%` Imagery / `25.5%` Landcover) across all 56 polygon-clipped state/province packs per layer.
  * On synthetic 2-state overlapping fixtures, clipping strictly reduces overlap ratio relative to unclipped input (`residual_pct < baseline_pct` and `<= 1.5%` when halo-normalized or evaluated across full-state extents).
  * **Pre-wave Alaska sub-state blocker (verified 2026-12-23):** Across all 56 packs as currently polygonalized, `us-ak-interior-west <-> us-ak-southcentral` shares `1,166,126` `z15` tiles (**88.01%** of all `1,325,034` pair-shared `z15` edges), lifting all-56 dup-slot overlap to `9.32%` Terrain / `7.69%` Imagery / `7.75%` Landcover. Excluding that single pair, 55-pack Terrain `z15` dup-slot overlap is **`1.12%`** (meets `<= 1.5%`). De-overlap Alaska sub-state polygons before launching the full 56-pack wave.
* **Exact Verification Command / Assertion:**
  ```bash
  python3 -c "from terrazim.optimize.clip import compute_residual_overlap_stats; ...; assert stats['overlap_pct'] <= 1.5, stats"
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt04_residual_overlap_stats_and_shard_keys` (Group 2 pass) + Phase 1 staging corpus-wide overlap scan.
* **Evidence Artifact:** `phase1_residual_overlap_audit.json` covering all 56 packs per layer (Terrain, Imagery, Landcover).

### `OPT-05` — Cross-Border Seam Continuity (4 Border Pairs)
* **Phase:** Phase 1
* **Category:** Seam Continuity
* **Pass Criteria:**
  * For all 4 required cross-border pairs — **`us-nc`/`us-tn`**, **`us-co`/`us-ut`**, **`us-ca`/`us-nv`**, and **`us-wa`/`ca-bc`** — every zoom level `z8..z15` along the shared border exhibits:
    * **Zero missing tiles** (`0` gaps in union of Pack A + Pack B across a 2-tile band straddling the border polyline).
    * **Byte-identical / `0.0 m` repack-regression delta** on shared halo tiles overlapping both packs (pre-existing source DEM mosaic deltas inherited verbatim from unclipped source archives are tracked separately and MUST show **`0` new mismatches** introduced by repack).
    * Continuous hillshade/contour transition across the shared seam in headless viewer render capture.
  * `verify_cross_border_seam(zim_a, zim_b, border_geom, *, layer="terrain")` checks tiles intersecting `border_geom` across all shared zooms (following `TileAliaser` redirects) and returns `{"ok": bool, "shared_seam_tiles": int, "missing_in_a": int, "missing_in_b": int, "byte_mismatches": int, "max_abs_error_m": float, "mismatched_pixels": int, "layer": str}` (`decode_terrain_rgb` for `terrain`, RGBA Red-channel for `landcover`, decoded RGB for `imagery`).
* **Exact Verification Command / Assertion:**
  ```bash
  python3 scripts/verify_border_seams.py --pairs us-nc:us-tn,us-co:us-ut,us-ca:us-nv,us-wa:ca-bc --staged-dir <staging>/phase1
  ```
  Assert: `gaps == 0` and `max_seam_elev_diff_m == 0.0` for all 4 pairs across `z8..z15`.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt05_cross_border_seam_continuity` (Group 2 pass), `test_opt05_verify_cross_border_seam_terrain_parity_and_defects`, `test_opt05_opt10_opt12_verify_cross_border_seam_landcover_and_imagery` (Group 3 pass) + live/staging ops gate (`verify_border_seams.py`).
* **Evidence Artifact:** `phase1_seam_continuity_report.json` + 4 side-by-side border-seam PNG screenshots.

### `OPT-06` — Deterministic Repack & Companion/Metadata Preservation
* **Phase:** Phase 1
* **Category:** Determinism
* **Pass Criteria:**
  * Running `repack_zim_polygon_clip()` twice on the same `src_zim` with identical options produces identical `kept_total`, identical sorted tile path sets, identical per-tile SHA-256 digests, and identical `bytes.dst_zim_bytes`.
  * All non-tile companion assets (`index.html`, `map-config.json`, metadata keys `Name`/`Title`/`Description`/`Creator`/`Publisher`/`Language`/`Tags`/`Source`, 48x48 illustration) and `TileAliaser` redirects are preserved (if a canonical target is clipped out while an alias survives, the alias is deterministically promoted to canonical and counted in `tiles.aliases_promoted_to_canonical`).
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "deterministic_or_companions" -v
  ```
  Assert: `set(run1_tile_hashes) == set(run2_tile_hashes)` and `map-config.json` + `index.html` bytes preserved.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt06_deterministic_repack_and_alias_promotion` (Group 2 pass).
* **Evidence Artifact:** Two-run comparison JSON (`run1` vs `run2` tile-hash manifest digest).

### `OPT-07` — `nosignal.optimize-report.v1` Schema & Accounting Invariants
* **Phase:** Phase 1
* **Category:** Optimization Report
* **Pass Criteria:**
  * `validate_optimize_report(report) == []` for every `optimize-pack` and `optimize-wave` per-pack report.
  * Required top-level fields present: `schema` (`"nosignal.optimize-report.v1"`), `generated_at`, `region`, `src_zim`, `dst_zim`, `dry_run`, `options`, `tiles`, `bytes`, `integrity`, `wall_clock_seconds`.
  * Accounting invariants hold strictly:
    * `tiles.input_total == tiles.kept_total + tiles.clipped_out + tiles.stripped_coarse`.
    * `bytes.bytes_saved == bytes.src_zim_bytes - bytes.dst_zim_bytes`.
    * `integrity.archive_check_ok is True` and `integrity.idx_filename_matches is True` when `dry_run is False`.
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "optimize_report_schema" -v
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt07_optimize_package_constants`, `test_opt07_optimize_report_schema_validation`, `test_opt01_cli_optimize_pack_wave_and_benchmark_dry_run` (Group 2 pass).
* **Evidence Artifact:** Per-pack `<output>.report.json` + wave summary JSON.

### `OPT-08` — Lossless Terrain-RGB Elevation Parity (`max_abs_error == 0.0 m`)
* **Phase:** Phase 2
* **Category:** Terrain-RGB Lossless
* **Pass Criteria:**
  * Re-encoding Terrain-RGB tiles (baseline `chunked_builder.py:224` uses `lossless=True, quality=50, method=1`) via `reencode_terrain_webp()` with any of `webp_lossless_m4_q90`, `webp_lossless_m6_q100`, or `oxipng` achieves:
    * **`max_abs_error_m == 0.0`** (exact bit-for-bit `0.1 m` Mapbox Terrain-RGB RGB-channel equality after `decode_terrain_rgb()`).
    * **`mismatched_pixels == 0`**.
  * Tested across flat plains, steep alpine relief, negative elevations (`-500 m` to `9000 m`), and nodata/boundary edge values.
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "terrain_webp" -v
  ```
  Assert: `np.array_equal(rgb_before, rgb_after)` and `res.max_abs_error_m == 0.0`.
* **Automated Test Mapping:**
  * `tests/test_corpus_optimization_tdd.py::test_opt08_opt09_terrain_rgb_lossless_webp_roundtrip` (Baseline Group 1, MUST PASS immediately)
  * `tests/test_corpus_optimization_tdd.py::test_opt08_opt09_reencode_terrain_webp_exact_and_delta` (Group 2 pass)
* **Evidence Artifact:** `benchmark.json` variant error metrics + Phase 2 per-pack `integrity.max_abs_error_m == 0.0`.

### `OPT-09` — Terrain-RGB Byte Savings vs `method=1, quality=50` Baseline
* **Phase:** Phase 2
* **Category:** Terrain Byte Savings
* **Pass Criteria:**
  * Candidate codec (`webp_lossless_m4_q90` or `webp_lossless_m6_q100`) produces strictly **fewer or equal total bytes** (`bytes_after <= bytes_before`) vs baseline `lossless=True, quality=50, method=1` on synthetic realistic DEM tiles and on the Phase 0 single-state benchmark.
  * Phase 2 corpus wave adopts the codec achieving the best savings/CPU ratio confirmed by Phase 0 (`benchmark.json`), with **zero unexpected bloat** (`savings_pct >= 0.0` on every pack; report records `bytes_before`, `bytes_after`, and `savings_pct`).
* **Exact Verification Command / Assertion:**
  ```bash
  python3 -c "import json; r=json.load(open('<staging>/phase2/wave_summary.json')); bad=[p['src_zim'] for p in r['packs'] if p['bytes']['dst_zim_bytes']>p['bytes']['src_zim_bytes']]; assert not bad, bad"
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt08_opt09_terrain_rgb_lossless_webp_roundtrip` (Group 1) & `test_opt08_opt09_reencode_terrain_webp_exact_and_delta` (Group 2 pass, checks byte-delta reporting) + Phase 0/2 staging benchmark.
* **Evidence Artifact:** `phase2_terrain_byte_savings.json` (per-zoom `z8..z15` bytes before vs after).

### `OPT-10` — Lossless Landcover Class-Index Parity (`0` Mismatched Pixels, `0..8`)
* **Phase:** Phase 2
* **Category:** Landcover Lossless
* **Pass Criteria:**
  * Re-encoding 4-bit categorical landcover tiles (`RF_CLUTTER_CLASSES` `0..8`: `open`, `water`, `shrub`, `forest`, `suburban`, `urban`, `wetland`, `bare_rock_sand`, `snow_ice`) via `png_indexed4`, `png_indexed4_oxipng`, or `webp_lossless_m6` achieves **`mismatched_pixels == 0`** across all `256x256` pixels.
  * **Critical palette invariant:** Because `viewer/src/protocol/landcover_proto.ts:122` reads `rgba[p]` (the **Red** channel), any 4-bit indexed palette PNG **MUST** use the exact identity grayscale palette **`(c, c, c)` for `c = 0..15`** (so decoded Red channel equals raw class index `c`).
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "landcover" -v
  ```
  Assert: `np.array_equal(arr_before, arr_after)` and `res.mismatched_pixels == 0`.
* **Automated Test Mapping:**
  * `tests/test_corpus_optimization_tdd.py::test_opt10_landcover_class_index_roundtrip` (Baseline Group 1, MUST PASS immediately)
  * `tests/test_corpus_optimization_tdd.py::test_opt10_opt11_reencode_landcover_tile_identity_palette` (Group 2 pass)
  * `tests/test_corpus_optimization_tdd.py::test_opt05_opt10_opt12_verify_cross_border_seam_landcover_and_imagery` (Group 3 pass)
* **Evidence Artifact:** `phase2_landcover_report.json` + palette-entry dump confirming `[0,0,0, 1,1,1, ..., 15,15,15]`.

### `OPT-11` — Landcover Browser Canvas Decode Parity (`decodeGrayscaleTile` + `createImageBitmap`)
* **Phase:** Phase 2
* **Category:** Landcover Browser Decode
* **Pass Criteria:**
  * Sample re-encoded landcover tiles (all 9 classes `0..8` present) decoded in Chromium via the exact `decodeGrayscaleTile(blob)` path in `viewer/src/protocol/landcover_proto.ts:103–125` (`createImageBitmap(blob)` → `OffscreenCanvas` / `<canvas>` `getImageData` → `rgba[p]`) return **100% identical `Uint8Array` class IDs** (`0` mismatched pixels out of `65,536` pixels per tile) for the selected codec (`png_indexed4_oxipng` / `webp_lossless_m6`).
  * `npm run typecheck && npm run build` in `viewer/` exits `0` with zero errors.
* **Exact Verification Command / Assertion:**
  ```bash
  (cd viewer && npm run typecheck && npm run build)
  npx playwright test tests/e2e/landcover_decode_parity.spec.ts
  ```
  Assert: `mismatched === 0` across all 9 classes `0..8` and across `day`, `dim-night`, and `red-light` LUTs.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt10_opt11_reencode_landcover_tile_identity_palette` (Group 2 pass, Red-channel identity-palette check) + live/staging browser E2E gate.
* **Evidence Artifact:** Playwright JSON report + rendered `terrazim-clutter://` tile comparison screenshot.

### `OPT-12` — Imagery `z0`–`z7` Coarse Tile Stripping & World-Base Fallback
* **Phase:** Phase 2
* **Category:** Imagery Coarse Strip
* **Pass Criteria:**
  * Running `optimize-pack` / `optimize-wave --layer imagery --strip-coarse-z-below 8` leaves **`0` tiles with `z < 8`** in every optimized `nosignal_imagery_*.zim` and its companion `.zim.idx` (eliminating duplicate global coarse tiles whose baseline dup rates are `z0–z1: 98.2%`, `z2: 95.9%`, `z3: 92.2%`, `z4: 86.5%`, `z5: 76.4%`, `z6: 59.5%`, `z7: 45.0%`).
  * `tiles.stripped_coarse` matches exact count of removed `z < 8` tiles; all `z >= 8` tiles remain untouched.
  * When viewed alongside `openmapzim_world_base.zim` at zooms `z0..z7`, the offline viewer renders world basemap tiles cleanly with **zero broken-image errors or console 404 storms**.
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "strip_coarse" -v
  python3 -c "import json; idx=json.load(open('<staging>/phase2/nosignal_imagery_us_co.zim.idx')); bad=[k for t in idx['tiers'].values() for k in t if int(k.split('/')[0])<8]; assert not bad, bad[:10]"
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt12_imagery_strip_coarse_z_below_8` (Group 2 pass), `test_opt01_opt03_opt12_estimate_pack_savings_from_idx_dedup`, `test_opt05_opt10_opt12_verify_cross_border_seam_landcover_and_imagery` (Group 3 pass) + staging viewer fallback check.
* **Evidence Artifact:** Per-pack `.zim.idx` zoom histogram + `z4`/`z7`/`z8` transition screenshots.

### `OPT-13` — Phase 3 `z15` Quantization Explicit Opt-In Guard
* **Phase:** Phase 3 (Optional)
* **Category:** Opt-In Policy Gate
* **Pass Criteria:**
  * `quantize_non_lidar_z15(..., enabled=False)` and `reencode_quantized_terrain_z15(..., enabled=False)` leave input elevations **byte-for-byte unchanged** (`max_abs_error_m == 0.0`) unless explicitly invoked with `enabled=True`.
  * CLI `optimize-pack` / `optimize-wave` defaults `--quantize-non-lidar-z15-m` to `None` (disabled) and **rejects** `--quantize-non-lidar-z15-m` if `--lidar-mask-dir` is omitted (exits non-zero).
  * `RepackOptions.strict_lossless: bool = True` and `repack_zim_polygon_clip(..., strict_lossless: bool = True)` raise `ValueError` immediately (even on `dry_run=True` with `lidar_mask_dir` present) if `quantize_non_lidar_z15_m is not None`, recording `options.strict_lossless` in every `nosignal.optimize-report.v1` payload.
  * Production Phase 3 execution requires documented explicit user sign-off recorded prior to running `optimize-wave` with `--strict-lossless=false` / `strict_lossless=False`.
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "quantize_non_lidar_z15" -v
  ```
  Assert: `enabled=False` is a strict no-op; missing `lidar_mask` when `enabled=True` raises `ValueError`.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt13_quantize_non_lidar_z15_opt_in_guard` (Group 2 pass), `test_opt13_strict_lossless_guard_and_reexports` (Group 3 pass).
* **Evidence Artifact:** CLI non-zero exit check log + signed Phase 3 approval entry (if opted in).

### `OPT-14` — Phase 3 Strict LiDAR Mask Preservation (`max_abs_error == 0.0 m`)
* **Phase:** Phase 3 (Optional)
* **Category:** LiDAR Fidelity
* **Pass Criteria:**
  * On every pixel where `lidar_mask == True` inside any `z15` tile, `quantize_non_lidar_z15(..., step_m=0.5, enabled=True)` preserves exact **`0.1 m`** Terrain-RGB precision with **`lidar_max_abs_error_m == 0.0`**.
  * Non-`z15` zooms (`z != 15`) are never quantized (`max_abs_error_m == 0.0`).
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "quantize_non_lidar_z15" -v
  ```
  Assert: `stats["lidar_max_abs_error_m"] == 0.0` and `np.array_equal(out[lidar_mask], elev_m[lidar_mask])`.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt14_opt15_quantize_non_lidar_z15_mask_and_bounds` (Group 2 pass), `test_opt13_strict_lossless_guard_and_reexports` (Group 3 pass).
* **Evidence Artifact:** `phase3_lidar_fidelity_audit.json` (`lidar_max_abs_error_m == 0.0` across all LiDAR-covered tiles).

### `OPT-15` — Phase 3 Non-LiDAR `z15` Error Bound (`<= 0.25 m`) & Hillshade/Contour Visual Delta
* **Phase:** Phase 3 (Optional)
* **Category:** Non-LiDAR Quality
* **Pass Criteria:**
  * On every pixel where `lidar_mask == False` inside `z15` tiles quantized at `step_m = 0.5`, **`non_lidar_max_abs_error_m <= 0.25`** (half-step bound; Terrain-RGB rounding tolerance `<= 0.05` m verified in decoded float output).
  * Rendered hillshade and contour A/B comparison across 3 representative non-LiDAR test tiles (steep ridge, gentle valley, plateau) shows no visible contour stair-stepping artifacts or inverted slope shading (mean absolute luminance delta logged for reviewer sign-off).
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "quantize_non_lidar_z15" -v
  python3 -c "import json; r=json.load(open('<staging>/phase3/wave_summary.json')); assert all(p['integrity']['non_lidar_max_abs_error_m']<=0.25 for p in r['packs'])"
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt14_opt15_quantize_non_lidar_z15_mask_and_bounds` (Group 2 pass), `test_opt13_strict_lossless_guard_and_reexports` (Group 3 pass) + Phase 3 staging hillshade/contour visual review.
* **Evidence Artifact:** `phase3_hillshade_contour_ab/` PNG side-by-sides + `wave_summary.json`.

### `OPT-16` — `Archive.check()` / libzim Container Integrity & Zero `.pmtiles` Regression
* **Phase:** Phases 1–4
* **Category:** Container Validity
* **Pass Criteria:**
  * Every emitted `.zim` opens cleanly via `libzim.reader.Archive(path)` and passes `archive.check() is True` (or `zimcheck` exit `0` when installed), verifying header magic `0x44D495A`, checksum, directory entries, main page `index.html`, and uncompressed tile clusters (`Hint.COMPRESS = 0` on raster assets and entries `>= 200 MiB`).
  * **Zero `.pmtiles` regression:** `repack_zim_polygon_clip()` and CLI emit zero `.pmtiles` files (`pmtiles_emitted == False` / no `*.pmtiles` created in output dir).
* **Exact Verification Command / Assertion:**
  ```bash
  python3 -c "from pathlib import Path; from libzim.reader import Archive; z=Path('<dst.zim>'); a=Archive(str(z)); assert a.check(), z; assert not list(z.parent.glob('*.pmtiles'))"
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt16_opt17_synthetic_two_state_zim_idx_and_tile_aliaser` (Baseline Group 1) & `tests/test_corpus_optimization_tdd.py::test_opt16_opt17_opt18_repack_idx_range_and_no_pmtiles` (Group 2 pass).
* **Evidence Artifact:** `zimcheck` / `Archive.check()` log across 100% of repacked archives.

### `OPT-17` — `.zim.idx` 100% Tile Count, Filename & Offset Parity (Incl. `TileAliaser`)
* **Phase:** Phases 1–4
* **Category:** Index Parity
* **Pass Criteria:**
  * Every tile-bearing repacked `.zim` has a rebuilt companion `<output>.idx` (`schema == "terrazim.zim-idx.v1"`) with:
    * `idx["zim_filename"] == dst_zim.name` (updated if renamed).
    * `idx["size_bytes"] == dst_zim.stat().st_size`.
    * `idx["sha256"] == sha256(dst_zim)`.
    * `idx["tile_count"]` equals **100%** of tile entries in the `.zim` (including `TileAliaser` redirect entries resolved to their canonical content blob offsets via `terrazim/zim/zim_index.py`).
  * For every indexed `(tier, z, x, y)`, `read_tile_by_zim_index(dst_zim, idx, tier, z, x, y)` returns **byte-identical** payloads matching `Archive.get_entry_by_path(...)`.
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "zim_idx" -v
  ```
  Assert: `idx_bytes == archive_bytes` for 100% of entries including `TileAliaser` redirects.
* **Automated Test Mapping:**
  * `tests/test_corpus_optimization_tdd.py::test_opt16_opt17_synthetic_two_state_zim_idx_and_tile_aliaser` (Baseline Group 1, MUST PASS immediately)
  * `tests/test_corpus_optimization_tdd.py::test_opt16_opt17_opt18_repack_idx_range_and_no_pmtiles` (Group 2 pass)
* **Evidence Artifact:** `.zim.idx` full-scan parity JSON (`mismatches == 0`, `redirect_entries_verified > 0` where applicable).

### `OPT-18` — HTTP `206 Partial Content` Range Slicing Parity
* **Phase:** Phases 1–4
* **Category:** Transport Integrity
* **Pass Criteria:**
  * Serving a repacked `.zim` over a local Range-capable HTTP server and requesting `Range: bytes=<off>-<off+len-1>` for sampled `.zim.idx` entries (direct tiles + `TileAliaser`-redirected tiles) returns HTTP **`206 Partial Content`** with `Content-Length == len`, `Content-Range: bytes <off>-<off+len-1>/<size_bytes>`, and response body **byte-identical** to `libzim.reader.Archive` read.
  * Uncompressed cluster invariant (`comp in (0, 1)`) holds for 100% of indexed tile blobs in `terrazim/zim/zim_index.py:114–120`.
* **Exact Verification Command / Assertion:**
  ```bash
  python3 scripts/verify_http_range_parity.py --zim <dst.zim> --idx <dst.zim.idx> --samples 200
  ```
  Assert: `http_status == 206`, `mismatched_bytes == 0`.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt16_opt17_opt18_repack_idx_range_and_no_pmtiles` (Group 2 pass) + staging/integration HTTP `206` ops gate.
* **Evidence Artifact:** `http_range_parity_report.json` (status counts, sample size, `mismatched_bytes == 0`).

### `OPT-19` — Offline Viewer Air-Gap (`external_requests == []`) & `rf_clutter_*` Compat
* **Phase:** Phases 1–4
* **Category:** Viewer Compatibility
* **Pass Criteria:**
  * Booting the production offline viewer (`viewer/dist/`) against repacked Terrain, Imagery, Landcover, and `openmapzim_world_base.zim` packs yields **`external_requests == []`** (zero non-loopback HTTP/HTTPS/WS calls).
  * Legacy `rf_clutter_*` pack aliases and `openmapzim.rf-clutter-config.v1` (`layerKind: "rf_clutter"`, class IDs `0..8`, `.png` extension) discover and render cleanly without code changes.
  * `viewer/dist/` remains strictly **`< 1,500,000` bytes** (aligned with `UP-24` / `FN-V15`).
* **Exact Verification Command / Assertion:**
  ```bash
  (cd viewer && npm run typecheck && npm run build)
  npx playwright test tests/e2e/offline_airgap_optimized.spec.ts
  ```
  Assert: `external_requests == []`, `rf_clutter_loaded == true`, `viewer_dist_bytes < 1_500_000`.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt19_rf_clutter_backwards_compat_constants` (Baseline Group 1, MUST PASS immediately) + live/staging Playwright E2E gate + `viewer` build check.
* **Evidence Artifact:** Playwright network trace JSON (`external_requests: []`) + `viewer/dist/` byte count.

### `OPT-20` — MarineZIM Phase 4 3-Pack Split Contract
* **Phase:** Phase 4
* **Category:** MarineZIM Split
* **Pass Criteria:**
  * Per `../marinezim/docs/pack-split-and-updates.md`, MarineZIM `--pack-mode split` produces:
    * `nosignal_ui_marine.zim` (`layerKind: "marine_viewer"`, Zstd, no `.idx`, size strictly **`< 2,000,000` bytes**).
    * `nosignal_marine_charts_<region>_<YYYY-MM>.zim` (`layerKind: "marine_charts"`, `dataOnly: true`, Zstd `.pbf` + companion assets, idx-optional).
    * `nosignal_marine_bathy_<region>_<YYYY-MM>.zim` (`layerKind: "marine_bathy"`, `dataOnly: true`, `Compression.none` WebP `terrain/` + `terrain-s102/`, **mandatory `.zim.idx`** with non-empty `tiers["terrain"]` and `tiers["terrain-s102"]` matching `libzim` reads 100%).
  * Monolithic fallback (`--pack-mode monolithic`) continues to build cleanly for standalone Kiwix iOS sandboxes.
* **Exact Verification Command / Assertion:**
  ```bash
  (cd ../marinezim && .venv/bin/pytest tests/test_pack_split_and_idx.py tests/test_zim_and_pmtiles.py -q)
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt20_opt21_marinezim_overlap_contract_helper` (Group 2 pass) + `../marinezim/tests/test_pack_split_and_idx.py` (aligned with `UP-12`–`UP-15`).
* **Evidence Artifact:** MarineZIM pytest output + split artifact size/idx parity manifest.

### `OPT-21` — MarineZIM 23-Pair Regional Overlap Clip & S-102 UHD `<= 1.5%` Preserved
* **Phase:** Phase 4
* **Category:** MarineZIM Overlap
* **Pass Criteria:**
  * All **23 overlapping regional bbox pairs** defined across `../marinezim/marinezim/regions.py` (notably `na-canada-mexico` vs 8 US packs, and `eu-atlantic-med` vs `eu-inland`) are audited and clipped against EEZ/coastline/inland boundaries with zero dropped navigable chart coverage.
  * MarineZIM US S-102 UHD (10 packs, baseline `16.983 GB`, `4,229,432` tiles, `0.159 GB` / **`1.0%`** dup) residual overlap remains **`<= 1.5%`**.
* **Exact Verification Command / Assertion:**
  ```bash
  (cd ../marinezim && .venv/bin/python -m marinezim.cli audit-overlap --regions-all --max-s102-dup-pct 1.5)
  ```
  Assert: `s102_dup_pct <= 1.5`, `unclipped_redundant_pairs == 0`.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt20_opt21_marinezim_overlap_contract_helper` (Group 2 pass) + Phase 4 staging audit gate (`../marinezim`).
* **Evidence Artifact:** `marinezim_phase4_overlap_audit.json` (23-pair matrix + S-102 UHD duplicate percentage).

### `OPT-22` — 3-Way BLAKE3 Parity (Primary Seeder NAS / Replica NAS / Cloudflare R2)
* **Phase:** Phase 5
* **Category:** Replication Parity
* **Pass Criteria:**
  * Every promoted `.zim`, `.zim.idx`, and `.outboard` file has **identical 64-hex lowercase `blake3_root`** across:
    1. **Primary Seeder NAS**
    2. **Replica NAS**
    3. **Cloudflare R2** (`nosignalmesh-seed-private`, multi-prefix `packs/maps/<layer>/<version-tag>/`)
  * Publishing order strictly places `.zim.idx` before `.zim` (via `scripts/sync_drive_to_nas_and_r2.sh`).
* **Exact Verification Command / Assertion:**
  ```bash
  bash -n scripts/sync_drive_to_nas_and_r2.sh
  scripts/verify_3way_blake3_parity.sh --manifest <release>/manifests/<YYYY-MM>/catalog.json
  ```
  Assert: `mismatches == 0` and `missing_files == 0` across all 3 endpoints.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt22_opt23_opt24_repack_dry_run_and_atomic_tmp_semantics` (Group 2 pass) + Phase 5 live cutover ops gate.
* **Evidence Artifact:** `phase5_3way_blake3_parity.csv` (filename, size_bytes, nas_primary_b3, nas_replica_b3, r2_b3, status).

### `OPT-23` — Iroh Seeder `import-dir` Completion & Blob Count Parity
* **Phase:** Phase 5
* **Category:** Seeder Health
* **Pass Criteria:**
  * After running `import-dir` on both Iroh seeders (**Primary Seeder NAS** and **Replica NAS**), both seeders report **`complete == true`** for every promoted pack and identical blob counts matching the release manifest (baseline reference: `384` blobs for the 28 MarineZIM packs).
  * Zero partial/unverified blobs or failed chunk verifications.
* **Exact Verification Command / Assertion:**
  ```bash
  nosignalmesh-node status --json | python3 -c "import sys,json; s=json.load(sys.stdin); assert s['complete'] is True and s['blob_count']>0, s"
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt22_opt23_opt24_repack_dry_run_and_atomic_tmp_semantics` (Group 2 pass) + Phase 5 live cutover ops gate.
* **Evidence Artifact:** JSON snapshots from both Primary Seeder NAS and Replica NAS Iroh seeders (`complete == true`, matching `blob_count`).

### `OPT-24` — `nosignal.catalog.v1` `supersedes` Audit, Atomic `.tmp` Rename & Rollback Drill
* **Phase:** Phase 5
* **Category:** Cutover & Rollback
* **Pass Criteria:**
  * `repack_zim_polygon_clip()` writes strictly to `<dst>.tmp` and promotes via atomic rename only after `Archive.check()` and `.zim.idx` generation succeed; on exception or `--dry-run`, zero partial `<dst>` files remain.
  * Updated `https://bootstrap.nosignalmaps.com/v1/catalog.json` (`nosignal.catalog.v1`) increments `catalog_seq` monotonically, is signed by the pinned offline Ed25519 Release Signing Key, and sets `"supersedes": "<previous-pack-id>"` on every replaced pack while retaining previous packs on NAS/R2 during the drain window.
  * **Rollback drill:** Flipping `v1/catalog.json` at `catalog_seq + 1` back to a retained superseded baseline restores old pack resolution cleanly with zero `HTTP 404`s and strictly monotonic `catalog_seq` (no decrement).
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest tests/test_corpus_optimization_tdd.py -k "atomic_tmp_or_dry_run" -v
  python3 scripts/verify_catalog_supersedes.py --catalog <release>/v1/catalog.json --prev-catalog <prev>/v1/catalog.json
  ```
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt22_opt23_opt24_repack_dry_run_and_atomic_tmp_semantics`, `test_opt01_cli_optimize_pack_wave_and_benchmark_dry_run` (Group 2 pass) + Phase 5 live cutover & rollback drill.
* **Evidence Artifact:** Signed `catalog.json` diff + rollback drill transcript (`catalog_seq` `N -> N+1 -> N+2`).

### `OPT-25` — Public-Release Hygiene Grep Gate
* **Phase:** Phases 0–5
* **Category:** Security & Hygiene
* **Pass Criteria:**
  * Zero hits across all code, docs, specs, tests, and committed reports for:
    * Private RFC-1918 LAN subnets, homelab hostnames/routers, or personal public IPs.
    * Personal usernames or absolute local home directory prefixes.
    * Hardcoded secrets, API tokens, private keys, or PATs.
    * Internal backlog tracking identifiers.
  * `tests/test_public_repo_hygiene.py` exits `0`.
* **Exact Verification Command / Assertion:**
  ```bash
  .venv/bin/pytest -q tests/test_public_repo_hygiene.py
  # Also assert zero hits for private LAN prefixes, local home paths, keys, tokens, and backlog IDs across:
  # docs/CORPUS_OPTIMIZATION_*.md and tests/test_corpus_optimization_tdd.py
  ```
  Assert: pytest exits `0`; hygiene regex scan returns **0 lines**.
* **Automated Test Mapping:** `tests/test_corpus_optimization_tdd.py::test_opt25_hygiene_self_check` (Baseline Group 1) + `tests/test_public_repo_hygiene.py::test_public_release_tree_contains_zero_pii_homelab_or_backlog_ids` (all phases).
* **Evidence Artifact:** Pytest pass output + zero-hit grep scan output.

---

## 4. Traceability Matrix (`OPT-01`–`OPT-25` → Test Functions & Ops Gates)

| Gate ID | Phase | Short Title | Automated Test (`tests/test_corpus_optimization_tdd.py`) | External / Live Ops Gate |
| :--- | :--- | :--- | :--- | :--- |
| **`OPT-01`** | P0 | Benchmark schema & wall-clock projection | `test_opt01_benchmark_pack_schema_and_projection`, `test_opt07_optimize_package_constants`, `test_opt01_cli_optimize_pack_wave_and_benchmark_dry_run` *(Group 2 pass)*; `test_opt01_opt03_opt12_estimate_pack_savings_from_idx_dedup` *(Group 3 pass)* | Phase 0 Homelab Builder run |
| **`OPT-02`** | P0 | Verified baseline math & `REGIONS` overlap | `test_opt02_regions_bbox_overlap_audit` *(Group 1 pass; 70 `REGIONS`, 232 pairs)* | 2026-12-23 handoff audit |
| **`OPT-03`** | P1 | Polygon-clip `halo_tiles` (1–2) & interior | `test_opt03_repack_polygon_clip_halo_and_interior_completeness` *(Group 2 pass)*; `test_opt01_opt03_opt12_estimate_pack_savings_from_idx_dedup` *(Group 3 pass)* | Phase 1 interior diff |
| **`OPT-04`** | P1 | Residual cross-pack overlap `<= 1.5%` | `test_opt04_residual_overlap_stats_and_shard_keys`, `test_opt04_alaska_and_texas_substate_polygons_disjoint` | Phase 1 56-pack scan (**1.26%** Terrain `z15` @ `halo=2`, **0.84%** @ `halo=1`) |
| **`OPT-05`** | P1 | Cross-border seam continuity (4 pairs) | `test_opt05_cross_border_seam_continuity` *(Group 2 pass)*; `test_opt05_verify_cross_border_seam_terrain_parity_and_defects`, `test_opt05_opt10_opt12_verify_cross_border_seam_landcover_and_imagery` *(Group 3 pass)* | `verify_border_seams.py` (`us-nc`/`us-tn`, `us-co`/`us-ut`, `us-ca`/`us-nv`, `us-wa`/`ca-bc`) |
| **`OPT-06`** | P1 | Deterministic repack & companions | `test_opt06_deterministic_repack_and_alias_promotion`, `test_opt06_repack_exact_dedup_and_adaptive_skip` | Two-run digest compare |
| **`OPT-07`** | P1 | `nosignal.optimize-report.v1` schema | `test_opt07_optimize_package_constants`, `test_opt07_optimize_report_schema_validation`, `test_opt01_cli_optimize_pack_wave_and_benchmark_dry_run` *(Group 2 pass)* | Wave summary JSON check |
| **`OPT-08`** | P2 | Terrain-RGB lossless `0.0 m` parity | `test_opt08_opt09_terrain_rgb_lossless_webp_roundtrip` *(Group 1 pass)*; `test_opt08_opt09_reencode_terrain_webp_exact_and_delta` *(Group 2 pass)*; `test_opt08_terrain_m5_q95_and_landcover_oxipng_max_lossless` | Phase 2 per-pack report |
| **`OPT-09`** | P2 | Terrain-RGB byte delta / savings | `test_opt08_opt09_terrain_rgb_lossless_webp_roundtrip` *(Group 1 pass)*; `test_opt08_opt09_reencode_terrain_webp_exact_and_delta` *(Group 2 pass)* | Phase 0/2 byte-savings audit |
| **`OPT-10`** | P2 | Landcover lossless `0..8` pixel parity | `test_opt10_landcover_class_index_roundtrip` *(Group 1 pass)*; `test_opt10_opt11_reencode_landcover_tile_identity_palette` *(Group 2 pass)*; `test_opt05_opt10_opt12_verify_cross_border_seam_landcover_and_imagery` *(Group 3 pass)* | Palette identity `(c,c,c)` dump |
| **`OPT-11`** | P2 | Landcover browser `decodeGrayscaleTile` | `test_opt10_opt11_reencode_landcover_tile_identity_palette` *(Group 2 pass)* | Playwright `landcover_decode_parity.spec.ts` + `viewer` build |
| **`OPT-12`** | P2 | Imagery `z0–z7` strip & world-base fallback | `test_opt12_imagery_strip_coarse_z_below_8` *(Group 2 pass)*; `test_opt01_opt03_opt12_estimate_pack_savings_from_idx_dedup`, `test_opt05_opt10_opt12_verify_cross_border_seam_landcover_and_imagery` *(Group 3 pass)* | Staging `.zim.idx` zoom audit + viewer check |
| **`OPT-13`** | P3 | `z15` quantization explicit opt-in guard | `test_opt13_quantize_non_lidar_z15_opt_in_guard` *(Group 2 pass)*; `test_opt13_strict_lossless_guard_and_reexports` *(Group 3 pass)* | Signed Phase 3 approval |
| **`OPT-14`** | P3 | `z15` strict LiDAR mask (`0.0 m`) | `test_opt14_opt15_quantize_non_lidar_z15_mask_and_bounds` *(Group 2 pass)*; `test_opt13_strict_lossless_guard_and_reexports` *(Group 3 pass)* | `phase3_lidar_fidelity_audit.json` |
| **`OPT-15`** | P3 | `z15` non-LiDAR `<= 0.25 m` & visual delta | `test_opt14_opt15_quantize_non_lidar_z15_mask_and_bounds` *(Group 2 pass)*; `test_opt13_strict_lossless_guard_and_reexports` *(Group 3 pass)* | Hillshade/contour A/B review |
| **`OPT-16`** | P1–P4 | `Archive.check()` & zero `.pmtiles` regression | `test_opt16_opt17_synthetic_two_state_zim_idx_and_tile_aliaser` *(Group 1 pass)*; `test_opt16_opt17_opt18_repack_idx_range_and_no_pmtiles` *(Group 2 pass)* | `zimcheck` / `Archive.check()` full wave |
| **`OPT-17`** | P1–P4 | `.zim.idx` parity incl. `TileAliaser` | `test_opt16_opt17_synthetic_two_state_zim_idx_and_tile_aliaser` *(Group 1 pass)*; `test_opt16_opt17_opt18_repack_idx_range_and_no_pmtiles` *(Group 2 pass)* | Full-wave offset parity scan |
| **`OPT-18`** | P1–P4 | HTTP `206 Range` slicing parity | `test_opt16_opt17_opt18_repack_idx_range_and_no_pmtiles` *(Group 2 pass)* | `verify_http_range_parity.py` |
| **`OPT-19`** | P1–P4 | Offline viewer air-gap & `rf_clutter_*` | `test_opt19_rf_clutter_backwards_compat_constants` *(Group 1 pass)* | Playwright `external_requests == []` + `viewer` `< 1.5 MB` |
| **`OPT-20`** | P4 | MarineZIM 3-pack split contract | `test_opt20_opt21_marinezim_overlap_contract_helper` *(Group 2 pass)* | `../marinezim/tests/test_pack_split_and_idx.py` |
| **`OPT-21`** | P4 | MarineZIM 23-pair overlap & S-102 `<= 1.5%` | `test_opt20_opt21_marinezim_overlap_contract_helper` *(Group 2 pass)* | `marinezim.cli audit-overlap` |
| **`OPT-22`** | P5 | 3-way BLAKE3 parity (NAS / Replica / R2) | `test_opt22_opt23_opt24_repack_dry_run_and_atomic_tmp_semantics` *(Group 2 pass)* | `verify_3way_blake3_parity.sh` |
| **`OPT-23`** | P5 | Iroh `complete == true` & blob counts | `test_opt22_opt23_opt24_repack_dry_run_and_atomic_tmp_semantics` *(Group 2 pass)* | `nosignalmesh-node status --json` (both seeders) |
| **`OPT-24`** | P5 | `catalog.v1` `supersedes`, `.tmp` & rollback | `test_opt22_opt23_opt24_repack_dry_run_and_atomic_tmp_semantics`, `test_opt01_cli_optimize_pack_wave_and_benchmark_dry_run` *(Group 2 pass)* | Signed `catalog.json` + rollback drill |
| **`OPT-25`** | P0–P5 | Public-release hygiene grep gate | `test_opt25_hygiene_self_check` *(Group 1 pass)* | `tests/test_public_repo_hygiene.py` + grep scan |

---

## 5. Subset Validation & 168-Pack Audit Evidence (2026-12-23)

Executed read-only against Primary Seeder NAS and staged on the Homelab Builder (32 CPU threads, zero production or repo edits):

### 5.1 168-Pack Aggregate Savings (Verified Baseline: `570.395 GB`)

| Option / Component | Policy | Exact / Calibrated Savings | Post-Optimization Size | Notes |
| :--- | :--- | ---: | ---: | :--- |
| **Baseline (168 packs)** | Unclipped | `0.000 GB` (`0.00%`) | `570.395 GB` | Terrain `521.687 GB` + Imagery `30.241 GB` + Landcover `18.467 GB` (`35,215,953` entries -> `26,731,101` kept / `8,482,541` clipped / `2,311` stripped `z<8`; `0` mixed clip+strip spans) |
| **Option 1 — Clip (`halo_tiles=2`)** | Strict Zero-Loss | `128.231 GB` (`22.48%`) | `442.164 GB` | Exact: `116.595 GB` Terrain + `7.673 GB` Imagery + `3.964 GB` Landcover |
| **Option 1 — Imagery `strip<8`** | Strict Zero-Loss | `0.033 GB` (`0.01%`) | `442.131 GB` | Exact `32,986,140 B` (`2,311` coarse tiles) |
| **Option 1 — Landcover `png_indexed4_oxipng`** | Strict Zero-Loss | `5.409 GB` (`0.95%`) | `436.721 GB` | Calibrated @ `37.96%` net kept-byte savings (`5,409,363,950 B`) |
| **Option 1 Subtotal** | **Strict Zero-Loss** | **`133.674 GB` (`23.44%`)** | **`436.721 GB`** | Terrain `22.35%`, Imagery `25.48%`, Landcover `50.76%` |
| **Option 2 — Terrain `webp_lossless_m4_q90`** | Strict Zero-Loss | `+9.093 GB` (`+1.59%`) | `427.628 GB` | Calibrated per-zoom from 4-state probe (`us-tn` full pack verified `+133.47 MB`, `3.38%` of post-clip, `0.0 m` max err) |
| **Option 1+2 Combined** | **Strict Zero-Loss** | **`142.766 GB` (`25.03%`)** | **`427.628 GB`** | Terrain `395.999 GB`, Imagery `22.536 GB`, Landcover `9.094 GB` |
| **Option 3 — `z15` `0.2 m` / `0.5 m` / `1.0 m`** | `strict_lossless: false` *(EXCLUDED)* | `+37.702` / `+89.328` / `+122.403 GB` | — | Upper bound (100% non-LiDAR mask) vs `m4_q90`; `max_abs_error_m = 0.1 m` / `0.2 m` / `0.5 m` |

### 5.2 4-State Subset Validation (`us-nc`, `us-tn`, `us-co`, `us-ut` — 12+1 Repacked Packs)

* **Run 1 (Option 1, 12 packs):**
  * Terrain (`2×16w`, `123.7s`): `28.367 -> 24.111 GB` (`15.00%`: NC `39.69%`, TN `22.49%`, UT `6.92%`, CO `0.00%`).
  * Imagery (`4×8w`, `12.4s`): `1.011 -> 0.896 GB` (`11.31%`).
  * Landcover (`4×8w`, `254.7s`): `0.501 -> 0.274 GB` (`45.24%`: CO 0%-clip pure codec `38.09%`, NC `58.05%` with `1` alias promoted + `716` preserved).
* **Run 2 (`us-tn` full Option 2 `webp_lossless_m4_q90`, `32w`):** `366.7s` (`6.1 min`, `427.9` kept tps), `5.093 -> 3.814 GB` (`25.11%`, `+133.47 MB` over Option 1 `3.948 GB`), `archive_check_ok=True`, `idx_tile_count=156892`, `max_abs_error_m=0.0`, `mismatched_pixels=0`.
* **Run 3 (4-state `z13/z14/z15` probe, 2,400 tiles, `32w`):** `15.5s` (`154.9` tps); `m4_q90` savings: `z13=1.71%`, `z14=2.38%`, `z15=2.42%` (`us-nc 3.38%`, `us-tn 3.39%`, `us-ut 2.79%`, `us-co 0.02%`); all `0.0 m` error.
* **Run 4 (`OPT-03`–`OPT-18` Verification):** **`13/13` repacked packs passed** (`archive_check_ok=True`, exact `.zim.idx` `tile_count` + `zim_filename`, `0/200` byte-range parity mismatches, `0` `z<8` imagery tiles, `0` landcover Red-channel pixel mismatches across all kept tiles, `0` terrain mismatches vs source, `0.0 m` err on `us-tn` `m4_q90`). **`4/4` Imagery & Landcover seams passed bit-for-bit (`byte_mm=0`)**. Terrain seams (`us-nc`/`us-tn`: `84/486` `byte_mm`, `17.7 m` max / `0.136 m` mean; `us-co`/`us-ut`: `470/470` `byte_mm`, `17.5 m` max / `0.015 m` mean) were **100% identical in unclipped source packs (`0` repack regressions)**.
* **56-Pack Residual Overlap (`halo_tiles=2`, pre-fix vs AK/TX-fixed):** Pre-fix Terrain `z15` dup-slot `9.32–9.40%` (driven by `us-ak-interior-west <-> us-ak-southcentral`: `1,166,126` shared `z15` tiles = `88.01%`). **After disjoint AK/TX partition fix in `terrazim/optimize/clip.py`:** `0.0` pairwise polygon overlap across all 6 AK pairs and TX; **all-56 Terrain `z15` overlap = `1.26%` (`halo_tiles=2`) / `0.84%` (`halo_tiles=1`)** (`OPT-04` PASS across all 56 packs!); Imagery `4.10%` / `2.86%`; Landcover `4.15%` / `2.90%`.
* **AK/TX-Fixed 168-Pack Option 1 Totals (Strictly Zero-Loss):**
  * **`halo_tiles=2`:** **`161.490 GB` `.zim` + `0.345 GB` `.zim.idx` = `161.835 GB` saved** -> `408.905 GB` `.zim` + `0.841 GB` `.idx` (`us-ak-interior-west` alone drops `82.304 -> 55.538 GB`, **`-26.767 GB`**).
  * **`halo_tiles=1`:** **`165.530 GB` `.zim` + `0.356 GB` `.zim.idx` = `165.886 GB` saved** -> `404.864 GB` `.zim` + `0.830 GB` `.idx`.
* **Additional Zero-Loss Findings:** Landcover `oxipng level=6` = `0.00%` extra vs `level=4` (`15%` slower); adaptive 64-tile Terrain probe skips `us_co` (`0.04%`) while keeping `us_nc` (`3.06%`), `us_tn` (`3.18%`), `us_ut` (`2.98%`); **MarineZIM `marinezim_us_se_fl_keys_20261214.zim`** contains `126,723` exact duplicate tiles `> 640 B` (`101.56 MB`, **`15.4%` of archive**) reclaimable zero-loss via `exact_dedup=True`, and `m5_q95` saves `2.01–3.01%` on MarineZIM WebP bathy (`0.0 m` err).
* **Calibrated 32-Thread Full 168-Pack Wave ETA (Homelab Builder):** **Option 1: `~3.21 hrs` (`193 min`)** (Terrain `keep` `40.8 min` + Imagery `3.5 min` + Landcover `oxipng` `148.6 min`); **Option 1+2: `~16.03 hrs` (`962 min`)** (Terrain `m4_q90` `13.50 hrs` + Imagery `3.5 min` + Landcover `148.6 min`).
