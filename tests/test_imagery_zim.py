"""Unit and Playwright E2E tests for optional sibling Satellite/Aerial Imagery .zim archives."""

from __future__ import annotations

import functools
import http.server
import io
import json
import shutil
import socketserver
import threading
from pathlib import Path
from typing import Any

import mercantile
import numpy as np
import pytest
from click.testing import CliRunner
from libzim.reader import Archive
from PIL import Image
from playwright.sync_api import sync_playwright

from terrazim.cli import main
from terrazim.config import VIEWER_DIR
from terrazim.fetch.imagery import (
    EOX_ATTRIBUTION,
    EOX_S2_CLOUDLESS_URL,
    USGS_ATTRIBUTION,
    USGS_IMAGERY_ONLY_URL,
    build_nested_uhd_bboxes,
    fetch_imagery_tiles,
    imagery_url_for_tile,
    transcode_to_webp,
)
from terrazim.zim.imagery_pack import build_imagery_zim


def _sample_tile_bytes(fmt: str = "JPEG", color: tuple[int, int, int] = (45, 95, 62)) -> bytes:
    arr = np.full((64, 64, 3), color, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format=fmt)
    return buf.getvalue()


class _FakeImagerySession:
    def __init__(self, eox_bytes: bytes, usgs_bytes: bytes) -> None:
        self.eox_bytes = eox_bytes
        self.usgs_bytes = usgs_bytes
        self.urls: list[str] = []

    def get(self, url: str, timeout: int = 20) -> Any:
        self.urls.append(url)
        content = self.eox_bytes if "tiles.maps.eox.at" in url else self.usgs_bytes

        class _Resp:
            status_code = 200

            def raise_for_status(self) -> None:
                return None

        r = _Resp()
        r.content = content
        return r


def test_transcode_to_webp_and_split_zoom_fetch(tmp_path: Path) -> None:
    src_eox, tile_eox = imagery_url_for_tile(12, 1105, 1621, split_zoom=12)
    src_usgs, tile_usgs = imagery_url_for_tile(13, 2211, 3243, split_zoom=12)
    assert src_eox == "eox_s2"
    assert tile_eox == EOX_S2_CLOUDLESS_URL.format(z=12, x=1105, y=1621)
    assert src_usgs == "usgs_naip"
    assert tile_usgs == USGS_IMAGERY_ONLY_URL.format(z=13, x=2211, y=3243)

    webp_bytes = transcode_to_webp(_sample_tile_bytes("PNG", (80, 120, 40)), quality=75)
    assert webp_bytes[:4] == b"RIFF" and webp_bytes[8:12] == b"WEBP"

    bbox = (-82.805, 35.295, -82.785, 35.305)
    sess = _FakeImagerySession(
        _sample_tile_bytes("JPEG", (32, 82, 48)),
        _sample_tile_bytes("JPEG", (64, 118, 72)),
    )
    out_dir = tmp_path / "tiles"
    res = fetch_imagery_tiles(
        bbox,
        out_dir,
        min_zoom=12,
        max_zoom=13,
        split_zoom=12,
        webp_quality=75,
        workers=1,
        session=sess,
    )
    assert res["eox_tiles"] == len(list(mercantile.tiles(*bbox, [12])))
    assert res["usgs_tiles"] == len(list(mercantile.tiles(*bbox, [13])))
    assert res["failed_tiles"] == 0
    assert EOX_ATTRIBUTION in res["attribution"]
    assert USGS_ATTRIBUTION in res["attribution"]
    assert any("tiles.maps.eox.at" in u for u in sess.urls)
    assert any("USGSImageryOnly" in u for u in sess.urls)
    assert len(list(out_dir.rglob("*.webp"))) == res["total_tiles"]


