# NoSignal FieldNotes — Community POI, CRDT Overlay & Zero-Cloud Media Specification

> **Document Status:** Canonical Specification v2.0 (Public-Clean)
> **Supersedes / Extends:** Reconciles and extends [`FIELDNOTES_COMMUNITY_PRD_AND_PLAN.md`](FIELDNOTES_COMMUNITY_PRD_AND_PLAN.md) (`nosignal.fieldnotes.v1`), formally aligning delta transport with [`UPDATE_PIPELINE_SPEC.md`](UPDATE_PIPELINE_SPEC.md), UI customization with [`UI_PROFILES_SPEC.md`](UI_PROFILES_SPEC.md), and off-grid transfer with [`FIELD_MISSION_DROP_SPEC.md`](FIELD_MISSION_DROP_SPEC.md).
> **Schema Versions:** `nosignal.fieldnotes.v2` (backward-compatible reader for `nosignal.fieldnotes.v1`) · `nosignal.fieldnotes-poi.v2` · `nosignal.fieldnotes-media.v1`
> **Target Runtimes:** Native Rust core (`rust/openmapzim-iroh/`, `nosignalmesh-node`, UniFFI `0.33` iOS/Android) · Web Viewer (`viewer/dist/` `< 1,500,000 B`, zero CRDT WASM) · Decoupled UI Profiles (`nosignal_ui_*.zim` `< 2,097,152 B`) · MarineZIM Companion & MCP (`marinezim/docs/community-fieldnotes-integration.md`)

---

## 1. Reconciliation with Existing Repository Specs & Hard Budgets

This specification preserves every non-negotiable platform invariant while resolving drift between the draft FieldNotes PRD and newer canonical specifications.

| Existing Spec / Constraint | Current Verified Baseline | Reconciliation in This Spec |
| :--- | :--- | :--- |
| **`FIELDNOTES_COMMUNITY_PRD_AND_PLAN.md`** (`nosignal.fieldnotes.v1`) | Draft defining `nosignal.fieldnotes.v1`, 4 `CommunitySourceAdapter` connectors, ODbL isolation, and default `Official + Curated` ON / unmoderated relays OFF. | **Preserved & extended to `v2`:** Adds signed event subtypes (`hazard_confirm`, `hazard_clear`, `field_edit`, `vote`, `mod_label`), canonical `event_id` (BLAKE3), rich domain attribute blocks (Anchorage, Marina, Overland/Backcountry, Ham), ThumbHash + BLAKE3 media references, and Hybrid CRDT + event-log merge semantics. Every `v1` record decodes losslessly into `v2` with defaults. |
| **`UPDATE_PIPELINE_SPEC.md`** (3-Mechanism Update Model) | Stock `openzim/zim-tools` `zimdiff`/`zimpatch` `v3.8.0` is **formally superseded** due to five verified defects (`M/layoutaurl` rejection bug, non-deterministic BLAKE3 reconstruction, `TileAliaser` redirect drops, `Hint.COMPRESS=0` stripping, unchecked `tempArray[16]` stack buffer overflow). | **All legacy `.zimdiff`/`zimpatch` references in the draft PRD are retired.** FieldNotes uses Mechanism 2 (Ed25519/Schnorr signed structured records over `iroh-docs`, Nostr `NIP-77`, `NoSignalDrop`, and `.poidelta.json.gz` / `.ndjson.zst` bundles) plus Mechanism 1/3 (quarterly immutable rollup overlays `nosignal_fieldnotes_<source>_<region>_<YYYY-MM>.zim`, optional Base + Addendum chain `<= 4`). |
| **`FIELD_MISSION_DROP_SPEC.md`** (NoSignalDrop) | Zero-regeneration LAN/hotspot/QR transfer over `16 KiB` BAO chunk groups (`BAO_CHUNK_GROUP_BYTES = 16_384`), `share_scope == "manifest_only"`, hard block on `personal_tracks*`. | FieldNotes delta bundles and BLAKE3 media blobs (`320px`/`1024px` WebP) transfer natively over `NoSignalDrop` trailhead/anchorage rallies without wrapping into `.zip` containers. `personal_tracks*` remains unconditionally excluded. |
| **`UI_PROFILES_SPEC.md`** (`openmapzim.ui-profile.v1`) | Declarative JSON/CSS profiles (`< 2.0 MiB` `nosignal_ui_<profile>.zim`), touch targets `44–96 px` (`>= 56 px` gloved), strict URL/CSS injection rejection (`http(s)://`, `//`, `@import`, `url(`, `expression(`, `javascript:`, `<script`, `</style`). | Domain-specific review composers, anchorage wind/swell roses, marina service matrices, and overland camp cards belong in `nosignal_ui_<profile>.zim` packs—never bloated into core `viewer/dist/`. |
| **Measured `viewer/dist/` Bundle Budget** | **`1,486,827 B`** on disk (6 files) — only **`13,173 B` (`~12.9 KiB`) headroom** under the **`1,500,000 B` (`1.5 MB`)** hard ceiling (`viewer/dist-ham/`: `1,271,667 B`). | **Zero CRDT WASM or JS CRDT libraries permitted in `viewer/dist/`.** Even pure-JS Yjs (`~29 KB` gz) exceeds `12.9 KiB`; Automerge (`~580–595 KB` gz) and Loro (`~500–700 KB` gz post-PR `#1391`) are far over budget. All CRDT state, signature verification, media processing, and set reconciliation run **natively in Rust** (`nosignalmesh-node` + UniFFI `0.33`). |
| **Existing `rust/openmapzim-iroh/Cargo.toml`** | Already includes `iroh = "1"`, `iroh-blobs = "0.103"`, `iroh-gossip = "0.101"`, `iroh-docs = "0.101"`, `bao-tree = "0.17"`, `blake3 = "1.8"`, `uniffi = "0.33"`, `ed25519-dalek = "2"`, `axum = "0.8"`, `redb = "4.6"`, `lru = "0.19"`, `parking_lot = "0.12"`, `sha2 = "0.10"`, `base64 = "0.22"`, `hex = "0.4"`, `flate2 = "1"`. | Phase F1 reuses existing dependencies with zero new CRDT crate. Optional Phase F2+ adds native Rust `loro` only inside the Rust crate (never compiled to `viewer/dist/`). |
| **Separate Private Repos / Naming Check** | All FieldNotes specifications live across the NoSignalMaps/TerraZIM and MarineZIM repositories; no external specification bundle is required to implement this contract. | Self-contained contract aligned with `BRAND_ARCHITECTURE.md` (`NoSignalMaps`, `NoSignalMesh`, `NoSignalDrop`). |

---

## 2. Non-Negotiable Invariants

