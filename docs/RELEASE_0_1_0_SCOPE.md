# NoSignalMaps & NoSignalMesh v0.1.0 Cut Line & v0.2.0 Roadmap

**Updated:** 2026-12-24  
**Baseline:** `terrazim` `main` (`33a35bb` + post-merge scope doc), `nosignal/web` `main` (`2b420f3`), `marinezim` `main` (`22c6b77`), `nosignal-ui-directory` `main` (`0e6c8dd`), `nosignal/brand` `main` (`9c61f24`), `nosignal/ops` `main` (`6c523cb`)

---

## 1. In v0.1.0 (Ship Scope)

### A. NoSignalMesh Daemon, Dual-Stack IPv6, Performance & Docker/CI (`terrazim`)
- **Single-binary Rust `nosignalmesh-node` (`rust/openmapzim-iroh/`)** — 8 cross-platform release archives (`x86_64`/`aarch64`/`armv7` static-musl Linux, macOS `arm64`/`x86_64`/universal, Windows `x86_64` with PE/COFF 65535 export fix `3a9437e` and mobile `bootstrap_client` feature ungate `d3a983a`), Phase 1 + Phase 2 security hardening (`8d4cd91`, `b600927`), embedded zero-CDN ReUI console (`assets/webui.html`), pure-Rust ZIM reader (`/content/`, `/zim/`, `/ui/`), mDNS-SD dual-stack broadcaster, NoSignalDrop `/drop`, R2 Seed-Gate ops cap, and opt-in Ed25519+SHA-256 self-updater.
- **Cherry-picked from `release/0.1.0` into `main`:**
  - `185102d`: Best-effort dual-stack IPv4+IPv6 QUIC bind for explicit `--quic-bind` (`0.0.0.0:<port>` auto-pairs optional `[::]:<port>` and vice versa, fixing fixed-port `11204/udp` IPv6 QUIC).
  - `e8bb1fd` (`68bada3`): 4 MiB WebSeed write batching, 256 MiB R2 range cap, serialized bitfield updates (preserving Phase 1/2 `blob_store.rs` per-root mutex + atomic temp-file hardening).
- **Cross-platform Dual-Stack IPv6 HTTP & Policy Hardening (`66f1876`, `a687da7`):**
  - Rust `socket2` `bind_tcp_dual_stack` (`IPV6_V6ONLY=false` best-effort on `[::]:<port>` for `--listen` and `--drop-listen`, gated under `server` feature so `mobile` builds stay lean).
  - Python `AF_INET6` + best-effort `IPV6_V6ONLY=0` in `_MeshThreadingHTTPServer` (`terrazim/mesh/node.py`) and `_MissionThreadingHTTPServer` (`terrazim/mission/server.py`), verified by `tests/test_ipv6_http_servers.py`.
  - IPv4-mapped IPv6 (`v6.to_ipv4_mapped()`) unwrapping in `policy.rs` (`is_lan_or_local_ip`, `is_non_public_ip`) and `router.rs` (`ip_matches_cidr`) with unit tests for `::ffff:127.0.0.1`, `::ffff:10.0.0.1`, `::ffff:192.168.1.5`.
- **Fast static-musl multi-arch Docker + GHCR release pipeline:**
  - `deploy/Dockerfile.nosignalmesh`, `deploy/Dockerfile.iroh`, `deploy/seeder-node/docker-compose.build.yml`, Compose stack updates (`seeder-node`, `peer-node`, `replica-node`), `.github/workflows/nosignalmesh-release.yml` (`publish-docker` multi-arch GHCR `amd64`/`arm64`/`armv7`), `.forgejo/workflows/nosignalmesh-release.yml` (`smoke-docker`), `tests/test_docker_nosignalmesh.py`.
  - `http://[::1]:8094/api/mesh/health` fallback in Dockerfiles & `docker-compose.single.yml` `HEALTHCHECK`.
  - `scripts/export_public_nosignalmesh.sh` exports `scripts/build_nosignalmesh_release.sh` (so `nosignal-org/nosignalmesh` release workflow executes cleanly).
  - Dual-stack IPv6 + `network_mode: host` / mDNS guidance in `docs/NOSIGNALMESH_GUIDE.md` and `deploy/relay-dmz/README.md`.
