# NoSignal FieldNotes — Community Overlays Implementation Plan

> **Companion Documents:** [`FIELDNOTES_COMMUNITY_SPEC.md`](FIELDNOTES_COMMUNITY_SPEC.md) · [`FIELDNOTES_COMMUNITY_VALIDATION_SPEC.md`](FIELDNOTES_COMMUNITY_VALIDATION_SPEC.md) · [`FIELDNOTES_COMMUNITY_PRD_AND_PLAN.md`](FIELDNOTES_COMMUNITY_PRD_AND_PLAN.md) · [`UPDATE_PIPELINE_SPEC.md`](UPDATE_PIPELINE_SPEC.md) · [`UI_PROFILES_SPEC.md`](UI_PROFILES_SPEC.md) · [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md) · Companion repo: `marinezim/docs/community-fieldnotes-integration.md`

- **Document Status:** Canonical v2.0 Roadmap (Public-Clean)
- **Methodology:** Test-Driven Development (TDD) with cross-runtime contract parity (Python Phase F0 reference engine ↔ Rust `nosignalmesh-node` / `uniffi 0.33` ↔ Mobile Companion TypeScript / Swift / Kotlin) and air-gapped validation gates `FN-V01`–`FN-V20`.
- **Canonical Schema:** `nosignal.fieldnotes.v2` (backward-compatible upgrade path from `nosignal.fieldnotes.v1`)
- **Core Architectural Decisions Locked:**
  1. **Hybrid CRDT + Signed Event Log (Zero CRDT WASM in `viewer/dist/`):** Append-only Ed25519/Schnorr signed event log synced via `iroh-docs` (RBSR), Nostr `NIP-77` Negentropy, `NoSignalDrop`, and `.poidelta.json.gz` sneakernet bundles, paired with a StreetComplete-style materialized per-field LWW + recency-weighted consensus view in SQLite/`redb` in Phase F1 (zero `loro` dependency initially), plus optional geo-sharded native Rust `loro` (`geohash4` shards) in Phase F2+ for collaboratively editable rich POI wiki descriptions.
  2. **Measured Viewer Bundle Budget:** On-disk `viewer/dist/` measures **`1,486,827` B** across 6 files (**`13,173` B / `~12.9 KiB` headroom** under the `< 1,500,000` B ceiling; `viewer/dist-ham/` measures `1,271,667` B across 6 files). No CRDT library fits inside `viewer/dist/` (even pure-JS Yjs is `~29 KB` gz; Yrs `~214 KB` gz; Automerge `~580–595 KB` gz; Loro `~500–700 KB` gz post-PR `#1391`). All sync, CRDT, verification, and image resizing execute natively in Rust (`nosignalmesh-node` + `uniffi 0.33`), and domain cards ship in pluggable `nosignal_ui_*.zim` profile packs (`< 2.0 MiB`).
  3. **Three-Mechanism Update Model (Superseding Stock `zimdiff` / `zimpatch` `v3.8.0`):** Reconciled with [`UPDATE_PIPELINE_SPEC.md`](UPDATE_PIPELINE_SPEC.md), stock `openzim/zim-tools` `zimdiff`/`zimpatch` `v3.8.0` is **formally superseded** due to five verified defects (`M/layoutaurl` rejection bug, non-deterministic BLAKE3 cluster reconstruction, silent `TileAliaser` redirect drops, `Hint.COMPRESS = 0` stripping breaking `.zim.idx` range slicing, and `tempArray[16]` stack buffer overflow + `2×` mobile rewrite I/O). Rollups and updates strictly use: **(1)** Layer-Split + Immutable Base & Addendum `.zim` (`addendum_of`, `addendum_seq`, chain cap `<= 4`), **(2)** Ed25519-signed structured record deltas (`.poidelta.json.gz`, `.hamdelta.json.gz`, `iroh-docs`/`NIP-77` op-logs), and **(3)** Full Immutable Versioned `.zim` replacement (`supersedes`).
  4. **Zero-GCS / Zero-R2 Tiered Media Architecture:** Client-side orientation bake-in + EXIF/GPS/serial strip + ThumbHash (`~21–25 B` binary, `<= 48 B` base64) + pre-generated P2P `w320`/`w1024` WebP BLAKE3 blobs (`16 KiB` BAO chunk-group aligned), served via an embedded Rust `/api/media/{blake3_hex}` resizer in `nosignalmesh-node` backed by `redb` + bounded disk LRU (plus optional `imgproxy` sidecar and `.zim`/addendum media packs).

---

## 1. Phase Overview

