# NoSignalMesh Guided Downloads & Native Disk Pre-Flight Validation Specification

- **Document Status:** Canonical v1.0 (Phase 2)
- **Test IDs:** `GD-01` through `GD-24`
- **Extends:** [Binary Validation Spec (`NOSIGNALMESH_BINARY_VALIDATION_SPEC.md`)](NOSIGNALMESH_BINARY_VALIDATION_SPEC.md) (`NB-01`..`NB-28`)
- **Companion Docs:** [Plan (`NOSIGNALMESH_GUIDED_DOWNLOADS_PLAN.md`)](NOSIGNALMESH_GUIDED_DOWNLOADS_PLAN.md) · [Technical Specification (`NOSIGNALMESH_GUIDED_DOWNLOADS_SPEC.md`)](NOSIGNALMESH_GUIDED_DOWNLOADS_SPEC.md)

---

## 1. Execution Layers

| Layer | Runner / Location | Test IDs |
| :--- | :--- | :--- |
| Rust unit & Axum integration tests (`cargo test`) | Local macOS + CI | `GD-01` – `GD-19` |
| Embedded ReUI single-file UI build, CSP & screenshot audit | Vite + `src/webui.rs` + headless Chrome | `GD-20` – `GD-22` |
| Live cross-platform & container verification (no `df`) | Docker `linux/arm/v7` + macOS/Linux host | `GD-23` – `GD-24` |

---

## 2. Numbered TDD Test Matrix (`GD-01` – `GD-24`)

### Group A — Native OS Disk Space Syscalls (`GD-01` – `GD-05`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`GD-01`** | **Unix `statvfs` native query:** Call `disk_usage_with_source(temp_dir)` on macOS/Linux. | Returns `(free, total, "statvfs")` with `total > 0`, `free > 0`, `free <= total`. |
| **`GD-02`** | **Non-existent ancestor walk:** Pass a deeply nested non-existent directory (`<temp>/a/b/c/downloads`). | Walks `path.ancestors()` to nearest existing directory (`<temp>`), returns identical volume `(free, total, "statvfs")`, and `checked_path` points to existing ancestor. |
| **`GD-03`** | **Windows `GetDiskFreeSpaceExW` parity:** Compile `x86_64-pc-windows-gnu` and `aarch64-pc-windows-gnullvm` targets and verify `#[cfg(windows)]` FFI path uses `kernel32.dll` `GetDiskFreeSpaceExW` returning `checked_via = "win32_get_disk_free_space_ex"`. | Compiles cleanly with zero external Windows crates; marked `untested_on_hardware` pending physical Windows run. |
| **`GD-04`** | **Zero `df` subprocess verification:** Inspect `src/storage_mgr.rs` disk-space functions and run inside an environment with empty `PATH` (no `df`). | Zero `Command::new("df")` calls exist; `disk_usage_with_source()` still returns real `(free, total, "statvfs")`. |
| **`GD-05`** | **Unresolvable/error fallback:** Call `disk_usage_with_source()` on a synthetic unresolvable relative/non-existent path with no valid ancestor. | Does not panic; returns `(0, 0, "fallback")` cleanly. |