1. **100% Air-Gapped Field Rendering:** Once synced or imported, viewport queries (`< 5 ms` on `100k+` POIs via R-Tree + FTS5), rose rendering, review reading, ThumbHash previews, and offline authoring make zero external network requests (`external_requests == []`).
2. **Immutable Base Maps:** Base terrain, marine chart, bathymetry, imagery, street, boundary, and Ham `.zim` archives are never mutated to hold POIs, reviews, photos, or hazards. Their 32-byte BLAKE3 / `16 KiB` BAO swarm roots remain byte-identical.
3. **Strict License Isolation & Zero Scraping:**
   - Proprietary and `CC BY-NC` databases (ActiveCaptain, Navily, Waterway Guide, Marinas.com, NoForeignLand, Squidd.io, iOverlander, Park4Night, Freecampsites.net, Campendium, The Dyrt, Trailforks, AllTrails, OnX, Gaia GPS, Global Fishing Watch Anchorages) are **strictly excluded from redistribution**. Schemas in Section 5 reflect domain modeling only; user-owned exports remain strictly local-only BYO imports (`trust_tier: "personal"`).
   - Per the OSMF Collective Database & Horizontal Layers Guidelines, `ODbL 1.0` (OpenStreetMap / OpenSeaMap) and `CC-BY-SA` (Wikivoyage / CruisersWiki / SkipperGuide) ship in structurally separate packs/tables with mandatory attribution and never merge into permissive/public-domain core tables.
4. **Private-by-Default Isolation:** Personal GPS tracks (`personal_tracks*`) stay isolated behind a dedicated private `EndpointId` (`private_sync_key.json`) and are hard-blocked from FieldNotes deltas, Mission Manifests, and public HTTP endpoints. Submitting a FieldNote requires explicit opt-in stripping device IDs, private callsigns, camera serials, EXIF GPS tags, and home-start track timestamps.
5. **WebView / CSP & XSS Hygiene:** Community text renders strictly as plain text or a sanitized Markdown subset (no raw HTML, no `<script>`, no event handlers, no `javascript:` / `data:` URIs, no remote `<img src="https://...">` tracking pixels). Media references resolve strictly through content-addressed BLAKE3 hashes or embedded ThumbHashes.
6. **Hazard Safety & Staleness Honesty:** Transient hazards carry mandatory `observed_at` and `ttl_seconds`, display staleness badges once expired, never auto-clear on a single user's report, and display *"Field Report — Verify Locally / Non-SOLAS"*.
7. **Zero Cloud Object-Storage Dependency:** Photo storage, previews, and dynamic resizing require zero GCS, S3, or R2 buckets. Every peer and self-hosted hub operates directly from BLAKE3 content-addressed `iroh-blobs` + bounded LRU caches.

---

## 3. Architectural Decision: Hybrid CRDT + Signed Event Log

### 3.1 Why Native Rust/UniFFI (Zero CRDT WASM in `viewer/dist/`)

The compiled core web viewer (`viewer/dist/`) sits at **`1,486,827 B`**, leaving **`13,173 B`** below the `1,500,000 B` ceiling. Shipping any browser CRDT engine inside `viewer/dist/` violates that budget. Running verification, reconciliation, materialized view computation, and optional CRDT merging inside `rust/openmapzim-iroh` (shared across `nosignalmesh-node` and iOS/Android via `uniffi 0.33`) keeps viewer additions tiny (JSON RPC/IPC deltas + minimal rendering hooks) and ensures identical merge behavior across desktop, mobile, and headless hubs.

### 3.2 CRDT & Sync Engine Comparison Matrix

| Engine / Protocol | Runtime & Bindings | WASM / JS Size | History & Compaction | Multi-Month Offline | Byzantine / Signing | Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Loro v1.x** (`loro-crdt`) | Rust + WASM / `loro-ffi` (UniFFI Swift/Kotlin) / `loro-py` (PyO3) | Pre-PR `#1391`: `~3.0–3.6 MB` raw (`~970 KB–1.5 MB` gz); **PR `#1391`**: `~1.5–1.6 MB` raw (`~500–700 KB` gz est.) | Full DAG (eg-walker + Fugue) + **Shallow Snapshots** (`git --depth 1` equivalent) | Fast local replay, **BUT** shallow cutoff rejects pre-cutoff offline deltas (`ImportUpdatesThatDependsOnOutdatedVersion`) | **None built-in**; unsigned PeerIDs, requires outer signed envelopes & clock-skew guards | **Phase F2+ Optional (Native Rust only)** for geo-sharded rich POI wiki prose |
| **Automerge 2.x / 3.x** + `automerge-repo` | Rust + WASM / JS | `~1.1–1.5 MB` raw (`~580–595 KB` gz; up to `~1.15 MB` gz w/ packaging) | Full DAG (no shallow cut; 3.x cuts runtime RAM significantly) | Good delta sync; unbounded OpLog growth on churny POIs | External research only (*Keyhive* / *Beelay*) | **Not adopted** (no shallow snapshot & still too heavy for viewer) |
| **Yjs** | Pure JS | `~84 KB` min / **`~29 KB` gz** | Aggressive tombstone GC by default (weak audit trail) | Good, minimal rollback history for vandalism | None built-in | **Not adopted** (`29 KB > 12.9 KiB` viewer headroom; weak vandalism audit) |
| **Yrs (`ywasm`)** | Rust + WASM | `~678 KB` raw / **`~214 KB` gz** | Same GC model as Yjs | Good, low history overhead | None built-in | **Not adopted** (over budget; no built-in auth) |
| **`iroh-docs` (Willow / RBSR)** | Rust (**already in `nosignalmesh-node`**) | **`0 B` extra** | LWW per `(author, key)` + RBSR metadata sync + `iroh-blobs` payloads | **Excellent** — stateless divide-and-conquer, zero common-ancestor cutoff | **Ed25519-signed author entries** natively | **Adopted — Primary Offline / P2P Transport** |
| **Nostr `NIP-77` (Negentropy)** | Protocol (JSON/WS) | **`0 B` extra** | Immutable signed events, replaceable / parameterized-replaceable | **Excellent** — `10–100×` lower bandwidth vs full `REQ`; arbitrary offline gap | **Schnorr secp256k1** natively + `NIP-32` labels + `NIP-85` WoT | **Adopted — Primary Open Community Relay Protocol** |
| **`cr-sqlite` (`vlcn.io`)** | SQLite C/WASM ext | N/A | Full CRDT clock tables per row/col | OK, unbounded clock metadata | None | **Avoid** (largely dormant/stagnant since 2024) |
| **PowerSync** | SQLite SDK + central server | N/A | Server-authoritative (Postgres/MySQL/Mongo) | Client↔cloud only | Server auth | **Rejected** (not P2P / violates air-gap requirement) |

### 3.3 Why Pure Loro Fails Open-Mesh Multi-Month Offline POIs (and How Hybrid Fixes All Three)

