"""Exhaustive E2E validation suite for NoSignalMesh Web Console (/mesh/, /drop, /downloads)
and Native Tauri v2 Desktop App (apps/desktop-tauri/frontend + src-tauri).

Spawns a real ephemeral `nosignalmesh-node` bound dual-stack (`[::]:<port>`) serving
real `.zim` archives from `CUJ_ZIM_DIR` (if set) or a generated valid ZIMv4 fixture,
exercises every tab, button, toggle, slider, form, modal, and Tauri command via
Playwright Chromium, and asserts zero uncaught errors and zero external CDN requests.
"""

from __future__ import annotations

import functools
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import pytest
from playwright.sync_api import Page, expect, sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[2]
TAURI_FRONTEND_DIR = REPO_ROOT / "apps" / "desktop-tauri" / "frontend"
TAURI_MANIFEST = REPO_ROOT / "apps" / "desktop-tauri" / "src-tauri" / "Cargo.toml"

ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _find_nosignalmesh_node() -> Path | None:
    env_bin = os.environ.get("NOSIGNALMESH_NODE_BIN", "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return p

    bin_name = "nosignalmesh-node.exe" if os.name == "nt" else "nosignalmesh-node"
    target_dir = REPO_ROOT / "rust" / "openmapzim-iroh" / "target"
    candidates = [
        target_dir / "aarch64-apple-darwin" / "release" / bin_name,
        target_dir / "x86_64-apple-darwin" / "release" / bin_name,
        target_dir / "x86_64-unknown-linux-gnu" / "release" / bin_name,
        target_dir / "x86_64-unknown-linux-musl" / "release" / bin_name,
        target_dir / "release" / bin_name,
        target_dir / "debug" / bin_name,
    ]
    for cand in candidates:
        if cand.is_file():
            return cand

    which = shutil.which(bin_name)
    if which:
        return Path(which)
    return None


def _write_minimal_zim_fixture(dest: Path) -> None:
    """Writes a minimal valid ZIMv4 header file so tests run cleanly without external fixtures."""
    header = bytearray(80)
    struct.pack_into("<I", header, 0, 72173914)  # ZIM\x04 magic
    struct.pack_into("<H", header, 4, 6)         # majorVersion
    struct.pack_into("<H", header, 6, 0)         # minorVersion
    struct.pack_into("<I", header, 24, 0)        # articleCount
    struct.pack_into("<I", header, 28, 0)        # clusterCount
    struct.pack_into("<Q", header, 32, 80)       # urlPtrPos
    struct.pack_into("<Q", header, 40, 80)       # titlePtrPos
    struct.pack_into("<Q", header, 48, 80)       # clusterPtrPos
    struct.pack_into("<Q", header, 56, 80)       # mimeListPos
    struct.pack_into("<I", header, 64, 0xFFFFFFFF)  # mainPage
    struct.pack_into("<I", header, 68, 0xFFFFFFFF)  # layoutPage
    struct.pack_into("<Q", header, 72, 80)       # checksumPos
    dest.write_bytes(bytes(header) + b"\x00" * 16)


def _http_get_json(url: str, timeout: float = 3.0) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _http_post_json(url: str, payload: dict, timeout: float = 3.0) -> tuple[int, dict]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw}
        return e.code, parsed


class _StaticDirServer:
    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root_dir))

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(root_dir), **kwargs)

            def log_message(self, format, *args):  # noqa: A002
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _attach_strict_monitors(page: Page) -> tuple[list[str], list[str], list[str]]:
    """Attaches pageerror, console error, and non-loopback request monitors."""
    page_errors: list[str] = []
    console_errors: list[str] = []
    external_requests: list[str] = []

    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
    )

    def _on_request(req) -> None:
        url = req.url
        if url.startswith(("data:", "blob:", "about:")):
            return
        from urllib.parse import urlparse

        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if host not in ALLOWED_LOOPBACK_HOSTS:
            external_requests.append(url)

    page.on("request", _on_request)
    return page_errors, console_errors, external_requests


@pytest.fixture(scope="module")
def live_mesh_node():
    """Spawns a real dual-stack ephemeral nosignalmesh-node for the E2E suite."""
    node_bin = _find_nosignalmesh_node()
    if node_bin is None:
        pytest.skip("nosignalmesh-node binary not found; set NOSIGNALMESH_NODE_BIN or build rust/openmapzim-iroh")

    tmp_root = Path(tempfile.mkdtemp(prefix="nsm-e2e-mesh-"))
    state_dir = tmp_root / "state"
    zim_dir = tmp_root / "zims"
    state_dir.mkdir(parents=True)
    zim_dir.mkdir(parents=True)

    cuj_zim_env = os.environ.get("CUJ_ZIM_DIR", "").strip()
    mounted_zims: list[str] = []
    if cuj_zim_env and Path(cuj_zim_env).is_dir():
        for src in sorted(Path(cuj_zim_env).glob("*.zim")):
            dst = zim_dir / src.name
            # Copy small ZIMs as regular files so /downloads/ (which rejects symlinks) serves them;
            # symlink larger terrain ZIMs to keep test setup fast.
            if src.stat().st_size <= 2 * 1024 * 1024:
                shutil.copy2(src, dst)
            else:
                try:
                    os.symlink(src, dst)
                except OSError:
                    shutil.copy2(src, dst)
            idx_src = Path(f"{src}.idx")
            if idx_src.is_file():
                idx_dst = zim_dir / idx_src.name
                try:
                    os.symlink(idx_src, idx_dst)
                except OSError:
                    shutil.copy2(idx_src, idx_dst)
            mounted_zims.append(src.name)

    # Always include a regular-file ZIM fixture so /downloads/ Range serving is tested deterministically.
    regular_zims = [z for z in mounted_zims if not (zim_dir / z).is_symlink()]
    if not regular_zims:
        fixture_zim = zim_dir / "nosignal_e2e_fixture.zim"
        _write_minimal_zim_fixture(fixture_zim)
        mounted_zims.append(fixture_zim.name)
        regular_zims.append(fixture_zim.name)

    port = _pick_free_port()
    desktop_token = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
    child_env = os.environ.copy()
    child_env["NOSIGNAL_DESKTOP_EMBED_TOKEN"] = desktop_token
    log_path = tmp_root / "node.log"
    log_file = log_path.open("wb")
    proc = subprocess.Popen(
        [
            str(node_bin),
            "--listen",
            f"127.0.0.1:{port}",
            "--state-dir",
            str(state_dir),
            "--zim-dir",
            str(zim_dir),
            "--no-open",
            "--no-mdns",
            "--relay-mode",
            "disabled",
            "--network-mode",
            "airgapped",
            "--site-name",
            "e2e-qa-node",
        ],
        env=child_env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )

    base_v4 = f"http://127.0.0.1:{port}"
    ready = False
    for _ in range(60):
        if proc.poll() is not None:
            log_file.close()
            raise RuntimeError(
                f"nosignalmesh-node exited early ({proc.returncode}):\n"
                + log_path.read_text(errors="replace")
            )
        try:
            code, health = _http_get_json(f"{base_v4}/api/mesh/health", timeout=1.0)
            if code == 200 and health.get("node_connected") is True:
                ready = True
                break
        except Exception:
            time.sleep(0.25)

    if not ready:
        proc.terminate()
        proc.wait(timeout=5)
        log_file.close()
        raise RuntimeError(
            "nosignalmesh-node did not become healthy in time:\n"
            + log_path.read_text(errors="replace")
        )

    yield {
        "port": port,
        "base_v4": base_v4,
        "desktop_token": desktop_token,
        "state_dir": state_dir,
        "zim_dir": zim_dir,
        "mounted_zims": mounted_zims,
        "regular_zims": regular_zims,
        "node_bin": node_bin,
    }

    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)
    log_file.close()
    shutil.rmtree(tmp_root, ignore_errors=True)


