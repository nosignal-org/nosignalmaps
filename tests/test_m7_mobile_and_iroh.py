from __future__ import annotations

import functools
import http.server
import json
import plistlib
import socketserver
import subprocess
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from pmtiles.reader import MmapSource, Reader

ROOT = Path(__file__).resolve().parents[1]
COMPANION_DIR = ROOT / "apps" / "mobile-companion"
IOS_NATIVE_DIR = COMPANION_DIR / "ios" / "NoSignalNative"
IOS_PLIST_PATH = COMPANION_DIR / "ios" / "App" / "App" / "Info.plist"
ANDROID_APP_DIR = COMPANION_DIR / "android" / "app"
PUBLIC_DATA_DIR = COMPANION_DIR / "public" / "data"
RUST_UNIFFI_PATH = ROOT / "rust" / "openmapzim-iroh" / "src" / "uniffi_api.rs"

ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


def test_mobile_companion_npm_build_succeeds() -> None:
    proc = subprocess.run(
        ["npm", "run", "build"],
        cwd=COMPANION_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"npm run build failed:\n{proc.stdout}\n{proc.stderr}"
    assert (COMPANION_DIR / "dist" / "index.html").is_file()
    assert (COMPANION_DIR / "dist" / "data" / "overview_z0_6.pmtiles").is_file()
    assert (COMPANION_DIR / "dist" / "data" / "us_gazetteer.json").is_file()


def test_ios_swift_loopback_core_build_and_tests() -> None:
    build_proc = subprocess.run(
        ["swift", "build"],
        cwd=IOS_NATIVE_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert build_proc.returncode == 0, (
        f"swift build failed:\n{build_proc.stdout}\n{build_proc.stderr}"
    )

    test_proc = subprocess.run(
        ["swift", "test"],
        cwd=IOS_NATIVE_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert test_proc.returncode == 0, (
        f"swift test failed:\n{test_proc.stdout}\n{test_proc.stderr}"
    )


def test_ios_package_xcframework_and_info_plist_compliance() -> None:
    pkg_swift = (IOS_NATIVE_DIR / "Package.swift").read_text(encoding="utf-8")
    assert "NoSignalLoopbackCore" in pkg_swift
    assert "NoSignalCapacitorPlugin" in pkg_swift
    assert '.binaryTarget(' in pkg_swift
    assert 'name: "Libzim"' in pkg_swift
    assert "Frameworks/Libzim.xcframework" in pkg_swift

    loopback_swift = (
        IOS_NATIVE_DIR / "Sources" / "NoSignalLoopbackCore" / "LoopbackZimServer.swift"
    ).read_text(encoding="utf-8")
    assert "NWListener" in loopback_swift
    assert "127.0.0.1" in loopback_swift
    assert "206" in loopback_swift
    assert "/api/catalog.json" in loopback_swift
    assert "/content/" in loopback_swift

    dl_swift = (
        IOS_NATIVE_DIR / "Sources" / "NoSignalCapacitorPlugin" / "BackgroundZimDownloader.swift"
    ).read_text(encoding="utf-8")
    assert "URLSessionDownloadTask" in dl_swift
    assert "URLSessionConfiguration.background" in dl_swift

    trk_swift = (
        IOS_NATIVE_DIR / "Sources" / "NoSignalCapacitorPlugin" / "BackgroundTrackRecorder.swift"
    ).read_text(encoding="utf-8")
    assert "CoreLocation" in trk_swift
    assert "CLLocationManager" in trk_swift

    sync_swift = (
        IOS_NATIVE_DIR / "Sources" / "NoSignalCapacitorPlugin" / "BackgroundSyncScheduler.swift"
    ).read_text(encoding="utf-8")
    assert "BGProcessingTask" in sync_swift

    fetch_script = ROOT / "scripts" / "fetch_libzim_xcframework.sh"
    assert fetch_script.is_file()
    fetch_text = fetch_script.read_text(encoding="utf-8")
    assert "Libzim.xcframework" in fetch_text
    assert "shasum -a 256" in fetch_text

    assert IOS_PLIST_PATH.is_file()
    with IOS_PLIST_PATH.open("rb") as f:
        plist = plistlib.load(f)

    for key in (
        "NSCameraUsageDescription",
        "NSLocationWhenInUseUsageDescription",
        "NSLocationAlwaysAndWhenInUseUsageDescription",
        "NSLocalNetworkUsageDescription",
    ):
        assert isinstance(plist.get(key), str) and len(plist[key].strip()) > 0, f"Missing {key}"

    ats = plist.get("NSAppTransportSecurity")
    assert isinstance(ats, dict)
    assert ats.get("NSAllowsLocalNetworking") is True
    assert ats.get("NSAllowsArbitraryLoads") is not True


def test_android_native_shell_rust_uniffi_and_security() -> None:
    gradle_kts = (ANDROID_APP_DIR / "build.gradle.kts").read_text(encoding="utf-8")
    # Pure-Rust UniFFI core replaces legacy libkiwix/libzim/okhttp3 (zero Play Services)
    assert "org.kiwix:libkiwix" not in gradle_kts
    assert "org.kiwix:libzim" not in gradle_kts
    assert "com.squareup.okhttp3:okhttp" not in gradle_kts
    assert "com.google.android.gms" not in gradle_kts
    assert "net.java.dev.jna:jna" in gradle_kts
    assert "androidx.work:work-runtime-ktx" in gradle_kts
    assert "androidx.camera:camera-core" in gradle_kts
    assert "com.google.zxing:core" in gradle_kts
    assert "useLegacyPackaging = false" in gradle_kts
    assert "abiFilters" in gradle_kts and '"arm64-v8a"' in gradle_kts

    net_sec_path = ANDROID_APP_DIR / "src" / "main" / "res" / "xml" / "network_security_config.xml"
    net_sec_root = ET.parse(net_sec_path).getroot()
    base_cfg = net_sec_root.find("base-config")
    assert base_cfg is not None and base_cfg.attrib.get("cleartextTrafficPermitted") == "false"
    domains = {
        (el.text or "").strip()
        for el in net_sec_root.findall(".//domain")
        if (el.text or "").strip()
    }
    assert "127.0.0.1" in domains
    assert domains <= {"127.0.0.1", "localhost"}, f"Non-loopback cleartext domains present: {domains}"

    manifest_path = ANDROID_APP_DIR / "src" / "main" / "AndroidManifest.xml"
    tree = ET.parse(manifest_path)
    root = tree.getroot()
    perms = {el.attrib.get(f"{ANDROID_NS}name") for el in root.findall("uses-permission")}
    for required_perm in (
        "android.permission.CAMERA",
        "android.permission.ACCESS_FINE_LOCATION",
        "android.permission.FOREGROUND_SERVICE_LOCATION",
        "android.permission.FOREGROUND_SERVICE_CONNECTED_DEVICE",
        "android.permission.NEARBY_WIFI_DEVICES",
        "android.permission.POST_NOTIFICATIONS",
    ):
        assert required_perm in perms, f"Missing permission {required_perm}"
    assert "android.permission.ACCESS_BACKGROUND_LOCATION" not in perms
    assert "android.permission.MANAGE_EXTERNAL_STORAGE" not in perms

    app_el = root.find("application")
    assert app_el is not None
    assert app_el.attrib.get(f"{ANDROID_NS}allowBackup") == "false"
    assert app_el.attrib.get(f"{ANDROID_NS}usesCleartextTraffic") == "false"

    kotlin_dir = ANDROID_APP_DIR / "src" / "main" / "java" / "org" / "nosignalmaps" / "app"
    assert not (kotlin_dir / "LoopbackZimServer.kt").exists()
    assert not (kotlin_dir / "TerraZimNativePlugin.kt").exists()

    plugin_kt = (kotlin_dir / "NoSignalNativePlugin.kt").read_text(encoding="utf-8")
    assert "@CapacitorPlugin(" in plugin_kt
    assert 'name = "NoSignalNative"' in plugin_kt
    assert "permissions = [" in plugin_kt
    assert "startLoopbackServer" in plugin_kt
    assert "pickZimDirectory" in plugin_kt
    assert "org.kiwix" not in plugin_kt

    mesh_bridge_kt = (kotlin_dir / "NoSignalMeshBridge.kt").read_text(encoding="utf-8")
    assert "org.nosignalmesh.ffi" in mesh_bridge_kt
    assert "NoSignalMeshNode" in mesh_bridge_kt

    # Rust MobileLoopbackServer & ZimRegistry replace LoopbackZimServer.kt
    mobile_http_rs = (ROOT / "rust" / "openmapzim-iroh" / "src" / "mobile_http.rs").read_text(encoding="utf-8")
    assert "MobileLoopbackServer" in mobile_http_rs
    assert "127.0.0.1" in mobile_http_rs
    assert "PARTIAL_CONTENT" in mobile_http_rs or "206" in mobile_http_rs
    assert "/api/catalog.json" in mobile_http_rs
    assert "LoopbackSessionGuard" in mobile_http_rs
    assert "MobileDropHttpServer" in mobile_http_rs

    worker_kt = (kotlin_dir / "ZimDownloadWorker.kt").read_text(encoding="utf-8")
    assert "CoroutineWorker" in worker_kt
    assert "WorkManager" in worker_kt
    assert "NetworkType.UNMETERED" in worker_kt
    assert "setRequiresCharging" in worker_kt
    assert "okhttp3" not in worker_kt

    fg_kt = (kotlin_dir / "TrackForegroundService.kt").read_text(encoding="utf-8")
    assert "LocationListener" in fg_kt
    assert "startForeground" in fg_kt


def test_offline_pmtiles_and_us_gazetteer_assets() -> None:
    pmtiles_path = PUBLIC_DATA_DIR / "overview_z0_6.pmtiles"
    gaz_path = PUBLIC_DATA_DIR / "us_gazetteer.json"
    assert pmtiles_path.is_file()
    assert gaz_path.is_file()

    raw = pmtiles_path.read_bytes()
    assert raw[:8] == b"PMTiles\x03"

    with pmtiles_path.open("rb") as f:
        reader = Reader(MmapSource(f))
        hdr = reader.header()
        assert hdr["min_zoom"] == 0
        assert hdr["max_zoom"] == 6
        assert reader.get(0, 0, 0) is not None
        assert reader.get(4, 2, 6) is not None

    gaz = json.loads(gaz_path.read_text(encoding="utf-8"))
    assert gaz["schema"] == "terrazim.us-gazetteer.v1"
    assert gaz["generated_offline"] is True
    entries = gaz["entries"]
    states = {e["state"] for e in entries if e["category"] == "state"}
    assert len(states) == 51  # 50 states + DC
    names = " | ".join(e["name"] for e in entries)
    for required_place in ("Zion National Park", "Bryce Canyon National Park", "Yosemite National Park", "Pisgah"):
        assert required_place in names


def test_origin_catalog_streaming_and_iroh_interface_alignment() -> None:
    origin_ts = (COMPANION_DIR / "src" / "origin_catalog.ts").read_text(encoding="utf-8")
    for marker in (
        "private-testflight",
        "nosignalmesh.local",
        "nomad.local",
        "/api/catalog.json",
        "nosignal_terrain_us-ut-zion",
        "nosignal_terrain_us-ut-bryce",
        "nosignal_terrain_us-nc-pisgah",
        "nosignal_terrain_us-ca-yosemite",
        "nosignal_viewer_core.zim",
        ".zim.idx",
        "Range",
    ):
        assert marker in origin_ts, f"Missing {marker!r} in origin_catalog.ts"

    storage_ts = (COMPANION_DIR / "src" / "zim_storage.ts").read_text(encoding="utf-8")
    assert "downloadMissionZimStreaming" in storage_ts
    assert "startBackgroundDownload" in storage_ts
    assert "LARGE_PACK_STREAM_THRESHOLD_BYTES" in storage_ts
    assert "createWritable" in storage_ts

    sync_ts = (COMPANION_DIR / "src" / "mission_sync.ts").read_text(encoding="utf-8")
    assert "streamOriginZimPack" in sync_ts
    assert "LARGE_PACK_STREAM_THRESHOLD_BYTES" in sync_ts

    picker_ts = (COMPANION_DIR / "src" / "picker_map.ts").read_text(encoding="utf-8")
    assert "https://tiles.openfreemap.org/styles/liberty" in picker_ts
    assert "overview_z0_6.pmtiles" in picker_ts
    assert "setBullseyePin" in picker_ts
    assert "toggleLayer" in picker_ts

    bg_sync_ts = (COMPANION_DIR / "src" / "background_sync.ts").read_text(encoding="utf-8")
    assert "/api/mesh/config" in bg_sync_ts
    assert "scheduleOffPeakPackSync" in bg_sync_ts

    track_ts = (COMPANION_DIR / "src" / "track_recorder.ts").read_text(encoding="utf-8")
    assert "MobileTrackRecorder" in track_ts
    assert "toGpxXml" in track_ts
    assert "toKmlXml" in track_ts
    assert "Share.share" in track_ts

    # Verify TypeScript private_sync_client matches Rust uniffi_api.rs surface
    rust_uniffi = RUST_UNIFFI_PATH.read_text(encoding="utf-8")
    priv_ts = (COMPANION_DIR / "src" / "private_sync_client.ts").read_text(encoding="utf-8")
    for rust_sym, ts_sym in [
        ("LanDropResult", "LanDropResult"),
        ("RangePullResult", "RangePullResult"),
        ("SyncSummary", "SyncSummary"),
        ("get_endpoint_id", "getEndpointId"),
        ("get_private_sync_endpoint_id", "getPrivateSyncEndpointId"),
        ("start_lan_drop", "startLanDrop"),
        ("pull_zim_idx_ranges", "pullZimIdxRanges"),
        ("sync_private_tracks", "syncPrivateTracks"),
        ("send_live_beacon", "sendLiveBeacon"),
    ]:
        assert rust_sym in rust_uniffi
        assert ts_sym in priv_ts


def test_mobile_companion_offline_playwright_zero_external_requests() -> None:
    from playwright.sync_api import sync_playwright

    dist_dir = COMPANION_DIR / "dist"
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(dist_dir))

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(dist_dir), **kwargs)

        def log_message(self, format, *args):
            pass

    _ = handler
    with socketserver.TCPServer(("127.0.0.1", 0), QuietHandler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            external_requests: list[str] = []
            page_errors: list[str] = []

            with sync_playwright() as p:
                browser = p.chromium.launch()
                page = browser.new_page()

                def on_route(route):
                    url = route.request.url
                    if not (
                        url.startswith(f"http://127.0.0.1:{port}")
                        or url.startswith("data:")
                        or url.startswith("blob:")
                    ):
                        external_requests.append(url)
                        route.abort()
                    else:
                        route.continue_()

                page.route("**/*", on_route)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="networkidle")
                page.wait_for_function("() => Boolean(window.__nosignalCompanion)")

                # Search offline US Gazetteer for Zion
                page.fill("#gazetteer-query", "Zion")
                page.wait_for_timeout(150)
                gaz_text = page.locator("#gazetteer-results").inner_text()
                assert "Zion National Park" in gaz_text

                # Open the collapsed Maps sheet (and Quick Area Controls details) before pinning PACE Bullseye
                page.click("#tab-maps")
                classic_details = page.locator("#maps-classic-controls")
                if classic_details.count() > 0 and classic_details.get_attribute("open") is None:
                    page.click("#maps-classic-controls > summary")
                page.locator("#btn-add-bullseye").wait_for(state="visible", timeout=5000)
                page.click("#btn-add-bullseye")
                locs = page.evaluate("() => window.__nosignalCompanion.picker.getBullseyeLocations()")
                assert len(locs) == 1
                assert len(locs[0]["rings"]) == 4

                # Verify offline track recording + GPX export string
                gpx = page.evaluate(
                    """async () => {
                      const tr = window.__nosignalCompanion.trackRecorder;
                      await tr.startTrack("Test Zion Ridge");
                      tr.recordPoint({ lat: 37.25, lon: -112.95, altM: 1500 });
                      tr.recordPoint({ lat: 37.26, lon: -112.94, altM: 1580 });
                      const saved = await tr.stopAndSaveTrack();
                      return tr.toGpxXml(saved);
                    }"""
                )
                assert "<gpx" in gpx and "Test Zion Ridge" in gpx

                browser.close()

            assert external_requests == [], f"Unexpected external requests: {external_requests}"
            assert page_errors == [], f"Unexpected page errors: {page_errors}"
        finally:
            httpd.shutdown()
