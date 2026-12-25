# NoSignalMesh *(formerly TerraZIM)* — Mesh API & Operator Dashboard Validation Specification

> **Brand Alignment:** Canonical naming and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical v1.0
- **Scope:** Verification matrix and automated test gates covering Requirements `R1`–`R4` and Backlog Items .
- **Canonical Verification Commands:**
  - Full Python & Playwright Suite: `cd . && .venv/bin/pytest -v`
  - Viewer Typecheck & Size Gate: `cd ./viewer && npm run typecheck && npm run build && du -sh dist`
  - Docker Compose Validation: `cd . && docker compose -f deploy/seeder-node/docker-compose.yml config --quiet`

---

## 1. Requirements-to-Verification Matrix

| Requirement / Backlog ID | Invariant / Behavior Under Test | Automated Test Suite & Assertions |
| :--- | :--- | :--- |
| **`R1`** | Plan, technical spec, validation spec exist; `BACKLOG.md` defines , and `W5 — MVP`; `PRD.md` & `SPEC.md` stay consistent. | `tests/test_mesh_api_and_deploy.py` (parses `docs/BACKLOG.md`, `docs/MESH_API_PLAN.md`, `docs/MESH_API_SPEC.md`, `docs/MESH_VALIDATION_SPEC.md`, `docs/PRD.md`, `docs/SPEC.md` for required IDs & `W5` cutline). |
| **`R2` / (BLAKE3)** | BLAKE3 matches official test vectors (empty input, 1-byte/multi-block, multi-chunk > 1 KiB); `.zim` archives produce 64-hex 32-byte root + 1 KiB chunks; `/verify` detects disk tampering (`409`). | `tests/test_mesh_blake3_and_policy.py` |
| **`R2` / (LAN/mDNS Exemption)** | RFC1918/loopback `effective_ip` with `lan_mdns_exempt=true` bypasses WAN rate caps, rolling quotas, and peak throttling; WAN `effective_ip` cannot spoof `X-TerraZIM-Transport: lan_mdns` behind `nginx`/`slicer` proxy. | `tests/test_mesh_blake3_and_policy.py`, `tests/test_mesh_api_and_deploy.py` |
| **`R2` / (Rate Limits & LEDBAT)** | Token-bucket shaping enforces global & per-peer KiB/s; LEDBAT reduces effective throughput by `backoff_factor` when `observed_rtt > target_rtt_ms` and recovers when RTT drops; `per_peer > global` rejected with `422`. | `tests/test_mesh_blake3_and_policy.py`, `tests/test_mesh_api_and_deploy.py` |
| **`R2` / (Rolling Quotas)** | Daily MiB & monthly GiB counters track WAN bytes across rollovers, reject non-exempt `/blobs/<root>/range` with `429 QUOTA_EXHAUSTED`, support counter resets, and reject `monthly * 1024 < daily` (`422`). | `tests/test_mesh_blake3_and_policy.py`, `tests/test_mesh_api_and_deploy.py` |
| **`R2` / (Time-of-Day Schedules)** | `zoneinfo.ZoneInfo` local evaluation (`off_peak`, `peak`, `paused`, `unscheduled`), overnight wrap-around (`22:00–06:00`), rejection of `paused` with nonzero rates (`422`), and rejection of same-day overlapping windows including overnight spills (`422`). | `tests/test_mesh_blake3_and_policy.py`, `tests/test_mesh_api_and_deploy.py` |
| **`R2` / (Container API & Interop)** | All `GET /api/mesh/*` monitoring endpoints, `PUT`/`POST` control endpoints, binary `206` range passthrough, `400`/`404`/`409`/`416`/`422`/`429`/`502` status handling, persistence across restart, paired proxy + standalone slicer modes, and `docker-compose.yml` + `nginx.conf` validity. | `tests/test_mesh_api_and_deploy.py` + `docker compose config --quiet` |
| **`R3` / (`/mesh/` Dashboard)** | Offline Playwright verification of `site/mesh/` against live `/api/mesh/*`: `0` non-localhost requests, `0` console/page errors, `0` broken images, `0` horizontal overflow at `1440×900` & `390×844`, live KPI/table rendering, runtime form edits persisting across page reload, BLAKE3 chunk verification action, and locked `bwprobe` error display. | `tests/test_mesh_dashboard_e2e.py` |
| **`R4` (Probe Lock)** | `/openmapzim/bwprobe/1` (`bwprobe_enabled: true` & `POST /api/mesh/bwprobe/run`) strictly returns `409 Conflict` in `RelayMode::Disabled`, `airgapped`, `lan_mdns`, and `metered` modes, and clamps to `<= 3.0 s` / `<= 8 MiB` in `internet_mesh` + `RelayMode::Default`. | `tests/test_mesh_blake3_and_policy.py`, `tests/test_mesh_api_and_deploy.py`, `tests/test_mesh_dashboard_e2e.py` |
| **`R4` (Offline Viewer & Footprint)** | `viewer/dist/` remains `< 1.5 MB`, passes `tsc --noEmit` & `npm run build`, and performs `0` external network requests in Playwright; site brochure tests continue passing with zero horizontal overflow. | `viewer/` build gate, `tests/test_viewer_e2e.py`, `tests/test_site_brochure.py` |

---

## 2. Detailed Test Suite Breakdown

### 2.1 `tests/test_mesh_blake3_and_policy.py` (Unit & Policy State Machine)
1. **BLAKE3 Vector & Tree Verification:**
   - Official test vectors for empty (`0 B`), single-block (`64 B`), multi-block (`1024 B`), and multi-chunk (`1025 B`, `3072 B`, `65536 B`) inputs.
   - Streamed file hashing (`1 KiB` chunks) and corruption detection against synthetic `.zim` fixtures (`<= 256 KB`).
