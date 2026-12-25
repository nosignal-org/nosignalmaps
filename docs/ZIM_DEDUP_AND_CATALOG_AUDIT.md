# ZIM Archive Deduplication, Cross-Site Drift & Catalog Taxonomy Audit

> **Audit Mode:** Strictly read-only (`zero` deletions, moves, or mutations executed)
> **Catalog Snapshot:** `2026-12-22T22:55:53Z` (`schema: nosignal.catalog.v1`, `130` entries)
> **Sanitization:** No private IPs, internal hostnames, local filesystem paths, usernames, or credentials are included in this document.

## 1. Executive Summary

A read-only inventory audit across Cloudflare R2 (`nosignalmesh-seed-private`), the signed public catalog (`catalog.json`), and the three active seeder sites (`seeder-a`, `seeder-b`, `seeder-edge`) reconciled **131 unique `.zim` archives** (`743.949 GB` / `692.857 GiB`) and **117 unique `.zim.idx` sidecars** (`1.061 GB` / `0.988 GiB`), totaling **`745.010 GB` (`693.844 GiB` / `745,009,839,016` bytes)**.

### Key Findings
- **Zero size or BLAKE3 content drift** across matching `.zim` archives and `.zim.idx` sidecars where present and verified on R2 and all three seeders.
- **10 early park-scale pilot packs** (`103.552 MB` / `0.104 GB` including 4 `.zim.idx` sidecars; `207.047 MB` total per full seeder including Iroh `.data` blobs) are published in `catalog.json` alongside full state/province packs and are NOT uploaded to R2 or seeded on `shop`.
- **1 canonical pack missing from `catalog.json`:** `wikivoyage_en_all_maxi_2026-12.zim` (`1.081 GB`, complete ZIM 6.3 header, `Date: 2026-12-12`) exists on R2, `seeder-a`, and `seeder-b`, but is omitted from `catalog.json` and is not yet indexed into Iroh on either seeder (`complete=false, chunks=0/0`).
- **59 canonical packs missing from R2** (`31.000 GB` / `28.871 GiB` including `57` `.zim.idx` sidecars): all `56` `nosignal_imagery_*_z13_2026-12.zim` packs (+ `.idx`), `marinezim_us_se_fl_keys_20261214.zim`, `openmapzim_world_base.zim` (+ `.idx`), and `openmapzim_viewer.zim`.
- **1 stale incomplete temp file** (`8.207 GB` / `7.643 GiB`) and **2 stray `.pmtiles` files** (`25.608 MB`) reside in the secondary seeder's downloads directory (not in `catalog.json`, not in R2).
- **2 sidecar asymmetries** on the primary seeder: `terrazim_us-nc-pisgah.zim.idx` (`33,469 B`) and `terrazim_us-ut-zion.zim.idx` (`22,982 B`) are absent from its downloads directory while their matching-size blobs remain in its Iroh blob store.
- **1 unmounted duplicate terrain staging copy** (`522.607 GB` / `486.716 GiB`, `56` canonical `terrazim_*` + `56` `.zim.idx`) resides on secondary external storage attached to the edge seeder (`shop`), unmounted from its live containers (which actively serve the `56` `nosignal_imagery_*` packs, `30.381 GB`).
- **Hardlink & Iroh double-copy storage topology:** Staging directories share inodes (hardlinks) with active downloads directories across all three seeders (zero extra disk blocks). Full seeders additionally maintain a separate content-addressed Iroh blob store copy of every indexed `.zim` and `.zim.idx`, so reclaiming a `.zim` requires removing its download file, any hardlink(s), AND pruning its Iroh blob.
- **Catalog taxonomy drift:** `catalog.json` currently mislabels `4` knowledge packs and `1` StreetZIM pack under `project: "terrain"`, leaves `tiers: []` empty on all `130` entries, and omits `wikivoyage_en_all_maxi_2026-12.zim`.

## 2. Exact Byte Accounting & Category Rollup

