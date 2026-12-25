# Mobile & MANET Control-Plane Security Specification

> **Brand Alignment:** Canonical naming, URI schemes, ALPN protocols, and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).
> **Companion Documents:** [`FIELD_MISSION_DROP_SPEC.md`](FIELD_MISSION_DROP_SPEC.md) · [`NOSIGNALMESH_API_REFERENCE.md`](NOSIGNALMESH_API_REFERENCE.md) · [`NOSIGNALMESH_GUIDE.md`](NOSIGNALMESH_GUIDE.md)

- **Document Status:** Canonical v1.0
- **Scope:** Mobile Companion (`org.nosignalmaps.app`, iOS & Android), `nosignalmesh-node` (Rust), and `openmapzim-node` (Python compatibility layer)
- **Primary Security Goal:** Prevent untrusted peers on a shared Mobile Ad-Hoc Network (MANET), trailhead hotspot, or camp Wi-Fi from accessing operator controls, files, configuration, or private GPS tracks — while keeping authentication 100% functional air-gapped with zero cloud dependencies.

---

## 1. Threat Model: Shared MANET, Hotspot & Camp Wi-Fi

When devices rally off-grid over a shared Wi-Fi access point, Android Local-Only Hotspot, iOS Personal Hotspot, or field travel router (`192.168.43.0/24`, `10.0.0.0/8`), **network reachability does not imply operator trust**.

### Assumed Adversaries & Risks

| Threat | Vector | Impact if Unmitigated |
| :--- | :--- | :--- |
| **Rogue hotspot peer** | Neighbor joined to the same trailhead hotspot or camp Wi-Fi probes TCP ports (`:8094`, `:8095`) or sends spoofed HTTP requests to `/api/mesh/*` | Unauthorized rate/policy edits, file deletion, archive enumeration, or console takeover |
| **Local WebView / DNS-rebinding caller** | Malicious content or rogue process on the same device sends requests to `127.0.0.1` | Silent invocation of mobile control-plane endpoints without operator intent |
| **QUIC peer over-pull** | Receiver holding a valid Mission QR attempts to fetch unshared `.zim` roots or `personal_tracks*` files over `/nosignalmesh/bao-range/1` | Leakage of unlisted maps or private GPS track logs |
| **Credential replay & brute force** | Passive LAN observer replays a captured authentication message or sprays passwords against `/api/mesh/auth/*` | Session hijacking or unauthorized operator login |
| **Unattended unlocked device** | Unlocked phone or tablet at camp/staging area is picked up by a third party | Destructive file deletion, hotspot reconfiguration, or private-key export |

### Core Security Invariants

1. **Zero control plane on untrusted interfaces:** Phones never bind `/mesh/` or `/api/mesh/{config,auth,files}` to `0.0.0.0`; servers separate admin (`--listen`) from read-only drop (`--drop-listen`).
2. **Strict `manifest_only` data scope:** Private tracks (`personal_tracks*`) are unconditionally denied over both HTTP `/drop*` and QUIC `ShareScopeAcl`.
3. **100% offline authentication:** Operator unlock on phones and hardware-key login on remote nodes never rely on cloud identity providers, public CA roots, or internet-reachable WebAuthn sync services.
4. **Fail-closed defaults:** Missing tokens, non-loopback control requests, replayed nonces, invalid Ed25519 signatures, and unauthenticated admin calls all fail closed (`401` / `403` / `404`).

---

## 2. Architecture Overview: Three Defense Layers

```mermaid
flowchart TB
    subgraph Untrusted["Untrusted Peers (MANET / Trailhead Hotspot / Camp Wi-Fi)"]
        PEER["Neighbor Device\n(Browser / Receiver Phone)"]
    end

    subgraph Phone["Mobile Companion (iOS / Android)"]
        L2P["Layer 2: Offline Biometrics\n(LAContext / BiometricPrompt)"]
        LSG["Layer 1: LoopbackSessionGuard\n(127.0.0.1 / ::1 + 32B token)"]
        UNI["In-Process UniFFI Core\n(nosignalmesh)"]
        QACL["QUIC ShareScopeAcl\n(manifest_only)"]
    end

    subgraph Server["Field / Homelab Server (nosignalmesh-node)"]
        DROP["Layer 1: Drop-Only Listener\n--drop-listen 0.0.0.0:8095\n(read-only /drop*, manifests, range)"]
        ADMIN["Layer 1: Admin Listener\n--listen 127.0.0.1:8094\n(/mesh/, /api/mesh/{config,auth,files})"]
        L3["Layer 3: Air-Gapped Ed25519\nChallenge-Response\n(+ Optional HTTPS WebAuthn)"]
    end

    PEER -- "HTTP GET (read-only)" --> DROP
    PEER -- "QUIC /nosignalmesh/bao-range/1" --> QACL
    PEER -. "BLOCKED (404 / no route)" .-> ADMIN
    PEER -. "BLOCKED (not bound)" .-> LSG
    L2P --> UNI
    LSG --> UNI
    L3 --> ADMIN
```

