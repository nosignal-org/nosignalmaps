"""Declarative Visual QA Scenarios, Semantic Selectors, & Real/Synthetic ZIM Orchestrator."""

from __future__ import annotations

from dataclasses import dataclass, field
import http.server
import io
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import threading
import urllib.parse
from typing import Any

import numpy as np
from PIL import Image

from tests.test_release_cuj_e2e import (
    ALLOWED_LOOPBACK_HOSTS,
    REPO_ROOT,
    _RunningMeshNode,
    _TINY_PNG,
    _find_nosignalmesh_node,
    _find_starter_zim,
    _raw_http_request,
    _write_minimal_zim_fixture,
)
from tests.visual_qa.assertions import (
    AssertionResult,
    analyze_image_metrics,
    assert_canonical_layer_zorder,
    assert_canvas_not_blank,
    assert_color_relief_visibility,
    assert_day_mode_guard,
    assert_download_telemetry_and_hot_reload,
    assert_mobile_ui_parity,
    assert_modes_visually_distinct,
    assert_no_dark_relief_slab,
    assert_satellite_imagery_visible,
    assert_standalone_ui_zims_v623,
    assert_topo_contours_and_grid,
    assert_vivid_bathymetry_spectrum,
    assert_zero_ui_overlap,
)
from tests.visual_qa.report import ScenarioResult, write_html_report


@dataclass(frozen=True)
class VisualScenario:
    """Declarative visual scenario independent of brittle button label copy."""

    scenario_id: str
    title: str
    caption: str
    view_mode: str  # "streets" | "topo" | "3d-hybrid" | "3d-lidar" | "marine"
    center: tuple[float, float]
    zoom: float
    real_center: tuple[float, float] | None = None
    real_zoom: float | None = None
    viewport: tuple[int, int] = (1440, 900)
    check_satellite: bool = False
    check_topo_contours: bool = False
    check_marine_spectrum: bool = False
    settle_ms: int = 1800
    tags: tuple[str, ...] = field(default_factory=tuple)


DEFAULT_SCENARIOS: tuple[VisualScenario, ...] = (
    VisualScenario(
        scenario_id="streets_2d",
        title="Streets (2D)",
        caption="Crisp 2D streets & canals with zero relief washout",
        view_mode="streets",
        center=(-82.62, 27.79),
        zoom=7.5,
        real_center=(-82.62, 27.79),
        real_zoom=12.6,
        tags=("mode", "2d"),
    ),
    VisualScenario(
        scenario_id="topo_2d",
        title="Topo (2D + Contours + Grid)",
        caption="Shaded topo relief, vector contours & coord grid",
        view_mode="topo",
        center=(-82.62, 27.79),
        zoom=12.6,
        check_topo_contours=True,
        tags=("mode", "2d", "topo"),
    ),
    VisualScenario(
        scenario_id="hybrid_3d",
        title="3D Hybrid (Satellite + Roads)",
        caption="Opaque 3D satellite imagery draped under crisp roads",
        view_mode="3d-hybrid",
        center=(-82.62, 27.79),
        zoom=12.8,
        real_center=(-82.62, 27.79),
        real_zoom=12.8,
        check_satellite=True,
        settle_ms=2200,
        tags=("mode", "3d", "imagery"),
    ),
    VisualScenario(
        scenario_id="lidar_3d",
        title="3D LiDAR (Terrain Relief)",
        caption="Tilted 3D LiDAR terrain with overlay streets",
        view_mode="3d-lidar",
        center=(-82.62, 27.79),
        zoom=12.6,
        settle_ms=2200,
        tags=("mode", "3d", "lidar"),
    ),
    VisualScenario(
        scenario_id="marine_s102",
        title="Marine (Day S-102 Bathymetry + ENC)",
        caption="Vivid Day S-102 bathymetry & NOAA ENC soundings",
        view_mode="marine",
        center=(-82.758, 27.607),
        zoom=13.6,
        real_center=(-82.758, 27.607),
        real_zoom=16.0,
        check_marine_spectrum=True,
        settle_ms=2600,
        tags=("mode", "marine", "s102"),
    ),
)


def _encode_mapbox_rgb_png(elev_m: np.ndarray) -> bytes:
    """Encode a 2D float elevation array (meters) into a 256x256 Mapbox Terrain-RGB PNG."""
    v = np.clip(np.round((elev_m + 10000.0) * 10.0), 0, 16777215).astype(np.uint32)
    r = ((v >> 16) & 0xFF).astype(np.uint8)
    g = ((v >> 8) & 0xFF).astype(np.uint8)
    b = (v & 0xFF).astype(np.uint8)
    rgb = np.stack([r, g, b], axis=-1)
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def _make_synthetic_land_dem_png() -> bytes:
    """256x256 sloped hill Mapbox Terrain-RGB DEM (5m..220m) so topo hillshade & contours render richly."""
    yy, xx = np.mgrid[0:256, 0:256].astype(np.float32)
    elev = 20.0 + 180.0 * np.exp(-(((xx - 128.0) ** 2 + (yy - 128.0) ** 2) / (2.0 * 64.0**2)))
    elev += 25.0 * np.sin(xx / 22.0) * np.cos(yy / 22.0)
    return _encode_mapbox_rgb_png(elev)


