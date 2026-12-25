"""Playwright E2E validation for OSM Streets, Waterways & 3D Buildings UI polish & overlays.

Verifies:
1. Layer Store search matches "OSM Streets, Waterways & 3D Buildings" for
   queries: "water", "river", "creek", "waterways", "osm", "streets".
2. Unmounted Map Layers keeps #streets-overlay-row visible with disabled switch and
   "Get in Layer Store" CTA (#btn-streets-get-pack) opening Layer Store filtered to OSM Streets.
3. Mounted StreetZIM archive serving valid MVT .pbf vector tiles (water, waterway,
   transportation) renders all 7 StreetZIM layers (incl. waterway-casing) strictly ABOVE
   Satellite imagery with 3D Topo ON, toggles cleanly via #vis-streets, and produces
   zero console/page/CSP/404 errors.
"""

from __future__ import annotations

import gzip
import http.server
import json
import mimetypes
import os
import re
import socketserver
import threading
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

from terrazim.mission.server import _read_zim_entry_bytes

REPO_ROOT = Path(__file__).resolve().parents[2]
MOBILE_DIST_DIR = REPO_ROOT / "apps" / "mobile-companion" / "dist"
PBF_TILE_RE = re.compile(r"^tiles/(?:streets/)?(\d+)/(\d+)/(\d+)\.pbf$", re.IGNORECASE)


def _varint(val: int) -> bytes:
    out = bytearray()
    v = val & 0xFFFFFFFFFFFFFFFF
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_bytes(field_no: int, data: bytes) -> bytes:
    return _varint((field_no << 3) | 2) + _varint(len(data)) + data


def _pb_varint(field_no: int, val: int) -> bytes:
    return _varint((field_no << 3) | 0) + _varint(val)


def _zigzag(n: int) -> int:
    return (n << 1) ^ (n >> 31)


def _build_mvt_layer(name: str, geom_type: int, commands: list[int]) -> bytes:
    # MVT v2 Layer: version=2 (field 15), name (1), features (2), extent=4096 (5)
    geom_packed = b"".join(_varint(c) for c in commands)
    feature = _pb_varint(3, geom_type) + _pb_bytes(4, geom_packed)
    return (
        _pb_varint(15, 2)
        + _pb_bytes(1, name.encode("utf-8"))
        + _pb_bytes(2, feature)
        + _pb_varint(5, 4096)
    )


def _make_sample_streetzim_pbf_gz() -> bytes:
    """Build a valid gzipped Mapbox Vector Tile (.pbf) with water, waterway & transportation."""
    # Polygon (geom_type=3): MoveTo(500,500), LineTo(500,0), LineTo(0,500), LineTo(-500,0), ClosePath
    water_cmds = [
        (1 << 3) | 1, _zigzag(500), _zigzag(500),
        (3 << 3) | 2, _zigzag(500), _zigzag(0), _zigzag(0), _zigzag(500), _zigzag(-500), _zigzag(0),
        (1 << 3) | 7,
    ]
    # LineString (geom_type=2): MoveTo(200,200), LineTo(3000,3000)
    line_cmds = [
        (1 << 3) | 1, _zigzag(200), _zigzag(200),
        (1 << 3) | 2, _zigzag(3000), _zigzag(3000),
    ]
    road_cmds = [
        (1 << 3) | 1, _zigzag(3800), _zigzag(400),
        (1 << 3) | 2, _zigzag(-3200), _zigzag(3200),
    ]
    raw_tile = (
        _pb_bytes(3, _build_mvt_layer("water", 3, water_cmds))
        + _pb_bytes(3, _build_mvt_layer("waterway", 2, line_cmds))
        + _pb_bytes(3, _build_mvt_layer("transportation", 2, road_cmds))
    )
    return gzip.compress(raw_tile)


# Tiny valid 1x1 dark-green PNG fallback when CUJ_ZIM_DIR is not set in CI
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\x900P\x01"
    b"\x00\x00\xd0\x00m\x98|\xcea\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _discover_zim_dir() -> Path | None:
    env_dir = os.environ.get("CUJ_ZIM_DIR", "").strip()
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir)
    fallback = REPO_ROOT / "dist"
    if fallback.is_dir() and any(fallback.glob("*.zim")):
        return fallback
    return None


