# NoSignalMaps UHD 1m LiDAR Cloud Build — GCP Spot Fleet Plan

> **Status:** Implementation & Cloud Fleet Execution Plan — Ready for Wave 1 Pilot Go/No-Go
> **Audit Baseline:** 2026-12-23 (`uhd_lidar_coverage_audit.json`: 27 staged 1m DEM sites + 1 Alaska raw-LPC deferred site)
> **Companion Docs:** [`UHD_LIDAR_CLOUD_SPEC.md`](UHD_LIDAR_CLOUD_SPEC.md) · [`UHD_LIDAR_CLOUD_VALIDATION_SPEC.md`](UHD_LIDAR_CLOUD_VALIDATION_SPEC.md) · [`UHD_LIDAR_USER_AND_APP_GUIDE.md`](UHD_LIDAR_USER_AND_APP_GUIDE.md) · [`CORPUS_OPTIMIZATION_PLAN.md`](CORPUS_OPTIMIZATION_PLAN.md)
> **Automated TDD Suite:** [`../tests/test_uhd_lidar_cloud_tdd.py`](../tests/test_uhd_lidar_cloud_tdd.py)
> **Canonical Pack Pattern:** `nosignal_terrain_uhd_<slug>.zim` + `nosignal_terrain_uhd_<slug>.zim.idx`
> **Target Codec:** Strictly lossless Mapbox Terrain-RGB (`0.1 m` precision), WebP `lossless=True, method=6, quality=100` (`max_abs_error == 0.0 m`)

---

## 1. Executive Summary & Verified Coverage Baseline

### 1.1 Strategic Objective

Build **27 standalone, optional, 1m bare-earth LiDAR UHD Terrain-RGB ZIM packs** (`nosignal_terrain_uhd_<slug>.zim` + `.zim.idx`) delivering native `z16` (~1.6–2.2 m/px) and selective `z17` (~0.9–1.1 m/px) relief strictly where **USGS 3DEP 1m LiDAR GeoTIFF DEMs** are staged — with **zero upsampling** from 10m NED or 30m Copernicus GLO-30.

By upgrading from the legacy `scripts/gcp_fleet_build.sh` architecture (whole-region `c4d-standard-48-lssd` VMs, per-boot `docker build`, Drive-backed tar checkpointing, `method=1` WebP) to **right-sized high-CPU Spot nodes (`c2d-highcpu-32` / `c3d-highcpu-30`), prebuilt container images, intra-region latitude/chunk sharding, tuned GDAL `/vsicurl/` pooling, and GCS-backed `.blake3`/`.sha256` chunk manifests**, the entire **Recommended Hybrid (~42.44 GB m6, 3.28M tiles)** builds in **~35 min expected wall-clock** (**~$3.65 Spot**) and the **Full `z16+z17` corpus (~80.57 GB m6, 6.74M tiles)** builds in **~58 min expected wall-clock** (**~$7.51 Spot**) within existing 9-region US vCPU quotas (`748` vCPU total).

### 1.2 Verified Audit Totals (`uhd_lidar_coverage_audit.json`)

| Cohort | Sites (Staged / Total) | Covered Area (`km²`) | Slope-Filtered Eff. Area (`km²`) | `z16` Tiles | `z17` Tiles | `z16`-only (`m1` / `m6` GB) | Rec Hybrid (`m1` / `m6` GB) | All `z16+z17` (`m1` / `m6` GB) |
| :--- | :---: | ---: | ---: | ---: | ---: | :---: | :---: | :---: |
| **Original 10 Targets** | 10 / 10 | 196,706.7 | 139,925.5 | 645,925 | 2,583,707 | 11.21 / **9.87** | 19.85 / **17.47** | 43.93 / **38.66** |
| **Additional 17 Staged** *(+1 AK 0-DEM placeholder)* | 17 / 18 | 197,704.3 | 149,388.2 | 702,064 | 2,808,255 | 12.15 / **10.70** | 28.37 / **24.97** | 47.63 / **41.91** |
| **Combined Fleet Total** | **27 / 28** | **394,411.0** | **289,313.7** | **1,347,989** | **5,391,962** | **23.36 / 20.57** | **48.22 / 42.44** | **91.56 / 80.57** |

- **Source inventory across the 27 staged sites:** `8,904` staged USGS 3DEP 1m GeoTIFFs across `205` unique projects (`235` site-project mappings).
- **Recommended Hybrid split:** `15` sites at `z16+z17` (`2,411,035` tiles), `12` sites at `z16`-only (`865,783` tiles) -> **`3,276,818` total tiles** (`42.438 GB` m6 / `48.223 GB` m1).
- **Full `z16+z17` corpus:** `1,347,989` `z16` + `5,391,962` `z17` = **`6,739,951` total tiles** (`80.570 GB` m6 / `91.558 GB` m1).
- **`m6` vs `m1` byte win:** WebP `method=6, quality=100` saves **~12.0%** over `method=1, quality=50` on every pack (`-5.78 GB` on Recommended Hybrid; `-10.99 GB` on Full `z16+z17`) with strictly `0.0 m` elevation error.
- **Deferred site:** `ak_chugach_juneau` (`0.0 km²` / `0.0%` staged 1m DEM, `0` GeoTIFFs, **`8,330` raw LPC point-cloud tiles**) — excluded from Phase 1 GeoTIFF Spot fleet; handled in Phase 2 PDAL pipeline (Section 7.3).

### 1.3 Key Planning Principles

1. **Strict cost guardrail preserved:** Every live fleet script keeps `--dry-run` default/safe and refuses `gcloud compute instances create` without explicit `--confirm-billable`.
2. **Compute-bound right-sizing:** Unlike `method=1` I/O-bound builds, `method=6, quality=100` WebP encoding shifts the bottleneck decisively to CPU integer SIMD — demanding high-CPU Spot SKUs (~2 GB RAM/vCPU) rather than memory-heavy `standard` SKUs (4 GB RAM/vCPU).
3. **Zero wasted preemption time:** Prebuilt Artifact Registry images cut boot time from ~3–4 min to ~25–35 s; GCS per-chunk `.blake3`/`.sha256` staging + 30 s preemption hook caps lost work to **1–3 min** per interruption.
4. **Horizontal sharding kills tail latency:** Heavy multi-project packs (`pnw_cascades_olympics`, `ozarks_ouachitas`, `wv_nrg_monongahela`, `sd_black_hills_badlands`, `smokies_pisgah`) split into parallel chunk/latitude shards merged deterministically at assembly time.
5. **Public-clean security posture:** Zero hardcoded secrets, tokens, OAuth credentials, or private IPs anywhere in repo scripts, container images, or docs.

---

## 2. Forensic Retrospective of Previous GCP Fleet Builds

Analysis of `scripts/gcp_fleet_build.sh`, `scripts/gcp_imagery_fleet_build.sh`, `terrazim/tiles/chunked_builder.py`, `terrazim/fetch/dem.py`, `deploy/builder/Dockerfile.builder`, and all **12 historical fleet runs** under `.gcp_reports/` (`fleet_20261217-*` through `fleet_20261218-*`).

### 2.1 Historical Run Ledger (`.gcp_reports/`, 90 Spot VMs Launched)

