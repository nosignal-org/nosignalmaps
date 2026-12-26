# NoSignalMesh Cross-Platform Standalone Binary Specification

- **Document Status:** Canonical v1.0
- **Binary:** `nosignalmesh-node` (legacy alias `openmapzim-iroh`)
- **Schemas Defined:** `nosignal.bootstrap.v1` (verified consumer), `nosignal.catalog.v1` (verified consumer), `nosignalmesh.bootstrap-status.v1`, `nosignalmesh.quickstart.v1`, `nosignalmesh.release-manifest.v1`
- **Companion Docs:** [Plan (`NOSIGNALMESH_BINARY_PLAN.md`)](NOSIGNALMESH_BINARY_PLAN.md) · [Validation Spec (`NOSIGNALMESH_BINARY_VALIDATION_SPEC.md`)](NOSIGNALMESH_BINARY_VALIDATION_SPEC.md) · [BitTorrent Comparison (`NOSIGNALMESH_VS_BITTORRENT.md`)](NOSIGNALMESH_VS_BITTORRENT.md) · [Consolidation Spec (`MESH_CONSOLIDATION_SPEC.md`)](MESH_CONSOLIDATION_SPEC.md) · [Seed-Gate Spec (`SEED_GATE_SPEC.md`)](SEED_GATE_SPEC.md)

---

## 1. Dynamic Zero-Config Bootstrap Discovery (`src/bootstrap_client.rs`)

### 1.1 Discovery Order & Trust Invariant

When resolving the active `nosignal.bootstrap.v1` manifest URL, `nosignalmesh-node` follows this deterministic precedence:

1. Explicit CLI flag `--bootstrap-url <url>` (highest priority; sets `dns_discovery_source = "cli_override"`).
2. Environment variable `NOSIGNAL_BOOTSTRAP_URL` (`dns_discovery_source = "env_override"`).
3. **DNS TXT discovery over HTTPS DoH** for channel:
   - `prod` (default): `_nosignalmesh.nosignalmaps.com`
   - `beta`: `_nosignalmesh-beta.nosignalmaps.com`
   - **Primary transport:** HTTPS DoH JSON (`GET https://cloudflare-dns.com/dns-query?name=<record>&type=TXT`, header `Accept: application/dns-json`, timeout `8 s`). Sets `dns_discovery_source = "doh_json"`.
   - **Fallback transport:** HTTPS DoH RFC 8484 wire format (`GET https://cloudflare-dns.com/dns-query?dns=<base64url-query>` or `POST` with `Content-Type: application/dns-message`, `Accept: application/dns-message`, timeout `8 s`). Sets `dns_discovery_source = "doh_wire"`.
4. Built-in default HTTPS URL (`dns_discovery_source = "default_url"`):
   - `prod`: `https://bootstrap.nosignalmaps.com/v1/bootstrap.json`
   - `beta`: `https://bootstrap.nosignalmaps.com/v1/beta.json`
5. Offline cache fallback (`<state_dir>/bootstrap_cache.json`, `dns_discovery_source = "cache_fallback"`, `stale = true`) if all network paths fail.