class _StreetsLoopbackServer:
    """Serves mobile-companion/dist + optional real Zion ZIMs + synthetic StreetZIM MVT .pbf tiles."""

    def __init__(self, dist_dir: Path, zim_dir: Path | None) -> None:
        self.dist_dir = dist_dir.resolve()
        self.zim_dir = zim_dir.resolve() if zim_dir else None
        self.sample_pbf_gz = _make_sample_streetzim_pbf_gz()
        self.real_zims: dict[str, Path] = {}
        self.served_pbf_count = 0
        self.served_pbf_by_archive: dict[str, int] = {}
        self.pbf_404_count = 0
        self.catalog_packs: list[dict[str, Any]] = []
        if self.zim_dir is not None:
            for name in ("terrazim_us-ut-zion.zim", "terrazim_imagery_us-ut-zion.zim", "openmapzim_world_base.zim"):
                cand = self.zim_dir / name
                if cand.is_file():
                    self.real_zims[cand.stem] = cand
        self._httpd: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_cors(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(204)
                self._send_cors()
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                path = urlparse(self.path).path
                if path == "/api/catalog.json":
                    body = json.dumps({"schema": "terrazim.catalog.v1", "packs": parent.catalog_packs}).encode("utf-8")
                    self.send_response(200)
                    self._send_cors()
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path == "/catalog/v2/entries":
                    body = b'<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'
                    self.send_response(200)
                    self._send_cors()
                    self.send_header("Content-Type", "application/atom+xml; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path.startswith("/content/"):
                    rest = path.removeprefix("/content/")
                    parts = rest.split("/", 1)
                    aid = unquote(parts[0])
                    rel = unquote(parts[1]) if len(parts) > 1 else ""

                    if aid in (
                        "streetzim_us_ut_zion",
                        "nosignal_streets_us_ut_2026-12",
                        "nosignal_streets_us_nv_2026-12",
                    ):
                        if PBF_TILE_RE.match(rel):
                            parent.served_pbf_count += 1
                            parent.served_pbf_by_archive[aid] = parent.served_pbf_by_archive.get(aid, 0) + 1
                            data = parent.sample_pbf_gz
                            self.send_response(200)
                            self._send_cors()
                            self.send_header("Content-Type", "application/x-protobuf")
                            self.send_header("Content-Encoding", "gzip")
                            self.send_header("Cache-Control", "no-store")
                            self.send_header("Content-Length", str(len(data)))
                            self.end_headers()
                            self.wfile.write(data)
                            return
                        parent.pbf_404_count += 1
                        self.send_error(404)
                        return

                    if aid == "synthetic_imagery_zion":
                        self.send_response(200)
                        self._send_cors()
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(_TINY_PNG)))
                        self.end_headers()
                        self.wfile.write(_TINY_PNG)
                        return

                    zpath = parent.real_zims.get(aid)
                    if zpath is not None:
                        entry = _read_zim_entry_bytes(zpath, rel)
                        if entry is not None:
                            ctype, data = entry
                            self.send_response(200)
                            self._send_cors()
                            self.send_header("Content-Type", ctype)
                            self.send_header("Cache-Control", "no-store")
                            self.send_header("Content-Length", str(len(data)))
                            self.end_headers()
                            self.wfile.write(data)
                            return
                    self.send_error(404)
                    return

                rel = unquote(path.lstrip("/")) or "index.html"
                target = (parent.dist_dir / rel).resolve()
                if not (target == parent.dist_dir or parent.dist_dir in target.parents):
                    self.send_error(403)
                    return
                if target.is_dir():
                    target = target / "index.html"
                if not target.is_file():
                    self.send_error(404)
                    return
                data = target.read_bytes()
                ctype, _ = mimetypes.guess_type(str(target))
                if target.suffix == ".js":
                    ctype = "application/javascript; charset=utf-8"
                elif target.suffix == ".css":
                    ctype = "text/css; charset=utf-8"
                elif target.suffix == ".html":
                    ctype = "text/html; charset=utf-8"
                elif target.suffix == ".json":
                    ctype = "application/json; charset=utf-8"
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class _ReusableTCPServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        self._httpd = _ReusableTCPServer(("127.0.0.1", 0), _Handler)
        port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{port}"

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def test_mobile_streets_waterways_discovery_cta_and_3d_satellite_overlay() -> None:
    if not (MOBILE_DIST_DIR / "index.html").is_file():
        pytest.skip("apps/mobile-companion/dist/index.html not built; run `npm run build` in apps/mobile-companion")

    srv = _StreetsLoopbackServer(MOBILE_DIST_DIR, _discover_zim_dir())
    base_url = srv.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 390, "height": 844})
            page = ctx.new_page()
            ext_reqs: list[str] = []
            page_errs: list[str] = []
            console_errs: list[str] = []
            csp_violations: list[str] = []

            def _route(route):
                u = route.request.url
                if u.startswith(base_url) or u.startswith("data:") or u.startswith("blob:"):
                    route.continue_()
                else:
                    ext_reqs.append(u)
                    route.abort()

            page.route("**/*", _route)
            page.on("pageerror", lambda e: page_errs.append(str(e)))
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)

            page.goto(f"{base_url}/", wait_until="networkidle")
            page.wait_for_function(
                "() => Boolean(window.__nosignalCompanion && window.__nosignalCompanion.getMap())",
                timeout=10000,
            )
            page.evaluate(
                """() => {
                    window.__cspList = [];
                    document.addEventListener('securitypolicyviolation', (e) => {
                        window.__cspList.push(`${e.violatedDirective}:${e.blockedURI}`);
                    });
                }"""
            )

            # 1. Layer Store Discovery: search queries "water", "river", "creek", "waterways", "osm", "streets"
            page.click("#tab-maps")
            page.wait_for_selector("#sheet-maps:not([hidden])", timeout=3000)
            page.evaluate("() => window.__nosignalCompanion.layerStore.openStoreModal()")
            page.wait_for_selector("#ls-store-search", timeout=4000)

            for query in ("water", "river", "creek", "waterways", "osm", "streets"):
                page.fill("#ls-store-search", query)
                page.wait_for_timeout(120)
                modal_text = page.locator("#ns-layer-store-modal").inner_text()
                assert "OSM Streets, Waterways & 3D Buildings" in modal_text, (
                    f"Expected 'OSM Streets, Waterways & 3D Buildings' to match search '{query}'"
                )
                assert page.locator('#ns-layer-store-modal [data-layer-card="streetzim"]').is_visible()

            page.evaluate("() => window.__nosignalCompanion.layerStore.closeAllModals()")
            page.evaluate("() => window.__nosignalCompanion.openSheet(null)")
            page.wait_for_timeout(150)

            # 2. Unmounted Map Layers row stays visible with disabled switch + "Get in Layer Store" CTA
            page.click("#btn-map-layers")
            page.wait_for_selector("#layers-panel:not([hidden])", timeout=3000)
            assert page.locator("#streets-overlay-row").is_visible(), (
                "#streets-overlay-row must stay visible even when no StreetZIM pack is mounted"
            )
            assert page.locator("#vis-streets").is_disabled(), (
                "#vis-streets must be disabled when no StreetZIM pack is mounted"
            )
            assert page.locator("#btn-streets-get-pack").is_visible(), (
                "#btn-streets-get-pack ('Get in Layer Store') must be visible when unmounted"
            )

            # Clicking "Get in Layer Store" closes Map Layers and opens Layer Store filtered to OSM Streets
            page.click("#btn-streets-get-pack")
            page.wait_for_selector("#ls-store-search", timeout=4000)
            assert page.locator("#layers-panel").is_hidden()
            assert page.input_value("#ls-store-search") == "OSM Streets"
            assert "OSM Streets, Waterways & 3D Buildings" in page.locator("#ns-layer-store-modal").inner_text()
            assert page.locator('#ns-layer-store-modal [data-layer-card="streetzim"]').is_visible()

            page.evaluate("() => window.__nosignalCompanion.layerStore.closeAllModals()")
            page.evaluate("() => window.__nosignalCompanion.openSheet(null)")
            page.wait_for_timeout(150)

            # 3. Mount Zion Terrain + Satellite Imagery + StreetZIM (.pbf MVT) & verify 3D Satellite stacking
            archives_to_mount: list[dict[str, Any]] = []
            if "terrazim_us-ut-zion" in srv.real_zims:
                archives_to_mount.append(
                    {
                        "archiveId": "terrazim_us-ut-zion",
                        "filename": "terrazim_us-ut-zion.zim",
                        "title": "Zion National Park 1m LiDAR",
                        "sizeBytes": srv.real_zims["terrazim_us-ut-zion"].stat().st_size,
                        "tileCount": 500,
                        "bounds": [-113.02, 37.18, -112.88, 37.31],
                        "tiers": ["terrain-base", "terrain-lidar"],
                        "tierZooms": {"terrain-base": [8, 13], "terrain-lidar": [14, 15]},
                        "layerKind": "terrazim",
                    }
                )
            if "terrazim_imagery_us-ut-zion" in srv.real_zims:
                img_id = "terrazim_imagery_us-ut-zion"
                archives_to_mount.append(
                    {
                        "archiveId": img_id,
                        "filename": "terrazim_imagery_us-ut-zion.zim",
                        "title": "Zion Satellite Imagery",
                        "sizeBytes": srv.real_zims[img_id].stat().st_size,
                        "tileCount": 200,
                        "bounds": [-113.02, 37.18, -112.88, 37.31],
                        "tiers": ["imagery"],
                        "tierZooms": {"imagery": [8, 15]},
                        "layerKind": "imagery",
                    }
                )
            else:
                img_id = "synthetic_imagery_zion"
                archives_to_mount.append(
                    {
                        "archiveId": img_id,
                        "filename": "terrazim_imagery_us-ut-zion.zim",
                        "title": "Zion Satellite Imagery",
                        "sizeBytes": 1024,
                        "tileCount": 16,
                        "bounds": [-113.02, 37.18, -112.88, 37.31],
                        "tiers": ["imagery"],
                        "tierZooms": {"imagery": [8, 15]},
                        "layerKind": "imagery",
                    }
                )

            street_id = "streetzim_us_ut_zion"
            archives_to_mount.append(
                {
                    "archiveId": street_id,
                    "filename": "streetzim_us_ut_zion.zim",
                    "title": "Utah OSM Streets & Waterways",
                    "sizeBytes": 4096,
                    "tileCount": 64,
                    "bounds": [-113.05, 37.15, -112.85, 37.35],
                    "tiers": ["streets"],
                    "tierZooms": {"streets": [8, 14]},
                    "layerKind": "streets",
                }
            )

            page.evaluate(
                """([base, archs]) => {
                    const api = window.__nosignalCompanion;
                    for (const a of archs) {
                        api.mountArchive(base, a);
                    }
                    api.picker.setLayerVisibility({ landSurface: 'satellite', terrain: true, streets: true });
                    api.setTerrain3d(true);
                    api.getMap().jumpTo({ center: [-112.95, 37.265], zoom: 13.0, pitch: 55 });
                }""",
                [base_url, archives_to_mount],
            )
            page.wait_for_timeout(1200)

            # Verify Map Layers UI now enables #vis-streets and hides #btn-streets-get-pack
            page.click("#btn-map-layers")
            page.wait_for_selector("#layers-panel:not([hidden])", timeout=3000)
            assert page.locator("#streets-overlay-row").is_visible()
            assert not page.locator("#vis-streets").is_disabled()
            assert page.locator("#vis-streets").is_checked()
            assert page.locator("#btn-streets-get-pack").is_hidden()

            # Verify ALL 7 StreetZIM layers exist, are visible, and sit strictly ABOVE Satellite imagery!
            street_suffixes = [
                "water",
                "waterway-casing",
                "waterway",
                "roads-casing",
                "roads",
                "road-labels",
                "place-labels",
            ]
            layer_check = page.evaluate(
                """([imgId, stId, suffixes]) => {
                    const m = window.__nosignalCompanion.getMap();
                    const ids = (m.getStyle()?.layers || []).map((l) => l.id);
                    const imgLayerId = `zim-${imgId}-imagery-layer`;
                    const imgIdx = ids.indexOf(imgLayerId);
                    const imgVis = imgIdx >= 0 ? m.getLayoutProperty(imgLayerId, 'visibility') : null;
                    const streets = {};
                    for (const s of suffixes) {
                        const lid = `zim-${stId}-streets-${s}`;
                        const idx = ids.indexOf(lid);
                        streets[s] = {
                            idx,
                            vis: idx >= 0 ? (m.getLayoutProperty(lid, 'visibility') || 'visible') : null,
                        };
                    }
                    const waterOpacity = m.getPaintProperty(`zim-${stId}-streets-water`, 'fill-opacity');
                    const waterwayOpacity = m.getPaintProperty(`zim-${stId}-streets-waterway`, 'line-opacity');
                    return { imgIdx, imgVis, streets, waterOpacity, waterwayOpacity };
                }""",
                [img_id, street_id, street_suffixes],
            )
            assert layer_check["imgIdx"] >= 0, f"Satellite imagery layer missing: {layer_check}"
            assert layer_check["imgVis"] == "visible", f"Satellite imagery should stay visible: {layer_check}"
            assert layer_check["waterOpacity"] >= 0.55
            assert layer_check["waterwayOpacity"] >= 0.85

            for suffix in street_suffixes:
                info = layer_check["streets"][suffix]
                assert info["idx"] > layer_check["imgIdx"], (
                    f"StreetZIM layer '{suffix}' (idx={info['idx']}) must sit ABOVE satellite (idx={layer_check['imgIdx']})"
                )
                assert info["vis"] == "visible", f"StreetZIM layer '{suffix}' should be visible"

            assert layer_check["streets"]["waterway-casing"]["idx"] < layer_check["streets"]["waterway"]["idx"], (
                "waterway-casing must sit underneath waterway"
            )
            assert srv.served_pbf_count > 0, "Expected live MVT .pbf vector tiles served for StreetZIM"
            assert srv.pbf_404_count == 0, f"Unexpected 404s on StreetZIM archive: {srv.pbf_404_count}"

            # Toggle #vis-streets OFF -> all 7 StreetZIM layers hide while Satellite stays visible!
            page.locator("#vis-streets").evaluate("(el) => el.click()")
            page.wait_for_timeout(150)
            vis_off = page.evaluate(
                """([imgId, stId, suffixes]) => {
                    const m = window.__nosignalCompanion.getMap();
                    return {
                        imgVis: m.getLayoutProperty(`zim-${imgId}-imagery-layer`, 'visibility'),
                        streets: Object.fromEntries(
                            suffixes.map((s) => [s, m.getLayoutProperty(`zim-${stId}-streets-${s}`, 'visibility')])
                        ),
                    };
                }""",
                [img_id, street_id, street_suffixes],
            )
            assert vis_off["imgVis"] == "visible"
            assert all(v == "none" for v in vis_off["streets"].values()), f"Expected all 7 street layers hidden: {vis_off}"

            # Toggle #vis-streets back ON -> all 7 StreetZIM layers visible again!
            page.locator("#vis-streets").evaluate("(el) => el.click()")
            page.wait_for_timeout(150)
            vis_on = page.evaluate(
                """([stId, suffixes]) => {
                    const m = window.__nosignalCompanion.getMap();
                    return Object.fromEntries(
                        suffixes.map((s) => [s, m.getLayoutProperty(`zim-${stId}-streets-${s}`, 'visibility')])
                    );
                }""",
                [street_id, street_suffixes],
            )
            assert all(v == "visible" for v in vis_on.values()), f"Expected all 7 street layers visible: {vis_on}"

            csp_violations = page.evaluate("() => window.__cspList || []")
            assert ext_reqs == [], f"Unexpected external requests: {ext_reqs}"
            assert page_errs == [], f"Uncaught page errors: {page_errs}"
            assert csp_violations == [], f"CSP violations: {csp_violations}"
            bad_console = [
                e for e in console_errs
                if "status of 404 (Not Found)" not in e and "Failed to load resource" not in e
            ]
            assert bad_console == [], f"Unexpected console errors: {bad_console}"

            ctx.close()
            browser.close()
    finally:
        srv.stop()


