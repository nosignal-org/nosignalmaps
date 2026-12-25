"""AND-20: Android Companion Web UI Air-Gap, Dist Budget, SAF Bridge Contract & Sonim XP10 Ergonomics Suite.

Validates Slice 2 requirements against `apps/mobile-companion/dist/` and `src/`:
- Dist size budget (`<= 2.5 MB`), offline PMTiles + US Gazetteer completeness, zero external CDN/font URLs
- Full 44-method `NoSignalNative` / `NoSignalGeolocation` / `NoSignalBarcode` bridge contract (`ANDROID_APP_TDD.md` §3.2 + P0/P1 E2E upgrades)
  including Android SAF microSD folder methods (`pickZimDirectory`/`pickSafDirectory`, `listSafDirectories`, `removeSafDirectory`),
  Iroh P2P blob pull (`pullMeshBlob`), and native GPX track recording (`getTrackRecordingStatus`, `exportTrackGpx`)
- Strict Offline Air-Gap Default (`D7`): `isStrictOfflineAirGap()` defaults to `true` on Android & local web until explicit opt-in
- Preservation of `origin/main` features (signed catalogs, Garmin KMZ, `PoisZimBridge`)
- Headless Playwright verification at `360x720` (Sonim XP10), `390x844`, and `412x915`:
  - `external_requests == []` and `page_errors == []` on cold launch, offline search, profile switches, tab navigation, OLED mode
  - Zero forbidden protocol jargon (`PMTiles`, `Iroh`, `EndpointId`, `BAO`, `QUIC`, `ALPN`) on launch screen
  - Zero horizontal overflow (`scrollWidth <= clientWidth`) across all 4 bottom tabs, all 5 activity profiles, and OLED Night Ops
  - Rugged gloved mode (`>= 56px` touch targets on primary map rail buttons and bottom dock tabs with zero clipped labels)
"""

from __future__ import annotations

import functools
import http.server
import json
from pathlib import Path
import re
import socketserver
import threading
from typing import Any, Iterator
from urllib.parse import urlparse

from playwright.sync_api import Browser, Page, Route, sync_playwright
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPANION_DIR = REPO_ROOT / "apps" / "mobile-companion"
COMPANION_DIST = COMPANION_DIR / "dist"
MAIN_TS = COMPANION_DIR / "src" / "main.ts"
NATIVE_BRIDGE_TS = COMPANION_DIR / "src" / "native_bridge.ts"
PICKER_MAP_TS = COMPANION_DIR / "src" / "picker_map.ts"
ORIGIN_CATALOG_TS = COMPANION_DIR / "src" / "origin_catalog.ts"
VIEWER_TOOLS_DIR = REPO_ROOT / "viewer" / "src" / "tools"

MAX_COMPANION_DIST_BYTES = 2_500_000  # <= 2.5 MB budget

VIEWPORTS: dict[str, dict[str, int]] = {
    "sonim_xp10_360x720": {"width": 360, "height": 720},
    "mobile_390x844": {"width": 390, "height": 844},
    "android_412x915": {"width": 412, "height": 915},
}

ACTIVITY_PROFILES = ("hiking", "offroad", "ham", "marine", "tactical")
BOTTOM_TABS = ("maps", "share", "team", "more")
FORBIDDEN_LAUNCH_JARGON = ("PMTiles", "Iroh", "EndpointId", "BAO", "QUIC", "ALPN")

FORBIDDEN_CDN_TOKENS = (
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "unpkg.com",
    "cdn.jsdelivr.net",
    "cdnjs.cloudflare.com",
    "googletagmanager.com",
    "sentry.io",
)
_HTML_EXT_ASSET_RE = re.compile(
    r"""<(?:script|link|img|iframe)\b[^>]*?\b(?:src|href)\s*=\s*["'](https?://[^"']+)["']""",
    re.IGNORECASE,
)
_CSS_EXT_URL_RE = re.compile(
    r"""(?:@import\s+(?:url\()?["']?|url\(["']?)(https?://[^"')]+)""",
    re.IGNORECASE,
)

