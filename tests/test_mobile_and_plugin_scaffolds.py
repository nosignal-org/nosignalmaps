from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ATAK_PLUGIN_DIR = ROOT / "plugins" / "atak-terrazim"
COMPANION_DIR = ROOT / "apps" / "mobile-companion"

ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


def test_atak_manifest_and_plugin_xml() -> None:
    manifest_path = ATAK_PLUGIN_DIR / "app" / "src" / "main" / "AndroidManifest.xml"
    plugin_xml_path = ATAK_PLUGIN_DIR / "app" / "src" / "main" / "assets" / "plugin.xml"

    assert manifest_path.is_file()
    assert plugin_xml_path.is_file()

    manifest_tree = ET.parse(manifest_path)
    manifest_root = manifest_tree.getroot()
    assert "package" not in manifest_root.attrib

    app_el = manifest_root.find("application")
    assert app_el is not None
    assert app_el.attrib.get(f"{ANDROID_NS}usesCleartextTraffic") == "false"

    meta_tags = {
        el.attrib.get(f"{ANDROID_NS}name"): el.attrib.get(f"{ANDROID_NS}value")
        for el in app_el.findall("meta-data")
    }
    assert meta_tags.get("plugin-api") == "${atakApiVersion}"

    discovery_actions = [
        action.attrib.get(f"{ANDROID_NS}name")
        for activity in app_el.findall("activity")
        for intent_filter in activity.findall("intent-filter")
        for action in intent_filter.findall("action")
    ]
    assert "com.atakmap.app.component" in discovery_actions

    plugin_tree = ET.parse(plugin_xml_path)
    plugin_root = plugin_tree.getroot()
    assert plugin_root.tag == "plugin"

    extensions = plugin_root.findall("extension")
    assert len(extensions) >= 1
    assert any(
        ext.attrib.get("type") == "gov.tak.api.plugin.IPlugin"
        and ext.attrib.get("impl") == "com.terrazim.atak.TerraZimPluginLifecycle"
        for ext in extensions
    )


def test_atak_gradle_configuration() -> None:
    settings_kts = (ATAK_PLUGIN_DIR / "settings.gradle.kts").read_text(encoding="utf-8")
    root_build_kts = (ATAK_PLUGIN_DIR / "build.gradle.kts").read_text(encoding="utf-8")
    app_build_kts = (ATAK_PLUGIN_DIR / "app" / "build.gradle.kts").read_text(encoding="utf-8")

    assert 'include(":app")' in settings_kts
    assert 'include(":elevation-core")' in settings_kts
    assert "com.android.application" in root_build_kts
    assert "org.jetbrains.kotlin.jvm" in root_build_kts

    assert "JavaVersion.VERSION_17" in app_build_kts
    assert 'jvmTarget = "17"' in app_build_kts
    assert "minSdk = 26" in app_build_kts
    assert "targetSdk = 34" in app_build_kts
    assert 'abiFilters += "arm64-v8a"' in app_build_kts
    assert "useLegacyPackaging = false" in app_build_kts
    assert 'implementation(project(":elevation-core"))' in app_build_kts
    assert 'implementation("org.kiwix:libkiwix:2.7.0")' in app_build_kts
    assert (ATAK_PLUGIN_DIR / "gradlew").is_file()
    assert "atak-gradle-takdev" in app_build_kts
    assert "signingConfigs" in app_build_kts


