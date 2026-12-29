# MapLibre A/B Performance & Power Benchmark (`tests/perf_benchmark/`)

Controlled, reproducible head-to-head benchmark measuring FPS, frame-time stability, CPU/GPU load, memory footprint, and steady-state idle battery/power draw between:

- **Build A (`v0.1.3`)**: MapLibre GL JS `5.x` with CPU JavaScript `terrazim-relief://` hillshade worker
- **Build B (`v0.1.4`)**: MapLibre GL JS `6.23.1` with GPU-accelerated relief shader (`rgba-cm-v2`), MLT vector decoding, and perf telemetry

## Experimental Controls (Apples-to-Apples)

1. **Identical Read-Only Dataset**: Every `.zim` and `.zim.idx` file in `--real-zims-dir` is mounted via read-only symlinks in a fresh temporary staging directory (source archives are never modified). Only `openmapzim_viewer.zim` changes between Build A and Build B.
2. **Identical Server Binary**: Both A and B run against the exact same `nosignalmesh-node` binary on loopback (`127.0.0.1:<ephemeral>`, `--airgapped`).
3. **Identical Browser & WebGL2 Flags**: Fresh headless Playwright Chromium instance per trial at `1440×900` with hardware WebGL2 (`ANGLE Metal` on macOS).
4. **Alternating `A/B/A/B/A/B` Execution**: Default `3` rounds (`6` isolated trials) cancel thermal throttling and OS cache-order bias.
5. **Zero-Distortion Idle Power Measurement**: The JS `requestAnimationFrame` collector runs **only** during the active stress flight and is explicitly stopped before stationary idle phases (`3D Hybrid` 15s + `Marine` S-102 15s) so the harness introduces zero artificial wakeups. True WebGL idle draws are counted passively while `ps` samples the full Chromium process tree (Browser + Renderer + GPU Helper) every `250ms`.

## Workload Phases

1. **Cold Load & First Frame (`ms`)**: Boot → `3D Hybrid` over St. Petersburg / Tampa Bay (`27.79°N, -82.62°W`, `z12.6`) → first WebGL draw & steady-state idle.
2. **Heavy Interactive 3D Stress Flight (`15s`)**: Scripted continuous pan/zoom/pitch flyover cycling `3D Hybrid` → `3D LiDAR` → `Topo` → `Marine` (Egmont Channel `27.607°N, -82.758°W`, `z16` S-102 UHD bathymetry + NOAA ENC).
3. **Steady-State Idle Power (`15s` × 2)**: Stationary power/CPU-seconds measurement in `3D Hybrid` and `Marine` S-102.
4. **Tile/Relief Latency & Energy Proxy**: Resource-timing tile fetch p50/p95, Web Worker spawn count, active + idle CPU-seconds consumed, and relative energy reduction `%`.

## Running Locally

```bash
python -m tests.perf_benchmark.bench_maplibre_ab \
  --old-zim /path/to/v0.1.3/openmapzim_viewer.zim \
  --new-zim /path/to/v0.1.4/openmapzim_viewer.zim \
  --real-zims-dir /path/to/regional-zims \
  --out-dir /tmp/nosignal-perf-ab \
  --rounds 3
```

Outputs:
- `perf_ab_results.json` — full per-trial telemetry, process-tree CPU/GPU/RSS summaries, WebGL2 renderer info, and aggregated A/B deltas.
- `perf_ab_v013_vs_v014.png` — 6-panel comparison chart (FPS, Frame Latency, Active CPU %, Idle CPU %, CPU-Seconds Energy Proxy, Memory Footprint).

## Unit Tests

```bash
pytest -v tests/perf_benchmark/test_bench_maplibre_ab.py
```
