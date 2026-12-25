"""Tests for M6 PACE Multi-Location Concentric Bullseye Slicer, Estimator, and Site UI."""

from __future__ import annotations

import ast
import functools
import http.server
import io
import json
import math
from pathlib import Path
import socketserver
import sqlite3
import threading
from typing import Any, Generator
from unittest.mock import MagicMock
import zipfile

from libzim.reader import Archive
import mercantile
import numpy as np
from PIL import Image
from playwright.sync_api import Page, Route, sync_playwright
import pytest

from terrazim.config import PILOT_DIST_DIR, PILOT_TILES_DIR, PILOT_ZIM_PATH
from terrazim.mission.bullseye import (
    DEFAULT_BULLSEYE_RINGS,
    PACE_ROLES,
    BullseyeLocation,
    BullseyeRing,
    build_bullseye_package,
    estimate_bullseye_slice,
    geodesic_circle_polygon,
    parse_rings_spec,
    select_bullseye_tiles,
    validate_pace_locations,
)
from terrazim.storage.estimator import estimate_bullseye_profile
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.zim_index import build_zim_spatial_index

ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = ROOT / "site"


def _make_terrain_rgb_webp(seed_elev_m: float = 1800.0) -> bytes:
    """Create a synthetic 256x256 lossless Terrain-RGB WebP tile with gentle slope."""
    ys, xs = np.mgrid[0:256, 0:256]
    elev = seed_elev_m + xs * 0.4 + ys * 0.25
    encoded = np.rint((elev + 10000.0) * 10.0).astype(np.int32)
    r = ((encoded >> 16) & 0xFF).astype(np.uint8)
    g = ((encoded >> 8) & 0xFF).astype(np.uint8)
    b = (encoded & 0xFF).astype(np.uint8)
    rgb = np.stack([r, g, b], axis=-1)
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="WEBP", lossless=True)
    return buf.getvalue()


def _make_dummy_viewer(viewer_dir: Path) -> Path:
    viewer_dir.mkdir(parents=True, exist_ok=True)
    (viewer_dir / "index.html").write_text(
        "<!doctype html><html><head><title>TerraZIM Test Viewer</title></head>"
        "<body><div id='map'></div><script src='assets/app.js'></script></body></html>",
        encoding="utf-8",
    )
    assets = viewer_dir / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "app.js").write_text("console.log('terrazim viewer');\n" * 200, encoding="utf-8")
    (assets / "style.css").write_text("body { margin: 0; background: #111513; }\n" * 100, encoding="utf-8")
    return viewer_dir


def _write_synthetic_tiles_and_seed(tmp_path: Path) -> dict[str, Any]:
    """Create a synthetic multi-ring tile fixture around (-119.63, 37.735) + seed .zim + .zim.idx."""
    center_lon, center_lat = -119.63, 37.735
    tiles_dir = tmp_path / "tiles"
    seed_tiles_dir = tmp_path / "seed_tiles"
    viewer_dir = _make_dummy_viewer(tmp_path / "viewer_dist")

    # Populate tiles around center for zooms 10, 12, 13, 14, 15, 16
    # Plus an extra tile far (~15 mi east) at z12 & z15 to verify concentric ring filtering!
    far_lon, far_lat = -119.35, 37.735  # ~15.3 miles east of center_lon

    coords_by_tier: dict[str, list[tuple[int, int, int]]] = {
        "terrain-base": [],
        "terrain-lidar": [],
    }
    for z in (10, 12, 13):
        t_c = mercantile.tile(center_lon, center_lat, z)
        t_f = mercantile.tile(far_lon, far_lat, z)
        for t in {t_c, t_f}:
            coords_by_tier["terrain-base"].append((t.z, t.x, t.y))
    for z in (14, 15, 16):
        t_c = mercantile.tile(center_lon, center_lat, z)
        t_f = mercantile.tile(far_lon, far_lat, z)
        for t in {t_c, t_f}:
            coords_by_tier["terrain-lidar"].append((t.z, t.x, t.y))

    # Put all tiles except one z15 center tile into seed_tiles (and all tiles into tiles_dir)
    fallback_only_coord = mercantile.tile(center_lon, center_lat, 15)
    fallback_key = (fallback_only_coord.z, fallback_only_coord.x, fallback_only_coord.y)

    for idx, (tier, coords) in enumerate(coords_by_tier.items()):
        for j, (z, x, y) in enumerate(coords):
            blob = _make_terrain_rgb_webp(1500.0 + idx * 100 + j * 17)
            p_all = tiles_dir / tier / str(z) / str(x) / f"{y}.webp"
            p_all.parent.mkdir(parents=True, exist_ok=True)
            p_all.write_bytes(blob)

            if not (tier == "terrain-lidar" and (z, x, y) == fallback_key):
                p_seed = seed_tiles_dir / tier / str(z) / str(x) / f"{y}.webp"
                p_seed.parent.mkdir(parents=True, exist_ok=True)
                p_seed.write_bytes(blob)

    seed_zim = tmp_path / "seed.zim"
    pack_zim_archive(
        seed_zim,
        ZimMetadata(name="seed_test", title="Seed Test"),
        viewer_staging_dir=viewer_dir,
        terrain_base_dir=seed_tiles_dir / "terrain-base",
        terrain_lidar_dir=seed_tiles_dir / "terrain-lidar",
        workers=1,
    )
    idx_data = build_zim_spatial_index(seed_zim)
    return {
        "center": (center_lon, center_lat),
        "far": (far_lon, far_lat),
        "tiles_dir": tiles_dir,
        "seed_zim": seed_zim,
        "idx_path": Path(f"{seed_zim}.idx"),
        "idx_data": idx_data,
        "viewer_dir": viewer_dir,
        "fallback_key": fallback_key,
    }