def test_atak_kotlin_sources_and_readme() -> None:
    src_dir = ATAK_PLUGIN_DIR / "app" / "src" / "main" / "java" / "com" / "terrazim" / "atak"
    required = {
        "TerraZimPluginLifecycle.kt": ["class TerraZimPluginLifecycle", "IPlugin"],
        "TerraZimMapComponent.kt": [
            "class TerraZimMapComponent",
            "DropDownMapComponent",
            "ElevationManager",
        ],
        "TerraZimDropDownReceiver.kt": [
            "class TerraZimDropDownReceiver",
            "DropDownReceiver",
            "org.kiwix.libzim.Archive",
            "@JavascriptInterface",
            "AtakBridge",
        ],
        "TerraZimElevationSource.kt": [
            "class TerraZimElevationSource",
            "ElevationSource",
            "-10000.0",
            "TerrainElevationResolver",
            "mountArchives",
            "map-config.json",
            "sampleElevation(",
        ],
        "MissionPackageZimListener.kt": [
            "class MissionPackageZimListener",
            "atak/tools/datapackage",
            "/api/mission/slice",
            "DEFAULT_MAX_ZOOM = 17",
            "findSiblingUhdArchives",
        ],
    }

    for filename, markers in required.items():
        fpath = src_dir / filename
        assert fpath.is_file(), f"Missing Kotlin source: {fpath}"
        content = fpath.read_text(encoding="utf-8")
        for marker in markers:
            assert marker in content, f"Expected {marker!r} in {filename}"

    elev_src = (src_dir / "TerraZimElevationSource.kt").read_text(encoding="utf-8")
    assert "private const val LIDAR_ZOOM = 15" not in elev_src, (
        "TerraZimElevationSource.kt must not hardcode LIDAR_ZOOM = 15"
    )

    resolver_path = (
        ATAK_PLUGIN_DIR
        / "elevation-core"
        / "src"
        / "main"
        / "kotlin"
        / "com"
        / "terrazim"
        / "atak"
        / "TerrainElevationResolver.kt"
    )
    assert resolver_path.is_file(), f"Missing Kotlin resolver: {resolver_path}"
    resolver_src = resolver_path.read_text(encoding="utf-8")
    for marker in (
        "object TerrainElevationResolver",
        "MAX_UHD_ZOOM = 17",
        "uhdLidarMaxZoom",
        "lidarMaxZoom",
        "maxZoom",
        "uhdBounds",
        "boxes",
        "nosignal_terrain_uhd_",
        "buildCandidates",
        "sampleElevation",
    ):
        assert marker in resolver_src, f"Expected {marker!r} in TerrainElevationResolver.kt"

    resolver_test_path = (
        ATAK_PLUGIN_DIR
        / "elevation-core"
        / "src"
        / "test"
        / "kotlin"
        / "com"
        / "terrazim"
        / "atak"
        / "TerrainElevationResolverTest.kt"
    )
    assert resolver_test_path.is_file(), f"Missing Kotlin unit test: {resolver_test_path}"
    resolver_test_src = resolver_test_path.read_text(encoding="utf-8")
    for test_name in (
        "testDynamicZoomResolutionZ17ThenZ16ThenZ15ThenZ13",
        "testZ16OnlyUhdPackHonorsMaxZoomWithoutProbingZ17",
        "testMultiBoxDisjointCoverageSkipsGapBetweenBoxes",
        "testOutsideUhdBoundsPreservesBaseZ15AndZ13Fallback",
        "testNodataPixelAtZ17FallsThroughToZ16AndBase",
    ):
        assert test_name in resolver_test_src, f"Expected {test_name!r} in TerrainElevationResolverTest.kt"

    readme = (ATAK_PLUGIN_DIR / "README.md").read_text(encoding="utf-8")
    assert "TAK.gov" in readme
    assert "Third-Party" in readme
    assert "16 KB" in readme
    assert "z17 -> z16 -> z15 -> z13" in readme
    assert "nosignal_terrain_uhd_*.zim" in readme