def test_mobile_multistate_streets_border_compositing_and_routing_addresses_discovery() -> None:
    """Proves 2 simultaneous state StreetZIMs (UT + NV) mount as independent MapLibre
    vector sources and composite cleanly across a shared border tile without clipping or
    cross-state water/casing overlap, and verifies `routing` & `addresses` catalog discovery."""
    if not (MOBILE_DIST_DIR / "index.html").is_file():
        pytest.skip("apps/mobile-companion/dist/index.html not built; run `npm run build` in apps/mobile-companion")

    srv = _StreetsLoopbackServer(MOBILE_DIST_DIR, None)
    ut_id = "nosignal_streets_us_ut_2026-12"
    nv_id = "nosignal_streets_us_nv_2026-12"
    rt_id = "nosignal_routing_us_ut_2026-12"
    addr_id = "nosignal_addresses_us_ut_2026-12"

    srv.catalog_packs = [
        {
            "filename": f"{ut_id}.zim",
            "title": "Utah OSM Streets & Waterways",
            "region": "us_ut",
            "project": "streets",
            "layer_kind": "streets",
            "bounds": [-114.05, 37.00, -109.04, 42.00],
            "size_bytes": 180_000_000,
        },
        {
            "filename": f"{nv_id}.zim",
            "title": "Nevada OSM Streets & Waterways",
            "region": "us_nv",
            "project": "streets",
            "layer_kind": "streets",
            "bounds": [-120.00, 35.00, -114.04, 42.00],
            "size_bytes": 150_000_000,
        },
        {
            "filename": f"{rt_id}.zim",
            "title": "Utah Offline Routing (SZCI v3)",
            "region": "us_ut",
            "project": "routing",
            "layer_kind": "routing",
            "has_routing": True,
            "routing_modes": ["drive", "walk", "bike"],
            "bounds": [-114.05, 37.00, -109.04, 42.00],
            "size_bytes": 42_000_000,
        },
        {
            "filename": f"{addr_id}.zim",
            "title": "Utah Overture Street Addresses",
            "region": "us_ut",
            "project": "addresses",
            "layer_kind": "addresses",
            "bounds": [-114.05, 37.00, -109.04, 42.00],
            "size_bytes": 28_000_000,
        },
    ]

    base_url = srv.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 390, "height": 844})
            page = ctx.new_page()
            ext_reqs: list[str] = []
            page_errs: list[str] = []
            console_errs: list[str] = []

            def _route(route):
                u = route.request.url
                if u.startswith(base_url) or u.startswith("data:") or u.startswith("blob:"):
                    route.continue_()
                else:
                    ext_reqs.append(u)
                    route.abort()

            page.route("**/*", _route)
            page.on("pageerror", lambda e: page_errs.append(str(e)))
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)

            page.goto(f"{base_url}/", wait_until="networkidle")
            page.wait_for_function(
                "() => Boolean(window.__nosignalCompanion && window.__nosignalCompanion.getMap())",
                timeout=10000,
            )

            # 1. Verify OriginCatalogManager classifies streets, routing & addresses packs accurately
            catalog_check = page.evaluate(
                """async (baseUrl) => {
                    const api = window.__nosignalCompanion;
                    const packs = await api.originCatalog.fetchOriginCatalog(baseUrl, 'lan_nomad', 'Test LAN');
                    return packs.map((p) => ({
                        filename: p.filename,
                        project: p.project,
                        layerKind: p.layerKind,
                        hasRouting: p.hasRouting,
                        routingModes: p.routingModes,
                    }));
                }""",
                base_url,
            )
            by_file = {item["filename"]: item for item in catalog_check}
            assert by_file[f"{ut_id}.zim"]["project"] == "streetzim"
            assert by_file[f"{nv_id}.zim"]["project"] == "streetzim"
            assert by_file[f"{rt_id}.zim"]["project"] == "routing"
            assert by_file[f"{rt_id}.zim"]["hasRouting"] is True
            assert by_file[f"{rt_id}.zim"]["routingModes"] == ["drive", "walk", "bike"]
            assert by_file[f"{addr_id}.zim"]["project"] == "addresses"

            # 2. Mount BOTH Utah & Nevada StreetZIMs plus Routing & Addresses packs simultaneously
            # and center directly on the UT/NV state border (-114.045, 37.25)
            archives = [
                {
                    "archiveId": ut_id,
                    "filename": f"{ut_id}.zim",
                    "title": "Utah Streets",
                    "region": "us_ut",
                    "sizeBytes": 180_000_000,
                    "hasSpatialIndex": True,
                    "bounds": [-114.05, 37.00, -109.04, 42.00],
                    "tiers": ["streets"],
                    "tierZooms": {"streets": [0, 14]},
                    "layerKind": "streets",
                },
                {
                    "archiveId": nv_id,
                    "filename": f"{nv_id}.zim",
                    "title": "Nevada Streets",
                    "region": "us_nv",
                    "sizeBytes": 150_000_000,
                    "hasSpatialIndex": True,
                    "bounds": [-120.00, 35.00, -114.04, 42.00],
                    "tiers": ["streets"],
                    "tierZooms": {"streets": [0, 14]},
                    "layerKind": "streets",
                },
                {
                    "archiveId": rt_id,
                    "filename": f"{rt_id}.zim",
                    "title": "Utah Routing",
                    "region": "us_ut",
                    "sizeBytes": 42_000_000,
                    "hasSpatialIndex": False,
                    "bounds": [-114.05, 37.00, -109.04, 42.00],
                    "tiers": ["routing"],
                    "layerKind": "routing",
                    "hasRouting": True,
                    "routingModes": ["drive", "walk", "bike"],
                },
                {
                    "archiveId": addr_id,
                    "filename": f"{addr_id}.zim",
                    "title": "Utah Addresses",
                    "region": "us_ut",
                    "sizeBytes": 28_000_000,
                    "hasSpatialIndex": False,
                    "bounds": [-114.05, 37.00, -109.04, 42.00],
                    "tiers": ["addresses"],
                    "layerKind": "addresses",
                },
            ]

            page.evaluate(
                """([base, archs]) => {
                    const api = window.__nosignalCompanion;
                    for (const a of archs) {
                        api.mountArchive(base, a);
                    }
                    api.picker.setLayerVisibility({ streets: true });
                    api.getMap().jumpTo({ center: [-114.045, 37.25], zoom: 12.5, pitch: 0 });
                }""",
                [base_url, archives],
            )
            page.wait_for_timeout(1200)

            # 3. Verify BOTH state StreetZIMs have independent vector sources & live border tiles served
            assert srv.served_pbf_by_archive.get(ut_id, 0) > 0, (
                f"Expected UT StreetZIM tiles served on UT/NV border: {srv.served_pbf_by_archive}"
            )
            assert srv.served_pbf_by_archive.get(nv_id, 0) > 0, (
                f"Expected NV StreetZIM tiles served on UT/NV border (no short-circuiting!): {srv.served_pbf_by_archive}"
            )
            assert srv.pbf_404_count == 0

            # 4. Verify independent sources, semantic cross-state z-order, and routing/address discovery
            state_check = page.evaluate(
                """([utId, nvId, rtId, addrId]) => {
                    const api = window.__nosignalCompanion;
                    const m = api.getMap();
                    const ids = (m.getStyle()?.layers || []).map((l) => l.id);
                    const roles = [
                        'water',
                        'waterway-casing',
                        'waterway',
                        'roads-casing',
                        'roads',
                        'road-labels',
                        'place-labels',
                    ];
                    const idxByStateRole = {};
                    for (const sid of [utId, nvId]) {
                        idxByStateRole[sid] = {};
                        for (const r of roles) {
                            idxByStateRole[sid][r] = ids.indexOf(`zim-${sid}-streets-${r}`);
                        }
                    }
                    return {
                        hasUtSrc: Boolean(m.getSource(`zim-${utId}-streets`)),
                        hasNvSrc: Boolean(m.getSource(`zim-${nvId}-streets`)),
                        hasRtStreetSrc: Boolean(m.getSource(`zim-${rtId}-streets`)),
                        hasAddrStreetSrc: Boolean(m.getSource(`zim-${addrId}-streets`)),
                        mountedStreets: api.picker.getMountedStreetsArchives().map((a) => a.archiveId),
                        mountedRouting: api.picker.getMountedRoutingArchives().map((a) => a.archiveId),
                        mountedAddresses: api.picker.getMountedAddressesArchives().map((a) => a.archiveId),
                        idxByStateRole,
                    };
                }""",
                [ut_id, nv_id, rt_id, addr_id],
            )
            assert state_check["hasUtSrc"] is True
            assert state_check["hasNvSrc"] is True
            assert state_check["hasRtStreetSrc"] is False, "Routing pack must NOT be mounted as a street tile source"
            assert state_check["hasAddrStreetSrc"] is False, "Addresses pack must NOT be mounted as a street tile source"
            assert sorted(state_check["mountedStreets"]) == sorted([ut_id, nv_id])
            assert state_check["mountedRouting"] == [rt_id]
            assert state_check["mountedAddresses"] == [addr_id]

            # Cross-state semantic stacking: ALL water < ALL waterway-casing < ALL waterway <
            # ALL roads-casing < ALL roads < ALL road-labels < ALL place-labels
            roles = [
                "water",
                "waterway-casing",
                "waterway",
                "roads-casing",
                "roads",
                "road-labels",
                "place-labels",
            ]
            ut_idx = state_check["idxByStateRole"][ut_id]
            nv_idx = state_check["idxByStateRole"][nv_id]
            for r in roles:
                assert ut_idx[r] >= 0 and nv_idx[r] >= 0, f"Missing layer for role {r}: {state_check}"
            for i in range(len(roles) - 1):
                cur_max = max(ut_idx[roles[i]], nv_idx[roles[i]])
                nxt_min = min(ut_idx[roles[i + 1]], nv_idx[roles[i + 1]])
                assert cur_max < nxt_min, (
                    f"Cross-state role ordering violated between {roles[i]} (max={cur_max}) "
                    f"and {roles[i + 1]} (min={nxt_min}): UT={ut_idx}, NV={nv_idx}"
                )

            # 5. Verify Layer Store exposes all 20 layers (incl. dedicated routing & addresses cards) & search matches
            page.click("#tab-maps")
            page.wait_for_selector("#sheet-maps:not([hidden])", timeout=3000)
            page.evaluate("() => window.__nosignalCompanion.layerStore.openStoreModal()")
            page.wait_for_selector("#ls-store-search", timeout=4000)
            total_cards = page.locator("#ns-layer-store-modal [data-layer-card]").count()
            assert total_cards == 20, f"Expected all 20 Layer Store layers (incl. routing & addresses), got {total_cards}"
            for q, expected_card in (("routing", "routing"), ("addresses", "addresses"), ("streets", "streetzim")):
                page.fill("#ls-store-search", q)
                page.wait_for_timeout(120)
                assert page.locator(f'#ns-layer-store-modal [data-layer-card="{expected_card}"]').is_visible(), (
                    f"Expected {expected_card} card to match search '{q}'"
                )

            assert ext_reqs == [], f"Unexpected external requests: {ext_reqs}"
            assert page_errs == [], f"Uncaught page errors: {page_errs}"
            bad_console = [
                e for e in console_errs
                if "status of 404 (Not Found)" not in e and "Failed to load resource" not in e
            ]
            assert bad_console == [], f"Unexpected console errors: {bad_console}"

            ctx.close()
            browser.close()
    finally:
        srv.stop()


