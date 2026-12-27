"""Validation tests for declarative UI profiles (`openmapzim.ui-profile.v1`) and `pack-ui`."""

from __future__ import annotations

import copy
import functools
import http.server
import json
import os
from pathlib import Path
import socketserver
import threading
from typing import Any
from urllib.parse import urlparse

from click.testing import CliRunner
from libzim.reader import Archive
from playwright.sync_api import Page, Route, sync_playwright
import pytest

from terrazim.cli import main as cli_main
from terrazim.config import VIEWER_DIR
from terrazim.zim.ui_pack import (
    MAX_UI_ZIM_BYTES,
    UI_PROFILE_SCHEMA,
    default_ui_zim_filename,
    pack_ui_zim,
    validate_theme_css,
    validate_ui_profile_dict,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PROFILES_DIR = VIEWER_DIR / "src" / "ui_profiles"
TRAILRIG_PATH = PROFILES_DIR / "trailrig_overland.json"
RIDGELINE_PATH = PROFILES_DIR / "ridgeline_backcountry.json"
MAX_VIEWER_DIST_BYTES = 3_145_728


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _parse_rgb(css_color: str) -> tuple[int, int, int]:
    inner = css_color.strip()
    if inner.startswith("rgba("):
        inner = inner[5:-1]
    elif inner.startswith("rgb("):
        inner = inner[4:-1]
    parts = [int(float(p.strip())) for p in inner.split(",")[:3]]
    return parts[0], parts[1], parts[2]


def _contrast_ratio(fg_css: str, bg_css: str) -> float:
    def lum(rgb: tuple[int, int, int]) -> float:
        ch = []
        for c in rgb:
            s = c / 255.0
            ch.append(s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4)
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]

    l1 = lum(_parse_rgb(fg_css))
    l2 = lum(_parse_rgb(bg_css))
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def test_reference_profiles_pass_schema_validation() -> None:
    for path, expected_id, expected_gloved, min_px in (
        (TRAILRIG_PATH, "trailrig-overland", True, 56),
        (RIDGELINE_PATH, "ridgeline-backcountry", False, 44),
    ):
        data = _load_json(path)
        errors = validate_ui_profile_dict(data)
        assert errors == [], f"{path.name} failed validation: {errors}"
        assert data["schema"] == UI_PROFILE_SCHEMA
        assert data["id"] == expected_id
        assert data["touch"]["glovedMode"] is expected_gloved
        assert data["touch"]["minTargetPx"] >= min_px


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update({"schema": "openmapzim.ui-profile.v99"}),
        lambda d: d.update({"id": "BAD SLUG!"}),
        lambda d: d.update({"name": ""}),
        lambda d: d.update({"version": "v1"}),
        lambda d: d["display"].update({"defaultTheme": "neon"}),
        lambda d: d["touch"].update({"minTargetPx": 24}),
        lambda d: d["touch"].update({"minTargetPx": 120}),
        lambda d: d["tokens"].update({"accent": "not-a-color"}),
        lambda d: d["tokens"].update({"fontScale": 2.5}),
        lambda d: d.update({"widgets": ["unknown_widget"]}),
        lambda d: d.update({"description": "Loads from https://example.invalid/theme.css"}),
        lambda d: d.update({"description": "@import url(foo.css)"}),
        lambda d: d.update({"description": "<script>alert(1)</script>"}),
        lambda d: d["defaults"].update({"mvumFilter": "submarine"}),
    ],
)
def test_malformed_profiles_rejected(mutator: Any) -> None:
    base = _load_json(TRAILRIG_PATH)
    broken = copy.deepcopy(base)
    mutator(broken)
    errors = validate_ui_profile_dict(broken)
    assert errors, f"Expected validation failure for mutated profile: {broken}"


def test_theme_css_validation_rejects_external_urls() -> None:
    assert validate_theme_css(":root { --ui-accent: #2fd180; }") == []
    assert validate_theme_css("@import 'https://example.invalid/font.css';")
    assert validate_theme_css("body { background: url(https://example.invalid/a.png); }")
    assert validate_theme_css("body { background: url(local.png); }")