def _make_synthetic_s102_bathy_png() -> bytes:
    """256x256 negative-depth S-102 Mapbox Terrain-RGB bathymetry (-2m..-42m) for vivid spectrum rendering."""
    yy, xx = np.mgrid[0:256, 0:256].astype(np.float32)
    depth = -2.0 - 38.0 * (xx / 255.0) - 6.0 * np.sin(yy / 18.0)
    return _encode_mapbox_rgb_png(depth)


def _make_synthetic_satellite_png() -> bytes:
    """256x256 natural multi-tone satellite imagery patch (forest green, sandy coast, deep ocean, urban)."""
    yy, xx = np.mgrid[0:256, 0:256].astype(np.float32)
    rgb = np.zeros((256, 256, 3), dtype=np.uint8)
    # Deep water on east, green/tan land on west with textured blocks
    water = xx > 150 + 14 * np.sin(yy / 24.0)
    rgb[~water, 0] = np.clip(62 + 40 * np.sin(xx[~water] / 11.0) + 35 * (yy[~water] / 255.0), 30, 175).astype(np.uint8)
    rgb[~water, 1] = np.clip(92 + 32 * np.cos(yy[~water] / 13.0), 50, 160).astype(np.uint8)
    rgb[~water, 2] = np.clip(54 + 28 * np.sin((xx[~water] + yy[~water]) / 17.0), 30, 120).astype(np.uint8)
    rgb[water, 0] = 16
    rgb[water, 1] = np.clip(48 + 18 * np.sin(yy[water] / 20.0), 30, 80).astype(np.uint8)
    rgb[water, 2] = np.clip(74 + 22 * np.cos(xx[water] / 19.0), 50, 115).astype(np.uint8)
    # Bright sandy beach & urban roads
    beach = np.abs(xx - (150 + 14 * np.sin(yy / 24.0))) < 7
    rgb[beach] = [212, 198, 168]
    grid_road = ((xx.astype(int) % 32) < 2) & (~water)
    rgb[grid_road] = [196, 192, 184]
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def _latlon_to_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2**z
    x = int((lon + 180.0) / 360.0 * n)
    lat_rad = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return x, y


def write_synthetic_zim(
    dest: Path,
    *,
    title: str,
    region: str,
    bounds: list[float],
    extra_entries: dict[str, tuple[str, bytes]] | None = None,
    extra_config: dict[str, Any] | None = None,
) -> None:
    """Create a valid ZIM archive atomically (temp + rename) using libzim when installed."""
    tmp_dest = dest.with_name(f".{dest.name}.tmp.{secrets.token_hex(4)}")
    try:
        from libzim.writer import Blob, ContentProvider, Creator, Item  # type: ignore

        class _BytesProvider(ContentProvider):
            def __init__(self, data: bytes) -> None:
                super().__init__()
                self._data = data
                self._sent = False

            def get_size(self) -> int:
                return len(self._data)

            def feed(self) -> Blob:
                if self._sent:
                    return Blob(b"")
                self._sent = True
                return Blob(self._data)

        class _SimpleItem(Item):
            def __init__(self, path: str, mime: str, data: bytes) -> None:
                super().__init__()
                self._path = path
                self._mime = mime
                self._data = data

            def get_path(self) -> str:
                return self._path

            def get_title(self) -> str:
                return self._path

            def get_mimetype(self) -> str:
                return self._mime

            def get_contentprovider(self) -> ContentProvider:
                return _BytesProvider(self._data)

            def get_hints(self) -> dict[Any, int]:
                return {}

        entries = extra_entries or {}
        cfg: dict[str, Any] = {
            "schema": "openmapzim.map-config.v1",
            "title": title,
            "region": region,
            "bounds": bounds,
            "dataOnly": True,
            "tileCount": len(entries),
        }
        if extra_config:
            cfg.update(extra_config)

        with Creator(tmp_dest).config_indexing(False, "eng") as creator:
            creator.add_metadata("Title", title)
            creator.add_metadata("Language", "eng")
            creator.add_metadata("Creator", "NoSignalMaps-VisualQA")
            creator.add_metadata("Publisher", "NoSignalMaps")
            creator.add_metadata("Date", "2026-12-26")
            creator.add_item(
                _SimpleItem(
                    "map-config.json",
                    "application/json",
                    json.dumps(cfg).encode("utf-8"),
                )
            )
            for path, (mime, payload) in entries.items():
                creator.add_item(_SimpleItem(path, mime, payload))
        os.replace(tmp_dest, dest)
    except Exception:
        tmp_dest.unlink(missing_ok=True)
        _write_minimal_zim_fixture(dest)


def _tile_grid_entries(
    prefix: str,
    ext: str,
    mime: str,
    payload: bytes,
    center: tuple[float, float],
    zooms: tuple[int, ...],
    radius: int = 1,
) -> dict[str, tuple[str, bytes]]:
    out: dict[str, tuple[str, bytes]] = {}
    for z in zooms:
        cx, cy = _latlon_to_tile(center[0], center[1], z)
        for dx in range(-radius, radius + 1):
            for dy in range(-radius, radius + 1):
                out[f"{prefix}/{z}/{cx + dx}/{cy + dy}.{ext}"] = (mime, payload)
    return out


