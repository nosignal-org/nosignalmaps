# NoSignalMaps / NoSignalMesh — Update Architecture, Bundle Strategy & Primary Cadence Specification

> **Status:** Canonical Specification (Public-Clean)
> **Scope:** Incremental update architecture, signed release & delta manifests, ZIM bundle split & ODbL 1.0 isolation contracts, Proof-of-Seeding HTTP `206` outboard verification, unified POI/Trails schemas, and Tier 0–5 Primary Update Schedule across TerraZIM / OpenMapZIM, MarineZIM, and NoSignalMesh.
> **Companion Docs:** [`UPDATE_PIPELINE_PLAN.md`](UPDATE_PIPELINE_PLAN.md) · [`UPDATE_PIPELINE_VALIDATION_SPEC.md`](UPDATE_PIPELINE_VALIDATION_SPEC.md) · [`SEED_GATE_SPEC.md`](SEED_GATE_SPEC.md) · [`HAMZIM_SPEC.md`](HAMZIM_SPEC.md) · [`BOUNDARIES_SPEC.md`](BOUNDARIES_SPEC.md)
> **Schema Versions:** `nosignal.catalog.v1` · `nosignal.deltas.v1` · `nosignal.pois.v1` · `terrazim.zim-idx.v1` · `openmapzim.ham-delta.v1`

---

## 1. Three-Mechanism Update Architecture (Superseding Stock `zimdiff` / `zimpatch`)

### 1.1 Why Stock `openzim/zim-tools` `zimdiff` / `zimpatch` (`v3.8.0`) Is Superseded

Direct source audit of `openzim/zim-tools` `main` (`v3.8.0`) confirmed that although `zimdiff` and `zimpatch` remain compiled in `src/meson.build`, both utilities are unmaintained bitrot (`src/zimdiff.cpp` and `src/zimpatch.cpp` last touched in January 2022) with **five code-verified defects** incompatible with NoSignalMaps' BLAKE3/BAO content-addressed mesh and `.zim.idx` range slicing:

1. **Broken out-of-the-box (`M/layoutaurl` rejection bug):** `src/zimpatch.cpp:checkDiffFile()` rejects any diff file lacking `M/layoutaurl` (while exiting with status `0`), yet `src/zimdiff.cpp` never writes `M/layoutaurl`.
2. **Non-deterministic container reconstruction (`openzim/zim-tools#8`):** Even though C++ `libzim::writer::Creator::setUuid()` sets `endfileuid`, `zimpatch` inserts entries in `start_archive`-then-`diff_archive` order using multi-threaded workers, hardcoded `2 MiB` clusters, omitted Xapian indexing, and altered compression hints—making byte-identical `v1.zim + .zimdiff -> v2.zim` (`target_blake3_root` parity for Iroh `16 KiB` BAO re-seeding) impossible.
3. **Silent `TileAliaser` redirect corruption:** `src/zimdiff.cpp` skips redirects (`if (entry2.isRedirect() || entry1.isRedirect()) { // [FIXME] Handle redirection !!! continue; }`), silently dropping tiles transitioning between deduplicated redirects and real payloads.
4. **Destroys `Hint.COMPRESS = 0` (`Compression.none`):** `src/tools.h:CopyItem::getHints()` omits `HintKeys::COMPRESS`, causing `zimpatch` to re-compress uncompressed GeoJSON/PBF/SQLite/tile entries with Zstd and break `.zim.idx` byte-offset range slicing.
5. **Memory-safety defect & mobile I/O penalty (`openzim/zim-tools#553`, `#563`):** `zimpatch.cpp` parses `startfileuid`/`endfileuid` into an unchecked `char tempArray[16]` (stack buffer overflow on malformed diffs), rewrites 100% of the archive (`2×` peak disk usage), and has zero iOS/Android/Rust binary support.

### 1.2 Adopted Three-Mechanism Update Model

Every dataset across NoSignalMaps uses one of three clean, deterministic, air-gap-safe update mechanisms:

| Mechanism | Target Datasets | How It Works | Guarantees Preserved |
| :--- | :--- | :--- | :--- |
| **1. Layer-Split + Immutable Base & Addendum `.zim` Overlays** | MarineZIM (`marine_charts` vs `marine_bathy`), Marine S-102 inlet resurveys, TerraZIM 1m LiDAR / HRDEM infills, ImageryZIM focal updates | High-churn vector layers live in small standalone `--data-only` ZIMs replaced cleanly on schedule; huge static rasters remain immutable all year and accept compact **Addendum `.zim`** overlays (`addendum_of`, `addendum_seq`) stacked above the base in `CatalogComposer` and `Mission Slicer`. | 100% immutable BLAKE3 / `16 KiB` BAO swarm roots, zero `2×` mobile rewrite I/O, `.zim.idx` byte-offset slicing intact, native Web/Kiwix/Mobile/ATAK support. |
| **2. Ed25519-Signed Structured Record Deltas** | HamZIM (`.hamdelta.json.gz`), POIs (`.poidelta.json.gz`), Community FieldNotes (`iroh-docs` / `NIP-77` op-logs) | Canonical sorted JSON upsert/delete patches (`10–150 KB`, gzipped, Ed25519-signed) applied atomically inside `BEGIN IMMEDIATE ... COMMIT` to local `ham_db.sqlite` / `pois.sqlite` / IndexedDB with pre-publish row-count drift guards (`>15%` drop / `>200%` surge abort). | Fits narrowband/HF Winlink or low-bandwidth cellular links; avoids Zstd cluster amplification on tabular records. |
| **3. Full Immutable Versioned `.zim` Replacement** | Small packs (`< 50 MB`: UI/Viewer ZIMs, `ham_live`, `ham_callsigns_na`, `ham_static`, park trails, `marine_charts`), and near-100%-churn full rasters (annual EOX Sentinel-2, GEBCO, staggered state NAIP) | Publish a newly versioned immutable `.zim` + `.zim.idx` + `.outboard` referencing `supersedes` in signed `catalog.json`; clients swap atomically and prune superseded baselines per storage policy. | Zero delta-chain complexity; clean content-addressed swarm convergence. |

---

## 2. Canonical ZIM Bundle Split & ODbL 1.0 Isolation Contract

### 2.1 Mandatory License Isolation Guardrail

Under the **OSMF Collective Database & Horizontal Layers Guidelines**, datasets licensed under **ODbL 1.0** (OpenStreetMap POIs, OSM Trails, OpenSeaMap) MUST NEVER be merged into the same SQLite database, GeoJSON collection, or MVT tileset as **Public Domain / CC0 / CDLA-Permissive-2.0 / OGL-Canada** sources.

- Every POI and Trail packer enforces a build-time license allowlist (`validate_poi_pack_licenses(records, pack_kind)` / `validate_trail_pack_licenses(...)`) that unconditionally raises `ValueError` if any `odbl` record enters a `core`/`fed` pack or if any proprietary/ToS-restricted/`CC BY-NC` source is ingested.
- Blocked sources (local on-device BYO import only): Trailforks, AllTrails, OnX, Gaia GPS, iOverlander, Park4Night, Campendium, Freecampsites.net, ActiveCaptain, Navily, Waterway Guide, Global Fishing Watch (`CC BY-NC`), RepeaterBook, RadioID.net (pending written Community Use permission), Regrid/Landgrid, ReportAll, LightBox, CoreLogic, ATTOM.

### 2.2 Canonical Layer & Bundle Matrix