| Category | `.zim` Count | `.zim.idx` Count | `.zim` Size (GB / GiB) | `.idx` Size (GB) | Combined (GB / GiB) | In R2? |
|:---|---:|---:|---:|---:|---:|:---:|
| `terrain` (US/CA full LiDAR DEM) | 56 | 56 | 521.687 / 485.858 | 0.921 | 522.607 / 486.716 | 56/56 |
| `knowledge` (Reference ZIMs) | 5 | 0 | 156.415 / 145.673 | 0.000 | 156.415 / 145.673 | 5/5 |
| `streets` (US OSM Vector ZIM) | 1 | 0 | 34.884 / 32.488 | 0.000 | 34.884 / 32.488 | 1/1 |
| `imagery` (US/CA Satellite z13) | 56 | 56 | 30.241 / 28.164 | 0.140 | 30.381 / 28.294 | **0/56** |
| `marine` (NOAA ENC/BlueTopo) | 1 | 0 | 0.607 / 0.565 | 0.000 | 0.607 / 0.565 | **0/1** |
| `core` (Basemap + Field Viewer) | 2 | 1 | 0.012 / 0.012 | <0.001 | 0.012 / 0.012 | **0/2** |
| `pilot` (Early park slices) | 10 | 4 | 0.103 / 0.096 | <0.001 | 0.104 / 0.096 | 0/10 |
| **Total Unique Archives** | **131** | **117** | **743.949 / 692.857** | **1.061** | **745.010 / 693.844** | **62/131** |

Cross-check: `R2 (713,906,307,912 B)` + `Canonical missing from R2 (30,999,979,496 B)` + `Pilot packs (103,551,608 B)` = **`745,009,839,016 B`** (exact match).

## 3. Reclaimable Space Summary (Read-Only Estimate)

| Location | Clean? | Reclaimable Items | Reclaimable (GB / GiB) | Notes |
|:---|:---:|:---|---:|:---|
| **Cloudflare R2** (`nosignalmesh-seed-private`) | Yes | None (`0` pilots, `0` `.tmp*`, `0` orphans) | **0.000 / 0.000** | Missing `59` canonical `.zim` + `57` `.zim.idx` (`31.000 GB`) |
| **`seeder-a` (primary seeder)** | Minor | `10` pilot `.zim` + `2` `.zim.idx` + Iroh blobs + `2` orphan `.idx` blobs | **0.207 / 0.193** | `0.084 GB` exact zoom-matched dups only (Yosemite + Pisgah terrain) |
| **`seeder-b` (secondary seeder)** | **Dirty** | `1` stale `.tmp.1` (`8.207 GB`) + `2` `.pmtiles` (`0.026 GB`) + `10` pilots w/ Iroh (`0.207 GB`) + legacy pilot dirs (`0.151 GB`) | **8.207 – 8.591 / 7.643 – 8.001** | `field-manual-vault` & `wikipedia_en_all_maxi` are complete ZIM 6.3 files awaiting re-index, NOT junk |
| **`seeder-edge` (edge seeder — active)** | Yes | None in active mount (`56` canonical `nosignal_imagery_*`, `30.381 GB`) | **0.000 / 0.000** | `522.607 GB` (`486.716 GiB`) unmounted duplicate `terrazim_*` copy sits on attached external storage |

## 4. Early Test / Park Pilot Overlap Proof

Every park pilot `.zim` overlaps a full-state pack geographically. However, **zoom depth differs for 5 of the 10 pilots** — operators should confirm whether z16–17 terrain / z14–19 NAIP imagery / USFS trail GeoJSON demo tiles are still needed before deleting files on disk.

