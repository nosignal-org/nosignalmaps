from __future__ import annotations

import functools
import http.server
import socketserver
import threading
from pathlib import Path
from typing import Generator

import pytest
from playwright.sync_api import Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = ROOT / "site"
PREVIEW_DIR = ROOT / "local_preview" / "site_check"


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def site_server() -> Generator[str, None, None]:
    if not (SITE_DIR / "index.html").is_file():
        pytest.skip("site/index.html missing")

    handler = functools.partial(QuietHandler, directory=str(SITE_DIR))

    class ReusableThreadingServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with ReusableThreadingServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            httpd.shutdown()


def test_site_brochure_pages_and_interactions(site_server: str) -> None:
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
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
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text)
            if msg.type == "error"
            else None,
        )
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        for page_name in ("index.html", "compare.html", "architecture.html"):
            # Desktop 1440x900
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(f"{site_server}/{page_name}", wait_until="networkidle")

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

            if page_name == "index.html":
                slider = page.locator(".compare-handle").first
                slider.focus()
                slider.press("ArrowRight")
                assert slider.get_attribute("aria-valuenow") == "54"
                page.screenshot(path=str(PREVIEW_DIR / "index_desktop.png"), full_page=True)

            if page_name == "compare.html":
                page.wait_for_function(
                    "() => document.getElementById('calc-bars').children.length >= 5"
                )
                state_with_sz = page.locator("#calc-terrazim-size").inner_text()
                savings_stock = page.locator("#calc-savings-stock").inner_text()
                savings_trex = page.locator("#calc-savings-trex").inner_text()
                assert "% smaller" in savings_stock
                assert "% smaller" in savings_trex
                page.locator("#calc-include-streetzim").uncheck()
                state_without_sz = page.locator("#calc-terrazim-size").inner_text()
                assert state_with_sz != state_without_sz
                page.locator('[data-scale-id="continent"]').click()
                conus_size = page.locator("#calc-terrazim-size").inner_text()
                assert "GB" in conus_size
                page.screenshot(path=str(PREVIEW_DIR / "compare_desktop.png"), full_page=True)

            if page_name == "architecture.html":
                page.screenshot(path=str(PREVIEW_DIR / "architecture_desktop.png"), full_page=True)

            # Mobile 390x844
            page.set_viewport_size({"width": 390, "height": 844})
            overflow_mobile = page.evaluate(
                "() => document.documentElement.scrollWidth > window.innerWidth"
            )
            assert overflow_mobile is False, f"{page_name} overflows horizontally on mobile"
            if page_name == "index.html":
                page.screenshot(path=str(PREVIEW_DIR / "index_mobile.png"))
            if page_name == "compare.html":
                page.screenshot(path=str(PREVIEW_DIR / "compare_mobile.png"), full_page=True)

        browser.close()

    assert external_requests == [], f"External requests found: {external_requests}"
    assert console_errors == [], f"Console errors found: {console_errors}"
    assert page_errors == [], f"Page errors found: {page_errors}"
