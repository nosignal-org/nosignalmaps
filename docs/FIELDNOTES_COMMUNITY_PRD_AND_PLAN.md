# NoSignal FieldNotes & Pluggable Community Overlays — PRD & Implementation Plan

> **Status:** Draft Proposal (Public-Clean Specification)
> **Brand Alignment:** Canonical naming (`NoSignalMaps`, `NoSignalMesh`, `NoSignalDrop`, `nosignal_fieldnotes_*.zim`) follows [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).
> **Scope:** Open, pluggable community POI, review, anchorage, trail-condition, and hazard overlay architecture (`layerKind: "fieldnotes"`) with curated open-data starter packs, Bring-Your-Own-Community (BYOC) custom adapters, Nostr (`NIP-52`/`NIP-32`/`NIP-77`) + `NoSignalMesh` (`iroh-docs`/`.zimdiff`) delta sync, and pinned Ed25519 supply-chain trust.
> **Target Runtime:** Air-Gapped Web Viewer (`nosignal_viewer_core`), Kiwix WebView, `NoSignalMaps` Mobile Companion (iOS/Android), `nosignalmesh-node`, ATAK/iTAK Handoff

---

## 1. Executive Summary & Design Philosophy

Offline travelers across **backcountry hiking, overlanding, marine cruising, and amateur radio/EmComm** rely on living field intelligence—trail washouts, water-source status, dispersed campsite conditions, anchorage holding quality, shoaling inlets, marina services, and repeater status. Existing commercial outdoor, overland, and marine platforms lock this crowdsourced intelligence inside proprietary, subscription-gated databases with terms of service that prohibit redistribution or offline mesh sharing.

Rather than building another walled garden or forcing every user group onto a single centralized server, **NoSignal FieldNotes** separates **immutable base map archives** from a **pluggable, cryptographically verified overlay contract (`nosignal.fieldnotes.v1`)**:

1. **Curated Open-Data Starter Corpus ("Day-1 Utility"):** Ship legally redistributable, attribution-clean starter packs seeded from U.S. Government public-domain sources (**Recreation.gov RIDB**, **USFS/BLM/NPS**, **USGS GNIS/NWIS**, **NOAA Coast Pilot**, **USCG Light List & LNM**, **NIFC closures**), permissive **Overture Maps Places** (`CDLA-Permissive-2.0`), and structurally isolated **OpenStreetMap / OpenSeaMap** (`ODbL 1.0`) + **Wikivoyage / CruisersWiki** (`CC-BY-SA`) horizontal overlay layers.
2. **Pluggable Bring-Your-Own-Community (BYOC) Architecture:** Any overland club, cruising flotilla, trail stewardship association, SAR team, or regional user group can build and host their own community overlay using **four interchangeable connectors** behind one unified client schema:
   - **Nostr Geohash Relays** (`NIP-52` `#g` geohashes, `NIP-32` moderation labels, `NIP-77` Negentropy set-reconciliation delta sync, `NIP-85` Web-of-Trust) — lightweight (`~15–30 MiB` RAM `strfry` / `nostr-rs-relay`), zero-account-DB open protocol.
   - **Native `NoSignalMesh` P2P (`iroh-docs` + `NoSignalDrop` + `.zim`/`.zimdiff`)** — relay-optional local-first P2P set-reconciliation and compact offline Kiwix/mesh rollup packs.
   - **Static Git / HTTPS Signed Feeds ("DIY Club Feed")** — zero-backend GeoJSON/SQLite/JSON delta feeds hosted on Forgejo, GitHub Pages, or object storage, signed with the club's own Ed25519 key and shared via a single QR code.
   - **Local-Only BYO User Imports** — strict on-device GPX/KML/KMZ/GeoJSON/CSV import for personal exports from proprietary tools (never uploaded, mirrored, or redistributed).
3. **Supply-Chain Trust & Cryptographic Immutability:** Pin official Ed25519 Release Signing public keys (`trusted_publisher_keys`) with offline release signing and monotonic anti-rollback counters, while cleanly badging third-party community feeds as strictly opt-in.

---

## 2. Non-Negotiable Invariants

Every FieldNotes dataset, sync connector, and UI surface MUST enforce these invariants:

1. **100% Air-Gapped Field Rendering:** Once synced or imported, map rendering, spatial viewport queries (`< 5 ms` via SQLite R-Tree / geohash index), search, review reading, and offline authoring MUST make **zero external network calls** (`external_requests == []`).
2. **Immutable Base Maps:** Base terrain (`nosignal_terrain_*.zim`), marine (`nosignal_marine_*.zim`), street (`osm-*.zim`), imagery, and boundary `.zim` archives MUST NEVER be mutated to store POIs, reviews, or hazards. Their 32-byte BLAKE3 / 16 KiB BAO swarm roots remain byte-identical.
3. **Strict License Isolation & Zero Scraping:**
   - **Never scrape, mirror, or redistribute proprietary or non-commercial (`CC BY-NC`) databases** (commercial marine cruising/marina guides, proprietary overland/camping directories, subscription trail/waypoint platforms, and non-commercial `CC BY-NC` anchorage datasets).
   - **ODbL & Share-Alike Separation:** Under the OpenStreetMap Foundation **Collective Database & Horizontal Layers Guidelines**, `ODbL 1.0` (OSM/OpenSeaMap) and `CC-BY-SA` (Wikivoyage/CruisersWiki) datasets MUST ship in **structurally separate overlay files/tables** with mandatory visible attribution (`© OpenStreetMap contributors`, `ODbL 1.0`, `CC-BY-SA 4.0`) so they never contaminate Apache-2.0 viewer code, CC0/Public-Domain terrain packs, or user-authored club feeds.
4. **Private-by-Default Isolation:** Personal GPS tracks and private device sync remain strictly isolated on their dedicated private `EndpointId` and local storage. Submitting a trail or POI to any public/community channel requires an explicit opt-in action that strips device identifiers, private callsigns, and raw track-start home timestamps.
5. **WebView & Content Security:** Community notes and reviews MUST be stored and rendered as **plain text or a strict sanitized Markdown subset** (zero raw HTML, zero `<script>`, zero remote `<img src="https://...">` tracking pixels).
6. **Lean Bundle Budget:** Core viewer additions for FieldNotes rendering, filtering, and composer UI MUST stay within the existing **`< 1.5 MiB`** `viewer/dist/` budget; domain-specific review cards (e.g., *Marine Cruising Notes*, *Overland Camp Reports*, *Backcountry Trail Conditions*) belong in pluggable `nosignal_ui_*.zim` profile packs.
7. **Safety & Staleness Honesty:** Transient hazards (trail washouts, wildfire closures, shoaling inlets, off-station buoys, avalanche advisories) MUST carry explicit `observed_at` and `ttl_seconds` metadata, display visible staleness badges once expired, and carry a clear *"Field Report — Verify Locally / Non-SOLAS"* notice.

---

## 3. Open-Data Ecosystem & Licensing Research Matrix

A legal and technical audit of existing outdoor, overland, and marine POI communities defines exactly what can be bundled out of the box versus what must remain local-only BYO import.

### 3.1 Legally Redistributable Starter Sources (Curated Seed Corpus)

| Source | Domains Covered | Verified License / Terms | Packaging Strategy & Notes |
| :--- | :--- | :--- | :--- |
| **Overture Maps — Places Theme** | Global POIs (services, towns, fuel, marinas, parks, trailheads) | **CDLA-Permissive-2.0** / Apache-2.0 / CC0 *(no share-alike)* | Primary permissive global baseline (`nosignal_fieldnotes_places_<region>.zim`); safe for commercial and open redistribution. |
| **Recreation.gov RIDB API** | U.S. federal campgrounds, cabins, permits, boat launches, trailheads | **U.S. Gov Public Domain** *(API access agreement for fair-use rate limits)* | High-value U.S. recreation baseline with facility attributes and coordinates. |
| **USFS / BLM / NPS Open GIS & NIFC** | Trailheads, dispersed camping zones, MVUM seasonal windows, wildfire & emergency closures | **U.S. Gov Public Domain** | Complements existing trails and public-lands layers; closures feed transient hazard deltas. |
| **USGS GNIS & NWIS** | Springs, peaks, passes, water gauges, streamflows | **U.S. Gov Public Domain** | Critical backcountry water reliability & river-crossing context. |
| **NOAA Coast Pilot & USCG Light List / LNM** | Harbor approaches, anchorages, clearances, weekly hazards & off-station AtoNs | **U.S. Gov Public Domain** | Authoritative U.S. marine baseline + weekly delta notices. |
| **OpenStreetMap & OpenSeaMap** | `tourism=camp_site`, `drinking_water`, `shelter`, `ford`, `amenity=anchorage`, `leisure=marina`, `seamark:*` | **ODbL 1.0** *(Share-Alike + Attribution)* | Shipped in a **separate horizontal overlay pack** (`nosignal_fieldnotes_osm_<region>.zim`) per OSMF Collective Database Guideline; upstream permanent POI edits back to OSM. |
| **Wikivoyage / CruisersWiki / SkipperGuide** | Long-form port/destination & cruising guides | **CC-BY-SA** *(GFDL/CC-BY-SA wiki terms)* | Optional separate reference overlay pack with full per-article CC-BY-SA attribution; never merged into non-SA tables. |
| **USFS National Avalanche Center (Avalanche.org)** | U.S. avalanche danger ratings (1–5) & advisories | **Public-Safety Feed** *(coordinate with NAC/A3; zero alteration of advisory meaning)* | Optional pre-trip delta overlay with strict 24 h TTL staleness badge; gated behind NAC integration coordination. |

