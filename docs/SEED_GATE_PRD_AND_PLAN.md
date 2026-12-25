# NoSignalMesh & NoSignalMaps — Proof-of-Seeding R2 Seed-Gate PRD & Implementation Plan

- **Document Status:** Canonical v1.0 (`openmapzim.seed-gate.v1`)
- **Scope:** Zero-egress-spike cold-start seeding for large `.zim` + `.zim.idx` corpora using a coordinator-gated private Cloudflare R2 bucket, Ed25519 Proof-of-Seeding verification over `/openmapzim/bao-range/1`, and a 3-tier download waterfall (`Iroh Swarm -> R2 Seed-Gate -> Archive.org`).
- **Companion Docs:** [Technical Specification (`SEED_GATE_SPEC.md`)](SEED_GATE_SPEC.md) · [Validation Specification (`SEED_GATE_VALIDATION_SPEC.md`)](SEED_GATE_VALIDATION_SPEC.md) · [Mesh API Spec (`MESH_API_SPEC.md`)](MESH_API_SPEC.md) · [Live Mesh Spec (`IROH_LIVE_MESH_SPEC.md`)](IROH_LIVE_MESH_SPEC.md)

---

## 1. Problem Statement

Bootstrapping a multi-hundred-gigabyte (e.g., `~500 GB`) offline geospatial corpus of `.zim` archives and `.zim.idx` byte-offset sidecars creates an asymmetric launch-month problem:

1. **Cold-start swarm starvation:** Peer-to-peer seeding via `openmapzim-iroh` requires multiple live online seeders before rarest-first swarming offloads the Primary Seeder Node. Relying on a single residential/homelab uplink saturates upload bandwidth and causes slow first-wave replication.
2. **Public cloud drive throttling:** Storing master builds in Google Drive provides low-cost vault storage and zero-egress pulling to an Operator NAS, but raw public Google Drive links cannot serve mass users or automated nodes due to per-file 24-hour `downloadQuotaExceeded` locks and `>100 MB` virus-scan interstitial pages.
3. **Egress-spike and freeloading risk:** Exposing a paid object-storage bucket publicly or directly to mobile phones invites runaway bandwidth bills (on egress-billed clouds) and allows leechers to download hundreds of gigabytes without contributing upload capacity back to the swarm.
4. **Operational simplicity:** Deploying edge workers, CDN proxy overrides, or public object endpoints expands the attack surface, adds vendor lock-in, and complicates future retirement once community seeders and permanent open-data mirrors reach maturity.

The **Proof-of-Seeding R2 Seed-Gate** solves this by placing a private, egress-free Cloudflare R2 bucket (`nosignalmesh-seed-private`, prefix `packs/maps/terrain/2026-12`) strictly behind `nosignalmesh-node`'s (legacy alias: `openmapzim-node`) Ed25519 lease coordinator. Only verified, non-metered Replica/Seeder Nodes that prove live `/nosignalmesh/bao-range/1` (legacy: `/openmapzim/bao-range/1`) upload availability receive short-lived, single-object presigned `GET` URLs — and R2 leasing shuts off automatically per pack once the swarm reaches `10` verified seeders.

---

## 2. Goals

1. **Zero egress spikes during launch waves:** Eliminate unpredictable per-GB outbound transfer bills when bootstrapping initial Operator NAS, Replica Node, and community seeder fleets.
2. **Proof-of-Seeding accountability:** Require cryptographic, live-dial verification that every node drawing beyond its single Starter Lease is actually reachable over QUIC and serving valid `16 KiB` BAO chunk groups from `/openmapzim/bao-range/1`.
3. **Automatic swarm-saturation shutoff:** Stop issuing R2 leases automatically for any pack with `>= 10` live verified seeders (`R2_MAX_VERIFIED_SEEDERS_PER_PACK = 10`), redirecting new nodes into the free Iroh swarm.
4. **Zero-Worker local control plane:** Sign short-lived AWS SigV4 presigned `GET` URLs locally inside `openmapzim-node` with zero Cloudflare Workers, zero public bucket rules, and zero data proxied through the coordinator.
5. **Single-content-root waterfall parity:** Share one 32-byte `BLAKE3` root and `.bitfield` resume state across all three download tiers (`Iroh Swarm -> R2 Seed-Gate -> Archive.org`).
6. **Clean retirement path:** Treat R2 as a temporary launch-phase accelerator that can be safely sunset once `archive.org` `<70 GB` wave items and community Iroh seeders sustain the corpus.

