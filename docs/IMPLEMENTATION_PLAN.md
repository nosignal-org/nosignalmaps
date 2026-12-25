# NoSignalMaps & NoSignalMesh *(formerly TerraZIM / OpenMapZIM)* — Post-MVP (`v1.1` / `v1.2`) Implementation Plan

> **Brand Alignment:** Canonical naming, URI schemes, and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

- **Document Status:** Canonical Execution Roadmap (`v1.1` / `v1.2`, anchored on completed `W1`–`W5` MVP at commit `ff837bd`)
- **Scope:** Post-MVP delivery plan integrating **** (Decoupled `openmapzim_viewer.zim` & Multi-ZIM Layer Composer), **** (Global Base Map ZIM `openmapzim_world_base.zim` with `relief`/`satellite`/`hybrid` tiers), **** (Optional PACE Concentric Bullseye Pack Slicer), **b / ** (Rust `openmapzim-iroh` Sidecar), **** (Personal GPS Track Recording, Local Storage & Private E2E Encrypted Iroh Sync), and viewer/mobile enhancements.
- **Companion Docs:** [Feature Backlog (`BACKLOG.md`)](BACKLOG.md) · [Basemap Plan (`BASEMAP_PLAN.md`)](BASEMAP_PLAN.md) · [Basemap Spec (`BASEMAP_SPEC.md`)](BASEMAP_SPEC.md) · [Basemap Validation Spec (`BASEMAP_VALIDATION_SPEC.md`)](BASEMAP_VALIDATION_SPEC.md) · [Mesh API Plan (`MESH_API_PLAN.md`)](MESH_API_PLAN.md) · [Mesh API Spec (`MESH_API_SPEC.md`)](MESH_API_SPEC.md) · [Multi-Region Spec (`MULTI_REGION_SPEC.md`)](MULTI_REGION_SPEC.md) · [PRD (`PRD.md`)](PRD.md) · [System SPEC (`SPEC.md`)](SPEC.md)

---

## 1. Non-Negotiable Architecture & Safety Invariants

Every milestone (`M5`–`M10`) in this plan MUST uphold all five baseline invariants:
1. **100% Air-Gapped `.zim` / Kiwix / `libzim` WebView (`external_requests == []`):** All viewer bundles, shaders, catalog discovery, personal IndexedDB/OPFS stores, and mission/track exporters execute completely offline with zero external CDN or telemetry requests.
2. **Lean Viewer Isolation (`viewer/dist/ < 1.5 MB`):** `viewer/` and `openmapzim_viewer.zim` stay strictly under `1.5 MB` and completely isolated from `site/mesh/` (`W5` Operator Dashboard) and heavy telemetry UI.
3. **Strict Bandwidth Probe Lockout (`409 Conflict`):** `/openmapzim/bwprobe/1` stays strictly locked off whenever `relay_mode == "disabled"` or `network_mode` is `airgapped`, `lan_mdns`, or `metered`.
4. **Zero Duplication & Immutable Seed Hashes:** Never bundle redundant `terrain.pmtiles` inside `.zim` packs; UI upgrades and personal GPS track state NEVER mutate immutable regional/CONUS seed `.zim` files or invalidate their 32-byte BLAKE3 / BAO swarm roots.
5. **Cloud Cost Guardrail:** Zero billable GCP VMs may be provisioned or modified without explicit user confirmation (`--confirm-billable`).

---

## 2. Release Roadmap & Milestone Overview (`M5`–`M10`)

`W1`–`W5` MVP deliverables (`.zim.idx` core, zero-PMTiles `.zim`, viewer mobile HUD + LOS + Mission QR, ATAK/Mobile scaffolds, `openmapzim-node` `:8093` + `terrazim-slicer` `:8092` + `/mesh/` dashboard) are complete on `main`. Next execution waves:

| Milestone | Target | Backlog Items | Primary Ownership | Core Outcome |
| :--- | :---: | :--- | :--- | :--- |
| **`M5` — Decoupled Viewer ZIM, Layer Composer & Global Base Map** | **`v1.1`** | ****, **** | `terrazim/zim/`, `terrazim/fetch/`, `viewer/src/`, `terrazim/mission/`, `deploy/seeder-node/` | Standalone `openmapzim_viewer.zim` (`< 1.5 MB`), data-only regional seeds + `openmapzim_world_base.zim` (`layerKind: "basemap"`, `--tier relief\|satellite\|hybrid`), same-origin catalog layer picker with bottom-of-stack `z0–z19` Mercator & 3D Globe compositing, polygon/Bullseye cross-layer export anywhere on basemap, Kiwix Mobile bundle toggle |
| **`M6` — PACE Concentric Bullseye Slicer** | **`v1.1`** | **** | `terrazim/mission/`, `terrazim/cli.py`, `viewer/`, `site/storage.html` | Optional 1–4 location concentric ring extraction (`1/5/25/100 mi`) from full CONUS/regional `.zim` seeds via `.zim.idx` + optional inner-core NAIP UHD top-up |
| **`M7` — Offline Rust `openmapzim-iroh` LAN Drop + Viewer/Picker Suite** | **`v1.1`** | ****, | `rust/openmapzim-iroh/`, `apps/mobile-companion/`, `viewer/src/` | Ed25519 `EndpointId`, `BlobTicket`, `16 KiB` BAO `.data`/`.outboard`/`.bitfield`, `RelayMode::Disabled` mDNS Drop (UniFFI), shadows/solar/OLED/MVUM/A\*/gazetteer |
| **`M8` — Rust `openmapzim-iroh` WAN Swarm Sidecar** | **`v1.2`** | **Ph.6** | `rust/openmapzim-iroh/`, `terrazim/mesh/`, `site/mesh/` | `iroh::protocol::Router` (`iroh-blobs` + `iroh-gossip` `TopicId = BLAKE3 root`), 3-phase Random-First/Rarest-First/Endgame `STOP_SENDING` scheduler, `custom_relay_url`/`custom_alpn` hooks, `/api/mesh/*` swarm telemetry, mobile background off-peak sync |
| **`M9` — Personal GPS Track Recording, Local Storage & Export** | **`v1.2`** | **** *(Part A)* | `apps/mobile-companion/`, `viewer/src/`, `terrazim/zim/` | Immutable `.zim` vs writable SQLite+`.gpx` / IndexedDB+OPFS split, screen-locked GPS logging + 1m LiDAR elevation/slope tagging, `.gpx`/`.kml`/`.geojson` I/O, optional `personal_tracks.zim` |
| **`M10` — Dual-Mode Private E2E Encrypted Iroh Sync & Home Archiving** | **`v1.2`** | **** *(Part B)* | `rust/openmapzim-iroh/`, `terrazim/mesh/`, `apps/mobile-companion/` | Private isolated `EndpointId` + invite-only `iroh-docs` batch sync + optional `~100 B` `iroh-gossip` beacons (QUIC + TLS 1.3), optional `custom_relay_url`, Seeder/NOMAD `.gpx`/`.kml` archiving & TAK/CoT bridge |

---

## 3. `v1.1` Detailed Implementation Plan (`M5`–`M7`)

### 3.1 `M5` — Decoupled `openmapzim_viewer.zim` & Multi-ZIM Layer Composer

1. **Packaging Split (`terrazim/zim/pack.py`, `terrazim/cli.py`):**
   - Add `terrazim pack-viewer` CLI subcommand compiling `viewer/dist/` (`< 1.5 MB`) into standalone `openmapzim_viewer.zim` with `MAIN_PAGE == "index.html"` and catalog-discovery bootstrap config.
   - Add `--data-only` (recommended default for large regional and CONUS seed builds) vs. `--bundle-viewer` (`+1.3 MB`, sets `MAIN_PAGE` to the full viewer HTML inside the mission `.zim`).
   - When `--data-only` is active on `terrazim_*.zim`, `terrazim_imagery_*.zim`, `terrazim_trails_*.zim`, `streetzim_*.zim`, or `marinezim_*.zim`, store tile clusters, `map-config.json`, POIs/hydrography, and an ultra-lightweight fallback `index.html` stub (`< 4 KB`) noting installed data layers and linking back to `openmapzim_viewer.zim`.
   - Ensure UI upgrades only regenerate `openmapzim_viewer.zim` while existing regional/CONUS seed `.zim` files and their BLAKE3 / BAO roots remain 100% untouched.