def test_build_imagery_zim_attribution_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tiles_dir = tmp_path / "staged_tiles"
    webp_eox = transcode_to_webp(_sample_tile_bytes("JPEG", (25, 70, 40)), quality=75)
    webp_usgs = transcode_to_webp(_sample_tile_bytes("JPEG", (60, 110, 55)), quality=75)
    for rel, data in (("12/1106/1621.webp", webp_eox), ("14/4424/6486.webp", webp_usgs)):
        p = tiles_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    dist_dir = tmp_path / "dist_imagery"
    zim_path = tmp_path / "terrazim_imagery_us-nc-pisgah.zim"
    res = build_imagery_zim(
        "us-nc-pisgah",
        dist_dir=dist_dir,
        zim_path=zim_path,
        tiles_dir=tiles_dir,
        webp_quality=75,
    )
    assert zim_path.exists()
    assert res["stats"]["eox_tiles"] == 1
    assert res["stats"]["usgs_tiles"] == 1

    arc = Archive(str(zim_path))
    assert arc.has_entry_by_path("index.html")
    assert arc.has_entry_by_path("map-config.json")
    assert arc.has_entry_by_path("tiles/12/1106/1621.webp")
    assert arc.has_entry_by_path("tiles/14/4424/6486.webp")

    src_meta = arc.get_metadata("Source")
    src_str = src_meta.decode("utf-8") if isinstance(src_meta, bytes) else str(src_meta)
    assert "EOX" in src_str and "CC-BY-NC-SA 4.0" in src_str
    assert "USGS" in src_str

    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["schema"] == "terrazim.imagery-config.v1"
    assert cfg["format"] == "webp"
    assert cfg["webpQuality"] == 75
    assert cfg["license"] == "CC-BY-NC-SA-4.0"
    assert cfg["commercialUseAllowed"] is False
    assert "CC-BY-NC-SA 4.0" in cfg["attribution"]

    html_doc = bytes(arc.get_entry_by_path("index.html").get_item().content).decode("utf-8")
    assert "CC-BY-NC-SA 4.0" in html_doc

    monkeypatch.setattr("terrazim.cli.build_imagery_zim", lambda *a, **kw: res)
    runner = CliRunner()
    cli_res = runner.invoke(main, ["build-imagery-zim", "us-nc-pisgah"])
    assert cli_res.exit_code == 0, cli_res.output
    assert json.loads(cli_res.output)["stats"]["usgs_tiles"] == 1


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


