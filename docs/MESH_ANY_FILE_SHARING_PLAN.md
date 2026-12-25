# NoSignalMesh — Format-Agnostic Any-File Sharing, Metadata & Discovery Plan

- **Document Status:** Architecture & UX Plan (`v0.1.0` shipped reality vs. Tier 1 / Tier 2 roadmap)
- **Applies To:** `nosignalmesh-node` (`rust/openmapzim-iroh/`), Operator Console (`site/mesh/`), and companion documentation (`docs/NOSIGNALMESH_GUIDE.md`, `docs/NOSIGNALMESH_API_REFERENCE.md`)
- **Brand Alignment:** Canonical naming and URI schemes (`nosignalmesh://`, `nosignalmaps://`) follow [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).

---

## 1. Executive Summary: Shipped Today vs. Planned

NoSignalMesh's underlying P2P transport and cryptographic storage layer is **already 100% format-agnostic** — it verifies and swarms opaque byte streams using `16 KiB` BLAKE3/BAO chunk groups over Iroh QUIC with zero ZIM-specific coupling. However, today's HTTP upload validation, directory auto-indexing, inventory listing, and QR endpoints still carry ZIM-oriented filters from the initial offline-maps focus.

| Capability | Shipped Today (`v0.1.0`) | Planned Tier 1 (Any-File Core) | Planned Tier 2 (Discovery) |
| :--- | :--- | :--- | :--- |
| **BAO/BLAKE3 Blob Store & QUIC Transport** | **Yes** — opaque bytes (`blob_store.rs`, `router.rs`, `/nosignalmesh/bao-range/1`, `iroh-blobs`) | Unchanged (reused as-is) | Unchanged |
| **3-Phase Cooperative Swarm** | **Yes** — `Random-First -> Rarest-First -> Endgame` (`swarm.rs`) | Unchanged | Unchanged |
| **Zero-IP Peer Tickets** | **Yes** — `nosignalmesh://blob/<endpoint_id>/<blake3_root>?size=...&name=...` (`ticket.rs`) | Returned immediately on *any* file upload/index | Embedded in signed/gossip/docs catalog items |
| **HTTP Upload Extensions** | **7 extensions only:** `.zim`, `.zim.idx`, `.mbtiles`, `.kmz`, `.zip`, `.gguf`, `.pdf` (`storage_mgr.rs`) | **Any file type** (safety denylist instead of extension allowlist) | Same + optional folder archive / `HashSeq` collections |
| **Auto-Indexing, Inventory & Offline QR** | `.zim` & `.zim.idx` only (`storage_mgr.rs`, `sidecar.rs`, `zim_scan.rs`, `qr_svg.rs`) | **All eligible non-private files** in `downloads_dir` & read-only shares | Search/filter by metadata & tags |
| **Human-Readable File Metadata** | `.zim` binary header & `.zim.idx` spatial metadata only | **`nosignalmesh.item-meta.v1`** (`title`, `description`, `category`, `tags[]`, `mime_type`, `license`, `visibility`) | Propagated in catalogs, gossip channels & `iroh-docs` |
| **WAN NAT Traversal & Peer Lookup** | **Yes** — `iroh 1` `presets::N0` (Number 0 free public relays + `iroh.link` Pkarr/DNS), or `--custom-relay-url` (`deploy/relay-dmz/`), or `--relay-mode disabled` | Unchanged | Unchanged |
| **Content Discovery** | Direct tickets, offline QR SVGs, Ed25519 signed catalogs (`openmapzim.bootstrap.v1`, `nosignal.deltas.v1`), captive `/drop` HTTP `206`, per-blob `iroh-gossip` (`TopicId = blake3_root`) | One-click Share modal (ticket + QR + optional `/drop` + JSON catalog snippet) | 3 zero-central-server layers: Signed Community Catalogs, Topic `iroh-gossip` Channels, Shared `iroh-docs` Replicas |

---

## 2. Verified Current Reality (`nosignalmesh-node`)