2. **Same-Origin Multi-ZIM Discovery & Layer Composer (`viewer/src/tools/catalog_composer.ts`, `viewer/src/main.ts`):**
   - Replace hardcoded single-sibling guesses (`../streetzim/`, `../terrazim_trails/`) with a unified `CatalogComposer` discovering all mounted ZIM archives via same-origin requests only (`external_requests == []`):
     - `/catalog/v2/entries` (Atom/OPDS XML from `kiwix-serve` and Project N.O.M.A.D.)
     - `/api/catalog.json` (JSON from `terrazim-slicer`, `127.0.0.1` loopback Mobile Companion server, and ATAK plugin `/content/<id>/`)
   - Fetch each discovered archive's `map-config.json` over the same origin and classify capabilities (`terrazim` 1m LiDAR / 30m terrain, `streetzim` vector roads/buildings/POIs, `trails` USFS/OSM trails & fire roads, `imagery` NAIP/satellite `z16–z19`, `marinezim` bathymetry/ENC).
   - Expose an interactive **Layer Picker** in the viewer sidebar letting the operator mount and toggle arbitrary combinations (e.g., StreetZIM-only vectors, StreetZIM draped over TerraZIM 1m LiDAR 3D + shaders/LOS, Trails + NAIP Imagery, or MarineZIM + TerraZIM coastal continuity) without reloading or leaving offline isolation.

3. **Cross-Layer Export & Standalone Kiwix Mobile Compatibility (`viewer/src/tools/mission_slicer_ui.ts`, `terrazim/mission/server.py`):**
   - Extend the viewer Mission Pack / Slicer panel and `/api/mission/slice` to accept selected `layers` / `archives` from the Layer Picker alongside an AOI polygon or PACE Bullseye ring specification.
   - Extract matching `.zim.idx` byte ranges across the chosen seed archives (or invoke the pure-JS SQLite3 `.mbtiles` baker for ATAK/iTAK).
   - Add an explicit export toggle: **"Bundle standalone viewer (+1.3 MB) for Kiwix Mobile"**. Because stock Kiwix iOS (`zim://`) and Kiwix Android (`content://`) sandbox each `.zim` into an isolated WebView origin (blocking sibling fetches), compact exported mission `.zim` packs can opt into self-contained viewing while large seed `.zim`s stay immutable and UI-free.

4. **Validation Gates (`M5`):**
   - **Immutable Seed Test:** Rebuild `openmapzim_viewer.zim` with a modified UI asset and assert zero byte or BLAKE3 root changes on sample `terrazim_*.zim` / `streetzim_*.zim` data seeds.
   - **Air-Gapped Composer E2E (Playwright):** Mock/serve `openmapzim_viewer.zim` + sibling data ZIMs over localhost `/catalog/v2/entries` and `/api/catalog.json`; verify dynamic layer discovery, toggle combinations (`StreetZIM` alone, `StreetZIM + TerraZIM 3D`, `Trails + Imagery`), polygon slice payload selection, `viewer/dist/ < 1.5 MB`, and `external_requests == []`.
   - **Kiwix Mobile Bundle Toggle Test:** Verify `POST /api/mission/slice` with `bundle_viewer=true` vs. `false` produces valid `libzim.Archive` exports with and without `viewer/dist/` bundled, and confirm zero regressions in `test_streetzim_mvt_drape.py`, `test_trails_zim.py`, and `test_imagery_zim.py`.

### 3.2 `M6` — Optional PACE Multi-Location Concentric "Bullseye" Pack Slicer
- Add `terrazim build-bullseye` CLI and `locations` / `rings` request fields to `POST /api/mission/estimate` and `POST /api/mission/slice`, layering as an optional space-saving profile on top of full CONUS/regional `.zim` + `.zim.idx` seeds.
- Support `1–4` PACE locations (Primary, Alternate, Contingency, Emergency) with concentric radius rings (`1 mi` `30 cm` + `1 m` LiDAR, `5 mi` `60 cm` + `1 m` LiDAR, `25 mi` `10 m` + trails/NHD, `100 mi` `30 m` + StreetZIM), `.zim.idx` range slicing (or `/api/mesh/blobs/<root>/range`), optional `1–5 mi` online NAIP UHD top-up, and `site/storage.html` uniform-vs-Bullseye comparison cards.
- **Validation Gates:** Exact concentric zoom/radius tile selection tests, `< 10%` error on `/api/mission/estimate` vs actual zip byte size, zero hillshade duplication inside `.zim`.