---

## 3. Defense Layer 1 — Split Control Plane vs. Data/Drop Plane

Separating administrative routes from peer-facing data routes eliminates the entire class of network-reachable control-plane vulnerabilities even before authentication runs.

### 3.1 Mobile Devices (iOS & Android)

On smartphones and tablets:

- **Never bind control APIs to `0.0.0.0`:** `/mesh/`, `/api/mesh/config/*`, `/api/mesh/auth/*`, and `/api/mesh/files/*` must **never** be exposed on Wi-Fi, hotspot, cellular, or wildcard interfaces.
- **In-process UniFFI or loopback only:** Invoke node control operations directly through the embedded in-process UniFFI `nosignalmesh` core, or over a loopback-only HTTP socket (`127.0.0.1:<ephemeral>`).
- **`LoopbackSessionGuard` enforcement:** Every loopback control request must pass both checks implemented identically on iOS (`MissionDropCore.swift`) and Android (`NoSignalBiometricGuard.kt`):
  1. **Host allowlist:** Remote peer host must strictly match `127.0.0.1`, `::1`, or `localhost` (rejecting all RFC 1918 LAN/hotspot addresses such as `192.168.43.1` or `10.0.0.5`, link-local addresses, and public IPs).
  2. **Per-launch ephemeral bearer token:** At app launch, generate a fresh **32-byte cryptographically random hex token** held only in memory (never written to disk or shared over QR). Validate `Authorization: Bearer <token>` using **constant-time byte comparison** to prevent timing side channels.

### 3.2 Field & Homelab Servers (`nosignalmesh-node`)

On Linux/Docker/field-box deployments, run **two distinct Axum listeners** using split-listener mode:

- **Admin / Control Listener (`--listen 127.0.0.1:8094`):** Default loopback-only bind hosting the `/mesh/` operator console, `/api/mesh/auth/*`, `/api/mesh/config/*`, `/api/mesh/files/*`, `/api/mesh/summary`, `/api/mesh/storage/*`, and write/management routes. Reach it remotely only through SSH tunneling, WireGuard/VPN, or a TLS reverse proxy with authentication.
- **Data / Drop-Only Listener (`--drop-listen 0.0.0.0:8095` or `NOSIGNAL_DROP_LISTEN=0.0.0.0:8095`):** Serves `build_drop_only_router(state)` containing **only** read-only peer and captive-browser routes:
  - `GET /drop`
  - `GET /drop/{root}`
  - `GET /drop/file/{root}/{filename}`
  - `GET /api/mesh/manifests/{root}`
  - `GET /api/mesh/blobs/{root}/range`
  - `GET /api/mesh/addr`
  - `GET /api/mesh/health`
- **Hard route absence:** On the drop-only listener, `/mesh/`, `/api/mesh/auth/*`, `/api/mesh/config*`, `/api/mesh/files*`, `/api/mesh/summary`, `/api/mesh/storage*`, and `/sidecar/*` are **not mounted at all** and return `404 Not Found`. There is no auth bypass flag to accidentally expose them.

> [!NOTE]
> Running `--listen` and `--drop-listen` with the same socket address is an operator misconfiguration; always assign distinct ports (e.g., `127.0.0.1:8094` for admin and `0.0.0.0:8095` for field drops).

### 3.3 QUIC Data-Plane Isolation (`ShareScopeAcl`)

Every incoming `/nosignalmesh/bao-range/1` QUIC request is checked against `ShareScopeAcl` (`share_scope_acl` allowlist in `router.rs`):

