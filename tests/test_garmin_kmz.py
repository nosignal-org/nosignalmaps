"""Tests for Garmin Custom Maps (.kmz) exporter, HTTP API endpoints, and CLI (GW-01..GW-09)."""

from __future__ import annotations

import io
import json
from pathlib import Path
import struct
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from click.testing import CliRunner
from libzim.writer import Compression, Creator, Hint, Item, StringProvider
import mercantile
import numpy as np
from PIL import Image
import pytest

from terrazim.cli import main as cli_main
from terrazim.mission import estimate_garmin_kmz, export_garmin_kmz
from terrazim.mission.garmin_kmz import (
    GARMIN_MAX_TILE_BYTES,
    GARMIN_MAX_TILE_PX,
    GARMIN_PROFILES,
    GARMIN_TARGET_FOLDER,
    is_baseline_jpeg,
)
from terrazim.mission.server import MissionServerConfig, create_mission_server

KML_NS = {"kml": "http://www.opengis.net/kml/2.2"}

# Generic mountain test coordinates (no site/homelab labels)
TEST_Z = 12
TEST_TX = 686
TEST_TY = 1581


def _encode_terrain_rgb(elev_m: np.ndarray) -> np.ndarray:
    """Encode elevation array (meters) into Terrain-RGB uint8 RGBA."""
    val = np.clip(np.rint((elev_m + 10000.0) * 10.0), 0, 16777215).astype(np.uint32)
    r = ((val >> 16) & 0xFF).astype(np.uint8)
    g = ((val >> 8) & 0xFF).astype(np.uint8)
    b = (val & 0xFF).astype(np.uint8)
    a = np.full(elev_m.shape, 255, dtype=np.uint8)
    return np.stack([r, g, b, a], axis=-1)


def _make_sloped_dem(size: int = 256) -> np.ndarray:
    """Create synthetic ridge DEM spanning ~1200m..2400m with steep slopes (>35 deg)."""
    yy, xx = np.mgrid[0:size, 0:size]
    nx = (xx - size * 0.5) / (size * 0.5)
    ny = (yy - size * 0.5) / (size * 0.5)
    ridge = np.exp(-(nx * nx * 6.0 + ny * ny * 1.8)) * 900.0
    slope = (nx + 1.0) * 350.0 + np.sin(xx / 9.0) * 80.0
    return 1200.0 + ridge + slope


def _tile_bbox(z: int, x: int, y: int) -> list[float]:
    b = mercantile.bounds(x, y, z)
    return [b.west, b.south, b.east, b.north]


def _make_synthetic_tile_dir(root: Path, *, z: int = TEST_Z, xs: range | None = None, ys: range | None = None) -> tuple[Path, list[float]]:
    """Populate terrain-base (WebP/PNG) and imagery (PNG) tiles."""
    txs = xs if xs is not None else range(TEST_TX, TEST_TX + 2)
    tys = ys if ys is not None else range(TEST_TY, TEST_TY + 2)
    dem = _make_sloped_dem(256)
    trgb = _encode_terrain_rgb(dem)

    terrain_dir = root / "terrain-base"
    imagery_dir = root / "imagery"

    west, south, east, north = 180.0, 90.0, -180.0, -90.0
    for x in txs:
        for y in tys:
            tb = mercantile.bounds(x, y, z)
            west = min(west, tb.west)
            south = min(south, tb.south)
            east = max(east, tb.east)
            north = max(north, tb.north)

            tp = terrain_dir / str(z) / str(x) / f"{y}.webp"
            tp.parent.mkdir(parents=True, exist_ok=True)
            Image.fromarray(trgb, mode="RGBA").save(tp, format="WEBP", lossless=True)

            # Distinct RGB pattern for imagery mode (rich green/blue/amber gradient)
            yy, xx = np.mgrid[0:256, 0:256]
            rgb = np.stack(
                [
                    ((xx * 1.0) % 256).astype(np.uint8),
                    ((yy * 1.0) % 256).astype(np.uint8),
                    (((xx + yy) * 0.5) % 256).astype(np.uint8),
                ],
                axis=-1,
            )
            ip = imagery_dir / str(z) / str(x) / f"{y}.png"
            ip.parent.mkdir(parents=True, exist_ok=True)
            Image.fromarray(rgb, mode="RGB").save(ip, format="PNG")

    # Inset slightly to stay strictly within those 2x2 tiles
    pad_lon = (east - west) * 0.05
    pad_lat = (north - south) * 0.05
    bbox = [west + pad_lon, south + pad_lat, east - pad_lon, north - pad_lat]
    return root, bbox