### 3.3 `M5` / `v1.1` Extension — Global Base Map ZIM (`openmapzim_world_base.zim`, `layerKind: "basemap"`)

- **Companion Specs:** [`BASEMAP_PLAN.md`](BASEMAP_PLAN.md) · [`BASEMAP_SPEC.md`](BASEMAP_SPEC.md) · [`BASEMAP_VALIDATION_SPEC.md`](BASEMAP_VALIDATION_SPEC.md)
1. **Pure-Python Modular Builder CLI (`terrazim/fetch/basemap.py`, `terrazim/zim/basemap_pack.py`, `terrazim/cli.py`):**
   - Implement `terrazim build-basemap --tier relief|satellite|hybrid` producing `--data-only` `openmapzim_world_base.zim` + `.zim.idx` (`layerKind: "basemap"`, schema `openmapzim.basemap-config.v1`, zero `.pmtiles` inside `.zim`, zero `tippecanoe`/`gdalwarp`/GCP VMs):
     - **Option A (`--tier relief`, `~25–50 MB`):** Global `z0–z6` (`5,461` tiles) Natural Earth `NE1_50M_SR_W`/`HYP_50M_SR_W` shaded relief (`CC0`, thread-local lazy `rasterio` reprojection) + compacted Natural Earth `1:10m`/`1:50m` CC0 GeoJSON overlays (countries, US states, highways, rivers/lakes, cities, parks).
     - **Option B (`--tier satellite`, `~50–70 MB` `z0–z6` / `~180–220 MB` `z0–z7`):** Global EOX Sentinel-2 Cloudless mosaic (`CC-BY 4.0`) transcoded to WebP + Natural Earth borders, highways, cities, and park labels for seamless satellite-to-satellite blend into NAIP regional imagery.
     - **Option C (`--tier hybrid`, `~200–450 MB`):** Global `z0–z6` Terrain-RGB elevation (`tiles/terrain-base/{z}/{x}/{y}.webp` transcoded from Mapzen/Tilezen Terrarium / Copernicus / ETOPO) + `z0–z8` vector basemap (`vectorMaxZoom: 8` compacted Natural Earth GeoJSON pure-Python default plus optional `--vectors-dir` MVT `{z}/{x}/{y}.pbf` tiles) for full 3D Globe elevation everywhere + regional road navigation.
   - Maintain strict container dependency hygiene: `terrazim/mission/{slicer,bullseye,server}.py`, `terrazim/mesh/*`, and `terrazim/zim/basemap_pack.py` never import `rasterio`/`pyproj`/`gdal` at module top level.
2. **Bottom-of-Stack Viewer Compositing & Global Slicing (`viewer/src/`, `terrazim/mission/`):**
   - `CatalogComposer` (`viewer/src/tools/catalog_composer.ts`) classifies `basemap` entries via same-origin `/api/catalog.json` or `/catalog/v2/entries` (`external_requests == []`).
   - `viewer/src/main.ts` inserts `terrazim-basemap-*` layers immediately after `bg-dark` and strictly beneath `terrazim-relief-layer`, `Imagery`, `MarineZIM`, `Trails`, `StreetZIM`, and personal tracks across `z0–z19` Mercator and 3D Globe modes, applying night/red-light dimming and non-clobbering `Focus` camera fits.
   - `viewer/src/protocol/terrain_relief_proto.ts` guarantees regional `1m`/`10m`/`30m` `TerraZIM` DEMs (`z8–z15`) always supersede low-res `z0–z6` `hybrid` Terrain-RGB when overlapping.
   - `terrazim/mission/{bullseye,slicer,server}.py` and `viewer/src/tools/mission_slicer_ui.ts` enable global PACE Bullseye and Mission bbox selection/slicing anywhere on the basemap (`selectionBounds = [-180, -85.0511, 180, 85.0511]`).