| Failure Mode of Pure Loro | Concrete Impact in the Field | How the Hybrid Architecture Fixes It |
| :--- | :--- | :--- |
| **1. Shallow snapshot cutoff hazard** | Hubs compact old history via `doc.export({ mode: "shallow-snapshot", frontiers })`. A vessel returning after 6–12 months offline holds a frontier older than the cutoff; importing deltas fails with `ImportUpdatesThatDependsOnOutdatedVersion` and can strand offline edits. | **Event Log (F1 & F2):** Immutable append-only events reconcile via RBSR / Negentropy with **no common-ancestor requirement** — 30, 90, 180, or 365+ days offline merge identically. **Wiki CRDT (F2+):** Sharded per `geohash4` (tiny docs), lazy `12–24 month` shallow cutoffs, cold OpLog archive retained on hubs, and **mandatory pre-cutoff local-outbox rebase** (`exportJsonInIdSpan` / sidecar outbox re-applied onto the latest shallow snapshot). |
| **2. No native Byzantine / auth layer** | Loro PeerIDs are unsigned and wall-clock timestamps are untrusted; any compromised peer or skewed clock can LWW-clobber map keys, hijack `EphemeralStore`, or vandalize POI trees. | Every event carries an **outer cryptographic envelope** (`event_id = BLAKE3(canonical)`, `author_pubkey`, `ed25519` or `schnorr-secp256k1` signature). Materialized views sort conflicts by `(trust_tier_rank, author_wot_score, observed_at_clamped, event_id)`. Untrusted authors are quarantined in `unverified` tier and **never auto-merged** into canonical `LoroDoc` wiki state. |
| **3. OpLog bloat from high-churn reviews/votes/photos** | Storing thousands of reviews, helpfulness votes, check-ins, and image blobs inside a single CRDT DAG grows memory, compaction cost, and sync payloads indefinitely. | Reviews, check-ins, hazards, confirmations, clears, field edits, votes, moderation labels, and media descriptors stay **outside CRDT DAGs** as compact append-only signed events (`<= 8 KiB` text; image bytes strictly out-of-band in `iroh-blobs`). Only rich multi-author POI wiki prose (Phase F2+) enters optional `LoroText` / `LoroMap` shards. |

### 3.4 Phased Hybrid Architecture Diagram

```mermaid
flowchart TB
    subgraph Clients["Offline Devices (Boats / Overland Rigs / Trail Crews)"]
        UI["Viewer / Profile UI\n(nosignal_ui_*.zim, 0 CRDT WASM)"]
        CORE["Native Rust Core\n(openmapzim-iroh / UniFFI 0.33)"]
        DB["Local Store\n(fieldnotes_db.sqlite R-Tree + FTS5\n& redb Event/Media Index)"]
        BLOBS["iroh-blobs Store\n(16 KiB BAO WebP 320/1024 + ThumbHash)"]
    end

    subgraph Transports["Offline-for-Months Sync Transports"]
        IROH["iroh-docs (Willow RBSR)\n/{domain}/{geohash4}/{event_type}/{event_id}"]
        NOSTR["Nostr Relays (NIP-77 Negentropy)\n#g g3-g7 + NIP-32 kind:1985"]
        DROP["NoSignalDrop LAN / Hotspot\n1-to-Many Rally Swarm"]
        SNEAK["USB / SD Sneakernet\n.poidelta.json.gz / .ndjson.zst"]
        STATIC["Static Signed Git / HTTPS\nnosignalmaps://feed?url=...&pubkey=..."]
    end

    subgraph Materializer["Deterministic Materialization"]
        F1["Phase F1 (Zero Loro Dep):\nPer-Field LWW + Recency-Weighted Consensus\n+ Quorum Closure + Revision DAG"]
        F2["Phase F2+ (Optional Native Rust loro):\nGeo-Sharded geohash4 LoroText/LoroMap Wiki\n(Lazy Shallow Snapshot + Outbox Rebase)"]
    end

    UI <--> CORE
    CORE <--> DB
    CORE <--> BLOBS
    CORE <--> IROH & NOSTR & DROP & SNEAK & STATIC
    DB --> F1
    F1 --> UI
    DB -. "Phase F2+ (curated/WoT gated)" .-> F2
    F2 -.-> UI
```

---

## 4. Canonical Event & POI Schemas (`nosignal.fieldnotes.v2`)

### 4.1 Signed Append-Only Event Envelope (`nosignal.fieldnotes.v2`)

Backward-compatible superset of `nosignal.fieldnotes.v1`. Canonical hashing and signing operate over **RFC 8785 / sorted compact UTF-8 JSON** excluding `event_id` and `signature` (with `signature_alg` included inside the signed payload to prevent algorithm confusion).

```json
{
  "schema": "nosignal.fieldnotes.v2",
  "event_id": "<64-hex BLAKE3 over canonical payload>",
  "poi_id": "poi_djq9y_4f18c2a0",
  "parent_ids": [],
  "record_type": "poi | review | condition | hazard | hazard_confirm | hazard_clear | field_edit | trail_report | vote | mod_label",
  "domain": "marine | overland | backcountry | ham | general",
  "category": "anchorage | marina | mooring | boat_ramp | bridge | lock | shoaling | submerged_obstruction | aton_off_station | camp_site | water_source | dump_station | fuel_lpg | trailhead | washout | closure | repeater | emcomm_cache",
  "lat": 24.55512,
  "lon": -81.79754,
  "geohash": "dhv9v2r",
  "title": "Outer Anchorage — Shoaling East of Channel Marker 4",
  "body_md": "Observed 1.6 m at approximately MLLW near east edge; soft mud center holds well in 15 kt NE.",
  "field_patch": {
    "path": "marina.vhf_ch",
    "value": [16, 68]
  },
  "attributes": {
    "rating_1_to_5": 4,
    "vote": null,
    "mod_label": null
  },
  "media": [
    {
      "thumb_hash": "1QcSHQRnh493V4dIh4eXh1h4kJUI",
      "aspect_ratio": 1.333,
      "mime": "image/webp",
      "renditions": {
        "w320": { "blake3": "<64-hex>", "byte_len": 12480 },
        "w1024": { "blake3": "<64-hex>", "byte_len": 89320 },
        "w1600": null
      }
    }
  ],
  "observed_at": "2026-12-20T18:10:00Z",
  "ttl_seconds": 2592000,
  "license": "CC0-1.0",
  "source_feed_id": "nosignal-curated-marine-us",
  "trust_tier": "official | curated | community | personal",
  "author_pubkey": "<64-hex Ed25519 or x-only secp256k1>",
  "signature_alg": "ed25519 | schnorr-secp256k1",
  "signature": "<128-hex>"
}
```

#### `v1` → `v2` Backward-Compatibility Mapping
- When `schema == "nosignal.fieldnotes.v1"`:
  - `event_id` defaults to `BLAKE3(canonical_bytes)` if absent (preserving `id` as `legacy_id` / `poi_id`).
  - `parent_ids` defaults to `[]`, `media` defaults to `[]`, `field_patch` defaults to `null`.
  - All `v1` `record_type` values (`poi`, `review`, `condition`, `hazard`, `trail_report`) remain valid in `v2`.
- **Payload Size Cap:** Maximum `8,192 B` (`8 KiB`) UTF-8 serialized JSON per event (excluding out-of-band media blobs referenced by BLAKE3 hash).