def stage_visual_qa_zims(
    tmp_path: Path,
    *,
    real_zims_dir: Path | None = None,
) -> tuple[Path, bool]:
    """Stage starter UI ZIMs + either read-only symlinked real ZIMs OR rich synthetic ZIMs.

    NEVER modifies any file in `real_zims_dir`.
    """
    zim_dir = tmp_path / "visual_qa_zims"
    zim_dir.mkdir(parents=True, exist_ok=True)

    starter_names = (
        "openmapzim_viewer.zim",
        "nosignal_ui_drive.zim",
        "nosignal_ui_ham.zim",
        "openmapzim_world_base.zim",
    )
    for name in starter_names:
        src = _find_starter_zim(name)
        if src is None:
            if name == "openmapzim_world_base.zim":
                _write_minimal_zim_fixture(zim_dir / name)
                continue
            raise RuntimeError(f"Required starter UI ZIM missing: {name}")
        shutil.copy2(src, zim_dir / name)
        idx = src.with_suffix(".zim.idx")
        if idx.is_file():
            shutil.copy2(idx, zim_dir / idx.name)

    # Also stage optional standalone Topo UI ZIM if present in starter/dist dirs
    topo_ui = _find_starter_zim("nosignal_ui_topo.zim")
    if topo_ui is not None and topo_ui.is_file():
        shutil.copy2(topo_ui, zim_dir / "nosignal_ui_topo.zim")

    using_real = False
    if real_zims_dir is not None and real_zims_dir.is_dir():
        ui_skip = set(starter_names) | {"nosignal_ui_topo.zim"}
        linked = 0
        for p in sorted(real_zims_dir.glob("*.zim")):
            if p.name in ui_skip:
                continue
            dst = zim_dir / p.name
            if not dst.exists():
                os.symlink(p.resolve(), dst)
            idx = p.with_suffix(".zim.idx")
            if idx.is_file():
                idx_dst = zim_dir / idx.name
                if not idx_dst.exists():
                    os.symlink(idx.resolve(), idx_dst)
            linked += 1
        using_real = linked >= 3

    if not using_real:
        fl_bounds = [-83.2, 27.3, -82.2, 28.2]
        land_dem = _make_synthetic_land_dem_png()
        bathy_dem = _make_synthetic_s102_bathy_png()
        sat_png = _make_synthetic_satellite_png()

        write_synthetic_zim(
            zim_dir / "slice_terrazim_us_fl.zim",
            title="Florida",
            region="us-fl",
            bounds=fl_bounds,
            extra_entries=_tile_grid_entries(
                "tiles/terrain-base", "webp", "image/png", land_dem, (-82.62, 27.79), (11, 12, 13), radius=2
            ),
            extra_config={
                "layerKind": "terrazim",
                "project": "terrazim",
                "minZoom": 10,
                "maxZoom": 14,
                "sources": {"terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp"},
            },
        )
        write_synthetic_zim(
            zim_dir / "slice_nosignal_imagery_us_fl_z13_2026-12.zim",
            title="Florida · Satellite & Aerial Imagery",
            region="us-fl",
            bounds=fl_bounds,
            extra_entries=_tile_grid_entries(
                "tiles/imagery", "webp", "image/png", sat_png, (-82.62, 27.79), (12, 13), radius=2
            ),
            extra_config={
                "layerKind": "imagery",
                "project": "imagery",
                "minZoom": 11,
                "maxZoom": 13,
                "sources": {"imagery": "tiles/imagery/{z}/{x}/{y}.webp"},
            },
        )
        write_synthetic_zim(
            zim_dir / "slice_nosignal_streets_us_fl_2026-12.zim",
            title="OSM Streets & Waterways — Florida",
            region="us_fl",
            bounds=fl_bounds,
            extra_entries={"tiles/streets/12/1108/1718.pbf": ("application/x-protobuf", b"")},
            extra_config={
                "layerKind": "streetzim",
                "project": "streetzim",
                "sources": {"vector": "tiles/streets/{z}/{x}/{y}.pbf"},
            },
        )
        bathy_entries = _tile_grid_entries(
            "terrain-s102", "webp", "image/png", bathy_dem, (-82.758, 27.607), (12, 13, 14), radius=2
        )
        bathy_entries.update(
            _tile_grid_entries(
                "terrain", "webp", "image/png", bathy_dem, (-82.758, 27.607), (12, 13), radius=2
            )
        )
        write_synthetic_zim(
            zim_dir / "marinezim_s102_uhd_us_gulf.zim",
            title="MarineZIM S-102 UHD us-gulf",
            region="us-gulf",
            bounds=[-83.4, 27.2, -82.4, 28.0],
            extra_entries=bathy_entries,
            extra_config={
                "project": "marinezim",
                "layerKind": "marine-s102-uhd",
                "hasS102": True,
                "s102MinZoom": 12,
                "s102MaxZoom": 15,
                "terrainMaxZoom": 13,
                "datums": {"depths": "MLLW", "clearances": "MHW"},
                "sources": {
                    "terrain": "terrain/{z}/{x}/{y}.webp",
                    "terrainS102": "terrain-s102/{z}/{x}/{y}.webp",
                },
            },
        )
        write_synthetic_zim(
            zim_dir / "nosignal_trails_fed_us_fl_2026-12.zim",
            title="Florida · Trails & Fire Roads",
            region="us-fl",
            bounds=fl_bounds,
            extra_config={"layerKind": "trails", "project": "trails"},
        )
        write_synthetic_zim(
            zim_dir / "nosignal_pois_core_us_fl_2026-12.zim",
            title="NoSignal POIs (CORE): us-fl",
            region="us-fl",
            bounds=fl_bounds,
            extra_config={"layerKind": "pois", "project": "pois"},
        )

    return zim_dir, using_real


