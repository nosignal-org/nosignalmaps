"""Tests for TerraZIM Mission Slicer, shaded MBTiles, TAK Marti client, and Mission HTTP API."""

from __future__ import annotations

import ast
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import threading
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from click.testing import CliRunner
from libzim.reader import Archive
import pytest
from shapely.geometry import box

from terrazim.cli import main as cli_main
from terrazim.config import PILOT_DIST_DIR, PILOT_TILES_DIR, PILOT_ZIM_PATH
from terrazim.mission.server import MissionServerConfig, create_mission_server
from terrazim.mission.slicer import (
    VALID_RENDER_MODES,
    build_mission_kml,
    build_tak_manifest_xml,
    build_tak_mission_package,
    estimate_mission_package,
    parse_mission_geometry,
    render_shaded_mbtiles,
    select_intersecting_tiles,
)
from terrazim.mission.tak_client import TakMartiClient, TakServerConfig

EL_CAPITAN_BBOX = [-119.645, 37.725, -119.615, 37.745]


def test_slicer_has_zero_gdal_rasterio_imports() -> None:
    slicer_path = Path(__file__).resolve().parents[1] / "terrazim" / "mission" / "slicer.py"
    tree = ast.parse(slicer_path.read_text(encoding="utf-8"))
    forbidden = {"gdal", "osgeo", "rasterio", "pyproj", "fiona"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0].lower())
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0].lower())
    assert not (imported & forbidden), f"Forbidden GIS C-extension imports found: {imported & forbidden}"


def test_parse_mission_geometry_variants_and_errors() -> None:
    g_bbox = parse_mission_geometry(EL_CAPITAN_BBOX)
    assert g_bbox.bounds == pytest.approx(tuple(EL_CAPITAN_BBOX))

    poly_gj = {
        "type": "Polygon",
        "coordinates": [
            [
                [-119.645, 37.725],
                [-119.615, 37.725],
                [-119.615, 37.745],
                [-119.645, 37.745],
                [-119.645, 37.725],
            ]
        ],
    }
    assert parse_mission_geometry(poly_gj).equals(g_bbox)

    feat_gj = {"type": "Feature", "properties": {"name": "El Cap"}, "geometry": poly_gj}
    assert parse_mission_geometry(feat_gj).equals(g_bbox)

    fc_gj = {"type": "FeatureCollection", "features": [feat_gj]}
    assert parse_mission_geometry(fc_gj).equals(g_bbox)

    mp_gj = {"type": "MultiPolygon", "coordinates": [poly_gj["coordinates"]]}
    assert parse_mission_geometry(mp_gj).area == pytest.approx(g_bbox.area)

    # Self-intersecting bowtie polygon repaired via buffer(0)
    bowtie = {
        "type": "Polygon",
        "coordinates": [
            [
                [-119.64, 37.73],
                [-119.62, 37.74],
                [-119.62, 37.73],
                [-119.64, 37.74],
                [-119.64, 37.73],
            ]
        ],
    }
    repaired = parse_mission_geometry(bowtie)
    assert repaired.is_valid
    assert repaired.area > 0

    for bad in (
        [-119.60, 37.725, -119.645, 37.745],  # inverted lon
        [-119.645, 37.725, -119.615],  # wrong len
        [-200.0, 37.725, -119.615, 37.745],  # out of WGS84
        {"type": "Point", "coordinates": [-119.63, 37.73]},
        {"type": "FeatureCollection", "features": []},
        {},
    ):
        with pytest.raises(ValueError):
            parse_mission_geometry(bad)


