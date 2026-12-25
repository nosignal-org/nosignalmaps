# NoSignalMesh Single-Binary Consolidation Specification

## 1. Module Architecture (`rust/openmapzim-iroh/src/`)

| Module | Responsibility | Key Limits / Guarantees |
| :--- | :--- | :--- |
| `zim_scan.rs` | Header-only `.zim` / `.zim.idx` scanner & stat-only storage summary | `<= 8 KiB` prefix before `"tiers"`, `<= 2 MiB` fallback cap, 80-byte `.zim` header read, zero archive hashing |
| `metrics_db.rs` | Lock-free `AtomicU64` counters + embedded `redb` ACID persistence + Prometheus renderer | `4 MiB` `redb` cache cap (`< 5 MiB` RAM), 12 s background flush + shutdown flush, fixed RRD row caps |
| `policy.rs` | Policy, rate limits, quotas, schedules, peer metrics, atomic state persistence | `parking_lot::RwLock`, serialized unique-temp atomic rename, `MAX_TRACKED_PEERS = 512`, `PEER_TTL_SECS = 86400`, graceful `ENOSPC` degradation |
| `sidecar.rs` | Axum HTTP server exposing `/sidecar/*`, `/api/mesh/*`, and `GET /metrics` | `parking_lot::RwLock`, `MAX_KNOWN_PEERS = 1024` (LRU), `MAX_SYNC_JOBS = 256` (`24 h` TTL) |
| `main.rs` | CLI/env entrypoint (`nosignalmesh-node` and alias `openmapzim-iroh`) | Graceful `SIGINT`/`SIGTERM` handler draining background `MetricsFlushHandle` and routers |

No Apache Arrow/Parquet writer or Vector log-shipper daemon is compiled into `nosignalmesh-node`.

## 2. Header-Only `.zim` / `.zim.idx` Scanner Contract

1. **Prefix scan:** Open `<archive>.zim.idx` and read at most `8192` bytes. Scan outside quoted JSON strings at brace depth `1` for the comma preceding `"tiers":`. Truncate before that comma, append `}`, and parse top-level fields (`bounds`, `tile_count` / `tileCount` / `entry_count` / `total_tiles`, `region`, `title`, `version`, `format`).
2. **Bounded fallback:** If `"tiers"` is absent or fails prefix parse and `file_size <= 2 MiB`, parse the full JSON file and immediately discard `"tiers"`. If `file_size > 2 MiB`, return empty metadata with `skipped_oversize = true` without allocating or reading the rest of the file.
3. **Stat-validated cache:** Cache entries keyed by path validate `(size_bytes, mtime_ns, idx_present, idx_bytes, idx_mtime_ns)`. Unchanged files serve directly from memory and increment `nosignalmesh_zim_scan_cache_hits_total`.
4. **Binary header:** Read at most `80` bytes from `.zim` files to validate magic `ZIM\x04` and decode version, entry count, cluster count, and checksum position.
5. **Storage calculation:** `compute_storage_summary()` walks directories using `symlink_metadata()` only; it never reads file contents or computes hashes.

## 3. Embedded `redb` Metrics & RRD Rollup Schema

Database path: `<state_dir>/metrics.redb` (pure-Rust copy-on-write B+ tree, `Builder::new().set_cache_size(4 * 1024 * 1024)`).

| Table | Key | Value | Retention / Bound |
| :--- | :--- | :--- | :--- |
| `counters_v1` | `&str` | `u64` | Monotonic lifetime counters, rolling quota counters, flush count/timestamp |
| `meta_v1` | `&str` | `&str` | Active UTC quota window keys (`YYYY-MM-DD`, `YYYY-MM`) |
| `rrd_1m_v1` | `u64` (bucket unix s) | `[u8; 32]` (`4 × u64` LE) | Max `1,440` rows (`1 min × 24 h`), oldest pruned on commit |
| `rrd_1h_v1` | `u64` (bucket unix s) | `[u8; 32]` (`4 × u64` LE) | Max `2,160` rows (`1 hr × 90 d`), oldest pruned on commit |
| `rrd_1d_v1` | `u64` (bucket unix s) | `[u8; 32]` (`4 × u64` LE) | Retained indefinitely (`~11.4 KiB/yr` payload, `< 1 MiB/yr` on disk) |

Each RRD record stores `(wan_upload_bytes, wan_download_bytes, lan_upload_bytes, lan_download_bytes)` deltas accumulated since the previous successful commit. On write failure, `last_flushed` watermarks are preserved so deltas are not lost once storage recovers.

### Flush Semantics

- Background task commits dirty counters every `12 s` (`DEFAULT_FLUSH_INTERVAL`).
- On `SIGINT` or `SIGTERM` (Unix), the server stops accepting new HTTP requests, cancels the periodic timer, executes a final synchronous ACID flush to `metrics.redb`, and shuts down the QUIC routers.

