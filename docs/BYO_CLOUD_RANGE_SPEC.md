# NoSignalMaps — BYO Personal Cloud `.zim.idx` HTTP `Range` Slicing Technical Specification

- **Document Status:** Canonical v1.0 (`nosignalmaps.byo-cloud-range.v1` / `terrazim.zim-idx.v1`)
- **Covers:** Rust-native `RemoteRangeReader` inside `nosignalmesh-node` (`rust/openmapzim-iroh/src/remote_range.rs`), HTTP `206` span coalescing for bounding-box and PACE Bullseye pulls, pure-Rust OpenZIM 6.2/6.3 minimal `.zim` writer (`write_minimal_zim`), Axum sidecar `/api/remote/*` endpoints (`rust/openmapzim-iroh/src/sidecar.rs`), and TypeScript client & CASA-safe auth helpers (`apps/mobile-companion/src/{remote_range_reader,cloud_auth,origin_catalog,mission_sync}.ts`).
- **Companion Docs:** [Validation Specification (`BYO_CLOUD_RANGE_VALIDATION_SPEC.md`)](BYO_CLOUD_RANGE_VALIDATION_SPEC.md) · [Brand Architecture (`BRAND_ARCHITECTURE.md`)](BRAND_ARCHITECTURE.md) · [Seed-Gate Spec (`SEED_GATE_SPEC.md`)](SEED_GATE_SPEC.md)

---

## 1. Purpose & Architecture Overview

Users who do not operate a self-hosted NAS or mesh server can store full multi-GB regional `.zim` + `.zim.idx` archives in their own personal cloud storage and pull **only** the tiles inside a drawn bounding box or PACE concentric Bullseye ring straight to their device or local `nosignalmesh-node` sidecar with **zero** tile duplication.

Key architectural properties:

1. **Pure-Rust Slicer & Packager:** Byte-range slicing, span coalescing, and minimal `.zim` assembly execute natively inside `nosignalmesh-node` (`rust/openmapzim-iroh/src/remote_range.rs`) using `reqwest` (`rustls` + `ring`, zero `aws-lc-rs`, zero `md5`/`arrow`/`parquet` crates), emitting valid OpenZIM 6.2/6.3 archives readable directly by `libzim.reader.Archive`.
2. **Unified `RemoteRangeReader` Trait:** Both Rust and TypeScript (`apps/mobile-companion/src/remote_range_reader.ts`) expose a common `RemoteRangeReader` abstraction (`providerKind`, `headSize()`, `readRange(offset, length)`) across three personal cloud providers.
3. **Default Public Origins Preserved:** Internet Archive (`archive.org`) and the NoSignalMesh Iroh P2P swarm remain the default public origins (avoiding shared-link `24h` `downloadQuotaExceeded` lockouts on Google Drive). BYO personal cloud is an opt-in user-owned origin tier.

### Protocol Constants & Hard Bounds

| Constant | Value | Enforcement |
| :--- | :--- | :--- |
| `MAX_REMOTE_IDX_BYTES` | `67,108,864` (`64 MiB`) | Rejects `.zim.idx` fetches exceeding 64 MiB (`413 REMOTE_IDX_TOO_LARGE`). |
| `DEFAULT_COALESCE_MAX_GAP_BYTES` | `65,536` (`64 KiB`) | Maximum byte gap bridged when merging adjacent tiles into one `HTTP 206` span. |
| `DEFAULT_COALESCE_MAX_SPAN_BYTES` | `4,194,304` (`4 MiB`) | Maximum byte length of a single coalesced `HTTP 206` request. |
| `MAX_REDIRECT_HOPS` | `5` | Explicit redirect loop cap (`redirect::Policy::none()` / `redirect: 'manual'`). |
| `FREE_GMAIL_QUOTA_GB` | `15` | Pre-copy storage quota warning (`quota_warning_15gb`) for 15 GB free Google accounts. |

---

## 2. Supported Personal Cloud Providers

### 2.1 `S3Compatible` (`s3_compatible` — AWS S3 / Cloudflare R2 / Backblaze B2 / MinIO / Wasabi)

- **Recommended Primary BYO Provider:** Native `HTTP 206 Partial Content` support with zero OAuth review or CASA audit requirements.
- **Auth Modes:**
  1. **Presigned `GET` URLs (`presigned_url` / `idx_presigned_url`):** Standard query-signed URLs. If `HEAD` returns `403`/`405` on a `GET`-only presigned URL, `head_size()` transparently falls back to `GET` with `Range: bytes=0-0` and parses `Content-Range: bytes 0-0/<total>`.
  2. **AWS SigV4 Header Signing:** Uses `AWS4-HMAC-SHA256` (`sha2::Sha256` + `seed_gate::hmac_sha256` in Rust; WebCrypto `SubtleCrypto` in TypeScript) with `x-amz-content-sha256: UNSIGNED-PAYLOAD`, `x-amz-date`, optional `x-amz-security-token`, and `Range: bytes=<start>-<end_inclusive>`. Supports both path-style (`https://endpoint/bucket/key`) and virtual-host-style addressing.

