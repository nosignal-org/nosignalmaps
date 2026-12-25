# NoSignalMesh *(formerly TerraZIM / OpenMapZIM)* — 3-Site Live Mesh Validation Specification (`T1`–`T10`)

> **Brand Alignment:** Canonical naming and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical Test & Acceptance Gate (`Option A` Public-WAN Iroh Mesh)
- **Companion Spec:** [`docs/IROH_LIVE_MESH_SPEC.md`](IROH_LIVE_MESH_SPEC.md)

---

## 1. Local Pre-Deploy Automated Gates (Mandatory Pass Before Remote Deploy)

| Gate | Command | Pass Criteria |
| :--- | :--- | :--- |
| **G1 — Rust Core & Real Wire Pacing** | `cd rust/openmapzim-iroh && cargo test` | 100% pass (`>= 20` tests): includes `strip_private_addrs`, real `TokenBucket` sleep pacing measurement, schedule `503` paused rejection, real QUIC `/openmapzim/bwprobe/1` streaming (`200` + `409` lock), real QUIC RTT LEDBAT backoff, `507 STORAGE_BUDGET_EXCEEDED`, and `.bitfield` resume after `429`. |
| **G2 — Python Mesh & Slicer Regression** | `.venv/bin/pytest -v` | 100% pass (`>= 155` tests, `0` failed, `0` skipped), including `test_mesh_dashboard_e2e.py` and sidecar bridge unit tests. |
| **G3 — Lean Viewer Isolation** | `cd viewer && npm run typecheck && npm run build` | Exit `0`; `viewer/dist/ < 1.5 MB`; `external_requests == []`; zero coupling to `site/mesh/`. |

---

## 2. Live 3-Site Public-WAN Validation Matrix (`T1`–`T10`)

All live tests execute via `scripts/run_live_3site_mesh_validation.py` across Seeder (`198.51.100.11`), Replica (`203.0.113.22`), and Shop (`198.51.100.33`), persisting full structured evidence to `live_mesh_metrics.json`.