```mermaid
flowchart LR
    F0["Phase F0\nCanonical Contracts,\nReference Engine & TDD\n(FN-V01–FN-V20)"]
    F1["Phase F1\nCore Hybrid Engine &\nGeo-Sharded Storage\n(Rust + SQLite/redb)"]
    F2["Phase F2\nMulti-Month Sync\nTransports\n(iroh-docs, NIP-77, Drop)"]
    F3["Phase F3\nZero-GCS/R2 Media &\n/api/media Resizer\n(ThumbHash + BLAKE3)"]
    F4["Phase F4\nMarineZIM & NoSignalMaps\nDomain UI + MCP Join\n(nosignal_ui_*.zim)"]
    F5["Phase F5\nModeration, WoT,\nSupply-Chain & Offline\nPassage Field Drills"]

    F0 --> F1 --> F2 --> F4
    F1 --> F3 --> F4
    F2 --> F5
    F3 --> F5
    F4 --> F5
```

| Phase | Target Runtimes / Surfaces | Primary Exit Gate |
| :--- | :--- | :--- |
| **Phase F0** | `terrazim/fieldnotes/{__init__,schema,crdt_sync,media,security}.py` + `tests/test_fieldnotes_community_tdd.py` | 100% pass on all 20 gates: `FN-V01`, `FN-V02`, `FN-V03`, `FN-V04`, `FN-V05`, `FN-V06`, `FN-V07`, `FN-V08`, `FN-V09`, `FN-V10`, `FN-V11`, `FN-V12`, `FN-V13`, `FN-V14`, `FN-V15`, `FN-V16`, `FN-V17`, `FN-V18`, `FN-V19`, `FN-V20` |
| **Phase F1** | Rust `nosignalmesh-node` (`rust/openmapzim-iroh/`) + `uniffi 0.33` + SQLite R-Tree/FTS5 + `redb` (optional `loro` behind feature flag) | Cross-runtime parity vs. F0; `< 5 ms` offline viewport queries on `100k+` POIs; `viewer/dist/` `< 1,500,000` B with zero CRDT WASM (`FN-V01`, `FN-V02`, `FN-V03`, `FN-V04`, `FN-V05`, `FN-V08`, `FN-V09`, `FN-V10`, `FN-V14`, `FN-V15`) |
| **Phase F2** | `iroh-docs` RBSR, Nostr `NIP-77` Negentropy (`strfry`/`nostr-rs-relay`), `NoSignalDrop` LAN/hotspot rally, `.poidelta.json.gz` sneakernet, static signed Git/HTTPS feeds | 30/90/180-day offline convergence, KB-scale delta sync, pre-cutoff shallow-snapshot local-outbox rebase (`FN-V05`, `FN-V06`, `FN-V07`) |
| **Phase F3** | Client EXIF/GPS strip + ThumbHash + pre-gen `w320`/`w1024` WebP; embedded Rust `/api/media/{blake3_hex}` + `redb` LRU + optional `imgproxy` / `.zim` media packs | Zero GCS/R2 dependency, ETag/`304`, optional HMAC, pixel-bomb/MIME/SSRF hardening (`FN-V16`, `FN-V17`, `FN-V18`, `FN-V19`) |
| **Phase F4** | `nosignal_ui_marine.zim` / `nosignal_ui_*.zim` (`< 2.0 MiB`), MarineZIM `marine_ai_index.sqlite` & MCP overlay join, Mobile Companion Capacitor UI | Zero mutation to base `.zim` archives, tidal datum & Non-SOLAS notices on every marine card/MCP join (`FN-V13`, `FN-V15`, `FN-V20`) |
| **Phase F5** | `NIP-32` (`kind:1985`) curator labels, `NIP-85` WoT, pinned Ed25519 `trusted_publisher_keys` + `CATALOG_STATE` anti-rollback, `awesome-nosignalzim`, field drills | Untrusted key/rollback rejection (`422`), signed Offline Passage & multi-month return Airplane Mode drill (`FN-V09`, `FN-V10`, `FN-V11`, `FN-V12`, `FN-V13`, `FN-V14`, `FN-V20`) |

---

## 2. Phase F0 — Canonical Contracts, Reference Engine & TDD Suite *(Current Delivery)*

**Goal:** Lock down `nosignal.fieldnotes.v2` (with `v1` upgrade compatibility), the Hybrid CRDT + signed event log semantics, pure-Python RFC 8032 Ed25519 envelope verification, zero-GCS/R2 media contract, security invariants, and MarineZIM overlay contract before adding Rust crates or mobile UI.

