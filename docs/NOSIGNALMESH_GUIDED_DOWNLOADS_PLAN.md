# NoSignalMesh Guided Downloads & Native Disk Pre-Flight Plan

- **Document Status:** Canonical v1.0 (Phase 2)
- **Branch:** `feat/nosignalmesh-cross-binary`
- **Extends:** [Binary Plan (`NOSIGNALMESH_BINARY_PLAN.md`)](NOSIGNALMESH_BINARY_PLAN.md) · [Binary Spec (`NOSIGNALMESH_BINARY_SPEC.md`)](NOSIGNALMESH_BINARY_SPEC.md)
- **Companion Docs:** [Technical Specification (`NOSIGNALMESH_GUIDED_DOWNLOADS_SPEC.md`)](NOSIGNALMESH_GUIDED_DOWNLOADS_SPEC.md) · [Validation Specification (`NOSIGNALMESH_GUIDED_DOWNLOADS_VALIDATION_SPEC.md`)](NOSIGNALMESH_GUIDED_DOWNLOADS_VALIDATION_SPEC.md)

---

## 1. Objective

Make `nosignalmesh-node` effortless and **crash-proof for both novices and data hoarders** by adding:

1. **Four Guided Download Modes** (`preset`, `regions`, `polygon_slice`, `data_hoarder`) so users can pick a 12 MB world map, a single state, a custom radius/bbox slice from a multi-GB archive, or the entire canonical library without guessing filenames.
2. **Cross-Platform Native Disk-Space Pre-Flight** powered by OS syscalls (`libc::statvfs` on Unix, `kernel32.dll` `GetDiskFreeSpaceExW` on Windows — **zero `df` subprocesses**) with a hard server-side gate before any download starts.
3. **Catalog Deduplication Metadata** so early test / small sub-area pilot packs are hidden by default (`is_duplicate_pilot: true`) and never accidentally double-downloaded by novices or `data_hoarder` mode.
4. **Upgraded Single-File Embedded Console (`apps/nosignalmesh-ui/`)** built with React 19, Tailwind CSS v4, and ReUI patterns compiled via `vite-plugin-singlefile` into `rust/openmapzim-iroh/assets/webui.html` — preserving zero external CDNs, zero external fonts, and strict `WEBUI_CSP`.

## 2. Explicit Scope Boundaries

- **In scope:**
  - `rust/openmapzim-iroh/src/storage_mgr.rs`: native `statvfs` / `GetDiskFreeSpaceExW` disk usage with ancestor walk and `disk_usage_with_source()`, removing the `Command::new("df")` subprocess.
  - `rust/openmapzim-iroh/src/bootstrap_client.rs`: optional catalog metadata fields (`category`, `region_group`, `state_code`, `bbox`, `is_duplicate_pilot`, `superseded_by`, `sliceable`, `sidecar_bytes`) with deterministic fallback inference for older manifests.
  - `rust/openmapzim-iroh/src/sidecar.rs`: `POST /api/mesh/storage/preflight`, hard pre-flight gate inside `POST /api/mesh/quickstart`, enriched `GET /api/mesh/storage`, and pre-flight check ahead of `POST /api/remote/slice/pull`.
  - `apps/nosignalmesh-ui/` -> `rust/openmapzim-iroh/assets/webui.html` + `rust/openmapzim-iroh/src/webui.rs`: 4-mode selector, persistent segmented drive-space bar, remediation controls, live telemetry, QR pairing, and auth modals.
  - `GD-01`..`GD-24` TDD and live verification (including Docker `linux/arm/v7` container WITHOUT `df` to prove native `statvfs`).
- **Out of scope:**
  - Mutating or deleting existing archives on Cloudflare R2, primary/secondary/edge seeders, or Google Drive (audited read-only separately by `zim-dedup-auditor`).
  - Breaking any Phase 1 endpoint, CLI flag, `nosignalmesh.release-manifest.v1` schema, or legacy `/sidecar/*` contract.
  - Introducing runtime CDN dependencies, external fonts, or un-inlined JS/CSS assets into the embedded Web UI.

## 3. Work Packages

| Work Package | Owner | Files Owned | Deliverable |
| :--- | :--- | :--- | :--- |
| **GD-WP1: Specs & Contracts** | `spec-architect` | `docs/NOSIGNALMESH_GUIDED_DOWNLOADS_{PLAN,SPEC,VALIDATION_SPEC}.md` | Canonical 4-mode, pre-flight, native syscall, catalog metadata schemas & `GD-01..GD-24`. |
| **GD-WP2: Rust Native Disk & Pre-Flight** | `rust-bootstrap-core` | `Cargo.toml`, `Cargo.lock`, `src/{storage_mgr,bootstrap_client,sidecar,remote_range}.rs` | `statvfs`/`GetDiskFreeSpaceExW`, `CatalogPack` metadata + inference, `POST /api/mesh/storage/preflight`, hard `quickstart` gate, enriched `GET /api/mesh/storage`. |
| **GD-WP3: Embedded ReUI Console** | `embedded-ui` | `apps/nosignalmesh-ui/*`, `rust/openmapzim-iroh/assets/webui.html`, `rust/openmapzim-iroh/src/webui.rs` | 4-mode guided UI + persistent segmented drive bar + semantic alerts + `1440×900`/`1280×800` screenshots. |
| **GD-WP4: Dedup Audit (Read-Only)** | `zim-dedup-auditor` | `docs/ZIM_DEDUP_AND_CATALOG_AUDIT.md` + operator artifact | Exact `is_duplicate_pilot` list & canonical category/region taxonomy across R2 and 3 homelab sites. |
| **GD-WP5: Cross-Build & Live QA** | `cross-build-qa` | `scripts/build_nosignalmesh_release.sh`, `.forgejo/workflows/nosignalmesh-release.yml`, validation report | 7-target rebuild, Docker `linux/arm/v7` test without `df`, live pre-flight/slice check, PR. |

## 4. Rollout & Acceptance Criteria

1. Zero `df` subprocess calls remain in `disk_usage_bytes()` / `disk_usage_with_source()`; verified on Unix (`statvfs`), Windows compilation (`GetDiskFreeSpaceExW`), and minimal `linux/arm/v7` container lacking `df`.
2. `POST /api/mesh/storage/preflight` returns exact net-new bytes (deduplicated against already-seeded packs), sidecar/staging overhead, safety reserve, and actionable verdict.
3. `POST /api/mesh/quickstart` refuses to enqueue jobs when `blocked_insufficient_disk` or `blocked_storage_cap` (returning `507`), and requires explicit `allow_low_headroom: true` for `warning_low_headroom`.
4. Embedded `webui.html` compiles to a single offline HTML file (`<= 500 KiB` target uncompressed) passing `WEBUI_CSP`, zero external asset checks, and visual inspection across all 4 modes and pre-flight states.
5. All Phase 1 tests (`NB-01`..`NB-28`) and Phase 2 tests (`GD-01`..`GD-24`) pass (with Windows execution disclosed as `untested_on_hardware`).