- When a mission drop is active, only BLAKE3 roots explicitly enumerated in the published `nosignalmaps.mission-manifest.v1` manifest (`share_scope: "manifest_only"`) are permitted.
- Any request for an unlisted BLAKE3 root is rejected on the wire with error frame `manifest_only ACL denied`.
- Filenames beginning with `personal_tracks` (case-insensitive) and any path-traversal segments (`..`, `/`, `\`) are unconditionally hard-rejected during manifest publication, directory scanning, and HTTP `/drop/file/*` serving (`403 Forbidden`).

---

## 4. Defense Layer 2 — Offline Native Mobile Biometrics

### 4.1 Why Cloud-Synced WebAuthn Passkeys Fail Off-Grid

Standard browser WebAuthn / FIDO2 Passkeys are designed for public HTTPS origins and break down in air-gapped field environments for two fundamental reasons:

1. **CA-trusted HTTPS Relying Party (RP) domain requirement:** Browsers refuse to create or assert WebAuthn credentials on raw IP literals (`http://192.168.43.1:8094`, `http://203.0.113.10:8094`), plain HTTP (`http://127.0.0.1:8094`), or untrusted self-signed LAN certificates. Passkeys require a secure context backed by a valid domain `rpId` and CA-trusted TLS chain.
2. **Cloud-synced passkey availability stalls offline:** Consumer passkeys synced via cloud keychains (Apple iCloud Keychain, Google Password Manager, third-party vaults) can fail or stall when a fresh device, new profile, or WebView context tries to fetch/verify account state with zero cellular or internet connectivity.

Because a trailhead phone cannot depend on DNS, public CAs, or cloud keychains, local mobile operator unlock uses **100% offline OS hardware biometrics** with automatic device passcode fallback.

### 4.2 Native Platform Implementations

| Platform | Framework / API | Policy / Authenticators | Fallback | Network Dependency |
| :--- | :--- | :--- | :--- | :---: |
| **iOS** | `LocalAuthentication` (`LAContext`) | `.deviceOwnerAuthentication` (`NoSignalDropManager.swift`) | Face ID / Touch ID → iOS Device Passcode | None (100% offline) |
| **Android** | `androidx.biometric:biometric:1.1.0` (`BiometricPrompt`) | `BIOMETRIC_STRONG \| DEVICE_CREDENTIAL` (`NoSignalBiometricGuard.kt`) | Fingerprint / Strong Face → Android PIN / Pattern / Password | None (100% offline) |

### 4.3 Capacitor Bridge Contract

The web/TypeScript layer calls `TerraZimNativeBridge.authenticateOperator({ reason })` before sensitive local actions (e.g., deleting archives, exporting diagnostic configs, managing trusted operator keys, or toggling hotspot sharing):

```ts
export interface OperatorAuthResult {
  authenticated: boolean;
  method: string; // e.g., "biometric_device_owner", "web_fallback"
  error?: string;
}
```

- On native iOS/Android builds, `authenticateOperator` triggers the hardware prompt directly inside the OS Secure Enclave / Android Keystore path and resolves only after explicit user presence verification.
- When running inside a non-native desktop browser context (`!isNative`), the bridge returns `{ authenticated: true, method: "web_fallback" }`, and server-side session authentication (Layer 3 / password session) remains authoritative.

---

## 5. Defense Layer 3 — Passkey-Grade Air-Gapped Remote Server Auth

When an operator manages a remote field box or homelab `nosignalmesh-node` over an air-gapped LAN, VPN, or SSH tunnel, **Ed25519 Hardware-Key Challenge-Response** provides asymmetric, phishing-resistant, replay-proof authentication with **zero TLS domain or cloud requirement**.

### 5.1 Key Storage (`admin_auth.json`)

Registered operator public keys are stored inside `<state_dir>/admin_auth.json` (`0600` permissions) under `operator_keys`:

```json
{
  "key_id": "a1b2c3d4e5f67890",
  "label": "Field-Tablet-Ed25519",
  "public_key_hex": "<64 lowercase hex chars (32-byte Ed25519 public key)>",
  "created_at": "2026-12-19T00:00:00Z"
}
```

- **`key_id` derivation:** First **16 lowercase hex characters** of `SHA-256(public_key_bytes)`.
- **Backward compatibility:** Missing `operator_keys` defaults to `[]` so existing `admin_auth.json` files load unchanged.
- **Registration & revocation guard:** `POST /api/mesh/auth/keys`, `GET /api/mesh/auth/keys`, and `DELETE /api/mesh/auth/keys/{key_id}` require a **full authenticated operator session** (`authenticated && !must_change_password`).

### 5.2 Challenge-Response Protocol (`/api/mesh/auth/{keys,challenge,verify-key}`)

```mermaid
sequenceDiagram
    participant Op as Operator Client (Keypair / Hardware Key)
    participant Srv as nosignalmesh-node (Admin Listener)

    Op->>Srv: POST /api/mesh/auth/challenge { key_id }
    Srv-->>Srv: Verify key_id exists; generate 32B random nonce (60s TTL, in-memory)
    Srv-->>Op: 200 { key_id, nonce, expires_in_s: 60, message: "nosignalmesh-auth-v1:<nonce>:<key_id>" }
    Op-->>Op: Sign UTF-8 bytes of `message` with Ed25519 private key
    Op->>Srv: POST /api/mesh/auth/verify-key { key_id, nonce, signature_hex }
    Srv-->>Srv: Rate-limit check (per-IP lockout) + atomically consume nonce (single-use)
    Srv-->>Srv: Verify 64B signature (verify_strict in Rust / RFC 8032 stdlib in Python)
    Srv-->>Op: 200 Set-Cookie: nosignalmesh_session (HttpOnly; SameSite=Strict) + Bearer token
```

### 5.3 Cryptographic & Operational Hardening

| Control | Requirement |
| :--- | :--- |
| **Canonical message format** | Exact UTF-8 string `nosignalmesh-auth-v1:<nonce>:<key_id>` (domain-separated to prevent cross-protocol signature reuse) |
| **Nonce entropy & lifetime** | **32-byte** CSPRNG random hex (`64` hex chars), **60 s** TTL, stored strictly in memory (cleared on restart) |
| **Replay protection** | Nonce is **atomically removed/consumed** on first verification attempt — even if the signature check fails; any replay returns `401 INVALID_CHALLENGE` |
| **Signature verification (Rust)** | `ed25519_dalek::VerifyingKey::verify_strict` (rejects malleable/non-canonical `S` values and small-order public keys) |
| **Signature verification (Python)** | Pure-stdlib RFC 8032 Ed25519 verifier in `terrazim/mesh/auth.py` (validated against RFC 8032 test vector #1, zero external crypto dependencies) |
| **Brute-force protection** | Shares existing per-IP failure counter and lockout (`5` failures → `60 s` `429 AUTH_LOCKED` with `retry_after_s`) |
| **Session issuance** | Standard `nosignalmesh_session` HMAC-SHA256 cookie (`Path=/; HttpOnly; SameSite=Strict`, `12 h` TTL) plus JSON `token` for Bearer clients |

### 5.4 Optional Standard WebAuthn Passkeys (TLS-Fronted Servers Only)

When a `nosignalmesh-node` operator console is deliberately exposed behind a **valid CA-trusted HTTPS domain** — for example via **Caddy** (`https://mesh.example.internal`) or **Tailscale MagicDNS** (`https://node.example.ts.net`) — standard **WebAuthn / FIDO2 Passkeys** may be layered in front of (or optionally integrated with) the admin reverse proxy:

- **Use WebAuthn Passkeys when:** Reaching a fixed homelab or relay server over HTTPS with a real domain name and browser UI (e.g., YubiKey, Touch ID, Windows Hello).
- **Use Ed25519 Challenge-Response when:** Operating air-gapped, on raw LAN/RFC 1918 IP addresses (`http://192.168.43.1:8094`), inside headless CLI scripts, or on field devices with zero DNS/CA infrastructure.
- **Keep `--drop-listen` unauthenticated:** Never gate read-only captive `/drop*` endpoints behind WebAuthn, so stock phones joining a trailhead hotspot can still download published mission packs immediately.

---

## 6. Deployment Profiles Summary

| Environment | Admin Control Plane | Data / Drop Plane | Operator Unlock |
| :--- | :--- | :--- | :--- |
| **iOS / Android Companion** | In-process UniFFI or `127.0.0.1` + `LoopbackSessionGuard` | QUIC `/nosignalmesh/bao-range/1` + `ShareScopeAcl` (`manifest_only`) | Offline `LAContext` / `BiometricPrompt` + passcode fallback |
| **Air-Gapped Field Box / Camp AP** | `--listen 127.0.0.1:8094` (SSH/VPN only) | `--drop-listen 0.0.0.0:8095` (read-only `/drop*` + range) | Bootstrap password (rotated) + Ed25519 challenge-response |
| **Homelab Server Behind HTTPS** | `--listen 127.0.0.1:8094` behind Caddy / Tailscale MagicDNS TLS | Optional `--drop-listen` on trusted LAN VLAN | Ed25519 challenge-response + optional WebAuthn Passkey at TLS proxy |
