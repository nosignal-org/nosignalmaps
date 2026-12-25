# NoSignalMaps Corpus Optimization — Implementation & Rollout Plan

> **Status:** Implementation Plan — Phase 0 Calibrated, Ready for Full-Wave Go/No-Go (Public-Clean)
> **Baseline Verified:** 2026-12-23 | **Subset Validation & 168-Pack Audit Completed:** 2026-12-23
> **Companion Docs:** [`CORPUS_OPTIMIZATION_SPEC.md`](CORPUS_OPTIMIZATION_SPEC.md) · [`CORPUS_OPTIMIZATION_VALIDATION_SPEC.md`](CORPUS_OPTIMIZATION_VALIDATION_SPEC.md) · [`UPDATE_PIPELINE_PLAN.md`](UPDATE_PIPELINE_PLAN.md) · [`STORAGE_ESTIMATES.md`](STORAGE_ESTIMATES.md) · [`../marinezim/docs/pack-split-and-updates.md`](../marinezim/docs/pack-split-and-updates.md)
> **Automated TDD Suite:** [`../tests/test_corpus_optimization_tdd.py`](../tests/test_corpus_optimization_tdd.py)
> **Schemas:** `nosignal.optimize-report.v1` · `nosignal.optimize-benchmark.v1` · `nosignal.catalog.v1` · `terrazim.zim-idx.v1`

---

## 1. Executive Summary & Verified Baseline (2026-12-23)

### 1.1 Executive Summary

**Decision on container format: Keep `.zim + .zim.idx`.** Measured ZIM container overhead across the 587.378 GB raster/tile-indexed corpus is only **2.354 GB (0.40%)**. Converting unclipped archives to PMTiles saves roughly **0%** because **148.636 GB (25.3% of measured tile packs)** is **cross-pack duplicate tile overlap** caused by rectangular bounding boxes — not container bloat.

This plan delivers **~180–205 GB (~23%)** of **strictly lossless** full-corpus reduction (from **811.429 GB** down to **~606–631 GB**) with **zero DEM re-downloads** and **zero container migration** by executing five gated phases after a 10-minute single-state benchmark (`Phase 0`):

1. **Priority 1A (`Phase 1`):** Polygon-clip the 56 Terrain, 56 Imagery, and 56 Landcover packs with a 2-tile halo (`halo_tiles=2`) using public-domain boundary polygons.
2. **Priority 2 (`Phase 2`):** Tighten lossless codecs (`webp_lossless_m4_q90` / `webp_lossless_m6_q100` for Terrain-RGB, identity grayscale-palette 4-bit indexed PNG `png_indexed4_oxipng` for Landcover, and strip redundant `z0–z7` coarse tiles from Imagery).
3. **Priority 3 (`Phase 3`, Optional — Gated on Sign-Off):** Apply `z15` non-LiDAR `0.5 m` elevation quantization behind a strict LiDAR mask (`--quantize-non-lidar-z15-m 0.5`), unlocking an additional ~60–95 GB if approved (bringing total savings to **~240–300 GB** / corpus **~510–570 GB**).
4. **Priority 4 (`Phase 4`):** Complete the MarineZIM 3-pack split (`nosignal_ui_marine.zim`, weekly `marine_charts`, annual `marine_bathy` + `.zim.idx`) and clip the 23 overlapping regional bbox pairs (**~1–2 GB** est. overlap + **2.626 GB** companion asset decoupling).
5. **Cutover (`Phase 5`):** Stage, rebuild `.zim.idx` sidecars, verify 3-way BLAKE3 parity (Primary Seeder NAS / Replica NAS / Cloudflare R2), register with both Iroh seeders, atomically promote `nosignal.catalog.v1` with `supersedes` pointers, and execute a rollback drill.

### 1.2 Fleet & Live Catalog Totals

| Store / Endpoint | `.zim` Files | `.zim` Size | `.zim.idx` Files | `.zim.idx` Size | Combined Size |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **Primary Seeder NAS & Replica NAS** *(byte-for-byte identical)* | 205 | 810.098 GB (754.462 GiB) | 179 | 1.331 GB (1.240 GiB) | **811.429 GB** (755.702 GiB, `811,429,139,643` B) |
| **Live Catalog** (`https://bootstrap.nosignalmaps.com/v1/catalog.json`, `nosignal.catalog.v1`) | 204 | 809.017 GB | 179 | 1.331 GB | **810.348 GB** |

- **MarineZIM verified state:** 28 cataloged MarineZIM packs (18 regional + 10 US S-102 UHD, **48.536 GB** across 38 files), verified 3-way identical across Cloudflare R2, Primary Seeder NAS, and Replica NAS, with **384 blobs** on both Iroh seeders.
- **High-level split:** Map/geospatial = **655.01 GB (80.7%)**; Knowledge + UI Viewers = **156.42 GB (19.3%, always stays `.zim`)**.

### 1.3 Category Breakdown (Primary Seeder NAS & Replica NAS)

| Category | `.zim` Count | `.zim` Size | `.idx` Count | `.idx` Size | Combined Size | Optimization Scope |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| **Terrain** (`terrazim_*`) | 56 | 521.687 GB | 56 | 0.921 GB | **522.607 GB** | Phases 1, 2, optional 3 |
| **Knowledge** *(Wikipedia, Field Manual, iFixit, Wikivoyage)* | 5 | 156.415 GB | 0 | 0.000 GB | **156.415 GB** | Out of scope (untouched) |
| **Streets** (`streetzim_*`) | 1 | 34.884 GB | 0 | 0.000 GB | **34.884 GB** | Out of scope (untouched) |
| **MarineZIM — Regional** *(8 Global + 10 US)* | 18 | 31.408 GB | 0 | 0.000 GB | **31.408 GB** | Phase 4 (3-pack split + 23-pair clip) |
| **Imagery** (`nosignal_imagery_*`) | 56 | 30.241 GB | 56 | 0.140 GB | **30.381 GB** | Phases 1, 2 (`z0–z7` strip) |
| **Landcover** (`nosignal_landcover_*`) | 56 | 18.467 GB | 56 | 0.126 GB | **18.593 GB** | Phases 1, 2 (4-bit indexed PNG / WebP) |
| **MarineZIM — US S-102 UHD** | 10 | 16.983 GB | 10 | 0.145 GB | **17.128 GB** | Phase 4 (preserve `<= 1.5%` overlap) |
| **World Basemap** (`openmapzim_world_base.zim`) | 1 | 0.012 GB | 1 | < 0.001 GB | **0.012 GB** | Out of scope (coarse fallback anchor) |
| **UI Viewers** (`openmapzim_viewer.zim`, `nosignal_ui_topo.zim`) | 2 | 0.001 GB | 0 | 0.000 GB | **0.001 GB** | Out of scope (untouched) |
| **Total** | **205** | **810.098 GB** | **179** | **1.331 GB** | **811.429 GB** | |

*(Note: Individual rounded Combined GB display values sum to `811.429 GB` matching the exact fleet total `811,429,139,643` B; rounded `.idx` GB display values sum to `1.332 GB` due to `< 0.001 GB` display rounding vs. exact `1.331 GB`.)*

### 1.4 Cross-Pack Duplicate Tile Overlap & ZIM Overhead

