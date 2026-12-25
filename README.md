# NoSignalMaps & NoSignalMesh

**NoSignalMaps** ([nosignalmaps.com](https://nosignalmaps.com), [github.com/nosignal-org/nosignalmaps](https://github.com/nosignal-org/nosignalmaps)) is an open-source, 100% air-gapped offline 3D terrain mapping platform paired with **NoSignalMesh** ([nosignalmesh.org](https://nosignalmesh.org), [github.com/nosignal-org/nosignalmesh](https://github.com/nosignal-org/nosignalmesh)), a single-binary Rust Iroh + BLAKE3 peer-to-peer map distribution node.

NoSignalMaps compiles multi-resolution bare-earth elevation (**Copernicus 30m → USGS 3DEP 10m → USGS 3DEP 1m LiDAR at `z14–z15` + modular `z16–z17` 1m UHD overlays**) alongside decoupled basemap, trails, public lands, POIs, landcover, satellite imagery, marine bathymetry, and HamZIM layers into immutable OpenZIM (`.zim` + `.zim.idx`) archives with live client-side WebGL2 3D relief shading, NOAA solar cast shadows, slope-passability heatmaps, `k=4/3` Fresnel radio line-of-sight profiling, and offline ATAK/Garmin exports.

> **New here?** Start with the **[3-Minute Getting Started Guide](docs/GETTING_STARTED.md)** (iOS/Android Mobile, Raspberry Pi `nosignalmesh-node`, Native Desktop App & Kiwix UI ZIMs with screenshots).

---

## v0.1.0 Quickstart

### 1. Desktop & Local Browser (macOS, Linux, Windows, Raspberry Pi)

Download the static **`nosignalmesh-node`** binary from [NoSignalMesh v0.1.0 Releases](https://github.com/nosignal-org/nosignalmesh/releases/tag/v0.1.0), verify its SHA-256 digest, and launch:

```bash
# Start the local NoSignalMesh node (auto-opens the local browser console)
./nosignalmesh-node --downloads-dir ~/zims --state-dir ~/.nosignalmesh

# Open the embedded operator console: http://127.0.0.1:8094/mesh/
# Pull openmapzim_viewer.zim + openmapzim_world_base.zim + your state/UHD packs
# View maps locally in your browser with zero external network requests.
```

For Python-hosted mission slicing and multi-ZIM local viewing from source:

```bash
nosignalmaps-slicer --zim-dir ./dist --port 8092
# Open http://127.0.0.1:8092/content/openmapzim_viewer/index.html
```

### 2. Mobile Companion (iOS & Android) & ATAK 5.3

- **iOS & Android Companion (`apps/mobile-companion/`):** Runs a local `127.0.0.1` native `libzim` loopback server for multi-ZIM offline viewing, PACE Bullseye downloads, NoSignalDrop local trailhead Wi-Fi/Multipeer sharing, and BYO personal cloud HTTP `206` Range slicing.
- **Android ATAK 5.3 Plugin (`plugins/atak-terrazim/`):** Registers offline 1m Terrain-RGB elevation directly into ATAK's `ElevationManager` alongside an embedded WebView 3D LiDAR & Fresnel LOS workbench.

### 3. Modular `z16–z17` 1m Bare-Earth LiDAR UHD Add-On Packs

State packs (`nosignal_terrain_<state>.zim`) stay phone-friendly at `z8–z15`, while **27 optional modular UHD overlays** (`nosignal_terrain_uhd_<id>.zim`, `~0.25–5.97 GB` each, `42.44 GB` recommended hybrid total) add strict 1m-only USGS 3DEP bare-earth LiDAR at **`z16` (~1.6–2.2 m/px)** and **`z17` (~0.8–1.1 m/px)** with `0.1 m` vertical precision lossless WebP (`method=6, quality=100`).

- Mount any `nosignal_terrain_uhd_*.zim` alongside its parent base-state pack — the 3D Terrain Viewer, 2D Topo Field Sheet (`nosignal_ui_topo.zim`), and HAM-UI (`nosignal_ui_ham.zim`) automatically composite `z17 → z16 → z15 → z13 → z6` with live **`1m UHD · z16/z17`** status indicators.
- See [UHD LiDAR User & App Guide](docs/UHD_LIDAR_USER_AND_APP_GUIDE.md) and [UHD LiDAR Cloud Spec](docs/UHD_LIDAR_CLOUD_SPEC.md).

### 4. Forge CLI (Build `.zim` Packs From Source)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

nosignalmaps-forge fetch-pilot         # Legacy alias: terrazim
nosignalmaps-forge build-pilot
nosignalmaps-forge pack-zim
nosignalmaps-forge estimate-storage

# Build a modular z16-z17 1m UHD overlay pack manifest & shard
nosignalmaps-forge uhd-manifest --pack ca_yosemite --out-dir ./build/uhd_manifests

# Run tests & public hygiene gate
pytest tests/test_uhd_lidar_cloud_tdd.py tests/test_public_repo_hygiene.py -v
```

### 5. Build the Air-Gapped WebGL Viewers

```bash
cd viewer
npm ci
npm run typecheck
npm run build        # Core 3D viewer (< 1.5 MB -> openmapzim_viewer.zim)
npm run build:topo   # Minimalist 2D Topo sheet (< 2.0 MB -> nosignal_ui_topo.zim)
npm run build:ham    # HAM-UI RF workbench (< 2.0 MB -> nosignal_ui_ham.zim)
npm test
```

---

## Documentation

- [**3-Minute Getting Started Guide** (Mobile, Raspberry Pi, Desktop & Kiwix)](docs/GETTING_STARTED.md)
- [Desktop Quickstart Guide (`nosignalmesh-node`)](docs/DESKTOP_QUICKSTART.md)
- [Cloud-First Public Dataset Sourcing Policy](docs/CLOUD_FIRST_DATA_SOURCING.md)
- [Brand Architecture & Naming Matrix](docs/BRAND_ARCHITECTURE.md)
- [UHD 1m LiDAR User, Catalog & App Layering Guide](docs/UHD_LIDAR_USER_AND_APP_GUIDE.md)
- [UHD 1m LiDAR Cloud Specification](docs/UHD_LIDAR_CLOUD_SPEC.md)
- [NoSignalMesh Operator & Self-Hosting Guide](docs/NOSIGNALMESH_GUIDE.md)
- [NoSignalMesh HTTP & QUIC API Reference](docs/NOSIGNALMESH_API_REFERENCE.md)
- [Technical Specification](docs/SPEC.md)
- [Storage Estimates & Ecosystem Comparison](docs/STORAGE_ESTIMATES.md)
- [Contributing Guide](CONTRIBUTING.md)

## Licensing, Notices & Trademarks

NoSignalMaps & NoSignalMesh use a component-scoped open-source license model:

- **NoSignalMaps Forge (`terrazim/`) & ATAK Plugin (`plugins/atak-terrazim/`):** `GPL-3.0-or-later` — see [LICENSE](LICENSE)
- **NoSignalMesh Rust Node (`rust/openmapzim-iroh/`):** dual-licensed `MIT OR Apache-2.0` — see [LICENSE-MIT](rust/openmapzim-iroh/LICENSE-MIT) and [LICENSE-APACHE](rust/openmapzim-iroh/LICENSE-APACHE)
- **WebGL Viewers (`viewer/`), Mobile Companion (`apps/mobile-companion/`), Leaderboard Worker (`deploy/leaderboard-worker/`):** `Apache-2.0` — see [viewer/LICENSE](viewer/LICENSE)
- **Attributions, Third-Party Licenses & Trademarks:** see [NOTICE](NOTICE), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), and [TRADEMARKS.md](TRADEMARKS.md).