| Run Stamp | Planned Scripts | Created VMs | Workers | `ckpt_every` | Sync Interval | `--no-pmtiles` | `rclone.conf` Path | Forensic Milestone / Failure Mode |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- | :--- |
| `fleet_20261217-205959` | 0 | 0 | — | — | — | No | none | Initial dry/aborted CONUS dispatch |
| `fleet_20261217-210049` | 0 | 5 | — | — | — | No | none | CONUS super-region test (`us-east1`, `us-east4`, `us-central1`) |
| `fleet_20261217-210724` | 0 | 5 | — | — | — | No | none | CONUS super-region retry |
| `fleet_20261218-032408` | 8 | 9 | `48` | — | — | No | `/dev/shm/rclone.conf` | **No checkpointing / no `on_preempt` trap.** `us-ut` retried `+45.7 min` from zero |
| `fleet_20261218-041343` | 15 | 10 | `48` | — | — | No | `/dev/shm/rclone.conf` | 389 min span; `us-az` retried `+305.1 min` after loss of uncheckpointed run |
| `fleet_20261218-124523` | 8 | 3 | `48` | `15` | `30s` | No | `/dev/shm/rclone.conf` | Added `--checkpoint-dir` + `on_preempt` + `sleep 30` sync. **Bug:** systemd `RemoveIPC=yes` wiped `/dev/shm/rclone.conf` |
| `fleet_20261218-135523` | 8 | 0 | `48` | `15` | `30s` | No | `/root/rclone.conf` | Fixed credential path (`0600 root:root`) + added `REQUIRE_UPLOAD=1` fail-fast gate |
| `fleet_20261218-140644` | 20 | 11 | `16` | `25` | `30s` | **Yes** | `/root/rclone.conf` | Dropped workers `48 -> 16`, added `--no-pmtiles`, raised `ckpt_every 15 -> 25`; 11 VMs in `5.2 min` |
| `fleet_20261218-141415` | 30 | 3 | `16` | `25` | `30s` | Yes | `/root/rclone.conf` | Supplemental retries (`us-mt`, `us-il`, `us-ks`) |
| `fleet_20261218-152037` | 32 | 17 | `16` | `25` | `30s` | Yes | `/root/rclone.conf` | **Spot exhaustion + preemption storm:** `us-tx-east` hit `z_try=11`, `us-ok` `z_try=8`, `us-la` `z_try=5`; `us-in` retried twice (`+54.0m`, `+91.0m`) |
| `fleet_20261218-175325` | 45 | 20 | `16` | `25` | **`120s`** | Yes | `/root/rclone.conf` | Added `RCLONE_UPLOAD_FLAGS` (`--drive-chunk-size 128M --retries 15 --low-level-retries 30`), sync `--transfers 2`; `us-tx-east` hit `z_try=14`, `us-ar` `z_try=10` |
| `fleet_20261218-212906` | 21 | 7 | `16` | `25` | `120s` | Yes | `/root/rclone.conf` | Clean Canada wave; 7 VMs launched in `1.9 min` |

- **Regional distribution of the 90 historical VMs:** `us-central1` (17), `us-east1` (13), `us-east4` (11), `us-west1` (10), `us-west4` (10), `us-east5` (9), `us-west3` (8), `us-south1` (6), `us-west2` (6) across **16 zones**.
- **Regions with highest launch/retry churn (>=3 VMs):** `us-ut` (4), `us-mt` (4), `us-ca` (3), `us-wv` (3), `us-in` (3).
- **Machine families used previously:**
  - `scripts/gcp_fleet_build.sh`: `c4d-standard-48-lssd` (primary), `c4-standard-48-lssd`, `n4d-standard-48` (fallback), and `*-16*` equivalents when `--workers 16` (`$0.27–$0.47/hr` Spot vs `$0.80–$1.38/hr` for 48-vCPU).
  - `scripts/gcp_imagery_fleet_build.sh`: `e2-standard-4` (with `n2d-standard-4`, `n2-standard-4`, `e2-standard-8` fallbacks) — correctly sized for polite `10 RPS` rate-limited imagery fetches, **not** suitable for CPU-heavy WebP `m6` encoding.

### 2.2 Root-Cause Bottlenecks Identified & Keep vs. Upgrade Matrix

| Subsystem | Previous Implementation | Observed Bottleneck / Failure | Action | UHD 1m LiDAR Upgrade |
| :--- | :--- | :--- | :---: | :--- |
| **Credential staging** | `/dev/shm/rclone.conf` -> `/root/rclone.conf` (`0600`) | systemd `RemoveIPC=yes` silently erased `/dev/shm/rclone.conf` mid-run | **Keep** | Keep `/root/rclone.conf` (or GCE workload identity for GCS — zero long-lived keys on VM) + `REQUIRE_UPLOAD=1` fail-fast check |
| **Detached VM lifecycle** | `systemd-run --unit=terrazim-build` + self-DELETE via metadata token + `discover_live_vms()` adoption | Survived laptop sleep/SSH drops cleanly; zero orphaned `$0/hr` idle VMs | **Keep** | Keep detached `systemd-run`, pre-adoption, self-DELETE trap, and post-fleet surviving-VM audit |
| **PMTiles duplication** | `--no-pmtiles` added in `140644` | Earlier runs wasted CPU/disk building redundant `.pmtiles` inside ZIM-only jobs | **Keep** | Always pass `--no-pmtiles --no-compare --no-hydrography --data-only` |
| **Cost guardrail** | `--dry-run` zero-API-call plan; `--confirm-billable` gate | Prevented accidental launches | **Keep** | Preserve identically in UHD orchestrator |
| **LPT job ordering** | Missing in `gcp_fleet_build.sh`; present (`SORT_LARGEST_FIRST=1`) in `gcp_imagery_fleet_build.sh` | Small packs consumed early slots while giant states ran late | **Port & Upgrade** | Enable LPT ordering across all **shards**, launching heaviest shards first |
| **Worker count & SKU** | `c4d-standard-48-lssd` (`192 GiB` RAM, `$1.10–$1.30/hr`), later throttled to `--workers 16` | Paying for 4 GB/vCPU RAM while `method=1` sat I/O-bound; `48` spawned processes competed on TNM/Drive | **Upgrade** | Right-size to **`c2d-highcpu-32`** / **`c3d-highcpu-30`** (~2 GB/vCPU) with tuned `workers` & GDAL pooling |
| **Container bootstrap** | Per-VM `docker build -f deploy/builder/Dockerfile.builder` on every boot | Re-compiled/installed Python wheels + DuckDB `httpfs`/`spatial` on every Spot launch & retry (**2–4 min lost/VM**) | **Upgrade** | Prebuild & push immutable `terrazim-builder:uhd-<sha>` to GCP Artifact Registry (regional cache) -> **~25–35 s pull** |
| **Checkpoint bus** | Uncompressed `.tar` synced to **Google Drive** every `30s` -> `120s` via `rclone copy` | Drive API QPS throttling, slow retries, zero per-chunk cryptographic checksums, risk of partial/corrupt resume | **Upgrade** | **GCS regional staging bucket** with per-chunk `.tar.zst`/`.tar` + `.blake3`/`.sha256` JSON manifests; promote only final verified `.zim + .zim.idx` to Google Drive |
| **WebP encoder** | `chunked_builder.py` hardcodes `lossless=True, quality=50, method=1` (`terrain_rgb.py` uses `quality=100`, default `method=4`) | Leaves **~12%** avoidable ZIM size (`+5.78 GB` hybrid, `+10.99 GB` full) | **Upgrade** | Parameterize `--webp-method 6 --webp-quality 100` (exact lossless `0.0 m` error) |
| **Intra-region parallelism** | 1 Spot VM = 1 whole region | Mega-packs create severe tail latency and large preemption blast radius | **Upgrade** | Add `--shard-id / --shard-count` deterministic latitude/chunk sharding across heaviest sites |
| **GDAL `/vsicurl/` & cache** | `GDAL_CACHEMAX=256`, `GDAL_HTTP_MAX_RETRY=3`, no `GDAL_HTTP_MULTIPLEX`, no `GDAL_NUM_THREADS=1` | Excessive HTTP handshakes on 1m GeoTIFFs; potential BLAS/GDAL thread oversubscription inside `ProcessPoolExecutor` | **Upgrade** | Tune HTTP/2 multiplexing, range coalescing, `VSI_CACHE`, `GDAL_NUM_THREADS=1`, and per-worker `GDAL_CACHEMAX` (Section 3.3) |

---

## 3. CPU, RAM, Disk & GDAL Optimization Math

Target envelope on every Spot worker node: **>=85–95% sustained CPU utilization**, **<=75–80% peak RSS memory watermark**, **zero OOM kills**, and **minimal `/vsicurl/` tail stalls**.

