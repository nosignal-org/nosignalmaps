# NoSignalMesh *(formerly TerraZIM / OpenMapZIM)* — 3-Site Public-WAN Iroh Live Mesh Specification (`Option A`)

> **Brand Alignment:** Canonical naming, URI schemes (`nosignalmesh://`), and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical Execution Spec for Real-Internet 3-Site Mesh Test (`v1.1`/`v1.2`)
- **Mode:** **Option A — Zero Port Forwards (`RelayMode::Default` + `--strip-private-addrs`)**
- **Companion Docs:** [Validation Spec (`IROH_LIVE_MESH_VALIDATION_SPEC.md`)](IROH_LIVE_MESH_VALIDATION_SPEC.md) · [Mesh API Spec (`MESH_API_SPEC.md`)](MESH_API_SPEC.md) · [Implementation Plan (`IMPLEMENTATION_PLAN.md`)](IMPLEMENTATION_PLAN.md)

---

## 1. Objective & Real-Internet Data-Plane Invariant

Validate end-to-end **OpenMapZIM (`openmapzim-iroh` + `openmapzim-node`)** P2P ZIM distribution, cryptographic `16 KiB` BAO chunk-group verification, token-bucket pacing, time-of-day scheduling, passive QUIC LEDBAT congestion backoff, rolling WAN quotas, and 3-phase multi-peer swarming across three physical homelab sites over **real public-internet fiber paths without VPN tunneling on the Iroh data plane**:

1. **Primary Seeder (`seeder-node`, `x86_64`)** — Fiber ISP A behind Carrier-Grade NAT (`100.64.0.11`, public egress **`198.51.100.11`**). Acts as **Initial Seed Server** hosting the `12` pre-built `.zim` archives + `5` `.zim.idx` sidecars (`135 MiB`).
2. **Replica Node (`replica-node`, `x86_64`)** — Fiber ISP B (`203.0.113.22`, `~51 ms` cross-country RTT to Seeder). Starts with **zero `.zim` archives**, syncs the full `135 MiB` corpus from Seeder over public WAN, verifies BLAKE3 parity, and serves as the **Second Public Seeder** + local Kiwix 3D viewer (`https://replica.example.org/content/openmapzim_viewer/`).
3. **Edge Peer (`peer-node`, `arm64`, Docker)** — Fiber ISP A behind CGNAT (`100.64.0.33`, public egress **`198.51.100.33`**). Same ISP metro region as Seeder (`~3.1 ms` gateway RTT), higher-bandwidth/lower-latency path vs. Replica. Exercises **both** a constrained **`60 MiB` storage budget (`507 STORAGE_BUDGET_EXCEEDED`)** (`T9a`) and a **full-capacity `200 MiB` 3-peer swarm** (`T9b`) pulling concurrently from **Seeder + Replica**, then cleans up cleanly after tests complete.

### Strict `--strip-private-addrs` Guarantee (No VPN on Iroh Data Plane)

Although Tailscale (`100.64.0.0/10`) and UniFi Site-to-Site WireGuard (`10.10.x.x`) exist for host SSH management and `/browser` capture, `openmapzim-iroh` runs with `--strip-private-addrs` enabled:
- Every `TransportAddr::Ip(sock)` where `ip` is RFC1918 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), CGNAT/Tailscale (`100.64.0.0/10`), loopback (`127.0.0.0/8`, `::1`), link-local (`169.254.0.0/16`, `fe80::/10`), or IPv6 ULA (`fc00::/7`) is **stripped** from advertised `EndpointAddr`s and rejected on `register_peer()`.
- Only `TransportAddr::Relay(...)` (`n0` public relays) and genuinely public IPv4/IPv6 addresses remain, ensuring 100% of `/openmapzim/bao-range/1`, `/openmapzim/bwprobe/1`, `iroh-blobs`, and `iroh-gossip` QUIC traffic traverses public ISP fiber links via QAD UDP hole-punching or E2E TLS 1.3 relay.
- Zero router port forwards are created on upstream ISP gateways in Option A.

---

## 2. Deployment Port & Container Matrix

