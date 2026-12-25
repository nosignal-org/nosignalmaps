# Third-Party Software, Font & Geospatial Data Notices

Copyright © 2026 NoSignalMaps & NoSignalMesh Contributors.

This document records third-party open-source software libraries, typefaces, and upstream geospatial / RF datasets used across **NoSignalMaps**, **NoSignalMesh**, **TerraZIM**, **MarineZIM**, and the **Community UI Directory**.

---

## 1. Upstream Geospatial, Marine & RF Data Attributions

Every `.zim` pack embeds source metadata in its openZIM `Source` header and `map-config.json`, and the offline field viewers expose an always-visible `ⓘ` **Map Data & Licenses** control.

### Elevation & Land Cover
| Dataset | License | Mandatory Attribution / Notes |
| --- | --- | --- |
| **Copernicus DEM GLO-30 (30 m)** | Copernicus Licence | `© DLR e.V. 2010–2014 and © Airbus Defence and Space GmbH 2014–2018 provided under COPERNICUS by the European Union and ESA; all rights reserved.` |
| **USGS 3DEP (10 m & 1 m Bare-Earth LiDAR)** | Public Domain (US Gov) | Credit: `U.S. Geological Survey (USGS) 3D Elevation Program (3DEP)` |
| **NRCan HRDEM & CGNDB (Canada)** | Open Government Licence – Canada | `Contains information licensed under the Open Government Licence – Canada.` |
| **ArcticDEM (Polar Geospatial Center)** | CC-BY-4.0 | `DEM(s) provided by the Polar Geospatial Center under NSF-OPP awards 1043681, 1559691, 1542736, 1810976, and 2129685.` |
| **Mapzen / Tilezen Global Terrarium DEM** | Mixed Public Domain / Open | Composite of ArcticDEM, SRTM, GMTED, ETOPO1, and regional DEMs via AWS Open Data (`elevation-tiles-prod`). |
| **ESA WorldCover 2021 (10 m)** | CC-BY-4.0 | `© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium.` |
| **Natural Earth** | Public Domain | `Made with Natural Earth. Free vector and raster map data @ naturalearthdata.com.` |

### Vector Maps, Trails, POIs & Public Lands
| Dataset | License | Mandatory Attribution / Notes |
| --- | --- | --- |
| **OpenStreetMap / StreetZIM / OSM Trails / OpenSeaMap** | **ODbL 1.0** | `© OpenStreetMap contributors (https://www.openstreetmap.org/copyright)`. Strictly isolated into standalone `.zim` packs (OSMF Horizontal Layers) so US federal public-domain packs carry zero Share-Alike taint. |
| **Overture Maps Places** | **CDLA-Permissive-2.0** (Foursquare OS Places: **Apache-2.0**) | `© Overture Maps Foundation` (with per-record source metadata). |
| **USFS NFST / MVUM / EDW, BLM SMA & GTLF, NPS, USFWS, USGS NHD / GNIS / NSD / PAD-US, Recreation.gov RIDB, US Census TIGER, FAA NASR / Airspace, NIFC** | Public Domain (US Gov) | Attribution credited to respective US federal agencies. |
| **GeoNames (optional gazetteer)** | CC-BY-4.0 | `GeoNames (https://www.geonames.org)` (when enabled). |
| **Open-Data State Cadastral Parcels (CO, MT, UT, MN, AR, etc.)** | Public Domain / State Open Data | Personal owner names and mailing addresses stripped during ingest. |

### Satellite & Aerial Imagery
| Dataset | License | Mandatory Attribution / Notes |
| --- | --- | --- |
| **EOX Sentinel-2 Cloudless 2023 (`s2cloudless-2023`)** | **CC-BY-NC-SA 4.0** (NonCommercial ShareAlike) | `Sentinel-2 cloudless - https://s2maps.eu by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2023)`. **Non-commercial use only** unless licensed separately from EOX IT Services GmbH. |
| **USGS The National Map ImageryOnly** | Public Domain (US Gov) | `U.S. Geological Survey (USGS) The National Map: Orthoimagery` |
| **USDA NAIP (via Planetary Computer COG)** | Public Domain (US Gov) | `USDA National Agriculture Imagery Program (NAIP)` |

### Marine Charts & Bathymetry (MarineZIM)
| Dataset | License | Mandatory Attribution / Notes |
| --- | --- | --- |
| **NOAA S-57 ENCs, BlueTopo, S-102 HDF5, Coast Pilot, CO-OPS Tide & Current Harmonics, WMM2025** | Public Domain (US Gov) | **NON-SOLAS:** Not an official NOAA chart or ECDIS; not for primary navigation. |
| **USCG Light List & Local Notices to Mariners** | Public Domain (US Gov) | `U.S. Coast Guard Navigation Center (NAVCEN)`. |
| **GEBCO 2024 Global Bathymetry Grid** | Public Domain (Citation Required) | `GEBCO Compilation Group (2024) GEBCO 2024 Grid (doi:10.5285/1c44ce99-0a0d-5f4f-e063-7086abc0ea0f)`. |
| **EMODnet Bathymetry** | CC-BY-4.0 | `EMODnet Bathymetry Consortium (https://emodnet.ec.europa.eu)`. |