def test_bullseye_has_zero_gdal_rasterio_imports() -> None:
    bullseye_path = ROOT / "terrazim" / "mission" / "bullseye.py"
    tree = ast.parse(bullseye_path.read_text(encoding="utf-8"))
    forbidden = {"gdal", "osgeo", "rasterio", "pyproj", "fiona"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0].lower())
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0].lower())
    assert not (imported & forbidden), f"Forbidden GIS C-extension imports found: {imported & forbidden}"


def test_pace_locations_and_rings_validation() -> None:
    assert PACE_ROLES == ("primary", "alternate", "contingency", "emergency")
    assert [r.radius_mi for r in DEFAULT_BULLSEYE_RINGS] == [1.0, 5.0, 25.0, 100.0]
    assert (DEFAULT_BULLSEYE_RINGS[0].min_zoom, DEFAULT_BULLSEYE_RINGS[0].max_zoom) == (15, 16)
    assert (DEFAULT_BULLSEYE_RINGS[0].imagery_min_zoom, DEFAULT_BULLSEYE_RINGS[0].imagery_max_zoom) == (18, 19)
    assert (DEFAULT_BULLSEYE_RINGS[1].min_zoom, DEFAULT_BULLSEYE_RINGS[1].max_zoom) == (14, 15)
    assert (DEFAULT_BULLSEYE_RINGS[1].imagery_min_zoom, DEFAULT_BULLSEYE_RINGS[1].imagery_max_zoom) == (17, 17)
    assert (DEFAULT_BULLSEYE_RINGS[2].min_zoom, DEFAULT_BULLSEYE_RINGS[2].max_zoom) == (12, 13)
    assert (DEFAULT_BULLSEYE_RINGS[3].min_zoom, DEFAULT_BULLSEYE_RINGS[3].max_zoom) == (8, 11)

    # 1..4 PACE pins valid (roles auto-assigned when omitted)
    four_pins = [
        {"lon": -119.63, "lat": 37.735},
        {"lon": -119.55, "lat": 37.745},
        {"lon": -119.58, "lat": 37.765},
        {"lon": -119.52, "lat": 37.720},
    ]
    validated = validate_pace_locations(four_pins)
    assert [loc.role for loc in validated] == list(PACE_ROLES)

    # Parse rings string
    parsed_rings = parse_rings_spec("1:15-16,5:14-15,25:12-13,100:8-11")
    assert len(parsed_rings) == 4
    assert parsed_rings[0].radius_mi == 1.0 and parsed_rings[0].max_zoom == 16
    assert parsed_rings[3].radius_mi == 100.0 and parsed_rings[3].min_zoom == 8

    # Reject empty, >4 pins, invalid coordinates, invalid roles, invalid rings
    with pytest.raises(ValueError):
        validate_pace_locations([])
    with pytest.raises(ValueError):
        validate_pace_locations(four_pins + [{"lon": -119.50, "lat": 37.71}])
    for bad in (
        [{"lon": -181.0, "lat": 37.7}],
        [{"lon": 181.0, "lat": 37.7}],
        [{"lon": -119.6, "lat": 91.0}],
        [{"lon": -119.6, "lat": -91.0}],
        [{"lon": float("nan"), "lat": 37.7}],
        [{"lon": -119.6, "lat": float("inf")}],
        [{"lon": True, "lat": 37.7}],
        [{"lon": -119.6, "lat": 37.7, "role": "backup"}],
        [{"lon": -119.6, "lat": 37.7, "rings": [{"radius_mi": 0, "min_zoom": 10, "max_zoom": 12}]}],
        [{"lon": -119.6, "lat": 37.7, "rings": [{"radius_mi": 5, "min_zoom": 15, "max_zoom": 12}]}],
    ):
        with pytest.raises(ValueError):
            validate_pace_locations(bad)


