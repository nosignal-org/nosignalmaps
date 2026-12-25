# NoSignalMesh Single-Binary Consolidation Plan

## 1. Objective

Consolidate the edge seeder control plane, header-only archive scanner, reboot-safe embedded metrics database, dashboard aggregation APIs, and Prometheus/OpenMetrics scraping endpoint into the single Rust binary `nosignalmesh-node` (legacy binary alias `openmapzim-iroh`).

This removes the mandatory runtime split between a Python HTTP aggregator (`openmapzim-node`) and the Rust QUIC/Iroh engine (`openmapzim-iroh`) for standard edge seeder nodes, lowering memory footprint, eliminating cross-container RPC latency, and hardening concurrent state persistence.

## 2. Explicit Architectural Boundary

`nosignalmesh-node` is a lean edge P2P seeder and control-plane binary:

- **In scope:** QUIC/Iroh transport (`/nosignalmesh/bao-range/1`, `/nosignalmesh/bwprobe/1`, plus legacy `/openmapzim/*` aliases), lock-free `AtomicU64` hot counters, embedded pure-Rust `redb` ACID metrics/RRD persistence (`< 5 MiB` cache budget), header-only `.zim`/`.zim.idx` scanning, bounded LRU/TTL caches, native `/api/mesh/*` dashboard endpoints, and Prometheus text exposition at `GET /metrics`.
- **Out of scope (explicitly excluded):** Embedding Apache Arrow/Parquet writers or bundling a log-shipper/Vector daemon inside the edge seeder binary. Long-term analytical warehousing and multi-node log pipelines remain external consumers of `GET /metrics` (via Prometheus, Grafana, or OpenObserve).

## 3. Work Packages

1. **Header-only archive scanner (`src/zim_scan.rs`):**
   - Reads at most 8 KiB prefix from `.zim.idx` files before the top-level `"tiers"` key, with a 2 MiB fallback cap when `"tiers"` is absent.
   - Reads only the 80-byte binary header of `.zim` files and caches `(size_bytes, mtime_ns)` metadata so summary, inventory, and storage endpoints never hash uncached archives.
2. **Reboot-safe embedded metrics store (`src/metrics_db.rs`):**
   - Lock-free `AtomicU64` hot-path counters with background batched ACID flushing every 12 seconds (`10–15 s` window) plus graceful `SIGTERM`/`SIGINT` flush.
   - Embedded `redb` (`4.6`, 4 MiB cache cap) storing monotonic lifetime counters, rolling UTC daily/monthly quota windows, and fixed-size RRD rollups (`1m × 24h` = 1,440 rows, `1h × 90d` = 2,160 rows, `1d` indefinite).
3. **Concurrency, bounds, and `ENOSPC` hardening (`src/policy.rs`, `src/sidecar.rs`, `src/main.rs`):**
   - Replace lock-poisoning `std::sync::RwLock` `.unwrap()` calls with `parking_lot::RwLock` and poison-safe helpers on the external `swarm.rs` progress sink.
   - Serialize `persist_locked()` and write unique per-call temp files (`<name>.json.tmp.<pid>.<seq>`) to eliminate concurrent rename races.
   - Bound `peers`, `peer_up_buckets`/`peer_down_buckets`, `known_peers`, and `sync_jobs` with LRU/TTL eviction.
   - Degrade gracefully on `ENOSPC`/`EDQUOT` without panicking or losing in-memory counters, surfacing `degraded` state on `/api/mesh/stats` and `GET /metrics`.
4. **Native HTTP surface & deployment artifacts:**
   - Serve `/metrics`, `/api/mesh/health`, `/api/mesh/summary`, `/api/mesh/storage`, `/api/mesh/inventory`, `/api/mesh/stats`, `/api/mesh/addr`, and `/api/mesh/sync/jobs` directly from `nosignalmesh-node`.
   - Ship `deploy/seeder-node/docker-compose.single.yml` (single `nosignalmesh-node` container plus optional `kiwix` profile) and `deploy/monitoring/nosignalmesh-dashboard.json`.

## 4. Compatibility & Rollout

- All legacy `/sidecar/*` HTTP endpoints, `openmapzim-iroh` binary alias, `openmapzim_iroh` library crate (UniFFI stability), and `openmapzim://*` / `/openmapzim/*` protocol aliases remain active.
- Existing `mesh_config.json` and `mesh_state.json` files are loaded transparently; legacy lifetime byte counters monotonically floor-seed `metrics.redb` on first boot.
- Operators can adopt `docker-compose.single.yml` incrementally without changing archive formats or downstream scraper contracts.
