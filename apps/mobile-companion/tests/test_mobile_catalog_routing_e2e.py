"""
Playwright E2E regression test for Mobile Companion Bug A + Bug B:
  - Bug A: Layer Store selection of Routing + Addresses + Streets (R2 `project: "streets"`)
    surfaces and auto-checks all matching state packs + CONUS `us_highways` in Confirm Download.
  - Bug B: Server Catalog (`#maps-catalog-list`) against a 655-pack R2 `catalog.json` fixture
    replaces silent `.slice(0, 30)` cutoff with search + category filter chips + pagination so
    all 52 `nosignal_routing_*` packs and all 650 map packs are immediately findable.
"""

from __future__ import annotations

import functools
import http.server
import json
import socketserver
import threading
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

APP_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = APP_ROOT / "dist"

US_STATES = [
    "ak", "al", "ar", "az", "ca", "co", "ct", "dc", "de", "fl",
    "ga", "hi", "ia", "id", "il", "in", "ks", "ky", "la", "ma",
    "md", "me", "mi", "mn", "mo", "ms", "mt", "nc", "nd", "ne",
    "nh", "nj", "nm", "nv", "ny", "oh", "ok", "or", "pa", "ri",
    "sc", "sd", "tn", "tx", "ut", "va", "vt", "wa", "wi", "wv", "wy",
]
UT_BOUNDS = [-114.053, 36.9979, -109.0411, 42.0016]
ZION_BBOX = [-113.22, 37.14, -112.82, 37.50]


