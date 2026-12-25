# NoSignal FieldNotes v2 & MarineZIM — Architecture Walkthrough

> **Interactive Architecture Map:** Open [fieldnotes-community.html](../.archify/architecture-fieldnotes-community-20261222-070532/fieldnotes-community.html) in a browser for the validated standalone Archify diagram with four guided views (*Offline Authoring & Privacy*, *Multi-Month Hybrid Sync*, *Zero-GCS/R2 Media Pipeline*, and *MarineZIM & Air-Gapped Render*), dark/light themes, and node Passport details.

> **Companion Specs & Reference Code:**
> - Canonical Spec: [FIELDNOTES_COMMUNITY_SPEC.md](FIELDNOTES_COMMUNITY_SPEC.md)
> - Phased Implementation Plan (`F0`–`F5`): [FIELDNOTES_COMMUNITY_PLAN.md](FIELDNOTES_COMMUNITY_PLAN.md)
> - Validation Gate Spec (`FN-V01`–`FN-V20`): [FIELDNOTES_COMMUNITY_VALIDATION_SPEC.md](FIELDNOTES_COMMUNITY_VALIDATION_SPEC.md)
> - OKF Contract: [fieldnotes-community-contract.md](../okf/roadmap/fieldnotes-community-contract.md)
> - MarineZIM Integration: [community-fieldnotes-integration.md](../../marinezim/docs/community-fieldnotes-integration.md)
> - Phase F0 Reference Package & Suite: [terrazim/fieldnotes/](../terrazim/fieldnotes/) · [test_fieldnotes_community_tdd.py](../tests/test_fieldnotes_community_tdd.py)

*Note on diagram evidence:* Because the Phase F0 FieldNotes source files are currently uncommitted in the working tree, the accompanying Archify map is authored as a system architecture overview without pinned `HEAD` source citations.

---

## 1. Architecture Map & How to Read It

The system separates **three distinct trust and persistence zones**:

1. **Air-Gapped Field Device (Mobile / Boat / Web):** Runs `NoSignal / MarineZIM UI` over a read-only base chart archive and a separate mutable local overlay (`SQLite R-Tree + FTS5` + bounded `BLAKE3` blob LRU). All capture passes through the `Author & Privacy Gate` into the native `Rust FieldNotes Core` (`UniFFI`), keeping zero CRDT WASM inside `viewer/dist/`.
2. **Offline & P2P Sync Transports:** Moves compact `geohash4` deltas and `16 KiB` BAO-verified image blobs over whichever link exists — `Iroh-Docs & Drop` (RBSR, boat-to-boat Wi-Fi hotspot / LAN), `Nostr NIP-77` Negentropy (`#g` `g3–g7`), static Ed25519-signed Git/HTTPS feeds, or USB/SD `.poidelta.json.gz` sneakernet bundles.
3. **Self-Hosted Hub (`nosignalmesh-node`, Zero GCS / Zero R2):** Mirrors shards, archives cold OpLogs so devices offline for 6–12 months can always recover, distributes `NIP-32` curator labels, and serves on-the-fly resized images via `GET /api/media/{blake3_hex}` from local disk with a bounded `redb`-indexed LRU cache.

Outside the device and hub frames sit the two human/governance actors: the **Cruiser / Overlander** authoring field reports offline, and **Curator WoT & Labels** (`NIP-32` `kind:1985` labels + `NIP-85` Web-of-Trust + pinned Ed25519 release signing keys).

---

## 2. Non-Negotiable Constraints Driving the Design

