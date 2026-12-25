# NoSignalDrop — Field Mission Drop Implementation Plan

> **Companion Documents:** [`FIELD_MISSION_DROP_SPEC.md`](FIELD_MISSION_DROP_SPEC.md) · [`FIELD_MISSION_DROP_VALIDATION_SPEC.md`](FIELD_MISSION_DROP_VALIDATION_SPEC.md) · [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md)

- **Document Status:** Canonical v1.0
- **Methodology:** Test-Driven Development (TDD) with cross-runtime contract parity (Rust ↔ Python ↔ TypeScript ↔ Swift/Kotlin) and air-gapped validation gates `FMD-V01`–`FMD-V14`.

---

## 1. Phase Overview

```mermaid
flowchart LR
    D0["Phase D0\nProtocol & Contract TDD\n(Rust + Python)"]
    D1["Phase D1\nServer, Slicer & Viewer\n(Manifest + /drop + PACE QR)"]
    D2["Phase D2\nRust UniFFI Mobile Bridge\n(Scoped ACL + Rally Swarm)"]
    D3["Phase D3\nAndroid Native\n(LocalOnlyHotspot + 1-Scan QR)"]
    D4["Phase D4\niOS Native\n(NEHotspot + Multipeer + Live Activity)"]

    D0 --> D1 --> D2
    D2 --> D3
    D2 --> D4
```

| Phase | Target Runtimes / Surfaces | Primary Exit Gate |
| :--- | :--- | :--- |
| **D0** | Rust `ticket.rs` + Python `terrazim/mesh/mission_drop.py` + `tests/test_field_mission_drop_tdd.py` | Unit & parity tests green (`FMD-V01`–`FMD-V08`, `FMD-V11`–`FMD-V12` contract layer) |
| **D1** | `terrazim/mission/server.py`, `terrazim/mesh/node.py`, `rust/openmapzim-iroh/src/sidecar.rs`, `viewer/src/tools/mission_slicer_ui.ts`, `site/mesh/` | Server manifest publish, `/drop` captive page, PACE QR auto-pivot in Viewer (`FMD-V09`–`FMD-V10`) |
| **D2** | `rust/openmapzim-iroh/src/uniffi_api.rs`, `lan_drop.rs`, `swarm.rs`, `blob_store.rs` | UniFFI XCFramework/AAR exports, `manifest_only` ACL enforcement, LAN Rally Swarm |
| **D3** | Android Kotlin (`org.nosignalmaps.app`) | `LocalOnlyHotspot`, `WifiNetworkSpecifier`, Foreground Service, 1-scan QR (`FMD-V13`–`FMD-V14`) |
| **D4** | iOS Swift (`org.nosignalmaps.app`) | `NEHotspotConfigurationManager`, Multipeer Connectivity fallback, Live Activity (`FMD-V13`–`FMD-V14`) |

---

## 2. Phase D0 — Protocol & Contract TDD *(Delivered in Current Swarm)*

**Goal:** Lock down the wire schema, validation rules, byte budgets, and pure-logic planners before wiring HTTP handlers, UI, or native radios.

### Deliverables
1. **Rust Contract (`rust/openmapzim-iroh/src/ticket.rs`):**
   - Derive `Default` on `MissionQrPayload` and add backward-compatible optional fields `m`, `g`, `p`, `w` (`#[serde(default, skip_serializing_if = "Option::is_none")]`).
   - Implement `MissionQrPayload::validate_qr_budget()` enforcing `<= 520` B encoded URI and strict `w` tuple validation (`ssid <= 32`, `password` empty or `8..=63`, `security` in `WPA2|WPA3|WPA|nopass`, zero control/delimiter chars).
   - Add `MissionManifestV1`, `MissionManifestPack`, `MissionManifestAoi`, and `PacePinSpec` with `validate()` enforcing `schema == "nosignalmaps.mission-manifest.v1"`, `share_scope == "manifest_only"`, `<= 4096` B JSON, 64-hex BLAKE3 digests, path-traversal checks, and hard rejection of `personal_tracks*`.
   - Update `MissionQrPayload` literals in `lan_drop.rs` and `qr_svg.rs` cleanly.
   - Unit tests: `mission_qr_with_wifi_hotspot_and_pace_roundtrip`, `mission_manifest_v1_rejects_private_tracks_and_oversized_payload`.
2. **Python Mirror Contract (`terrazim/mesh/mission_drop.py`):**
   - Pure-stdlib module exposing:
     - Constants: `MAX_QR_URI_BYTES = 520`, `INLINE_QR_PIVOT_BYTES = 260`, `MAX_MANIFEST_BYTES = 4096`.
     - `WifiHotspotSpec` + `format_wifi_qr_string()` + `to_compact_tuple()` / `from_compact_tuple()`.
     - `build_mission_qr_uri()` / `decode_mission_qr_uri()` (canonical `nosignalmaps://m?v=1&d=`, legacy `terrazim://m?v=1&d=` accepted).
     - `build_mission_manifest()` / `validate_mission_manifest()`.
     - `select_qr_mode()` (inline vs. auto-pivot to `m` above `260` B or `len(packs) > 1`).
     - `plan_virtual_range_pull()` (exact `.zim.idx` tile subset, `16 KiB` BAO chunk alignment, delta dedup against owned chunk hashes).
     - `select_field_transport()` (`lan_direct`, `android_local_only_hotspot`, `ios_guided_hotspot_or_multipeer`).
     - `evaluate_mobile_share_guardrails()` (`600 s` idle auto-stop, `< 20%` low-battery cutoff unless charging).
