"""Tests for M5-M7 Python API, CLI, MVUM/NIFC alerts, /content/, catalog, and Bullseye slicer API."""

from __future__ import annotations

import hashlib
import io
import json
from datetime import date
from pathlib import Path
import threading
import zipfile

from click.testing import CliRunner
from libzim.reader import Archive
import mercantile
import numpy as np
from PIL import Image
import pytest
import requests

from terrazim.cli import main as cli_main
from terrazim.fetch.alerts import fetch_pre_mission_alerts
from terrazim.fetch.trails import USFS_MVUM_URL, USFS_ROADS_URL, USFS_TRAILS_URL, fetch_trails_and_fire_roads
from terrazim.mesh.inventory import ArchiveInventory, _infer_project
from terrazim.mesh.node import MeshNodeService
from terrazim.mission.server import MissionServerConfig, create_mission_server
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.viewer_pack import MAX_DATA_ONLY_STUB_BYTES, pack_viewer_zim
from terrazim.zim.zim_index import build_zim_spatial_index


def _make_webp_bytes(seed: int = 17, *, uniform: bool = False) -> bytes:
    if uniform:
        arr = np.full((256, 256, 3), seed, dtype=np.uint8)
    else:
        rng = np.random.default_rng(seed)
        arr = rng.integers(0, 255, size=(256, 256, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", lossless=True, quality=100)
    return buf.getvalue()


def _make_viewer_dir(base: Path) -> Path:
    vdir = base / "viewer_dist"
    (vdir / "assets").mkdir(parents=True, exist_ok=True)
    (vdir / "index.html").write_text(
        "<!doctype html><html><head><title>OpenMapZIM Viewer</title></head>"
        "<body><div id='map'></div><script src='assets/app.js'></script></body></html>",
        encoding="utf-8",
    )
    (vdir / "assets" / "app.js").write_text("console.log('viewer');", encoding="utf-8")
    (vdir / "assets" / "style.css").write_text("body{margin:0}", encoding="utf-8")
    return vdir


class _FakeResp:
    def __init__(self, *, json_data: dict | None = None, text: str = "", status_code: int = 200, headers: dict | None = None) -> None:
        self._json = json_data
        self.text = text
        self.content = text.encode("utf-8")
        self.status_code = status_code
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        if self._json is None:
            raise ValueError("Not JSON")
        return self._json


class _FakeSession:
    def __init__(self, routes: dict[str, _FakeResp]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def get(self, url: str, params: dict | None = None, timeout: int = 20) -> _FakeResp:
        self.calls.append(url)
        return self.routes.get(url, _FakeResp(json_data={"type": "FeatureCollection", "features": []}))


def test_mvum_join_and_seasonal_closures() -> None:
    bbox = (-82.90, 35.22, -82.68, 35.38)
    sess = _FakeSession(
        {
            USFS_TRAILS_URL: _FakeResp(json_data={"type": "FeatureCollection", "features": []}),
            USFS_ROADS_URL: _FakeResp(
                json_data={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "ID": "475B",
                                "NAME": "HEADWATERS",
                                "OPER_MAINT_LEVEL": "2 - HIGH CLEARANCE VEHICLES",
                                "SURFACE_TYPE": "AGGREGATE",
                                "OPENFORUSETO": "ALL",
                            },
                            "geometry": {"type": "LineString", "coordinates": [[-82.81, 35.31], [-82.79, 35.31]]},
                        },
                        {
                            "type": "Feature",
                            "properties": {
                                "ID": "120",
                                "NAME": "GATED SPUR",
                                "OPER_MAINT_LEVEL": "1 - BASIC CUSTODIAL CARE (CLOSED)",
                                "SURFACE_TYPE": "NATIVE",
                                "OPENFORUSETO": "ADMINISTRATIVE",
                            },
                            "geometry": {"type": "LineString", "coordinates": [[-82.80, 35.29], [-82.78, 35.29]]},
                        },
                    ],
                }
            ),
            USFS_MVUM_URL: _FakeResp(
                json_data={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "RTE_NO": "475B",
                                "SEASONAL": "04/01-12/15",
                                "VEHICLE_CLASS": "High-Clearance Vehicles",
                            },
                            "geometry": {"type": "LineString", "coordinates": [[-82.81, 35.31], [-82.79, 35.31]]},
                        }
                    ],
                }
            ),
        }
    )

    # Jan 15 -> 475B is out of season (04/01-12/15), 120 is level1_closed
    fc_winter = fetch_trails_and_fire_roads(bbox, session=sess, as_of_date=date(2026, 1, 15))
    roads_w = {f["properties"]["ref"]: f["properties"] for f in fc_winter["features"] if f["properties"]["kind"] == "fire_road"}
    assert roads_w["FS 475B"]["open_for_use_to"] == "ALL"
    assert roads_w["FS 475B"]["open_season"] == "04/01-12/15"
    assert roads_w["FS 475B"]["vehicle_class"] == "High-Clearance Vehicles"
    assert roads_w["FS 475B"]["level1_closed"] is False
    assert roads_w["FS 475B"]["out_of_season"] is True
    assert roads_w["FS 120"]["level1_closed"] is True
    assert fc_winter["metadata"]["closed_road_count"] == 1
    assert fc_winter["metadata"]["out_of_season_count"] == 1

    # Jul 15 -> 475B is in season
    fc_summer = fetch_trails_and_fire_roads(bbox, session=sess, as_of_date=date(2026, 7, 15))
    roads_s = {f["properties"]["ref"]: f["properties"] for f in fc_summer["features"] if f["properties"]["kind"] == "fire_road"}
    assert roads_s["FS 475B"]["out_of_season"] is False


