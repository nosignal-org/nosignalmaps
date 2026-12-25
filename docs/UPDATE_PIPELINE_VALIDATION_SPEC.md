# NoSignalMaps / NoSignalMesh Update Pipeline — TDD & Offline Validation Spec (`UP-01`–`UP-24`)

> **Status:** Canonical Validation Contract (Gates 1–4)
> **Scope:** Automated, 100% offline TDD & acceptance validation gates for **Gate 1** (pinned publisher keys, anti-rollback, signed `catalog.json` / `deltas.json`, Base+Addendum `.zim`), **Gate 2** (`MarineZIM` 3-pack split & `.zim.idx` parity), **Gate 3** (versioned filenames, R2 multi-prefix sync, `.outboard`-verified `WaterfallCoordinator` HTTP `206`, `seed-bootstrap`), and **Gate 4** (Trails 6-bug fix + DEM grade + OSM ODbL isolation, HIFLD Open replacement + resumable HTTP fetchers, 2-pack POIs + `.poidelta.json.gz` + `< 1,500,000` B viewer cap).

---

## 1. Execution Commands (100% Offline, Zero Live Network Calls)

| Suite | Working Directory | Command |
| :--- | :--- | :--- |
| **Rust Core (`UP-01`–`UP-05`, `UP-09`–`UP-11`)** | `rust/openmapzim-iroh` | `cargo test` |
| **TerraZIM Python Gate 1 & 3 (`UP-01`–`UP-11`, `UP-24`)** | `<terrazim-repo-root>` | `.venv/bin/pytest tests/test_update_pipeline_gate1_gate3.py tests/test_seed_gate_runtime.py tests/test_mission_slicer.py tests/test_m5_viewer_split.py tests/test_rust_mesh_consolidation.py tests/test_sidecar_auth_and_import_cache.py` |
| **TerraZIM Viewer Build & Budget (`UP-06`, `UP-24`)** | `viewer` | `npm run typecheck && npm run build` |
| **Mobile Companion Typecheck & Build (`UP-08`)** | `apps/mobile-companion` | `npm run build` |
| **MarineZIM Python & Viewer (`UP-12`–`UP-15`)** | `<marinezim-repo-root>` | `.venv/bin/pytest tests/test_pack_split_and_idx.py tests/test_zim_and_pmtiles.py tests/test_companion_builders.py` & `(cd viewer && npm run typecheck && npm run build)` |
| **TerraZIM Python Gate 4 (`UP-16`–`UP-24`)** | `<terrazim-repo-root>` | `.venv/bin/pytest tests/test_trails_zim.py tests/test_hamzim_builders.py tests/test_boundaries_zim.py tests/test_pois_zim.py` |

---

## 2. Gate 1 — Supply-Chain Trust & Base+Addendum `.zim` (`UP-01`–`UP-08`)

### `UP-01` — Pinned Publisher Keys Enforcement (`UNTRUSTED_PUBLISHER_KEY`)
* **Target:** `rust/openmapzim-iroh/src/{ticket.rs,policy.rs,sidecar.rs}`, `terrazim/mesh/node.py`
* **Inputs:** Two Ed25519 keypairs (`trusted_key`, `rogue_key`). Configure `PolicyConfig.trusted_publisher_keys = [trusted_pub_hex]`, `allow_unpinned_community_keys = false`. Sign `SignedReleaseCatalog` (`schema: "nosignal.deltas.v1"`) and `SignedBootstrapCatalog` (`schema: "openmapzim.bootstrap.v1"`) with `rogue_key`.
* **Assertions:**
  * `verify_release_catalog()` returns `Err(CatalogVerifyError::UntrustedPublisherKey)`.
  * `POST /api/mesh/catalog/verify` and `POST /api/mesh/bootstrap/import` reject with HTTP **`422`** and `code == "UNTRUSTED_PUBLISHER_KEY"`.
  * Re-signing with `trusted_key` returns `Ok(())` / HTTP **`200`** (`verified: true`).
  * Setting `allow_unpinned_community_keys = true` allows an explicitly opted-in third-party key with `trust_tier == "community"`.