def test_dual_stack_health_and_csp_headers(live_mesh_node):
    """Verify loopback health + strict CSP headers AND live dual-stack [::] IPv4+IPv6 listener."""
    code4, h4 = _http_get_json(f"{live_mesh_node['base_v4']}/api/mesh/health")
    assert code4 == 200 and h4["node_connected"] is True

    with urllib.request.urlopen(f"{live_mesh_node['base_v4']}/mesh/", timeout=3.0) as resp:
        assert resp.status == 200
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "default-src 'self'" in csp
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"

    # Spawn a short-lived dual-stack [::] listener to verify BOTH 127.0.0.1 and [::1]
    # respond 200 OK AND non-loopback bind enforces auth_required by default.
    ds_tmp = Path(tempfile.mkdtemp(prefix="nsm-e2e-ds-"))
    ds_port = _pick_free_port()
    ds_proc = subprocess.Popen(
        [
            str(live_mesh_node["node_bin"]),
            "--listen",
            f"[::]:{ds_port}",
            "--state-dir",
            str(ds_tmp / "state"),
            "--zim-dir",
            str(ds_tmp / "zims"),
            "--no-open",
            "--no-mdns",
            "--relay-mode",
            "disabled",
            "--network-mode",
            "airgapped",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ok = False
        for _ in range(40):
            try:
                c4, j4 = _http_get_json(f"http://127.0.0.1:{ds_port}/api/mesh/health", timeout=1.0)
                c6, j6 = _http_get_json(f"http://[::1]:{ds_port}/api/mesh/health", timeout=1.0)
                if c4 == 200 and c6 == 200 and j4["node_connected"] and j6["node_connected"]:
                    assert j4["endpoint_id"] == j6["endpoint_id"]
                    ok = True
                    break
            except Exception:
                time.sleep(0.25)
        assert ok, "Dual-stack [::] listener failed to respond on both 127.0.0.1 and [::1]"
        ac, auth_j = _http_get_json(f"http://127.0.0.1:{ds_port}/api/mesh/auth/status", timeout=1.5)
        assert ac == 200 and auth_j.get("trust_mode") == "auth_required"
    finally:
        ds_proc.terminate()
        try:
            ds_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            ds_proc.kill()
            ds_proc.wait(timeout=3)
        shutil.rmtree(ds_tmp, ignore_errors=True)


def test_mesh_console_all_controls_and_tabs_e2e(live_mesh_node):
    """Click and validate every tab, button, toggle, slider, select, input, and card in /mesh/."""
    base_url = live_mesh_node["base_v4"]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors, console_errors, external_requests = _attach_strict_monitors(page)

        page.goto(f"{base_url}/mesh/", wait_until="networkidle")
        page.wait_for_selector("#guided-downloads-card")
        page.wait_for_selector("#preflight-drive-guard")
        page.wait_for_selector("#qr-svg-container svg", timeout=8000)

        # 1. Header bar controls: node ID pill, site badge, network badge, auth pill, viewer CTA
        node_pill = page.locator("#node-id-pill")
        assert node_pill.is_visible()
        assert "id:" in node_pill.inner_text()
        node_pill.click()

        assert "e2e-qa-node" in page.locator("header").inner_text()
        assert "Localhost Trusted" in page.locator("#auth-status-pill").inner_text()
        page.locator("#auth-status-pill").click()

        if page.locator("#btn-download-viewer").count() > 0:
            page.locator("#btn-download-viewer").click()
            page.wait_for_timeout(150)
            assert page.locator("[role='alert']").count() >= 1
        else:
            assert page.locator("#btn-open-offline-map").is_visible()

        # Offline map launcher button in section
        launcher = page.locator("#offline-map-launcher")
        assert launcher.is_visible()
        launcher_btn = launcher.locator("button")
        if launcher_btn.count() > 0:
            launcher_btn.first.click()
            page.wait_for_timeout(100)

        # 2. Guided Downloads — Tab 1: Quick Start (all 4 presets + Home State select)
        for preset_id in ("world_basemap", "single_state_starter", "regional_outdoors", "coastal_mariner"):
            card = page.locator(f"[data-preset-card='{preset_id}']")
            assert card.is_visible(), f"Missing preset card {preset_id}"
            card.click()
            if preset_id == "single_state_starter":
                state_sel = page.locator("#home-state-select")
                assert state_sel.is_visible()
                options = state_sel.locator("option").all_inner_texts()
                assert len(options) >= 1
                state_sel.select_option(options[0])
                if len(options) > 1:
                    state_sel.select_option(options[-1])
        page.locator("[data-preset-card='world_basemap']").click()

        # 3. Guided Downloads — Tab 2: States & Regions
        page.get_by_role("tab", name="States & Regions").click()
        # Bug #4 regression guard: Start CTA must be disabled when 0 packs are selected in States & Regions
        regions_start_btn = page.get_by_role("button", name="Start Downloading & Seeding")
        assert regions_start_btn.is_disabled(), "Start CTA should be disabled with 0 selected packs in States & Regions"

        search_input = page.locator("#regions-search-input")
        assert search_input.is_visible()
        search_input.fill("zion")
        assert search_input.input_value() == "zion"
        search_input.fill("")

        dup_switch = page.locator("#hide-duplicates-switch")
        initial_checked = dup_switch.get_attribute("aria-checked")
        dup_switch.click()
        assert dup_switch.get_attribute("aria-checked") != initial_checked
        dup_switch.click()
        assert dup_switch.get_attribute("aria-checked") == initial_checked

        page.get_by_role("button", name="Select Visible").click()
        page.get_by_role("button", name="Clear").click()
        for sort_col in ("Pack", "Region / State", "Size"):
            page.get_by_role("button", name=sort_col).click()

        # 4. Guided Downloads — Tab 3: Custom Area Slice
        page.get_by_role("tab", name="Custom Area Slice").click()
        assert page.get_by_role("button", name="PACE Radius (Center + Miles)").is_visible()
        # Click first AOI preset button if present
        aoi_btns = page.locator("#guided-downloads-card").get_by_role("button", name="Yosemite")
        if aoi_btns.count() > 0:
            aoi_btns.first.click()
        # Toggle between Bounding Box and PACE Radius
        page.get_by_role("button", name="Bounding Box [W, S, E, N]").click()
        assert page.get_by_text("West", exact=True).is_visible()
        page.get_by_role("button", name="PACE Radius (Center + Miles)").click()
        assert page.get_by_text("Radius (mi)").is_visible()
        # Validate inline validation messages when URLs are blank
        page.get_by_role("button", name="Inspect .zim.idx").click()
        assert "Enter a remote .zim.idx URL" in page.locator("#guided-downloads-card").inner_text()
        page.get_by_role("button", name="Estimate Slice Savings").click()
        assert "Enter both remote .zim and .zim.idx URLs" in page.locator("#guided-downloads-card").inner_text()
        page.get_by_role("button", name="Pull Custom Slice").click()
        assert "Enter both remote .zim and .zim.idx URLs" in page.locator("#guided-downloads-card").inner_text()

        # 5. Guided Downloads — Tab 4: Data Hoarder
        page.get_by_role("tab", name="Data Hoarder").click()
        confirm_cb = page.locator("#hoarder-confirm-checkbox")
        assert confirm_cb.is_visible()
        start_cta = page.locator("#preflight-drive-guard").get_by_role("button", name="Download All Canonical")
        assert start_cta.is_disabled()
        pilots_sw = page.locator("#hoarder-include-pilots")
        pilots_sw.click()
        pilots_sw.click()
        confirm_cb.check()
        assert not start_cta.is_disabled()
        confirm_cb.uncheck()
        assert start_cta.is_disabled()

        # Return to Quick Start for Pre-Flight & Start CTA test
        page.get_by_role("tab", name="Quick Start").click()

        # 6. Pre-Flight Drive Space & Storage Cap Guard
        preflight_card = page.locator("#preflight-drive-guard")
        assert preflight_card.is_visible()
        for preset_lbl in ("25 GB", "50 GB", "100 GB", "250 GB", "500 GB", "1 TB", "2 TB"):
            preflight_card.get_by_role("button", name=preset_lbl, exact=True).click()
            assert preset_lbl in preflight_card.inner_text()
        preflight_card.get_by_role("button", name="50 GB", exact=True).click()

        # Range slider update
        slider = page.locator("#storage-cap-slider")
        slider.fill("120")
        slider.dispatch_event("change")

        # Unlimited switch disables slider and presets
        unlim_sw = page.locator("#storage-unlimited-toggle")
        unlim_sw.click()
        assert unlim_sw.get_attribute("aria-checked") == "true"
        assert slider.is_disabled()
        unlim_sw.click()
        assert unlim_sw.get_attribute("aria-checked") == "false"
        assert not slider.is_disabled()

        # Click Start Downloading & Seeding (exercises live POST /api/mesh/quickstart)
        page.get_by_role("button", name="Start Downloading & Seeding").click()
        page.wait_for_timeout(400)

        # 7. KPI Strip, Sync Jobs, Seeded Inventory, Bootstrap, QR, Policy, Footer
        kpi_text = page.locator("section[aria-label='Live swarm telemetry']").inner_text()
        for label in ("WAN Served", "LAN Served", "Uptime", "LEDBAT RTT", "Swarm Peers", "Metrics DB"):
            assert label in kpi_text
        assert "Healthy" in kpi_text

        # Seeded .zim Inventory filter
        inv_filter = page.get_by_label("Filter seeded inventory")
        first_zim = live_mesh_node["mounted_zims"][0]
        assert first_zim in page.locator("main").inner_text()
        inv_filter.fill("definitely_no_such_archive_xyz")
        assert "No archives match your filter." in page.locator("main").inner_text()
        inv_filter.fill(first_zim[:8])
        assert first_zim in page.locator("main").inner_text()
        inv_filter.fill("")

        # QR Pairing Card (SVG + URI + Copy + Refresh)
        qr_svg = page.locator("#qr-svg-container svg")
        box = qr_svg.bounding_box()
        assert box is not None and box["width"] >= 100 and box["height"] >= 100
        page.get_by_role("button", name="Copy URI").click()
        page.locator("section, div").filter(has=page.locator("#qr-heading")).get_by_role("button", name="Refresh").first.click()
        page.wait_for_timeout(200)

        # Bootstrap Refresh button (airgapped node returns graceful error, zero uncaught JS exception)
        page.locator("#btn-refresh-bootstrap").click()
        page.wait_for_timeout(300)

        # Policy & Quotas card
        policy_card = page.locator("section, div").filter(has=page.locator("#policy-heading")).first
        assert "Relay mode" in policy_card.inner_text()
        assert "Storage budget" in policy_card.inner_text()

        # Footer Refresh Now
        page.get_by_role("button", name="Refresh Now").click()
        page.wait_for_timeout(200)

        # Responsive Mobile viewport check (390x844)
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(150)
        assert page.locator("#guided-downloads-card").is_visible()

        browser.close()

    assert page_errors == [], f"Uncaught page errors in /mesh/: {page_errors}"
    assert external_requests == [], f"Unexpected external CDN/network requests: {external_requests}"
    # Allow only expected HTTP 409 (OFFLINE_MODE_LOCKED) / 502 / 503 when exercising
    # quickstart & bootstrap refresh on an explicitly airgapped test node.
    unexpected_console = [
        e
        for e in console_errors
        if "409 (Conflict)" not in e
        and "bootstrap/refresh" not in e
        and "503" not in e
        and "502" not in e
    ]
    assert unexpected_console == [], f"Console errors in /mesh/: {unexpected_console}"


def test_mesh_console_auth_modals_flow(live_mesh_node):
    """Exercise LoginModal + PasswordModal validation, sign-in, password rotation, and sign-out."""
    base_url = live_mesh_node["base_v4"]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page_errors, _, external_requests = _attach_strict_monitors(page)

        state = {"authenticated": False, "must_change": True}

        def handle_auth_status(route):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "auth_enabled": True,
                    "authenticated": state["authenticated"],
                    "username": "admin",
                    "must_change_password": state["must_change"],
                    "trust_mode": "auth_required",
                    "loopback_bound": False,
                }),
            )

        def handle_login(route):
            body = json.loads(route.request.post_data or "{}")
            if body.get("password") != "initial-secret-1":
                route.fulfill(
                    status=401,
                    content_type="application/json",
                    body=json.dumps({"error": "Invalid credentials"}),
                )
                return
            state["authenticated"] = True
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"ok": True, "must_change_password": True}),
            )

        def handle_change_pw(route):
            state["must_change"] = False
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"ok": True}),
            )

        def handle_logout(route):
            state["authenticated"] = False
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))

        page.route("**/api/mesh/auth/status", handle_auth_status)
        page.route("**/api/mesh/auth/login", handle_login)
        page.route("**/api/mesh/auth/change-password", handle_change_pw)
        page.route("**/api/mesh/auth/logout", handle_logout)

        page.goto(f"{base_url}/mesh/", wait_until="networkidle")
        assert page.locator("#login-modal-title").is_visible()

        # Wrong password shows inline error
        page.get_by_label("Password").fill("wrong-pass")
        page.get_by_role("button", name="Sign In").click()
        expect(page.get_by_text("Invalid credentials")).to_be_visible()

        # Correct password triggers forced PasswordModal
        page.get_by_label("Password").fill("initial-secret-1")
        page.get_by_role("button", name="Sign In").click()
        expect(page.locator("#pw-modal-title")).to_be_visible()

        # Mismatched confirmation shows inline validation error
        page.get_by_label("New Password", exact=True).fill("new-strong-password-1")
        page.get_by_label("Confirm New Password").fill("mismatch-password-2")
        page.get_by_role("button", name="Update Password").click()
        expect(page.get_by_text("New password and confirmation do not match.")).to_be_visible()

        # Matching password updates cleanly and reveals Signed In + Change Password + Sign Out
        page.get_by_label("Confirm New Password").fill("new-strong-password-1")
        page.get_by_role("button", name="Update Password").click()
        expect(page.locator("#pw-modal-title")).to_be_hidden()
        expect(page.locator("#auth-status-pill")).to_contain_text("Signed In")

        # Re-open voluntary Change Password modal and Cancel
        page.get_by_role("button", name="Change Password").click()
        expect(page.locator("#pw-modal-title")).to_be_visible()
        page.get_by_role("button", name="Cancel").click()
        expect(page.locator("#pw-modal-title")).to_be_hidden()

        # Sign Out re-opens LoginModal
        page.get_by_role("button", name="Sign Out").click()
        expect(page.locator("#login-modal-title")).to_be_visible()

        browser.close()

    assert page_errors == [], f"Uncaught page errors in auth flow: {page_errors}"
    assert external_requests == [], f"Unexpected external requests in auth flow: {external_requests}"


