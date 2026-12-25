# NoSignalMesh Guided Downloads & Native Disk Pre-Flight Specification

- **Document Status:** Canonical v1.0 (Phase 2)
- **Schemas Defined:** `nosignalmesh.preflight.v1`, extended `nosignal.catalog.v1` pack metadata, extended `POST /api/mesh/quickstart`, enriched `GET /api/mesh/storage`
- **Extends:** [Binary Spec (`NOSIGNALMESH_BINARY_SPEC.md`)](NOSIGNALMESH_BINARY_SPEC.md)
- **Companion Docs:** [Plan (`NOSIGNALMESH_GUIDED_DOWNLOADS_PLAN.md`)](NOSIGNALMESH_GUIDED_DOWNLOADS_PLAN.md) · [Validation Spec (`NOSIGNALMESH_GUIDED_DOWNLOADS_VALIDATION_SPEC.md`)](NOSIGNALMESH_GUIDED_DOWNLOADS_VALIDATION_SPEC.md)

---

## 1. Four Guided Download Modes

Every mode resolves through the unified pre-flight evaluator (`POST /api/mesh/storage/preflight`) and shares the same `POST /api/mesh/quickstart` hard disk/budget gate.

| Mode (`mode`) | Target User | Pack Selection Semantics | Default `include_legacy_pilots` |
| :--- | :--- | :--- | :--- |
| **`preset`** | Novice / 1-click | Resolves a curated `preset_id` bundle from verified `catalog_packs`. | `false` |
| **`regions`** | Standard operator | Uses explicit `selected_packs` and/or `regions` (grouped by `category` & `state_code`/`region_group`). | `false` |
| **`polygon_slice`** | Small-drive / field | Estimates/pulls a bbox or bullseye radius slice from a remote `.zim` via existing `/api/remote/idx/inspect`, `/api/remote/slice/estimate`, and `/api/remote/slice/pull`. Pre-flight checks `slice_estimate_bytes`. | `false` |
| **`data_hoarder`** | Archivist / full mirror | Selects **all canonical non-duplicate packs** in verified `catalog_packs`. Excluded `is_duplicate_pilot: true` packs are listed in `excluded_pilot_duplicates[]` unless `include_legacy_pilots: true`. | `false` |

### 1.1 Curated Starter Presets (`mode = "preset"`)

| `preset_id` | Display Label | Selection Rule | Typical Size |
| :--- | :--- | :--- | :--- |
| `world_basemap` | World Basemap Only | Packs where `category == "basemap"` (e.g., `world_base`). | ~12 MB |
| `single_state_starter` | Single Home State | `basemap` packs + canonical packs matching supplied `regions[]` (1 state code/region); if `regions` empty, picks the smallest canonical `terrain` state pack. | ~0.5–8 GB |
| `regional_outdoors` | Regional Outdoors | `basemap` + canonical `terrain` + `trails` + `imagery` packs matching supplied `regions[]` (or top small outdoor packs if empty). | ~2–25 GB |
| `coastal_mariner` | Coastal Mariner | `basemap` + all canonical `marine` packs (filtered by `regions[]` if supplied). | ~1–20 GB |

Unknown `preset_id` returns `422 Unprocessable Entity` (`code: "INVALID_PRESET_ID"`).

---

## 2. Extended `nosignal.catalog.v1` Pack Metadata (`src/bootstrap_client.rs`)

All new fields are optional with `#[serde(default)]` so older manifests remain 100% compatible. When absent, `CatalogPack::infer_metadata()` computes deterministic defaults from `filename`, `project`, `idx_url`, and `bounds`.