### Group B — Catalog Deduplication Metadata & Inference (`GD-06` – `GD-10`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`GD-06`** | **Extended metadata deserialization:** Parse a `nosignal.catalog.v1` pack containing `category`, `region_group`, `state_code`, `bbox`, `is_duplicate_pilot`, `superseded_by`, `sliceable`, and `sidecar_bytes`. | All 8 fields deserialize verbatim alongside existing Phase 1 fields (`url`, `seeded_sites`, etc.). |
| **`GD-07`** | **Backward-compatible fallback inference:** Parse an older catalog pack omitting all 8 optional Phase 2 fields (e.g., `nosignal_terrain_us-ut-zion.zim` with `idx_url` and `bounds`). | `infer_metadata()` populates `category: "terrain"`, `state_code: "UT"`, `region_group: "us-west"`, `bbox` from `bounds`, `sliceable: true`, `is_duplicate_pilot: false`. |
| **`GD-08`** | **Category normalization:** Verify inference for `basemap`, `terrain`, `imagery`, `marinezim`, `trails`, `streetzim`, `hamzim`/knowledge, and `viewer`/apps filenames. | Each maps cleanly into the 8-value canonical `category` enum (`basemap`, `terrain`, `imagery`, `marine`, `trails`, `streets`, `knowledge`, `apps`). |
| **`GD-09`** | **Pilot duplicate detection:** Supply explicit `is_duplicate_pilot: true` + `superseded_by: "nosignal_terrain_us-ut.zim"` and fallback filenames (`*_pilot.zim`, `*_test.zim`). | Both flagged `is_duplicate_pilot == true`; `excluded_pilot_duplicates[]` records excluded pack names accurately. |
| **`GD-10`** | **Non-spatial sliceable flag:** Verify `knowledge` / `apps` / packs without `idx_url` or spatial tiers. | `sliceable == false`. |

### Group C — Pre-Flight API & Net-New Deduplication (`GD-11` – `GD-15`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`GD-11`** | **`POST /api/mesh/storage/preflight` `ok` verdict:** Request a small unseeded pack with ample disk space and `storage_cap_gb: 50`. | Returns `200 OK`, `schema: "nosignalmesh.preflight.v1"`, `verdict: "ok"`, `can_start: true`, exact `checked_via: "statvfs"`, non-zero `sidecar_overhead_bytes` and `temp_staging_bytes`. |
| **`GD-12`** | **Already-seeded deduplication:** Seed a pack in `blob_store` / `downloads_dir`, then run pre-flight selecting it plus one new pack. | `already_seeded_count == 1`, `net_new_pack_count == 1`, `already_seeded_bytes` equals seeded pack size, `net_new_bytes` equals only the new pack. |
| **`GD-13`** | **Low headroom & reserve math:** Request pack(s) where `disk_free_bytes >= total_required_bytes > usable_disk_bytes` (using explicit `safety_reserve_mib`). | Returns `verdict: "warning_low_headroom"`, `can_start: true`, non-empty `warnings[]` and `remediation_hints[]`. |
| **`GD-14`** | **Enriched `GET /api/mesh/storage`:** Call `GET /api/mesh/storage` on loopback. | Preserves all existing keys AND includes top-level `disk_free_bytes`, `disk_total_bytes`, `safety_reserve_bytes`, `usable_disk_bytes`, `checked_via`. |
| **`GD-15`** | **Pre-flight security boundary:** Call `POST /api/mesh/storage/preflight` on (a) loopback with `Host: evil.attacker.com`; (b) non-loopback `0.0.0.0` bind without auth. | (a) Returns `403 HOST_FORBIDDEN`. (b) Returns `401 AUTH_REQUIRED`. |

