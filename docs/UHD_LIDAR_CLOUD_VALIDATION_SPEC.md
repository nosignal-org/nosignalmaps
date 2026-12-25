# NoSignalMaps UHD 1m LiDAR Cloud Build — Validation Spec (`Gate 0`–`Gate 4`)

> **Companion Documents:** [`UHD_LIDAR_CLOUD_SPEC.md`](UHD_LIDAR_CLOUD_SPEC.md) · [`UHD_LIDAR_CLOUD_PLAN.md`](UHD_LIDAR_CLOUD_PLAN.md) · [`UHD_LIDAR_USER_AND_APP_GUIDE.md`](UHD_LIDAR_USER_AND_APP_GUIDE.md) · [`CORPUS_OPTIMIZATION_VALIDATION_SPEC.md`](CORPUS_OPTIMIZATION_VALIDATION_SPEC.md)
> **Status:** Canonical 5-Gate Validation Contract (Pre-flight → Build → Preemption → Fleet Efficiency → Multi-Endpoint Cutover)
> **Scope:** Quantified pass/fail thresholds, runnable CLI commands, automated TDD coverage (`tests/test_uhd_lidar_cloud_tdd.py`), and evidence artifacts for the **27 staged USGS 3DEP 1m bare-earth LiDAR UHD add-on packs** (`nosignal_terrain_uhd_<id>.zim`, `z16`–`z17`) plus the **1 deferred Alaska raw-LPC site** (`ak_chugach_juneau`).

---

## 1. Execution Commands & Test Suites

| Suite | Working Directory | Command | Gate Coverage |
| :--- | :--- | :--- | :--- |
| **UHD 1m LiDAR Cloud TDD Suite** | `<terrazim-repo-root>` | `.venv/bin/pytest -v tests/test_uhd_lidar_cloud_tdd.py` | `Gate 0`, `Gate 1`, `Gate 2`, `Gate 4` |
| **Terrain-RGB & Halo Continuity** | `<terrazim-repo-root>` | `.venv/bin/pytest -v tests/test_terrain_rgb.py` | `Gate 1` |
| **Region Registry & TNM Discovery** | `<terrazim-repo-root>` | `.venv/bin/pytest -v tests/test_region_dem.py` | `Gate 0` |
| **GCP Spot Fleet Dry-Run & Scripts** | `<terrazim-repo-root>` | `.venv/bin/pytest -v tests/test_multi_region_ops.py` | `Gate 0`, `Gate 2` |
| **Public-Release Hygiene Gate** | `<terrazim-repo-root>` | `.venv/bin/pytest -q tests/test_public_repo_hygiene.py` | All Gates |
| **Viewer Typecheck & Air-Gap Build** | `viewer` | `npm run typecheck && npm run build` | `Gate 4` |

---

## 2. Verified 28-Site Coverage & Sizing Baseline (`uhd_lidar_coverage_audit.json`)

All Gate 0–4 pack assertions are pinned to the verified USGS TNM staged-product audit (`elapsed_s: 55.2`):

| Cohort | Sites | Staged 1m Coverage (`km²`) | Effective Slope-Kept (`km²`) | `z16` Tiles | `z17` Tiles | `z16`-Only (`m1` / `m6` GB) | Recommended Hybrid (`m1` / `m6` GB) | Full `z16+z17` (`m1` / `m6` GB) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Original 10 Targets** | 10 | `196,706.7` | `139,925.5` | `645,925` | `2,583,707` | `11.21` / `9.87` | `19.85` / `17.47` | `43.93` / `38.66` |
| **Additional 18 Audited** *(17 staged + AK deferred)* | 18 | `197,704.3` | `149,388.2` | `702,064` | `2,808,255` | `12.15` / `10.70` | `28.37` / `24.97` | `47.63` / `41.91` |
| **All 27 Staged UHD Packs** *(audit `all_28` total)* | **27** *(+1 AK def.)* | **`394,411.0`** | **`289,313.7`** | **`1,347,989`** | **`5,391,962`** | **`23.36` / `20.57`** | **`48.22` / `42.44`** | **`91.56` / `80.57`** |

> [!NOTE]
> The 27 staged sites reference `235` site-project entries (`205` unique USGS 3DEP 1m LiDAR projects) and `8,904` staged GeoTIFF entries. Across the 27 staged packs, **12** are tiered `z16` and **15** are tiered `z16+z17`. Alaska (`ak_chugach_juneau`) has **`0.0 km²` (`0.0%`) staged 1m DEM** and **`0` TNM GeoTIFFs**, with **`8,330` raw LPC point-cloud tiles deferred** to a future PDAL pipeline phase.

### 2.1 Canonical 28-Site Registry Table