TDD_44_CONTRACT_METHODS: dict[str, tuple[str, ...]] = {
    "NoSignalNative": (
        # Loopback & ZIMs (7)
        "startLoopbackServer",
        "registerZimFile",
        "getRegisteredArchives",
        "deleteDownloadedArchive",
        "pickZimDirectory",
        "listSafDirectories",
        "removeSafDirectory",
        # Discovery & Online Sync (6)
        "discoverLanServers",
        "fetchSeedBootstrap",
        "getCachedSeedBootstrap",
        "requestSeedGateLease",
        "fetchRemoteCatalog",
        "scheduleOffPeakSync",
        # Downloads & Slicing (7)
        "startBackgroundDownload",
        "startRangeSliceDownload",
        "pullMeshBlob",
        "getDownloadStatus",
        "cancelDownload",
        "cancelAllDownloads",
        "getActiveDownloadCount",
        # Tracks & Auth (5)
        "startTrackRecording",
        "stopTrackRecording",
        "getTrackRecordingStatus",
        "exportTrackGpx",
        "authenticateOperator",
        # NoSignalDrop Transport (8)
        "startLocalDropHotspot",
        "stopLocalDropHotspot",
        "joinDropHotspot",
        "leaveDropHotspot",
        "startMultipeerDrop",
        "stopMultipeerDrop",
        "getDropTransportState",
        "getDropBatteryState",
        # Embedded Mesh UniFFI (9)
        "startMeshNode",
        "stopMeshNode",
        "getMeshStatus",
        "startMeshLanDrop",
        "startMeshDropSession",
        "stopMeshDropSession",
        "pullMeshZimIdxRanges",
        "encodeMeshQr",
        "decodeMeshQr",
    ),
    "NoSignalGeolocation": ("getCurrentPosition",),
    "NoSignalBarcode": ("scanQrTicket",),
}


class _QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def guess_type(self, path: str) -> str:
        if path.endswith(".pmtiles"):
            return "application/octet-stream"
        if path.endswith(".json") or path.endswith(".geojson"):
            return "application/json"
        return super().guess_type(path)


class _ReusableTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _serve_dist(directory: Path) -> tuple[_ReusableTCPServer, str]:
    handler = functools.partial(_QuietStaticHandler, directory=str(directory))
    server = _ReusableTCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _is_external_url(url: str) -> bool:
    if url.startswith(("data:", "blob:", "about:")):
        return False
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https", "ws", "wss") and parsed.hostname not in (
        "127.0.0.1",
        "localhost",
    )


def _attach_airgap_probes(page: Page) -> tuple[list[str], list[str]]:
    page_errors: list[str] = []
    external_requests: list[str] = []

    page.on("pageerror", lambda exc: page_errors.append(str(exc)))

    def _guard(route: Route) -> None:
        url = route.request.url
        if _is_external_url(url):
            external_requests.append(url)
            route.abort("blockedbyclient")
            return
        route.continue_()

    page.route("**/*", _guard)
    return page_errors, external_requests


def _measure_overflow(page: Page) -> dict[str, int]:
    return page.evaluate(
        """() => {
            const doc = document.documentElement;
            const body = document.body;
            return {
                docScrollWidth: doc.scrollWidth,
                docClientWidth: doc.clientWidth,
                bodyScrollWidth: body ? body.scrollWidth : 0,
                bodyClientWidth: body ? body.clientWidth : 0,
            };
        }"""
    )


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as p:
        b = p.chromium.launch(
            headless=True,
            args=[
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                "--ignore-gpu-blocklist",
            ],
        )
        try:
            yield b
        finally:
            b.close()


# ---------------------------------------------------------------------------
# 1. Static Build, Offline Asset Completeness & Size Budget
# ---------------------------------------------------------------------------