def _build_snapshot(
    node: _RunningMeshNode,
    bin_path: Path,
    zim_dir: Path,
    embed_token: str,
) -> dict[str, Any]:
    st_cat, _, raw_cat = _raw_http_request("127.0.0.1", node.port, "GET", "/api/catalog.json")
    assert st_cat == 200, f"GET /api/catalog.json failed: {st_cat}"
    cat_packs = json.loads(raw_cat.decode("utf-8")).get("packs", [])
    archives = []
    for pk in cat_packs:
        fn = str(pk.get("filename", ""))
        aid = fn[:-4] if fn.lower().endswith(".zim") else fn
        is_ui = (
            aid in ("openmapzim_viewer", "nosignal_ui_drive", "nosignal_ui_ham")
            or str(pk.get("project", "")) == "viewer"
        )
        archives.append(
            {
                "archive_id": aid,
                "title": pk.get("title") or aid,
                "filename": fn,
                "size_bytes": pk.get("size_bytes"),
                "viewer_url": f"{node.base_url}/content/{aid}/index.html"
                if is_ui
                else f"{node.base_url}/content/openmapzim_viewer/index.html",
                "is_ui_pack": is_ui,
                "has_viewer": True,
            }
        )
    return {
        "state": "healthy",
        "running": True,
        "healthy": True,
        "port": node.port,
        "base_url": node.base_url,
        "health_url": f"{node.base_url}/api/mesh/health",
        "mesh_url": f"{node.base_url}/mesh/?desktop_token={embed_token}",
        "map_viewer_url": f"{node.base_url}/content/openmapzim_viewer/index.html",
        "drive_nav_url": f"{node.base_url}/content/nosignal_ui_drive/index.html",
        "ham_rf_url": f"{node.base_url}/content/nosignal_ui_ham/index.html",
        "binary_source": "sidecar",
        "binary_path": str(bin_path),
        "zim_dir": str(zim_dir),
        "log_path": str(node.log_path),
        "last_error": None,
        "archives": archives,
    }


def click_view_mode(page: Any, map_frame: Any, mode: str) -> bool:
    """Activate a view mode via semantic dock button (`data-view-mode` / id) with bridge fallback."""
    btn = page.locator(
        f"[data-view-mode='{mode}'], #view-btn-{mode}, [data-testid='view-btn-{mode}']"
    ).first
    if btn.count() > 0:
        btn.evaluate("el => el.click()")
        for _ in range(16):
            page.wait_for_timeout(200)
            try:
                cur = map_frame.evaluate("() => window.__TERRAZIM_DEMO__?.getViewMode?.()")
                if cur == mode:
                    return True
            except Exception:
                pass
        # Fallback: directly invoke viewer preset if bridge postMessage lagged under heavy WebGL
        applied = map_frame.evaluate(
            "(m) => Boolean(window.__TERRAZIM_DEMO__?.applyViewPreset?.(m))",
            mode,
        )
        return bool(applied)
    applied = map_frame.evaluate(
        "(m) => Boolean(window.__TERRAZIM_DEMO__?.applyViewPreset?.(m))",
        mode,
    )
    return bool(applied)


def inspect_viewer_layers(map_frame: Any) -> list[dict[str, Any]]:
    return map_frame.evaluate(
        """() => {
            const m = window.__TERRAZIM_DEMO__?.map;
            if (!m) return [];
            return (m.getStyle()?.layers || []).map((l, idx) => {
                let vis = 'visible';
                try { vis = m.getLayoutProperty(l.id, 'visibility') || 'visible'; } catch {}
                return { id: l.id, type: l.type, idx, vis };
            });
        }"""
    )


