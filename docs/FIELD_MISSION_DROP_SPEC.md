# NoSignalDrop — Field Mission Drop Technical Specification

> **Brand Alignment:** Canonical naming, URI schemes, ALPN protocols, and legacy aliases are defined in [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md).
> **Companion Documents:** [`FIELD_MISSION_DROP_PLAN.md`](FIELD_MISSION_DROP_PLAN.md) · [`FIELD_MISSION_DROP_VALIDATION_SPEC.md`](FIELD_MISSION_DROP_VALIDATION_SPEC.md) · [`IROH_LIVE_MESH_SPEC.md`](IROH_LIVE_MESH_SPEC.md) · [`MESH_API_SPEC.md`](MESH_API_SPEC.md)

- **Document Status:** Canonical v1.0
- **Feature Name:** **NoSignalDrop** (Field Mission Drop over `NoSignalMesh` / Iroh QUIC + Guided Ephemeral Hotspot + Captive HTTP Fallback)
- **Primary Runtimes:**
  - Rust Core: `rust/openmapzim-iroh/src/ticket.rs`, `lan_drop.rs`, `blob_store.rs`, `uniffi_api.rs`
  - Python Contract & Server: `terrazim/mesh/mission_drop.py`, `terrazim/mesh/qr_svg.py`, `terrazim/mesh/node.py`, `terrazim/mission/server.py`
  - Web & Viewer: `site/mesh/` (`qr_lite.js`), `viewer/src/tools/mission_slicer_ui.ts`, `viewer/src/tools/bullseye_ui.ts`
  - Mobile Clients: iOS & Android (`org.nosignalmaps.app`) embedding UniFFI Rust `nosignalmesh`

---

## 1. Architecture & Zero-Regeneration Principles

Field teams sharing offline maps at a trailhead, camp, command post, or disaster staging area rarely have internet access, cellular signal, or spare CPU/storage to build duplicate archives on a phone. **NoSignalDrop** eliminates sender-side re-slicing and temporary `.zip` spikes by splitting transfers into two zero-regeneration modes over a strict native format boundary.

```mermaid
flowchart LR
    subgraph Sender["Sender (Server / Laptop / Phone)"]
        ZIM["Regional .zim\n(BLAKE3 32B root)"]
        IDX[".zim.idx\n(spatial tile index)"]
        MAN["Mission Manifest v1\n(<= 4096 B JSON)"]
        QR["Unified Mission QR v1\n(nosignalmaps://m?v=1&d=...)"]
    end

    subgraph Transport["Off-Grid / LAN Transport"]
        LAN["Shared LAN / mDNS\n(lan_mdns)"]
        AP["Ephemeral Hotspot\n(w: [ssid, pass, sec])"]
        MPC["iOS <-> iOS\nMultipeer Fallback"]
        HTTP["Captive /drop\nLocal HTTP Fallback"]
    end

    subgraph Receiver["Receiver (Phone / Tablet / Browser)"]
        SCAN["1-Scan In-App QR\n(or Stock Camera 2-QR)"]
        CHK["Layer Checklist &\nDelta Bitfield Check"]
        PULL["16 KiB BAO Range-Pull\n(QUIC /nosignalmesh/bao-range/1)"]
        STORE["Local .zim + .zim.idx\n(Chunk-Verified & Resumable)"]
    end

    ZIM --> QR
    MAN --> QR
    QR --> SCAN
    SCAN --> LAN & AP & MPC & HTTP
    LAN & AP & MPC --> PULL
    HTTP --> STORE
    IDX --> CHK
    CHK --> PULL
    ZIM --> PULL
    PULL --> STORE
```

### 1.1 Mode A — Instant Re-Share (`0 s` Build)
- Any existing regional `.zim`, basemap, imagery pack, street archive, or previously sliced mission pack can be shared with **one tap**.
- **Zero CPU regeneration:** reuses the file's already-computed 32-byte BLAKE3 root and BAO outboard tree (`blob_store.rs`).
- Emits a compact `nosignalmaps://m?v=1&d=...` Mission QR referencing the `nosignalmesh://blob/<endpoint_id>/<blake3_root>?size=...` ticket (or `nosignalmesh://node/...` + manifest root `m` for multi-pack drops).