### 4.2 Domain Attribute Blocks (Prior Art: NoForeignLand, ActiveCaptain, Waterway Guide, Navily, iOverlander v2, StreetComplete)

Each domain attribute object is normalized into the canonical materialized POI record (`poi_wiki`) via **per-field atomic updates** (StreetComplete-style single-field edits — never whole-POI overwrites).

#### A. Marine Anchorage (`attributes.anchorage`)
```json
{
  "protection_wind_16": [3, 3, 2, 1, 0, 0, 0, 0, 0, 1, 2, 2, 3, 3, 3, 3],
  "protection_swell_16": [3, 2, 1, 0, 0, 0, 0, 0, 0, 0, 1, 2, 2, 3, 3, 3],
  "bottom_holding": {
    "sand": 0.9,
    "mud": 0.7,
    "clay": null,
    "gravel": null,
    "rock": 0.1,
    "coral": 0.0,
    "weed": 0.3
  },
  "depth_m": {
    "min": 2.4,
    "max": 4.8,
    "typical": 3.5,
    "datum": "MLLW"
  },
  "swing_room_m": 120,
  "mooring_balls": { "available": true, "count": 12, "reservable": false },
  "dinghy_dock": "public_fixed | floating | beach_landing | none | unknown",
  "shore_access": "easy | moderate | difficult | private_restricted | unknown",
  "wind_quirks": "Catabatic gusts off north bluff at dusk; wrap-around swell in >18 kt S."
}
```
- **Sector rose convention:** 16 sectors × `22.5°`, index `0` = North (`0°`), clockwise (`4` = East, `8` = South, `12` = West); value `0` (exposed) to `3` (well sheltered). Clients may collapse to an 8-sector view by taking `min(s[2i], s[2i+1])` (conservative shelter).
- **Bottom holding ratings:** `0.0` (poor/untenable) to `1.0` (excellent), aggregated via recency-weighted consensus alongside sample count and date range.
- **Depth datum:** Must explicitly record `"MLLW" | "LAT" | "MLW" | "UNKNOWN"`. Values marked `"UNKNOWN"` emit a prominent datum-uncertainty badge in UI and AI queries.

#### B. Marine Marina (`attributes.marina`)
```json
{
  "vhf_ch": [16, 68],
  "fuel": {
    "diesel": true,
    "gas": true,
    "octane": 89,
    "price_usd_per_gal": 4.85,
    "price_observed_at": "2026-12-12T15:00:00Z"
  },
  "water": true,
  "pumpout": true,
  "shore_power": { "15A": false, "30A": true, "50A": true, "230V_euro": false },
  "slips": 85,
  "max_draft_m": 3.2,
  "max_loa_m": 24.0,
  "transient_rate_usd_per_ft": 3.50
}
```

#### C. Hazards (`record_type: "hazard"`, Append-Only Safety Records)
```json
{
  "hazard_type": "shoaling | submerged_obstruction | aton_off_station | bridge_clearance | lock_outage | trail_washout | wildfire_closure | avalanche_advisory | downed_powerline | road_impassable",
  "severity": "info | caution | danger | critical",
  "clearance_m": null,
  "datum": "MLLW | MHW | AGL | UNKNOWN",
  "verified_status": "unverified | community_confirmed | official | cleared",
  "non_solas_notice": "Field Report — Verify Locally / Non-SOLAS"
}
```
- **Recommended Default TTLs:** `aton_off_station` / `avalanche_advisory`: `24h–7d`; `shoaling` / `wildfire_closure` / `lock_outage`: `14d–30d`; `submerged_obstruction` / `trail_washout`: `30d–90d` (refreshable via `hazard_confirm`).
- **Safety Rule:** Hazards with `severity ∈ {"danger", "critical"}` **never auto-delete** on a single user's `hazard_clear` event. Transition to `cleared` requires either: (a) `>= 1` `official` / LNM / moderator-signed event, or (b) `>= K` (default `K = 3`) distinct WoT-trusted `hazard_clear` reporters with `observed_at` newer than the last `hazard_confirm`. Once `now > observed_at + ttl_seconds`, the record stays visible with a clear **`STALE`** badge rather than vanishing silently.

#### D. Overland, Backcountry & Ham/EmComm Parity
- **Overland / Backcountry (`attributes.overland`):** `surface` (`paved | gravel | dirt | sand | rock | snow`), `max_rig_len_m`, `clearance_high_required`, `water_potable` (`bool | "filter" | "seasonal"`), `dump_station`, `fuel_lpg`, `cell_signal` (`{carrier_band: 0..4}`), `fee_type` (`free | permit | fee | dispersed`), `seasonal_window` (ISO month range).
- **Ham / EmComm (`attributes.ham`):** `frequency_mhz`, `offset_mhz`, `tone_hz`, `mode` (`FM | DMR | P25 | Winlink | Meshtastic | MeshCore | APRS`), `operational_status` (`on_air | reduced_power | off_air | unverified`), `last_heard_at`, `backup_power`. *(Note: Community status reports never redistribute restricted third-party repeater/ID directories.)*