def test_mobile_companion_scaffold() -> None:
    pkg_path = COMPANION_DIR / "package.json"
    tsconfig_path = COMPANION_DIR / "tsconfig.json"
    cap_cfg_path = COMPANION_DIR / "capacitor.config.ts"
    readme_path = COMPANION_DIR / "README.md"

    assert pkg_path.is_file()
    assert tsconfig_path.is_file()
    assert cap_cfg_path.is_file()
    assert readme_path.is_file()

    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
    for required_pkg in (
        "@capacitor/core",
        "@capacitor/filesystem",
        "@capacitor/share",
        "maplibre-gl",
        "vite",
        "typescript",
    ):
        assert required_pkg in deps, f"Missing npm package: {required_pkg}"
    assert str(deps["maplibre-gl"]).startswith("^5."), (
        f"Expected mobile-companion maplibre-gl ^5.x, got {deps['maplibre-gl']}"
    )

    json.loads(tsconfig_path.read_text(encoding="utf-8"))

    cap_cfg = cap_cfg_path.read_text(encoding="utf-8")
    assert "org.nosignalmaps.app" in cap_cfg
    assert "ios" in cap_cfg
    assert "android" in cap_cfg

    marti_ts = (COMPANION_DIR / "src" / "tak_marti_client.ts").read_text(encoding="utf-8")
    sync_ts = (COMPANION_DIR / "src" / "mission_sync.ts").read_text(encoding="utf-8")
    storage_ts = (COMPANION_DIR / "src" / "zim_storage.ts").read_text(encoding="utf-8")
    cot_ts = (COMPANION_DIR / "src" / "cot_snapshot.ts").read_text(encoding="utf-8")
    kml_ts = (COMPANION_DIR / "src" / "kml_snapshot.ts").read_text(encoding="utf-8")

    assert "class TakMartiClient" in marti_ts
    assert "/api/missions" in marti_ts
    assert "downloadMissionKml" in marti_ts
    assert "downloadMissionCotSnapshot" in marti_ts
    assert "class MissionSyncCoordinator" in sync_ts
    assert "/api/mission/slice" in sync_ts
    assert ".mbtiles" in sync_ts
    assert ".kml" in sync_ts
    assert "ingestMartiOverlays" in sync_ts
    assert "Share.share" in sync_ts
    assert "class ZimStorageCatalog" in storage_ts
    assert "parseCotXml" in cot_ts
    assert "parseKmlToGeoJson" in kml_ts

    readme = readme_path.read_text(encoding="utf-8")
    assert "iTAK" in readme
    assert "NoSignalMesh" in readme
    assert "ATAK" in readme

    # Android mobile companion uses pure-Rust UniFFI + MobileLoopbackServer (zero libkiwix/libzim JNI bloat)
    android_app_dir = COMPANION_DIR / "android" / "app"
    android_gradle = (android_app_dir / "build.gradle.kts").read_text(encoding="utf-8")
    assert "org.kiwix:libkiwix" not in android_gradle, "Android companion must not bundle legacy libkiwix"
    assert "org.kiwix:libzim" not in android_gradle, "Android companion must not bundle legacy libzim JNI"
    assert "com.squareup.okhttp3:okhttp" not in android_gradle, "Android companion routes HTTP through Rust"
    assert "com.google.android.gms" not in android_gradle, "Android companion must have zero Play Services"
    assert "net.java.dev.jna:jna" in android_gradle
    assert "androidx.camera:camera-core" in android_gradle
    assert "com.google.zxing:core" in android_gradle
    assert "useLegacyPackaging = false" in android_gradle
    assert "abiFilters" in android_gradle and '"arm64-v8a"' in android_gradle

    kotlin_dir = android_app_dir / "src" / "main" / "java" / "org" / "nosignalmaps" / "app"
    assert not (kotlin_dir / "LoopbackZimServer.kt").exists(), "LoopbackZimServer.kt replaced by Rust MobileLoopbackServer"
    assert not (kotlin_dir / "TerraZimNativePlugin.kt").exists(), "TerraZimNativePlugin.kt renamed to NoSignalNativePlugin.kt"
    for required_kt in (
        "MainActivity.kt",
        "NoSignalNativePlugin.kt",
        "NoSignalMeshBridge.kt",
        "SafZimStorageManager.kt",
        "NoSignalGeolocationPlugin.kt",
        "NoSignalBarcodePlugin.kt",
        "NoSignalBiometricGuard.kt",
        "NoSignalDropHotspotManager.kt",
        "NoSignalDropReceiver.kt",
        "NoSignalDropForegroundService.kt",
        "TrackForegroundService.kt",
        "ZimDownloadWorker.kt",
    ):
        assert (kotlin_dir / required_kt).is_file(), f"Missing Android Kotlin source: {required_kt}"

    rust_mobile_http = (ROOT / "rust" / "openmapzim-iroh" / "src" / "mobile_http.rs").read_text(encoding="utf-8")
    rust_zim_reader = (ROOT / "rust" / "openmapzim-iroh" / "src" / "zim_reader.rs").read_text(encoding="utf-8")
    assert "MobileLoopbackServer" in rust_mobile_http
    assert "MobileDropHttpServer" in rust_mobile_http
    assert "LoopbackSessionGuard" in rust_mobile_http
    assert "ZimRegistry" in rust_zim_reader


def test_itak_option2_bridge_spec() -> None:
    spec_path = ROOT.parent / "iTAK" / "docs" / "ARCHITECTURE_AND_BRIDGE_SPEC.md"
    readme_path = ROOT.parent / "iTAK" / "README.md"
    if not readme_path.is_file() or not spec_path.is_file():
        pytest.skip(f"Optional external sibling iTAK repo not present at {ROOT.parent / 'iTAK'}")
    spec = spec_path.read_text(encoding="utf-8")
    assert "WKURLSchemeHandler" in spec
    assert "TakBridge" in spec
    assert "cot-core" in spec
    assert "2048" in spec

    itak_readme = readme_path.read_text(encoding="utf-8")
    assert "iTAK" in itak_readme
    assert "Kiwix" in itak_readme


def test_docs_and_architecture_site_updates() -> None:
    prd = (ROOT / "docs" / "PRD.md").read_text(encoding="utf-8")
    for fr in ("FR-13", "FR-14", "FR-15", "FR-16"):
        assert fr in prd

    spec = (ROOT / "docs" / "SPEC.md").read_text(encoding="utf-8")
    for endpoint in (
        "/api/mission/health",
        "/api/mission/estimate",
        "/api/mission/slice",
        "/api/mission/push-tak",
    ):
        assert endpoint in spec
    assert 'MissionPackageManifest version="2"' in spec

    arch_html = (ROOT / "site" / "architecture.html").read_text(encoding="utf-8")
    assert "TAK Server Mission Slicer &amp; Mobile Deployment (ATAK + iTAK)" in arch_html
    # Ensure zero literal backticks slipped into HTML prose
    assert "`" not in arch_html
    # Basic well-formed check for new inline SVG
    assert len(re.findall(r"<svg\b", arch_html)) == len(re.findall(r"</svg>", arch_html))