### 2.1 Format-Agnostic Core (Already Shipped)

1. **Three-File BAO `BlobStore` (`rust/openmapzim-iroh/src/blob_store.rs`):** Every imported file is stored as `<blake3_root>.data`, `<blake3_root>.outboard` (`16 KiB` chunk groups, `BAO_CHUNK_GROUP_LOG = 4`), and `<blake3_root>.bitfield` (`TZBITF01` resume bitmap) with a persistent `<blobs_dir>/import_index.json` `(size_bytes, mtime_ns)` cache. It has zero knowledge of ZIM structure.
2. **Multiplexed QUIC Data Plane (`router.rs`):** `MeshRouter` serves `/nosignalmesh/bao-range/1` (plus legacy `/openmapzim/bao-range/1` or `--custom-alpn`), `iroh-blobs`, `iroh-gossip`, `/nosignalmesh/bwprobe/1`, and `/nosignalmesh/receipt/1`, enforcing token-bucket rate limits, rolling UTC quotas, IANA timezone schedules, passive QUIC LEDBAT backoff, `P0`/`P1`/`P2` preemption, and LAN/mDNS WAN-cap exemption uniformly across all blobs.
3. **Zero-IP Tickets & Signed Catalogs (`ticket.rs`):** `NoSignalMeshTicket` (`OpenMapZimTicket`) encodes `nosignalmesh://blob/<endpoint_id>/<blake3_root>?size=<bytes>[&name=...][&relay=...][&alpn=...]`. `SignedBootstrapCatalog` (`openmapzim.bootstrap.v1`) and `SignedReleaseCatalog` (`nosignal.deltas.v1`) sign arbitrary blob lists with Ed25519 while forbidding embedded IP literals.

### 2.2 Exact Current Ingestion & Inventory Gaps

1. **Upload Extension Allowlist (`storage_mgr.rs`, `terrazim/mesh/node.py`, `site/mesh/index.html`):** `validate_safe_pack_filename()` enforces `ALLOWED_PACK_EXTENSIONS = [".zim", ".zim.idx", ".mbtiles", ".kmz", ".zip", ".gguf", ".pdf"]`. Any other extension returns `HTTP 422 VALIDATION_ERROR`.
2. **Upload Auto-Indexing Gap (`storage_mgr.rs`):** Inside `handle_file_upload()`, `blob_store.import_file(&final_path)` is only executed when `filename` ends with `.zim` or `.zim.idx`. Uploading a `.pdf`, `.zip`, `.gguf`, `.mbtiles`, or `.kmz` writes the file to `downloads_dir` with empty `blake3_root: ""` and `ticket: ""`.
3. **Directory Scan & Inventory Filter (`sidecar.rs`, `zim_scan.rs`, `qr_svg.rs`):** `import_downloads_dir()` only imports `*.zim` and `*.zim.idx` into `BlobStore`, and `ZimScanCache::scan_dir()` only returns `*.zim` entries in `GET /api/mesh/inventory`. Because `GET /api/mesh/files/{filename}/qr` looks up files via inventory, non-ZIM files cannot currently generate offline QR tickets from the API or console.
4. **NoSignalDrop Manifest Allowlist (`ticket.rs`):** `MissionManifestPack.format` currently validates against `"zim" | "mbtiles" | "tak_zip" | "gpx" | "kml"`.
5. **CLI Surface (`main.rs`):** Subcommands today are `claim-sign`, `sign-catalog`, and `seed-bootstrap` (alongside daemon flags); there is not yet a CLI `add` / `share` / `pull` workflow for ad-hoc files.

### 2.3 Exact Iroh 1.7.0 Relay & Discovery Infrastructure Today

Understanding what Iroh provides out of the box prevents overclaiming "global DHT search" and guides a clean discovery design:

