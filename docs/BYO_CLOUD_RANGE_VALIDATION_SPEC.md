# NoSignalMaps — BYO Personal Cloud `.zim.idx` HTTP `Range` Validation Specification (`CR-01`–`CR-12`)

- **Document Status:** Canonical Test & Acceptance Gate (`nosignalmaps.byo-cloud-range.v1`)
- **Companion Docs:** [Technical Specification (`BYO_CLOUD_RANGE_SPEC.md`)](BYO_CLOUD_RANGE_SPEC.md) · [Brand Architecture (`BRAND_ARCHITECTURE.md`)](BRAND_ARCHITECTURE.md)

---

## 1. Pre-Test Automated Gates

| Gate | Command | Pass Criteria |
| :--- | :--- | :--- |
| **G1 — Rust Offline Crate & Binary Check** | `cd rust/openmapzim-iroh && cargo test --offline && cargo tree --offline` | `100%` compile & pass offline with zero network calls; `rustls` uses `ring`; zero `aws-lc-rs`, `md5`, `arrow`, `parquet`, `duckdb`, `polars`, or `vector` crates. |
| **G2 — Mobile Companion TypeScript & Vite Build** | `cd apps/mobile-companion && npm run build` | `tsc --noEmit && vite build` exits `0` with zero type or bundle errors. |
| **G3 — Offline Python & `libzim` Integration Suite** | `PYTHONPATH=. .venv/bin/pytest tests/test_byo_cloud_range.py -v` | `100%` pass against local mock `HTTP 206` servers and real `libzim.reader.Archive` verification. |
| **G4 — Public Hygiene & Branding Gate** | `PYTHONPATH=. .venv/bin/pytest tests/test_public_repo_hygiene.py tests/test_branding_consistency.py -v` | Zero violations (`0` backlog IDs, personal handles, private IPs, or secrets). |

---

## 2. Validation Test Matrix (`CR-01`–`CR-12`)