| # | Canonical Pack Filename (`nosignal_terrain_uhd_<id>.zim`) | Group | BBox(es) `[W, S, E, N]` | Cov (`km²` / `%`) | Tier | `z16` Tiles | `z17` Tiles | Rec `m6` GB | Rec `m1` GB | Parent Base Pack(s) |
| ---: | :--- | :--- | :--- | ---: | :--- | ---: | ---: | ---: | ---: | :--- |
| 1 | `nosignal_terrain_uhd_hi_all.zim` | Original Targets | `[-160.3, 18.85, -154.75, 22.3]` | `14,091.4` (`84.7%`) | `z16+z17` | `30,956` | `123,826` | `2.062` | `2.343` | `us-hi` |
| 2 | `nosignal_terrain_uhd_smokies_pisgah.zim` | Original Targets | `[-84.1, 35.1, -82.1, 36.15]` | `21,088.8` (`99.9%`) | `z16+z17` | `64,019` | `256,075` | `3.973` | `4.514` | `us-nc`, `us-sc`, `us-tn` |
| 3 | `nosignal_terrain_uhd_ozarks_ouachitas.zim` | Original Targets | `[-94.6, 34.3, -91.8, 36.7]` | `67,512.8` (`99.8%`) | `z16` | `163,447` | `653,789` | `2.591` | `2.944` | `us-ar`, `us-mo`, `us-ok`, `us-tx-east` |
| 4 | `nosignal_terrain_uhd_pnw_cascades_olympics.zim` | Original Targets | `[-124.75, 47.4, -123.0, 48.2]`; `[-122.4, 45.8, -120.2, 49.0]` | `48,835.1` (`69.0%`) | `z16` | `224,042` | `896,168` | `3.232` | `3.672` | `us-wa`, `us-or` |
| 5 | `nosignal_terrain_uhd_rockies_front_range.zim` | Original Targets | `[-105.9, 39.5, -105.15, 40.55]` | `7,463.8` (`100.0%`) | `z16` | `27,231` | `108,926` | `0.419` | `0.476` | `us-co` |
| 6 | `nosignal_terrain_uhd_rockies_tetons_yellowstone.zim` | Original Targets | `[-111.1, 43.35, -110.0, 44.65]` | `12,749.6` (`100.0%`) | `z16` | `51,397` | `205,588` | `0.766` | `0.870` | `us-wy`, `us-id`, `us-mt` |
| 7 | `nosignal_terrain_uhd_rockies_wasatch.zim` | Original Targets | `[-111.95, 40.25, -111.3, 41.05]` | `4,737.5` (`97.0%`) | `z16` | `16,507` | `66,029` | `0.253` | `0.287` | `us-ut` |
| 8 | `nosignal_terrain_uhd_ca_yosemite.zim` | Original Targets | `[-119.9, 37.5, -119.2, 38.18]` | `4,650.5` (`100.0%`) | `z16+z17` | `17,548` | `70,194` | `1.073` | `1.220` | `us-ca`, `us-nv` |
| 9 | `nosignal_terrain_uhd_ut_zion_bryce.zim` | Original Targets | `[-113.2, 37.1, -112.05, 37.75]` | `7,340.5` (`100.0%`) | `z16+z17` | `24,901` | `99,605` | `1.527` | `1.736` | `us-ut` |
| 10 | `nosignal_terrain_uhd_ut_moab_canyonlands.zim` | Original Targets | `[-110.15, 38.05, -109.15, 38.9]` | `8,236.7` (`100.0%`) | `z16+z17` | `25,877` | `103,507` | `1.576` | `1.791` | `us-ut` |
| 11 | `nosignal_terrain_uhd_nh_white_mtns.zim` | East & Midwest Canopy | `[-71.85, 43.85, -70.95, 44.55]` | `5,594.6` (`100.0%`) | `z16+z17` | `22,706` | `90,825` | `1.323` | `1.504` | `us-nh-vt-me` |
| 12 | `nosignal_terrain_uhd_me_katahdin_acadia.zim` | East & Midwest Canopy | `[-69.25, 45.75, -68.7, 46.2]`; `[-68.45, 44.2, -68.1, 44.48]` | `2,827.9` (`94.3%`) | `z16+z17` | `10,342` | `41,369` | `0.598` | `0.679` | `us-nh-vt-me` |
| 13 | `nosignal_terrain_uhd_wv_nrg_monongahela.zim` | East & Midwest Canopy | `[-81.2, 37.7, -79.2, 39.15]` | `28,097.0` (`100.0%`) | `z16+z17` | `97,929` | `391,716` | `5.966` | `6.780` | `us-wv`, `us-va`, `us-md-de-dc`, `us-oh` |
| 14 | `nosignal_terrain_uhd_ny_adk_catskills.zim` | East & Midwest Canopy | `[-74.45, 43.95, -73.6, 44.45]`; `[-74.65, 41.9, -74.0, 42.35]` | `6,459.7` (`100.0%`) | `z16` | `24,352` | `97,409` | `0.365` | `0.415` | `us-ny` |
| 15 | `nosignal_terrain_uhd_ky_tn_rrg_bsf.zim` | East & Midwest Canopy | `[-83.8, 37.65, -83.45, 37.9]`; `[-84.9, 36.25, -84.4, 36.75]` | `3,332.3` (`99.7%`) | `z16+z17` | `10,518` | `42,071` | `0.646` | `0.734` | `us-ky`, `us-tn`, `us-va` |
| 16 | `nosignal_terrain_uhd_va_shenandoah.zim` | East & Midwest Canopy | `[-79.6, 37.5, -78.05, 38.95]` | `21,837.9` (`100.0%`) | `z16` | `68,135` | `272,538` | `1.061` | `1.205` | `us-va`, `us-wv`, `us-md-de-dc` |
| 17 | `nosignal_terrain_uhd_midwest_driftless_up.zim` | East & Midwest Canopy | `[-91.65, 42.9, -90.4, 44.1]`; `[-90.05, 46.65, -89.5, 46.88]`; `[-86.7, 46.38, -86.0, 46.68]` | `15,968.1` (`97.7%`) | `z16` | `52,341` | `209,362` | `0.769` | `0.874` | `us-wi`, `us-ia`, `us-mn`, `us-mi` |
| 18 | `nosignal_terrain_uhd_az_grand_canyon_sedona.zim` | Canyons & Overland | `[-112.7, 35.95, -111.75, 36.45]`; `[-112.0, 34.7, -111.6, 35.05]` | `5,892.3` (`95.7%`) | `z16+z17` | `19,038` | `76,153` | `1.182` | `1.343` | `us-az` |
| 19 | `nosignal_terrain_uhd_ut_escalante_swell.zim` | Canyons & Overland | `[-111.8, 37.2, -110.4, 39.2]` | `27,222.7` (`100.0%`) | `z16` | `84,877` | `339,507` | `1.322` | `1.502` | `us-ut` |
| 20 | `nosignal_terrain_uhd_co_san_juans.zim` | Canyons & Overland | `[-108.15, 37.55, -107.15, 38.2]` | `6,347.5` (`100.0%`) | `z16+z17` | `24,523` | `98,092` | `1.500` | `1.704` | `us-co` |
| 21 | `nosignal_terrain_uhd_tx_big_bend_guadalupe.zim` | Canyons & Overland | `[-103.85, 29.05, -102.85, 29.65]`; `[-105.05, 31.75, -104.65, 32.05]` | `7,295.4` (`94.5%`) | `z16+z17` | `18,441` | `73,765` | `1.177` | `1.338` | `us-tx-west`, `us-nm` |
| 22 | `nosignal_terrain_uhd_sd_black_hills_badlands.zim` | Canyons & Overland | `[-104.1, 43.45, -101.85, 44.5]` | `21,041.2` (`99.9%`) | `z16+z17` | `70,626` | `282,502` | `4.124` | `4.686` | `us-sd`, `us-wy`, `us-mt` |
| 23 | `nosignal_terrain_uhd_ca_sierra_core.zim` | West Alpine & Coastal | `[-120.45, 38.75, -119.85, 39.35]`; `[-119.0, 36.35, -118.1, 37.35]` | `12,367.2` (`100.0%`) | `z16` | `45,211` | `180,845` | `0.705` | `0.801` | `us-ca`, `us-nv` |
| 24 | `nosignal_terrain_uhd_or_gorge_hood_crater.zim` | West Alpine & Coastal | `[-122.4, 45.2, -121.4, 45.75]`; `[-122.3, 42.8, -121.65, 44.3]` | `7,569.4` (`55.9%`) | `z16+z17` | `31,048` | `124,192` | `1.805` | `2.051` | `us-or`, `us-wa` |
| 25 | `nosignal_terrain_uhd_ca_big_sur_lost_coast.zim` | West Alpine & Coastal | `[-121.95, 35.8, -121.3, 36.45]`; `[-124.4, 39.95, -123.95, 40.4]` | `3,609.1` (`58.8%`) | `z16+z17` | `13,734` | `54,937` | `0.838` | `0.953` | `us-ca` |
| 26 | `nosignal_terrain_uhd_id_sawtooth_hells.zim` | West Alpine & Coastal | `[-115.25, 43.8, -114.6, 44.35]`; `[-117.1, 44.85, -116.4, 45.95]` | `9,880.5` (`100.0%`) | `z16` | `46,087` | `184,348` | `0.682` | `0.775` | `us-id`, `us-or`, `us-wa` |
| 27 | `nosignal_terrain_uhd_mt_glacier_beartooth.zim` | West Alpine & Coastal | `[-114.48, 48.23, -113.24, 49.0]`; `[-110.15, 44.75, -109.1, 45.35]` | `12,361.5` (`92.6%`) | `z16` | `62,156` | `248,624` | `0.903` | `1.026` | `us-mt`, `us-wy`, `us-id` |
| 28 | `ak_chugach_juneau` *(DEFERRED)* | West Alpine & Coastal | `[-150.3, 60.5, -148.5, 61.9]`; `[-135.0, 58.15, -134.0, 58.65]` | `0.0` (`0.0%`) | `z16+z17` | `0` | `0` | `0.000` | `0.000` | `us-ak-southcentral`, `us-ak-southeast` *(8,330 raw LPC deferred)* |