2. **Inventory & Compact `iroh_ticket`:**
   - Scans synthetic `.zim` + `.zim.idx` fixtures; asserts `idx_tile_count`, 64-hex `blake3_root`, `chunk_size_bytes == 1024`, and `iroh://<short_id>@<addr>/<blake3_root>` length `< 150 B`.
3. **Policy, Token Bucket & Rolling Quotas:**
   - Verifies `effective_ip` classification (direct loopback/RFC1918 vs proxied `X-Real-IP` WAN IP spoofing `X-TerraZIM-Transport: lan_mdns`).
   - Verifies daily/monthly UTC rollover and `QuotaExceededError` on WAN transfers while `lan_mdns` exempt transfers remain unaffected.
4. **Schedules & LEDBAT:**
   - Verifies `off_peak`, `peak`, `paused`, `unscheduled` evaluation, overnight wrap-around (`22:00–06:00`), and overlap rejection (`422` domain validation error) when a Monday overnight window collides with a Tuesday morning window.
   - Verifies LEDBAT AIMD backoff activation and recovery around `target_rtt_ms`.
5. **Probe Lock (`R4`):**
   - Verifies `bwprobe` cannot be enabled or executed in `RelayMode::Disabled`, `airgapped`, `lan_mdns`, or `metered` modes, and verifies `<= 3.0 s` / `<= 8 MiB` hard caps in `internet_mesh` + `RelayMode::Default`.

### 2.2 `tests/test_mesh_api_and_deploy.py` (HTTP API, Paired Proxy & Deploy Gate)
1. **Direct `openmapzim-node` HTTP Suite:**
   - Exercises every `GET` endpoint (`/health`, `/summary`, `/stats`, `/inventory`, `/storage`, `/peers`, `/transfers`, `/config`, `/bwprobe/status`, `/blobs/<root>/verify`, `/blobs/<root>/range`).
   - Tests range edge cases (`206` clamped to EOF, `400` negative/zero/oversized `> 4 MiB`, `404` unknown root, `416` past EOF, `429` WAN quota exhausted).
   - Tests `PUT` runtime updates (`rate-limits`, `quotas`, `schedules`, `policy`) and `POST /transfers/record`, confirming invalid payloads (`NaN`, `bool` as `int`, unknown keys, `per_peer > global`, `monthly * 1024 < daily`, overlapping schedules, `paused` rate > 0) return `422` and `bwprobe` in restricted modes returns `409`.
   - Restarts `openmapzim-node` against the same `state_dir` and verifies persisted `node_id` and updated runtime configuration survive restart.
2. **`terrazim-slicer` Standalone & Paired Proxy Modes:**
   - Standalone (`openmapzim_node_url=None`): verifies all `/api/mesh/*` endpoints + isolated per-instance state cleanup + existing `/api/mission/*` compatibility.
   - Paired (`openmapzim_node_url=http://127.0.0.1:<node_port>`): verifies `slicer_metrics` enrichment, raw binary `206` range passthrough, `X-Real-IP` WAN spoofing protection, `PUT` propagation to upstream node, slice download recording via `/api/mesh/transfers`, and `degraded`/`502` behavior when upstream node stops.
3. **Deployment & R1 Docs Verification:**
   - Validates `deploy/seeder-node/docker-compose.yml` (services `openmapzim-node`, `terrazim-slicer`, `terrazim-web`, `terrazim-kiwix`; relative `./` bind mounts only; port `8093:8093`; `OPENMAPZIM_NODE_URL`).
   - Validates `deploy/seeder-node/nginx.conf` (`/mesh/`, `/api/mesh/`, `/api/node/`, `/api/`, `X-Real-IP`).
   - Runs `docker compose -f deploy/seeder-node/docker-compose.yml config --quiet` when `docker` is available and verifies exit code `0`.
   - Checks R1 documentation deliverables and `BACKLOG.md` /`W5` presence.

### 2.3 `tests/test_mesh_dashboard_e2e.py` (Offline Playwright E2E)
1. Serves `site/` + live `/api/mesh/*` over `127.0.0.1` inside headless Chromium (`Playwright`) with a strict route blocker aborting any non-localhost URL (`0` external requests).
2. Asserts `0` console errors, `0` page errors, `0` failed same-origin requests, `0` broken images (`complete && naturalWidth > 0`), and `0` horizontal overflow (`scrollWidth <= clientWidth`) at both `1440×900` and `390×844`.
3. Verifies live KPI cards, inventory BLAKE3 hashes, peers (`lan_mdns` exempt badge), `P0`/`P1`/`P2` queue rows, and the embedded Archify diagram (`terrazim-mesh-architecture.svg`).
4. Exercises interactive flows: clicking `Verify Chunks` on a `.zim` row; submitting Rate Limits, Quotas, and Schedule updates and reloading the page to confirm persistence; attempting to enable/run `bwprobe` while in `lan_mdns`/`RelayMode::Disabled` and verifying visible lock/error handling.

---

## 3. Acceptance Gate Checklist
- [ ] `cd . && .venv/bin/pytest -v` -> `0` failures (`66` baseline + all new mesh tests).
- [ ] `cd ./viewer && npm run typecheck && npm run build && du -sh dist` -> `0` errors, `dist < 1.5 MB`.
- [ ] `cd . && docker compose -f deploy/seeder-node/docker-compose.yml config --quiet` -> exit `0`.
- [ ] Zero billable cloud instances provisioned.
