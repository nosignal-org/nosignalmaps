# NoSignalMesh Cross-Platform Standalone Binary Validation Specification

- **Document Status:** Canonical v1.0
- **Test IDs:** `NB-01` through `NB-28`
- **Companion Docs:** [Plan (`NOSIGNALMESH_BINARY_PLAN.md`)](NOSIGNALMESH_BINARY_PLAN.md) · [Technical Specification (`NOSIGNALMESH_BINARY_SPEC.md`)](NOSIGNALMESH_BINARY_SPEC.md)

---

## 1. Execution Layers

| Layer | Runner / Location | Test IDs |
| :--- | :--- | :--- |
| Rust unit & Axum integration tests (`cargo test`) | Local macOS + CI | `NB-01` – `NB-20` |
| Cross-build artifact & linkage gate | `scripts/build_nosignalmesh_release.sh` | `NB-21` |
| Live hardware, Rosetta 2, Docker ARMv7, swarm download & restart persistence | Local Mac, Linux x86_64, ARM64 SBC / RPi, Docker `linux/arm/v7` | `NB-22` – `NB-28` |

---

## 2. Numbered TDD Test Matrix (`NB-01` – `NB-28`)

### Group A — Cryptographic Bootstrap Verification & Anti-Abuse (`NB-01` – `NB-07`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`NB-01`** | **Ed25519 signature & canonical JSON parity:** Verify a `nosignal.bootstrap.v1` manifest signed by `scripts/sign_bootstrap_catalog.py` (with nested `mesh_seeds`, `seed_gate`, `http_mirrors`, slashes in URLs, unsorted input keys). | Passes `verify_bootstrap_manifest()` identically to Python & Swift `SeedBootstrapVerifier`; canonical JSON bytes match sorted-key compact UTF-8 with no `\/` escaping. |
| **`NB-02`** | **Tampered payload rejection:** Flip any field value (`catalog_seq`, `seed_gate.url`, `mesh_seeds[0].endpoint_id`, or `http_mirrors[0].priority`) after signing. | Returns error; signature verification fails; cache is untouched. |
| **`NB-03`** | **Untrusted publisher key rejection:** Sign a structurally valid manifest with a freshly generated Ed25519 key NOT in `trusted_pubkeys`. | Rejected as untrusted publisher even though cryptographic signature matches `publisher_pubkey`. |
| **`NB-04`** | **Rollback rejection:** Verify manifest with `catalog_seq = 10` (saved to cache), then attempt to verify a validly signed manifest with `catalog_seq = 9` from the same publisher. | Rejected (`rollback` error); cached `catalog_seq` remains `10`. |
| **`NB-05`** | **Expiry rejection:** Verify a validly signed manifest whose `expires_at` is in the past relative to `now_utc`. | Rejected (`expired` error) on fresh fetch; prior valid cache is not overwritten. |
| **`NB-06`** | **Zero-IP invariant rejection:** Sign a manifest containing an IPv4 (`https://1.2.3.4:8443`), IPv6 (`https://[2001:db8::1]/`), or `http://` `mesh_seeds[].relay_url` (or invalid `endpoint_id`). | Rejected prior to accepting manifest; zero IP literals permitted. |
| **`NB-07`** | **Raw R2 URL rejection:** Sign a manifest with `*.r2.dev` or `*.r2.cloudflarestorage.com` in `catalog_url`, `seed_gate.url`, or `http_mirrors[].url`. | Rejected for all three fields; only custom HTTPS domains / Seed-Gate URLs accepted. |

### Group B — DNS TXT / DoH Discovery & Offline Fallback (`NB-08` – `NB-11`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`NB-08`** | **DNS TXT pointer parser & DoH JSON:** Parse `v=nsm1;url=https://bootstrap.nosignalmaps.com/v1/bootstrap.json;pk=<64-hex>` (including quoted multi-chunk TXT strings) from mock DoH JSON response (`application/dns-json`). | Extracts exact `url` and `pk` hint; sets `dns_discovery_source = "doh_json"`; computes `dns_txt_pk_match` accurately against pinned pubkeys. |
| **`NB-09`** | **DoH RFC 8484 wire-format fallback:** Simulate DoH JSON failure / invalid response and return a valid DNS wire-format TXT reply (`application/dns-message`) containing `v=nsm1;url=...`. | Decodes DNS wire TXT RDATA cleanly; sets `dns_discovery_source = "doh_wire"`; returns verified URL. |
| **`NB-10`** | **DNS safety boundary (no bypass):** Supply TXT records with (a) `http://` URL, (b) IP-literal URL, (c) raw `.r2.dev` / `.r2.cloudflarestorage.com` URL, (d) attacker `pk=` matching an attacker-signed manifest at a valid HTTPS URL. | (a)–(c) rejected at TXT parser; (d) URL fetch fails Ed25519 verification against pinned `DEFAULT_BOOTSTRAP_PUBKEYS` (`dns_txt_pk_match == false`), proving DNS can NEVER bypass pinning. |
| **`NB-11`** | **Offline cached bootstrap fallback:** Seed valid `bootstrap_cache.json` (`catalog_seq = 5`), then simulate offline/HTTP 503 failure during refresh. | Keeps cached verified manifest in memory/disk, sets `stale = true`, `dns_discovery_source = "cache_fallback"`, populates `last_error`, and preserves `min_seq = 5`. |