- **Green test gates:** `cargo test --lib --bins`, `pytest tests/test_docker_nosignalmesh.py`, `tests/test_ipv6_http_servers.py`, and Python mesh integration suites (`test_rust_mesh_consolidation.py`, `test_wave2_challenger_mesh.py`, `test_seed_gate_runtime.py`, `test_m10_private_sync.py`, `test_mesh_extended_features.py`, `test_m7_mobile_and_iroh.py`).

### B. Desktop Web Viewer & Standalone UI `.zim` Packs (`viewer/` & Mission Slicer `:8092`)
- Freshly rebuilt `< 1,500,000 B` air-gapped 3D MapLibre Multi-ZIM viewer (`viewer/dist/` measured `1,493,063 B` — under the hard `1.5 MB` cap with `connect-src 'self'` CSP untouched), standalone HAM-UI (`viewer/dist-ham/`), and 2D Topo UI (`viewer/dist-topo/`), including Phase 1/2 CSP (`625a567`), bounded `zip_lite.ts`, UHD `z16–z17` stacking fixes (`ae35b47`), lazy-loaded Layer Store overlay, and TrackStore waypoints.
- **Desktop Parity Extensions (`dfd4147`, `dc1750d`, `4042871`):**
  - Desktop Gazetteer Search (`viewer/src/tools/gazetteer_bar.ts` + same-origin `GET /api/catalog/gazetteer.json`, `0 B` gazetteer data inside `viewer/dist/`).
  - Desktop Community Custom UI Directory (`ui_profile_hud.ts` + `terrazim/mission/desktop_extensions_api.py` serving `/api/catalog/ui-directory.{json,js,css}` and SSRF/Ed25519-verified `POST /api/catalog/ui-directory/refresh`).
  - Lazy Desktop FieldNotes v2.0 UI (`terrazim/mission/fieldnotes_api.py` serving `GET`/`POST /api/fieldnotes` and strict-CSP `/api/catalog/fieldnotes-ui.{js,css}` wired via `#btn-fieldnotes-toggle` / `window.__nsFieldNotesHost`).
  - Verified by `tests/test_desktop_extensions_api.py` and `tests/test_fieldnotes_ui_api.py`.
- **Safe-area parity:** `viewport-fit=cover` + `env(safe-area-inset-*)` in `viewer/{index,ham,topo}.html` and CSS so UI `.zim` packs render cleanly inside notched mobile WebViews.
- Rebuilt `dist/openmapzim_viewer.zim`.

### C. Android Companion APK (`standard` + `withWorldBasemap`, `org.nosignalmaps.app` v0.1.0)
- Freshly compiled Rust UniFFI `.so` + Kotlin bindings (`./scripts/build_mobile_uniffi.sh --android --sync-android`) incorporating `185102d`, `e8bb1fd`, IPv4-mapped IPv6 fixes, `StandaloneLoopbackServer`, and Phase 1/2 security hardening.
- Freshly built & synced shared mobile web bundle (`npm install && npm run build && npx cap sync android`).
- **Parity, Tactical Tools, FieldNotes & IPv6 fixes (`b098351`, `642284a`, `dc1750d`):**
  - Mobile Tactical Tools (`apps/mobile-companion/src/tactical/`): 2-tap Fresnel LOS (915 MHz / 146 MHz / 446 MHz / 2.4 GHz / Optical), 1-tap 360° Viewshed (with chunked WKWebView fallback), and multi-tap Offline A\* Route Planner (trails GeoJSON + DEM slope-cost fallback + GPX 1.1 export), verified by `tests/tactical_tools.test.mjs`.
  - FieldNotes v2.0 Mobile UI (`apps/mobile-companion/src/fieldnotes/`): per-device Ed25519 signing/verification (WebCrypto + pure-TS RFC 8032 fallback), pure-TS BLAKE3 `event_id`, IndexedDB store with XSS sanitization, signed `.fieldnotes.json` import/export, and `/api/fieldnotes` sync, verified by `tests/fieldnotes_ui.test.mjs`.
  - Android WebView LAN/NOMAD `http://` native bridge proxy (preserving `usesCleartextTraffic="false"` for public internet).
  - Unlocked `QrScannerActivity` orientation (`fullSensor`) for Android tablets.
  - IPv6 bracket-formatting (stripping `%scope`) in `LanDiscoveryManager.kt` + `[::1]`/ULA recognition in `custom_ui_registry.ts`, `main.ts`, `layer_store_catalog.ts`.
  - Escapable full-screen overlay `<iframe>` + Back/Close bar for swappable `/ui/<id>/` packs (replacing `window.location.assign` trap).