class _MemItem(Item):
    def __init__(self, path: str, data: bytes, mimetype: str) -> None:
        super().__init__()
        self._path = path
        self._data = data
        self._mimetype = mimetype

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._path

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {Hint.COMPRESS: 0}


def _make_synthetic_zim(zim_path: Path, z: int = TEST_Z, x: int = TEST_TX, y: int = TEST_TY) -> list[float]:
    """Create a tiny .zim archive containing one Terrain-RGB PNG and one imagery RGB PNG."""
    dem = _make_sloped_dem(256)
    trgb = _encode_terrain_rgb(dem)
    t_buf = io.BytesIO()
    Image.fromarray(trgb, mode="RGBA").save(t_buf, format="PNG")

    yy, xx = np.mgrid[0:256, 0:256]
    sat = np.stack(
        [
            np.full((256, 256), 60, dtype=np.uint8),
            ((yy * 0.8 + 40) % 256).astype(np.uint8),
            ((xx * 0.6 + 80) % 256).astype(np.uint8),
        ],
        axis=-1,
    )
    i_buf = io.BytesIO()
    Image.fromarray(sat, mode="RGB").save(i_buf, format="PNG")

    zim_path.parent.mkdir(parents=True, exist_ok=True)
    with Creator(str(zim_path)).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "synthetic_test_map")
        creator.add_metadata("Title", "Synthetic Test Map")
        creator.add_item(_MemItem("index.html", b"<html></html>", "text/html"))
        creator.add_item(_MemItem(f"tiles/terrain-base/{z}/{x}/{y}.png", t_buf.getvalue(), "image/png"))
        creator.add_item(_MemItem(f"tiles/imagery/{z}/{x}/{y}.png", i_buf.getvalue(), "image/png"))

    tb = mercantile.bounds(x, y, z)
    dx = (tb.east - tb.west) * 0.1
    dy = (tb.north - tb.south) * 0.1
    return [tb.west + dx, tb.south + dy, tb.east - dx, tb.north - dy]


def _extract_jpeg_markers(data: bytes) -> list[int]:
    """Return JPEG marker bytes (second byte of 0xFFxx) up to SOS."""
    assert data[:2] == b"\xff\xd8", "Missing JPEG SOI marker"
    markers: list[int] = []
    pos = 2
    n = len(data)
    while pos < n:
        if data[pos] != 0xFF:
            break
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        markers.append(marker)
        if marker in (0xD9, 0xDA):  # EOI or SOS
            break
        if marker in (0x01,) or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > n:
            break
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        pos += seg_len
    return markers


def _start_test_server(config: MissionServerConfig):
    server = create_mission_server(host="127.0.0.1", port=0, config=config)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _http_post_json(url: str, payload: dict) -> tuple[int, dict[str, str], bytes]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        return exc.code, hdrs, exc.read()


# --- GW-01: Device profiles & hard caps ---


