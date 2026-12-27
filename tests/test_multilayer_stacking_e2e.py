"""Live Multi-Layer Stacking E2E Regression Suite (Florida Multi-Pack + Yosemite 3D).

Validates the real compiled `nosignalmesh-node` sidecar + real Desktop Tauri unified shell
+ real `openmapzim_viewer.zim` against a full multi-layer ZIM stack (Streets, Satellite
Imagery, Terrain/LiDAR, Trails, POIs, Routing, Addresses, World Base, Yosemite 3D):

1. `/api/catalog.json` & Multi-ZIM Layer Composer badges classify EVERY full and `slice_*`
   pack accurately (`IMAGERY`, `TRAILS`, `POIS`, `STREETZIM`, `TERRAZIM`, `ROUTING`,
   `ADDRESSES`, `BASEMAP`) — ZERO misclassified `TERRAZIM`.
2. `Downloaded Coverage Outlines` defaults OFF (`false`), with zero garbled overlapping
   footprint text labels (`terrazim-footprints-label` & `terrazim-footprints-fill` absent).
3. Canonical bottom -> top `map.getStyle().layers` z-order and rendered output across all
   4 View Dock modes (`Streets`, `Topo`, `3D Hybrid`, `3D LiDAR`), verifying:
   - `Streets`: flat 2D, `terrazim-relief-layer` hidden (`none`), imagery hidden, crisp OSM streets.
   - `Topo`: flat 2D, `terrazim-relief-layer` visible, imagery hidden, streets/trails above relief.
   - `3D Hybrid`: tilted 3D terrain, Satellite imagery opaque (`1.0`), `terrazim-relief-layer`
     hidden (`none`, zero mint-green bleed-through!), streets/water/labels strictly above imagery.
   - `3D LiDAR`: tilted 3D terrain, `terrazim-relief-layer` visible, imagery hidden, streets above relief.

Optional environment variables for live local visual QA (zero hardcoded user paths):
- `CUJ_FLORIDA_ZIMS_DIR`: directory containing real downloaded Florida `.zim` packs (cloned
  read-only into `tmp_path` — NEVER modified in place).
- `CUJ_STACK_SHOT_DIR`: directory to write `stack_1_streets.png`..`stack_4_3d_lidar.png`.
- `NOSIGNALMESH_NODE_BIN` / `CUJ_STARTER_ZIM_DIR`: compiled sidecar & starter ZIM overrides.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
from pathlib import Path
import secrets
import shutil
import struct
import threading
import urllib.parse
import zlib
from typing import Any

import pytest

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


_EXPECTED_BADGE_BY_SUBSTRING: list[tuple[str, str]] = [
    ("imagery", "IMAGERY"),
    ("trails", "TRAILS"),
    ("pois", "POIS"),
    ("streets", "STREETZIM"),
    ("terrazim_us_fl", "TERRAZIM"),
    ("terrazim_us-ca-yosemite", "TERRAZIM"),
    ("routing", "ROUTING"),
    ("addresses", "ADDRESSES"),
    ("world_base", "BASEMAP"),
]


def _write_synthetic_slice_zim(
    dest: Path,
    *,
    title: str,
    region: str,
    bounds: list[float],
    extra_entries: dict[str, tuple[str, bytes]] | None = None,
) -> None:
    """Create a valid minimal ZIM archive using libzim if installed, else binary fixture."""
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
            def __init__(self, path: str, title_: str, mime: str, data: bytes) -> None:
                super().__init__()
                self._path = path
                self._title = title_
                self._mime = mime
                self._data = data

            def get_path(self) -> str:
                return self._path

            def get_title(self) -> str:
                return self._title

            def get_mimetype(self) -> str:
                return self._mime

            def get_contentprovider(self) -> ContentProvider:
                return _BytesProvider(self._data)

            def get_hints(self) -> dict[Any, int]:
                return {}

        entries = extra_entries or {}
        cfg = {
            "schema": "openmapzim.map-config.v1",
            "title": title,
            "region": region,
            "bounds": bounds,
            "dataOnly": True,
            "tileCount": len(entries),
        }
        with Creator(dest).config_indexing(False, "eng") as creator:
            creator.add_metadata("Title", title)
            creator.add_metadata("Language", "eng")
            creator.add_metadata("Creator", "NoSignalMaps-Test")
            creator.add_metadata("Publisher", "NoSignalMaps")
            creator.add_metadata("Date", "2026-12-26")
            creator.add_item(
                _SimpleItem(
                    "map-config.json",
                    "map-config.json",
                    "application/json",
                    json.dumps(cfg).encode("utf-8"),
                )
            )
            for path, (mime, payload) in entries.items():
                creator.add_item(_SimpleItem(path, path, mime, payload))
    except Exception:
        _write_minimal_zim_fixture(dest)


def _make_solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Create a minimal valid RGB PNG of exact dimensions (e.g. 256x256 for MapLibre DEM)."""
    r, g, b = rgb
    row = b"\x00" + bytes((r, g, b)) * width
    raw = row * height

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, level=1))
        + _chunk(b"IEND", b"")
    )