## 4. Concurrency, Bounds & `ENOSPC` Hardening

- **No lock poisoning:** `PolicyEngine` and `SidecarState` use `parking_lot::RwLock` / `parking_lot::Mutex`. The `SyncJobStatus` progress sink shared with `swarm.rs` uses poison-recovering accessors (`read_job_status` / `write_job_status`).
- **Race-free atomic persistence:** `persist_locked()` acquires a dedicated `persist_lock`, snapshots in-memory state under a brief read lock, writes JSON to `<name>.json.tmp.<pid>.<seq>`, calls `sync_all()`, and atomically renames into place. Any failed temp file is unlinked.
- **Bounded collections:**
  - `PolicyRuntimeState.peers`: `MAX_TRACKED_PEERS = 512`, `PEER_TTL_SECS = 86400`.
  - `peer_up_buckets` / `peer_down_buckets`: `lru::LruCache` capped at `512`.
  - `SidecarState.known_peers`: `lru::LruCache` capped at `1024`.
  - `SidecarState.sync_jobs` / `job_order`: `MAX_SYNC_JOBS = 256`, `SYNC_JOB_TTL_SECS = 86400` (non-running jobs evicted first; hard cap `2 × max_jobs`).
- **Graceful `ENOSPC` degradation:** `StorageFull` or raw OS errors `28` (`ENOSPC`), `69` (`EDQUOT` macOS), and `122` (`EDQUOT` Linux) log a warning, increment `persist_errors_total` and `enospc_errors_total`, set `degraded = true`, keep in-memory counters intact, and return `Ok(())` so seeding and read APIs remain available.

## 5. HTTP Endpoints

| Method | Path | Content-Type | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/metrics` | `text/plain; version=0.0.4; charset=utf-8` | Prometheus/OpenMetrics text exposition for all `nosignalmesh_*` metrics |
| `GET` | `/api/mesh/health` | `application/json` | Node identity, relay/network mode, bwprobe guard, storage usage |
| `GET` | `/api/mesh/summary` | `application/json` | Unified dashboard summary (`nosignalmesh.summary.v1`) including `metrics_db` and `storage` |
| `GET` | `/api/mesh/storage` | `application/json` | Stat-only storage breakdown and budget percentage |
| `GET` | `/api/mesh/inventory` | `application/json` | Header-only `.zim`/`.zim.idx` inventory (`nosignalmesh.inventory.v1`) with cache hit/miss counters |
| `GET` | `/api/mesh/stats` | `application/json` | Counters, rolling quota usage, LEDBAT state, `metrics_db` status, swarm summary |
| `GET` | `/api/mesh/addr` | `application/json` | Public endpoint address and seeded blobs |
| `GET` | `/api/mesh/sync/jobs` | `application/json` | Bounded sync job list |

All pre-existing `/sidecar/*` endpoints remain available unchanged.

## 6. Prometheus Metric Families

- `nosignalmesh_build_info{binary,version,site}`
- `nosignalmesh_uptime_seconds`
- `nosignalmesh_{wan,lan}_{upload,download}_bytes_total`, `nosignalmesh_wan_exempt_lan_bytes_total`
- `nosignalmesh_quota_{daily,monthly}_{upload,download}_bytes`
- `nosignalmesh_chunks_{served,downloaded}_total`, `nosignalmesh_bao_verify_failures_total`
- `nosignalmesh_policy_denials_total`, `nosignalmesh_http_requests_total`
- `nosignalmesh_peers_tracked`, `nosignalmesh_known_peers`, `nosignalmesh_seeded_blobs`
- `nosignalmesh_active_swarms`, `nosignalmesh_sync_jobs_{active,total}`
- `nosignalmesh_storage_{used,budget}_bytes`
- `nosignalmesh_ledbat_rtt_{p50,p95}_ms`, `nosignalmesh_ledbat_aimd_scale`, `nosignalmesh_ledbat_backoff_active`
- `nosignalmesh_metrics_db_flushes_total`, `nosignalmesh_metrics_db_degraded`
- `nosignalmesh_metrics_db_rrd_rows{window="1m|1h|1d"}`
- `nosignalmesh_persist_errors_total`, `nosignalmesh_enospc_errors_total`
- `nosignalmesh_zim_scan_cache_{hits,misses}_total`

## 7. Brand & Legacy Aliases

Per `docs/BRAND_ARCHITECTURE.md`:
- Binary: `nosignalmesh-node` (legacy alias `openmapzim-iroh`)
- ALPN: `/nosignalmesh/bao-range/1`, `/nosignalmesh/bwprobe/1` (legacy `/openmapzim/*` accepted)
- Env vars: `NOSIGNAL_SITE_NAME`, `NOSIGNAL_CACHE_DIR` (legacy `OPENMAPZIM_*` accepted)
