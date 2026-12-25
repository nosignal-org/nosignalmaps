# NoSignalMaps for ATAK 5.x Plugin (`atak-terrazim`)

Offline 1-meter USGS 3DEP bare-earth LiDAR, `0.1 m` Terrain-RGB elevation querying, live 3D relief shading, and 1st Fresnel Zone Line-of-Sight (LOS) directly inside **ATAK 5.3+ (CIV / MIL)**.

## Architecture & Capabilities

- **`TerraZimPluginLifecycle` (`assets/plugin.xml`):** Registers the plugin via ATAK 5.x `gov.tak.api.plugin.IPlugin` SPI (`com.atakmap.app@5.3.0.CIV`).
- **`TerraZimDropDownReceiver`:** Hosts an air-gapped Android `WebView` that intercepts `https://terrazim.local/...` requests and reads HTML, JS, CSS, GeoJSON, and lossless WebP Terrain-RGB tiles directly from a `.zim` archive using `org.kiwix:libkiwix:2.7.0` (`org.kiwix.libzim.Archive`, zero local HTTP daemon, zero internet calls). Exposes `@JavascriptInterface AtakBridge` to sync ATAK map center and live CoT friendly/marker entities into the 3D terrain viewer and pan ATAK back to inspected points.
- **`TerraZimElevationSource` & `TerrainElevationResolver` (`:elevation-core`):** Implements ATAK `ElevationSource` with multi-archive dynamic `z17 -> z16 -> z15 -> z13` resolution honoring each archive's `map-config.json` (`uhdLidarMaxZoom`, `lidarMaxZoom`, `maxZoom`, multi-box `boxes`, and `uhdBounds`). Sibling `nosignal_terrain_uhd_*.zim` 1m UHD overlays take priority inside their coverage boxes and transparently fall back to base `z15` / `z13` archives outside UHD coverage or on missing/nodata pixels, decoding with the TerraZIM `0.1 m` Terrain-RGB formula (`-10000.0 + (R*65536 + G*256 + B)*0.1`).
- **`MissionPackageZimListener`:** Watches `/sdcard/atak/tools/datapackage/` and ATAK Import Manager broadcasts (`IMPORT_COMPLETE` / `PACKAGE_RECEIVED`) for TAK Server Mission `.zip` Data Packages containing `*.zim` (including sibling `nosignal_terrain_uhd_*.zim` overlays), and provides a pre-mission `POST /api/mission/slice` downloader (default `maxZoom = 17`) for direct AOI slicing from a TerraZIM Mission Slicer appliance.

---

## Build Requirements

- **JDK:** 17 (`sourceCompatibility = JavaVersion.VERSION_17`)
- **Android SDK:** `compileSdk = 34`, `minSdk = 26`, `targetSdk = 34`
- **ABI & 16 KB Alignment:** Targets `arm64-v8a` with `packaging { jniLibs { useLegacyPackaging = false } }` so `libzim` native `.so` libraries satisfy Android 15+ 16 KB page alignment and support direct `mmap` reads.
- **Kiwix Dependency Alignment:** Uses `org.kiwix:libkiwix:2.7.0` from Maven Central (which provides `org.kiwix.libzim.*` JNI bindings and 16 KB `0x4000`-aligned `arm64-v8a` `.so` libraries). Do not add a second standalone `libzim` dependency alongside `libkiwix` to avoid duplicate `libzim.so` symbol collisions.
- **ATAK API Version Override:** Pass `-PtakApiVersion=5.6.0` (defaults to `5.3.0`) to match your target ATAK EUD version (e.g., Play Store ATAK CIV `5.6.0.x`).

### Local Developer Build (CIV Debug)

1. Place the ATAK 5.3 CIV SDK `main.jar` in `plugins/atak-terrazim/libs/main.jar` (or configure `takrepo.url` / `takrepo.user` / `takrepo.password` in `local.properties` for `atak-gradle-takdev`).
2. Configure debug signing in `plugins/atak-terrazim/local.properties`:
   ```properties
   takDebugKeystore=/path/to/debug.keystore
   takDebugKeystorePassword=android
   takDebugKeyAlias=androiddebugkey
   takDebugKeyPassword=android
   ```
3. Build the CIV debug APK:
   ```bash
   cd plugins/atak-terrazim
   ./gradlew assembleCivDebug
   ```

---

## TAK.gov Third-Party Signing Pipeline

Stock Google Play or sideloaded **ATAK-CIV** enforces cryptographic plugin signature verification against TAK.gov-issued certificates. To distribute `atak-terrazim` to production EUDs:

1. Register an organization / developer account on [TAK.gov](https://tak.gov/) and enroll in the **Third-Party Plugin Signing Pipeline**.
2. Build an unsigned (or developer-signed) release APK with the `civ` flavor:
   ```bash
   ./gradlew assembleCivRelease
   ```
3. Submit the release APK (along with source/SBOM metadata as required by your TAK.gov pipeline) to TAK.gov for automated security scanning and official TAK.gov release certificate signing.
4. Distribute the TAK.gov-signed `.apk` via MDM, TAK Server, or manual EUD sideload alongside TAK Server `.zip` Mission Data Packages.

---

## Field Usage Workflow

1. **Pre-Mission Staging (Wi-Fi / Starlink / LAN):**
   - Use **Mission Slicer** (`POST /api/mission/slice`) from ATAK or a TAK Server Mission Sync push to download a mission `.zip` Data Package (`MANIFEST/manifest.xml` v2) containing both `.mbtiles` (for ATAK's native 2D map) and `terrazim_<mission>.zim` (for 3D LiDAR + Fresnel LOS).
2. **Automatic ZIM Mounting:**
   - When TAK Server delivers the Data Package to `/atak/tools/datapackage/`, `MissionPackageZimListener` extracts `*.zim` into `/atak/terrazim/` and notifies `TerraZimElevationSource` and `TerraZimDropDownReceiver`.
3. **In-Field 3D & RF Analysis (100% Air-Gapped):**
   - Open the **TerraZIM 3D & LiDAR** tool from ATAK's plugin menu.
   - Orbit 1m bare-earth LiDAR terrain with live CoT team markers overlaid, inspect steepness bands (`0°–45°+`), and run 60% 1st Fresnel Zone VHF/LoRa/GMRS line-of-sight checks between team positions.
