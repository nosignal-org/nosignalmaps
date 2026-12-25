# NoSignalMesh — Privacy-Preserving Co-Signed-Receipt Seeder Leaderboard Specification

- **Document Status:** Canonical v1.0 (`nosignalmesh.leaderboard.v1`)
- **Covers:** Opt-in unlinkable `leaderboard_keypair`, `BLAKE3("nosignal-lid-v1:" || leaderboard_pubkey)[:12]` LID & deterministic callsigns, `/nosignalmesh/receipt/1` ALPN (`140`-byte `NSR1` `16 KiB` BAO milestone receipts), backward-compatible `/nosignalmesh/bao-range/1` spot-check rarity weighting, serverless Cloudflare Worker + D1 + Basin Pipelines R2 Parquet blueprint (`deploy/leaderboard-worker/`), ephemeral daily-salted HMAC-SHA256 ASN diversity, `1×` per-pack caps, DuckDB/SQLite anti-cheat audit (`audit.sql` + `scripts/leaderboard_audit.py`), and cryptographic handle/swag claiming (`nosignalmesh-node claim-sign`).
- **Companion Docs:** [Validation Specification (`SEEDER_LEADERBOARD_VALIDATION_SPEC.md`)](SEEDER_LEADERBOARD_VALIDATION_SPEC.md) · [Brand Architecture (`BRAND_ARCHITECTURE.md`)](BRAND_ARCHITECTURE.md) · [Seed-Gate Specification (`SEED_GATE_SPEC.md`)](SEED_GATE_SPEC.md)

---

## 1. Architecture & Privacy Invariants

The NoSignalMesh Seeder Leaderboard measures verified community seeding contribution without exposing node network identities, raw IP addresses, or shipping PII:

1. **Strict Opt-In & Air-Gap Default (`leaderboard_opt_in = false`):**
   - `PolicyConfig.leaderboard_opt_in` defaults to `false` (and deserializes cleanly when omitted from existing `mesh_config.json` files).
   - Active leaderboard telemetry and receipt advertisement are gated by:
     `is_leaderboard_active() = leaderboard_opt_in && network_mode == NetworkMode::InternetMesh && relay_mode == RelayModeConfig::Default`
   - Whenever `is_leaderboard_active()` is `false` (opt-out, `Airgapped`, `LanMdns`, `Metered`, or `RelayMode::Disabled`), `nosignalmesh-node` emits **zero** outbound leaderboard HTTP requests and **never** advertises `seeder_lid` or `leaderboard_pubkey` to peers.
2. **Unlinkable Ed25519 Identity (`leaderboard_key.json`):**
   - Opt-in nodes persist an isolated Ed25519 keypair in `<state_dir>/leaderboard_key.json` (`LeaderboardIdentity::load_or_create`), asserted strictly distinct from both `node_key.json` (`EndpointId`) and `private_sync_key.json`.
   - Public leaderboard IDs (`lid`) and deterministic callsigns derive exclusively from `leaderboard_pubkey` (`32` bytes):
     - `lid_bytes = BLAKE3("nosignal-lid-v1:" || leaderboard_pubkey_32bytes)[0..12]` (`24` lowercase hex chars)
     - `callsign = "<Adjective>-<Noun>-<LID_TAIL_4HEX>"` (e.g., `Ridge-Relay-7F9A`)
3. **Zero Arrow / Parquet / Vector Inside the Edge Seeder Binary:**
   - `rust/openmapzim-iroh` (`nosignalmesh-node`) MUST NOT depend on `arrow`, `parquet`, `polars`, `duckdb`, or `vector`.
   - Edge nodes flush compact signed receipts over HTTPS JSON batches; Apache Parquet formatting and analytical anti-cheat queries live strictly in the serverless Cloudflare Basin Pipeline + R2 tier and offline audit tooling.
4. **Zero Raw IP Persistence & Zero Shipping PII:**
   - Neither D1 (`schema.sql`) nor R2 Parquet (`pipeline_sink.json`) ever stores raw client IPs, `EndpointId`s, email addresses, or physical shipping addresses.
   - Network diversity uses an ephemeral daily-salted HMAC-SHA256 digest of the caller ASN (`HMAC(HMAC(DAILY_ASN_SALT, YYYYMMDD), asn_string)`), rotating daily at `00:00 UTC`.