def test_mobile_drive_mode_dropdown_and_zero_dock_overlap() -> None:
    """Verify Drive is selectable from the Mode dropdown and never overlaps the mobile bottom dock.

    Regression test for TestFlight Build 5 feedback:
    1. 'Drive' must appear in #profile-dropdown-menu (and More -> .profile-grid) and activate Drive Mode.
    2. Floating POIs/Tours toolbar (.ns-poi-toolbar) and POI/Tour sheet (.ns-poi-pane) must have
       0 px bounding-box overlap with .dock at 390x844 with iOS safe-area insets (59px top / 34px bottom).
    3. Drive planner header (.nsd-planner-head) must stay single-row without wrapping the close button.
    """
    if not (MOBILE_DIST_DIR / "index.html").is_file():
        pytest.skip("apps/mobile-companion/dist/index.html not built; run `npm run build` in apps/mobile-companion")

    srv = _StreetsLoopbackServer(MOBILE_DIST_DIR, _discover_zim_dir())
    base_url = srv.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 390, "height": 844})
            page = ctx.new_page()
            ext_reqs: list[str] = []
            page_errs: list[str] = []
            console_errs: list[str] = []

            def _route(route):
                u = route.request.url
                if u.startswith(base_url) or u.startswith("data:") or u.startswith("blob:"):
                    route.continue_()
                else:
                    ext_reqs.append(u)
                    route.abort()

            page.route("**/*", _route)
            page.on("pageerror", lambda e: page_errs.append(str(e)))
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)

            page.goto(f"{base_url}/", wait_until="networkidle")
            page.wait_for_function(
                "() => Boolean(window.__nosignalCompanion && window.__nosignalCompanion.getMap())",
                timeout=10000,
            )
            # Simulate real iPhone notch + home-indicator safe-area insets
            page.add_style_tag(
                content=":root { --safe-top: 59px !important; --safe-bottom: 34px !important; }"
            )
            page.wait_for_timeout(120)

            # 1. Mode dropdown lists Drive and activates Drive Mode cleanly
            assert page.locator('[data-profile="drive"]').count() == 1, (
                "Expected Drive option in More -> .profile-grid"
            )
            page.click("#btn-profile-pill")
            page.wait_for_selector("#profile-dropdown-menu:not([hidden])", timeout=3000)
            drive_opt = page.locator('#profile-dropdown-menu [data-profile-select="drive"]')
            assert drive_opt.is_visible(), "Expected 'Drive' option visible inside #profile-dropdown-menu"
            drive_opt.click()
            page.wait_for_selector(".nsd-planner:not([hidden])", timeout=4000)
            page.wait_for_selector(".ns-poi-toolbar:not([hidden])", timeout=4000)
            page.wait_for_timeout(150)

            assert page.locator("#profile-pill-label").inner_text().strip() == "Drive"
            assert page.locator("#btn-mobile-drive").get_attribute("aria-expanded") == "true"

            # 2. Assert 0 px bounding-box overlap between POIs/Tours toolbar and .dock,
            #    and single-row Drive planner header on 390px iPhone viewport.
            geom = page.evaluate(
                """() => {
                    const rect = (el) => {
                        if (!el) return null;
                        const r = el.getBoundingClientRect();
                        return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
                    };
                    const dock = document.querySelector('.dock');
                    const toolbar = document.querySelector('.ns-poi-toolbar');
                    const buttons = toolbar ? Array.from(toolbar.querySelectorAll('button')).map(rect) : [];
                    const plannerHead = document.querySelector('.nsd-planner-head');
                    const brand = document.querySelector('.nsd-brand');
                    const headButtons = plannerHead
                        ? Array.from(plannerHead.querySelectorAll('button')).filter((b) => !b.hidden).map(rect)
                        : [];
                    return {
                        bodyHasMobileClass: document.body.classList.contains('ns-mobile-companion'),
                        dock: rect(dock),
                        toolbar: rect(toolbar),
                        buttons,
                        plannerHead: rect(plannerHead),
                        plannerHeadOverflowX: plannerHead ? (plannerHead.scrollWidth - plannerHead.clientWidth) : null,
                        brand: rect(brand),
                        headButtons,
                    };
                }"""
            )
            assert geom["bodyHasMobileClass"] is True
            assert geom["dock"] is not None and geom["toolbar"] is not None
            assert len(geom["buttons"]) >= 2, f"Expected POIs & Tours buttons, got {geom['buttons']}"
            gap_px = geom["dock"]["top"] - geom["toolbar"]["bottom"]
            assert gap_px >= 8.0, (
                f"Expected .ns-poi-toolbar strictly above .dock with >=8px clearance, "
                f"got gap={gap_px:.1f}px (toolbar={geom['toolbar']}, dock={geom['dock']})"
            )
            for btn_rect in geom["buttons"]:
                assert btn_rect["bottom"] <= geom["dock"]["top"], (
                    f"Drive toolbar button overlaps .dock: btn={btn_rect}, dock={geom['dock']}"
                )
            assert geom["plannerHead"] is not None
            assert geom["plannerHead"]["height"] < 56.0, (
                f"Expected single-row .nsd-planner-head (<56px), got height={geom['plannerHead']['height']:.1f}px"
            )
            assert geom["brand"] is not None and len(geom["headButtons"]) >= 4
            for hb in geom["headButtons"]:
                assert abs(hb["top"] - geom["brand"]["top"]) < 20.0, (
                    f"Expected all Drive header buttons on same row as brand: brand={geom['brand']}, btn={hb}"
                )
            assert (geom["plannerHeadOverflowX"] or 0) <= 2, (
                f"Drive planner header overflowed horizontally by {geom['plannerHeadOverflowX']}px"
            )

            # 3. Toggle POIs category chips & open Tours bottom sheet; verify 0 px overlap with .dock
            page.locator(".ns-poi-toolbar button", has_text="POIs").first.click()
            page.wait_for_timeout(120)
            chip_overflows = page.evaluate(
                """() => Array.from(document.querySelectorAll('.ns-poi-toolbar .ns-poi-chip'))
                    .filter((el) => !el.hidden)
                    .map((el) => ({
                        text: (el.textContent || '').trim(),
                        overflowX: el.scrollWidth - el.clientWidth,
                    }))"""
            )
            assert len(chip_overflows) >= 6, f"Expected POIs + 5 category chips visible, got {chip_overflows}"
            for c in chip_overflows:
                assert c["overflowX"] <= 2, f"POI chip text crushed/overflowed: {c}"

            page.locator(".ns-poi-toolbar button", has_text="Tours").first.click()
            page.wait_for_selector(".ns-poi-pane:not([hidden])", timeout=3000)
            page.wait_for_timeout(150)
            pane_geom = page.evaluate(
                """() => {
                    const dock = document.querySelector('.dock').getBoundingClientRect();
                    const pane = document.querySelector('.ns-poi-pane').getBoundingClientRect();
                    const toolbar = document.querySelector('.ns-poi-toolbar').getBoundingClientRect();
                    return {
                        dockTop: dock.top,
                        toolbarBottom: toolbar.bottom,
                        paneBottom: pane.bottom,
                        paneTop: pane.top,
                        paneHeight: pane.height,
                    };
                }"""
            )
            assert pane_geom["paneHeight"] > 40.0
            assert pane_geom["toolbarBottom"] <= pane_geom["dockTop"] - 8.0, (
                f"Expected .ns-poi-toolbar with POI chips expanded to clear .dock "
                f"(toolbarBottom={pane_geom['toolbarBottom']:.1f} vs dockTop={pane_geom['dockTop']:.1f})"
            )
            assert pane_geom["paneBottom"] <= pane_geom["dockTop"] + 1.0, (
                f"Expected .ns-poi-pane to clear .dock (paneBottom={pane_geom['paneBottom']:.1f} "
                f"vs dockTop={pane_geom['dockTop']:.1f})"
            )

            # 4. Dismiss Tours pane, toggle Drive off via right-rail button, verify clean dismissal
            page.locator(".ns-poi-pane button", has_text="×").first.click()
            page.wait_for_timeout(120)
            page.click("#btn-mobile-drive")
            page.wait_for_timeout(150)
            assert page.locator("#btn-mobile-drive").get_attribute("aria-expanded") == "false"
            assert not page.locator(".nsd-planner").is_visible()
            assert not page.locator(".ns-poi-toolbar").is_visible()

            assert ext_reqs == [], f"Unexpected external requests: {ext_reqs}"
            assert page_errs == [], f"Uncaught page errors: {page_errs}"
            bad_console = [
                e for e in console_errs
                if "status of 404 (Not Found)" not in e and "Failed to load resource" not in e
            ]
            assert bad_console == [], f"Unexpected console errors: {bad_console}"

            ctx.close()
            browser.close()
    finally:
        srv.stop()


