# TerraZIM ATAK 5.x Plugin — TAK.gov Review & Signing Readiness Checklist

This checklist prepares `plugins/atak-terrazim` (`com.terrazim.atak`) for **ATAK CIV 5.3+–5.6+** engineering review, SDK-debug sideload validation, and eventual **TAK.gov Third-Party Plugin Signing Pipeline** submission.

---

## 1. Prerequisites & Local SDK Setup (Never Commit Proprietary SDK Artifacts)

1. Obtain the official matching **ATAK CIV SDK** zip (for example `ATAK-CIV-5.5.1.8-SDK.zip` from `TAK-Product-Center/atak-civ` releases or a newer SDK from TAK.gov) and unpack it outside this repository.
2. Provide `main.jar` to Gradle using **one** of these non-committed methods:
   - Pass `-PatakSdkDir=/path/to/ATAK-CIV-5.5.1.8-SDK` on the Gradle command line, **or**
   - Set `ATAK_SDK_DIR=/path/to/ATAK-CIV-5.5.1.8-SDK` in your shell environment, **or**
   - Copy `main.jar` into `plugins/atak-terrazim/libs/main.jar` or `plugins/atak-terrazim/app/libs/main.jar` (gitignored).
3. Configure signing credentials **strictly outside git** via `plugins/atak-terrazim/local.properties`, Gradle `-P` flags, or environment variables (`TAK_KEYSTORE_PATH`, `TAK_KEYSTORE_PASSWORD`, `TAK_KEY_ALIAS`, `TAK_KEY_PASSWORD`):
   ```properties
   # plugins/atak-terrazim/local.properties (gitignored — never commit!)
   atakSdkDir=/path/to/ATAK-CIV-5.5.1.8-SDK
   takDebugKeystore=/path/to/ATAK-CIV-5.5.1.8-SDK/android_keystore
   takDebugKeystorePassword=<sdk-debug-store-password>
   takDebugKeyAlias=<sdk-debug-key-alias>
   takDebugKeyPassword=<sdk-debug-key-password>
   ```
4. **Never commit** `main.jar`, `atak-gradle-takdev.jar`, `android_keystore`, `.jks`/`.keystore` files, `local.properties`, or TAK.gov credentials. Verify with:
   ```bash
   pytest tests/test_public_repo_hygiene.py -v
   ```

---

## 2. Build, R8 Release Shrink & 16 KB Alignment Verification

Run all commands from `plugins/atak-terrazim/` using the committed **Gradle 8.9 wrapper** (`./gradlew`) and **JDK 17**:

```bash
# 1. Pure-Kotlin :elevation-core unit + TDD spec tests
./gradlew :elevation-core:test --no-daemon

# 2. CIV Debug & Release APK compilation against real ATAK CIV SDK main.jar
./gradlew :app:assembleCivDebug :app:assembleCivRelease \
  -PatakSdkDir=/path/to/ATAK-CIV-5.5.1.8-SDK \
  -PtakApiVersion=5.5.1 \
  --no-daemon

# 3. Verify 16 KB ELF PT_LOAD alignment + uncompressed STORED + 16 KB ZIP offset alignment
python3 ../../scripts/verify_atak_16kb_alignment.py \
  --strict-zip-offset \
  app/build/outputs/apk/civ/debug/app-civ-debug.apk
```

### Expected Build Artifacts & Gates
| Check | Requirement | Status |
|---|---|---|
| Gradle / AGP / Kotlin | Gradle `8.9` wrapper, AGP `8.5.2`, Kotlin `2.1.0` (matches ATAK 5.5+ `main.jar` Kotlin 2.1 metadata), JDK 17 | Verified |
| Kiwix ZIM Dependency | Maven Central `org.kiwix:libkiwix:2.7.0` (`org.kiwix.libzim.*` JNI + 16 KB aligned `arm64-v8a` `.so`s) | Verified |
| 16 KB Page Alignment | `packaging.jniLibs.useLegacyPackaging = false`; all 5 `arm64-v8a` `.so`s `STORED`, `PT_LOAD p_align >= 0x4000`, `zip_offset % 16384 == 0` | Verified |
| TAK Bundle Policy | `bundle { storeArchive { enable = false } }` enabled for TAK inner signing check | Verified |
| Kotlin Release Lambdas | `freeCompilerArgs += "-Xsam-conversions=class"` enabled for release ProGuard/R8 safety | Verified |
| ProGuard / R8 | `-repackageclasses atakplugin.terrazim`, `-dontskipnonpubliclibraryclasses`, `-dontshrink`, `-dontoptimize`, keeps `IPlugin`, `@JavascriptInterface AtakBridge`, `org.kiwix.libzim.**`, `org.kiwix.libkiwix.**`, `native <methods>` | Verified |
| Manifest Hardening | No deprecated `<manifest package=...>`; `plugin-api="${atakApiVersion}"`; `usesCleartextTraffic="false"` with loopback-only `network_security_config.xml`; `tools:replace="android:allowBackup"`; `com.atakmap.app.component` discovery activity | Verified |