### `UP-02` — Offline Release Signing Key Separation (`sign-catalog` CLI)
* **Target:** `rust/openmapzim-iroh/src/main.rs` (`nosignalmesh-node sign-catalog`), `ticket.rs`
* **Inputs:** Generate an offline release keypair file distinct from `<state_dir>/node_key.json`. Run `nosignalmesh-node sign-catalog --key <release_key.json> --in <unsigned.json> --out <signed.json>`.
* **Assertions:**
  * Output JSON contains `publisher_pubkey != node_key.node_id`, `signature_alg == "ed25519"`, 128-hex `signature`.
  * `verify_release_catalog()` succeeds when `trusted_publisher_keys` pins the offline release pubkey and fails if signed by the online seeder `node_key.json`.
  * Private seed is never printed to stdout/stderr or persisted inside `<signed.json>`.

### `UP-03` — Monotonic `catalog_seq` Anti-Rollback (`redb` `CATALOG_STATE`)
* **Target:** `rust/openmapzim-iroh/src/{metrics_db.rs,ticket.rs,sidecar.rs}`
* **Inputs:** Submit valid signed catalog with `catalog_seq = 5`, restart `MetricsDb` on the same `state_dir`, then submit valid signed catalogs with `catalog_seq = 4` (rollback) and `catalog_seq = 5` (replay), followed by `catalog_seq = 6`.
* **Assertions:**
  * `seq = 5` accepted and persisted in `redb` table `CATALOG_STATE` across reopen.
  * `seq = 4` and `seq = 5` rejected with `CatalogVerifyError::StaleCatalogSeq` and HTTP **`422`** `code == "STALE_CATALOG_SEQ"`.
  * `seq = 6` accepted and advances stored high-water mark to `6`.

### `UP-04` — Catalog Expiry Enforcement (`EXPIRED_CATALOG`)
* **Target:** `rust/openmapzim-iroh/src/{ticket.rs,sidecar.rs}`
* **Inputs:** Validly signed catalog with `expires_at` set to `now - 60 s` (and another with `expires_at = now + 3600 s`).
* **Assertions:**
  * Expired catalog rejected with `CatalogVerifyError::ExpiredCatalog` / HTTP **`422`** `code == "EXPIRED_CATALOG"`.
  * Unexpired catalog accepted (`200`).

### `UP-05` — Tampered Payload & Invalid Signature Rejection (`INVALID_SIGNATURE`)
* **Target:** `rust/openmapzim-iroh/src/{ticket.rs,sidecar.rs}`, `terrazim/mesh/node.py`
* **Inputs:** Validly signed `SignedReleaseCatalog`, then mutate `packs[0].blake3_root`, `addendums[0].addendum_seq`, or `catalog_seq` by 1 byte without re-signing.
* **Assertions:**
  * Rejected with `CatalogVerifyError::InvalidSignature` / HTTP **`422`** `code == "INVALID_SIGNATURE"`.
  * `CATALOG_STATE` high-water `catalog_seq` is unchanged.

### `UP-06` — Base + Addendum Precedence in `CatalogComposer`, `terrain_relief_proto` & `ImageryZimBridge`
* **Target:** `viewer/src/tools/{catalog_composer.ts,imagery_bridge.ts}`, `terrazim/mission/server.py`
* **Inputs:** `/api/catalog.json` containing:
  * Base terrain pack `nosignal_terrain_us_ut_zion_2026-01.zim`, addendum `seq=1`, addendum `seq=2` (`addendum_of` pointing to base), plus a superseded older baseline (`supersedes`).
  * Base imagery pack + imagery addendum (`addendum_of`, `addendum_seq=1`).