### 1.2 Mode B — Virtual PACE / Polygon Range-Pull (Zero Sender Re-Slicing)
When a sender holds a large regional `.zim` (e.g., an entire state or mountain range) and teammates only need a custom polygon or 1–4 PACE concentric bullseye pins:
1. Sender publishes a **Mission QR** carrying either inline AOI parameters (`b`, `g`, `p`) or a **Mission Manifest v1** root (`m`) referencing the sender's existing regional `.zim` **and** its companion `.zim.idx` spatial index.
2. Receiver scans the QR, resolves the sender over QUIC (`ALPN /nosignalmesh/bao-range/1`), and fetches the small `.zim.idx` first.
3. Receiver locally intersects `.zim.idx` entries against the AOI polygon or PACE bullseye rings (`select_tiles_for_bbox` / `select_tiles_for_bullseye` in `lan_drop.rs` and `plan_virtual_range_pull` in `terrazim/mesh/mission_drop.py`).
4. Receiver inspects its local BAO chunk bitfield / owned chunk hashes, skips every chunk it already possesses (**automatic BLAKE3 deduplication & delta resume**), coalesces missing byte offsets into aligned **`16 KiB` BAO chunk groups** (`BAO_CHUNK_GROUP_BYTES = 16_384`, max single request `MAX_RANGE_LENGTH_BYTES = 4_194_304` = `4 MiB`), and pulls only the missing ranges directly out of the sender's existing `.zim`.
5. **Sender-side overhead:** zero temporary `.zip`, zero `2×` disk spike, zero sender re-encoding, and full chunk-level resume if a peer walks out of Wi-Fi range.

### 1.3 Format Boundary (Native `.zim` + `.zim.idx` vs. ATAK `.zip`)

| Transfer Path | Format on the Wire | Rationale |
| :--- | :--- | :--- |
| **Native phone-to-phone & server-to-phone (NoSignalMaps)** | Raw `.zim` + `.zim.idx` (or partial `16 KiB` BAO byte ranges) | Zero `2×` disk duplication, chunk-level BLAKE3 verification, resumable, cross-mission deduplication, zero zip-bomb or temp-file risk. |
| **Explicit *"Export for ATAK / iTAK (.zip)"*** | `.zip` / `.mbtiles` / `.kmz` | Strictly on-demand export path for third-party TAK clients that require bundled tile archives or data packages. |
| **Standalone stock Kiwix archive (`--bundle-viewer`)** | Self-contained `.zim` with embedded viewer core | Strictly for offline users running stock Kiwix without the NoSignalMaps app. |

> [!IMPORTANT]
> Native phone-to-phone **NoSignalDrop** sessions MUST NEVER wrap `.zim` packs into `.zip` containers.

---

## 2. Unified Mission QR v1 Protocol

**Canonical URI Prefix:** `nosignalmaps://m?v=1&d=<base64url(zlib-JSON)>`
**Legacy Alias (Parse-Only):** `terrazim://m?v=1&d=<base64url(zlib-JSON)>` (always accepted on decode; never emitted by new generators)
**Compression:** RFC 1950 zlib level 9 (`flate2::Compression::best()` in Rust; `zlib.compress(..., level=9)` in Python), encoded with unpadded RFC 4648 URL-safe Base64 (`URL_SAFE_NO_PAD`).

### 2.1 Payload Fields (`MissionQrPayload`)

Backward-compatible extension of `MissionQrPayload` in `rust/openmapzim-iroh/src/ticket.rs` and `terrazim/mesh/mission_drop.py`. Every newly added field uses `#[serde(default, skip_serializing_if = "Option::is_none")]` so legacy payloads omitting `m`, `g`, `p`, or `w` continue to decode cleanly.