3. **Self-Hosted Seeder Deployment & R4 Invariants (`deploy/seeder-node/docker-compose.yml`):**
   - Mount and serve `/data/openmapzim_world_base.zim` inside `terrazim-kiwix` alongside `openmapzim_viewer.zim` and regional `.zim` packs (`seeder.example.org` and `kiwix.seeder.example.org`), while keeping `viewer/dist/ < 1.5 MB` isolated from `site/mesh/`, `/openmapzim/bwprobe/1` locked (`409`), `external_requests == []`, and zero billable GCP VMs.

### 3.4 `M7` — b Rust `openmapzim-iroh` LAN Drop + Viewer/Picker Features
- Scaffold Rust `openmapzim-iroh` (`iroh`, `iroh-blobs`) with Ed25519 `EndpointId`, `BlobTicket`, native `.data` / `16 KiB` BAO `.outboard` / `.bitfield` layout (`MESH_API_SPEC.md` §6.1), and UniFFI bindings for Android/iOS (`RelayMode::Disabled` + mDNS LAN Drop, LAN exemption, `P0`–`P2` queues, `409` `/openmapzim/bwprobe/1` lockout).
- Deliver viewer/companion `v1.1` enhancements: cast mountain shadows, NOAA solar calculator, Night/Red-Light OLED mode, USFS MVUM seasonal closures & NIFC alerts, A\* trail routing, and `z0–z6` US gazetteer picker.

---

## 4. `v1.2` Detailed Implementation Plan (`M8`–`M10`)

### 4.1 `M8` — Rust `openmapzim-iroh` WAN Swarm Sidecar
- Extend `openmapzim-iroh` (`MESH_API_SPEC.md` §6.2–§6.3) with `iroh::protocol::Router` multiplexing `iroh-blobs` + `iroh-gossip` (`TopicId = BLAKE3 root` bitfields/`HAVE`, pluggable peer-bootstrap trait), 3-phase Random-First → Rarest-First → Endgame (`STOP_SENDING`) scheduler at `1–4 MiB` piece granularity (`MAX_RANGE_LENGTH_BYTES = 4194304`), `custom_relay_url`/`custom_alpn` privacy hooks, additive `/api/mesh/{stats,summary}` `swarm` telemetry, and mobile `BGProcessingTask` / `WorkManager` off-peak sync wired to the `W5` `/api/mesh/*` control plane.

### 4.2 `M9` (Part A): Local Personal GPS Track Recording, Storage & Export

1. **Strict Separation of Immutable Map ZIMs vs. Writable Personal State:**
   - Base `.zim` archives (`TerraZIM`, `StreetZIM`, `Trails`, `Imagery`, `MarineZIM`) remain strictly read-only on all platforms; personal GPS tracks, waypoints, timestamps, and field notes NEVER modify `.zim` containers.

2. **Native Mobile Companion Track Engine (`apps/mobile-companion/`, ):**
   - Implement background screen-locked GPS track recording (`CoreLocation` background location updates on iOS; Android foreground location service with persistent notification).
   - Store recorded track points, waypoints, and notes locally in SQLite alongside synced `.gpx` mirrors.
   - Enrich each recorded track point locally using loaded `1 m` LiDAR Terrain-RGB tiles (`sampleElevationAndSlope`), computing instantaneous altitude, slope/grade `%`, and cumulative ascent/descent (`+m / -m`) completely offline.

3. **Browser / `kiwix-serve` Local Overlay Store (`viewer/src/tools/track_store.ts`, `viewer/src/main.ts`):**
   - When running inside `kiwix-serve`, Project N.O.M.A.D., desktop browsers, or `openmapzim_viewer.zim`, store personal tracks and waypoints per device in offline **IndexedDB / OPFS** and render them as toggleable GeoJSON/elevation-profile overlays over the active composed ZIM layers (`external_requests == []`).