### Deliverables
1. **Reference Engine (`terrazim/fieldnotes/`):**
   - `terrazim/fieldnotes/__init__.py` — Public package exports for schema, sync, media, and security helpers.
   - `terrazim/fieldnotes/schema.py` — `nosignal.fieldnotes.v2` dataclasses & validators (plus `v1` → `v2` lossless upgrade):
     - Marine **Anchorage** (`protection_wind_16`/`8`, `protection_swell_16`/`8`, `bottom_holding`, `depth_m` + `datum: MLLW|LAT|UNKNOWN`, `swing_room_m`, `mooring_balls`, `dinghy_dock`, `shore_access`).
     - **Marina** (`vhf_ch[]`, `fuel` diesel/gas/octane + `price_observed_at`, `water`, `pumpout`, `shore_power`, `slips`, `max_draft_m`, `max_loa_m`, `transient_rate`).
     - **Overland / Backcountry / Ham** attributes (`surface`, `max_rig_len_m`, `water_potable`, `dump_station`, `fuel_lpg`, `cell_signal`, `fee_type`, repeater/site metadata).
     - **Hazard** (`hazard_type`, `severity: info|caution|danger|critical`, `observed_at`, `ttl_seconds`, staleness evaluation, mandatory *"Field Report — Verify Locally / Non-SOLAS"* notice).
     - **Review**, helpfulness **Vote**, and `NIP-32`-style **ModLabel**.
   - `terrazim/fieldnotes/crdt_sync.py` — Hybrid sync reference implementation:
     - Append-only signed event log keyed by `event_id = BLAKE3(canonical_json)`.
     - Geo-sharded (`geohash4`) replica store with `VersionVector` (`{peer_id: max_counter}`), exact delta export/import (`export_delta(since_vv)` / `import_delta(delta)`), and pairwise sneakernet sync.
     - Materialized StreetComplete-style per-field LWW view ordered by `(trust_tier_rank, author_wot_score, observed_at_clamped, event_id)` (never whole-POI overwrite).
     - Recency-weighted consensus for 8/16-sector wind/swell roses, holding ratings, and `closed` / hazard-clear quorum (`official`/moderator or `>= K` distinct WoT-trusted reporters).
     - Shallow snapshot compaction (`export_shallow_snapshot(cutoff_ts)` / `rebase_outbox(snapshot, pending_ops)`) detecting `OUTDATED_SNAPSHOT_BASE` and rebasing pre-cutoff offline edits with zero lost ops.
     - `LoroWikiAdapter` protocol/interface stub documenting the optional Phase F1/F2 native Rust `loro` hook for collaborative rich descriptions.
   - `terrazim/fieldnotes/media.py` — Zero-GCS/R2 photo & resizer reference implementation (real `Pillow` + `blake3` + stdlib):
     - Orientation bake-in (`ImageOps.exif_transpose`) + complete EXIF/GPS/XMP/IPTC/serial strip via pixel re-encode.
     - Compact inline preview placeholder (ThumbHash-style `<= 48 B` base64 token encoding color/luminance + aspect ratio).
     - Content-addressed `BlobStore` keyed by 64-hex BLAKE3 tracking `16 KiB` BAO chunk-group counts, pre-gen P2P `w320` + `w1024` WebP renditions, and bounded mobile LRU eviction (`1600` → `1024` → `320`, preserving pinned POIs).
     - `MediaResizer` implementing `GET /api/media/{blake3_hex}?w=<160|320|640|1024|1600>&fmt=<webp|jpeg|orig>&q=<60..85>&sig=<optional_hmac>` with allowlist enforcement, no upscale, quality bucketing (`{65, 75, 82}`), `ETag` + `If-None-Match` → `304`, `Cache-Control: public, max-age=31536000, immutable`, `X-Content-Type-Options: nosniff`, `X-Media-Cache: HIT|MISS|RENDITION`, optional constant-time HMAC-SHA256 verification, and bounded disk LRU cache.
     - Security guards: magic-byte MIME sniffing (reject SVG/HTML/XML/PDF & extension mismatch), max compressed input bytes, header-first pixel-bomb cap (`max_dim = 6000`, `max_pixels = 24_000_000`), path-traversal and SSRF rejection.
   - `terrazim/fieldnotes/security.py` — Pure-Python RFC 8032 Ed25519 sign/verify (verified against official RFC 8032 Test Vector 1), `canonical_json`, BLAKE3 `event_id`, future clock-skew clamp (`> 24h` flagged `clock_skewed`), per-author + `geohash4` `RateLimiter`, `8 KiB` payload cap, strict XSS/Markdown/CSP sanitizer (zero `<script>`, raw HTML, `javascript:`, event handlers, remote `<img>`), `ODbL 1.0`/`CC-BY-SA` horizontal-layer guard, proprietary/`CC BY-NC` redistribution blocklist, `personal_tracks*` / PII metadata stripper, and `viewer/dist/` budget checker (`< 1,500,000` B, zero CRDT WASM).
2. **TDD Suite (`tests/test_fieldnotes_community_tdd.py`):**
   - Covers every single gate **`FN-V01` through `FN-V20`** offline (`tmp_path`, zero network calls, zero skips), including 30/90/180-day multi-device offline convergence, RFC 8032 Test Vector 1, real Pillow EXIF GPS strip & pixel-bomb caps, real `viewer/dist/` budget check, and MarineZIM overlay schema compatibility contract check.

