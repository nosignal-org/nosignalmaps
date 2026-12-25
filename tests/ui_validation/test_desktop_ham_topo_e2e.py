"""Exhaustive Playwright E2E validation for Desktop HAM-UI (`viewer/dist-ham/`)
and 2D Topo (`viewer/dist-topo/`) backed by a real local multi-ZIM server.

Set `CUJ_ZIM_DIR` to a directory containing real `.zim` archives (e.g., Zion
terrain/imagery/trails/basemap) to exercise real LiDAR elevation patches,
CanvasSource RF viewsheds, dual-site relays, and live client-side vector
contours. When `CUJ_ZIM_DIR` is unset, the test still boots cleanly against an
offline synthetic catalog + callsign shard.
"""

from __future__ import annotations

import http.server
import json
import mimetypes
import os
from pathlib import Path
import re
import socket
import socketserver
import threading
from typing import Any
from urllib.parse import unquote, urlparse

import libzim.reader
from playwright.sync_api import BrowserContext, Page, Route, sync_playwright
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
VIEWER_DIR = REPO_ROOT / "viewer"
DIST_HAM = VIEWER_DIR / "dist-ham"
DIST_TOPO = VIEWER_DIR / "dist-topo"

SYNTHETIC_CALLSIGN_ENTRIES: dict[str, tuple[str, bytes]] = {
    "ham_calls/map-config.json": (
        "application/json",
        json.dumps(
            {
                "schema": "openmapzim.ham-config.v1",
                "layerKind": "ham",
                "packTier": "ham_callsigns",
                "dataOnly": True,
                "sources": {"hamCallsigns": "uls/{c0}/{c1}{c2}.json"},
            }
        ).encode("utf-8"),
    ),
    "ham_calls/index/stations.json": ("application/json", b'{"stations":[]}'),
    "ham_calls/satellites/amateur.json": ("application/json", b'{"satellites":[]}'),
    "ham_calls/uls/W/1A.json": (
        "application/json",
        json.dumps(
            {
                "prefix": "uls/W/1A.json",
                "records": [
                    {
                        "callsign": "W1AW",
                        "country": "US",
                        "name": "ARRL Headquarters",
                        "license_class": "E",
                        "city": "Newington",
                        "state": "CT",
                    }
                ],
            }
        ).encode("utf-8"),
    ),
    "ham_calls/uls/K/6_.json": (
        "application/json",
        json.dumps(
            {
                "prefix": "uls/K/6_.json",
                "records": [
                    {
                        "callsign": "K6ZION",
                        "country": "US",
                        "name": "Zion Canyon Relay Club",
                        "license_class": "G",
                        "city": "Springdale",
                        "state": "UT",
                    }
                ],
            }
        ).encode("utf-8"),
    ),
    "ham_calls/uls/W/6K.json": (
        "application/json",
        json.dumps(
            {
                "prefix": "uls/W/6K.json",
                "records": [
                    {
                        "callsign": "W6/K1A",
                        "country": "US",
                        "name": "Portable Slash Test",
                        "license_class": "E",
                        "city": "St. George",
                        "state": "UT",
                    }
                ],
            }
        ).encode("utf-8"),
    ),
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _load_zim_archives() -> tuple[dict[str, libzim.reader.Archive], list[dict[str, Any]]]:
    """Discover all valid `.zim` archives from `CUJ_ZIM_DIR` (if configured)."""
    archives: dict[str, libzim.reader.Archive] = {}
    packs: list[dict[str, Any]] = []
    raw_dir = os.environ.get("CUJ_ZIM_DIR", "").strip()
    if raw_dir:
        zim_dir = Path(raw_dir)
        if zim_dir.is_dir():
            for zp in sorted(zim_dir.glob("*.zim")):
                try:
                    arch = libzim.reader.Archive(zp)
                except Exception:
                    # Skip non-ZIM canary or partial slice files gracefully
                    continue
                slug = zp.stem
                archives[slug] = arch
                cfg: dict[str, Any] = {}
                if arch.has_entry_by_path("map-config.json"):
                    try:
                        cfg = json.loads(
                            bytes(arch.get_entry_by_path("map-config.json").get_item().content)
                        )
                    except Exception:
                        cfg = {}
                packs.append(
                    {
                        "filename": zp.name,
                        "id": slug,
                        "title": cfg.get("title", slug),
                        "region": cfg.get("region", slug),
                        "layer_kind": cfg.get("layerKind"),
                        "content_base": f"/zims/{slug}/",
                        "bounds": cfg.get("bounds"),
                        "data_only": True,
                    }
                )
    return archives, packs


def _start_offline_viewer_server(
    dist_dir: Path,
    *,
    include_callsign_shard: bool = False,
) -> tuple[_ThreadingHTTPServer, str, bool]:
    """Serve `dist_dir` + mounted `CUJ_ZIM_DIR` archives over loopback."""
    archives, packs = _load_zim_archives()
    has_real_terrain = any(
        "terrazim" in p["id"].lower() and "imagery" not in p["id"].lower() and "trails" not in p["id"].lower()
        for p in packs
    )
    catalog_packs = list(packs)
    if include_callsign_shard:
        catalog_packs.append(
            {
                "filename": "ham_callsigns_na.zim",
                "id": "ham_callsigns_na",
                "title": "Offline Callsign Shard",
                "layer_kind": "ham",
                "content_base": "/ham_calls/",
                "data_only": True,
            }
        )

    dist_resolved = dist_dir.resolve()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, mime: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self) -> None:
            req_path = unquote(urlparse(self.path).path)
            if req_path == "/api/catalog.json":
                self._send(200, "application/json", json.dumps({"packs": catalog_packs}).encode("utf-8"))
                return
            if req_path == "/catalog/v2/entries":
                self._send(
                    200,
                    "application/atom+xml",
                    b'<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>',
                )
                return
            if req_path == "/api/health":
                self._send(200, "application/json", b'{"ok":true,"ham":false}')
                return
            if req_path == "/favicon.ico":
                self._send(200, "image/x-icon", b"")
                return

            rel_key = req_path.lstrip("/")
            if include_callsign_shard and rel_key in SYNTHETIC_CALLSIGN_ENTRIES:
                mime, data = SYNTHETIC_CALLSIGN_ENTRIES[rel_key]
                self._send(200, mime, data)
                return

            if req_path.startswith("/zims/"):
                parts = req_path[len("/zims/") :].split("/", 1)
                slug = parts[0]
                rel = parts[1] if len(parts) > 1 else ""
                arch = archives.get(slug)
                if arch and rel and arch.has_entry_by_path(rel):
                    item = arch.get_entry_by_path(rel).get_item()
                    data = bytes(item.content)
                    mime = item.mimetype or "application/octet-stream"
                    self._send(200, mime, data)
                    return
                self._send(404, "text/plain", b"not found")
                return

            rel_file = rel_key or "index.html"
            fp = (dist_resolved / rel_file).resolve()
            if fp.is_file() and str(fp).startswith(str(dist_resolved)):
                mime = mimetypes.guess_type(fp.name)[0] or "application/octet-stream"
                if fp.suffix == ".pbf":
                    mime = "application/x-protobuf"
                self._send(200, mime, fp.read_bytes())
                return
            self._send(404, "text/plain", b"not found")

    port = _free_port()
    srv = _ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}", has_real_terrain