### 4.3 Local Materialized SQLite Schema (`fieldnotes_db.sqlite`)

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS events (
  event_id TEXT PRIMARY KEY,          -- 64-hex BLAKE3
  poi_id TEXT NOT NULL,
  record_type TEXT NOT NULL,
  domain TEXT NOT NULL,
  category TEXT NOT NULL,
  geohash TEXT NOT NULL,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  observed_at_ms INTEGER NOT NULL,    -- clamped to <= ingested_at_ms + 86_400_000
  clock_skewed INTEGER NOT NULL DEFAULT 0,
  ingested_at_ms INTEGER NOT NULL,
  ttl_seconds INTEGER,
  trust_tier TEXT NOT NULL,
  author_pubkey TEXT NOT NULL,
  signature_alg TEXT NOT NULL,
  source_feed_id TEXT NOT NULL,
  license TEXT NOT NULL,
  payload_json TEXT NOT NULL          -- <= 8192 B canonical JSON
);
CREATE INDEX IF NOT EXISTS idx_events_poi ON events(poi_id, observed_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_events_geohash4 ON events(substr(geohash, 1, 4), record_type);
CREATE INDEX IF NOT EXISTS idx_events_author ON events(author_pubkey, ingested_at_ms DESC);

CREATE TABLE IF NOT EXISTS pois_materialized (
  poi_id TEXT PRIMARY KEY,
  domain TEXT NOT NULL,
  category TEXT NOT NULL,
  title TEXT NOT NULL,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  geohash TEXT NOT NULL,
  status TEXT NOT NULL,               -- active | seasonal | closed_pending_confirm | closed
  trust_tier TEXT NOT NULL,
  license_class TEXT NOT NULL,        -- permissive | odbl | cc_by_sa | personal
  consensus_json TEXT NOT NULL,       -- rose, holding, depth, counts, staleness
  wiki_json TEXT NOT NULL,            -- per-field LWW or Loro snapshot projection
  updated_at_ms INTEGER NOT NULL,
  body_text TEXT NOT NULL             -- sanitized plain text for FTS5
);

CREATE VIRTUAL TABLE IF NOT EXISTS pois_rtree USING rtree(
  rowid, min_lon, max_lon, min_lat, max_lat
);

CREATE VIRTUAL TABLE IF NOT EXISTS pois_fts USING fts5(
  title, category, domain, body_text,
  content='pois_materialized', content_rowid='rowid'
);
```

- **License Isolation Guarantee:** `permissive` (PD / CC0 / CDLA-Permissive-2.0), `odbl` (OSM / OpenSeaMap), `cc_by_sa` (Wikivoyage / CruisersWiki), and `personal` (local BYO imports) reside in **separate database files** (`fieldnotes_{core,osm,wiki,personal}.sqlite`) at build/pack time and are unified **only at read time** inside the viewer memory layer with explicit source/license badges.

---

## 5. Conflict Resolution, Recency Consensus & Multi-Month Offline Sync

### 5.1 Deterministic Merge Rules (Strong Eventual Consistency — 30/90/180+ Days Offline)

| Data Kind | Merge Strategy | Exact Tie-Break / Ordering Rule |
| :--- | :--- | :--- |
| **Scalar Wiki Fields** (`name`, `vhf_ch`, `slips`, `max_draft_m`, `surface`, `max_rig_len_m`) | **StreetComplete-style per-field LWW** (never full-POI overwrite) | `(trust_tier_rank DESC, author_wot_score DESC, observed_at_clamped DESC, event_id ASC)` where `trust_tier_rank`: `official=4`, `curated=3`, `community=2`, `unverified=1` (`personal` overlays only for owning user). |
| **Anchorage Wind/Swell Rose & Bottom Holding** | **Recency-weighted consensus** (never LWW overwrite) | Weight `w_i = exp(-ln(2) * age_days / half_life) * author_wot_weight` (`half_life = 365 d` holding, `730 d` sector shelter/protection). Emit weighted mean, sample count `n`, oldest/newest `observed_at`, and variance flag when `stddev > 0.35`. |
| **Depth, Fuel Price, Repeaters** | **Latest per-datum** | Retain latest observation per `datum` (`MLLW`, `LAT`, `UNKNOWN`); always render `"observed X months ago"`. |
| **POI Closure (`status = "closed"`)** | **Quorum-gated state machine** | Single untrusted report moves status only to `closed_pending_confirm` (blocking competitor/vandalism "marked closed" attacks seen in early iOverlander). Transition to `closed` requires `>= 1` `official`/`curated` event or `>= K` (`K=3`) distinct WoT-trusted reporters. |
| **Hazards (`record_type = "hazard"`)** | **Append-only + Quorum clear + TTL badge** | Never overwritten or silently deleted; `cleared` requires `official`/moderator event or `>= K` (`K=3`) independent WoT-trusted `hazard_clear` events newer than latest `hazard_confirm`. |
| **Reviews & Helpfulness Ranking** | **Immutable log + Local score** | `score = exp(-ln(2) * age_days / half_life) * (1 + ln(1 + weighted_helpful_votes)) * author_wot_weight`, where `half_life`: `30 d` hazards, `180 d` conditions/fuel/water, `365 d` holding, `730 d` sector shelter/protection. |
| **Rich Narrative Wiki Prose** | **Phase F1:** Revision DAG (latest trusted wins, all parent revisions preserved) · **Phase F2+:** Geo-sharded native Rust `LoroText` (`geohash4` shard) | Only `official`/`curated`/WoT-approved revisions enter canonical `LoroDoc`; untrusted proposals remain in the append-only event log. |

### 5.2 Phase F2+ Optional Loro Shallow Snapshot & Pre-Cutoff Rebase Protocol

When Phase F2+ enables geo-sharded native Rust `loro` for collaborative POI wiki descriptions:
1. **Shard granularity:** One `LoroDoc` per `geohash4` (`~39 km × 19.5 km` at equator) keeps OpLogs tiny and bounds blast radius.
2. **Version sync:** Peers exchange `VersionVector` (`{peerId: maxCounter}`) and export deltas via `doc.export({ mode: "update", from: remoteVV })`.
3. **Lazy shallow compaction:** Hubs retain cold full OpLogs on disk/NAS while serving shallow snapshots with a **lazy 12–24 month cutoff** (`doc.export({ mode: "shallow-snapshot", frontiers })`). Clients inspect `isShallow()`, `shallowSinceFrontiers()`, and `shallowSinceVV()` before importing.
4. **Pre-cutoff offline rebase guard:** Every local edit made while offline is simultaneously written to a durable **local-outbox sidecar** (`redb` table `LORO_OUTBOX`). If importing remote deltas returns **`ImportUpdatesThatDependsOnOutdatedVersion`** (device offline longer than the hub's shallow cutoff):
   - Fetch the hub's current shallow snapshot into a staging `LoroDoc`.
   - Extract unsynced local operations from `LORO_OUTBOX` (via `exportJsonInIdSpan` / recorded patch ops).
   - **Rebase** those local ops onto the staging snapshot as new causal ops (marking `rebased_from_cutoff: true` for moderator review if conflicting with newer text), verify integrity, then swap atomically. **Zero cruiser edits are silently dropped.**

### 5.3 Offline-for-Months Sync Transports

| Transport | Mechanism / Keying | Bandwidth / Offline Profile | Typical Use Case |
| :--- | :--- | :--- | :--- |
| **`iroh-docs` (Willow RBSR)** *(Primary P2P, existing crate)* | Key path: `/{domain}/{geohash4}/{event_type}/{event_id}` (Ed25519 author entries; blobs fetched separately via `iroh-blobs`) | Stateless divide-and-conquer set reconciliation; handles arbitrary 6–12+ mo gaps | Always-on boat hubs, Starlink reconnect windows, mesh repeaters |
| **Nostr `NIP-77` (Negentropy)** *(Primary Open Relay)* | `#g` multi-precision geohash tags (`g3`–`g7`), `t` category tags, `NIP-32` (`kind:1985`) mod labels, `NIP-85` WoT | `10–100×` lower bytes than full `REQ`; lightweight `strfry` / `nostr-rs-relay` (`~15–30 MiB` RAM) | Regional cruising clubs, overland networks, open relay interop |
| **`NoSignalDrop` LAN / Hotspot Rally** | Existing `nosignalmesh-node` ephemeral hotspot / mDNS + `16 KiB` BAO range-pull + LAN Rarest-First | Zero internet; syncs events **and** `320px`/`1024px` WebP blobs directly | Anchorage sundowners, trailhead rallies, rally basecamps |
| **USB / SD Sneakernet Bundles** | `.poidelta.json.gz` or `.ndjson.zst` (canonical sorted, `mtime=0`, Ed25519-signed + BLAKE3 root) | Air-gapped sneakernet; idempotent import deduplicated by `event_id` | Offshore passagemakers, remote SAR caches, vessel-to-vessel SD swap |
| **Static Signed Git / HTTPS Feeds** | `feed.json` manifest + `deltas/<YYYY-MM-DD>/<geohash3>.ndjson.zst`; QR `nosignalmaps://feed?url=...&pubkey=...` | Zero-backend club hosting (Forgejo / GitHub Pages / static HTTP) | DIY 4x4 clubs, sailing associations, trail stewardship crews |

---

## 6. Security, Anti-Sybil & Moderation Model

1. **Default Trust Posture:** Fresh installs enable **`Official + Curated`** feeds ON by default; **`Unmoderated Public Relays`** and anonymous peer submissions are **OFF / quarantined (`unverified`)** by default.
2. **Cryptographic Op-Envelope Verification:** Every ingested event (from any transport) must pass `BLAKE3(canonical) == event_id` and `ed25519` / `schnorr-secp256k1` signature verification. Tampered or malformed envelopes are rejected immediately before touching SQLite or `LoroDoc`.
3. **Future Clock-Skew Clamp & Replay Guard:**
   - Events with `observed_at > local_now + 24h` are **clamped** (`effective_observed_at = local_now + 24h`, flagged `clock_skewed = 1`) so future-dated clocks cannot hijack LWW registers or prevent staleness decay, without silently dropping slightly drifted legitimate air-gapped boats.
   - Replay of stale signed catalogs/manifests is blocked via `redb` `CATALOG_STATE` monotonic `catalog_seq` and `expires_at` (`HTTP 422 STALE_CATALOG_SEQ` / `EXPIRED_CATALOG` / `UNTRUSTED_PUBLISHER_KEY`).
   - Duplicate `event_id` delivery is an idempotent no-op.
4. **Subjective Moderation via Signed Labels (`NIP-32` `kind:1985`):** Curators never mutate or delete other authors' signed events. They emit signed label events (`verify`, `duplicate_of`, `cleared`, `spam`, `vandalism`, `hide_author`). Clients apply labels locally according to their subscribed curator pubkeys / `NIP-85` Web-of-Trust graph. Rolling back vandalism is publishing a superseding `mod_label`.
5. **Anti-Sybil & Anti-Flood Limits:**
   - Per-`(author_pubkey, geohash4)` rolling ingest quotas (default e.g. `20 events/hr` / `100 events/day` for untrusted keys; relaxed for `official`/`curated`).
   - Event JSON strictly capped at **`8 KiB`**.
   - Untrusted/non-WoT keys do not count toward `hazard_confirm`, `hazard_clear`, `closed` quorum, or `helpful` vote weights.
6. **Strict XSS / Markdown / CSP Sanitizer:**
   - `body_md` allows only a safe subset (`p`, `strong`, `em`, `ul/ol/li`, `code`, `blockquote`). Strips raw HTML, `<script>`, `<iframe>`, `<svg>`, inline `on*` attributes, CSS `url()`/`@import`, `javascript:`/`data:` URIs, and remote `http(s)://` image tags.
   - External links render as inert plain text (never auto-fetched).

---

## 7. Zero-GCS / Zero-R2 Photo Pipeline & On-the-Fly Media Resizer

### 7.1 Tiered Content-Addressed Media Architecture

| Tier | Where It Runs | Role |
| :--- | :--- | :--- |
| **Tier 1 — Mandatory Offline-First P2P** | Authoring device (iOS / Android / CLI) | Strip EXIF/GPS/XMP/IPTC/MakerNote/serials after baking D4 orientation; compute **ThumbHash**; pre-encode **`320px` WebP** (thumb) and **`1024px` WebP** (detail) + optional **`1600px` WebP**; hash each with **BLAKE3** into `iroh-blobs`. Guarantees zero-server boat-to-boat / trailhead rendering. |
| **Tier 2 — Embedded Rust Hub Resizer** | `nosignalmesh-node` (`axum = "0.8"`) | Reads directly from local `iroh-blobs` + `redb` index; serves pre-generated renditions with zero transcode when present, otherwise resizes from the highest local rendition into a bounded disk LRU cache (`2–10 GiB`). **Zero GCS/S3/R2.** |
| **Tier 3 — Optional `imgproxy` Sidecar** | High-traffic public hubs | Go + `libvips` (`IMGPROXY_MALLOC=jemalloc`, `MALLOC_ARENA_MAX=2`, `IMGPROXY_MAX_SRC_RESOLUTION=16.8`, `512 MB–1 GB` limit) reading `IMGPROXY_LOCAL_FILESYSTEM_ROOT` or loopback HTTP gateway. |
| **Tier 4 — Curated Starter `.zim` Packs** | Build pipeline | Optional pre-rendered `320px`/`1024px` WebP blobs + ThumbHash manifest packed in `.zim` or addendum overlays; imported into local `iroh-blobs` + `redb` on install. |

### 7.2 Client-Side Pipeline & `16 KiB` BAO Alignment

1. **Orientation Bake-In & Metadata Strip:** Parse EXIF `Tag::Orientation` (D4 `1–8`), rotate/flip raw pixels (`apply_orientation`), convert to sRGB, and **re-encode pixels without copying APP1/EXIF/GPS/XMP/IPTC/MakerNote segments** (neutralizing both privacy leaks and polyglot payloads).
2. **Inline Preview (`ThumbHash` vs `BlurHash`):** Use **`ThumbHash`** (`~21–25 B` binary, `~28–34 chars` / **`<= 48 B`** base64) rather than BlurHash because ThumbHash natively encodes **aspect ratio + alpha + higher-res LPQA luminance** without extra CRDT fields. Embedded directly in `media[].thumb_hash` for instant offline previews before any blob fetch.
3. **Target Rendition Budgets (sRGB, WebP lossy `q75` default):**

| Width Bucket | Typical Size (WebP `q75`) | Role | `iroh-blobs` `16 KiB` BAO Groups |
| :--- | :--- | :--- | :--- |
| `160px` (`q72`) | `~4–7 KB` | Avatar / map pin | `1` group |
| **`320px`** *(P2P pre-gen)* | **`~8–16 KB`** | Card thumbnail | **`1` group** (single-round verified fetch!) |
| `640px` | `~24–48 KB` | Mobile feed | `2–3` groups |
| **`1024px`** *(P2P pre-gen)* | **`~60–125 KB`** | Detail view | **`4–8` groups** |
| `1600px` *(optional)* | `~130–260 KB` | Hub / hero zoom | `9–17` groups |

*(AVIF via `ravif` is deferred to offline/hub-only opt-in due to high CPU/RAM cost on mobile batteries and Raspberry Pi live requests.)*

4. **Mobile LRU Cache Policy:** Always pin ThumbHashes inside SQLite; bound disk blobs (`128 MiB` default / `512 MiB` Wi-Fi cap, separate pin bucket for user's authored & saved POIs). Eviction order: `1600px` → `1024px` → `320px`.

### 7.3 Embedded Rust Resizer Crate Matrix & Licensing Note

| Option | Crates | License | Notes |
| :--- | :--- | :--- | :--- |
| **(a1) Recommended Permissive Default** | `image` (with `Limits`) + `zune-jpeg` + `fast_image_resize` v6 (SIMD AVX2/SSE4.1/NEON/WASM128) + `webpx` / `webp` (`libwebp`) | **MIT / Apache-2.0** (+ BSD-3 `libwebp`) | Requires C compiler (`cc`); `openmapzim-iroh` already links C (`ring`) and builds `cdylib`/`staticlib`. Low RAM (`~40–80 MB` idle, `~250–350 MB` peak on Pi 4/5 w/ `semaphore=2`). |
| **(a2) Pure Safe Rust WebP Alternative** | `image` + `zune-jpeg` + `fast_image_resize` v6 + **`zenwebp`** | **AGPL-3.0-only** *(or commercial)* | `#![forbid(unsafe_code)]`; `6–35%` faster and `0.3–2.6%` smaller than `libwebp`. **Licensing gate:** confirm repository license posture before adopting `zenwebp`; do NOT silently introduce AGPL-3.0 into permissive builds. |
| **(a3) `image-webp` only** | `image-webp` | MIT / Apache-2.0 | Upstream encode is **lossless-only** (unsuitable for bloated field photos). |

*(Supporting pure-Rust permissive crates: `kamadak-exif` / `img-parts` for orientation & stripping, `thumbhash` / `fast_thumbhash` for placeholders, `infer` (MIT) for magic-byte MIME sniffing.)*

### 7.4 HTTP API Contract (`nosignalmesh-node` Axum)

```http
GET /api/media/{blake3_hex}?w=<160|320|640|1024|1600>&fmt=<webp|jpeg|orig>&q=<60..85>&sig=<optional_hmac>
```

- **Query Allowlists:**
  - `blake3_hex`: strictly 64 lowercase hex characters (`[0-9a-f]{64}`); zero URLs, zero filesystem paths.
  - `w`: exact set `{160, 320, 640, 1024, 1600}` (default `1024`; **never upscale** beyond source width — return smallest bucket `<= src_width`).
  - `fmt`: exact set `{webp, jpeg, orig}` (default `webp`). Reject SVG, XML, HTML, PDF on render path.
  - `q`: integer `60..=85` (default `75`), **snapped to buckets `{65, 75, 82}`** (max `15` cache variants per blob).
  - `sig`: `base64url_nopad(HMAC-SHA256(key_bin, salt_bin || canonical_path_and_sorted_query))`, constant-time compare. Required only when `HUB_MEDIA_SIGNING_KEY` is configured.
- **Response Headers (`200 OK`):**
  - `Content-Type`: `image/webp` | `image/jpeg` | sniffed original raster MIME
  - `ETag`: `"{blake3_hex}-w{w}-{fmt}-q{q_bucket}"` (honors `If-None-Match` → `304 Not Modified`)
  - `Cache-Control`: `public, max-age=31536000, immutable` (or `private` on auth-gated hubs)
  - `X-Content-Type-Options: nosniff`
  - `Content-Disposition: inline`
  - `X-Media-Cache`: `RENDITION | HIT | MISS`
- **Status Codes:** `400` invalid hex/allowlist · `403` missing/invalid HMAC · `404` blob missing · `413`/`422` bomb/unsupported MIME · `429`/`503` resize semaphore saturated (with `Retry-After`).
- **Derivative Cache & Single-Flight:** Key = `BLAKE3(src_hash || w || fmt || q_bucket)`, indexed in `redb` (`key -> path, size, last_access_ts`), swept `90% → 80%` high-watermark LRU. Coalesce concurrent identical misses in memory (`tokio::sync::watch` / `broadcast`) to prevent thundering herds.

### 7.5 Media Security & Bomb Caps

1. **Magic-Byte Sniffing:** Sniff with `infer` (JPEG `FF D8 FF`, PNG, WebP `RIFF..WEBP`, AVIF/HEIC `ftyp`); never trust extensions or `Content-Type`. Reject mismatches and SVG/XML/HTML/PDF.
2. **Decompression / Pixel-Bomb Limits:**
   - Compressed input cap: `8 MiB` (P2P photo) / `16 MiB` (hub ingest).
   - Header-first decode caps (`image::Limits`): `max_image_width = 6000`, `max_image_height = 6000`, `max_pixels = 24_000_000` (24 MP), `max_alloc = 128 MiB` (`96 MiB` on Pi). Reject animated images (or frame-0 only).
   - Run decode/resize on `tokio::task::spawn_blocking` behind a `Semaphore` (`max(1, num_cpus / 2)`, cap `2` on Pi) with bounded queue timeout.
3. **No SSRF / No Path Traversal:** Path parameter is strictly a 64-char hex BLAKE3 digest resolved exclusively against `iroh-blobs` / `redb`.
4. **Defense-in-Depth Metadata Strip:** Strip EXIF/GPS/XMP/IPTC on **both** client upload and hub re-encode.

---

## 8. Phased Implementation Plan

| Phase | Scope | Key Deliverables |
| :--- | :--- | :--- |
| **Phase F0 — Canonical Contracts, Reference Engine & TDD Suite** | Schemas, signing, hygiene | `terrazim/fieldnotes/{schema,crdt_sync,media,security}.py` + `tests/test_fieldnotes_community_tdd.py` covering `FN-V01`..`FN-V20`; `nosignal.fieldnotes.v2` (`v1` compat), RFC 8032 Ed25519, clock-skew clamp, sanitizer, license isolation, media EXIF-strip/ThumbHash/resizer contract. |
| **Phase F1 — Core Hybrid Engine & Geo-Sharded Storage** | Native Rust/UniFFI store | Rust `nosignalmesh-node` / `uniffi 0.33` + SQLite (`fieldnotes_{core,osm,wiki,personal}.sqlite` R-Tree + FTS5 `< 5 ms`) + `redb`; zero-Loro-dep materialized StreetComplete per-field LWW, recency-weighted rose/holding consensus, hazard quorum clear + TTL badges; optional geo-sharded native Rust `loro` (`geohash4`) behind Cargo feature flag. **Zero CRDT WASM in `viewer/dist/`.** |
| **Phase F2 — Multi-Month Sync Transports** | Air-gap & relay reconciliation | `iroh-docs` (Willow RBSR), Nostr `NIP-77` Negentropy (`#g` `g3–g7`) + `strfry`/`nostr-rs-relay`, `NoSignalDrop` LAN/hotspot rally sync, `.poidelta.json.gz`/`.ndjson.zst` sneakernet USB/SD bundles, static signed Git/HTTPS feeds (`nosignalmaps://feed?...`), Loro shallow-snapshot compaction & local-outbox rebase guard. |
| **Phase F3 — Zero-GCS/R2 Media & On-the-Fly Resizer** | Offline P2P + hub media | Client EXIF/GPS strip + ThumbHash (`<= 48 B` b64) + pre-gen `320px`/`1024px` WebP BLAKE3 blobs (`16 KiB` BAO); embedded Rust `GET /api/media/{blake3_hex}` resizer (`fast_image_resize` v6 + `webpx`/`libwebp` or license-approved `zenwebp` + `infer` + HMAC + `redb` LRU); optional `imgproxy` sidecar & `.zim`/addendum packs. |
| **Phase F4 — MarineZIM & NoSignalMaps UI Integration** | Domain cards & MCP composition | `nosignal_ui_marine.zim` / `nosignal_ui_*.zim` (`< 2.0 MiB`) anchorage/marina/overland cards keeping `viewer/dist/` `< 1.5 MiB`; MarineZIM 11-layer/Companion/`marine_ai_index.sqlite`/MCP read-only overlay (see `marinezim/docs/community-fieldnotes-integration.md`); mobile companion UI. |
| **Phase F5 — Moderation, WoT, Supply-Chain & Field Drills** | Hardening & acceptance | `NIP-32` (`kind:1985`) curator labels, `NIP-85` WoT, pinned offline Ed25519 publisher keys + `redb` `CATALOG_STATE` anti-rollback, multi-month return & Airplane Mode offline passage field drills (`FN-V20`). |

---

## 9. Verification Gates (`FN-V01` .. `FN-V20`)

| Gate ID | Title | Pass Criterion |
| :--- | :--- | :--- |
| **`FN-V01`** | Canonical `v2`/`v1` schema round-trip | All `v2` record types and legacy `v1` fixtures round-trip identically; canonical BLAKE3 `event_id` matches across Python/Rust. |
| **`FN-V02`** | Marine Anchorage schema | 8/16-sector wind/swell rose (`0–3`), bottom holding enums, min/max/typical depth + explicit `datum` (`MLLW`/`LAT`/`UNKNOWN`), swing room, mooring balls, dinghy dock, shore access validate cleanly. |
| **`FN-V03`** | Marina & Overland/Ham POI schema | Marina (VHF, diesel/gas, water, pumpout, shore power, slips, transient rate), Overland (surface, rig len, potable water, dump, LPG, cell, fee), and Ham/EmComm fields validate cleanly. |
| **`FN-V04`** | Hazard safety, TTL staleness, Non-SOLAS & no-single-user-clear | `danger`/`critical` hazards never clear on 1 untrusted/single user clear; expired `ttl_seconds` renders `STALE` badge; mandatory Non-SOLAS notice present. |
| **`FN-V05`** | Hybrid per-field LWW & multi-month (30/90/180d) SEC merge | Disjoint concurrent edits at +30d, +90d, and +180d converge identically regardless of delivery order; zero full-POI overwrites. |
| **`FN-V06`** | Geo-sharded VV/delta export-import & pairwise sneakernet sync | `geohash4` deltas exchange cleanly via `iroh-docs`, `.poidelta.json.gz`/`.ndjson.zst`, and pairwise `NoSignalDrop` with idempotent deduplication. |
| **`FN-V07`** | Shallow snapshot compaction & pre-cutoff offline rebase guard | Phase F2+ Loro/snapshot test forces `OUTDATED_SNAPSHOT_BASE` / `ImportUpdatesThatDependsOnOutdatedVersion`, triggers local-outbox rebase onto shallow snapshot, and preserves 100% of offline edits. |
| **`FN-V08`** | Recency-weighted consensus & closure quorum | Exponential-decay consensus computes deterministic rose/holding scores; single untrusted closure produces `closed_pending_confirm`, requiring official or `K=3` WoT reporters for `closed`. |
| **`FN-V09`** | Ed25519 op-envelope signing/verification & tamper reject | 1-bit mutation in any signed field or mismatched `event_id`/`signature` fails closed on ingest. |
| **`FN-V10`** | Future clock-skew clamp (`>24h`) & replay guard | `observed_at > now + 24h` clamps & sets `clock_skewed = 1` (cannot hijack LWW); stale `catalog_seq` and expired manifests fail with `422`; duplicate `event_id` is idempotent. |
| **`FN-V11`** | `NIP-32` mod labels & WoT/trust-tier isolation | Default view shows `official + curated` only; unmoderated public relays stay OFF by default; signed `NIP-32` `kind:1985` labels hide/restore spam without mutating source events. |
| **`FN-V12`** | Anti-Sybil rate limits & `8 KiB` payload cap | Per-`(author_pubkey, geohash4)` burst exceeds cap and throttles; events `> 8,192 B` are rejected; non-WoT keys carry zero quorum/vote weight. |
| **`FN-V13`** | Strict XSS/Markdown/CSP sanitizer | Payloads with `<script>`, `<iframe>`, `<svg>`, `onerror=`, `javascript:`, `@import`, `url(`, and remote `<img src="https://...">` are stripped/rejected; `external_requests == []`. |
| **`FN-V14`** | License isolation, zero-scraping & `personal_tracks*` exclusion | `permissive`, `odbl`, `cc_by_sa`, and `personal` live in separate files; proprietary/NC source IDs fail build gate; `personal_tracks*` hard-blocked from manifests and `/api/media`. |
| **`FN-V15`** | Immutable base maps & `<1.5 MiB` `viewer/dist/` budget | Base `.zim` BLAKE3 roots unchanged; `viewer/dist/` remains `< 1,500,000 B` with zero CRDT WASM artifacts. |
| **`FN-V16`** | Client-side media EXIF/GPS strip & ThumbHash (`<=48 B`) | Orientation baked into pixels; EXIF/GPS/XMP/IPTC/MakerNote bytes absent post-encode; base64 ThumbHash `<= 48 B` and decodes valid preview + aspect ratio. |
| **`FN-V17`** | BLAKE3 content-addressed blob store, P2P `320`/`1024` renditions & mobile LRU | `320px` fits in 1 `16 KiB` BAO chunk group (single-round verify); `1024px` verifies cleanly; mobile LRU evicts `1600 -> 1024 -> 320` respecting pinned authored POIs. |
| **`FN-V18`** | Zero-GCS/R2 `/api/media/{blake3}` HTTP contract | Allowlists (`w`, `fmt`, `q` bucket snap), `ETag`/`304`, `Cache-Control: immutable`, `X-Content-Type-Options: nosniff`, `X-Media-Cache`, optional HMAC (`403` on bad sig), `redb` LRU `90%->80%`, single-flight coalescing verified. |
| **`FN-V19`** | Media security hardening | Magic-byte sniff rejects spoofed extensions; pixel-bomb (`>6000px`, `>24 MP`, `>128 MiB`) returns `413`/`422`; SVG/XML/HTML/PDF rejected; URL/path traversal blocked; semaphore saturation returns `429`/`503`. |
| **`FN-V20`** | MarineZIM 11-layer / Companion / MCP integration & offline passage drill | Base chart `.zim` immutable; FieldNotes overlay composes cleanly alongside all 11 S-101 layers, Companion docs, and MCP tools with datum warnings, Non-SOLAS notices, and Airplane Mode passage sync verified. |
