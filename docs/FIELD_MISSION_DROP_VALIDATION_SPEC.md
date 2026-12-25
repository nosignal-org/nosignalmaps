# NoSignalDrop — Field Mission Drop Validation Specification

> **Companion Documents:** [`FIELD_MISSION_DROP_SPEC.md`](FIELD_MISSION_DROP_SPEC.md) · [`FIELD_MISSION_DROP_PLAN.md`](FIELD_MISSION_DROP_PLAN.md) · [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md)

- **Document Status:** Canonical v1.0
- **Scope:** Acceptance gates `FMD-V01` through `FMD-V14` covering QR protocol encoding, byte-budget auto-pivot, legacy compatibility, Mission Manifest v1 invariants, virtual `.zim.idx` range-pull, private-track isolation, transport selection matrix, mobile guardrails, and Airplane Mode field acceptance tests.
- **Canonical Phase D0 Verification Commands:**
  - Rust unit tests & build: `cd rust/openmapzim-iroh && cargo test --offline ticket::tests && cargo test --offline qr_svg::tests && cargo test --offline lan_drop::tests && cargo build --offline --bin nosignalmesh-node`
  - Python TDD & validation suite: `.venv/bin/pytest -q tests/test_field_mission_drop_tdd.py`
  - Repo hygiene gate: `.venv/bin/pytest -q tests/test_public_repo_hygiene.py`

---

## 1. Validation Gate Matrix (`FMD-V01`–`FMD-V14`)

| Gate ID | Category | Verification Criterion / Invariant | Target Phase & Test Suite |
| :--- | :--- | :--- | :--- |
| **`FMD-V01`** | Unified QR Round-Trip & Wi-Fi `w` Encoding | `MissionQrPayload` with `iroh`, `n`, `b`, `g`, `p`, `l`, `z`, `r`, `w: [ssid, pass, sec]`, `s`, and `t` encodes to `nosignalmaps://m?v=1&d=...`, decodes losslessly in both Rust and Python, renders cleanly via `encode_qr_svg()` (QR V1–V15 ECC-L), and stays `<= 350 B` typical / `<= 520 B` hard cap. | **D0** — `ticket::tests`, `test_field_mission_drop_tdd.py` |
| **`FMD-V02`** | Wi-Fi Tuple `w` Validation & Security | Rejects empty SSID, SSID `> 32` chars, password lengths `1..=7` or `> 63`, non-empty password with `security == "nopass"`, unknown security enum (outside `WPA2`, `WPA3`, `WPA`, `nopass`), and control/delimiter characters (`;`, `:`, `\n`, etc.) that break `WIFI:` QR parsing. | **D0** — `ticket::tests`, `test_field_mission_drop_tdd.py` |
| **`FMD-V03`** | QR Byte-Budget Auto-Pivot (`260 B` / Multi-Pack) | `select_qr_mode()` keeps single-pack compact missions inline (`<= 260 B`) and **automatically pivots to Mission Manifest Mode (`m`)** whenever inline URI length exceeds `260 B` OR `len(packs) > 1`. Encoders raise/err cleanly when any URI exceeds `520 B`. | **D0** — `test_field_mission_drop_tdd.py` |
| **`FMD-V04`** | Legacy Scheme & Schema Compatibility | Decodes legacy `terrazim://m?v=1&d=...` URIs, legacy `openmapzim://blob/...` tickets, and pre-extension JSON payloads omitting `m`, `g`, `p`, and `w`. New encoders strictly emit `nosignalmaps://` and `nosignalmesh://`. | **D0** — `ticket::tests`, `test_field_mission_drop_tdd.py` |
| **`FMD-V05`** | Mission Manifest v1 Validation & Size Cap | Accepts valid `nosignalmaps.mission-manifest.v1` JSON with `manifest_version: 1`, `share_scope: "manifest_only"`, 64-hex BLAKE3 roots, `expires_at > created_at`, and size `<= 4096 B`. Rejects wrong `schema`, wrong `share_scope`, invalid hex roots, expired manifests, and payloads `> 4096 B`. | **D0** — `ticket::tests`, `test_field_mission_drop_tdd.py` |
| **`FMD-V06`** | Private-Track Hard Block & Path Safety | Hard-rejects any manifest pack whose filename starts with `personal_tracks` (any case) or contains `/`, `\`, or `..`. Verifies `private_sync_key.json` identity remains distinct from public `node_key.json`. | **D0 / D1 / D2** — `ticket::tests`, `test_field_mission_drop_tdd.py`, D1 `/drop` ACL test |
| **`FMD-V07`** | Virtual PACE / Polygon `.zim.idx` Range-Pull | Given a `.zim.idx`, AOI/PACE pins (`1–4` pins, bitmask `1mi|5mi|25mi|100mi|uhd19`), and receiver's already-owned chunk hashes: selects exact intersecting tile subset, aligns byte ranges to `16 KiB` BAO chunk groups (`<= 4 MiB` per request), skips already-owned chunks (**delta dedup**), and creates **zero `.zip` files**. | **D0 / D2** — `lan_drop::tests`, `test_field_mission_drop_tdd.py` |
| **`FMD-V08`** | Native Format Boundary (No `.zip` on P2P Wire) | Verifies native phone-to-phone and server-to-phone drop manifests use `format: zim` (+ optional `idx_blake3_root`) and never wrap `.zim` packs into `.zip`. `.zip` is emitted strictly via explicit ATAK/iTAK export actions. | **D0 / D1 / D3 / D4** — `test_field_mission_drop_tdd.py`, D1/D3/D4 UI tests |
| **`FMD-V09`** | Server `publish_mesh=1` & Manifest Endpoints | `POST /api/mission/slice?publish_mesh=1` persists a valid `<= 4096 B` manifest, returns `manifest_root`, `qr_uri`, `qr_mode`, and `qr_bytes`; `GET /api/mesh/manifests/<root>` serves immutable JSON; Viewer `mission_slicer_ui.ts` renders inline vs. manifest badge, Copy URI, and 2-QR fallback with `0` external requests and `0` horizontal overflow at `390×844` & `1440×900`. | **D1** — Server API tests + offline Playwright E2E |
| **`FMD-V10`** | Captive `/drop` HTTP Fallback & Stock-Camera 2-QR | `format_wifi_qr_string()` generates valid `WIFI:T:<sec>;S:<ssid>;P:<pass>;;` strings. `GET /drop` serves an air-gapped HTML download page supporting `206 Partial Content` range requests strictly for manifest-listed packs, rejecting out-of-scope roots and `personal_tracks*` with `403`/`404`. | **D0 (formatter) / D1 (HTTP)** — `test_field_mission_drop_tdd.py`, D1 `/drop` suite |
| **`FMD-V11`** | Smart Transport Selection Matrix | `select_field_transport(platform, on_shared_lan, has_cell_signal)` returns: `lan_direct` for `server` or `on_shared_lan=True`; `android_local_only_hotspot` (with `w` + `/drop`) for Android off-grid; `ios_guided_hotspot_or_multipeer` for iOS off-grid. | **D0** — `test_field_mission_drop_tdd.py` |
| **`FMD-V12`** | Mobile Share Guardrails (Idle & Battery) | `evaluate_mobile_share_guardrails(idle_seconds, battery_pct, charging)` stops sharing at `idle_seconds >= 600` (`10 min`), stops/blocks when `battery_pct < 20` and `charging == False`, and permits sharing when `battery_pct < 20` and `charging == True` (with active warning). | **D0 / D3 / D4** — `test_field_mission_drop_tdd.py`, mobile instrumentation tests |
| **`FMD-V13`** | Trailhead 1-to-Many Rally Swarm & Resume | With `>= 3` receivers pulling the same pack over one hotspot/LAN, peers exchange completed `16 KiB` BAO chunk groups via LAN Rarest-First so sender #0 egress stays materially below `(N - 1) × file_size`. Disconnecting a receiver mid-transfer and re-scanning resumes from missing chunks without restarting from byte `0`. | **D2 / D3 / D4** — Multi-node Rust swarm test + physical device drill |
| **`FMD-V14`** | Airplane Mode Field Acceptance (iOS ↔ Android ↔ Server) | Physical devices in Airplane Mode (Wi-Fi enabled, zero SIM/cellular, zero internet): **(a)** Server → iOS & Android via `lan_direct` QR; **(b)** Android `LocalOnlyHotspot` → iOS 1-scan auto-join (`NEHotspotConfigurationManager`) + layer-checklist imagery opt-out + BLAKE3-verified `.zim` open; **(c)** Android → Android 1-scan auto-join (`WifiNetworkSpecifier`); **(d)** iOS → iOS via Apple Multipeer Connectivity fallback; **(e)** browser-only device downloads via `WIFI:` QR + Captive `http://<ap-ip>:8094/drop`; **(f)** URI copy-paste round-trip over SMS/Meshtastic text channel. | **D3 / D4** — Field acceptance checklist (signed per release) |