> [!WARNING]
> **Hawaii Coverage Denominator:** `hi_all` spans `221,096.1 km²` raw bbox (mostly ocean); coverage (`84.7%`, `14,091.4 km²`) is measured against **`16,635.0 km²` land area**. Per-island TNM staged counts: **Oahu** `83.3%` (`1,286.7 km²`, 28 TIFFs), **Kauai** `92.3%` (`1,321.4 km²`, 24 TIFFs), **Maui** `75.6%` (`1,423.1 km²`, 55 TIFFs), **Big Island** `100.0%` (`10,433.0 km²`, 226 TIFFs), **Molokai + Lanai** `100.0%` (`1,039.0 km²`, 26 TIFFs).

---

## 3. 5-Gate Validation Matrix (`Gate 0`–`Gate 4`)

### Overview Matrix

| Gate | Stage | Hard Pass Thresholds | Blocking? | Primary Evidence |
| :--- | :--- | :--- | :---: | :--- |
| **`Gate 0`** | Pre-flight, 1m Coverage & Quota | `27/27` staged packs valid, `ak_chugach_juneau` deferred (`0` TIFFs / `8,330` LPC), `0` non-1m fallback sources, `0` cloud API calls on `--dry-run`, live Spot quota >= wave plan, `rclone` write probe OK, `sync_drive_to_nas_and_r2.sh` `--layer terrain-uhd` / `--r2-prefix` verified | YES | `gate0_preflight.json`, `pytest` log |
| **`Gate 1`** | Pixel Lossless & Container Integrity | `max_abs_error_m == 0.0`, `mismatched_pixels == 0`, WebP `m6 q100` bytes `<= m1 q50`, `selective_lidar_slope_deg=8.0` omits flat tiles & retains steep tiles, `0` nodata/upsampled pixels in `z16–z17`, `Archive.check() is True`, `.zim.idx` tile count & offset parity `100%` | YES | `gate1_pixel_and_idx_report.json` |
| **`Gate 2`** | Preemption Resume & Determinism | Corrupt `.tmp` ignored & purged, verified chunks skipped (`0` redundant work), interrupted/corrupt chunk recomputed, merged tile set & per-tile BLAKE3 digests **100% bit-identical** to uninterrupted baseline | YES | `gate2_preemption_determinism.json` |
| **`Gate 3`** | Cloud Runtime & Cost Efficiency | Sustained CPU utilization **`>= 85%`**, peak memory watermark **`< 85%`**, **`oom_kill == 0`**, scratch NVMe free headroom **`>= 20%`**, Spot self-delete leaves **`0`** surviving `terrazim-build-*` VMs | YES | `gate3_telemetry_summary.json`, VM audit log |
| **`Gate 4`** | 4-Way Parity, Transport & Live Viewer | **4-way BLAKE3 parity** (Drive / Primary Seeder NAS / Replica NAS / R2) **`0` mismatches**, HTTP `206` `.zim.idx` range slicing **`0` mismatched bytes**, Iroh `complete == true` & matching blob counts on both seeders, `nosignal.catalog.v1` schema valid, viewer `z15 -> z16 -> z17` overlay & fallback verified, `external_requests == []` | YES | `gate4_4way_blake3.csv`, `gate4_range_parity.json`, Playwright report |