def _attach_guards(page: Page) -> dict[str, list[str]]:
    """Install strict air-gap, CSP, console, pageerror, and HTTP >= 400 monitors."""
    telemetry: dict[str, list[str]] = {
        "external_requests": [],
        "console_errors": [],
        "page_errors": [],
        "http_errors": [],
    }

    def _route_guard(route: Route) -> None:
        url = route.request.url
        if url.startswith("http://127.0.0.1:") or url.startswith("data:") or url.startswith("blob:"):
            route.continue_()
        else:
            telemetry["external_requests"].append(url)
            route.abort()

    page.route("**/*", _route_guard)
    page.on(
        "console",
        lambda msg: telemetry["console_errors"].append(msg.text) if msg.type == "error" else None,
    )
    page.on("pageerror", lambda err: telemetry["page_errors"].append(str(err)))
    page.on(
        "response",
        lambda resp: telemetry["http_errors"].append(f"{resp.status} {resp.url}")
        if resp.status >= 400
        else None,
    )
    page.add_init_script(
        """
        window.__CSP_VIOLATIONS__ = [];
        window.addEventListener('securitypolicyviolation', (e) => {
          window.__CSP_VIOLATIONS__.push(
            `${e.effectiveDirective}: ${e.blockedURI || 'inline'}`
          );
        });
        """
    )
    return telemetry


def _assert_zero_errors(page: Page, telemetry: dict[str, list[str]], map_errors: list[str]) -> None:
    csp_violations = page.evaluate("() => window.__CSP_VIOLATIONS__ || []")
    assert csp_violations == [], f"CSP violations detected: {csp_violations}"
    assert telemetry["external_requests"] == [], f"Air-gap violation: {telemetry['external_requests']}"
    assert telemetry["page_errors"] == [], f"Uncaught page errors: {telemetry['page_errors']}"
    assert telemetry["http_errors"] == [], f"HTTP >=400 errors: {telemetry['http_errors']}"
    assert telemetry["console_errors"] == [], f"Console errors: {telemetry['console_errors']}"
    assert map_errors == [], f"MapLibre errors: {map_errors}"


