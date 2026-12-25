# NoSignalMesh Cross-Platform Standalone Binary Plan

- **Document Status:** Canonical v1.0
- **Branch:** `feat/nosignalmesh-cross-binary`
- **Primary Binary:** `nosignalmesh-node` (legacy alias `openmapzim-iroh`)
- **Companion Docs:** [Technical Specification (`NOSIGNALMESH_BINARY_SPEC.md`)](NOSIGNALMESH_BINARY_SPEC.md) · [Validation Specification (`NOSIGNALMESH_BINARY_VALIDATION_SPEC.md`)](NOSIGNALMESH_BINARY_VALIDATION_SPEC.md) · [Consolidation Plan (`MESH_CONSOLIDATION_PLAN.md`)](MESH_CONSOLIDATION_PLAN.md) · [Seed-Gate Spec (`SEED_GATE_SPEC.md`)](SEED_GATE_SPEC.md)

---

## 1. Objective

Ship a **zero-config, 1-click, cross-platform standalone binary** (`nosignalmesh-node`) that lets any operator or end user double-click a single executable on macOS, Linux (x86_64, ARM64, ARMv7), or Windows (x64, ARM64) and immediately:

1. Discover the live NoSignalMesh swarm (3 homelab seeder sites, optional R2 Seed-Gate, and HTTPS mirrors) dynamically via DNS TXT over HTTPS DoH + Ed25519-signed `nosignal.bootstrap.v1` — **zero hardcoded site IPs/URLs and zero binary rebuilds when sites or R2 rotate**.
2. Open a self-contained, offline-safe local Web UI (`http://127.0.0.1:<port>/`) with a **1-click "Start Downloading & Seeding"** workflow, default **50 GB (`51200 MiB`)** storage cap slider, verified catalog pack/region picker, live swarm telemetry, and mobile pairing QR.
3. Enforce a **strict loopback trust boundary**: localhost skips login only when bound strictly to loopback, peered from loopback, and matching an allowlisted loopback `Host` header (blocking DNS rebinding with `403 Forbidden`); binding to `0.0.0.0` or any LAN/WAN address enforces PBKDF2-HMAC-SHA256 admin authentication by default.

## 2. Explicit Scope Boundaries

- **In scope:**
  - `src/bootstrap_client.rs`: DNS TXT (`_nosignalmesh.nosignalmaps.com`) via HTTPS DoH (JSON + RFC 8484 wire fallback), Ed25519 verification of `nosignal.bootstrap.v1`, anti-rollback cache (`bootstrap_cache.json`), `nosignal.catalog.v1` fetching, compiled-in Mozilla root certs (`webpki-roots` + `rustls` ring).
  - `src/webui.rs` + `assets/webui.html`: self-contained dark tactical slate dashboard (`GET /`, `GET /mesh/`), strict CSP, zero external CDNs/fonts/scripts, login + first-boot password-change modals, quickstart controls, live polling, pairing QR.
  - `src/auth.rs` + `src/sidecar.rs` + `src/main.rs`: strict loopback trust / DNS-rebinding middleware (`ConnectInfo<SocketAddr>`), 3 new HTTP endpoints (`GET /api/mesh/bootstrap/status`, `POST /api/mesh/bootstrap/refresh`, `POST /api/mesh/quickstart`), free-port loopback auto-fallback, OS-native data dirs, browser auto-open helper, new CLI flags (`--quickstart`, `--no-open`, `--bootstrap-url`, `--bootstrap-channel`, `--bootstrap-pubkey`, `--storage-cap-gb`, `--print-version-json`).
  - Cross-platform hardening: Windows `ERROR_DISK_FULL` (`112`) ENOSPC parity in `src/metrics_db.rs`, `#[cfg(unix)]` guards where needed for Windows/static-musl builds.
  - Release packaging: `scripts/build_nosignalmesh_release.sh`, `.forgejo/workflows/nosignalmesh-release.yml`, `SHA256SUMS.txt`, and `release-manifest.json` covering all 7 target triples + `lipo` Universal macOS binary.
- **Out of scope:**
  - Replacing or removing existing `/sidecar/*`, `/api/mesh/*`, `/metrics`, or UniFFI `openmapzim_iroh` APIs (100% backward compatible).
  - Code signing / notarization (macOS Developer ID / Windows Authenticode) in this milestone — tracked separately for public GA.
  - Unsanctioned exposure of raw `.r2.dev` / `.r2.cloudflarestorage.com` URLs or IP literals in any signed bootstrap manifest, catalog, or DNS TXT record.
  - Committing compiled binaries under `dist/nosignalmesh/` to Git.

## 3. Work Packages & Swarm Ownership