| Domain | Canonical Pack Pattern(s) | License Class | Contents & Internal Layout | Why This Split |
| :--- | :--- | :--- | :--- | :--- |
| **POIs (2 Packs / Region)** | `nosignal_pois_core_<region>_<YYYY-MM>.zim`<br>`nosignal_pois_osm_<region>_<YYYY-MM>.zim` | Core: `PD` / `CC0` / `CDLA-Permissive-2.0` / `OGL-C`<br>OSM: `ODbL 1.0` | `core` (`10–45 MB`/state): unified `data/pois.sqlite` (`pois` + `pois_rtree` + `pois_fts`) + `tiles/{z}/{x}/{y}.pbf` MVT + prefix-sharded `search/*.json` (Overture Places, RIDB, USFS/NPS/BLM/USFWS/USACE Rec, USGS GNIS/CGNDB/GeoNames, USGS NSD, FAA NASR, OurAirports, NREL AFDC).<br>`osm` (`1–6 MB`/state): isolated OSM backcountry/emergency POIs (`drinking_water`, `spring`, `shelter`, `wilderness_hut`, `camp_site`, `trailhead`, `fuel`, `hospital`, `ford`, `emergency=*`). | 2 packs vs. 5 avoids 280-archive catalog clutter & 5× search fan-out while preserving strict ODbL isolation and `<5 ms` single-query SQLite FTS5/R*Tree lookup. |
| **Trails (2 Packs / Region)** | `nosignal_trails_fed_<region>_<YYYY-MM>.zim`<br>`nosignal_trails_osm_<region>_<YYYY-MM>.zim` | Fed: `US Gov PD`<br>OSM: `ODbL 1.0` | `fed` (`2–15 MB`/state): USFS NFST + MVUM Roads (`/1`) & Trails (`/2`) + Dispersed Corridors + BLM GTLF/TMA + NPS Trails + USFWS + USGS NDT + DEM elevation profiles (`gain_m`, `loss_m`, `max_grade_pct`) + `terrazim.trails-graph.v1` + MVT `tiles/{z}/{x}/{y}.pbf`.<br>`osm` (`3–25 MB`/state): OSM hiking/MTB/OHV/horse route relations & ways (`sac_scale`, `trail_visibility`, `mtb:scale`, `osmc:symbol`, `surface`, `incline`, `4wd_only`, `seasonal`) + MVT + routing graph. | Prevents ODbL Share-Alike taint on federal MVUM/DEM data, decouples quarterly legal MVUM updates from monthly OSM churn, and distinguishes legal motorized authority from crowdsourced tracks in UI. |
| **MarineZIM (3 Packs / Region + Monolithic Option)** | `nosignal_ui_marine.zim` (`< 2 MB`)<br>`nosignal_marine_charts_<region>_<YYYY-MM>.zim`<br>`nosignal_marine_bathy_<region>_<YYYY-MM>.zim`<br>*(optional `--pack-mode monolithic` for Kiwix iOS)* | US: `US Gov PD`<br>Global Wave 2 Charts: `ODbL 1.0` (OpenSeaMap) + `CC0` (NE) | `ui_marine`: viewer, `tide-worker.js`, `nav-worker.js`, sprites, glyphs (`layerKind: "marine_viewer"`).<br>`marine_charts` (`31–535 MB`/region; **`2.19 GB` total across all 10 US regions**): compressed MVT `.pbf` ENCs, Coast Pilot, Light List, CO-OPS harmonics, WMM2025, navmesh, AI index (`layerKind: "marine_charts"`).<br>`marine_bathy` (`0.1–4.5 GB`/region; **`89.7%` of NA bytes**): uncompressed WebP `terrain/` (GEBCO/BlueTopo) + `terrain-s102/` + `.zim.idx` (`layerKind: "marine_bathy"`), plus optional quarterly `s102` addendum `.zim`. | Weekly NOAA ENC / Light List / Coast Pilot updates churn only ~5–15% of region bytes; decoupling cuts weekly build time & mariner bandwidth by **85–95%**. |
| **Terrain** | `nosignal_terrain_<region>_<YYYY-MM>.zim` *(legacy: `terrazim_<region>.zim`)* + `.zim.idx` + optional LiDAR addendum `.zim` | `PD` / `CC-BY 4.0` / `OGL-C` | Copernicus 30m (`z8–z11`) + USGS 3DEP 10m (`z12–z13`) + slope-gated 1m LiDAR (`z14–z15`) lossless WebP (`Compression.none`) + `.zim.idx`. | Bare-earth terrain stays immutable for years; localized 3DEP S1M / NRCan HRDEM drops publish as compact Addendum `.zim` packs. |
| **Imagery** | `nosignal_imagery_<region>_z<max>_<YYYY-MM>.zim` + `.zim.idx` | EOX: `CC-BY 4.0`<br>NAIP: `PD` | Tier 1 `z0–z13` EOX Sentinel-2 Cloudless (`45.5 GB` NA); optional Tier 2 `z14–z15` NAIP COGs; on-demand Tier 3 `z16–z19` PACE Bullseye. | Strictly decoupled from terrain; entropy-gated + quality-tapered WebP/AVIF. |
| **Boundaries** | `nosignal_lands_<region>_<YYYY-MM>.zim` + `.zim.idx` | `PD` / `CC0` / `Open State` | Tier 1 (BLM SMA, PAD-US 4.1, MAPLand), Tier 2 (PII-stripped open state parcels), Tier 3 (TIGER, NPS/Wilderness, GMU, FAA SUA, NOAA MPA). | Strictly PII-stripped, commercial-aggregator-blocked, `"Not a legal survey"`. |
| **HamZIM** | `ham_live_<region>.zim`, `ham_callsigns_na.zim`, `ham_static_<region>.zim`, `rf_cell_deadzones_<region>.zim`, `rf_clutter_<region>.zim`, `ham_db.sqlite.zst` | `PD` / `CC-BY` / `OGL-C` / `ODbL` | Volatility-tiered amateur/EmComm packs + `<150 KB` daily `.hamdelta.json.gz`. **DHS HIFLD Open (decommissioned Aug 26, 2025) replaced** by **USGS NSD** + **FAA NASR** + **EIA/OSM** (frozen `hifld_archive` legacy fallback tagged `stale_snapshot: true`). | Small compressed packs rebuild cheaply on CPU while daily `.hamdelta.json.gz` serves narrowband/mobile clients. |
| **Basemap & UI** | `openmapzim_world_base.zim`, `openmapzim_viewer.zim` (`< 1.5 MB`), `nosignal_ui_<profile>.zim` (`< 2.0 MB`) | `CC0` / `CC-BY 4.0` / MIT-Apache | Global `z0–z8` bottom-of-stack basemap & decoupled UI profiles (`CatalogComposer`). | Separates app code updates from multi-GB data seeds. |

