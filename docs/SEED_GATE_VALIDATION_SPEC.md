# TerraZIM / OpenMapZIM — Proof-of-Seeding R2 Seed-Gate Validation Specification (`SG-01`–`SG-14`)

- **Document Status:** Canonical Test & Acceptance Gate (`openmapzim.seed-gate.v1`)
- **Companion Docs:** [PRD & Implementation Plan (`SEED_GATE_PRD_AND_PLAN.md`)](SEED_GATE_PRD_AND_PLAN.md) · [Technical Specification (`SEED_GATE_SPEC.md`)](SEED_GATE_SPEC.md) · [Live Mesh Validation (`IROH_LIVE_MESH_VALIDATION_SPEC.md`)](IROH_LIVE_MESH_VALIDATION_SPEC.md)

---

## 1. Pre-Test Automated Gates

| Gate | Command | Pass Criteria |
| :--- | :--- | :--- |
| **G1 — Doc & Contract Verification** | `.venv/bin/pytest tests/test_seed_gate_docs.py -v` | 100% pass: all three `SEED_GATE_*.md` specs contain canonical tokens, `SG-01`..`SG-14`, and `scripts/sync_drive_to_nas_and_r2.sh` passes `bash -n`, executable check, `--help`, and `--dry-run`. |
| **G2 — Public Hygiene Gate** | `.venv/bin/pytest tests/test_public_repo_hygiene.py -v` | 100% pass: zero homelab hostnames, private IPs, personal handles, secrets, or backlog IDs in public docs/scripts/tests. |
| **G3 — Rust Ticket & Zero-IP Unit Tests** | `cd rust/openmapzim-iroh && cargo test` | 100% pass including `openmapzim_ticket_and_signed_zero_ip_bootstrap_catalog_roundtrip`. |

---

## 2. Validation Test Matrix (`SG-01`–`SG-14`)