Across the 70 `REGIONS` definitions in `terrazim/regions.py`, pairwise bbox overlap covers **49.5%** of total bbox area (**232 overlapping pairs**). Measured on the 587.378 GB raster/tile-indexed subset:

| Layer Group (Packs) | Disk Size | Raw Tiles Size | ZIM Overhead | Total Tiles | Unique Tiles | Duplicate Tiles | Wasted Size | Dup Share |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Terrain (56)** | 521.687 GB | 519.915 GB | 1.772 GB (0.34%) | 26,810,598 | 20,337,965 | 6,472,633 | **136.224 GB** | 26.2% |
| **Imagery (56)** | 30.241 GB | 30.010 GB | 0.231 GB (0.77%) | 4,362,634 | 3,347,927 | 1,014,707 | **7.564 GB** | 25.2% |
| **Landcover (56)** | 18.467 GB | 18.378 GB | 0.089 GB (0.48%) | 4,042,721 | 3,053,818 | 988,903 | **4.689 GB** | 25.5% |
| **Marine S-102 UHD (10)** | 16.983 GB | 16.722 GB | 0.262 GB (1.54%) | 4,229,432 | 4,177,747 | 51,685 | **0.159 GB** | 1.0% |
| **Measured Total (178)** | **587.378 GB** | **585.025 GB** | **2.354 GB (0.40%)** | **39,445,385** | **30,917,457** | **8,527,928** | **148.636 GB** | **25.3%** |

**Terrain per-zoom distribution (56 packs):**

| Zoom | Disk Tiles Size | Total Tiles | Unique Tiles Size | Duplicate Size | Dup Share |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `z8` | 0.218 GB | 4,174 | 0.142 GB | 0.076 GB | 35.1% |
| `z9` | 0.767 GB | 15,219 | 0.529 GB | 0.238 GB | 31.1% |
| `z10` | 2.648 GB | 57,746 | 1.888 GB | 0.760 GB | 28.7% |
| `z11` | 8.997 GB | 225,555 | 6.509 GB | 2.487 GB | 27.6% |
| `z12` | 27.262 GB | 824,023 | 19.852 GB | 7.410 GB | 27.2% |
| `z13` | 75.027 GB | 3,275,709 | 54.464 GB | 20.563 GB | 27.4% |
| `z14` | 105.381 GB | 4,624,254 | 78.137 GB | 27.244 GB | 25.9% |
| **`z15`** | **299.614 GB** | **17,783,918** | **222.169 GB** | **77.445 GB** | **25.8%** |

**Additional measured overlaps:**
- **Imagery `z0–z7` global coarse tiles (56 packs):** Duplication rates of `z0–z1` **98.2%**, `z2` **95.9%**, `z3` **92.2%**, `z4` **86.5%**, `z5` **76.4%**, `z6` **59.5%**, `z7` **45.0%** (**~0.03 GB** total; redundant with `openmapzim_world_base.zim`).
- **MarineZIM regional bbox overlaps (18 regions, 23 overlapping pairs):** e.g., `na-canada-mexico` overlaps 100% of 8 US packs, `eu-atlantic-med` overlaps 100% of `eu-inland` (**~1–2 GB** estimated savings).

### 1.5 Container Format Verdict (18 MarineZIM Regions & Full Corpus)

| Scope / Region | `.zim` Size | `.pmtiles` Size | `.pmtiles` % of `.zim` | Notes |
| :--- | ---: | ---: | ---: | :--- |
| **All 18 MarineZIM Regions** | **31.408 GB** | **28.782 GB** | **91.6%** | 2.626 GB diff = companion assets (Coast Pilot, Light List, tides, routing, viewer HTML) |
| `eu-atlantic-med` | 3.634 GB | 3.443 GB | 94.8% | Zstd `.pbf` inside ZIM vs gzip in PMTiles |
| `us-alaska` | 5.079 GB | 4.815 GB | 94.8% | Companion assets + bathymetry |
| `us-west` | 3.772 GB | 3.812 GB | 101.1% | `.zim` is smaller (Zstd `.pbf` advantage) |
| `us-se-fl-keys` | 0.661 GB | 0.681 GB | 103.0% | `.zim` is smaller (Zstd `.pbf` advantage) |

| Full-Corpus Format Option | Map/Geospatial | Full Corpus | Delta vs Baseline | Verdict |
| :--- | ---: | ---: | ---: | :--- |
| **`.zim + .zim.idx` (Baseline)** | ~655 GB | ~811 GB | 0 GB (0%) | Current production; 148.6 GB wasted in bbox overlap |
| **PMTiles (unclipped)** | ~651–658 GB | ~807–814 GB | ~0 GB (~0%) | Reject — loses Kiwix, Zstd `.pbf`, and bundled assets |
| **MBTiles (SQLite)** | +15–40 GB vs baseline | +15–40 GB vs baseline | +15 to +40 GB | Reject — worse size & range behavior |
| **`.zim + .zim.idx` (clipped + lossless)** | **~450–475 GB** | **~606–631 GB** | **-180 to -205 GB (-23%)** | **Adopt** — zero runtime regression |
| **PMTiles (deduped + lossless)** | ~445–470 GB | ~601–626 GB | -185 to -210 GB (-24%) | Reject — only ~5 GB smaller, breaks Kiwix |
| **COG rasters-only** | ~330–380 GB | ~486–536 GB | -275 to -325 GB | Reject — incompatible with current tile viewers |

---

## 2. Three Open User Decisions (Approval Required Before Phase 1 / Phase 3)

No bulk repack (`Phase 1`+) or lossy quantization (`Phase 3`) begins until the user confirms these three decisions. `Phase 0` (non-destructive single-state benchmark) is safe to run immediately to provide calibrated timing and byte-savings numbers for Decision #2 and Decision #3.