---

## 3. Signed Release Catalog, Delta Manifest & Addendum Precedence Contract

### 3.1 Cryptographic Trust & Anti-Rollback

1. **Pinned Official Publisher Keys:** `nosignalmesh-node` (`PolicyConfig.trusted_publisher_keys`) and mobile clients pin official Ed25519 Release Signing public keys (`64`-char lowercase hex). `allow_unpinned_community_keys` defaults to `false`.
2. **Offline Key Separation:** Release manifests (`catalog.json`, `deltas.json`) and structured deltas (`.hamdelta.json.gz`, `.poidelta.json.gz`) are signed offline via `nosignalmesh-node sign-catalog --key <release_key> --in <json> --out <signed.json>` using a dedicated Release Signing Key separate from online seeder `node_key.json`.
3. **Anti-Rollback & Freshness:** `MetricsDb` (`redb` `CATALOG_STATE` table) persists `publisher_pubkey -> last_catalog_seq: u64`. Verification fails closed (`HTTP 422`) with typed errors:
   - `UntrustedPublisherKey` — `publisher_pubkey` not in `trusted_publisher_keys` (unless explicitly opted in for third-party community catalogs).
   - `InvalidSignature` — Ed25519 verification fails over canonical sorted compact UTF-8 JSON (excluding `signature_alg` and `signature`).
   - `StaleCatalogSeq` — `catalog_seq <= last_catalog_seq` for that publisher.
   - `ExpiredCatalog` — `now_utc > expires_at`.

### 3.2 Signed Catalog & Delta Manifest Schema (`nosignal.deltas.v1` / `nosignal.catalog.v1`)

```json
{
  "schema": "nosignal.deltas.v1",
  "publisher_pubkey": "<64-hex-ed25519-pubkey>",
  "catalog_seq": 42,
  "generated_at": "2026-12-21T08:00:00Z",
  "expires_at": "2027-01-20T08:00:00Z",
  "packs": [
    {
      "id": "nosignal_marine_bathy_us_se_fl_keys_2026-12",
      "filename": "nosignal_marine_bathy_us_se_fl_keys_2026-12.zim",
      "layer": "marine_bathy",
      "region": "us-se-fl-keys",
      "version": "2026-12",
      "blake3_root": "<64-hex>",
      "size_bytes": 597688320,
      "bounds": [-83.6, 24.3, -79.8, 28.6],
      "object_key": "packs/maps/marine/2026-12/nosignal_marine_bathy_us_se_fl_keys_2026-12.zim",
      "idx_filename": "nosignal_marine_bathy_us_se_fl_keys_2026-12.zim.idx",
      "idx_blake3_root": "<64-hex>",
      "outboard_object_key": "packs/maps/marine/2026-12/nosignal_marine_bathy_us_se_fl_keys_2026-12.zim.outboard",
      "supersedes": null
    }
  ],
  "addendums": [
    {
      "id": "nosignal_marine_bathy_us_se_fl_keys_s102_addendum_2027-03",
      "filename": "nosignal_marine_bathy_us_se_fl_keys_s102_addendum_2027-03.zim",
      "layer": "marine_bathy",
      "region": "us-se-fl-keys",
      "addendum_of": "<base-blake3-root-or-pack-id>",
      "addendum_seq": 1,
      "blake3_root": "<64-hex>",
      "size_bytes": 18432000,
      "bounds": [-81.9, 24.45, -81.4, 24.75],
      "object_key": "deltas/2027-03/nosignal_marine_bathy_us_se_fl_keys_s102_addendum_2027-03.zim",
      "idx_filename": "nosignal_marine_bathy_us_se_fl_keys_s102_addendum_2027-03.zim.idx",
      "idx_blake3_root": "<64-hex>",
      "outboard_object_key": "deltas/2027-03/nosignal_marine_bathy_us_se_fl_keys_s102_addendum_2027-03.zim.outboard",
      "tombstones_entry": null
    }
  ],
  "structured_deltas": [
    {
      "id": "poi_delta_us_ut_20261221",
      "schema": "nosignal.poi-delta.v1",
      "filename": "poi_delta_us_ut_20261221.poidelta.json.gz",
      "layer": "pois_core",
      "region": "us-ut",
      "base_version": "2026-12-01",
      "target_version": "2026-12-21",
      "delta_seq": 3,
      "blake3_root": "<64-hex>",
      "size_bytes": 48120,
      "object_key": "deltas/2026-12/poi_delta_us_ut_20261221.poidelta.json.gz"
    }
  ],
  "signature_alg": "ed25519",
  "signature": "<128-hex-ed25519-signature>"
}
```