- Signed release builds (V2+V3, 16 KB ELF + `ZIP_STORED`):
  - `app-standard-release.apk` (lean)
  - `app-withWorldBasemap-release.apk` (bundling `assets/bundled_zims/nosignal_basemap_world.zim`)
- Verified via updated `scripts/verify_android_apk.py` (accepting `nosignal_basemap_world.zim` + legacy `openmapzim_world_base.zim`) and `./gradlew testStandardDebugUnitTest`.

### D. iOS & iPadOS TestFlight Beta (`org.nosignalmaps.app` v0.1.0, Build 1)
- Freshly compiled & staged Rust UniFFI XCFramework (`./scripts/build_mobile_uniffi.sh --ios --sync-ios` staging `NoSignalMeshFFI.xcframework` + `#if canImport(NoSignalMeshFFI)`-wrapped `NoSignalMesh.generated.swift` into `apps/mobile-companion/ios/NoSignalNative/`).
- Freshly synced Capacitor web assets (`npx cap sync ios`, including Mobile Tactical Tools + FieldNotes v2.0 UI) + staged bundled world basemap (`./scripts/stage_ios_bundled_basemap.sh`).
- **Unified Rust Loopback, Parity, Build & IPv6 fixes (`b098351`, `2a95d71`, `5ccfb48`):**
  - **Rust `StandaloneLoopbackServer` UniFFI unification (`5ccfb48`):** Zero-Iroh, zero-UDP, zero-`netwatch` Rust loopback handle (`mobile_http.rs` + `ruzstd`, App Store Guideline 5.1.1 compliant with zero Local Network prompt on cold launch) wired into `NoSignalNativeBridge` with `UIApplication.willEnterForegroundNotification` foreground socket recovery + `loopbackRecovered` JS event, keeping Swift `LoopbackZimServer.swift` as automatic fallback and for macOS `swift test`.
  - Cold + warm deep-link capture (`nosignalmaps://`, `nosignalmesh://`, `terrazim://`) emitting `nosignalDeepLink` JS event in `AppDelegate.swift` / `SceneDelegate.swift` / `NoSignalBridgeViewController.swift`.
  - Native bridge parity (`getTrackRecordingStatus`, `exportTrackGpx`, non-throwing `pullMeshBlob`, `stopMeshNode` clearing `meshNode = nil`).
  - Fallback `LoopbackZimServer.swift` parity (`/ui/<archiveId>/` with loopback CSP, `/zim/<archiveId>/`, `/api/health`, `Access-Control-Expose-Headers`, `openmapzim_viewer`/`nosignal_ui_*` `ui_packs` catalog emission).
  - Hide Android-only `#btn-add-saf-folder` on non-Android platforms; IPv6 bracket-formatting (stripping `%scope`) in `LanServerDiscovery.swift` & `RemoteCatalogParser.swift`.
  - Unified `MARKETING_VERSION = 0.1.0` across all 4 `project.pbxproj` configs, SDK-relative `Foundation.framework` path in `AppUITests`, updated `apps/mobile-companion/README.md`, and removed stale `apps/mobile-companion/ios/TerraZimNative/` cache.