| Test ID | Scenario | Executed Actions | Pass Assertions & Collected Metrics |
| :--- | :--- | :--- | :--- |
| **T1 — Bootstrap & No-VPN Public Addr Proof** | Query `/api/mesh/addr` & `/api/mesh/inventory` on Seeder, Replica, and Edge Peer | Verify sidecar online status (`n0` relay URL present), strip-private check, initial archive counts | 3 distinct Ed25519 `endpoint_id`s (each `!= private_sync_endpoint_id`); **0** RFC1918/Tailscale/loopback IPs in any `endpoint_addr`; Seeder seeds `12` `.zim` + `5` `.zim.idx` (`135 MiB`); Replica = `0` blobs; Peer = `0` blobs. |
| **T2 — `409` Probe Lockout** | Temporarily set Seeder policy to `relay_mode=disabled`, `network_mode=lan_mdns`, attempt `POST /api/mesh/bwprobe/run` | Re-test in `metered` & `airgapped`, then restore `relay_mode=default`, `network_mode=internet_mesh` | Every restricted mode returns **HTTP `409` (`BWPROBE_FORBIDDEN_IN_MODE`)** (`0` bytes transferred); `status-bwprobe-lock` badge reads `LOCKED OFF`. |
| **T3 — Real Public-WAN Fiber `/openmapzim/bwprobe/1`** | Enable `bwprobe_enabled=true` on Seeder & Replica; run real QUIC probes **Replica ↔ Seeder** and **Peer ↔ Seeder** | Collect `duration_s`, `bytes_transferred`, `upload_kib_s`, `download_kib_s`, `rtt_ms`, `path_kind` | Both probes return **HTTP `200 OK`** with `duration_s <= 3.0`, `bytes_transferred <= 8 MiB`, nonzero real `upload_kib_s`/`download_kib_s`, and recorded peer RTT. |
| **T4 — Hard Upload & Per-Peer Rate-Limit Pacing** | Set Seeder `global_upload_kib_s=512`, `per_peer_upload_kib_s=256`; trigger Replica pull of `terrazim_us-nc-pisgah.zim` (`29 MiB`) | Sample live `/api/mesh/sync/jobs` mid-transfer while throttled (`~8–15s`), capture `/browser` screenshots, then lift cap (`2048` → `0`) | Mid-transfer measured throughput tracks within `[170, 310] KiB/s` (proving `256 KiB/s` token-bucket wire pacing), then increases sharply after lifting cap; completed `.zim` matches Seeder BLAKE3 root cleanly. |
| **T5 — Live Time-of-Day Schedule Windows** | Configure `America/New_York` schedule windows on Seeder covering current local minute | Sequence: active `peak` (`384 KiB/s`) -> `paused` (`0 KiB/s`) -> `off_peak` (`4096 KiB/s`) across small ZIM/chunk pulls (`terrazim_imagery_us-nc-pisgah.zim`, `9.3 MiB`) | `/mesh/` active schedule pill transitions `peak` -> `paused` -> `off_peak`; `paused` blocks WAN pull cleanly with `SCHEDULE_PAUSED` (`503`); `peak` & `off_peak` telemetry match configured ceilings; restore `schedules.enabled=false`. |
| **T6 — Passive QUIC LEDBAT RTT Backoff** | Set Seeder `target_rtt_ms=20.0`, `backoff_factor=0.7`, `global_upload_kib_s=2048`; pull `terrazim_us-ut-bryce.zim` (`13 MiB`) | Observe live QUIC RTT > `20 ms` across Replica ↔ Seeder (~`51 ms` fiber RTT); then restore `target_rtt_ms=100.0` | Seeder telemetry shows `ledbat.backoff_active == true`, `aimd_scale < 1.0`, `observed_rtt_p50_ms > 20.0`, and scaled effective rate `< 2048 KiB/s`; recovery step brings `aimd_scale` back upward. |
| **T7 — Rolling WAN Quota `429` & `.bitfield` Resume** | Reset Seeder daily counters (`reset_daily_counters=true`), set `daily_upload_limit_mib=10`; pull `terrazim_us-ut-zion.zim` (`22 MiB`, `256 KiB` pieces) | Verify transfer halts cleanly mid-file with `QUOTA_EXHAUSTED` (`429`); capture `/browser` screenshot; lift quota (`daily_upload_limit_mib=0`) and re-pull same root | Pre-lift verified groups `> 0` and `< total_groups`; post-lift resume reports `skipped_verified_pieces > 0` (`0` re-downloaded verified chunks!) and completes `100%` BLAKE3 match. |
| **T8 — Full Corpus Replication & Replica Becomes Live 2nd Seeder** | Lift all limits and pull all remaining `.zim` + `.zim.idx` files (`12` ZIMs, `135 MiB`) from Seeder to Replica | Verify all `12/12` BLAKE3 roots match Seeder, restart/mount Replica `terrazim-kiwix :8110` with synced downloads, open Viewer in `/browser` | `12/12` BLAKE3 roots identical across Seeder & Replica; Replica `/content/openmapzim_viewer/` renders live `openmapzim_world_base.zim` + Zion/Bryce/Pisgah 3D maps (`0` console errors, `0` failed requests). |
| **T9 — 3-Site Multi-Peer Swarm (`T9a` `60 MiB` Cap + `T9b` `200 MiB` Full Swarm)** | **T9a:** Set Peer `max_storage_mib=60`; pull `openmapzim_viewer.zim` + `openmapzim_world_base.zim` + Zion + Bryce (~`48 MiB`) from `[Seeder, Replica]`, then pull Pisgah (`29 MiB`). **T9b:** Raise Peer `max_storage_mib=200`; pull remaining ZIMs (incl. Pisgah `29 MiB`, Yosemite `12 MiB`) concurrently from `[Seeder, Replica]` | Collect ISP-A-to-ISP-A (`Peer ↔ Seeder`) vs. ISP-A-to-ISP-B (`Peer ↔ Replica`) RTT, `path_kind`, `peer_contributions`, `origin_upload_ratio`, scheduler phases (`RandomFirst -> RarestFirst -> Endgame`), and `/browser` screenshots | **T9a:** First pulls succeed (`<= 60 MiB`); Pisgah pull immediately returns **HTTP `507` (`STORAGE_BUDGET_EXCEEDED`)**. **T9b:** All 3 scheduler phases visited; both peers contribute (`origin_upload_ratio < 1.0`, Replica offloads Seeder!); `12/12` BLAKE3 parity across Seeder, Replica, and Edge Peer; Peer cleanup removes all test containers & files afterward. |
| **T10 — Forced Relay Fallback Verification** | Pull `terrazim_us-ca-yosemite.zim` (`12 MiB`) with `force_relay_only=true` (all `TransportAddr::Ip` stripped on target) | Confirm pure `RelayUrl` path over TLS 1.3 WebSocket | Job completes with `path_kinds` containing `"iroh_relay"`, `verified == true`, exact BLAKE3 match. |

---

## 3. Mandatory `/browser` Visual Capture Checklist

1. **Seeder `/mesh/` Seeding (`T4`):** Active BLAKE3 inventory (`12` ZIMs), `internet_mesh` / `default` pills, WAN upload bytes incrementing, Replica peer connected with live RTT.
2. **Replica `/mesh/` Throttled Download (`T4`):** Live sync job row showing active progress bar (`%`), `~256 KiB/s` pacing, LEDBAT RTT readout.
3. **Seeder `/mesh/` Quota Exhaustion (`T7`):** `100%` daily WAN upload meter at `10 MiB` cap (`QUOTA_EXHAUSTED` tag).
4. **Replica Synced 3D Viewer (`T8`):** `https://replica.example.org/content/openmapzim_viewer/` rendering synced World Base + 3D regional relief served completely from Replica TrueNAS.
5. **Peer `/mesh/` 3-Peer Swarm & Cap (`T9a`/`T9b`):** `60 MiB` budget bar (`507` test) and multi-peer swarm job pulling simultaneously from Seeder & Replica (`origin_upload_ratio < 1.0`).
