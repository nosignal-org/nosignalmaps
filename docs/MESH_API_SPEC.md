# NoSignalMesh *(formerly TerraZIM)* — Self-Hosted Mesh Control API & Operator Dashboard Specification (`nosignalmesh-node` / `openmapzim-node` + `nosignalmaps-slicer`)

> **Brand Alignment:** Canonical naming, dual-ALPNs (`/nosignalmesh/*` & `/openmapzim/*`), and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical v1.0 (`openmapzim.mesh.v1`)
- **Covers:** (Self-Hosted Mesh Control & Telemetry Container API) and (Operator Dashboard `/mesh/`), enforcing LAN/mDNS exemptions, BLAKE3 + bandwidth/quota/schedule/LEDBAT controls, and `R4` invariants.
- **Services:** `openmapzim-node` (`:8093`), `terrazim-slicer` (`:8092`), `terrazim-web` (`:8091 -> 80`)

---

## 1. System Topology & Interoperability Modes

### 1.1 Reverse-Proxy Routing (`deploy/seeder-node/nginx.conf`)
`terrazim-web` (`nginx:1.27-alpine`) exposes four route groups on `:8091`:

| Path | Upstream / Root | Notes |
| :--- | :--- | :--- |
| `/mesh` | `301 /mesh/` | Canonical trailing-slash redirect |
| `/mesh/` | `/srv/site/mesh/` | Static Operator Dashboard (`index.html`, `mesh.css`, `mesh.js`) |
| `/api/mesh/` | `http://terrazim-slicer:8092` | Primary dashboard & operator API (aggregates node + slicer telemetry); passes `X-Real-IP $remote_addr` |
| `/api/node/` | `http://openmapzim-node:8093/api/mesh/` | Direct pass-through to `openmapzim-node` for direct node diagnostics; passes `X-Real-IP $remote_addr` |
| `/api/` | `http://terrazim-slicer:8092` | Existing Mission Slicer (`/api/mission/*`, `/api/catalog.json`) |

### 1.2 Paired vs. Standalone Slicer Modes
- **Paired Mode (`OPENMAPZIM_NODE_URL` set, e.g. `http://openmapzim-node:8093`):**
  - Monitoring `GET /api/mesh/*` endpoints on `terrazim-slicer` query `openmapzim-node` and enrich `summary`, `storage`, and `stats` with live `slicer_metrics` (`cached_slices_count`, `cached_slices_bytes`, `slices_built_total`, `cache_hits_total`, `slicer_bytes_served`, `regions_available`).
  - `GET /api/mesh/blobs/<blake3_root>/range` performs **raw binary passthrough** (never JSON-decoding the upstream payload), forwards `X-TerraZIM-Transport` and resolved `X-Real-IP`, and preserves upstream status codes (`200`, `206`, `400`, `404`, `416`, `429`), raw bytes, `Content-Type`, `Content-Length`, `Accept-Ranges`, `Content-Range`, and `X-TerraZIM-*` headers.
  - All `PUT`/`POST`/`PATCH` control requests forward upstream and return `openmapzim-node`'s exact status code (`200`, `400`, `409`, `422`) and JSON body.
  - Serving a `.zip` via `/api/mission/slice` or `/api/mission/cache/<sha>` increments slicer counters and best-effort posts a telemetry record (`POST /api/mesh/transfers/record`) to `openmapzim-node`.
  - If `openmapzim-node` is unreachable, `GET /api/mesh/health` returns `200` with `"status": "degraded"`, `"node_connected": false`, while all other `/api/mesh/*` endpoints return `502 Bad Gateway` with `{"error": "...", "code": "UPSTREAM_NODE_UNREACHABLE"}`.
- **Standalone Embedded Mode (`openmapzim_node_url is None`):**
  - `terrazim-slicer` instantiates an in-process `MeshNodeService` over `downloads_dir`, `regions_root`, `cache_dir`, and `mesh_state_dir` (defaulting to `cache_dir / "mesh-state"` when `cache_dir` is set, or an **isolated per-instance `tempfile.TemporaryDirectory`** cleaned up on `server.server_close()` when `cache_dir is None`).