### 3.1 Workload Profile: Why WebP `method=6, quality=100` Flips the Bottleneck

From the Homelab 16C/32T calibration in [`CORPUS_OPTIMIZATION_PLAN.md`](CORPUS_OPTIMIZATION_PLAN.md) (§4.4):
- Repacking with `webp_lossless_m4_q90` ran at **`427.9` kept tiles/s** across 32 threads (`~13.4` tiles/s per vCPU thread) — already CPU-bound.
- Moving from `method=4` to **`method=6, quality=100`** (exhaustive libwebp entropy coding, color cache, and spatial prediction search) is **~2.5–3.5× more CPU-intensive** per tile, yielding an estimated **`3.8–5.4` tiles/s/vCPU** pure encode throughput.
- Including amortized `/vsicurl/` COG window clips (once per chunk, shared across all `z16+z17` tiles in that chunk), `rasterio.warp.reproject(..., Resampling.cubic)`, `encode_terrain_rgb`, and disk/GCS writes, realistic sustained end-to-end throughput per `32`-vCPU node is:
  - **Conservative (low):** `2.5` tiles/s/vCPU -> **`80` tiles/s** (`c2d-highcpu-32`) / **`75` tiles/s** (`c3d-highcpu-30`)
  - **Expected (mid):** `3.8` tiles/s/vCPU -> **`120` tiles/s** (`c2d-highcpu-32`) / **`114` tiles/s** (`c3d-highcpu-30`)
  - **Optimistic (high):** `5.0` tiles/s/vCPU -> **`160` tiles/s** (`c2d-highcpu-32`) / **`150` tiles/s** (`c3d-highcpu-30`)
- **Critical implication:** Because each `256×256` tile only spends ~5–10% of wall time in COG fetch/reproject (when chunk-cached) and **~90–95% in libwebp integer CPU loops**, we want **high-IPC AMD Zen cores with ~2 GiB RAM/vCPU** — *not* expensive `standard` 4 GiB/vCPU SKUs.

### 3.2 GCP Spot Machine Family Right-Sizing & Memory Budget

| Machine Type | Arch (Cores / vCPUs) | RAM (GiB/vCPU) | Est. US Spot USD/hr* | Optimal Workers | Peak Est. RSS | Verdict |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **`c2d-highcpu-32`** | AMD Milan Zen 3 (16C / 32T) | 64 GiB (**2.0**) | `$0.34–$0.52` | `30`–`32` *(+1 async I/O thread)* | `~26–34 GiB` (**41–53%**) | **Primary Workhorse** — best perf/$ and deep US Spot pool |
| **`c3d-highcpu-30`** | AMD Genoa Zen 4 (15C / 30T) | 59 GiB (**1.97**) | `$0.38–$0.58` | `28`–`30` | `~24–32 GiB` (**41–54%**) | **Primary Co-Equal** — faster AVX2/IPC per vCPU; great diversity fallback |
| `n2d-highcpu-32` | AMD Rome/Milan (16C / 32T) | 32 GiB (1.0) | `$0.28–$0.44` | `20`–`24` *(capped by RAM)* | `~22–26 GiB` (**69–81%**) | **Secondary Fallback** — tight RAM margin; lower `GDAL_CACHEMAX` to `128` MB |
| `c2d-highcpu-16` / `c3d-highcpu-16` | AMD Zen 3/4 (8C / 16T) | 32 GiB (2.0) | `$0.17–$0.29` | `15`–`16` | `~14–18 GiB` (**44–56%**) | **Small-Site / Gap-Filler** — packs neatly into `us-west2` leftover `16` vCPU |
| `c4d-standard-48-lssd` | AMD Turin Zen 5 (24C / 48T) | 192 GiB (4.0) | `$1.10–$1.30` | `46`–`48` | `~42–55 GiB` (**22–29%**) | **Avoid for general UHD** — ~2.5× cost/hr vs `c2d-highcpu-32`, 135+ GiB idle RAM; use **only** as final ZIM-assembly node if needed |

*\*Spot hourly ranges are planning estimates for US regions (excluding regional SKU variance and boot/scratch disk); verify live pricing and quota via `--dry-run` before launching.*

**Per-worker RSS math (worst-case on `c2d-highcpu-32`, 64 GiB RAM, `workers=32`):**
```text
Python 3.12 + numpy + rasterio + shapely + pyproj + Pillow base:  ~140 MB / worker
GDAL_CACHEMAX = 256 MB (block cache per spawned worker process):    ~256 MB / worker
VSI_CACHE_SIZE = 16 MB (compressed HTTP range cache):              ~16 MB / worker
LRU raster handles (MAX_OPEN_HANDLES = 32 for UHD chunks):         ~48 MB / worker
libwebp method=6 encoding workspace + active 260×260 float32 buf:  ~30 MB / worker
-----------------------------------------------------------------------------------
Worst-case peak per worker:                                       ~490 MB / worker
32 workers × 490 MB                                             = ~15.7 GB (~14.6 GiB)
+ Host OS + Docker + systemd + async uploader + tmpfs prefetch  = ~10–14 GiB
-----------------------------------------------------------------------------------
Total worst-case node RAM (peak chunk):                         = ~26–30 GiB / 64 GiB (41–47%)
Safety headroom against Linux OOM killer:                       = >=34 GiB free (ZERO OOM)
```

> [!TIP]
> **Why `workers=30` (on `c3d-highcpu-30`) or `workers=31` (on `c2d-highcpu-32`) + `task_batch_size` matters:** Reserving **1 virtual thread** for OS scheduling, the background GCS checkpoint uploader, and prefetching the next chunk's `/vsicurl/` GeoTIFFs prevents encoder stalls between chunks — keeping overall CPU pinned in the **88–95%** band with flat memory. On `n2d-highcpu-32` (`32 GiB` RAM), enforce `GDAL_CACHEMAX=128`, `VSI_CACHE_SIZE=8388608` (8 MiB), `MAX_OPEN_HANDLES=24`, and `workers=24` (`24 × ~340 MB ≈ 8.2 GiB` workers + `~6 GiB` OS/prefetch = `~14.2 GiB` / `32 GiB`, **44% watermark**).

### 3.3 GDAL, Threading & HTTP `/vsicurl/` Tuning Matrix

Pin **one** compute thread per spawned Python worker (`GDAL_NUM_THREADS=1`, OpenMP/BLAS = `1`) so `ProcessPoolExecutor` handles all parallelism cleanly with zero thread-pool contention.