### 2.2 `GoogleDrive` (`google_drive` — CASA-Safe `drive.file` + Picker)

- **Strict OAuth Scope Rule:** MUST use strictly the non-restricted `https://www.googleapis.com/auth/drive.file` scope paired with Google Picker (or native OS file picker) so only user-selected `.zim` / `.zim.idx` files are accessible. Restricted scopes (`drive.readonly`, `drive`) are **explicitly rejected** in both Rust (`GoogleDriveRangeReader::new`) and TypeScript (`validateGoogleDriveScope`) with `403 insufficient_scope` / `restricted_scope_disallowed`.
- **Wire Contract:**
  - `head_size()`: `GET {api_base}/drive/v3/files/{file_id}?fields=id,name,size` with `Authorization: Bearer <access_token>` (falling back to `GET ?alt=media` + `Range: bytes=0-0`).
  - `read_range(offset, length)`: `GET {api_base}/drive/v3/files/{file_id}?alt=media` with `Authorization: Bearer <access_token>` and `Range: bytes=<start>-<end_inclusive>`.
- **Error & Quota Surface:** Explicitly classifies `401 unauthorized`, `403 insufficient_scope`, `403 downloadQuotaExceeded` (24-hour shared-file download lock), and emits `quota_warning_15gb` when `account_plan_gb <= 15`.

### 2.3 `OneDrive` (`one_drive` — Microsoft Graph 2-Step `Range`)

- **Scope:** `Files.Read.Selected` (or `Files.Read`).
- **Required 2-Step Pattern:**
  1. **Step 1 (Authenticated Graph Metadata):** `GET {graph_base}/v1.0/me/drive/items/{item_id}?$select=id,name,size,@microsoft.graph.downloadUrl` (or `/v1.0/shares/{share_id}/driveItem?$select=id,name,size,@microsoft.graph.downloadUrl`) with `Authorization: Bearer <access_token>`. Caches the returned `@microsoft.graph.downloadUrl` and `size`.
  2. **Step 2 (Pre-Authenticated CDN `Range` Fetch):** Issues `GET <downloadUrl>` **without** any `Authorization` header using the explicit 5-hop redirect-preserving `Range` loop. If Step 2 returns `401`/`403` (expired pre-authenticated URL), `OneDriveRangeReader` invalidates the cache, re-runs Step 1 once, and retries Step 2.

---

## 3. Security, Redirect, Bounds & Credential Guards

1. **Explicit Redirect Loop (`Policy::none()` / `redirect: 'manual'`):**
   - Automatic HTTP client redirects are disabled because some runtimes strip `Range` or leak `Authorization` across `301`/`302`/`303`/`307`/`308` CDN redirects.
   - Both Rust and TypeScript run an explicit loop capped at **`5` hops** (`REDIRECT_LIMIT_EXCEEDED` beyond 5):
     - Always preserves `Range: bytes=<start>-<end_inclusive>`.
     - Strips `Authorization` and `x-amz-*` headers immediately whenever a redirect crosses origins (`scheme`, `host`, or `port` mismatch).
2. **Strict Partial Content Validation:**
   - If a server silently responds with `HTTP 200 OK` (full-file payload) to a `Range` request, the reader fails closed with `PARTIAL_CONTENT_REQUIRED` instead of buffering multi-GB payloads into memory.
   - Parses `Content-Range: bytes <start>-<end>/<total|*>`, verifying exact span alignment (`start == offset`, `end == offset + length - 1`, `body.len() == length`).
3. **Adversarial `.zim.idx` Bounds Validation:**
   - Before issuing any `HTTP 206` tile request, `validate_slice_bounds()` checks every selected `TileSliceRef` for `length > 0`, integer overflow-free `offset.checked_add(length)`, and `offset + length <= remote_total_size` (`422 OUT_OF_BOUNDS_SLICE`).
4. **Zero Secret Persistence or Leakage:**
   - `access_key_id`, `secret_access_key`, `session_token`, `access_token`, `presigned_url`, and `idx_presigned_url` are annotated `#[serde(skip_serializing)]` and redacted (`<redacted>`) in `Debug` output, logs, metrics, and HTTP API responses.

---

## 4. PACE Bullseye Span Coalescing & Pure-Rust `write_minimal_zim`

### 4.1 Tile Selection & Span Coalescing

1. Reuse `lan_drop::{ZimSpatialIndex, TileSliceRef, BullseyeLocation, select_tiles_for_bbox, select_tiles_for_bullseye}` (and exact TypeScript counterparts in `remote_range_reader.ts`).
2. `coalesce_tile_spans(slices, max_gap_bytes=65536, max_span_bytes=4194304)` sorts selected tiles by byte `offset` and merges adjacent tiles whenever:
   - `next.offset <= current_end + max_gap_bytes`, and
   - `max(current_end, next_end) - current_start <= max_span_bytes`.