def test_fetch_pre_mission_alerts_offline_mock(tmp_path: Path) -> None:
    from terrazim.fetch.alerts import NIFC_WILDFIRE_URL, USFS_CLOSURES_URL

    forest_url = "https://www.fs.usda.gov/alerts/sierra/alerts-notices"
    sess = _FakeSession(
        {
            NIFC_WILDFIRE_URL: _FakeResp(
                json_data={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "poly_IncidentName": "Merced Ridge Fire",
                                "poly_GISAcres": 420.5,
                                "attr_PercentContained": 35,
                                "attr_POOState": "CA",
                            },
                            "geometry": {"type": "Polygon", "coordinates": [[[-119.64, 37.73], [-119.62, 37.73], [-119.62, 37.74], [-119.64, 37.73]]]},
                        }
                    ],
                }
            ),
            USFS_CLOSURES_URL: _FakeResp(
                json_data={
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "ORDER_NO": "05-15-00-26-01",
                                "REASON": "Hazard tree mitigation",
                                "FORESTNAME": "Sierra National Forest",
                            },
                            "geometry": None,
                        }
                    ],
                }
            ),
            forest_url: _FakeResp(
                text=(
                    "<html><body>"
                    "<a href='/Internet/FSE_DOCUMENTS/order1.pdf'>Forest Order 05-15-00-26-01 Trail Closure</a>"
                    "<a href='/about'>About Us</a>"
                    "</body></html>"
                )
            ),
        }
    )

    out = tmp_path / "alerts.json"
    res = fetch_pre_mission_alerts(
        (-119.65, 37.72, -119.61, 37.75),
        session=sess,
        forest_order_urls=[forest_url],
        output_path=out,
    )
    assert out.is_file()
    assert res["schema"] == "terrazim.alerts.v1"
    assert res["counts"] == {"wildfires": 1, "closures": 1, "forest_orders": 1}
    assert res["wildfires"][0]["name"] == "Merced Ridge Fire"
    assert res["closures"][0]["title"] == "05-15-00-26-01"
    assert "Forest Order" in res["forest_orders"][0]["title"]