---

## 3. ATAK 5.5+ SDK API Compliance Sign-Off

Every host ATAK API boundary in `plugins/atak-terrazim/app/` has been audited and compiled against real `ATAK-CIV-5.5.1.8-SDK/main.jar`:

- **`assets/plugin.xml`**: Declares `gov.tak.api.plugin.IPlugin` -> `com.terrazim.atak.TerraZimPluginLifecycle` (`singleton="true"`).
- **`TerraZimPluginLifecycle.kt`**:
  - Resolves plugin context via `com.atak.plugins.impl.PluginContextProvider`.
  - Initializes plugin-local `com.terrazim.atak.PluginNativeLoader` and explicitly loads `c++_shared`, `zim`, and `zim_wrapper` (handling both `nativeLibraryDir` and 16 KB uncompressed `${sourceDir}!/lib/<abi>/...` APK `dlopen`, with `org.kiwix.libkiwix.JNIKiwix(ctx)` fallback) so `org.kiwix.libzim.Archive(path)` never throws `UnsatisfiedLinkError`.
  - Registers and unregisters a `ToolbarItem` launcher via `gov.tak.api.ui.IHostUIService` (`MarshalManager.marshal(drawable, Drawable, gov.tak.api.commons.graphics.Bitmap)`).
  - Passes a non-null `Intent()` to `TerraZimMapComponent.onCreate`.
- **`TerraZimMapComponent.kt`**:
  - Uses `AtakBroadcast.DocumentedIntentFilter` and `DropDownMapComponent.registerDropDownReceiver`.
  - Attaches/detaches `TerraZimElevationSource` via `com.atakmap.map.elevation.ElevationSourceManager.attach(...)` / `detach(...)`.
- **`TerraZimDropDownReceiver.kt`**:
  - Enforces strict `https://terrazim.local/` air-gap (returns `403` for non-local hosts, `400` for `..` traversal, `503` when no archive is loaded — never returns `null` to WebView).
  - Supports HTTP `206 Partial Content` byte ranges, `OPTIONS` CORS preflight, `null` charset for binary MIME types, `ReentrantReadWriteLock` around `Archive` disposal, and explicit `Blob.dispose()`.
  - `AtakBridge`: UI-thread `MapView` snapshot (`MapGroup.deepForEachItem { item -> ... }`), `GeoPoint.isAltitudeValid` / `isFinite` guards (prevents `NaN` `JSONException`), finite WGS84 checks in `panAtakTo`, `JSONObject.quote` + `JSON.parse` JS escaping, and `publishCotXml` dispatch via `CotMapComponent.getInternalDispatcher()`.
- **`TerraZimElevationSource.kt` & `TerrainElevationResolver.kt`**:
  - Implements `ElevationSource.query(QueryParameters?): Cursor` yielding real `ElevationChunk`s (`ElevationChunk.Factory.create` with `LineString(2)` -> `Polygon` footprint and `ElevationChunk.Factory.Sampler`).
  - Returns `com.atakmap.map.layer.feature.geometry.Envelope` from `getBounds()`.
  - Converts decoded Terrain-RGB MSL heights to WGS84 HAE via `EGM96.getHAE(lat, lon, msl)`.
  - Decodes WebP tiles with `Bitmap.Config.ARGB_8888`, `inPremultiplied = false`, and `256x256` dimension validation under `ReentrantReadWriteLock` + `Blob.dispose()`.
- **`MissionPackageZimListener.kt`**:
  - Uses `AtakBroadcast.DocumentedIntentFilter`, `FileSystemUtils.getItem("tools/datapackage")`, API 29+ `FileObserver(File, Int)`, and recursive watching/scanning across `datapackage/{files,incoming,transfer}/<manifest-uid>/`.
  - Uses atomic `.tmp` -> `renameTo` extraction with Zip-Slip sanitization and fingerprint deduplication; avoids double-load / UHD viewer clobber; calls `conn.disconnect()` in `finally`.

---

## 4. SDK-Debug Sideload Test Procedure (EUD Hardware)

> **Important:** Stock Google Play Store ATAK CIV rejects unsigned or self-signed third-party plugins. To test locally on hardware before TAK.gov signing, install the matching **ATAK CIV SDK-debug APK** (`atak.apk` from the SDK zip) and sign `app-civ-debug.apk` with the matching SDK debug keystore.

1. Back up `/sdcard/atak/` from the EUD before swapping Play Store ATAK CIV for SDK-debug ATAK CIV:
   ```bash
   adb pull /sdcard/atak/ ./atak_backup/
   ```