---

### Gate 0 — Pre-flight, 1m-Only Coverage & Quota Check

* **Goal:** Prove registry completeness, strict 1m-only source policy, zero accidental billable cloud launches, and sufficient GCP quota & remote staging permissions before provisioning Spot VMs.
* **Pass / Fail Thresholds:**
  1. Exactly **27 staged packs** loaded from `uhd_lidar_coverage_audit.json` with unique `nosignal_terrain_uhd_<id>.zim` slugs, valid `(w < e, s < n)` WGS-84 bboxes, `min_zoom >= 16`, `max_zoom <= 17`, `cov_km2 > 0`, and non-empty parent base-state mapping present in `terrazim.regions.REGIONS`.
  2. `ak_chugach_juneau` explicitly flagged deferred: `cov_km2 == 0.0`, `tnm_total_tiffs == 0`, `lpc_tiles == 8330`, **excluded** from staged 1m build queue.
  3. Audit totals match exactly: `original_10` (`17.47 GB` rec `m6`), `additional_18` (`24.97 GB` rec `m6`), `all_28` (`42.44 GB` rec `m6`, `20.57 GB` `z16`-only `m6`, `80.57 GB` full `z16+z17` `m6`).
  4. **1m-only source guard:** Rejects any `cop30`, `GLO-30`, `usgs10m`, `NED`, or `1/3 arc-second` URL for `z16`–`z17` tiles (`ValueError` / non-zero exit). Accepts strictly USGS 3DEP 1m LiDAR GeoTIFFs.
  5. **Cost guardrail:** `scripts/gcp_fleet_build.sh` exits `0` on `--dry-run` with zero `gcloud` calls and exits non-zero on live invocation without `--confirm-billable`.
  6. **Pre-launch script check:** `scripts/sync_drive_to_nas_and_r2.sh` passes `bash -n`, supports `--r2-prefix packs/maps/terrain-uhd/<YYYY-MM>` (and planned `--layer terrain-uhd` extension prior to Gate 4 automated runs), enforces `.idx`-before-`.zim` publish ordering, and reads R2 credentials strictly from environment variables.
  7. **Live quota & staging probe:** Target GCP regions have sufficient Spot vCPU quota for planned `--max-parallel`, and `rclone lsd` verifies write access to Google Drive staging and R2 bucket `nosignalmesh-seed-private`.
* **Runnable CLI Commands:**
  ```bash
  # 1. Automated Gate 0 TDD checks (registry, 1m guard, script contracts)
  .venv/bin/pytest -v tests/test_uhd_lidar_cloud_tdd.py -k "registry or source_guard or script_contract"

  # 2. Existing region discovery & fleet dry-run suites
  .venv/bin/pytest -v tests/test_region_dem.py tests/test_multi_region_ops.py

  # 3. Verify live script syntax & cost guardrail
  bash -n scripts/gcp_fleet_build.sh && bash -n scripts/sync_drive_to_nas_and_r2.sh
  scripts/gcp_fleet_build.sh --dry-run --wave pilot --selective-lidar-slope-deg 8

  # 4. Pre-flight live quota & rclone staging check (run manually prior to launch)
  gcloud compute regions list --project="${GCP_PROJECT_ID}" \
    --format="table(name,quotas.filter(metric:CPUS).limit,quotas.filter(metric:CPUS).usage)"
  rclone lsd gdrive:TerraZIM/releases/
  ```
* **Evidence Artifact:** `gate0_preflight.json` (audit SHA-256, 27-pack queue digest, quota table snapshot, `rclone` probe exit code).

---

### Gate 1 — Pixel-Level Lossless Terrain-RGB, Slope Filter & `.zim.idx` Integrity