```json
{
  "filename": "nosignal_terrain_us-ut-zion.zim",
  "title": "US UT Zion",
  "region": "us-ut-zion",
  "project": "terrain",
  "url": "https://bootstrap.nosignalmaps.com/packs/nosignal_terrain_us-ut-zion.zim",
  "idx_url": "https://bootstrap.nosignalmaps.com/packs/nosignal_terrain_us-ut-zion.zim.idx",
  "size_bytes": 23068672,
  "tiers": ["contours", "dem"],
  "bounds": [-113.2, 37.1, -112.8, 37.5],
  "tile_count": 1234,
  "sha256": null,
  "blake3_root": "7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a",
  "seeded_sites": ["seeder-a", "seeder-b"],
  "category": "terrain",
  "region_group": "us-west",
  "state_code": "UT",
  "bbox": [-113.2, 37.1, -112.8, 37.5],
  "is_duplicate_pilot": false,
  "superseded_by": null,
  "sliceable": true,
  "sidecar_bytes": 262144
}
```

### Field Definitions & Fallback Inference Rules

| Field | Type | Default / Inference when Absent |
| :--- | :--- | :--- |
| `category` | `string` | Normalized enum from `project` / `filename`: `"basemap" \| "terrain" \| "imagery" \| "marine" \| "trails" \| "streets" \| "knowledge" \| "apps"` (`viewer` -> `"apps"`, `marinezim` -> `"marine"`, `streetzim` / `osm-united-states-*` -> `"streets"`, `hamzim` / `wikipedia_*` / `wikivoyage_*` / `ifixit_*` / `field-manual-vault*` -> `"knowledge"`). *(Note: `ZIM_DEDUP_AND_CATALOG_AUDIT.md` groups `openmapzim_world_base.zim` + `openmapzim_viewer.zim` under `core` and marks the 10 sub-area pilots under `is_duplicate_pilot: true`.)* |
| `region_group` | `string` | Canonical audit buckets (`us_lower48_hi`, `us_alaska`, `canada`, `us_southeast`, `us_national`, `global`, `pilot_parks`) or US census region fallback (`us-west`, `us-southwest`, `us-southeast`, `us-northeast`, `us-midwest`, `us-coastal`, `other`). |
| `state_code` | `string \| null` | ISO/postal code (`US-CA`, `US-AK`, `CA-BC`, `US-MA+CT+RI`, or 2-letter uppercase fallback extracted from `region` / `filename`). |
| `bbox` | `[f64; 4] \| null` | `[west, south, east, north]`; falls back to `bounds` if `bounds.len() == 4`. |
| `is_duplicate_pilot` | `bool` | Default `false`. Authoritative when set in `catalog.json` (aligned with [ZIM Dedup & Catalog Audit (`ZIM_DEDUP_AND_CATALOG_AUDIT.md`)](ZIM_DEDUP_AND_CATALOG_AUDIT.md)). Deterministic fallback matches the 10 verified pilot filenames (`terrazim_us-{ca-yosemite,nc-pisgah,ut-bryce,ut-zion}.zim`, `terrazim_imagery_us-{nc-pisgah,ut-bryce,ut-zion}.zim`, `terrazim_trails_us-{nc-pisgah,ut-bryce,ut-zion}.zim`) plus `*_pilot*` / `*_test*` / `sample_*`. |
| `superseded_by` | `string \| null` | Canonical replacement `filename` when `is_duplicate_pilot == true` (e.g., `terrazim_us_ca.zim`, `terrazim_us_nc.zim`, `terrazim_us_ut.zim`, `nosignal_imagery_us_nc_z13_2026-12.zim`, `nosignal_imagery_us_ut_z13_2026-12.zim`, or `null` for unique USFS trail pilots). |
| `sliceable` | `bool` | `true` when `idx_url` is present (or `tiers` is non-empty for spatial categories `terrain`, `imagery`, `marine`, `trails`, `streets`, `basemap`), else `false`. |
| `sidecar_bytes` | `u64 \| null` | Companion `.zim.idx` byte length when known. |

#### Verified `is_duplicate_pilot: true` Packs (from `ZIM_DEDUP_AND_CATALOG_AUDIT.md`)