### Verification Commands
```bash
.venv/bin/pytest -q tests/test_fieldnotes_community_tdd.py
.venv/bin/pytest -q tests/test_public_repo_hygiene.py
```

---

## 3. Phase F1 — Core Hybrid Engine & Geo-Sharded Storage

**Goal:** Deliver native Rust storage, signing verification, per-field LWW materialization, and UniFFI mobile bindings without adding any CRDT WASM to `viewer/dist/`.

### Work Items
1. **Native Rust FieldNotes Module (`rust/openmapzim-iroh/src/fieldnotes/`):**
   - Implement `schema.rs`, `envelope.rs` (reusing existing `ed25519-dalek = "2"`, `blake3 = "1.8"`, `serde_json = "1"`), `store.rs` (SQLite `R-Tree` + `FTS5` overlay DB `fieldnotes_db.sqlite` + `redb = "4.6"` metadata/version vectors), and `materialize.rs` (StreetComplete-style per-field LWW + recency-weighted consensus + closure quorum).
   - **Zero `loro` dependency by default:** Rich POI descriptions start as latest trusted revision + immutable revision DAG.
   - **Optional `loro` Cargo feature (`--features fieldnotes-loro-wiki`):** Wrap geo-sharded (`geohash4`) `LoroDoc` (`LoroText` / `LoroMap`) behind the feature flag for Phase F2+ collaborative wiki editing, keeping lazy shallow-snapshot cutoffs (`12–24 months`) and cold OpLog retention on hubs.
   - *(Note on repository layout: keep adding modules inside `rust/openmapzim-iroh/` until deferred crate-path renames land after UniFFI stabilization.)*
2. **UniFFI `0.33` Mobile Bindings (`rust/openmapzim-iroh/src/uniffi_api.rs`):**
   - Export `ingest_fieldnote_event`, `query_fieldnotes_bbox`, `get_poi_consensus`, `export_fieldnotes_delta`, `import_fieldnotes_delta`, `rebase_fieldnotes_outbox`, and `sanitize_fieldnote_markdown`.
3. **Open-Data Starter Corpus ETLs (`terrazim/fetch/fieldnotes_*.py` & `terrazim/zim/`):**
   - Tier 1 permissive packs (`nosignal_fieldnotes_places_<region>_<YYYY-MM>.zim` — Overture Places `CDLA-Permissive-2.0`, RIDB, USFS/BLM/NPS/NIFC, USGS GNIS/NWIS, NOAA Coast Pilot / USCG Light List & LNM).
   - Structurally isolated Tier 2 horizontal packs (`nosignal_fieldnotes_osm_<region>_<YYYY-MM>.zim` — `ODbL 1.0`; optional Wikivoyage/CruisersWiki `CC-BY-SA`).
   - Build-time license allowlist strictly blocking proprietary and `CC BY-NC` datasets.
4. **Exit Criteria:** Cross-runtime parity suite passes identically against Phase F0 Python fixtures; `< 5 ms` offline viewport (`R-Tree`) + FTS5 queries on `100,000+` POIs; `viewer/dist/` remains `< 1,500,000` B with zero CRDT WASM.

---

## 4. Phase F2 — Multi-Month Sync Transports

**Goal:** Guarantee lossless convergence for cruising vessels and overlanders returning after 30, 90, 180, or 365+ days offline across both online and completely air-gapped channels.

### Work Items
1. **Native `iroh-docs` RBSR Transport (`rust/openmapzim-iroh/src/fieldnotes/sync_iroh.rs`):**
   - Key append-only signed events at `/{domain}/{geohash4}/{event_type}/{event_id}` using existing `iroh-docs = "0.101"` and `iroh-blobs = "0.103"` (zero new transport stack).
   - Bound multi-D query fan-out by partitioning docs per `geohash3`–`geohash4` shard to minimize linear B-tree RTTs.
2. **Nostr `NIP-77` Negentropy Connector (`sync_nostr.rs` & `deploy/fieldnotes-relay/`):**
   - Subscribe by downloaded map bounding-box `#g` (`g3`–`g7`) tags, category `t` tags, and `NIP-32` (`kind:1985`) labels; use `NIP-77` Negentropy set reconciliation (with `since` cursor fallback) for KB-scale deltas.
   - Ship `deploy/fieldnotes-relay/` Compose blueprint for lightweight `strfry` / `nostr-rs-relay` (`~15–30 MiB` RAM, `< 64 MiB` cap).
   - Optional `nosignal-fieldnotes-bridge` container mirrors curator-approved Nostr events into regional `iroh-docs` and compiles daily `.ndjson.zst` / `.poidelta.json.gz` slices.