def _state_bounds(st: str, idx: int) -> list[float]:
    if st == "ut":
        return list(UT_BOUNDS)
    lon = -104.0 + (idx % 10) * 3.5
    lat = 25.0 + (idx // 10) * 3.5
    return [lon, lat, lon + 3.0, lat + 3.0]


def build_655_pack_r2_catalog() -> dict:
    packs: list[dict] = []

    def add(p: dict) -> None:
        packs.append({"url": f"/downloads/{p['filename']}", **p})

    add({
        "filename": "openmapzim_world_base.zim",
        "title": "Global World Base Map",
        "region": "world",
        "project": "basemap",
        "layer_kind": "basemap",
        "bounds": [-180.0, -85.0511, 180.0, 85.0511],
        "size_bytes": 12_500_000,
        "sliceable": True,
    })

    regions56 = [f"us_{s}" for s in US_STATES] + ["ca_ab", "ca_bc", "ca_on", "ca_qc", "ca_mb"]
    for idx, reg in enumerate(regions56):
        st = reg[3:] if reg.startswith("us_") else ""
        b = _state_bounds(st, idx) if st else [-120.0 + idx * 0.2, 49.0, -110.0 + idx * 0.2, 58.0]
        add({"filename": f"terrazim_{reg}.zim", "title": f"3D Terrain {reg.upper()}", "region": reg, "project": "terrain", "layer_kind": "terrazim", "bounds": b, "size_bytes": 620_000_000, "sliceable": True})
        add({"filename": f"nosignal_imagery_{reg}_z13_2026-12.zim", "title": f"Imagery {reg.upper()}", "region": reg, "project": "imagery", "layer_kind": "imagery", "bounds": b, "size_bytes": 910_000_000, "sliceable": True})
        add({"filename": f"nosignal_landcover_{reg}.zim", "title": f"Land Cover {reg.upper()}", "region": reg, "project": "landcover", "layer_kind": "rf_clutter", "bounds": b, "size_bytes": 28_000_000, "sliceable": True})
        add({"filename": f"nosignal_pois_core_{reg}_2026-12.zim", "title": f"Core POIs {reg.upper()}", "region": reg, "project": "pois", "layer_kind": "pois", "bounds": b, "size_bytes": 14_000_000, "sliceable": True})
        add({"filename": f"nosignal_pois_osm_{reg}_2026-12.zim", "title": f"OSM POIs {reg.upper()}", "region": reg, "project": "pois", "layer_kind": "pois", "bounds": b, "size_bytes": 11_000_000, "sliceable": True})
        add({"filename": f"nosignal_trails_osm_{reg}_2026-12.zim", "title": f"OSM Trails {reg.upper()}", "region": reg, "project": "trails", "layer_kind": "trails", "bounds": b, "size_bytes": 34_000_000, "sliceable": True})
        if idx < 49:
            add({"filename": f"nosignal_trails_fed_{reg}_2026-12.zim", "title": f"Federal Trails {reg.upper()}", "region": reg, "project": "trails", "layer_kind": "trails", "bounds": b, "size_bytes": 29_000_000, "sliceable": True})

    for idx, st in enumerate(US_STATES):
        b = _state_bounds(st, idx)
        add({"filename": f"nosignal_streets_us_{st}_2026-12.zim", "title": f"US {st.upper()} Streets & Waterways", "region": f"us_{st}", "project": "streets", "layer_kind": "streets", "bounds": b, "size_bytes": 148_000_000, "sliceable": True})
        add({"filename": f"nosignal_routing_us_{st}_2026-12.zim", "title": f"US {st.upper()} Offline Road Routing", "region": f"us_{st}", "project": "routing", "layer_kind": "routing", "has_routing": True, "routing_modes": ["drive", "walk", "bike"], "bounds": b, "size_bytes": 80_944_050, "sliceable": False})
        add({"filename": f"nosignal_addresses_us_{st}_2026-12.zim", "title": f"US {st.upper()} Street Addresses", "region": f"us_{st}", "project": "addresses", "layer_kind": "addresses", "bounds": b, "size_bytes": 12_400_000, "sliceable": False})

    add({
        "filename": "nosignal_routing_us_highways_2026-12.zim",
        "title": "US Highways Arterial Routing Backbone",
        "region": "us_highways",
        "project": "routing",
        "layer_kind": "routing",
        "has_routing": True,
        "routing_modes": ["drive", "walk", "bike"],
        "bounds": [-161.840931, 19.058111, -67.074243, 70.206516],
        "size_bytes": 132_209_135,
        "sliceable": False,
    })

    for idx in range(49):
        st = US_STATES[idx]
        add({"filename": f"nosignal_lands_us_{st}.zim", "title": f"Public Lands {st.upper()}", "region": f"us_{st}", "project": "lands", "layer_kind": "boundaries", "bounds": _state_bounds(st, idx), "size_bytes": 18_000_000, "sliceable": True})

    for i in range(27):
        is_zion = i == 0
        add({
            "filename": "nosignal_terrain_uhd_ut_zion_bryce.zim" if is_zion else f"nosignal_terrain_uhd_park_{i}.zim",
            "title": "UHD 1m: Zion & Bryce" if is_zion else f"UHD 1m Park {i}",
            "region": "ut_zion_bryce" if is_zion else f"park_{i}",
            "project": "terrain-uhd",
            "layer_kind": "terrain-uhd",
            "bounds": ZION_BBOX if is_zion else [-122.0 + i * 0.5, 36.0, -121.0 + i * 0.5, 37.0],
            "size_bytes": 420_000_000,
            "sliceable": True,
        })

    for i in range(18):
        add({"filename": f"marinezim_region_{i}.zim", "title": f"MarineZIM Region {i}", "region": f"marine_{i}", "project": "marine" if i == 0 else "marinezim", "layer_kind": "marinezim", "bounds": [-90.0 + i, 20.0, -88.0 + i, 22.0], "size_bytes": 160_000_000, "sliceable": False})

    for i in range(10):
        add({"filename": f"marinezim_s102_uhd_reg_{i}.zim", "title": f"Marine S-102 UHD {i}", "region": f"s102_{i}", "project": "marine-uhd", "layer_kind": "marine-s102-uhd", "bounds": [-90.0 + i, 20.0, -89.0 + i, 21.0], "size_bytes": 310_000_000, "sliceable": True})

    for i in range(5):
        add({"filename": f"field-manual-vault_{i}.zim", "title": f"Field Manual {i}", "region": "global", "project": "knowledge", "layer_kind": "terrazim", "size_bytes": 250_000_000, "sliceable": False})

    add({"filename": "ham_callsigns_na.zim", "title": "HAM Callsigns NA", "region": "na", "project": "ham", "layer_kind": "ham", "size_bytes": 18_000_000, "sliceable": False})
    add({"filename": "ham_live_na.zim", "title": "HAM Live Repeaters NA", "region": "na", "project": "ham", "layer_kind": "ham", "bounds": [-179.4, 14.0, -50.4, 74.7], "size_bytes": 9_000_000, "sliceable": True})
    add({"filename": "ham_static_na.zim", "title": "HAM Static Repeaters NA", "region": "na", "project": "ham", "layer_kind": "ham", "bounds": [-168.7, 14.0, -53.1, 69.8], "size_bytes": 7_500_000, "sliceable": True})
    add({"filename": "nosignal_ui_drive.zim", "title": "Drive UI Pack", "region": "ui", "project": "viewer", "layer_kind": "viewer", "size_bytes": 362_245, "sliceable": False})
    add({"filename": "nosignal_ui_topo.zim", "title": "Topo 2D UI Pack", "region": "ui", "project": "viewer", "layer_kind": "viewer", "size_bytes": 387_000, "sliceable": False})
    add({"filename": "openmapzim_viewer.zim", "title": "Core Field Viewer", "region": "ui", "project": "viewer", "layer_kind": "viewer", "size_bytes": 416_662, "sliceable": False})

    assert len(packs) == 655
    return {"schema": "nosignal.catalog.v1", "packs": packs}


@pytest.fixture(scope="module")
def mobile_catalog_server():
    if not (DIST_DIR / "index.html").exists():
        pytest.skip("apps/mobile-companion/dist not built — run `npm run build` first")

    catalog_bytes = json.dumps(build_655_pack_r2_catalog()).encode("utf-8")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path.split("?", 1)[0] == "/api/catalog.json":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(catalog_bytes)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(catalog_bytes)
                return
            super().do_GET()

        def log_message(self, format, *args):  # noqa: A002
            pass

    handler = functools.partial(Handler, directory=str(DIST_DIR))

    class ReuseServer(socketserver.TCPServer):
        allow_reuse_address = True

    srv = ReuseServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()
    srv.server_close()


def test_mobile_catalog_routing_browse_and_layer_store_checkout_e2e(mobile_catalog_server: str):
    base_url = mobile_catalog_server
    page_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 430, "height": 932})
        page = context.new_page()
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        page.goto(base_url, wait_until="domcontentloaded", timeout=20_000)
        page.wait_for_selector("#tab-maps", timeout=15_000)

        # Open Offline Maps tab
        page.click("#tab-maps")
        page.wait_for_selector("#sheet-maps:not([hidden])", timeout=10_000)

        # Point Map Server URL to our live 655-pack R2 fixture server and click Browse
        page.fill("#maps-server-url", base_url)
        page.click("#btn-maps-load-catalog")
        page.wait_for_selector("#maps-catalog-controls:not([hidden])", timeout=10_000)

        # --- Bug B verification: filter chips, search, pagination (NO silent .slice(0, 30)!) ---
        routing_chip = page.locator('#maps-catalog-filters button[data-catalog-cat="routing"]')
        streets_chip = page.locator('#maps-catalog-filters button[data-catalog-cat="streetzim"]')
        addr_chip = page.locator('#maps-catalog-filters button[data-catalog-cat="addresses"]')
        assert "(52)" in routing_chip.inner_text()
        assert "(51)" in streets_chip.inner_text()
        assert "(51)" in addr_chip.inner_text()

        # Click Routing chip -> all 52 routing packs render (NOT truncated at 30!)
        routing_chip.click()
        routing_items = page.locator('#maps-catalog-list li[data-catalog-project="routing"]')
        assert routing_items.count() == 52, f"Expected all 52 routing packs, got {routing_items.count()}"
        assert page.locator('#maps-catalog-list li[data-catalog-file="nosignal_routing_us_ut_2026-12.zim"]').count() == 1
        assert page.locator('#maps-catalog-list li[data-catalog-file="nosignal_routing_us_highways_2026-12.zim"]').count() == 1

        # Search within Routing for "highways"
        page.fill("#maps-catalog-search", "highways")
        assert page.locator('#maps-catalog-list li[data-catalog-file="nosignal_routing_us_highways_2026-12.zim"]').count() == 1
        assert page.locator("#maps-catalog-list li").count() == 1

        # Clear search, switch back to All, click Show all -> all 650 map packs render!
        page.fill("#maps-catalog-search", "")
        page.click('#maps-catalog-filters button[data-catalog-cat="all"]')
        assert page.locator("#btn-catalog-show-all").is_visible()
        page.click("#btn-catalog-show-all")
        assert page.locator("#maps-catalog-list li").count() == 650

        # --- Bug A verification: REAL Layer Store UI flow -> Routing + Addresses + Streets -> Confirm Download ---
        # Switch area scope to PACE (Zion) so capacity guardrail allows immediate checkout
        page.click('button[data-ls-scope="pace"]')
        page.click("#btn-open-layer-store")
        page.wait_for_selector("#ls-store-search", timeout=10_000)

        for layer_id in ("routing", "addresses", "streetzim"):
            page.fill("#ls-store-search", layer_id)
            btn = page.locator(f'button[data-ls-toggle-layer="{layer_id}"]').first
            btn.wait_for(state="visible", timeout=5_000)
            if "added" not in (btn.get_attribute("class") or ""):
                btn.click()

        # Open Cart & click primary Download button (triggers onStartDownload -> Confirm Download!)
        page.locator('#ns-layer-store-modals [data-ls-action="open-cart"]').first.click()
        page.wait_for_selector("#btn-checkout-start:not([disabled])", timeout=10_000)
        page.click("#btn-checkout-start")
        page.wait_for_selector("#maps-download-confirm:not([hidden])", timeout=10_000)

        checked_values = page.eval_on_selector_all(
            '#maps-confirm-list input[type="checkbox"]:checked',
            "els => els.map(e => e.value)",
        )
        assert "nosignal_routing_us_ut_2026-12.zim" in checked_values, f"Missing UT routing in {checked_values}"
        assert "nosignal_routing_us_highways_2026-12.zim" in checked_values, f"Missing us_highways in {checked_values}"
        assert "nosignal_addresses_us_ut_2026-12.zim" in checked_values, f"Missing UT addresses in {checked_values}"
        assert "nosignal_streets_us_ut_2026-12.zim" in checked_values, f"Missing UT streets (normalized from R2 'streets') in {checked_values}"

        assert not page_errors, f"Unexpected uncaught page errors: {page_errors}"
        browser.close()
