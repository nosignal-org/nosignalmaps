# NoSignalMaps / NoSignalMesh — Update Pipeline Implementation & Round-1 Collection Plan

> **Status:** Implementation Plan (Public-Clean)
> **Companion Specs:** [`UPDATE_PIPELINE_SPEC.md`](UPDATE_PIPELINE_SPEC.md) · [`UPDATE_PIPELINE_VALIDATION_SPEC.md`](UPDATE_PIPELINE_VALIDATION_SPEC.md) · [`SEED_GATE_SPEC.md`](SEED_GATE_SPEC.md) · [`HAMZIM_SPEC.md`](HAMZIM_SPEC.md)

---

## 1. Phased Implementation Rollout (Gates 1 – 4)

The update pipeline builds on existing Rust (`nosignalmesh-node`), Python (`terrazim`, `marinezim`), and TypeScript (`viewer`, `mobile-companion`) foundations (~65–75% code reuse across all four gates) via strict TDD against validation gates `UP-01` through `UP-24`:

### Gate 1 — Supply-Chain Trust, Signed Delta Catalogs & Base+Addendum Stacking (`UP-01`–`UP-08`)
- **Rust (`rust/openmapzim-iroh/src/`):**
  - `policy.rs`: Add `trusted_publisher_keys: Vec<String>` and `allow_unpinned_community_keys: bool` (default `false`).
  - `metrics_db.rs`: Add `CATALOG_STATE` `redb` table persisting `publisher_pubkey -> last_catalog_seq: u64`.
  - `ticket.rs`: Implement `SignedReleaseCatalog` / `SignedDeltaManifest` (`nosignal.deltas.v1`) and `verify_release_catalog()` enforcing pinned keys, monotonic `catalog_seq`, `expires_at`, and Ed25519 signature verification (`UntrustedPublisherKey`, `StaleCatalogSeq`, `ExpiredCatalog`, `InvalidSignature`). Update `verify_bootstrap_catalog()` to enforce pinned keys.
  - `sidecar.rs` & `main.rs`: Reject unpinned/stale catalogs with `HTTP 422`, expose `POST /api/mesh/catalog/verify`, and add `nosignalmesh-node sign-catalog --key <release_key> --in <json> --out <signed.json>` for offline signing.
- **Python Mission Server & Slicer (`terrazim/mission/{server,slicer}.py`, `terrazim/mesh/node.py`):**
  - Surface `addendum_of`, `addendum_seq`, `supersedes`, and `layer_kind` in `/api/catalog.json`.
  - Check addendum `.zim.idx` before base `.zim.idx` in `slicer.py` so ATAK/PACE mission slices receive updated tiles without Android plugin edits.
- **Viewer & Mobile Companion (`viewer/src/tools/{catalog_composer,imagery_bridge}.ts`, `apps/mobile-companion/src/{origin_catalog,background_sync}.ts`):**
  - Sort active addendums (`addendumSeq DESC`) ahead of base archives and omit superseded base versions (maintaining `viewer/dist/` strictly `< 1,500,000` B).
  - Add signed remote `catalog.json`/`deltas.json` fetch & verification in `origin_catalog.ts` with fallback to flagship Archive.org defaults.

### Gate 2 — MarineZIM 3-Pack Split & `.zim.idx` Parity (`UP-12`–`UP-15`)
- **MarineZIM Packers (`marinezim/zim/{pack,zim_index}.py`, `marinezim/cli.py`, `marinezim/audit/provenance.py`):**
  - Add `--pack-mode {split,monolithic}` (default `monolithic` for backward compatibility / Kiwix iOS sandbox), `--data-only`, `--bathy-addendum`, and `--version-tag <YYYY-MM>`.
  - `split` mode emits `nosignal_ui_marine.zim` (`< 2 MB`), `nosignal_marine_charts_<slug>_<YYYY-MM>.zim`, and `nosignal_marine_bathy_<slug>_<YYYY-MM>.zim` + `.zim.idx` (`terrazim.zim-idx.v1`).
  - Add `blake3_root` alongside SHA-256 in `generate_provenance_manifest()`.
  - Extend `terrazim/zim/zim_index.py` with regexes for `terrain/{z}/{x}/{y}.webp` and `terrain-s102/{z}/{x}/{y}.webp`.
- **MarineZIM Viewer (`marinezim/viewer/src/{main.ts,workers/worker_bridge.ts}`):**
  - Parameterize `MarineWorkerBridge` with separate `(viewerBaseUrl, chartsBaseUrl, tideHarmonicsUrl)` and probe `/api/catalog.json` to bind sibling `marine_charts` and `marine_bathy` archives dynamically.

