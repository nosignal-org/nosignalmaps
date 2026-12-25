# ImageryZIM Architecture & Multi-Zoom Compression Specification

**Scope:** Decoupled regional satellite and aerial imagery archives (`nosignal_imagery_<slug>_z<max_zoom>_<YYYY-MM>.zim` + `.zim.idx`) pairing with `NoSignalMaps` terrain packs without modifying or re-processing elevation ZIMs.

---

## 1. Design Principles

- **Strictly decoupled from terrain:** Imagery packs live as sibling `.zim` archives (`layer: imagery`, `schema: "terrazim.imagery-config.v1"`). Terrain packs never embed satellite rasters.
- **Canonical naming + legacy compatibility:** Emit `nosignal_imagery_<slug>_z<max_zoom>_<YYYY-MM>.zim` on fleet builds; clients (`viewer/src/tools/imagery_bridge.ts`, `terrazim/mesh/inventory.py`) accept both `nosignal_imagery_*` and legacy `terrazim_imagery_*`.
- **Uncompressed tile clusters for zero-copy streaming:** Every `.webp` / `.avif` tile is stored with `compress=False` inside OpenZIM clusters so `.zim.idx` byte-offset sidecars enable exact HTTP `206` / Iroh BAO range slicing and PACE Bullseye extraction.
- **Zero-dependency client fallback:** WebP is the default format for universal WebView/WebGL compatibility and fast encoding; AVIF is optional (`--format avif`) when Pillow includes AVIF codec support.

---

## 2. Source Tiers & Routing

| Tier | Zoom Range | Source | Routing Mode |
| :--- | :--- | :--- | :--- |
| **Tier 1 (Global / Regional Base)** | `z0–z13` | EOX Sentinel-2 Cloudless 2023 (`CC-BY 4.0`, native `10 m/px` at `z13`) | `--source-mode eox` or `--source-mode auto` with `z <= split_zoom` |
| **Tier 2 (Optional High-Res US)** | `z14–z15` | Direct USDA NAIP 2024 `0.6 m` COGs via Planetary Computer STAC (`/vsicurl/`) | `--source-mode naip-cog` (avoids ArcGIS tile endpoint throttling) |
| **Tier 3 (On-Demand Focal UHD)** | `z16–z19` | Direct USDA NAIP COGs for nested `1–5 mi` focal cores | `--uhd` / PACE Bullseye slicer only (never continental) |

---

## 3. Multi-Zoom Compression Pipeline

### 3.1 Zoom-Tapered Quality (`quality_for_zoom`)
When `--taper-quality` is enabled:
- `z <= 12` → `q = 80` (regional/continental overview stays crisp for overzooming)
- `13 <= z <= 15` → `q = 72` (high-density mid/detail zooms where bytes dominate)
- `z >= 16` → `q = 65` (ultra-dense focal zooms where human visual tolerance is highest)

When disabled (`--no-taper-quality`), all zooms use `--webp-quality` (default `75`).

### 3.2 Tile Entropy / Variance Gating (`should_entropy_gate_tile`)
Applied only at `z >= entropy_gate_min_zoom` (default `11`, never below so parent tiles always exist for GPU overzoom):
- Convert decoded tile to 8-bit grayscale (`L`).
- Compute pixel `std_dev` and dynamic range (`max - min`).
- Skip writing the tile when `std_dev < entropy_gate_std` (default `4.5`) **AND** `dynamic_range < 18`.
- Featureless open ocean, flat ice sheets, and uniform desert/snow tiles are omitted cleanly, allowing MapLibre to overzoom the parent tile smoothly while cutting high-zoom tile count and archive size by ~15–35%.
- Stats record both `gated_tiles` and estimated `gated_bytes_saved` (measured from the encoded candidate or skipped payload baseline).

### 3.3 Optional AVIF Encoding (`transcode_imagery_tile`)
- `--format webp` (default) writes `tiles/{z}/{x}/{y}.webp` (`image/webp`).
- `--format avif` writes `tiles/{z}/{x}/{y}.avif` (`image/avif`); raises an explicit `RuntimeError` if the runtime Pillow build lacks AVIF encoding support rather than silently falling back.

---

## 4. Spatial Byte-Offset Sidecar (`.zim.idx`)

`build_zim_spatial_index()` (`terrazim/zim/zim_index.py`) indexes flat imagery paths matching `^tiles/(\d+)/(\d+)/(\d+)\.(?:webp|avif|png|jpg|jpeg)$` into `tiers["imagery"]["<z>/<x>/<y>"] = [offset, length]`.
- Enables O(1) direct byte-range reads (`read_tile_by_zim_index`) without reading the entire `.zim`.
- Stored next to the archive as `<name>.zim.idx` and uploaded atomically as a pair.

---

## 5. Adaptive Rate Limiting & Preemption Resilience

### 5.1 `AdaptiveRateLimiter`
- Thread-safe token bucket enforcing per-process `--max-rps` (default `10.0` req/s per VM on fleet builds; `0` disables pacing).
- On `HTTP 429` or `503`:
  - Honors numeric `Retry-After` header (clamped to `[1.0, 120.0]` s) or exponential jitter backoff.
  - Halves `current_rps` (multiplicative decrease, floor `1.0` req/s).
  - Pauses all worker threads until backoff deadline expires.
  - Retries up to `5` attempts per tile before counting as failed.
- On clean streak of `100` consecutive `200`/`404` responses: recovers `+0.5` req/s up to `max_rps`.

### 5.2 Resume & Checkpointing
- `skip_existing=True` (default): skips any tile whose destination `.webp`/`.avif` file already exists and is non-empty, allowing seamless resume after Spot preemption or checkpoint restore.
- `scripts/gcp_imagery_fleet_build.sh` flushes periodic checkpoint tarballs + `build_status.json` to `<rclone-remote-root>/checkpoints-imagery/<slug>/` and purges checkpoints once both `.zim` and `.zim.idx` are uploaded.
- Imagery release path defaults to `<rclone-remote>/2026-12-imagery/<slug>/` so terrain release sync jobs remain isolated.

---

## 6. GCP Spot Fleet Orchestration (`scripts/gcp_imagery_fleet_build.sh`)

- **Cost guardrail:** Refuses any billable `gcloud compute instances create` unless `--confirm-billable` is passed without `--dry-run`.
- **Right-sized Spot VMs:** Defaults to 8-vCPU Spot (`e2-standard-8` primary, fallback `n2d-standard-8`, `c3d-standard-8`, `n2-standard-8`) rotated across distinct US regions/zones so each VM presents an independent egress IP.
- **Polite scale-out strategy:** Run a 3-node canary (`us-nj,us-ma-ct-ri,us-md-de-dc`, `--max-parallel 3 --max-rps 10`) first, verify 0 failures / healthy 429 rate / `.zim` + `.zim.idx` integrity, then scale out to `--max-parallel 6 --max-rps 10` for the remaining North America regions.
- **Clean lifecycle:** Detached `systemd-run` execution (immune to SSH drops), `rclone.conf` installed outside `/dev/shm`, VM self-deletion on exit, and final zero-surviving-VM audit.