* **Goal:** Guarantee zero elevation loss on `z16`–`z17` Terrain-RGB WebP encoding, verify `selective_lidar_slope_deg=8.0` omits flat terrain while retaining relief, confirm zero upsampling/nodata bleed, and validate container + `.zim.idx` offset integrity.
* **Pass / Fail Thresholds:**
  1. **Lossless Terrain-RGB WebP `method=6, quality=100` roundtrip:**
     * `encode_terrain_rgb()` -> Pillow `WEBP(lossless=True, method=6, quality=100)` -> `decode_terrain_rgb()` achieves **`max_abs_error_m == 0.0`** (on `0.1 m`-step elevations across `-500.0 m .. 9000.0 m`) and **`mismatched_pixels == 0`** (exact RGB `uint8` equality).
     * Encoded byte size with `method=6, quality=100` is **`<=`** encoded byte size with baseline `method=1, quality=50` on realistic mountain DEM tiles (expected ~12% savings reflected in audit `m6` vs `m1` ratios: `42.44 GB` vs `48.22 GB`).
  2. **Selective slope filter (`selective_lidar_slope_deg=8.0`):**
     * `compute_buf_max_slope_deg(elev_buf, z, lat_deg)` returns `< 8.0` on flat plains (tile **omitted**, `skipped_flat += 1`) and `>= 8.0` on steep ridges/cliffs (tile **retained**).
  3. **Zero nodata / zero upsampling in `z16`–`z17`:**
     * Every emitted UHD tile has `0` NaN/Inf/nodata (`<= -9000 m`) pixels inside valid 1m LiDAR footprints and `0` fallback fills from 10m/30m sources.
  4. **Container & `.zim.idx` integrity:**
     * `libzim.reader.Archive(path).check() is True` (and `zimcheck` exits `0` when installed).
     * Companion `<pack>.zim.idx` (`schema == "terrazim.zim-idx.v1"`) has `zim_filename == pack.name`, `size_bytes == pack.stat().st_size`, `sha256 == sha256(pack)`, `tile_count` matching 100% of archive tile entries (including `TileAliaser` redirects), and `read_tile_by_zim_index()` byte-identical to `Archive.get_entry_by_path()` for 100% of sampled/all tiles.
     * **Zero `.pmtiles` emitted** (`--no-pmtiles` enforced).
* **Runnable CLI Commands:**
  ```bash
  # 1. Automated Gate 1 TDD & existing Terrain-RGB tests
  .venv/bin/pytest -v tests/test_uhd_lidar_cloud_tdd.py -k "webp_m6 or slope_filter or zim_idx"
  .venv/bin/pytest -v tests/test_terrain_rgb.py

  # 2. Validate built UHD pack Archive.check(), .zim.idx parity, and zero nodata sample
  .venv/bin/python -c "
  import io, json, numpy as np
  from pathlib import Path
  from PIL import Image
  from libzim.reader import Archive
  from terrazim.tiles.terrain_rgb import decode_terrain_rgb
  from terrazim.zim.zim_index import build_zim_spatial_index, read_tile_by_zim_index

  zim = Path('<pack_dir>/nosignal_terrain_uhd_ca_yosemite.zim')
  idx_path = Path(f'{zim}.idx')
  assert not list(zim.parent.glob('*.pmtiles')), 'Unexpected .pmtiles file'
  arc = Archive(str(zim))
  assert arc.check(), f'Archive.check() failed for {zim}'
  idx = json.loads(idx_path.read_text()) if idx_path.exists() else build_zim_spatial_index(zim, idx_path)
  assert idx['schema'] == 'terrazim.zim-idx.v1'
  assert idx['zim_filename'] == zim.name and idx['size_bytes'] == zim.stat().st_size
  checked = 0
  for tier, tmap in idx['tiers'].items():
      for key in list(tmap.keys())[:250]:
          z, x, y = map(int, key.split('/'))
          b_idx = read_tile_by_zim_index(zim, idx, tier, z, x, y)
          b_arc = bytes(arc.get_entry_by_path(f'tiles/{tier}/{z}/{x}/{y}.webp').get_item().content)
          assert b_idx == b_arc, f'Byte mismatch at {tier}/{key}'
          elev = decode_terrain_rgb(np.asarray(Image.open(io.BytesIO(b_idx)).convert('RGB')))
          assert np.all(np.isfinite(elev)) and np.all(elev > -9000.0), f'Nodata at {tier}/{key}'
          checked += 1
  print(f'GATE 1 PASS: {zim.name} checked={checked} tile_count={idx[\"tile_count\"]}')
  "
  ```
* **Evidence Artifact:** `gate1_pixel_and_idx_report.json` (per-pack `max_abs_error_m`, `mismatched_pixels`, `skipped_flat`, `tile_count`, `archive_check_ok`, `m6_vs_m1_ratio`).

---

### Gate 2 — Preemption Simulation, BLAKE3 Chunk Resume & Deterministic Output