def test_mobile_drive_search_gazetteer_empty_state_and_remote_range_zim(tmp_path: Path) -> None:
    """Verify expanded US Gazetteer, empty-state Get Packs coaching, air-gap zero-CDN guard,
    and online HTTP 206 Range Zstd ZIM rooftop address lookup in Drive Start/End inputs."""
    if not (MOBILE_DIST_DIR / "index.html").is_file():
        pytest.skip("apps/mobile-companion/dist/index.html not built; run `npm run build` in apps/mobile-companion")

    from libzim.writer import Compression, Creator, Hint, Item, StringProvider

    class _BytesItem(Item):
        def __init__(self, rel: str, payload: bytes, mime: str) -> None:
            super().__init__()
            self._rel = rel
            self._payload = payload
            self._mime = mime

        def get_path(self) -> str:
            return self._rel

        def get_title(self) -> str:
            return self._rel

        def get_mimetype(self) -> str:
            return self._mime

        def get_contentprovider(self) -> Any:
            return StringProvider(self._payload)

        def get_hints(self) -> dict[Hint, int]:
            return {Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1}

    ut_zim_path = tmp_path / "nosignal_addresses_us_ut_2026-12.zim"
    manifest_bytes = json.dumps(
        {
            "schema": "nosignal.addresses.v1",
            "state_abbr": "UT",
            "license": "CDLA-Permissive-2.0",
            "prefix_len": 2,
            "subshard_len": 3,
            "subsharded_prefixes": [],
            "shards": {"ma": 1},
        }
    ).encode("utf-8")
    shard_ma_bytes = json.dumps(
        {
            "p": "ma",
            "g": [["North Main Street", "Moab", "84532", [["100", "", 38.57513, -109.55106]]]],
        }
    ).encode("utf-8")
    with (
        Creator(ut_zim_path)
        .config_compression(Compression.zstd)
        .config_clustersize(65536)
        .config_indexing(False, "eng") as creator
    ):
        creator.add_metadata("Name", "nosignal_addresses_us_ut_2026-12")
        creator.add_metadata("Title", "Utah Addresses Test")
        creator.add_metadata("Description", "Synthetic Zstd ZIM for HTTP 206 test")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", "2026-12-25")
        creator.add_metadata("Creator", "NoSignalMaps Test")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_item(_BytesItem("addresses/manifest.json", manifest_bytes, "application/json"))
        creator.add_item(_BytesItem("addresses/shards/ma.json", shard_ma_bytes, "application/json"))
    ut_zim_bytes = ut_zim_path.read_bytes()

    srv = _StreetsLoopbackServer(MOBILE_DIST_DIR, None)
    base_url = srv.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 390, "height": 844})
            page = ctx.new_page()
            ext_reqs: list[str] = []
            cdn_range_reqs: list[str] = []
            page_errs: list[str] = []
            console_errs: list[str] = []

            def _route(route):
                u = route.request.url
                if u.startswith(base_url) or u.startswith("data:") or u.startswith("blob:"):
                    route.continue_()
                    return
                if u.startswith("https://packs.nosignalmaps.com/packs/maps/addresses/") and u.endswith("_ut_2026-12.zim"):
                    if route.request.method == "OPTIONS":
                        route.fulfill(
                            status=204,
                            headers={
                                "Access-Control-Allow-Origin": "*",
                                "Access-Control-Allow-Methods": "GET, HEAD",
                                "Access-Control-Allow-Headers": "range",
                                "Access-Control-Max-Age": "86400",
                            },
                        )
                        return
                    rng = route.request.headers.get("range", "")
                    cdn_range_reqs.append(rng)
                    m = re.match(r"^bytes=(\d+)-(\d+)$", rng)
                    if m:
                        s, e = int(m.group(1)), min(int(m.group(2)), len(ut_zim_bytes) - 1)
                        chunk = ut_zim_bytes[s : e + 1]
                        route.fulfill(
                            status=206,
                            body=chunk,
                            headers={
                                "Content-Range": f"bytes {s}-{e}/{len(ut_zim_bytes)}",
                                "Content-Length": str(len(chunk)),
                                "Accept-Ranges": "bytes",
                                "Access-Control-Allow-Origin": "*",
                                "Access-Control-Expose-Headers": "Content-Range,Content-Length,Accept-Ranges",
                            },
                        )
                        return
                    route.fulfill(status=200, body=ut_zim_bytes, headers={"Access-Control-Allow-Origin": "*"})
                    return
                ext_reqs.append(u)
                route.abort()

            page.route("**/*", _route)
            page.on("pageerror", lambda e: page_errs.append(str(e)))
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)

            page.goto(f"{base_url}/", wait_until="networkidle")
            page.wait_for_function(
                "() => Boolean(window.__nosignalCompanion && window.__nosignalCompanion.getMap())",
                timeout=10000,
            )

            # Open Drive via Mode dropdown
            page.click("#btn-profile-pill")
            page.click('#profile-dropdown-menu [data-profile-select="drive"]')
            page.wait_for_selector(".nsd-planner:not([hidden])", timeout=4000)

            dest_input = page.locator(".nsd-wp-input").nth(1)

            # 1. Expanded offline US Gazetteer: "Moab UT" and "Zion, UT" work offline with 0 CDN calls
            dest_input.fill("Moab UT")
            page.wait_for_selector(".nsd-suggestions:not([hidden]) .nsd-sug-item", timeout=3000)
            sug_text = page.locator(".nsd-suggestions").inner_text()
            assert "Moab, UT" in sug_text, f"Expected 'Moab, UT' in Drive suggestions, got: {sug_text}"
            assert cdn_range_reqs == [], "City lookup should not hit CDN"

            dest_input.fill("Zion, UT")
            page.wait_for_timeout(180)
            sug_text2 = page.locator(".nsd-suggestions").inner_text()
            assert "Zion National Park, UT" in sug_text2, f"Expected 'Zion National Park, UT', got: {sug_text2}"

            # 2. Empty-state coaching + 1-tap "Get Packs" CTA opens Layer Store filtered to Addresses
            dest_input.fill("ZzzNoSuchPlace999")
            page.wait_for_selector(".nsd-suggestions:not([hidden]) .nsd-sug-empty", timeout=3000)
            empty_text = page.locator(".nsd-sug-empty").inner_text()
            assert "No offline match" in empty_text
            assert page.locator('.nsd-sug-empty [data-act="get-packs"]').is_visible()
            assert page.locator('.nsd-sug-empty [data-act="pick-map"]').is_visible()
            page.click('.nsd-sug-empty [data-act="get-packs"]')
            page.wait_for_selector("#ns-layer-store-modal", timeout=4000)
            assert page.locator('#ns-layer-store-modal [data-layer-card="addresses"]').is_visible()
            page.evaluate("() => window.__nosignalCompanion.layerStore.closeAllModals()")
            page.evaluate("() => window.__nosignalCompanion.openSheet(null)")

            # 3. Air-gap guard: with online features OFF, rooftop address makes 0 CDN requests
            page.click("#btn-mobile-drive")
            page.wait_for_selector(".nsd-planner:not([hidden])", timeout=3000)
            page.evaluate("() => localStorage.removeItem('nosignal.allow_online_opt_in.v1')")
            dest_input = page.locator(".nsd-wp-input").nth(1)
            dest_input.fill("100 N Main St, Moab, UT")
            page.wait_for_timeout(250)
            assert cdn_range_reqs == [], f"Air-gap mode must make 0 CDN Range requests, got {cdn_range_reqs}"

            # 4. Online mode ON: HTTP 206 Range Zstd ZIM lookup returns rooftop address with CDN badge!
            page.evaluate("() => localStorage.setItem('nosignal.allow_online_opt_in.v1', '1')")
            dest_input.fill("")
            dest_input.fill("100 N Main St, Moab, UT")
            page.wait_for_selector(".nsd-suggestions:not([hidden]) .nsd-sug-item", timeout=4000)
            cdn_text = page.locator(".nsd-suggestions").inner_text()
            assert "100 North Main Street" in cdn_text, f"Expected rooftop address from HTTP 206 ZIM, got: {cdn_text}"
            assert "CDN · Get UT pack for offline" in cdn_text, f"Expected CDN badge, got: {cdn_text}"
            assert len(cdn_range_reqs) >= 2 and all(r.startswith("bytes=") for r in cdn_range_reqs)

            assert ext_reqs == [], f"Unexpected non-CDN external requests: {ext_reqs}"
            assert page_errs == [], f"Uncaught page errors: {page_errs}"
            bad_console = [
                e for e in console_errs
                if "status of 404 (Not Found)" not in e and "Failed to load resource" not in e
            ]
            assert bad_console == [], f"Unexpected console errors: {bad_console}"

            ctx.close()
            browser.close()
    finally:
        srv.stop()
