# Changelog

All notable changes to **NoSignalMaps** and **NoSignalMesh** are documented in this file.

## [0.1.4] — 2026-12-28 (Mobile Build 11)

### Highlights
- **MapLibre GL JS `6.23.1` Native GPU `color-relief`:** Replaced CPU tile canvas shading with native GPU terrain & bathymetry `color-relief`, delivering **-57%** active 3D CPU, **-68%** GPU load, **-75%** idle 3D CPU / **-99.6%** idle GPU, **-56%** mean / **-61%** median power, and **-311 MB** peak RSS.
- **Unified Clean 5-Mode Day-First UI:** Consistent Gaia/onX-style 5-mode Day-first map workspace (**Streets**, **Topo**, **3D Hybrid**, **3D LiDAR**, **Helm Marine**) across Desktop (Tauri v2), iOS, Android, and standalone Kiwix UI ZIMs (`openmapzim_viewer.zim`, `nosignal_ui_drive.zim`, `nosignal_ui_ham.zim`, `nosignal_ui_topo.zim`).
- **Hero 3D-Hillshaded S-102 Marine Bathymetry & Multi-MarineZIM ENC:** Composite multi-MarineZIM ENC chart mounting with 3D-hillshaded 1 m S-102 bathymetry relief, S-102 UHD PACE coastline slicing (`maxZoom=18`), and strict `.zim.idx` slice gating for honest full-pack download size estimates.
- **Coastal vs Land UHD v2 Imagery Stacking:** Priority imagery rank stacking (`28` Regional / `30` Land UHD / `31` Coastal UHD / `32` auto FSR1 overzoom), optional Day pansharpen (off by default), and `.avif` tile support across Desktop and Mobile.
- **Live Transfer Telemetry & LAN-First PACE Sync:** Real-time `MB/s` download speed, ETA, `LAN` / `P2P` / `R2` source badges, LAN mDNS-first slice routing, additive PACE delta-merge, and instant `ZimRegistry` hot-reload without restarting.
- **Platform Hardening & Zero-Vulnerability Security:** macOS `WKWebView` no-cache HTML/ETag fix preventing stale UI assets on upgrade, HAM/RoutePlanner trails MVT OOM guards, and zero-vulnerability `cargo audit` (including `field-offset 0.3.8`).

## [0.1.3] — 2026-12-27 (Mobile Build 10)

- Unified full-bleed map-first Desktop UI with compact 5-mode View Dock (**Streets**, **Topo**, **3D Hybrid**, **3D LiDAR**, **Helm Marine**).
- Day-first Hero S-102 Marine bathymetry + composite multi-MarineZIM ENC charts, Topo contours, and MGRS grid overlay.
- Live download speed (`MB/s`), ETA, `LAN`/`P2P`/`R2` source badges, LAN mDNS-first slice routing, additive PACE delta-merge, and `ZimRegistry` hot-reload.
- 460 MB Trails MVT OOM guard and Apple-notarized, stapled universal macOS `.dmg`.

## [0.1.2] — 2026-12-26 (Mobile Build 9)

- 4-tab Map-First Desktop workspace (**Map Viewer**, **Drive Nav**, **Mesh Console**, **ZIM Library**) with embedded ZIM CSP, instant `.zim` import catalog refresh, and zero dead links.
- Security hardening (`0` `cargo-audit` and `0` `npm audit` vulnerabilities): `ruzstd 0.9.1` (`RUSTSEC-2026-0344`), `ed25519-dalek 3.0.0` (`RUSTSEC-2026-0620`), and CI `rust-security-audit` gate.
- Mobile drawer mutual-exclusion and Drive top-bar clearance fixes.

## [0.1.1] — 2026-12-26 (Mobile Build 8)

- Bundled starter UI ZIMs + World Basemap + Online OSM Starter across Desktop installers.
- Tier 1 Any-File Sharing & One-Click Share Modal (`nosignalmesh.item-meta.v1` metadata sidecars) and headless LAN bind startup hint.
- Developer ID–signed macOS Desktop `.dmg` and macOS `nosignalmesh-node` CLI tarballs.

## [0.1.0] — 2026-12-25 (Mobile Build 5)

- Initial public open-source release of **NoSignalMaps** (Desktop Tauri v2, iOS TestFlight, signed Android APKs, offline WebGL viewer) and **NoSignalMesh** (cross-platform static-musl / native `nosignalmesh-node` binaries & multi-arch GHCR container image).