| Environment Variable / Parameter | Current Repo Value | Recommended UHD Value | Reason |
| :--- | :--- | :--- | :--- |
| `GDAL_NUM_THREADS` | unset | **`1`** | Eliminates oversubscription inside 30–32 spawned worker processes |
| `OMP_NUM_THREADS` / `OPENBLAS_NUM_THREADS` / `MKL_NUM_THREADS` | unset | **`1`** | Same — prevents hidden numpy/GDAL thread explosions |
| `GDAL_CACHEMAX` | `256` (`terrain_rgb.py`, `Dockerfile.builder`) | **`256`** (`c2d`/`c3d`), **`128`** (`n2d-highcpu-32`) | Bounds per-worker block cache; deterministic RSS cap |
| `VSI_CACHE` | unset | **`TRUE`** | Enables GDAL per-handle read cache across adjacent windows |
| `VSI_CACHE_SIZE` | unset | **`16777216`** (16 MiB; 8 MiB on `n2d`) | Reduces repeated COG header/IFD/tile re-fetches |
| `CPL_VSIL_CURL_CACHE_SIZE` | unset | **`67108864`** (64 MiB) | Shared global curl range cache for overlapping border tiles |
| `GDAL_DISABLE_READDIR_ON_OPEN` | `EMPTY_DIR` (`dem.py`) | **`EMPTY_DIR`** | Keeps zero `LIST` calls on USGS S3/HTTPS buckets |
| `CPL_VSIL_CURL_ALLOWED_EXTENSIONS` | `.tif` (`dem.py`) | **`.tif`** | Blocks speculative `.ovr`/`.aux.xml`/`.msk` 404 probes |
| `GDAL_HTTP_MULTIPLEX` | unset | **`YES`** | HTTP/2 request multiplexing on persistent TLS connections |
| `GDAL_HTTP_MERGE_CONSECUTIVE_RANGES` | unset | **`YES`** | Coalesces adjacent COG strip reads into fewer GETs |
| `GDAL_HTTP_TIMEOUT` | `30` (`dem.py`) | **`45`** | Tolerates transient USGS S3/TNM latency bursts |
| `GDAL_HTTP_MAX_RETRY` | `3` (`dem.py`) | **`6`** | Absorbs transient 429/500/503 without falling back to full-file download |
| `GDAL_HTTP_RETRY_DELAY` | `2` (`dem.py`) | **`3`** | Slightly wider backoff for multi-VM bursts |
| `GDAL_HTTP_TCP_KEEPALIVE` | unset | **`YES`** | Prevents silent mid-transfer NAT drops |
| `MAX_OPEN_HANDLES` (`terrain_rgb.py`) | `64` | **`32`** (`c2d`/`c3d`), **`24`** (`n2d`) | Caps open GeoTIFF FD & header RAM per worker |
| `chunk_deg` (UHD mode) | `0.15°–0.5°` (varies) | **`0.15°` (~16.7 km lat)** *(per spec; `0.10°` optional on ultra-dense packs)* | Caps active 1m GeoTIFF clips per chunk to ~6–18 files & bounds preemption loss to 1–3 min |
| Prefetch queue | synchronous per chunk | **1-chunk async prefetch (`ThreadPoolExecutor(12)`)** | Overlaps chunk `N+1` `/vsicurl/` COG clip with chunk `N` CPU WebP `m6` encode |

> [!NOTE]
> **Avoiding TNM API rate limits during sharded builds:** Previous `build_region_chunked()` called `discover_region_sources(base_clip_bbox)` per chunk for large bboxes (`large_bbox > 4.0°²`). For UHD Spot fleets, run **pre-flight URL discovery once locally** (or on a single coordinator step), caching a verified, deduplicated JSON manifest of all `8,904` staged USGS 1m GeoTIFF URLs (plus footprints) into the GCS bucket. Worker VMs read that manifest directly — **zero live TNM API hits** from the 18–22 parallel Spot nodes.

### 3.4 Local NVMe / `tmpfs` Scratch Budget

A single `0.15° × 0.15°` UHD chunk (matching `UHD_LIDAR_CLOUD_SPEC.md`) produces:
- ~`1,300–4,500` `z16+z17` Terrain-RGB WebP tiles ≈ **`18–56 MB`** of output tiles.
- ~`6–18` clipped float32 1m GeoTIFFs ≈ **`250–900 MB`** temporary raster scratch (deleted immediately upon chunk completion in `finally:`).
- **Peak local disk per shard VM:**
  - If using **`tmpfs` (`/mnt/ramscratch`, `12 GiB` cap)** on `c2d-highcpu-32` (`64 GiB` RAM): chunk COG clips + active WebP output live in memory-speed scratch with zero SSD wear; flush completed chunk tarballs immediately to GCS and remove local tile files.
  - Otherwise, a **`100 GB` `pd-balanced`** boot disk (or optional 375 GB Local SSD where `-lssd` is available) provides **>5× headroom** even if retaining an entire shard's output locally.
- **Final ZIM assembly node:** Requires disk `>= 2.2 × max_pack_size`. For the largest full `z16+z17` pack (`pnw_cascades_olympics`, `12.663 GB` m6), a single `100 GB` `pd-balanced` disk (`~30 GB` staged shards + `13 GB` output `.zim` + `.idx`) provides **>2× headroom**.

---

## 4. Multi-Region Spot Scale-Out, Sharding & Bin-Packing Plan

### 4.1 Verified Existing 9-Region US Quota Envelope (`gcp_fleet_build.sh`)

Reusing the exact per-region vCPU limits already encoded in `scripts/gcp_fleet_build.sh` (`REGION_VCPU_LIMIT`):

| GCP Region | Zones | `REGION_VCPU_LIMIT` | Max `c2d-highcpu-32` Nodes | vCPUs Packed (`32`/node) | Spare vCPUs (for `16`-vCPU fillers) |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `us-central1` | `a`, `b`, `c` | `96` | **3** | `96` | `0` |
| `us-east1` | `b`, `c`, `d` | `100` | **3** | `96` | `4` |
| `us-east4` | `a`, `b`, `c` | `96` | **3** | `96` | `0` |
| `us-east5` | `a`, `b` | `96` | **3** | `96` | `0` |
| `us-south1` | `a`, `b` | `96` | **3** | `96` | `0` |
| `us-west1` | `a`, `b`, `c` | `68` | **2** | `64` | `4` |
| `us-west2` | `a`, `b`, `c` | `48` | **1** | `32` | `16` *(1× `c2d-highcpu-16`)* |
| `us-west3` | `a`, `b` | `74` | **2** | `64` | `10` |
| `us-west4` | `a`, `b` | `74` | **2** | `64` | `10` |
| **Total (9 US Regions)** | **21+ Zones** | **`748`** | **`22`** | **`704`** (**94.1%**) | **`44`** *(+1× `16` = `720`/`748` = 96.3%)* |

**Capacity-fallback rules (learned from `fleet_20261218-152037` / `175325`):**
1. Spread concurrent shards across **distinct regions first**, then distinct zones (`least-loaded region` scheduler).
2. Fall back across families inside each zone before jumping zones: `c2d-highcpu-32` -> `c3d-highcpu-30` -> `n2d-highcpu-32` -> `c2d-highcpu-16` (if splitting a shard).
3. Keep `MAX_ZONE_TRIES=12` and exponential jitter (`5–25s`) so high-demand regions like `us-central1`/`us-east1` never deadlock shard dispatch.
4. **Optional scale beyond 748 vCPUs:** Adding `us-east1` / `us-central1` quota increases or EU zones is **unnecessary** for Recommended Hybrid (`576` vCPUs = 18 nodes fits cleanly inside `748` with **172 vCPUs** spare for replacement Spot VMs during preemptions!).

### 4.2 Deterministic Latitude / Chunk Sharding Strategy

To minimize wall-clock time and cap preemption blast radius, **shard any pack exceeding the shard ceiling** into contiguous `chunk_deg=0.15°` latitude bands (grouped deterministically by chunk centroid, zero overlapping tiles — reusing `split_bbox_into_chunks()` and `assign_tiles_to_chunks()` semantics from `terrazim/tiles/chunked_builder.py`):

- **Recommended Hybrid target:** `<= ~110,000` tiles per shard (`~15 min` expected on one `c2d-highcpu-32`) -> **`45` shards** across 27 staged sites.
- **Full `z16+z17` target:** `<= ~150,000` tiles per shard (`~21 min` expected on one `c2d-highcpu-32`) -> **`58` shards** across 27 staged sites.
- **Multi-bbox packs** (e.g., `pnw_cascades_olympics`, `ca_sierra_core`, `or_gorge_hood_crater`, `mt_glacier_beartooth`, `midwest_driftless_up`): shard each bbox independently, skipping open-water/zero-1m-coverage chunks immediately via the pre-flight staged GeoTIFF footprint index.

**Heaviest sharded packs (bin-packed first via LPT):**