### 3.3 Base + Addendum Resolution & Client Precedence

- **Pack Metadata:** Addendum `.zim` archives declare `addendumOf`, `addendumSeq` (positive integer), and optional `supersedes` inside `map-config.json` (and echoed by `/api/catalog.json` in `terrazim/mission/server.py`).
- **Viewer Stacking (`CatalogComposer`):** Groups archives by `(layerKind, region)`. Superseded base versions are excluded when a newer baseline is installed; active addendums sort strictly by `addendumSeq DESC` ahead of their base archive so `registerTerrainArchives()` (`terrain_relief_proto.ts`) and `ImageryZimBridge` (`imagery_bridge.ts`) resolve updated tiles first and fall through cleanly to the base archive on 404.
- **Mission Slicer & ATAK Continuity:** `terrazim/mission/slicer.py` checks matching addendum `.zim.idx` tables before base `.zim.idx` tables when baking single-file mission/PACE slices, giving ATAK (which mounts one `Archive` at a time) updated tiles with zero Android plugin changes.
- **Chain Cap:** Limit active addendums per base pack to `<= 4` (`addendumSeq` 1..4); on the next baseline cycle, roll up into a fresh immutable baseline `.zim` (`supersedes` previous base + addendums).

---

## 4. `WaterfallCoordinator` HTTP `206` Outboard Verification Contract

Cloudflare R2 (Tier 2) and Internet Archive (Tier 3) serve raw `.zim` byte ranges over HTTP `206 Partial Content`, whereas Iroh peers (Tier 1) stream interleaved `16 KiB` BAO proofs over `/nosignalmesh/bao-range/1`. To preserve zero-redownload cross-tier resume and immediate mid-download tamper detection:

1. **Primary Path (`.outboard` Sibling — `0.39%` Overhead):**
   - Publishers upload the `16 KiB` BAO outboard already produced by `BlobStore::import_file()` as `<filename>.outboard` (`64 B` per `16 KiB` = `~4 MB` per `1 GB` ZIM) alongside `<filename>` in R2 and Archive.org, referenced via `SeedGatePackSpec.outboard_object_key`.
   - Before pulling raw HTTP `206` byte ranges, `WaterfallCoordinator` fetches `<filename>.outboard`, verifies its root against `expected_blake3_root`, and commits each downloaded range via `BlobStore::write_raw_range_verified_against_outboard(...)` directly into the shared `.data`/`.bitfield` store.
2. **Automatic `404` Fallback (Raw Finalize Verification):**
   - If `<filename>.outboard` returns `HTTP 404` (e.g., legacy third-party Archive.org mirror), the client falls back to `write_raw_range_unverified(...)` followed by `finalize_and_verify_raw(...)` (building the outboard locally and verifying the full 32-byte `BLAKE3` root before promoting the blob).
3. **Multi-Prefix R2 Routing:**
   - `SeedGatePackSpec.object_key` supersedes single-prefix `DEFAULT_R2_PREFIX`, allowing one private R2 bucket (`nosignalmesh-seed-private`) to seed `terrain`, `marine`, `imagery`, `trails`, `lands`, `pois`, `ham`, `basemap`, `apps`, and `deltas`.

---

## 5. Unified POI (`nosignal.pois.v1`) & Structured Delta (`.poidelta.json.gz`) Contract