3. **`NoSignalDrop` LAN / Hotspot Rally Sync:**
   - Reuse existing `NoSignalDrop` ephemeral hotspot / LAN peer discovery so boats at anchor or vehicles at camp exchange `geohash4` delta bundles directly over Wi-Fi with zero internet or relay.
4. **USB / SD Sneakernet `.poidelta.json.gz` & Static Signed Git/HTTPS Feeds:**
   - Emit canonical sorted gzipped `.poidelta.json.gz` (`mtime=0`, Ed25519-signed, schema `nosignal.poi-delta.v1` / `nosignal.fieldnotes.v2`) for sneakernet USB/SD cards and zero-backend Forgejo/GitHub Pages club feeds (`nosignalmaps://feed?url=https://...&pubkey=<ed25519_hex>`).
   - Ship `nosignal-club-feed-template` repository (`< 10 min` setup).
5. **Shallow-Snapshot Rebase Flow:**
   - When an offline client reconnects after a hub advances its optional Loro shallow-snapshot cutoff (`OUTDATED_SNAPSHOT_BASE` / `ImportUpdatesThatDependsOnOutdatedVersion`), retain the client's local pending outbox ops, fetch the new shallow snapshot, and cleanly rebase unsynced ops with zero data loss and an explicit conflict-audit receipt.
6. **Exit Criteria:** `FN-V05`–`FN-V07` pass across real multi-node `iroh-docs`, local `strfry` `NIP-77`, `NoSignalDrop` LAN, and `.poidelta.json.gz` sneakernet tests simulating 30/90/180-day disconnections.

---

## 5. Phase F3 — Zero-GCS / Zero-R2 Media & On-the-Fly Resizer

**Goal:** Support field photos across anchorages, marinas, campsites, and trailheads with zero cloud object-storage or egress fees, working seamlessly both boat-to-boat and via self-hosted hubs.

### Work Items
1. **Client-Side Offline-First Photo Pipeline (`apps/mobile-companion/` + Rust UniFFI):**
   - Parse EXIF orientation, bake orientation into pixels, and re-encode to physically strip **all** APP1/EXIF, GPS, XMP, IPTC, MakerNote, camera serial, and embedded thumbnail segments (`kamadak-exif` / `image::decoder.orientation()` + raw pixel re-encode).
   - Generate **ThumbHash** (`~21–25 B` binary, `<= 48 B` base64) natively encoding aspect ratio + alpha + luminance/chroma, embedded inline inside every FieldNote record.
   - Pre-generate **2 P2P WebP q75 renditions** (`w320`: ~8–16 KB, fits in **1 `16 KiB` BAO chunk group**; `w1024`: ~60–125 KB, ~4–8 chunk groups; optional `w1600`: ~130–260 KB for Wi-Fi/hub upload), hash each with BLAKE3, and store in `iroh-blobs`.
   - Enforce bounded mobile blob LRU cache (`128 MiB` default / `512 MiB` Wi-Fi cap, pinned bucket for authored/saved POIs, evict `1600` → `1024` → `320`).
2. **Embedded Rust Resizer in `nosignalmesh-node` (`rust/openmapzim-iroh/src/media.rs`):**
   - Mount `GET /api/media/{blake3_hex}` on existing `axum = "0.8"` router with query allowlists `w ∈ {160, 320, 640, 1024, 1600}` (no upscale), `fmt ∈ {webp, jpeg, orig}` (reject SVG/XML/HTML/PDF; optional async `avif` feature-gated), `q` snapped to `{65, 75, 82}`, and optional `sig` (constant-time HMAC-SHA256 when `HUB_MEDIA_SIGNING_KEY` is configured).
   - **Crates & License Gate:** Use `image` (with `Limits`), `zune-jpeg`, `fast_image_resize` v6 (SIMD NEON/AVX2), `infer` (pure Rust magic-byte MIME sniff), plus **either** `webpx`/`webp` (`MIT`/`Apache-2.0` + BSD-3 `libwebp`, default recommended for permissive posture) **or** `zenwebp` (`AGPL-3.0-only` / commercial, `#![forbid(unsafe_code)]`, strictly gated on project license decision).
   - Serve directly from `iroh-blobs` (`X-Media-Cache: RENDITION`) when the requested rendition hash already exists; otherwise resize on `tokio::task::spawn_blocking` behind a `Semaphore` (`max(1, num_cpus / 2)`, cap `2` on Raspberry Pi), single-flight coalesce concurrent misses, cache under `BLAKE3(src_hash || w || fmt || q_bucket)` in bounded disk LRU tracked by existing `redb = "4.6"` (high/low watermark sweep `90%` → `80%`, `2 GiB` Pi / `5–10 GiB` VPS), and emit `ETag` / `304`, `Cache-Control: public, max-age=31536000, immutable`, `X-Content-Type-Options: nosniff`.
   - Enforce decompression/pixel-bomb limits (`16 MiB` hub ingest / `8 MiB` P2P photo, `6000×6000`, `24 MP`, `128 MiB` alloc; `96 MiB` on Pi).