| Canonical Pack (`nosignal_terrain_uhd_<slug>.zim`) | Rec Tier | Staged GeoTIFFs | Rec Tiles / `m6` GB | Rec Shards | Full `z16+z17` Tiles / `m6` GB | Full Shards | Notes |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `pnw_cascades_olympics` | `z16` | 1,155 | `224,042` / `3.232` | **3** | `1,120,210` / `12.663` | **8** | 2 boxes (exclude Puget Sound): 1 Olympic + 2–7 Cascades lat bands |
| `ozarks_ouachitas` | `z16` | **1,395** | `163,447` / `2.591` | **2** | `817,236` / `10.151` | **6** | Highest GeoTIFF count (29 projects); sharding prevents FD/URL churn |
| `wv_nrg_monongahela` | `z16+z17` | 419 | `489,645` / `5.966` | **5** | `489,645` / `5.966` | **4** | Heaviest Recommended Hybrid pack |
| `sd_black_hills_badlands` | `z16+z17` | 419 | `353,128` / `4.124` | **4** | `353,128` / `4.124` | **3** | Split Black Hills granite core vs Badlands east |
| `smokies_pisgah` | `z16+z17` | 440 | `320,094` / `3.973` | **3** | `320,094` / `3.973` | **3** | Wave 1 Pilot anchor; GSMNP + Pisgah dense canopy |
| `ut_escalante_swell` | `z16` | 528 | `84,877` / `1.322` | 1 | `424,384` / `5.179` | **3** | 16 projects; Escalante / Capitol Reef / Swell |
| `va_shenandoah` | `z16` | 467 | `68,135` / `1.061` | 1 | `340,673` / `4.157` | **3** | Blue Ridge north extension |
| `mt_glacier_beartooth` | `z16` | 302 | `62,156` / `0.903` | 1 | `310,780` / `3.539` | **3** | 2 boxes (Glacier + Beartooth) |
| `hi_all` | `z16+z17` | 360 | `154,782` / `2.062` | **2** | `154,782` / `2.062` | **2** | Island-aligned split: Big Island vs Oahu/Maui/Kauai/Molokai+Lanai |
| `or_gorge_hood_crater` | `z16+z17` | 151 | `155,240` / `1.805` | **2** | `155,240` / `1.805` | **2** | 2 boxes (Gorge/Hood + Crater Lake) |

### 4.3 Complete 28-Site Registry & Shard Matrix (Aligned with `uhd_lidar_coverage_audit.json`)

Every pack uses canonical naming `nosignal_terrain_uhd_<id>.zim` (+ `.zim.idx`).

| # | `id` (`<slug>`) | Group | BBox(es) `[W, S, E, N]` | 1m Cov % (`km²`) | GeoTIFFs | Rec Tier | Slope Keep | `z16` Tiles | `z17` Tiles | `z16` `m6` GB | Rec `m6` GB (`m1`) | Full `m6` GB (`m1`) | Shards (Rec / Full) |
| :-: | :--- | :--- | :--- | :---: | ---: | :---: | :---: | ---: | ---: | ---: | :---: | :---: | :---: |
| 1 | `hi_all` | Original Targets | `[-160.3, 18.85, -154.75, 22.3]` | 84.7% (`14,091.4`) | 360 | `z16+z17` | 0.72 | 30,956 | 123,826 | 0.526 | **2.062** (2.343) | **2.062** (2.343) | 2 / 2 |
| 2 | `smokies_pisgah` | Original Targets | `[-84.1, 35.1, -82.1, 36.15]` | 99.9% (`21,088.8`) | 440 | `z16+z17` | 0.75 | 64,019 | 256,075 | 1.014 | **3.973** (4.514) | **3.973** (4.514) | 3 / 3 |
| 3 | `ozarks_ouachitas` | Original Targets | `[-94.6, 34.3, -91.8, 36.7]` | 99.8% (`67,512.8`) | 1,395 | `z16` | 0.60 | 163,447 | 653,789 | 2.591 | **2.591** (2.944) | **10.151** (11.535) | 2 / 6 |
| 4 | `pnw_cascades_olympics` | Original Targets | `[-124.75, 47.4, -123.0, 48.2]`; `[-122.4, 45.8, -120.2, 49.0]` | 69.0% (`48,835.1`) | 1,155 | `z16` | 0.78 | 224,042 | 896,168 | 3.232 | **3.232** (3.672) | **12.663** (14.390) | 3 / 8 |
| 5 | `rockies_front_range` | Original Targets | `[-105.9, 39.5, -105.15, 40.55]` | 100.0% (`7,463.8`) | 264 | `z16` | 0.80 | 27,231 | 108,926 | 0.419 | **0.419** (0.476) | **1.640** (1.864) | 1 / 1 |
| 6 | `rockies_tetons_yellowstone` | Original Targets | `[-111.1, 43.35, -110.0, 44.65]` | 100.0% (`12,749.6`) | 268 | `z16` | 0.78 | 51,397 | 205,588 | 0.766 | **0.766** (0.870) | **3.000** (3.410) | 1 / 2 |
| 7 | `rockies_wasatch` | Original Targets | `[-111.95, 40.25, -111.3, 41.05]` | 97.0% (`4,737.5`) | 179 | `z16` | 0.75 | 16,507 | 66,029 | 0.253 | **0.253** (0.287) | **0.990** (1.125) | 1 / 1 |
| 8 | `ca_yosemite` | Original Targets | `[-119.9, 37.5, -119.2, 38.18]` | 100.0% (`4,650.5`) | 118 | `z16+z17` | 0.88 | 17,548 | 70,194 | 0.274 | **1.073** (1.220) | **1.073** (1.220) | 1 / 1 |
| 9 | `ut_zion_bryce` | Original Targets | `[-113.2, 37.1, -112.05, 37.75]` | 100.0% (`7,340.5`) | 200 | `z16+z17` | 0.80 | 24,901 | 99,605 | 0.390 | **1.527** (1.736) | **1.527** (1.736) | 2 / 1 |
| 10 | `ut_moab_canyonlands` | Original Targets | `[-110.15, 38.05, -109.15, 38.9]` | 100.0% (`8,236.7`) | 176 | `z16+z17` | 0.72 | 25,877 | 103,507 | 0.402 | **1.576** (1.791) | **1.576** (1.791) | 2 / 1 |
| 11 | `nh_white_mtns` | East & Midwest Canopy | `[-71.85, 43.85, -70.95, 44.55]` | 100.0% (`5,594.6`) | 227 | `z16+z17` | 0.78 | 22,706 | 90,825 | 0.338 | **1.323** (1.504) | **1.323** (1.504) | 2 / 1 |
| 12 | `me_katahdin_acadia` | East & Midwest Canopy | `[-69.25, 45.75, -68.7, 46.2]`; `[-68.45, 44.2, -68.1, 44.48]` | 94.3% (`2,827.9`) | 44 | `z16+z17` | 0.68 | 10,342 | 41,369 | 0.153 | **0.598** (0.679) | **0.598** (0.679) | 1 / 1 |
| 13 | `wv_nrg_monongahela` | East & Midwest Canopy | `[-81.2, 37.7, -79.2, 39.15]` | 100.0% (`28,097.0`) | 419 | `z16+z17` | 0.80 | 97,929 | 391,716 | 1.523 | **5.966** (6.780) | **5.966** (6.780) | 5 / 4 |
| 14 | `ny_adk_catskills` | East & Midwest Canopy | `[-74.45, 43.95, -73.6, 44.45]`; `[-74.65, 41.9, -74.0, 42.35]` | 100.0% (`6,459.7`) | 174 | `z16` | 0.75 | 24,352 | 97,409 | 0.365 | **0.365** (0.415) | **1.432** (1.627) | 1 / 1 |
| 15 | `ky_tn_rrg_bsf` | East & Midwest Canopy | `[-83.8, 37.65, -83.45, 37.9]`; `[-84.9, 36.25, -84.4, 36.75]` | 99.7% (`3,332.3`) | 96 | `z16+z17` | 0.75 | 10,518 | 42,071 | 0.165 | **0.646** (0.734) | **0.646** (0.734) | 1 / 1 |
| 16 | `va_shenandoah` | East & Midwest Canopy | `[-79.6, 37.5, -78.05, 38.95]` | 100.0% (`21,837.9`) | 467 | `z16` | 0.72 | 68,135 | 272,538 | 1.061 | **1.061** (1.205) | **4.157** (4.723) | 1 / 3 |
| 17 | `midwest_driftless_up` | East & Midwest Canopy | `[-91.65, 42.9, -90.4, 44.1]`; `[-90.05, 46.65, -89.5, 46.88]`; `[-86.7, 46.38, -86.0, 46.68]` | 97.7% (`15,968.1`) | 337 | `z16` | 0.60 | 52,341 | 209,362 | 0.769 | **0.769** (0.874) | **3.013** (3.424) | 1 / 2 |
| 18 | `az_grand_canyon_sedona` | Canyons & Overland | `[-112.7, 35.95, -111.75, 36.45]`; `[-112.0, 34.7, -111.6, 35.05]` | 95.7% (`5,892.3`) | 224 | `z16+z17` | 0.80 | 19,038 | 76,153 | 0.302 | **1.182** (1.343) | **1.182** (1.343) | 1 / 1 |
| 19 | `ut_escalante_swell` | Canyons & Overland | `[-111.8, 37.2, -110.4, 39.2]` | 100.0% (`27,222.7`) | 528 | `z16` | 0.72 | 84,877 | 339,507 | 1.322 | **1.322** (1.502) | **5.179** (5.885) | 1 / 3 |
| 20 | `co_san_juans` | Canyons & Overland | `[-108.15, 37.55, -107.15, 38.2]` | 100.0% (`6,347.5`) | 180 | `z16+z17` | 0.90 | 24,523 | 98,092 | 0.383 | **1.500** (1.704) | **1.500** (1.704) | 2 / 1 |
| 21 | `tx_big_bend_guadalupe` | Canyons & Overland | `[-103.85, 29.05, -102.85, 29.65]`; `[-105.05, 31.75, -104.65, 32.05]` | 94.5% (`7,295.4`) | 191 | `z16+z17` | 0.70 | 18,441 | 73,765 | 0.301 | **1.177** (1.338) | **1.177** (1.338) | 1 / 1 |
| 22 | `sd_black_hills_badlands` | Canyons & Overland | `[-104.1, 43.45, -101.85, 44.5]` | 99.9% (`21,041.2`) | 419 | `z16+z17` | 0.65 | 70,626 | 282,502 | 1.052 | **4.124** (4.686) | **4.124** (4.686) | 4 / 3 |
| 23 | `ca_sierra_core` | West Alpine & Coastal | `[-120.45, 38.75, -119.85, 39.35]`; `[-119.0, 36.35, -118.1, 37.35]` | 100.0% (`12,367.2`) | 280 | `z16` | 0.85 | 45,211 | 180,845 | 0.705 | **0.705** (0.801) | **2.763** (3.140) | 1 / 2 |
| 24 | `or_gorge_hood_crater` | West Alpine & Coastal | `[-122.4, 45.2, -121.4, 45.75]`; `[-122.3, 42.8, -121.65, 44.3]` | 55.9% (`7,569.4`) | 151 | `z16+z17` | 0.78 | 31,048 | 124,192 | 0.461 | **1.805** (2.051) | **1.805** (2.051) | 2 / 2 |
| 25 | `ca_big_sur_lost_coast` | West Alpine & Coastal | `[-121.95, 35.8, -121.3, 36.45]`; `[-124.4, 39.95, -123.95, 40.4]` | 58.8% (`3,609.1`) | 60 | `z16+z17` | 0.88 | 13,734 | 54,937 | 0.214 | **0.838** (0.953) | **0.838** (0.953) | 1 / 1 |
| 26 | `id_sawtooth_hells` | West Alpine & Coastal | `[-115.25, 43.8, -114.6, 44.35]`; `[-117.1, 44.85, -116.4, 45.95]` | 100.0% (`9,880.5`) | 250 | `z16` | 0.88 | 46,087 | 184,348 | 0.682 | **0.682** (0.775) | **2.673** (3.038) | 1 / 2 |
| 27 | `mt_glacier_beartooth` | West Alpine & Coastal | `[-114.48, 48.23, -113.24, 49.0]`; `[-110.15, 44.75, -109.1, 45.35]` | 92.6% (`12,361.5`) | 302 | `z16` | 0.88 | 62,156 | 248,624 | 0.903 | **0.903** (1.026) | **3.539** (4.021) | 1 / 3 |
| 28 | `ak_chugach_juneau` *(DEFERRED)* | West Alpine & Coastal | `[-150.3, 60.5, -148.5, 61.9]`; `[-135.0, 58.15, -134.0, 58.65]` | **0.0%** (`0.0`) | **0** *(8,330 raw LPC)* | `z16+z17` | 0.80 | 0 | 0 | 0.000 | **0.000** (0.000) | **0.000** (0.000) | **0 / 0** *(PDAL Ph.2)* |
| — | **Total (27 Staged + 1 Deferred)** | — | — | **394,411.0 `km²`** | **8,904** | **15+12** | — | **1,347,989** | **5,391,962** | **20.57** | **42.44** (48.22) | **80.57** (91.56) | **45 / 58** |