def test_el_capitan_slice_full_yosemite_package(tmp_path: Path) -> None:
    if not PILOT_TILES_DIR.exists():
        pytest.skip("Real Yosemite tiles not present in dist/yosemite/tiles")

    pois_path = PILOT_DIST_DIR / "data" / "backcountry_pois.geojson"
    poly = parse_mission_geometry(EL_CAPITAN_BBOX)
    selected = select_intersecting_tiles(poly, PILOT_TILES_DIR)
    assert len(selected["terrain-base"]) > 0
    assert len(selected["terrain-lidar"]) > 0
    assert all(8 <= z <= 13 for z, _, _, _ in selected["terrain-base"])
    assert all(14 <= z <= 15 for z, _, _, _ in selected["terrain-lidar"])

    est = estimate_mission_package(EL_CAPITAN_BBOX, PILOT_TILES_DIR, pois_geojson_path=pois_path)
    assert est["tile_count"] == len(selected["terrain-base"]) + len(selected["terrain-lidar"])
    assert est["base_tiles"] == len(selected["terrain-base"])
    assert est["lidar_tiles"] == len(selected["terrain-lidar"])
    assert est["poi_count"] >= 1
    assert 3.0 < est["area_km2"] < 15.0
    assert est["estimated_zim_bytes"] > 0
    assert est["estimated_mbtiles_bytes"] > 0
    assert est["estimated_zip_bytes"] > 0
    assert est["bounds"] == pytest.approx(EL_CAPITAN_BBOX)

    out_zip = tmp_path / "el_capitan_mission.zip"
    res = build_tak_mission_package(
        EL_CAPITAN_BBOX,
        PILOT_TILES_DIR,
        out_zip,
        mission_name="El Capitan Rescue",
        pois_geojson_path=pois_path,
        render_mode="topo_sun",
    )
    assert out_zip.exists()
    assert res["tile_count"] == est["tile_count"]
    assert res["zim_bytes"] > 0
    assert res["mbtiles_bytes"] > 0
    assert res["kml_bytes"] > 0
    assert res["poi_count"] >= 1
    assert res["sha256"] == hashlib.sha256(out_zip.read_bytes()).hexdigest()

    # Verify ZIP contents
    with zipfile.ZipFile(out_zip, "r") as zf:
        names = set(zf.namelist())
        assert "MANIFEST/manifest.xml" in names
        assert "mission_el_capitan_rescue.zim" in names
        assert "mission_el_capitan_rescue.mbtiles" in names
        assert "mission_el_capitan_rescue.kml" in names
        assert "terrazim_mission.json" in names

        # 1. Verify TAK Manifest XML
        manifest_xml = zf.read("MANIFEST/manifest.xml").decode("utf-8")
        m_root = ET.fromstring(manifest_xml)
        assert m_root.tag == "MissionPackageManifest"
        assert m_root.attrib.get("version") == "2"
        cfg_params = {p.attrib["name"]: p.attrib["value"] for p in m_root.findall("./Configuration/Parameter")}
        assert cfg_params["name"] == "El Capitan Rescue"
        assert cfg_params["onReceiveImport"] == "true"
        assert cfg_params["onReceiveDelete"] == "false"
        zip_entries = {c.attrib["zipEntry"] for c in m_root.findall("./Contents/Content")}
        assert "mission_el_capitan_rescue.mbtiles" in zip_entries
        assert "mission_el_capitan_rescue.kml" in zip_entries
        assert "mission_el_capitan_rescue.zim" in zip_entries

        # 2. Verify KML
        kml_text = zf.read("mission_el_capitan_rescue.kml").decode("utf-8")
        assert "<Polygon>" in kml_text
        assert "<Placemark>" in kml_text
        assert "El Capitan" in kml_text
        kml_root = ET.fromstring(kml_text)
        assert kml_root.tag.endswith("kml")

        # 3. Verify MBTiles SQLite3 integrity, TMS y flip, and PNG magic bytes
        mbtiles_file = tmp_path / "extracted.mbtiles"
        mbtiles_file.write_bytes(zf.read("mission_el_capitan_rescue.mbtiles"))
        conn = sqlite3.connect(str(mbtiles_file))
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            assert integrity == "ok"
            meta = dict(conn.execute("SELECT name, value FROM metadata").fetchall())
            assert meta["format"] == "png"
            assert meta["name"] == "El Capitan Rescue"
            rows = conn.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles").fetchall()
            assert len(rows) == res["tile_count"]
            expected_tms = {(z, x, (1 << z) - 1 - y) for z, x, y, _ in selected["terrain-base"] + selected["terrain-lidar"]}
            actual_tms = {(r[0], r[1], r[2]) for r in rows}
            assert actual_tms == expected_tms
            for _, _, _, blob in rows:
                assert bytes(blob).startswith(b"\x89PNG\r\n\x1a\n")
        finally:
            conn.close()

        # 4. Verify ZIM archive is valid & smaller / fewer tiles than full Yosemite ZIM
        zim_file = tmp_path / "extracted.zim"
        zim_file.write_bytes(zf.read("mission_el_capitan_rescue.zim"))
        slice_arc = Archive(str(zim_file))
        assert slice_arc.main_entry.get_item().path == "index.html"
        assert slice_arc.has_entry_by_path("map-config.json")
        slice_cfg = json.loads(bytes(slice_arc.get_entry_by_path("map-config.json").get_item().content))
        assert slice_cfg["bounds"] == pytest.approx(EL_CAPITAN_BBOX)
        assert slice_arc.has_entry_by_path("data/backcountry_pois.geojson")

        if PILOT_ZIM_PATH.exists():
            full_arc = Archive(str(PILOT_ZIM_PATH))
            assert zim_file.stat().st_size < PILOT_ZIM_PATH.stat().st_size
            assert slice_arc.all_entry_count < full_arc.all_entry_count


