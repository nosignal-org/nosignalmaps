# NoSignalMesh *(formerly TerraZIM)* — Self-Hosted Mesh API & Operator Dashboard Execution Plan

> **Brand Alignment:** Canonical naming (`nosignalmesh-node`, `nosignalmaps-slicer`, `NoSignalMesh Console`) and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical v1.0 (`W5 — MVP`)
- **Scope:** (Self-Hosted Mesh Control & Telemetry Container API across `openmapzim-node` + `terrazim-slicer`) and (Operator P2P / Iroh Statistics & Bandwidth Control Dashboard at `/mesh/`)
- **Companion Docs:** [Implementation Plan (`IMPLEMENTATION_PLAN.md`)](IMPLEMENTATION_PLAN.md) · [Technical Specification (`MESH_API_SPEC.md`)](MESH_API_SPEC.md) · [Validation Specification (`MESH_VALIDATION_SPEC.md`)](MESH_VALIDATION_SPEC.md) · [Feature Backlog (`BACKLOG.md`)](BACKLOG.md) · [PRD (`PRD.md`)](PRD.md) · [System SPEC (`SPEC.md`)](SPEC.md)

---

## 1. Executive Summary & Architectural Strategy

TerraZIM's distribution architecture bridges two environments:
1. **Air-gapped / LAN field deployments**.
2. **Self-hosted homelab / Self-Hosted Seeder / Project N.O.M.A.D. nodes** that store `.zim` archives, `.zim.idx` spatial indices, and sliced Mission `.zip` caches while needing operator visibility and runtime control over bandwidth, quotas, schedules, and cryptographic BLAKE3 integrity.

This plan establishes the **W5 MVP** self-hosted mesh control plane and operator dashboard:
- **`openmapzim-node` (`:8093`):** A self-contained Python `ThreadingHTTPServer` service (`terrazim/mesh/`) packaged in `deploy/seeder-node/Dockerfile.openmapzim`. It implements a spec-exact **BLAKE3** 32-byte Merkle root + 1 KiB chunk verifier (`terrazim/mesh/blake3.py`), an archive & `.zim.idx` scanner (`terrazim/mesh/inventory.py`), and a policy/telemetry engine (`terrazim/mesh/policy.py`, `node.py`) enforcing token-bucket caps, rolling daily/monthly WAN quotas, time-of-day schedules, LEDBAT passive QUIC RTT/AIMD backoff, `P0`/`P1`/`P2` priority queues, LAN/mDNS exemptions, and the `/openmapzim/bwprobe/1` strict lock.
- **`terrazim-slicer` (`:8092`):** Extends `terrazim/mission/server.py` to support `/api/mesh/*` in both **paired container mode** (`OPENMAPZIM_NODE_URL=http://openmapzim-node:8093` in `docker-compose.yml`, proxying/aggregating live node state with slicer cache/build telemetry and raw-streaming binary range responses) and **standalone embedded mode** (`openmapzim_node_url=None` for single-process runs and automated unit/E2E tests).
- **`terrazim-web` (`:8091 -> 80`):** Extends `deploy/seeder-node/nginx.conf` to serve the self-hosted Operator P2P Dashboard at `/mesh/` (`site/mesh/`) while routing `/api/mesh/` to `terrazim-slicer:8092` (aggregated node + slicer view) and `/api/node/` directly to `openmapzim-node:8093/api/mesh/`.
- **`viewer/dist/` Isolation (`R4`):** The offline `.zim` viewer (`viewer/`) remains 100% separate (`< 1.5 MB`, zero external network calls, zero mesh dashboard bloat).