def run_visual_qa_suite(
    tmp_path: Path,
    *,
    out_dir: Path | None = None,
    real_zims_dir: Path | None = None,
    scenarios: tuple[VisualScenario, ...] = DEFAULT_SCENARIOS,
    check_profiles_and_viewports: bool = True,
    check_download_and_hot_reload: bool = True,
    require_marine_enc_features: bool | None = None,
    require_topo_contour_features: bool = False,
) -> tuple[list[ScenarioResult], list[AssertionResult], Path | None]:
    """Execute the full Playwright Visual & Look-and-Feel QA suite and emit HTML gallery."""
    from playwright.sync_api import sync_playwright

    bin_path = _find_nosignalmesh_node()
    if bin_path is None:
        raise RuntimeError("Compiled nosignalmesh-node binary not found (set NOSIGNALMESH_NODE_BIN).")

    tauri_frontend_dir = REPO_ROOT / "apps" / "desktop-tauri" / "frontend"
    if not (tauri_frontend_dir / "index.html").is_file():
        raise RuntimeError(f"Desktop Tauri frontend missing at {tauri_frontend_dir}")

    zim_dir, using_real = stage_visual_qa_zims(tmp_path, real_zims_dir=real_zims_dir)
    if require_marine_enc_features is None:
        require_marine_enc_features = using_real

    embed_token = secrets.token_hex(32)
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)

    class _QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(tauri_frontend_dir), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    shell_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _QuietStaticHandler)
    shell_port = shell_srv.server_address[1]
    threading.Thread(target=shell_srv.serve_forever, daemon=True).start()

    scenario_results: list[ScenarioResult] = []
    global_assertions: list[AssertionResult] = []
    mode_pngs: dict[str, bytes] = {}
    imagery_http_200 = 0
    page_errors: list[str] = []
    console_errors: list[str] = []
    console_warnings: list[str] = []

    try:
        with _RunningMeshNode(
            bin_path,
            zim_dir,
            tmp_path / "visual_qa_state",
            desktop_embed_token=embed_token,
            extra_env={"NOSIGNAL_ALLOW_ONLINE_STARTER_MAP": "1"},
        ) as node:
            snap = _build_snapshot(node, bin_path, zim_dir, embed_token)

            with sync_playwright() as p:
                import platform as _plat

                launch_args = ["--ignore-gpu-blocklist"]
                if _plat.system() == "Darwin":
                    launch_args.extend(["--use-gl=angle", "--use-angle=metal"])
                else:
                    launch_args.extend(
                        [
                            "--use-gl=angle",
                            "--use-angle=swiftshader",
                            "--enable-unsafe-swiftshader",
                        ]
                    )
                browser = p.chromium.launch(headless=True, args=launch_args)
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()

                page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error"
                    else (console_warnings.append(msg.text) if msg.type == "warning" else None),
                )

                def _on_response(resp: Any) -> None:
                    nonlocal imagery_http_200
                    u = resp.url.lower()
                    if resp.status == 200 and ("imagery" in u) and (
                        u.endswith(".webp") or u.endswith(".png") or u.endswith(".jpg")
                    ):
                        imagery_http_200 += 1

                page.on("response", _on_response)

                def _route_handler(route: Any) -> None:
                    url = route.request.url
                    parsed = urllib.parse.urlparse(url)
                    host = (parsed.hostname or "").lower()
                    if host in ALLOWED_LOOPBACK_HOSTS:
                        route.continue_()
                        return
                    if "openstreetmap.org" in host or "openfreemap.org" in host:
                        route.fulfill(status=200, content_type="image/png", body=_TINY_PNG)
                        return
                    route.abort()

                page.route("**/*", _route_handler)
                page.add_init_script(
                    f"""
                    const __STATUS__ = {json.dumps(snap)};
                    window.__TAURI__ = {{
                        core: {{
                            invoke: async (cmd) => {{
                                if (cmd === 'get_node_status' || cmd === 'get_sidecar_status' || cmd === 'start_node' || cmd === 'restart_node') {{
                                    return __STATUS__;
                                }}
                                if (cmd === 'get_recent_logs') return [];
                                return {{ ok: true }};
                            }}
                        }},
                        event: {{ listen: async () => () => {{}} }}
                    }};
                    """
                )

                page.goto(f"http://127.0.0.1:{shell_port}/index.html", wait_until="domcontentloaded")
                page.wait_for_selector("#status-pill.status-healthy", timeout=15000)
                page.wait_for_selector("#view-mode-dock", state="visible", timeout=15000)

                # Wait for #map-frame MapLibre viewer to finish booting
                map_frame = None
                deadline = page.evaluate("() => Date.now()") + 25000
                while True:
                    for fr in page.frames:
                        if "/content/openmapzim_viewer/" in fr.url:
                            map_frame = fr
                            break
                    if map_frame is not None:
                        try:
                            if map_frame.evaluate(
                                "() => Boolean(window.__TERRAZIM_DEMO__ && window.__TERRAZIM_DEMO__.map && window.__TERRAZIM_DEMO__.map.isStyleLoaded())"
                            ):
                                break
                        except Exception:
                            pass
                    if page.evaluate("() => Date.now()") > deadline:
                        raise RuntimeError("Timed out waiting for #map-frame viewer to load")
                    page.wait_for_timeout(250)

                assert map_frame is not None
                page.wait_for_timeout(2500)

                # Execute each declarative visual scenario
                for sc in scenarios:
                    page.set_viewport_size({"width": sc.viewport[0], "height": sc.viewport[1]})
                    cx, cy = sc.real_center if (using_real and sc.real_center) else sc.center
                    zm = sc.real_zoom if (using_real and sc.real_zoom is not None) else sc.zoom

                    map_frame.evaluate(
                        "([lon, lat, z]) => window.__TERRAZIM_DEMO__.map.jumpTo({ center: [lon, lat], zoom: z, pitch: 0, bearing: 0 })",
                        [cx, cy, zm],
                    )
                    mode_clicked = click_view_mode(page, map_frame, sc.view_mode)
                    page.wait_for_timeout(sc.settle_ms)

                    # Re-center cleanly if a mode switch eased camera away
                    if sc.view_mode in ("3d-hybrid", "3d-lidar", "marine"):
                        map_frame.evaluate(
                            "([lon, lat, z]) => { const m = window.__TERRAZIM_DEMO__.map; m.jumpTo({ center: [lon, lat], zoom: z, pitch: m.getPitch(), bearing: m.getBearing() }); }",
                            [cx, cy, zm],
                        )
                        page.wait_for_timeout(1200)

                    # For Marine S-102, wait for tiles + debounced auto depth range + GPU color-relief re-paint (#657)
                    if sc.view_mode == "marine" or sc.check_marine_spectrum:
                        for _ in range(24):
                            settled = map_frame.evaluate(
                                """() => {
                                    const m = window.__TERRAZIM_DEMO__?.map;
                                    if (!m) return false;
                                    const loaded = Boolean(m.isStyleLoaded() && m.areTilesLoaded());
                                    const vis = m.getLayer('terrazim-marine-relief-layer')
                                        ? (m.getLayoutProperty('terrazim-marine-relief-layer', 'visibility') || 'visible') === 'visible'
                                        : false;
                                    return loaded && vis;
                                }"""
                            )
                            if settled:
                                # Allow debounced applyAutoMarineDepthRange() + GPU color-relief frame repaint to finish
                                page.wait_for_timeout(1800)
                                break
                            page.wait_for_timeout(450)

                    png_bytes = page.screenshot()
                    shot_path = (out_dir / f"vqa_{sc.scenario_id}.png") if out_dir else None
                    if shot_path is not None:
                        shot_path.write_bytes(png_bytes)

                    mode_pngs[sc.view_mode] = png_bytes
                    layers = inspect_viewer_layers(map_frame)
                    img_m = analyze_image_metrics(png_bytes)

                    checks: list[AssertionResult] = [
                        AssertionResult(
                            name=f"mode_activated:{sc.view_mode}",
                            passed=mode_clicked,
                            detail=f"View mode {sc.view_mode!r} activated cleanly",
                        ),
                        assert_canvas_not_blank(png_bytes, label=sc.scenario_id),
                        assert_day_mode_guard(page, map_frame, png_bytes, context_label=sc.scenario_id),
                        assert_color_relief_visibility(
                            map_frame,
                            mode_name=sc.view_mode,
                            has_imagery=(sc.check_satellite or imagery_http_200 > 0),
                        ),
                        assert_canonical_layer_zorder(
                            layers,
                            mode_name=sc.view_mode,
                            has_marine=(sc.view_mode == "marine" or sc.check_marine_spectrum),
                        ),
                        assert_zero_ui_overlap(page, map_frame, viewport_label=f"{sc.scenario_id}_{sc.viewport[0]}x{sc.viewport[1]}"),
                    ]
                    if sc.view_mode in ("streets", "topo", "3d-lidar"):
                        checks.append(
                            assert_no_dark_relief_slab(
                                png_bytes,
                                label=sc.scenario_id,
                                min_luma_mean=95.0 if sc.view_mode in ("topo", "3d-lidar") else None,
                            )
                        )

                    if sc.check_satellite:
                        checks.append(
                            assert_satellite_imagery_visible(
                                png_bytes,
                                map_frame,
                                imagery_http_200_count=imagery_http_200,
                                label=sc.scenario_id,
                            )
                        )
                    if sc.check_topo_contours:
                        checks.append(
                            assert_topo_contours_and_grid(
                                map_frame,
                                toggle_grid=True,
                                require_contour_features=require_topo_contour_features,
                            )
                        )
                    if sc.check_marine_spectrum:
                        checks.append(
                            assert_vivid_bathymetry_spectrum(
                                png_bytes,
                                map_frame,
                                label=sc.scenario_id,
                                require_enc_features=require_marine_enc_features,
                            )
                        )

                    scenario_results.append(
                        ScenarioResult(
                            scenario_id=sc.scenario_id,
                            title=sc.title,
                            caption=sc.caption,
                            mode=sc.view_mode,
                            viewport=sc.viewport,
                            screenshot_path=shot_path,
                            screenshot_bytes=png_bytes,
                            assertions=checks,
                            extra_metrics={
                                "entropy": f"{img_m.entropy_bits:.2f}b",
                                "rgb_buckets": img_m.distinct_rgb_buckets,
                                "hue_buckets": img_m.distinct_hue_buckets,
                                "layers": len(layers),
                            },
                        )
                    )

                # Zoomed-out continental/regional dark-box sanity check (z5.2 across ALL 5 modes, #694)
                page.set_viewport_size({"width": 1440, "height": 900})
                continental_checks: list[AssertionResult] = []
                continental_shot_png: bytes | None = None
                for zmode in ("streets", "topo", "3d-hybrid", "3d-lidar", "marine"):
                    map_frame.evaluate(
                        "() => window.__TERRAZIM_DEMO__.map.jumpTo({ center: [-84.0, 28.5], zoom: 5.2, pitch: 0, bearing: 0 })"
                    )
                    click_view_mode(page, map_frame, zmode)
                    page.wait_for_timeout(900)
                    map_frame.evaluate(
                        "() => window.__TERRAZIM_DEMO__.map.jumpTo({ center: [-84.0, 28.5], zoom: 5.2, pitch: 0, bearing: 0 })"
                    )
                    page.wait_for_timeout(600)
                    z_png = page.screenshot()
                    continental_checks.append(
                        assert_no_dark_relief_slab(
                            z_png,
                            label=f"continental_z5_{zmode}",
                            max_dark_forest=0.15,
                            max_midnight_ocean=0.15,
                        )
                    )
                    continental_checks.append(
                        assert_color_relief_visibility(
                            map_frame,
                            mode_name=zmode,
                            has_imagery=(imagery_http_200 > 0),
                        )
                    )
                    if zmode == "marine":
                        continental_shot_png = z_png
                if continental_shot_png is not None:
                    c_shot_path = (out_dir / "vqa_continental_sanity_z5.png") if out_dir else None
                    if c_shot_path is not None:
                        c_shot_path.write_bytes(continental_shot_png)
                    scenario_results.append(
                        ScenarioResult(
                            scenario_id="continental_sanity_z5",
                            title="Continental Zoom Sanity (z5.2 · All 5 Modes)",
                            caption="Zoomed-out Florida and Gulf with zero dark relief slabs",
                            mode="continental-z5",
                            viewport=(1440, 900),
                            screenshot_path=c_shot_path,
                            screenshot_bytes=continental_shot_png,
                            assertions=continental_checks,
                        )
                    )
                else:
                    global_assertions.extend(continental_checks)

                # Restore camera over Florida land before profile/drawer checks
                map_frame.evaluate(
                    "() => window.__TERRAZIM_DEMO__.map.jumpTo({ center: [-82.62, 27.79], zoom: 12.6, pitch: 0, bearing: 0 })"
                )
                page.wait_for_timeout(300)

                # Pairwise visual distinctness checks across captured view modes
                distinct_pairs = [
                    ("streets", "topo"),
                    ("topo", "3d-hybrid"),
                    ("3d-hybrid", "3d-lidar"),
                    ("3d-lidar", "marine"),
                    ("streets", "marine"),
                ]
                for ma, mb in distinct_pairs:
                    if ma in mode_pngs and mb in mode_pngs:
                        global_assertions.append(
                            assert_modes_visually_distinct(mode_pngs[ma], mode_pngs[mb], ma, mb)
                        )

                # UI Profile Day-Mode Guard + 1280x800 responsive zero-overlap check
                if check_profiles_and_viewports:
                    profile_checks: list[AssertionResult] = []
                    profile_ids = ["helm-marine", "trailrig-overland", "ham-field"]
                    for pid in profile_ids:
                        applied = map_frame.evaluate(
                            """(id) => {
                                const sel = document.querySelector('#select-ui-profile, [data-testid="select-ui-profile"]');
                                if (!sel) return false;
                                const opt = Array.from(sel.options).find(o => o.value === id || o.value.includes(id));
                                if (!opt) return false;
                                sel.value = opt.value;
                                sel.dispatchEvent(new Event('change', { bubbles: true }));
                                return true;
                            }""",
                            pid,
                        )
                        if applied:
                            page.wait_for_timeout(450)
                            p_png = page.screenshot()
                            profile_checks.append(
                                assert_day_mode_guard(page, map_frame, p_png, context_label=f"profile:{pid}")
                            )
                            if pid == "helm-marine":
                                profile_checks.append(
                                    assert_zero_ui_overlap(page, map_frame, viewport_label="helm_marine_1440x900")
                                )
                                page.set_viewport_size({"width": 1280, "height": 800})
                                page.wait_for_timeout(350)
                                profile_checks.append(
                                    assert_zero_ui_overlap(page, map_frame, viewport_label="helm_marine_1280x800")
                                )
                                p_1280 = page.screenshot()
                                shot_1280 = (out_dir / "vqa_helm_marine_1280x800.png") if out_dir else None
                                if shot_1280 is not None:
                                    shot_1280.write_bytes(p_1280)
                                scenario_results.append(
                                    ScenarioResult(
                                        scenario_id="helm_marine_1280x800",
                                        title="Helm Marine Day Guard & 1280×800 Layout",
                                        caption="Day-mode Helm Marine HUD clear of desktop rail at 1280×800",
                                        mode="profile:helm-marine",
                                        viewport=(1280, 800),
                                        screenshot_path=shot_1280,
                                        screenshot_bytes=p_1280,
                                        assertions=profile_checks,
                                    )
                                )
                                page.set_viewport_size({"width": 1440, "height": 900})
                                page.wait_for_timeout(250)

                    # Also check Drive Nav overlay Day-mode guard
                    btn_drive = page.locator("#rail-drive, [data-testid='rail-drive']").first
                    if btn_drive.count() > 0:
                        btn_drive.evaluate("el => el.click()")
                        page.wait_for_timeout(700)
                        drive_png = page.screenshot()
                        drive_frame = None
                        for fr in page.frames:
                            if "/content/nosignal_ui_drive/" in fr.url:
                                drive_frame = fr
                                break
                        if drive_frame is not None:
                            global_assertions.append(
                                assert_day_mode_guard(page, drive_frame, drive_png, context_label="profile:drive_nav")
                            )
                        back_btn = page.locator("#btn-overlay-back, [data-testid='btn-overlay-back']").first
                        if back_btn.count() > 0:
                            back_btn.evaluate("el => el.click()")
                            page.wait_for_timeout(300)

                # Download Drawer live telemetry & live ZimRegistry hot-reload check
                if check_download_and_hot_reload:
                    global_assertions.append(
                        assert_download_telemetry_and_hot_reload(
                            page=page,
                            node_base_url=node.base_url,
                            zim_dir=zim_dir,
                            write_slice_fn=write_synthetic_zim,
                            raw_http_fn=_raw_http_request,
                            node_port=node.port,
                        )
                    )

                # Standalone Kiwix UI ZIM validation (MapLibre 6.23.1 + Day mode + 0 JS/CSP errors)
                standalone_ui_ids = [
                    uid
                    for uid in ("openmapzim_viewer", "nosignal_ui_drive", "nosignal_ui_ham", "nosignal_ui_topo")
                    if (zim_dir / f"{uid}.zim").is_file()
                ]
                if standalone_ui_ids:
                    ui_asserts, _ = assert_standalone_ui_zims_v623(
                        context=context,
                        node_base_url=node.base_url,
                        ui_pack_ids=standalone_ui_ids,
                        out_dir=out_dir,
                    )
                    global_assertions.extend(ui_asserts)

                # Cross-Device Mobile Parity Scenario (390x844 phone & 1024x768 tablet) when mobile dist exists
                mobile_dist_env = os.environ.get("CUJ_MOBILE_DIST_DIR", "").strip()
                mobile_dist = Path(mobile_dist_env) if mobile_dist_env else (REPO_ROOT / "apps" / "mobile-companion" / "dist")
                if (mobile_dist / "index.html").is_file():
                    class _MobileStaticHandler(http.server.SimpleHTTPRequestHandler):
                        def __init__(self, *args: Any, **kwargs: Any) -> None:
                            super().__init__(*args, directory=str(mobile_dist), **kwargs)

                        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                            return

                    mob_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MobileStaticHandler)
                    mob_port = mob_srv.server_address[1]
                    threading.Thread(target=mob_srv.serve_forever, daemon=True).start()
                    try:
                        mob_scenarios, mob_globals = assert_mobile_ui_parity(
                            context=context,
                            mobile_base_url=f"http://127.0.0.1:{mob_port}",
                            out_dir=out_dir,
                        )
                        global_assertions.extend(mob_globals)
                        for vp_label, vp_size, shot_p, png_b, checks in mob_scenarios:
                            scenario_results.append(
                                ScenarioResult(
                                    scenario_id=f"mobile_{vp_label}",
                                    title=f"Mobile Parity ({vp_label.replace('_', ' ')})",
                                    caption=f"Unified 5-mode Day mobile UI at {vp_size[0]}×{vp_size[1]}",
                                    mode="mobile-parity",
                                    viewport=vp_size,
                                    screenshot_path=shot_p,
                                    screenshot_bytes=png_b,
                                    assertions=checks,
                                )
                            )
                    finally:
                        mob_srv.shutdown()
                        mob_srv.server_close()
                elif os.environ.get("NOSIGNAL_REQUIRE_MOBILE_PARITY") == "1":
                    global_assertions.append(
                        AssertionResult(
                            name="mobile_parity_dist_present",
                            passed=False,
                            detail=f"Required mobile dist missing at {mobile_dist / 'index.html'}",
                        )
                    )

                strict_console = [
                    e
                    for e in console_errors
                    if e.strip() != "Error"
                    and "status of 404" not in e
                    and "Failed to load resource: the server responded with a status of 404" not in e
                ]
                global_assertions.append(
                    AssertionResult(
                        name="zero_uncaught_js_and_csp_errors",
                        passed=(len(page_errors) == 0 and len(strict_console) == 0),
                        detail=f"page_errors={len(page_errors)}, strict_console_errors={len(strict_console)}",
                        metrics={"page_errors": page_errors[:5], "console_errors": strict_console[:5]},
                    )
                )

                bad_gpu_warnings = [
                    w
                    for w in console_warnings
                    if ("same source for a color-relief layer" in w.lower())
                    or ("gpu stall due to readpixels" in w.lower())
                ]
                global_assertions.append(
                    AssertionResult(
                        name="zero_gpu_relief_warnings",
                        passed=(len(bad_gpu_warnings) == 0),
                        detail=f"bad_gpu_warnings={len(bad_gpu_warnings)} (total_warnings={len(console_warnings)})",
                        metrics={"bad_gpu_warnings": bad_gpu_warnings[:5]},
                    )
                )

                browser.close()
    finally:
        shell_srv.shutdown()
        shell_srv.server_close()

    report_path = None
    if out_dir is not None:
        report_path = write_html_report(
            scenario_results,
            out_dir / "visual_qa_report.html",
            suite_meta={
                "dataset": "real_zims" if using_real else "synthetic_ci",
                "imagery_http_200": imagery_http_200,
            },
            global_assertions=global_assertions,
        )

    return scenario_results, global_assertions, report_path