def test_pack_ui_zim_creates_sub_2mb_archives_and_enforces_guards(tmp_path: Path) -> None:
    dist_dir = VIEWER_DIR / "dist"
    assert (dist_dir / "index.html").is_file(), "viewer/dist/ must be built before running test"
    dist_bytes = sum(p.stat().st_size for p in dist_dir.rglob("*") if p.is_file())
    assert dist_bytes < MAX_VIEWER_DIST_BYTES

    css_path = tmp_path / "extra_theme.css"
    css_path.write_text(".uip-title { letter-spacing: 0.02em; }\n", encoding="utf-8")

    out_trail = tmp_path / default_ui_zim_filename("trailrig-overland")
    res_trail = pack_ui_zim(
        viewer_dir=dist_dir,
        profile_path=TRAILRIG_PATH,
        output_path=out_trail,
        theme_css_path=css_path,
        workers=2,
    )
    assert out_trail.is_file()
    assert res_trail["size_bytes"] < MAX_UI_ZIM_BYTES
    assert res_trail["has_theme_css"] is True
    assert res_trail["profile_id"] == "trailrig-overland"

    zim = Archive(str(out_trail))
    assert zim.get_entry_by_path("index.html").get_item().content.tobytes()
    prof_raw = zim.get_entry_by_path("ui-profile.json").get_item().content.tobytes().decode("utf-8")
    assert json.loads(prof_raw)["id"] == "trailrig-overland"
    css_raw = zim.get_entry_by_path("ui-theme.css").get_item().content.tobytes().decode("utf-8")
    assert "letter-spacing" in css_raw
    cfg_raw = zim.get_entry_by_path("map-config.json").get_item().content.tobytes().decode("utf-8")
    cfg = json.loads(cfg_raw)
    assert cfg["uiProfile"] == "ui-profile.json"
    assert cfg["uiThemeCss"] == "ui-theme.css"

    # Missing index.html fails cleanly
    empty_dir = tmp_path / "empty_viewer"
    empty_dir.mkdir()
    with pytest.raises(FileNotFoundError):
        pack_ui_zim(viewer_dir=empty_dir, profile_path=TRAILRIG_PATH, output_path=tmp_path / "bad.zim")

    # External URL inside profile JSON fails cleanly
    bad_prof = _load_json(RIDGELINE_PATH)
    bad_prof["description"] = "Bad ref https://example.invalid/asset.js"
    bad_prof_path = tmp_path / "bad_profile.json"
    bad_prof_path.write_text(json.dumps(bad_prof), encoding="utf-8")
    with pytest.raises(ValueError, match="external URL"):
        pack_ui_zim(viewer_dir=dist_dir, profile_path=bad_prof_path, output_path=tmp_path / "bad2.zim")

    # External URL inside theme CSS fails cleanly
    bad_css = tmp_path / "bad.css"
    bad_css.write_text("@import url('https://example.invalid/x.css');", encoding="utf-8")
    with pytest.raises(ValueError, match="theme CSS"):
        pack_ui_zim(
            viewer_dir=dist_dir,
            profile_path=RIDGELINE_PATH,
            output_path=tmp_path / "bad3.zim",
            theme_css_path=bad_css,
        )

    # Hard byte cap removes oversized output and raises
    capped_out = tmp_path / "capped.zim"
    with pytest.raises(ValueError, match="strictly <"):
        pack_ui_zim(
            viewer_dir=dist_dir,
            profile_path=RIDGELINE_PATH,
            output_path=capped_out,
            workers=1,
            max_bytes=1024,
        )
    assert not capped_out.exists()