3. **Optional Tier 3 (`imgproxy`) & Tier 4 (`.zim`/Addendum Media Packs):**
   - Provide optional Compose profile placing `imgproxy` (`IMGPROXY_MALLOC=jemalloc`, `MALLOC_ARENA_MAX=2`, `IMGPROXY_MAX_SRC_RESOLUTION=16.8`, `IMGPROXY_LOCAL_FILESYSTEM_ROOT`) behind reverse proxy for heavy public hubs or HEIC ingest.
   - Support bundling pre-rendered `w320`/`w1024` WebP blobs + ThumbHash manifests inside curated `.zim` / Addendum media packs imported into `iroh-blobs` + `redb` on install.
4. **Exit Criteria:** `FN-V16`–`FN-V19` pass in both Python F0 and Rust `nosignalmesh-node` integration tests; peak RAM on 2–4 GB Pi profile stays `~250–350 MB` (`~40–80 MB` idle).

---

## 6. Phase F4 — MarineZIM & NoSignalMaps Domain UI + MCP Integration

**Goal:** Deliver ActiveCaptain / NoForeignLand-grade cruising notes and overland/backcountry/ham cards cleanly decoupled from base `.zim` archives and within the viewer bundle ceiling.

### Work Items
1. **Pluggable Domain UI Profile Packs (`nosignal_ui_marine.zim`, `nosignal_ui_*.zim`, `< 2.0 MiB`):**
   - Render Marine Anchorage cards (8/16-sector SVG wind/swell protection rose, bottom holding badges, min/max/typical depth + `MLLW`/`MHW`/`LAT` datum warning, swing room, dinghy dock, shore access), Marina cards (VHF, diesel/gas + observed age, pumpout, shore power, slips, transient rate), Hazard cards (severity pill, TTL staleness badge, *"Field Report — Verify Locally / Non-SOLAS"* banner), trust-tier badges (`Official`, `Curated`, `Community (3rd-Party Key)`, `Personal (Local)`), and ThumbHash instant placeholders with lazy `/api/media/{blake3_hex}` or `iroh-blobs` photo loading.
   - Enforce `openmapzim.ui-profile.v1` sanitization (no external URLs, `@import`, `url(`, `<script>`, touch targets `44–96 px` / `>= 56 px` gloved).
   - Keep base `viewer/dist/` strictly `< 1,500,000` B (current: `1,486,827` B, `13,173` B headroom).
2. **MarineZIM Overlay & MCP Join (`marinezim/docs/community-fieldnotes-integration.md`):**
   - Keep all 11 canonical S-101 layers and both `nosignal_marine_charts_*.zim` and `nosignal_marine_bathy_*.zim` strictly immutable (byte-identical BLAKE3 roots).
   - Join mutable FieldNotes records at query time alongside `marine_ai_index.sqlite` (`features`, `features_rtree`, `docs_fts`, `tide_stations`, `tide_stations_rtree`) and Cruising Companion modules (`coast_pilot.py`, `light_list.py`, `places.py`, `tides_bundle.py`, `navmesh.py`) keyed by `(s101_feature_id / llnr / place_id)` or spatial proximity.
   - Extend `mcp_query.py` responses (`query_nearby_hazards`, `check_bridge_clearances`, `search_marine_docs`, `find_nearest_tide_station`) with separate `fieldnotes_hazards[]`, `fieldnotes_notes[]`, and `fieldnotes_pois[]`/`fieldnotes_reviews[]` keys preserving `trust_tier`, `observed_at`, `is_stale`, `datum_warning`, and `Non-SOLAS` notices—never blending unverified community data into official S-101 geometry rows.
3. **Mobile Companion Capacitor UI (`apps/mobile-companion/`):**
   - Layer drawer toggle per source/trust tier, offline FieldNote composer with explicit opt-in metadata/home-track stripping, photo picker running local EXIF strip + ThumbHash + `w320`/`w1024` WebP generation, and `NoSignalDrop` delta-share button.
4. **Exit Criteria:** Playwright offline E2E confirms `external_requests == []`, `viewer/dist/` `< 1,500,000` B, `nosignal_ui_marine.zim` `< 2.0 MiB`, zero horizontal overflow at `390×844` & `1440×900`, and MarineZIM MCP overlay join verified (`FN-V15`, `FN-V20`).

---

## 7. Phase F5 — Moderation, WoT, Supply-Chain Integration & Field Acceptance Drills