def test_render_shaded_mbtiles_all_modes(tmp_path: Path) -> None:
    if not PILOT_TILES_DIR.exists():
        pytest.skip("Real Yosemite tiles not present in dist/yosemite/tiles")

    poly = parse_mission_geometry(EL_CAPITAN_BBOX)
    selected = select_intersecting_tiles(poly, PILOT_TILES_DIR, min_zoom=14, max_zoom=14)
    sample_tiles = selected["terrain-lidar"][:2]
    assert len(sample_tiles) >= 1

    rendered_blobs: dict[str, bytes] = {}
    for mode in VALID_RENDER_MODES:
        out_mb = tmp_path / f"mode_{mode}.mbtiles"
        render_shaded_mbtiles(
            sample_tiles,
            out_mb,
            render_mode=mode,
            mission_name=f"Mode {mode}",
            bounds=EL_CAPITAN_BBOX,
        )
        conn = sqlite3.connect(str(out_mb))
        try:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            row = conn.execute("SELECT tile_data FROM tiles LIMIT 1").fetchone()
            assert row is not None
            blob = bytes(row[0])
            assert blob.startswith(b"\x89PNG\r\n\x1a\n")
            rendered_blobs[mode] = blob
        finally:
            conn.close()

    # Every mode should produce visually distinct PNG bytes
    assert len(set(rendered_blobs.values())) == len(VALID_RENDER_MODES)