### Gate 3 — Versioned Filenames, R2 Multi-Prefix & `WaterfallCoordinator` HTTP `206` Verification (`UP-09`–`UP-11`)
- **Rust (`rust/openmapzim-iroh/src/{blob_store,seed_gate,swarm,sidecar,main}.rs`):**
  - Add `BlobStore::write_raw_range_verified_against_outboard(...)` plus automatic `404` fallback (`write_raw_range_unverified` + `finalize_and_verify_raw`).
  - Add per-pack `object_key` & `outboard_object_key` to `SeedGatePackSpec` for multi-prefix R2 routing.
  - Wire Tier 2 (signed `POST /api/seed-gate/lease` -> R2 HTTP `206`) and Tier 3 (Archive.org HTTP `206`) into `WaterfallCoordinator`, expose `nosignalmesh-node seed-bootstrap`, and add explicit `command: ["seed-bootstrap", ...]` in `deploy/replica-node/docker-compose.yml`.
- **Publishing & Fleet Scripts (`scripts/{sync_drive_to_nas_and_r2,gcp_fleet_build,gcp_imagery_fleet_build}.sh`):**
  - Support versioned `--version-tag <YYYY-MM>` filenames, multi-layer R2 prefixes (`terrain`, `marine`, `imagery`, `trails`, `lands`, `pois`, `ham`, `basemap`, `apps`, `deltas`), optional `.zim.idx` for idx-optional packs, sibling `.outboard` uploads, and `manifests/<YYYY-MM>/{catalog,deltas}.json`.
  - Complete operational prerequisites: mint bucket-scoped R2 S3 credentials and dedicated Google Drive OAuth `client_id` / `client_secret` in secret manager.

### Gate 4 — P0 Open POI & Trails Pipelines, HIFLD Replacement & Builder Image (`UP-16`–`UP-24`)
- **Trails Overhaul (`terrazim/fetch/{trails,trails_osm}.py`, `terrazim/zim/trails_pack.py`):**
  - Fix USFS MVUM URLs (`/1` roads + `/2` trails), preserve `ALLOWED_TERRA_USE`, remove the `if not usfs_trails_raw:` gate dropping USGS/NPS/BLM trails, and add DuckDB bulk GPKG/GDB ingest (USFS FSGeodata, BLM GTLF/TMA, NPS, USFWS, USGS NDT) eliminating the 20k REST truncation cap.
  - Add optional DEM sampling (`gain_m`, `loss_m`, `max_grade_pct`), MVT tile emission (`tippecanoe`), and isolated ODbL `nosignal_trails_osm` extraction (`osmium` + `tippecanoe`).
- **HIFLD Open Replacement & Automated Fetchers (`terrazim/fetch/{ham_feeds,ham_download,boundaries_download}.py`):**
  - Replace decommissioned DHS HIFLD Open live URLs with `usgs_nsd`, `faa_nasr`, and `eia_grid`/`osm` (retaining frozen `hifld_archive` explicitly flagged `stale_snapshot: true`).
  - Add resumable ETag/Last-Modified bulk HTTP downloaders for HamZIM and Boundaries.
- **New P0 POI Pipeline (`terrazim/fetch/pois_{common,overture,fedrec,gazetteer,emergency,osm}.py`, `terrazim/zim/pois_pack.py`, `viewer/src/tools/pois_bridge.ts`):**
  - Build `nosignal_pois_core` and ODbL-isolated `nosignal_pois_osm` (`data/pois.sqlite` R*Tree+FTS5 + MVT + sharded `search/*.json` + `.poidelta.json.gz`), keeping `pois_bridge.ts` ultra-lean (`< 4–6 KB` minified) within the `1.5 MB` `viewer/dist/` ceiling.
- **Reproducible Builder Container (`deploy/builder/Dockerfile.builder`, `scripts/build_region_remote.sh`):**
  - Bundle `osmium-tool`, `tippecanoe`, `aria2`, `sqlite3`, `rclone`, and Python `duckdb>=1.1` inside `Dockerfile.builder` so local build hosts and GCP Spot VMs share identical deterministic tooling.

---

## 2. Dedicated Local Build Host Orchestration (Docker Volume Layout)

All scheduled Tier 0–4 vector, tabular, POI, trail, boundary, HamZIM, decoupled `marine_charts`, and quarterly S-102 inlet addendum builds run containerized on a dedicated local x86_64 Linux builder host (`16C/32T`, `124 GiB` RAM, `1 Gbps` fiber, Docker engine) to achieve **`$0` cloud compute** for ~90%+ of recurring updates.

### Strict Storage Mount Policy (Never Use Root `/`)