> **Hard Security & Zero-IP Catalog Invariant:** DNS discovery and URL overrides can **only** supply a candidate HTTPS URL. They can **never** disable, weaken, or bypass Ed25519 signature verification against the pinned publisher public keys (`DEFAULT_BOOTSTRAP_PUBKEYS`, optionally extended/replaced only by explicit operator CLI `--bootstrap-pubkey` or `NOSIGNAL_BOOTSTRAP_PUBKEY`). This guarantees **Zero-IP signed catalogs & no public DHT broadcast** (preventing passive DHT/catalog IP scraping), while noting that direct QUIC peers still exchange packet-layer IPs during P2P transfers (and relays observe both peers' IPs).

### 1.2 DNS TXT Pointer Format (`nsm1`)

Expected TXT record value (quotes stripped and multi-string TXT chunks concatenated per RFC 1035):

```text
v=nsm1;url=https://bootstrap.nosignalmaps.com/v1/bootstrap.json;pk=<64-lowercase-hex>
```

Parser rules (strict fail-closed):

- Semicolon-delimited `key=value` pairs (ASCII whitespace trimmed around keys/values).
- `v` MUST equal `"nsm1"` (exact).
- `url` is REQUIRED and MUST satisfy:
  - `scheme == "https"` (HTTP, `file://`, etc. rejected)
  - non-empty hostname
  - hostname is NOT an IPv4 or IPv6 literal (`url_host_is_ip_literal` check)
  - hostname does NOT equal or end with `.r2.cloudflarestorage.com` or `.r2.dev`
- `pk` is OPTIONAL hint (`64` lowercase hex chars). It MUST NOT be added to trusted pubkeys. Status payload reports `dns_txt_pk_match`: `true` if `pk` matches a pinned key, `false` if present and mismatched, `null` if absent.
- Duplicate keys or missing `v`/`url` reject the TXT record and fall through cleanly to the next DoH method or default URL (recording a diagnostic string).

### 1.3 `nosignal.bootstrap.v1` Verification Rules (Byte-for-Byte Parity)

Must match `scripts/sign_bootstrap_catalog.py::verify_bootstrap_dict` and `SeedBootstrapVerifier.verify` in `SeedBootstrapClient.swift`:

- **Canonical signing payload:** Parse JSON object, remove top-level keys `"signature_alg"` and `"signature"`, serialize with **recursively sorted object keys**, compact separators (`,` and `:`), UTF-8 encoding, no slash escaping (`\/` forbidden). Use `BTreeMap`-ordered `serde_json::Value` serialization so canonical bytes match Python `json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` and Swift `JSONSerialization` `[.sortedKeys, .withoutEscapingSlashes]` byte-for-byte.
- **Required checks (reject before mutating cache):**
  1. `schema == "nosignal.bootstrap.v1"`
  2. `signature_alg == "ed25519"`
  3. `catalog_seq` is a non-negative integer `>= min_seq` (where `min_seq` is the highest previously verified `catalog_seq` cached for the same `publisher_pubkey`; rollback strictly rejected).
  4. `expires_at` parses as RFC 3339 / ISO-8601 UTC timestamp and `now_utc <= expires_at` (expired manifest rejected on fresh fetch).
  5. `publisher_pubkey` is exactly `64` lowercase hex chars decoding to a valid 32-byte Ed25519 verifying key AND is present in `trusted_pubkeys` (must be non-empty in production; `DEFAULT_BOOTSTRAP_PUBKEYS` compiled in).
  6. `signature` is exactly `128` lowercase hex chars decoding to 64 bytes and passes `ed25519_dalek::VerifyingKey::verify_strict(canonical, &sig)`.
  7. Every entry in `mesh_seeds[]`: `endpoint_id` is `64` lowercase hex chars; if `relay_url` is present and non-empty, it MUST be `https://` with a non-IP-literal host.
  8. If `catalog_url` is present and non-empty: MUST be `https://` and NOT a raw R2 host (`.r2.cloudflarestorage.com`, `.r2.dev`).
  9. If `seed_gate` is present: MUST be an object with `url` passing the same `https://` non-raw-R2 check.
  10. Every entry in `http_mirrors[]`: `url` MUST pass the same `https://` non-raw-R2 check.

### 1.4 Embedded TLS Root Certificates

`reqwest` (`rustls-no-provider`) MUST be configured with `rustls::ClientConfig` using the `ring` crypto provider and compiled-in Mozilla root certificates (`webpki-roots`), ensuring static Linux musl binaries, bare Docker `scratch` containers, and Windows executables verify HTTPS DoH/bootstrap/catalog/mirror connections with zero host CA bundle dependencies.

### 1.5 Local Anti-Rollback Cache (`<state_dir>/bootstrap_cache.json`)

Written atomically (unique temp file + `sync_all()` + rename, graceful `ENOSPC` degradation):

```json
{
  "schema": "nosignalmesh.bootstrap-cache.v1",
  "bootstrap_url": "https://bootstrap.nosignalmaps.com/v1/bootstrap.json",
  "raw_json": "<exact UTF-8 signed JSON string>",
  "bootstrap": { "...verified nosignal.bootstrap.v1..." },
  "catalog_packs": [ "...last fetched nosignal.catalog.v1 packs..." ],
  "dns_discovery_source": "doh_json",
  "dns_txt_url": "https://bootstrap.nosignalmaps.com/v1/bootstrap.json",
  "dns_txt_pk_match": true,
  "fetched_at": "2026-12-22T18:05:12Z"
}
```

- On fresh fetch failure (offline/timeout/upstream 5xx/invalid payload), the existing cache is **never overwritten**.
- In-memory status reports `verified: true`, `stale: true`, `dns_discovery_source: "cache_fallback"`, and `last_error: "<reason>"` when serving a previously verified cached manifest offline.
- If a cached manifest fails cryptographic re-verification on load (disk tampering), it is discarded and ignored.

### 1.6 `DEFAULT_BOOTSTRAP_PUBKEYS`

`src/bootstrap_client.rs` exports:

```rust
pub const DEFAULT_BOOTSTRAP_DNS_PROD: &str = "_nosignalmesh.nosignalmaps.com";
pub const DEFAULT_BOOTSTRAP_DNS_BETA: &str = "_nosignalmesh-beta.nosignalmaps.com";
pub const DEFAULT_BOOTSTRAP_URL_PROD: &str = "https://bootstrap.nosignalmaps.com/v1/bootstrap.json";
pub const DEFAULT_BOOTSTRAP_URL_BETA: &str = "https://bootstrap.nosignalmaps.com/v1/beta.json";
pub const DEFAULT_DOH_ENDPOINT: &str = "https://cloudflare-dns.com/dns-query";
pub const DEFAULT_BOOTSTRAP_PUBKEYS: &[&str] = &[
    // Populated by dns-bootstrap-ops with live 64-hex Ed25519 publisher key
];
```

Rotating homelab sites, relay URLs, R2 Seed-Gate URLs, or HTTP mirrors requires only signing and publishing a new `bootstrap.json` with incremented `catalog_seq` using the offline private key — zero binary rebuilds.

### 1.7 `nosignal.catalog.v1` Consumer Schema

Fetched from verified `bootstrap.catalog_url` (HTTP timeout `15 s`, max response size `8 MiB`, invalid JSON or non-2xx keeps prior cached `catalog_packs` and records `last_error`). Matches `scripts/sign_bootstrap_catalog.py::cmd_build_catalog`:

```json
{
  "schema": "nosignal.catalog.v1",
  "generated_at": "2026-12-22T18:00:00Z",
  "packs": [
    {
      "filename": "nosignal_terrain_us-ut-zion.zim",
      "title": "US UT Zion",
      "region": "us-ut-zion",
      "project": "terrain",
      "url": "https://bootstrap.nosignalmaps.com/packs/nosignal_terrain_us-ut-zion.zim",
      "idx_url": "https://bootstrap.nosignalmaps.com/packs/nosignal_terrain_us-ut-zion.zim.idx",
      "size_bytes": 23068672,
      "tiers": ["contours", "dem"],
      "bounds": [-113.2, 37.1, -112.8, 37.5],
      "tile_count": 1234,
      "sha256": "...",
      "blake3_root": "<64-hex>"
    }
  ]
}
```

---

## 2. Security Boundary: Localhost Trust, LAN Auth & DNS Rebinding

### 2.1 Middleware Evaluation Order (`src/auth.rs`)

Production HTTP serving binds with `axum::serve(listener, app.into_make_service_with_connect_info::<SocketAddr>())` and passes `listen_addr.ip().is_loopback()` into `SidecarState` (`loopback_bound: bool`).

For every incoming request:

1. **DNS Rebinding Gate (applies whenever `state.loopback_bound == true`):**
   - Extract the HTTP `Host` header (or URI authority for HTTP/2).
   - Parse strictly via `is_allowed_loopback_host(raw: &str) -> bool`:
     - Trim whitespace; reject empty, userinfo (`@`), paths (`/`), or multiple `Host` headers.
     - Accept ONLY:
       - `localhost` or `localhost:<port>` (ASCII case-insensitive hostname)
       - `127.0.0.1` or `127.0.0.1:<port>`
       - `[::1]` or `[::1]:<port>`
     - Where `<port>` (if present) is strictly ASCII digits parsing to `1..=65535`.
     - Reject everything else (e.g., `evil.attacker.com:8094`, `127.0.0.1.nip.io:8094`, `192.168.1.10:8094`, `0.0.0.0:8094`, `localhost.localdomain`) with:
       - **Status:** `403 Forbidden`
       - **Body:** `{"error": "Forbidden Host header on loopback listener (DNS rebinding protection).", "code": "HOST_FORBIDDEN"}`
2. **Trust Mode Determination:**
   - If `!state.auth.is_enabled()` (explicit `--auth-disabled` / `NOSIGNAL_AUTH_DISABLED=1`): `trust_mode = "auth_disabled"`, allow request.
   - Else if `state.loopback_bound` AND `peer_addr.is_some_and(|a| a.ip().is_loopback())` AND `is_allowed_loopback_host(host)`:
     - `trust_mode = "localhost_trusted"` -> **bypass admin login** (full local UI & quickstart UX without password prompt).
     - **Fail-closed rule:** If `ConnectInfo<SocketAddr>` is missing in production (non-loopback proxy or misconfigured stack), do NOT bypass auth — treat as `auth_required` unless an explicit unit-test helper sets test state.
   - Else (`0.0.0.0`, `::`, LAN/WAN IP bind, OR non-loopback peer socket):
     - `trust_mode = "auth_required"` -> enforce full PBKDF2-HMAC-SHA256 session cookie (`nosignalmesh_session`, `HttpOnly; SameSite=Strict`) or `Authorization: Bearer <token>`.
     - Note: Binding `0.0.0.0:8094` enforces auth **even when accessed via `http://127.0.0.1:8094/`**, because `state.loopback_bound` is `false`.
3. **Auth-Exempt Paths (unchanged when `auth_required`, still subject to step 1 on loopback bind):**
   - `GET`/`HEAD`: `/`, `/mesh`, `/mesh/*`, `/drop`, `/drop/*`, `/api/mesh/manifests/{root}`
   - Any method (existing): `/api/mesh/health`, `/sidecar/health`, `/metrics`, `/api/mesh/addr`, `/sidecar/addr`, `/sidecar/bootstrap`, `/api/seed-gate/lease`, `/api/mesh/auth/status`, `/api/mesh/auth/login`, `/api/mesh/auth/logout`, `/api/mesh/auth/challenge`, `/api/mesh/auth/verify-key`, `/api/mesh/blobs/{root}/range`
   - **Protected when `auth_required`:** `GET /api/mesh/bootstrap/status`, `POST /api/mesh/bootstrap/refresh`, `POST /api/mesh/quickstart`, plus all existing protected `/api/mesh/*` and `/sidecar/*` operator endpoints.

### 2.2 Additive Fields on `GET /api/mesh/auth/status`

Retains all existing fields (`auth_enabled`, `authenticated`, `username`, `must_change_password`) and adds:

```json
{
  "auth_enabled": true,
  "authenticated": true,
  "username": "admin",
  "must_change_password": false,
  "trust_mode": "localhost_trusted",
  "loopback_bound": true
}
```

Where `trust_mode` is `"localhost_trusted" | "auth_required" | "auth_disabled"`.

---

## 3. HTTP Endpoint Contracts

All JSON responses set `Content-Type: application/json; charset=utf-8` and `Cache-Control: no-store`.

### 3.1 `GET /`, `GET /mesh`, and `GET /mesh/` (Embedded 1-Click Web UI)

Exported from `src/webui.rs`:

```rust
pub const WEBUI_CSP: &str = "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'";

pub async fn handle_webui_index() -> impl IntoResponse { ... }
```

- **Status:** `200 OK`
- **Headers:**
  - `Content-Type: text/html; charset=utf-8`
  - `Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'`
  - `X-Content-Type-Options: nosniff`
  - `Cache-Control: no-store`
- **Body:** `include_str!("../assets/webui.html")` — single self-contained HTML file with:
  - Zero external CDNs, zero external fonts, zero external `<script>`/`<link>`/`<img>` URLs.
  - Clean **NoSignalMesh** branding (zero `TerraZIM` UI copy).
  - Live header status (Node ID, site name, network mode, `Localhost Trusted` vs `Auth Required` pill), login modal + first-boot password change modal.
  - 1-click Quickstart panel: bootstrap status, Refresh button, storage cap slider (`5 GB`–`2000 GB` + `Unlimited`, default `50 GB` = `51200 MiB`), region/pack picker from `catalog_packs`, primary **Start Downloading & Seeding** button.
  - Live swarm/jobs/inventory dashboard polling `/api/mesh/summary`, `/api/mesh/stats`, `/api/mesh/sync/jobs`, `/api/mesh/inventory` every `3 s`, plus inline SVG pairing QR from `GET /api/mesh/qr`.

### 3.2 `GET /api/mesh/bootstrap/status`

Returns current verified bootstrap state, DNS discovery metadata, seeds, Seed-Gate, mirrors, and catalog packs.

**Response — `200 OK`:**

```json
{
  "schema": "nosignalmesh.bootstrap-status.v1",
  "verified": true,
  "stale": false,
  "channel": "prod",
  "catalog_seq": 12,
  "issued_at": "2026-12-22T18:00:00Z",
  "expires_at": "2027-01-21T18:00:00Z",
  "publisher_pubkey": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "bootstrap_url": "https://bootstrap.nosignalmaps.com/v1/bootstrap.json",
  "dns_discovery_source": "doh_json",
  "dns_txt_record": "_nosignalmesh.nosignalmaps.com",
  "dns_txt_url": "https://bootstrap.nosignalmaps.com/v1/bootstrap.json",
  "dns_txt_pk_match": true,
  "mesh_seeds": [
    {
      "endpoint_id": "5962670c17a2ebd99ef29d0130bb64a15e70081adb19ed8aea4880f7beca9104",
      "relay_url": "https://use1-1.relay.iroh.network",
      "role": "seed"
    }
  ],
  "seed_gate": {
    "url": "https://seedgate.nosignalmaps.com",
    "requires_token": false
  },
  "http_mirrors": [
    {
      "id": "archive-org",
      "label": "Archive Org",
      "url": "https://archive.org/download/nosignalmaps",
      "priority": 30
    }
  ],
  "catalog_url": "https://bootstrap.nosignalmaps.com/v1/catalog.json",
  "catalog_packs": [
    {
      "filename": "nosignal_terrain_us-ut-zion.zim",
      "title": "US UT Zion",
      "region": "us-ut-zion",
      "project": "terrain",
      "url": "https://bootstrap.nosignalmaps.com/packs/nosignal_terrain_us-ut-zion.zim",
      "idx_url": "https://bootstrap.nosignalmaps.com/packs/nosignal_terrain_us-ut-zion.zim.idx",
      "size_bytes": 23068672,
      "tiers": ["contours", "dem"],
      "bounds": [-113.2, 37.1, -112.8, 37.5],
      "tile_count": 1234,
      "sha256": null,
      "blake3_root": "7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a"
    }
  ],
  "last_sync_at": "2026-12-22T18:05:12Z",
  "last_error": null
}
```

When no verified manifest has ever been loaded yet: `verified: false`, `catalog_seq: 0`, `mesh_seeds: []`, `seed_gate: null`, `http_mirrors: []`, `catalog_packs: []`, `dns_discovery_source: "none"`, `last_error: "<diagnostic or null>"`.

`dns_discovery_source` enum: `"doh_json" | "doh_wire" | "cli_override" | "env_override" | "default_url" | "cache_fallback" | "none"`.

### 3.3 `POST /api/mesh/bootstrap/refresh`

Triggers an on-demand DNS discovery + manifest fetch + Ed25519 verification + catalog fetch.

- **Request Body (optional JSON):** `{}` or:
  ```json
  {
    "bootstrap_url": "https://bootstrap.nosignalmaps.com/v1/bootstrap.json",
    "channel": "prod"
  }
  ```
  *(Any supplied `bootstrap_url` MUST pass HTTPS / non-IP / non-raw-R2 checks and full Ed25519 verification against pinned pubkeys.)*
- **Success — `200 OK`:** Returns the updated `nosignalmesh.bootstrap-status.v1` JSON object (with `"refreshed": true`).
- **Verification / Validation Failure — `422 Unprocessable Entity`:** `{"error": "...", "code": "BOOTSTRAP_VERIFY_FAILED", "status": <last_known_status>}`. Prior valid cache is untouched.
- **Upstream / Network Failure — `502 Bad Gateway`:** `{"error": "...", "code": "BOOTSTRAP_REFRESH_FAILED", "status": <last_known_status>}`. Prior valid cache is untouched.

### 3.4 `POST /api/mesh/quickstart`

Updates storage budget, optionally enables `internet_mesh` + `relay_mode = "default"`, and enqueues prioritized download jobs from the verified bootstrap catalog.

- **Request Body:**
  ```json
  {
    "storage_cap_gb": 50,
    "selected_packs": ["nosignal_terrain_us-ut-zion.zim"],
    "regions": ["us-ut-zion"],
    "start_seeding": true
  }
  ```
- **Field Rules:**
  - `storage_cap_gb` (`f64`, required): MUST be finite and `>= 0`. `0` means unlimited (`max_storage_mib = 0`). Otherwise uses the binary-unit convention **`max_storage_mib = (storage_cap_gb * 1024.0).round() as u64`** (so default **`50` GB = `51200` MiB**). Invalid/negative/NaN/infinite returns `422 VALIDATION_ERROR`.
  - `selected_packs` (`Option<Vec<String>>`): safe basenames only (no `/`, `\`, `..`, `\0`; invalid returns `422 INVALID_PACK_NAME`). Matched against verified `catalog_packs[].filename`.
  - `regions` (`Option<Vec<String>>`): matched case-insensitively against verified `catalog_packs[].region`, unioned with `selected_packs`.
  - `start_seeding` (`bool`): when `true`, updates policy to `network_mode = "internet_mesh"` and `relay_mode = "default"`, persists `mesh_config.json`, registers verified `mesh_seeds` into `known_peers`, and enqueues background download tasks.
- **Storage Cap Enforcement:**
  - Compute `budget_bytes = max_storage_mib * 1024 * 1024` (when `> 0`) and `used_bytes = blob_store.total_data_bytes()`.
  - When explicit `selected_packs` / `regions` are supplied and `used_bytes + sum(unseeded_selected_sizes) > budget_bytes`: reject with **`507 Insufficient Storage`** (`code: "STORAGE_BUDGET_EXCEEDED"`, including `budget_bytes`, `used_bytes`, `requested_bytes`, `remaining_bytes`) before enqueuing jobs.
  - When neither `selected_packs` nor `regions` is supplied: auto-select verified catalog packs ordered by `(project priority: basemap -> viewer -> other, ascending size_bytes)` that fit within `remaining_bytes`; place any remaining packs in `skipped_over_budget[]`.
- **Per-Pack 3-Tier Download Waterfall:**
  1. **Tier 1 (`iroh_swarm`):** Cooperative P2P swarm over `/nosignalmesh/bao-range/1` using verified `mesh_seeds`.
  2. **Tier 2 (`seed_gate`):** Signed `POST <seed_gate.url>/api/seed-gate/lease` (only when `network_mode == "internet_mesh"` and `relay_mode == "default"`; skipped cleanly on `403 swarm_healthy` / `503 seed_gate_disabled` / missing Seed-Gate).
  3. **Tier 3 (`http_mirror`):** Verified HTTP Range download from `http_mirrors` sorted by ascending `priority`, falling back to `pack.url` (HTTPS, non-raw-R2).
  - Downloaded bytes are verified against `blake3_root` (when present) and/or `sha256` (when present), written into `<downloads_dir>/<filename>`, and imported into the 16 KiB BAO `BlobStore` + `seeded_names` + `seed_gate`.
  - Every job updates a `SyncJobStatus` entry in `SidecarState.sync_jobs` so `GET /api/mesh/sync/jobs` reports live progress, phase, throughput, and errors.
- **Success — `202 Accepted`** (or `200 OK` if `enqueued_count == 0`):
  ```json
  {
    "schema": "nosignalmesh.quickstart.v1",
    "status": "started",
    "max_storage_mib": 51200,
    "storage_cap_gb": 50,
    "network_mode": "internet_mesh",
    "relay_mode": "default",
    "start_seeding": true,
    "enqueued_count": 1,
    "already_seeded_count": 0,
    "skipped_over_budget": [],
    "jobs": [
      {
        "job_id": "qs_1734890712_1",
        "filename": "nosignal_terrain_us-ut-zion.zim",
        "blake3_root": "7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a7a",
        "size_bytes": 23068672,
        "tier_order": ["iroh_swarm", "seed_gate", "http_mirror"],
        "status": "running"
      }
    ]
  }
  ```

---

## 4. CLI Flags, Environment Variables & Standalone UX

### 4.1 New CLI Flags (All Existing Flags Preserved)

| Flag | Env Var | Default | Behavior |
| :--- | :--- | :--- | :--- |
| `--quickstart` | `NOSIGNAL_QUICKSTART` | `false` | Enables `internet_mesh` + `relay_mode=default`, refreshes verified bootstrap, applies storage cap (default `50` GB = `51200` MiB), and enqueues quickstart pack sync. |
| `--no-open` | `NOSIGNAL_NO_OPEN` | `false` | Suppresses auto-opening the browser to `http://127.0.0.1:<port>/`. |
| `--bootstrap-url <url>` | `NOSIGNAL_BOOTSTRAP_URL` | DNS TXT discovery | Overrides discovery URL; still enforces HTTPS, Zero-IP signed catalogs (no IP literals; direct QUIC peers still exchange packet-layer IPs), non-raw-R2, and pinned Ed25519 signature verification. |
| `--bootstrap-channel <prod\|beta>` | `NOSIGNAL_BOOTSTRAP_CHANNEL` | `prod` | Selects `_nosignalmesh.nosignalmaps.com` (`prod`) or `_nosignalmesh-beta.nosignalmaps.com` (`beta`). |
| `--bootstrap-pubkey <64-hex>` | `NOSIGNAL_BOOTSTRAP_PUBKEY` (comma-sep) | `DEFAULT_BOOTSTRAP_PUBKEYS` | Repeatable flag specifying trusted Ed25519 publisher key hex(es). |
| `--storage-cap-gb <num>` | `NOSIGNAL_STORAGE_CAP_GB` | `50` (standalone/quickstart) or `0` (explicit `--max-storage-mib`) | Sets `max_storage_mib = (num * 1024.0).round() as u64` (`50` GB = `51200` MiB). |
| `--print-version-json` | — | `false` | Prints single-line build metadata JSON to stdout and exits `0` without binding ports or creating state directories. |

`--print-version-json` output schema:

```json
{
  "binary": "nosignalmesh-node",
  "version": "0.1.0",
  "target": "aarch64-apple-darwin",
  "arch": "aarch64",
  "os": "macos",
  "schema_version": 1,
  "default_bootstrap_dns": "_nosignalmesh.nosignalmaps.com",
  "default_storage_cap_gb": 50
}
```

### 4.2 OS-Native Default Data Directories

Resolved only when `--state-dir`, `NOSIGNAL_STATE_DIR`, and `OPENMAPZIM_STATE_DIR` are all unset:

| OS | Default `<state_dir>` | Default `<downloads_dir>` |
| :--- | :--- | :--- |
| macOS | `~/Library/Application Support/NoSignalMesh` | `<state_dir>/downloads` |
| Linux | `$XDG_DATA_HOME/nosignalmesh` (fallback `~/.local/share/nosignalmesh`) | `<state_dir>/downloads` |
| Windows | `%LOCALAPPDATA%\NoSignalMesh` (fallback `%USERPROFILE%\AppData\Local\NoSignalMesh`) | `<state_dir>/downloads` |

### 4.3 Loopback Port Auto-Fallback & Auto-Open Browser

- When neither `--listen` nor `OPENMAPZIM_IROH_LISTEN` is explicitly set, try binding `127.0.0.1:8094`. If `AddrInUse`, log a warning and bind `127.0.0.1:0` (OS-assigned free loopback port).
- When `--listen` or `OPENMAPZIM_IROH_LISTEN` **is** explicitly set, fail fast if the port is busy (no silent port drift for automation/Docker).
- Auto-open `http://127.0.0.1:<actual_port>/` (formatted with `127.0.0.1`, or `[::1]` for IPv6 loopback) after the listener is bound, ONLY when:
  - `!no_open`
  - `actual_addr.ip().is_loopback()`
  - Not in headless CI (`CI` unset/false; on Linux require `DISPLAY` or `WAYLAND_DISPLAY`).
  - Launcher command: macOS `open <url>`, Linux `xdg-open <url>`, Windows `cmd /C start "" <url>` (non-blocking spawn; failure logs a warning and never terminates the node).

### 4.4 Windows `ENOSPC` / Disk-Full Parity (`src/metrics_db.rs`)

`is_enospc_io(err: &std::io::Error)` matches:

- `std::io::ErrorKind::StorageFull`
- Unix `raw_os_error`: `28` (`ENOSPC`), `69` (`EDQUOT` macOS), `122` (`EDQUOT` Linux)
- Windows `raw_os_error`: `112` (`ERROR_DISK_FULL`) and `39` (`ERROR_HANDLE_DISK_FULL`)
- Message substrings: `"no space left"`, `"enospc"`, `"disk quota exceeded"`, `"storage full"`, `"not enough space on the disk"`

---

## 5. `release-manifest.json` Schema

Generated by `scripts/build_nosignalmesh_release.sh` at `dist/nosignalmesh/release-manifest.json` alongside `SHA256SUMS.txt`:

```json
{
  "schema": "nosignalmesh.release-manifest.v1",
  "version": "0.1.0",
  "generated_at": "2026-12-22T23:30:00Z",
  "git_commit": "<short-or-full-sha>",
  "bootstrap_dns_record": "_nosignalmesh.nosignalmaps.com",
  "bootstrap_pubkey_prefix": "<first-16-hex-or-unset>",
  "artifacts": [
    {
      "target": "aarch64-apple-darwin",
      "arch": "arm64",
      "os": "macos",
      "filename": "nosignalmesh-node-v0.1.0-aarch64-apple-darwin.tar.gz",
      "binary_name": "nosignalmesh-node",
      "size_bytes": 12345678,
      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "linkage": "dynamic-macho-system-only",
      "test_status": "verified_on_hardware",
      "test_host": "macos-arm64-local",
      "notes": null
    }
  ]
}
```

### Field Constraints

- `test_status` MUST be one of:
  - `"verified_on_hardware"`
  - `"verified_in_emulator"` (e.g., Rosetta 2, Docker `linux/arm/v7` QEMU)
  - `"untested_on_hardware"` (mandatory for `x86_64-pc-windows-gnu` and `aarch64-pc-windows-gnullvm` until tested on physical Windows hardware)
- `sha256`: `64` lowercase hex chars matching `SHA256SUMS.txt`.
- `size_bytes`: exact byte length of `filename` (`> 0`).
- `linkage`: concise verified string from binary inspection (e.g., `"dynamic-macho-system-only"`, `"universal-macho-system-only"`, `"static-musl"`, `"pe32+-x64-mingw"`, `"pe32+-arm64-gnullvm"`).

---

## 6. Backward Compatibility & Brand Guarantees

- All pre-existing `/sidecar/*`, `/api/mesh/*`, `/api/seed-gate/*`, `/api/leaderboard/*`, `/api/remote/*`, `/drop*`, and `/metrics` endpoints remain active with unchanged request/response contracts.
- Binary alias `openmapzim-iroh`, crate `openmapzim_iroh`, UniFFI bindings, `/openmapzim/*` ALPNs, and `OPENMAPZIM_*` env vars remain supported.
- All new user-facing UI headings, filenames, and manifest schemas use **NoSignalMesh** / `nosignal.*` branding.