| Site | Stack Path | Architecture | Web / `/mesh/` | `openmapzim-node` | `openmapzim-iroh` Sidecar HTTP | Kiwix | Max Storage Cap |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Seeder (Seed)** | `/srv/terrazim` | `linux/amd64` | `:8091` (`https://seeder.example.org/mesh/`) | `:8093` | `:8094` (internal/LAN API) | `:8090` | Unlimited (`0`) |
| **Replica (Client → Seeder)** | `/srv/terrazim-replica` | `linux/amd64` | `127.0.0.1:8111` (`https://replica.example.org/mesh/`) | `:8113` | `:8114` | `127.0.0.1:8110` (`https://kiwix.replica.example.org/`) | Unlimited (`0`) |
| **Shop (3rd Peer, temporary)** | `~/terrazim-mesh` | `linux/arm64` | `:8121` (`http://192.0.2.10:8121/mesh/`) | `:8123` | `:8124` | *None (headless peer)* | `60 MiB` (`T9a`) → `200 MiB` (`T9b`) → wiped |

---

## 3. Rust Sidecar Data-Plane & Control Contract (`openmapzim-iroh`)

### 3.1 CLI Flags (`rust/openmapzim-iroh/src/main.rs`)

- `--listen <ip:port>` (default `127.0.0.1:8094`)
- `--quic-bind <ip:port>` (optional UDP bind address, e.g., `0.0.0.0:11204`)
- `--state-dir <path>`
- `--blobs-dir <path>`
- `--downloads-dir <path>` (auto-imports all `*.zim` and `*.zim.idx` into `BlobStore` on startup and materializes verified pulled archives atomically)
- `--relay-mode disabled|default`
- `--network-mode airgapped|lan_mdns|metered|internet_mesh`
- `--custom-relay-url <url>` / `--custom-alpn <alpn>`
- `--strip-private-addrs` (strips all RFC1918/Tailscale/CGNAT/loopback/link-local IPs from `EndpointAddr`s)
- `--max-storage-mib <int>` (`0` = unlimited)
- `--site-name <label>` (e.g., `seeder`, `replica`, `peer`)

### 3.2 Real Wire Enforcement (`policy.rs` & `router.rs`)

1. **Token-Bucket Pacing:** `BaoRangeHandler` checks `PolicyEngine::acquire_pace_delay()` before each `16 KiB` chunk frame and sleeps (`tokio::time::sleep`) so real QUIC wire throughput respects `min(schedule_or_global_cap * ledbat_aimd_scale, per_peer_cap)`.
2. **Schedule Enforcement:** When an active `ScheduleWindow` evaluates to `mode == "paused"`, `BaoRangeHandler` rejects non-exempt WAN transfers with wire error code `3` (`503 SCHEDULE_PAUSED`), surfacing cleanly on the requesting sync job without mutating verified `.bitfield` state.
3. **Passive QUIC LEDBAT:** `BaoRangeHandler` and `fetch_verified_bao_range` read live RTT via `Connection::paths()` (`PathInfo::rtt()`) and `PathInfo::remote_addr()`, classifying `direct_quic` (`TransportAddr::Ip`) vs. `iroh_relay` (`TransportAddr::Relay`) and calling `LedbatState::record_rtt()` on every range. When live RTT exceeds `target_rtt_ms`, `aimd_scale` drops by `backoff_factor` (floor `0.10`).
4. **Real `/openmapzim/bwprobe/1` Streaming Probe:** Locked (`409 Conflict`, `BWPROBE_FORBIDDEN_IN_MODE`) in `disabled`, `airgapped`, `lan_mdns`, and `metered`. When enabled in `RelayMode::Default` + `NetworkMode::InternetMesh`, streams real bidirectional QUIC frames up to `min(duration_s, 3.0s)` and `min(bytes, 8 MiB)`, measuring actual `upload_kib_s`, `download_kib_s`, `rtt_ms`, and `path_kind`.
5. **Storage Budget Cap (`507 STORAGE_BUDGET_EXCEEDED`):** Before starting `POST /sidecar/sync/pull`, if `max_storage_mib > 0` and `current_blob_bytes + incoming_size_bytes > max_storage_mib * 1024 * 1024`, reject immediately with HTTP `507`.
6. **Checkpointed `.bitfield` Resume (`429 QUOTA_EXHAUSTED`):** When a remote seeder exhausts its daily/monthly WAN quota mid-transfer (`status == 2` / `429`), all already-verified `16 KiB` BAO chunk groups remain persisted in `<root>.bitfield`. Retrying after quota relief resumes strictly from missing pieces (`0` re-downloaded verified chunks).