def test_gw01_device_profiles_and_caps() -> None:
    assert GARMIN_PROFILES["watch"]["max_tiles"] == 100
    assert GARMIN_PROFILES["watch"]["max_px"] == 1024
    assert GARMIN_PROFILES["watch"]["max_tile_bytes"] == 3_000_000
    assert GARMIN_PROFILES["handheld"]["max_tiles"] == 500
    assert GARMIN_PROFILES["handheld"]["max_px"] == 1024
    assert GARMIN_PROFILES["handheld"]["max_tile_bytes"] == 3_000_000
    assert GARMIN_MAX_TILE_PX == 1024
    assert GARMIN_MAX_TILE_BYTES == 3_000_000
    assert GARMIN_TARGET_FOLDER == "GARMIN/CustomMaps/"

    # Oversized pixel request gets clamped to max_px=1024
    bbox = _tile_bbox(TEST_Z, TEST_TX, TEST_TY)
    est = estimate_garmin_kmz(bbox, profile="watch", mode="hillshade", requested_zoom=TEST_Z, tile_px=4096)
    assert est["max_px"] == 1024
    assert est["tile_px"] == 1024
    assert est["max_tiles"] == 100
    assert est["target_folder"] == "GARMIN/CustomMaps/"

    est_hh = estimate_garmin_kmz(bbox, profile="handheld", mode="hillshade", requested_zoom=TEST_Z)
    assert est_hh["max_tiles"] == 500


# --- GW-02: Baseline non-progressive JPEG verification ---


def test_gw02_baseline_non_progressive_jpeg(tmp_path: Path) -> None:
    tiles_dir, bbox = _make_synthetic_tile_dir(tmp_path / "tiles")
    out_kmz = tmp_path / "watch_baseline.kmz"
    res = export_garmin_kmz(
        bbox,
        out_kmz,
        profile="watch",
        mode="hillshade",
        requested_zoom=TEST_Z,
        tile_px=512,
        tiles_dir=tiles_dir,
    )
    assert out_kmz.is_file()
    assert res["tile_count"] >= 1

    with zipfile.ZipFile(out_kmz, "r") as zf:
        jpegs = [n for n in zf.namelist() if n.startswith("files/") and n.endswith(".jpg")]
        assert len(jpegs) == res["tile_count"]
        for name in jpegs:
            raw = zf.read(name)
            assert len(raw) <= 3_000_000
            markers = _extract_jpeg_markers(raw)
            assert 0xC0 in markers, f"{name} missing baseline SOF0 (0xFFC0) marker"
            assert 0xC2 not in markers, f"{name} unexpectedly contains progressive SOF2 (0xFFC2) marker"
            assert is_baseline_jpeg(raw) is True
            with Image.open(io.BytesIO(raw)) as im:
                assert im.format == "JPEG"
                assert im.width <= 1024
                assert im.height <= 1024

    # Verify is_baseline_jpeg rejects progressive JPEG
    prog_buf = io.BytesIO()
    Image.new("RGB", (64, 64), (100, 120, 140)).save(prog_buf, format="JPEG", progressive=True)
    assert is_baseline_jpeg(prog_buf.getvalue()) is False


# --- GW-03: Valid KMZ ZIP + doc.kml GroundOverlay LatLonBox & drawOrder ---