| Pilot `.zim` | Size (MB) | Pilot Bounds | Pilot Zoom / Layers | Superseded By | State Bounds / Zoom | Overlap Verdict |
|:---|---:|:---|:---|:---|:---|:---|
| `terrazim_us-ca-yosemite.zim` | 12.33 | `[-119.65, 37.70, -119.50, 37.78]` | z8–13 base, z14–15 lidar + `30m-compare` | `terrazim_us_ca.zim` | `[-124.48, 32.53, -114.13, 42.01]`, z8–15 | **Strict geographic & zoom dup** (extra: demo `30m-compare`) |
| `terrazim_us-nc-pisgah.zim` | 29.59 | `[-82.90, 35.22, -82.68, 35.38]` | z8–13 base, z14–15 lidar + `30m-compare` | `terrazim_us_nc.zim` | `[-84.32, 33.84, -75.46, 36.59]`, z8–15 | **Strict geographic & zoom dup** (extra: demo `30m-compare`) |
| `terrazim_us-ut-bryce.zim` | 13.52 | `[-112.23, 37.55, -112.11, 37.67]` | z8–13 base, **z14–17** lidar + `30m-compare` | `terrazim_us_ut.zim` | `[-114.05, 36.99, -109.04, 42.00]`, z8–15 | Geographic dup (**caveat:** pilot has z16–17) |
| `terrazim_us-ut-zion.zim` | 22.52 | `[-113.02, 37.18, -112.88, 37.31]` | z8–13 base, **z14–17** lidar + `30m-compare` | `terrazim_us_ut.zim` | `[-114.05, 36.99, -109.04, 42.00]`, z8–15 | Geographic dup (**caveat:** pilot has z16–17) |
| `terrazim_imagery_us-nc-pisgah.zim` | 9.71 | `[-82.90, 35.22, -82.68, 35.38]` | 545 WebP tiles, **z0–15** | `nosignal_imagery_us_nc_z13_2026-12.zim` | `[-84.32, 33.84, -75.46, 36.59]`, z13 | Geographic dup (**caveat:** pilot has z14–15 NAIP) |
| `terrazim_imagery_us-ut-bryce.zim` | 7.97 | `[-112.23, 37.55, -112.11, 37.67]` | 504 WebP tiles, **z0–19** | `nosignal_imagery_us_ut_z13_2026-12.zim` | `[-114.05, 36.99, -109.04, 42.00]`, z13 | Geographic dup (**caveat:** pilot has z14–19 NAIP) |
| `terrazim_imagery_us-ut-zion.zim` | 7.50 | `[-113.02, 37.18, -112.88, 37.31]` | 557 WebP tiles, **z0–19** | `nosignal_imagery_us_ut_z13_2026-12.zim` | `[-114.05, 36.99, -109.04, 42.00]`, z13 | Geographic dup (**caveat:** pilot has z14–19 NAIP) |
| `terrazim_trails_us-nc-pisgah.zim` | 0.19 | `[-82.90, 35.22, -82.68, 35.38]` | USFS GeoJSON (98 trails, 76 fire rds) | `null` | No full-state trails pack yet | Pilot overlay (no successor) |
| `terrazim_trails_us-ut-bryce.zim` | 0.06 | `[-112.23, 37.55, -112.11, 37.67]` | USFS GeoJSON (19 trails, 45 fire rds) | `null` | No full-state trails pack yet | Pilot overlay (no successor) |
| `terrazim_trails_us-ut-zion.zim` | 0.08 | `[-113.02, 37.18, -112.88, 37.31]` | USFS GeoJSON (171 trails, 0 fire rds) | `null` | No full-state trails pack yet | Pilot overlay (no successor) |

### Explicitly Verified Canonical (NOT Duplicate Pilots)
- **`marinezim_us_se_fl_keys_20261214.zim`** (`0.607 GB`, `312,035` articles, NOAA ENC + S-102/BlueTopo + Coast Pilot 4) — sole MarineZIM regional pack; missing from R2.
- **`wikipedia_en_medicine_maxi_2026-10.zim`** (`1.864 GB`, `Date: 2026-10-10`) — newer standalone compact medical encyclopedia for constrained devices; NOT a pilot duplicate of `wikipedia_en_all_maxi_2026-08.zim` (`127.418 GB`, `Date: 2026-08-25`).
- **`wikivoyage_en_all_maxi_2026-12.zim`** (`1.081 GB`, `Date: 2026-12-12`) — complete ZIM 6.3 archive on R2, `seeder-a`, and `seeder-b`; must be indexed into Iroh and added to `catalog.json`.
- **`openmapzim_world_base.zim`** (`11.928 MB`, global z0–6) and **`openmapzim_viewer.zim`** (`0.385 MB`) — canonical core system packs; missing from R2.

## 5. Proposed Canonical `catalog.json` Schema Extension

Add the following fields to every entry in `nosignal.catalog.v1` (backward-compatible, additive):

| Field | Type | Allowed Values / Semantics |
|:---|:---|:---|
| `category` | `string` | `terrain` \| `imagery` \| `marine` \| `streets` \| `knowledge` \| `core` \| `pilot` |
| `region_group` | `string` | `us_lower48_hi` \| `us_alaska` \| `canada` \| `us_southeast` \| `us_national` \| `global` \| `pilot_parks` |
| `state_code` | `string \| null` | ISO/postal code (e.g. `US-CA`, `US-AK`, `CA-BC`, `US-MA+CT+RI`, or `null` for global/national) |
| `is_duplicate_pilot` | `boolean` | `true` only for the `10` early park pilot packs so client UIs hide them by default |
| `superseded_by` | `string \| null` | Canonical replacement `.zim` filename when a full-state pack covers the area |
| `sliceable` | `boolean` | `true` for tiled regional map packs (`terrain`, `imagery`, `marine`, `core/basemap`) |

