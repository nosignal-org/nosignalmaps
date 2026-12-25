# TerraZIM / OpenMapZIM — Proof-of-Seeding R2 Seed-Gate Technical Specification

- **Document Status:** Canonical v1.0 (`openmapzim.seed-gate.v1`)
- **Covers:** Coordinator HTTP lease API (`nosignalmesh-node` / legacy `openmapzim-node`), Ed25519 `EndpointId` request authentication, 3-stage Proof-of-Seeding state machine over `/nosignalmesh/bao-range/1` (legacy `/openmapzim/bao-range/1`), local AWS SigV4 R2 presigner (`nosignalmesh-seed-private`, prefix `packs/maps/terrain/2026-12`), 3-tier download waterfall, and `scripts/sync_drive_to_nas_and_r2.sh` staging contract.
- **Companion Docs:** [PRD & Implementation Plan (`SEED_GATE_PRD_AND_PLAN.md`)](SEED_GATE_PRD_AND_PLAN.md) · [Validation Specification (`SEED_GATE_VALIDATION_SPEC.md`)](SEED_GATE_VALIDATION_SPEC.md) · [Mesh API Spec (`MESH_API_SPEC.md`)](MESH_API_SPEC.md) · [Live Mesh Spec (`IROH_LIVE_MESH_SPEC.md`)](IROH_LIVE_MESH_SPEC.md)

---

## 1. Architecture & Identity Invariants

The Seed-Gate control plane runs inside the existing `openmapzim-node` coordinator alongside `/api/mesh/*`. It reuses the exact identity, zero-IP transport, and BAO range primitives implemented in `rust/openmapzim-iroh/`:

- **Ed25519 `EndpointId` (`rust/openmapzim-iroh/src/ticket.rs`):** Every node persists a public mesh keypair (`NodeIdentity::load_or_create_public` -> `node_key.json`), distinct from `private_sync_key.json`. Its 32-byte Ed25519 public key encoded as `64` lowercase hex characters is its `endpoint_id`.
- **Zero-IP `openmapzim.bootstrap.v1` invariant:** `verify_bootstrap_catalog()` rejects any `TransportAddr::Ip(_)` inside `bootstrap_peers[].endpoint_addr` and any IP-literal host in `relay_url` (`url_host_is_ip_literal`). Seed-Gate MUST NEVER emit R2 bucket URLs, presigned URLs, or private/public IP literals into `openmapzim.bootstrap.v1`, `openmapzim://blob/...` tickets, QR payloads, or public `/api/catalog.json` responses.
- **Live Proof-of-Seeding ALPN (`rust/openmapzim-iroh/src/router.rs`):** Audits dial the requester's zero-IP `EndpointAddr` (via `RelayUrl` or NAT hole-punching) using `BAO_RANGE_ALPN = b"/openmapzim/bao-range/1"` and verify `16 KiB` BAO chunk groups against the pack's 32-byte `BLAKE3` root.
- **No Cloudflare Worker & no coordinator proxying:** `openmapzim-node` computes AWS SigV4 presigned `GET` URLs locally in-process and returns JSON metadata only. Map bytes flow directly from `nosignalmesh-seed-private` to the leased seeder node.

### Configuration Constants & Defaults

| Constant / Env Var | Default | Hard Bound | Description |
| :--- | :--- | :--- | :--- |
| `R2_BUCKET_NAME` | `nosignalmesh-seed-private` | Private bucket only | Target private Cloudflare R2 bucket name (`r2.dev` public access disabled). |
| `R2_PRESIGN_EXPIRES_S` | `900` (`15 min`) | `<= 900` | Maximum `X-Amz-Expires` TTL on every presigned `GET` URL. |
| `R2_STARTER_LEASE_TTL_S` | `1800` (`30 min`) | `900..1800` (`15–30 min`) | Starter Lease reservation window for a node's first single pack. |
| `R2_MAX_VERIFIED_SEEDERS_PER_PACK` | `10` | `>= 1` | Swarm-saturation threshold triggering `403 swarm_healthy` auto-shutoff. |
| `SEED_GATE_REPLAY_WINDOW_S` | `60` | `<= 60` | Maximum allowed `|server_utc - timestamp_utc|` clock skew and nonce freshness window. |
| `SEED_GATE_AUDIT_CHUNK_COUNT` | `3` | `2..3` | Number of random `16 KiB` BAO chunk groups checked during Proof-of-Seeding audit. |
| `SEED_GATE_AUDIT_TIMEOUT_S` | `5.0` | `< 5.0` | Hard end-to-end deadline for a live `/openmapzim/bao-range/1` Proof-of-Seeding audit. |
| `SEED_GATE_TOKEN_QUOTA_BYTES_30D` | Operator-defined | `>= 0` (`0` = unlimited) | Optional rolling 30-day leased byte cap per `OPENMAPZIM_SEED_TOKEN`. |