### Group D — Hard `quickstart` Gate & All 4 Guided Modes (`GD-16` – `GD-19`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`GD-16`** | **`blocked_insufficient_disk` hard block (non-overridable):** Call `POST /api/mesh/quickstart` with total required bytes exceeding real `disk_free_bytes` AND `allow_low_headroom: true`. | Returns **`507 Insufficient Storage`** with `code: "INSUFFICIENT_DISK_SPACE"` and embedded `preflight` (`verdict: "blocked_insufficient_disk"`); **zero** jobs enqueued; policy unchanged. |
| **`GD-17`** | **`warning_low_headroom` confirmation gate:** Call `POST /api/mesh/quickstart` dipping into `safety_reserve_bytes` first with `allow_low_headroom: false`, then `true`. | First call returns `507 INSUFFICIENT_DISK_SPACE` (`warning_low_headroom`); second call with `allow_low_headroom: true` succeeds (`202`/`200`). |
| **`GD-18`** | **`preset` & `data_hoarder` pilot exclusion:** Call pre-flight/quickstart with (a) `mode: "preset", preset_id: "world_basemap"`; (b) `mode: "preset", preset_id: "bogus"`; (c) `mode: "data_hoarder", include_legacy_pilots: false` vs `true`. | (a) Selects only `basemap` packs. (b) Returns `422 INVALID_PRESET_ID`. (c) Default excludes `is_duplicate_pilot: true` and lists them in `excluded_pilot_duplicates[]`; opt-in includes them. |
| **`GD-19`** | **`polygon_slice` pre-flight & storage cap block:** Call pre-flight with `mode: "polygon_slice", slice_estimate_bytes: 50_000_000` (fits in 50 MB / 1 GB cap) vs `slice_estimate_bytes` exceeding `storage_cap_gb: 1`, and verify `POST /api/remote/slice/pull` runs disk pre-flight before writing. | Small slice returns `ok` (`net_new_bytes == 50_000_000`, `sidecar_overhead_bytes == 0`); oversized slice returns `blocked_storage_cap` / `507 INSUFFICIENT_DISK_SPACE` before writing files. |

### Group E — Embedded ReUI / Impeccable Web UI (`GD-20` – `GD-22`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`GD-20`** | **Single-file bundle, size & CSP check:** Build `apps/nosignalmesh-ui/` into `rust/openmapzim-iroh/assets/webui.html` and run `src/webui.rs` unit tests. | Single HTML file (`<= 500 KiB` target uncompressed), `200 OK`, exact `WEBUI_CSP`, `nosniff`, `no-store`, zero external `http://`/`https://` `<script>`/`<link>`/`<img>`/font URLs, zero `TerraZIM` UI copy. |
| **`GD-21`** | **4-mode & pre-flight UI screenshot verification (`1440×900` & `1280×800`):** Render in headless Chrome with real `WEBUI_CSP` header and `#225`/`GD` JSON fixtures. | Zero console errors, zero blocked CSP violations, zero external network requests. Visually verify Quick Start (`ok`), States & Regions Data Grid (with duplicate toggle ON) + Custom Area Slice estimator, and Data Hoarder (`blocked_insufficient_disk` alert + remediation buttons). |
| **`GD-22`** | **Auth & DNS-rebinding UX parity:** Render unauthenticated `auth_required` state and `403 HOST_FORBIDDEN` banner. | Login modal, first-boot password rotation modal, and DNS-rebinding warning banner all render crisply and remain keyboard accessible. |

### Group F — Cross-Platform & Live Integration (`GD-23` – `GD-24`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`GD-23`** | **Docker `linux/arm/v7` container WITHOUT `df`:** Mount static `armv7-unknown-linux-musleabihf` binary into bare `scratch` (or minimal container with `df` absent/removed). | `--print-version-json`, `GET /api/mesh/health`, `GET /api/mesh/storage`, and `POST /api/mesh/storage/preflight` succeed returning real `disk_free_bytes > 0`, `disk_total_bytes > 0`, and **`checked_via: "statvfs"`**. |
| **`GD-24`** | **Live macOS/Linux pre-flight + slice workflow:** Run released binary against live `https://bootstrap.nosignalmaps.com/v1/bootstrap.json` & 130-pack `catalog.json`. | `GET /api/mesh/storage` reports real host volume bytes via `statvfs`; `POST /api/mesh/storage/preflight` accurately handles `data_hoarder` (~743 GB) vs `world_basemap` (~12 MB) and `polygon_slice` estimate against real `.zim.idx` metadata. |

---

## 3. Pass Criteria

- All `GD-01`..`GD-24` pass (with `GD-03` compile-verified and explicitly flagged `untested_on_hardware` pending physical Windows execution).
- All Phase 1 `NB-01`..`NB-28` tests remain green with zero regressions.
- Zero `df` subprocess invocations remain in `storage_mgr.rs`.