def test_gw03_valid_kmz_and_doc_kml_latlonbox(tmp_path: Path) -> None:
    tiles_dir, bbox = _make_synthetic_tile_dir(tmp_path / "tiles")
    out_kmz = tmp_path / "overlay.kmz"
    res = export_garmin_kmz(
        bbox,
        out_kmz,
        profile="watch",
        mode="hillshade",
        requested_zoom=TEST_Z,
        draw_order=72,
        tiles_dir=tiles_dir,
    )
    assert res["draw_order"] == 72

    with zipfile.ZipFile(out_kmz, "r") as zf:
        names = set(zf.namelist())
        assert "doc.kml" in names
        kml_root = ET.fromstring(zf.read("doc.kml"))
        overlays = kml_root.findall(".//kml:GroundOverlay", KML_NS)
        assert len(overlays) == res["tile_count"]

        for ov in overlays:
            draw_el = ov.find("kml:drawOrder", KML_NS)
            assert draw_el is not None and draw_el.text == "72"

            href_el = ov.find("kml:Icon/kml:href", KML_NS)
            assert href_el is not None and href_el.text in names
            assert href_el.text.startswith("files/") and href_el.text.endswith(".jpg")

            box_el = ov.find("kml:LatLonBox", KML_NS)
            assert box_el is not None
            north = float(box_el.findtext("kml:north", namespaces=KML_NS) or "nan")
            south = float(box_el.findtext("kml:south", namespaces=KML_NS) or "nan")
            east = float(box_el.findtext("kml:east", namespaces=KML_NS) or "nan")
            west = float(box_el.findtext("kml:west", namespaces=KML_NS) or "nan")
            assert -90.0 <= south < north <= 90.0
            assert -180.0 <= west < east <= 180.0

        # Check exact bounds for tile (TEST_Z, TEST_TX, TEST_TY)
        expected_href = f"files/tile_z{TEST_Z}_x{TEST_TX}_y{TEST_TY}.jpg"
        target_ov = next(
            ov for ov in overlays if ov.findtext("kml:Icon/kml:href", namespaces=KML_NS) == expected_href
        )
        tb = mercantile.bounds(TEST_TX, TEST_TY, TEST_Z)
        box_el = target_ov.find("kml:LatLonBox", KML_NS)
        assert box_el is not None
        assert float(box_el.findtext("kml:north", namespaces=KML_NS) or 0) == pytest.approx(tb.north, abs=1e-6)
        assert float(box_el.findtext("kml:south", namespaces=KML_NS) or 0) == pytest.approx(tb.south, abs=1e-6)
        assert float(box_el.findtext("kml:east", namespaces=KML_NS) or 0) == pytest.approx(tb.east, abs=1e-6)
        assert float(box_el.findtext("kml:west", namespaces=KML_NS) or 0) == pytest.approx(tb.west, abs=1e-6)


# --- GW-04: Auto-zoom downscaling when AOI exceeds max_tiles ---


def test_gw04_auto_zoom_downscaling_watch_vs_handheld() -> None:
    # ~2 deg x 2 deg bbox at z13 has thousands of tiles -> must auto-downscale
    large_bbox = [-121.0, 36.5, -119.0, 38.5]

    est_watch = estimate_garmin_kmz(large_bbox, profile="watch", mode="hillshade", requested_zoom=13)
    assert est_watch["requested_zoom"] == 13
    assert est_watch["effective_zoom"] < 13
    assert est_watch["zoom_downscaled"] is True
    assert 1 <= est_watch["tile_count"] <= 100
    assert est_watch["fits_device"] is True

    est_handheld = estimate_garmin_kmz(large_bbox, profile="handheld", mode="hillshade", requested_zoom=13)
    assert est_handheld["requested_zoom"] == 13
    assert est_handheld["effective_zoom"] < 13
    assert est_handheld["effective_zoom"] >= est_watch["effective_zoom"]
    assert 1 <= est_handheld["tile_count"] <= 500
    assert est_handheld["fits_device"] is True
    assert est_handheld["max_tiles"] == 500


# --- GW-05: Render modes (hillshade, slope, imagery) from tile dir & .zim ---


