# NoSignalMaps & NoSignalMesh Brand Architecture

**Core Principle:** Separate the **format-agnostic P2P transport (`NoSignalMesh`)** from the **offline 3D mapping platform (`NoSignalMaps`)** so the mesh can carry any dataset (`.zim`, `.mbtiles`, ATAK `.zip`, `.kmz`, `.gguf`, PDFs, firmware) and coexist cleanly with Kiwix, Wikipedia, Project N.O.M.A.D., and StreetZIM.

This document is the canonical public-clean naming, URI, pack-taxonomy, and backwards-compatibility reference for the repository.

---

## 1. Domains & Ecosystem Roles

| Domain | Zone Role | Primary Use |
| :--- | :--- | :--- |
| `nosignalmaps.com` | Primary Maps | Product site, mobile app hub, flagship socials (`@nosignalmaps`) |
| `nosignalmaps.org` | Maps Org | Open-source / community mirror & redirect |
| `nosignalmesh.org` | Primary Mesh | P2P protocol docs, seeder container guide, relay/gate infra (`@nosignalmesh`) |
| `nosignalmesh.com` | Mesh Commercial | Redirect or mirror to `nosignalmesh.org` |

---

## 2. Component Naming Matrix

| Layer / Component | Public Name | Identifier / CLI / Bundle |
| :--- | :--- | :--- |
| **Universal P2P Mesh & Socials** | **NoSignalMesh** (`@nosignalmesh`) | `nosignalmesh.org` / `.com` |
| **Rust P2P Seeder / Swarm Node** | `nosignalmesh-node` | Format-agnostic Iroh + BLAKE3 engine |
| **Operator Web Dashboard (`/mesh/`)** | **NoSignalMesh Console** | Bundled with `nosignalmesh-node` |
| **DMZ Relay & Seed-to-Unlock Gate** | `nosignalmesh-relay` / `nosignalmesh-gate` | Container services |
| **Local Phone/Laptop P2P Transfer** | **NoSignalDrop** | Feature inside Mobile App & Desktop |
| **Flagship Mapping Brand & Socials** | **NoSignalMaps** (`@nosignalmaps`) | `nosignalmaps.com` / `.org` |
| **Mobile App (iOS & Android)** | **NoSignalMaps** | `org.nosignalmaps.app` |
| **Decoupled Core Web Viewer** | `nosignal_viewer_core` | Kiwix / loopback / desktop viewer |
| **UI Profile Theme Packs** | *Overland*, *Backcountry*, *Marine (Helm)*, *Tactical*, *Ham* | `nosignal_ui_<profile>_<YYYY-MM>.zim` |
| **Map Builder & PACE/Bullseye Slicer** | `nosignalmaps-forge` / `nosignalmaps-slicer` | CLI + self-hosted web slicer |
| **Android ATAK Plugin** | **NoSignalMaps for ATAK** | ATAK plugin package |
| **Future Native iOS TAK Client** | **NoSignalTAK** | `org.nosignaltak.ios` |
| **URI Schemes** | `nosignalmesh://` & `nosignalmaps://` | Peer tickets & coordinate/pack deep links |
| **ALPN Protocols** | `/nosignalmesh/bao-range/1` & `/nosignalmesh/bwprobe/1` | BAO verified byte-range & bounded uplink probe |
| **Private R2 Seed Bucket** | `nosignalmesh-seed-private` | Public `r2.dev` disabled; SigV4 Seed-Gate only |

---

## 3. Private R2 Prefix Layout (Format-Agnostic)

```text
nosignalmesh-seed-private/
├── manifests/
│   └── 2026-12/catalog.json          # Signed catalog (format: zim | mbtiles | tak | gguf | archive)
└── packs/
    ├── maps/
    │   ├── terrain/2026-12/          # Land 3D LiDAR / DEM packs
    │   ├── marine/2026-12/           # Nautical charts & bathymetry
    │   ├── basemap/2026-12/          # Global base map
    │   ├── trails/2026-12/           # Hiking trails & USFS MVUM fire roads
    │   ├── imagery/2026-12/          # NAIP / satellite imagery
    │   ├── lands/2026-12/            # Public lands & open parcels
    │   └── streets/2026-12/          # Mirrored StreetZIM packs
    ├── tak/2026-12/                  # PACE/Bullseye .mbtiles, ATAK .zip, KMZ
    ├── apps/2026-12/                 # Decoupled viewer & UI profile ZIMs
    ├── knowledge/2026-12/            # Wikipedia, Kiwix, medical, Project N.O.M.A.D.
    └── models/2026-12/               # Offline LLM (.gguf) / voice models
```