| Constraint | Measured / Contracted Reality | Architectural Consequence |
| :--- | :--- | :--- |
| **`viewer/dist/` bundle wall** | `1,486,827 B` used — only **`13,173 B` headroom** under `1,500,000 B` (`1.5 MB`) | **Zero CRDT WASM** in the core web viewer. CRDT/sync/crypto runs natively in Rust (`nosignalmesh-node` + `uniffi 0.33`). |
| **Domain UI pack cap** | `nosignal_ui_marine.zim < 2,097,152 B` (`2.0 MiB`) | Anchorage roses, marina cards, and hazard composer UI ship in pluggable profile packs, not core `viewer/dist/`. |
| **Immutable base `.zim` archives** | 32-byte `BLAKE3` / `16 KiB` BAO roots must never change | Community POIs, reviews, hazards, and photos live strictly in separate mutable overlay stores and packs. |
| **Superseded `zimdiff`/`zimpatch`** | Stock `zim-tools` `v3.8.0` has 5 verified defects (`UPDATE_PIPELINE_SPEC.md`) | Uses the 3-mechanism model: (1) Base + Addendum `.zim`, (2) Ed25519 structured deltas (`.poidelta.json.gz` / `iroh-docs` / `NIP-77`), (3) immutable versioned `.zim` replacement. |
| **Strict license isolation** | Proprietary / `CC BY-NC` DBs forbid redistribution | ActiveCaptain, NoForeignLand, Navily, Waterway Guide, Squidd.io, iOverlander, Park4Night, GFW NC are **local-only BYO imports**. `ODbL 1.0` and `CC-BY-SA` ship in structurally separate tables/packs. |
| **100% air-gapped rendering** | `external_requests == []`; `< 5 ms` viewport queries on `100k+` POIs | Inline `ThumbHash` (`<= 48 B`), pre-generated local WebP renditions, sanitized Markdown (no remote `<img>` pixels), local SQLite R-Tree + FTS5. |

---

## 3. Why Hybrid CRDT + Signed Event Log Beats Pure Loro

Loro v1.x (Eg-walker + Fugue) is an impressive collaborative document CRDT, and its optional use makes sense for *collaboratively edited rich descriptions*. However, **Pure Loro fails as the primary open-mesh database** for three concrete reasons:

1. **Shallow-snapshot cutoff hazard:** Pruning OpLog history with `shallow-snapshot` keeps files small, but any boat or overlander returning after months offline with edits based on a pre-cutoff frontier triggers `ImportUpdatesThatDependsOnOutdatedVersion` and cannot delta-merge cleanly.
2. **No native Byzantine / auth layer:** Peer IDs inside a `LoroDoc` are unsigned. A single compromised device or skewed clock can LWW-clobber shared map keys or inject spam with no built-in cryptographic attribution or subjective rollback.
3. **Unbounded OpLog bloat:** Reviews, check-ins, hazard confirmations, helpfulness votes, and photo references are naturally immutable append-only facts — pushing them into a CRDT document bloats history forever without needing merge semantics.

### Comparison Matrix