| Work Package | Owner | Files Owned | Deliverable |
| :--- | :--- | :--- | :--- |
| **WP-1: Contracts & Specs** | `spec-architect` | `docs/NOSIGNALMESH_BINARY_{PLAN,SPEC,VALIDATION_SPEC}.md` | Canonical API, CLI, security, DNS/crypto, manifest schemas, and `NB-01..NB-28` test matrix. |
| **WP-2: Live DNS & Signed Bootstrap** | `dns-bootstrap-ops` | Cloudflare DNS TXT + hosted `v1/bootstrap.json`, `v1/beta.json`, `v1/catalog.json` (private key in Infisical) | Live `_nosignalmesh.nosignalmaps.com` TXT record, verified HTTPS bootstrap JSONs, 3-site seed `endpoint_id`s, and non-secret 64-hex public key. |
| **WP-3: Rust Bootstrap, Auth, CLI & Quickstart** | `rust-bootstrap-core` | `Cargo.toml`, `Cargo.lock`, `src/{lib,bootstrap_client,main,auth,sidecar}.rs` + cross-platform fixes | TDD implementation of DNS/DoH + Ed25519 bootstrap, DNS-rebinding & loopback trust middleware, quickstart orchestration, OS-native dirs, embedded TLS roots. |
| **WP-4: Embedded 1-Click Web UI** | `embedded-ui` | `src/webui.rs`, `assets/webui.html` | Self-contained offline-safe dashboard with CSP headers, bootstrap status, 50 GB slider, pack/region picker, live swarm/jobs/inventory, pairing QR, auth modals. |
| **WP-5: 7-Target Cross-Build & QA** | `cross-build-qa` | `scripts/build_nosignalmesh_release.sh`, `.forgejo/workflows/nosignalmesh-release.yml`, `dist/nosignalmesh/` (gitignored), validation report | 7-target + Universal macOS build, linkage checks, live tests across macOS arm64 / Rosetta x86_64 / Linux x86_64 / Linux arm64 / Docker armv7, PR. |

## 4. 7-Target Cross-Compilation Matrix

| # | Rust Target Triple | OS / Arch | Packaging | Verification Tier |
| :--- | :--- | :--- | :--- | :--- |
| 1 | `aarch64-apple-darwin` | macOS Apple Silicon (`arm64`) | `.tar.gz` (+ `Launch-NoSignalMesh.command`) | `verified_on_hardware` |
| 2 | `x86_64-apple-darwin` | macOS Intel (`x86_64`) | `.tar.gz` (+ `Launch-NoSignalMesh.command`) | `verified_in_emulator` (Rosetta 2) |
| 2b | `universal-apple-darwin` (`lipo`) | macOS Universal (`arm64` + `x86_64`) | `.tar.gz` (+ `Launch-NoSignalMesh.command`) | `verified_on_hardware` / `lipo -info` |
| 3 | `x86_64-unknown-linux-musl` | Static Linux `x86_64` | `.tar.gz` | `verified_on_hardware` (Linux x86_64) |
| 4 | `aarch64-unknown-linux-musl` | Static Linux `arm64` (RPi 4/5, Jetson, GB10) | `.tar.gz` | `verified_on_hardware` (ARM64 SBC / RPi) |
| 5 | `armv7-unknown-linux-musleabihf` | Static Linux `armv7` 32-bit (RPi 2/3/Zero 2W) | `.tar.gz` | `verified_in_emulator` (Docker `linux/arm/v7`) |
| 6 | `x86_64-pc-windows-gnu` | Windows x64 (`nosignalmesh-node.exe`) | `.zip` | `untested_on_hardware` (PE32+ static check) |
| 7 | `aarch64-pc-windows-gnullvm` | Windows ARM64 (`nosignalmesh-node.exe`) | `.zip` | `untested_on_hardware` (PE32+ check) |

## 5. Rollout & Verification Gates

1. **Contract freeze (WP-1):** `spec-architect` publishes plan/spec/validation docs and posts contract summary to implementation agents.
2. **TDD green (WP-3 + WP-4):** Unit and integration tests covering `NB-01`..`NB-21` pass under `cargo test` and `cargo clippy --all-targets`.
3. **Live key pinned (WP-2 → WP-3):** `dns-bootstrap-ops` publishes live signed manifests + DNS TXT and posts the 64-hex Ed25519 public key; `rust-bootstrap-core` embeds it in `DEFAULT_BOOTSTRAP_PUBKEYS`.
4. **Release matrix + live validation (WP-5):** Build all 7 targets + Universal macOS binary, verify binary linkage, execute `NB-22`..`NB-28` across real hardware/Rosetta/Docker, generate `release-manifest.json` + `SHA256SUMS.txt`, and record exact `test_status` per artifact (explicitly marking Windows targets `untested_on_hardware`).
5. **Backward compatibility:** Existing Docker deployments (`deploy/seeder-node/docker-compose.single.yml`), Python/iOS clients, `/sidecar/*` endpoints, `metrics.redb` state, and UniFFI bindings continue working unchanged.

## 6. Key Risks & Mitigations

| Risk | Mitigation |
| :--- | :--- |
| DNS spoofing or MITM redirects binary to attacker manifest | DNS TXT only provides a URL hint; Ed25519 verification against pinned `DEFAULT_BOOTSTRAP_PUBKEYS` is mandatory and never bypassed. |
| DNS rebinding attacks against unauthenticated `127.0.0.1:8094` | Loopback bind rejects any request whose `Host` header is not strictly `localhost`, `127.0.0.1`, or `[::1]` (optional port) with `403 Forbidden`. |
| Missing system CA bundles on static Linux musl / minimal scratch / Windows | Compile `webpki-roots` Mozilla CA roots directly into `reqwest` + `rustls` (ring provider). |
| `ring` / `aarch64-pc-windows-gnullvm` cross-compile toolchain friction | Validate tier-2 availability and zig/LLVM cross-linker early in WP-5 Phase 1; surface blockers before changing crypto dependencies. |
| User double-clicks binary when port `8094` is already bound | Auto-fallback to an OS-assigned free loopback port (`127.0.0.1:0`) when no explicit `--listen` port was specified, and open that exact URL in the browser. |