3. **TDD Suite (`tests/test_field_mission_drop_tdd.py`):**
   - Maps directly to gates `FMD-V01`–`FMD-V14` (contract, SVG V1–V15 render, legacy compat, virtual pull math, private-track hard block, transport matrix, guardrails, and Rust parity via `cargo test --offline ticket::tests`).

### Verification Commands
```bash
cd rust/openmapzim-iroh && cargo test --offline ticket::tests && cargo test --offline qr_svg::tests && cargo test --offline lan_drop::tests && cargo build --offline --bin nosignalmesh-node
.venv/bin/pytest -q tests/test_field_mission_drop_tdd.py
```

---

## 3. Phase D1 — Server, Slicer & Viewer Integration

**Goal:** Enable one-click Mission Manifest publishing, QR generation, and browser-accessible `/drop` fallback directly from existing self-hosted server and viewer tooling.

### Work Items
1. **Slicer & Mesh Server Integration (`terrazim/mission/server.py`, `terrazim/mesh/node.py`):**
   - Add `?publish_mesh=1` option on `POST /api/mission/slice` (and bullseye slice endpoint) to compute/store a `nosignalmaps.mission-manifest.v1` JSON blob (`<= 4096 B`) in the mesh blob store and return `{ manifest_root, manifest_uri, qr_uri, qr_mode, qr_bytes }`.
   - When `publish_mesh=1` targets an existing regional `.zim` + `.zim.idx`, skip `.zip` build entirely (Mode B virtual manifest publishing).
   - Add `GET /api/mesh/manifests/<blake3_root>` (enforcing `manifest_only` validation and `personal_tracks*` block) and `POST /api/mesh/manifests` (validated upload for desktop/server UI).
   - Keep Rust `sidecar.rs` parity for paired container deployments.
2. **Captive `/drop` HTTP Fallback:**
   - Add read-only `GET /drop` (and `GET /drop/<token>`) serving an air-gapped, self-contained HTML page with mission metadata, pack checklist, `.zim` + `.zim.idx` `206 Partial Content` Range download links, stock-camera `WIFI:` instructions, and copyable `nosignalmaps://` URI.
   - Enforce `share_scope == "manifest_only"`, session token `t` check (when configured), and `personal_tracks*` hard block.
3. **Viewer UI (`viewer/src/tools/mission_slicer_ui.ts` & `bullseye_ui.ts`):**
   - Add **"Publish to Mesh & Show Mission QR"** action wired to PACE pins (`p`), polygon polyline (`g`), and live `iroh` ticket.
   - Upgrade QR preview to display auto-pivot badge (`Inline` vs. `Manifest`), byte count vs. `520 B` budget, 1-tap **Copy URI** (SMS/Meshtastic), and **Stock-Camera 2-QR** toggle.
   - Keep `viewer/dist/` strictly `< 1.5 MB` and `0` external network requests.
4. **Tests:**
   - Extend Python API tests and offline Playwright E2E verifying `publish_mesh=1`, manifest fetch, `/drop` `206` range download, `403`/`400` rejection of `personal_tracks.zim`, and PACE QR rendering with zero overflow at `390×844` and `1440×900`.

---

## 4. Phase D2 — Rust UniFFI Mobile Bridge

**Goal:** Expose the full NoSignalDrop engine to Kotlin (Android) and Swift (iOS) with zero Python or Docker dependency on mobile devices.

### Work Items
1. **UniFFI Exports (`rust/openmapzim-iroh/src/uniffi_api.rs`):**
   - Add bindings for `encode_mission_qr(payload)`, `decode_mission_qr(uri)`, `build_and_store_manifest(spec)`, `fetch_and_validate_manifest(ticket, root)`, `plan_virtual_range_pull(idx_path, aoi_json)`, and `start_drop_session(config)` / `stop_drop_session()`.
   - Return structured progress events (bytes verified, chunks skipped via dedup, peer count, active transport, guardrail stop reason).
2. **Scoped Share ACL (`manifest_only`):**
   - Enforce an explicit allowlist of `(blake3_root, optional_idx_root)` pairs per active drop session inside `router.rs` / `blob_store.rs` stream handlers.
   - Hard-deny any request for a root outside the active session's manifest or associated with `private_sync_key.json`.