### 3.2 Explicitly Excluded from Redistribution (Local-Only BYO Import)

| Platform / Dataset | Why Excluded | Supported User Workflow |
| :--- | :--- | :--- |
| **Proprietary marine cruising & marina guides** | Proprietary commercial databases; scraping/redistribution prohibited by ToS. | Local-only user GPX/KML/CSV import (`IndexedDB` / on-device SQLite); never re-shared. |
| **ToS-restricted free cruiser POI directories** | Free for personal cruiser use, but compiled databases are proprietary / ToS-restricted against bulk redistribution or third-party mirroring. | Local-only personal GPX/CSV import; optional future user-authenticated personal client plugin if explicitly approved by upstream maintainers. |
| **Proprietary overland & dispersed-camping directories** | Proprietary crowdsourced compilations; scraping and bulk redistribution prohibited by ToS. | Local-only personal GPX/CSV import on user device. |
| **Commercial outdoor trail & waypoint platforms** | Commercial / subscription-gated trail & waypoint databases. | Local-only personal GPX/KML/GeoJSON import on user device. |
| **Global Fishing Watch (Anchorages)** | Licensed **`CC BY-NC 4.0`** (Non-Commercial restriction conflicts with open commercial-safe ecosystem packs). | Excluded from official core packs; available only if a user imports locally for non-commercial personal study. |

---

## 4. Distributed Protocol Evaluation & Recommendation

Existing open distributed platforms were evaluated against four field constraints: **(a) `< 50 MiB` edge server footprint**, **(b) native spatial/geohash delta sync (`KB` per reconnect)**, **(c) offline/air-gapped P2P portability**, and **(d) spam/moderation resistance without centralized user accounts**.

| Protocol / Platform | Footprint | Spatial Delta Sync | Air-Gapped / P2P Fit | Moderation & Ecosystem | Decision |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Nostr (`NIP-52` + `NIP-32` + `NIP-77`)** | **Ultra-light** (`strfry` / `nostr-rs-relay`: `~15–30 MiB` RAM; zero account DB) | **Excellent** — `#g` geohash tags + **NIP-77 Negentropy** set reconciliation transfers only missing events | **Excellent** — self-verifying signed JSON (`~400 B`) moves over relays, Iroh, LAN, LoRa, or USB | **Strong** — NIP-32 labels + NIP-85 Web-of-Trust; large off-grid/radio/privacy community | **Adopt as Primary Open Community Wire Format** |
| **Native `NoSignalMesh` (`iroh-docs` + `.zimdiff`)** | **Zero added stack** (already in `nosignalmesh-node`) | **Excellent** — Merkle set reconciliation (`iroh-docs`) + entry-level `.zimdiff` | **Best-in-class** — works relay-free over LAN (`NoSignalDrop`) & boat/camp mesh | No pre-existing social ecosystem; requires custom publisher/group keys | **Adopt as Primary Offline / P2P Transport & Air-Gapped Rollup** |
| **Static Git / HTTPS Signed Feeds** | **Zero server** (GitHub/Forgejo Pages, R2, local Pi) | Good — versioned `deltas.json` / `.ndjson.gz` slices | **Excellent** — trivially mirrored on USB or `NoSignalMesh` | Native Git PR review + CI schema/license gates | **Adopt for Curated Starter Corpus & DIY Clubs** |
| **AT Protocol (`atproto`)** | Medium–Heavy (PDS + Firehose + AppView) | Moderate (requires custom AppView geo indexer) | Poor (server-hosted PDS repos; no offline phone-to-phone sync) | Excellent composable labelers & Lexicon schemas | **Optional Community Bridge Only** (not core) |
| **Matrix (`Synapse` / `Conduit`)** | Heavy (homeserver accounts, room DAGs, state resolution) | Poor (chat-room model, no native bbox queries, public-room state bloat) | Poor (requires homeserver federation) | Mature chat moderation | **Rejected for POIs** *(reserve for team chat if ever needed)* |