| Filename | `state_code` | `superseded_by` | Audit Caveat |
| :--- | :--- | :--- | :--- |
| `terrazim_us-ca-yosemite.zim` | `US-CA` | `terrazim_us_ca.zim` | Exact z8–15 duplicate (extra `30m-compare` demo) |
| `terrazim_us-nc-pisgah.zim` | `US-NC` | `terrazim_us_nc.zim` | Exact z8–15 duplicate (extra `30m-compare` demo) |
| `terrazim_us-ut-bryce.zim` | `US-UT` | `terrazim_us_ut.zim` | Pilot has z16–17 LiDAR vs state z15 |
| `terrazim_us-ut-zion.zim` | `US-UT` | `terrazim_us_ut.zim` | Pilot has z16–17 LiDAR vs state z15 |
| `terrazim_imagery_us-nc-pisgah.zim` | `US-NC` | `nosignal_imagery_us_nc_z13_2026-12.zim` | Pilot has z14–15 NAIP vs z13 |
| `terrazim_imagery_us-ut-bryce.zim` | `US-UT` | `nosignal_imagery_us_ut_z13_2026-12.zim` | Pilot has z14–19 NAIP vs z13 |
| `terrazim_imagery_us-ut-zion.zim` | `US-UT` | `nosignal_imagery_us_ut_z13_2026-12.zim` | Pilot has z14–19 NAIP vs z13 |
| `terrazim_trails_us-nc-pisgah.zim` | `US-NC` | `null` | Pilot USFS GeoJSON trails |
| `terrazim_trails_us-ut-bryce.zim` | `US-UT` | `null` | Pilot USFS GeoJSON trails |
| `terrazim_trails_us-ut-zion.zim` | `US-UT` | `null` | Pilot USFS GeoJSON trails |

Canonical packs explicitly **NOT** pilots: `marinezim_us_se_fl_keys_20261214.zim`, `wikipedia_en_medicine_maxi_2026-10.zim`, `openmapzim_world_base.zim`, `openmapzim_viewer.zim`, and `wikivoyage_en_all_maxi_2026-12.zim`.

Existing fields `filename`, `title`, `region`, `project`, `url` (`Option<String>`), `idx_url`, `size_bytes`, `tiers`, `bounds`, `tile_count`, `sha256`, `blake3_root`, and `seeded_sites` (`Vec<String>`) are preserved verbatim.

---

## 3. Native Cross-Platform Disk Space (`src/storage_mgr.rs`)

### 3.1 Removal of `df` Subprocess

`Command::new("df")` is **removed completely**. Disk usage is queried directly via OS syscalls:

```rust
pub fn disk_usage_with_source(path: &Path) -> (u64, u64, &'static str)
pub fn disk_usage_bytes(path: &Path) -> (u64, u64) // delegates to disk_usage_with_source
```

- **Ancestor resolution:** Starting from `path`, walk `path.ancestors()` until finding the first existing directory (so brand-new first-boot directories like `~/Library/Application Support/NoSignalMesh/downloads` still measure the real target volume). Return `(free_bytes, total_bytes, checked_via)` and also expose `find_existing_ancestor(path) -> Option<PathBuf>` for `checked_path`.
- **`#[cfg(unix)]` (`checked_via = "statvfs"`):** Call `libc::statvfs(c_path, &mut stat)`.
  - `unit = if stat.f_frsize > 0 { stat.f_frsize } else { stat.f_bsize }`
  - `free_bytes = (stat.f_bavail as u64).saturating_mul(unit as u64)` (available to unprivileged caller)
  - `total_bytes = (stat.f_blocks as u64).saturating_mul(unit as u64)`
  - Casts carefully handle 32-bit targets (`armv7-unknown-linux-musleabihf`) without overflow.