def test_nosignaldrop_and_downloads_e2e(live_mesh_node):
    """Publish a real MissionManifestV1, open /drop & /drop/<root> in Playwright, and verify /downloads."""
    base_url = live_mesh_node["base_v4"]
    first_zim = live_mesh_node["regular_zims"][0]
    zim_path = live_mesh_node["zim_dir"] / first_zim
    zim_size = zim_path.stat().st_size

    # Publish a real MissionManifestV1 to /api/mesh/manifests
    manifest = {
        "schema": "nosignalmaps.mission-manifest.v1",
        "manifest_version": 1,
        "mission_name": "E2E QA Zion Drop",
        "created_at": "2026-12-25T00:00:00Z",
        "expires_at": "2099-12-31T23:59:59Z",
        "share_scope": "manifest_only",
        "aoi": {
            "mode": "full_pack",
            "bounds": [-113.15, 37.15, -112.85, 37.45],
        },
        "packs": [
            {
                "filename": first_zim,
                "layer": "terrain",
                "format": "zim",
                "size_bytes": zim_size,
                "blake3_root": "a" * 64,
            }
        ],
    }
    status, resp = _http_post_json(f"{base_url}/api/mesh/manifests", manifest)
    assert status in (200, 201), f"Manifest publish failed: HTTP {status} {resp}"
    manifest_root = resp.get("manifest_root") or resp.get("root") or resp.get("blake3_root")
    assert manifest_root and len(manifest_root) == 64

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page_errors, console_errors, external_requests = _attach_strict_monitors(page)

        # /drop index lists our published mission
        page.goto(f"{base_url}/drop", wait_until="networkidle")
        assert "NoSignalDrop" in page.content()
        drop_link = page.locator(f"a[href='/drop/{manifest_root}']")
        assert drop_link.is_visible()
        drop_link.click()
        page.wait_for_load_state("networkidle")

        # /drop/<root> renders mission details + download link / QR
        assert "E2E QA Zion Drop" in page.content()
        assert first_zim in page.content()

        # /downloads/ lists mounted .zim files
        page.goto(f"{base_url}/downloads/", wait_until="networkidle")
        dl_link = page.locator(f"a[href='/downloads/{first_zim}']")
        assert dl_link.is_visible()

        browser.close()

    # Verify HTTP Range request on /downloads/<first_zim>
    req = urllib.request.Request(
        f"{base_url}/downloads/{first_zim}",
        headers={"Range": "bytes=0-15"},
    )
    with urllib.request.urlopen(req, timeout=3.0) as r:
        assert r.status == 206
        chunk = r.read()
        assert len(chunk) == 16

    assert page_errors == [], f"Uncaught errors on /drop or /downloads: {page_errors}"
    assert console_errors == [], f"Console errors on /drop or /downloads: {console_errors}"
    assert external_requests == [], f"External requests on /drop or /downloads: {external_requests}"