def test_concentric_ring_selection_and_overlap_deduplication(tmp_path: Path) -> None:
    fx = _write_synthetic_tiles_and_seed(tmp_path)
    cx, cy = fx["center"]
    fx_lon, fx_lat = fx["far"]

    # Check geodesic circle polygon geometry
    c1 = geodesic_circle_polygon(cx, cy, 1.0)
    c25 = geodesic_circle_polygon(cx, cy, 25.0)
    assert c25.contains(c1)

    # Single pin at center: far_tile (~15.3 mi east) MUST be selected at z12-13 (25 mi ring)
    # and MUST NOT be selected at z14-16 (1 mi & 5 mi rings)!
    sel_single = select_bullseye_tiles(
        [{"lon": cx, "lat": cy, "role": "primary"}],
        seed_zim=fx["seed_zim"],
        tiles_dir=fx["tiles_dir"],
    )
    selected_keys = set(sel_single["selected"].keys())
    far_z12 = mercantile.tile(fx_lon, fx_lat, 12)
    far_z14 = mercantile.tile(fx_lon, fx_lat, 14)
    far_z16 = mercantile.tile(fx_lon, fx_lat, 16)
    center_z16 = mercantile.tile(cx, cy, 16)

    assert ("terrain-base", far_z12.z, far_z12.x, far_z12.y) in selected_keys
    assert ("terrain-lidar", center_z16.z, center_z16.x, center_z16.y) in selected_keys
    assert ("terrain-lidar", far_z14.z, far_z14.x, far_z14.y) not in selected_keys
    assert ("terrain-lidar", far_z16.z, far_z16.x, far_z16.y) not in selected_keys

    # Fallback tile (center z15 missing from seed.zim) should be resolved via tiles_dir fallback
    fz, fxx, fyy = fx["fallback_key"]
    assert sel_single["selected"][("terrain-lidar", fz, fxx, fyy)]["source"] == "tiles_dir"
    # Center z16 should be resolved via zim_idx
    assert sel_single["selected"][("terrain-lidar", center_z16.z, center_z16.x, center_z16.y)]["source"] == "zim_idx"

    # Two overlapping PACE pins -> deduplication reduces hits
    sel_two = select_bullseye_tiles(
        [
            {"lon": cx, "lat": cy, "role": "primary"},
            {"lon": cx + 0.004, "lat": cy + 0.003, "role": "alternate"},
        ],
        seed_zim=fx["seed_zim"],
        tiles_dir=fx["tiles_dir"],
    )
    assert sel_two["dedup_saved_tiles"] > 0
    assert len(sel_two["selected"]) < sel_two["raw_tile_hits"]