- **Default Internet Mesh (`--relay-mode default`, no `--custom-relay-url`, `router.rs`):** `MeshRouter::spawn` builds the QUIC endpoint with **`iroh::endpoint::presets::N0`**, which activates **Number 0's free public infrastructure**:
  - **n0 Public Relay Servers (`RelayMode::Default`):** Provide QUIC Address Discovery (QAD) for NAT hole-punching and end-to-end TLS 1.3 encrypted relay fallback so nodes work behind home NAT / CGNAT with **zero router port forwards**.
  - **n0 DNS / Pkarr Address Lookup (`iroh.link`):** Enables `PkarrPublisher::n0_dns()`, `PkarrResolver::n0_dns()`, and `DnsAddressLookup::n0_dns()`. Nodes publish signed records mapping their `EndpointId` to their active relay/direct addresses, allowing zero-IP tickets (`nosignalmesh://blob/<endpoint_id>/...`) to dial peers without hardcoded IP addresses.
  - **What `presets::N0` does NOT do:** It does **not** run Mainline BitTorrent DHT and does **not** provide global keyword/tag search over hosted files. Pkarr resolves `EndpointId -> EndpointAddr`, not `query -> blake3_root`.
- **Self-Hosted DMZ Relay (`--custom-relay-url` + optional `--custom-relay-token`, `deploy/relay-dmz/`):** Switches to `presets::Minimal` + `RelayMode::Custom(RelayMap)` + `MemoryLookup`, removing all dependency on Number 0 infrastructure while keeping zero-port-forward NAT traversal over the operator's own relay.
- **Air-Gapped / LAN-Only (`--relay-mode disabled`, default CLI posture):** Uses `presets::Minimal` + `RelayMode::Disabled` + `MemoryLookup` — zero outbound relay or DNS/Pkarr traffic.
- **Per-Blob `iroh-gossip` (`swarm.rs` `GossipPeerDiscovery`):** Subscribes to `TopicId = TopicId::from_bytes(blake3_root)` to exchange `PeerAnnounce`, `Bitfield`, and `Have` messages *after* a downloader already knows the `blake3_root` and at least one bootstrap peer from a ticket or catalog.
- **Private `iroh-docs` (`private_sync.rs`):** Currently scoped exclusively to invite-only GPS track sync (`PrivateSyncNode`) with public DHT, Pkarr, and public gossip disabled.

---

## 3. Tier 1 Plan: Universal Any-File Sharing, Metadata & Share UX

Tier 1 makes sharing **any file type** fast, safe, and self-explanatory inside `nosignalmesh-node` and `/mesh/` without introducing any central server or breaking existing `.zim` workflows.

### 3.1 Safety-Denylist Ingestion & Generic File Indexing

1. **Replace the 7-Extension Allowlist (`storage_mgr.rs`):**
   - Keep all existing path-safety invariants: non-empty basename `<= 240` chars, no `/`, `\`, `..`, NUL, or control characters, no leading `.` hidden files, and strict hard-block on `personal_tracks*` and `private-tracks`.
   - Reject internal reserved sidecar/temp suffixes (`*.part`, `*.tmp`, `*.nosignal.json` via raw upload).
   - Remove the 7-extension allowlist so **any user file** (`.pdf`, `.epub`, `.mp4`, `.mp3`, `.jpg`, `.gpx`, `.kml`, `.tar.zst`, `.zip`, `.gguf`, `.bin`, `.zim`, etc.) is accepted by `POST /api/mesh/files/upload` with streaming atomic `.part -> fsync -> rename`.
   - Optional operator guardrail: configurable `max_upload_file_mib` (default `0` = bounded by storage budget / disk free).
2. **Auto-Import All Eligible Files into `BlobStore` (`storage_mgr.rs`, `sidecar.rs`):**
   - In `handle_file_upload()`, run `blob_store.import_file(&final_path)` for **every** uploaded file (not just `.zim`/`.zim.idx`), immediately returning a populated `blake3_root` and canonical `nosignalmesh://blob/<endpoint_id>/<blake3_root>?size=...&name=...` ticket.
   - In `import_downloads_dir()`, index all non-hidden, non-private, non-reserved files in `downloads_dir` and read-only `extra_scan_dirs` (preserving `<blobs_dir>/import_index.json` `(size_bytes, mtime_ns)` caching so restarts stay fast).