### Group C — Security Boundary: Localhost Trust, LAN Auth & DNS Rebinding (`NB-12` – `NB-15`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`NB-12`** | **Loopback trusted access:** Server bound to `127.0.0.1:<port>` with loopback peer socket and `Host` set to `127.0.0.1:<port>`, `localhost:<port>`, `LOCALHOST`, and `[::1]:<port>`. | Protected endpoints (`GET /api/mesh/bootstrap/status`, `GET /api/mesh/summary`) return `200 OK` without login; `GET /api/mesh/auth/status` reports `trust_mode: "localhost_trusted"`, `loopback_bound: true`. |
| **`NB-13`** | **DNS rebinding rejection:** Server bound to `127.0.0.1:<port>` with loopback peer socket and `Host` set to `evil.attacker.com:8094`, `127.0.0.1.nip.io:8094`, `192.168.1.10:8094`, or empty/missing `Host`. | Returns **`403 Forbidden`** with `code: "HOST_FORBIDDEN"` across `/` and `/api/mesh/*`. |
| **`NB-14`** | **Non-loopback bind enforces admin auth:** Server bound to `0.0.0.0:<port>` (even when peer socket is `127.0.0.1` and `Host: 127.0.0.1:<port>`). | Protected endpoints (`GET /api/mesh/bootstrap/status`, `POST /api/mesh/bootstrap/refresh`, `POST /api/mesh/quickstart`, `GET /api/mesh/summary`) return **`401 Unauthorized`** (`AUTH_REQUIRED`) without valid session/token; `auth/status` reports `trust_mode: "auth_required"`, `loopback_bound: false`. |
| **`NB-15`** | **Non-loopback login & first-boot password change:** Authenticate against `0.0.0.0:<port>` with initial bootstrap password, hit a protected endpoint, then call `POST /api/mesh/auth/change-password`. | Login returns `200 OK` (`must_change_password: true`); protected endpoint returns `403 PASSWORD_CHANGE_REQUIRED` until rotated; after rotation returns `200 OK` and protected endpoints succeed. |

### Group D — Embedded 1-Click Web UI & Standalone UX (`NB-16` – `NB-19`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`NB-16`** | **Embedded UI offline-asset & header check:** Request `GET /` and `GET /mesh/`. | Both return `200 OK`, `Content-Type: text/html; charset=utf-8`, exact `WEBUI_CSP`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`. HTML contains zero external `http://`/`https://` `<script>`, `<link>`, or `<img>` URLs, zero `TerraZIM` UI copy, balanced tags, and quickstart/slider/refresh/QR controls. |
| **`NB-17`** | **Bootstrap status & refresh endpoints:** Call `GET /api/mesh/bootstrap/status` and `POST /api/mesh/bootstrap/refresh` (success, bad signature, and upstream 503 cases). | Valid refresh returns `200 OK` with `refreshed: true` and all required schema fields (`catalog_seq`, `channel`, `mesh_seeds`, `seed_gate`, `http_mirrors`, `catalog_packs`, `last_sync_at`, `last_error`, `dns_discovery_source`). Bad sig returns `422 BOOTSTRAP_VERIFY_FAILED`; upstream error returns `502 BOOTSTRAP_REFRESH_FAILED`; prior cache preserved. |
| **`NB-18`** | **Quickstart storage cap & policy enforcement:** Call `POST /api/mesh/quickstart` with (a) `storage_cap_gb: 50`, valid pack + `start_seeding: true`; (b) explicit pack exceeding `storage_cap_gb: 1`; (c) `selected_packs: ["../evil.zim"]`; (d) `storage_cap_gb: -5`. | (a) Returns `202 Accepted`, sets `max_storage_mib = 51200`, `network_mode = "internet_mesh"`, `relay_mode = "default"`, registers job in `/api/mesh/sync/jobs`. (b) Returns `507 STORAGE_BUDGET_EXCEEDED`. (c) Returns `422`. (d) Returns `422`. |
| **`NB-19`** | **Standalone defaults & CLI flags:** Test (a) busy `127.0.0.1:8094` auto-fallback vs explicit `--listen`; (b) OS-native default data dir resolution; (c) `--print-version-json`; (d) `--no-open` / headless skip. | (a) Default mode falls back to a free loopback port; explicit `--listen` fails fast with error. (b) Resolves macOS/Linux/Windows native paths when `--state-dir` omitted. (c) Prints valid single-line JSON and exits `0` without creating state dir. (d) Does not launch browser. |

