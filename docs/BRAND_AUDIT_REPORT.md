# NoSignalMaps & NoSignalMesh Brand Audit Report

**Audit Date:** 2026-12-19  
**Release Alignment:** Breaking renames deferred to the standalone crate extraction / `v2.0` release  
**Canonical Naming Reference:** [`docs/BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md)

This report records the repository-wide case-insensitive scan for legacy `openmapzim` / `terrazim` brand identifiers (excluding `.git/`, `target/`, `.venv/`, `node_modules/`, `.gcp_reports/`, and this report itself), classifies every remaining match into three buckets, and lists the exact safe user-facing cleanups applied in this pass.

---

## 1. Scan Summary (Exact Counts)

**Scan scope:** `566` UTF-8 text files scanned (`8,738` binary/non-UTF-8 files skipped).  
**Excluded directories:** `.git/`, `target/`, `.venv/`, `node_modules/`, `.gcp_reports/`.  
**Excluded file:** `docs/BRAND_AUDIT_REPORT.md` (self-exclusion).

| Search Term (case-insensitive) | Pre-Cleanup Files | Pre-Cleanup Occurrences | Post-Cleanup Files | Post-Cleanup Occurrences | Delta Notes |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `openmapzim-iroh` | 63 | 258 | 60 | 255 | `-4` stale refs removed (`site/mesh/index.html`, `site/architecture.html`, `docs/NOSIGNALMESH_GUIDE.md`); `+1` forbidden-token assertion in `tests/test_branding_consistency.py` |
| `openmapzim-node` | 47 | 189 | 47 | 189 | Unchanged (Bucket A compat layer / Bucket C internal service name) |
| `openmapzim` *(substring, includes above)* | 155 | 1,555 | 154 | 1,552 | `-4` stale refs removed; `+1` assertion token (`site/architecture.html` dropped to 0 matches) |
| `terrazim-slicer` | 30 | 89 | 30 | 89 | Unchanged (Bucket A `mesh.js` protocol check / Bucket C Docker service name) |
| `TerraZIM Drop` | 2 | 3 | 3 | 4 | `+1` forbidden-token assertion in `tests/test_branding_consistency.py`; remaining hits in `docs/BACKLOG.md` (2) and `okf/architecture/storage-and-benchmarks.md` (1) |
| `terrazim://` | 10 | 15 | 10 | 16 | `+1` concurrent legacy-URI test added in `rust/openmapzim-iroh/src/ticket.rs` *(plus newly landed `docs/FIELD_MISSION_DROP_*.md` specs outside this audit's write scope)* |
| `openmapzim://` | 23 | 35 | 23 | 35 | Unchanged (Bucket A dual-accept URI scheme) |
| **Unique files matching any term** | **159** | — | **158** | — | `site/architecture.html` cleared completely |

### Post-Cleanup `openmapzim` Breakdown by Top-Level Directory (Baseline Snapshot)

| Directory | Files | Occurrences | Primary Classification |
| :--- | :---: | :---: | :--- |
| `docs/` | 31 | 447 | Bucket A (compat tables/specs), Bucket C (historical specs & `v2.0` crate extraction). *Note: concurrent `docs/FIELD_MISSION_DROP_*.md` additions raised live count to `34` files / `459` occurrences.* |
| `okf/` | 23 | 303 | Bucket C (historical logs, architecture snapshots, roadmap docs) |
| `deploy/` | 10 | 162 | Bucket C (`docker-compose.yml`, `Dockerfile.iroh`, `nginx.conf`) |
| `terrazim/` | 16 | 152 | Bucket A (Python `terrazim` package & dual-accept aliases) + Bucket C (`OPENMAPZIM_*` env vars) |
| `tests/` | 28 | 150 | Bucket A (compat tests) + Bucket C (test paths referencing `rust/openmapzim-iroh/`) |
| `site/` | 4 | 115 | **109** in pre-generated `site/diagrams/terrazim-architecture-brief.html` (Bucket C regen); **6** intentional compat/env-var lines across `site/mesh/` (Bucket A/C) |
| `rust/` | 11 | 76 | Bucket A (`openmapzim_iroh` crate & dual-accept URIs/ALPNs) + Bucket C (directory rename + env vars) |
| `.archify/` | 6 | 73 | Bucket C (generated Archify snapshot artifacts) |
| `viewer/` | 12 | 38 | Bucket A (dual-accept `openmapzim_viewer*.zim`, `terrazim://`, `window.__TERRAZIM_DEMO__`) |
| `apps/` | 8 | 26 | Bucket A (mobile compat imports & loopbacks) + Bucket C (rename alongside UniFFI) |
| `scripts/` | 2 | 6 | Bucket C (`export_public_repo.sh`, `run_live_3site_mesh_validation.py`) |
| `(root)` (`PRODUCT.md`) | 1 | 1 | Bucket C (legacy reference in product note) |
| `dist/` | 1 | 1 | Bucket C (pre-built demo bundle) |
| `.pytest_cache/` | 1 | 2 | Ephemeral local pytest cache (not committed) |

---

## 2. Bucket A — Intentional Backwards-Compatibility Aliases

Per [`docs/BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md) Section 5, these identifiers are **intentionally kept and dual-accepted** so existing regional `.zim` archives, running mesh nodes, field scripts, and UniFFI bindings continue to work without rebuilding archives or breaking API contracts. All runtimes emit canonical `NoSignalMaps` / `NoSignalMesh` identifiers by default.

| Surface | Canonical (Emitted) | Legacy Alias (Intentionally Kept) | Where Preserved |
| :--- | :--- | :--- | :--- |
| Rust library crate & UniFFI | `nosignalmesh-node` (binary) | `rust/openmapzim-iroh/` + `openmapzim_iroh` lib crate + `openmapzim-iroh` compat bin alias | `rust/openmapzim-iroh/Cargo.toml`, `src/main.rs`, `tests/test_branding_consistency.py` |
| Python package & CLI | `nosignalmaps-forge`, `nosignalmaps-slicer` | `terrazim` package & CLI entry point | `pyproject.toml`, `terrazim/` (16 files) |
| Peer Blob Ticket URI | `nosignalmesh://blob/...` | `openmapzim://blob/...` (and `iroh://...`) | `rust/openmapzim-iroh/src/{sidecar,ticket}.rs`, `terrazim/mesh/{node,sidecar_bridge}.py`, `site/mesh/{index,docs}.html`, `docs/NOSIGNALMESH_{GUIDE,API_REFERENCE}.md` |
| Offline Mission QR URI | `nosignalmaps://m?v=1&d=...` | `terrazim://m?v=1&d=...` | `rust/openmapzim-iroh/src/ticket.rs`, `viewer/src/tools/qr_lite.ts`, `docs/NOSIGNALMESH_API_REFERENCE.md`, `tests/test_mvp_w1_w2.py` |
| QUIC ALPN Protocols | `/nosignalmesh/bao-range/1`, `/nosignalmesh/bwprobe/1` | `/openmapzim/bao-range/1`, `/openmapzim/bwprobe/1` | `rust/openmapzim-iroh/src/{router,policy,seed_gate}.rs`, `docs/NOSIGNALMESH_API_REFERENCE.md` |
| Transport HTTP Header | `X-NoSignal-Transport` | `X-TerraZIM-Transport` | Dual-accept HTTP handlers per `BRAND_ARCHITECTURE.md` §5 |
| Viewer Demo Hook | `window.__NOSIGNALMAPS_DEMO__` | `window.__TERRAZIM_DEMO__` | `viewer/src/` |
| Legacy Pack Filenames | `nosignal_terrain_*.zim`, `nosignal_viewer_core*.zim`, `nosignal_ui_*.zim`, `nosignal_basemap*.zim`, `nosignal_trails*.zim`, `nosignal_imagery*.zim`, `nosignal_lands*.zim`, `nosignal_marine*.zim` | `terrazim_*.zim`, `openmapzim_viewer*.zim`, `openmapzim_world_base.zim`, `openmapzim_basemap*.zim`, `terrazim_trails*.zim`, `terrazim_imagery*.zim`, `terrazim_public_lands*.zim`, `marinezim*.zim` | `terrazim/mesh/inventory.py`, `terrazim/zim/*_pack.py`, `tests/test_branding_consistency.py` |
| Python Compat Service ID Checks | `nosignalmesh-node` | `openmapzim-node` (`:8093` compat layer) & `terrazim-slicer` (`nextHealth.service` guard) | `site/mesh/mesh.js` L1770–L1771, `docs/NOSIGNALMESH_API_REFERENCE.md` L3, `terrazim/mesh/node.py`, `terrazim/mission/server.py` |

**Note on `site/mesh/` remaining `openmapzim` matches (6 total, zero `openmapzim-iroh` / `TerraZIM Drop`):**
- `site/mesh/index.html` (2 matches): `legacy openmapzim://` dual-accept hint (L658, Bucket A) and active env var `OPENMAPZIM_IROH_SIDECAR_URL` (L798, Bucket C).
- `site/mesh/docs.html` (3 matches): active env vars `OPENMAPZIM_RELAY_MODE` (L72) and `OPENMAPZIM_NETWORK_MODE` (L73, Bucket C), and `legacy openmapzim://` dual-accept bullet (L195, Bucket A).
- `site/mesh/mesh.js` (1 `openmapzim-node` + 1 `terrazim-slicer` match): functional `nextHealth.service` equality guards (L1770–L1771, Bucket A).

---

## 3. Bucket B — Fixed Now (Stale User-Facing / Docs / UI Labels)

All safe user-facing stale `openmapzim-iroh` references in `site/` (outside generated Archify snapshots) and `docs/NOSIGNALMESH_*.md` were removed without altering any HTML `id`, `data-testid`, API path, JS variable, env var name, or intentional legacy-alias table:

| File | Line | Before | After |
| :--- | :---: | :--- | :--- |
| `site/mesh/index.html` | 784 | `<!-- Swarm & Privacy Telemetry (Optional Rust openmapzim-iroh Sidecar) -->` | `<!-- Swarm & Privacy Telemetry (Optional Rust nosignalmesh-node Sidecar) -->` |
| `site/mesh/index.html` | 798 | `... on <code>nosignalmesh-node</code> (legacy alias: <code>openmapzim-iroh</code>) to stream ...` | `... on <code>nosignalmesh-node</code> to stream ...` |
| `site/architecture.html` | 55 | `... how the Rust <code>nosignalmesh-node</code> (legacy: <code>openmapzim-iroh</code>) / <code>16 KiB</code> BAO mesh operates ...` | `... how the Rust <code>nosignalmesh-node</code> / <code>16 KiB</code> BAO mesh operates ...` |
| `docs/NOSIGNALMESH_GUIDE.md` | 3 | `**NoSignalMesh** (`nosignalmesh.org`, binary `nosignalmesh-node`, legacy alias `openmapzim-iroh`)` | `**NoSignalMesh** (`nosignalmesh.org`, binary `nosignalmesh-node`)` *(line 5 links directly to `BRAND_ARCHITECTURE.md` for legacy aliases)* |

### FFI & Mobile Companion Rebrand Pass (2026-12-19)

Follow-up canonicalization pass across the Rust UniFFI bridge, iOS/Android companion bundles, and TypeScript client interfaces (keeping internal `cdylib_name = "openmapzim_iroh"` and `_openmapzim._tcp` Bonjour discovery alias for wire/loader compatibility):

| Surface | Previous Identifier | Canonical Identifier | Location |
| :--- | :--- | :--- | :--- |
| iOS XCFramework bundle | `OpenMapZimIrohFFI.xcframework` | `NoSignalMeshFFI.xcframework` | `scripts/build_mobile_uniffi.sh`, `rust/openmapzim-iroh/uniffi.toml` |
| Swift UniFFI module | `openmapzim_iroh.swift` | `NoSignalMesh.swift` (module `NoSignalMesh`, FFI `NoSignalMeshFFI`) | `rust/openmapzim-iroh/uniffi.toml` |
| Kotlin UniFFI package | `uniffi.openmapzim_iroh` | `org.nosignalmesh.ffi` | `rust/openmapzim-iroh/uniffi.toml` |
| UniFFI node object | `TerraZimIrohNode` | `NoSignalMeshNode` *(Rust compat alias retained internally)* | `rust/openmapzim-iroh/src/uniffi_api.rs`, `apps/mobile-companion/src/private_sync_client.ts` |
| iOS & Android app / task IDs | `org.terrazim.companion` (`.offpeaksync`, `.zimdownload`, `.drop.*`, `.action.*`) | `org.nosignalmaps.app` | `apps/mobile-companion/ios/App/App/Info.plist`, `BackgroundSyncScheduler.swift`, `BackgroundZimDownloader.swift`, `NoSignalDropManager.swift`, `apps/mobile-companion/android/`, `apps/mobile-companion/src/origin_catalog.ts`, `apps/mobile-companion/README.md` |
| iOS Bonjour services | `_nosignaldrop._tcp`, `_openmapzim._tcp` | `_nosignaldrop._tcp`, `_nosignalmesh._tcp`, `_openmapzim._tcp` *(legacy alias kept)* | `apps/mobile-companion/ios/App/App/Info.plist` |

**Regression guard added in `tests/test_branding_consistency.py`:**
- `test_no_stale_legacy_brand_leaks_in_mesh_ui` asserts neither `openmapzim-iroh` nor `TerraZIM Drop` (case-insensitive) appears in `site/mesh/index.html`, `site/mesh/docs.html`, or `site/mesh/mesh.js`.
- `test_brand_audit_report_exists_with_three_buckets` asserts this report exists with all three bucket headings.
- `test_ffi_and_mobile_companion_rebrand_invariants` asserts zero `OpenMapZimIrohFFI` references in `scripts/`, zero `org.terrazim.companion` references in `apps/mobile-companion/{src,ios,android,README.md}` (skipping build caches), and presence of `NoSignalMeshFFI.xcframework` in `scripts/build_mobile_uniffi.sh`.

---

## 4. Bucket C — Deferred Breaking Renames (Standalone Crate Extraction / `v2.0`)

These changes touch directory layouts, public Cargo/UniFFI contracts, container service DNS names, env var defaults, or pre-generated/historical artifacts and are intentionally deferred to the standalone crate extraction / `v2.0` release:

1. **Rust Directory, Crate & Binary Cleanup (`rust/openmapzim-iroh/` → `rust/nosignalmesh-core/`):**
   - Currently `rust/openmapzim-iroh/` is referenced in `60` files (`255` occurrences post-cleanup), including `deploy/Dockerfile.iroh`, `deploy/*-node/docker-compose.yml`, `scripts/export_public_repo.sh`, and Rust integration test suites (`tests/test_m7_mobile_and_iroh.py`, `tests/test_m8_swarm_telemetry.py`, `tests/test_m10_private_sync.py`, `tests/test_rust_mesh_consolidation.py`, `tests/test_byo_cloud_range.py`, `tests/test_seed_gate_runtime.py`, `tests/test_seeder_leaderboard.py`, `tests/test_wave2_challenger_mesh.py`, `tests/test_mesh_extended_features.py`, `tests/test_public_repo_hygiene.py`).
   - Defer until the standalone crate extraction / `v2.0` UniFFI cut so binary targets and mobile bindings move atomically in one versioned change.
2. **Primary Environment Variables (`OPENMAPZIM_*` → `NOSIGNAL_*` with legacy fallback):**
   - `23` distinct `OPENMAPZIM_*` env vars remain in active code/deploy/docs:
     `OPENMAPZIM_ADVERTISE_ADDR`, `OPENMAPZIM_BLOBS_DIR`, `OPENMAPZIM_CACHE_DIR`, `OPENMAPZIM_CUSTOM_ALPN`, `OPENMAPZIM_CUSTOM_RELAY_TOKEN`, `OPENMAPZIM_CUSTOM_RELAY_URL`, `OPENMAPZIM_DOWNLOADS_DIR`, `OPENMAPZIM_HOST`, `OPENMAPZIM_IROH_LISTEN`, `OPENMAPZIM_IROH_SIDECAR_URL`, `OPENMAPZIM_MAX_STORAGE_MIB`, `OPENMAPZIM_NETWORK_MODE`, `OPENMAPZIM_NODE_URL`, `OPENMAPZIM_PORT`, `OPENMAPZIM_QUIC_BIND`, `OPENMAPZIM_REGIONS_ROOT`, `OPENMAPZIM_RELAY_MODE`, `OPENMAPZIM_RELAY_URL`, `OPENMAPZIM_SEED_GATE_URL`, `OPENMAPZIM_SEED_TOKEN`, `OPENMAPZIM_SITE_NAME`, `OPENMAPZIM_STATE_DIR`, `OPENMAPZIM_STRIP_PRIVATE_ADDRS`.
   - Partial migration already started (`11` `NOSIGNAL_*` vars exist in `rust/` and `terrazim/`: `NOSIGNAL_ADMIN_INIT_PASSWORD`, `NOSIGNAL_AUTH_DISABLED`, `NOSIGNAL_AUTH_ENABLED`, `NOSIGNAL_BAO_RANGE_ALPN`, `NOSIGNAL_BWPROBE_ALPN`, `NOSIGNAL_CACHE_DIR`, `NOSIGNAL_LEADERBOARD_OPT_IN`, `NOSIGNAL_LEADERBOARD_URL`, `NOSIGNAL_RECEIPT_ALPN`, `NOSIGNAL_SITE_NAME`, `NOSIGNAL_STATE_DIR`).
   - In `v2.0`, add `NOSIGNAL_*` primary names with silent `OPENMAPZIM_*` fallback across `rust/`, `terrazim/`, `deploy/`, `site/mesh/docs.html`, `site/mesh/index.html`, and `docs/NOSIGNALMESH_GUIDE.md`.
3. **Internal Docker Service & Proxy DNS Names (`terrazim-slicer`, `openmapzim-node`):**
   - `terrazim-slicer` appears in `30` files (`89` occurrences), notably `deploy/{replica,seeder}-node/docker-compose.yml`, `deploy/{replica,seeder}-node/nginx.conf`, `terrazim/mission/{server,tak_client}.py`, and `tests/test_mesh_api_and_deploy.py` / `tests/test_mesh_dashboard_e2e.py`.
   - Rename `terrazim-slicer` → `nosignalmaps-slicer` and `openmapzim-node` → `nosignalmesh-python-compat` (or retire the Python compat service once fully consolidated into Rust) during the `v2.0` deploy major bump.
4. **Backlog / Historical Docs & Pre-Generated Artifacts:**
   - `TerraZIM Drop` still appears in `docs/BACKLOG.md` (2 hits) and `okf/architecture/storage-and-benchmarks.md` (1 hit) — out of write scope for this audit pass; clean during next docs sweep.
   - `site/diagrams/terrazim-architecture-brief.html` (109 `openmapzim` hits, 37 `openmapzim-iroh`, 25 `openmapzim-node`, 3 `openmapzim://`) and `.archify/` (73 `openmapzim` hits) are **generated Archify Explainer snapshots** (`data-revision="b85f96d6..."`) — regenerate via Archify rather than hand-editing compiled HTML.
   - `okf/log.md` (21 `openmapzim-iroh` hits) and dated spec docs under `docs/` & `okf/` are historical records; update only when superseded.
   - `PRODUCT.md` (1 hit), `apps/mobile-companion/dist/`, `viewer/dist/`, `viewer/dist-ham/`, and `dist/yosemite/` will pick up clean names on their next rebuild/release pass.

---

## 5. Verification

Verified with:
```bash
.venv/bin/pytest -q tests/test_branding_consistency.py tests/test_mesh_tooltips_and_docs.py
# 9 passed (7 in test_branding_consistency.py, 2 in test_mesh_tooltips_and_docs.py)
```
Both test suites pass after all edits above.