def test_gw05_modes_from_tile_dir_and_zim(tmp_path: Path) -> None:
    tiles_dir, bbox = _make_synthetic_tile_dir(tmp_path / "tiles")
    mode_samples: dict[str, np.ndarray] = {}

    for mode in ("hillshade", "slope", "imagery"):
        out = tmp_path / f"dir_{mode}.kmz"
        res = export_garmin_kmz(
            bbox,
            out,
            profile="watch",
            mode=mode,
            requested_zoom=TEST_Z,
            tile_px=256,
            tiles_dir=tiles_dir,
        )
        assert res["mode"] == mode
        assert res["tiles_with_data"] == res["tile_count"]
        with zipfile.ZipFile(out, "r") as zf:
            first_jpg = next(n for n in sorted(zf.namelist()) if n.startswith("files/"))
            raw = zf.read(first_jpg)
            assert is_baseline_jpeg(raw)
            with Image.open(io.BytesIO(raw)) as im:
                arr = np.asarray(im.convert("RGB"), dtype=np.float32)
                assert arr.shape == (256, 256, 3)
                assert float(arr.std()) > 5.0
                mode_samples[mode] = arr

    # Ensure each render mode produces visibly distinct pixels
    assert float(np.abs(mode_samples["hillshade"] - mode_samples["slope"]).mean()) > 10.0
    assert float(np.abs(mode_samples["hillshade"] - mode_samples["imagery"]).mean()) > 10.0
    assert float(np.abs(mode_samples["slope"] - mode_samples["imagery"]).mean()) > 10.0

    # Verify reading directly from a .zim archive (no tile dir)
    zim_path = tmp_path / "sample.zim"
    zim_bbox = _make_synthetic_zim(zim_path)
    for mode in ("hillshade", "slope", "imagery"):
        out = tmp_path / f"zim_{mode}.kmz"
        res = export_garmin_kmz(
            zim_bbox,
            out,
            profile="watch",
            mode=mode,
            requested_zoom=TEST_Z,
            tile_px=256,
            zim_path=zim_path,
        )
        assert res["tile_count"] == 1
        assert res["tiles_with_data"] == 1
        with zipfile.ZipFile(out, "r") as zf:
            jpg_name = next(n for n in zf.namelist() if n.startswith("files/"))
            assert is_baseline_jpeg(zf.read(jpg_name))


# --- GW-06: POST /api/mission/garmin-kmz/estimate ---


def test_gw06_api_estimate_endpoint(tmp_path: Path) -> None:
    tiles_dir, bbox = _make_synthetic_tile_dir(tmp_path / "tiles")
    cfg = MissionServerConfig(tiles_dir=tiles_dir, cache_dir=tmp_path / "cache")
    server, base_url = _start_test_server(cfg)
    try:
        status, hdrs, raw = _http_post_json(
            f"{base_url}/api/mission/garmin-kmz/estimate",
            {
                "bbox": bbox,
                "profile": "watch",
                "mode": "slope",
                "zoom": TEST_Z,
                "draw_order": 60,
            },
        )
        assert status == 200
        assert "application/json" in hdrs.get("content-type", "")
        data = json.loads(raw.decode("utf-8"))
        assert data["profile"] == "watch"
        assert data["mode"] == "slope"
        assert data["tile_count"] == 4
        assert data["max_tiles"] == 100
        assert data["effective_zoom"] == TEST_Z
        assert data["estimated_bytes"] > 0
        assert data["fits_device"] is True
        assert data["target_folder"] == "GARMIN/CustomMaps/"
        assert data["draw_order"] == 60
    finally:
        server.shutdown()
        server.server_close()


# --- GW-07: POST /api/mission/garmin-kmz ---


def test_gw07_api_export_endpoint(tmp_path: Path) -> None:
    tiles_dir, bbox = _make_synthetic_tile_dir(tmp_path / "tiles")
    cfg = MissionServerConfig(tiles_dir=tiles_dir, cache_dir=tmp_path / "cache")
    server, base_url = _start_test_server(cfg)
    try:
        status, hdrs, body = _http_post_json(
            f"{base_url}/api/mission/garmin-kmz",
            {
                "bbox": bbox,
                "profile": "watch",
                "mode": "hillshade",
                "zoom": TEST_Z,
                "draw_order": 55,
                "tile_px": 256,
            },
        )
        assert status == 200
        assert hdrs.get("content-type", "").startswith("application/vnd.google-earth.kmz")
        assert hdrs.get("x-nosignal-garmin-tiles") == "4"
        assert hdrs.get("x-nosignal-garmin-zoom") == str(TEST_Z)
        assert hdrs.get("x-nosignal-garmin-profile") == "watch"

        with zipfile.ZipFile(io.BytesIO(body), "r") as zf:
            assert "doc.kml" in zf.namelist()
            jpegs = [n for n in zf.namelist() if n.startswith("files/") and n.endswith(".jpg")]
            assert len(jpegs) == 4
            for name in jpegs:
                assert is_baseline_jpeg(zf.read(name))
    finally:
        server.shutdown()
        server.server_close()