def test_zim_idx_range_fetcher_and_package_outputs(tmp_path: Path) -> None:
    fx = _write_synthetic_tiles_and_seed(tmp_path)
    cx, cy = fx["center"]
    seed_bytes = fx["seed_zim"].read_bytes()
    range_calls: list[tuple[int, int]] = []

    def mock_range_fetcher(offset: int, length: int) -> bytes:
        range_calls.append((offset, length))
        return seed_bytes[offset : offset + length]

    locs = [
        {"lon": cx, "lat": cy, "role": "primary", "name": "HQ"},
        {"lon": cx + 0.005, "lat": cy + 0.002, "role": "alternate", "name": "LZ Alpha"},
    ]

    # 1. Build ZIP with data_only=True, include_mbtiles=False via range_fetcher
    out_zip = tmp_path / "bullseye_data_only.zip"
    res = build_bullseye_package(
        locs,
        out_zip,
        idx_path=fx["idx_path"],
        range_fetcher=mock_range_fetcher,
        tiles_dir=fx["tiles_dir"],
        viewer_dir=fx["viewer_dir"],
        mission_name="Yosemite PACE",
        data_only=True,
        include_mbtiles=False,
    )
    assert len(range_calls) > 0
    assert "range_fetcher" in res["sources_used"]
    assert "tiles_dir" in res["sources_used"]
    assert res["pmtiles_bundled"] == 0
    assert res["hillshades_in_zim"] == 0
    assert res["mbtiles_bytes"] == 0

    with zipfile.ZipFile(out_zip, "r") as zf:
        names = set(zf.namelist())
        assert "MANIFEST/manifest.xml" in names
        assert "terrazim_mission.json" in names
        assert "mission_yosemite_pace.zim" in names
        assert "mission_yosemite_pace.kml" in names
        assert not any(n.endswith(".mbtiles") for n in names)

        m_meta = json.loads(zf.read("terrazim_mission.json").decode("utf-8"))
        assert m_meta["mode"] == "bullseye"
        assert len(m_meta["locations"]) == 2
        assert len(m_meta["rings"]) == 4
        assert m_meta["data_only"] is True
        assert m_meta["bundle_viewer"] is False

        zim_file = tmp_path / "extracted_data_only.zim"
        zim_file.write_bytes(zf.read("mission_yosemite_pace.zim"))
        arc = Archive(str(zim_file))
        assert arc.main_entry.get_item().path == "index.html"
        stub_html = bytes(arc.get_entry_by_path("index.html").get_item().content)
        assert len(stub_html) < 4096
        assert b"openmapzim_viewer/index.html" in stub_html
        assert not arc.has_entry_by_path("assets/app.js")
        # 0 .pmtiles & 0 hillshades inside .zim
        for i in range(arc.entry_count):
            p = arc.get_entry_by_id(i).path
            assert not p.endswith(".pmtiles")
            assert "hillshade" not in p.lower()

    # 2. Standalone .zim with bundle_viewer=True and mocked uhd_topup=True
    uhd_calls: list[tuple[int, int, int]] = []

    def mock_uhd_fetcher(z: int, x: int, y: int) -> bytes:
        uhd_calls.append((z, x, y))
        img = Image.new("RGB", (64, 64), (48, 120, 72))
        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=75)
        return buf.getvalue()

    out_zim = tmp_path / "standalone_bullseye.zim"
    res_zim = build_bullseye_package(
        locs[:1],
        out_zim,
        seed_zim=fx["seed_zim"],
        tiles_dir=fx["tiles_dir"],
        viewer_dir=fx["viewer_dir"],
        mission_name="Solo UHD",
        bundle_viewer=True,
        uhd_topup=True,
        uhd_fetcher=mock_uhd_fetcher,
    )
    assert out_zim.exists()
    assert res_zim["zim_path"] == str(out_zim)
    assert res_zim["uhd_tiles"] == len(uhd_calls) and len(uhd_calls) > 0
    assert res_zim["pmtiles_bundled"] == 0
    assert res_zim["hillshades_in_zim"] == 0

    arc2 = Archive(str(out_zim))
    assert arc2.has_entry_by_path("assets/app.js")
    assert arc2.has_entry_by_path("map-config.json")
    mc2 = json.loads(bytes(arc2.get_entry_by_path("map-config.json").get_item().content))
    assert "imagery" in mc2["sources"]
    uz, ux, uy = uhd_calls[0]
    assert arc2.has_entry_by_path(f"tiles/imagery/{uz}/{ux}/{uy}.webp")


def test_estimate_bullseye_within_10_pct_and_mbtiles_toggle(tmp_path: Path) -> None:
    if not PILOT_TILES_DIR.exists() or not PILOT_ZIM_PATH.exists():
        pytest.skip("Real Yosemite pilot ZIM/tiles not present")

    pois = PILOT_DIST_DIR / "data" / "backcountry_pois.geojson"
    locs = [
        {"lon": -119.63, "lat": 37.735, "role": "primary", "name": "El Cap"},
        {"lon": -119.58, "lat": 37.745, "role": "alternate", "name": "Yosemite Village"},
    ]

    for data_only, include_mbtiles in ((False, False), (True, False), (False, True), (True, True)):
        est = estimate_bullseye_slice(
            locs,
            seed_zim=PILOT_ZIM_PATH,
            tiles_dir=PILOT_TILES_DIR,
            pois_geojson_path=pois,
            viewer_dir=PILOT_DIST_DIR,
            data_only=data_only,
            include_mbtiles=include_mbtiles,
        )
        out_zip = tmp_path / f"yosemite_d{int(data_only)}_m{int(include_mbtiles)}.zip"
        res = build_bullseye_package(
            locs,
            out_zip,
            seed_zim=PILOT_ZIM_PATH,
            tiles_dir=PILOT_TILES_DIR,
            pois_geojson_path=pois,
            viewer_dir=PILOT_DIST_DIR,
            data_only=data_only,
            include_mbtiles=include_mbtiles,
        )
        rel_err = abs(est["estimated_zip_bytes"] - res["size_bytes"]) / res["size_bytes"]
        assert rel_err < 0.10, (
            f"Estimate error {rel_err:.2%} >= 10% for data_only={data_only}, include_mbtiles={include_mbtiles} "
            f"(est={est['estimated_zip_bytes']}, act={res['size_bytes']})"
        )
        assert res["dedup_saved_tiles"] > 0

        if include_mbtiles:
            with zipfile.ZipFile(out_zip, "r") as zf:
                mb_names = [n for n in zf.namelist() if n.endswith(".mbtiles")]
                assert len(mb_names) == 1
                mb_file = tmp_path / "check.mbtiles"
                mb_file.write_bytes(zf.read(mb_names[0]))
                conn = sqlite3.connect(str(mb_file))
                try:
                    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                    cnt = conn.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
                    assert cnt == res["base_tiles"] + res["lidar_tiles"]
                finally:
                    conn.close()