---

## 5. Checksum-Staged Preemption Resilience

### 5.1 Why Move Hot Checkpoints from Google Drive to GCS

| Attribute | Legacy (`gcp_fleet_build.sh` -> Drive) | Upgraded (UHD -> Regional GCS Bucket) |
| :--- | :--- | :--- |
| **API QPS & throughput** | Consumer Drive API rate limits; forced `120s` poll & `--transfers 2` | Multi-GB/s regional egress, zero QPS throttling during parallel 18–22 VM flushes |
| **Atomicity** | `rclone copy` overwriting `checkpoint_state.json` | Object-level immutable chunk writes (`gs://.../chunks/<chunk_id>.tar` -> `.manifest.json` written last) |
| **Integrity verification** | File-presence / size only | Mandatory **`.blake3` + `.sha256`** per chunk; corrupt or partial uploads rejected on resume |
| **Cross-region egress cost** | N/A (Drive) | Free intra-region/US staging egress to GCE; **auto-expire lifecycle rule = 7 days** keeps bucket cost `< $0.25/mo` |
| **Auth on Spot VM** | Requires copying `rclone.conf` onto every VM | **GCE default/custom Service Account (least-privilege bucket IAM)** — zero static credentials on worker VMs |

*(If GCS is disabled for a given run, the exact same manifest format falls back cleanly to `rclone` on Google Drive with `--transfers 2 --drive-chunk-size 128M`, at higher sync latency.)*

### 5.2 Per-Chunk Atomic Staging & Dual-Hash Protocol

Every `0.15° × 0.15°` chunk (`chunk_id` = deterministic `b{b_idx:02d}_c{idx:04d}`, matching `nosignal.uhd-chunk-manifest.v1` in [`UHD_LIDAR_CLOUD_SPEC.md`](UHD_LIDAR_CLOUD_SPEC.md)) writes **strictly locally first**, then promotes atomically to GCS:

```text
gs://<uhd-staging-bucket>/uhd/<release-tag>/<slug>/
├── source_manifest.json                  # Pre-flight staged 1m GeoTIFF URLs + footprints (read-only)
├── shards/s00/
│   ├── chunks/
│   │   ├── b00_c0003.tar.tmp             # Never read on resume; swept by lifecycle rule
│   │   ├── b00_c0003.tar                 # Uncompressed deterministic tile tarball (tiles/terrain-lidar/...)
│   │   ├── b00_c0003.blake3              # Hex BLAKE3 digest of b00_c0003.tar
│   │   ├── b00_c0003.sha256              # Hex SHA-256 digest of b00_c0003.tar
│   │   └── b00_c0003.manifest.json       # Committed LAST (nosignal.uhd-chunk-manifest.v1) — signals COMPLETE
│   └── shard_done.json                   # Written when all chunks in shard verify
└── assembled/
    ├── nosignal_terrain_uhd_<slug>.zim
    ├── nosignal_terrain_uhd_<slug>.zim.idx
    └── pack_manifest.json                # Final dual digests + tile counts + build telemetry
```