---

## 5. Architecture: Pluggable `nosignal.fieldnotes.v1` Overlay System

### 5.1 Unified Canonical Record Schema (`nosignal.fieldnotes.v1`)

Every connector—whether Nostr, `iroh-docs`, Git/HTTPS static feed, `.zim` rollup, or local BYO import—normalizes into one lightweight, immutable-record schema stored in a local spatial SQLite (`fieldnotes_db.sqlite` with R-Tree index) or browser `IndexedDB`:

```json
{
  "schema": "nosignal.fieldnotes.v1",
  "id": "fn_9q9p1x_a83f12c0",
  "record_type": "poi | review | condition | hazard | trail_report",
  "domain": "backcountry | overland | marine | ham | general",
  "category": "anchorage | marina | camp_site | water_source | trailhead | washout | shoaling | closure | repeater",
  "lat": 37.7459,
  "lon": -119.5332,
  "geohash": "9qeq2w3",
  "title": "North Fork Water Crossing — Bridge Out",
  "body_md": "Footbridge washed out after spring runoff; knee-deep ford at 180 cfs.",
  "attributes": {
    "holding_bottom": null,
    "depth_m": null,
    "water_reliable": true,
    "clearance_high_required": true,
    "rating_1_to_5": null
  },
  "observed_at": "2026-12-18T14:20:00Z",
  "ttl_seconds": 2592000,
  "license": "CC0-1.0",
  "source_feed_id": "nosignal-curated-na",
  "trust_tier": "official | curated | community | personal",
  "author_pubkey": "ed25519_or_secp256k1_hex",
  "signature_alg": "ed25519 | schnorr-secp256k1",
  "signature": "<hex>"
}
```

### 5.2 Four Pluggable Community Connectors (`CommunitySourceAdapter`)

Users manage subscribed feeds in **Settings → FieldNotes & Community Layers**, enabling or disabling any combination:

1. **Connector A — Nostr Geohash Relay Adapter (`nostr_relay`):**
   - Subscribes to user-selected Nostr relays (defaulting to an optional curated starter relay, plus any user-added club relay URLs).
   - Uses parameterized replaceable / addressable events carrying `#g` geohash tags (multi-precision prefixes `g3`–`g7` so standard relays filter cleanly by region without custom server plugins), `t` category tags, and `NIP-32` (`kind:1985`) moderator endorsement/flag labels.
   - Synchronizes via **`NIP-77` Negentropy** when supported by the relay (falling back to `since` timestamp cursor filters), fetching only missing/updated events inside the user's downloaded map bounding boxes.
   - Filters displayed items locally using **Web-of-Trust / Moderator Allowlists** (e.g., show `Curated + Trusted Moderators` by default, with an opt-in toggle for `All Unmoderated Relay Events`).
2. **Connector B — Native `NoSignalMesh` P2P & `.zim` Rollup Adapter (`mesh_iroh_docs` / `zim_overlay`):**
   - Mirrors curated or club-signed FieldNotes records inside an `iroh-docs` namespace so offline peers sync deltas over **`NoSignalDrop`** (LAN/hotspot) or internet mesh without requiring a Nostr relay.
   - Periodically compiles moderated datasets into compact regional `.zim` overlays (`nosignal_fieldnotes_<region>_<YYYY-MM>.zim`) plus entry-level **`.zimdiff`** patches for 100% air-gapped Kiwix and mobile users.
3. **Connector C — DIY Static Git / HTTPS Feed Adapter (`static_signed_feed`):**
   - Allows any user group (4x4 club, sailing association, local SAR unit, trail maintenance crew) to publish a zero-server feed on Forgejo, GitHub Pages, or object storage:
     - `feed.json` (Ed25519-signed manifest with `feed_id`, `publisher_pubkey`, `feed_seq`, `license`, `bbox`, `deltas[]`)
     - Chunked spatial delta files (`deltas/<YYYY-MM-DD>/<geohash3>.ndjson.zst` or SQLite snapshots)
   - Onboarded by scanning a single QR code or pasting `nosignalmaps://feed?url=https://...&pubkey=<ed25519_hex>`.