| Test ID | Scenario | Setup & Executed Actions | Pass Assertions |
| :--- | :--- | :--- | :--- |
| **`SG-01`** | **SigV4 presigning & TTL clamp** | Invoke local AWS SigV4 presigner with valid R2 env vars (`CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_R2_ACCESS_KEY_ID`, `CLOUDFLARE_R2_SECRET_ACCESS_KEY`) requesting TTLs `300`, `900`, and `7200` seconds. | Generated URL targets `<CLOUDFLARE_ACCOUNT_ID>.r2.cloudflarestorage.com/nosignalmesh-seed-private/<object>` with `AWS4-HMAC-SHA256`, region `auto`, service `s3`, HTTP method `GET` only, `X-Amz-Expires` clamped strictly `<= 900` (`300`, `900`, `900`), and zero Cloudflare Worker calls. |
| **`SG-02`** | **Ed25519 signature verification & invalid signature rejection** | Submit valid Ed25519-signed `POST /api/seed-gate/lease`, then mutate `requested_filename`, swap signing key, and send `signature_alg: "none"`. | Valid request passes signature check; tampered payload, wrong key, and unsupported `signature_alg` each return **`401 Unauthorized`** with `reason: "invalid_signature"`. |
| **`SG-03`** | **Nonce replay & clock-skew (`> 60s`) rejection** | Submit a valid signed lease request twice with the same `(endpoint_id, nonce)` within `60s`; then submit a fresh nonce with `timestamp_utc` skewed by `-90s` and `+90s`. | Duplicate nonce returns **`401 Unauthorized`** (`reason: "replay_detected"`); both skewed timestamps (`> 60s`) are rejected with **`401`** (`reason: "replay_detected"`). Fresh nonce within `<= 60s` succeeds. |
| **`SG-04`** | **Starter Lease single-pack enforcement & QUIC reachability gate** | From a new `endpoint_id` with an unreachable `openmapzim-iroh` sidecar, request pack A. Bring sidecar online (`relay_mode="default"`, `network_mode="internet_mesh"`), request pack A, then immediately request pack B before passing audit. | Offline dial returns **`503 Service Unavailable`** (`reason: "seeder_unreachable"`). Online dial grants Starter Lease for pack A (`stage: "starter_lease"`, `starter_window_expires_at_utc` in `15–30 min`, `X-Amz-Expires <= 900`). Requesting pack B triggers Stage 2 audit instead of granting a second un-audited pack. |
| **`SG-05`** | **Proof-of-Seeding pass on healthy seeder** | After Starter Lease pack A is imported into `openmapzim-iroh` and seeded over `/openmapzim/bao-range/1`, request pack B. | Coordinator dials `/openmapzim/bao-range/1`, reads `2–3` random `16 KiB` BAO chunk groups, verifies all against pack A's 32-byte `BLAKE3` root in **`< 5 s`**, records node as a verified seeder (`verified_seeders_count` increments), and grants lease for pack B (`stage: "verified_seeder"`). |
| **`SG-06`** | **Proof-of-Seeding fail on unhealthy seeders** | Run 4 fault-injection sub-cases before requesting pack B: (a) stopped `openmapzim-iroh` container, (b) deleted `.zim` blob from store, (c) single-byte corrupted chunk on disk, (d) upload cap set to `0` / stalled response exceeding `5 s`. | Every sub-case fails closed with **`403 Forbidden`** (`reason: "seeder_audit_failed"`), issues **no** presigned URL, and does **not** increment `verified_seeders_count`. |
| **`SG-07`** | **Swarm-Saturation cutoff (`>= 10` verified peers)** | Register `10` distinct live verified seeders for pack A (`R2_MAX_VERIFIED_SEEDERS_PER_PACK = 10`). Submit a lease request for pack A from an 11th eligible node. Also verify `GET /api/seed-gate/status`. | 11th node receives **`403 Forbidden`** (`reason: "swarm_healthy"`) containing `verified_seeders_count: 10`, `saturation_threshold: 10`, and `active_peers` with zero-IP `EndpointAddr` metadata; `GET /api/seed-gate/status` shows `swarm_healthy: true`. |
| **`SG-08`** | **3-tier waterfall fallback & `.bitfield` resume parity** | Start a pack pull on Tier 2 (R2 Seed-Gate), halt midway after verifying partial chunks, then resume via Tier 1 (`Iroh Swarm`) and separately via Tier 3 (`Archive.org`). | Shared `<root>.bitfield` marks all pre-halt chunks complete; resumed transfer skips `100%` of verified `16 KiB` chunk groups (`0` re-downloaded verified chunks) and completes with identical 32-byte `BLAKE3` root hash across all tiers. |
| **`SG-09`** | **Metered / mobile exclusion** | Submit signed lease requests with (a) `network_mode: "metered"` and (b) `relay_mode: "disabled"` (and `"lan_mdns"` / `"airgapped"`). | Every non-`internet_mesh` or `relay_mode != "default"` request returns **`403 Forbidden`** (`reason: "metered_not_allowed"`), and zero presigned URLs are generated. |
| **`SG-10`** | **Per-token 30-day volume cap & token revocation** | Configure `OPENMAPZIM_SEED_TOKEN` with a small 30-day byte cap; lease packs until cap is exceeded. Then revoke a second active token and submit a valid signed lease request. | Request exceeding 30-day rolling volume returns **`429 Too Many Requests`** (`reason: "quota_exceeded"`). Revoked token immediately returns **`403 Forbidden`** (`reason: "token_revoked"`). |
| **`SG-11`** | **Zero R2 URL leakage in `openmapzim.bootstrap.v1`** | Generate a signed `openmapzim.bootstrap.v1` catalog, `openmapzim://blob/...` tickets, and `/api/seed-gate/status` payload while R2 Seed-Gate is active. | Grep/assert zero occurrences of `r2.cloudflarestorage.com`, `X-Amz-Signature`, `X-Amz-Expires`, or presigned query strings across `openmapzim.bootstrap.v1`, tickets, QR payloads, public `/api/catalog.json`, and `/api/seed-gate/status`. |
| **`SG-12`** | **`archive.org` `<70 GB` wave manifest check** | Run wave manifest validation against generated release wave definitions for a multi-hundred-GB corpus. | Every `archive.org` wave item is strictly **`< 70 GB`**, contains paired `.zim` + `.zim.idx` entries with 32-byte `BLAKE3` roots, and includes zero partial/unpaired archives. |
| **`SG-13`** | **`scripts/sync_drive_to_nas_and_r2.sh` hardlink pairing + `--dry-run`** | Verify `bash -n`, executable bit, and `--help`. Create temp `_drive_staging/<release>/<slug>/` with one paired (`.zim` + `.zim.idx`) and one orphaned (`.zim` only) archive; run script in `--dry-run` (no R2 env vars, no network) and real local hardlink mode. | `bash -n` exits `0`; script is executable; `--help` exits `0`; `--dry-run` exits `0` with zero network/R2 env requirements; local hardlink mode links **only** paired `.zim` + `.zim.idx` into flat `downloads/` (same inode) and skips the unpaired `.zim`. |
| **`SG-14`** | **Public repository hygiene gate** | Run `.venv/bin/pytest tests/test_public_repo_hygiene.py -v` and scan newly added `docs/SEED_GATE_*.md` and `tests/test_seed_gate_docs.py` against all forbidden regex rules. | Zero violations: no backlog IDs, personal handles, homelab hostnames, private LAN/VPN IPs, site labels, secrets, tokens, or account IDs. |

---

## 3. Acceptance Sign-Off Checklist

- [ ] `SG-01`–`SG-03` & `SG-09`–`SG-11` verified before enabling `Phase SG-1` on coordinator.
- [ ] `SG-04`–`SG-07` verified with real `openmapzim-iroh` sidecar before enabling `Phase SG-2`.
- [ ] `SG-08` & `SG-13` verified before announcing `seed-bootstrap` profile (`Phase SG-3`).
- [ ] `SG-12` & `SG-14` verified before publishing `archive.org` waves and retiring R2 (`Phase SG-4`).