def _clone_readonly_copy(src: Path, dst: Path) -> None:
    """Copy a file into an isolated temp dir without ever mutating src."""
    shutil.copy2(src, dst)


def _stage_multilayer_zim_dir(tmp_path: Path) -> tuple[Path, bool, bool]:
    """Populate an isolated ZIM directory with starter UIs + Florida stack + Yosemite 3D.

    Returns `(zim_dir, using_real_florida_zims, has_yosemite)`.
    """
    zim_dir = tmp_path / "multilayer_zims"
    zim_dir.mkdir(parents=True, exist_ok=True)

    # 1. Always stage fresh starter UI ZIMs + world base from app/dist
    for starter_name in (
        "openmapzim_viewer.zim",
        "nosignal_ui_drive.zim",
        "nosignal_ui_ham.zim",
        "openmapzim_world_base.zim",
    ):
        src = _find_starter_zim(starter_name)
        if src is None:
            if starter_name == "openmapzim_world_base.zim":
                _write_minimal_zim_fixture(zim_dir / starter_name)
                continue
            pytest.skip(f"Required starter UI ZIM missing: {starter_name}")
        _clone_readonly_copy(src, zim_dir / starter_name)
        idx = src.with_suffix(".zim.idx")
        if idx.is_file():
            _clone_readonly_copy(idx, zim_dir / idx.name)

    # 2. Stage Florida multi-layer data ZIMs (real read-only clone if CUJ_FLORIDA_ZIMS_DIR set)
    fl_dir_raw = os.environ.get("CUJ_FLORIDA_ZIMS_DIR", "").strip()
    using_real_fl = False
    if fl_dir_raw and Path(fl_dir_raw).is_dir():
        fl_src = Path(fl_dir_raw)
        ui_names = {
            "openmapzim_viewer.zim",
            "nosignal_ui_drive.zim",
            "nosignal_ui_ham.zim",
            "openmapzim_world_base.zim",
        }
        copied_fl = 0
        for p in sorted(fl_src.glob("*.zim")):
            if p.name in ui_names:
                continue
            _clone_readonly_copy(p, zim_dir / p.name)
            idx = p.with_suffix(".zim.idx")
            if idx.is_file():
                _clone_readonly_copy(idx, zim_dir / idx.name)
            copied_fl += 1
        using_real_fl = copied_fl >= 5

    if not using_real_fl:
        fl_bounds = [-87.63, 24.5, -80.03, 31.0]
        dem_256 = _make_solid_png(256, 256, (128, 0, 0))
        img_256 = _make_solid_png(256, 256, (32, 82, 54))
        _write_synthetic_slice_zim(
            zim_dir / "slice_terrazim_us_fl.zim",
            title="Florida",
            region="us-fl",
            bounds=fl_bounds,
            extra_entries={
                "tiles/terrain-base/12/1108/1718.webp": ("image/png", dem_256),
                "tiles/terrain-base/13/2216/3436.webp": ("image/png", dem_256),
            },
        )
        _write_synthetic_slice_zim(
            zim_dir / "slice_nosignal_imagery_us_fl_z13_2026-12.zim",
            title="Florida · Satellite & Aerial Imagery",
            region="us-fl",
            bounds=fl_bounds,
            extra_entries={
                "tiles/imagery/12/1108/1718.webp": ("image/png", img_256),
                "tiles/imagery/13/2216/3436.webp": ("image/png", img_256),
            },
        )
        _write_synthetic_slice_zim(
            zim_dir / "slice_nosignal_streets_us_fl_2026-12.zim",
            title="OSM Streets & Waterways — Florida",
            region="us_fl",
            bounds=fl_bounds,
            extra_entries={
                "tiles/streets/12/1108/1718.pbf": ("application/x-protobuf", b""),
            },
        )
        # Full non-tile Trails & POIs packs (downloaded whole, never sliced into 1 KB stubs!)
        _write_synthetic_slice_zim(
            zim_dir / "nosignal_trails_fed_us_fl_2026-12.zim",
            title="Florida · Trails & Fire Roads",
            region="us-fl",
            bounds=fl_bounds,
            extra_entries={"data/trails_roads.geojson": ("application/geo+json", b'{"type":"FeatureCollection","features":[]}')},
        )
        _write_synthetic_slice_zim(
            zim_dir / "nosignal_trails_osm_us_fl_2026-12.zim",
            title="Florida · OSM Trails",
            region="us-fl",
            bounds=fl_bounds,
            extra_entries={"data/trails_roads.geojson": ("application/geo+json", b'{"type":"FeatureCollection","features":[]}')},
        )
        _write_synthetic_slice_zim(
            zim_dir / "nosignal_pois_core_us_fl_2026-12.zim",
            title="NoSignal POIs (CORE): us-fl",
            region="us-fl",
            bounds=fl_bounds,
            extra_entries={"data/pois.geojson": ("application/geo+json", b'{"type":"FeatureCollection","features":[]}')},
        )
        _write_synthetic_slice_zim(
            zim_dir / "nosignal_pois_osm_us_fl_2026-12.zim",
            title="NoSignal POIs (OSM): us-fl",
            region="us-fl",
            bounds=fl_bounds,
            extra_entries={"data/pois.geojson": ("application/geo+json", b'{"type":"FeatureCollection","features":[]}')},
        )
        # Also drop a broken legacy < 4 KiB 0-tile slice stub to verify zim_scan filters it out!
        _write_synthetic_slice_zim(
            zim_dir / "slice_nosignal_pois_core_us_fl_2026-12.zim",
            title="NoSignal POIs (CORE): us-fl",
            region="us-fl",
            bounds=fl_bounds,
        )
        _write_synthetic_slice_zim(
            zim_dir / "nosignal_addresses_us_fl_2026-12.zim",
            title="NoSignalMaps Addresses — Florida",
            region="us_fl",
            bounds=fl_bounds,
        )
        _write_synthetic_slice_zim(
            zim_dir / "nosignal_routing_us_fl_2026-12.zim",
            title="OSM Offline Routing — Florida",
            region="us_fl",
            bounds=fl_bounds,
        )

    # 3. Also stage Yosemite 3D if present in dist/
    yosemite_src = REPO_ROOT / "dist" / "terrazim_us-ca-yosemite.zim"
    has_yosemite = False
    if yosemite_src.is_file():
        _clone_readonly_copy(yosemite_src, zim_dir / yosemite_src.name)
        y_idx = yosemite_src.with_suffix(".zim.idx")
        if y_idx.is_file():
            _clone_readonly_copy(y_idx, zim_dir / y_idx.name)
        has_yosemite = True

    return zim_dir, using_real_fl, has_yosemite