4. **Open Export & Personal Overlay ZIM Builder (`viewer/src/tools/`, `terrazim/zim/`):**
   - Add one-tap **`.gpx`**, **`.kml`**, and **`.geojson`** import/export compatible with ATAK, iTAK, GPS handhelds, and standard outdoor mapping apps.
   - Add `terrazim pack-tracks` (optional `personal_tracks.zim` builder) so curated backcountry trip routes/notes can be shared or archived as an independent, read-only ZIM overlay without mutating public seed maps.

### 4.3 `M10` (Part B): Dual-Mode Private E2E Encrypted Iroh Sync & Home Archiving

1. **Cryptographic Privacy & Identity Isolation (`MESH_API_SPEC.md` §6.4):**
   - **Dedicated Private Keypair:** Generate and persist a completely separate Ed25519 identity (`private_sync_key.json` / iOS Keychain / Android Keystore) exclusively for personal track/waypoint sync—cryptographically distinct from the public OpenMapZIM map-seeding `EndpointId` (`node_key.json`).
   - **Zero Public Announcement Leakage:** Operate solely over private, invite-only namespaces / topics and explicit trusted peer tickets (`EndpointId` allowlist). Explicitly disable public DHT, `pkarr` global DNS publishing, and public swarm gossip announcements on the private sync endpoint so mobile IP addresses and movement schedules cannot be correlated with public map seeding.
   - **End-to-End TLS 1.3 + Optional Self-Hosted Relay:** All Iroh QUIC connections negotiate TLS 1.3 end-to-end between trusted `EndpointId`s (payloads remain unreadable to any relay). Support `custom_relay_url` for operators running a private self-hosted `iroh-relay` (or VPN/Tor transport) for full IP and traffic-timing privacy.

2. **Dual-Mode Sync Transport (`openmapzim-iroh` + UniFFI):**
   - **Mode 1 — Offline-Resilient Batch Sync (`iroh-docs` + `iroh-blobs`, Default):** Buffer tracks locally when off-grid and reconcile appended track segments/attachments cleanly across Self-Hosted Seeder, Project N.O.M.A.D., and personal phones/laptops every `1–5` minutes (configurable) or on distance, battery, Wi-Fi, and LAN-mDNS triggers.
   - **Mode 2 — Optional Real-Time Location Streaming (`iroh-gossip`):** When explicitly opted in by the user, emit compact (`~100 B`) E2E-encrypted position/breadcrumb beacons over a private invite-only `iroh-gossip` topic to trusted family, home, or squad peers—working across direct QUIC hole-punching, relay fallback over strict cellular NAT, or air-gapped camp Wi-Fi (`RelayMode::Disabled` + mDNS).

3. **Home Node Archiving & Optional TAK/CoT Bridge (`openmapzim-node` / `terrazim-slicer`):**
   - Allow Self-Hosted Seeder / Project N.O.M.A.D. nodes receiving authorized private track syncs to auto-archive dated `.gpx`/`.kml` files under a dedicated operator directory (excluded from public `/api/catalog.json` map sharing) and optionally forward live opt-in beacons as CoT events to a configured private TAK Server.

4. **Validation Gates (`M9`–`M10`):**
   - **Identity Isolation & Privacy Assertion:** Cryptographically verify `private_sync_endpoint_id != public_mesh_endpoint_id`, verify zero public DHT/`pkarr`/public-gossip frames emitted by the private sync instance, and confirm relay sees only opaque TLS 1.3 ciphertext.
   - **Batch Sync Convergence:** Simulate two offline partitions recording overlapping tracks, reconnect over simulated WAN/LAN, and assert deterministic `iroh-docs` merge + Seeder `.gpx`/`.kml` auto-archive output with zero data loss.
   - **Live Beacon Transport:** Verify `~100 B` payload framing and delivery under both `RelayMode::Disabled` (mDNS camp LAN) and `RelayMode::Default` / `custom_relay_url` modes.
   - **Open Export & Immutable Seed Guard:** Verify `.gpx`, `.kml`, `.geojson`, and `personal_tracks.zim` round-trips, confirm offline IndexedDB/OPFS track persistence in Playwright (`external_requests == []`), and assert immutable map seed `.zim` BLAKE3 roots remain identical before and after recording/syncing.