---

## 2. Ed25519 Signed Lease Request Schema

Every `POST /api/seed-gate/lease` request MUST be signed by the requesting node's public mesh Ed25519 `NodeIdentity` (`node_key.json`):

```json
{
  "endpoint_id": "a1b2c3...64 lowercase hex chars...",
  "timestamp_utc": "2026-12-18T19:30:00Z",
  "nonce": "8f4b2c1d9e0a7b6c5d4e3f2a1b0c9d8e",
  "network_mode": "internet_mesh",
  "relay_mode": "default",
  "requested_filename": "terrazim_us-ut-zion.zim",
  "requested_blake3_root": "7a7a7a...64 lowercase hex chars...",
  "invite_token": "optional-operator-seed-token",
  "relay_url": "https://relay.example.org",
  "signature_alg": "ed25519",
  "signature": "012345...128 lowercase hex chars (64-byte signature)..."
}
```

### Field Validation & Canonical Signing Rules

| Field | Type | Required | Rules |
| :--- | :--- | :--- | :--- |
| `endpoint_id` | `string` | Yes | `64` lowercase hex chars decoding to a valid 32-byte Ed25519 verifying key. |
| `timestamp_utc` | `string` | Yes | RFC 3339 / ISO-8601 UTC timestamp (`Z` or `+00:00`). Requests where `|now_utc - timestamp_utc| > 60s` are rejected (`401 replay_detected` or `400` if unparseable). |
| `nonce` | `string` | Yes | `16–128` URL-safe/hex characters unique per `(endpoint_id, nonce)`. Coordinator caches seen nonces for at least `120 s` (`2 × replay_window`); duplicates fail with `401 replay_detected`. |
| `network_mode` | `string` | Yes | Must be `"internet_mesh"`. `"metered"` (and mobile/cellular clients) are rejected with `403 metered_not_allowed`. |
| `relay_mode` | `string` | Yes | Must be `"default"`. Any value `!= "default"` (e.g., `"disabled"`) is rejected with `403 metered_not_allowed`. |
| `requested_filename` | `string` | Yes | Safe basename (no `/`, `\`, or `..`). Must match an indexed archive in the Seed-Gate manifest. |
| `requested_blake3_root` | `string` | Yes | `64` lowercase hex chars matching the manifest's 32-byte `BLAKE3` root for `requested_filename`. |
| `invite_token` | `string \| null` | Optional | Mapped against configured `OPENMAPZIM_SEED_TOKEN` allowlist when token gating is enabled. Revoked tokens return `403 token_revoked`; exhausted 30-day quota returns `429 quota_exceeded`. |
| `relay_url` | `string \| null` | Optional | HTTPS relay URL used for zero-IP dialing; MUST NOT embed an IPv4/IPv6 literal (`url_host_is_ip_literal`). |
| `signature_alg` | `string` | Yes | Must equal `"ed25519"`. |
| `signature` | `string` | Yes | `128` lowercase hex chars (`64` bytes) over the canonical UTF-8 JSON serialization of the payload object excluding `signature_alg` and `signature` (sorted keys, compact separators `,` and `:`, matching `sign_bootstrap_catalog` / `verify_bootstrap_catalog` semantics). |

---

## 3. HTTP API Contracts (`openmapzim-node`)

All responses return `Content-Type: application/json; charset=utf-8` and `Cache-Control: no-store`.

### 3.1 `POST /api/seed-gate/lease`

Evaluates identity, replay freshness, metered/relay eligibility, token quota/revocation, swarm saturation, and the 3-stage Proof-of-Seeding state machine before issuing a single-object SigV4 presigned `GET` URL.

**Success Response — `200 OK` (Lease Granted):**

```json
{
  "schema": "openmapzim.seed-gate.v1",
  "status": "granted",
  "stage": "starter_lease",
  "lease_id": "sg_01jfd7m2k9p4r8t1v3x5z7",
  "endpoint_id": "a1b2c3...64 hex...",
  "requested_filename": "terrazim_us-ut-zion.zim",
  "requested_blake3_root": "7a7a7a...64 hex...",
  "size_bytes": 23068672,
  "presigned_url": "https://<account>.r2.cloudflarestorage.com/nosignalmesh-seed-private/packs/maps/terrain/2026-12/terrazim_us-ut-zion.zim?X-Amz-Algorithm=AWS4-HMAC-SHA256&...&X-Amz-Expires=900&X-Amz-Signature=...",
  "http_method": "GET",
  "expires_in_seconds": 900,
  "expires_at_utc": "2026-12-18T19:45:00Z",
  "starter_window_expires_at_utc": "2026-12-18T20:00:00Z",
  "audit_required_before_next_pack": true,
  "verified_seeders_count": 3,
  "saturation_threshold": 10,
  "quota_remaining_bytes_30d": 536847843328
}
```

*Notes:*
- `stage` is `"starter_lease"` for a node's first un-audited pack (limited to **1 pack**; `starter_window_expires_at_utc` is `15–30 min` from grant) or `"verified_seeder"` once at least one live Proof-of-Seeding audit has passed.
- `presigned_url` is strictly single-object `GET` with `X-Amz-Expires <= 900`. A client inside an active `30 min` starter window may re-request a refreshed URL for the **same** pack once if its initial `900 s` URL expires mid-transfer.
- Companion `.zim.idx` sidecars are requested as a paired metadata entry or fetched directly from the Iroh swarm / `archive.org` (never bulk-leased before `.zim` integrity verification).

**Swarm-Healthy Cutoff Response — `403 Forbidden`:**

```json
{
  "schema": "openmapzim.seed-gate.v1",
  "status": "denied",
  "reason": "swarm_healthy",
  "message": "Pack already has 10 verified seeders; join the Iroh swarm instead.",
  "requested_filename": "terrazim_us-ut-zion.zim",
  "requested_blake3_root": "7a7a7a...64 hex...",
  "verified_seeders_count": 10,
  "saturation_threshold": 10,
  "active_peers": [
    {
      "endpoint_id": "111111...64 hex...",
      "short_id": "111111111111",
      "relay_url": "https://relay.example.org",
      "alpn": "/openmapzim/bao-range/1",
      "last_audit_utc": "2026-12-18T19:28:12Z"
    }
  ]
}
```

*(Note: `active_peers` obeys the zero-IP invariant — zero IP literals, zero R2 URLs.)*

### 3.2 `GET /api/seed-gate/status`

Returns public operational telemetry for `/mesh/` dashboards and waterfall clients without exposing credentials, bucket URLs, presigned links, or raw peer IPs.

**Success Response — `200 OK`:**

```json
{
  "schema": "openmapzim.seed-gate.v1",
  "r2_enabled": true,
  "bucket_name": "nosignalmesh-seed-private",
  "presign_max_expires_s": 900,
  "saturation_threshold": 10,
  "starter_lease_ttl_s": 1800,
  "audit_alpn": "/openmapzim/bao-range/1",
  "audit_chunk_count": 3,
  "audit_timeout_s": 5.0,
  "packs": [
    {
      "filename": "terrazim_us-ut-zion.zim",
      "blake3_root": "7a7a7a...64 hex...",
      "size_bytes": 23068672,
      "verified_seeders_count": 3,
      "swarm_healthy": false,
      "r2_leases_active": 1,
      "r2_bytes_leased_30d": 69206016,
      "archive_org_available": true
    }
  ]
}
```

---

## 4. Error Matrix & Machine-Readable `reason` Codes

Every error response returns `{ "schema": "openmapzim.seed-gate.v1", "status": "denied"|"error", "reason": "<code>", "message": "..." }`:

| HTTP Status | `reason` Code | Trigger Condition | Client Action |
| :--- | :--- | :--- | :--- |
| **`400 Bad Request`** | `invalid_request` | Malformed JSON, missing required field, unsafe filename (`/`/`\`/`..`), non-64-hex `endpoint_id`/`blake3_root`, IP-literal `relay_url`, or unparseable `timestamp_utc`. | Fix request payload; do not retry unchanged. |
| **`401 Unauthorized`** | `invalid_signature` | `signature_alg != "ed25519"`, invalid hex length, or Ed25519 signature verification failed against canonical payload and `endpoint_id`. | Re-sign canonical payload using `node_key.json`. |
| **`401 Unauthorized`** | `replay_detected` | Duplicate `(endpoint_id, nonce)` observed within cache TTL **or** clock skew `|now_utc - timestamp_utc| > 60s`. | Sync UTC clock via NTP, generate a fresh nonce, and re-sign. |
| **`403 Forbidden`** | `metered_not_allowed` | `network_mode == "metered"` (or mobile/non-`internet_mesh` mode) **or** `relay_mode != "default"`. | Skip Tier 2 R2; use Tier 1 Iroh swarm or Tier 3 `archive.org`. |
| **`403 Forbidden`** | `token_revoked` | Supplied `invite_token` has been explicitly revoked or is not on the enabled allowlist. | Stop R2 requests; notify operator or fall back to Tier 1/3. |
| **`403 Forbidden`** | `seeder_audit_failed` | Stage 2 live `/openmapzim/bao-range/1` Proof-of-Seeding audit failed (timeout `>= 5 s`, stopped container, deleted blob, corrupted `16 KiB` chunk group, or zero upload cap). | Fix local seeder availability/upload cap before requesting more packs. |
| **`403 Forbidden`** | `swarm_healthy` | Pack has `>= R2_MAX_VERIFIED_SEEDERS_PER_PACK` (`10`) currently verified seeders. Includes zero-IP `active_peers` list. | Join Tier 1 Iroh swarm using returned `active_peers`. |
| **`404 Not Found`** | `pack_not_found` | `requested_filename` or `requested_blake3_root` does not match an active pack in the Seed-Gate manifest (or root mismatch). | Refresh catalog metadata and retry if valid. |
| **`429 Too Many Requests`** | `quota_exceeded` | Per-token 30-day leased byte cap reached (`OPENMAPZIM_SEED_TOKEN` volume budget exhausted). | Wait for rolling 30-day reset or fall back to Tier 1/3. |
| **`503 Service Unavailable`** | `seeder_unreachable` | Stage 1 live Iroh QUIC dial reachability check failed before granting Starter Lease (NAT/relay unreachable or sidecar offline). | Verify `openmapzim-iroh` is running with `relay_mode = "default"` and retry. |
| **`503 Service Unavailable`** | `seed_gate_disabled` | R2 credentials (`CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_R2_ACCESS_KEY_ID`, `CLOUDFLARE_R2_SECRET_ACCESS_KEY`) are not configured or R2 Seed-Gate has been sunset. | Fall back immediately to Tier 1 Iroh swarm or Tier 3 `archive.org`. |

---

## 5. 3-Stage Seed-to-Unlock State Machine

```mermaid
stateDiagram-v2
    [*] --> NewNode: Signed POST /api/seed-gate/lease
    NewNode --> Denied_Policy: metered / relay != default / bad sig / replay / quota / revoked
    NewNode --> Denied_Healthy: verified_seeders >= 10 (403 swarm_healthy)
    NewNode --> ReachabilityCheck: Eligible & pack < 10 verified seeders
    ReachabilityCheck --> Denied_Unreachable: QUIC dial fails (503 seeder_unreachable)
    ReachabilityCheck --> Stage1_StarterLease: QUIC dial OK (1 pack only, 15-30m TTL)
    Stage1_StarterLease --> Stage2_Audit: Requests pack >= 2 (or lease refresh audit)
    Stage2_Audit --> Denied_AuditFail: 2-3 random 16 KiB chunks fail / >= 5s (403 seeder_audit_failed)
    Stage2_Audit --> Stage3_VerifiedSeeder: All BAO chunks match BLAKE3 root (< 5s)
    Stage3_VerifiedSeeder --> LeaseGranted_Next: Pack < 10 verified seeders (X-Amz-Expires <= 900)
    Stage3_VerifiedSeeder --> Denied_Healthy: Pack >= 10 verified seeders (403 swarm_healthy + active_peers)
    LeaseGranted_Next --> Stage2_Audit: Periodic re-audit before subsequent packs
```

### Stage Definitions

1. **Stage 1 — Starter Lease (1 Pack Only, `15–30 min` TTL):**
   - A new `endpoint_id` with zero verified packs may lease **at most 1 pack** to break cold-start.
   - Coordinator performs a **live Iroh QUIC dial reachability check** against the caller's zero-IP `EndpointAddr` (`endpoint_id` + optional `relay_url`) prior to issuing the presigned URL. Unreachable nodes receive `503 seeder_unreachable`.
   - Grants a starter window of `15–30 min` (`R2_STARTER_LEASE_TTL_S = 1800`) backed by an AWS SigV4 `GET` URL clamped to `X-Amz-Expires <= 900` (`15 min`).
   - Requesting any *different* pack before passing Stage 2 triggers the Proof-of-Seeding audit on the starter pack.

2. **Stage 2 — Proof-of-Seeding Audit (`/openmapzim/bao-range/1`):**
   - Coordinator selects **`2–3` cryptographically random `16 KiB` BAO chunk-group offsets** within the node's previously leased pack(s).
   - Coordinator dials the node over ALPN `/openmapzim/bao-range/1` and enforces a strict **`< 5 s` end-to-end timeout**.
   - Every returned chunk group is verified against the pack's **32-byte `BLAKE3` root** (`BLAKE3` Merkle inclusion proof).
   - **Pass:** Node is recorded as a live verified seeder for that pack (`last_audit_utc` updated) and advances to Stage 3 / next pack lease.
   - **Fail:** Triggered by stopped container, deleted blob, corrupted chunk, timeout `>= 5 s`, or zero upload cap (`503`/empty stream). Lease request is rejected with **`403 seeder_audit_failed`** and the node is excluded from `verified_seeders_count`.

3. **Stage 3 — Swarm-Saturation Auto-Shutoff (`R2_MAX_VERIFIED_SEEDERS_PER_PACK = 10`):**
   - Whenever a pack's live verified seeder count reaches **`>= 10`**, R2 leasing for that pack closes automatically.
   - Requests return **`403 Forbidden`** with `reason: "swarm_healthy"` and the `active_peers` list of verified zero-IP peers so the requester seamlessly downloads via the free Iroh swarm.
   - If verified seeders later drop below `10` (e.g., node churn or failed periodic re-audit), the gate re-opens automatically while credentials remain configured and R2 has not been sunset.

---

## 6. Pure Local AWS SigV4 R2 Presigner Specification

The coordinator implements SigV4 query-string presigning purely with standard-library `hmac`, `hashlib`, `urllib.parse`, and `datetime` — zero Cloudflare Worker and zero external S3 SDK required:

- **Endpoint host:** `<CLOUDFLARE_ACCOUNT_ID>.r2.cloudflarestorage.com` (virtual/path-style: `/<bucket>/<object_key>` where `<bucket>` is `nosignalmesh-seed-private` and `<object_key>` follows `packs/maps/terrain/<YYYY-MM>/<filename>`).
- **Method:** Strictly `GET` (never `PUT`, `POST`, `DELETE`, `HEAD` listing, or `ListBucket`).
- **Algorithm:** `AWS4-HMAC-SHA256`.
- **Region & Service:** `region = "auto"`, `service = "s3"`.
- **Credential scope:** `<YYYYMMDD>/auto/s3/aws4_request`.
- **Signed headers:** `host` only (minimal deterministic surface).
- **Payload hash:** `UNSIGNED-PAYLOAD` (standard S3 query presigning).
- **TTL hard clamp:** `expires = max(1, min(int(requested_ttl), 900))` so `X-Amz-Expires` is **always `<= 900`**.
- **Strict isolation:** Presigned URLs are generated on-demand, returned exclusively over TLS to the authenticated Ed25519 caller, never cached in shared responses, never logged in full query-string form, and never written to `openmapzim.bootstrap.v1`, `catalog.json`, or mobile clients.

---

## 7. 3-Tier Client Download Waterfall & Metered Exclusion

Eligible Replica/Seeder Nodes execute a unified 3-tier waterfall sharing one `.data` + `.outboard` + `.bitfield` storage layout and one **32-byte `BLAKE3` root**:

```text
Tier 1: Iroh Swarm (/openmapzim/bao-range/1)
   │    3-phase cooperative scheduler (Random-First -> Rarest-First -> Endgame)
   │    [if pack incomplete / zero live peers / swarm stalled]
   ▼
Tier 2: R2 Seed-Gate (POST /api/seed-gate/lease -> private GET, X-Amz-Expires <= 900)
   │    EXCLUDED when network_mode == "metered" OR relay_mode != "default" OR mobile client
   │    [on 403 swarm_healthy -> retry Tier 1 with returned active_peers]
   │    [on 403 metered_not_allowed / token_revoked / 429 quota_exceeded / 503 seed_gate_disabled]
   ▼
Tier 3: Internet Archive (archive.org <70 GB wave items)
        HTTP Range / .torrent + WebSeed fallback (always free, zero R2 cost)
```

### Shared `.bitfield` + `BLAKE3` Resume Contract
- Every `16 KiB` BAO chunk group fetched from Tier 1, Tier 2, or Tier 3 is verified against the exact same **32-byte `BLAKE3` root** before flipping its bit in `<root>.bitfield`.
- If a download starts on Tier 2 and the `900 s` URL expires or `403 swarm_healthy` triggers midway, resuming on Tier 1 or Tier 3 skips `100%` of already-verified pieces (`0` duplicate downloads).
- **Metered / mobile exclusion:** Any client advertising `network_mode == "metered"` or `relay_mode != "default"` (including cellular/mobile companion builds) skips Tier 2 unconditionally. Server-side validation enforces `403 metered_not_allowed` regardless of client behavior.

---

## 8. Staging & Publishing Workflow (`scripts/sync_drive_to_nas_and_r2.sh`)

Operator ingest from the Google Drive vault onto the Operator NAS and into `nosignalmesh-seed-private` runs via `scripts/sync_drive_to_nas_and_r2.sh`:

1. **Pull to staging:** Sync release artifacts from Google Drive into the isolated staging tree `_drive_staging/<release>/<slug>/` (using Drive's `10 TB/day` download quota at `$0` egress).
2. **Atomic paired hardlinking into flat `downloads/`:**
   - For each `.zim` inside `_drive_staging/<release>/<slug>/`, verify that its companion `<stem>.zim.idx` exists in the same staging directory.
   - Only when **both** `.zim` and `.zim.idx` exist, create atomic same-filesystem hardlinks into the flat `downloads/` directory (zero extra disk duplication, zero partial/unindexed files visible to `openmapzim-node`, `openmapzim-iroh`, or `kiwix-serve`).
3. **Private R2 sync:** Optionally upload paired `.zim` + `.zim.idx` objects to `nosignalmesh-seed-private` (`packs/maps/terrain/2026-12`, no public read ACLs).
4. **Archive.org wave prep:** Group paired archives into `<70 GB` wave manifests for reliable `.torrent` + WebSeed publishing during Phase SG-4.
5. **Safe CLI flags:** Supports `--help` and `--dry-run` (exits `0` without touching the network or requiring R2 environment variables).

### `deploy/replica-node/` Opt-In `seed-bootstrap` Profile

To preserve backward compatibility with existing Replica Node deployments (`deploy/replica-node/docker-compose.yml`), Seed-Gate bootstrapping is gated behind an optional Docker Compose profile named `seed-bootstrap` (mirroring the existing `kiwix` profile pattern):

- Default `docker compose up -d` starts `replica-terrazim-web`, `replica-openmapzim-node`, `replica-openmapzim-iroh`, and `replica-terrazim-slicer` unchanged (zero paid R2 requests).
- Operators opting into cold-start bootstrapping run `docker compose --profile seed-bootstrap up -d`, passing `OPENMAPZIM_SEED_GATE_URL` and optional `OPENMAPZIM_SEED_TOKEN` while keeping `OPENMAPZIM_NETWORK_MODE=internet_mesh` and `OPENMAPZIM_RELAY_MODE=default`.