| Engine / Protocol | Extra Viewer WASM | Multi-Month Offline | Byzantine / Signing | Role in FieldNotes v2 |
| :--- | :--- | :--- | :--- | :--- |
| **Loro v1.x** (`loro-crdt`) | `~500–700 KB` gz (PR `#1391`; too large for `viewer/dist/`) | Fast Eg-walker replay; **shallow cutoff hazard** requires outbox rebase | None built-in (needs outer signed envelopes) | **Optional Phase F2+ native Rust** `geohash4` wiki shards for collaborative prose |
| **Automerge 2.x/3.x** | `~580–595 KB` gz | Good deltas; unbounded DAG growth on churny POIs | External research (*Keyhive*/*Beelay*) | Not selected |
| **Yjs / Yrs** | `~29 KB` gz (JS) / `~214 KB` gz (WASM) | GC drops audit/rollback history | None built-in | Not selected (still exceeds `12.9 KiB` headroom) |
| **`iroh-docs` (Willow / RBSR)** | **`0 B`** (already in `nosignalmesh-node`) | Excellent stateless RBSR; no common-ancestor cutoff | **Ed25519-signed author entries** | **Adopted:** primary offline/P2P transport |
| **Nostr `NIP-77` (Negentropy)** | **`0 B`** | Excellent `10–100x` bandwidth win across long gaps | **Schnorr secp256k1** + `NIP-32` + `NIP-85` | **Adopted:** open community delta sync |
| **`cr-sqlite` / PowerSync** | N/A | Stagnant (`cr-sqlite`) or server-dependent (`PowerSync`) | None / centralized | Rejected |

### How the Hybrid Solves Every Failure Mode

- **Append-only signed event log (`nosignal.fieldnotes.v2`, `v1` compatible):** Immutable records (`poi`, `review`, `condition`, `hazard`, `hazard_confirm`, `hazard_clear`, `field_edit`, `vote`, `mod_label`) signed with Ed25519 / Schnorr-secp256k1 and keyed by `event_id = BLAKE3(canonical_json)`. Deduplication, TTL expiry, and moderation are trivial.
- **Materialized StreetComplete-style per-field LWW (Phase F1, zero Loro dependency):** Scalar attributes (`name`, `vhf_ch`, `slips`, `fuel`) resolve *per field* — never whole-POI overwrite — ordered deterministically by:
  `(trust_tier_rank, author_wot_score, observed_at_clamped, event_id)`.
- **Shallow-snapshot outbox rebase (`FN-V07`):** When a returning device detects `OUTDATED_SNAPSHOT_BASE` (pre-cutoff frontier), it retains its local unsynced outbox ops, fetches the latest shallow snapshot, and cleanly rebases its local pending edits onto the new state with zero data loss.

---

## 4. End-to-End Walkthrough: A 90-Day Offshore Passage & Reconnect

Trace what happens when Vessel A leaves coverage for **90 days**, anchors in an undocumented cove, adds a photo and shoaling warning, swaps data with Vessel B over a hotspot, and reconnects to a hub months later.

### Step 1 — Offline Capture & Structured Schema (`FN-V01`–`FN-V04`)
Vessel A logs an **anchorage POI** with ActiveCaptain/NoForeignLand-level structure:
- **8/16-sector wind/swell protection rose**, **bottom holding enum** (sand, mud, rock, weed, coral, gravel), **min/max depth + vertical datum** (`MLLW`, `MHW`, or `UNKNOWN`), **swing room**, **dinghy dock**, and **shore access**.
- Optional **marina / overland / ham parity** fields (`vhf_ch`, diesel/gas fuel, water, pumpout, shore power, slips, transient rates; campsite, water reliability, trail conditions, repeaters).
- A **shoaling hazard** carrying `severity`, `observed_at`, `ttl_seconds`, a visible staleness badge once expired, and the mandatory *"Field Report — Verify Locally / Non-SOLAS"* notice.

### Step 2 — Client Author & Privacy Gate (`FN-V09`, `FN-V12`–`FN-V14`, `FN-V16`, `FN-V17`)
Before anything enters the local outbox:
1. **Opt-in strip:** Removes device IDs, private callsigns, and raw track-start home timestamps. Hard-blocks any `personal_tracks*` reference and rejects proprietary/NC redistribution tags.
2. **XSS & size guard:** Sanitizes Markdown (zero raw HTML, `<script>`, `javascript:`, event handlers, or remote `<img>` tracking pixels) and enforces the `<= 8 KiB` event payload cap.
3. **Media privacy & inline preview:** Physically rotates pixels to bake EXIF orientation, strips **all** EXIF/GPS/XMP/IPTC/MakerNote/camera serial metadata via re-encode, computes a compact **`ThumbHash`** (`<= 48 B` base64, encoding aspect ratio + color/luma), and pre-generates **`w320` (`~8–16 KB`)** and **`w1024` (`~60–125 KB`)** WebP blobs keyed by 64-hex `BLAKE3` (`16 KiB` BAO chunk groups).
4. **Signing:** Computes `event_id = BLAKE3(canonical_json)` and signs with Ed25519 (verified against RFC 8032 Test Vector 1 in the Phase F0 Python suite).

### Step 3 — Boat-to-Boat `NoSignalDrop` & 90-Day Return Sync (`FN-V05`–`FN-V07`)
- **Day 42 (mid-passage):** Vessel A meets Vessel B at anchor. Over a zero-internet Wi-Fi hotspot (`NoSignalDrop` / `iroh-docs` RBSR), they exchange missing `geohash4` events and `16 KiB` BAO-verified `w320`/`w1024` WebP blobs. Because `w320` fits in **one BAO chunk group**, thumbnail verification completes in a single round-trip.
- **Day 90 (return to port):** Vessel A, Vessel B, and Vessel C (offline 180 days with conflicting edits) sync pairwise in arbitrary order (`A↔B`, `B↔C`, `C↔A`) via `iroh-docs`, Nostr `NIP-77`, or USB `.poidelta.json.gz`. All three converge to **byte-identical state** (commutative, associative, idempotent). If Vessel C's base predates a hub shallow snapshot cutoff, `OUTDATED_SNAPSHOT_BASE` triggers automatic outbox rebase instead of rejecting or dropping edits.

### Step 4 — Consensus, Clock-Skew Clamping & Moderation (`FN-V08`, `FN-V10`, `FN-V11`)
- **True exponential half-life decay** (`w = exp(-ln(2) * age_days / half_life)`):
  - Hazards: **`30 d`**
  - Conditions / fuel / water: **`180 d`**
  - Bottom holding: **`365 d`**
  - Wind/swell protection rose: **`730 d`**
- **Quorum safety:** Neither `closed` POI status nor high-severity `hazard_clear` takes effect from a single anonymous report — both require official/moderator authority or **`K = 3` distinct WoT-trusted reporters**.
- **Clock-skew & anti-Sybil:** Any event with `observed_at > local_now + 24 h` is flagged `clock_skewed` and clamped so a drifted clock cannot LWW-clobber legitimate fresh reports. Per-`(author_pubkey, geohash4)` rate limiting caps spam bursts.
- **Non-mutating moderation:** Curators publish signed `NIP-32` (`kind:1985`) label events (`verify`, `duplicate_of`, `cleared`, `spam`, `vandalism`, `hide_author`). Official + Curated feeds are **ON by default**; unmoderated public relays remain **OFF / quarantined**.

---

## 5. Zero-GCS / Zero-R2 On-the-Fly Image Resizing

Photos never require GCS, S3, or Cloudflare R2. Hubs serve images directly from local `iroh-blobs` / filesystem storage through `nosignalmesh-node` (`Axum :8094`):

```http
GET /api/media/{blake3_hex}?w=<160|320|640|1024|1600>&fmt=<webp|jpeg|orig>&q=<60..85>&sig=<optional_hmac>
```

| Concern | Enforcement |
| :--- | :--- |
| **No upscale / cache efficiency** | Width strictly in `{160, 320, 640, 1024, 1600}` (never upscales past source); quality snaps to `{65, 75, 82}` (at most 15 cached variants per blob). |
| **Fast path** | If the requested `w320`/`w1024` rendition already exists as a P2P blob, serve it directly (`X-Media-Cache: RENDITION`) with zero transcode CPU. |
| **Caching & conditional GET** | `ETag: "{blake3_hex}-w{w}-{fmt}-q{q_bucket}"` + `If-None-Match` → `304`, `Cache-Control: public, max-age=31536000, immutable`, `X-Content-Type-Options: nosniff`, `X-Media-Cache: HIT|MISS|RENDITION`. |
| **Disk LRU cache** | Keyed by `BLAKE3(src_hash || w || fmt || q_bucket)`, tracked in `redb` (2–10 GiB default hub budget), single-flight coalesced to prevent thundering herds. |
| **Abuse & bomb hardening** | Magic-byte MIME sniffing (`infer`; rejects mismatches and SVG/HTML/XML/PDF), header-first decode caps (`max_dim = 6000 px`, `max_pixels = 24 MP`, bounded compressed bytes), optional HMAC-SHA256 signing on public hubs, zero arbitrary URLs or filesystem paths (eliminates SSRF and path traversal). |
| **Encoder licensing** | Recommended permissive default: `fast_image_resize` + `webpx`/`libwebp` (**MIT/Apache-2.0**). Note: `zenwebp` is pure safe Rust and faster/smaller, but **AGPL-3.0-only** (requires explicit license review before enabling). Optional `imgproxy` (`libvips`) sidecar handles heavy public hubs / HEIC ingest. |

On mobile devices, the bounded local LRU evicts **`w1600` → `w1024` → `w320`** while pinning authored and saved POIs, and always keeps inline `ThumbHash` placeholders in SQLite so cards render instantaneously offline.

---

## 6. MarineZIM Overlay & AI/MCP Integration (`FN-V20`)

MarineZIM stays completely immutable:
- **Chart & Bathy Packs:** `nosignal_marine_charts_<region>_<YYYY-MM>.zim` (11 canonical S-101 layers: `chart_coverage`, `land_coastline`, `depth_areas`, `depth_contours`, `soundings`, `hazards`, `atons`, `bridges_overhead`, `routes_fairways`, `anchorages_areas`, `places` + Cruising Companion) and `nosignal_marine_bathy_<region>_<YYYY-MM>.zim` (Terrain-RGB + S-102) remain read-only.
- **UI Profile Pack:** Marine anchorage roses, marina cards, and hazard staleness/Non-SOLAS notices ship inside `nosignal_ui_marine.zim` (`< 2,097,152 B`).
- **AI Index & MCP Join:** `marine_ai_index.sqlite` and `mcp_query.py` (`query_nearby_hazards`, `check_bridge_clearances`, `search_marine_docs`, `find_nearest_tide_station`) join read-only against the FieldNotes overlay, appending structured keys:
  - `fieldnotes_hazards[]` (with `is_stale`, TTL, Non-SOLAS disclaimer, and clear quorum state)
  - `fieldnotes_notes[]`
  - `fieldnotes_pois[]` / `fieldnotes_reviews[]`

---

## 7. Validation Gates (`FN-V01`–`FN-V20`) & Local Verification

| Range | Area | What Is Proven |
| :--- | :--- | :--- |
| **`FN-V01`–`FN-V04`** | Schema & Safety | `v2`/`v1` round-trip, Anchorage rose/holding/depth/datum/swing/dinghy, Marina & Overland/Ham parity, Hazard TTL/staleness/Non-SOLAS & no single-user clear |
| **`FN-V05`–`FN-V08`** | Hybrid CRDT & Sync | 30/90/180-day multi-device SEC convergence, `geohash4` pairwise/sneakernet deltas, `OUTDATED_SNAPSHOT_BASE` rebase, `30/180/365/730 d` half-life & `K = 3` quorum |
| **`FN-V09`–`FN-V15`** | Security, Trust & Budget | RFC 8032 Ed25519 sign/verify + tamper reject, `24 h` clock-skew clamp, `NIP-32` labels & WoT isolation, rate limit + `8 KiB` cap, XSS/CSP sanitizer, license/`personal_tracks*` isolation, immutable base ZIMs & `< 1.5 MB` `viewer/dist/` |
| **`FN-V16`–`FN-V19`** | Zero-GCS/R2 Media | EXIF/GPS strip + ThumbHash `<= 48 B`, `BLAKE3` 16 KiB BAO + `w320`/`w1024` + mobile LRU, `/api/media/{blake3_hex}` allowlists/ETag/`304`/HMAC/LRU, magic-byte sniff & `6000 px`/`24 MP` bomb caps |
| **`FN-V20`** | MarineZIM & Field Drill | 11-layer S-101 / Companion / MCP join & signed Airplane Mode passage acceptance checklist |

Run locally (all offline, zero cloud credentials required):

```bash
# Phase F0 TDD & validation suite (22 tests covering FN-V01..FN-V20)
.venv/bin/pytest -q tests/test_fieldnotes_community_tdd.py

# OKF v0.1 schema, relative link & secret-hygiene validator
python3 <path-to>/validate_okf.py \
  --bundle okf --require-relative-links
```