def test_cli_pack_ui_produces_valid_archive(tmp_path: Path) -> None:
    out_zim = tmp_path / "nosignal_ui_ridgeline-backcountry.zim"
    runner = CliRunner()
    res = runner.invoke(
        cli_main,
        [
            "pack-ui",
            "--profile",
            str(RIDGELINE_PATH),
            "--viewer-dir",
            str(VIEWER_DIR / "dist"),
            "--output",
            str(out_zim),
            "--workers",
            "2",
        ],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["profile_id"] == "ridgeline-backcountry"
    assert payload["size_bytes"] < MAX_UI_ZIM_BYTES
    assert out_zim.is_file()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/tiles/") and parsed.path.endswith(".webp"):
            self.send_response(204)
            self.end_headers()
            return
        if parsed.path in ("/api/catalog.json", "/catalog/v2/entries", "/api/health"):
            body = json.dumps({"entries": [], "packs": []}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _start_static_server(root: Path) -> tuple[socketserver.TCPServer, str]:
    handler = functools.partial(_QuietHandler, directory=str(root))

    class ReusableTCPServer(socketserver.TCPServer):
        allow_reuse_address = True

    srv = ReusableTCPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, f"http://127.0.0.1:{port}"


def test_ui_profiles_playwright_offline_e2e() -> None:
    dist_dir = VIEWER_DIR / "dist"
    assert (dist_dir / "index.html").is_file()
    shot_dir_raw = os.environ.get("UI_PROFILES_SCREENSHOT_DIR", "").strip()
    shot_dir = Path(shot_dir_raw) if shot_dir_raw else None
    if shot_dir:
        shot_dir.mkdir(parents=True, exist_ok=True)

    srv, base_url = _start_static_server(dist_dir)
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-webgl",
                    "--ignore-gpu-blocklist",
                ],
            )
            page: Page = browser.new_page(viewport={"width": 1280, "height": 820})

            def _route_guard(route: Route) -> None:
                url = route.request.url
                parsed = urlparse(url)
                if parsed.scheme in ("data", "blob") or parsed.hostname in ("127.0.0.1", "localhost"):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", _route_guard)
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"{base_url}/index.html", wait_until="domcontentloaded")
            page.wait_for_function("() => Boolean(window.__NOSIGNALMAPS_DEMO__ && window.__TERRAZIM_DEMO__)")
            page.click('[data-testid="btn-ui-mode-advanced"]')
            page.wait_for_selector('[data-testid="select-ui-profile"]')

            # Verify default switcher
            if shot_dir:
                page.screenshot(path=str(shot_dir / "default_viewer_switcher.png"))

            # Switch to TrailRig Overland (gloved >= 56px, Day-first by default; NEVER auto-switches to Night/Red-Light!)
            page.select_option('[data-testid="select-ui-profile"]', "trailrig-overland")
            page.wait_for_selector('[data-testid="uip-inclinometer"]')
            page.wait_for_selector('[data-testid="uip-mvum-chips"]')

            assert page.get_attribute("body", "data-ui-profile") == "trailrig-overland"
            assert page.get_attribute("body", "data-gloved-mode") == "true"
            assert page.get_attribute("body", "data-theme") == "day"
            assert page.get_attribute("body", "data-oled-mode") == "false"

            # Verify >= 56px gloved touch targets inside HUD
            boxes = page.evaluate(
                """() => Array.from(document.querySelectorAll('#ui-profile-hud .uip-btn, #ui-profile-hud .uip-chip')).map((el) => {
                  const r = el.getBoundingClientRect();
                  return { text: el.textContent?.trim(), w: r.width, h: r.height };
                })"""
            )
            assert len(boxes) >= 7
            for b in boxes:
                assert b["h"] >= 56 and b["w"] >= 56, f"Gloved touch target too small: {b}"

            # Deterministic attitude update
            page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.setUiProfileAttitude(14.5, -8.2, 'IMU Sim')")
            assert page.text_content('[data-testid="uip-incli-pitch"]') == "+14.5°"
            assert page.text_content('[data-testid="uip-incli-roll"]') == "-8.2°"

            # MVUM filter chip & Convoy pins toggle
            page.click('[data-testid="uip-mvum-4x4"]')
            assert page.get_attribute('[data-testid="uip-mvum-4x4"]', "aria-pressed") == "true"
            page.click('[data-testid="uip-convoy-toggle"]')
            assert page.get_attribute('[data-testid="uip-convoy-toggle"]', "aria-pressed") == "true"

            # Explicit user click on Red OLED activates pure #000000 + zero backdrop-filter + WCAG AA contrast (>= 4.5:1)
            page.click('[data-testid="uip-oled-red-btn"]')
            assert page.get_attribute("body", "data-theme") == "red-light"
            assert page.get_attribute("body", "data-oled-mode") == "true"
            oled_styles = page.evaluate(
                """() => {
                  const pick = (sel) => {
                    const el = document.querySelector(sel);
                    const cs = getComputedStyle(el);
                    return {
                      bg: cs.backgroundColor,
                      color: cs.color,
                      blur: cs.backdropFilter || cs.webkitBackdropFilter || 'none',
                    };
                  };
                  return {
                    body: pick('body'),
                    sidebar: pick('#sidebar'),
                    hud: pick('#ui-profile-hud'),
                    title: pick('#ui-profile-hud .uip-title'),
                    meta: pick('#ui-profile-hud .uip-meta'),
                  };
                }"""
            )
            for key in ("body", "sidebar", "hud"):
                assert oled_styles[key]["bg"] == "rgb(0, 0, 0)", f"{key} bg not pure black: {oled_styles[key]}"
                assert oled_styles[key]["blur"] == "none", f"{key} blur not disabled: {oled_styles[key]}"
            assert _contrast_ratio(oled_styles["title"]["color"], oled_styles["hud"]["bg"]) >= 4.5
            assert _contrast_ratio(oled_styles["meta"]["color"], oled_styles["hud"]["bg"]) >= 4.5

            if shot_dir:
                page.screenshot(path=str(shot_dir / "trailrig_overland_oled.png"))

            # Return explicitly to Day mode before switching to RidgeLine Backcountry
            page.click('[data-testid="uip-oled-red-btn"]')
            assert page.get_attribute("body", "data-theme") == "day"

            # 1-tap RF LOS shortcut opens #los-drawer
            page.click('[data-testid="uip-rf-los-btn"]')
            assert page.is_visible('[data-testid="los-drawer"]')

            # Switch to RidgeLine Backcountry
            page.select_option('[data-testid="select-ui-profile"]', "ridgeline-backcountry")
            page.wait_for_selector('[data-testid="uip-hazard-legend"]')
            page.wait_for_selector('[data-testid="uip-trail-card"]')
            page.wait_for_selector('[data-testid="uip-cache-pill"]')
            assert "offline" in (page.text_content('[data-testid="uip-cache-pill"]') or "")

            # Expandable trail card toggles cleanly
            assert page.is_visible('[data-testid="uip-trail-card-body"]')
            page.click('[data-testid="uip-trail-card-toggle"]')
            assert not page.is_visible('[data-testid="uip-trail-card-body"]')
            page.click('[data-testid="uip-trail-card-toggle"]')
            assert page.is_visible('[data-testid="uip-trail-card-body"]')

            # Sun & cast-shadow shortcut activates cast shadows
            page.click('[data-testid="uip-solar-shortcut"]')
            assert page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.getCastShadows()") is True

            # Hide LOS drawer for clean RidgeLine screenshot
            page.evaluate("() => { document.getElementById('los-drawer').hidden = true; }")
            if shot_dir:
                page.screenshot(path=str(shot_dir / "ridgeline_backcountry_day.png"))

            # Verify KML drawer and UI Profile HUD sit side-by-side with zero horizontal overlap at 1440x900
            page.click('[data-testid="btn-kml-toggle"]')
            assert page.is_visible('[data-testid="kml-drawer"]')
            kml_box = page.locator('[data-testid="kml-drawer"]').bounding_box()
            hud_box = page.locator('#ui-profile-hud').bounding_box()
            assert kml_box is not None and hud_box is not None
            assert kml_box["x"] >= hud_box["x"] + hud_box["width"] - 1, (
                f"KML drawer overlaps UI Profile HUD: kml={kml_box}, hud={hud_box}"
            )
            assert not page.title().lower().startswith("terrazim"), (
                f"Expected NoSignalMaps title, got: {page.title()!r}"
            )
            page.click('#btn-kml-close')

            # OLED battery-saver toggle forces #000000 bg and zero blur
            page.click('[data-testid="uip-oled-saver-btn"]')
            saver_styles = page.evaluate(
                """() => {
                  const csBody = getComputedStyle(document.body);
                  const csHud = getComputedStyle(document.getElementById('ui-profile-hud'));
                  return {
                    bodyBg: csBody.backgroundColor,
                    hudBg: csHud.backgroundColor,
                    hudBlur: csHud.backdropFilter || csHud.webkitBackdropFilter || 'none',
                  };
                }"""
            )
            assert saver_styles["bodyBg"] == "rgb(0, 0, 0)"
            assert saver_styles["hudBg"] == "rgb(0, 0, 0)"
            assert saver_styles["hudBlur"] == "none"

            if shot_dir:
                page.screenshot(path=str(shot_dir / "ridgeline_backcountry_oled.png"))

            # JSON export/import round-trip and malformed rejection
            exported = page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.exportUiProfileJson()")
            parsed_export = json.loads(exported)
            parsed_export["id"] = "custom-alpine"
            parsed_export["name"] = "Custom Alpine Test"
            imp_ok = page.evaluate(
                "(raw) => window.__NOSIGNALMAPS_DEMO__.importUiProfileJson(raw)",
                json.dumps(parsed_export),
            )
            assert imp_ok["ok"] is True
            assert page.get_attribute("body", "data-ui-profile") == "custom-alpine"

            imp_bad = page.evaluate(
                "() => window.__NOSIGNALMAPS_DEMO__.importUiProfileJson('{\"schema\":\"bad\"}')"
            )
            assert imp_bad["ok"] is False
            assert page.get_attribute("body", "data-ui-profile") == "custom-alpine"

            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()

    assert external_requests == [], f"Unexpected external requests: {external_requests}"
    assert page_errors == [], f"Uncaught page errors: {page_errors}"
    assert console_errors == [], f"Console errors: {console_errors}"