def test_inventory_infer_project_data_only_and_private_exclusion(tmp_path: Path) -> None:
    assert _infer_project("openmapzim_viewer.zim") == "viewer"
    assert _infer_project("terrazim_trails_us-nc-pisgah.zim") == "trails"
    assert _infer_project("terrazim_imagery_us-nc-pisgah.zim") == "imagery"
    assert _infer_project("streetzim_us_ca.zim") == "streetzim"
    assert _infer_project("marinezim_west.zim") == "marinezim"
    assert _infer_project("terrazim_yosemite.zim") == "terrazim"

    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    vdir = _make_viewer_dir(tmp_path)
    pack_viewer_zim(vdir, dl_dir / "openmapzim_viewer.zim", workers=1)

    tbase = tmp_path / "tiles" / "terrain-base" / "12" / "686"
    tbase.mkdir(parents=True)
    (tbase / "1582.webp").write_bytes(_make_webp_bytes(5))
    pack_zim_archive(
        dl_dir / "terrazim_us-ca-yosemite.zim",
        ZimMetadata(name="terrazim_yosemite", title="Yosemite"),
        terrain_base_dir=tmp_path / "tiles" / "terrain-base",
        data_only=True,
        workers=1,
    )
    # Also place personal_tracks.zim in downloads_dir -> must be ignored!
    pack_zim_archive(
        dl_dir / "personal_tracks.zim",
        ZimMetadata(name="personal_tracks", title="My Tracks"),
        data_only=True,
        workers=1,
    )

    svc = MeshNodeService(downloads_dir=dl_dir, state_dir=tmp_path / "state")
    try:
        inv = svc.get_inventory(refresh=True)
        names = [a["filename"] for a in inv["archives"]]
        assert "personal_tracks.zim" not in names
        assert set(names) == {"openmapzim_viewer.zim", "terrazim_us-ca-yosemite.zim"}
        by_name = {a["filename"]: a for a in inv["archives"]}
        assert by_name["openmapzim_viewer.zim"]["project"] == "viewer"
        assert by_name["openmapzim_viewer.zim"]["data_only"] is False
        assert by_name["terrazim_us-ca-yosemite.zim"]["project"] == "terrazim"
        assert by_name["terrazim_us-ca-yosemite.zim"]["data_only"] is True

        # Cached read should preserve data_only in blake3_cache.json
        cache_json = json.loads((tmp_path / "state" / "blake3_cache.json").read_text(encoding="utf-8"))
        assert cache_json["terrazim_us-ca-yosemite.zim"]["data_only"] is True
        assert svc.get_health()["archive_count"] == 2
    finally:
        svc.close()