def _launch_chromium(pw: Any):
    return pw.chromium.launch(
        headless=True,
        args=[
            "--enable-webgl",
            "--ignore-gpu-blocklist",
            "--use-gl=angle",
            "--use-angle=swiftshader",
        ],
    )


def test_desktop_ham_ui_exhaustive_e2e(tmp_path: Path) -> None:
    """Exercise EVERY button, input, slider, tab, layer, overlay, and export in HAM-UI."""
    assert (DIST_HAM / "index.html").is_file(), "viewer/dist-ham/index.html missing (run npm run build:ham)"
    srv, base_url, has_real_terrain = _start_offline_viewer_server(DIST_HAM, include_callsign_shard=True)

    try:
        with sync_playwright() as pw:
            browser = _launch_chromium(pw)
            ctx: BrowserContext = browser.new_context(
                viewport={"width": 1280, "height": 840},
                accept_downloads=True,
            )
            page = ctx.new_page()
            telemetry = _attach_guards(page)

            page.goto(base_url, wait_until="domcontentloaded")
            page.wait_for_function("() => Boolean(window.__NOSIGNALMAPS_HAM_DEMO__)", timeout=15000)
            page.wait_for_timeout(1200)

            # 1. Verify initial telemetry strip (Maidenhead grid, elevation, WMM25, edge, band)
            grid8 = (page.text_content("#ham-hud-grid") or "").strip()
            assert re.fullmatch(r"[A-R]{2}\d{2}[a-x]{2}\d{2}", grid8), f"Invalid 8-char Maidenhead: {grid8}"
            if has_real_terrain:
                assert grid8.startswith("DM37"), f"Expected Zion grid DM37*, got {grid8}"
            assert "m" in (page.text_content("#ham-hud-elev") or "")
            assert "°" in (page.text_content("#ham-hud-wmm") or "")
            assert "m " in (page.text_content("#ham-hud-edge") or "")
            assert "146.0 MHz" in (page.text_content("#ham-hud-band") or "")

            # 2. Theme toggle (Red OLED -> Day -> Red OLED)
            init_state = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState()")
            assert init_state["theme"] == "red-light"
            assert init_state["oledMode"] is True
            assert page.evaluate("() => getComputedStyle(document.body).backgroundColor") == "rgb(0, 0, 0)"

            page.click("#btn-ham-theme")
            page.wait_for_timeout(150)
            assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().theme") == "day"
            assert page.text_content("#btn-ham-theme") == "Day"
            page.click("#btn-ham-theme")
            page.wait_for_timeout(150)
            assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().theme") == "red-light"

            # 3. Settings drawer: Gloved mode toggle + Map Layer toggles (Imagery, Trails, Relief)
            page.click("#btn-ham-settings")
            page.wait_for_selector("#ham-settings-panel", state="visible")
            page.click("#btn-ham-gloved")
            assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().glovedMode") is False
            page.click("#btn-ham-gloved")
            assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().glovedMode") is True

            if has_real_terrain:
                assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().imageryVisible") is True
                page.uncheck("#chk-ham-imagery")
                assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().imageryVisible") is False
                page.check("#chk-ham-imagery")
                assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().imageryVisible") is True

                page.uncheck("#chk-ham-trails")
                assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().trailsVisible") is False
                page.check("#chk-ham-trails")
                assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().trailsVisible") is True

                page.uncheck("#chk-ham-relief")
                page.check("#chk-ham-relief")

            page.click("#btn-ham-settings")
            assert page.is_hidden("#ham-settings-panel")

            # 4. Collapse & reopen workbench
            page.click("#btn-ham-collapse")
            assert page.get_attribute("#btn-ham-collapse", "aria-expanded") == "false"
            assert page.text_content("#btn-ham-collapse") == "Open"
            page.click("#btn-ham-collapse")
            assert page.get_attribute("#btn-ham-collapse", "aria-expanded") == "true"
            assert page.text_content("#btn-ham-collapse") == "Hide"

            # 5. TAB 1 — Fresnel LOS Link Budget (Band presets, freq, k-factor, AGL, TX dBm, Gain dBi, RX sens)
            fspl_by_band: dict[str, float] = {}
            for freq_val in ("146", "440", "915", "5800"):
                page.select_option("#select-ham-band", freq_val)
                page.wait_for_timeout(120)
                assert page.input_value("#input-ham-freq") == freq_val
                assert f"{float(freq_val):.1f} MHz" == (page.text_content("#ham-hud-band") or "").strip()
                fspl_txt = (page.text_content("#val-rf-fspl") or "").replace(" dB", "").strip()
                fspl_by_band[freq_val] = float(fspl_txt)
            # Higher frequency must yield strictly higher FSPL
            assert fspl_by_band["146"] < fspl_by_band["440"] < fspl_by_band["915"] < fspl_by_band["5800"]

            # Test antenna gain, TX power, AGL, k-factor, RX sensitivity, 3D Fresnel, True Scale, Clutter checkboxes
            page.select_option("#select-ham-band", "146")
            page.select_option("#select-ham-k", "1.0")
            page.select_option("#select-ham-k", "2.0")
            page.select_option("#select-ham-k", "1.3333")
            page.fill("#input-ham-tx-agl", "15")
            page.fill("#input-ham-tx-dbm", "40")
            page.fill("#input-ham-rx-sens", "-120")
            page.fill("#input-ham-gain-dbi", "0")
            page.click("#btn-rf-analyze")
            page.wait_for_timeout(150)
            margin_0 = float((page.text_content("#val-rf-margin") or "0").replace(" dB", "").replace("+", "").strip())

            page.fill("#input-ham-gain-dbi", "6")
            page.click("#btn-rf-analyze")
            page.wait_for_timeout(150)
            margin_6 = float((page.text_content("#val-rf-margin") or "0").replace(" dB", "").replace("+", "").strip())
            # +6 dBi on both TX & RX adds +12.0 dB to link margin
            assert abs((margin_6 - margin_0) - 12.0) <= 0.2, f"Expected +12 dB gain delta, got {margin_6 - margin_0}"

            assert page.locator("#ham-rf-chart svg").count() == 1
            page.click("#btn-rf-3d")
            assert page.get_attribute("#btn-rf-3d", "aria-pressed") == "false"
            page.click("#btn-rf-3d")
            assert page.get_attribute("#btn-rf-3d", "aria-pressed") == "true"

            page.check("#chk-rf-truescale")
            page.uncheck("#chk-rf-truescale")
            page.check("#chk-rf-clutter")
            assert "0.0 dB" in (page.text_content("#val-rf-clutter") or "")
            page.uncheck("#chk-rf-clutter")

            # 6. RF Viewshed — click button + tap Zion ridge on map canvas -> verify CanvasSource renders!
            page.click("#btn-rf-viewshed")
            page.wait_for_timeout(700)
            assert page.get_attribute("#btn-rf-viewshed", "aria-pressed") == "true"
            assert page.is_visible("#ham-rf-pick-status")
            before_center = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().activeCenter")

            # Tap a ridge location on the exposed right side of the map canvas (outside 400px left rail)
            map_box = page.locator("#ham-map").bounding_box()
            assert map_box is not None
            page.mouse.click(map_box["x"] + 820, map_box["y"] + 340)
            page.wait_for_timeout(900)

            vs_state = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState()")
            assert vs_state["activeCenter"] != before_center, "Tapping map in Viewshed mode should move TX site"
            assert vs_state["viewshedVisible"] is True
            assert vs_state["viewshedRendered"] is True
            assert vs_state["viewshedNonZeroPixels"] > 0, "CanvasSource viewshed must render non-zero RGBA pixels"
            assert "Viewshed" in (page.text_content("#val-rf-diff") or "")

            # 7. Dual-Site Relay / Repeater Finder — click button + tap Site A & Site B on map!
            page.fill("#input-ham-tx-agl", "25")
            page.click("#btn-rf-relay")
            page.wait_for_timeout(500)
            assert page.get_attribute("#btn-rf-relay", "aria-pressed") == "true"
            assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().pickMode") == "relay-a"

            # Tap Site A then Site B near each other on Zion rim so mutual visibility is guaranteed
            page.mouse.click(map_box["x"] + 780, map_box["y"] + 360)
            page.wait_for_timeout(300)
            assert page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState().pickMode") == "relay-b"
            page.mouse.click(map_box["x"] + 840, map_box["y"] + 380)
            page.wait_for_timeout(900)

            relay_state = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState()")
            relay_txt = page.text_content("#val-rf-diff") or ""
            assert relay_txt.startswith("Relay ") and "/" in relay_txt, f"Unexpected relay readout: {relay_txt}"
            assert relay_state["relayVisible"] is True
            assert relay_state["relayRendered"] is True
            assert relay_state["relayNonZeroPixels"] > 0, f"Dual-site relay must render mutual visibility pixels ({relay_txt})"

            # 8. Clear / Reset button — clears viewshed & relay overlays cleanly
            page.click("#btn-rf-clear")
            page.wait_for_timeout(250)
            cleared_state = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState()")
            assert cleared_state["pickMode"] == "none"
            assert cleared_state["viewshedVisible"] is False
            assert cleared_state["relayVisible"] is False
            assert page.is_hidden("#ham-rf-pick-status")

            # 9. TAB 2 — Horizon, HFTA/Gpredict Exports, NCDXF, SGP4, Great Circle, Greyline, Aurora
            page.click("#tab-horizon")
            page.click("#btn-horizon-run")
            page.wait_for_selector("#ham-horizon-svg svg", timeout=8000)
            assert page.locator("#ham-horizon-svg svg").count() == 1

            with page.expect_download() as dl_hfta:
                page.click("#btn-export-hfta")
            hfta_path = dl_hfta.value.path()
            assert dl_hfta.value.suggested_filename == "horizon_hfta.pro"
            assert "AZIMUTH" in Path(hfta_path).read_text(encoding="utf-8")

            with page.expect_download() as dl_hrz:
                page.click("#btn-export-gpredict")
            hrz_path = dl_hrz.value.path()
            assert dl_hrz.value.suggested_filename == "horizon_gpredict.hrz"
            assert len(Path(hrz_path).read_text(encoding="utf-8").splitlines()) == 360

            assert "Slot " in (page.text_content("#ham-ncdxf-readout") or "")
            page.click("#btn-sgp4-run")
            page.wait_for_timeout(200)
            assert "passes" in (page.text_content("#ham-sgp4-list") or "")

            page.fill("#input-gc-grid", "FN31pr")
            page.click("#btn-gc-run")
            gc_txt = page.text_content("#ham-gc-readout") or ""
            assert "SP " in gc_txt and "LP " in gc_txt and "km" in gc_txt

            page.fill("#input-gc-grid", "INVALID!!!")
            page.click("#btn-gc-run")
            assert "Invalid target" in (page.text_content("#ham-gc-readout") or "")

            page.locator("#input-greyline-min").fill("540")
            page.locator("#input-greyline-min").dispatch_event("input")
            assert page.text_content("#val-greyline-utc") == "09:00"
            page.click("#btn-greyline-toggle")
            assert page.get_attribute("#btn-greyline-toggle", "aria-pressed") == "true"
            page.click("#btn-aurora-toggle")
            assert page.get_attribute("#btn-aurora-toggle", "aria-pressed") == "true"

            # 10. TAB 3 — Grids & Parks (Maidenhead level 4/6/8, toggle, SOTA 25m AZ, POTA)
            page.click("#tab-grids")
            for lvl in ("4", "8", "6"):
                page.select_option("#select-grid-level", lvl)
                page.wait_for_timeout(80)
                assert "Locator " in (page.text_content("#ham-rover-hud") or "")
            page.click("#btn-grid-toggle")
            assert page.text_content("#btn-grid-toggle") == "Grid: OFF"
            page.click("#btn-grid-toggle")
            assert page.text_content("#btn-grid-toggle") == "Grid: ON"

            page.click("#btn-sota-az")
            page.wait_for_timeout(450)
            assert "Peak " in (page.text_content("#ham-sota-readout") or "")
            page.click("#btn-pota-check")
            page.wait_for_timeout(150)
            assert "Point-Only" in (page.text_content("#ham-sota-readout") or "")

            # 11. TAB 4 — Reachable Stations & Callsign Search UI
            page.click("#tab-stations")
            page.locator("#input-reach-radius").fill("80")
            page.locator("#input-reach-radius").dispatch_event("input")
            assert page.text_content("#val-reach-radius") == "80 km"
            page.click("#btn-reachable-run")
            page.wait_for_timeout(250)
            assert page.locator("#ham-reachable-tbody tr").count() >= 2

            for q, expected in (("W1AW", "ARRL"), ("K6", "K6ZION"), ("W6/K1A", "W6/K1A")):
                page.fill("#input-callsign-q", q)
                page.click("#btn-callsign-search")
                page.wait_for_timeout(150)
                assert expected in (page.text_content("#ham-callsign-results") or "")
            page.fill("#input-callsign-q", "W1AX")
            page.click("#btn-callsign-search")
            page.wait_for_timeout(150)
            assert "No local matches found" in (page.text_content("#ham-callsign-results") or "")

            # 12. TAB 5 — Foxhunt (Add bearings + Terrain-Mask Solve) & BYO CHIRP Import / Exports
            page.click("#tab-foxhunt")
            for brg in ("45", "315", "135"):
                page.fill("#input-fox-brg", brg)
                page.fill("#input-fox-bw", "8")
                page.click("#btn-fox-add")
            assert "3 bearings plotted" in (page.text_content("#ham-fox-readout") or "")
            assert page.is_checked("#chk-fox-terrain")
            page.click("#btn-fox-solve")
            page.wait_for_timeout(600)
            fox_txt = page.text_content("#ham-fox-readout") or ""
            assert "Centroid " in fox_txt and "Terrain-Mask ON" in fox_txt

            chirp_csv = tmp_path / "byo_test.csv"
            chirp_csv.write_text(
                "Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,DtcsCode,DtcsPolarity,Mode,TStep,Skip,Comment,Latitude,Longitude\n"
                "1,ZION-BYO,146.520,,0.000,,100.0,100.0,023,NN,FM,5.00,,Zion Simplex,37.2692,-112.9480\n",
                encoding="utf-8",
            )
            page.set_input_files("#input-byo-csv", str(chirp_csv))
            page.wait_for_timeout(250)
            assert "Imported 1 local_byo CHIRP channels" in (page.text_content("#ham-io-status") or "")

            with page.expect_download() as dl_chirp:
                page.click("#btn-export-chirp")
            assert "ZION-BYO" in Path(dl_chirp.value.path()).read_text(encoding="utf-8")

            with page.expect_download() as dl_atak:
                page.click("#btn-export-atak")
            assert Path(dl_atak.value.path()).read_bytes()[:2] == b"PK"

            with page.expect_download() as dl_gpx:
                page.click("#btn-export-gpx")
            assert "<gpx" in Path(dl_gpx.value.path()).read_text(encoding="utf-8")

            final_state = page.evaluate("() => window.__NOSIGNALMAPS_HAM_DEMO__.getState()")
            assert final_state["webglErrors"] == []
            _assert_zero_errors(page, telemetry, final_state["mapErrors"])
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_desktop_topo_2d_exhaustive_e2e(tmp_path: Path) -> None:
    """Exercise EVERY button, input, slider, layer, unit switch, coord format, measure & print in 2D Topo."""
    assert (DIST_TOPO / "index.html").is_file(), "viewer/dist-topo/index.html missing (run npm run build:topo)"
    srv, base_url, has_real_terrain = _start_offline_viewer_server(DIST_TOPO, include_callsign_shard=False)

    try:
        with sync_playwright() as pw:
            browser = _launch_chromium(pw)
            ctx: BrowserContext = browser.new_context(
                viewport={"width": 1280, "height": 840},
                accept_downloads=True,
                geolocation={"latitude": 37.2692, "longitude": -112.9480},
                permissions=["geolocation"],
            )
            page = ctx.new_page()
            telemetry = _attach_guards(page)

            # Intercept window.print so print control can be verified non-blockingly
            page.add_init_script("window.__PRINT_CALLED__ = 0; window.print = () => { window.__PRINT_CALLED__ += 1; };")

            page.goto(base_url, wait_until="domcontentloaded")
            page.wait_for_function("() => Boolean(window.__NOSIGNALMAPS_TOPO_DEMO__)", timeout=15000)
            page.wait_for_timeout(1600)

            # 1. Verify initial Zion HUD telemetry + offline vector contour rendering
            init_state = page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState()")
            assert init_state["theme"] == "day"
            assert init_state["units"] == "ft"
            assert init_state["coordFormat"] == "MGRS"
            hud_mgrs = (page.text_content("#hud-mgrs") or "").strip()
            assert re.match(r"^\d{1,2}[C-X]\s+[A-Z]{2}\s+\d+\s+\d+$", hud_mgrs), f"Invalid MGRS HUD: {hud_mgrs}"
            if has_real_terrain:
                assert hud_mgrs.startswith("12S UG"), f"Expected Zion MGRS 12S UG*, got {hud_mgrs}"
                assert "ft" in (page.text_content("#hud-elev") or "")
                assert init_state["contourFeatureCount"] > 0, "Expected offline vector contours rendered over Zion"
            assert "°" in (page.text_content("#hud-decl-val") or "")

            # 2. Coordinate Format Cycling (MGRS -> DD -> DMS -> UTM -> MGRS)
            page.click("#btn-coord-format")
            assert page.text_content("#btn-coord-format") == "DD"
            dd_txt = (page.text_content("#hud-mgrs") or "").strip()
            assert "°" in dd_txt and ("N" in dd_txt or "S" in dd_txt) and ("W" in dd_txt or "E" in dd_txt), dd_txt

            page.click("#btn-coord-format")
            assert page.text_content("#btn-coord-format") == "DMS"
            dms_txt = (page.text_content("#hud-mgrs") or "").strip()
            assert "°" in dms_txt and "'" in dms_txt and '"' in dms_txt, dms_txt

            page.click("#btn-coord-format")
            assert page.text_content("#btn-coord-format") == "UTM"
            utm_txt = (page.text_content("#hud-mgrs") or "").strip()
            assert re.match(r"^\d{1,2}[NS]\s+\d+E\s+\d+N$", utm_txt), utm_txt

            page.click("#btn-coord-format")
            assert page.text_content("#btn-coord-format") == "MGRS"

            # Copy coordinates HUD button
            page.click("#btn-copy-mgrs")
            page.wait_for_timeout(150)
            assert page.is_visible("#topo-toast")

            # 3. Search / Jump form (lat/lon + pack name + invalid)
            page.fill("#topo-search-input", "37.2692, -112.9480")
            page.click(".topo-search-go")
            page.wait_for_timeout(750)
            assert "Jumped to 37.2692" in (page.text_content("#topo-toast") or "")

            if has_real_terrain:
                page.fill("#topo-search-input", "zion")
                page.click(".topo-search-go")
                page.wait_for_timeout(750)
                assert "Focused" in (page.text_content("#topo-toast") or "")

            # 4. Theme Toggle Cycle (Paper -> Night -> Red OLED -> Paper)
            assert page.text_content("#lbl-theme") == "Paper"
            page.click("#btn-theme")
            page.wait_for_timeout(200)
            assert page.text_content("#lbl-theme") == "Night"
            assert page.evaluate("() => document.body.dataset.theme") == "dim-night"

            page.click("#btn-theme")
            page.wait_for_timeout(200)
            assert page.text_content("#lbl-theme") == "Red OLED"
            assert page.evaluate("() => document.body.dataset.theme") == "red-light"
            assert page.evaluate("() => getComputedStyle(document.body).backgroundColor") == "rgb(0, 0, 0)"

            page.click("#btn-theme")
            page.wait_for_timeout(200)
            assert page.text_content("#lbl-theme") == "Paper"

            # 5. Layers Popover — toggle EVERY layer checkbox (incl. Satellite -> 0 404s!)
            page.click("#btn-layers-popover")
            page.wait_for_selector("#layers-popover", state="visible")
            for chk_id in ("#chk-contours", "#chk-woodland", "#chk-trails", "#chk-water", "#chk-mgrs"):
                page.uncheck(chk_id)
                page.wait_for_timeout(60)
                page.check(chk_id)
            page.check("#chk-imagery")
            page.wait_for_timeout(600)
            if has_real_terrain:
                assert page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().layers.imagery") is True
            page.uncheck("#chk-imagery")
            page.check("#chk-boundaries")
            page.uncheck("#chk-boundaries")
            page.click("#btn-layers-popover")
            assert page.is_hidden("#layers-popover")

            # 6. Advanced Drawer — Cartography Tab (ft/m switch, contour density, smooth LiDAR, sliders, gloved)
            page.click("#btn-advanced")
            page.wait_for_selector("#advanced-drawer", state="visible")

            page.click("#btn-unit-m")
            page.wait_for_timeout(600)
            assert page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().units") == "m"
            scale_m_txt = (page.text_content(".maplibregl-ctrl-scale") or "").lower()
            assert "km" in scale_m_txt or "m" in scale_m_txt, f"Expected metric scale bar, got {scale_m_txt}"
            if has_real_terrain:
                assert " m" in (page.text_content("#hud-elev") or "")

            page.click("#btn-unit-ft")
            page.wait_for_timeout(600)
            assert page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().units") == "ft"
            scale_ft_txt = (page.text_content(".maplibregl-ctrl-scale") or "").lower()
            assert "mi" in scale_ft_txt or "ft" in scale_ft_txt, f"Expected imperial scale bar, got {scale_ft_txt}"

            for density in ("coarse", "fine", "standard"):
                page.select_option("#sel-contour-density", density)
                page.wait_for_timeout(250)
                assert page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().density") == density

            page.uncheck("#chk-smooth-lidar")
            assert page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().smoothLidar") is False
            page.check("#chk-smooth-lidar")

            for rng_id, val_id, target_v in (
                ("#rng-hillshade", "#val-hillshade", "80"),
                ("#rng-woodland", "#val-woodland", "40"),
                ("#rng-imagery", "#val-imagery", "90"),
            ):
                page.locator(rng_id).fill(target_v)
                page.locator(rng_id).dispatch_event("input")
                assert page.text_content(val_id) == f"{target_v}%"

            page.check("#chk-gloved")
            assert page.evaluate("() => document.body.dataset.glovedMode") == "true"
            page.uncheck("#chk-gloved")

            # 7. Advanced Drawer — Layers / Multi-ZIM Packs Tab
            page.click('.topo-tab[data-tab="packs"]')
            page.wait_for_selector("#tab-panel-packs", state="visible")
            page.uncheck("#chk-streetzim")
            assert page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().layers.streetzim") is False
            page.check("#chk-streetzim")
            page.uncheck("#chk-footprints")
            page.check("#chk-footprints")
            if has_real_terrain:
                assert page.locator(".topo-pack-row").count() >= 1
                zion_focus = page.locator(".topo-pack-row", has_text="Zion").locator(".topo-pack-focus").first
                zion_focus.click()
                page.wait_for_timeout(650)

            # 8. Advanced Drawer — Tools Tab (Measure distance/bearing + Export GPX + Clear + Import + Print)
            page.click('.topo-tab[data-tab="tools"]')
            page.wait_for_selector("#tab-panel-tools", state="visible")

            # Test Tools coordinate format cycle + copy button
            page.click("#btn-tools-coord-format")
            assert "Format: DD" in (page.text_content("#btn-tools-coord-format") or "")
            page.click("#btn-copy-latlon")

            # Measure tool: activate, tap 2 points on left half of map (clear of right drawer)
            page.click("#btn-measure-start")
            assert page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().measuring") is True
            map_box = page.locator("#topo-map").bounding_box()
            assert map_box is not None
            page.mouse.click(map_box["x"] + 380, map_box["y"] + 360)
            page.wait_for_timeout(150)
            page.mouse.click(map_box["x"] + 540, map_box["y"] + 440)
            page.wait_for_timeout(300)

            m_stats = page.text_content("#measure-stats") or ""
            assert "Dist:" in m_stats and "Brg:" in m_stats and "°T" in m_stats and "°M" in m_stats and "(2 pts)" in m_stats, m_stats
            if has_real_terrain:
                page.wait_for_selector("#measure-chart svg", timeout=5000)
                assert page.locator("#measure-chart svg").count() == 1

            # Export GPX of measured track
            with page.expect_download() as dl_gpx:
                page.click("#btn-export-gpx")
            gpx_text = Path(dl_gpx.value.path()).read_text(encoding="utf-8")
            assert "<gpx" in gpx_text and "<trkpt" in gpx_text

            # Clear measured path & exit measure mode via FAB
            page.click("#btn-measure-clear")
            assert page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().measureCount") == 0
            assert "Tap map points" in (page.text_content("#measure-stats") or "")
            page.click("#btn-measure-start")  # stop measuring

            # Import GPX track file
            sample_gpx = tmp_path / "zion_sample.gpx"
            sample_gpx.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<gpx version="1.1" creator="test"><trk><name>Angels Trail</name><trkseg>'
                '<trkpt lat="37.2650" lon="-112.9500"><ele>1320</ele></trkpt>'
                '<trkpt lat="37.2692" lon="-112.9480"><ele>1760</ele></trkpt>'
                "</trkseg></trk></gpx>",
                encoding="utf-8",
            )
            page.set_input_files("#input-track-import", str(sample_gpx))
            page.wait_for_timeout(200)
            assert "Angels Trail" in (page.text_content("#track-status") or "")

            # Print Field Sheet button
            page.click("#btn-print-sheet")
            assert page.evaluate("() => window.__PRINT_CALLED__") == 1

            # Close Advanced drawer
            page.click("#btn-close-advanced")
            assert page.is_hidden("#advanced-drawer")

            # 9. Navigation FABs: Measure FAB, Zoom In/Out, Reset North, Locate/GPS
            page.click("#btn-measure-fab")
            assert page.get_attribute("#btn-measure-fab", "aria-pressed") == "true"
            page.click("#btn-measure-fab")
            assert page.get_attribute("#btn-measure-fab", "aria-pressed") == "false"

            z0 = page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().zoom")
            page.click("#btn-zoom-in")
            page.wait_for_timeout(350)
            z1 = page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().zoom")
            assert z1 > z0, f"Zoom-in did not increase zoom ({z0} -> {z1})"
            page.click("#btn-zoom-out")
            page.wait_for_timeout(350)
            z2 = page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().zoom")
            assert z2 < z1, f"Zoom-out did not decrease zoom ({z1} -> {z2})"

            page.click("#btn-north")
            page.wait_for_timeout(300)

            # Locate / GPS button centers on mocked Angels Landing geolocation
            page.click("#btn-gps")
            page.wait_for_timeout(750)
            gps_center = page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState().center")
            assert abs(gps_center[0] - (-112.9480)) < 0.01 and abs(gps_center[1] - 37.2692) < 0.01, (
                f"GPS button did not fly to mocked location: {gps_center}"
            )

            final_state = page.evaluate("() => window.__NOSIGNALMAPS_TOPO_DEMO__.getState()")
            _assert_zero_errors(page, telemetry, final_state["mapErrors"])
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