---

## 2. Wire Protocols & Binary Receipt Frame (`NSR1`)

### 2.1 Backward-Compatible `/nosignalmesh/bao-range/1`

`BaoRangeHandler` preserves its existing `49`-byte request (`[root:32][offset:8][len:8][priority:1]`) and `17`-byte response (`[status:1][total_size:8][payload_len:8]`) + BAO slice untouched for full wire compatibility with swarm transfers and Seed-Gate Proof-of-Seeding audits.

### 2.2 Dedicated `/nosignalmesh/receipt/1` ALPN (`NOSIGNAL_RECEIPT_ALPN`)

When `is_leaderboard_active() == true`, `MeshRouter` multiplexes `/nosignalmesh/receipt/1` (returning explicit opt-out close when inactive):

1. An opt-in seeder provides its `{ seeder_lid, leaderboard_pubkey }` attestation only when active.
2. After a downloader verifies a `16 KiB` (`16,384`-byte) BAO chunk-group milestone over `/nosignalmesh/bao-range/1`, an opt-in downloader signs and returns `{ downloader_pubkey, receipt_frame_140b }`.
3. Seeders queue up to `MAX_PENDING_RECEIPTS = 4096` receipts in `<state_dir>/leaderboard_receipts.json` and batch-submit them periodically (`15–60 min`) to `POST /v1/receipts/batch`.

### 2.3 Fixed `140`-Byte Receipt Frame Layout (`NSR1`)

| Offset | Length | Field | Encoding / Invariant |
| :--- | :---: | :--- | :--- |
| `0..4` | `4 B` | `magic` | ASCII `"NSR1"` (`0x4E 0x53 0x52 0x31`) |
| `4..16` | `12 B` | `seeder_lid` | `BLAKE3("nosignal-lid-v1:" \|\| seeder_lb_pubkey)[0..12]` |
| `16..28` | `12 B` | `downloader_lid` | `BLAKE3("nosignal-lid-v1:" \|\| downloader_lb_pubkey)[0..12]` (`!= seeder_lid`) |
| `28..60` | `32 B` | `pack_blake3_root` | Target archive `BLAKE3` root hash |
| `60..68` | `8 B` | `verified_bytes` | `u64` little-endian (`> 0`, exact multiple of `16,384` bytes) |
| `68..76` | `8 B` | `hour_epoch` | `u64` little-endian (`floor(unix_timestamp_s / 3600)`) |
| `76..140` | `64 B` | `sig_downloader` | Ed25519 signature by downloader `leaderboard_keypair` over `frame[0..76]` |

---

## 3. Serverless Cloudflare Worker, D1 & R2 Parquet Blueprint (`deploy/leaderboard-worker/`)

### 3.1 Bindings & Toolchain (`wrangler.toml`, `package.json`, `tsconfig.json`)

- **Bindings:** D1 (`DB`), R2 (`PARQUET_BUCKET`), Cloudflare Basin Pipeline (`RECEIPT_PIPELINE`), and secret `DAILY_ASN_SALT` (plus optional `SPOT_CHECK_BEARER_TOKEN`). No Cloudflare Account IDs or secrets are stored in source control.
- **Zero `node_modules/`:** `deploy/leaderboard-worker/package.json` declares `"dependencies": {}` and `"devDependencies": {}`. Type checking runs via `../../viewer/node_modules/.bin/tsc --noEmit -p tsconfig.json` using erasable TypeScript (`ES2022`, `erasableSyntaxOnly: true`) and local ambient types in `src/env.d.ts`, and offline tests execute under Node 22 (`node --test test/worker.test.mjs`) backed by `node:sqlite`.

### 3.2 HTTP API Surface (`src/index.ts`)