* **Goal:** Prove that a GCP Spot 30-second preemption (`SIGTERM`) or partial/corrupted staging upload never corrupts the final archive and produces a **bit-identical** merged tile set upon resume.
* **Pass / Fail Thresholds:**
  1. **Chunk manifest integrity:** Every completed chunk emits `<chunk_id>.tar` + manifest recording both **64-hex `blake3`** and **64-hex `sha256`**, `tile_count`, and `size_bytes`, promoted atomically via `<name>.tmp` -> `os.replace()`.
  2. **Simulated SIGTERM / corrupt `.tmp` recovery:**
     * Injecting `SIGTERM` mid-chunk leaving `<chunk_id>.tar.tmp` + corrupting one completed chunk's bytes (or digest mismatch) causes resume to:
       * **Skip** all chunks whose `.blake3` + `.sha256` verify cleanly (`recomputed_chunks` excludes verified chunks).
       * **Discard** orphaned `.tmp` files.
       * **Recompute** only interrupted or hash-mismatched chunks.
  3. **Bit-identical determinism:** The final merged tile set (sorted `(tier, z, x, y)` keys + per-tile BLAKE3 digests + total bytes) from a preempted+resumed run is **100% identical** (`0` key diffs, `0` byte diffs) to a clean uninterrupted run.
  4. **Path-traversal guard:** Malicious checkpoint tar members (`../`, absolute paths, non-file symlinks) raise `ValueError`.
* **Runnable CLI Commands:**
  ```bash
  # 1. Automated Gate 2 preemption & BLAKE3 chunk resume TDD test
  .venv/bin/pytest -v tests/test_uhd_lidar_cloud_tdd.py -k "checkpoint or preemption"

  # 2. Existing chunked_builder checkpoint/resume + tar traversal test
  .venv/bin/pytest -v tests/test_multi_region_ops.py -k "checkpoint"

  # 3. Live Spot pilot preemption drill (send SIGTERM to Docker container mid-run, relaunch & diff)
  python3 -c "
  import blake3, json
  from pathlib import Path
  from libzim.reader import Archive

  def tile_digest_map(zim_path: Path) -> dict[str, str]:
      arc = Archive(str(zim_path))
      out = {}
      for i in range(arc.entry_count):
          e = arc._get_entry_by_id(i)
          if e.is_redirect or not e.path.startswith('tiles/'):
              continue
          out[e.path] = blake3.blake3(bytes(e.get_item().content)).hexdigest()
      return dict(sorted(out.items()))

  clean = tile_digest_map(Path('<drill>/clean/nosignal_terrain_uhd_rockies_wasatch.zim'))
  resumed = tile_digest_map(Path('<drill>/resumed/nosignal_terrain_uhd_rockies_wasatch.zim'))
  assert clean == resumed, f'Mismatch: {len(set(clean)^set(resumed))} path diffs'
  print(f'GATE 2 PASS: {len(clean)} tiles bit-identical (BLAKE3)')
  "
  ```
* **Evidence Artifact:** `gate2_preemption_determinism.json` (clean vs resumed chunk skip list, recomputed chunk IDs, root BLAKE3 comparison).

---

### Gate 3 — Cloud CPU Utilization, Memory Watermark & Zero OOMs

* **Goal:** Confirm Spot fleet nodes run compute-saturated without thrashing RAM, disk, or `/vsicurl/` connections, and leave `$0/hr` idle instances after completion.
* **Pass / Fail Thresholds:**
  1. **Sustained CPU utilization:** Mean busy CPU across the active `build_region` phase **`>= 85%`** (target `85%–95%` on high-CPU Spot families; exclude initial `apt_install`/`docker_build` and final `rclone` upload windows).
  2. **Peak memory watermark:** Peak `(MemTotal - MemAvailable) / MemTotal` strictly **`< 85%`**.
  3. **Zero OOM kills:** `/sys/fs/cgroup` `oom_kill == 0` and `dmesg | grep -ic "out of memory\|killed process" == 0`.
  4. **Local NVMe scratch headroom:** Peak disk utilization **`<= 80%`** (`>= 20%` free scratch at all times).
  5. **HTTP `/vsicurl/` & retry hygiene:** Zero unrecovered HTTP `429`/`5xx` build aborts; completed tile throughput meets wave plan budget (within `1.5×` of projected wall-clock minutes).
  6. **Zero orphaned Spot VMs:** Post-fleet audit confirms **`0`** surviving `terrazim-build-*` instances.
* **Runnable CLI Commands:**
  ```bash
  # 1. Summarize node telemetry CSV collected during Spot VM build_region stage
  #    (columns: ts_utc,cpu_busy_pct,mem_used_pct,disk_used_pct,oom_kills)
  python3 -c "
  import csv, statistics, sys
  rows = list(csv.DictReader(open('<telemetry_dir>/node_metrics.csv')))
  assert rows, 'Empty telemetry CSV'
  cpu_mean = statistics.fmean(float(r['cpu_busy_pct']) for r in rows)
  mem_peak = max(float(r['mem_used_pct']) for r in rows)
  disk_peak = max(float(r['disk_used_pct']) for r in rows)
  oom_sum = sum(int(r['oom_kills']) for r in rows)
  print(f'cpu_mean={cpu_mean:.1f}% mem_peak={mem_peak:.1f}% disk_peak={disk_peak:.1f}% oom_kills={oom_sum}')
  assert cpu_mean >= 85.0, f'CPU below 85%: {cpu_mean:.1f}%'
  assert mem_peak < 85.0, f'Memory >= 85%: {mem_peak:.1f}%'
  assert disk_peak <= 80.0, f'Disk > 80%: {disk_peak:.1f}%'
  assert oom_sum == 0, f'OOM kills detected: {oom_sum}'
  print('GATE 3 PASS')
  "

  # 2. Verify zero surviving Spot VMs
  SURV="$(gcloud compute instances list --project="${GCP_PROJECT_ID}" --filter="name~'^terrazim-build-'" --format="value(name,zone,status)")"
  test -z "${SURV}" && echo "VM AUDIT CLEAN: 0 surviving VMs" || { echo "ORPHANED VMS: ${SURV}"; exit 1; }
  ```