3. **Generalize Inventory & QR Generation (`zim_scan.rs`, `sidecar.rs`, `qr_svg.rs`):**
   - Extend `ZimScanCache` (keeping its zero-hash, stat-validated design) to scan all eligible files:
     - For `*.zim`: continue reading the 80-byte binary header and header-only `<= 8 KiB` `.zim.idx` spatial metadata.
     - For non-ZIM files: record `filename`, `size_bytes`, `mtime_ns`, inferred `mime_type` (lightweight extension map, zero extra crates), and `file_kind` (`zim`, `document`, `media`, `model`, `archive`, `geodata`, `other`), omitting `.zim.idx` fields cleanly.
   - Because `GET /api/mesh/inventory` now includes all indexed files, `GET /api/mesh/files/{filename}/qr` (`mode=blob`) automatically works for **any** file type.
4. **Folders Strategy:**
   - **Phase 1 (immediate):** Share folders as `.zip` or `.tar.zst` archives so they map cleanly onto `BlobStore`'s flat 3-file `16 KiB` BAO layout and single `blake3_root`.
   - **Phase 2 (later):** Support `iroh-blobs` `HashSeq` multi-file collections when directory-level partial pulls are needed.

### 3.2 Human-Readable Metadata Sidecar (`nosignalmesh.item-meta.v1`)

To make shared files understandable to humans without mutating raw file bytes (which would alter their BLAKE3 root), store lightweight metadata outside the blob:

- **Persistence:** Atomic `<state_dir>/file_metadata.json` (`0600`) mapping `blake3_root` (and optional `filename` lookup) to a `<= 4 KiB` JSON object:

```json
{
  "schema": "nosignalmesh.item-meta.v1",
  "blake3_root": "<64-hex>",
  "filename": "field_first_aid_manual_2026.pdf",
  "title": "Backcountry First Aid Field Reference",
  "description": "Offline trauma, hypothermia, and water purification handbook (printable PDF).",
  "category": "document",
  "tags": ["medical", "first-aid", "offline-manual", "pdf"],
  "mime_type": "application/pdf",
  "license": "CC-BY-SA-4.0",
  "author": "Community Contributor",
  "visibility": "link_only",
  "created_at": "2026-12-24T12:00:00Z",
  "updated_at": "2026-12-24T12:00:00Z"
}
```

- **Visibility Default (`"link_only"`):** Newly uploaded or scanned files default to `visibility: "link_only"` — they can only be fetched by someone holding the ticket/root (or listed in a manual manifest), and are **never** broadcast to discovery channels until the operator explicitly sets `visibility: "catalog"`.
- **HTTP API (Zero-RAM Streaming Preserved):**
  - `POST /api/mesh/files/upload` stays a raw streaming body (`X-Filename` header) so multi-gigabyte uploads never buffer in RAM.
  - `PUT /api/mesh/files/{filename}/metadata` attaches or edits `title`, `description`, `category`, `tags` (capped at `<= 12` tags, `<= 32` chars each), `mime_type`, `license`, `author`, and `visibility` (returning `422` on schema/length violations).
  - `GET /api/mesh/inventory`, `GET /api/mesh/files/{filename}/inspect`, and `GET /sidecar/bootstrap` (`BootstrapEntry`) merge optional metadata fields when present.

### 3.3 Operator Console UX & CLI Workflow

- **Upload + Describe Flow (`/mesh/`):**
  1. Drag-and-drop **any file** into the dropzone (remove restrictive `accept="..."` filter once Tier 1 Rust ships).
  2. Optional collapsible **Describe File** fields (`Title`, `Description`, `Category`, `Tags`, `Visibility: Link Only | Public Catalog`) right below the dropzone — applied via `PUT /api/mesh/files/{filename}/metadata` immediately after upload completes, and editable later from each row's `Inspect` drawer.