4. **Connector D — Local-Only BYO Import Adapter (`local_byo`):**
   - Client-side parser for GPX, KML, KMZ, GeoJSON, and CSV files stored exclusively in on-device storage (`trust_tier: "personal"`). Never synced to public feeds or re-seeded.

### 5.3 Bridging Open Protocols Without Fragmentation

A lightweight bridge worker (`nosignal-fieldnotes-bridge`, optional self-hosted container) connects the open ecosystems automatically:
- **Nostr → `NoSignalMesh` / `.zim`:** Listens to curated/moderator-approved Nostr geohash events via `NIP-77`, strips any disallowed HTML/external URLs, writes canonical `nosignal.fieldnotes.v1` records into the regional `iroh-docs` mirror, and cuts daily `.ndjson.zst` deltas + monthly `.zim` / `.zimdiff` rollups.
- **Permanent POI Upstream Helper (Optional):** When a user submits a *permanent* physical feature (new public boat ramp, trailhead, spring, or campground) with `CC0` / `ODbL` consent, the UI offers a one-tap *"Draft OpenStreetMap Note"* export so permanent ground truth improves OSM & StreetZIM for everyone.

---

## 6. Supply-Chain Trust, Pinned Keys & Incremental `.zimdiff` Catalogs

To guarantee that no rogue peer or mirror can forge official maps, starter overlays, or community updates:

1. **Pinned Official Release Signing Keys (`trusted_publisher_keys`):**
   - `nosignalmesh-node`, `NoSignalMaps` mobile apps, and the viewer ship with pinned Ed25519 public key(s) for official releases.
   - `verify_bootstrap_catalog` MUST verify that `signer_endpoint_id` / `publisher_pubkey` matches a **pinned trusted key** (closing the self-signed catalog acceptance gap), unless the user explicitly imports and trusts a third-party publisher key.
   - Separate the **Offline Root / Release Signing Key** (kept off live seeder hosts) from online seeder `node_key.json` transport keys.
   - Enforce monotonic **`catalog_seq`** and **`expires_at`** timestamps to block replay of stale catalogs or outdated hazard overlays.
2. **Git-Hosted Signed Delta Catalogs (`catalog.json` + `deltas.json`):**
   - Git repositories store **only small signed JSON manifests** (`~2–50 KB`)—never `.zim` or `.zimdiff` binaries.
   - Support three incremental update modes cleanly:
     - **Record-Level Overlays (FieldNotes POIs/reviews/hazards):** `NIP-77` / `iroh-docs` / `.ndjson.zst` deltas (`KB` per sync).
     - **Base + Addendum `.zim` Packs (PDF / Reference Libraries):** Immutable `base.zim` + small `addendum_NN.zim` packs mounted together with zero client repacking.
     - **Monolithic `.zim` Entry Diffs (`zimdiff` / `zimpatch`):** Signed `deltas.json` entries mapping `base_blake3_root` + `diff_blake3_root` → `target_blake3_root` so clients pull only changed entries over `NoSignalMesh`, apply `zimpatch` locally, and verify the exact golden `target_blake3_root`.
3. **Separate Community Directory (`awesome-nosignalzim`):**
   - Third-party regional packs, DIY club feeds, and public-domain reference packs live in a separate metadata-only Git repository.
   - Automated PR CI enforces JSON schema validity, explicit open-license attestation (rejecting copyrighted/NC material), HTML/script checks, and contributor Ed25519 key registration.
   - All UIs badge records clearly by trust tier: **`Official`** · **`Curated`** · **`Community (3rd-Party Key)`** · **`Personal (Local)`**.

---

## 7. Phased Implementation Plan

### Phase 1 — Supply-Chain Key Pinning & Signed Git Delta Catalog Contract
- **Deliverables:**
  - Add `trusted_publisher_keys`, `catalog_seq`, `expires_at`, and offline signing CLI (`nosignalmaps-forge sign-catalog`) to `rust/openmapzim-iroh/src/ticket.rs`, `sidecar.rs`, and `terrazim/mesh/`.
  - Define `nosignal.deltas.v1` JSON schema supporting Base+Addendum packs, `.zimdiff` patches (`base_blake3_root`, `diff_blake3_root`, `target_blake3_root`), and FieldNotes `.ndjson.zst` spatial deltas.
  - Add `zimdiff` / `zimpatch` helper wrapper and BLAKE3 post-patch verification test.
- **Exit Criteria:** Untrusted/self-signed catalogs rejected (`422 UNTRUSTED_PUBLISHER_KEY`), stale `catalog_seq` rejected (`422 STALE_CATALOG_SEQ`), and `v1.zim + .zimdiff → v2.zim` verifies byte-identical `blake3_root`.

