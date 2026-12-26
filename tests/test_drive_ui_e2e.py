"""End-to-end unit, ZIM packaging, and Playwright UI tests for NoSignalMaps Drive UI (`nosignal_ui_drive.zim`)."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import threading
from typing import Any

from libzim.reader import Archive
from libzim.writer import Compression, Creator, Hint, Item, StringProvider
import mercantile
import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS_DIR = _REPO_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import build_overture_addresses_state as boa  # noqa: E402
from terrazim.fetch.pois_common import normalize_poi_record  # noqa: E402
from terrazim.tiles.terrain_rgb import encode_terrain_rgb  # noqa: E402
from terrazim.zim.pois_pack import build_pois_zim  # noqa: E402
from terrazim.zim.routing_szci import (  # noqa: E402
    RawOsmWay,
    compile_szci_v3_artifacts,
    pack_szci_artifacts_to_zim,
)
from terrazim.zim.ui_pack import (  # noqa: E402
    MAX_DRIVE_UI_ZIM_BYTES,
    pack_drive_ui_zim,
    validate_ui_profile_dict,
)

DRIVE_DIST = _REPO_ROOT / "viewer" / "dist-drive"
DRIVE_PROFILE = _REPO_ROOT / "viewer" / "src" / "ui_profiles" / "drive_nav.json"
DIST_DRIVE_ZIM = _REPO_ROOT / "dist" / "nosignal_ui_drive.zim"


def _e7(lat: float, lon: float) -> tuple[int, int]:
    return (int(round(lat * 1e7)), int(round(lon * 1e7)))


class _TestBytesItem(Item):
    def __init__(self, path: str, data: bytes, mimetype: str, *, front: bool = False) -> None:
        super().__init__()
        self._path = path
        self._data = data
        self._mimetype = mimetype
        self._front = front

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._path

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> Any:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {
            Hint.FRONT_ARTICLE: 1 if self._front else 0,
            Hint.COMPRESS: 1,
        }


def _pack_synthetic_zim(
    output_path: Path,
    entries: dict[str, tuple[bytes, str]],
    *,
    zim_name: str,
    title: str,
) -> Path:
    with (
        Creator(output_path)
        .config_compression(Compression.zstd)
        .config_clustersize(1024 * 1024)
        .config_indexing(False, "eng") as creator
    ):
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", zim_name)
        creator.add_metadata("Title", title)
        creator.add_metadata("Description", title)
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", "2026-12-25")
        creator.add_metadata("Creator", "NoSignalMaps Test")
        creator.add_metadata("Publisher", "NoSignalMaps")
        if "index.html" not in entries:
            creator.add_item(
                _TestBytesItem(
                    "index.html",
                    f"<!doctype html><title>{title}</title>".encode("utf-8"),
                    "text/html",
                    front=True,
                )
            )
        for rel_path, (payload, mime) in entries.items():
            creator.add_item(
                _TestBytesItem(rel_path, payload, mime, front=(rel_path == "index.html"))
            )
    return output_path


def _build_sloping_terrazim_zim(
    output_path: Path,
    bbox: tuple[float, float, float, float],
    *,
    zoom: int = 12,
    east_lon: float = -107.66,
    east_elev_m: float = 2350.0,
    slope_m_per_deg_west: float = 12_000.0,
) -> Path:
    """Create a real TerraZIM data-only archive with lossless Mapbox Terrain-RGB WebP tiles."""
    west, south, east, north = bbox
    entries: dict[str, tuple[bytes, str]] = {}
    tiles = list(mercantile.tiles(west, south, east, north, zooms=[zoom]))
    assert tiles, "Expected at least one z12 tile for synthetic TerraZIM bbox"

    for t in tiles:
        tb = mercantile.bounds(t.x, t.y, t.z)
        xs = np.linspace(tb.west, tb.east, 256, endpoint=False, dtype=np.float64)
        # Elevation climbs monotonically moving west (decreasing longitude)
        elev_row = east_elev_m + np.maximum(0.0, east_lon - xs) * slope_m_per_deg_west
        elev_grid = np.broadcast_to(elev_row[None, :], (256, 256))
        rgb = encode_terrain_rgb(elev_grid)
        buf = io.BytesIO()
        Image.fromarray(rgb, mode="RGB").save(buf, format="WEBP", lossless=True)
        entries[f"tiles/terrain-base/{t.z}/{t.x}/{t.y}.webp"] = (buf.getvalue(), "image/webp")

    map_config = {
        "schema": "terrazim.map-config.v2",
        "project": "terrazim",
        "layerKind": "terrazim",
        "title": "Colorado Synthetic Terrain",
        "region": "us_co",
        "dataOnly": True,
        "bounds": [west, south, east, north],
        "center": [(west + east) / 2.0, (south + north) / 2.0],
        "minZoom": zoom,
        "maxZoom": zoom,
        "baseMaxZoom": zoom,
        "lidarMinZoom": zoom + 3,
        "lidarMaxZoom": zoom + 2,
        "sources": {
            "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
            "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
        },
    }
    entries["map-config.json"] = (json.dumps(map_config).encode("utf-8"), "application/json")
    return _pack_synthetic_zim(
        output_path,
        entries,
        zim_name="terrazim_us_co",
        title="Colorado Synthetic Terrain",
    )


def _build_synthetic_imagery_zim(
    output_path: Path,
    bbox: tuple[float, float, float, float],
    *,
    zoom: int = 12,
) -> Path:
    """Create a real ImageryZIM data-only archive with WebP tiles."""
    west, south, east, north = bbox
    entries: dict[str, tuple[bytes, str]] = {}
    img = Image.new("RGB", (256, 256), color=(68, 92, 64))
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=75)
    tile_bytes = buf.getvalue()

    for t in mercantile.tiles(west, south, east, north, zooms=[zoom]):
        entries[f"tiles/{t.z}/{t.x}/{t.y}.webp"] = (tile_bytes, "image/webp")

    map_config = {
        "schema": "nosignalmaps.imagery-config.v1",
        "project": "imagery",
        "layerKind": "imagery",
        "title": "Colorado Synthetic Satellite",
        "region": "us_co",
        "dataOnly": True,
        "bounds": [west, south, east, north],
        "minZoom": zoom,
        "maxZoom": zoom,
        "sources": {"imagery": "tiles/{z}/{x}/{y}.webp"},
    }
    entries["map-config.json"] = (json.dumps(map_config).encode("utf-8"), "application/json")
    return _pack_synthetic_zim(
        output_path,
        entries,
        zim_name="nosignal_imagery_us_co_z13_2026-12",
        title="Colorado Synthetic Satellite",
    )


def _build_synthetic_trails_zim(
    output_path: Path,
    bbox: tuple[float, float, float, float],
    features: list[dict[str, Any]],
) -> Path:
    """Create a real MVUM/OSM Trails data-only ZIM archive."""
    west, south, east, north = bbox
    fc = {"type": "FeatureCollection", "features": features}
    map_config = {
        "schema": "terrazim.trails-config.v1",
        "project": "trails",
        "layerKind": "trails",
        "title": "Colorado MVUM Trails",
        "region": "us_co",
        "dataOnly": True,
        "bounds": [west, south, east, north],
        "sources": {"trails": "data/trails_roads.geojson"},
    }
    entries = {
        "map-config.json": (json.dumps(map_config).encode("utf-8"), "application/json"),
        "data/trails_roads.geojson": (json.dumps(fc).encode("utf-8"), "application/geo+json"),
    }
    return _pack_synthetic_zim(
        output_path,
        entries,
        zim_name="nosignal_trails_fed_us_co_2026-12",
        title="Colorado MVUM Trails",
    )


def _start_multi_zim_server(archives: dict[str, Path]) -> tuple[ThreadingHTTPServer, str]:
    opened: dict[str, Archive] = {k: Archive(str(p)) for k, p in archives.items()}

    catalog_packs: list[dict[str, Any]] = []
    for aid, arc in opened.items():
        cfg: dict[str, Any] = {}
        if arc.has_entry_by_path("map-config.json"):
            cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content).decode("utf-8"))
        catalog_packs.append(
            {
                "id": aid,
                "filename": archives[aid].name,
                "title": cfg.get("title", aid),
                "project": cfg.get("project"),
                "layerKind": cfg.get("layerKind"),
                "bounds": cfg.get("bounds"),
                "hasRouting": cfg.get("hasRouting"),
                "routingModes": cfg.get("routingModes"),
                "data_only": cfg.get("dataOnly", False),
                "content_base": f"/content/{aid}/",
            }
        )

    catalog_bytes = json.dumps({"packs": catalog_packs}).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/api/catalog.json":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(catalog_bytes)))
                self.end_headers()
                self.wfile.write(catalog_bytes)
                return

            if path.startswith("/content/"):
                rest = path[len("/content/") :]
                parts = rest.split("/", 1)
                aid = parts[0]
                rel = parts[1] if len(parts) > 1 and parts[1] else "index.html"
                arc = opened.get(aid)
                if arc is not None and arc.has_entry_by_path(rel):
                    entry = arc.get_entry_by_path(rel)
                    item = entry.get_item()
                    data = bytes(item.content)
                    mime = item.mimetype or "application/octet-stream"
                    self.send_response(200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_pack_drive_ui_zim_budget_and_airgap(tmp_path: Path) -> None:
    profile = json.loads(DRIVE_PROFILE.read_text(encoding="utf-8"))
    assert validate_ui_profile_dict(profile) == []

    out_zim = tmp_path / "nosignal_ui_drive.zim"
    res = pack_drive_ui_zim(viewer_dir=DRIVE_DIST, profile_path=DRIVE_PROFILE, output_path=out_zim, workers=2)
    assert out_zim.is_file()
    assert res["size_bytes"] < MAX_DRIVE_UI_ZIM_BYTES
    assert res["profile_id"] == "drive"

    arc = Archive(str(out_zim))
    assert arc.check() is True
    html = bytes(arc.get_entry_by_path("index.html").get_item().content).decode("utf-8")
    assert "Content-Security-Policy" in html
    assert "default-src 'self'" in html
    assert "connect-src 'self'" in html
    html_without_osm_img = html.replace(
        "img-src 'self' data: blob: https://tile.openstreetmap.org",
        "img-src 'self' data: blob:",
    )
    assert "https://" not in html_without_osm_img

    if DIST_DRIVE_ZIM.is_file():
        assert DIST_DRIVE_ZIM.stat().st_size < MAX_DRIVE_UI_ZIM_BYTES
        dist_arc = Archive(str(DIST_DRIVE_ZIM))
        assert dist_arc.check() is True


def test_drive_ui_e2e_multistate_routing_addresses_tap_and_hud(tmp_path: Path) -> None:
    drive_zim = tmp_path / "nosignal_ui_drive.zim"
    pack_drive_ui_zim(viewer_dir=DRIVE_DIST, profile_path=DRIVE_PROFILE, output_path=drive_zim, workers=2)

    # Build CA + NV cross-border SZCI v3 routing packs sharing Stateline border cell
    ca_nodes = {
        1: _e7(38.9399, -119.9772),
        2: _e7(38.9480, -119.9600),
        3: _e7(38.9588, -119.9410),  # Stateline CA/NV border
    }
    ca_ways = [
        RawOsmWay(10, (1, 2), highway="primary", name="Lake Tahoe Blvd", ref="US 50"),
        RawOsmWay(11, (2, 3), highway="primary", name="Emerald Bay Rd", ref="US 50"),
    ]
    nv_nodes = {
        3: _e7(38.9588, -119.9410),
        4: _e7(38.9750, -119.9200),
        5: _e7(39.0100, -119.9450),
        6: _e7(39.0350, -119.8950),
    }
    nv_ways = [
        RawOsmWay(20, (3, 4), highway="primary", name="Highway 50", ref="US 50"),
        RawOsmWay(21, (4, 5), highway="secondary", name="Kingsbury Grade", ref="SR 207"),
        RawOsmWay(22, (5, 6), highway="residential", name="Foothill Rd"),
    ]

    ca_route_zim = tmp_path / "nosignal_routing_us_ca_2026-12.zim"
    nv_route_zim = tmp_path / "nosignal_routing_us_nv_2026-12.zim"
    pack_szci_artifacts_to_zim(
        compile_szci_v3_artifacts(ca_nodes, ca_ways),
        ca_route_zim,
        zim_name="nosignal_routing_us_ca",
        title="California Routing",
        region="us_ca",
    )
    pack_szci_artifacts_to_zim(
        compile_szci_v3_artifacts(nv_nodes, nv_ways),
        nv_route_zim,
        zim_name="nosignal_routing_us_nv",
        title="Nevada Routing",
        region="us_nv",
    )

    # Build CA Overture Addresses ZIM with a real street address at Start
    ca_addr_zim = tmp_path / "nosignal_addresses_us_ca_2026-12.zim"
    ca_spec = boa.resolve_state_spec("california")
    boa.pack_addresses_to_zim(
        [
            boa.AddressRecord(
                number="100",
                street="Lake Tahoe Blvd",
                city="South Lake Tahoe",
                state="CA",
                postcode="96150",
                lat=38.9399,
                lon=-119.9772,
            ),
            boa.AddressRecord(
                number="550",
                street="Emerald Bay Rd",
                city="South Lake Tahoe",
                state="CA",
                postcode="96150",
                lat=38.9480,
                lon=-119.9600,
            ),
        ],
        ca_addr_zim,
        state=ca_spec,
        version_tag="2026-12",
        overture_release="2026-12-01.0",
    )

    server, base_url = _start_multi_zim_server(
        {
            "nosignal_ui_drive": drive_zim,
            "nosignal_routing_us_ca_2026-12": ca_route_zim,
            "nosignal_routing_us_nv_2026-12": nv_route_zim,
            "nosignal_addresses_us_ca_2026-12": ca_addr_zim,
        }
    )

    try:
        external_requests: list[str] = []
        page_errors: list[str] = []

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            page.on(
                "request",
                lambda r: external_requests.append(r.url)
                if not r.url.startswith((base_url, "data:", "blob:"))
                else None,
            )
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(f"{base_url}/content/nosignal_ui_drive/", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function(
                "() => window.__NOSIGNAL_DRIVE__?.drive?.router?.isReady === true",
                timeout=20000,
            )

            # 1. Type Start address (Overture Addresses shard) and select match
            start_input = page.locator('input[data-slot-input="0"]')
            start_input.fill("100 Lake Tahoe Blvd")
            page.wait_for_selector(".nsd-sug-item", timeout=10000)
            sug_text = page.locator(".nsd-sug-item").first.inner_text()
            assert "100 Lake Tahoe Blvd" in sug_text
            page.locator(".nsd-sug-item").first.click()

            # 2. Type Destination street (NV SZCI routing street shard) and select match
            dest_input = page.locator('input[data-slot-input="1"]')
            dest_input.fill("Foothill")
            page.wait_for_selector(".nsd-sug-item", timeout=10000)
            assert "Foothill Rd" in page.locator(".nsd-sug-item").first.inner_text()
            page.locator(".nsd-sug-item").first.click()

            # 3. Verify cross-border CA -> NV route computed & rendered
            page.wait_for_function(
                "() => window.__NOSIGNAL_DRIVE__?.drive?.getRoute() !== null",
                timeout=15000,
            )
            route_info = page.evaluate(
                """() => {
                    const r = window.__NOSIGNAL_DRIVE__.drive.getRoute();
                    return {
                        distM: r.distanceM,
                        durS: r.durationS,
                        maneuvers: r.maneuvers.map(m => ({ kind: m.kind, text: m.instruction })),
                        archivesUsed: r.archivesUsed,
                    };
                }"""
            )
            assert route_info["distM"] > 8000
            assert set(route_info["archivesUsed"]) == {
                "nosignal_routing_us_ca_2026-12",
                "nosignal_routing_us_nv_2026-12",
            }
            assert len(route_info["maneuvers"]) >= 3

            # Expand steps list and verify maneuvers render
            page.locator('[data-action="toggle-steps"]').click()
            assert page.locator("#nsd-steps .nsd-step-row").count() >= 3

            # 4. Enter Active Turn-by-Turn Navigation HUD & feed live GPS
            page.locator('[data-testid="btn-drive-start"]').click()
            page.wait_for_selector("#nsd-hud:not([hidden])", timeout=5000)
            prog = page.evaluate(
                """() => {
                    return window.__NOSIGNAL_DRIVE__.drive.applyGpsFix(38.944, -119.968, 18.0, 45);
                }"""
            )
            assert prog is not None
            assert prog["remainingDistM"] > 1000
            hud_state = page.evaluate(
                """() => ({
                    dist: document.getElementById('nsd-hud-dist')?.textContent,
                    street: document.getElementById('nsd-hud-street')?.textContent,
                    speed: document.getElementById('nsd-speed-val')?.textContent,
                    rem: document.getElementById('nsd-hud-rem-time')?.textContent,
                })"""
            )
            assert hud_state["dist"] and hud_state["dist"] != "—"
            assert hud_state["street"] and "Acquiring" not in hud_state["street"]
            assert int(hud_state["speed"]) >= 35  # 18 m/s ~= 40 mph

            # 5. Exit HUD, verify Map Tap Quick-Card & Red-Light OLED theme
            page.locator('[data-action="hud-exit"]').click()
            page.wait_for_selector("#nsd-planner:not([hidden])", timeout=5000)

            # Cycle Day -> Night -> Red OLED
            page.locator('[data-action="cycle-theme"]').click()
            assert page.locator("#ns-drive-root").get_attribute("data-theme") == "dim-night"
            page.locator('[data-action="cycle-theme"]').click()
            assert page.locator("#ns-drive-root").get_attribute("data-theme") == "red-light"

            # Tap open map area (right side) -> confirm map-tap quick-action card appears
            page.mouse.click(960, 420)
            page.wait_for_selector("#nsd-tap-card:not([hidden])", timeout=5000)
            assert page.locator('[data-action="tap-dest"]').is_visible()

            browser.close()

        assert external_requests == [], f"Air-gap violated: {external_requests}"
        assert page_errors == [], f"Unexpected page errors: {page_errors}"
    finally:
        server.shutdown()
        server.server_close()


def test_drive_ui_e2e_overland_4x4_terrain_imagery_detour_and_voice(tmp_path: Path) -> None:
    """Comprehensive E2E test for Phase 1 Drive capabilities:
    - 4x4 High-Clearance hybrid paved SZCI v3 -> trailhead handoff -> MVUM trail routing
    - Respecting MVUM closed (level1_closed & out_of_season) trails
    - TerraZIM 3D DEM activation (setTerrain) vs 2D flat (setTerrain(null), pitch === 0)
    - Route elevation gain & max grade % calculation on the summary card
    - ImageryZIM Sat overlay toggle in both 3D & 2D, and auto-disable in red-light OLED
    - 1-tap Detour (Road Blocked) avoidance & multi-stop preservation
    - Persistent Voice On / Muted toggle across reloads
    - Strict air-gap (external_requests == [], page_errors == [])
    """
    ouray_bbox = (-107.80, 37.92, -107.60, 38.06)

    drive_zim = tmp_path / "nosignal_ui_drive.zim"
    pack_res = pack_drive_ui_zim(
        viewer_dir=DRIVE_DIST, profile_path=DRIVE_PROFILE, output_path=drive_zim, workers=2
    )
    assert pack_res["size_bytes"] < MAX_DRIVE_UI_ZIM_BYTES

    # 1. SZCI v3 road graph around Ouray, CO with a fast primary road + slower bypass for Detour testing
    co_nodes = {
        1: _e7(38.0228, -107.6714),  # Downtown Ouray (US-550)
        2: _e7(38.0160, -107.6728),  # US-550 / Camp Bird Jct
        3: _e7(38.0050, -107.6860),  # Camp Bird Rd Mid (primary)
        4: _e7(37.9920, -107.7020),  # Camp Bird Mine Trailhead
        5: _e7(38.0145, -107.6910),  # Oak Creek Bypass North (detour loop)
        6: _e7(38.0010, -107.7030),  # Oak Creek Bypass South (detour loop)
        7: _e7(37.9880, -107.7050),  # Camp Bird Upper Spur (multi-stop dest)
    }
    co_ways = [
        RawOsmWay(101, (1, 2), highway="primary", name="US 550 Main St", ref="US 550"),
        RawOsmWay(102, (2, 3), highway="primary", name="Camp Bird Rd", ref="CR 361"),
        RawOsmWay(103, (3, 4), highway="primary", name="Camp Bird Rd", ref="CR 361"),
        RawOsmWay(104, (2, 5), highway="residential", name="Oak Creek Bypass"),
        RawOsmWay(105, (5, 6), highway="residential", name="Oak Creek Bypass"),
        RawOsmWay(106, (6, 4), highway="residential", name="Oak Creek Bypass"),
        RawOsmWay(107, (4, 7), highway="unclassified", name="Camp Bird Upper Spur"),
    ]
    co_route_zim = tmp_path / "nosignal_routing_us_co_2026-12.zim"
    pack_szci_artifacts_to_zim(
        compile_szci_v3_artifacts(co_nodes, co_ways),
        co_route_zim,
        zim_name="nosignal_routing_us_co",
        title="Colorado Routing",
        region="us_co",
        bounds=ouray_bbox,
    )

    # 2. Federal MVUM Trails ZIM: 1 open 4x4 trail + 3 closed / out-of-season shortcuts/spurs
    trails_zim = _build_synthetic_trails_zim(
        tmp_path / "nosignal_trails_fed_us_co_2026-12.zim",
        ouray_bbox,
        [
            {
                "type": "Feature",
                "properties": {
                    "name": "Yankee Boy Basin FR 853.1B",
                    "kind": "fire_road",
                    "maint_level": "2 - HIGH CLEARANCE VEHICLES",
                    "level1_closed": False,
                    "out_of_season": False,
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-107.7020, 37.9920],
                        [-107.7160, 37.9890],
                        [-107.7300, 37.9940],
                        [-107.7450, 37.9980],
                    ],
                },
            },
            {
                "type": "Feature",
                "properties": {
                    "name": "Closed Mine Cutoff FR 853.9",
                    "kind": "fire_road",
                    "maint_level": "1 - BASIC CUSTODIAL CARE",
                    "level1_closed": True,
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-107.7020, 37.9920],
                        [-107.7450, 37.9980],
                    ],
                },
            },
            {
                "type": "Feature",
                "properties": {
                    "name": "Seasonal Snow Spur FR 853.8",
                    "kind": "fire_road",
                    "maint_level": "2 - HIGH CLEARANCE VEHICLES",
                    "out_of_season": True,
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-107.7020, 37.9920],
                        [-107.7240, 37.9950],
                        [-107.7450, 37.9980],
                    ],
                },
            },
            {
                "type": "Feature",
                "properties": {
                    "name": "Closed Avalanche Chute FR 999",
                    "kind": "fire_road",
                    "level1_closed": True,
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-107.7020, 37.9920],
                        [-107.7010, 37.9550],
                    ],
                },
            },
        ],
    )

    # 3. Sloping TerraZIM DEM ZIM (~+1,000 m climb heading west up Yankee Boy Basin)
    terrain_zim = _build_sloping_terrazim_zim(
        tmp_path / "terrazim_us_co.zim",
        ouray_bbox,
        zoom=12,
        east_lon=-107.66,
        east_elev_m=2350.0,
        slope_m_per_deg_west=12_000.0,
    )

    # 4. ImageryZIM Satellite Overlay ZIM
    imagery_zim = _build_synthetic_imagery_zim(
        tmp_path / "nosignal_imagery_us_co_z13_2026-12.zim",
        ouray_bbox,
        zoom=12,
    )

    server, base_url = _start_multi_zim_server(
        {
            "nosignal_ui_drive": drive_zim,
            "nosignal_routing_us_co_2026-12": co_route_zim,
            "nosignal_trails_fed_us_co_2026-12": trails_zim,
            "terrazim_us_co": terrain_zim,
            "nosignal_imagery_us_co_z13_2026-12": imagery_zim,
        }
    )

    try:
        external_requests: list[str] = []
        page_errors: list[str] = []

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            page.on(
                "request",
                lambda r: external_requests.append(r.url)
                if not r.url.startswith((base_url, "data:", "blob:"))
                else None,
            )
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(f"{base_url}/content/nosignal_ui_drive/", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function(
                """() => {
                    const ns = window.__NOSIGNAL_DRIVE__;
                    if (!ns || !ns.getLayerStatus) return false;
                    const st = ns.getLayerStatus();
                    return st.terrainLoaded && st.imageryLoaded && st.trailsLoaded && ns.drive?.router?.isReady === true;
                }""",
                timeout=25000,
            )

            # --- A. TerraZIM 3D DEM activation vs 2D flat deactivation ---
            st_init = page.evaluate(
                """() => {
                    const ns = window.__NOSIGNAL_DRIVE__;
                    const t = ns.map.getTerrain();
                    return {
                        status: ns.getLayerStatus(),
                        terrain: t ? { source: t.source, exaggeration: t.exaggeration } : null,
                        reliefVis: ns.map.getLayoutProperty('drive-relief-layer', 'visibility'),
                        imgVis: ns.map.getLayoutProperty('drive-imagery-layer', 'visibility'),
                        trailStats: ns.drive.hybridRouter.getTrailStats(),
                    };
                }"""
            )
            assert st_init["status"]["terrainLoaded"] is True
            assert st_init["status"]["terrain3dActive"] is True
            assert st_init["terrain"] is not None
            assert st_init["terrain"]["source"] == "drive-dem"
            assert st_init["reliefVis"] == "visible"
            assert st_init["imgVis"] == "none"
            assert st_init["trailStats"]["closedFilteredCount"] == 3

            # Toggle 3D -> 2D flat: terrain must deactivate and pitch must be 0
            planner_3d_btn = page.locator('#nsd-planner [data-action="toggle-3d"]')
            planner_3d_btn.click()
            st_2d = page.evaluate(
                """() => ({
                    status: window.__NOSIGNAL_DRIVE__.getLayerStatus(),
                    terrain: window.__NOSIGNAL_DRIVE__.map.getTerrain(),
                    pitch: window.__NOSIGNAL_DRIVE__.map.getPitch(),
                })"""
            )
            assert planner_3d_btn.inner_text() == "2D"
            assert st_2d["terrain"] is None
            assert st_2d["status"]["terrain3dActive"] is False
            assert st_2d["pitch"] == 0

            # Toggle back to 3D: setTerrain restored
            planner_3d_btn.click()
            assert planner_3d_btn.inner_text() == "3D"
            assert page.evaluate("() => Boolean(window.__NOSIGNAL_DRIVE__.map.getTerrain())") is True

            # --- B. ImageryZIM Sat toggle in 3D, 2D, and auto-disable in red-light OLED ---
            sat_btn = page.locator('#nsd-planner [data-action="toggle-sat"]')
            assert sat_btn.is_visible()
            sat_btn.click()
            st_sat_3d = page.evaluate(
                """() => {
                    const ns = window.__NOSIGNAL_DRIVE__;
                    return {
                        status: ns.getLayerStatus(),
                        imgVis: ns.map.getLayoutProperty('drive-imagery-layer', 'visibility'),
                        reliefVis: ns.map.getLayoutProperty('drive-relief-layer', 'visibility'),
                    };
                }"""
            )
            assert st_sat_3d["status"]["satelliteVisible"] is True
            assert st_sat_3d["status"]["terrain3dActive"] is True
            assert st_sat_3d["imgVis"] == "visible"
            assert st_sat_3d["reliefVis"] == "none"

            # Switch to 2D while Sat is ON -> Sat remains active in 2D while 3D terrain turns off
            planner_3d_btn.click()
            st_sat_2d = page.evaluate(
                """() => {
                    const ns = window.__NOSIGNAL_DRIVE__;
                    return {
                        status: ns.getLayerStatus(),
                        imgVis: ns.map.getLayoutProperty('drive-imagery-layer', 'visibility'),
                        pitch: ns.map.getPitch(),
                    };
                }"""
            )
            assert st_sat_2d["status"]["satelliteVisible"] is True
            assert st_sat_2d["imgVis"] == "visible"
            assert st_sat_2d["status"]["terrain3dActive"] is False
            assert st_sat_2d["pitch"] == 0

            # Back to 3D, then cycle Day -> Night -> Red OLED -> Sat must auto-disable
            planner_3d_btn.click()
            theme_btn = page.locator('#nsd-planner [data-action="cycle-theme"]')
            theme_btn.click()
            assert page.locator("#ns-drive-root").get_attribute("data-theme") == "dim-night"
            assert page.evaluate("() => window.__NOSIGNAL_DRIVE__.getLayerStatus().satelliteVisible") is True

            theme_btn.click()
            assert page.locator("#ns-drive-root").get_attribute("data-theme") == "red-light"
            st_oled = page.evaluate(
                """() => {
                    const ns = window.__NOSIGNAL_DRIVE__;
                    const attempted = ns.setSatellite(true);
                    return {
                        attempted,
                        status: ns.getLayerStatus(),
                        imgVis: ns.map.getLayoutProperty('drive-imagery-layer', 'visibility'),
                    };
                }"""
            )
            assert st_oled["attempted"] is False
            assert st_oled["status"]["satelliteVisible"] is False
            assert st_oled["imgVis"] == "none"
            assert sat_btn.is_disabled()

            # Cycle back to Day mode
            theme_btn.click()
            assert page.locator("#ns-drive-root").get_attribute("data-theme") == "day"

            # --- C. 4x4 High-Clearance hybrid routing, MVUM closed-trail exclusion, & DEM elevation ---
            page.locator('button.nsd-mode-btn[data-mode="overland"]').click()
            page.evaluate(
                """() => {
                    const d = window.__NOSIGNAL_DRIVE__.drive;
                    d.setWaypoint(0, { lon: -107.6714, lat: 38.0228, label: 'Downtown Ouray' }, false);
                    d.setWaypoint(1, { lon: -107.7450, lat: 37.9980, label: 'Upper Yankee Boy Basin' }, true);
                }"""
            )
            page.wait_for_function(
                "() => window.__NOSIGNAL_DRIVE__?.drive?.getRoute()?.hasOffroadLeg === true",
                timeout=15000,
            )

            overland_info = page.evaluate(
                """() => {
                    const ns = window.__NOSIGNAL_DRIVE__;
                    const r = ns.drive.getRoute();
                    return {
                        travelMode: r.travelMode,
                        distM: r.distanceM,
                        hasOffroadLeg: r.hasOffroadLeg,
                        offroadDistM: r.offroadDistM,
                        ascentM: r.ascentM,
                        descentM: r.descentM,
                        maxGradePct: r.maxGradePct,
                        roads: r.roads,
                        featureKinds: r.geojson.features.map(f => f.properties?.kind),
                        maneuvers: r.maneuvers.map(m => ({ kind: m.kind, text: m.instruction, road: m.roadName })),
                        layerOrder: ns.getLayerStatus().layerOrder,
                    };
                }"""
            )
            assert overland_info["travelMode"] == "overland"
            assert overland_info["hasOffroadLeg"] is True
            assert overland_info["offroadDistM"] > 2000
            assert "drive-route-line" in overland_info["featureKinds"]
            assert "drive-route-offroad-line" in overland_info["featureKinds"]
            assert any("Camp Bird Rd" in r for r in overland_info["roads"])
            assert "Yankee Boy Basin FR 853.1B" in overland_info["roads"]
            assert "Closed Mine Cutoff FR 853.9" not in overland_info["roads"]
            assert "Seasonal Snow Spur FR 853.8" not in overland_info["roads"]

            transitions = [m for m in overland_info["maneuvers"] if m["kind"] == "offroad-transition"]
            assert len(transitions) >= 1, f"Expected offroad-transition maneuver, got {overland_info['maneuvers']}"
            assert "Yankee Boy Basin" in transitions[0]["text"]

            # Verify TerraZIM DEM elevation gain & max grade % computed & displayed on summary card
            assert overland_info["ascentM"] is not None and overland_info["ascentM"] > 700
            assert overland_info["maxGradePct"] is not None and overland_info["maxGradePct"] >= 8.0
            offroad_badge = page.locator('[data-testid="drive-offroad-badge"]')
            elev_pill = page.locator('[data-testid="drive-elev-pill"]')
            assert offroad_badge.is_visible()
            assert "off-road 4x4" in offroad_badge.inner_text().lower()
            assert elev_pill.is_visible()
            elev_text = elev_pill.inner_text()
            assert "+" in elev_text and "% grade" in elev_text.lower()

            # Verify strict Drive layer z-order
            order = overland_info["layerOrder"]
            for a, b in [
                ("drive-bg", "drive-relief-layer"),
                ("drive-relief-layer", "drive-imagery-layer"),
                ("drive-imagery-layer", "trails-fireroad"),
                ("trails-fireroad", "ns-drive-route-line"),
                ("ns-drive-route-line", "ns-drive-route-offroad-line"),
                ("ns-drive-route-offroad-line", "ns-drive-wp-circle"),
            ]:
                assert order.index(a) < order.index(b), f"Expected {a} below {b} in {order}"

            # Verify MVUM closed-only trail is never traversed
            closed_probe = page.evaluate(
                """async () => {
                    const hr = window.__NOSIGNAL_DRIVE__.drive.hybridRouter;
                    const res = await hr.planRoute(
                        [
                            { lon: -107.6714, lat: 38.0228, label: 'Ouray' },
                            { lon: -107.7010, lat: 37.9550, label: 'Closed Chute End' },
                        ],
                        'overland',
                    );
                    return res ? { roads: res.roads, hasOffroadLeg: Boolean(res.hasOffroadLeg) } : null;
                }"""
            )
            if closed_probe is not None:
                assert "Closed Avalanche Chute FR 999" not in closed_probe["roads"]
                assert closed_probe["hasOffroadLeg"] is False

            # --- D. Detour (Road Blocked) avoidance + multi-stop preservation + persistent Voice toggle ---
            page.locator('button.nsd-mode-btn[data-mode="drive"]').click()
            page.evaluate(
                """() => {
                    const d = window.__NOSIGNAL_DRIVE__.drive;
                    d.clearRoute();
                    d.setWaypoint(0, { lon: -107.6714, lat: 38.0228, label: 'Downtown Ouray' }, false);
                    d.setWaypoint(1, { lon: -107.7020, lat: 37.9920, label: 'Camp Bird Mine' }, false);
                    d.setWaypoint(2, { lon: -107.7050, lat: 37.9880, label: 'Camp Bird Upper' }, true);
                }"""
            )
            page.wait_for_function(
                "() => window.__NOSIGNAL_DRIVE__?.drive?.getRoute()?.waypoints?.length === 3",
                timeout=15000,
            )
            initial_roads = page.evaluate("() => window.__NOSIGNAL_DRIVE__.drive.getRoute().roads")
            assert any("Camp Bird Rd" in r for r in initial_roads)
            assert "Oak Creek Bypass" not in initial_roads

            # Enter active HUD, position GPS at US-550 / Camp Bird Jct (Node 2), and tap Detour
            page.locator('[data-testid="btn-drive-start"]').click()
            page.wait_for_selector("#nsd-hud:not([hidden])", timeout=5000)
            page.evaluate("() => window.__NOSIGNAL_DRIVE__.drive.applyGpsFix(38.0160, -107.6728, 12.0, 210)")

            detour_btn = page.locator('[data-testid="btn-drive-detour"]')
            assert detour_btn.is_visible()
            detour_btn.click()
            page.wait_for_function(
                "() => window.__NOSIGNAL_DRIVE__?.drive?.getRoute()?.roads?.includes('Oak Creek Bypass')",
                timeout=15000,
            )
            detour_info = page.evaluate(
                """() => {
                    const d = window.__NOSIGNAL_DRIVE__.drive;
                    const r = d.getRoute();
                    return {
                        roads: r.roads,
                        waypointLabels: r.waypoints.map(w => w.label),
                        avoidedCount: d.hybridRouter.getAvoidedEdges().size,
                    };
                }"""
            )
            assert detour_info["avoidedCount"] > 0
            assert "Oak Creek Bypass" in detour_info["roads"]
            assert not any("Camp Bird Rd" in r for r in detour_info["roads"])
            assert detour_info["waypointLabels"] == ["My Location", "Camp Bird Mine", "Camp Bird Upper"]

            # Persistent Voice On / Muted toggle
            hud_voice_btn = page.locator("#nsd-hud-voice")
            assert hud_voice_btn.inner_text() == "Voice On"
            assert hud_voice_btn.get_attribute("aria-pressed") == "true"
            hud_voice_btn.click()
            assert hud_voice_btn.inner_text() == "Muted"
            assert hud_voice_btn.get_attribute("aria-pressed") == "false"
            assert page.evaluate("() => localStorage.getItem('nosignalmaps.drive.voice.v1')") == "false"

            # Reload and verify Muted state persisted from localStorage
            page.reload(wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function(
                "() => window.__NOSIGNAL_DRIVE__?.drive?.router?.isReady === true",
                timeout=20000,
            )
            planner_voice_btn = page.locator('#nsd-planner [data-action="hud-voice"]')
            assert planner_voice_btn.inner_text() == "Muted"
            assert planner_voice_btn.get_attribute("aria-pressed") == "false"
            planner_voice_btn.click()
            assert planner_voice_btn.inner_text() == "Voice On"
            assert planner_voice_btn.get_attribute("aria-pressed") == "true"
            assert page.evaluate("() => localStorage.getItem('nosignalmaps.drive.voice.v1')") == "true"

            browser.close()

        assert external_requests == [], f"Air-gap violated: {external_requests}"
        assert page_errors == [], f"Unexpected page errors: {page_errors}"
    finally:
        server.shutdown()
        server.server_close()


def test_drive_ui_e2e_integrated_pois_wikivoyage_tours_3d_sat_4x4(tmp_path: Path) -> None:
    """Phase 3A full integrated E2E test inside standalone `nosignal_ui_drive.zim`:
    - Real `nosignal_ui_drive.zim` + TerraZIM 3D DEM + ImageryZIM Sat + MVUM Trails
      + SZCI v3 Routing + POIs Core ZIM + offline Wikivoyage & Wikipedia ZIMs.
    - Verifies POI overlay, Wikivoyage/Wikipedia popout side pane (reader + iframe),
      + Add to Tour -> Start Tour auto-switching into 4x4 Overland hybrid route with
      3D elevation telemetry, GPS proximity approach card during active HUD navigation,
      zero desktop (1280x720) & mobile (390x844) layout collisions, and strict air-gap.
    """
    ouray_bbox = (-107.80, 37.92, -107.60, 38.06)

    drive_zim = tmp_path / "nosignal_ui_drive.zim"
    pack_res = pack_drive_ui_zim(
        viewer_dir=DRIVE_DIST, profile_path=DRIVE_PROFILE, output_path=drive_zim, workers=2
    )
    assert pack_res["size_bytes"] < MAX_DRIVE_UI_ZIM_BYTES

    co_nodes = {
        1: _e7(38.0228, -107.6714),  # Downtown Ouray (US-550)
        2: _e7(38.0160, -107.6728),  # US-550 / Camp Bird Jct
        3: _e7(38.0050, -107.6860),  # Camp Bird Rd Mid
        4: _e7(37.9920, -107.7020),  # Camp Bird Mine Trailhead
    }
    co_ways = [
        RawOsmWay(201, (1, 2), highway="primary", name="US 550 Main St", ref="US 550"),
        RawOsmWay(202, (2, 3), highway="primary", name="Camp Bird Rd", ref="CR 361"),
        RawOsmWay(203, (3, 4), highway="primary", name="Camp Bird Rd", ref="CR 361"),
    ]
    co_route_zim = tmp_path / "nosignal_routing_us_co_2026-12.zim"
    pack_szci_artifacts_to_zim(
        compile_szci_v3_artifacts(co_nodes, co_ways),
        co_route_zim,
        zim_name="nosignal_routing_us_co",
        title="Colorado Routing",
        region="us_co",
        bounds=ouray_bbox,
    )

    trails_zim = _build_synthetic_trails_zim(
        tmp_path / "nosignal_trails_fed_us_co_2026-12.zim",
        ouray_bbox,
        [
            {
                "type": "Feature",
                "properties": {
                    "name": "Yankee Boy Basin FR 853.1B",
                    "kind": "fire_road",
                    "maint_level": "2 - HIGH CLEARANCE VEHICLES",
                    "level1_closed": False,
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-107.7020, 37.9920],
                        [-107.7160, 37.9890],
                        [-107.7300, 37.9940],
                        [-107.7450, 37.9980],
                    ],
                },
            }
        ],
    )
    terrain_zim = _build_sloping_terrazim_zim(tmp_path / "terrazim_us_co.zim", ouray_bbox, zoom=12)
    imagery_zim = _build_synthetic_imagery_zim(
        tmp_path / "nosignal_imagery_us_co_z13_2026-12.zim", ouray_bbox, zoom=12
    )

    pois_zim = tmp_path / "nosignal_pois_core_us_co_2026-12.zim"
    poi_records = [
        normalize_poi_record(
            poi_id="gnis:ouray",
            name="Ouray",
            category="town",
            subcategory="municipality",
            lat=38.0228,
            lon=-107.6714,
            elev_m=2373.0,
            source_dataset="usgs_gnis",
            license_class="public_domain",
            attribution="USGS GNIS",
        ),
        normalize_poi_record(
            poi_id="usfs:yankee-boy",
            name="Yankee Boy Basin",
            category="trailhead",
            subcategory="4x4",
            lat=37.9980,
            lon=-107.7450,
            elev_m=3420.0,
            source_dataset="usfs_rec",
            license_class="public_domain",
            attribution="USDA Forest Service",
        ),
    ]
    build_pois_zim(
        "us-co-ouray",
        poi_records,
        pack_kind="core",
        version="2026-12",
        zim_path=pois_zim,
        dist_dir=tmp_path / "pois_dist",
        emit_mvt=False,
    )

    wikivoyage_zim = _pack_synthetic_zim(
        tmp_path / "wikivoyage_en_co_2026-12.zim",
        {
            "A/Ouray": (
                (
                    "<!doctype html><html><body><h1 id='firstHeading'>Ouray</h1>"
                    "<div class='mw-parser-output'>"
                    "<p><b>Ouray</b> is the Switzerland of America in the San Juan Mountains.</p>"
                    "<h2><span class='mw-headline'>See</span></h2>"
                    "<p>Box Canyon Falls and the Million Dollar Highway.</p>"
                    "</div></body></html>"
                ).encode("utf-8"),
                "text/html; charset=utf-8",
            ),
        },
        zim_name="wikivoyage_en_co_2026-12",
        title="Wikivoyage Colorado",
    )
    wikipedia_zim = _pack_synthetic_zim(
        tmp_path / "wikipedia_en_co_2026-12.zim",
        {
            "A/Yankee_Boy_Basin": (
                (
                    "<!doctype html><html><body><h1 id='firstHeading'>Yankee Boy Basin</h1>"
                    "<div class='mw-parser-output'>"
                    "<p><b>Yankee Boy Basin</b> is a rugged high-alpine 4x4 cirque below Mount Sneffels.</p>"
                    "</div></body></html>"
                ).encode("utf-8"),
                "text/html; charset=utf-8",
            ),
        },
        zim_name="wikipedia_en_co_2026-12",
        title="Wikipedia Colorado",
    )

    server, base_url = _start_multi_zim_server(
        {
            "nosignal_ui_drive": drive_zim,
            "nosignal_routing_us_co_2026-12": co_route_zim,
            "nosignal_trails_fed_us_co_2026-12": trails_zim,
            "terrazim_us_co": terrain_zim,
            "nosignal_imagery_us_co_z13_2026-12": imagery_zim,
            "nosignal_pois_core_us_co_2026-12": pois_zim,
            "wikivoyage_en_co_2026-12": wikivoyage_zim,
            "wikipedia_en_co_2026-12": wikipedia_zim,
        }
    )

    try:
        external_requests: list[str] = []
        page_errors: list[str] = []

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 720})
            page = ctx.new_page()
            page.on(
                "request",
                lambda r: external_requests.append(r.url)
                if not r.url.startswith((base_url, "data:", "blob:"))
                else None,
            )
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(f"{base_url}/content/nosignal_ui_drive/", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function(
                """() => {
                    const ns = window.__NOSIGNAL_DRIVE__;
                    if (!ns || !ns.getLayerStatus || !ns.poiTour) return false;
                    const st = ns.getLayerStatus();
                    const pt = ns.poiTour.getStatus();
                    return (
                        st.terrainLoaded &&
                        st.imageryLoaded &&
                        st.trailsLoaded &&
                        ns.drive?.router?.isReady === true &&
                        pt.poiCount >= 2 &&
                        pt.wikiPacks >= 2
                    );
                }""",
                timeout=25000,
            )

            # 0. Phase 4: Verify POIs default OFF and User-Selectable Vehicle Icon picker
            poi_boot = page.evaluate(
                """() => ({
                    poisVisible: window.__NOSIGNAL_DRIVE__.poiTour.getStatus().poisVisible,
                    circleVis: window.__NOSIGNAL_DRIVE__.map.getLayoutProperty('ns-drive-pois-circle', 'visibility'),
                })"""
            )
            assert poi_boot["poisVisible"] is False
            assert poi_boot["circleVis"] == "none"
            assert page.locator('[data-testid="poi-cat-landmarks"]').is_hidden()

            # Toggle POIs ON via chip and verify setVisible() alias
            page.locator('[data-testid="poi-layer-toggle"]').click()
            assert page.evaluate("() => window.__NOSIGNAL_DRIVE__.poiTour.getStatus().poisVisible") is True
            assert page.evaluate("() => window.__NOSIGNAL_DRIVE__.map.getLayoutProperty('ns-drive-pois-circle', 'visibility')") == "visible"
            assert page.locator('[data-testid="poi-cat-landmarks"]').is_visible()
            page.evaluate("() => window.__NOSIGNAL_DRIVE__.poiTour.setVisible(false)")
            assert page.evaluate("() => window.__NOSIGNAL_DRIVE__.poiTour.getStatus().poisVisible") is False
            page.evaluate("() => window.__NOSIGNAL_DRIVE__.poiTour.setVisible(true)")
            assert page.evaluate("() => window.__NOSIGNAL_DRIVE__.poiTour.getStatus().poisVisible") is True

            # Verify all 5 vehicle icons exist and select Jeep 4x4
            for icon_id in ("arrow", "jeep", "truck", "sxs", "moto"):
                assert page.locator(f'[data-testid="vehicle-icon-{icon_id}"]').is_visible()
            page.locator('[data-testid="vehicle-icon-jeep"]').click()
            assert page.evaluate("() => window.__NOSIGNAL_DRIVE__.drive.getVehicleIcon()") == "jeep"
            assert page.evaluate("() => localStorage.getItem('nosignalmaps.drive.vehicleIcon.v1')") == "jeep"
            assert page.locator('[data-testid="vehicle-icon-jeep"]').get_attribute("aria-pressed") == "true"

            # 1. Enable Sat in 3D & select Ouray POI -> verify offline Wikivoyage Popout Side Pane
            page.locator('#nsd-planner [data-action="toggle-sat"]').click()
            assert page.evaluate("() => window.__NOSIGNAL_DRIVE__.getLayerStatus().satelliteVisible") is True

            page.evaluate("() => window.__NOSIGNAL_DRIVE__.poiTour.openPoiById('gnis:ouray')")
            page.wait_for_selector('[data-testid="wiki-lead-summary"]', timeout=10000)
            assert "Switzerland of America" in page.locator('[data-testid="wiki-lead-summary"]').inner_text()
            assert "Wikivoyage" in page.locator('[data-testid="wiki-source-badge"]').inner_text()

            # Verify desktop 1280x720 zero overlap between left planner, POI toolbar, and right popout pane
            boxes = page.evaluate(
                """() => {
                    const r = (sel) => {
                        const el = document.querySelector(sel);
                        if (!el) return null;
                        const b = el.getBoundingClientRect();
                        return { left: b.left, right: b.right, top: b.top, bottom: b.bottom, width: b.width };
                    };
                    return {
                        planner: r('#nsd-planner'),
                        toolbar: r('.ns-poi-toolbar'),
                        pane: r('[data-testid="poi-side-pane"]'),
                    };
                }"""
            )
            assert boxes["planner"]["right"] <= boxes["toolbar"]["left"] + 1
            assert boxes["planner"]["right"] <= boxes["pane"]["left"] + 1

            # Add Ouray to Tour, then select Yankee Boy Basin (Wikipedia fallback) and add to Tour
            page.locator('[data-testid="poi-action-add-tour"]').click()
            page.evaluate("() => window.__NOSIGNAL_DRIVE__.poiTour.openPoiById('usfs:yankee-boy')")
            page.wait_for_function(
                "() => (document.querySelector('[data-testid=\"wiki-lead-summary\"]')?.textContent || '').includes('Mount Sneffels')",
                timeout=10000,
            )
            assert "Wikipedia" in page.locator('[data-testid="wiki-source-badge"]').inner_text()
            page.locator('[data-testid="poi-action-add-tour"]').click()

            # 2. Switch to Tours tab and tap Start Tour -> auto-selects 4x4 Overland hybrid route + elevation
            page.locator('[data-testid="poi-tab-tours"]').click()
            page.locator('[data-testid="tour-start-btn"]').click()
            page.wait_for_function(
                "() => window.__NOSIGNAL_DRIVE__?.drive?.getRoute()?.hasOffroadLeg === true",
                timeout=15000,
            )
            tour_route = page.evaluate(
                """() => {
                    const r = window.__NOSIGNAL_DRIVE__.drive.getRoute();
                    return {
                        travelMode: r.travelMode,
                        hasOffroadLeg: r.hasOffroadLeg,
                        ascentM: r.ascentM,
                        roads: r.roads,
                    };
                }"""
            )
            assert tour_route["travelMode"] == "overland"
            assert tour_route["hasOffroadLeg"] is True
            assert tour_route["ascentM"] is not None and tour_route["ascentM"] > 700
            assert "Yankee Boy Basin FR 853.1B" in tour_route["roads"]

            # 3. Enter Active Turn-by-Turn HUD and trigger GPS proximity approach card near Yankee Boy Basin
            page.locator('[data-testid="btn-drive-start"]').click()
            page.wait_for_selector("#nsd-hud:not([hidden])", timeout=5000)
            assert page.evaluate("() => getComputedStyle(document.querySelector('.ns-poi-toolbar')).display") == "none"

            # Verify Jeep 4x4 SVG puck rendered & rotates with heading, plus live programmatic icon switch
            puck_info = page.evaluate(
                """() => {
                    const el = document.querySelector('[data-testid="drive-gps-puck"]');
                    return {
                        exists: Boolean(el),
                        vehicle: el?.getAttribute('data-vehicle-icon'),
                        hasSvg: Boolean(el?.querySelector('svg')),
                    };
                }"""
            )
            assert puck_info["exists"] is True
            assert puck_info["vehicle"] == "jeep"
            assert puck_info["hasSvg"] is True

            # Feed GPS fix within 200 m of Yankee Boy Basin stop -> triggers proximity card cleanly
            page.evaluate("() => window.__NOSIGNAL_DRIVE__.drive.applyGpsFix(37.9975, -107.7435, 3.5, 290)")
            page.wait_for_selector('[data-testid="poi-proximity-card"]:not([hidden])', timeout=10000)
            prox_text = page.locator('[data-testid="poi-proximity-card"]').inner_text()
            assert "Yankee Boy Basin" in prox_text
            assert "Mount Sneffels" in prox_text

            # Verify programmatic setVehicleIcon updates live puck and persists across reload
            for next_icon in ("truck", "sxs", "moto", "jeep"):
                page.evaluate("(icon) => window.__NOSIGNAL_DRIVE__.setVehicleIcon(icon)", next_icon)
                assert page.evaluate("() => document.querySelector('[data-testid=\"drive-gps-puck\"]')?.getAttribute('data-vehicle-icon')") == next_icon
            assert page.evaluate("() => localStorage.getItem('nosignalmaps.drive.vehicleIcon.v1')") == "jeep"

            # Verify proximity card does not overlap top HUD banner on 1280x720
            hud_boxes = page.evaluate(
                """() => {
                    const hud = document.querySelector('.nsd-hud-top').getBoundingClientRect();
                    const prox = document.querySelector('[data-testid="poi-proximity-card"]').getBoundingClientRect();
                    return { hudRight: hud.right, proxLeft: prox.left };
                }"""
            )
            assert hud_boxes["hudRight"] <= hud_boxes["proxLeft"] + 1

            # 4. Exit HUD, verify mobile 390x844 layout has zero horizontal overflow
            page.locator('[data-action="hud-exit"]').click()
            page.wait_for_selector("#nsd-planner:not([hidden])", timeout=5000)
            page.set_viewport_size({"width": 390, "height": 844})
            mobile_check = page.evaluate(
                """() => ({
                    scrollWidth: document.documentElement.scrollWidth,
                    clientWidth: document.documentElement.clientWidth,
                    toolbarTop: document.querySelector('.ns-poi-toolbar').getBoundingClientRect().top,
                })"""
            )
            assert mobile_check["scrollWidth"] <= mobile_check["clientWidth"]
            assert mobile_check["toolbarTop"] > 600  # docked cleanly at bottom on mobile

            # 5. Reload and verify selected Vehicle Icon ('jeep') persisted and POIs reset to default OFF
            page.reload(wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function(
                "() => window.__NOSIGNAL_DRIVE__?.drive?.router?.isReady === true && Boolean(window.__NOSIGNAL_DRIVE__?.poiTour)",
                timeout=20000,
            )
            assert page.evaluate("() => window.__NOSIGNAL_DRIVE__.drive.getVehicleIcon()") == "jeep"
            assert page.locator('[data-testid="vehicle-icon-jeep"]').get_attribute("aria-pressed") == "true"
            assert page.evaluate("() => window.__NOSIGNAL_DRIVE__.poiTour.getStatus().poisVisible") is False

            browser.close()

        assert external_requests == [], f"Air-gap violated: {external_requests}"
        assert page_errors == [], f"Unexpected page errors: {page_errors}"
    finally:
        server.shutdown()
        server.server_close()