def test_estimate_bullseye_profile_model() -> None:
    prev_total = 0
    for n in (1, 2, 3, 4):
        prof = estimate_bullseye_profile(n, include_imagery=True, include_streetzim=True)
        assert prof["num_locations"] == n
        assert len(prof["rings"]) == 4
        assert [r["radius_mi"] for r in prof["rings"]] == [1, 5, 25, 100]
        assert prof["bullseye_total_bytes"] < prof["uniform_total_bytes"]
        assert prof["savings_pct"] > 99.0
        assert prof["bullseye_total_bytes"] > prev_total
        prev_total = prof["bullseye_total_bytes"]

    no_img = estimate_bullseye_profile(1, include_imagery=False, include_streetzim=False)
    with_img = estimate_bullseye_profile(1, include_imagery=True, include_streetzim=False)
    assert with_img["bullseye_total_bytes"] > no_img["bullseye_total_bytes"]
    assert no_img["bullseye_total_bytes"] < 100_000_000  # < 100 MB terrain-only single pin

    for bad_n in (0, 5, -1):
        with pytest.raises(ValueError):
            estimate_bullseye_profile(bad_n)


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def _site_server() -> Generator[str, None, None]:
    handler = functools.partial(_QuietHandler, directory=str(SITE_DIR))

    class ReusableServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with ReusableServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            httpd.shutdown()


def test_site_compare_and_storage_bullseye_e2e(_site_server: str) -> None:
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page: Page = context.new_page()

        def intercept_route(route: Route) -> None:
            url = route.request.url
            if (
                url.startswith("http://127.0.0.1:")
                or url.startswith("http://localhost:")
                or url.startswith("data:")
                or url.startswith("blob:")
            ):
                route.continue_()
            else:
                external_requests.append(url)
                route.abort()

        page.route("**/*", intercept_route)
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        for page_name in ("compare.html", "storage.html"):
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(f"{_site_server}/{page_name}", wait_until="networkidle")

            broken_imgs = page.evaluate(
                """() => Array.from(document.images)
                    .filter(img => !img.complete || img.naturalWidth === 0)
                    .map(img => img.getAttribute('src'))"""
            )
            assert broken_imgs == [], f"{page_name} broken images: {broken_imgs}"

            overflow_desktop = page.evaluate(
                "() => document.documentElement.scrollWidth > window.innerWidth"
            )
            assert overflow_desktop is False, f"{page_name} overflows horizontally on desktop"

            page.wait_for_function("() => document.getElementById('bullseye-rings').children.length === 4")
            size_1 = page.locator("#bullseye-total-size").inner_text()
            assert "GB" in size_1
            assert "% smaller" in page.locator("#bullseye-savings").inner_text()

            page.locator('[data-pace-count="4"]').click()
            assert "325,468 km²" in page.locator("#bullseye-area").inner_text()
            size_4 = page.locator("#bullseye-total-size").inner_text()
            assert size_4 != size_1

            page.locator("#bullseye-include-imagery").uncheck()
            page.locator("#bullseye-include-streetzim").uncheck()
            terrain_only_4 = page.locator("#bullseye-total-size").inner_text()
            assert "MB" in terrain_only_4

            # Mobile 390x844
            page.set_viewport_size({"width": 390, "height": 844})
            overflow_mobile = page.evaluate(
                "() => document.documentElement.scrollWidth > window.innerWidth"
            )
            assert overflow_mobile is False, f"{page_name} overflows horizontally on mobile"

        browser.close()

    assert external_requests == [], f"External requests found: {external_requests}"
    assert console_errors == [], f"Console errors found: {console_errors}"
    assert page_errors == [], f"Page errors found: {page_errors}"