# --- GW-08: CLI command `terrazim export-garmin-kmz` ---


def test_gw08_cli_export_garmin_kmz(tmp_path: Path) -> None:
    tiles_dir, bbox = _make_synthetic_tile_dir(tmp_path / "tiles")
    out_kmz = tmp_path / "cli_out.kmz"
    bbox_str = ",".join(f"{v:.6f}" for v in bbox)

    runner = CliRunner()
    result = runner.invoke(
        cli_main,
        [
            "export-garmin-kmz",
            "--bbox",
            bbox_str,
            "--output",
            str(out_kmz),
            "--profile",
            "handheld",
            "--mode",
            "imagery",
            "--zoom",
            str(TEST_Z),
            "--draw-order",
            "45",
            "--tile-px",
            "256",
            "--tiles-dir",
            str(tiles_dir),
        ],
    )
    assert result.exit_code == 0, f"CLI failed: {result.output}"
    payload = json.loads(result.output)
    assert payload["profile"] == "handheld"
    assert payload["mode"] == "imagery"
    assert payload["max_tiles"] == 500
    assert payload["draw_order"] == 45
    assert payload["target_folder"] == "GARMIN/CustomMaps/"
    assert out_kmz.is_file()
    with zipfile.ZipFile(out_kmz, "r") as zf:
        assert "doc.kml" in zf.namelist()
        jpegs = [n for n in zf.namelist() if n.startswith("files/") and n.endswith(".jpg")]
        assert len(jpegs) == payload["tile_count"]
        assert all(is_baseline_jpeg(zf.read(n)) for n in jpegs)


# --- GW-09: Invalid bbox / profile / mode error handling ---


def test_gw09_invalid_inputs_error_handling(tmp_path: Path) -> None:
    valid_bbox = _tile_bbox(TEST_Z, TEST_TX, TEST_TY)

    for bad_bbox in (
        [-119.0, 37.0, -120.0, 38.0],  # inverted lon
        [-120.0, 38.0, -119.0, 37.0],  # inverted lat
        [-200.0, 37.0, -119.0, 38.0],  # out of range
        [-120.0, 37.0, -119.0],  # wrong length
        [float("nan"), 37.0, -119.0, 38.0],  # non-finite
    ):
        with pytest.raises(ValueError):
            estimate_garmin_kmz(bad_bbox, profile="watch", mode="hillshade")

    with pytest.raises(ValueError, match="profile"):
        estimate_garmin_kmz(valid_bbox, profile="smartwatch", mode="hillshade")

    with pytest.raises(ValueError, match="mode"):
        estimate_garmin_kmz(valid_bbox, profile="watch", mode="thermal")

    with pytest.raises(ValueError, match="draw_order"):
        estimate_garmin_kmz(valid_bbox, profile="watch", mode="hillshade", draw_order=150)

    # HTTP API returns 400 on invalid inputs
    cfg = MissionServerConfig(tiles_dir=tmp_path / "empty_tiles", cache_dir=tmp_path / "cache")
    server, base_url = _start_test_server(cfg)
    try:
        for bad_payload in (
            {"bbox": [-119.0, 37.0, -120.0, 38.0], "profile": "watch", "mode": "hillshade"},
            {"bbox": valid_bbox, "profile": "unknown", "mode": "hillshade"},
            {"bbox": valid_bbox, "profile": "watch", "mode": "vector"},
            {"profile": "watch", "mode": "hillshade"},  # missing bbox
        ):
            status_est, _, _ = _http_post_json(f"{base_url}/api/mission/garmin-kmz/estimate", bad_payload)
            assert status_est == 400, f"Expected 400 for estimate {bad_payload}"
            status_exp, _, _ = _http_post_json(f"{base_url}/api/mission/garmin-kmz", bad_payload)
            assert status_exp == 400, f"Expected 400 for export {bad_payload}"
    finally:
        server.shutdown()
        server.server_close()