- Verified via `swift test` in `apps/mobile-companion/ios/NoSignalNative`, archived for `generic/platform=iOS`, and distributed via App Store Connect / TestFlight (Internal TestFlight live ~5–15 min; External TestFlight subject to Apple Beta App Review, live `https://nosignalmaps.com/privacy`, and US EAR export-compliance confirmation).

### E. Native Tauri v2 Desktop App (`apps/desktop-tauri/`, `1b5197b`)
- **Cross-platform desktop wrapper (`org.nosignalmaps.desktop` v0.1.0):** `apps/desktop-tauri/` (`src-tauri/`, zero-CDN OLED-dark `frontend/` shell, generated icons, `scripts/stage_sidecar.sh`, `README.md`).
- **Sidecar lifecycle & loopback air-gap:** Launches bundled `nosignalmesh-node` on `127.0.0.1:8094` (ephemeral fallback), polls `/api/mesh/health` & `/api/catalog.json` strictly on loopback, terminates/reaps cleanly on `RunEvent::Exit` and `Drop`, and exposes Tauri commands (`get_node_status`, `open_zim_folder`, atomic `.zim` drag-and-drop `import_zim_file`, `restart_node`, `open_viewer_window`).
- **3-OS Release Workflow:** `.github/workflows/nosignalmaps-desktop-release.yml` (macOS `.dmg`/`.app`, Windows `.msi`/NSIS `.exe`, Linux `.AppImage`/`.deb`) with optional Apple `Developer ID Application` + `notarytool` and Windows Authenticode hooks. *(Local macOS `.app` bundle builds cleanly unsigned/dev-signed until a `Developer ID Application` certificate is provisioned for public Gatekeeper notarization.)*
- Verified via `cargo test` (`8/8` passing) and `cargo tauri build --bundles app`.

### F. Public Website, Docs & Launch Assets (`nosignal/web`)
- Updated `DOCKER_COMPOSE_YAML` (`11204/udp` + `--quic-bind 0.0.0.0:11204`) and replaced stale `4433/udp` references (`nosignalData.ts`, `MeshPage.tsx`).
- Fixed 404 link `SITE_CONFIG.diagramHref` (`nosignalmesh-value.html` → `nosignalmesh-value.svg`).
- Added dual-stack IPv4+IPv6 QUIC documentation; updated mobile companion copy (signed Android APKs + iOS TestFlight beta) and scrubbed internal identifiers from public `nosignalData.ts`.
- Refresh website copy for the 6 newly promoted v0.1.0 capabilities (Tauri desktop app, dual-stack HTTP, desktop Gazetteer/UI Directory/FieldNotes, mobile LOS/Viewshed/A\* tactical tools, FieldNotes v2.0 UI, unified Rust iOS loopback), regenerate all v0.1.0 SHA-256 checksums, sizes, and commit SHA in `nosignalData.ts` (and `PRODUCT.md`) from the final `release-manifest.json` + signed APKs, rebuild `dist/` (picking up `public/_headers` CSP/security headers from `fbdcee1`), and verify `npx tsc --noEmit`.

### G. Companion Ecosystem Repositories (Clean on `main`, Ready for v0.1.0)
- **`marinezim`** (`22c6b77`): P0 security hardened + `fix/marine-s102-uhd-prefix` merged.
- **`nosignal-ui-directory`** (`0e6c8dd`): 5 starter UIs, Ed25519 fail-closed signer, SSRF guards (update `README.md` to also note Desktop Viewer `/api/catalog/ui-directory.json` consumption).
- **`nosignal/brand`** (`9c61f24`): Legal/trademark/visual kit (align `social/LAUNCH_KIT.md` GitHub org/Sponsors handles to canonical `nosignal-org`).
- **`nosignal/ops`** (`6c523cb`): R2 UHD prefixes + fail-closed secret defaults (tailor `NOTICE` header from web copy-paste to `nosignal/ops`).

---

## 2. Explicitly Deferred to v0.2.0+