### Why Python `terrazim/mesh/` Now with a Rust Sidecar Seam for `v1.1`/`v1.2`
1. **Zero online crate/network dependency:** Compiling Rust `iroh` + `iroh-blobs` pulls 300+ transitive crates from `crates.io`; keeping `W5` in pure Python + stdlib + `libzim 4.1.0` allows offline builds and fast `.venv/bin/pytest` execution without adding external dependencies.
2. **Direct `.zim` / `.zim.idx` inspection:** Shares `terrazim/zim/zim_index.py` and `libzim` directly in-process for real archive metadata, `.zim.idx` tile counts, and 1 KiB BLAKE3 chunk verification.
3. **Clean Rust sidecar seam:** `MeshNodeService` in `terrazim/mesh/node.py` encapsulates state, policy, inventory, and transport telemetry behind stable `/api/mesh/*` JSON + range contracts, allowing a future Rust `iroh-blobs` QUIC sidecar in `v1.1`/`v1.2` without modifying `/api/mesh/*` schemas or `site/mesh/`.

---

## 2. Container Topology & Reverse-Proxy Routing (`deploy/seeder-node/`)

| Service | Host Port / Container Port | Responsibility | Key Mounts & Env |
| :--- | :--- | :--- | :--- |
| **`openmapzim-node`** *(New)* | `8093:8093` | Serves `/api/mesh/*`, computes/caches BLAKE3 roots & 1 KiB proofs, enforces rate limits, rolling quotas, schedules, LEDBAT, `P0`–`P2` queues, LAN/mDNS exemptions, and `/openmapzim/bwprobe/1` lock. | RO: `./downloads:/srv/downloads`, `./demo:/srv/demo`, `./pisgah:/srv/pisgah`, `./zion:/srv/zion`, `./bryce:/srv/bryce`, `./slicer-cache:/srv/cache`<br>RW: `./mesh-state:/srv/mesh-state`<br>Env: `OPENMAPZIM_RELAY_MODE=disabled`, `OPENMAPZIM_NETWORK_MODE=lan_mdns` |
| **`terrazim-slicer`** *(Extended)* | Internal `:8092` (exposed via `terrazim-web`) | Serves `/api/mission/*`, `/api/catalog.json`, and `/api/mesh/*` (paired proxy + slicer enrichment when `OPENMAPZIM_NODE_URL` is set; embedded `MeshNodeService` otherwise). | Keeps `./demo`, `./pisgah`, `./zion`, `./bryce`, `./downloads`, `./slicer-cache:/srv/cache`.<br>Env: `OPENMAPZIM_NODE_URL=http://openmapzim-node:8093` |
| **`terrazim-web`** *(Extended)* | `8091:80` | Static brochure (`/`), region viewers (`/demo/`, `/pisgah/`, `/zion/`, `/bryce/`), `/downloads/`, and `/mesh/` Operator Dashboard. Proxies `/api/mesh/`, `/api/node/`, and `/api/`. | Adds `depends_on: [terrazim-slicer, openmapzim-node]`, `./site:/srv/site:ro`. |
| **`terrazim-kiwix`** *(Unchanged)* | `8090:8080` | Unmodified `kiwix-serve:3.8.1` offline ZIM reader. | Unchanged (`./downloads:/data:ro`). |

### Nginx Routing Rules (`deploy/seeder-node/nginx.conf`)
- `location = /mesh { return 301 /mesh/; }`
- `location /mesh/ { try_files $uri $uri/ /mesh/index.html; }` (served from `/srv/site/mesh/` with `no-cache, must-revalidate` for HTML and immutable cache headers for `.js`/`.css`/`.woff2`).
- `location /api/mesh/ { proxy_pass http://terrazim-slicer:8092; ... }` forwarding `Host` and `X-Real-IP $remote_addr` (ensuring `terrazim-slicer` and `openmapzim-node` resolve the real client IP for RFC1918 checks rather than the Docker bridge IP).
- `location /api/node/ { proxy_pass http://openmapzim-node:8093/api/mesh/; ... }` exposing direct node diagnostics with `X-Real-IP $remote_addr`.
- `location /api/ { proxy_pass http://terrazim-slicer:8092; ... }` preserving all existing Mission Slicer and catalog routes.

---

## 3. `terrazim-slicer` Paired & Standalone Interoperability