### Amateur Radio & EmComm Feeds (HamZIM)
| Dataset | License | Mandatory Attribution / Notes |
| --- | --- | --- |
| **FCC ULS, FAA DDOF/NASR, USGS NSD, CISA NIFOG, NOAA Weather Radio/Fax** | Public Domain (US Gov) | Credited to respective agencies. |
| **ISED Canada Amateur Database** | Open Government Licence – Canada | `Contains information licensed under the Open Government Licence – Canada.` |
| **SatNOGS DB (`db.satnogs.org`)** | **CC-BY-SA 4.0** | `SatNOGS DB Contributors (https://db.satnogs.org)` — ShareAlike applies to derived SatNOGS data. |
| **OurAirports** | Public Domain | `OurAirports (https://ourairports.com/data/)`. |
| **CelesTrak Amateur TLEs** | Public / Attribution Requested | `CelesTrak (https://celestrak.org)`. |
| **POTA (`pota.app`), SOTA (`sotadata.org.uk`), HearHam (`hearham.com`), AD1C (`country-files.com`)** | Program / Community ToS (Non-OSI) | Gated behind explicit `--allow-noncommercial-or-tos` / local BYO import flags; not included in default commercial-clean redistribution builds without explicit permission. Proprietary sources (`RepeaterBook`, `RadioID.net`) remain unconditionally blocked from automated bulk builds. |

---

## 2. Bundled Fonts (SIL Open Font License 1.1)

Self-hosted variable WOFF2 fonts shipped in `site/public/fonts/` and UI consoles:

- **Archivo** — Copyright 2019 The Archivo Project Authors / Omnibus-Type — **SIL OFL 1.1**
- **IBM Plex Sans** — Copyright © 2017 IBM Corp. with Reserved Font Name "Plex" — **SIL OFL 1.1**
- **JetBrains Mono** — Copyright 2020 The JetBrains Mono Project Authors / JetBrains s.r.o. — **SIL OFL 1.1**

Full verbatim OFL-1.1 text is shipped in `site/public/fonts/OFL-NOTICES.txt`.

---

## 3. Core Open-Source Software Dependencies

### Web Viewers, Marketing Site & Mobile Shell (Permissive)
- **MapLibre GL JS** (`maplibre-gl`) — BSD-3-Clause
- **maplibre-contour** — BSD-3-Clause
- **PMTiles** (`pmtiles`) — BSD-3-Clause
- **React & React DOM** — MIT
- **Tailwind CSS**, **Vite**, **clsx**, **tailwind-merge** — MIT
- **class-variance-authority**, **TypeScript** — Apache-2.0
- **Capacitor (`@capacitor/core`, `android`, `ios`, `filesystem`, `share`)** — MIT
- **AndroidX (`core-ktx`, `appcompat`, `biometric`, `work`, `camera`, `documentfile`)** — Apache-2.0
- **ZXing Core (`com.google.zxing:core`)** — Apache-2.0
- **JNA (`net.java.dev.jna:jna`)** — Dual LGPL-2.1-or-later OR Apache-2.0 (used under Apache-2.0)
- **Zstandard (`zstddeclib.c`, Meta Platforms, Inc.)** — Dual BSD-3-Clause OR GPL-2.0 (used under **BSD-3-Clause**)

### Rust P2P Edge Node (`nosignalmesh-node` / `openmapzim-iroh`)
- **Iroh (`iroh`, `iroh-blobs`, `iroh-gossip`, `iroh-docs`)**, **bao-tree**, **redb**, **axum**, **tokio**, **serde**, **reqwest**, **rustls** — MIT / Apache-2.0 (and ISC for `rustls`/`rustls-webpki`)
- **BLAKE3** — CC0-1.0 OR Apache-2.0 OR Apache-2.0 WITH LLVM-exception
- **ring** — Apache-2.0 AND ISC (OpenSSL/BoringSSL notices preserved)
- **ed25519-dalek** / **curve25519-dalek** — BSD-3-Clause
- **UniFFI (`uniffi`, `uniffi_core`, `uniffi_bindgen`)** — **MPL-2.0** (weak file-level copyleft; unmodified upstream crates)
- **webpki-roots** — CDLA-Permissive-2.0
- **ICU4X (`icu_*`)** — Unicode-3.0

### Python ZIM Forge Pipelines (`terrazim` & `marinezim`) & ATAK Plugin (GPL-3.0-or-later)
- **python-libzim (`libzim`)** — **GPL-3.0-or-later** (wrapping C++ **libzim** under **GPL-2.0-or-later**)
- **java-libzim (`org.kiwix:libzim`)** — **GPL-3.0-or-later** (used in `plugins/atak-terrazim`)
- **ATAK-CIV SDK** — **GPL-3.0** (`compileOnly` in `plugins/atak-terrazim`)
- **rasterio**, **fiona**, **shapely**, **mercantile**, **pmtiles**, **numpy**, **lxml**, **click**, **h5py**, **pypdf** — BSD-3-Clause / BSD
- **pyproj**, **duckdb**, **beautifulsoup4**, **mapbox-vector-tile**, **mcp**, **pydantic**, **Pillow** (MIT-CMU) — MIT
- **requests**, **pyarrow**, **playwright** — Apache-2.0
- **certifi** — MPL-2.0