**Commit order per chunk (crash-safe invariant):**
1. Render chunk tiles into local scratch -> sort tile paths lexicographically -> write uncompressed deterministic `b{b_idx:02d}_c{idx:04d}.tar.tmp` -> `fsync()` -> atomic `os.replace()` to `b{b_idx:02d}_c{idx:04d}.tar`.
2. Compute `blake3` (single-pass Rust/C speed via `blake3` PyPI package already in `Dockerfile.builder`) and `sha256` digests.
3. Upload `.tar` -> `.blake3` -> `.sha256` -> **`.manifest.json` last**.
4. Any chunk missing `.manifest.json` or failing BLAKE3/SHA-256 verification on replacement-VM resume is discarded and recomputed cleanly.

### 5.3 30-Second Spot Preemption Hook (`on_preempt`)

GCP gives Spot VMs **30 seconds** between the ACPI shutdown / metadata `preempted=TRUE` signal and hard power-off:

```text
T =  0s  Metadata watcher (polling every 1s) OR SIGTERM trap detects preemption
T =  1s  Stop assigning new chunks; send SIGTERM to worker pool (in-flight chunk aborts)
T =  2s  Wait up to 6s for any chunk currently writing .tar.tmp -> .tar to finish fsync
T =  8s  Upload all locally completed, un-synced chunk tars + .blake3 + .sha256 + .manifest.json
         in parallel (<=16s budget) to gs://<bucket>/uhd/<tag>/<slug>/shards/<sid>/chunks/
T = 24s  Write preempt_event.json (last_committed_chunk, elapsed_s, cpu_avg_pct, rss_peak_gib)
T = 26s  Exit 143; orchestrator immediately provisions replacement Spot VM in least-loaded zone
```

- **Maximum lost work on preemption:** At most **1 in-flight `0.15°` chunk (`~1–3 min`)** per preempted shard — never hours of completed work (fixing the `fleet_20261218-041343` `us-az` `+305.1 min` loss mode).
- **Zero duplicate assembly:** Orchestrator verifies all `shard_done.json` manifests exist and pass dual-hash checks before launching a single lightweight assembly job that merges sorted tile entries into deterministic `.zim` + `.zim.idx` (matching `terrazim/zim/pack.py` + `build_zim_spatial_index()`).

---

## 6. End-to-End Post-Build Publishing Pipeline

```mermaid
flowchart LR
    VMS["GCP Spot Shards<br/>(c2d-highcpu-32 / c3d-highcpu-30)"]
    GCS["GCS Staging Bucket<br/>(chunks/*.tar + .blake3/.sha256)<br/>7-day auto-expire"]
    ASM["Assembly Job<br/>(deterministic .zim + .zim.idx)"]
    GDR["Google Drive Staging<br/>(gdrive:TerraZIM/releases/YYYY-MM/terrain-uhd/)"]
    NAS1["Primary Seeder NAS<br/>(/mnt/seeder-a/nosignal/downloads/)"]
    NAS2["Replica Seeder NAS<br/>(/mnt/seeder-b/nosignal/downloads/)"]
    R2["Cloudflare R2<br/>(nosignalmesh-seed-private/<br/>packs/maps/terrain-uhd/YYYY-MM/)"]
    IROH["Iroh Seeders (Both)<br/>(import-dir + complete==true)"]
    CAT["Signed Catalog<br/>(bootstrap.nosignalmaps.com/<br/>v1/catalog.json, catalog_seq+1)"]

    VMS -->|"atomic chunk commit<br/>+ 30s preempt flush"| GCS
    GCS -->|"verified merge"| ASM
    ASM -->|"rclone 128M chunks<br/>+ dual-hash check"| GDR
    GDR -->|"sync_drive_to_nas_and_r2.sh<br/>(.idx before .zim)"| NAS1
    GDR -->|"sync_drive_to_nas_and_r2.sh<br/>(.idx before .zim)"| NAS2
    NAS1 -->|"--push-r2 (env secrets,<br/>--r2-shard optional)"| R2
    NAS1 --> IROH
    NAS2 --> IROH
    R2 -->|"4-way BLAKE3 parity<br/>PASS"| CAT
    IROH -->|"complete==true<br/>PASS"| CAT
```

### 6.1 Stage-by-Stage Operations

1. **Assembly VM -> Google Drive Staging**
   - After assembly verifies `Archive.check() == True` and `.zim.idx` `zim_filename` + `tile_count`, upload `.zim.idx` **first**, then `.zim`, then `pack_manifest.json` using hardened flags from `fleet_20261218-175325`:
     `rclone copy --drive-chunk-size 128M --retries 15 --low-level-retries 30 --retries-sleep 15s`
   - Remote destination: `gdrive:TerraZIM/releases/<YYYY-MM>/terrain-uhd/<slug>/` (separate from base `terrain` so sync waves never collide).
   - **Drive daily upload quota check:** `42.44 GB` (Recommended Hybrid) and `80.57 GB` (Full `z16+z17`) are both well under Google Drive's `750 GB / 24h` upload ceiling — even **both waves combined fit inside one day's quota**.
2. **Google Drive -> Primary & Replica Seeder NAS Sync (`scripts/sync_drive_to_nas_and_r2.sh`)**
   - Run `scripts/sync_drive_to_nas_and_r2.sh` on both Primary Seeder NAS (`/mnt/seeder-a/nosignal/downloads/`) and Replica Seeder NAS (`/mnt/seeder-b/nosignal/downloads/`), staging first and publishing via same-filesystem atomic hardlinks (`.zim.idx` published **before** `.zim`).
   - Note: `scripts/sync_drive_to_nas_and_r2.sh` supports `--layer terrain-uhd` directly (routing to `packs/maps/terrain-uhd/<YYYY-MM>`) alongside `--source gdrive:TerraZIM/releases/<YYYY-MM>/terrain-uhd`.
3. **Cloudflare R2 Upload (`packs/maps/terrain-uhd/<YYYY-MM>/`)**
   - Trigger `--push-r2` from the primary NAS using **environment-provided** `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_R2_ACCESS_KEY_ID`, and `CLOUDFLARE_R2_SECRET_ACCESS_KEY` (never CLI flags / `ps` output, already enforced by `sync_drive_to_nas_and_r2.sh`).
   - Optional `--r2-shard 0/2` and `1/2` allows parallel uploads from Primary Seeder NAS and Replica Seeder NAS if uplink-bound.
4. **4-Way BLAKE3 Parity Gate**
   - Verify identical `.blake3` and `.sha256` digests for every `.zim` and `.zim.idx` across: (1) Google Drive manifest, (2) Primary Seeder NAS, (3) Replica Seeder NAS, and (4) Cloudflare R2 (`HEAD`/range digest verification). Zero catalog promotion on any mismatch.
5. **Iroh Seeder Blob Import**
   - Execute Iroh `import-dir` on **both** seeders (Primary Seeder NAS and Replica Seeder NAS); confirm `complete == true` and expected blob count increase before catalog swap.
6. **Signed Catalog Publication (`https://bootstrap.nosignalmaps.com/v1/catalog.json`)**
   - Append the 27 UHD entries (`nosignal.catalog.v1`, `category`/`layer_type` = `terrain-uhd`, `overlays_base_packs`, `min_zoom: 16`, `max_zoom: 16|17`, `idx_url`, `blake3`, `sha256` — exact schema in [`UHD_LIDAR_CLOUD_SPEC.md`](UHD_LIDAR_CLOUD_SPEC.md)).
   - Sign offline with the pinned Ed25519 Release Signing Key, strictly increment **`catalog_seq + 1`** (never decrement), and atomically swap `v1/catalog.json`.
   - **Cleanup:** Retain GCS chunks only until 4-way parity passes (auto-expired at 7 days regardless); keep final `.zim + .zim.idx` on Drive, Primary/Replica Seeders, and R2.

---

## 7. Concrete Cost, Node Count & Wall-Clock Projections

All projections use `c2d-highcpu-32` (`32 vCPU`, `64 GiB RAM`, `$0.34–$0.52/hr` US Spot planning range) with **`method=6, quality=100`** lossless WebP, prebuilt Artifact Registry image, and GCS chunk staging.
- **Low:** `160` tiles/s/node, `+8%` overhead, `$0.34/hr`, `1.15×` tail factor.
- **Expected:** `120` tiles/s/node, `+12%` overhead, `$0.43/hr`, `1.22×` tail factor.
- **High (worst-case preemption/slow TNM):** `80` tiles/s/node, `+25%` overhead, `$0.52/hr`, `1.30×` tail factor.