### Group E — Cross-Platform Parity & Artifact Linkage (`NB-20` – `NB-21`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`NB-20`** | **Windows `ERROR_DISK_FULL` (`112`) ENOSPC parity:** Unit-test `is_enospc_io()` with `std::io::Error::from_raw_os_error(112)`, `39`, `28`, `69`, `122`, and `ErrorKind::StorageFull`. | All return `true`; simulated ENOSPC during `persist_locked()` / `metrics_db` flush increments error counters, sets `degraded = true`, does not panic, and preserves in-memory counters. |
| **`NB-21`** | **7-target + Universal macOS build, TLS roots & linkage gate:** Build all 7 targets + `lipo` Universal macOS binary via `scripts/build_nosignalmesh_release.sh`; inspect every binary and `release-manifest.json` + `SHA256SUMS.txt`. | `otool -L` on macOS shows system libs only; `lipo -info` shows `x86_64 arm64`; `file`/`readelf -d` on all 3 Linux musl targets confirms statically linked (zero `NEEDED` glibc deps); `file`/PE inspection confirms PE32+ x64 and ARM64 `.exe`; `webpki-roots` compiled in; `SHA256SUMS.txt` matches every archive; Windows targets explicitly flagged `untested_on_hardware`. |

### Group F — Live Hardware, Emulator & Persistence Verification (`NB-22` – `NB-28`)

| ID | Test Case | Expected Result |
| :--- | :--- | :--- |
| **`NB-22`** | **Live macOS `aarch64-apple-darwin` run:** Launch release binary with `--no-open --state-dir <tmp>` on loopback. | `GET /` serves embedded UI with `WEBUI_CSP`; `GET /api/mesh/bootstrap/status` returns `verified: true` from live `_nosignalmesh.nosignalmaps.com` / HTTPS manifest; `Host: evil.com` returns `403`; separate `0.0.0.0:<port>` instance returns `401` on protected endpoint. |
| **`NB-23`** | **Live macOS `x86_64-apple-darwin` (Rosetta 2) run:** Execute under `arch -x86_64` with `--no-open --state-dir <tmp>`. | `--print-version-json`, `GET /api/mesh/health`, `GET /`, live bootstrap verification, and clean `SIGTERM` shutdown flush all succeed. |
| **`NB-24`** | **Live Linux `x86_64-unknown-linux-musl` run (Linux x86_64 host):** Run in `/tmp/nsm-qa` on ephemeral port (`< 60 s`). | `ldd` reports `not a dynamic executable` / static; starts cleanly; fetches & verifies live bootstrap with embedded CA roots; connects to 3-site peers; `/tmp/nsm-qa` removed afterward. |
| **`NB-25`** | **Live Linux `aarch64-unknown-linux-musl` run (ARM64 SBC / RPi):** Run in `/tmp/nsm-qa` on ephemeral port. | Static check passes; starts cleanly; verifies live bootstrap; connects to 3-site peers; `/tmp/nsm-qa` removed afterward. |
| **`NB-26`** | **Live Linux `armv7-unknown-linux-musleabihf` run (Docker `--platform linux/arm/v7`):** Mount static binary into minimal `linux/arm/v7` container (`scratch` or `alpine`). | `--print-version-json` reports ARMv7 Linux; `/api/mesh/health` returns `200 OK`; `GET /` returns embedded HTML + CSP with zero missing shared libs or CA certs. |
| **`NB-27`** | **Live quickstart download from 3-site swarm / R2 / mirror:** Call `POST /api/mesh/quickstart` on a real small `.zim` pack from verified `catalog_packs`. | Job progresses in `/api/mesh/sync/jobs` to `completed`; real bytes downloaded via Iroh swarm / Seed-Gate / HTTPS mirror waterfall; BAO/BLAKE3 root verified; pack appears as complete seeded blob in `/api/mesh/inventory` & `/api/mesh/addr`. |
| **`NB-28`** | **`metrics.redb` persistence across restart:** Record live request/transfer counters, send `SIGTERM` to flush, restart same `--state-dir`, inspect `GET /api/mesh/stats` and `GET /metrics`. | `metrics_db.flush_count` incremented monotonically, `degraded == false`, prior lifetime counters and RRD row counts persist across restart without regression. |

---

## 3. Pass Criteria Summary

- **Required for merge:** `NB-01` – `NB-28` green on target hardware / emulator, **except** physical Windows execution which is explicitly disclosed as `test_status: "untested_on_hardware"` in `release-manifest.json`, the validation report, and the PR description.
- **Zero regressions:** All pre-existing `openmapzim-iroh` unit/integration tests and UniFFI builds remain 100% green.
- **Zero secret or binary leaks:** No Ed25519 private seeds, Cloudflare/Forgejo tokens, or `dist/nosignalmesh/` artifacts committed to Git.