---

## 3. Strict Non-Goals

- **Zero phone / mobile access to paid R2:** Mobile companions and metered connections (`network_mode == "metered"` or `relay_mode != "default"`) are strictly forbidden from requesting or receiving R2 leases (`403 metered_not_allowed`). Phones pull from the Iroh swarm or `archive.org`.
- **Zero Cloudflare Worker required:** The coordinator computes AWS SigV4 presigned URLs purely in-process. No Worker scripts, custom domains, or edge middleware are required.
- **Zero map data proxied through the coordinator:** `openmapzim-node` only validates Ed25519 requests, runs lightweight `16 KiB` Proof-of-Seeding audits, and returns presigned URLs. Bulk `.zim` / `.zim.idx` bytes stream directly from R2 to the authenticated seeder.
- **Zero R2 URLs in `openmapzim.bootstrap.v1` or public catalogs:** Signed bootstrap manifests, `openmapzim://blob/...` tickets, QR payloads, and public `/api/catalog.json` responses MUST NEVER contain R2 endpoints, bucket names, or presigned query strings.
- **Zero public bucket access:** `nosignalmesh-seed-private` MUST remain strictly private with `r2.dev` public access disabled.
- **Zero BitTorrent tit-for-tat choking in v1:** Cooperative Iroh swarming + Proof-of-Seeding lease gating replace complex choking protocols.

---

## 4. 12-Month Economics Comparison (`500 GB` Seed Corpus)

Estimated annual and launch-phase cost comparison for hosting a `500 GB` corpus of `.zim` + `.zim.idx` seed packs during an active initial rollout (e.g., `10 TB` burst download month):

| Storage Option | Unit Pricing | Free Tier / Egress Policy | 12-Month Cost (`500 GB`) | Key Risk / Operational Constraint |
| :--- | :--- | :--- | :--- | :--- |
| **Cloudflare R2 Standard** *(Selected)* | `$0.015/GB-mo` (2026) -> `$0.0185/GB-mo` (2027) | `10 GB` free storage; **`$0` egress** | **`~$105–$109/yr`** (or **`~$33–$36`** if retired after 4 months) | Temporary cost only; pure S3 SigV4 presigning; private bucket prevents leeching. |
| **Backblaze B2 Direct** | `$6.95/TB-mo` (`~$3.48/mo` for `500 GB`) | `3×` stored volume free egress/mo (`1.5 TB/mo`), then **`$0.01/GB`** | `~$42/yr` idle + **`~$85` burst spike** per `10 TB` launch month (`~$127+` w/ 1 burst) | Unbounded egress risk during viral launch months or repeated fleet rebuilds. |
| **Backblaze B2 + Cloudflare Proxy** | `$6.95/TB-mo` (`~$3.48/mo` for `500 GB`) | `$0` Bandwidth Alliance egress via CF proxy | `~$42/yr` | **Section 2.8 non-HTML ToS risk:** Serving bulk binary `.zim` archives through free Cloudflare proxy violates Self-Serve CDN terms for non-HTML content. |
| **Internet Archive (`archive.org`)** | **`$0`** | Free unlimited HTTP `Range` + `.torrent` / WebSeed | **`$0/yr`** | Requires **`<70 GB` wave items** for `.torrent` + WebSeed reliability; slow ingest, variable throughput, unsuitable alone for burst bootstrap. |
| **Hetzner Storage Box BX11** | `€3.20/mo` (`1 TB` cap) | Included (subject to fair use) | `~€38.40/yr` | **EU-only** location; strict **`10` concurrent connection limit** stalls multi-seeder launches and adds trans-Atlantic latency. |

*Pricing breakdown note for Cloudflare R2 Standard (`500 GB` corpus, `490 GB` billable after `10 GB` free tier):*
- At `$0.015/GB-mo` (2026): `490 × $0.015 = $7.35/mo` (`~$88.20/yr` storage + minimal Class A/B request ops).
- At `$0.0185/GB-mo` (2027): `490 × $0.0185 = $9.065/mo` (`~$108.78/yr`, rounding to `~$105–$109/yr` blended/annualized).
- Retiring after `4` launch months once `archive.org` waves and the Iroh swarm saturate: `~$33–$36` total spend.