1. **Backward Compatibility:** `MissionServerConfig` and `terrazim serve-mission-api` keep all existing defaults and flags intact. Two new optional settings are added: `openmapzim_node_url: str | None = None` (`--openmapzim-node-url` / `OPENMAPZIM_NODE_URL`) and `mesh_state_dir: Path | None = None` (`--mesh-state-dir`).
2. **Paired Mode (`openmapzim_node_url` configured):**
   - `GET /api/mesh/*` monitoring endpoints proxy to `openmapzim-node` and enrich `summary`, `storage`, and `stats` with live `slicer_metrics` (`cached_slices_count`, `cached_slices_bytes`, `slices_built_total`, `cache_hits_total`, `slicer_bytes_served`, `regions_available`).
   - `GET /api/mesh/blobs/<blake3_root>/range` executes raw binary streaming passthrough without JSON parsing, forwarding `X-Real-IP` and `X-TerraZIM-Transport` and preserving status (`200`, `206`, `400`, `404`, `416`, `429`) and `X-TerraZIM-*` / `Content-Range` headers.
   - `PUT`/`POST`/`PATCH` control endpoints forward upstream and relay exact HTTP status (`200`, `400`, `409`, `422`) and JSON payloads.
   - Serving a `.zip` via `/api/mission/slice` or `/api/mission/cache/<sha>` increments slicer counters and best-effort reports telemetry via `POST /api/mesh/transfers/record`.
   - When upstream `openmapzim-node` is unreachable, `/api/mesh/health` returns `200` with `"status": "degraded"`, `"node_connected": false`, while other `/api/mesh/*` routes return `502 Bad Gateway` (`UPSTREAM_NODE_UNREACHABLE`).
3. **Standalone Mode (`openmapzim_node_url is None`):**
   - `terrazim-slicer` mounts an in-process `MeshNodeService` backed by `mesh_state_dir` (defaulting to `cache_dir / "mesh-state"`, or an isolated per-instance `tempfile.TemporaryDirectory` cleaned up on `server_close()` when `cache_dir is None`).
   - Every `/api/mesh/*` route behaves identically to `openmapzim-node`.

---

## 4. Operator P2P Dashboard UX Plan (`site/mesh/`)

- **Aesthetic & Craft:** Built in the TerraZIM topographic instrumentation design system (`site/styles.css` self-hosted `Archivo`, `IBM Plex Sans`, and `JetBrains Mono` with `tabular-nums`, Alpine Basal Slate `#111513`, Timberline Surface `#181f1b`, Trail-Blaze Terracotta `#e06d3b`, Alpine Sage `#5ec296`, Amber Warning `#eab354`, and Quadrangle Paper `#f4f1ea` for the architecture tray).
- **Operate-Mode Discipline:**
  - Zero external CDN/network calls (`0` requests outside same-origin/localhost).
  - Direct telemetry-first layout: no decorative eyebrows above headings, no `01/02/03` numbering, no blocking modal dialogs for routine config changes.
  - Complete responsive support (`1440×900` desktop & `390×844` mobile with `0` horizontal overflow) and explicit default/hover/focus/loading/disabled/error states.
- **Core Modules:**
  1. **Operator Header & Live Status Strip:** Copyable `NodeId` / `short_id`, `RelayMode` & `NetworkMode` pills, `/openmapzim/bwprobe/1` lock indicator, active schedule badge, `5s` auto-refresh toggle, manual `Refresh Now`, and inline error/retry banner.
  2. **6-KPI Primary Telemetry Strip:** Data Shared (WAN vs LAN exempt), Rate Caps (configured + LEDBAT effective), Rolling Quotas (`%` + MiB/GiB), Active Schedule Window, Storage Consumed, Connected Peers & `P0`/`P1`/`P2` Queue Depth.
  3. **Quota, Traffic Split & LEDBAT/Queue Visualizations:** Progress meters for Daily/Monthly Up/Down, WAN vs LAN-exempt proportion bar, and `P0`/`P1`/`P2` queue + LEDBAT RTT readout.
  4. **Inline Runtime Control Workbench:** Tabbed/inline forms for **Rate Limits & LEDBAT**, **Rolling Quotas**, and **Schedules & Policy** (including editable time-of-day windows with overnight wrap-around support, inline `422` validation feedback, and visible `409` lock enforcement for `bwprobe_enabled` in `airgapped`/`lan_mdns`/`metered`/`RelayMode::Disabled`).
  5. **BLAKE3 & Archive Inventory Table:** Filename, project, region, size, `.zim.idx` tile count, copyable 32-byte BLAKE3 root, `Verify Chunks` live action (`GET /api/mesh/blobs/<root>/verify`), and `Copy Iroh Ticket`.
  6. **Peers & `P0`/`P1`/`P2` Transfer Queues:** Live peer table with `lan_mdns` exempt badges, RTT, rates, and transfer queue/history with priority badges (`P0`/`P1`/`P2`) and chunk verification progress.
  7. **Archify Architecture Tray:** Embedded `site/assets/terrazim-mesh-architecture.svg` inside a Quadrangle Paper `.diagram-tray` linking to `site/diagrams/terrazim-mesh-architecture.html`.