def test_tauri_frontend_shell_all_buttons_and_ipc_e2e(live_mesh_node):
    """Exercise every button, tab, state, IPC command, iframe embed, and drag-drop in apps/desktop-tauri/frontend."""
    mesh_port = live_mesh_node["port"]
    mesh_base = live_mesh_node["base_v4"]
    desktop_token = live_mesh_node["desktop_token"]
    first_zim = live_mesh_node["mounted_zims"][0]
    code, catalog = _http_get_json(f"{mesh_base}/api/catalog.json")
    assert code == 200

    has_real_viewer = "openmapzim_viewer.zim" in live_mesh_node["mounted_zims"]
    has_real_drive = "nosignal_ui_drive.zim" in live_mesh_node["mounted_zims"]
    has_real_ham = "nosignal_ui_ham.zim" in live_mesh_node["mounted_zims"]

    mock_archives = []
    for idx, z in enumerate(live_mesh_node["mounted_zims"]):
        stem = Path(z).stem
        low = stem.lower()
        is_ui = (
            low == "openmapzim_viewer"
            or low.startswith("nosignal_ui_")
            or (not has_real_viewer and idx == 0)
        )
        has_viewer = is_ui or has_real_viewer
        if is_ui:
            v_url = f"{mesh_base}/content/{stem}/index.html"
        elif has_real_viewer:
            v_url = f"{mesh_base}/content/openmapzim_viewer/index.html"
        else:
            v_url = f"{mesh_base}/mesh/"
        mock_archives.append(
            {
                "archive_id": stem,
                "title": stem,
                "filename": z,
                "viewer_url": v_url,
                "download_url": f"{mesh_base}/downloads/{z}",
                "is_ui_pack": is_ui,
                "has_viewer": has_viewer,
                "size_bytes": (live_mesh_node["zim_dir"] / z).stat().st_size,
            }
        )

    static_srv = _StaticDirServer(TAURI_FRONTEND_DIR)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 840})
            page_errors, console_errors, external_requests = _attach_strict_monitors(page)

            # Inject deterministic window.__TAURI__ bridge backed by live nosignalmesh-node
            mock_init_script = f"""
            (() => {{
              const calls = [];
              const listeners = {{}};
              let phase = "starting";
              let archives = {json.dumps(mock_archives)};
              let importMode = "success";

              window.__TEST_TAURI__ = {{
                calls,
                setPhase(next) {{ phase = next; }},
                setArchives(next) {{ archives = next; }},
                setImportMode(next) {{ importMode = next; }},
                emit(eventName, payload) {{
                  for (const cb of (listeners[eventName] || [])) {{
                    cb({{ event: eventName, payload }});
                  }}
                }},
              }};

              function makeStatus() {{
                const healthy = phase === "running";
                const running = phase === "running" || phase === "starting";
                return {{
                  state: phase,
                  running,
                  healthy,
                  port: {mesh_port},
                  pid: running ? 4242 : null,
                  base_url: "{mesh_base}",
                  mesh_url: "{mesh_base}/mesh/?desktop_token={desktop_token}",
                  map_viewer_url: {json.dumps(f"{mesh_base}/content/openmapzim_viewer/index.html" if has_real_viewer else None)},
                  drive_nav_url: {json.dumps(f"{mesh_base}/content/nosignal_ui_drive/index.html" if has_real_drive else None)},
                  ham_rf_url: {json.dumps(f"{mesh_base}/content/nosignal_ui_ham/index.html" if has_real_ham else None)},
                  health_url: "{mesh_base}/api/mesh/health",
                  catalog_url: "{mesh_base}/api/catalog.json",
                  binary_path: "/opt/nosignalmaps/nosignalmesh-node",
                  binary_source: "bundled-sidecar",
                  state_dir: "/tmp/nsm-state",
                  zim_dir: "/tmp/nsm-zims",
                  log_path: "/tmp/nsm-logs/nosignalmesh-node.log",
                  archives,
                  last_error: phase === "error" ? "Simulated startup failure" : null,
                }};
              }}

              window.__TAURI__ = {{
                core: {{
                  async invoke(cmd, args) {{
                    calls.push({{ cmd, args: args || {{}} }});
                    if (cmd === "get_node_status") {{
                      return makeStatus();
                    }}
                    if (cmd === "open_zim_folder") {{
                      return "/tmp/nsm-zims";
                    }}
                    if (cmd === "restart_node") {{
                      phase = "running";
                      return makeStatus();
                    }}
                    if (cmd === "open_viewer_window") {{
                      return null;
                    }}
                    if (cmd === "open_external_url") {{
                      return args && args.url ? String(args.url) : "";
                    }}
                    if (cmd === "import_zim_file") {{
                      if (importMode === "cancel") {{
                        return {{ cancelled: true, filename: null, dest_path: null, bytes_copied: 0, already_present: false }};
                      }}
                      const p = (args && args.path) ? String(args.path) : "/tmp/picked_demo.zim";
                      const fname = p.split("/").pop();
                      if (!archives.some((a) => a.filename === fname)) {{
                        archives = archives.concat([{{
                          archive_id: fname.replace(/\\.zim$/i, ""),
                          title: fname.replace(/\\.zim$/i, ""),
                          filename: fname,
                          viewer_url: "{mesh_base}/content/" + fname.replace(/\\.zim$/i, "") + "/index.html",
                          size_bytes: 2048,
                        }}]);
                      }}
                      return {{
                        cancelled: false,
                        filename: fname,
                        dest_path: "/tmp/nsm-zims/" + fname,
                        bytes_copied: 2048,
                        already_present: false,
                      }};
                    }}
                    throw new Error("Unknown command: " + cmd);
                  }},
                }},
                event: {{
                  async listen(eventName, cb) {{
                    listeners[eventName] = listeners[eventName] || [];
                    listeners[eventName].push(cb);
                    return () => {{}};
                  }},
                }},
              }};
            }})();
            """
            page.add_init_script(mock_init_script)
            page.goto(f"{static_srv.base_url}/index.html", wait_until="networkidle")

            # 1. Boot / Starting view + boot actions
            assert page.locator("#boot-view").is_visible()
            assert "Starting" in page.locator("#status-text").inner_text()
            page.locator("#btn-boot-folder").click()

            # 2. Error state check
            page.evaluate("window.__TEST_TAURI__.setPhase('error')")
            page.wait_for_timeout(850)
            assert page.locator("#boot-error").is_visible()
            assert "Simulated startup failure" in page.locator("#boot-error").inner_text()

            # 3. Boot Retry / Restart transitions to healthy & opens 100% FULL-BLEED map (zero top tab bar!)
            page.locator("#btn-boot-restart").click()
            page.wait_for_selector("#map-view:not(.hidden)", timeout=5000)
            page.wait_for_selector("#floating-chrome:not(.hidden)", timeout=5000)
            assert page.locator(".topbar").count() == 0, "Old top tab bar must not exist in unified shell!"
            map_box = page.locator("#map-view").bounding_box()
            assert map_box and map_box["width"] >= 1270 and map_box["height"] >= 830, f"Map not full-bleed: {map_box}"
            assert f"Online · :{mesh_port}" in page.locator("#status-text").inner_text()
            if has_real_viewer:
                map_src = page.locator("#map-frame").get_attribute("src") or ""
                assert "embed=desktop" in map_src and "&v=" in map_src, f"Expected cache-busted map src, got {map_src}"
                with urllib.request.urlopen(f"{mesh_base}/content/openmapzim_viewer/index.html", timeout=5) as r_html:
                    cc_html = r_html.headers.get("Cache-Control", "")
                    assert "no-cache" in cc_html and "must-revalidate" in cc_html, f"Expected no-cache on index.html, got {cc_html!r}"
                    assert "immutable" not in cc_html, f"index.html must never be immutable: {cc_html!r}"

            # Verify instant CSS hover tooltips (data-tip) on ALL 9 right-rail icons & ALL 4 View Dock buttons
            for rail_id in (
                "#rail-download",
                "#rail-layers",
                "#rail-drive",
                "#rail-ham",
                "#rail-mesh",
                "#rail-locate",
                "#rail-compass",
                "#rail-zoom-in",
                "#rail-zoom-out",
            ):
                tip = page.locator(rail_id).get_attribute("data-tip") or ""
                assert len(tip) >= 6, f"Missing instant data-tip on {rail_id}"
            for dock_id in (
                "#view-btn-streets",
                "#view-btn-topo",
                "#view-btn-3d-hybrid",
                "#view-btn-3d-lidar",
                "#view-btn-marine",
            ):
                tip = page.locator(dock_id).get_attribute("data-tip") or ""
                assert len(tip) >= 10, f"Missing instant data-tip on {dock_id}"

            # View Mode Dock 1-click cycling (Streets / Topo / Marine + postMessage payload verification)
            map_el = page.locator("#map-frame").element_handle()
            map_cf = map_el.content_frame() if map_el else None
            assert map_cf is not None, "#map-frame content_frame must be mounted"
            map_cf.wait_for_load_state("load", timeout=10000)
            page.wait_for_timeout(350)
            map_cf.evaluate(
                """() => {
                window.__recordedViewModes = [];
                window.addEventListener('message', (ev) => {
                    if (ev && ev.data && ev.data.type === 'nosignal:set-view-mode') {
                        window.__recordedViewModes.push(ev.data.mode);
                    }
                });
            }"""
            )
            page.locator("#view-btn-topo").click()
            assert page.locator("#view-btn-topo").get_attribute("aria-pressed") == "true"
            page.locator("#view-btn-marine").click()
            assert page.locator("#view-btn-marine").get_attribute("aria-pressed") == "true"
            assert "active" in (page.locator("#view-btn-marine").get_attribute("class") or "")
            page.wait_for_timeout(150)
            recorded_modes = map_cf.evaluate("() => window.__recordedViewModes || []")
            assert "marine" in recorded_modes, (
                f"Expected #view-btn-marine to post nosignal:set-view-mode 'marine' to #map-frame, got {recorded_modes}"
            )
            page.locator("#view-btn-streets").click()
            assert page.locator("#view-btn-streets").get_attribute("aria-pressed") == "true"

            # Open Download Area right slide-over drawer (#rail-download -> #store-frame ?view=store&embed=drawer)
            page.locator("#rail-download").click()
            page.wait_for_selector("#download-drawer:not(.hidden)", timeout=3000)
            assert page.locator("#rail-download").get_attribute("aria-pressed") == "true"
            store_src = page.locator("#store-frame").get_attribute("src") or ""
            assert "view=store" in store_src and "embed=drawer" in store_src and "desktop_token=" in store_src

            # Mutual exclusion: clicking Layers closes Download drawer
            page.locator("#rail-layers").click()
            assert page.locator("#download-drawer").is_hidden()
            assert page.locator("#rail-layers").get_attribute("aria-pressed") == "true"

            # Drive Nav full-bleed overlay + Back to Map pill
            page.locator("#rail-drive").click()
            page.wait_for_selector("#drive-overlay:not(.hidden)", timeout=3000)
            if has_real_drive:
                drive_src = page.locator("#drive-frame").get_attribute("src") or ""
                assert "?v=" in drive_src or "&v=" in drive_src, f"Expected cache-busted drive src, got {drive_src}"
            page.locator("#btn-drive-back").click()
            assert page.locator("#drive-overlay").is_hidden()

            # HAM RF full-bleed overlay + Esc returns to pure map
            page.locator("#rail-ham").click()
            page.wait_for_selector("#ham-overlay:not(.hidden)", timeout=3000)
            if has_real_ham:
                ham_src = page.locator("#ham-frame").get_attribute("src") or ""
                assert "?v=" in ham_src or "&v=" in ham_src, f"Expected cache-busted ham src, got {ham_src}"
            page.keyboard.press("Escape")
            assert page.locator("#ham-overlay").is_hidden()

            # Open Mesh & ZIM Library collapsible slide-over drawer (#rail-mesh)
            page.locator("#rail-mesh").click()
            page.wait_for_selector("#mesh-drawer:not(.hidden)", timeout=3000)
            mesh_frame = page.frame_locator("#mesh-frame")
            mesh_frame.locator("#guided-downloads-card").wait_for(state="visible", timeout=8000)

            # Confirm embedded postMessage routing from #mesh-frame origin:
            # (a) Real clicks on BOTH Open Offline Map anchors inside #mesh-frame close drawer back to Map!
            if mesh_frame.locator("#btn-open-offline-map").count() > 0:
                mesh_frame.locator("#btn-open-offline-map").click()
                page.wait_for_selector("#mesh-drawer.hidden", state="attached", timeout=3000)
                page.locator("#rail-mesh").click()
                page.wait_for_selector("#mesh-drawer:not(.hidden)", timeout=3000)
                mesh_frame.locator("#btn-launcher-open-offline-map").click()
                page.wait_for_selector("#mesh-drawer.hidden", state="attached", timeout=3000)
                page.locator("#rail-mesh").click()
                page.wait_for_selector("#mesh-drawer:not(.hidden)", timeout=3000)

            # (b) nosignal:open-store postMessage opens Download Area right drawer
            mesh_frame.locator("body").evaluate(
                "() => window.parent.postMessage({ type: 'nosignal:open-store', intent: '3d', step: 2, areaMode: 'pace', bbox: [-113.4, 37.0, -112.7, 37.5], center: [-113.05, 37.25], innerRadiusMiles: 12, outerRadiusMiles: 40 }, '*')"
            )
            page.wait_for_selector("#download-drawer:not(.hidden)", timeout=3000)
            assert page.locator("#mesh-drawer").is_hidden()

            # (c) nosignal:download-complete closes Download drawer & shows toast
            store_frame = page.frame_locator("#store-frame")
            store_frame.locator("body").evaluate(
                "() => window.parent.postMessage({ type: 'nosignal:download-complete', hasTerrain: true, bbox: [-113.4, 37.0, -112.7, 37.5] }, '*')"
            )
            page.wait_for_selector("#download-drawer.hidden", state="attached", timeout=3000)
            assert "downloaded" in page.locator("#toast").inner_text().lower()

            # (d) Inline missing-pack pill recovery flow (3d-terrain -> opens Download drawer)
            page.locator("#rail-mesh").click()
            page.wait_for_selector("#mesh-drawer:not(.hidden)", timeout=3000)
            page.keyboard.press("Escape")
            page.wait_for_selector("#mesh-drawer.hidden", state="attached", timeout=3000)
            mesh_frame.locator("body").evaluate(
                "() => window.parent.postMessage({ type: 'nosignal:missing-pack', need: '3d-terrain', center: [-113.05, 37.25], zoom: 11 }, '*')"
            )
            page.wait_for_selector("#missing-pack-pill:not(.hidden)", timeout=3000)
            page.locator("#btn-missing-pack-cta").click()
            page.wait_for_selector("#download-drawer:not(.hidden)", timeout=3000)
            page.locator("#btn-close-download-drawer").click()
            assert page.locator("#download-drawer").is_hidden()

            # (e) Explicit URL routing via nosignal:open-url & nosignal://open-url
            page.locator("#rail-mesh").click()
            page.wait_for_selector("#mesh-drawer:not(.hidden)", timeout=3000)
            mesh_frame.locator("body").evaluate(
                "() => window.parent.postMessage({ type: 'nosignal:open-url', url: '/content/nosignal_ui_ham/index.html', title: 'HAM RF' }, '*')"
            )
            page.wait_for_selector("#ham-overlay:not(.hidden)", timeout=3000)
            page.locator("#btn-ham-back").click()

            page.evaluate(
                f"window.__TEST_TAURI__.emit('nosignal://open-url', {{ url: '{mesh_base}/mesh/?view=store&intent=3d' }})"
            )
            page.wait_for_selector("#download-drawer:not(.hidden)", timeout=3000)
            page.evaluate(
                f"window.__TEST_TAURI__.emit('nosignal://open-url', {{ url: '{mesh_base}/mesh/' }})"
            )
            page.wait_for_selector("#mesh-drawer:not(.hidden)", timeout=3000)

            # (f) Release Notes external docs URL -> open_external_url; Captive /drop -> open_viewer_window
            mesh_frame.locator("body").evaluate(
                "() => window.parent.postMessage({ type: 'nosignal:open-url', url: 'https://github.com/nosignal-org/nosignalmaps/releases', title: 'Release Notes' }, '*')"
            )
            mesh_frame.locator("body").evaluate(
                "() => window.parent.postMessage({ type: 'nosignal:open-url', url: '/drop/deadbeef', title: 'Mission Drop' }, '*')"
            )
            page.wait_for_timeout(150)

            # 4. Switch to ZIM Library sub-tab inside Mesh Drawer + verify DOM diff-guard
            page.locator("#btn-mesh-sub-library").click()
            assert page.locator("#library-view").is_visible()
            lib_text = page.locator("#archive-list").inner_text()
            assert first_zim in lib_text
            assert "viewer apps" in lib_text.lower()
            if len(live_mesh_node["mounted_zims"]) > 1:
                assert "offline map & data packs" in lib_text.lower()
                if has_real_viewer:
                    assert "Explore on Map" in lib_text
                else:
                    assert "Open in Mesh Console" in lib_text

            # Verify 5s poll DOM diff-guard preserves exact DOM node identity when archives are unchanged
            page.evaluate("window.__FIRST_BTN_REF__ = document.querySelector('#archive-list button')")
            page.locator("#btn-refresh-lib").click()
            page.wait_for_timeout(150)
            assert page.evaluate(
                "window.__FIRST_BTN_REF__ === document.querySelector('#archive-list button')"
            ), "renderArchives rebuilt DOM unnecessarily when archives did not change!"

            # Pop Out Window + Pop Out Mesh + Expand Drawer toggle
            page.locator("#archive-list button", has_text="Pop Out Window").first.click()
            page.locator("#btn-open-mesh-win").click()
            page.locator("#btn-mesh-expand").click()
            page.locator("#btn-mesh-expand").click()
            page.locator("#btn-refresh-lib").click()
            page.locator("#btn-refresh-lib").click()

            # 5. Empty library state + empty CTA button
            page.evaluate("window.__TEST_TAURI__.setArchives([])")
            page.locator("#btn-refresh-lib").click()
            assert page.locator("#empty-library").is_visible()
            page.locator("#btn-empty-import").click()
            page.wait_for_timeout(150)
            assert "picked_demo.zim" in page.locator("#archive-list").inner_text()

            # 6. Drawer header buttons: Import (cancelled & normal), ZIM Folder, Restart
            page.evaluate("window.__TEST_TAURI__.setImportMode('cancel')")
            page.locator("#btn-import").click()
            page.evaluate("window.__TEST_TAURI__.setImportMode('success')")
            page.locator("#btn-folder").click()
            page.locator("#btn-mesh-sub-console").click()
            assert page.locator("#mesh-view").is_visible()
            page.locator("#btn-restart").click()
            page.wait_for_timeout(200)

            # 7. Drag-and-drop overlay & events (non-.zim rejected, .zim imported -> opens Library)
            page.evaluate("window.__TEST_TAURI__.emit('tauri://drag-enter', {})")
            assert page.locator("#drop-overlay").is_visible()
            page.evaluate("window.__TEST_TAURI__.emit('tauri://drag-leave', {})")
            assert page.locator("#drop-overlay").is_hidden()

            page.evaluate("window.__TEST_TAURI__.emit('tauri://drag-drop', { paths: ['/tmp/readme.txt'] })")
            assert "Only .zim archive files" in page.locator("#toast").inner_text()

            page.evaluate("window.__TEST_TAURI__.emit('tauri://drag-drop', { paths: ['/tmp/dropped_zion.zim'] })")
            page.wait_for_timeout(200)
            assert page.locator("#mesh-drawer").is_visible()
            assert page.locator("#library-view").is_visible()
            assert "dropped_zion.zim" in page.locator("#archive-list").inner_text()

            # Verify every Tauri IPC command was invoked cleanly
            called_cmds = page.evaluate("window.__TEST_TAURI__.calls.map(c => c.cmd)")
            for expected_cmd in (
                "get_node_status",
                "open_zim_folder",
                "import_zim_file",
                "restart_node",
                "open_viewer_window",
                "open_external_url",
            ):
                assert expected_cmd in called_cmds, f"Tauri command {expected_cmd} never invoked"

            browser.close()
    finally:
        static_srv.close()

    assert page_errors == [], f"Uncaught page errors in Tauri frontend: {page_errors}"
    unexpected_console = (
        [e for e in console_errors if "404 (Not Found)" not in e]
        if has_real_viewer
        else console_errors
    )
    assert unexpected_console == [], f"Console errors in Tauri frontend: {unexpected_console}"
    assert external_requests == [], f"External requests in Tauri frontend: {external_requests}"