* **Evidence Artifact:** `gate3_telemetry_summary.json` (per-node mean CPU, peak RAM, peak NVMe, `oom_kills`, throughput tiles/sec) + VM cleanup audit output.

---

### Gate 4 — 4-Way BLAKE3 Parity, HTTP `206`, Iroh Import, Catalog & Live Viewer

* **Goal:** Verify end-to-end delivery parity across all 4 storage endpoints, byte-range serving from `.zim.idx`, Iroh blob completeness, `nosignal.catalog.v1` schema compliance, and live viewer `z15 -> z16 -> z17` overlay & fallback behavior.
* **Pass / Fail Thresholds:**
  1. **4-way BLAKE3 parity (`0` mismatches, `0` missing files):** Identical 64-hex lowercase `blake3_root` for every promoted `.zim`, `.zim.idx`, and `.outboard` across:
     1. **Google Drive Staging** (`gdrive:TerraZIM/releases/<YYYY-MM>/terrain-uhd/<id>/`)
     2. **Primary Seeder NAS** (`<primary-nas>/downloads/`)
     3. **Replica NAS** (`<replica-nas>/downloads/`)
     4. **Cloudflare R2** (`r2:nosignalmesh-seed-private/packs/maps/terrain-uhd/<YYYY-MM>/`)
     * Publishing order strictly places `.zim.idx` before `.zim`.
  2. **HTTP `206 Partial Content` range slicing:** Sampled `.zim.idx` requests return HTTP `206`, exact `Content-Length`, valid `Content-Range`, and **`mismatched_bytes == 0`** vs `libzim.reader.Archive`.
  3. **Iroh seeder blob import:** Both **Primary Seeder NAS** and **Replica NAS** seeders report **`complete == true`** for every promoted UHD pack with **identical `blob_count`** matching the release manifest.
  4. **`nosignal.catalog.v1` UHD entry schema:** Every published UHD pack sits under a manifest with `schema: "nosignal.catalog.v1"` (optional if repeated on entry) and includes `id`, `filename` (`nosignal_terrain_uhd_<id>.zim`), `category` (`"terrain-uhd"`), `layer_type` (`"terrain-uhd"`), `overlays_base_packs` (non-empty list of valid parent `REGIONS` slugs), `min_zoom` (`16`), `max_zoom` (`16` or `17`), `size_bytes > 0`, `blake3` (64-hex), `sha256` (64-hex), `idx_url`, and `idx_sha256` (64-hex).
  5. **Live viewer `z15 -> z16 -> z17` overlay & fallback:**
     * `viewer/src/protocol/terrain_relief_proto.ts` (`uhdLidarMaxZoom`) resolves tiles strictly in priority order: **`UHD z17 -> UHD z16 -> Base State z15 -> Base State z13`** (and cleanly falls back to Base `z15` / `z13` outside UHD footprints or when a `z16`-only pack is loaded at `z17`).
     * `npm run typecheck && npm run build` exits `0` in `viewer/`.
     * Air-gap check reports **`external_requests == []`** and `viewer/dist/` remains `< 1,500,000` bytes.
* **Runnable CLI Commands:**
  ```bash
  # 1. Automated Gate 4 schema & multi-ZIM priority/fallback TDD tests
  .venv/bin/pytest -v tests/test_uhd_lidar_cloud_tdd.py -k "catalog or fallback"

  # 2. Verify sync script syntax and dry-run against terrain-uhd R2 prefix
  bash -n scripts/sync_drive_to_nas_and_r2.sh
  scripts/sync_drive_to_nas_and_r2.sh --dry-run --push-r2 \
    --source "gdrive:TerraZIM/releases/2026-12/terrain-uhd" \
    --staging-dir "<staging>/uhd/2026-12" \
    --downloads-dir "<downloads>" \
    --r2-prefix "packs/maps/terrain-uhd/2026-12"

  # 3. 4-way BLAKE3 parity check (Drive / Primary NAS / Replica NAS / R2)
  python3 -c "
  import csv
  rows = list(csv.DictReader(open('<release>/gate4_4way_blake3.csv')))
  assert rows, 'Empty parity report'
  bad = [r['filename'] for r in rows if len({r['drive_b3'], r['primary_nas_b3'], r['replica_nas_b3'], r['r2_b3']}) != 1 or r['status'] != 'OK']
  assert not bad, f'4-way BLAKE3 mismatches: {bad[:20]}'
  print(f'GATE 4 BLAKE3 PASS: {len(rows)} files identical across 4 endpoints')
  "

  # 4. HTTP 206 .zim.idx range slicing parity (self-contained local Range server vs Archive)
  .venv/bin/python -c "
  import http.server, json, re, threading, urllib.request
  from pathlib import Path
  from libzim.reader import Archive

  zim = Path('<downloads>/nosignal_terrain_uhd_ca_yosemite.zim')
  idx = json.loads(Path(f'{zim}.idx').read_text())
  arc = Archive(str(zim))

  class RangeHandler(http.server.BaseHTTPRequestHandler):
      def do_GET(self):
          m = re.match(r'^bytes=(\d+)-(\d+)$', self.headers.get('Range', ''))
          if not m:
              self.send_response(416); self.end_headers(); return
          s, e = int(m.group(1)), int(m.group(2))
          with zim.open('rb') as f:
              f.seek(s); data = f.read(e - s + 1)
          self.send_response(206)
          self.send_header('Content-Range', f'bytes {s}-{e}/{zim.stat().st_size}')
          self.send_header('Content-Length', str(len(data)))
          self.end_headers(); self.wfile.write(data)
      def log_message(self, *a): pass

  srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), RangeHandler)
  threading.Thread(target=srv.serve_forever, daemon=True).start()
  base = f'http://127.0.0.1:{srv.server_address[1]}/{zim.name}'
  checked = 0
  try:
      for tier, tmap in idx['tiers'].items():
          for key, (off, length) in list(tmap.items())[:200]:
              req = urllib.request.Request(base, headers={'Range': f'bytes={off}-{off+length-1}'})
              with urllib.request.urlopen(req) as resp:
                  assert resp.status == 206
                  assert int(resp.headers['Content-Length']) == length
                  body = resp.read()
              expected = bytes(arc.get_entry_by_path(f'tiles/{tier}/{key}.webp').get_item().content)
              assert body == expected, f'Mismatch at {tier}/{key}'
              checked += 1
  finally:
      srv.shutdown()
  print(f'GATE 4 HTTP 206 PASS: {checked} tiles byte-identical')
  "

  # 5. Iroh seeder import status (run on both Primary Seeder NAS and Replica NAS)
  nosignalmesh-node status --json | python3 -c "import sys,json; s=json.load(sys.stdin); assert s['complete'] is True and s['blob_count'] > 0, s"

  # 6. Viewer build & public-release hygiene check
  (cd viewer && npm run typecheck && npm run build)
  .venv/bin/pytest -q tests/test_public_repo_hygiene.py
  ```