def test_mission_http_api_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if not PILOT_TILES_DIR.exists():
        pytest.skip("Real Yosemite tiles not present in dist/yosemite/tiles")

    monkeypatch.delenv("TAK_SERVER_URL", raising=False)
    pois_path = PILOT_DIST_DIR / "data" / "backcountry_pois.geojson"
    cfg = MissionServerConfig(
        tiles_dir=PILOT_TILES_DIR,
        pois_geojson_path=pois_path,
        viewer_dir=PILOT_DIST_DIR,
        max_tiles=250,
        workers=2,
    )
    server = create_mission_server("127.0.0.1", 0, config=cfg)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    try:
        # 1. Health check
        with urllib.request.urlopen(f"{base}/api/mission/health", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"
            health = json.loads(resp.read().decode("utf-8"))
            assert health["status"] == "ok"
            assert health["tiles_available"] is True
            assert health["tak_configured"] is False

        # 2. Estimate
        req_est = urllib.request.Request(
            f"{base}/api/mission/estimate",
            data=json.dumps({"bbox": EL_CAPITAN_BBOX}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_est, timeout=10) as resp:
            assert resp.status == 200
            est = json.loads(resp.read().decode("utf-8"))
            assert est["tile_count"] > 0
            assert est["within_limit"] is True

        # 3. Slice
        req_slice = urllib.request.Request(
            f"{base}/api/mission/slice",
            data=json.dumps(
                {
                    "bbox": EL_CAPITAN_BBOX,
                    "mission_name": "El Cap API",
                    "render_mode": "slope_grade",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_slice, timeout=30) as resp:
            assert resp.status == 200
            assert resp.headers.get("Content-Type") == "application/zip"
            assert 'filename="terrazim_el_cap_api_mission.zip"' in (resp.headers.get("Content-Disposition") or "")
            assert int(resp.headers["X-TerraZIM-Tiles"]) == est["tile_count"]
            assert int(resp.headers["X-TerraZIM-Zim-Bytes"]) > 0
            assert int(resp.headers["X-TerraZIM-Mbtiles-Bytes"]) > 0
            zip_bytes = resp.read()
            assert resp.headers["X-TerraZIM-Sha256"] == hashlib.sha256(zip_bytes).hexdigest()
            with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                assert "MANIFEST/manifest.xml" in zf.namelist()
                assert "mission_el_cap_api.mbtiles" in zf.namelist()

        # 4. Zero overlap -> 400
        req_empty = urllib.request.Request(
            f"{base}/api/mission/slice",
            data=json.dumps({"bbox": [0.0, 0.0, 0.05, 0.05]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_empty, timeout=5)
        assert exc_info.value.code == 400

        # 5. Oversized AOI (> max_tiles=250? Full Yosemite is 236 tiles, so let's test invalid geometry 400 + a max_tiles=5 server check)
        req_bad = urllib.request.Request(
            f"{base}/api/mission/slice",
            data=json.dumps({"bbox": [10.0, 10.0, 5.0, 5.0]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_bad:
            urllib.request.urlopen(req_bad, timeout=5)
        assert exc_bad.value.code == 400

        # 6. Push-TAK without TAK_SERVER_URL -> 501 with setup instructions
        req_tak = urllib.request.Request(
            f"{base}/api/mission/push-tak",
            data=json.dumps({"bbox": EL_CAPITAN_BBOX}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_tak:
            urllib.request.urlopen(req_tak, timeout=5)
        assert exc_tak.value.code == 501
        err_body = json.loads(exc_tak.value.read().decode("utf-8"))
        assert "TAK_SERVER_URL" in json.dumps(err_body)
    finally:
        server.shutdown()
        server.server_close()


def test_mission_slice_enforces_max_tiles_limit(tmp_path: Path) -> None:
    if not PILOT_TILES_DIR.exists():
        pytest.skip("Real Yosemite tiles not present in dist/yosemite/tiles")

    cfg = MissionServerConfig(tiles_dir=PILOT_TILES_DIR, max_tiles=5)
    server = create_mission_server("127.0.0.1", 0, config=cfg)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/mission/slice",
            data=json.dumps({"bbox": EL_CAPITAN_BBOX}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5)
        assert exc_info.value.code == 400
        err_json = json.loads(exc_info.value.read().decode("utf-8"))
        assert "max_tiles=5" in err_json["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_tak_marti_client_mocked_upload_and_attach(tmp_path: Path) -> None:
    pkg = tmp_path / "el_cap_mission.zip"
    pkg.write_bytes(b"PK\x03\x04dummy-zip")

    mock_session = MagicMock()
    post_resp = MagicMock()
    post_resp.json.return_value = {"Hash": "abc123deadbeef"}
    post_resp.raise_for_status.return_value = None
    put_resp = MagicMock()
    put_resp.json.return_value = {"status": "attached", "mission": "YosemiteSAR"}
    put_resp.raise_for_status.return_value = None
    mock_session.post.return_value = post_resp
    mock_session.put.return_value = put_resp

    cfg = TakServerConfig(
        base_url="https://tak.example.org:8443/",
        client_cert="/tmp/client.pem",
        client_key="/tmp/client.key",
        ca_cert="/tmp/ca.pem",
    )
    client = TakMartiClient(cfg, session=mock_session)
    assert mock_session.cert == ("/tmp/client.pem", "/tmp/client.key")
    assert mock_session.verify == "/tmp/ca.pem"

    result = client.publish_mission_package(pkg, mission_name="Yosemite SAR", creator_uid="unit-alpha")
    assert result["status"] == "published"
    assert result["hash"] == "abc123deadbeef"

    mock_session.post.assert_called_once()
    post_url = mock_session.post.call_args.args[0]
    assert post_url == "https://tak.example.org:8443/Marti/sync/missionupload"
    assert mock_session.post.call_args.kwargs["params"] == {
        "filename": "el_cap_mission.zip",
        "creatorUid": "unit-alpha",
    }

    mock_session.put.assert_called_once()
    put_url = mock_session.put.call_args.args[0]
    assert put_url == "https://tak.example.org:8443/Marti/api/missions/Yosemite%20SAR/contents"
    assert mock_session.put.call_args.kwargs["params"] == {"creatorUid": "unit-alpha"}
    assert mock_session.put.call_args.kwargs["json"] == {"hashes": ["abc123deadbeef"]}


def test_push_tak_endpoint_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    if not PILOT_TILES_DIR.exists():
        pytest.skip("Real Yosemite tiles not present in dist/yosemite/tiles")

    monkeypatch.setenv("TAK_SERVER_URL", "https://tak.example.org:8443")
    cfg = MissionServerConfig(tiles_dir=PILOT_TILES_DIR, viewer_dir=PILOT_DIST_DIR, max_tiles=250)
    server = create_mission_server("127.0.0.1", 0, config=cfg)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with patch("terrazim.mission.server.TakMartiClient") as mock_cls:
            mock_cls.return_value.publish_mission_package.return_value = {
                "status": "published",
                "mission_name": "El Cap Push",
                "hash": "sha256mock",
            }
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/mission/push-tak",
                data=json.dumps({"bbox": EL_CAPITAN_BBOX, "mission_name": "El Cap Push"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                assert resp.status == 200
                body = json.loads(resp.read().decode("utf-8"))
                assert body["status"] == "published"
                assert body["hash"] == "sha256mock"
                assert body["slice"]["tile_count"] > 0
    finally:
        server.shutdown()
        server.server_close()


def test_cli_serve_mission_api_help() -> None:
    runner = CliRunner()
    res = runner.invoke(cli_main, ["serve-mission-api", "--help"])
    assert res.exit_code == 0
    assert "--port" in res.output
    assert "--tiles-dir" in res.output