- **One-Click Share Modal:** Clicking **Share / QR** on any row presents four copyable outputs in one place:
  1. **Zero-IP Mesh Ticket:** `nosignalmesh://blob/<endpoint_id>/<blake3_root>?size=...&name=...` (works over WAN via n0 relays + `iroh.link` Pkarr or custom relay with zero port forwards).
  2. **Offline QR Code SVG:** Scannable offline via `GET /api/mesh/files/{filename}/qr?mode=blob` (downloadable SVG).
  3. **Optional Captive `/drop` HTTP Link:** When the operator explicitly publishes a time-bounded manifest (expanding `MissionManifestPack.format` to allow `"any"` / MIME alongside existing map formats), generates a `/drop/<manifest_root>` link for browsers/phones without a mesh client on the local LAN/hotspot.
  4. **Signed Catalog Entry JSON:** Copyable snippet ready to paste into a community `SignedBootstrapCatalog` / `SignedReleaseCatalog`.
- **Planned CLI Convenience Subcommands:**
  - `nosignalmesh-node add <path> [--title ...] [--desc ...] [--tags a,b] [--visibility link_only|catalog]`
  - `nosignalmesh-node share <filename-or-root> [--qr-svg out.svg]`
  - `nosignalmesh-node pull <nosignalmesh://ticket> [--out <dir>]`

---

## 4. Tier 2 Plan: 3-Layer Zero-Central-Server Discovery

Because NoSignalMesh is designed to survive without centralized infrastructure, content discovery ("finding files you don't already have a ticket for") should **never** depend on a single central search server. Instead, Tier 2 layers three complementary mechanisms directly on top of primitives already compiled into `nosignalmesh-node`:

### Layer 1 — Ed25519-Signed Static/Git Community Catalogs (Immediate Reuse)

- **Mechanism:** Extend `BootstrapEntry` / `ReleasePackEntry` (`ticket.rs`) with optional `title`, `description`, `category`, `tags`, and `mime_type` fields. Any community, club, or publisher hosts a static Ed25519-signed JSON catalog (`nosignal.deltas.v1` or `openmapzim.bootstrap.v1`) on GitHub, Forgejo, Cloudflare Pages, S3, or a USB drive.
- **Trust & Verification:** Reuses `CatalogTrustPolicy` (`trusted_publisher_keys`, anti-rollback `catalog_seq`, `expires_at`, zero-IP invariant). Users subscribe by pasting a catalog URL or scanning a `nosignalmesh://catalog?url=...&pubkey=...` QR.
- **Best For:** Official map packs, curated knowledge libraries, local prepper/ham/SAR groups, and verifiable community directories.

### Layer 2 — Opt-In Topic `iroh-gossip` Catalog Channels (Live Peer Discovery)

- **Mechanism:** Reuse `MeshRouter.gossip` (`iroh-gossip`) with deterministic channel topic IDs:
  - `TopicId = BLAKE3("nosignalmesh:catalog:v1:" || normalized_channel_name)` (e.g., `public-commons`, `ham-radio`, `field-manuals`, or any private group channel string).
  - Nodes with `visibility == "catalog"` and `network_mode == InternetMesh` (strictly disabled in `Airgapped` and `Metered`) periodically broadcast compact (`<= 1 KiB`) Ed25519-signed `CatalogAnnounce` frames: `{ schema, channel, endpoint_id, relay_url, blake3_root, size_bytes, filename, title, description, category, tags, mime_type, published_at, ttl_s, signature }`.
