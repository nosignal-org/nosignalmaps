# Deep Research Report: Optional Offline Satellite Imagery in OpenSeaStack & MarineZIM

**Top-line summary:** High-zoom offline satellite imagery (`z13–z17`) breaks openZIM's string-indexed cluster architecture and 4 GB portable-media ergonomics, so **optional clustered PMTiles v3 sidecar packs (`TileType.WEBP`, Hilbert-sorted, coastal-corridor pruned)** served by `marinezim-server` (`OSS-014`) and `companion` (`OSS-037`)—with an optional lightweight `z0–z12` sibling `.zim` only for air-gapped Kiwix-only users—is the optimal storage model. Because MarineZIM already ships `LNDARE`-clamped `Terrain-RGB` bathymetry tiles, a single satellite `.pmtiles` pack can drive **three display modes (`Land Only`, `Land + Shallows` depth-fade, and `Full` opacity)** via a WebGL2 depth-masked layer strictly beneath ENC safety layers (`BTH-02`) and compliant with `Day`/`Dusk`/`Night` red-vision guardrails (`CHT-09`, `ADR-011`).

---

## 1. Packaging Architecture: ZIM vs. PMTiles v3 vs. Hybrid

### Why ZIM (`.zim`) Is the Wrong Container for `z13–z17` Satellite Tiles
MarineZIM's [`pack.py`](<local-artifact>) packs HTML companion docs, uncompressed MVT `.pbf` vector tiles, and lossless Terrain-RGB `.webp` bathymetry into ZIM 6.3 (`Compression.zstd`, `cluster_size = 2 MiB`). While effective for vector charts and bounded DEMs, ZIM breaks down on multi-zoom satellite imagery:

1. **No 2D spatial locality:** ZIM sorts `dirent` entries alphabetically by URL path (`tiles/{z}/{x}/{y}`) and resolves lookups via binary search over 8-byte `urlPtrPos` tables ([openZIM format](https://wiki.openzim.org/wiki/ZIM_file_format)). Unlike Hilbert-ordered tiles, panning across a coastline scatters seeks across the archive.
2. **Dirent & cluster scaling cliff:** Even for a single region—Florida & Keys (`-83.5, 24.3, -79.8, 30.8`)—tile counts explode exponentially ($4^{\Delta z}$):
   - `z6–z13` combined: `18,481` tiles (`~0.33 GB` full @ 18 KB/tile; `~0.09 GB` coastal-masked @ 35% occupancy, 14 KB/tile)
   - `z14`: `56,950` tiles (`~0.98 GB` full · `~0.27 GB` coastal-masked)
   - `z15`: `226,122` tiles (`~3.88 GB` full · `~1.06 GB` coastal-masked)
   - `z16`: `901,138` tiles (`~15.47 GB` full · `~4.21 GB` coastal-masked)
   - `z17`: `3,601,856` tiles (`~61.83 GB` full · `~16.83 GB` coastal-masked)
   Grouping millions of lossy `.webp` tiles (`Hint.COMPRESS = 0`) into 2 MiB clusters inflates random-read I/O or bloats cluster pointer tables, while `TileAliaser` (`RASTER_MAX_ALIAS_BYTES = 640`) yields little deduplication on noisy natural imagery.
3. **4 GB portable media & `ZIMDiff` friction:** Multi-GB regional satellite packs exceed 4 GB FAT32/mobile transfer limits (forcing `.zimaa`/`.ziab` splits), and bundling optional photography into core chart `.zim` files forces every skipper to carry multi-GB payloads they may not want.
4. **Nested `.pmtiles` inside `.zim` is a runtime trap:** Although `kiwix-serve` (`libkiwix` / `libmicrohttpd`) supports HTTP `206 Partial Content` `Range` requests on served items, custom `zim://` schemes inside Kiwix Desktop/Mobile and Service Workers (explicitly skipped on `zim://` in [`viewer/src/main.ts`](<local-artifact>)) do not provide uniform sub-file `Range` slicing.

### Why PMTiles v3 Sidecar Packs Win (and Already Match OpenSeaStack's PRD)
OpenSeaStack's [`PRD.md`](<local-artifact>) (`AD-05`, `PKG-01`, `CHT-08`, `D-08`) already designates **PMTiles v3 + WebP** as the canonical chart/raster package format, and [`pmtiles_export.py`](<local-artifact>) already produces Hilbert-sorted (`clustered=True`) PMTiles v3 archives (`TileType.WEBP = 0x04`):

| Criterion | Monolithic Chart `.zim` | Separate `.pmtiles` v3 Sidecar *(Primary)* | Optional `z0–z12` Sibling `.zim` *(Kiwix-Only Fallback)* |
|---|---|---|---|
| **Spatial Locality** | Alphabetical URL binary search | **1D Hilbert curve (`TileId`) + RLE root/leaf dirs** | Alphabetical (manageable at `<20k` tiles) |
| **Random Tile Read** | `dirent` lookup + cluster offset | **1–2 HTTP `Range` (`206`) reads** (`pmtiles://`) | `zimtile://` via sibling bridge |
| **Optionality / Size** | Bloats core ENC `.zim` for all users | **Opt-in regional packs** (overview vs. harbor HD) | Opt-in `<100 MB` regional overview only |
| **OpenSeaStack Fit** | Conflicts with `AD-05` / `D-08` | **Native to `PKG-01`, `marinezim-server`, Tauri v2** | Preserves zero-server Kiwix Tier-1 parity |

### Recommended Zoom-Tiered Packaging & Codec Strategy
1. **Two modular `.pmtiles` packs per region** (kept on `charts-ro` volume, never in git):
   - **`{region}-sat-overview.pmtiles` (`z0–z12` / `z13`, ~25–350 MB):** Low-cost global/coastal context (10 m Sentinel-2) safe for every vessel's SSD/microSD.
   - **`{region}-sat-coastal-hd.pmtiles` (`z13–z16`, adaptive `z17` harbors/reefs, ~1–5 GB):** Pruned strictly to a **coastal + shallow-water corridor** (`LNDARE` + `DEPARE < 20 m` + `2–5 NM` offshore buffer). Omitting open deep-water tiles eliminates `~65–85%` of `z13–z17` tiles.
2. **Codec selection:** Default to **Lossy WebP (`Q75–Q80` with alpha channel, `TileType.WEBP = 0x04`)**—25–35% smaller than JPEG, supports native alpha for water cutoffs, and decodes fast on Jetson Orin Nano, Raspberry Pi 5, and iPad. Support **AVIF (`TileType.AVIF = 0x05`)** as an optional build profile (40–50% smaller than JPEG) once arm64 hardware/software decode budgets (`PERF-03` ≥55 FPS) are benchmarked.
3. **Optional Kiwix-only bridge:** Reuse the [`StreetZimBridge`](<local-artifact>) sibling-archive pattern so Kiwix-only users can optionally drop in a tiny `z0–z12` `{region}-sat-overview.zim` without touching the primary chart `.zim`.

---

## 2. Clean-Room Open Data Sources & Licensing Audit

Per [`ADR-001`](<local-artifact>) (Apache-2.0, strict copyleft/non-commercial firewall) and [`PRD.md` §5.14 / §13.3](<local-artifact>), **OpenSeaStack must never bundle OSM ODbL databases, `CC BY-NC-SA` imagery, or scraped commercial tiles (Google/Bing/Esri/Apple)**.

> [!WARNING]
> **The EOX Sentinel-2 Licensing Trap:** Only **EOX Sentinel-2 Cloudless 2016** is licensed under **CC BY 4.0** (commercial redistribution permitted with attribution). All later annual EOX mosaics (**2018, 2020, 2021, 2023, 2024+**) shifted to **CC BY-NC-SA 4.0** (non-commercial) and **must stay excluded** from OpenSeaStack distributable packs.

| Zoom Tier | Resolution | Approved Open Source | License & Commercial Status | Mandatory Attribution |
|---|---|---|---|---|
| `z0–z8` | 500 m–1 km | **NASA Blue Marble / MODIS / VIIRS** | **US Public Domain** (Allowed) | `Imagery: NASA Earth Observatory / MODIS` |
| `z9–z13` | 10 m–30 m | **Copernicus Sentinel-2 L2A / Quarterly Cloudless Mosaics (CDSE)** & **NASA/USGS HLS** | **Copernicus Open Data** (Free commercial reuse & redistribution) / **Public Domain** | `"Contains modified Copernicus Sentinel data [Year]"` |
| `z9–z13` *(alt)* | 10 m | **EOX Sentinel-2 Cloudless 2016** *(2016 only!)* | **CC BY 4.0** (Allowed; 2018+ **excluded**) | `"Sentinel-2 cloudless - https://s2maps.eu by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2016 & 2017)"` |
| `z13–z15` *(reefs)* | 5 m | **Allen Coral Atlas** *(benthic/geomorphic derived products only; verify no NC Planet mosaic pixels)* | **CC BY 4.0** (Allowed for Atlas derived layers) | `Allen Coral Atlas / ASU` |
| `z14–z17` *(US)* | 0.3–1.0 m | **USDA NAIP** (AWS `naip-visualization` COGs), **NOAA NGS Coastal/Emergency Aerial**, **USGS HRO** | **US Public Domain / CC0** (Allowed) | `USDA NAIP / NOAA NGS / USGS` |
| `z14–z17` *(Intl)* | 0.1–0.5 m | **LINZ** (NZ), **PDOK/Rijkswaterstaat** (NL), **Kartverket** (NO), **IGN** (FR) | `CC BY 4.0` / `CC0` / `Etalab 2.0` (Allowed) | Per national agency `NOTICE` |
| *User BYO* | Any | **Skipper-supplied GeoTIFF / MBTiles / PMTiles** (`CHT-11`) or runtime user-key WMTS | User-held local/runtime only (never redistributed) | Preserved in local manifest |

---

## 3. Display Behavior: Land vs. Shallow Water vs. Open Water

### Industry Benchmark & Mariner UX Consensus
Commercial MFDs converge on three clear behaviors because opaque satellite photos over deep open water destroy chart contrast, obscure soundings/hazards, and wreck night vision:
- **Garmin / Navionics (`Land Only` + manual opacity):** Restricts high-res photos strictly to land so marinas, docks, and landmarks are photorealistic while all water stays clean vector cartography, with an optional shallow/full transparency slider.
- **Furuno `PhotoFusion` (depth-adaptive blend):** Keeps land (`depth >= 0`) 100% opaque, smoothly fades satellite imagery across shallow coastal waters (`0 m` down to a configurable depth cutoff) so sandbars, coral heads, and shoaling inlets show through, and drops to `0%` opacity in deep open water.

### OpenSeaStack 3-Mode Display Contract (Zero-Duplication Shader Design)
Rather than building separate `land-only` and `land+water` `.pmtiles` archives, store **one** coastal-corridor `.pmtiles` archive and exploit the fact that MarineZIM **already decodes and caches `LNDARE`-clamped `Terrain-RGB` bathymetry tiles** in [`relief_proto.ts`](<local-artifact>) (where land pixels are clamped `>= 0.0 m` and shoreline transitions at `-0.05 m`):

1. **Mode 1 — `Land Only` *(Default when Satellite toggled ON)*:**
   - Fragment shader (or `LNDARE` stencil/alpha) discards water pixels (`elev < -0.05 m` → `alpha = 0`), rendering satellite strictly on `LNDARE` land. Open water shows normal `depth-areas-fill`, `bathy-relief-layer`, and `radar`.
2. **Mode 2 — `Land + Shallows` *("Reef / Inlet PhotoFusion")*:**
   - Land (`elev >= -0.05 m`) renders at `landOpacity` (default `1.0`).
   - Shallow water (`-depthCutoffM <= elev < -0.05 m`, default `depthCutoffM = 10 m` or `2 × safetyContourM`) smoothly fades `alpha = smoothstep(-depthCutoffM, -0.5, elev) * shallowMaxOpacity` (default `0.70`), revealing coral heads, sandbars, and pass channels while keeping contours and soundings legible on top.
   - Deep open water (`elev < -depthCutoffM`) is `alpha = 0.0` (100% clean chart).
3. **Mode 3 — `Full` *(Inspection / Offshore Reef Overlay)*:**
   - Renders all available satellite tiles at user-controlled `globalOpacity` (`0–100%`), always keeping ENC safety layers above it.

### Exact MapLibre Layer Ordering & Safety / Night-Vision Invariants
Looking at MarineZIM's 30-layer stack in [`style_base.ts`](<local-artifact>):

```text
  [1] background
  [2] depth-areas-fill              (ENC depth tints)
  [3–5] terrain-hillshade / bathy-relief-layer
  [6–9] live-contours & depth-contours-line / labels
  [10] land-area-fill               (set fill-opacity: 0 or fallback under satellite)
  >>> INSERT: satellite-photo-layer (CustomLayerInterface WebGL2 depth/land-masked OR raster) <<<
  [11] land-coastline-line          (crisp charted shoreline edge over satellite)
  [12–13] coastal-land-roads / pois
  [14–21] routes-fairways, anchorages, bridges-overhead, light-sectors, chart-coverage
  >>> (E3/E4 dynamic layers: radar-polar [OSS-023], weather-gl [OSS-027] below labels) <<<
  [22–26] soundings-label, hazards-symbol, anchorages-symbol, atons-symbol, places-label
  [27–30] nav-route-line, range-bearing-line, waypoints-symbol, own-vessel-symbol
```

Mandatory safety & night-vision rules enforced by [`PRD.md`](<local-artifact>) (`BTH-01`, `BTH-02`, `CHT-08`, `CHT-09`) and [`ADR-011`](<local-artifact>):
- **Never hide safety data (`BTH-02`):** `land-coastline-line`, `depth-contours`, `soundings-label`, `hazards-symbol`, `atons-symbol`, `bridges-overhead`, `radar`, and `AIS` **always draw above** the satellite layer. (In `Land + Shallows`, apply a mild desaturation/contrast compression in Day mode so black/red sounding text keeps `>= 7:1` contrast.)
- **Overzoom & Provisional Badge (`CHT-05`, `BTH-01`):** Display acquisition date + source attribution (e.g., `NAIP 2024` / `Copernicus Sentinel-2`) and `"Provisional — not for navigation"`; fade or badge when zoomed past `sourceMaxZoom + 2`.
- **Day / Dusk / Night (OLED Red) Compliance (`CHT-09`, `ADR-011`):**
  - `day_sunlight`: Full color (optional user opacity/dimmer).
  - `dusk`: Desaturated and luminance-capped (`brightness <= 0.45`).
  - `night_oled_red`: **Auto-suppressed (hidden) by default**; if explicitly enabled by skipper, shader converts imagery to red-channel-only luminance-clamped (`<= 12 nits`, `#000000` canvas, **zero non-red/white pixels > 1% of screen**).

---

## 4. Where to Add This in OpenSeaStack (Recommended Repo, Epic & Ticket Plan)

Because `repos/architecture` currently has `wave-0/oss-001-004-e14-contracts` in review (`HITL_INBOX.md`), nothing was mutated on that branch. The capability maps cleanly across existing Pod boundaries (`AGENTS.md` §2):

1. **`repos/architecture` (`oss-architect`) — Contract, ADR & Backlog:**
   - **Epic:** **`E1: Offline Cartography, HD Bathymetry & Cruising Docs`** (cross-linked to `E6` `OSS-036` for Helm UI controls and `E0` `OSS-007` for optional Registry downloads).
   - **New ADR (`ADR-006`):** *Optional Satellite & Coastal Aerial Imagery Packaging (`PMTiles v3` + optional `z0–z12` ZIM), Clean-Room Licensing Firewall & Depth-Adaptive Display Policy*.
   - **New Machine-Readable Contract (`contracts/packages/package-manifest.v1.schema.json`):** Formalizes `PRD.md` `PKG-01` (`type: enc | relief | contour | terrain | satellite | raster | seamarks`, `zoom_range`, `license`, `attribution`, `coverage_geojson`, `sha256`, `coastal_corridor_nm`).
   - **New Backlog Ticket (`OSS-085`, P2):** *Optional Multi-Tier Satellite & Coastal Aerial Imagery Packs (`PMTiles v3` + PhotoFusion Depth-Adaptive Display)*.
2. **`repos/marinezim` (`oss-cartography`) — Build Pipeline:**
   - Add `marinezim/fetch/satellite.py` (Copernicus Sentinel-2, NASA Blue Marble, USDA NAIP, NOAA NGS, LINZ adapters; EOX 2016-only guard) and `marinezim/tiles/satellite_tiles.py` (coastal-corridor polygon masking, Lossy WebP Q75–80 + Alpha, clustered `.pmtiles` v3 export + optional `z0–z12` sibling `.zim`).
3. **`repos/addons/marinezim-server` (`oss-cartography`, `OSS-014`) — Vessel Serving:**
   - Discover and serve optional `*-sat-*.pmtiles` packs from `/charts` (`charts-ro`) via `/ingress/marinezim-server/` with HTTP `206 Partial Content` `Range` support and `/catalog` manifest endpoint.
4. **`repos/frontend` & `repos/companion` (`oss-helm-ui`, `OSS-036` / `OSS-037`) — Helm Layer & UI:**
   - Implement `SatellitePhotoFusionLayer` (WebGL2 `CustomLayerInterface` sampling `Terrain-RGB` depth + satellite tiles for `Land Only` / `Land + Shallows` / `Full` + `Night` red-clamp/auto-hide), corner layer toggle + opacity/depth-cutoff controls, and `CHT-08` attribution/provisional badge.
5. **`repos/registry` (`oss-architect`, `OSS-007`) — Optional Distribution:**
   - Publish regional `satellite` `chart-pack` manifests separately from core OS/chart bundles to respect `D-09` storage/egress tiers.

---

## 5. Unresolved / Decisions Needed Before Implementation
1. **Default Coastal Corridor Buffer:** Confirm whether `satellite-coastal-hd.pmtiles` (`z13–z16`) should prune at **`2 NM` vs. `5 NM` offshore** (or `DEPARE < 20 m` + `2 NM` land buffer) to balance anchorages/reefs against multi-GB disk footprint.
2. **Optional `z17` Harbor Packs:** Decide whether `z17` (`0.3–0.6 m` NAIP/NGS) should be a third opt-in **Harbor/Inlet Micro-Pack** (`~50–200 MB` per inlet/harbor) rather than bundled into regional `z13–z16` packs.
3. **Kiwix-Only `z0–z12` Satellite ZIM:** Confirm whether to build the optional lightweight `z0–z12` sibling `.zim` for Tier-1 Kiwix users, or keep satellite imagery exclusively on `PMTiles v3` (`marinezim-server` + Tauri `companion`).