| Item | Reason / Status | Target |
|---|---|---|
| **FieldNotes Multi-Peer Mesh CRDT Auto-Sync** | Local-first Ed25519 FieldNotes v2.0 mobile & desktop UI, signed `.fieldnotes.json` import/export, and `:8092` `/api/fieldnotes` sync ship in v0.1.0; live peer-to-peer `iroh-docs` CRDT gossip auto-sync & Nostr adapters defer to v0.2.0. | v0.2.0 |
| **Remaining Desktop ↔ Mobile Tool Gaps** | Mobile Fresnel LOS, 360° Viewshed, A\* Route Planner, and Desktop Gazetteer/UI Directory/FieldNotes all ship in v0.1.0; remaining deltas are mobile cast shadows, mobile pure-TS `.mbtiles` export, and Desktop "Locate Me" button. | v0.2.0 |
| **Notarized Public Desktop Installers** | Native Tauri v2 app (`apps/desktop-tauri/`) & 3-OS CI workflow ship in v0.1.0; Apple `Developer ID` notarization and Windows Authenticode signing activate once production signing certs are configured in CI secrets. | v0.1.x / v0.2.0 |
| **Retiring Swift `LoopbackZimServer.swift` Fallback** | iOS runtime is unified onto Rust `StandaloneLoopbackServer` in v0.1.0; Swift fallback stays temporarily for macOS `swift test` until a macOS UniFFI slice is linked in SwiftPM. | v0.2.0 |
| **iOS External USB-C Drive Storage** | `UIDocumentPickerViewController` + security-scoped `bookmarkData` for external SSD/SD ZIM packs. | v0.2.0 |
| **ATAK Plugin (`plugins/atak-terrazim`) Release Distribution** | Separate tactical release track requiring external ATAK 5.3–5.6 CIV `main.jar` SDK & TAK.gov third-party signing pipeline (code & 36 JVM tests already hardened on `main`). | v0.1.x / Separate Track |
| **iTAK Native Swift Client (`v2.0` / `NoSignalTAK`)** | Research docs + `feat/v2-0-itak-native-swift-client` tracking branch only. | v2.0.0 |
| **Remaining Backlog Tracking Branches** | Single-commit `docs/plans/*.md` tracking stubs (`17` remaining `terrazim` `feat/bl-*` / `ops/bl-*` / `refactor/bl-*` / `v2-0-*` branches after FieldNotes UI landed, plus `marinezim` `feat/mz-bl-01-*`). | v0.2.0+ |
| **Remaining Legacy IPv6 Edges** | Dual-stack QUIC, Rust `socket2` HTTP, Python `AF_INET6`, IPv4-mapped IPv6 policy/CIDR, and mobile IPv6 URL bracketing all ship in v0.1.0; defer legacy multi-container `nginx.conf` `listen [::]:80`, IPv6 ULA subnet sweep, and IPv6-only hotspot. | v0.2.0 |
| **Tablet Persistent Split-View & Mesh Console OLED** | Current responsive `440px`/`520px` tablet layout is solid for v0.1.0; docked split-view sidebar, extended keyboard shortcuts, `nosignalmesh-ui` Red-Light OLED theme, and retiring legacy `site/mesh/` deferred. | v0.2.0 |

---

## 3. Git Hygiene & Tagging Plan

### A. Completed & Final Integration Sequence on `terrazim` (`main`)
1. **Landed on `main`:**
   - Removed stale untracked `apps/mobile-companion/ios/TerraZimNative/` cache and ignored generated Android UniFFI outputs & `build/` in `.gitignore`.
   - Committed fast static-musl Docker / Compose / GHCR workflow / `export_public_nosignalmesh.sh` / IPv6 `HEALTHCHECK` & guide docs / `tests/test_docker_nosignalmesh.py`.
   - Cherry-picked `185102d` (dual-stack QUIC bind) and `e8bb1fd` (`68bada3`, WebSeed 4 MiB / R2 256 MiB, preserving Phase 1/2 `blob_store.rs` hardening) from `release/0.1.0` → `main`.
   - Committed IPv4-mapped IPv6 policy/CIDR unwrapping + Python mesh harness fixes, merged `fix/v010-mobile-build-scripts` & `fix/v010-client-parity`.
   - Merged all 6 turbo-sprint feature branches (`feat/v010-dualstack-http`, `feat/v010-desktop-parity`, `feat/v010-desktop-tauri`, `feat/v010-mobile-tactical`, `feat/v010-fieldnotes-ui`, `feat/v010-ios-rust-loopback`), wired `desktop_extensions_api` + `fieldnotes_api` in `terrazim/mission/server.py`, and deleted all temporary scratch worktrees/branches.