| # | Decision | Option A | Option B | Est. Full-Corpus Impact | Pros / Cons Summary | Recommendation |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| **1** | **Pack boundaries** | **Option 1A:** Polygon-clipped state/province packs (1–2 tile halo, ~140 GB saved, same UX) | **Option 1B:** Non-overlapping `z5`/`z6` spatial grid shards (148.6 GB saved, requires catalog/client cell mapping) | **1A:** ~140 GB saved (~1.0–1.5% residual overlap)<br>**1B:** 148.6 GB saved (0.0% overlap) | **1A Pros:** Zero UX/catalog/client changes; users still download "Colorado" or "North Carolina"; works in standalone Kiwix.<br>**1A Cons:** Retains ~8 GB across 1–2 tile border halos.<br>**1B Pros:** Eliminates 100% of overlap (`tile_to_shard_key`).<br>**1B Cons:** Requires client/catalog cell-mapping, breaks intuitive human state downloads in Kiwix and Mobile Companion. | **Option 1A** *(polygon-clip, `halo_tiles=2`)*; keep Option 1B behind `--shard-grid-zoom {5,6}` for future mesh-native sharding if needed. |
| **2** | **Precision policy** | **Strictly lossless only** (~180–205 GB saved -> ~606–631 GB full corpus) | **Include `z15` non-LiDAR `0.5 m` quantization** (~240–300 GB saved -> ~510–570 GB full corpus) | **Lossless:** -180 to -205 GB (`max_abs_error_m == 0.0`)<br>**+ `z15` 0.5 m:** -240 to -300 GB (`lidar == 0.0 m`, `non_lidar <= 0.25 m`) | **Lossless Pros:** Zero scientific/LOS/contour degradation; zero mask-audit risk; full backwards parity.<br>**Lossless Cons:** Leaves ~60–95 GB of compressible non-LiDAR `z15` noise on disk.<br>**Quantized Pros:** Largest disk savings; preserves exact `0.1 m` on LiDAR via strict mask.<br>**Quantized Cons:** Requires verified per-tile boolean LiDAR masks (`--lidar-mask-dir`) and visual hillshade/contour sign-off. | **Start strictly lossless** for Phases 1–2 (`max_abs_error_m == 0.0`); evaluate Option B separately after Phase 0/2 telemetry and explicit sign-off on Phase 3. |
| **3** | **Timing / compute** | **Repack existing tile blobs on Homelab Builder now** (zero cloud cost, zero DEM re-downloads) | **Fold into next quarterly rebuild** | **Now:** `$0` cloud cost; benefits R2/NAS/mesh immediately<br>**Quarterly:** Delays ~180–205 GB savings 1–3 months; couples risk with new upstream data fetches | **Now Pros:** Pure zero-rerender local repack; isolates optimization regressions from upstream DEM changes; immediately cuts R2 storage & peer download sizes.<br>**Now Cons:** Uses Homelab Builder CPU/NVMe for projected ~6–18 hr (to be calibrated in Phase 0); one extra catalog cutover.<br>**Quarterly Pros:** Single cutover event.<br>**Quarterly Cons:** Mixes data-refresh bugs with repack bugs; delays savings. | **Repack existing tile blobs on Homelab Builder now** (`$0` cloud cost, clean fault isolation), using Phase 0 timings to schedule wave concurrency. |

---

## 3. Phase 0–5 Rollout DAG & Execution Matrix

### 3.1 Rollout Dependency Flowchart

```mermaid
flowchart TD
    D1["User Decisions #1-#3"]
    P0["Phase 0: Single-State Benchmark<br/>(us-co or us-nc, ~10 min, read-only prod)"]
    P1["Phase 1: Polygon-Clip Repack<br/>(56 Terrain + 56 Imagery + 56 Landcover;<br/>Priority 1A; alt 1B shard path)"]
    P2["Phase 2: Lossless Codec Optimization<br/>(Terrain WebP effort, Landcover indexed4,<br/>Imagery z0-z7 strip)"]
    SG3{"User Sign-Off:<br/>Decision #2 Option B?"}
    P3["Phase 3: Optional z15 Non-LiDAR<br/>0.5 m Quantization (strict LiDAR mask)"]
    P4["Phase 4: MarineZIM 3-Pack Split<br/>+ 23-Pair Overlap Clipping"]
    P5["Phase 5: Atomic Cutover<br/>(.zim.idx + 3-way BLAKE3 + Iroh +<br/>nosignal.catalog.v1 + Rollback Drill)"]
    RB["Rollback Path<br/>(Monotonic catalog_seq revert + retained v(N-1))"]

    D1 --> P0
    P0 -->|"OPT-01, OPT-02 PASS"| P1
    P1 -->|"OPT-03..07, OPT-16..19 PASS"| P2
    P2 -->|"OPT-08..12, OPT-16..19 PASS"| SG3
    SG3 -->|"Yes (approved)"| P3
    SG3 -->|"No (strictly lossless)"| P5
    P3 -->|"OPT-13..15, OPT-16..19 PASS"| P5
    P0 -->|"Can run parallel on marine staging"| P4
    P4 -->|"OPT-20, OPT-21, OPT-16..19 PASS"| P5
    P5 -->|"OPT-22..25 PASS"| DONE(["Production Optimized Corpus"])
    P5 -.->|"Parity or smoke failure"| RB
```

### 3.2 Detailed Phase Table

All CLI commands, module signatures, and JSON schemas match [`CORPUS_OPTIMIZATION_SPEC.md`](CORPUS_OPTIMIZATION_SPEC.md) and [`CORPUS_OPTIMIZATION_VALIDATION_SPEC.md`](CORPUS_OPTIMIZATION_VALIDATION_SPEC.md).