def test_viewer_kiwix_sibling_imagery_drape_and_blend(tmp_path: Path) -> None:
    viewer_dist = VIEWER_DIR / "dist"
    if not (viewer_dist / "index.html").is_file():
        pytest.skip("viewer/dist not built")

    root_srv = tmp_path / "kiwix_root"
    content_dir = root_srv / "content"
    terrain_dir = content_dir / "terrazim_us-nc-pisgah"
    imagery_dir = content_dir / "terrazim_imagery_us-nc-pisgah"
    shutil.copytree(viewer_dist, terrain_dir)

    rgb_tile = np.zeros((256, 256, 3), dtype=np.uint8)
    rgb_tile[..., 1] = 160
    tbuf = io.BytesIO()
    Image.fromarray(rgb_tile, mode="RGB").save(tbuf, format="WEBP", lossless=True)
    terrain_webp = tbuf.getvalue()

    img_webp = transcode_to_webp(_sample_tile_bytes("JPEG", (50, 105, 65)), quality=75)

    bbox = (-82.82, 35.28, -82.76, 35.32)
    for tier in ("terrain-base", "terrain-lidar", "terrain-30m-compare"):
        for z in (13, 14):
            for t in mercantile.tiles(*bbox, [z]):
                tp = terrain_dir / "tiles" / tier / str(t.z) / str(t.x) / f"{t.y}.webp"
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_bytes(terrain_webp)

    staged_imagery_tiles = imagery_dir / "tiles"
    for z in (12, 13, 14):
        for t in mercantile.tiles(*bbox, [z]):
            ip = staged_imagery_tiles / str(t.z) / str(t.x) / f"{t.y}.webp"
            ip.parent.mkdir(parents=True, exist_ok=True)
            ip.write_bytes(img_webp)

    (terrain_dir / "data").mkdir(parents=True, exist_ok=True)
    (terrain_dir / "data" / "backcountry_pois.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": []}),
        encoding="utf-8",
    )
    (terrain_dir / "map-config.json").write_text(
        json.dumps(
            {
                "region": "us-nc-pisgah",
                "title": "Pisgah Terrain + Kiwix Imagery E2E",
                "bounds": list(bbox),
                "center": [-82.79, 35.30],
                "zoom": 13.5,
                "terrainMinZoom": 13,
                "terrainMaxZoom": 13,
                "lidarMinZoom": 14,
                "lidarMaxZoom": 14,
                "sources": {
                    "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
                    "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
                    "terrainCompare30m": "tiles/terrain-30m-compare/{z}/{x}/{y}.webp",
                    "pois": "data/backcountry_pois.geojson",
                    "backcountryPois": "data/backcountry_pois.geojson",
                },
            }
        ),
        encoding="utf-8",
    )

    build_imagery_zim(
        "us-nc-pisgah",
        bbox=bbox,
        dist_dir=imagery_dir,
        zim_path=tmp_path / "imagery_sibling.zim",
        tiles_dir=staged_imagery_tiles,
        min_zoom=12,
        max_zoom=14,
        webp_quality=75,
    )

    class ReusableServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    handler = functools.partial(_QuietHandler, directory=str(root_srv))
    external_reqs: list[str] = []
    console_errs: list[str] = []
    page_errs: list[str] = []

    with ReusableServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.route(
                    "**/*",
                    lambda route: route.continue_()
                    if route.request.url.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:"))
                    else (external_reqs.append(route.request.url), route.abort()),
                )
                page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: page_errs.append(str(e)))

                page.goto(f"http://127.0.0.1:{port}/content/terrazim_us-nc-pisgah/index.html", wait_until="domcontentloaded")
                page.wait_for_function("() => window.__TERRAZIM_DEMO__ !== undefined", timeout=15000)
                page.evaluate("async () => { await window.__TERRAZIM_DEMO__.ready(); }")

                info = page.evaluate("() => window.__TERRAZIM_DEMO__.getImageryInfo()")
                assert info["foundSibling"] is True
                assert info["loaded"] is True
                assert info["visible"] is True
                assert info["opacity"] == pytest.approx(0.75)
                assert info["eoxTiles"] > 0
                assert info["usgsTiles"] > 0
                assert "EOX S2 (CC-BY-NC-SA 4.0) + USGS/NAIP" in page.locator("#imagery-status").inner_text()
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-imagery-layer')") == "visible"

                # Verify concentric UHD bbox helper shrinks monotonically z16 -> z19
                nested = build_nested_uhd_bboxes((-112.956, 37.261, -112.940, 37.274), (-113.02, 37.18, -112.88, 37.31))
                assert list(nested.keys()) == [16, 17, 18, 19]
                assert (nested[19][2] - nested[19][0]) < (nested[18][2] - nested[18][0]) < (nested[17][2] - nested[17][0]) < (nested[16][2] - nested[16][0])

                # Verify blend slider changes paint opacity to 100% and 3D terrain drapes cleanly
                page.locator("#input-imagery-opacity").fill("100")
                page.locator("#input-imagery-opacity").dispatch_event("input")
                assert page.locator("#val-imagery-opacity").inner_text() == "100%"
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getImageryInfo().opacity") == pytest.approx(1.0)
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getPaintProperty('terrazim-imagery-layer', 'raster-opacity')") == pytest.approx(1.0)

                page.evaluate("async () => { await window.__TERRAZIM_DEMO__.setPitch(55, -20); }")
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True

                # Verify smooth z19 GPU overzoom beyond native z15 tiles with zero errors
                page.evaluate("async () => { await window.__TERRAZIM_DEMO__.setPitch(45, 0, [-82.79, 35.30], 18.5); }")
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getZoom()") >= 18.4

                # Toggle OFF -> NONE, toggle ON -> VISIBLE
                page.locator("#toggle-imagery").uncheck()
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-imagery-layer')") == "none"
                assert "(Hidden)" in page.locator("#imagery-status").inner_text()

                page.locator("#toggle-imagery").check()
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-imagery-layer')") == "visible"

                # Verify standalone without imagery sibling cleanly disables control
                solo_dir = root_srv / "standalone"
                shutil.copytree(terrain_dir, solo_dir)
                solo_errs: list[str] = []
                solo_page = browser.new_page(viewport={"width": 1280, "height": 800})
                solo_page.on("console", lambda m: solo_errs.append(m.text) if m.type == "error" else None)
                solo_page.goto(f"http://127.0.0.1:{port}/standalone/index.html", wait_until="domcontentloaded")
                solo_page.wait_for_function("() => window.__TERRAZIM_DEMO__ !== undefined", timeout=15000)
                solo_page.evaluate("async () => { await window.__TERRAZIM_DEMO__.ready(); }")
                solo_info = solo_page.evaluate("() => window.__TERRAZIM_DEMO__.getImageryInfo()")
                assert solo_info["foundSibling"] is False
                assert solo_info["loaded"] is False
                assert solo_page.locator("#toggle-imagery").is_disabled() is True
                assert "Optional Imagery ZIM not mounted" in solo_page.locator("#imagery-status").inner_text()
                assert solo_errs == []

                browser.close()
        finally:
            httpd.shutdown()

    assert external_reqs == []
    assert [m for m in console_errs if "status of 404" not in m] == []
    assert page_errs == []