- **Local Search Index:** Subscribed nodes verify the Ed25519 signature against `endpoint_id`, drop oversized/malformed/expired frames, and upsert into a bounded `redb` table (`MAX_CATALOG_ITEMS = 10_000`, TTL-pruned, per-publisher rate limit). The `/mesh/` **Discover** tab searches this local `redb` cache instantaneously offline or online and offers one-click **Pull** via `POST /api/mesh/bootstrap/import`.
- **Bootstrap:** Channel subscribers seed their gossip mesh from already-known peers, subscribed Layer 1 catalog `bootstrap_peers`, or an optional lightweight public community bootstrap peer list.
- **Best For:** Live, serverless discovery of what peers on a topic are actively seeding right now.

### Layer 3 — Shared `iroh-docs` Team & Club Catalog Replicas (Offline-Tolerant CRDT)

- **Mechanism:** Reuse `iroh-docs` (already in `Cargo.toml` and `private_sync.rs`) to let teams, families, clubs, or regional networks create a shared catalog replica (`nosignalmesh.catalog-doc.v1`):
  - Keys: `<blake3_root>` -> Values: signed `nosignalmesh.item-meta.v1` + `nosignalmesh://blob/...` ticket (or tombstone on unshare).
  - Invite peers via an `iroh-docs` read-only or read-write ticket / QR.
- **Why Both Layer 2 and Layer 3:** Pure `iroh-gossip` is ephemeral — peers offline during an announcement miss it until the next rebroadcast. `iroh-docs` provides persistent CRDT set reconciliation whenever intermittently connected nodes reunite (over WAN or local LAN).

---

## 5. Security, Privacy & Abuse Guardrails

1. **Private Data Hard Exclusion:** `personal_tracks*` and `private-tracks/` remain hard-blocked at upload, directory scan, inventory, metadata, `/drop`, and catalog export layers.
2. **Opt-In Catalog Visibility:** Files default to `visibility: "link_only"`. Nothing is announced to gossip channels or shared docs unless the operator explicitly marks an item `"catalog"` and subscribes to a channel.
3. **Zero-IP Invariant:** Tickets, signed catalogs, and gossip `CatalogAnnounce` records never embed raw private or public IP literals (`url_host_is_ip_literal()` rejected); peers dial via `EndpointId` + relay/Pkarr lookup.
4. **Zero Execution & Safe Serving:** Arbitrary files are stored and served strictly as opaque bytes (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff` on `/drop/file/*`); `/mesh/` never executes or renders untrusted uploaded content inline.
5. **Bounded Local Resources:** Gossip/docs discovery tables in `redb` enforce strict entry caps, payload size caps (`<= 1 KiB` announce, `<= 4 KiB` metadata), Ed25519 signature verification, and per-`EndpointId` rate limits to prevent catalog spam/flooding.
6. **Bandwidth & Mode Respect:** Discovery traffic and arbitrary-file pulls inherit all existing `PolicyEngine` caps, UTC quotas, IANA schedules, LEDBAT backoff, LAN exemption, and `507 STORAGE_BUDGET_EXCEEDED` guards.

---

## 6. Phased Delivery & Verification Gates

- **Phase A (Completed with this doc):** Document the verified `v0.1.0` reality and align Operator Console (`site/mesh/`) copy & docs so users understand the format-agnostic core, exact current upload/indexing limits, and n0/self-hosted/LAN relay architecture.
- **Phase B (Tier 1 Rust + UI PR):** Implement safety-denylist upload, universal `BlobStore` auto-indexing, generic inventory + QR support, `file_metadata.json` (`PUT /api/mesh/files/{filename}/metadata`), and `/mesh/` Describe + Share modal. Gate with Rust unit tests (`storage_mgr`, `zim_scan`, `qr_svg`, `sidecar`) and Playwright E2E (`test_mesh_file_tool_and_charts.py`, `test_mesh_qr_and_auth.py`).
- **Phase C (Tier 2 Discovery PR):** Extend `BootstrapEntry` with metadata fields, add opt-in `iroh-gossip` channel subscriptions backed by bounded `redb` search, add `iroh-docs` shared team catalog replicas, and expose a **Discover** panel in `/mesh/`. Gate with multi-node offline Rust integration tests and zero-leak `airgapped`/`metered` assertions.