def test_server_content_catalog_bullseye_and_alerts_e2e(tmp_path: Path) -> None:
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    vdir = _make_viewer_dir(tmp_path)
    pack_viewer_zim(vdir, dl_dir / "openmapzim_viewer.zim", workers=1)

    # Create tiles covering El Capitan (-119.63, 37.735) with TileAliaser identical tiles + unique tile
    tiles_dir = tmp_path / "tiles"
    c_z10 = mercantile.tile(-119.63, 37.735, 10)
    c_z14 = mercantile.tile(-119.63, 37.735, 14)
    c_z15 = mercantile.tile(-119.63, 37.735, 15)
    dup_bytes = _make_webp_bytes(99, uniform=True)
    uniq_bytes = _make_webp_bytes(42, uniform=False)

    for z, x, y, blob in (
        (c_z10.z, c_z10.x, c_z10.y, dup_bytes),
        (10, c_z10.x + 1, c_z10.y, dup_bytes),  # triggers TileAliaser redirect!
        (c_z14.z, c_z14.x, c_z14.y, uniq_bytes),
        (c_z15.z, c_z15.x, c_z15.y, uniq_bytes),
    ):
        tier = "terrain-base" if z <= 13 else "terrain-lidar"
        p = tiles_dir / tier / str(z) / str(x) / f"{y}.webp"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(blob)

    data_zim = dl_dir / "terrazim_us-ca-yosemite.zim"
    pack_zim_archive(
        data_zim,
        ZimMetadata(name="terrazim_yosemite", title="Yosemite"),
        terrain_base_dir=tiles_dir / "terrain-base",
        terrain_lidar_dir=tiles_dir / "terrain-lidar",
        data_only=True,
        workers=1,
    )
    build_zim_spatial_index(data_zim)

    # Place personal_tracks.zim in downloads_dir -> must be blocked in /content/ and /api/catalog.json
    pack_zim_archive(
        dl_dir / "personal_tracks.zim",
        ZimMetadata(name="personal_tracks", title="Private"),
        data_only=True,
        workers=1,
    )

    mock_alerts = {
        "schema": "terrazim.alerts.v1",
        "wildfires": [{"name": "Mock Fire"}],
        "closures": [],
        "forest_orders": [],
        "counts": {"wildfires": 1, "closures": 0, "forest_orders": 0},
    }

    cfg = MissionServerConfig(
        tiles_dir=tiles_dir,
        viewer_dir=vdir,
        downloads_dir=dl_dir,
        cache_dir=tmp_path / "cache",
        max_tiles=250,
        max_bullseye_tiles=25000,
        workers=1,
        alerts_fetcher=lambda _bbox: mock_alerts,
    )
    srv = create_mission_server("127.0.0.1", 0, config=cfg)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    try:
        # 1. /api/catalog.json preserves existing fields, adds new fields, excludes personal_tracks
        cat = requests.get(f"{base}/api/catalog.json", timeout=5).json()
        assert cat["schema"] == "terrazim.catalog.v1"
        fnames = [p["filename"] for p in cat["packs"]]
        assert "personal_tracks.zim" not in fnames
        assert set(fnames) == {"openmapzim_viewer.zim", "terrazim_us-ca-yosemite.zim"}
        by_fn = {p["filename"]: p for p in cat["packs"]}
        yos = by_fn["terrazim_us-ca-yosemite.zim"]
        assert yos["url"] == "/downloads/terrazim_us-ca-yosemite.zim"
        assert yos["idx_url"] == "/downloads/terrazim_us-ca-yosemite.zim.idx"
        assert yos["project"] == "terrazim"
        assert yos["data_only"] is True
        assert yos["content_base"] == "/content/terrazim_us-ca-yosemite/"
        assert yos["viewer_url"] == "/content/openmapzim_viewer/index.html"

        # 2. /content/<archive_id>/<entry_path> including TileAliaser redirect & 404 blocking
        r_idx = requests.get(f"{base}/content/openmapzim_viewer/index.html", timeout=5)
        assert r_idx.status_code == 200
        assert "text/html" in r_idx.headers["Content-Type"]
        assert "OpenMapZIM Viewer" in r_idx.text

        # Redirected tile (10, c_z10.x + 1, c_z10.y) resolved transparently via Archive.get_redirect_entry()
        r_tile = requests.get(
            f"{base}/content/terrazim_us-ca-yosemite/tiles/terrain-base/10/{c_z10.x + 1}/{c_z10.y}.webp",
            timeout=5,
        )
        assert r_tile.status_code == 200
        assert r_tile.content == dup_bytes

        # Also resolve by ZIM Name metadata ("terrazim_yosemite")
        r_by_name = requests.get(f"{base}/content/terrazim_yosemite/map-config.json", timeout=5)
        assert r_by_name.status_code == 200
        assert r_by_name.json()["dataOnly"] is True

        # Missing entry, missing archive, and personal_tracks blocked -> 404
        assert requests.get(f"{base}/content/terrazim_us-ca-yosemite/nonexistent.txt", timeout=5).status_code == 404
        assert requests.get(f"{base}/content/missing_archive/index.html", timeout=5).status_code == 404
        assert requests.get(f"{base}/content/personal_tracks/index.html", timeout=5).status_code == 404

        # 3. Standard polygon slice with bundle_viewer=False, layers, archives, include_alerts=True
        bbox = [-119.65, 37.72, -119.61, 37.75]
        r_est = requests.post(
            f"{base}/api/mission/estimate",
            json={"bbox": bbox, "bundle_viewer": False, "include_alerts": True},
            timeout=10,
        )
        assert r_est.status_code == 200
        est = r_est.json()
        assert est["max_tiles"] == 250
        assert est["bundle_viewer"] is False
        assert est["data_only"] is True

        r_slice = requests.post(
            f"{base}/api/mission/slice",
            json={
                "bbox": bbox,
                "mission_name": "DataOnly Alerts",
                "bundle_viewer": False,
                "layers": ["terrain", "trails"],
                "archives": ["terrazim_us-ca-yosemite.zim"],
                "include_alerts": True,
            },
            timeout=20,
        )
        assert r_slice.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_slice.content), "r") as zf:
            names = set(zf.namelist())
            assert "alerts/nifc_forest_alerts.json" in names
            assert json.loads(zf.read("alerts/nifc_forest_alerts.json"))["wildfires"][0]["name"] == "Mock Fire"
            m_meta = json.loads(zf.read("terrazim_mission.json"))
            assert m_meta["bundle_viewer"] is False
            assert m_meta["data_only"] is True
            assert m_meta["layers"] == ["terrain", "trails"]
            assert m_meta["archives"] == ["terrazim_us-ca-yosemite.zim"]
            zim_bytes = zf.read("mission_dataonly_alerts.zim")
            zfile = tmp_path / "sliced_dataonly.zim"
            zfile.write_bytes(zim_bytes)
            arc = Archive(str(zfile))
            assert len(bytes(arc.get_entry_by_path("index.html").get_item().content)) < MAX_DATA_ONLY_STUB_BYTES
            assert not arc.has_entry_by_path("assets/app.js")

        # 4. Bullseye locations mode on /api/mission/estimate and /api/mission/slice
        locs = [{"lon": -119.63, "lat": 37.735, "role": "primary", "name": "El Cap"}]
        r_be_est = requests.post(
            f"{base}/api/mission/estimate",
            json={"locations": locs, "bundle_viewer": False, "include_alerts": True},
            timeout=10,
        )
        assert r_be_est.status_code == 200
        be_est = r_be_est.json()
        assert be_est["mode"] == "bullseye"
        assert be_est["max_tiles"] == 25000
        assert be_est["within_limit"] is True
        assert be_est["tile_count"] >= 2

        r_be_slice = requests.post(
            f"{base}/api/mission/slice",
            json={
                "locations": locs,
                "mission_name": "Bullseye API",
                "bundle_viewer": False,
                "include_alerts": True,
                "layers": ["terrain-base", "terrain-lidar"],
            },
            timeout=20,
        )
        assert r_be_slice.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_be_slice.content), "r") as zf:
            assert "alerts/nifc_forest_alerts.json" in set(zf.namelist())
            m_meta = json.loads(zf.read("terrazim_mission.json"))
            assert m_meta["mode"] == "bullseye"
            assert m_meta["include_alerts"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_pack_viewer_build_bullseye_and_data_only_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    vdir = _make_viewer_dir(tmp_path)

    # 1. pack-viewer
    viewer_zim = tmp_path / "openmapzim_viewer.zim"
    r_pv = runner.invoke(cli_main, ["pack-viewer", "--viewer-dir", str(vdir), "-o", str(viewer_zim), "--workers", "1"])
    assert r_pv.exit_code == 0, r_pv.output
    assert viewer_zim.is_file()
    pv_out = json.loads(r_pv.output)
    assert pv_out["map_config"]["schema"] == "openmapzim.viewer-config.v1"

    # 2. pack-zim --data-only --bundle-trails
    tiles_dir = tmp_path / "tiles"
    c14 = mercantile.tile(-119.63, 37.735, 14)
    p = tiles_dir / "terrain-lidar" / str(c14.z) / str(c14.x) / f"{c14.y}.webp"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(_make_webp_bytes(33))
    trails_gj = tmp_path / "trails.geojson"
    trails_gj.write_text(json.dumps({"type": "FeatureCollection", "features": []}), encoding="utf-8")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    out_data_zim = tmp_path / "data_only.zim"
    r_pz = runner.invoke(
        cli_main,
        [
            "pack-zim",
            "-o",
            str(out_data_zim),
            "--viewer-dir",
            str(vdir),
            "--tiles-dir",
            str(tiles_dir),
            "--data-dir",
            str(data_dir),
            "--bundle-trails",
            str(trails_gj),
            "--data-only",
            "--workers",
            "1",
        ],
    )
    assert r_pz.exit_code == 0, r_pz.output
    arc = Archive(str(out_data_zim))
    assert arc.has_entry_by_path("data/trails_roads.geojson")
    assert not arc.has_entry_by_path("assets/app.js")

    # 3. build-bullseye CLI
    out_be = tmp_path / "cli_bullseye.zip"
    r_be = runner.invoke(
        cli_main,
        [
            "build-bullseye",
            "--pin",
            "-119.63,37.735,primary,El Cap",
            "--rings",
            "5:14-14",
            "--tiles-dir",
            str(tiles_dir),
            "--viewer-dir",
            str(vdir),
            "--data-only",
            "--no-mbtiles",
            "-o",
            str(out_be),
        ],
    )
    assert r_be.exit_code == 0, r_be.output
    assert out_be.is_file()
    be_json = json.loads(r_be.output)
    assert be_json["mode"] == "bullseye"
    assert be_json["data_only"] is True

    # >4 pins rejected
    r_be_5 = runner.invoke(
        cli_main,
        [
            "build-bullseye",
            "--pin", "-119.63,37.73",
            "--pin", "-119.62,37.73",
            "--pin", "-119.61,37.73",
            "--pin", "-119.60,37.73",
            "--pin", "-119.59,37.73",
        ],
    )
    assert r_be_5.exit_code != 0

    # 4. --data-only/--bundle-viewer wired on build-region, build-trails-zim, build-imagery-zim
    for cmd in ("build-region", "build-trails-zim", "build-imagery-zim"):
        h = runner.invoke(cli_main, [cmd, "--help"])
        assert h.exit_code == 0
        assert "--data-only" in h.output
        assert "--bundle-viewer" in h.output

    captured: dict[str, object] = {}
    monkeypatch.setattr("terrazim.cli.build_trails_zim", lambda *a, **kw: (captured.update(kw), {"ok": True})[1])
    r_tr = runner.invoke(cli_main, ["build-trails-zim", "us-nc-pisgah", "--data-only"])
    assert r_tr.exit_code == 0
    assert captured["data_only"] is True
