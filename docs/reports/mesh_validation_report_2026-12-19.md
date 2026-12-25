# NoSignalMesh & NoSignalMaps — Validation Report & Security Summary

All **8 live Playwright validation screenshots** are refreshed and verified, all **4 UI polish items** from the previous review are visually resolved, and the **3-layer Mobile & MANET Control-Plane Security architecture** (split `--drop-listen` plane, offline iOS/Android biometrics + `LoopbackSessionGuard`, and air-gapped Ed25519 hardware-key challenge-response auth) is implemented, spec'd, and verified across Rust, Swift, iOS Simulator, Android Gradle, TypeScript, and Python.

---

## 1. Mobile & Off-Grid MANET Control-Plane Security

Standard browser WebAuthn **Passkeys** require a CA-trusted HTTPS RP domain (failing on raw IPs like `http://192.168.43.1:8094` and loopback `http://127.0.0.1`), and cloud-synced passkeys can stall when air-gapped. We shipped a 3-layer defense-in-depth architecture documented in [MOBILE_CONTROL_PLANE_SECURITY_SPEC.md](./docs/MOBILE_CONTROL_PLANE_SECURITY_SPEC.md):

1. **Split Control Plane vs. Data/Drop Plane:**
   - **Phone as seeder:** Never binds `/mesh/` or `/api/mesh/{config,auth,files}` on Wi-Fi/hotspot/MANET (`0.0.0.0`). On-device controls use in-process UniFFI or `127.0.0.1`/`::1` gated by `LoopbackSessionGuard` (32-byte per-launch ephemeral bearer token, constant-time compare).
   - **Field server / NAS:** Added `--drop-listen <SocketAddr>` (`NOSIGNAL_DROP_LISTEN`) serving `build_drop_only_router` (read-only `/drop*`, `/api/mesh/manifests/{root}`, `/api/mesh/blobs/{root}/range`, `/api/mesh/addr`, `/api/mesh/health`; returns `404` on all admin/auth/config/files routes).
2. **Offline Native Mobile Biometrics:**
   - **iOS:** `LAContext().evaluatePolicy(.deviceOwnerAuthentication, localizedReason:)` (Face ID / Touch ID + passcode fallback).
   - **Android:** `androidx.biometric:biometric:1.1.0` `BiometricPrompt` with `BIOMETRIC_STRONG | DEVICE_CREDENTIAL` (Fingerprint / Face + PIN/Pattern fallback).
3. **Passkey-Grade Air-Gapped Remote Server Auth (Ed25519 Challenge-Response):**
   - Added `POST/GET/DELETE /api/mesh/auth/keys` (full operator session required), plus exempt `POST /api/mesh/auth/challenge` (32-byte single-use `60 s` nonce) and `POST /api/mesh/auth/verify-key` (atomic nonce consume, strict Ed25519 verify, replay → `401 INVALID_CHALLENGE`, per-IP lockout) in both Rust (`ed25519-dalek`) and pure-stdlib Python (RFC 8032).
   - HTTPS-fronted servers (Caddy / Tailscale MagicDNS) can additionally layer standard WebAuthn Passkeys.

---

## 2. All 4 Validation Polish Items Resolved

1. **Mobile Companion `[hidden]` override fixed (`apps/mobile-companion/index.html`):** Added `[hidden] { display: none !important; }` so `#drop-stock-qr-panel` stays hidden when unchecked (`08_mobile_companion_drop_mobile.png`).
2. **Console header service pill & `/nosignalmesh/bwprobe/1` wrap fixed (`site/mesh/mesh.js`, `site/mesh/mesh.css`):** Displays `nosignalmesh-node · ok` (mapping legacy `openmapzim-node` / `terrazim-slicer` for display only) and keeps `/nosignalmesh/bwprobe/1 ?` cleanly on one line with zero overflow (`03_mesh_console_unlocked_desktop.png`).
3. **Mission QR URI `<textarea>` (`site/mesh/index.html`):** Increased from `rows="3"` to `rows="4"` so all 4 lines fit without clipping (`04_mesh_archive_qr_mission_desktop.png`).
4. **Captive `/drop/<root>` desktop fold (`terrazim/mesh/node.py`, `rust/openmapzim-iroh/src/sidecar.rs`):** Side-by-side `184×184` QR + URI + `Copy URI` on `@media (min-width: 641px)` puts the entire page comfortably above the `900px` desktop fold while preserving stacked `44px` mobile rows (`05_captive_drop_desktop.png`, `06_captive_drop_mobile.png`).