2. **Final Unified Build & Verification Wave:**
   - Rebuild fresh `viewer/dist*` (verify `< 1,500,000 B`), Rust UniFFI (`--android --sync-android`, `--ios --sync-ios` including `StandaloneLoopbackServer`), mobile web bundle + `cap sync`, signed Android APKs (`standard` + `withWorldBasemap`), iOS `.xcarchive`, Tauri macOS `.app` bundle + `cargo test`, and 8 `nosignalmesh-node` release binaries (`scripts/build_nosignalmesh_release.sh`).
   - Run full dual-QA verification across Rust, Python, TypeScript, Swift, Gradle, APK verifier, and `tests/test_public_repo_hygiene.py`.
3. **OKF Sync Commit on `main`:** Sync `okf/` concept files (Section 4) so `okf/index.md` and `okf/log.md` reflect Phase 2 security hardening + all v0.1.0 deliverables.
4. **Update `release/0.1.0` & Tag `v0.1.0`:**
   - Never cut or tag from the stale `release/0.1.0` branch (diverged before Phase 1/2 hardening).
   - Once `main` is verified green, fast-forward/reset `release/0.1.0` to the final verified `main` commit and create annotated tag `v0.1.0` (and `nosignalmesh-v0.1.0` for Forgejo if needed) on `main`.

### B. Web Repo Sync (`nosignal/web`)
1. After updating copy, checksums, commit SHA, and links from the final `v0.1.0` build and rebuilding `nosignalmaps/dist/` (verifying `dist/_headers` matches `public/_headers`), commit on `main` and tag `v0.1.0`.
2. Push to `origin` (on user approval) and fast-forward any mirror clone via `git pull --ff-only`.
3. Scrub internal analytics/telemetry helper configs before any public mirroring.

### C. Companion Repos Tagging
- Tag `v0.1.0` on clean `main` heads of `nosignal-ui-directory` (`0e6c8dd`), `nosignal/brand` (`9c61f24`), `nosignal/ops` (`6c523cb`), and coordinate tag naming on `marinezim` (`22c6b77`, which already carries historical `v0.1.0-pre`..`v0.3.0` tags).

### D. Stale Worktrees, Branches & Stashes (Safe to Prune Post-Release)
- All 6 merged turbo-sprint worktrees (`wt-v010-{ipv6-dualstack,desktop-parity,tauri,tactical,fieldnotes,ios-loopback}`) and Wave 2A worktrees (`wt-v010-parity`, `wt-v010-mobile-scripts`) have already been removed cleanly.
- Still safe to prune post-release: the 13 historical sibling `terrazim-*-wt` worktrees (`ahead=0` or already cherry-picked), the 4 cherry-picked feature branches (`feat/mobile-0-1-0-unified`, `feat/nosignalmesh-cross-binary`, `feat/marine-sounding-density`, `feat/offroad-tilt-gauge-toggle`), older scratch worktrees, `marinezim-uhd-wt` (duplicate `ef60ce7`), superseded backup branches/stashes, and obsolete non-git web prototype directories.
- Keep `terrazim-release-0-1-0-wt` only until `release/0.1.0` is updated to `main`.

---

## 4. Post-Release `okf/` Sync Checklist

`okf/log.md` is synced through `c5d046c` (Phase 1 P0/P1). A single `docs(okf): sync okf/ with v0.1.0 release` commit after release builds land should update:

1. **`okf/log.md`** — Prepend entry covering Phase 2 deep hardening (`b600927`, `c4a62f2`, `790c195`) + all v0.1.0 release deliverables (dual-stack QUIC & `socket2`/`AF_INET6` HTTP IPv6, WebSeed 4 MiB / R2 256 MiB perf, fast static-musl Docker + GHCR pipeline, Desktop Gazetteer/UI Directory/FieldNotes, Mobile Fresnel LOS/Viewshed/A\* & FieldNotes v2.0 UI, iOS Rust `StandaloneLoopbackServer` unification + foreground recovery, Native Tauri v2 desktop app & 3-OS release workflow, and `v0.1.0` tag).
2. **`okf/index.md`** — Update `timestamp` and domain summary bullets for Phase 2 hardening, dual-stack IPv6, fast static-musl GHCR Docker packaging, Tauri desktop app, and v0.1.0 release status.
3. **`okf/roadmap/rust-iroh-sidecar-contract.md`** & **`okf/services-and-apis/openmapzim-mesh-api.md`** — Document Phase 2 mesh hardening (`remote_range.rs` SSRF/redirect IP checks, `updater.rs` anti-downgrade & 128 MiB cap, `router.rs` 64-stream semaphore & Slowloris timeout, `blob_store.rs` per-root mutex + atomic temp files, `storage_mgr.rs` symlink/16 GiB checks, `deny.toml` + `fuzz/`), dual-stack IPv4+IPv6 `--quic-bind` (`185102d`), `socket2` `bind_tcp_dual_stack` (`a687da7`), `to_ipv4_mapped()` policy/CIDR unwrapping, WebSeed 4 MiB / R2 256 MiB batching (`68bada3`), and zero-Iroh `StandaloneLoopbackServer` UniFFI handle (`5ccfb48`).
4. **`okf/services-and-apis/mission-slicer-api.md`** — Document Python `AF_INET6`/`IPV6_V6ONLY=0` listener (`a687da7`), `desktop_extensions_api.py` (`/api/catalog/{gazetteer.json,ui-directory.*}`), and `fieldnotes_api.py` (`/api/fieldnotes`, `/api/catalog/fieldnotes-ui.*`).
5. **`okf/deployments/three-site-public-wan-mesh.md`** & **`okf/deployments/index.md`** — Document fast multi-arch static-musl `deploy/Dockerfile.nosignalmesh` + `deploy/Dockerfile.iroh`, `ghcr.io/nosignal-org/nosignalmesh-node`, `docker-compose.build.yml`, IPv6 `HEALTHCHECK` fallback, `network_mode: host` / mDNS IPv6 guidance, `export_public_nosignalmesh.sh` fix, and `.github/workflows/nosignalmaps-desktop-release.yml`.
6. **`okf/viewer-and-clients/mobile-companion-and-itak.md`**, **`okf/viewer-and-clients/offline-3d-viewer.md`**, & **`okf/viewer-and-clients/index.md`** — Document Phase 2 iOS loopback/Ed25519/deep-link hardening (`c4a62f2`), iOS Rust `StandaloneLoopbackServer` unification + foreground socket recovery, Mobile Tactical Tools (`src/tactical/`), FieldNotes v2.0 Mobile & Desktop UIs, Desktop Gazetteer & Community UI Directory (`< 1.5 MB` `viewer/dist/` preserved), Native Tauri v2 Desktop App (`apps/desktop-tauri/`), Android LAN/NOMAD HTTP proxy, mobile IPv6 URL bracketing, `--sync-ios` UniFFI staging, and `viewport-fit=cover` safe areas.
7. **`okf/roadmap/mvp-cutline-and-backlog.md`**, **`okf/roadmap/fieldnotes-community-contract.md`**, & **`okf/roadmap/index.md`** — Record v0.1.0 cut-line completion (including FieldNotes v2.0 local-first UI, Tauri desktop app, dual-stack HTTP, mobile tactical tools, and iOS Rust loopback) and mirror the pruned Section 2 v0.2.0 deferrals.
8. **`okf/architecture/system-overview.md`** — Brief update referencing Phase 2 security/supply-chain gates (`deny.toml`, `fuzz/`, non-root UID `10001` containers).