- **Site Navigation Integration:** Add `Mesh Node` (`mesh/`) to `site/index.html`, `site/compare.html`, and `site/architecture.html`, with `flex-wrap: wrap` on `.nav-links` in `site/styles.css` so mobile viewports never overflow.

---

## 5. MVP Wave Plan Integration (`W5`) & Milestone Sequencing

### MVP Wave Placement
- **`W1`–`W4`** remain intact as originally scheduled (ZIM & Slicer Core, Shared Web Viewer, Android ATAK 5.3 Plugin, Mobile Companion + iTAK Option 1).
- **`W5 — MVP (Self-Hosted Mesh API & Operator Dashboard)`** integrates **** and **** directly into the active MVP cutline (`terrazim/mesh/`, `terrazim/mission/server.py`, `deploy/seeder-node/`, `site/mesh/`).
- **Post-MVP (`v1.1`–`v2.0`)** (detailed in [`docs/IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md)) preserves native mobile Rust `iroh-blobs` LAN Drop + PACE Concentric Bullseye slicer + decoupled `openmapzim_viewer.zim` multi-ZIM composer (`v1.1`), internet WAN mesh rollout + mobile `BGProcessingTask` / `WorkManager` off-peak sync + personal GPS track recording & private TLS 1.3 E2E `iroh-docs`/`iroh-gossip` sync (`v1.2`), and native Swift `iTAK` `Option 2` (`v2.0`).

### Milestone Sequencing

| Milestone | Scope | Primary Deliverables |
| :--- | :--- | :--- |
| **M1 — `terrazim/mesh/` Core & `openmapzim-node`** | Pure-Python BLAKE3, policy engine, inventory scanner, `openmapzim-node` HTTP server (`:8093`), unit tests. | `terrazim/mesh/{__init__,blake3,policy,inventory,node}.py`, `tests/test_mesh_blake3_and_policy.py` |
| **M2 — `terrazim-slicer`, CLI & `deploy/seeder-node/`** | Wire `/api/mesh/*` (paired + standalone), `terrazim openmapzim-node` CLI, `Dockerfile.openmapzim`, `docker-compose.yml`, `nginx.conf`, API/deploy tests. | `terrazim/mission/server.py`, `terrazim/cli.py`, `deploy/seeder-node/*`, `tests/test_mesh_api_and_deploy.py` |
| **M3 — R1 Documentation & Backlog Integration** | Author `MESH_API_PLAN.md`, `MESH_API_SPEC.md`, `MESH_VALIDATION_SPEC.md`; update `BACKLOG.md`, `PRD.md` (`FR-17`, `FR-18`, `NFR-07`), `SPEC.md` (§8, §13). | `docs/MESH_API_PLAN.md`, `docs/MESH_API_SPEC.md`, `docs/MESH_VALIDATION_SPEC.md`, `docs/{BACKLOG,PRD,SPEC}.md` |
| **M4 — R3 Operator Dashboard (`site/mesh/`), Archify & E2E** | Implement `/mesh/` UI, Archify architecture diagram & tray, nav updates, offline Playwright E2E suite. | `site/mesh/*`, `site/assets/terrazim-mesh-architecture.svg`, `site/diagrams/terrazim-mesh-architecture.html`, `tests/test_mesh_dashboard_e2e.py` |