2. Install ATAK CIV SDK-debug (`atak.apk`) and launch once to grant storage/location permissions.
3. Build and install the SDK-signed TerraZIM plugin:
   ```bash
   cd plugins/atak-terrazim
   ./gradlew :app:assembleCivDebug \
     -PatakSdkDir=/path/to/ATAK-CIV-5.5.1.8-SDK \
     -PtakApiVersion=5.5.1 \
     -PtakDebugKeystore=/path/to/ATAK-CIV-5.5.1.8-SDK/android_keystore \
     -PtakDebugKeystorePassword=<store-pass> \
     -PtakDebugKeyAlias=<key-alias> \
     -PtakDebugKeyPassword=<key-pass> \
     --no-daemon
   adb install -r app/build/outputs/apk/civ/debug/app-civ-debug.apk
   ```
4. Push a test `.zim` (e.g. `terrazim_us-ca-yosemite.zim`) to `/sdcard/atak/terrazim/` (or deliver a Mission Data Package `.zip` via TAK Server to `/sdcard/atak/tools/datapackage/files/<uid>/`).
5. Launch ATAK -> open **Plugins** -> confirm **NoSignalMaps / TerraZIM** loads without `UnsatisfiedLinkError` or ClassLoader errors -> tap the TerraZIM toolbar icon -> verify:
   - Air-gapped `https://terrazim.local/` 3D terrain viewer renders inside ATAK's DropDown pane.
   - `TerraZimElevationSource` is registered with `ElevationSourceManager` and supplies 0.1 m elevation.
   - `AtakBridge` syncs live CoT markers and pans ATAK on click.
   - Recursive `MissionPackageZimListener` discovers newly imported `.zim` Data Packages.

---

## 5. Verified Live Hardware E2E Sign-Off (Sonim XP10 + ATAK CIV 5.5.1.8 SDK-Debug)

Verified end-to-end on physical Android 12 `arm64-v8a` hardware (`Sonimtech XP9900` / XP10) running official `ATAK-CIV-5.5.1.8-SDK` (`com.atakmap.app.civ` `5.5.1.8 (7f381e4d)`, `plugin-api = com.atakmap.app@5.5.1.CIV`):

- **Plugin Discovery & Load**: Prompted `Load plugin: NoSignalMaps for ATAK`, matched `com.atakmap.app@5.5.1.CIV`, and loaded `TerraZimPluginLifecycle` + `TerraZimMapComponent` cleanly.
- **16 KB Direct-APK Native Load (`clns-8`)**: Verified Android `nativeloader` directly mapped `base.apk!/lib/arm64-v8a/{libc++_shared.so,libzim.so,libzim_wrapper.so}` in ATAK's isolated plugin classloader with zero `UnsatisfiedLinkError`.
- **16 KB Alignment Audit (`--strict-zip-offset`)**: 5/5 `arm64-v8a` `.so` libraries `STORED`, `zip_offset % 16384 == 0`, `PT_LOAD p_align = 0x4000` on both `app-civ-debug.apk` and R8-minified `app-civ-release-unsigned.apk`.
- **Air-Gapped DropDown WebView**: Tapping the toolbar launcher (`com.terrazim.atak.toolbar.launcher`) opened `TerraZimDropDownReceiver` (`0.5 x 1.0` split-screen) serving `https://terrazim.local/index.html` + MapLibre 1m LiDAR directly from `.zim`.
- **Recursive Mission Package Watcher & Atomic Extraction**: Dropping a `.zip` Data Package into `/sdcard/atak/tools/datapackage/incoming/` triggered `FileObserver`, extracted atomically via `.tmp` -> rename into `/sdcard/atak/terrazim/`, and hot-activated the archive.
- **Live `AtakBridge` CoT Sync**: Synced live ATAK map center and friendly/TAK-Server CoT markers into the embedded TerraZIM 1m LiDAR WebView split-screen alongside PR #33 indexed `.mbtiles`.

---

## 6. TAK.gov Third-Party Signing Pipeline Submission Checklist

Before submitting to [TAK.gov](https://tak.gov/) for official Play Store / CIV release signing:

- [ ] Bump `versionCode` and `versionName` in `plugins/atak-terrazim/app/build.gradle.kts` (also required whenever `assets/plugin.xml` changes).
- [ ] Set `-PtakApiVersion=<target-atak-civ-version>` (e.g., `5.5.1` or `5.6.0`) to match the target production ATAK CIV release.
- [ ] Run `./gradlew :elevation-core:test :app:assembleCivRelease --no-daemon` and verify zero Lint Vital or R8 errors.
- [ ] Run `python3 scripts/verify_atak_16kb_alignment.py --strict-zip-offset` on the release APK and confirm **PASS** across all `arm64-v8a` `.so` libraries.
- [ ] Run `pytest tests/test_public_repo_hygiene.py tests/test_atak_validation_tdd.py -v` and confirm **100% PASS**.
- [ ] Attach SBOM / third-party license notices (`THIRD_PARTY_NOTICES.md`, `plugins/atak-terrazim/LICENSE`, Kiwix LGPL/GPL compliance details for `org.kiwix:libkiwix:2.7.0`) as required by TAK.gov review.
- [ ] Upload the release APK / source archive to the TAK.gov Third-Party Plugin Signing Pipeline and re-verify the TAK.gov-signed APK on stock Play Store ATAK CIV hardware.