- **`#[cfg(windows)]` (`checked_via = "win32_get_disk_free_space_ex"`):** Direct `extern "system"` FFI declaration to `kernel32.dll` `GetDiskFreeSpaceExW(lpDirectoryName, lpFreeBytesAvailableToCaller, lpTotalNumberOfBytes, lpTotalNumberOfFreeBytes)` using UTF-16 null-terminated path (`OsStrExt::encode_wide`).
  - Returns `(free_bytes_available_to_caller, total_number_of_bytes, "win32_get_disk_free_space_ex")`.
- **Fallback (`checked_via = "fallback"`):** If no ancestor exists or syscall fails, returns `(0, 0, "fallback")` without panicking.

---

## 4. Pre-Flight Drive Space & Budget API

### 4.1 Byte Accounting & Verdict Rules

Constants:

- `DEFAULT_SAFETY_RESERVE_MIB: u64 = 2048` (`2 GiB`)
- `DEFAULT_MAX_STAGING_MIB: u64 = 256` (`256 MiB`)
- Binary GB conversion (consistent with Phase 1): `1 GB = 1024 MiB` (`50 GB = 51200 MiB`).

Deterministic calculation:

1. **Net-new deduplication:** For each resolved pack, check whether it is already complete locally (matching `blake3_root` or `filename` in `blob_store` / `seeded_names` / existing `.zim` in `downloads_dir` with matching `size_bytes`).
   - Already present -> counted in `already_seeded_count` and `already_seeded_bytes`, excluded from `net_new_bytes`.
   - Missing / incomplete -> counted in `net_new_pack_count` and `net_new_bytes`.
   - In `mode == "polygon_slice"`: `net_new_bytes = slice_estimate_bytes.unwrap_or(0)`, `net_new_pack_count = if net_new_bytes > 0 { 1 } else { 0 }`.
2. **Sidecar overhead (`sidecar_overhead_bytes`):**
   - For `polygon_slice`: `0` (unless explicit sidecar requested).
   - For each net-new pack: `pack.sidecar_bytes` if present; else if `filename` ends with `.zim`, estimate `min(max(pack.size_bytes / 100, 65_536), 67_108_864)` (`1%`, clamped `64 KiB..=64 MiB`).
3. **Temp staging buffer (`temp_staging_bytes`):**
   - `0` when `net_new_bytes == 0`.
   - For `polygon_slice`: `min(net_new_bytes, 64 * 1024 * 1024)`.
   - Otherwise: `min(largest_single_net_new_pack_bytes, DEFAULT_MAX_STAGING_MIB * 1024 * 1024)`.
4. **Total required:** `total_required_bytes = net_new_bytes + sidecar_overhead_bytes + temp_staging_bytes`.
5. **Safety reserve (`safety_reserve_bytes`):**
   - If request specifies `safety_reserve_mib`: use `safety_reserve_mib * 1024 * 1024` verbatim.
   - Else: `min(DEFAULT_SAFETY_RESERVE_MIB * 1024 * 1024, disk_total_bytes / 10)` when `disk_total_bytes > 0` (so tiny test volumes do not spuriously fail a 2 GiB default reserve), or `DEFAULT_SAFETY_RESERVE_MIB * 1024 * 1024` when `disk_total_bytes == 0`.
6. **Disk & cap comparison:**
   - `usable_disk_bytes = disk_free_bytes.saturating_sub(safety_reserve_bytes)`
   - `projected_free_after_bytes: i64 = (disk_free_bytes as i128 - total_required_bytes as i128).clamp(i64::MIN as i128, i64::MAX as i128) as i64`
   - `storage_cap_bytes = if storage_cap_gb == 0.0 { 0 } else { max_storage_mib * 1024 * 1024 }`
   - `used_bytes = blob_store.total_data_bytes()`