* **Evidence Artifact:** `gate4_4way_blake3.csv`, `gate4_range_parity.json`, dual-seeder Iroh status JSON snapshots, signed `catalog.json` diff, and viewer `z15 -> z16 -> z17` transition screenshots.

---

## 4. Automated Test Traceability (`tests/test_uhd_lidar_cloud_tdd.py`)

| Gate | Automated Test Function | What It Verifies |
| :--- | :--- | :--- |
| **`Gate 0`** | `test_gate0_audit_registry_27_staged_and_ak_deferred` | Exact 27 staged packs + `ak_chugach_juneau` deferred (`0` DEM / `8,330` LPC), unique `nosignal_terrain_uhd_<id>.zim` slugs, valid bboxes, zoom tiers `16..17`, positive covered area, parent state slugs in `REGIONS`, `original_10`/`additional_18`/`all_28` totals, HI islands breakdown |
| **`Gate 0`** | `test_gate0_strict_1m_only_source_guard` | Accepts USGS 3DEP 1m LiDAR COGs; rejects `cop30`, `GLO-30`, `usgs10m`, `NED`, `1/3 arc-second` fallbacks for `z16`–`z17` |
| **`Gate 1`** | `test_gate1_terrain_rgb_webp_m6_q100_lossless_roundtrip_and_size` | `encode_terrain_rgb` -> WebP `m6 q100` -> `decode_terrain_rgb`: `max_abs_error_m == 0.0`, RGB exact match, negative land elevations preserved, bytes `<= m1 q50` on synthetic mountain DEM |
| **`Gate 1`** | `test_gate1_selective_slope_filter_8deg_omits_flat_retains_steep` | `compute_buf_max_slope_deg` with `selective_lidar_slope_deg=8.0` omits flat terrain and retains steep ridge tiles |
| **`Gate 1`** | `test_gate1_zim_container_and_idx_offset_parity` | Synthetic `.zim` passes `Archive.check()`, zero `.pmtiles`, rebuilt `.zim.idx` matches tile count & byte-for-byte reads |
| **`Gate 2`** | `test_gate2_chunk_checkpoint_preemption_resume_and_determinism` | Writes chunks with BLAKE3 + SHA-256 manifests, simulates mid-chunk `SIGTERM` (`.tmp` orphan) + corrupted chunk payload, resumes skipping verified chunks and recomputing only bad/interrupted chunks, asserts bit-identical merged tile digests |
| **`Gate 4`** | `test_gate4_catalog_v1_uhd_schema_validation` | Validates compliant `nosignal.catalog.v1` UHD pack entries and rejects missing/bad `blake3`, `sha256`, `overlays_base_packs`, zoom bounds, and `idx_url` |
| **`Gate 4`** | `test_gate4_multi_zim_priority_and_fallback_resolution` | Verifies `z17 -> z16 -> z15 base -> z13` fallback inside UHD footprints, `z16`-only pack fallback at `z17`, outside-UHD fallback to base `z15`, and base-only fallback to `z13` |
| **`Gate 0/4`** | `test_gate0_gate4_fleet_and_sync_script_contracts` | Verifies `gcp_fleet_build.sh` & `sync_drive_to_nas_and_r2.sh` exist, are executable, pass `bash -n`, enforce `--confirm-billable` guardrail, and contain required checkpoint/preemption/R2/idx-first structural hooks |
| **Hygiene** | `test_hygiene_no_secrets_or_forbidden_tokens` | Confirms `UHD_LIDAR_CLOUD_VALIDATION_SPEC.md` and `test_uhd_lidar_cloud_tdd.py` contain zero secrets or forbidden tokens from `tests/test_public_repo_hygiene.py` |

> [!TIP]
> Live-infrastructure checks (`Gate 0` GCP quota & `rclone` probe, `Gate 3` node telemetry & VM cleanup, `Gate 4` 4-way BLAKE3 parity, HTTP `206`, Iroh status, and Playwright air-gap E2E) remain **mandatory manual/CI release gates** executed against staging and production endpoints before promoting `nosignal.catalog.v1`.
