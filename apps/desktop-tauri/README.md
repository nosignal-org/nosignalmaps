# NoSignalMaps Desktop (Tauri v2)

Native desktop application for **NoSignalMaps** and **NoSignalMesh**, built with Tauri v2, zero external CDN requests, and a bundled local `nosignalmesh-node` loopback sidecar.

## Architecture

- **Rust Backend (`src-tauri/src/lib.rs`)**:
  - Spawns the bundled `nosignalmesh-node` sidecar (falling back in dev to `NOSIGNALMESH_NODE_BIN`, `rust/openmapzim-iroh/target/{<triple>/release,release,debug}/nosignalmesh-node`, or `$PATH`) with `--listen 127.0.0.1:<port> --state-dir <app_data>/state --zim-dir <app_data>/zims --no-open`.
  - Prefers `127.0.0.1:8094` (overridable via `NOSIGNALMAPS_PORT`) and automatically falls back to an ephemeral loopback port if `8094` is busy.
  - Polls `/api/mesh/health` and `/api/catalog.json` strictly on `127.0.0.1`.
  - Terminates and reaps the sidecar cleanly via `ShutdownGuard` (`SIGTERM` + grace wait + kill fallback on Unix, `kill` + `wait` on Windows) on `RunEvent::Exit` and `Drop`.
  - Exposes Tauri commands:
    - `get_node_status` — node health, port, PID, binary source, directories, primary viewer URLs, and discovered `.zim` archives.
    - `open_zim_folder` — opens the local ZIM directory in Finder / Explorer / xdg-open.
    - `import_zim_file` — native OS `.zim` file picker or drag-and-drop path import with atomic `.importing` temp copy and immediate loopback `POST /api/mesh/blobs/import-dir` refresh.
    - `restart_node` — clean sidecar restart.
    - `open_viewer_window` — opens `/content/<archive_id>/index.html`, `/drop/<root>`, or `/mesh/` in a dedicated native window (strictly restricted to `http://127.0.0.1:<active_port>/*`).
    - `open_external_url` — opens allowlisted official docs/release notes (`https://github.com/nosignal-org/*`, `https://nosignalmaps.com/*`) in the OS default browser.
  - Intercepts `on_new_window` on the main window so `window.open(...)` / `<a target="_blank">` links inside embedded iframes route cleanly into in-app tabs or pop-out windows across macOS, Windows, and Linux.
- **Frontend Shell (`frontend/`)**:
  - Minimal zero-CDN OLED dark full-bleed shell (`100vw × 100vh` map canvas, `#0b0e0d`, `#e06d3b` terracotta, `#5ec296` sage — zero top tab bar).
  - Floating top-left Search + Status + **`+ Offline Maps`** pill, bottom-center 1-click **View Mode Dock** (`Streets` | `Topo` | `3D Hybrid` | `3D LiDAR`), right-edge **Tooltipped Icon Rail** (`D` Download Area PACE/Polygon drawer, `L` Layers & Advanced drawer, `N` Drive Nav overlay, `H` HAM RF 3D Fresnel overlay, `M` Mesh Node & ZIM Library drawer, Locate, Compass, Zoom), global keyboard shortcuts (`1`–`4`, `D`, `L`, `N`, `H`, `M`, `G`, `R`, `+`, `-`, `Esc`), and window-wide drag-and-drop `.zim` import.

## Prerequisites

- Rust toolchain (`rustup`, `cargo`)
- `cargo-tauri` v2 CLI (`cargo install tauri-cli --version "^2"`)
- Platform dependencies:
  - **macOS**: Xcode Command Line Tools (`xcode-select --install`)
  - **Windows**: Visual Studio C++ Build Tools + WebView2 Runtime (preinstalled on Windows 11)
  - **Linux (Ubuntu 22.04+)**:
    ```bash
    sudo apt-get update && sudo apt-get install -y \
      libwebkit2gtk-4.1-dev build-essential curl wget file \
      libxdo-dev libssl-dev libayatana-appindicator3-dev librsvg2-dev patchelf
    ```

## Local Build & Sidecar Staging

1. **Build `nosignalmesh-node`** (from repository root):
   ```bash
   cargo build --manifest-path rust/openmapzim-iroh/Cargo.toml \
     --release --no-default-features --features server --bin nosignalmesh-node
   ```
2. **Stage the sidecar** into `apps/desktop-tauri/src-tauri/binaries/` (gitignored):
   ```bash
   cd apps/desktop-tauri
   ./scripts/stage_sidecar.sh
   # Or specify an explicit prebuilt binary and target triple:
   ./scripts/stage_sidecar.sh \
     ../../rust/openmapzim-iroh/target/aarch64-apple-darwin/release/nosignalmesh-node \
     aarch64-apple-darwin
   ```
3. **Run unit tests**:
   ```bash
   cargo test --manifest-path apps/desktop-tauri/src-tauri/Cargo.toml
   ```
4. **Build native bundles**:
   ```bash
   cd apps/desktop-tauri
   # macOS .app only (fast local verification)
   cargo tauri build --bundles app

   # macOS .dmg + .app (universal requires both aarch64-apple-darwin & x86_64-apple-darwin staged)
   cargo tauri build --bundles dmg,app

   # Windows (.msi + NSIS .exe)
   cargo tauri build --bundles msi,nsis

   # Linux (.AppImage + .deb)
   cargo tauri build --bundles appimage,deb
   ```

## Regenerating App Icons

App icons under `src-tauri/icons/` are generated from the canonical 1024×1024 NoSignalMaps icon:

```bash
cargo tauri icon \
  apps/mobile-companion/ios/App/App/Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png \
  --output apps/desktop-tauri/src-tauri/icons
```

## Release Code Signing & Notarization Hooks

The 3-OS release workflow (`.github/workflows/nosignalmaps-desktop-release.yml`) automatically activates native code signing when the corresponding repository secrets are present:

### macOS (`Developer ID Application` + `notarytool`)

| Environment Variable / Secret | Purpose |
| --- | --- |
| `APPLE_CERTIFICATE` | Base64-encoded `.p12` containing the `Developer ID Application` cert + private key |
| `APPLE_CERTIFICATE_PASSWORD` | Password decrypting `APPLE_CERTIFICATE` |
| `APPLE_SIGNING_IDENTITY` | Signing identity string (e.g. `Developer ID Application: NoSignal Org (TEAMID)`) |
| `APPLE_ID` + `APPLE_PASSWORD` + `APPLE_TEAM_ID` | Apple ID + app-specific password for `xcrun notarytool` notarization |
| `APPLE_API_ISSUER` + `APPLE_API_KEY` + `APPLE_API_KEY_PATH` | Optional App Store Connect API key alternative to Apple ID notarization |

### Windows (Authenticode)

| Environment Variable / Secret | Purpose |
| --- | --- |
| `WINDOWS_CERTIFICATE` | Base64-encoded `.pfx` Authenticode code-signing certificate (optional custom sign hook) |
| `WINDOWS_CERTIFICATE_PASSWORD` | Password for `WINDOWS_CERTIFICATE` |
| `WINDOWS_TIMESTAMP_URL` | RFC 3161 timestamp authority URL (default: `http://timestamp.digicert.com`) |
| `AZURE_TENANT_ID` / `AZURE_CLIENT_ID` / `AZURE_CLIENT_SECRET` | Optional Azure Trusted Signing integration via `signtool` |

When signing secrets are absent (e.g., fork PRs or local dry runs), bundles build cleanly unsigned / ad-hoc signed for local testing.