### 7.1 Wave Projections Summary

| Wave / Scope | Staged Sites | Shards | Total Tiles | Output Size (`m6` / `m1` GB) | Concurrent Nodes (`vCPU`) | Node-Hours (Lo / Exp / Hi) | Wall-Clock (Lo / Exp / Hi) | Est. Spot Cost (Lo / Exp / Hi) |
| :--- | :---: | :---: | ---: | :---: | :---: | :---: | :---: | :---: |
| **Wave 1 — Pilot** (`ca_yosemite`, `ut_zion_bryce`, `ut_moab_canyonlands`, `smokies_pisgah`) | 4 | 8 | `661,726` | **8.15** / 9.26 | `6 × 32` (`192` vCPU) | `1.2 / 1.7 / 2.9` | **14m / 21m / 37m** | **`$0.42 / $0.74 / $1.49`** |
| **Floor — All 27 `z16`-only** *(reference baseline)* | 27 | 27 | `1,347,989` | **20.57** / 23.36 | `12 × 32` (`384` vCPU) | `2.5 / 3.5 / 5.9` | **15m / 21m / 38m** | **`$0.86 / $1.50 / $3.04`** |
| **Recommended Hybrid** *(15 `z16+z17` + 12 `z16`)* | **27** | **45** | **`3,276,818`** | **42.44** / 48.22 | **`18 × 32`** (`576` vCPU) | **`6.1 / 8.5 / 14.2`** | **24m / 35m / 62m** | **`$2.09 / $3.65 / $7.40`** |
| **Full `z16+z17`** *(all 27 at `z16+z17`)* | **27** | **58** | **`6,739,951`** | **80.57** / 91.56 | **`22 × 32`** (`704` vCPU) | **`12.6 / 17.5 / 29.3`** | **40m / 58m / 104m** | **`$4.30 / $7.51 / $15.21`** |

*Ancillary cloud costs (non-compute):* Regional GCS staging bucket (`45–90 GB` held `< 24–72 hr`, 7-day auto-expire) **`< $0.25`**; Artifact Registry image storage (`~1.2 GB`) **`< $0.10/mo`**; US intra-region egress to GCE **`$0.00`**; internet egress from GCS to Drive/NAS (if not routed via GCE VM) **`~$0.12/GB`** -> **avoid** by having the assembly GCE VM push straight to Google Drive (`$0.00` GCS->Drive via GCE) where possible, otherwise budget **`~$5–$10`** for `42–81 GB` external egress.

### 7.2 Recommended Phased Rollout Sequence

1. **Wave 1 Pilot (~21 min expected, ~$0.74 Spot):** Run `ca_yosemite`, `ut_zion_bryce`, `ut_moab_canyonlands`, and `smokies_pisgah` first. Validate actual `tiles/s/vCPU`, sustained CPU >=85%, peak RSS <85%, `max_abs_error == 0.0 m`, intentional SIGTERM preemption resume drill, and live viewer `z15 -> z16 -> z17` overlay rendering before scaling out.
2. **Wave 2 Recommended Hybrid Remainder (~28 min expected, ~$2.91 Spot):** Run the remaining 23 staged sites (reusing verified Wave 1 Pilot packs cleanly via remote-existence skip), reaching all **27 packs / 42.44 GB m6** (~$3.65 cumulative compute).
3. **Optional Wave 3 `z17` Upgrade (~30 min expected, ~$3.86 incremental Spot):** Only if user demand warrants promoting the 12 `z16`-only packs (`pnw_cascades_olympics`, `ozarks_ouachitas`, `ut_escalante_swell`, `va_shenandoah`, etc.) to full `z16+z17`, render **only the missing `z17` tiles** (`+3,463,133` tiles, `+38.13 GB` m6) and re-pack without re-rendering existing `z16` tiles!

### 7.3 Phase 2 Deferred Roadmap: Alaska `ak_chugach_juneau` (8,330 Raw LPC Tiles)

`ak_chugach_juneau` (`[-150.3, 60.5, -148.5, 61.9]` Chugach / Turnagain / Hatcher Pass + `[-135.0, 58.15, -134.0, 58.65]` Juneau) is **excluded from the Phase 1 GeoTIFF fleet** because `uhd_lidar_coverage_audit.json` confirmed:
- **Staged 1m GeoTIFF DEMs:** **`0`** (`0.0 km²` / `0.0%` coverage).
- **Available USGS 3DEP source:** **`8,330` raw LAZ/LAS LiDAR Point Cloud (`LPC`) tiles** (un-gridded).

**Phase 2 PDAL build path (separate sprint after Phase 1):**
1. Add a separate `deploy/builder/Dockerfile.pdal` image containing `pdal` (`filters.range` keeping ASPRS Class 2 `Ground` bare-earth points, `filters.elm`/`filters.outlier` noise removal, `writers.gdal` generating 1m IDW/TIN GeoTIFF DEMs with void interpolation limits matching USGS 3DEP spec).
2. Run a dedicated Spot wave (`c2d-standard-16` / `c3d-standard-16`, higher RAM for point-cloud TIN/IDW buffers) converting the `8,330` raw `LPC` tiles into staged 1m bare-earth GeoTIFFs in GCS.
3. Feed the resulting GeoTIFFs directly into the **exact same** Phase 1 UHD Terrain-RGB WebP `m6` chunked pipeline to emit `nosignal_terrain_uhd_ak_chugach_juneau.zim` + `.zim.idx` (note: high latitude `59.8°N` inflates Mercator tile factor to `2.51×`, so inspect actual gridded land coverage before authorizing `z17`).

---

## 8. Pre-Flight Checklist & Risk Register

| # | Risk / Gate | Severity | Mitigation |
| :-: | :--- | :---: | :--- |
| **1** | Accidental billable VM launch | Critical | Retain `--dry-run` default + explicit `--confirm-billable` guard; post-fleet audit confirms `0` surviving VMs (`$0/hr` idle) |
| **2** | Spot capacity exhaustion (seen up to `z_try=14` in `fleet_20261218-175325`) | High | Spread shards across 9 US regions / 21+ zones; fallback chain `c2d-highcpu-32 -> c3d-highcpu-30 -> n2d-highcpu-32`; keep `172` vCPU headroom on Recommended Hybrid |
| **3** | Lost work on preemption (seen `+305.1m` in `fleet_20261218-041343`) | High | `chunk_deg=0.15°` + atomic GCS `.tar`/`.blake3`/`.sha256`/`.manifest.json` + 30 s `on_preempt` flush caps loss to `<= 1–3 min` |
| **4** | `RemoveIPC=yes` deleting credentials | High | Keep `/root/rclone.conf` (`0600`) for Drive upload; prefer GCE Service Account IAM for GCS (no static key on disk) |
| **5** | TNM API 429/5xx throttling from 18–22 VMs | Medium | Pre-fetch and publish one static `source_manifest.json` of all `8,904` GeoTIFF URLs before launching Spot workers |
| **6** | Subtle 10m/30m upsampling into `z16–z17` | Critical | Strict 1m-only source invariant in UHD builder mode: reject non-1m URLs & emit tiles strictly inside verified 1m footprints |
| **7** | `sync_drive_to_nas_and_r2.sh` missing `--layer terrain-uhd` | Low | Pass `--r2-prefix packs/maps/terrain-uhd/<YYYY-MM>` explicitly until `terrain-uhd` is added to `--layer` |
| **8** | External egress charges pulling from GCS directly | Low | Have assembly GCE VM push final `.zim + .zim.idx` to Google Drive; set 7-day GCS lifecycle auto-delete |
| **9** | Alaska `ak_chugach_juneau` assumed ready for Phase 1 | Medium | Explicitly gated out (`0` staged 1m DEMs / `8,330` raw LPC); tracked as Phase 2 PDAL build |
