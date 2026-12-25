# NoSignalMesh Consolidation Validation Specification

## 1. Test Matrix

| ID | Area | Verification Method | Pass Criterion |
| :--- | :--- | :--- | :--- |
| `VAL-01` | Header-only `.zim.idx` scan | Rust unit test `idx_header_scan_stops_before_huge_tiers_payload` | Reads `<= 8 KiB` from a `> 3 MiB` `.zim.idx`, parses `region`/`title`/`tile_count`/`bounds`, ignores `"tiers"` inside quoted strings |
| `VAL-02` | Bounded `.zim.idx` fallback | Rust unit test `idx_fallback_respects_2mib_cap` | Small JSON without `"tiers"` uses fallback; `> 2 MiB` file without `"tiers"` in prefix sets `skipped_oversize = true` and reads `<= 8 KiB` |
| `VAL-03` | Stat-validated scan cache | Rust unit test `zim_scan_cache_reuses_stat_metadata_and_reads_80b_header` | First scan decodes 80-byte ZIM header (`cache_misses = 1`); repeat scan returns `cache_hits = 1` with zero additional bytes read |
| `VAL-04` | Reboot-safe `redb` metrics | Rust unit test `reboot_safe_persistence_across_reopen` & `metrics_db_persists_counters_across_policy_engine_reopen` | Lifetime counters, quota counters, and RRD buckets survive close + reopen intact and accumulate deltas in the same minute bucket |
| `VAL-05` | RRD fixed row bounds | Rust unit tests `rrd_rollups_enforce_fixed_row_bounds` & `rrd_1h_caps_at_2160_rows_while_1d_retains` | `rrd_1m` capped at `1,440`, `rrd_1h` capped at `2,160`, `rrd_1d` retained indefinitely, DB size `< 4 MiB` |
| `VAL-06` | Graceful shutdown flush | Rust unit test `background_flusher_persists_on_shutdown` | Pending dirty counters are committed to `metrics.redb` on `MetricsFlushHandle::shutdown()` |
| `VAL-07` | Concurrent persist race elimination | Rust stress test `concurrent_persist_has_zero_rename_races` | 12 threads × 30 concurrent transfers + policy writes produce exact totals, valid JSON, and zero leftover `.tmp.*` files |
| `VAL-08` | Graceful `ENOSPC` degradation | Rust unit test `enospc_degrades_gracefully_without_losing_counters` | `StorageFull` and raw OS error `28` set `degraded = true`, increment error counters, return `Ok(())`, and preserve in-memory counting |
| `VAL-09` | Bounded LRU/TTL eviction | Rust unit tests `peer_map_evicts_expired_ttl_and_enforces_lru_cap` & `sync_jobs_prune_expired_and_enforce_bound` | Expired entries dropped; remaining entries capped at `max_peers` / `max_jobs` keeping newest entries |
| `VAL-10` | Native HTTP & Prometheus exposition | Rust test `mesh_consolidation_endpoints_and_prometheus_metrics` + pytest `tests/test_rust_mesh_consolidation.py` | Live `nosignalmesh-node` binary serves `GET /metrics` (`text/plain; version=0.0.4`), `/api/mesh/summary`, `/api/mesh/storage`, `/api/mesh/inventory`, `/api/mesh/stats` |
| `VAL-11` | Single-container compose & dashboard JSON | Pytest `tests/test_rust_mesh_consolidation.py` | `docker-compose.single.yml` and `nosignalmesh-dashboard.json` parse cleanly and reference canonical metric/endpoint names |
| `VAL-12` | Public repository hygiene | Pytest `tests/test_public_repo_hygiene.py` | Zero backlog IDs, personal handles, homelab hostnames, site labels, private LAN subnets, or GCP project IDs |

## 2. Offline Verification Commands

```bash
# 1. Rust unit, concurrency, redb, and router integration tests (offline)
cd rust/openmapzim-iroh
cargo test --offline

# 2. End-to-end binary, deployment JSON, and hygiene tests
pytest tests/test_rust_mesh_consolidation.py tests/test_public_repo_hygiene.py -v
```