3. Optional per-tile `BLAKE3` verification (`expected_tile_blake3`) validates extracted tile payloads before packaging (`502 CHECKSUM_MISMATCH` on tamper).

### 4.2 Pure-Rust OpenZIM 6.2/6.3 Writer (`write_minimal_zim`)

Writes a self-contained, uncompressed `.zim` archive directly from coalesced tile bytes with zero Python/C++ `libzim` dependency, satisfying every structural invariant checked by `libzim.reader.Archive::check()`:

1. **80-Byte ZIM Header:** `ZIM\x04` magic, `majorVersion = 6`, `minorVersion = 2`, 16-byte deterministic UUID, `entryCount`, `clusterCount = 1`, `urlPtrPos`, `titlePtrPos`, `clusterPtrPos`, `mimeListPos = 80`, `mainPage` index pointing to `C/index.html`, `layoutPage = 0xFFFFFFFF`, and `checksumPos`.
2. **MIME List (`mimeListPos = 80`):** Deduplicated `\0`-terminated MIME strings terminated with `\0\0` (`application/json`, `image/jpeg`, `image/png`, `image/webp`, `text/html`, `text/plain`, `application/x-protobuf`).
3. **Sorted Directory Pointer Tables:**
   - `urlPtrPos`: `entryCount × u64` offsets sorted lexicographically by `(namespace_byte, url_bytes)`.
   - `titlePtrPos`: `entryCount × u32` indices into `urlPtrPos` sorted lexicographically by `(namespace_byte, title_or_url_bytes)`.
4. **Required Entries:** `M/Creator`, `M/Date`, `M/Description`, `M/Language`, `M/Name`, `M/Publisher`, `M/Title`, `C/index.html` (lightweight data-only stub), `C/map-config.json` (`openmapzim.map-config.v1`), and `C/tiles/{tier}/{z}/{x}/{y}.{ext}`.
5. **Uncompressed Cluster & MD5 Trailer:** Single uncompressed cluster (`0x00` 32-bit offsets when `< 4 GiB`, `0x10` 64-bit offsets when `>= 4 GiB`) with `N + 1` monotonically increasing offsets, followed by a 16-byte RFC 1321 MD5 digest over bytes `[0..checksumPos]` computed via an inline pure-Rust `md5_digest` helper.

---

## 5. Sidecar HTTP API (`nosignalmesh-node`)

All endpoints return `application/json` and never serialize credentials or tokens.

| Endpoint | Method | Purpose | Key Output Fields |
| :--- | :--- | :--- | :--- |
| `/api/remote/idx/inspect` | `POST` | Fetches & caches remote `.zim.idx` (enforcing `MAX_REMOTE_IDX_BYTES`) | `provider`, `zim_filename`, `remote_zim_size_bytes`, `tile_count`, `bounds`, `region`, `title`, `tiers`, `idx_cache_hit`, `quota_warning_15gb` |
| `/api/remote/slice/estimate` | `POST` | Selects bbox/Bullseye tiles, validates bounds, and plans coalesced `206` spans | `remote_zim_size_bytes`, `selected_tile_count`, `span_count`, `raw_tile_bytes`, `coalesced_transfer_bytes`, `overhead_bytes`, `savings_vs_full_zim_pct`, `spans` |
| `/api/remote/slice/pull` | `POST` | Executes coalesced `HTTP 206` fetches and writes local `.zim` via `write_minimal_zim` | `output_path`, `zim_size_bytes`, `tiles_pulled`, `span_count`, `raw_tile_bytes`, `coalesced_transfer_bytes`, `transfer_efficiency`, `quota_warning_15gb` |

---

## 6. Mobile Companion TypeScript Interfaces (`apps/mobile-companion/src/`)

- **`cloud_auth.ts`:** `validateGoogleDriveScope` (rejects `drive.readonly`), `evaluateGoogleStorageQuotaWarning` (`15 GB` warning), `buildGoogleDriveOAuthUrl`, `createGooglePickerSessionConfig`, `parseGooglePickerSelection`, `validateOneDriveScope` (`Files.Read.Selected`), `buildMicrosoftGraphOAuthUrl`, `validateS3CompatibleConfig`, `validateGoogleDriveConfig`, `validateOneDriveConfig`.
- **`remote_range_reader.ts`:** `RemoteRangeReader`, `S3RangeReader` (presigned + WebCrypto `AWS4-HMAC-SHA256`), `GoogleDriveRangeReader`, `OneDriveRangeReader`, `SidecarRemoteBridge`, `coalesceByteSpans`, `buildRemoteSlicePlan`, `ZimIdxCache`.
- **`origin_catalog.ts` & `mission_sync.ts`:** Registers `'byo_cloud'` personal origins alongside LAN/NOMAD and `archive.org`, and exposes `planRemoteCloudSlice`, `estimateRemoteCloudSlice`, and `pullRemoteCloudSlice`.