---

## 3. Refreshed Screenshots — NoSignalMesh Console (`1440×900`)

````carousel
![Operator Sign In Modal (1440×900)](<brain>/213e64d5-dd67-4baf-8dd5-257a58868a5c/validation_screenshots/01_mesh_login_desktop.png)
<!-- slide -->
![Mandatory First-Login Password Rotation (Cancel hidden)](<brain>/213e64d5-dd67-4baf-8dd5-257a58868a5c/validation_screenshots/02_mesh_mandatory_rotate_desktop.png)
<!-- slide -->
![Unlocked Console — nosignalmesh-node pill, single-line bwprobe label, admin controls](<brain>/213e64d5-dd67-4baf-8dd5-257a58868a5c/validation_screenshots/03_mesh_console_unlocked_desktop.png)
<!-- slide -->
![Archive QR Modal — All 4 lines of Mission QR URI visible (QR v8 · 190 B)](<brain>/213e64d5-dd67-4baf-8dd5-257a58868a5c/validation_screenshots/04_mesh_archive_qr_mission_desktop.png)
````

---

## 4. Refreshed Screenshots — Captive `/drop`, Viewer PACE QR & Mobile Companion

````carousel
![Captive /drop Desktop — Entire page + Copy URI + Wi-Fi Hint above 900px fold](<brain>/213e64d5-dd67-4baf-8dd5-257a58868a5c/validation_screenshots/05_captive_drop_desktop.png)
<!-- slide -->
![Captive /drop Mobile (390×844) — Stacked Rows, 44px Download Targets, Zero Overflow](<brain>/213e64d5-dd67-4baf-8dd5-257a58868a5c/validation_screenshots/06_captive_drop_mobile.png)
<!-- slide -->
![Map Viewer (1440×900) — PACE Bullseye Pins, Publish to Mesh, Manifest 309/520 B, Stock-Camera 2-QR](<brain>/213e64d5-dd67-4baf-8dd5-257a58868a5c/validation_screenshots/07_viewer_pace_qr_desktop.png)
<!-- slide -->
![Mobile Companion (390×844) — Stock-QR fallback cleanly hidden until checked](<brain>/213e64d5-dd67-4baf-8dd5-257a58868a5c/validation_screenshots/08_mobile_companion_drop_mobile.png)
````

---

## 5. Verification Summary

| Gate | Result |
| :--- | :--- |
| **Rust Unit & Integration Tests (`--offline`)** | `auth` (2/2), `ticket` (5/5), `qr_svg` (1/1), `lan_drop` (2/2), `uniffi_api` (2/2), `sidecar` drop-only + D1 (2/2) |
| **Rust Binary** | `nosignalmesh-node` built with `--drop-listen` & Ed25519 challenge-response |
| **iOS Simulator Build & Swift Tests** | `xcodebuild` **`BUILD SUCCEEDED`**, `swift test` **11/11 passed** (incl. `LoopbackSessionGuard`) |
| **Android Gradle APK** | `./gradlew :app:assembleDebug` **`BUILD SUCCESSFUL`** (with `androidx.biometric:biometric:1.1.0`) |
| **Mobile Companion TypeScript Build** | `npm run build` exit `0` |
| **Browser Screenshot Pass** | **8/8 captured**, `0` external requests, `0` page errors *(3 expected `501`s on #7 from static-only preview server rejecting `POST /api/mission/estimate`)* |
| **Pytest & Public Export Gate** | Full suite + `scripts/export_public_repo.sh` green |