def test_and20_dist_size_budget_and_offline_assets() -> None:
    assert (COMPANION_DIST / "index.html").is_file(), (
        "apps/mobile-companion/dist/index.html missing — run `npm run build`"
    )

    files = [p for p in COMPANION_DIST.rglob("*") if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in files)
    assert total_bytes <= MAX_COMPANION_DIST_BYTES, (
        f"apps/mobile-companion/dist/ size {total_bytes:,} B exceeds 2.5 MB budget ({MAX_COMPANION_DIST_BYTES:,} B)"
    )

    # Bundled offline base map (~56 KB PMTiles) and offline gazetteer (~25 KB JSON)
    pmtiles = COMPANION_DIST / "data" / "overview_z0_6.pmtiles"
    gazetteer = COMPANION_DIST / "data" / "us_gazetteer.json"
    assert pmtiles.is_file(), "Missing dist/data/overview_z0_6.pmtiles"
    assert pmtiles.read_bytes()[:7] == b"PMTiles", "Invalid PMTiles header magic"
    assert 10_000 < pmtiles.stat().st_size < 100_000, f"Unexpected PMTiles size: {pmtiles.stat().st_size}"

    assert gazetteer.is_file(), "Missing dist/data/us_gazetteer.json"
    assert 5_000 < gazetteer.stat().st_size < 50_000, f"Unexpected gazetteer size: {gazetteer.stat().st_size}"
    gaz_payload = json.loads(gazetteer.read_text(encoding="utf-8"))
    entries = gaz_payload["entries"] if isinstance(gaz_payload, dict) else gaz_payload
    names = " | ".join(str(e.get("name", "")) for e in entries)
    assert "Yosemite National Park" in names
    assert "Zion National Park" in names

    # Zero external CDN/font/analytics references in built assets
    for path in files:
        suffix = path.suffix.lower()
        if suffix not in {".html", ".css", ".js"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for token in FORBIDDEN_CDN_TOKENS:
            assert token not in text, f"Forbidden external CDN reference {token!r} in {path}"
        if suffix in {".html", ".css"}:
            assert _HTML_EXT_ASSET_RE.findall(text) == [], f"External asset tag in {path}"
            assert _CSS_EXT_URL_RE.findall(text) == [], f"External CSS url/@import in {path}"


# ---------------------------------------------------------------------------
# 2. Native Bridge 41-Method Contract, SAF & Main-Branch Feature Preservation
# ---------------------------------------------------------------------------


def test_and20_native_bridge_44_method_contract_and_saf() -> None:
    bridge_src = NATIVE_BRIDGE_TS.read_text(encoding="utf-8")

    total_methods = sum(len(v) for v in TDD_44_CONTRACT_METHODS.values())
    assert total_methods == 44, f"Expected 44 contract methods, got {total_methods}"
    assert "export const ANDROID_NATIVE_BRIDGE_CONTRACT" in bridge_src

    for plugin_name, methods in TDD_44_CONTRACT_METHODS.items():
        assert f"registerPlugin<{plugin_name}Plugin>('{plugin_name}')" in bridge_src, (
            f"Missing Capacitor plugin registration for {plugin_name}"
        )
        for method in methods:
            assert f"'{method}'" in bridge_src, f"Missing {method!r} in ANDROID_NATIVE_BRIDGE_CONTRACT"
            assert re.search(rf"\basync\s+{re.escape(method)}\s*\(", bridge_src), (
                f"NoSignalNativeBridge missing async method {method}()"
            )

    # Also verify pickSafDirectory alias for ergonomic Android SAF callers
    assert re.search(r"\basync\s+pickSafDirectory\s*\(", bridge_src), (
        "NoSignalNativeBridge missing pickSafDirectory() alias"
    )


def test_and20_p0_p1_p2_e2e_wiring_contracts() -> None:
    main_src = MAIN_TS.read_text(encoding="utf-8")
    picker_src = PICKER_MAP_TS.read_text(encoding="utf-8")

    # P0-3: 4-tier smart download waterfall (LAN Direct -> Iroh P2P -> Public HTTP Mirrors -> Seed-Gate R2)
    assert "nativeBridge.pullMeshBlob(" in main_src
    assert "LAN Direct" in main_src
    assert "Iroh Direct" in main_src
    assert "Iroh Relay" in main_src
    assert "nativeBridge.requestSeedGateLease(" in main_src
    # P2-6: 5-minute 600-iteration poll cap removed
    assert "for (let i = 0; i < 600; i++)" not in main_src

    # P0-5: Online opt-in toggles mesh relayMode & recognizes 'default' as Internet Mesh
    assert "status.relayMode === 'default' || status.relayMode === 'public_relay'" in main_src
    assert "nativeBridge.startMeshNode(targetRelay)" in main_src

    # P0-9: Hotspot drop uses actual dropPort (not hardcoded :8093/drop) & embeds w/m/iroh/s in Share QR
    assert ":8093/drop" not in main_src
    assert "startMeshDropSession" in main_src
    assert "startLocalDropHotspot({" in main_src

    # P1-1: StreetZIM vector tiles & Landcover/RF Clutter raster overlay wired
    assert "/tiles/{z}/{x}/{y}.pbf" in picker_src
    assert "/tiles/rf_clutter/{z}/{x}/{y}.png" in picker_src

    # P1-2: Native TrackForegroundService status & GPX export wired
    assert "nativeBridge.getTrackRecordingStatus()" in main_src
    assert "nativeBridge.exportTrackGpx(" in main_src

    # P1-4: Deep links & Sonim XP10 hardware side keys handled
    assert "addEventListener('nosignalDeepLink'" in main_src
    assert "addEventListener('nosignalHardwareKey'" in main_src


def test_and20_strict_airgap_and_main_features_preserved() -> None:
    picker_src = PICKER_MAP_TS.read_text(encoding="utf-8")
    assert "export function isStrictOfflineAirGap" in picker_src
    assert "export function isOnlineOptInEnabled" in picker_src
    assert "export function setOnlineOptInEnabled" in picker_src
    assert "platform === 'android'" in picker_src

    # Main-branch signed release catalog verification preserved
    origin_src = ORIGIN_CATALOG_TS.read_text(encoding="utf-8")
    assert "export async function verifySignedReleaseCatalog" in origin_src
    assert "export async function fetchAndVerifyRemoteCatalog" in origin_src

    # Main-branch Garmin KMZ & POIs bridge preserved in viewer/
    assert (VIEWER_TOOLS_DIR / "garmin_kmz_exporter.ts").is_file()
    assert (VIEWER_TOOLS_DIR / "pois_bridge.ts").is_file()
    assert (VIEWER_TOOLS_DIR / "imagery_bridge.ts").is_file()
    assert (VIEWER_TOOLS_DIR / "catalog_composer.ts").read_text(encoding="utf-8").count("addendumOf") >= 2


# ---------------------------------------------------------------------------
# 3. Headless Playwright Air-Gap, Sonim XP10 Ergonomics & Overflow Checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("vp_name", list(VIEWPORTS.keys()))
def test_and20_playwright_sonim_xp10_airgap_ergonomics_and_overflow(
    browser: Browser,
    vp_name: str,
) -> None:
    server, base_url = _serve_dist(COMPANION_DIST)
    vp = VIEWPORTS[vp_name]
    ctx = browser.new_context(
        viewport=vp,
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
    )
    try:
        page = ctx.new_page()
        page_errors, external_requests = _attach_airgap_probes(page)

        page.goto(f"{base_url}/index.html", wait_until="domcontentloaded", timeout=20_000)
        page.wait_for_function("() => Boolean(window.__nosignalCompanion)", timeout=15_000)
        page.wait_for_timeout(900)

        # 1. Strict offline air-gap default (D7) verified on both local web and Android platform check
        airgap_state = page.evaluate(
            """() => ({
                currentAirGap: window.__nosignalCompanion.isStrictOfflineAirGap(),
                androidAirGap: window.__nosignalCompanion.isStrictOfflineAirGap('android'),
                onlineOptIn: window.__nosignalCompanion.isOnlineOptInEnabled(),
                basemapMode: window.__nosignalCompanion.picker.getBasemapMode(),
            })"""
        )
        assert airgap_state["currentAirGap"] is True, f"Expected air-gap default True: {airgap_state}"
        assert airgap_state["androidAirGap"] is True, f"Expected Android air-gap default True: {airgap_state}"
        assert airgap_state["onlineOptIn"] is False, f"Expected online opt-in False: {airgap_state}"
        assert airgap_state["basemapMode"] == "offline", f"Expected offline basemap: {airgap_state}"

        # 2. Launch screen contains ZERO forbidden internal protocol jargon
        visible_launch_text = page.evaluate("() => document.body.innerText || ''")
        for jargon in FORBIDDEN_LAUNCH_JARGON:
            assert jargon not in visible_launch_text, (
                f"Forbidden protocol jargon {jargon!r} visible on launch screen at {vp_name}"
            )

        # 3. Cold-launch overflow check
        overflow = _measure_overflow(page)
        assert overflow["docScrollWidth"] <= overflow["docClientWidth"], (
            f"Cold launch horizontal overflow at {vp_name}: {overflow}"
        )

        # 4. Offline gazetteer search ('Yosemite' & 'Zion') — zero external requests
        for query, expected_hit in (("Yosemite", "Yosemite National Park"), ("Zion", "Zion National Park")):
            page.fill("#gazetteer-query", query)
            page.wait_for_timeout(200)
            results_text = page.locator("#gazetteer-results").inner_text()
            assert expected_hit in results_text, (
                f"Offline gazetteer search for {query!r} missing {expected_hit!r}: got {results_text!r}"
            )
        page.fill("#gazetteer-query", "")
        page.wait_for_timeout(100)

        # 5. Gloved mode >= 56px touch targets on primary map rail & bottom dock tabs
        page.evaluate("() => window.__nosignalCompanion.setGlovedMode(true)")
        page.wait_for_timeout(150)

        gloved_metrics = page.evaluate(
            """() => {
                const railIds = [
                    'btn-locate-me',
                    'btn-map-layers',
                    'btn-globe',
                    'btn-oled-toggle',
                    'btn-track-toggle',
                ];
                const dockIds = ['tab-maps', 'tab-share', 'tab-team', 'tab-more'];
                const measure = (id) => {
                    const el = document.getElementById(id);
                    if (!el) return null;
                    const r = el.getBoundingClientRect();
                    return {
                        id,
                        width: Math.round(r.width),
                        height: Math.round(r.height),
                        clippedX: el.scrollWidth > el.clientWidth + 2,
                    };
                };
                return {
                    glovedClass: document.body.classList.contains('mode-gloved'),
                    rail: railIds.map(measure),
                    dock: dockIds.map(measure),
                };
            }"""
        )
        assert gloved_metrics["glovedClass"] is True
        for btn in gloved_metrics["rail"]:
            assert btn is not None, "Missing primary map rail button"
            assert btn["width"] >= 56 and btn["height"] >= 56, (
                f"Gloved rail button {btn['id']} smaller than 56px at {vp_name}: {btn}"
            )
        for tab in gloved_metrics["dock"]:
            assert tab is not None, "Missing primary dock tab"
            assert tab["height"] >= 56, (
                f"Gloved dock tab {tab['id']} height < 56px at {vp_name}: {tab}"
            )
            assert tab["clippedX"] is False, (
                f"Gloved dock tab {tab['id']} label clipped horizontally at {vp_name}: {tab}"
            )

        # 6. All 5 activity profiles switch cleanly with zero horizontal overflow
        for profile_id in ACTIVITY_PROFILES:
            page.evaluate("(pid) => window.__nosignalCompanion.applyProfile(pid, false)", profile_id)
            page.wait_for_timeout(120)
            p_overflow = _measure_overflow(page)
            assert p_overflow["docScrollWidth"] <= p_overflow["docClientWidth"], (
                f"Horizontal overflow in profile {profile_id!r} at {vp_name}: {p_overflow}"
            )

        # 7. All 4 bottom tabs open cleanly with zero horizontal overflow + Android SAF & opt-in UI present
        for tab in BOTTOM_TABS:
            page.click(f"#tab-{tab}")
            page.wait_for_timeout(150)
            t_overflow = _measure_overflow(page)
            assert t_overflow["docScrollWidth"] <= t_overflow["docClientWidth"], (
                f"Horizontal overflow in {tab!r} tab at {vp_name}: {t_overflow}"
            )
            if tab == "maps":
                assert page.locator("#btn-add-saf-folder").is_visible(), "Missing Android SAF folder button in Maps tab"
            if tab == "more":
                assert page.locator("#chk-allow-online-mode").is_checked() is False, (
                    "Allow Online Features toggle must default to unchecked (strict air-gap)"
                )
        page.click("#btn-sheet-close")
        page.wait_for_timeout(120)

        # 8. Red-Light OLED Night Ops mode toggles cleanly & stays overflow-free
        page.click("#btn-oled-toggle")
        page.wait_for_timeout(150)
        assert page.evaluate("() => document.body.classList.contains('theme-oled')") is True
        oled_overflow = _measure_overflow(page)
        assert oled_overflow["docScrollWidth"] <= oled_overflow["docClientWidth"], (
            f"Horizontal overflow in OLED Night Ops mode at {vp_name}: {oled_overflow}"
        )
        page.click("#btn-oled-toggle")
        page.wait_for_timeout(100)

        # 9. Online Streets button stays strictly blocked in air-gap mode until explicit opt-in
        page.click("#btn-map-layers")
        page.wait_for_selector("#layers-panel:not([hidden])", timeout=5_000)
        page.click("#btn-layers-basemap-online")
        page.wait_for_timeout(200)
        assert page.evaluate("() => window.__nosignalCompanion.picker.getBasemapMode()") == "offline"
        page.click("#btn-layers-close")

        # 10. P1-4: Sonim XP10 hardware side key F1 (131) toggles OLED Night Ops cleanly
        page.evaluate("() => window.dispatchEvent(new CustomEvent('nosignalHardwareKey', { detail: { key: 'side_key_131' } }))")
        page.wait_for_timeout(120)
        assert page.evaluate("() => document.body.classList.contains('theme-oled')") is True
        page.evaluate("() => window.dispatchEvent(new CustomEvent('nosignalHardwareKey', { detail: { key: 'side_key_131' } }))")
        page.wait_for_timeout(120)
        assert page.evaluate("() => document.body.classList.contains('theme-oled')") is False

        # 11. P1-1: Mounting StreetZIM, RF Clutter & Swappable UI .zim packs wires toggles + Open UI button
        page.evaluate(
            """(baseUrl) => {
                window.__nosignalCompanion.mountArchive(baseUrl, {
                    archiveId: 'streetzim_us-ut-zion',
                    filename: 'streetzim_us-ut-zion.zim',
                    title: 'Zion StreetZIM',
                    region: 'us-ut-zion',
                    sizeBytes: 12000000,
                    hasSpatialIndex: true,
                    tiers: ['streets'],
                    layerKind: 'streets',
                });
                window.__nosignalCompanion.mountArchive(baseUrl, {
                    archiveId: 'nosignal_landcover_us-ut',
                    filename: 'nosignal_landcover_us-ut.zim',
                    title: 'Utah RF Clutter',
                    region: 'us-ut',
                    sizeBytes: 8000000,
                    hasSpatialIndex: false,
                    tiers: ['rf-clutter'],
                    layerKind: 'rf_clutter',
                });
                window.__nosignalCompanion.mountArchive(baseUrl, {
                    archiveId: 'nosignal_ui_topo',
                    filename: 'nosignal_ui_topo.zim',
                    title: 'Topo Field UI',
                    region: 'global',
                    sizeBytes: 1500000,
                    hasSpatialIndex: false,
                    tiers: [],
                    isUiPack: true,
                });
            }""",
            base_url,
        )
        page.wait_for_timeout(200)
        page.click("#btn-map-layers")
        page.wait_for_selector("#layers-panel:not([hidden])", timeout=5_000)
        assert page.locator("#streets-overlay-row").is_visible(), "StreetZIM toggle row missing when streets archive mounted"
        assert page.locator("#rf-clutter-overlay-row").is_visible(), "RF Clutter toggle row missing when rf-clutter archive mounted"
        page.click("#btn-layers-close")

        page.click("#tab-maps")
        page.wait_for_timeout(150)
        assert page.locator("#ui-packs-wrap").is_visible(), "Swappable UI Packs section missing when UI ZIM mounted"
        assert "Open UI" in page.locator("#ui-packs-list").inner_text()
        page.click("#btn-sheet-close")

        # 12. P1-4: Deep link routing opens Share sheet & populates link input
        page.evaluate(
            """() => window.dispatchEvent(new CustomEvent('nosignalDeepLink', { detail: { uri: 'nosignalmaps://m?v=1&d=eJwDAAAAAAE' } }))"""
        )
        page.wait_for_timeout(150)
        assert page.locator("#drop-qr-input").input_value().startswith("nosignalmaps://m?v=1")
        page.click("#btn-sheet-close")

        assert external_requests == [], f"External network requests detected at {vp_name}: {external_requests}"
        assert page_errors == [], f"Uncaught JS page errors at {vp_name}: {page_errors}"
    finally:
        ctx.close()
        server.shutdown()