| Phase | Scope & Tooling | Dependencies | Entry Gate | Exit Gate (`OPT-xx`) | Deliverables | Rollback Point |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Phase 0**<br>Single-State Benchmark *(Completed)* | Ran `benchmark-pack` + 12-pack Option 1 wave + `us-tn` Option 2 `m4_q90` + 4-state `z13–z15` probe + 168-pack `.zim.idx` audit (read-only NAS, staging-only on Homelab Builder 32T) | TDD Group 1–3 green; `terrazim.optimize.*` implemented (`26 passed, 0 xfailed`) | Read-only subset packs (`us-nc`, `us-tn`, `us-co`, `us-ut`) + all 168 `.zim.idx` staged | **`OPT-01`**, **`OPT-02`**, **`OPT-25`** PASS; **13/13** repacked packs passed `OPT-03`–`OPT-18` | Calibrated `per_pack_savings_168.json` & `subset_validation_results.json` (see §4.4); Alaska sub-state overlap finding | N/A (read-only prod; staging only) |
| **Phase 1**<br>Polygon-Clip Repack | Run `optimize-wave --halo-tiles 2` across 56 Terrain, 56 Imagery, and 56 Landcover packs *(Priority 1A; alt 1B path: `--shard-grid-zoom {5,6}` if Decision #1 = 1B)*. **Prerequisite:** de-overlap `us-ak-interior-west <-> us-ak-southcentral` sub-state polygons (§4.4) | Phase 0 PASS + Decision #1 confirmed | PD boundary polygons staged (Census / StatCan / NE); Alaska overlap resolved; NVMe scratch headroom verified | **`OPT-03`–`OPT-07`**, **`OPT-16`–`OPT-19`**, **`OPT-25`** PASS; 55/56 Terrain `z15` overlap `1.12%` (`<= 1.5%` target); zero dropped interior tiles | Staged clipped `.zim + .zim.idx` for 168 packs; per-pack `nosignal.optimize-report.v1` + wave summary JSON | Staging-only; production NAS/R2/catalog untouched |
| **Phase 2**<br>Lossless Codec Optimization | Re-encode Terrain-RGB (`webp_lossless_m4_q90` or `m6_q100` per Phase 0), Landcover (`png_indexed4_oxipng`, identity grayscale palette `0..15`), and Imagery (`--strip-coarse-z-below 8`). *May be fused into a single `optimize-wave` pass with Phase 1 to halve ZIM I/O once Phase 0 confirms codec choice.* | Phase 1 PASS (or fused with Phase 1 after Phase 0) | Winning lossless codecs verified in Phase 0; `oxipng` availability confirmed | **`OPT-08`–`OPT-12`**, **`OPT-16`–`OPT-19`**, **`OPT-25`** PASS; `max_abs_error_m == 0.0`; `mismatched_pixels == 0`; no `z < 8` imagery tiles | Final lossless `.zim + .zim.idx` wave in staging; `decodeGrayscaleTile` + `createImageBitmap` browser verification evidence | Staging-only; Phase 1 outputs retained until Phase 2 passes |
| **Phase 3**<br>Optional `z15` Non-LiDAR `0.5 m` Quantization | Run `optimize-wave --quantize-non-lidar-z15-m 0.5 --lidar-mask-dir <dir>` on Terrain packs containing verified non-LiDAR `z15` tiles | Phase 2 PASS + **explicit user sign-off on Decision #2 Option B** | Verified per-tile boolean LiDAR masks generated & spot-checked; `--quantize-non-lidar-z15-m` explicitly authorized | **`OPT-13`–`OPT-15`**, **`OPT-16`–`OPT-19`**, **`OPT-25`** PASS; `lidar_max_abs_error_m == 0.0`; `non_lidar_max_abs_error_m <= 0.25`; hillshade/contour visual sign-off | Quantized Terrain `.zim + .zim.idx` + visual delta report | Phase 2 lossless Terrain packs retained in staging as instant fallback |
| **Phase 4**<br>MarineZIM 3-Pack Split + 23-Pair Clip | Split 18 regional packs per `../marinezim/docs/pack-split-and-updates.md` (`nosignal_ui_marine.zim < 2 MB`, `marine_charts`, `marine_bathy` + `.zim.idx`) and clip 23 overlapping regional pairs (e.g., `na-canada-mexico` vs 8 US packs; `eu-atlantic-med` vs `eu-inland`); preserve US S-102 UHD overlap `<= 1.5%` | Gate 2 marine split tooling green (`UP-12`–`UP-15`); Phase 0 baseline recorded | `../marinezim/marinezim/regions.py` clip boundaries validated; US S-102 UHD packs staged read-only | **`OPT-20`**, **`OPT-21`**, **`OPT-16`–`OPT-19`**, **`OPT-25`** PASS; `nosignal_ui_marine.zim < 2 MB`; S-102 UHD overlap `<= 1.5%` | Split MarineZIM `.zim + .zim.idx` + `blake3_root` provenance manifests | Monolithic baseline MarineZIM packs retained until Phase 5 cutover |
| **Phase 5**<br>Atomic Cutover & Rollback Drill | Rebuild `.zim.idx` (checking `zim_filename`), run `scripts/sync_drive_to_nas_and_r2.sh` (`.idx` before `.zim`), verify 3-way BLAKE3 parity, run Iroh `import-dir`, sign & swap `nosignal.catalog.v1` with `supersedes` and `catalog_seq + 1`, execute rollback drill against retained `v(N-1)` | Phases 1–2 (+ optional 3) + Phase 4 PASS | 3-way staging parity script green; Ed25519 Release Signing Key available offline; drain window scheduled | **`OPT-22`–`OPT-25`** PASS; 3-way BLAKE3 match; Iroh `complete == true`; `v1/catalog.json` valid; rollback drill passes and re-promotes cleanly | Live optimized corpus on Primary Seeder NAS, Replica NAS, Cloudflare R2, both Iroh seeders, and signed `v1/catalog.json` | Retained `v(N-1)` packs on NAS/R2 + monotonic `catalog_seq + 1` revert (Section 7) |

### 3.3 Implementation Track *(Completed — `26 passed, 0 xfailed`)*

The `terrazim/optimize/` package and CLI commands are implemented and verified against [`../tests/test_corpus_optimization_tdd.py`](../tests/test_corpus_optimization_tdd.py) (`26 passed in 3.33s`, 0 failed, 0 xfailed):
- `terrazim/optimize/__init__.py` — constants & schema identifiers (`OPTIMIZE_REPORT_SCHEMA`, `OPTIMIZE_BENCHMARK_SCHEMA`, defaults) plus re-exports for `verify_cross_border_seam` and `estimate_pack_savings_from_idx`.
- `terrazim/optimize/clip.py` — `PolygonClipConfig`, `load_region_polygon`, `tile_in_polygon_halo`, `compute_kept_tiles_for_polygon`, `tile_to_shard_key`, `compute_residual_overlap_stats`, `verify_cross_border_seam`.
- `terrazim/optimize/codecs.py` — `CodecResult`, `reencode_terrain_webp`, `reencode_landcover_tile`, `should_strip_coarse_tile`, `quantize_non_lidar_z15`, `reencode_quantized_terrain_z15`.
- `terrazim/optimize/repack.py` — `RepackOptions` (with `strict_lossless: bool = True` guard blocking Option 3 unless explicitly opted out), `repack_zim_polygon_clip`, `validate_optimize_report`.
- `terrazim/optimize/benchmark.py` — `benchmark_pack`, `validate_optimize_benchmark`, `estimate_pack_savings_from_idx` (span-deduplicated `.zim.idx` estimator).
- `terrazim/cli.py` — wired `optimize-pack`, `optimize-wave`, and `benchmark-pack` (with zero-mutation `--dry-run`).

---

## 4. Compute, Storage Scratch & Wall-Clock Model *(Projections — Calibrate in Phase 0)*

> [!IMPORTANT]
> **All throughput, wall-clock, and cost numbers below are engineering projections** based on the verified 39,445,385-tile (587.378 GB) baseline and known host hardware specs. Do **not** commit to a production cutover window until **Phase 0 (`benchmark-pack`)** replaces these projections with measured `tiles_per_sec` and byte-savings ratios from a real state archive (`us-co` or `us-nc`).

### 4.1 Hardware & Cost Comparison: Homelab Builder vs. GCP Spot Burst

| Dimension | Homelab Builder *(Recommended Default)* | GCP Spot Burst *(Optional Parallel Scale-Out)* |
| :--- | :--- | :--- |
| **Compute Profile** | `16C/32T` x86_64 CPU, `124 GiB` RAM, dedicated Docker builder | `4–8×` `c4d-standard-16` / `n4d-standard-16` Spot VMs (`$0.27–$0.45/hr` each, multi-region quota budgeted) |
| **Storage / Scratch Mounts** | `1.4 TB` free NVMe (`/out` staging), `870 GB` free SSD (`/cache` read-only sources), `51 GB` free RAID-0 Optane (`/tmp/nosignal_scratch`). Never use root `/`. | `150–300 GB` Hyperdisk/PD-balanced per VM + optional LSSD; requires pulling ~587 GB from R2/Drive and re-uploading ~400 GB |
| **Network I/O** | Local LAN to Primary Seeder NAS (no WAN egress / no Drive 750 GB/24h quota bottleneck) | Bound by WAN transfer + Drive/R2 upload bandwidth (`~1–2 hr` pure transfer overhead each way) |
| **Projected Wall-Clock — Phase 0** *(1 state, `us-co`/`us-nc`)* | **`~8–12 min`** | Not worthwhile (VM boot + transfer exceeds repack time) |
| **Projected Wall-Clock — Phase 1** *(clip-only, `terrain_codec=keep`, I/O-bound)* | **`~1.5–3.0 hr`** *(est. 3,500–7,000 tiles/s)* | `~0.5–1.0 hr` compute + `~1.5–2.5 hr` transfer = **`~2.0–3.5 hr`** |
| **Projected Wall-Clock — Phase 1+2 Fused** *(clip + `webp_lossless_m4_q90` + `png_indexed4_oxipng`)* | **`~5–10 hr`** *(est. 900–1,800 tiles/s on 16C/32T)* | **`~1.5–3.0 hr`** compute + `~1.5–2.5 hr` transfer = **`~3.0–5.5 hr`** |
| **Projected Wall-Clock — Phase 1+2 Fused (`m6_q100` heavy WebP)** | **`~12–28 hr`** *(projected 3–4× slower than `m4_q90`)* | **`~3–7 hr`** compute + `~1.5–2.5 hr` transfer = **`~4.5–9.5 hr`** |
| **Projected Wall-Clock — Phase 4** *(MarineZIM split + clip, ~31 GB)* | **`~1–2 hr`** *(reusing cached navmeshes)* | Not worthwhile for 18 packs |
| **Peak Staging Scratch Required** | **`~450–520 GB`** (if holding optimized wave + Phase 1 fallback; fits comfortably in `1.4 TB` free NVMe) | `~100–250 GB`/VM + cloud object staging |
| **Estimated Cloud Compute Cost** | **`$0.00`** | **`~$6–$25`** *(estimate; verify with `--dry-run` before any `--confirm-billable` run)* |

### 4.2 Scratch Budget Policy (Safety Margin)

- **Always copy/read source `.zim` read-only** and write repacked outputs to `/out/optimize-stage/<phase>/` (`1.4 TB` free NVMe).
- **Never run on root `/` (`~55–57 GiB` free):** Set `TMPDIR=/tmp/nosignal_scratch` on fast scratch (`51 GB` free) and clean per-pack `.tmp` files immediately on completion or exception.
- **LPT (Largest-Pack-First) scheduling:** `optimize-wave --parallel-packs 2 --workers-per-pack 4` starts largest packs first to avoid tail latency while keeping peak RAM well under `32 GiB` (of `124 GiB` available) and peak concurrent temp files under `60 GB`.

### 4.3 Phase 0 Decision Trigger for Compute

- If Phase 0 projects **Phase 1+2 fused <= 18 hr** on Homelab Builder -> run entirely on **Homelab Builder (`$0`)** overnight.
- If Phase 0 projects **> 24 hr** (e.g., if `webp_lossless_m6_q100` yields substantial extra bytes over `m4_q90` at heavy CPU cost) -> either choose `webp_lossless_m4_q90` (preferred Pareto optimum) or consider bursting only the largest Terrain states (`us-ak-*`, `us-ca`, `us-tx-*`) to GCP Spot.

### 4.4 Calibrated Phase 0 Findings & Exact 168-Pack Audit (2026-12-23)

All figures below are **measured / calibrated** on Homelab Builder (`32` CPU threads, NVMe scratch, read-only Primary Seeder NAS, zero production mutations) using `ne_10m_admin_1_states_provinces.geojson` (`70/70` regions resolved), span-deduplicated `.zim.idx` accounting (`0` mixed clip+strip spans), and the 4-state (`us-nc`, `us-tn`, `us-co`, `us-ut`) validation runs.

#### A. 168-Pack Aggregate Savings (Baseline Reconciled: `570.395 GB` = `570,394,842,513` B)

- **Tile counts across 168 packs:** `35,215,953` input -> **`26,731,101` kept** / `8,482,541` clipped / `2,311` stripped (`z < 8`).

| Option / Layer | Policy | Baseline | Saved | % Saved | Post-Optimization | Notes |
| :--- | :---: | ---: | ---: | ---: | ---: | :--- |
| **Terrain (56) — Option 1 (`keep`, `halo=2`)** | Strictly Zero-Loss | 521.687 GB | **116.595 GB** | 22.35% | 405.092 GB | Exact span-dedup clip |
| **Imagery (56) — Option 1 (`halo=2` + `strip<8`)** | Strictly Zero-Loss | 30.241 GB | **7.705 GB** | 25.48% | 22.536 GB | `7.673 GB` clip + `0.033 GB` `strip<8` |
| **Landcover (56) — Option 1 (`halo=2` + `png_indexed4_oxipng`)** | Strictly Zero-Loss | 18.467 GB | **9.374 GB** | 50.76% | 9.094 GB | `3.964 GB` clip + `5.409 GB` calibrated oxipng (`37.96%` of kept bytes) |
| **Option 1 Total (168 packs)** | **Strictly Zero-Loss** | **570.395 GB** | **133.674 GB** | **23.44%** | **436.721 GB** | **`~3.21 hrs` on 32T** |
| **Option 2 Extra — Terrain `webp_lossless_m4_q90`** | Strictly Zero-Loss | *(on 405.092 GB)* | **+9.093 GB** | +1.59% | 395.999 GB Terrain | Calibrated `z13=1.71%`, `z14=2.38%`, `z15=2.42%`; `us-tn` full pack `+133.47 MB` (`0.0 m` err) |
| **Option 1 + Option 2 Total (168 packs)** | **Strictly Zero-Loss** | **570.395 GB** | **142.766 GB** | **25.03%** | **427.628 GB** | **`~16.03 hrs` on 32T** |
| **Option 3 Extra — `z15` `0.2 m` quantization** *(upper bound)* | **`strict_lossless: false`** | *(vs `m4_q90` `z15`)* | *+37.702 GB* | *+16.26% `z15`* | *excluded* | `max_abs_error_m = 0.1 m` (**excluded** under zero-loss policy) |
| **Option 3 Extra — `z15` `0.5 m` quantization** *(upper bound)* | **`strict_lossless: false`** | *(vs `m4_q90` `z15`)* | *+89.328 GB* | *+38.52% `z15`* | *excluded* | `max_abs_error_m = 0.2 m` (**excluded** under zero-loss policy) |
| **Option 3 Extra — `z15` `1.0 m` quantization** *(upper bound)* | **`strict_lossless: false`** | *(vs `m4_q90` `z15`)* | *+122.403 GB* | *+52.78% `z15`* | *excluded* | `max_abs_error_m = 0.5 m` (**excluded** under zero-loss policy) |

*(Note: Option 2 Terrain `m4_q90` savings vary sharply by source state — `us-nc 3.38%`, `us-tn 3.39%`, `us-ut 2.79%`, vs `us-co 0.02%` already near-optimal — so selectively running `m4_q90` only on un-optimized Terrain states captures most of the `+9.093 GB` in far less than `13.50 hrs`. Option 3 upper bounds assume 100% non-LiDAR `z15` masks and are blocked by `strict_lossless: bool = True`.)*

#### B. Calibrated 32-Thread Homelab Builder Wall-Clock ETAs (168 Packs, LPT-Saturated)

| Stage / Profile | Measured Subset Rate (32w) | Calibrated 168-Pack ETA |
| :--- | ---: | ---: |
| **Terrain `keep` (`halo=2`)** *(20.79M kept tiles)* | `8,501.5` kept tiles/s | **`40.8 min`** |
| **Imagery `strip<8` (`halo=2`)** *(2.94M kept tiles)* | `14,089.6` kept tiles/s | **`3.5 min`** |
| **Landcover `png_indexed4_oxipng` (`halo=2`)** *(2.99M kept tiles)* | `335.8` kept tiles/s | **`148.6 min`** |
| **Total — Option 1 (Strictly Zero-Loss)** | — | **`~192.9 min` (`3.21 hrs`)** |
| **Terrain `webp_lossless_m4_q90` (`halo=2`)** *(20.79M kept tiles)* | `427.9` kept tiles/s *(full `us-tn` `366.7s`)* | **`809.9 min` (`13.50 hrs`)** |
| **Total — Option 1 + Option 2 (Strictly Zero-Loss)** | — | **`~962.0 min` (`16.03 hrs`)** |

#### C. 12+1 Pack Subset Validation & Seam Results (`us-nc`, `us-tn`, `us-co`, `us-ut`)

- **Run 1 (Option 1, 12 packs):**
  - Terrain (`2×16`, `123.7s`): `28.367 -> 24.111 GB` (**`15.00%`**; NC `39.69%`, TN `22.49%`, UT `6.92%`, CO `0.00%`).
  - Imagery (`4×8`, `12.4s`): `1.011 -> 0.896 GB` (**`11.31%`**; NC `32.74%`, TN `15.41%`, UT `7.85%`, CO `0.14%`).
  - Landcover (`4×8`, `254.7s`): `0.501 -> 0.274 GB` (**`45.24%`**; CO pure-codec `37.59%` zim / `38.09%` raw kept, NC `58.05%` with `1` alias promoted to canonical + `716` preserved, UT `41.83%`, TN `45.80%`).
- **Run 2 (`us-tn` full Option 2 `m4_q90`, 32w, `366.7s`):** `5.093 -> 3.814 GB` (**`25.11%`**, `+133.47 MB` over Option 1 `3.948 GB`), `archive_check_ok=True`, `idx_tile_count=156892`, `max_abs_error_m=0.0`, `mismatched_pixels=0`.
- **Run 3 (4-state `z13/z14/z15` probe, `2,400` tiles, 32w, `15.5s`):** `154.9` tiles/s; `m4_q90` savings `z13=1.71%`, `z14=2.38%`, `z15=2.42%` (`0.0 m` err across all 2,400 tiles).
- **Run 4 (`OPT-03`–`OPT-18`):** **13/13 repacked packs passed** (`Archive.check() == True`, exact `.zim.idx` `tile_count` + `zim_filename`, `0/200` byte-range parity mismatches per pack, `0` `z < 8` imagery tiles, `0` landcover Red-channel pixel mismatches across all kept tiles, `0` terrain mismatches vs source).
- **Cross-border seams (`OPT-05`):** **4/4 Imagery & Landcover seams passed bit-for-bit** (`byte_mismatches=0`, `mismatched_pixels=0`). Terrain seams showed `us-nc<->us-tn` (`84/486` `byte_mm`, `17.7 m` max, `0.136 m` mean) and `us-co<->us-ut` (`470/470` `byte_mm`, `17.5 m` max, `0.015 m` mean) — **verified 100% identical in un-clipped source packs (`0` repack regressions; pre-existing DEM mosaic delta)**.

#### D. Critical Pre-Wave Finding: Alaska Sub-State Overlap

Across all 56 packs after `halo_tiles=2`:
- Terrain dup-slot overlap: `24.14% -> 9.32%` (`29.92% -> 10.25%` shared-unique).
- Imagery dup-slot overlap: `23.26% -> 7.69%`; Landcover: `24.46% -> 7.75%`.
- **Root cause identified:** `us-ak-interior-west <-> us-ak-southcentral` alone shares **`1,166,126` `z15` tiles** (**88.01%** of all `1,325,034` pair-shared `z15` edges across all 56 packs) due to overlapping sub-state `REGIONS` polygons/bboxes.
- **Excluding that single Alaska pair**, 55-pack Terrain `z15` dup-slot overlap is **`1.12%`**, beating the **`<= 1.5%`** target.
- **Action taken (RESOLVED):** Disjoint sub-state clip partitions implemented in `terrazim/optimize/clip.py` (`0.0` pairwise overlap area across all 4 Alaska and both Texas regions, 100% territory preserved). See §4.5 below for exact verified post-fix savings.

### 4.5 Disjoint AK/TX Partition Fix, Additional Zero-Loss Optimizations & Complete Map + POI Corpus Estimate

#### A. Disjoint Alaska & Texas Partition Impact (All 168 Packs, Verified on Homelab Builder)

- **Pairwise overlap area:** `0.0` across all 6 `us-ak-*` pairs and `us-tx-east <-> us-tx-west` (100% territory retained inside `REGIONS` bboxes; `halo_tiles` restores seamless border tiles).
- **`us-ak-interior-west` Terrain alone:** `82.304 GB -> 55.538 GB` (**`-26.767 GB`** saved at `halo_tiles=2`; `1,711,366` clipped tiles!).
- **`us-tx-west` Terrain:** `11.726 GB -> 6.702 GB` (**`-5.024 GB`** saved at `halo_tiles=2`).

| Profile (168 Packs: Terrain + Imagery + Landcover) | Terrain Post (Overlap) | Imagery Post (Overlap) | Landcover Post (Overlap) | `.zim` Saved | `.zim.idx` Saved | Total `.zim + .idx` Post |
| :--- | :--- | :--- | :--- | ---: | ---: | ---: |
| **Baseline (Unclipped)** | `521.687 GB` (`24.14%`) | `30.241 GB` (`23.26%`) | `18.467 GB` (`24.46%`) | `0.000 GB` | `0.000 GB` | **`571.581 GB`** |
| **Option 1 (`halo_tiles=2`, AK/TX Fixed)** *(Recommended)* | **`378.328 GB` (`1.26%`)** | **`21.792 GB` (`4.10%`)** | **`8.785 GB` (`4.15%`)** | **`161.490 GB`** | **`0.345 GB`** | **`409.746 GB`** |
| **Option 1 (`halo_tiles=1`, AK/TX Fixed)** | `374.861 GB` (`0.84%`) | `21.357 GB` (`2.86%`) | `8.647 GB` (`2.90%`) | `165.530 GB` | `0.356 GB` | `405.694 GB` |

#### B. Additional Strictly Zero-Loss Optimization Benchmarks (`0.0 m` / `0` px Mismatch)

| Optimization | Measured Result | Verdict |
| :--- | :--- | :--- |
| **`png_indexed4_oxipng_max` (`level=6`) vs `level=4`** | `0.00%` extra bytes saved on `us-nc` (`400` tiles), `15%` slower (`84.97 ms` vs `73.57 ms`) | Keep **`level=4`** default |
| **Adaptive 64-tile Terrain pre-probe (`min_codec_gain_pct=1.0`)** | `2.5–3.2 s`/pack; skips `us-co` (`0.04%`), keeps `us-nc` (`3.06%`), `us-tn` (`3.18%`), `us-ut` (`2.98%`) | **Keep** when using Option 2 |
| **`webp_lossless_m5_q95` on Terrain** | `us-nc` `4.13%`, `us-tn` `3.59%`, `us-co` `0.42%`, `us-ut` `3.33%` (approx. `~2×` slower than `m4_q90`) | Optional only |
| **MarineZIM `exact_dedup=True` (`> 640 B` BLAKE2b redirects)** | **`marinezim_us_se_fl_keys_20261214.zim`: `126,723` dup tiles = `101.56 MB` (`15.4%` of archive!)**; S-102 UHD: `0` dups | **Adopt in Phase 4** (est. `~1.5–4.5 GB` across 18 regional packs) |
| **MarineZIM WebP bathy `m5_q95` vs `m4_q90`** | `m4_q90`: `0.08–0.10%` (skip); **`m5_q95`: `2.01–3.01%`** strictly lossless (`0.0 m` err) | Optional (`~0.8–1.2 GB` across bathy) |
| **Streets (`osm-united-states-2026-11-05.zim`, `34.884 GB`)** | `2,000/2,000` sampled clusters already Zstd (`comp=5`) | Untouched (already optimal) |

#### C. Complete Estimated Total Size — All Map ZIMs + POI / Trail / Boundary / Ham Data (Decimal GB)

| Category | Current Live Size | After Zero-Loss (`halo=2`) | After Zero-Loss (`halo=1` + Opt-2 + Marine `m5`) |
| :--- | ---: | ---: | ---: |
| **Terrain (`56` `terrazim_*`, incl. `.idx`)** | `522.607 GB` | **`378.989 GB`** | `~366.5–369.5 GB` |
| **Imagery (`56` `nosignal_imagery_*`, incl. `.idx`)** | `30.381 GB` | **`21.883 GB`** | `21.445 GB` |
| **Landcover (`56` `nosignal_landcover_*`, incl. `.idx`)** | `18.593 GB` | **`8.875 GB`** | `8.735 GB` |
| **Streets (`1` `osm-united-states-2026-11-05.zim`)** | `34.884 GB` | `34.884 GB` | `34.884 GB` |
| **MarineZIM Regional (`18` -> 3-pack split + clip + `exact_dedup`)** | `31.408 GB` | `~23.0–26.0 GB` | `~22.5–25.5 GB` |
| **MarineZIM US S-102 UHD (`10`, incl. `.idx`)** | `17.128 GB` | `17.128 GB` | `~16.6–16.8 GB` |
| **World Basemap + UI Viewers (`openmapzim_*`, `nosignal_ui_*`)** | `0.013 GB` | `0.015 GB` | `0.015 GB` |
| **Subtotal — Currently Live Map Corpus** | **`655.013 GB`** | **`~484.8–487.8 GB`** | **`~470.7–476.9 GB`** |
| **+ Planned Stage 1B NA POI / Trails / Boundaries / Ham** *(see `UPDATE_PIPELINE_PLAN.md`)* | *(not yet live)* | **`~26.0–28.5 GB`** *(+ `< 0.5 GB` `.idx`)* | `~26.0–28.5 GB` |
| ↳ Permissive POIs + Gazetteer + Emergency (`nosignal_pois_core_*`) | — | `~5.0–7.0 GB` | `~5.0–7.0 GB` |
| ↳ OSM Backcountry POIs + Trails (`nosignal_pois_osm_*`, `trails_osm_*`) | — | `~15.0 GB` | `~15.0 GB` |
| ↳ Federal Trails (`nosignal_trails_fed_*`) | — | `~1.5–2.0 GB` | `~1.5–2.0 GB` |
| ↳ Public Lands & Boundaries (`nosignal_lands_*`) | — | `~4.0 GB` | `~4.0 GB` |
| ↳ HamZIM Weekly (`ham_*_na.zim`) | — | `~0.5 GB` | `~0.5 GB` |
| **TOTAL — All Map + POI / Trails / Boundaries / Ham** | `655.013 GB` *(live only)* | **`~510.8–516.3 GB`** | **`~496.7–505.4 GB`** |
| *+ Non-Map Knowledge ZIMs (Wikipedia, Field Manual, iFixit, Wikivoyage)* | *`156.415 GB`* | *`156.415 GB`* | *`156.415 GB`* |
| **FULL FLEET TOTAL (Map + POI/Trails/Lands/Ham + Knowledge)** | **`811.429 GB`** *(no POIs)* | **`~667.2–672.7 GB`** | **`~653.1–661.8 GB`** |

---

## 5. Risk Register

| ID | Risk | Severity | Likelihood | Mitigation | Detection Gate |
| :--- | :--- | :---: | :---: | :--- | :--- |
| **R1** | **Dropped interior tile or border seam gap** due to polygon CRS mismatch or overly tight clip | High | Medium | Require `halo_tiles=2` default, normalize polygons to `EPSG:4326`, test concave/coastal/international borders (`us-nc`/`us-tn`, `us-co`/`us-ut`, `us-ca`/`us-nv`, `us-wa`/`ca-bc`). | `OPT-03`, `OPT-04`, `OPT-05` |
| **R2** | **Dangling `TileAliaser` redirect** when canonical tile is clipped out while an alias tile is kept | High | Medium | `repack_zim_polygon_clip()` promotes the first kept alias tile to canonical and re-targets remaining kept aliases. Verify `Archive.check()` and read every redirected entry via `.zim.idx`. | `OPT-06`, `OPT-16`, `OPT-17` |
| **R3** | **Corrupted Terrain-RGB elevation or Landcover class index** during lossless codec re-encoding | Critical | Low | `verify_exact=True` default checks `max_abs_error_m == 0.0` (Terrain) and `mismatched_pixels == 0` (Landcover); enforce identity grayscale palette `(c,c,c)` for `c=0..15` on 4-bit indexed PNG so `decodeGrayscaleTile` reads Red channel `rgba[p]` identically across browsers. Size guard keeps original bytes if candidate >= original. | `OPT-08`, `OPT-10`, `OPT-11` |
| **R4** | **Accidental lossy quantization of LiDAR tiles** in Phase 3 | Critical | Low | `--quantize-non-lidar-z15-m` defaults to `None` (`enabled=False`); raises `ValueError` immediately if boolean `lidar_mask` is absent or shape mismatches; explicit user sign-off required before running Phase 3. | `OPT-13`, `OPT-14`, `OPT-15` |
| **R5** | **Stale `.zim.idx` filename/offset mismatch** breaking HTTP `206` slicing or ATAK export | High | Medium | Always rebuild `.zim.idx` after repack via `build_zim_spatial_index()`; verify `"zim_filename"` equals archive basename and test real HTTP `206 Range` byte-slice reads. | `OPT-17`, `OPT-18` |
| **R6** | **Mid-download `HTTP 404` or partial cutover** during Phase 5 NAS/R2/catalog swap | High | Medium | Keep immutable new filenames + `supersedes` pointers; publish `.idx` before `.zim`; verify 3-way BLAKE3 parity and Iroh `complete == true` **before** flipping `v1/catalog.json`; retain `v(N-1)` packs through drain window. | `OPT-22`, `OPT-23`, `OPT-24` |
| **R7** | **Catalog anti-rollback lock** if someone decrements `catalog_seq` during rollback | High | Low | Never decrement `catalog_seq`. Rollback always signs a **new** catalog with `catalog_seq + 1` pointing back to retained `v(N-1)` pack IDs and BLAKE3 roots. | `OPT-24` |
| **R8** | **Imagery coarse zoom (`z0–z7`) blank tiles** when `openmapzim_world_base.zim` is missing | Medium | Low | Verify `openmapzim_world_base.zim` fallback in viewer integration check; document world-base dependency in `nosignal.catalog.v1`. | `OPT-12`, `OPT-19` |
| **R9** | **MarineZIM S-102 UHD regression or broken `MarineWorkerBridge` cross-ZIM fetch** | Medium | Low | Keep US S-102 UHD overlap check `<= 1.5%`; verify split-mode `nosignal_ui_marine.zim < 2 MB` and same-origin catalog discovery; keep `--pack-mode monolithic` available for Kiwix iOS. | `OPT-20`, `OPT-21` |
| **R10** | **Scratch exhaustion on root `/` or stalled WebP effort setting** | Medium | Low | Bind-mount staging exclusively to NVMe (`/out`) and fast scratch (`/tmp/nosignal_scratch`); calibrate `m4_q90` vs `m6_q100` in Phase 0 before launching full wave. | `OPT-01` |
| **R11** | **Public-release hygiene leak** (private IPs, usernames, absolute user-home paths, tokens) | Medium | Low | Automated grep gate on all specs, code, reports, and committed logs. | `OPT-25` |
| **R12** | **Alaska sub-state polygon overlap** (`us-ak-interior-west <-> us-ak-southcentral` shared `1,166,126` `z15` tiles / `88.01%` of all 56-pack `z15` shared edges) | High | **Resolved** | Disjoint sub-state partitions implemented in `terrazim/optimize/clip.py` (`0.0` pairwise overlap area across all 4 AK and 2 TX sub-state regions, 100% territory retained); 56-pack Terrain `z15` residual overlap dropped to **`1.26%`** (`halo_tiles=2`) / **`0.84%`** (`halo_tiles=1`). | `OPT-04` |

---

## 6. Non-Goals & Explicit Out-of-Scope Items

1. **No container migration:** Do not convert `.zim + .zim.idx` to PMTiles, MBTiles, or COG-only archives.
2. **No modification of non-map Knowledge or Viewer archives:** The 5 Knowledge ZIMs (**156.415 GB**), `streetzim_*` (**34.884 GB**), `openmapzim_world_base.zim` (**0.012 GB**), and 2 UI Viewer ZIMs (**0.001 GB**) are untouched.
3. **No DEM re-downloads or re-rendering** during Phases 0–2 (purely zero-rerender repacks of existing tile blobs).
4. **No unapproved lossy quantization:** Phase 3 stays disabled (`--quantize-non-lidar-z15-m None`) unless Decision #2 Option B is explicitly approved.
5. **No edits to `terrazim/regions.py` bbox definitions:** Clipping happens downstream during repack; bounding-box metadata remains intact for coarse lookup.
6. **No deletion of `v(N-1)` archives during cutover:** Superseded archives remain intact until post-cutover soak and rollback drill complete.
7. **No production mutations during Phase 0–4:** Only Phase 5 promotes files to Primary Seeder NAS, Replica NAS, Cloudflare R2, Iroh seeders, or live `v1/catalog.json`.
8. **No changes to legacy `rf_clutter_*` aliases or ATAK Android plugin binaries:** Existing class IDs `0..8`, `.png` extension (with `png_indexed4_oxipng`), and `.zim.idx` format remain 100% backwards-compatible.

---

## 7. Atomic Rollback Plan

All promotions use **blue/green immutable artifacts** so rollback completes in **minutes** with zero data loss and zero anti-rollback violations.

### 7.1 Staging & Blue/Green Layout

- **Staging directory (Homelab Builder):** `/out/optimize-stage/<release-tag>/` (isolated from live NAS exports).
- **Atomic file writes:** Every pack writes `<dst>.zim.tmp` and `<dst>.zim.idx.tmp`; `os.replace()` swaps `.idx.tmp -> .idx` first and `.tmp -> .zim` second. Any exception cleans up `.tmp` files and leaves no partial artifacts.
- **Immutable pack naming (blue/green):** Optimized packs use distinct versioned/tagged filenames (e.g., `terrazim_<region>_<new-tag>.zim` + `.zim.idx`), never overwriting live `v(N-1)` files in place on Primary Seeder NAS, Replica NAS, or Cloudflare R2.
- **Publication order:**
  1. Upload `.zim.idx` sidecars first, then `.zim` and `.outboard` files to R2 (`nosignalmesh-seed-private`, versioned multi-prefix) and both NAS nodes via `scripts/sync_drive_to_nas_and_r2.sh`.
  2. Confirm **3-way BLAKE3 parity** across Primary Seeder NAS, Replica NAS, and Cloudflare R2 (`OPT-22`).
  3. Run Iroh `import-dir` on both seeders and verify `complete == true` + expected blob counts (`OPT-23`).
  4. Sign and atomically swap `v1/catalog.json` (`nosignal.catalog.v1`) with `catalog_seq = N + 1` and `"supersedes": "<previous-pack-id>"` (`OPT-24`).

### 7.2 Trigger Conditions for Rollback

Execute rollback immediately if any of the following occurs during Phase 5 or the post-cutover soak window:
- Any BLAKE3 mismatch across Primary Seeder NAS, Replica NAS, or Cloudflare R2.
- Either Iroh seeder reports `complete != true` or missing blobs.
- Viewer smoke check detects tile gaps, broken cross-border seams, blank Landcover/Terrain renders, or any `external_requests != []`.
- HTTP `206 Range` slicing or ATAK `.mbtiles` export fails on any sampled pack.
- Elevated `HTTP 404` rate from active clients on `bootstrap.nosignalmaps.com` or Seed-Gate endpoints.

### 7.3 Step-by-Step Rollback Procedure

1. **Revert catalog pointer monotonically (`catalog_seq = N + 2`):**
   - Generate a rollback `nosignal.catalog.v1` JSON referencing the retained `v(N-1)` pack `id`, `filename`, `blake3_root`, `idx_filename`, and `idx_blake3_root` (removing or superseding the faulty `v(N)` entry).
   - **Critical:** Strictly increment `catalog_seq` (`N + 2`, **never** decrement back to `N`) so pinned `nosignalmesh-node` clients accept the rollback without triggering `StaleCatalogSeq`.
   - Sign offline with the pinned Ed25519 Release Signing Key and atomically replace `v1/catalog.json`.
2. **Restore `.zim.idx` sidecars (if any local symlink/dir swap occurred):**
   - Restore retained `v(N-1)` `.zim.idx` sidecars **before** restoring any `.zim` alias/symlink so `slicer.py` and HTTP `206` readers never observe mismatched offsets.
   - Verify `"zim_filename"` and `"sha256"` inside each restored `.zim.idx` match its `v(N-1)` archive.
3. **Preserve Iroh availability:**
   - Because `v(N-1)` blobs remain registered on both Iroh seeders throughout the drain window, existing mesh peers immediately resume swarming `v(N-1)` roots with zero re-import delay.
4. **Quarantine & diagnose:**
   - Move faulty `v(N)` artifacts out of active catalog references into quarantine on Homelab Builder staging (keep logs + `nosignal.optimize-report.v1` for root-cause analysis). Do not delete `v(N-1)` until a replacement wave passes full `OPT-01`–`OPT-25` verification and soak.
5. **Phase 5 Rollback Drill (`OPT-24`):**
   - Before declaring Phase 5 complete, rehearse steps 1–3 on a single non-critical pilot region (or staging catalog endpoint) verifying that `catalog_seq` increments monotonically, `v(N-1)` `.zim.idx` + HTTP `206` reads succeed, and re-promotion to `v(N)` completes cleanly.

### 7.4 Post-Drain Cleanup Policy

Only after **7 days** of clean production soak (zero `OPT-22`–`OPT-24` regressions, confirmed Iroh peer migration, zero `HTTP 404` spikes on `v(N-1)` keys):
- Archive or prune superseded `v(N-1)` packs from Cloudflare R2 and Replica/Primary NAS to reclaim the full **~180–205 GB** (or **~240–300 GB** if Phase 3 was approved).
- Keep the final signed `catalog.json`, `nosignal.optimize-benchmark.v1`, wave `nosignal.optimize-report.v1` summaries, and BLAKE3 manifests as the permanent audit trail.