---

## 4. Pack Taxonomy (Coexisting with External Ecosystems)

| Pack Category | Canonical Filename | Notes |
| :--- | :--- | :--- |
| **3D Land Terrain (1m LiDAR / 30m)** | `nosignal_terrain_<region>_1m_<YYYY-MM>.zim` | `format: zim`, `layer: terrain` |
| **Marine Charts & Bathymetry** | `nosignal_marine_<region>_<YYYY-MM>.zim` | `format: zim`, `layer: marine` |
| **Global Base Map** | `nosignal_basemap_world_hybrid_<YYYY-MM>.zim` | `format: zim`, `layer: basemap` |
| **Trails & USFS Fire Roads** | `nosignal_trails_<region>_<YYYY-MM>.zim` | `format: zim`, `layer: trails` |
| **Aerial / NAIP Satellite Imagery** | `nosignal_imagery_<region>_<res>_<YYYY-MM>.zim` | `format: zim`, `layer: imagery` |
| **Public Lands & Open Parcels** | `nosignal_lands_<region>_<YYYY-MM>.zim` | `format: zim`, `layer: boundaries` |
| **Decoupled Viewer / UI Themes** | `nosignal_viewer_core_<YYYY-MM>.zim`, `nosignal_ui_<profile>_<YYYY-MM>.zim` | `format: zim`, `category: apps` |
| **PACE / Bullseye / ATAK Exports** | `nosignal_tak_<aoi>_<YYYY-MM>.zip` / `.mbtiles` / `.kmz` | `format: tak \| mbtiles` |
| **External: StreetZIM** *(untouched)* | `osm-united-states-<YYYY-MM-DD>.zim` | `format: zim`, `layer: streets` |
| **External: Wikipedia / N.O.M.A.D.** *(untouched)* | `wikipedia_*.zim`, `zimgit-*.zim` | `format: zim`, `category: knowledge` |
| **External: Offline LLMs / Manuals** *(untouched)* | `*.gguf`, `*.pdf`, `*.tar.zst` | `format: gguf \| archive` |

---

## 5. Legacy Backwards-Compatibility Aliases

To preserve seamless interoperability with already-built regional terrain packs, running mesh nodes, and existing field scripts without rebuilding archives, all runtimes dual-accept legacy identifiers while emitting canonical `NoSignalMaps` / `NoSignalMesh` names by default:

| Surface | Canonical (Emitted) | Legacy Alias (Still Accepted) |
| :--- | :--- | :--- |
| **Python CLI** | `nosignalmaps-forge`, `nosignalmaps-slicer` | `terrazim` (Python package remains `terrazim`) |
| **Rust Node Binary** | `nosignalmesh-node` | `openmapzim-iroh` (`lib` crate remains `openmapzim_iroh` for UniFFI stability) |
| **Peer Blob Ticket URI** | `nosignalmesh://blob/<endpoint_id>/<blake3_root>?...` | `openmapzim://blob/<endpoint_id>/<blake3_root>?...` |
| **Offline Mission QR URI** | `nosignalmaps://m?v=1&d=<base64url(deflate-JSON)>` | `terrazim://m?v=1&d=<base64url(deflate-JSON)>` |
| **QUIC ALPN Protocols** | `/nosignalmesh/bao-range/1`, `/nosignalmesh/bwprobe/1` | `/openmapzim/bao-range/1`, `/openmapzim/bwprobe/1` |
| **Transport HTTP Header** | `X-NoSignal-Transport` | `X-TerraZIM-Transport` |
| **Viewer Demo Hook** | `window.__NOSIGNALMAPS_DEMO__` | `window.__TERRAZIM_DEMO__` |
| **Terrain ZIM Filenames** | `nosignal_terrain_*.zim` | `terrazim_*.zim` |
| **Viewer ZIM Filenames** | `nosignal_viewer_core*.zim`, `nosignal_ui_*.zim` | `openmapzim_viewer*.zim` |
| **Basemap ZIM Filenames** | `nosignal_basemap*.zim` | `openmapzim_world_base.zim`, `openmapzim_basemap*.zim` |
| **Trails / Imagery / Lands** | `nosignal_trails*.zim`, `nosignal_imagery*.zim`, `nosignal_lands*.zim` | `terrazim_trails*.zim`, `terrazim_imagery*.zim`, `terrazim_public_lands*.zim` |
| **Marine Charts** | `nosignal_marine*.zim` | `marinezim*.zim` |
| **Private R2 Seed Bucket** | `nosignalmesh-seed-private` | *(none — superseded stale draft name)* |