### 3.3 Sidecar & Proxy Endpoints

- `GET /sidecar/addr` -> Returns `endpoint_id`, `site_name`, `relay_url`, `public_addrs`, filtered `endpoint_addr` (JSON `EndpointAddr` for peer dialing), `strip_private_addrs`, `max_storage_mib`, `storage_used_bytes`, and `seeded_blobs` (`filename`, `blake3_root`, `size_bytes`, `verified_groups`, `num_groups`).
- `GET /sidecar/metrics` -> Live sidecar `data_shared`, `quota_usage`, `ledbat`, `effective_policy`, `peers`, `storage_budget`, and `sync_jobs_summary`.
- `POST /sidecar/blobs/import-dir` -> Re-scans `--downloads-dir` and returns newly/total indexed `.zim`/`.zim.idx` blobs.
- `POST /sidecar/sync/pull` -> Starts a real 3-phase swarm (`download_swarm_blob_with_progress`) across `peers` (`EndpointAddr[]`) for `blake3_root`, `size_bytes`, `filename`, optional `piece_size_bytes`, `origin_peer_id`, and `force_relay_only`.
- `GET /sidecar/sync/jobs` -> Lists active/completed/failed sync jobs with `phase` (`random_first`/`rarest_first`/`endgame`/`complete`), `pieces_done`, `pieces_total`, `bytes_downloaded`, `throughput_kib_s`, `peer_contributions`, `path_kinds`, `observed_rtt_ms`, `origin_upload_ratio`, `endgame_duplicate_bytes`, and `error_code`.
- `POST /sidecar/bwprobe/run` -> Executes real QUIC `/openmapzim/bwprobe/1` when `peer_addr` is supplied (or enforces `409` lockout first).
- Python `openmapzim-node` exposes `/api/mesh/addr`, `/api/mesh/sync/jobs`, `/api/mesh/sync/pull`, `/api/mesh/blobs/import-dir`, merges live sidecar metrics into `/api/mesh/{summary,stats,peers,transfers,storage}`, and `terrazim-slicer` passes all `/api/mesh/*` routes through transparently.

---

## 4. Future Sandboxed Self-Hosted `iroh-relay` Blueprint (`substrate` LXC K3s)

Once Option A proves cross-site seeding, bandwidth controls, and 3-peer swarming across Seeder/Replica/Peer, migrating off public `n0` relays onto a private DMZ relay requires **zero code changes** (`--custom-relay-url https://relay.example.org:3340`):
1. Deploy `n0computer/iroh-relay:latest` in a dedicated **`iroh-relay` Kubernetes Namespace** on an isolated DMZ host / container (`~50 MiB` RAM, `< 0.1` vCPU) in a dedicated DMZ/restricted VLAN.
2. Bind TLS WebSocket (`:3340/tcp` with Cloudflare DNS-01 cert via cert-manager — never touching the primary reverse proxy `:443`) + QAD (`:7842/udp`).
3. Apply Kubernetes `NetworkPolicy` + UniFi firewall rules:
   - **Ingress allowlist:** Only `3340/tcp` and `7842/udp` permitted from internet (optionally source-restricted to trusted IP sets or `0.0.0.0/0` when serving field mobile EUDs).
   - **Lateral denial:** Explicit `DENY` on all RFC1918 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) + Tailscale (`100.64.0.0/10`) egress/ingress from the relay pod so the relay can only speak outbound to the internet WAN and never pivot into Replica LAN NAS/AI/SSH services.
4. Set `OPENMAPZIM_RELAY_URL=https://relay.example.org:3340` in node env/policy config.