### 1.3 Reverse-Proxy-Aware `effective_ip` & LAN/mDNS Exemption
1. When `self.client_address[0]` is loopback (`127.0.0.0/8`, `::1`) or in a private/Docker-bridge trusted-proxy subnet (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `fc00::/7`, `fe80::/10`), inspect `X-Real-IP` (or the leftmost valid IP in `X-Forwarded-For`). If valid, set `effective_ip` to that forwarded IP; otherwise use `client_address[0]`.
2. Classify `effective_ip` as LAN/local iff it is RFC1918 private, link-local (`169.254.0.0/16`, `fe80::/10`), or loopback.
3. An incoming `X-TerraZIM-Transport: lan_mdns` header grants LAN/mDNS exemption **only when** `policy.lan_mdns_exempt == true` **and** `effective_ip` is LAN/local. A WAN client behind `nginx` cannot spoof `X-TerraZIM-Transport: lan_mdns` to bypass WAN rate caps, rolling quotas, or peak throttling.

---

## 2. Cryptographic Integrity (`BLAKE3`) & Iroh Ticket Format

### 2.1 BLAKE3 32-Byte Root & 1 KiB Chunk Verification (`terrazim/mesh/blake3.py`)
- Implements the full **BLAKE3** cryptographic hash function (64-byte compression blocks, 1024-byte `CHUNK_LEN` Merkle tree leaves, chaining values, `PARENT` and `ROOT` flags, matching official BLAKE3 test vectors), with an optional fast-path when the native `blake3` package is installed.
- Every `.zim` archive in `downloads_dir` is hashed into a **32-byte (64-hex) `blake3_root`** and cached against `(size_bytes, mtime_ns)` in `blake3_cache.json`.
- **Non-Blocking Hashing Concurrency Rule:** File I/O and BLAKE3 chunk hashing during `inventory` scans and `GET /api/mesh/blobs/<root>/verify` MUST run **outside** the global state `RLock` (acquiring the lock briefly only to read/commit cache entries), keeping `/api/mesh/health` and control endpoints responsive during large archive checks.