---

## 5. Why Google Drive -> R2 Has No Free Cloud-to-Cloud Transfer Path

Operators keeping master builds in Google Drive might expect a direct server-side migration into R2. Three platform constraints explain why this workflow stages through the **Operator NAS** instead:

1. **Super Slurper does not support Google Drive:** Cloudflare's R2 Super Slurper supports S3-compatible and object storage APIs (such as AWS S3, Google Cloud Storage, and Azure Blob Storage), **not Google Drive**.
2. **GCP VM relay incurs cloud egress charges:** Mounting or pulling Google Drive inside a Google Cloud VM and uploading directly to Cloudflare R2 avoids local ISP bandwidth, but Google Cloud bills outbound internet egress for traffic leaving GCP toward Cloudflare, plus VM runtime fees.
3. **Operator NAS pull path costs `$0` egress:** Pulling verified release archives from Google Drive onto the **Operator NAS** uses Google Drive's separate **`10 TB/day` download quota at `$0` egress**. From the NAS, `scripts/sync_drive_to_nas_and_r2.sh` validates `.zim` + `.zim.idx` pairing, atomically hardlinks them into `downloads/`, and uploads directly to `nosignalmesh-seed-private` (`packs/maps/terrain/2026-12`, `$0` R2 ingress).

```text
Google Drive Master Vault  ──(10 TB/day pull, $0 egress)──►  Operator NAS (_drive_staging/<release>/<slug>/)
                                                                     │
                                              atomic same-FS hardlink (only if .zim + .zim.idx exist)
                                                                     ▼
                                                             flat downloads/
                                                           ┌─────────┴─────────┐
                                                           ▼                   ▼
                                                Cloudflare R2 Private     Primary Seeder Node
                                                (nosignalmesh-seed-private)   (Iroh /openmapzim/bao-range/1)
```

---

## 6. Phased Implementation Plan

| Phase | Scope | Key Deliverables | Exit Criteria |
| :--- | :--- | :--- | :--- |
| **`Phase SG-1`** | Local S3 SigV4 presigner + Coordinator HTTP API | Implement pure local HMAC-SHA256 AWS SigV4 presigner (`X-Amz-Expires <= 900`, single-object `GET`, private bucket `nosignalmesh-seed-private`), `POST /api/seed-gate/lease`, and `GET /api/seed-gate/status` on `nosignalmesh-node` with Ed25519 request verification and nonce replay protection. | `SG-01`..`SG-03`, `SG-09`..`SG-11` pass in automated tests; zero external Worker required; zero R2 URLs in `openmapzim.bootstrap.v1`. |
| **`Phase SG-2`** | Proof-of-Seeding audit + Swarm-saturation auto-shutoff | Add Stage 1 live QUIC reachability dial check (`1` pack Starter Lease, `15–30 min` TTL), Stage 2 random-offset `/openmapzim/bao-range/1` Proof-of-Seeding audit (`2–3` random `16 KiB` chunk groups, `< 5 s` timeout, verified against 32-byte `BLAKE3` root), and Stage 3 saturation cutoff (`R2_MAX_VERIFIED_SEEDERS_PER_PACK = 10` returning `403 swarm_healthy` + active verified peer list). | `SG-04`..`SG-07` pass against live local/staging `openmapzim-iroh` containers including fault-injection (stopped container, deleted blob, corrupted chunk, zero upload cap). |
| **`Phase SG-3`** | 3-tier client download waterfall + `seed-bootstrap` Compose profile | Wire `Iroh Swarm -> R2 Seed-Gate -> Archive.org` waterfall into the Rust/Python sync client sharing `.data`/`.outboard`/`.bitfield` and 32-byte `BLAKE3` verification; add optional `seed-bootstrap` Docker Compose profile in `deploy/replica-node/` so Replica Nodes opt into Starter Lease + Proof-of-Seeding bootstrap explicitly without altering default stack behavior. | `SG-08` and `SG-13` pass end-to-end; interrupted download resumes seamlessly across tiers with zero re-downloaded verified chunks. |
| **`Phase SG-4`** | `archive.org` `<70 GB` wave publishing + R2 sunset procedure | Package release waves strictly `<70 GB` each for reliable `.torrent` + WebSeed serving on `archive.org`; verify BLAKE3 parity across `archive.org` and `>= 10` Iroh seeders; execute R2 sunset runbook (disable leasing flag, drain remaining `<= 900 s` presigned URLs, verify zero 404 regressions on waterfall, empty and delete `nosignalmesh-seed-private` bucket). | `SG-12` and `SG-14` pass; corpus remains 100% downloadable at `$0/mo` recurring cloud storage cost. |