### Phase 2 — Canonical `nosignal.fieldnotes.v1` Schema, Local Spatial Store & Curated Starter Builder
- **Deliverables:**
  - Implement `fieldnotes_db.sqlite` (R-Tree spatial index + FTS5 search) and browser `IndexedDB` mirror + strict plain-text/Markdown sanitizer.
  - Build legally clean ETL pipelines (`terrazim/fetch/fieldnotes_*.py`) for **Tier 1 Permissive** (Overture Places, Recreation.gov RIDB, USFS/BLM/NPS, USGS GNIS/NWIS, NOAA/USCG) and **Tier 2 Isolated Horizontal Layers** (OSM/OpenSeaMap `ODbL 1.0`, Wikivoyage/CruisersWiki `CC-BY-SA`).
  - Pack starter overlays as `nosignal_fieldnotes_<source>_<region>_<YYYY-MM>.zim` (`layerKind: "fieldnotes"`) with mandatory attribution manifests.
- **Exit Criteria:** Viewport spatial queries return `< 5 ms` on 100k+ POIs offline; `external_requests == []`; attribution badges verified; zero proprietary/NC records present.

### Phase 3 — Pluggable Connectors: DIY Static Feed + Nostr (`NIP-52`/`NIP-32`/`NIP-77`) + `iroh-docs`
- **Deliverables:**
  - Implement `CommunitySourceAdapter` interface in Rust (`nosignalmesh-node`) and TypeScript (`viewer/` + `apps/mobile-companion/`).
  - Ship **DIY Static Signed Feed** adapter (`nosignalmaps://feed?url=...&pubkey=...` QR onboarding) and a minimal starter template repo (`nosignal-club-feed-template`) so any user group can launch a custom feed in `< 10 minutes`.
  - Ship **Nostr Geohash Adapter** (`#g` multi-prefix tags, `NIP-77` Negentropy delta sync, `NIP-32` moderator labels, local Web-of-Trust filtering) plus an optional `deploy/fieldnotes-relay/` hardened `strfry` / `nostr-rs-relay` Docker Compose bundle (`< 64 MiB` RAM limit).
  - Ship **`iroh-docs` Mirror Bridge** so curated Nostr or DIY feeds replicate seamlessly across `NoSignalDrop` LAN/air-gapped peers.
- **Exit Criteria:** Two peers sync only `KB`-scale deltas across reconnect via both `NIP-77` and `iroh-docs`; unmoderated spam filtered cleanly under default Web-of-Trust policy; custom DIY club feed onboards via QR with zero code changes.

### Phase 4 — Viewer UX, Opt-In Metadata-Stripped Submission & `awesome-nosignalzim` Launch
- **Deliverables:**
  - Add FieldNotes layer drawer, trust-tier filter pills (`Official`, `Curated`, `Community`, `Personal`), TTL staleness badges on hazards, and domain-tailored review cards via `nosignal_ui_*.zim` profiles.
  - Build explicit opt-in *"Submit FieldNote"* composer that previews and strips private callsigns/device IDs/home track tails before publishing to the user's chosen connector (Nostr relay, club PR/API, or optional OSM Note draft).
  - Stand up the separate `awesome-nosignalzim` metadata-only community directory repo with automated schema, license, and hygiene CI checks.
- **Exit Criteria:** End-to-end Playwright + Rust tests confirm zero private-track leakage, strict XSS/HTML sanitization, `< 1.5 MiB` core viewer budget preserved, and full offline rendering in Airplane Mode.

---

## 8. Open Decisions & Governance Notes

1. **Starter Nostr Event Kind Allocation:** Standardize on existing `NIP-99` (`kind:30402`) / `NIP-52` `#g` + `NIP-32` (`kind:1985`) labels vs. coordinating a dedicated community NIP event kind (e.g., `kind:37518` alongside `NIP-CC` geocaching/trails) so third-party Nostr map clients (`mapnolia`, etc.) interoperate natively.
2. **Avalanche.org (NAC) Coordination:** Before enabling automated NAC avalanche advisory overlays in public starter builds, coordinate directly with the USFS National Avalanche Center / A3 to confirm feed attribution and mandatory warning wording.
3. **Default Moderation Posture:** Ship with **`Official + Curated` ON by default** and **`Unmoderated Public Relays` OFF by default** (explicit toggle) so first-time users never encounter raw relay spam on safety-sensitive maps.