| Endpoint | Method | Purpose & Validation Rules |
| :--- | :---: | :--- |
| `/v1/health` | `GET` | Returns service readiness metadata (`nosignalmesh-leaderboard-worker`). |
| `/v1/receipts/batch` | `POST` | Parses `140 B` `NSR1` frames, verifies `downloader_lid` (`BLAKE3`) and Ed25519 `sig_downloader`, rejects `seeder_lid == downloader_lid` and non-`16 KiB` multiples, enforces `(seeder_lid, downloader_lid, pack_blake3_root, hour_epoch)` dedup and `1×` per-pack cap (`<= pack_size_bytes`), computes daily-salted `asn_hmac`, updates D1 `seeders`/`receipts_dedup`/`pack_caps`, and forwards zero-PII records to `RECEIPT_PIPELINE`. |
| `/v1/leaderboard` | `GET` | Returns ranked seeders (`seeder_lid`, `callsign`, `claimed_handle`, `verified_bytes_total`, `weighted_score`, `unique_downloaders`, `unique_asn_hmacs`). |
| `/v1/claim/challenge` | `GET` | Issues a single-use cryptographic `nonce` (`600 s` TTL) for `"nosignal-claim-v1:<nonce>\0<handle>"`. |
| `/v1/claim/verify` | `POST` | Verifies Ed25519 signature over `"nosignal-claim-v1:" \|\| nonce \|\| "\0" \|\| handle`, marks `nonce` used, and binds `handle` (`^[A-Za-z0-9_-]{3,32}$`) in `claims`. |
| `/v1/spot-check/record` | `POST` | Records `/nosignalmesh/bao-range/1` availability spot-checks (`bao_spot_checks`, `packs_catalog`) and updates rarity multipliers (`clamp(1.0 + 1.0 / max(1, verified_seeder_count), 1.0, 2.5)` when `passed`). |

### 3.3 R2 Parquet Sink Blueprint (`pipeline_sink.json`)

Cloudflare Basin Pipelines ingests JSON records from `RECEIPT_PIPELINE` and writes `zstd`-compressed Apache Parquet / Iceberg files to `nosignalmesh-leaderboard-parquet` using Hive date/hour partitioning (`receipts/dt=${dt}/hr=${hr}/`, `dt = YYYY-MM-DD`, `hr = HH`) with an explicit zero-PII column contract (`raw_ip_persisted: false`, `pii_fields_allowed: false`).

---

## 4. Local Anti-Cheat Audit (`audit.sql` & `scripts/leaderboard_audit.py`)

Before monthly handle rewards or swag fulfillment, `scripts/leaderboard_audit.py` validates `pipeline_sink.json` and runs the canonical SQL queries in `deploy/leaderboard-worker/audit.sql` (using `duckdb` when available, or executing the exact SQL statements from `audit.sql` inside stdlib `sqlite3` against `receipts_parquet`):

1. **`closed_loop_clusters`:** Flags reciprocal `A <-> B` seeding pairs, seeders with `< 3` unique `downloader_lid`s, or seeders receiving `> 60%` of credited bytes from a single `downloader_lid`.
2. **`pack_cap_violations`:** Flags any `(seeder_lid, downloader_lid, pack_blake3_root)` tuple where cumulative `verified_bytes` or `credited_bytes` exceeds `pack_size_bytes`.
3. **`sybil_asn_bursts`:** Flags `>= 3` distinct `downloader_lid`s sharing an identical daily-salted `asn_hmac` targeting the same `seeder_lid`.

---

## 5. Cryptographic Handle & Swag Claiming (`claim-sign`)

Operators claim a public handle without user accounts or telemetry PII:

1. Client fetches a short-lived `nonce` from `GET /v1/claim/challenge`.
2. Operator signs locally via CLI (`nosignalmesh-node claim-sign <nonce> [--handle <name>] [--state-dir <dir>] [--json]`) or sidecar (`POST /api/leaderboard/claim-sign`), producing an Ed25519 signature over UTF-8 `"nosignal-claim-v1:" || nonce || "\0" || handle` using `leaderboard_key.json` (never touching `node_key.json`).
3. Portal submits `{ leaderboard_pubkey, nonce, handle, signature }` to `POST /v1/claim/verify`; any optional swag-fulfillment form lives strictly outside the telemetry database and is purged after shipment.