| Test ID | Scenario | Setup & Executed Actions | Pass Assertions |
| :--- | :--- | :--- | :--- |
| **`CR-01`** | **S3/R2/B2 AWS SigV4 & Presigned `HTTP 206` Pull** | Spin up a local mock S3 server enforcing `AWS4-HMAC-SHA256` (`x-amz-content-sha256: UNSIGNED-PAYLOAD`, `x-amz-date`) and a presigned `GET` endpoint returning `403` on `HEAD`. Issue `/api/remote/idx/inspect` and `/api/remote/slice/pull`. | SigV4 headers verify cleanly; presigned `HEAD` `403` falls back to `Range: bytes=0-0` `Content-Range`; coalesced `HTTP 206` pull writes a valid `.zim`. |
| **`CR-02`** | **Google Drive `drive.file` + Error Classification** | Test `GoogleDriveRangeReader` against a local mock `/drive/v3/files/{id}?alt=media` endpoint with `drive.file` token, a `drive.readonly` scope config, and a `403 downloadQuotaExceeded` fixture. | `drive.file` reads exact tile ranges; `drive.readonly` is rejected immediately with `insufficient_scope`; `403 downloadQuotaExceeded` surfaces cleanly; `account_plan_gb: 15` emits `quota_warning_15gb`. |
| **`CR-03`** | **OneDrive 2-Step `@microsoft.graph.downloadUrl` & Auth Strip** | Serve Graph metadata at `/v1.0/me/drive/items/{id}` returning a cross-origin `@microsoft.graph.downloadUrl` that issues a `302` redirect to a mock CDN host. | Step 1 sends `Authorization: Bearer ...` to Graph; Step 2 and all CDN redirect hops omit `Authorization` completely while preserving `Range: bytes=...`. |
| **`CR-04`** | **Cross-Origin Redirect Guard & 5-Hop Cap** | Configure a mock endpoint chaining `302`/`307` redirects across distinct localhost ports with an `Authorization` header, plus a `6`-hop redirect loop. | Cross-origin redirect strips `Authorization` & `x-amz-*` headers and preserves `Range`; `6`-hop chain fails closed with `REDIRECT_LIMIT_EXCEEDED`. |
| **`CR-05`** | **Silent `HTTP 200` Full-File Rejection** | Point `RemoteRangeReader` at an endpoint returning `HTTP 200 OK` (ignoring `Range`) when a partial byte range is requested. | Reader rejects the response with `PARTIAL_CONTENT_REQUIRED` and never buffers an unbounded full-file response. |
| **`CR-06`** | **Adversarial `.zim.idx` Bounds & Size Cap** | Submit (a) a `.zim.idx` reporting `size > 64 MiB` (`MAX_REMOTE_IDX_BYTES`) and (b) a `.zim.idx` with tile `offset + length > remote_total_size` or `length == 0` to `/api/remote/slice/estimate`. | Oversize index fails with `413 REMOTE_IDX_TOO_LARGE`; out-of-bounds slices fail before any tile `Range` request with `422 OUT_OF_BOUNDS_SLICE`. |
| **`CR-07`** | **PACE Bullseye Span Coalescing Efficiency** | Inspect/estimate a multi-ring PACE Bullseye selection (`1 / 5 / 25 / 100 mi`) across adjacent tiles separated by `< 64 KiB` vs. distant tiles separated by `> 64 KiB`. | Adjacent tiles coalesce into single `<= 4 MiB` `HTTP 206` spans, minimizing request count while isolating distant tiles so unrelated archive bytes are never fetched. |
| **`CR-08`** | **Pure-Rust `write_minimal_zim` & `libzim.reader.Archive` Parity** | Pull remote tiles via `/api/remote/slice/pull` (without Python `libzim` writer) and open the resulting `.zim` using Python `libzim.reader.Archive` (`a.check()`). | `Archive.check()` returns `True`; `Name`, `Title`, `Creator`, `Publisher`, `Date`, `Description`, `Language` metadata match; `index.html`, `map-config.json`, and every sliced tile return byte-identical payloads. |
| **`CR-09`** | **Inline RFC 1321 MD5 Correctness** | Run `md5_digest` against RFC 1321 vectors (`""`, `"abc"`, `"message digest"`) and compare `checksumPos` trailer against Python `hashlib.md5`. | Exact byte-for-byte match across all vectors and full `.zim` trailers. |
| **`CR-10`** | **Credential & Secret Non-Disclosure** | Inspect `Debug` output, `serde_json::to_string`, and `/api/remote/idx/inspect`, `/api/remote/slice/estimate`, `/api/remote/slice/pull` responses for `S3`, `GoogleDrive`, and `OneDrive`. | Zero occurrences of `access_key_id`, `secret_access_key`, `session_token`, `access_token`, or `presigned_url` in serialized JSON, logs, or responses. |
| **`CR-11`** | **Sidecar `.zim.idx` LRU Cache Hit/Miss** | Call `POST /api/remote/idx/inspect` twice for the same remote source, then with `force_refresh: true`. | First call returns `idx_cache_hit: false`; second call returns `idx_cache_hit: true` without re-fetching `.zim.idx`; `force_refresh: true` re-fetches cleanly. |
| **`CR-12`** | **TypeScript Client & CASA-Safe Auth Helpers** | Compile `apps/mobile-companion` (`npm run build`) and verify `cloud_auth.ts` + `remote_range_reader.ts` + `origin_catalog.ts` + `mission_sync.ts` interfaces offline. | `tsc --noEmit` & `vite build` succeed; `validateGoogleDriveScope('drive.readonly')` returns `valid: false`; `15 GB` quota helper warns; `coalesceByteSpans` matches Rust span logic. |

---

## 3. Acceptance Sign-Off Checklist

- [ ] `CR-01`–`CR-11` verified via `cargo test --offline` and `pytest tests/test_byo_cloud_range.py -v`.
- [ ] `CR-08` verified with real `libzim.reader.Archive(...).check() is True`.
- [ ] `CR-12` verified via `cd apps/mobile-companion && npm run build`.
- [ ] `tests/test_public_repo_hygiene.py` and `tests/test_branding_consistency.py` pass with zero violations.