* **Assertions:**
  * `_build_catalog_payload()` emits `addendum_of`, `addendum_seq`, `supersedes`, `layer_kind`.
  * `CatalogComposer.discover()` sorts addendums strictly `addendumSeq` DESC ahead of their base pack and suppresses superseded baselines when the superseding baseline is present.
  * `ImageryZimBridge` registers ordered addendum overlay sources ahead of the base imagery source.

### `UP-07` — Mission Slicer Base + Addendum Merge (Zero-Edit ATAK Parity)
* **Target:** `terrazim/mission/slicer.py`
* **Inputs:** Two `.zim` + `.zim.idx` files covering overlapping `(z, x, y)` tiles: base terrain ZIM (tile `12/760/1580` = byte payload `A`, tile `12/760/1581` = `B`) and addendum ZIM (`addendum_seq=1`, tile `12/760/1580` = updated payload `A2`).
* **Assertions:**
  * Mission Slicer reads addendum `.zim.idx` before base `.zim.idx`, emitting `A2` for `12/760/1580` and falling back to `B` for `12/760/1581` inside the single baked output `.zim` (consumed directly by ATAK's single-archive `TerraZimElevationSource` / `TerraZimDropDownReceiver` with zero Kotlin edits).

### `UP-08` — Mobile Companion Signed Remote Catalog Fetch & Fallback
* **Target:** `apps/mobile-companion/src/{origin_catalog.ts,background_sync.ts}`
* **Inputs:** Mock fetch returning (a) a valid pinned-key signed `catalog.json` / `deltas.json`, (b) an expired/untrusted catalog, and (c) network offline (`TypeError`).
* **Assertions:**
  * Valid signed catalog populates `OriginPackEntry[]` + delta/addendum metadata and verifies `publisher_pubkey` + `expires_at` + monotonic `catalog_seq`.
  * Untrusted/expired/offline responses fail closed and cleanly fall back to `ARCHIVE_ORG_FLAGSHIP_PACKS` without crashing; `npm run build` (`tsc --noEmit && vite build`) exits `0`.

---

## 3. Gate 3 — Versioned Releases, Multi-Prefix R2 & `WaterfallCoordinator` (`UP-09`–`UP-11`)

### `UP-09` — `BlobStore` Raw HTTP `206` Verified Against `.outboard` + `404` Finalize Fallback
* **Target:** `rust/openmapzim-iroh/src/{blob_store.rs,swarm.rs}`
* **Inputs:** A `>= 64 KiB` (4+ BAO chunk groups) binary payload imported into a seeder `BlobStore` (generating `<root>.outboard`), served over a local loopback HTTP `206` server (a) with `<file>.outboard` present, (b) with 1 corrupted byte in chunk group 2, and (c) with `<file>.outboard` returning `404`.
* **Assertions:**
  * With `.outboard` present: `write_raw_range_verified_against_outboard()` verifies each `16 KiB` group immediately, sets `.bitfield` bits incrementally, rejects corrupted chunk group 2 with `Err(...)` without setting its bit, and resumes with `redownloaded_verified_groups == 0`.
  * With `.outboard` returning `404`: falls back cleanly to `write_raw_range_unverified()` + `finalize_and_verify_raw()`, marking complete only after full BLAKE3 root + outboard rebuild matches `expected_root` (rejecting tampered data).

### `UP-10` — `SeedGatePackSpec` Multi-Prefix `object_key` & `outboard_object_key`
* **Target:** `rust/openmapzim-iroh/src/seed_gate.rs`
* **Inputs:** Register packs across distinct R2 prefixes: `packs/maps/terrain/2026-12/nosignal_terrain_us_ut_zion_2026-12.zim`, `packs/maps/marine/2026-12/nosignal_marine_bathy_us_se_fl_keys_2026-12.zim`, and `packs/maps/pois/2026-12/nosignal_pois_core_us_ut_2026-12.zim` with explicit `object_key` + `outboard_object_key`.
* **Assertions:**
  * `presign_r2_get_key()` / `POST /api/seed-gate/lease` signs the exact per-pack `object_key` (and returns optional presigned `outboard_presigned_url` with `X-Amz-Expires <= 900`) while still rejecting path traversal (`..`, leading `/`, NUL).
  * Legacy packs without explicit `object_key` fall back cleanly to `R2_OBJECT_PREFIX/<filename>`.

### `UP-11` — `seed-bootstrap` CLI, `replica-seed-bootstrap` Compose & Multi-Prefix R2 Sync Script
* **Target:** `rust/openmapzim-iroh/src/{main.rs,sidecar.rs,swarm.rs}`, `deploy/replica-node/docker-compose.yml`, `scripts/{sync_drive_to_nas_and_r2.sh,gcp_fleet_build.sh,gcp_imagery_fleet_build.sh}`
* **Inputs:**
  * Run `nosignalmesh-node seed-bootstrap --manifest <local_manifest.json> --state-dir <tmp> --downloads-dir <tmp>` against a local mock Seed-Gate + HTTP `206` server.
  * Run `bash -n` and `--dry-run` on `scripts/sync_drive_to_nas_and_r2.sh` with a staged directory containing `.zim`+`.zim.idx`+`.outboard`, an idx-optional `openmapzim_viewer.zim` / `nosignal_marine_charts_fl_2026-12.zim`, and `manifests/2026-12/{catalog,deltas}.json`.
  * Parse `deploy/replica-node/docker-compose.yml` and inspect `gcp_fleet_build.sh --help` / `gcp_imagery_fleet_build.sh --help`.
* **Assertions:**
  * `seed-bootstrap` pulls & verifies blobs via `WaterfallCoordinator` and exits `0`.
  * `replica-seed-bootstrap` defines an explicit `command: ["seed-bootstrap", ...]`.
  * `sync_drive_to_nas_and_r2.sh` selects multi-layer prefixes, idx-optional packs, sibling `.outboard` files, and `manifests/<YYYY-MM>/{catalog,deltas}.json` with zero network calls in `--dry-run`.
  * `gcp_fleet_build.sh` and `gcp_imagery_fleet_build.sh` accept `--version-tag <YYYY-MM>` and emit versioned filenames.

---

## 4. Gate 2 — `MarineZIM` 3-Pack Split & `.zim.idx` Parity (`UP-12`–`UP-15`)

### `UP-12` — MarineZIM 3-Pack Split + Monolithic Fallback
* **Target:** `marinezim/zim/pack.py`, `marinezim/cli.py`, `marinezim/tiles/assets.py`
* **Inputs:** Sample staged viewer, companion docs/search/tides/routing, vector `.pbf` tiles, and WebP `terrain/` + `terrain-s102/` tiles. Run `pack_zim_archive` / CLI in `--pack-mode split` and `--pack-mode monolithic`.
* **Assertions:**
  * `--pack-mode split` emits `nosignal_ui_marine.zim` (`layerKind: "marine_viewer"`), `nosignal_marine_charts_<region>_<YYYY-MM>.zim` (`layerKind: "marine_charts"`, `dataOnly: true`, `< 4 KB` stub `index.html`), and `nosignal_marine_bathy_<region>_<YYYY-MM>.zim` (`layerKind: "marine_bathy"`, `dataOnly: true`).
  * `nosignal_ui_marine.zim` size is strictly **`< 2,000,000` B** (`< 2 MB`).
  * `--pack-mode monolithic` emits a single self-contained Kiwix-compatible `.zim` containing viewer + charts + bathy.

### `UP-13` — `.zim.idx` Parity on `terrain/` & `terrain-s102/`
* **Target:** `terrazim/zim/zim_index.py`, `marinezim/cli.py`
* **Inputs:** Uncompressed WebP `nosignal_marine_bathy_<region>_<YYYY-MM>.zim` containing `terrain/10/279/438.webp` and `terrain-s102/14/4464/7008.webp`.
* **Assertions:**
  * `build_zim_spatial_index()` emits `<archive>.zim.idx` (`schema: "terrazim.zim-idx.v1"`) with non-empty `tiers["terrain"]` and `tiers["terrain-s102"]`.
  * `read_tile_by_zim_index()` returns byte-identical WebP payloads matching `libzim.reader.Archive` reads for every indexed tile.

### `UP-14` — `blake3_root` Provenance Parity
* **Target:** `marinezim/audit/provenance.py`
* **Inputs:** Run `generate_provenance_manifest()` on split MarineZIM artifacts.
* **Assertions:**
  * Every entry in `manifest.json["artifacts"]` contains both 64-hex `sha256` and 64-hex `blake3_root` matching `blake3.blake3(file_bytes).hexdigest()`.

### `UP-15` — `MarineWorkerBridge` Multi-Base URL Resolution
* **Target:** `marinezim/viewer/src/{main.ts,workers/worker_bridge.ts}`
* **Inputs:** Mock `/api/catalog.json` mounting `nosignal_ui_marine` at `/content/nosignal_ui_marine/`, `nosignal_marine_charts_*` at `/content/nosignal_marine_charts_fl_2026-12/`, and `nosignal_marine_bathy_*` at `/content/nosignal_marine_bathy_fl_2026-12/`.
* **Assertions:**
  * `MarineWorkerBridge` loads `tide-worker.js` & `nav-worker.js` from `viewerBaseUrl` while fetching `config.sources.tides` (never hardcoded `harmonics_fl_keys.json`) and `config.sources.routingIndex` from `chartsBaseUrl`.
  * Marine viewer `npm run typecheck && npm run build` exits `0`.

---

## 5. Gate 4 — P0 Trails, HIFLD Replacement & 2-Pack POIs (`UP-16`–`UP-24`)

### `UP-16` — Trails 6-Bug Regression Suite
* **Target:** `terrazim/fetch/trails.py`, `terrazim/zim/trails_pack.py`
* **Inputs:** Fixture GeoJSON/GPKG datasets representing USFS NFST (with `ALLOWED_TERRA_USE`), MVUM Roads (`/1`) + MVUM Trails (`/2`) + dispersed corridors, USGS NDT (`MapServer/37`), NPS Trails, and BLM GTLF/TMA, including > 20,000 synthetic features (or paginated fixture).
* **Assertions:**
  * `ALLOWED_TERRA_USE` preserved on every USFS trail feature.
  * USGS/NPS/BLM trails are merged even when USFS trails are non-empty (fixes `if not usfs_trails_raw` bug).
  * MVUM joins onto both roads AND motorized singletrack trails (`/1` + `/2`).
  * Bulk GPKG / full pagination ingests > 20,000 features without silent truncation.

### `UP-17` — Trails DEM Elevation Gain / Loss / Grade Enrichment
* **Target:** `terrazim/zim/trails_pack.py` (`build_trails_graph`)
* **Inputs:** Synthetic Terrain-RGB DEM tile + 3-vertex trail polyline climbing 120 m over 1,000 m then descending 40 m over 500 m.
* **Assertions:**
  * `terrazim.trails-graph.v1` edges include `elev_gain_m`, `elev_loss_m`, and `max_grade_pct` within ±5% of analytical values.

### `UP-18` — OSM Trails ODbL 1.0 Strict Isolation
* **Target:** `terrazim/fetch/trails.py`, `terrazim/zim/trails_pack.py`
* **Inputs:** Sample OSM trail extract (`sac_scale`, `trail_visibility`, `mtb:scale`, `osmc:symbol`, `surface`, `incline`).
* **Assertions:**
  * OSM trails pack strictly into separate `nosignal_trails_osm_<region>_<YYYY-MM>.zim` carrying `© OpenStreetMap contributors (ODbL 1.0)` attribution and `license: "ODbL-1.0"`.
  * Attempting to pass an `ODbL-1.0` source into `nosignal_trails_fed_*` raises `ValueError`.

### `UP-19` — HIFLD Open Decommission Replacement (`usgs_nsd`, `faa_nasr`, `eia_grid`, `hifld_archive`)
* **Target:** `terrazim/fetch/ham_feeds.py`
* **Inputs:** Sample records tagged `usgs_nsd`, `faa_nasr`, `eia_grid`, `hifld_archive`, plus prohibited sources (`repeaterbook`, `radioid`).
* **Assertions:**
  * `usgs_nsd`, `faa_nasr`, `eia_grid` pass `validate_ham_source()` cleanly as active sources.
  * `hifld_archive` is flagged `stale_archive: true` with explicit staleness metadata.
  * Proprietary sources (`repeaterbook`, `radioid`) still raise `ValueError`.

### `UP-20` — Resumable ETag HTTP Fetchers (`ham_feeds`, `boundaries`)
* **Target:** `terrazim/fetch/{ham_feeds,boundaries}.py`
* **Inputs:** Local mock HTTP server supporting `ETag`, `If-None-Match` (`304 Not Modified`), and `Range` resume.
* **Assertions:**
  * First fetch downloads and stores `.etag` metadata; second fetch sends `If-None-Match`, handles `304` with zero re-download; partial file resumes cleanly via `HTTP 206`.

### `UP-21` — POIs 2-Pack Strict ODbL 1.0 Isolation
* **Target:** `terrazim/zim/pois_pack.py`
* **Inputs:** Permissive POIs (Overture `CDLA-Permissive-2.0`, RIDB/USFS/NPS/BLM/GNIS/NSD `US-Gov-PD`) vs. `ODbL-1.0` OSM POIs vs. proprietary/NC sources (`activecaptain`, `ioverlander`, `gfw_nc`).
* **Assertions:**
  * `nosignal_pois_core_<region>_<YYYY-MM>.zim` rejects any `ODbL-1.0`, `CC-BY-NC`, or proprietary record (`ValueError`).
  * `nosignal_pois_osm_<region>_<YYYY-MM>.zim` accepts OSM backcountry/emergency POIs with mandatory `ODbL 1.0` attribution.

### `UP-22` — `pois.sqlite` (`R*Tree` + `FTS5`) Query Latency Benchmark
* **Target:** `terrazim/zim/pois_pack.py`
* **Inputs:** Synthesize `100,000` indexed POIs in `pois.sqlite` (R*Tree bbox table + FTS5 name/category index).
* **Assertions:**
  * Median viewport bbox query over 20 runs completes in **`< 5.0 ms`**.
  * Prefix FTS5 search (`"campground"`) returns accurate ranked hits in **`< 10.0 ms`**.

### `UP-23` — `.poidelta.json.gz` Ed25519 Sign/Apply & `> 15%` Drop Sanity Gate
* **Target:** `terrazim/fetch/poi_delta.py` (or `ham_batch.py` shared delta helper)
* **Inputs:** Baseline `pois.sqlite` + v2 dataset with upserts/deletes, plus a degraded v2 dataset with a `20%` row drop.
* **Assertions:**
  * Valid `.poidelta.json.gz` verifies Ed25519 + SHA-256 and applies atomically in `BEGIN IMMEDIATE ... COMMIT`, advancing `last_delta_seq`.
  * Tampered signature aborts with zero SQLite mutation.
  * `20%` row drop triggers sanity gate `ValueError` (`> 15%` drop threshold) and aborts publish.

### `UP-24` — Core Viewer Bundle Budget (`< 1,500,000` B) & Air-Gap Invariant (`external_requests == []`)
* **Target:** `viewer/`
* **Inputs:** `cd viewer && npm run typecheck && npm run build`, followed by measuring total bytes across all files in `viewer/dist/` and running offline viewer E2E check.
* **Assertions:**
  * Total recursive byte size of `viewer/dist/` is strictly **`< 1,500,000` bytes**.
  * Offline viewer boot and multi-ZIM catalog discovery emit **`external_requests == []`**.