---

## 7. Required Operator Secrets (Names Only)

Never commit credential values, account IDs, or active tokens to Git, container images, or OKF/documentation files. Store all secrets in the operator's secret manager and inject them exclusively into the coordinator (`openmapzim-node`) runtime environment:

| Environment Variable | Required | Scope | Description |
| :--- | :--- | :--- | :--- |
| `CLOUDFLARE_ACCOUNT_ID` | Yes (for R2) | Coordinator only | Cloudflare account identifier used solely to construct the private S3 API host `<CLOUDFLARE_ACCOUNT_ID>.r2.cloudflarestorage.com`. |
| `CLOUDFLARE_R2_ACCESS_KEY_ID` | Yes (for R2) | Coordinator only | R2 API token access key scoped strictly to **Object Read** on `nosignalmesh-seed-private` (separate operator upload key for `sync_drive_to_nas_and_r2.sh`). |
| `CLOUDFLARE_R2_SECRET_ACCESS_KEY` | Yes (for R2) | Coordinator only | R2 API token secret key paired with `CLOUDFLARE_R2_ACCESS_KEY_ID` for local HMAC-SHA256 AWS SigV4 presigning. |
| `OPENMAPZIM_SEED_TOKEN` | Optional | Coordinator / Seeders | Optional invite/operator bootstrap token enabling per-token 30-day leased-volume quotas (`429 quota_exceeded`) and instant token revocation (`403 token_revoked`). |

---

## 8. Risks & Mitigations

| Risk | Mitigation |
| :--- | :--- |
| **Presigned URL sharing / leakage** | Hard clamp `X-Amz-Expires <= 900` (`15 min`), single-object `GET` scope, Ed25519 caller signature, optional `OPENMAPZIM_SEED_TOKEN` 30-day byte quota + instant revocation, and automatic per-pack cutoff at `10` verified seeders. |
| **Leecher claims to seed but serves nothing** | Starter Lease allows **1 pack only**. Requesting pack `>= 2` triggers live `/openmapzim/bao-range/1` Proof-of-Seeding audit (`2–3` random `16 KiB` offsets verified against 32-byte `BLAKE3` root, `< 5 s` timeout). |
| **Coordinator key compromise** | Coordinator holds an **Object Read–only** R2 token scoped solely to `nosignalmesh-seed-private` (cannot write, overwrite, or delete master objects), and rotates cleanly without rebuilding clients. |
| **Public hygiene / topology leak** | `openmapzim.bootstrap.v1` enforces the zero-IP invariant and excludes R2 URLs; `tests/test_public_repo_hygiene.py` gates all public commits. |
| **Stale partial uploads exposed to nodes** | `scripts/sync_drive_to_nas_and_r2.sh` atomically hardlinks from `_drive_staging/<release>/<slug>/` into flat `downloads/` only when **both** `.zim` and `.zim.idx` are present. |

---

## 9. Success Criteria & R2 Sunset Conditions

R2 Seed-Gate is considered ready for **Phase SG-4 sunset** when:
1. `100%` of flagship release packs are published to `archive.org` in `<70 GB` wave items with verified HTTP `Range` and `.torrent`/WebSeed availability.
2. Core packs sustain `>= 10` verified live seeders over `/openmapzim/bao-range/1` (`status` reports `swarm_healthy: true`).
3. Waterfall clients complete full and partial downloads seamlessly from `Iroh Swarm` and `Archive.org` with zero R2 leases issued over a consecutive 14-day soak window.
4. `nosignalmesh-seed-private` is drained and deleted with zero user-facing disruption, reducing recurring storage cost to `$0/mo`.