**Goal:** Harden the ecosystem against Sybil spam, vandalism, key compromise, and rollback attacks, and validate end-to-end offline passages on physical hardware.

### Work Items
1. **Subjective Moderation & Web-of-Trust:**
   - Implement `NIP-32` (`kind:1985`) signed curator labels (`verify`, `duplicate_of`, `cleared`, `spam`, `vandalism`, `hide_author`) applied client-side according to subscribed curator pubkeys and `NIP-85` WoT scores.
   - Default UI enables **`Official + Curated` ON** and **unmoderated public relays OFF** (quarantined as `unverified` unless explicitly enabled).
   - Enforce anti-Sybil per-`author_pubkey` + `geohash4` rate limits, `8 KiB` text payload cap, and quorum-based `closed` / hazard-clear gating (single user can never clear `danger`/`critical` hazards).
2. **Supply-Chain Pinned Keys & Signed Delta Catalogs:**
   - Reuse pinned Ed25519 Release Signing public keys (`PolicyConfig.trusted_publisher_keys`, separated from online seeder `node_key.json`) and `redb` `CATALOG_STATE` monotonic `catalog_seq` + `expires_at` anti-rollback checks (`422 UNTRUSTED_PUBLISHER_KEY`, `422 STALE_CATALOG_SEQ`).
   - Launch metadata-only `awesome-nosignalzim` community directory with automated CI validation (schema, open license, HTML/script scan, publisher key format).
3. **Offline Passage & Multi-Month Return Acceptance Drills:**
   - Execute signed Airplane Mode drill checklist defined in [`FIELDNOTES_COMMUNITY_VALIDATION_SPEC.md`](FIELDNOTES_COMMUNITY_VALIDATION_SPEC.md) §3 covering boat-to-boat `NoSignalDrop` delta sync, 180-day simulated reconnection + rebase, EXIF-stripped photo exchange, MarineZIM chart + FieldNotes overlay rendering, and zero `personal_tracks*` leakage.
4. **Exit Criteria:** `FN-V09`–`FN-V14` and `FN-V20` signed off with device models, OS versions, BLAKE3 roots, sync byte counts, and memory/latency measurements.

---

## 8. Concrete File Touchpoints

| Area | New / Modified Paths | Phase |
| :--- | :--- | :---: |
| **Specs & Plans** | `docs/FIELDNOTES_COMMUNITY_{SPEC,PLAN,VALIDATION_SPEC}.md`, `marinezim/docs/community-fieldnotes-integration.md` | F0 |
| **Python Reference & TDD** | `terrazim/fieldnotes/{__init__,schema,crdt_sync,media,security}.py`, `tests/test_fieldnotes_community_tdd.py` | F0 |
| **Open-Data ETLs** | `terrazim/fetch/fieldnotes_*.py`, `terrazim/zim/fieldnotes_pack.py` | F1 |
| **Rust Core & Sidecar** | `rust/openmapzim-iroh/src/fieldnotes/{mod,schema,envelope,store,materialize,sync_iroh,sync_nostr}.rs`, `rust/openmapzim-iroh/src/media.rs`, `uniffi_api.rs`, `sidecar.rs` | F1–F3 |
| **Relay / Bridge Deploy** | `deploy/fieldnotes-relay/`, `deploy/imgproxy/` *(optional profile)* | F2–F3 |
| **Viewer & UI Profiles** | `viewer/src/ui_profiles/marine_field.json`, `nosignal_ui_marine.zim`, `nosignal_ui_*.zim` *(keeping `viewer/dist/` `< 1.5 MiB`)* | F4 |
| **Mobile Companion** | `apps/mobile-companion/src/{fieldnotes_client,media_pipeline}.ts`, native photo EXIF strip hooks | F3–F4 |
| **MarineZIM Integration** | `marinezim/ai/{sqlite_index,mcp_query}.py`, `marinezim/companion/*` *(read-only overlay join)* | F4 |
| **Supply-Chain & Directory** | `trusted_publisher_keys` config, `awesome-nosignalzim` metadata-only repo | F5 |

---

## 9. Risk & License Register