---

## 2. Detailed Phase D0 Cross-Runtime Parity Checklist

- [ ] `MissionQrPayload` fields match identically between `rust/openmapzim-iroh/src/ticket.rs` and `terrazim/mesh/mission_drop.py` (`iroh`, `m`, `n`, `b`, `g`, `p`, `l`, `z`, `r`, `w`, `s`, `t`).
- [ ] `MissionManifestV1` constants match identically: `schema = "nosignalmaps.mission-manifest.v1"`, `manifest_version = 1`, `share_scope = "manifest_only"`, `MAX_MANIFEST_BYTES = 4096`.
- [ ] QR size constants match identically: `INLINE_QR_PIVOT_BYTES = 260`, `MAX_QR_URI_BYTES = 520`.
- [ ] `ticket.rs` unit tests, `qr_svg.rs` unit tests, `lan_drop.rs` unit tests, and `cargo build --offline --bin nosignalmesh-node` all pass with exit code `0`.
- [ ] `.venv/bin/pytest -q tests/test_field_mission_drop_tdd.py` passes `100%` (including Rust parity invocation).
- [ ] `.venv/bin/pytest -q tests/test_public_repo_hygiene.py` passes with zero PII, homelab host/IP, or backlog ID leaks in any exported file.

---

## 3. Release Sign-Off Criteria for Airplane Mode Field Drill (`FMD-V14`)

Before marking NoSignalDrop ready for general field release:
1. Record device models, OS versions, pack filename, BLAKE3 root, file size, transfer duration, peak sender battery delta, and resumed-after-disconnect confirmation for each leg (`Server → iOS`, `Server → Android`, `Android → iOS`, `Android → Android`, `iOS → iOS Multipeer`, `Hotspot → Browser /drop`).
2. Confirm **0** `personal_tracks*` files appear in any manifest, QR, or `/drop` listing.
3. Confirm idle timer automatically tears down the ephemeral hotspot and releases the wake-lock after `10 min` with no active peers.
4. Confirm receiver's layer-selection checklist correctly skips unchecked optional layers while completing required layers with valid BLAKE3 verification.