### Fixes Needed in `catalog.json` Generator
1. Fix `project` / `category` classification for the `5` packs mislabeled as `project: "terrain"`:
   - `field-manual-vault_eng_2026-11.zim` → `knowledge`
   - `ifixit_en_all_2026-12.zim` → `knowledge`
   - `wikipedia_en_all_maxi_2026-08.zim` → `knowledge`
   - `wikipedia_en_medicine_maxi_2026-10.zim` → `knowledge`
   - `osm-united-states-2026-11-05.zim` → `streets`
2. Add `wikivoyage_en_all_maxi_2026-12.zim` (`knowledge`) after Iroh indexing completes on `seeder-a` and `seeder-b`.
3. Populate `tiers` from `.zim.idx` metadata (currently empty on all `130` entries).
4. Re-index `field-manual-vault_eng_2026-11.zim` and `wikipedia_en_all_maxi_2026-08.zim` on `seeder-b` so `seeded_sites` accurately reflects `["seeder-a", "seeder-b"]`.
5. Upload the `59` canonical `.zim` (+ `57` `.zim.idx`) missing from R2 (`31.000 GB`) so R2 mirrors the full canonical catalog.

## 6. Complete 131-Pack Canonical Taxonomy Mapping

| `filename` | Size (GB) | `category` | `region_group` | `state_code` | `is_duplicate_pilot` | `superseded_by` | `sliceable` | R2 | Catalog | `seeder-a`/`seeder-b`/`edge` |
|:---|---:|:---|:---|:---|:---:|:---|:---:|:---:|:---:|:---|
| `openmapzim_viewer.zim` | 0.000 | `core` | `global` | `-` | `false` | - | `false` | - | Y | `VC-` |
| `openmapzim_world_base.zim` | 0.012 | `core` | `global` | `-` | `false` | - | `true` | - | Y | `VC-` |
| `nosignal_imagery_ca_ab_z13_2026-12.zim` | 0.924 | `imagery` | `canada` | `CA-AB` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_ca_atlantic_z13_2026-12.zim` | 1.368 | `imagery` | `canada` | `CA-ATLANTIC` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_ca_bc_z13_2026-12.zim` | 1.996 | `imagery` | `canada` | `CA-BC` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_ca_on_z13_2026-12.zim` | 1.970 | `imagery` | `canada` | `CA-ON` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_ca_qc_z13_2026-12.zim` | 2.731 | `imagery` | `canada` | `CA-QC` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_ca_sk_mb_z13_2026-12.zim` | 1.629 | `imagery` | `canada` | `CA-SK+MB` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_ca_yt_nt_z13_2026-12.zim` | 3.515 | `imagery` | `canada` | `CA-YT+NT` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ak_aleutians_z13_2026-12.zim` | 0.290 | `imagery` | `us_alaska` | `US-AK` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ak_interior_west_z13_2026-12.zim` | 3.033 | `imagery` | `us_alaska` | `US-AK` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ak_southcentral_z13_2026-12.zim` | 0.834 | `imagery` | `us_alaska` | `US-AK` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ak_southeast_z13_2026-12.zim` | 0.424 | `imagery` | `us_alaska` | `US-AK` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_al_z13_2026-12.zim` | 0.145 | `imagery` | `us_lower48_hi` | `US-AL` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ar_z13_2026-12.zim` | 0.137 | `imagery` | `us_lower48_hi` | `US-AR` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_az_z13_2026-12.zim` | 0.382 | `imagery` | `us_lower48_hi` | `US-AZ` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ca_z13_2026-12.zim` | 0.776 | `imagery` | `us_lower48_hi` | `US-CA` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_co_z13_2026-12.zim` | 0.342 | `imagery` | `us_lower48_hi` | `US-CO` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_fl_z13_2026-12.zim` | 0.216 | `imagery` | `us_lower48_hi` | `US-FL` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ga_z13_2026-12.zim` | 0.201 | `imagery` | `us_lower48_hi` | `US-GA` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_hi_z13_2026-12.zim` | 0.019 | `imagery` | `us_lower48_hi` | `US-HI` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ia_z13_2026-12.zim` | 0.150 | `imagery` | `us_lower48_hi` | `US-IA` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_id_z13_2026-12.zim` | 0.470 | `imagery` | `us_lower48_hi` | `US-ID` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_il_z13_2026-12.zim` | 0.187 | `imagery` | `us_lower48_hi` | `US-IL` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_in_z13_2026-12.zim` | 0.122 | `imagery` | `us_lower48_hi` | `US-IN` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ks_z13_2026-12.zim` | 0.199 | `imagery` | `us_lower48_hi` | `US-KS` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ky_z13_2026-12.zim` | 0.178 | `imagery` | `us_lower48_hi` | `US-KY` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_la_z13_2026-12.zim` | 0.147 | `imagery` | `us_lower48_hi` | `US-LA` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ma_ct_ri_z13_2026-12.zim` | 0.051 | `imagery` | `us_lower48_hi` | `US-MA+CT+RI` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_md_de_dc_z13_2026-12.zim` | 0.072 | `imagery` | `us_lower48_hi` | `US-MD+DE+DC` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_mi_z13_2026-12.zim` | 0.298 | `imagery` | `us_lower48_hi` | `US-MI` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_mn_z13_2026-12.zim` | 0.304 | `imagery` | `us_lower48_hi` | `US-MN` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_mo_z13_2026-12.zim` | 0.268 | `imagery` | `us_lower48_hi` | `US-MO` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ms_z13_2026-12.zim` | 0.139 | `imagery` | `us_lower48_hi` | `US-MS` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_mt_z13_2026-12.zim` | 0.639 | `imagery` | `us_lower48_hi` | `US-MT` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_nc_z13_2026-12.zim` | 0.206 | `imagery` | `us_lower48_hi` | `US-NC` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_nd_z13_2026-12.zim` | 0.206 | `imagery` | `us_lower48_hi` | `US-ND` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ne_z13_2026-12.zim` | 0.222 | `imagery` | `us_lower48_hi` | `US-NE` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_nh_vt_me_z13_2026-12.zim` | 0.176 | `imagery` | `us_lower48_hi` | `US-NH+VT+ME` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_nj_z13_2026-12.zim` | 0.039 | `imagery` | `us_lower48_hi` | `US-NJ` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_nm_z13_2026-12.zim` | 0.408 | `imagery` | `us_lower48_hi` | `US-NM` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_nv_z13_2026-12.zim` | 0.370 | `imagery` | `us_lower48_hi` | `US-NV` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ny_z13_2026-12.zim` | 0.268 | `imagery` | `us_lower48_hi` | `US-NY` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_oh_z13_2026-12.zim` | 0.145 | `imagery` | `us_lower48_hi` | `US-OH` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ok_z13_2026-12.zim` | 0.287 | `imagery` | `us_lower48_hi` | `US-OK` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_or_z13_2026-12.zim` | 0.338 | `imagery` | `us_lower48_hi` | `US-OR` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_pa_z13_2026-12.zim` | 0.137 | `imagery` | `us_lower48_hi` | `US-PA` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_sc_z13_2026-12.zim` | 0.129 | `imagery` | `us_lower48_hi` | `US-SC` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_sd_z13_2026-12.zim` | 0.219 | `imagery` | `us_lower48_hi` | `US-SD` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_tn_z13_2026-12.zim` | 0.134 | `imagery` | `us_lower48_hi` | `US-TN` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_tx_east_z13_2026-12.zim` | 0.635 | `imagery` | `us_lower48_hi` | `US-TX` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_tx_west_z13_2026-12.zim` | 0.671 | `imagery` | `us_lower48_hi` | `US-TX` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_ut_z13_2026-12.zim` | 0.329 | `imagery` | `us_lower48_hi` | `US-UT` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_va_z13_2026-12.zim` | 0.190 | `imagery` | `us_lower48_hi` | `US-VA` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_wa_z13_2026-12.zim` | 0.262 | `imagery` | `us_lower48_hi` | `US-WA` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_wi_z13_2026-12.zim` | 0.191 | `imagery` | `us_lower48_hi` | `US-WI` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_wv_z13_2026-12.zim` | 0.141 | `imagery` | `us_lower48_hi` | `US-WV` | `false` | - | `true` | - | Y | `VCS` |
| `nosignal_imagery_us_wy_z13_2026-12.zim` | 0.384 | `imagery` | `us_lower48_hi` | `US-WY` | `false` | - | `true` | - | Y | `VCS` |
| `field-manual-vault_eng_2026-11.zim` | 21.790 | `knowledge` | `global` | `-` | `false` | - | `false` | Y | Y | `VC-` |
| `ifixit_en_all_2026-12.zim` | 4.261 | `knowledge` | `global` | `-` | `false` | - | `false` | Y | Y | `VC-` |
| `wikipedia_en_all_maxi_2026-08.zim` | 127.418 | `knowledge` | `global` | `-` | `false` | - | `false` | Y | Y | `VC-` |
| `wikipedia_en_medicine_maxi_2026-10.zim` | 1.864 | `knowledge` | `global` | `-` | `false` | - | `false` | Y | Y | `VC-` |
| `wikivoyage_en_all_maxi_2026-12.zim` | 1.081 | `knowledge` | `global` | `-` | `false` | - | `false` | Y | **MISSING** | `VC-` |
| `marinezim_us_se_fl_keys_20261214.zim` | 0.607 | `marine` | `us_southeast` | `US-FL` | `false` | - | `true` | - | Y | `VC-` |
| `terrazim_imagery_us-nc-pisgah.zim` | 0.010 | `pilot` | `pilot_parks` | `US-NC` | `true` | `nosignal_imagery_us_nc_z13_2026-12.zim` | `false` | - | Y | `VC-` |
| `terrazim_imagery_us-ut-bryce.zim` | 0.008 | `pilot` | `pilot_parks` | `US-UT` | `true` | `nosignal_imagery_us_ut_z13_2026-12.zim` | `false` | - | Y | `VC-` |
| `terrazim_imagery_us-ut-zion.zim` | 0.008 | `pilot` | `pilot_parks` | `US-UT` | `true` | `nosignal_imagery_us_ut_z13_2026-12.zim` | `false` | - | Y | `VC-` |
| `terrazim_trails_us-nc-pisgah.zim` | 0.000 | `pilot` | `pilot_parks` | `US-NC` | `true` | - | `false` | - | Y | `VC-` |
| `terrazim_trails_us-ut-bryce.zim` | 0.000 | `pilot` | `pilot_parks` | `US-UT` | `true` | - | `false` | - | Y | `VC-` |
| `terrazim_trails_us-ut-zion.zim` | 0.000 | `pilot` | `pilot_parks` | `US-UT` | `true` | - | `false` | - | Y | `VC-` |
| `terrazim_us-ca-yosemite.zim` | 0.012 | `pilot` | `pilot_parks` | `US-CA` | `true` | `terrazim_us_ca.zim` | `false` | - | Y | `VC-` |
| `terrazim_us-nc-pisgah.zim` | 0.030 | `pilot` | `pilot_parks` | `US-NC` | `true` | `terrazim_us_nc.zim` | `false` | - | Y | `VC-` |
| `terrazim_us-ut-bryce.zim` | 0.014 | `pilot` | `pilot_parks` | `US-UT` | `true` | `terrazim_us_ut.zim` | `false` | - | Y | `VC-` |
| `terrazim_us-ut-zion.zim` | 0.023 | `pilot` | `pilot_parks` | `US-UT` | `true` | `terrazim_us_ut.zim` | `false` | - | Y | `VC-` |
| `osm-united-states-2026-11-05.zim` | 34.884 | `streets` | `us_national` | `US` | `false` | - | `false` | Y | Y | `VC-` |
| `terrazim_ca_ab.zim` | 4.391 | `terrain` | `canada` | `CA-AB` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_ca_atlantic.zim` | 4.774 | `terrain` | `canada` | `CA-ATLANTIC` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_ca_bc.zim` | 9.990 | `terrain` | `canada` | `CA-BC` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_ca_on.zim` | 9.031 | `terrain` | `canada` | `CA-ON` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_ca_qc.zim` | 9.915 | `terrain` | `canada` | `CA-QC` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_ca_sk_mb.zim` | 6.581 | `terrain` | `canada` | `CA-SK+MB` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_ca_yt_nt.zim` | 13.550 | `terrain` | `canada` | `CA-YT+NT` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ak_aleutians.zim` | 2.172 | `terrain` | `us_alaska` | `US-AK` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ak_interior_west.zim` | 82.304 | `terrain` | `us_alaska` | `US-AK` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ak_southcentral.zim` | 28.411 | `terrain` | `us_alaska` | `US-AK` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ak_southeast.zim` | 13.745 | `terrain` | `us_alaska` | `US-AK` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_al.zim` | 4.913 | `terrain` | `us_lower48_hi` | `US-AL` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ar.zim` | 4.406 | `terrain` | `us_lower48_hi` | `US-AR` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_az.zim` | 9.337 | `terrain` | `us_lower48_hi` | `US-AZ` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ca.zim` | 22.999 | `terrain` | `us_lower48_hi` | `US-CA` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_co.zim` | 8.391 | `terrain` | `us_lower48_hi` | `US-CO` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_fl.zim` | 2.585 | `terrain` | `us_lower48_hi` | `US-FL` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ga.zim` | 5.688 | `terrain` | `us_lower48_hi` | `US-GA` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_hi.zim` | 0.563 | `terrain` | `us_lower48_hi` | `US-HI` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ia.zim` | 5.323 | `terrain` | `us_lower48_hi` | `US-IA` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_id.zim` | 16.124 | `terrain` | `us_lower48_hi` | `US-ID` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_il.zim` | 5.491 | `terrain` | `us_lower48_hi` | `US-IL` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_in.zim` | 3.325 | `terrain` | `us_lower48_hi` | `US-IN` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ks.zim` | 5.093 | `terrain` | `us_lower48_hi` | `US-KS` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ky.zim` | 6.860 | `terrain` | `us_lower48_hi` | `US-KY` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_la.zim` | 3.986 | `terrain` | `us_lower48_hi` | `US-LA` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ma_ct_ri.zim` | 1.703 | `terrain` | `us_lower48_hi` | `US-MA+CT+RI` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_md_de_dc.zim` | 2.233 | `terrain` | `us_lower48_hi` | `US-MD+DE+DC` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_mi.zim` | 9.174 | `terrain` | `us_lower48_hi` | `US-MI` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_mn.zim` | 10.334 | `terrain` | `us_lower48_hi` | `US-MN` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_mo.zim` | 8.633 | `terrain` | `us_lower48_hi` | `US-MO` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ms.zim` | 4.282 | `terrain` | `us_lower48_hi` | `US-MS` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_mt.zim` | 19.833 | `terrain` | `us_lower48_hi` | `US-MT` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_nc.zim` | 6.347 | `terrain` | `us_lower48_hi` | `US-NC` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_nd.zim` | 5.450 | `terrain` | `us_lower48_hi` | `US-ND` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ne.zim` | 7.081 | `terrain` | `us_lower48_hi` | `US-NE` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_nh_vt_me.zim` | 7.814 | `terrain` | `us_lower48_hi` | `US-NH+VT+ME` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_nj.zim` | 0.949 | `terrain` | `us_lower48_hi` | `US-NJ` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_nm.zim` | 8.916 | `terrain` | `us_lower48_hi` | `US-NM` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_nv.zim` | 12.735 | `terrain` | `us_lower48_hi` | `US-NV` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ny.zim` | 10.705 | `terrain` | `us_lower48_hi` | `US-NY` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_oh.zim` | 4.506 | `terrain` | `us_lower48_hi` | `US-OH` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ok.zim` | 6.834 | `terrain` | `us_lower48_hi` | `US-OK` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_or.zim` | 10.937 | `terrain` | `us_lower48_hi` | `US-OR` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_pa.zim` | 5.033 | `terrain` | `us_lower48_hi` | `US-PA` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_sc.zim` | 3.396 | `terrain` | `us_lower48_hi` | `US-SC` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_sd.zim` | 6.915 | `terrain` | `us_lower48_hi` | `US-SD` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_tn.zim` | 5.093 | `terrain` | `us_lower48_hi` | `US-TN` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_tx_east.zim` | 11.984 | `terrain` | `us_lower48_hi` | `US-TX` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_tx_west.zim` | 11.726 | `terrain` | `us_lower48_hi` | `US-TX` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_ut.zim` | 8.535 | `terrain` | `us_lower48_hi` | `US-UT` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_va.zim` | 8.189 | `terrain` | `us_lower48_hi` | `US-VA` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_wa.zim` | 9.500 | `terrain` | `us_lower48_hi` | `US-WA` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_wi.zim` | 6.650 | `terrain` | `us_lower48_hi` | `US-WI` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_wv.zim` | 6.800 | `terrain` | `us_lower48_hi` | `US-WV` | `false` | - | `true` | Y | Y | `VC-` |
| `terrazim_us_wy.zim` | 9.451 | `terrain` | `us_lower48_hi` | `US-WY` | `false` | - | `true` | Y | Y | `VC-` |