Never stage caches, intermediate PBFs, or build outputs under `/tmp` or the OS root partition (`55 GiB` free). Bind-mount all builder containers strictly to the dedicated high-speed storage partitions:

| Host Mount Path | Backing Media & Headroom | Container Mount | Purpose |
| :--- | :--- | :--- | :--- |
| `/mnt/runner-cache/nosignal-upstream` | `916 GB` SSD (`870 GB` free, `rw,noatime`) | `/cache` | Persistent upstream bulk caches (`ETag`/`Last-Modified` verified): Geofabrik subregions, Overture Parquet excerpts, RIDB CSV, GNIS/NSD, USFS/BLM/PAD-US GPKGs, NOAA ENC ZIPs, cached MarineZIM A* navmeshes, and `v(N-1)` baselines. |
| `/mnt/runner-work/nosignal-builds` | `1.5 TB` NVMe (`1.4 TB` free, `rw,noatime`) | `/out` | Active build staging, final versioned `.zim` + `.zim.idx` + `.outboard` + `.poidelta`/`.hamdelta.json.gz` outputs, and Docker image layers. |
| `/mnt/optane-fast/nosignal-tmp` | `54 GB` RAID-0 Optane (`51 GB` free, `rw,noatime`) | `/tmp/nosignal_scratch` | High-IOPS scratch for SQLite `R*Tree`/`FTS5` indexing, `osmium` sorting, and `tippecanoe` temporary tile databases (cleaned per region). |

Standard invocation pattern:
```bash
docker run --rm \
  -v /mnt/runner-cache/nosignal-upstream:/cache \
  -v /mnt/runner-work/nosignal-builds:/out \
  -v /mnt/optane-fast/nosignal-tmp:/tmp/nosignal_scratch \
  -e TMPDIR=/tmp/nosignal_scratch \
  -e GDAL_CACHEMAX=256 \
  terrazim-builder <subcommand> --cache-dir /cache --out-dir /out ...
```

---

## 3. GCP Spot Cloud Burst Policy (When to Scale Out)

Scale out to ephemeral GCP Spot fleets (`scripts/gcp_fleet_build.sh`, `scripts/gcp_imagery_fleet_build.sh`, `marinezim/scripts/gcp_fleet_build.sh`) **only** for the three workloads constrained by per-IP rate limits, WAN `/vsicurl/` RTT, or multi-region wall-clock parallelism:

1. **Annual ImageryZIM `z0–z13` EOX Sentinel-2 Cloudless Refresh:** `4.77M` NA tiles (`45.5 GB`) at polite `10 RPS`/IP takes `~132.5 hr` on one IP vs. `~11–15 hr` across 9-region IP-rotated `e2-standard-4` Spot VMs (`$5.30–$7.95` total NA).
2. **Multi-State Terrain LiDAR / Canada HRDEM Waves & Optional Staggered NAIP `z14–z15`:** Streaming millions of `/vsicurl/` COG windows runs `10–20×` faster in-region on `16-vCPU`/`48-vCPU` `c4d`/`n4d` Spot (`~$4–$12/yr` for 3–6 event-driven state/province terrain drops; `~$25–$45/yr` if optional staggered state NAIP `z14–z15` is enabled).
3. **Optional Annual Full 18-Region MarineZIM Bathymetry Baseline:** `~11–15` total `48-vCPU` Spot VM-hours (`~$12–$18` once/year aligned with annual GEBCO drop; can alternatively run over a weekend on the local builder host at `$0`).

---

## 4. Round-1 Data Collection Runbook (`$0` Cloud Compute)

Execute Round-1 collection on the local builder host in two gated stages once Gates 1–4 pass unit/TDD tests (`UP-01`–`UP-24`):

### Stage 1A — End-to-End Pilot Vertical Slice (`~15–25 min`, `~1.1–6 GB` Cache, `< 2 GB` Output)

Validate every pipeline, license gate, `.zim.idx` sidecar, signed catalog, and multi-ZIM viewer stack on compact pilot regions before pulling continental extracts:

1. **Terrestrial Pilots (`us-ut-moab` & `us-nc-pisgah`):**
   - Upstream pilot pulls into `/mnt/runner-cache/nosignal-upstream/pilot/`:
     - `utah-latest.osm.pbf` (`~173 MB`), `north-carolina-latest.osm.pbf`
     - `RIDBFullExport_V1_CSV.zip` (`253 MB`)
     - `DomesticNames_National_Text.zip` (`47 MB`)
     - `STRUCT_Utah_State_GPKG.zip` & `STRUCT_North_Carolina_State_GPKG.zip` (USGS NSD)
     - FAA NASR 28-day ZIP + OurAirports `airports.csv`
     - Overture Maps Places (`2026-12-16.0` S3 release via DuckDB HTTPFS bbox pushdown)
     - USFS `S_USA.TrailNFS_Publish.gdb.zip` (`111 MB`) + BLM/NPS pilot extracts + `utah_ugrc`/`nc_onemap` parcels
   - Outputs built & verified: `nosignal_pois_core_*`, `nosignal_pois_osm_*`, `nosignal_trails_fed_*`, `nosignal_trails_osm_*`, `nosignal_lands_*`, plus a synthetic `.poidelta.json.gz` roundtrip.
2. **Marine Pilot (`us-se-fl-keys`):**
   - Build in `--pack-mode split` emitting `nosignal_ui_marine.zim` (`< 2 MB`), `nosignal_marine_charts_us_se_fl_keys_<YYYY-MM>.zim`, `nosignal_marine_bathy_us_se_fl_keys_<YYYY-MM>.zim` + `.zim.idx`, and an S-102 inlet `--bathy-addendum` test pack.
3. **Stage 1A Exit Gate:**
   - All `UP-01`–`UP-24` checks pass; offline Ed25519 signing produces valid `catalog.json` + `deltas.json`; `CatalogComposer` loads all pilot packs with `external_requests == []`; `viewer/dist/` remains `< 1,500,000` B.

### Stage 1B — Fast North America Baseline Collection (`~60–95 min`, `~28–35 GB` Cache, `~15–22 GB` Output)

Immediately following Stage 1A green-light, collect and build all fast North America baseline packs on the local builder host:

| Step | Scope | Cache Footprint (`/mnt/runner-cache`) | Est. Wall Time | Primary Outputs |
| :---: | :--- | ---: | ---: | :--- |
| **1** | **HamZIM Weekly NA** (post-HIFLD fix: NSD/NASR/EIA) | `~0.5 GB` | `3–5 min` | `ham_live_na.zim`, `ham_callsigns_na.zim`, `ham_static_na.zim`, `ham_db.sqlite.zst`, `.hamdelta.json.gz` |
| **2** | **Permissive POIs + Gazetteer + Emergency NA** (Overture NA pushdown, RIDB, USFS/NPS/BLM/USACE Rec, GNIS/CGNDB/GeoNames, NSD, NASR, OurAirports, NREL AFDC) | `~5–7 GB` | `8–12 min` | `nosignal_pois_core_<region>_<YYYY-MM>.zim` + `.zim.idx` |
| **3** | **Federal Trails NA** (USFS FSGeodata GDB + MVUM, BLM GTLF/TMA, NPS, USFWS, USGS NDT) | `~1.5–2 GB` | `10–15 min` | `nosignal_trails_fed_<region>_<YYYY-MM>.zim` + `.zim.idx` |
| **4** | **OSM Backcountry POIs + OSM Trails NA** (Geofabrik 4 US subregions + Canada via `/mnt/optane-fast`) | `~15 GB` | `20–30 min` | `nosignal_pois_osm_<region>_<YYYY-MM>.zim` + `nosignal_trails_osm_<region>_<YYYY-MM>.zim` |
| **5** | **Boundaries Tier 1+3 NA** (PAD-US 4.1, BLM SMA, MAPLand, TIGER, FAA SUA, NOAA MPA + open pilot Tier 2 states) | `~4 GB` | `12–20 min` | `nosignal_lands_<region>_<YYYY-MM>.zim` + `.zim.idx` |
| **6** | **MarineZIM Decoupled `marine_charts` — All 10 US Regions** (9 NOAA CGD ENCs + USACE IENC + Coast Pilot + Light List + CO-OPS) | `~2 GB` | `40–60 min` *(+~2 hr 1× navmesh cache)* | `nosignal_ui_marine.zim` + 10× `nosignal_marine_charts_<slug>_<YYYY-MM>.zim` |
| **7** | **Sign, Outboard & Promote** (`sign-catalog` -> NAS Downloads -> R2 `nosignalmesh-seed-private` via `sync_drive_to_nas_and_r2.sh`) | — | `5–10 min` | Signed `manifests/<YYYY-MM>/{catalog,deltas}.json`, `.outboard` siblings, live Iroh swarm + R2 Seed-Gate |

**Explicitly Deferred from Round 1:** Existing 2026-12 North America Terrain 1m LiDAR, in-flight North America `z0–z13` ImageryZIM EOX, and existing 2026-12 18-region MarineZIM Bathymetry baselines are NOT rebuilt in Round 1 (repackage/index existing bathymetry archives with `.zim.idx` and `.outboard` only).