| Key | Type | Required | Constraints & Semantics |
| :--- | :--- | :--- | :--- |
| `iroh` | `string` | Yes | Compact peer ticket: `nosignalmesh://blob/<endpoint_id>/<blake3_root>?size=...` or `nosignalmesh://node/<endpoint_id>` (legacy `openmapzim://` and `iroh://<short_id>@<addr>/<root>` accepted on parse). |
| `m` | `string` | No | 64-char hex **Mission Manifest v1** BLAKE3 root (`nosignalmaps.mission-manifest.v1`, `<= 4096 B` JSON fetched first before any pack data). |
| `n` | `string` | No | Human-readable mission name (`<= 48` UTF-8 chars recommended for QR budget). |
| `b` | `[f64; 4]` | No | Bounding box `[west, south, east, north]` rounded to `5` decimal places (`~1.1 m` precision). |
| `g` | `string` | No | Optional **Google Encoded Polyline** for arbitrary polygon AOI geometry. |
| `p` | `[[f64; 4]]` | No | Optional compact **PACE pins** (`1..4` pins): `[role_idx, lat, lon, rings_bitmask]`. See §2.2. |
| `l` | `string[]` | No | Requested layer IDs: subset of `terrain`, `imagery`, `trails`, `streets`, `lands`, `ham`, `basemap` (plus legacy aliases such as `lidar`). |
| `z` | `u8` | No | Maximum requested Slippy Map zoom level. |
| `r` | `string` | No | Optional Google Encoded Polyline for a planned route. |
| `w` | `string[]` | No | Optional ephemeral Wi-Fi hotspot tuple `[ssid, password]` or `[ssid, password, security]`. See §2.3. |
| `s` | `string` | No | Optional local HTTP fallback URL (e.g., `http://<ap-ip>:8094/drop`). |
| `t` | `string` | No | Optional short-lived ephemeral share token or PIN. |

### 2.2 Compact PACE Pin Encoding (`p`)

Each element of `p` is a 4-number tuple `[role_idx, lat, lon, rings_bitmask]` (`lat`/`lon` rounded to 5 decimal places):

| Field | Value Mapping |
| :--- | :--- |
| `role_idx` | `0` = Primary (`P`), `1` = Alternate (`A`), `2` = Contingency (`C`), `3` = Emergency (`E`) |
| `rings_bitmask` bit `0` (`0x01`) | `1 mi` inner bullseye ring (high zoom, default `z15–z19`) |
| `rings_bitmask` bit `1` (`0x02`) | `5 mi` local ring (default `z14–z17`) |
| `rings_bitmask` bit `2` (`0x04`) | `25 mi` sector ring (default `z12–z13`) |
| `rings_bitmask` bit `3` (`0x08`) | `100 mi` regional ring (default `z8–z11`) |
| `rings_bitmask` bit `4` (`0x10`) | `uhd19` ultra-high-detail `z19` override |

### 2.3 Ephemeral Wi-Fi Hotspot Tuple (`w`) — 1-Scan Auto-Join