| ID | Risk / Hazard | Severity | Mitigation |
| :--- | :--- | :---: | :--- |
| **R-01** | **`zenwebp` AGPL-3.0-only license posture** vs. permissive MIT/Apache-2.0 crates | **High** | Default to `webpx`/`webp` (MIT/Apache-2.0 + BSD-3 `libwebp`) unless project maintainers explicitly approve AGPL-3.0 or purchase a commercial `zenwebp` license before Phase F3. |
| **R-02** | **`loro` shallow-snapshot cutoff hazard** (`ImportUpdatesThatDependsOnOutdatedVersion`) stranding 6–12 mo offline vessels | **High** | Phase F1 uses zero-Loro-dep append-only event log + per-field LWW. If Phase F2+ enables `loro`, shard by `geohash4`, set lazy `12–24 mo` cutoffs, retain cold hub OpLogs, and implement local-outbox rebase (`FN-V07`). |
| **R-03** | **`viewer/dist/` headroom exhaustion** (`1,486,827` B / **`13,173` B** left under `1,500,000` B) | **High** | Strictly forbid CRDT WASM or heavy media libs inside `viewer/dist/`. Run CRDT/sync/media in Rust/UniFFI and ship domain cards in `nosignal_ui_*.zim` (`< 2.0 MiB`). Automated check in `FN-V15`. |
| **R-04** | **`ODbL 1.0` / `CC-BY-SA` Share-Alike contamination** or proprietary/`CC BY-NC` ingestion | **High** | Enforce build-time license allowlists, structurally separate horizontal packs/tables per OSMF guidelines, mandatory attribution, and hard-block proprietary/`CC BY-NC` DBs to local-only BYO import (`FN-V14`). |
| **R-05** | **Stock `zimdiff` / `zimpatch` `v3.8.0` defects** corrupting BLAKE3 roots or `.zim.idx` slicing | **High** | Formally superseded per [`UPDATE_PIPELINE_SPEC.md`](UPDATE_PIPELINE_SPEC.md). Use Base+Addendum `.zim` (`<= 4` hops), Ed25519 structured deltas, or full immutable replacement. |
| **R-06** | **Future clock-skew LWW hijack** on air-gapped devices or adversarial peers | **Medium** | Clamp `observed_at > local_now + 24h`, flag `clock_skewed`, never let skewed timestamps outrank valid reports, and order by `(trust_tier_rank, author_wot_score, observed_at_clamped, event_id)` (`FN-V10`). |
| **R-07** | **Single-user fake closures / premature hazard clears** (safety risk) | **High** | `danger`/`critical` hazards never delete on a single report; `closed` requires official/curator event or `>= K` distinct WoT-trusted reporters; always show TTL staleness + Non-SOLAS banner (`FN-V04`, `FN-V08`). |
| **R-08** | **Media DoS (pixel bombs, thundering herd), SVG XSS, SSRF, EXIF GPS leaks** | **High** | Magic-byte `infer` sniff, reject SVG/XML/HTML/PDF, `6000×6000` / `24 MP` / `128 MiB` decode caps, `spawn_blocking` semaphore + single-flight coalescing, 64-hex BLAKE3-only keys, dual client+hub pixel re-encode (`FN-V16`, `FN-V19`). |
| **R-09** | **`iroh-docs` linear B-tree multi-D RTTs** on fragmented geospatial diffs | **Medium** | Partition documents by `geohash3`–`geohash4` shard and use `NIP-77` Negentropy / `.poidelta.json.gz` for bulk catch-up sync. |
| **R-10** | **Private GPS track / home-start timestamp leakage** in public reports | **High** | Dedicated private `EndpointId`, hard-block `personal_tracks*`, and explicit opt-in metadata stripping before publishing any FieldNote (`FN-V14`). |
| **R-11** | **Upstream crate path renames racing UniFFI stabilization** | **Low** | Keep new FieldNotes Rust modules in `rust/openmapzim-iroh/` until mobile UniFFI interfaces stabilize and deferred workspace renames execute cleanly. |

---

## 10. Open Governance Decisions

1. **Nostr Event Kind Standardization:** Standardize FieldNotes starter events on existing `NIP-99` (`kind:30402`) / `NIP-52` `#g` + `NIP-32` (`kind:1985`) versus coordinating a dedicated open community map event kind across Nostr mapping clients.
2. **Media Encoder Licensing (`openmapzim-iroh`):** Confirm repository license posture before selecting **`webpx`/`libwebp` (`MIT`/`Apache-2.0` + BSD-3)** (recommended default) versus **`zenwebp` (`AGPL-3.0-only` / commercial)** in Phase F3.
3. **Avalanche Advisory Integration:** Coordinate directly with USFS National Avalanche Center / A3 prior to enabling automated NAC advisories (`24 h` TTL) in official starter packs.
4. **Default Trust & Relay Posture:** Retain **`Official + Curated` ON by default** and **`Unmoderated Public Relays` OFF by default**; finalize default closure & hazard-clear quorum `K` (starting default: `K = 3` distinct WoT-trusted reporters) and exponential recency decay half-lives `exp(-ln(2) * age_days / half_life)` (`30 d` hazards, `180 d` conditions/fuel, `365 d` holding, `730 d` sector shelter/protection).
5. **Optional `loro` Adoption Trigger:** Re-evaluate enabling `--features fieldnotes-loro-wiki` only once real user demand for concurrent rich-text wiki editing justifies the extra Rust dependency and shallow-snapshot lifecycle over Phase F1's zero-Loro revision DAG.