def _build_tauri_snapshot(
    node: _RunningMeshNode,
    bin_path: Path,
    zim_dir: Path,
    embed_token: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    st_cat, _, raw_cat = _raw_http_request("127.0.0.1", node.port, "GET", "/api/catalog.json")
    assert st_cat == 200, f"GET /api/catalog.json returned {st_cat}"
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
    snap = {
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
    return snap, cat_packs


def test_multilayer_florida_stack_classification_zorder_and_4_view_modes_e2e(tmp_path: Path) -> None:
    """End-to-end multi-layer stacking validation against live `nosignalmesh-node` + Desktop shell."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    bin_path = _find_nosignalmesh_node()
    if bin_path is None:
        pytest.skip("Compiled nosignalmesh-node binary not found (set NOSIGNALMESH_NODE_BIN).")

    tauri_frontend_dir = REPO_ROOT / "apps" / "desktop-tauri" / "frontend"
    if not (tauri_frontend_dir / "index.html").is_file():
        pytest.skip(f"Desktop Tauri frontend missing at {tauri_frontend_dir}")

    zim_dir, using_real_fl, has_yosemite = _stage_multilayer_zim_dir(tmp_path)
    embed_token = secrets.token_hex(32)

    shot_dir_raw = os.environ.get("CUJ_STACK_SHOT_DIR", "").strip()
    shot_dir = Path(shot_dir_raw) if shot_dir_raw else None
    if shot_dir:
        shot_dir.mkdir(parents=True, exist_ok=True)

    class _QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(tauri_frontend_dir), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    shell_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _QuietStaticHandler)
    shell_port = shell_srv.server_address[1]
    threading.Thread(target=shell_srv.serve_forever, daemon=True).start()

    try:
        with _RunningMeshNode(
            bin_path,
            zim_dir,
            tmp_path / "multilayer_state",
            desktop_embed_token=embed_token,
            extra_env={"NOSIGNAL_ALLOW_ONLINE_STARTER_MAP": "1"},
        ) as node:
            snap, cat_packs = _build_tauri_snapshot(node, bin_path, zim_dir, embed_token)

            # 1. Verify live Rust sidecar `/api/catalog.json` projects for EVERY valid pack
            #    AND verify broken legacy < 4 KiB 0-tile slice_{pois,trails} stubs are filtered out!
            by_file = {str(p.get("filename", "")).lower(): p for p in cat_packs}
            for stub_p in zim_dir.glob("slice_nosignal_*.zim"):
                low = stub_p.name.lower()
                if ("_pois_" in low or "_trails_" in low) and stub_p.stat().st_size < 4096:
                    assert low not in by_file, (
                        f"LEGACY STUB FILTER REGRESSION: broken < 4 KiB stub {low} leaked into /api/catalog.json!"
                    )

            expected_rust_projects = {
                "slice_nosignal_imagery_us_fl_z13_2026-12.zim": {"imagery"},
                "nosignal_pois_core_us_fl_2026-12.zim": {"pois"},
                "nosignal_pois_osm_us_fl_2026-12.zim": {"pois"},
                "nosignal_trails_fed_us_fl_2026-12.zim": {"trails"},
                "nosignal_trails_osm_us_fl_2026-12.zim": {"trails"},
                "slice_nosignal_streets_us_fl_2026-12.zim": {"streetzim", "streets"},
                "slice_terrazim_us_fl.zim": {"terrazim", "terrain"},
                "nosignal_addresses_us_fl_2026-12.zim": {"addresses"},
                "nosignal_routing_us_fl_2026-12.zim": {"routing"},
                "openmapzim_world_base.zim": {"basemap"},
            }
            for fname, allowed_proj in expected_rust_projects.items():
                if not (zim_dir / fname).is_file():
                    continue
                assert fname in by_file, f"Missing expected pack in /api/catalog.json: {fname}"
                proj = str(by_file[fname].get("project", "")).lower()
                assert proj in allowed_proj, (
                    f"RUST CATALOG BUG: {fname} got project={proj!r}, expected one of {allowed_proj}"
                )

            # 2. When running against real legacy Florida streets slice, verify .pbf rescue serves gzipped MVT!
            if using_real_fl:
                st_pbf, hdrs_pbf, body_pbf = _raw_http_request(
                    "127.0.0.1",
                    node.port,
                    "GET",
                    "/content/slice_nosignal_streets_us_fl_2026-12/tiles/13/2216/3436.pbf",
                )
                assert st_pbf == 200, (
                    f"LEGACY STREETS SLICE RESCUE FAILED: GET .../tiles/13/2216/3436.pbf returned {st_pbf}"
                )
                assert "protobuf" in hdrs_pbf.get("content-type", "").lower(), (
                    f"Wrong Content-Type for rescued streets .pbf: {hdrs_pbf}"
                )
                assert len(body_pbf) > 100, f"Rescued streets .pbf payload too small: {len(body_pbf)} B"

                st_img, hdrs_img, body_img = _raw_http_request(
                    "127.0.0.1",
                    node.port,
                    "GET",
                    "/content/slice_nosignal_imagery_us_fl_z13_2026-12/tiles/imagery/13/2216/3436.webp",
                )
                assert st_img == 200 and len(body_img) > 100, (
                    f"Real Florida satellite imagery tile failed: status={st_img}, len={len(body_img)}"
                )

            # 3. Launch Desktop unified shell in Playwright Chromium with WebGL enabled
            with playwright_sync.sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=[
                        "--use-gl=angle",
                        "--use-angle=swiftshader",
                        "--enable-unsafe-swiftshader",
                        "--ignore-gpu-blocklist",
                    ],
                )
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()

                page_errors: list[str] = []
                console_errors: list[str] = []
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )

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

                # Wait for viewer inside #map-frame to mount MapLibre + load catalog
                map_frame = None
                deadline = page.evaluate("() => Date.now()") + 20000
                while True:
                    for fr in page.frames:
                        if "/content/openmapzim_viewer/" in fr.url:
                            map_frame = fr
                            break
                    if map_frame is not None:
                        try:
                            ready = map_frame.evaluate(
                                "() => Boolean(window.__TERRAZIM_DEMO__ && window.__TERRAZIM_DEMO__.map && window.__TERRAZIM_DEMO__.map.isStyleLoaded())"
                            )
                            if ready:
                                break
                        except Exception:
                            pass
                    if page.evaluate("() => Date.now()") > deadline:
                        pytest.fail("Timed out waiting for #map-frame MapLibre viewer to load!")
                    page.wait_for_timeout(250)

                assert map_frame is not None
                # Give async sibling ZIM discovery (imagery/streets/trails/pois/terrain) time to finish
                page.wait_for_timeout(2200)

                # CHECK 1: Open Layers drawer -> Multi-ZIM Layer Composer -> verify EVERY badge!
                page.locator("#rail-layers").click()
                page.wait_for_timeout(400)
                adv_summary = map_frame.locator("details summary", has_text="Advanced").first
                if adv_summary.count() > 0 and adv_summary.is_visible():
                    is_open = adv_summary.evaluate("el => Boolean(el.closest('details')?.open)")
                    if not is_open:
                        adv_summary.click()
                        page.wait_for_timeout(300)

                composer_rows = map_frame.evaluate(
                    """() => Array.from(document.querySelectorAll('#layer-composer-list > div')).map(row => {
                        const cb = row.querySelector('input[type="checkbox"]');
                        const spans = row.querySelectorAll('span');
                        const badgeEl = spans.length ? spans[spans.length - 1] : null;
                        return {
                            testid: cb ? cb.getAttribute('data-testid') : '',
                            layerKind: cb ? (cb.dataset.layerKind || '').toUpperCase() : '',
                            label: (row.innerText || '').trim(),
                            badge: badgeEl ? badgeEl.innerText.trim().toUpperCase() : '',
                        };
                    })"""
                )
                assert len(composer_rows) >= 7, (
                    f"Expected >= 7 packs in Multi-ZIM Layer Composer, got {len(composer_rows)}: {composer_rows}"
                )

                for row in composer_rows:
                    tid = (row["testid"] or "").lower()
                    lbl = (row["label"] or "").lower()
                    badge = row["badge"]
                    assert badge == row["layerKind"], (
                        f"Badge text {badge!r} != dataset.layerKind {row['layerKind']!r} on row {row}"
                    )
                    for substr, expected_badge in _EXPECTED_BADGE_BY_SUBSTRING:
                        if substr in tid or substr in lbl:
                            assert badge == expected_badge, (
                                f"LAYER COMPOSER MISCLASSIFICATION: {row} expected badge {expected_badge!r}, got {badge!r}"
                            )
                            break

                # Specifically confirm ZERO imagery/trails/pois/streets rows carry TERRAZIM badge
                for row in composer_rows:
                    hay = f"{row['testid']} {row['label']}".lower()
                    if any(k in hay for k in ("imagery", "satellite", "trails", "pois", "streets")):
                        assert row["badge"] != "TERRAZIM", (
                            f"REGRESSION: Non-terrain pack misclassified as TERRAZIM: {row}"
                        )

                # CHECK 2: Downloaded Coverage Outlines defaults OFF + zero garbled overlapping labels!
                cov_checked = map_frame.locator("#toggle-coverage-outlines").is_checked()
                assert cov_checked is False, "REGRESSION: #toggle-coverage-outlines must default OFF (unchecked)!"
                cov_state = map_frame.evaluate(
                    """() => {
                        const m = window.__TERRAZIM_DEMO__.map;
                        return {
                            hasFootprintsLabel: Boolean(m.getLayer('terrazim-footprints-label')),
                            hasFootprintsFill: Boolean(m.getLayer('terrazim-footprints-fill')),
                            covLineVis: m.getLayer('nosignal-coverage-outlines-line')
                                ? m.getLayoutProperty('nosignal-coverage-outlines-line', 'visibility')
                                : 'absent',
                            fpOutlineVis: m.getLayer('terrazim-footprints-outline')
                                ? m.getLayoutProperty('terrazim-footprints-outline', 'visibility')
                                : 'absent',
                        };
                    }"""
                )
                assert cov_state["hasFootprintsLabel"] is False, (
                    f"REGRESSION: garbled terrazim-footprints-label layer still exists! {cov_state}"
                )
                assert cov_state["hasFootprintsFill"] is False, (
                    f"REGRESSION: mint-green terrazim-footprints-fill slab still exists! {cov_state}"
                )
                assert cov_state["covLineVis"] == "none", f"Coverage outlines must default hidden: {cov_state}"
                assert cov_state["fpOutlineVis"] in ("none", "absent"), f"Footprint outlines must default hidden: {cov_state}"

                # Close Layers drawer so full-bleed map is 100% unobstructed for 4-mode QA
                page.locator("#rail-layers").click()
                page.wait_for_timeout(300)

                # Jump right onto St. Petersburg downtown + waterfront + Tampa Bay overlap of all Florida slices!
                map_frame.evaluate(
                    """() => {
                        const m = window.__TERRAZIM_DEMO__.map;
                        m.jumpTo({ center: [-82.62, 27.79], zoom: 12.6, pitch: 0, bearing: 0 });
                    }"""
                )
                page.wait_for_timeout(1500)

                def _inspect_layers() -> dict[str, Any]:
                    return map_frame.evaluate(
                        """() => {
                            const m = window.__TERRAZIM_DEMO__.map;
                            const layers = (m.getStyle()?.layers || []).map((l, idx) => {
                                let vis = 'visible';
                                try {
                                    vis = m.getLayoutProperty(l.id, 'visibility') || 'visible';
                                } catch {}
                                let opacity = null;
                                try {
                                    if (l.type === 'raster') {
                                        opacity = m.getPaintProperty(l.id, 'raster-opacity');
                                    }
                                } catch {}
                                return { id: l.id, type: l.type, idx, vis, opacity };
                            });
                            const canvas = m.getCanvas();
                            let nonUniform = false;
                            let sampleHash = '';
                            try {
                                const dataUrl = canvas.toDataURL('image/png');
                                sampleHash = dataUrl.slice(0, 64) + ':' + dataUrl.length;
                                nonUniform = dataUrl.length > 4000;
                            } catch {}
                            return {
                                layers,
                                pitch: Math.round(m.getPitch()),
                                zoom: Number(m.getZoom().toFixed(2)),
                                hasTerrainObj: m.getTerrain() !== null,
                                viewMode: window.__TERRAZIM_DEMO__.getViewMode(),
                                nonUniform,
                                sampleHash,
                            };
                        }"""
                    )

                def _assert_canonical_zorder(layers: list[dict[str, Any]], mode_name: str) -> None:
                    by_id = {l["id"]: l["idx"] for l in layers}
                    relief_idx = by_id.get("terrazim-relief-layer")
                    img_indices = [
                        l["idx"]
                        for l in layers
                        if l["id"] == "terrazim-imagery-layer" or l["id"].startswith("terrazim-imagery-layer-")
                    ]
                    street_indices = [
                        l["idx"]
                        for l in layers
                        if l["id"].startswith("streetzim") and not l["id"].startswith("streetzim-poi")
                    ]
                    trail_indices = [
                        l["idx"] for l in layers if l["id"].startswith("terrazim-trails-")
                    ]
                    cov_idx = by_id.get("nosignal-coverage-outlines-line")

                    if relief_idx is not None and img_indices:
                        assert relief_idx < min(img_indices), (
                            f"[{mode_name}] Z-ORDER BUG: relief ({relief_idx}) must be BELOW imagery ({img_indices})"
                        )
                    if img_indices and street_indices:
                        assert max(img_indices) < min(street_indices), (
                            f"[{mode_name}] Z-ORDER BUG: imagery ({img_indices}) must be BELOW streetzim ({street_indices})"
                        )
                    if relief_idx is not None and street_indices:
                        assert relief_idx < min(street_indices), (
                            f"[{mode_name}] Z-ORDER BUG: relief ({relief_idx}) must be BELOW streetzim ({street_indices})"
                        )
                    if street_indices and trail_indices:
                        # Trails sit above streetzim MVT water/roads/buildings (and below road labels)
                        street_mvt_base_indices = [
                            l["idx"]
                            for l in layers
                            if l["id"].startswith("streetzim")
                            and l["id"].endswith(("-water", "-waterway", "-roads-casing", "-roads", "-buildings"))
                        ]
                        if street_mvt_base_indices:
                            assert max(street_mvt_base_indices) < min(trail_indices), (
                                f"[{mode_name}] Z-ORDER BUG: street MVT ({street_mvt_base_indices}) must be BELOW trails ({trail_indices})"
                            )
                    road_label_indices = [
                        l["idx"]
                        for l in layers
                        if l["id"].startswith("streetzim") and l["id"].endswith("-road-labels")
                    ]
                    if trail_indices and road_label_indices:
                        assert max(trail_indices) < min(road_label_indices), (
                            f"[{mode_name}] Z-ORDER BUG: trails ({trail_indices}) must be BELOW road labels ({road_label_indices})"
                        )
                    if cov_idx is not None and street_indices:
                        assert max(street_indices) < cov_idx, (
                            f"[{mode_name}] Z-ORDER BUG: streetzim ({street_indices}) must be BELOW coverage outlines ({cov_idx})"
                        )

                mode_png_hashes: dict[str, str] = {}

                # MODE 1: Streets (2D, relief OFF, imagery OFF, crisp roads/water/labels)
                page.locator("#view-btn-streets").click()
                page.wait_for_timeout(1600)
                st_streets = _inspect_layers()
                _assert_canonical_zorder(st_streets["layers"], "streets")
                by_id_s = {l["id"]: l for l in st_streets["layers"]}
                assert st_streets["viewMode"] == "streets"
                assert st_streets["pitch"] <= 2, f"Streets mode should be flat 2D, got pitch={st_streets['pitch']}"
                if "terrazim-relief-layer" in by_id_s:
                    assert by_id_s["terrazim-relief-layer"]["vis"] == "none", (
                        f"STREETS WASHOUT BUG: terrazim-relief-layer is visible in Streets mode! {by_id_s['terrazim-relief-layer']}"
                    )
                for lyr in st_streets["layers"]:
                    if lyr["id"] == "terrazim-imagery-layer" or lyr["id"].startswith("terrazim-imagery-layer-"):
                        assert lyr["vis"] == "none", f"Imagery must be hidden in Streets mode: {lyr}"
                street_lyrs = [l for l in st_streets["layers"] if l["id"].startswith("streetzim")]
                assert len(street_lyrs) >= 3, f"Expected mounted streetzim vector layers, got {street_lyrs}"
                assert any(l["vis"] == "visible" for l in street_lyrs), f"StreetZIM layers not visible: {street_lyrs}"
                shot_bytes = page.screenshot()
                mode_png_hashes["streets"] = hashlib.sha256(shot_bytes).hexdigest()
                if shot_dir:
                    (shot_dir / "stack_1_streets.png").write_bytes(shot_bytes)

                # MODE 2: Topo (2D, relief ON, imagery OFF, streets/trails above relief)
                page.locator("#view-btn-topo").click()
                page.wait_for_timeout(1600)
                st_topo = _inspect_layers()
                _assert_canonical_zorder(st_topo["layers"], "topo")
                by_id_t = {l["id"]: l for l in st_topo["layers"]}
                assert st_topo["viewMode"] == "topo"
                assert st_topo["pitch"] <= 2, f"Topo mode should be flat 2D, got pitch={st_topo['pitch']}"
                assert "terrazim-relief-layer" in by_id_t and by_id_t["terrazim-relief-layer"]["vis"] == "visible", (
                    f"Topo mode must show terrazim-relief-layer: {by_id_t.get('terrazim-relief-layer')}"
                )
                for lyr in st_topo["layers"]:
                    if lyr["id"] == "terrazim-imagery-layer" or lyr["id"].startswith("terrazim-imagery-layer-"):
                        assert lyr["vis"] == "none", f"Imagery must be hidden in Topo mode: {lyr}"
                shot_bytes = page.screenshot()
                mode_png_hashes["topo"] = hashlib.sha256(shot_bytes).hexdigest()
                if shot_dir:
                    (shot_dir / "stack_2_topo.png").write_bytes(shot_bytes)

                # MODE 3: 3D Hybrid (Tilted 3D, Satellite imagery ON opaque 1.0, relief OFF = zero mint-green!)
                page.locator("#view-btn-3d-hybrid").click()
                page.wait_for_timeout(2000)
                st_hybrid = _inspect_layers()
                _assert_canonical_zorder(st_hybrid["layers"], "3d-hybrid")
                by_id_h = {l["id"]: l for l in st_hybrid["layers"]}
                assert st_hybrid["viewMode"] == "3d-hybrid"
                assert st_hybrid["pitch"] >= 45, f"3D Hybrid must tilt camera, got pitch={st_hybrid['pitch']}"
                assert st_hybrid["hasTerrainObj"] is True, "3D Hybrid must enable MapLibre 3D terrain!"
                img_lyrs_h = [
                    l
                    for l in st_hybrid["layers"]
                    if l["id"] == "terrazim-imagery-layer" or l["id"].startswith("terrazim-imagery-layer-")
                ]
                assert len(img_lyrs_h) >= 1 and any(l["vis"] == "visible" for l in img_lyrs_h), (
                    f"3D Hybrid must display Satellite Imagery layer! img_lyrs={img_lyrs_h}"
                )
                for lyr in img_lyrs_h:
                    if lyr["vis"] == "visible" and lyr["opacity"] is not None:
                        assert float(lyr["opacity"]) >= 0.99, (
                            f"3D Hybrid imagery must be opaque 1.0 (zero relief washout), got {lyr}"
                        )
                if "terrazim-relief-layer" in by_id_h:
                    assert by_id_h["terrazim-relief-layer"]["vis"] == "none", (
                        f"3D HYBRID WASHOUT BUG: terrazim-relief-layer must be HIDDEN under Satellite Imagery! {by_id_h['terrazim-relief-layer']}"
                    )
                shot_bytes = page.screenshot()
                mode_png_hashes["3d-hybrid"] = hashlib.sha256(shot_bytes).hexdigest()
                if shot_dir:
                    (shot_dir / "stack_3_3d_hybrid.png").write_bytes(shot_bytes)

                # MODE 4: 3D LiDAR (Tilted 3D, relief ON, imagery OFF, streets/water/labels above relief)
                page.locator("#view-btn-3d-lidar").click()
                page.wait_for_timeout(2000)
                st_lidar = _inspect_layers()
                _assert_canonical_zorder(st_lidar["layers"], "3d-lidar")
                by_id_l = {l["id"]: l for l in st_lidar["layers"]}
                assert st_lidar["viewMode"] == "3d-lidar"
                assert st_lidar["pitch"] >= 45, f"3D LiDAR must tilt camera, got pitch={st_lidar['pitch']}"
                assert st_lidar["hasTerrainObj"] is True, "3D LiDAR must enable MapLibre 3D terrain!"
                assert "terrazim-relief-layer" in by_id_l and by_id_l["terrazim-relief-layer"]["vis"] == "visible", (
                    f"3D LiDAR must show terrazim-relief-layer: {by_id_l.get('terrazim-relief-layer')}"
                )
                for lyr in st_lidar["layers"]:
                    if lyr["id"] == "terrazim-imagery-layer" or lyr["id"].startswith("terrazim-imagery-layer-"):
                        assert lyr["vis"] == "none", f"Imagery must be hidden in 3D LiDAR mode: {lyr}"
                shot_bytes = page.screenshot()
                mode_png_hashes["3d-lidar"] = hashlib.sha256(shot_bytes).hexdigest()
                if shot_dir:
                    (shot_dir / "stack_4_3d_lidar.png").write_bytes(shot_bytes)

                # All 4 View Dock modes must render visibly distinct frames!
                assert len(set(mode_png_hashes.values())) == 4, (
                    f"Expected 4 visually distinct rendered modes, got duplicate hashes: {mode_png_hashes}"
                )

                # CHECK 4: Yosemite 3D check when bundled Yosemite pack is present
                if has_yosemite:
                    map_frame.evaluate(
                        """() => {
                            const m = window.__TERRAZIM_DEMO__.map;
                            m.jumpTo({ center: [-119.58, 37.74], zoom: 12.2, pitch: 60, bearing: 35 });
                        }"""
                    )
                    page.wait_for_timeout(1200)
                    st_yosemite = _inspect_layers()
                    assert st_yosemite["hasTerrainObj"] is True and st_yosemite["pitch"] >= 45

                assert page_errors == [], f"Uncaught JS page errors during multi-layer stacking QA: {page_errors}"
                strict_console = [
                    e
                    for e in console_errors
                    if "status of 404" not in e
                    and "Failed to load resource: the server responded with a status of 404" not in e
                ]
                assert strict_console == [], f"Console/CSP errors during multi-layer stacking QA: {strict_console}"
                browser.close()
    finally:
        shell_srv.shutdown()
        shell_srv.server_close()