7. **Verdict precedence (strict):**
   1. **`blocked_insufficient_disk`** (`can_start: false`): `disk_total_bytes > 0 && total_required_bytes > disk_free_bytes` (physically exceeds drive free space — **never overridable** by `allow_low_headroom`).
   2. **`blocked_storage_cap`** (`can_start: false`): `storage_cap_bytes > 0 && (used_bytes + total_required_bytes) > storage_cap_bytes` (exceeds user storage cap — user must raise cap or deselect packs).
   3. **`warning_low_headroom`** (`can_start: true`): fits on disk and inside cap, BUT `disk_total_bytes > 0 && total_required_bytes > usable_disk_bytes` (dips into `safety_reserve_bytes`). Requires explicit `allow_low_headroom: true` in `POST /api/mesh/quickstart`.
   4. **`ok`** (`can_start: true`): passes all checks with full safety reserve intact.

### 4.2 `POST /api/mesh/storage/preflight`

Protected when `auth_required`; localhost-trusted on loopback (and subject to DNS rebinding `403 HOST_FORBIDDEN` check).

**Request JSON:**

```json
{
  "mode": "regions",
  "preset_id": null,
  "selected_packs": ["nosignal_terrain_us-ut-zion.zim"],
  "regions": ["us-ut-zion"],
  "include_legacy_pilots": false,
  "slice_estimate_bytes": null,
  "storage_cap_gb": 50,
  "safety_reserve_mib": 2048
}
```

- All fields except `storage_cap_gb` are optional (`mode` defaults to `"regions"` if `selected_packs`/`regions` present, else `"preset"` or auto-fit).
- Invalid `storage_cap_gb` (negative/NaN/inf), unsafe pack names (path traversal), or unknown `preset_id`/`mode` return `422 Unprocessable Entity`.

**Response — `200 OK` (`nosignalmesh.preflight.v1`):**

```json
{
  "schema": "nosignalmesh.preflight.v1",
  "mode": "regions",
  "verdict": "ok",
  "can_start": true,
  "pack_count": 1,
  "already_seeded_count": 0,
  "net_new_pack_count": 1,
  "selected_total_bytes": 23068672,
  "already_seeded_bytes": 0,
  "net_new_bytes": 23068672,
  "sidecar_overhead_bytes": 262144,
  "temp_staging_bytes": 23068672,
  "total_required_bytes": 46399488,
  "storage_cap_bytes": 53687091200,
  "disk_free_bytes": 120000000000,
  "disk_total_bytes": 500000000000,
  "safety_reserve_bytes": 2147483648,
  "usable_disk_bytes": 117852516352,
  "projected_free_after_bytes": 119953600512,
  "checked_path": "/Users/alice/Library/Application Support/NoSignalMesh/downloads",
  "checked_via": "statvfs",
  "warnings": [],
  "remediation_hints": [],
  "excluded_pilot_duplicates": []
}
```

- `verdict` enum: `"ok" | "warning_low_headroom" | "blocked_storage_cap" | "blocked_insufficient_disk"`.
- `checked_via` enum: `"statvfs" | "win32_get_disk_free_space_ex" | "fallback"`.
- `remediation_hints`: structured plain-English strings (e.g., `"Raise storage cap to 75 GB"`, `"Switch to Custom Area Slice to download < 100 MB instead of 18.4 GB"`, `"Free at least 4.2 GB on /data"`).

### 4.3 Hard Server-Side Gate in `POST /api/mesh/quickstart`

Extends Phase 1 `QuickstartRequest` (100% backward-compatible):

```json
{
  "mode": "regions",
  "preset_id": null,
  "storage_cap_gb": 50,
  "selected_packs": ["nosignal_terrain_us-ut-zion.zim"],
  "regions": [],
  "include_legacy_pilots": false,
  "allow_low_headroom": false,
  "safety_reserve_mib": null,
  "slice_estimate_bytes": null,
  "start_seeding": true
}
```

Before updating policy or enqueuing **any** download job, `handle_quickstart` evaluates the exact same pre-flight function:

- `verdict == "blocked_insufficient_disk"` -> **`507 Insufficient Storage`** with `{"error": "...", "code": "INSUFFICIENT_DISK_SPACE", "preflight": { ... }}` (`allow_low_headroom` has **zero** effect).
- `verdict == "blocked_storage_cap"` -> **`507 Insufficient Storage`** with `{"error": "...", "code": "STORAGE_BUDGET_EXCEEDED", "budget_bytes": ..., "used_bytes": ..., "requested_bytes": ..., "remaining_bytes": ..., "preflight": { ... }}`.
- `verdict == "warning_low_headroom"` and `!allow_low_headroom` -> **`507 Insufficient Storage`** with `{"error": "...", "code": "INSUFFICIENT_DISK_SPACE", "preflight": { ... }}` (UI displays amber confirmation checkbox to retry with `allow_low_headroom: true`).
- `verdict == "ok"` or (`verdict == "warning_low_headroom" && allow_low_headroom`) -> proceeds to update policy/cap and enqueue prioritized download jobs (`202 Accepted` or `200 OK` if `enqueued_count == 0`).

### 4.4 Enriched `GET /api/mesh/storage`

Preserves all existing fields and adds top-level fields:

```json
{
  "disk_free_bytes": 120000000000,
  "disk_total_bytes": 500000000000,
  "safety_reserve_bytes": 2147483648,
  "usable_disk_bytes": 117852516352,
  "checked_via": "statvfs"
}
```

### 4.5 Custom Area Slice Integration (`POST /api/remote/*`)

Reuses existing endpoints under localhost-trusted / admin auth:

- `POST /api/remote/idx/inspect` — loads remote `.zim.idx` metadata, bounds, tiers, and `remote_zim_size_bytes`.
- `POST /api/remote/slice/estimate` — computes exact byte range estimate for `bbox` or `bullseye` radius (`lat`, `lon`, `radius_km`) vs full remote archive size.
- `POST /api/remote/slice/pull` — runs the same native disk-space pre-flight against the estimated slice byte size BEFORE creating output files; returns `507 INSUFFICIENT_DISK_SPACE` if physically unable to fit.

---

## 5. Embedded ReUI / Impeccable Web UI Contract (`apps/nosignalmesh-ui/`)

- **Build output:** React 19 + Tailwind CSS v4 + ReUI registry tokens bundled via Vite + `vite-plugin-singlefile` into `rust/openmapzim-iroh/assets/webui.html`.
- **Target budget:** `<= 500 KiB` uncompressed single HTML file, zero external CDNs/fonts/scripts/images, strict `WEBUI_CSP`.
- **Required views:**
  1. **4-mode selector:** Quick Start (`preset`), States & Regions (`regions` Data Grid with *"Hide early test duplicates"* switch ON by default, category chips, sort, per-pack "Already on disk" checkmarks), Custom Area Slice (`polygon_slice` bbox/radius estimator + savings % + pull CTA), Data Hoarder (`data_hoarder` canonical count/GB/time + high-impact confirmation).
  2. **Persistent Pre-Flight Drive Space bar:** Always visible; live-calls `POST /api/mesh/storage/preflight` on selection or storage slider change; renders segmented bar (`Already Used`, `Net-New Selection`, `Sidecars/Staging`, `Safety Reserve`, `Free Remaining`) against actual drive free space and storage cap slider (default `50 GB`).
  3. **Semantic verdict states:** `ok` (emerald, CTA enabled), `warning_low_headroom` (amber alert + *"Proceed with low disk headroom"* checkbox -> `allow_low_headroom: true`), `blocked_storage_cap` / `blocked_insufficient_disk` (crimson alert, CTA disabled, 1-click remediation buttons: *"Raise cap to X GB"*, *"Switch to Custom Area Slice"*, *"Free X.X GB on drive"*).
  4. **Preserved Phase 1 features:** Live swarm/jobs/inventory polling, Pair Phone QR (`GET /api/mesh/qr`), login + first-boot password change modals, `403 HOST_FORBIDDEN` DNS-rebinding banner, clean **NoSignalMesh** branding (zero `TerraZIM` UI copy).
