# Product

## Platform

web

## Stack

Self-contained static HTML/CSS/JS product site (`site/`) paired with a Vite + TypeScript + MapLibre GL JS offline ZIM field viewer (`viewer/`), zero external CDN links, Python `nosignalmaps-forge` (`terrazim` package) compilation pipeline, and Rust `nosignalmesh-node` (`openmapzim-iroh`) P2P data plane.

## Users

Backcountry campers, overlanders, search-and-rescue volunteers, off-grid prepared households running Project N.O.M.A.D., and ATAK/CivTAK field teams who want bare-earth 1-meter USGS 3DEP LiDAR micro-terrain, live sun/slope/LOS analysis, and optional StreetZIM roads/POIs packaged inside single-file `.zim` archives without online 40k-tile caps, multi-terabyte raster pyramids, or 65 GB DTED-2 folders.

## Product Purpose

NoSignalMaps (`nosignalmaps.com`) is an open-source offline 3D mapping platform paired with NoSignalMesh (`nosignalmesh.org`), a format-agnostic Iroh + BLAKE3 P2P transport. Formerly developed under the working name TerraZIM, it adapts StreetZIM's ZIM 6.3 single-file packaging and MarineZIM's multi-tier Terrain-RGB WebGL shader engine for land navigation—delivering Copernicus 30m, USGS 10m, and USGS 1m bare-earth LiDAR elevation, live 2D/3D relief, radio Fresnel line-of-sight profiling, optional StreetZIM vector overlays, and an offline pure-JS SQLite3 `.mbtiles` exporter for stock ATAK.

## Positioning

Instead of forcing users to choose between online-capped raster bakers, fragile MOBAC tile scrapers, 60+ GB raw DTED-2 elevation trees, or flat road-only vector maps, TerraZIM packs one compact, verifiable `.zim` archive that runs on any Kiwix app, Project N.O.M.A.D. node, or phone browser—while still exporting a custom-shaded `.mbtiles` mission box to stock ATAK completely offline.

## Operating Context

- **Pilot Region:** Yosemite Valley (`us-ca-yosemite`, `117.40 km²`, `1161.71m–3025.88m` elevation) compiled from live Copernicus GLO-30 (`z8–11`), USGS 3DEP 10m (`z12–13`), and USGS 3DEP 1m LiDAR (`z14–15`) into `dist/terrazim_us-ca-yosemite.zim` (`12.29 MB`) and `dist/yosemite/terrazim_yosemite_terrain.pmtiles` (`7.09 MB`).
- **Build Scaling Ladder:** Single-AOI demos build locally in seconds on a laptop; National Forest and full-state builds scale to a dedicated remote Linux build host (via `scripts/build_on_remote.sh`); multi-state and CONUS builds burst to ephemeral Cloud Spot workers.
- **Verification Standard:** All brochure claims, storage calculator numbers (`site/data/storage_estimates.json`), Archify SVGs (`site/assets/terrazim-*.svg`), and Yosemite captures (`site/assets/yosemite-*.webp`) come directly from measured local builds and automated Playwright offline verification.