### 2.2 `NodeId` & Compact `iroh_ticket` Schema
- **`node_key.json`:** Generated once via `os.urandom(32)` + deterministic 32-byte public key derivation (`node_id`: 64-char lowercase hex, `short_id`: first 12 hex characters, `created_at`: ISO-8601 UTC).
- **`iroh_ticket`:** Compact, QR-compatible URI format:
  ```text
  iroh://<short_id>@<advertised_addr>/<blake3_root>
  ```
  where `<advertised_addr>` defaults to `OPENMAPZIM_ADVERTISE_ADDR` or `127.0.0.1:8093` (~105 bytes total, fitting comfortably inside 's `< 350–450 B` Mission QR budget).

---

## 3. Persistence & Bandwidth / Policy State Machine

All JSON state files reside under `<state_dir>` and are written atomically (temp file in `<state_dir>` + `fsync` + `os.replace`) under `threading.RLock`:
- `node_key.json`: node identity (`node_id`, `short_id`, `created_at`)
- `mesh_config.json`: persisted `rate_limits`, `quotas`, `schedules`, `policy`
- `mesh_state.json`: `data_shared`, `quota_usage` (`daily_window_start`, `monthly_window_start`), `peers`, `transfers`, `ledbat_samples`, `last_probe`
- `blake3_cache.json`: `(size_bytes, mtime_ns)` -> `{ blake3_root, sha256, chunk_size_bytes: 1024, chunk_count }`

### 3.1 Policy Invariants & `/openmapzim/bwprobe/1` Lock (`R4`, )
- `relay_mode`: `"disabled"` (`RelayMode::Disabled`, default) | `"default"` (`RelayMode::Default`)
- `network_mode`: `"airgapped"` | `"lan_mdns"` (default) | `"metered"` | `"internet_mesh"`
- `lan_mdns_exempt`: `true` (default)
- `bwprobe_enabled`: `false` (default)
- `bwprobe_max_duration_s`: `<= 3.0` (`3.0` default)
- `bwprobe_max_bytes`: `<= 8388608` (`8 MiB` default)
- **Strict Probe Lock:** Whenever `relay_mode == "disabled"` **OR** `network_mode in ("airgapped", "lan_mdns", "metered")`:
  - `bwprobe_allowed` is `false`.
  - Any `PUT /api/mesh/config/policy` explicitly setting `"bwprobe_enabled": true` MUST fail with **`409 Conflict`** (`code: "BWPROBE_FORBIDDEN_IN_MODE"`).
  - Switching `relay_mode` to `"disabled"` or `network_mode` to a restricted mode without `"bwprobe_enabled": true` automatically forces `bwprobe_enabled = false`.
  - Any `POST /api/mesh/bwprobe/run` while `bwprobe_allowed == false` or `bwprobe_enabled == false` MUST fail with **`409 Conflict`**.
  - When permitted (`relay_mode == "default"`, `network_mode == "internet_mesh"`, `bwprobe_enabled == true`), probes clamp to `duration_s <= min(bwprobe_max_duration_s, 3.0)` and `bytes <= min(bwprobe_max_bytes, 8388608)`, recording separate `upload_kib_s` and `download_kib_s` values in `last_probe`.

### 3.2 Token Bucket, Rolling Quotas, Schedules & LEDBAT RTT/AIMD Guard
- **Token-Bucket Shaper:** Independent upload and download token buckets enforce `effective_upload_kib_s` and `effective_download_kib_s` (plus `per_peer_*` caps when configured) for non-exempt WAN transfers. `0` means unlimited.
- **Rolling Daily & Monthly Quotas:** Tracks `daily_upload_bytes`, `daily_download_bytes`, `monthly_upload_bytes`, and `monthly_download_bytes` across UTC day (`daily_window_start`) and calendar month (`monthly_window_start`) rollovers. Non-exempt WAN range requests exceeding an active quota (`> 0`) fail with **`429 Too Many Requests`** (`{"error": "WAN quota exhausted", "code": "QUOTA_EXHAUSTED"}`). `lan_mdns` exempt peers never consume or block on WAN quotas.
- **Time-of-Day Schedules (`schedules`):**
  - Evaluated in `zoneinfo.ZoneInfo(schedules.timezone)`.
  - Supports `off_peak`, `peak`, and `paused` (`upload_kib_s == 0`, `download_kib_s == 0`) windows.
  - Supports **overnight wrap-around** (e.g., `22:00`–`06:00` on `["mon"]` covers Monday `22:00–24:00` and Tuesday `00:00–06:00`).
  - **Same-day overlap rejection (`422 Unprocessable Entity`):** Overlapping intervals on the same day—including spills from a preceding day's overnight wrap-around window—are rejected on `PUT /api/mesh/config/schedules`.
  - If `schedules.enabled == true` and no window matches the current local day/time (or `windows` is empty), evaluation yields `schedule_mode: "unscheduled"` and uses global `rate_limits`.
- **LEDBAT Passive QUIC RTT/AIMD Guard:**
  - Compares observed RTT samples (`observed_rtt_p50_ms` / `p95_ms`) against `target_rtt_ms` (`[10.0, 5000.0]`). When queuing delay exceeds `target_rtt_ms`, `backoff_active` turns `true` and `effective_*_kib_s` scales down multiplicatively by `backoff_factor` (`(0.0, 1.0)`), recovering additively when RTT drops below target.
- **3-Tier Priority Queues:** `P0` (`safety_alerts_revocations`), `P1` (`interactive_zim_idx_pulls`), and `P2` (`background_mesh_seeding`).

---

## 4. Complete `/api/mesh/*` Endpoint Contract

All JSON responses set `Content-Type: application/json; charset=utf-8` and CORS headers (`Access-Control-Allow-Origin: *`, `Access-Control-Allow-Methods: GET, POST, PUT, PATCH, OPTIONS`, `Access-Control-Allow-Headers: Content-Type, X-TerraZIM-Transport`). Control endpoints accept `PUT`, `POST`, and `PATCH`, reject non-finite JSON floats (`NaN`, `Infinity`, `-Infinity`) and invalid field/type/invariant inputs with `422` (or `400` on malformed/empty JSON).

### 4.1 Monitoring Endpoints (`GET`)

| Endpoint | Status | Key Response Fields & Semantics |
| :--- | :--- | :--- |
| `GET /api/mesh/health` | `200` | `{ status: "ok"\|"degraded", service, schema: "openmapzim.mesh.v1", node_id, short_id, node_connected, relay_mode, network_mode, bwprobe_allowed, bwprobe_enabled, archive_count, peer_count, active_schedule_window, uptime_seconds }` |
| `GET /api/mesh/summary` | `200` | `{ schema: "openmapzim.mesh.summary.v1", generated_at, node, data_shared, rate_limits, quotas, schedules, effective_policy, storage, queues, bwprobe, slicer_metrics }` |
| `GET /api/mesh/stats` | `200` | `{ data_shared: { wan_upload_bytes, wan_download_bytes, lan_upload_bytes, lan_download_bytes, wan_exempt_lan_bytes, total_shared_bytes, transfers_completed, transfers_failed, active_transfers_count }, ledbat: { enabled, target_rtt_ms, observed_rtt_p50_ms, observed_rtt_p95_ms, backoff_active, backoff_factor, effective_upload_kib_s, effective_download_kib_s }, queues: { P0, P1, P2 }, slicer_metrics? }` |
| `GET /api/mesh/inventory` | `200` | `{ schema: "openmapzim.inventory.v1", archive_count, verified_count, archives: [{ filename, project, region, title, size_bytes, blake3_root, sha256, chunk_size_bytes: 1024, chunk_count, verified_chunks, idx_present, idx_filename, idx_bytes, idx_tile_count, bounds, pinned, iroh_ticket, download_url }] }`. `?refresh=1` forces re-scan. |
| `GET /api/mesh/storage` | `200` | `{ downloads_bytes, regions_tiles_bytes, slicer_cache_bytes, slicer_cache_count, mesh_state_bytes, pinned_archives_bytes, total_consumed_bytes, disk_total_bytes, disk_used_bytes, disk_free_bytes, breakdown: [{ category, label, bytes, item_count }] }` |
| `GET /api/mesh/peers` | `200` | `{ local_node_id, mdns_enabled, relay_mode, network_mode, lan_mdns_exempt, peer_count, connected_count, peers: [{ node_id, label, transport, exempt_from_wan_caps, addr, rtt_ms, upload_kib_s, download_kib_s, bytes_sent, bytes_received, active_streams, status, last_seen_at }] }` |
| `GET /api/mesh/transfers` | `200` | `{ queues, active: [...], recent: [...] }` where each item includes `transfer_id`, `priority` (`P0`\|`P1`\|`P2`), `direction`, `peer_node_id`, `transport`, `exempt_wan_cap`, `archive`, `kind`, `blake3_root`, `bytes_done`, `bytes_total`, `verified_chunks`, `total_chunks`, `rate_kib_s`, `state`, `started_at`, `updated_at`. |
| `GET /api/mesh/config` | `200` | `{ rate_limits, quotas, schedules, policy, effective_policy: { active_window_id, active_window_label, schedule_mode, effective_upload_kib_s, effective_download_kib_s, wan_quota_exhausted, lan_mdns_exempt, bwprobe_allowed } }` |
| `GET /api/mesh/bwprobe/status` | `200` | `{ bwprobe_enabled, bwprobe_allowed, block_reason, relay_mode, network_mode, max_duration_s, max_bytes, last_probe }` |
| `GET /api/mesh/blobs/<blake3_root>/verify` | `200` / `404` / `409` | Re-reads archive in 1 KiB chunks outside `RLock`; returns `{ blake3_root, filename, verified: true, chunk_size_bytes: 1024, chunk_count, verified_chunks, size_bytes }` (`404` unknown root, `409` disk corruption mismatch). |
| `GET /api/mesh/blobs/<blake3_root>/range?offset=0&length=4096` | `206` / `400` / `404` / `416` / `429` | Raw bytes (`application/octet-stream`, `Accept-Ranges: bytes`, `Content-Range`, `X-TerraZIM-Blake3-Root`, `X-TerraZIM-Chunk-Size: 1024`, `X-TerraZIM-Range`, `X-TerraZIM-Exempt-Lan`). `offset < 0`, `length <= 0`, non-int, or `length > 4194304` -> `400`; unknown root -> `404`; `offset >= size_bytes` -> `416`; `offset + length > size_bytes` clamps to EOF (`206`); exhausted WAN quota -> `429`. |

### 4.2 Runtime Control Endpoints (`PUT` / `POST` / `PATCH`)

| Endpoint | Request Fields & Validation (`422` / `409` / `400`) | Success (`200`) |
| :--- | :--- | :--- |
| `PUT /api/mesh/config/rate-limits` | Partial update (`>= 1` field): `global_upload_kib_s` (`>=0`), `global_download_kib_s` (`>=0`), `per_peer_upload_kib_s` (`>=0`), `per_peer_download_kib_s` (`>=0`), `ledbat_enabled` (`bool`), `target_rtt_ms` (`[10.0, 5000.0]`), `backoff_factor` (`(0.0, 1.0)`). Rejects `per_peer > global` when `global > 0` (`422`). | `{ rate_limits, effective_policy }` |
| `PUT /api/mesh/config/quotas` | `daily_upload_limit_mib` (`>=0`), `daily_download_limit_mib` (`>=0`), `monthly_upload_limit_gib` (`>=0`), `monthly_download_limit_gib` (`>=0`), `reset_daily_counters` (`bool`), `reset_monthly_counters` (`bool`). Rejects `monthly * 1024 < daily` when both `> 0` (`422`). | `{ quotas, effective_policy }` |
| `PUT /api/mesh/config/schedules` | `enabled` (`bool`), `timezone` (`ZoneInfo`), `windows` (`id`, `label`, `mode`: `off_peak`\|`peak`\|`paused`, `start_hhmm`, `end_hhmm`, `days`, `upload_kib_s`, `download_kib_s`, `require_unmetered_ac?`). Rejects `paused` with rate `> 0`, `start == end`, invalid TZ, or overlapping windows (`422`). | `{ schedules, effective_policy }` |
| `PUT /api/mesh/config/policy` | `relay_mode` (`disabled`\|`default`), `network_mode` (`airgapped`\|`lan_mdns`\|`metered`\|`internet_mesh`), `lan_mdns_exempt` (`bool`), `bwprobe_enabled` (`bool`), `bwprobe_max_duration_s` (`(0, 3.0]`), `bwprobe_max_bytes` (`(0, 8388608]`). Returns `409` if `bwprobe_enabled: true` in restricted mode. | `{ policy, bwprobe, effective_policy }` |
| `POST /api/mesh/bwprobe/run` | Optional `{ duration_s?, bytes? }` clamped to `<= 3.0 s` / `<= 8 MiB`. Returns `409` if probe is locked/disabled. | `{ status: "ok", probe: { ... }, bwprobe }` |
| `POST /api/mesh/transfers/record` | Telemetry hook `{ priority, direction, peer_node_id, transport, archive, kind, bytes_total, bytes_done, rtt_ms?, state }`. Updates `data_shared`, WAN quotas (skipped if `lan_mdns` exempt), LEDBAT RTT, and `P0`–`P2` queues. | `{ status: "recorded", transfer, data_shared, quota_usage }` |

### 4.3 HTTP Error Code Matrix
- **`400 Bad Request`:** Malformed JSON body, missing body, invalid `/blobs/.../range` query syntax, `offset < 0`, `length <= 0`, or `length > 4194304`.
- **`404 Not Found`:** Unknown `/api/mesh/*` route or unknown `<blake3_root>`.
- **`409 Conflict`:** `bwprobe_enabled: true` or `POST /api/mesh/bwprobe/run` when locked (`relay_mode == "disabled"` or `network_mode in {"airgapped", "lan_mdns", "metered"}`), or on-disk BLAKE3 corruption in `/verify`.
- **`416 Range Not Satisfiable`:** `offset >= size_bytes` in `/blobs/<root>/range`.
- **`422 Unprocessable Entity`:** Non-finite numbers (`NaN`/`Infinity`), wrong types (e.g., `bool` for `int`/`float`), unknown fields, negative numbers, `per_peer > global`, `monthly * 1024 < daily`, invalid timezone, overlapping schedule windows, or `paused` window with nonzero rates.
- **`429 Too Many Requests`:** WAN rolling quota exhausted on non-exempt `/blobs/<root>/range` transfer.
- **`502 Bad Gateway`:** `terrazim-slicer` in paired mode cannot reach `openmapzim-node` (`UPSTREAM_NODE_UNREACHABLE`).

---

## 5. Operator Dashboard Module Architecture (`site/mesh/`)

| File | Responsibility |
| :--- | :--- |
| `site/mesh/index.html` | Semantic Operate-mode workspace: status bar, 6-KPI telemetry strip, quota/traffic/LEDBAT visualizations, inline control workbench (Rate Limits, Quotas, Schedules & Policy), BLAKE3 inventory table, Peers & `P0`/`P1`/`P2` queue tables, and Quadrangle Paper Archify diagram tray. |
| `site/mesh/mesh.css` | Inherits `site/styles.css` self-hosted fonts and design tokens; adds tabular instrumentation layout, progress meters, semantic status badges (`lan_mdns` exempt, `P0`/`P1`/`P2`, probe lock), responsive breakpoints (`1440×900`, `390×844` zero horizontal overflow). |
| `site/mesh/mesh.js` | Polls `GET /api/mesh/summary`, `inventory`, `peers`, `transfers`, and `config`; formats bytes/rates/timestamps; dispatches `PUT`/`POST` updates with inline `422`/`409` validation banners; triggers `GET /api/mesh/blobs/<root>/verify`; copies `NodeId`, `blake3_root`, and `iroh_ticket`. |

---

## 6. Rust `iroh-blobs` + Multi-Peer Swarming Sidecar Contract (`v1.1` / `v1.2` Target)

The `W5` Python `openmapzim-node` daemon establishes the HTTP control, policy, quota, schedule, LEDBAT, and telemetry contract cleanly in front of a planned Rust data-plane sidecar (`openmapzim-iroh` using `iroh`, `iroh-blobs`, and `iroh-gossip`) without changing `/api/mesh/*` dashboard contracts:

### 6.1 Identity, Ticket & Streaming BAO Upgrade Path
- **`EndpointId` & `BlobTicket`:** Replace the temporary `W5` SHA-256 `node_key.json` / `iroh://<short_id>@<addr>/<blake3_root>` placeholder URI with real Ed25519 `iroh::EndpointId` keys and standard `iroh_blobs::ticket::BlobTicket` URIs (retaining short QR aliases for ).
- **Filesystem-Native Large Blob Storage (`60–100 GB` Datasets):** Store large `.zim` seed archives via `iroh-blobs`'s three-file OS layout (`.data`, `.outboard`, `.bitfield`) so out-of-order writes and crash/restart resume operate without SQLite/redb overhead.
- **BAO Chunk-Group Alignment:** Standardize the Rust data plane on `iroh-blobs`'s **`16 KiB` BAO chunk groups** (`~400 MB` `.outboard` for a `100 GB` CONUS archive vs. `~6.25 GB` at `1 KiB`), while aligning swarm piece scheduling at **`1–4 MiB`** (`64–256 × 16 KiB`), matching existing `MAX_RANGE_LENGTH_BYTES = 4194304` (`4 MiB`). Streaming range replies upgrade from unproved `W5` HTTP `206` slices to BAO-verified chunk-group streams.

### 6.2 Protocol Multiplexing & 3-Phase Cooperative Swarm Scheduler
- **Multiplexed `iroh::protocol::Router`:** Run `iroh-blobs` alongside a lightweight availability channel (`iroh-gossip` keyed by `TopicId = BLAKE3 root` hash, or a dedicated ALPN stream) exchanging initial compact bitfields (`~3.2 KiB` per peer for a `100 GB` archive at `4 MiB` pieces) and incremental `HAVE` notifications, backed by a pluggable peer-bootstrap trait (manifest/coordinator, gossip, or `iroh-mainline-content-discovery`).
- **Three-Phase Scheduler (No Adversarial Choking in v1):**
  1. **Random-First (`local_completed == 0`):** Pull an initial verified piece from a random advertised peer to exit cold-start without saturating origin seeders.
  2. **Rarest-First (`0 < local_completed < endgame_threshold`):** Rank missing non-in-flight pieces by ascending `HashSet<EndpointId>` availability with per-peer concurrency caps, backpressure, and exponential peer backoff—targeting `~1.0×` origin upload across cooperative swarms.
  3. **Endgame (`remaining <= 1–5%`):** Launch hedged concurrent `iroh-blobs` requests across independent QUIC streams and drop losing futures so QUIC sends clean `STOP_SENDING` frames without tearing down peer connections.
- **Dual-Mode Dispatch:** Whole-archive homelab/NOMAD replication uses the full 3-phase swarm loop; `.zim.idx` / PACE Bullseye partial pulls enqueue only the requested spatial ring pieces into the same multi-peer fetcher + Endgame racer. All WAN traffic stays governed by Section 3 token buckets, rolling quotas, off-peak schedules, LEDBAT backoff, `P0`–`P2` priorities, and LAN exemptions.

### 6.3 Privacy Hardening Hooks & Phase 4 Swarm Telemetry
- **Metadata & Privacy Controls:** Expose optional `custom_relay_url` and `custom_alpn` configuration fields alongside `RelayMode::Disabled` / `RelayMode::Default` so self-hosted Self-Hosted/TAK fleets avoid leaking default `dns.iroh.link`, public relay SNI, or standard `/iroh-bytes/...` ALPN strings (routing over VPN/Tor when IP anonymity is required).
- **Dashboard Telemetry Extensions (`/api/mesh/stats`, `/api/mesh/summary`):** Preserve existing fields and allow optional additive `swarm` telemetry fields (`piece_rarity_distribution`, `origin_upload_ratio`, `endgame_duplicate_bytes`, and per-peer health/backoff scores) for display in `/mesh/`.

### 6.4 Private Personal Track Sync Isolation
- **Separate Private Identity & Invite-Only Namespace:** personal GPS track/waypoint synchronization MUST use a dedicated Ed25519 keypair (`private_sync_key.json` / OS Keychain, yielding a `private_sync_endpoint_id` strictly distinct from the public map-seeding `EndpointId` in `node_key.json`) and a private invite-only `iroh-docs` namespace / `iroh-gossip` topic with **zero public DHT, `pkarr`, or public swarm announcements**.
- **Transport Modes & End-to-End TLS 1.3:** All connections enforce QUIC + TLS 1.3 between allowlisted peer `EndpointId`s (keeping GPS payloads unreadable to any relay). Default **batch sync** (`iroh-docs` + `iroh-blobs`) reconciles offline-buffered track segments on `1–5` minute, distance, battery, Wi-Fi, or LAN-mDNS triggers; opt-in **real-time beacons** stream compact (`~100 B`) positions over private `iroh-gossip` (using direct QUIC hole-punching, relay/self-hosted `custom_relay_url` fallback, or air-gapped `RelayMode::Disabled` + mDNS).
- **Home Node Archiving & TAK Seam:** Authorized home/field nodes (Self-Hosted Seeder, Project N.O.M.A.D.) may auto-archive received tracks to `.gpx`/`.kml` in a private non-catalog directory and optionally bridge opt-in live beacons into a configured private TAK/CoT server without exposing personal tracks in `/api/catalog.json` or altering immutable map `.zim` files.