To support true off-grid **1-Scan In-App Auto-Join + Auto-Download**:
- Tuple shape: `[ssid, password]` (implies `security = "WPA2"`) or `[ssid, password, security]`.
- Validation rules (enforced identically in Rust `validate_qr_budget()` and Python `WifiHotspotSpec`):
  - `ssid`: non-empty, `<= 32` characters.
  - `password`: either `""` (valid only for `"nopass"`) or `8..=63` characters.
  - `security`: one of `"WPA2"`, `"WPA3"`, `"WPA"`, `"nopass"` (defaults to `"WPA2"` when omitted).
  - Neither `ssid` nor `password` may contain ASCII control characters (`< 0x20`, `0x7F`) or delimiters that break standard `WIFI:` QR escaping (`;`, `:`, `,`, `"` without escape, `\`).

### 2.4 QR Byte-Budget Discipline & Automatic Manifest Pivot

All QR generators target ISO/IEC 18004 Byte mode, **ECC Level L**, Versions **1–15** (`terrazim/mesh/qr_svg.py` and `site/mesh/qr_lite.js`):

| Threshold | Constant | Behavior |
| :--- | :--- | :--- |
| Inline Pivot | `INLINE_QR_PIVOT_BYTES = 260` | Whenever an inline multi-layer, polygon, or PACE QR URI exceeds `260` bytes **or** `len(packs) > 1`, the generator **automatically pivots to Mission Manifest Mode (`m`)** — storing the full pack list, polygon GeoJSON, routes, and PACE rings in a `<= 4096 B` manifest JSON blob and encoding only `iroh` + `m` (+ optional `n`, `w`, `s`, `t`) in the QR. |
| Typical Target | `<= 350` bytes | Fits comfortably in QR **V8–V12** for reliable scanning in glare, low light, and rain on phone screens. |
| Hard Cap | `MAX_QR_URI_BYTES = 520` | Fits in QR **V15 ECC-L**. Encoders MUST reject any payload exceeding `520` bytes rather than emitting an unscannable matrix. |

### 2.5 In-App 1-Scan QR vs. Stock Camera Fallback

Mobile operating systems do **not** allow a single arbitrary custom-scheme QR code scanned by the **stock OS camera** to simultaneously join a Wi-Fi network and launch an app with credentials. Therefore:
- **Primary path (In-App Scanner):** Receiver scans the single unified `nosignalmaps://m?v=1&d=...` QR inside the NoSignalMaps app. The app parses `w` and invokes:
  - **iOS:** `NEHotspotConfigurationManager.shared.apply(configuration)` (temporary ephemeral join).
  - **Android:** `WifiNetworkSpecifier.Builder` via `ConnectivityManager.requestNetwork(...)` (peer-to-peer Wi-Fi binding without disrupting saved home networks).
  - Once attached to the hotspot subnet, the app immediately dials `iroh` (or `s` HTTP fallback) and begins downloading.
- **Stock-Camera Fallback (Share Sheet Toggle):** Every Share Sheet includes a 1-tap toggle displaying a **2-step fallback** for teammates who do not yet have the app installed:
  1. Standard OS-native Wi-Fi QR: `WIFI:T:<sec>;S:<ssid>;P:<pass>;;` (via `format_wifi_qr_string`).
  2. Captive HTTP URL QR / link: `http://<ap-ip>:8094/drop` (serves browser download page, `.zim` + `.zim.idx` links, and app-install hints).

---

## 3. Mission Manifest v1 Schema (`nosignalmaps.mission-manifest.v1`)

When inline QR space is exceeded or a mission spans multiple packs/layers, the sender publishes an immutable JSON document hashed with BLAKE3 and referenced by `m` in the QR payload.

### 3.1 Hard Limits & Validation Rules

| Invariant | Rule |
| :--- | :--- |
| `schema` | MUST equal `"nosignalmaps.mission-manifest.v1"`. |
| `manifest_version` | MUST equal `1`. |
| `share_scope` | MUST equal `"manifest_only"` (prevents peers from browsing arbitrary sender directories). |
| Serialized size | Canonical UTF-8 JSON MUST be `<= 4096` bytes (`MAX_MANIFEST_BYTES = 4096`). |
| BLAKE3 hashes | Every `blake3_root` (and optional `idx_blake3_root`) MUST be exactly `64` hex characters representing a 32-byte digest. |
| Expiry | `expires_at` (ISO-8601 UTC timestamp) MUST be later than `created_at`; receivers warn/reject expired manifests unless explicitly overridden. |
| Path safety | `filename` MUST NOT contain `/`, `\`, or `..`. |
| **Private-track hard block** | Any pack whose filename starts with `personal_tracks` (case-insensitive) MUST be **hard-rejected** from appearing in a Mission Manifest or scoped share. |

### 3.2 Canonical JSON Example

```json
{
  "schema": "nosignalmaps.mission-manifest.v1",
  "manifest_version": 1,
  "mission_name": "North Ridge SAR",
  "created_at": "2026-12-19T12:00:00Z",
  "expires_at": "2026-12-20T12:00:00Z",
  "share_scope": "manifest_only",
  "aoi": {
    "mode": "pace_bullseye",
    "bounds": [-113.05, 37.18, -112.92, 37.31],
    "pace_locations": [
      {
        "role": "P",
        "name": "Trailhead ICP",
        "lat": 37.20015,
        "lon": -112.98742,
        "rings_bitmask": 7
      }
    ]
  },
  "packs": [
    {
      "filename": "nosignal_terrain_ridge_1m_2026-12.zim",
      "layer": "terrain",
      "format": "zim",
      "blake3_root": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "size_bytes": 184549376,
      "idx_blake3_root": "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210",
      "idx_size_bytes": 524288,
      "required": true
    },
    {
      "filename": "nosignal_imagery_ridge_1m_2026-12.zim",
      "layer": "imagery",
      "format": "zim",
      "blake3_root": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "size_bytes": 419430400,
      "idx_blake3_root": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "idx_size_bytes": 393216,
      "required": false
    }
  ],
  "routes": [],
  "alerts": null,
  "fallback_http_url": "http://192.168.49.1:8094/drop"
}
```

### 3.3 Enum Values
- `aoi.mode`: `"full_pack"` | `"polygon"` | `"pace_bullseye"` (optional `polygon_geojson` for `"polygon"`, optional `pace_locations[]` for `"pace_bullseye"`).
- `packs[].format`: `"zim"` | `"mbtiles"` | `"tak_zip"` | `"gpx"` | `"kml"`.
- `packs[].required`: boolean hint powering the receiver's layer-selection checklist (optional heavy layers such as satellite `imagery` default unchecked when receiver free space is tight).

> [!CAUTION]
> **Privacy Invariant:** Personal GPS track archives (`personal_tracks*`) live behind a strictly separate `private_sync_key.json` identity (`NodeIdentity::load_or_create_private_sync`) and are **hard-blocked** at manifest construction, manifest validation, and scoped-share ACL enforcement. They can never be leaked through NoSignalDrop.

---

## 4. Smart Transport Detection & Guided Hotspot Matrix

NoSignalDrop selects the fastest, lowest-friction local radio path automatically without requiring cellular coverage or internet relays:

| Environment | Platform | Selected Transport Plan | Behavior & User Flow |
| :--- | :--- | :--- | :--- |
| **Shared LAN / Offline Server / Camp Router** | `server`, `android`, `ios` (`on_shared_lan = true`) | `lan_direct` (`lan_mdns`) | Discovers peers via local mDNS / direct IP socket on the existing AP. Zero hotspot setup needed; `lan_mdns` transfers bypass WAN quotas and rate caps. |
| **Off-Grid / Zero Router** | `android` (`on_shared_lan = false`, no cell/SIM required) | `android_local_only_hotspot` | Starts `WifiManager.startLocalOnlyHotspot()` with ephemeral random SSID + WPA2 passphrase. Embeds `w: [ssid, pass, "WPA2"]` and `s: "http://<ap-ip>:8094/drop"` in the QR for 1-scan auto-join by Android or iOS receivers. |
| **Off-Grid / Zero Router** | `ios` (`on_shared_lan = false`) | `ios_guided_hotspot_or_multipeer` | Because iOS cannot programmatically start an unentitled local-only Wi-Fi AP without cellular/Personal Hotspot, the app guides the sender to pick the best available path: (1) join an Android teammate's or camp router's Wi-Fi if nearby, (2) toggle **Settings → Personal Hotspot** (when carrier plan permits) and enter/auto-fill `w`, or (3) use **Apple Multipeer Connectivity** (Wi-Fi Direct / AWDL + BLE discovery) for zero-cell **iOS ↔ iOS** drops. |

*(Cross-platform note: When an iOS device sends to an Android device with zero router and zero cellular service, the sender prompts the Android receiver to tap **"Host Hotspot"** so Android raises `LocalOnlyHotspot`, reversing only the Wi-Fi AP role while keeping the map-transfer direction unchanged.)*

---

## 5. Field Guardrails & Advanced Use Cases

### 5.1 Trailhead 1-to-Many Rally Swarm (LAN Rarest-First)
When a squad leader shares a pack with 4–10 teammates simultaneously over one hotspot or camp router:
- Every receiver immediately advertises completed `16 KiB` BAO chunk groups (or `4 MiB` / `1 MiB` swarm pieces from `blob_store.rs`) back onto the local LAN swarm.
- Receivers run **LAN Rarest-First** scheduling across hotspot peers so the leader's phone only uploads ~`1×` of each chunk instead of `N×`, dramatically cutting battery drain and transfer time at the trailhead.

### 5.2 Mobile Share Guardrails (Battery, Wake-Lock & Idle Cutoff)
Mobile senders run inside platform-approved active UI/foreground contexts:
- **Android:** Foreground Service with visible notification (showing active peer count, bytes served, and 1-tap **Stop Sharing**) + partial wake-lock and `WifiLock`.
- **iOS:** Active screen-awake timer + Live Activity / Dynamic Island progress card (while foregrounded or within OS-granted background transfer grace window).
- **Idle Auto-Stop:** Sharing session automatically shuts down the hotspot/listener after **`600` seconds (`10 min`)** with zero active peer transfers.
- **Low-Battery Cutoff:** Sharing automatically refuses to start or gracefully stops when battery drops **below `20%`** unless the device is actively charging (`charging == true`).
- Implemented canonically in `evaluate_mobile_share_guardrails(idle_seconds, battery_pct, charging)`.

### 5.3 Delta / Resume Chunk Negotiation
- Before requesting bytes, the receiver diffs the target chunk set (full pack or virtual `.zim.idx` subset) against its local BAO bitfield (`TZBITF01` header in `blob_store.rs`).
- Interrupted transfers resume from the exact missing `16 KiB` chunk group — never restarting from byte 0.

### 5.4 Receiver Layer-Selection Checklist
- After fetching the Mission Manifest (before bulk download starts), the receiver displays each pack's `layer`, `size_bytes`, `required` flag, and available free storage on disk.
- Users can uncheck optional heavy packs (e.g., high-resolution satellite `imagery` while keeping `terrain`, `trails`, and `lands`) without invalidating the mission or asking the sender to rebuild anything.

### 5.5 Local HTTP Captive `/drop` Fallback
- When `s` is present (default `http://<ap-ip>:8094/drop` on ephemeral hotspots or the paired slicer URL on LAN), a read-only, manifest-scoped HTTP server serves:
  - A zero-JS/offline-safe HTML landing page showing mission name, bounds/PACE summary, pack sizes, and download links.
  - Direct `Range`-capable downloads (`206 Partial Content`) for manifest-listed packs only (strictly enforcing the `personal_tracks*` hard block and `share_scope == "manifest_only"` ACL).
  - Useful for teammates arriving with only a browser or stock camera.

### 5.6 Text / SMS / Meshtastic URI Copy-Paste
- Because the entire Mission QR payload is a plain-text ASCII URI (`nosignalmaps://m?v=1&d=...`, typically `<= 350` bytes), every Share Sheet exposes a 1-tap **Copy Mission URI** button for:
  - SMS / satellite messenger / encrypted chat when teams are separated.
  - Short-range LoRa **Meshtastic** text relays (chunked/multipart or compact manifest-root-only URIs `<= 200` bytes referencing an already-seeded base-camp node).

---

## 6. Security & Privacy Invariants Summary

1. **Zero-IP Public Tickets:** Peer tickets use Ed25519 `EndpointId` (64 hex chars) and forbid IP-literal `relay` URLs (`url_host_is_ip_literal`). Local hotspot fallback `s` is explicitly scoped to the ephemeral session.
2. **Manifest-Scoped ACL:** A NoSignalDrop peer token/manifest grants read access **only** to the BLAKE3 roots listed inside that manifest (plus their companion `.zim.idx` roots). Arbitrary directory listing or path traversal is rejected.
3. **Private-Track Isolation:** `personal_tracks*` filenames are unconditionally blocked in Rust (`MissionManifestV1::validate`), Python (`validate_mission_manifest`), and HTTP `/drop` handlers.
4. **End-to-End Integrity:** Every received `16 KiB` BAO chunk group is cryptographically verified against the manifest/QR 32-byte BLAKE3 root before being committed to the receiver's archive.
5. **Ephemeral Credentials:** Hotspot passwords (`w`) and session tokens (`t`) are generated fresh per sharing session and invalidated automatically when the session stops or hits the 10-minute idle timer.