### 5.1 Canonical SQLite DDL (`data/pois.sqlite`)

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS meta_versions (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pois (
  poi_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  category TEXT NOT NULL,
  subcategory TEXT,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  elev_m REAL,
  source_dataset TEXT NOT NULL,
  license_class TEXT NOT NULL,
  attribution TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  tags_json TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS pois_rtree USING rtree(
  rowid, min_lon, max_lon, min_lat, max_lat
);

CREATE VIRTUAL TABLE IF NOT EXISTS pois_fts USING fts5(
  name, category, subcategory, tags_json,
  content='pois', content_rowid='rowid'
);
```

- **Packaging inside `nosignal_pois_{core,osm}_<region>_<YYYY-MM>.zim`:**
  - `data/pois.sqlite` (`Compression.none` for direct byte-range/extraction)
  - `tiles/{z}/{x}/{y}.pbf` (MVT vector tiles for MapLibre rendering; uncompressed or indexed per `.zim.idx`)
  - `search/{p0}/{p1}.json` (prefix-sharded JSON for `< 5 ms` pure-ZIM/Kiwix web search without SQLite WASM)
  - `map-config.json` (`schema: "nosignal.pois-config.v1"`, `layerKind: "pois_core" | "pois_osm"`, `licenseClass`, `attributions`, `countsByCategory`, `bounds`)
- **Performance Target:** Viewport (`pois_rtree`) and full-text (`pois_fts`) queries MUST complete in `< 5 ms` on `100,000` POIs; base `viewer/dist/` MUST stay strictly `< 1,500,000` B with `external_requests == []`.

### 5.2 Structured POI Delta (`.poidelta.json.gz`, Schema `nosignal.poi-delta.v1`)

Mirrors `openmapzim.ham-delta.v1` (`terrazim/fetch/ham_batch.py`):
- Canonical sorted JSON with `schema`, `pack_kind` (`"core"` | `"osm"`), `region`, `base_version`, `target_version`, `delta_seq`, `generated_at`, `sources`, `ops: { pois: { upsert: [...], delete: [...] } }`, `sha256`, and `Ed25519` signature, gzipped with `mtime=0`.
- **Mandatory Pre-Publish Sanity Gates:** Abort publish and retain previous release if any dataset experiences `> 15%` row drop or `> 200%` surge vs. previous manifest, invalid WGS84 coordinates, missing primary keys, or license-isolation violation.

---

## 6. Primary Update Cadence Matrix (Tier 0 – Tier 5)

| Tier | Dataset / Pack | Verified Upstream Cadence | Change-Detection Trigger | Incremental Update Mechanism | Full Baseline ZIM Cadence | Geographic Stratification |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Tier 0** *(Live / Daily)* | **Pre-Mission Alerts** (NIFC Wildfires, USFS Road Closures, Forest Orders) | Hourly–daily (`WFIGS`, `EDW_ForestServiceRoadClosure_01`) | Live query at Mission Slice / Bullseye build time | None (injected live into mission slice) | On-demand | Active AOI only |
| **Tier 0** *(Daily)* | **HamZIM Daily Fast-Lane** (FCC ULS daily tx, ISED daily, CelesTrak 2h TLEs, Winlink, fixed Meshtastic/MeshCore) | Daily (FCC/ISED); 2h (CelesTrak); continuous (MQTT/Winlink) | `Last-Modified` / `ETag` + `>15%`/`>200%` sanity gate | **Daily (`06:00 UTC`)** Ed25519 `.hamdelta.json.gz` (`10–150 KB`) | Rolled up weekly (Tier 1) | North America |
| **Tier 0** *(Continuous)* | **Community FieldNotes** *(Roadmap)* | Continuous moderated PR/API intake | Signed `iroh-docs` / `NIP-77` head | Continuous record op-log (`300 B–2 KB`) | Quarterly rollup `.zim` | Active coastal/backcountry cells |
| **Tier 1** *(Weekly)* | **MarineZIM `marine_charts` (US Coastal)** (`nosignal_marine_charts_<region>_<YYYY-MM>.zim`) | **NOAA ENC:** Mon–Fri daily uploads (`ENCProdCat.xml`); **USCG Light List:** 24h dynamic; **NOAA Coast Pilot:** weekly record | Poll NOAA `ENCProdCat.xml` (`isdt`/`uadt`), Coast Pilot XML `ETag`, Light List GeoJSON SHA256 | **None needed** — decoupled vector+docs pack is compact (`31–535 MB`; `2.19 GB` all 10 US regions) | **Weekly** full `marine_charts` `.zim` rebuild (Sun night on local builder; cached navmesh) | Weekly for active US Coastal/Keys/NE/West/Gulf/Great Lakes; Bi-weekly/Monthly for AK & HI |
| **Tier 1** *(Weekly)* | **`ham_live_<region>.zim` & `ham_callsigns_na.zim`** | Weekly FCC ULS full dump (Sun); daily ISED; continuous POTA/Winlink/SatNOGS | Sun `08:00 UTC` cron + row-count drift gate | Daily `.hamdelta.json.gz` bridges Mon–Sat | **Weekly** full ZIM (`9–12 MB` live; `28–38 MB` callsigns) | NA weekly; global `ACMA`/`NZ RSM` monthly |
| **Tier 1** *(Weekly / Bi-Weekly)* | **High-Churn POI Delta** (RIDB, NREL AFDC, FAA NASR 28d, active park OSM POIs) | RIDB daily; NREL daily; FAA NASR 28-day AIRAC; Geofabrik daily | `Last-Modified` / `ETag` + APRA 28d edition | **Weekly** `.poidelta.json.gz` (`<150 KB`) for `nosignal_pois_core` | Rolled into monthly `pois_core` baseline | Active US states / flagship parks |
| **Tier 2** *(Bi-Weekly)* | **MarineZIM `marine_charts` (`us-inland-rivers`)** | **USACE IENC:** 1st & 15th business day of each month | `IENCU37ProductsCatalog.xml` cell timestamp diff | None (full vector pack is `116 MB`) | **Bi-weekly** (2nd & 16th) full `marine_charts` rebuild | US Inland River system |
| **Tier 2** *(Monthly)* | **POIs (`nosignal_pois_core` & `nosignal_pois_osm`)** | **Overture Places:** monthly (`60-day` S3 retention!); **Geofabrik OSM:** daily; **USGS GNIS:** bimonthly; **NRCan CGNDB:** weekly; **GeoNames:** daily | S3 `ListObjectsV2` on `s3://overturemaps-us-west-2/release/`; Geofabrik `.md5` | Weekly `.poidelta.json.gz` for high-churn subsets | **Monthly** full ZIM rebuild (aligned to Overture monthly drop) | High-use NA states monthly; low-churn global regions quarterly |
| **Tier 2** *(Monthly)* | **OSM Trails (`nosignal_trails_osm_<region>_<YYYY-MM>.zim`)** | Geofabrik `.osm.pbf` **daily** | Geofabrik `.osm.pbf.md5` | None (`3–25 MB`/state full rebuild) | **Monthly** full ZIM rebuild (weekly for flagship pilot parks) | NA subregions monthly; international quarterly |
| **Tier 2** *(Monthly)* | **MarineZIM `marine_charts` (Wave 2 Global & CA/MX)** | Geofabrik/OSM.fr `.osm.pbf` **daily** | Geofabrik `.md5` | None (all 8 global vector packs total `0.60 GB`) | **Monthly** (EU, Carib, CA/MX) / **Quarterly** (Africa, SA, APAC, NZ) | Stratified by cruising density |
| **Tier 2** *(Monthly / 28d)* | **StreetZIM Mirror & Active Boundaries (FAA SUA 28d / Tier 2 State Parcels)** | OSM daily (StreetZIM periodic); FAA SUA **28-day** cycle; state parcels monthly–quarterly | Upstream manifest SHA256; FAA 28d effective date; state GIS `lastEditDate` | Full pack replacement (`nosignal_lands` MVT/GeoJSON) | **Monthly–Quarterly** (StreetZIM on upstream drop) | Active states monthly–quarterly; static semi-annual |
| **Tier 3** *(Quarterly)* | **MarineZIM `marine_bathy` S-102 / BlueTopo Inlets + CO-OPS Harmonics** | **NOAA S-102:** continuous/monthly NBS; **BlueTopo:** weekly–monthly tiles, 6-mo expansions; **CO-OPS:** strict **quarterly** (Jan/Apr/Jul/Oct) | S3 `ListObjectsV2` diff on `Navigation_Tile_Scheme_*.gpkg` & `BlueTopo_Tile_Scheme_*.gpkg`; CO-OPS quarterly calendar | **Quarterly S-102/BlueTopo Addendum `.zim`** (changed tiles only, `~5–10%` of region, max 4 hops) | **Annual** full `marine_bathy` baseline (aligned w/ GEBCO release) | Quarterly addendums for active US coastal/Great Lakes; Semi-annual for AK/HI/PR |
| **Tier 3** *(Quarterly)* | **Federal Trails (`nosignal_trails_fed_<region>_<YYYY-MM>.zim`)** | **USFS NFST/MVUM:** annual per-forest + seasonal updates; **BLM GTLF/TMA, NPS, USFWS, USGS NDT:** periodic | FSGeodata GPKG/GDB `Last-Modified`; BLM/NPS ArcGIS edit dates | None (`2–15 MB`/state full rebuild) | **Quarterly** (Mar/Jun/Sep/Dec capturing Spring/Fall MVUM gates) | Western/Appalachian NF states quarterly; plains semi-annual |
| **Tier 3** *(Quarterly)* | **`ham_static_<region>.zim`** *(Post-HIFLD Migration)* | **USGS NSD:** continuous; **FAA DDOF:** daily / 56-day DOF; **FCC ASR:** weekly; **SOTA/WWFF/EIA:** periodic | Jan/Apr/Jul/Oct `01` cron + sanity gate | None (`44–68 MB` compressed ZIM) | **Quarterly** full ZIM rebuild (`~5 min` CPU) | North America / Regional |
| **Tier 4** *(Semi-Annual)* | **Boundaries Tier 1+3 (`PAD-US 4.1`, `BLM SMA`, `MAPLand`, `TIGER`, `GMU`, `MTBS`, `MPA`) & `rf_cell_deadzones` (FCC BDC)** | **TIGER:** annual; **PAD-US:** major versions (4.1); **BLM SMA:** continuous; **FCC BDC:** biannual (Dec 31 & Jun 30); **MTBS:** quarterly | Release tag / vintage bump / `Last-Modified` | None (full rebuild) | **Semi-Annual** (Spring & Fall pre-hunting / within 30d of BDC drop) | Western public-land states semi-annual; Eastern annual |
| **Tier 4** *(Annual)* | **ImageryZIM Tier 1 (`z0–z13` EOX Sentinel-2), MarineZIM `GEBCO`/`EMODnet`, & Global Basemap** | **EOX S2 Cloudless:** annual; **GEBCO:** annual (spring/summer); **EMODnet:** multi-year; **Natural Earth:** multi-year | EOX WMTS new year layer; GEBCO release tag; EMODnet/NE major version | None (annual raster composites alter ~100% of pixels) | **Annual** (EOX & GEBCO baseline); **On-Drop** (EMODnet & Natural Earth) | Global / 56 NA packs |
| **Tier 5** *(Event-Driven / Multi-Year / Frozen)* | **TerraZIM Elevation (3DEP 1m/10m, NRCan HRDEM, ArcticDEM, Copernicus GLO-30), Staggered NAIP (`z14–z15`), `rf_clutter`, WMM2025, USGS NHD, UI ZIMs** | **3DEP:** continuous project/S1M drops; **HRDEM:** periodic bulk; **ArcticDEM:** semi-annual strips/major mosaics; **Copernicus:** irregular; **NAIP:** 2–3 yr state cycles; **NHD:** **retired Oct 1, 2023** -> 3DHP (~2032); **WMM2025:** 5-yr epoch (to Dec 31, 2029); **UI ZIMs:** Git tags | `3DEPElevationIndex` / TNM `dateUpdated`; NRCan STAC; Planetary Computer NAIP STAC per state; Git tag `v*` | **Event-Driven Addendum `.zim`** for states/provinces receiving `>=5%` new 1m/2m LiDAR; full state rebuild for staggered NAIP re-fly | **Every 2–3 Years** (Terrain baseline, staggered state NAIP, `rf_clutter`); **5 Years** (WMM2030); **On-Tag** (UI ZIMs `< 2 MB`); **Frozen** (NHD until 3DHP) | Event-driven strictly for regions with verified new data |

---

## 7. Operational Economics Summary (Local-Builder-First Strategy)

Running ~90%+ of recurring workloads (all daily, weekly, bi-weekly, monthly, and quarterly vector/tabular/inlet updates) on a single self-hosted 16C/32T local build host with 1 Gbps fiber and bursting to GCP Spot **only** for IP-rate-limited annual EOX imagery, multi-state LiDAR/NAIP waves, or optional annual full bathymetry baselines keeps steady-state cloud spend minimal:

| Cost Component | **Scenario A: NA Steady-State** *(Recommended)* | **Scenario A2: NA + Seed-Gate R2 Sunset** | **Scenario B: Full NA + Selected NAIP + Global Marine** | **Scenario C: Global Expansion** *(Full-Hot / Rolling-Wave R2)* |
| :--- | :---: | :---: | :---: | :---: |
| **Cloudflare R2 Standard Storage** *(2026 `$0.015` / 2027 `$0.0185`/GB-mo; 10 GB free)* | **`$4.15` / `$5.10` mo** (`~285 GB`) | **`$0.90` / `$1.10` mo** (`~70 GB`) | **`$10.75` / `$13.25` mo** (`~725 GB`) | **`$30` / `$37` mo** (`2 TB`) *(or `$7.35` / `$9.05` @ `500 GB` wave)* |
| **R2 Egress + Class A/B Ops** *(Seed-Gate auto-shutoff `<=10` seeders)* | **`$0.00 / mo`** | **`$0.00 / mo`** | **`$0.00 / mo`** | **`$0.00 / mo`** |
| **GCP Spot Cloud Burst** *(amortized monthly / annual)* | **`$1–$3 / mo`** (`$10–$33 / yr`) | **`$1–$3 / mo`** (`$10–$33 / yr`) | **`$5.50–$8 / mo`** (`$65–$95 / yr`) | **`$9–$17 / mo`** (`$105–$200 / yr`) |
| **Local Builder Incremental Power** *(~15–35 active hr/mo @ `$0.15/kWh`)* | **`$0.50–$1 / mo`** | **`$0.50–$1 / mo`** | **`$1 / mo`** | **`$1.50–$2 / mo`** |
| **TOTAL MARGINAL RUN-RATE** | **`~$6–$9 / mo`** (**`$66–$106 / yr`**) | **`~$2.50–$5 / mo`** (**`$27–$58 / yr`**) | **`~$17–$22 / mo`** (**`$205–$270 / yr`**) | **`~$40–$56 / mo`** *(or **`$18–$28 / mo`** w/ rolling wave)* |

*(Note: Cloudflare announced Standard R2 storage moves from `$0.015/GB-mo` to `$0.0185/GB-mo` effective Jan 1, 2027 for new accounts and Mar 15, 2027 for existing pay-as-you-go accounts. Retain historical `v(N-1)` baselines and raw upstream caches on local NAS/disk storage, never in hot R2.)*