3. **Trailhead 1-to-Many Rally Swarm (`swarm.rs` & `lan_drop.rs`):**
   - Enable local-only peer gossip over hotspot/LAN subnet so receivers share completed `16 KiB` BAO chunk groups (or `1 MiB` / `4 MiB` pieces) using **LAN Rarest-First** scheduling.
   - Add multi-peer swarm integration test verifying `>= 3` local nodes converge on identical BLAKE3-verified bytes while capping sender #0 egress well below `(N - 1) × file_size`.
4. **Mobile Build Artifacts:**
   - Automate offline-checked XCFramework (iOS arm64 + simulator) and AAR/jniLibs (Android arm64-v8a + x86_64) build scripts.

---

## 5. Phase D3 — Android Native (`org.nosignalmaps.app`)

**Goal:** True zero-cell, zero-SIM trailhead sharing and 1-scan auto-join on Android.

### Work Items
1. **Ephemeral Hotspot Host (`WifiManager.startLocalOnlyHotspot`):**
   - Request runtime nearby-Wi-Fi / location permissions cleanly with clear rationale UI.
   - Start `LocalOnlyHotspot`, capture generated SSID/WPA2 passphrase and gateway IP, start local scoped QUIC + Captive HTTP `/drop` server on port `8094`, and emit unified 1-scan QR (`w: [ssid, pass, "WPA2"]`, `s: "http://<ap-ip>:8094/drop"`).
   - Provide **Stock-Camera Fallback** toggle rendering `WIFI:T:WPA2;...` QR + `/drop` URL QR.
2. **1-Scan Receiver (`WifiNetworkSpecifier`):**
   - Parse `nosignalmaps://m?v=1&d=...` in the in-app camera scanner, bind specifically to the peer's hotspot via `ConnectivityManager.requestNetwork`, fetch manifest, show **Layer-Selection Checklist** (free-space check + optional imagery opt-out), and run chunk-resumable BAO pull.
3. **Foreground Service & Guardrails:**
   - Persistent notification showing active peers, throughput, and 1-tap **Stop Sharing**.
   - Acquire partial wake-lock and `WifiLock` only while session is active; enforce `600 s` idle auto-stop and `< 20%` battery cutoff (unless charging).
4. **ATAK / iTAK Export Boundary:**
   - Keep raw `.zim` + `.zim.idx` for all native drops; expose explicit *"Export for ATAK (.zip)"* action strictly on the receiver's pack detail menu.

---

## 6. Phase D4 — iOS Native (`org.nosignalmaps.app`)

**Goal:** Seamless 1-scan receive from Android/servers, guided iOS hosting, and zero-cell iOS ↔ iOS fallback.

### Work Items
1. **1-Scan Receiver (`NEHotspotConfigurationManager`):**
   - Configure Hotspot Configuration entitlement; in-app QR scanner parses `w` and calls `NEHotspotConfigurationManager.shared.apply(config)` with `joinOnce = true`.
   - Upon join confirmation, fetch manifest, display **Layer-Selection Checklist**, and run UniFFI BAO range-pull with chunk-level resume.
2. **Guided Off-Grid Sender UX:**
   - Auto-detect shared LAN (`NWPathMonitor` / Bonjour mDNS) → immediate `lan_direct` QR.
   - Off-grid without router → show guided selector:
     1. Join teammate's Android hotspot or camp router.
     2. Enable **Personal Hotspot** helper (when carrier plan allows) with inline `w` credential entry & QR display.
     3. Launch **Apple Multipeer Connectivity** (`MCNearbyServiceAdvertiser` / `MCSession`) for zero-cell **iOS ↔ iOS** peer discovery and stream transfer bridged into the same BLAKE3 verifier.
3. **Live Activity & Guardrails:**
   - Keep screen-awake lock + Live Activity / Dynamic Island transfer status while active; enforce `600 s` idle auto-stop and `< 20%` battery cutoff (unless charging).
   - Provide **Share URI (SMS / Meshtastic)** and **Stock-Camera 2-QR** toggles on the Share Sheet.

---

## 7. Dependencies & Risk Mitigations

| Risk | Mitigation |
| :--- | :--- |
| iOS restricts background Wi-Fi AP creation and long background sockets | Explicit guided hotspot UX + Apple Multipeer Connectivity fallback for iOS ↔ iOS + Live Activity / idle cutoff transparency. |
| Large multi-layer / 4-pin PACE payloads break QR scan reliability | Strict `INLINE_QR_PIVOT_BYTES = 260` automatic pivot to Manifest Mode (`m`) and `MAX_QR_URI_BYTES = 520` hard cap (QR V15 ECC-L). |
| Receivers run out of storage on trail | Layer-selection checklist defaults optional heavy layers off when tight + virtual PACE `.zim.idx` range-pull downloads only needed tiles. |
| Accidental sharing of personal GPS tracks | Triple-layer hard block (`personal_tracks*`) in Rust validation, Python validation, and HTTP/QUIC ACL + separate `private_sync_key.json` identity. |
| Existing packs / legacy `terrazim://` QR links stop working | Dual-accept legacy `terrazim://` / `openmapzim://` schemes and optional-field serde defaults across every phase. |