def test_tauri_rust_backend_cargo_test():
    """Run Rust backend unit tests in apps/desktop-tauri/src-tauri."""
    rustup_cargo = Path.home() / ".cargo" / "bin" / "cargo"
    cargo = str(rustup_cargo) if rustup_cargo.is_file() else (shutil.which("cargo") or "")
    if not cargo or not Path(cargo).exists():
        pytest.skip("cargo not installed")

    env = os.environ.copy()
    env["PATH"] = f"{Path.home() / '.cargo' / 'bin'}:{env.get('PATH', '')}"
    # Allow running cargo test on a clean checkout without requiring staged sidecar binaries
    env.setdefault("TAURI_CONFIG", json.dumps({"bundle": {"externalBin": []}}))

    proc = subprocess.run(
        [cargo, "test", "--manifest-path", str(TAURI_MANIFEST)],
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
    )
    assert proc.returncode == 0, f"cargo test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "0 failed" in proc.stdout


def test_mesh_console_tier1_any_file_upload_and_unified_share_modal_e2e(live_mesh_node, tmp_path):
    """Tier 1 E2E: upload non-ZIM .pdf, verify auto-index, Unified Share Modal (ticket, QR, /drop, catalog JSON, metadata)."""
    base_url = live_mesh_node["base_v4"]
    sample_pdf = tmp_path / "e2e_field_guide.pdf"
    sample_pdf.write_bytes(b"%PDF-1.4\n% Tier 1 E2E test manual\n" + (b"0123456789abcdef" * 256))

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors, console_errors, external_requests = _attach_strict_monitors(page)

        page.goto(f"{base_url}/mesh/", wait_until="networkidle")
        page.wait_for_selector("#inv-heading")

        # Upload arbitrary non-ZIM PDF through the hidden file input
        page.set_input_files("#any-file-upload-input", str(sample_pdf))
        page.wait_for_selector("text=Uploaded & BLAKE3-indexed e2e_field_guide.pdf", timeout=10000)

        # Confirm the non-ZIM row appears in inventory and click its Share button
        row = page.locator("tr", has_text="e2e_field_guide.pdf").first
        row.wait_for(state="visible", timeout=8000)
        assert "document" in row.inner_text().lower()
        row.locator("[data-testid='btn-share-file']").click()

        # Verify Unified Share Modal: zero-IP ticket, offline QR SVG, captive /drop link, catalog JSON
        modal = page.locator("[data-testid='share-file-modal']")
        modal.wait_for(state="visible", timeout=5000)
        page.wait_for_selector("#share-qr-svg-box svg", timeout=8000)

        ticket_val = modal.locator("textarea[aria-label='Zero-IP mesh blob ticket']").input_value()
        assert ticket_val.startswith("nosignalmesh://blob/"), f"Unexpected ticket: {ticket_val}"

        # Create captive /drop link (MissionManifestPack.format='any')
        modal.locator("#share-create-drop-btn").click()
        drop_anchor = modal.locator("a[href*='/drop/']")
        drop_anchor.wait_for(state="visible", timeout=8000)
        drop_href = drop_anchor.get_attribute("href") or ""
        assert "/drop/" in drop_href

        # Verify signed catalog JSON snippet is populated
        modal.locator("summary", has_text="3. Signed Catalog Entry JSON").click()
        catalog_text = modal.locator("pre").inner_text()
        assert "e2e_field_guide.pdf" in catalog_text
        assert "blake3_root" in catalog_text

        # Edit and persist nosignalmesh.item-meta.v1 metadata
        modal.locator("summary", has_text="4. Describe File").click()
        modal.locator("label", has_text="Title").locator("input").fill("E2E Backcountry Manual")
        modal.locator("label", has_text="Tags").locator("input").fill("medical, offline")
        modal.locator("label", has_text="Visibility").locator("select").select_option("catalog")
        modal.get_by_role("button", name="Save Metadata").click()
        modal.locator("text=Metadata saved").wait_for(state="visible", timeout=8000)

        browser.close()

    assert page_errors == [], f"Uncaught page errors: {page_errors}"
    assert console_errors == [], f"Console errors: {console_errors}"
    assert external_requests == [], f"External requests: {external_requests}"

