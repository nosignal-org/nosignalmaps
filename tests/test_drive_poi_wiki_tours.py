"""Unit & Air-Gapped Playwright E2E tests for Drive Phase 2:
POIs Overlay, Offline Wikivoyage/Wikipedia Popout Side Pane & Guided Tour Mode.
"""

from __future__ import annotations

import http.server
import json
import mimetypes
import os
import socketserver
import subprocess
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Generator
from xml.sax.saxutils import escape as xml_escape

import pytest
from libzim.reader import Archive
from libzim.writer import Compression, Creator, Hint, Item, StringProvider
from playwright.sync_api import Page, Route, sync_playwright

from terrazim.fetch.pois_common import normalize_poi_record
from terrazim.zim.pois_pack import build_pois_zim

ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIR = ROOT / "viewer"


class _SyntheticZimItem(Item):
    def __init__(self, path: str, title: str, mimetype: str, data: bytes, *, front: bool = True) -> None:
        super().__init__()
        self._path = path.lstrip("/")
        self._title = title
        self._mimetype = mimetype
        self._data = data
        self._front = front

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {
            Hint.FRONT_ARTICLE: 1 if self._front else 0,
            Hint.COMPRESS: 1,
        }


def _write_synthetic_zim(
    zim_path: Path,
    *,
    name: str,
    title: str,
    language: str,
    entries: list[tuple[str, str, str, bytes]],
) -> Path:
    zim_path.parent.mkdir(parents=True, exist_ok=True)
    if zim_path.exists():
        zim_path.unlink()
    creator = Creator(str(zim_path))
    creator.config_nbworkers(1)
    creator.config_compression(Compression.zstd)
    with creator:
        creator.set_mainpath(entries[0][0].lstrip("/"))
        creator.add_metadata("Name", name)
        creator.add_metadata("Title", title)
        creator.add_metadata("Language", language)
        creator.add_metadata("Creator", "NoSignalMaps Synthetic Test")
        for path, item_title, mimetype, data in entries:
            creator.add_item(_SyntheticZimItem(path, item_title, mimetype, data, front=mimetype.startswith("text/html")))
    return zim_path


OURAY_WIKIVOYAGE_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Ouray – Travel guide at Wikivoyage</title></head>
<body>
  <h1 id="firstHeading">Ouray</h1>
  <div id="mw-content-text" class="mw-parser-output">
    <div class="wpb-banner-image">
      <img src="../I/ouray_banner.svg" alt="Ouray mountain amphitheater" width="600" height="160" />
    </div>
    <script>window.__XSS_PWNED__ = true;</script>
    <p><b>Ouray</b> is a historic Victorian mining town in southwestern Colorado, nicknamed the Switzerland of America for its dramatic 13,000-foot San Juan peaks.[1] It sits at 7,792 feet along the Million Dollar Highway and serves as the gateway to classic high-clearance 4x4 passes.[2] Additional background history goes here.</p>
    <p>External trap: <img src="https://tracker.evil.example/pixel.png" onerror="window.__XSS_PWNED__=true" />
       <a href="https://external.example.com/booking" onclick="window.__XSS_PWNED__=true">External Booking</a>
       <a href="javascript:alert(1)">Unsafe JS</a></p>

    <h2><span class="mw-headline" id="Get_in">Get in</span><span class="mw-editsection">[edit]</span></h2>
    <p>Approach from the north via US-550 from Montrose or from the south over Red Mountain Pass on the <a href="San_Juan_Skyway" title="San Juan Skyway">San Juan Skyway</a>.</p>

    <h2><span class="mw-headline" id="See">See</span></h2>
    <ul>
      <li class="vcard"><span class="listing-name">Box Canyon Falls</span>: A 285-foot waterfall plunging through a narrow quartzite canyon right above town.</li>
      <li class="vcard"><span class="listing-name">Ouray Ice Park</span>: World-famous winter ice climbing gorge carved into Uncompahgre Gorge.</li>
    </ul>

    <h2><span class="mw-headline" id="Do">Do</span></h2>
    <p>Drive high-clearance 4x4 trails up Camp Bird Road into Yankee Boy Basin and over Imogene Pass, or soak in the sulfur-free hot springs pool.</p>

    <h2><span class="mw-headline" id="Eat">Eat</span></h2>
    <p>Main Street offers casual bakeries, mountain pubs, and hearty post-trail chili spots.</p>

    <h2><span class="mw-headline" id="Sleep">Sleep</span></h2>
    <p>Historic Victorian hotels line Main Street, while Amphitheater Campground sits perched above town.</p>

    <h2><span class="mw-headline" id="Stay_safe">Stay safe</span></h2>
    <p>Afternoon lightning storms build fast above treeline; carry recovery gear and verify shelf-road clearance before attempting backcountry passes.</p>
  </div>
</body>
</html>
"""

SAN_JUAN_SKYWAY_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>San Juan Skyway – Wikivoyage</title></head>
<body>
  <h1 id="firstHeading">San Juan Skyway</h1>
  <div id="mw-content-text" class="mw-parser-output">
    <div id="coordinates"><span class="geo">38.0000; -107.7000</span></div>
    <p>The <b>San Juan Skyway</b> is a 236-mile All-American Road looping through Colorado's rugged San Juan Mountains. Expect high alpine passes, historic mining towns, and sweeping 14er views.</p>
    <h2><span class="mw-headline" id="Drive">Drive</span></h2>
    <ul>
      <li class="vcard listing-see" data-lat="38.0228" data-lon="-107.6714">
        <span class="listing-name"><a href="Ouray" title="Ouray">Ouray</a></span> —
        <span class="listing-content">Start in the Switzerland of America with natural hot springs and Victorian Main Street.</span>
      </li>
      <li class="vcard">
        <span class="listing-name">Red Mountain Pass</span>
        <span class="geo">37.8994; -107.7120</span> —
        <span class="listing-content">11,018-foot summit along the Million Dollar Highway framed by iron-red mine tailings and sheer drop-offs.</span>
      </li>
      <li>
        <b>Silverton</b> (<span class="geo"><span class="latitude">37.8119</span>; <span class="longitude">-107.6645</span></span>) —
        High-altitude historic mining town at 9,318 feet and terminus of the Durango narrow-gauge railroad.
      </li>
      <li>
        <a href="geo:37.9375,-107.8123">Coords</a> <strong>Telluride</strong>: Box-canyon mountain town surrounded by Bridal Veil Falls and Imogene Pass.
      </li>
    </ul>
  </div>
</body>
</html>
"""

BOX_CANYON_FALLS_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Box Canyon Falls – Wikivoyage</title></head>
<body>
  <h1 id="firstHeading">Box Canyon Falls</h1>
  <div class="mw-parser-output">
    <p><b>Box Canyon Falls</b> thunders 285 feet down a narrow granite gorge on the southwest edge of Ouray. A short suspension bridge walkway leads right into the mist.</p>
    <h2><span class="mw-headline" id="See">See</span></h2>
    <p>Watch for Black Swifts nesting along the shaded canyon walls in summer.</p>
  </div>
</body>
</html>
"""

YANKEE_BOY_BASIN_WIKI_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Yankee Boy Basin - Wikipedia</title></head>
<body>
  <h1 id="firstHeading">Yankee Boy Basin</h1>
  <div class="mw-parser-output">
    <p><b>Yankee Boy Basin</b> is a high alpine glacial cirque southwest of Ouray, Colorado, renowned for summer wildflowers and rugged 4x4 access beneath Mount Sneffels.[1] The upper basin exceeds 12,400 feet in elevation.</p>
    <h2><span class="mw-headline" id="Geography">Geography</span></h2>
    <p>Fed by snowmelt from Mount Sneffels and Gilpin Peak, the basin drains toward Camp Bird Mine and Canyon Creek.</p>
  </div>
</body>
</html>
"""

IMOGENE_PASS_WIKI_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Imogene Pass - Wikipedia</title></head>
<body>
  <h1 id="firstHeading">Imogene Pass</h1>
  <div class="mw-parser-output">
    <p><b>Imogene Pass</b> is a 13,114-foot high mountain pass in the San Juan Mountains linking Ouray and Telluride via a steep high-clearance 4x4 shelf road.</p>
    <h2><span class="mw-headline" id="Access">Access</span></h2>
    <p>Typically open from late July through early October depending on snowpack.</p>
  </div>
</body>
</html>
"""

OURAY_BANNER_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="120" viewBox="0 0 400 120">'
    b'<rect width="400" height="120" fill="#182620"/>'
    b'<polygon points="0,120 95,28 190,120" fill="#2d4a3e"/>'
    b'<polygon points="140,120 250,18 370,120" fill="#e06d3b"/>'
    b"</svg>"
)


def _build_harness_bundle(out_dir: Path) -> None:
    """Bundle `wiki_guide.ts` + `poi_tour_panel.ts` + `poi_tour_styles.css` + `maplibre-gl` via local esbuild."""
    out_dir.mkdir(parents=True, exist_ok=True)
    entry_ts = out_dir / "harness_entry.ts"
    entry_ts.write_text(
        f"""
import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import '{(VIEWER_DIR / "src/tools/drive/poi_tour_styles.css").as_posix()}';
import {{
  WikiGuideService,
  parseWikivoyageItinerary,
  extractReaderArticleFromHtml,
  sanitizeWikiHtml,
}} from '{(VIEWER_DIR / "src/tools/drive/wiki_guide.ts").as_posix()}';
import {{
  DrivePoiTourController,
  attachDrivePoiTour,
  DRIVE_TOURS_STORAGE_KEY,
}} from '{(VIEWER_DIR / "src/tools/drive/poi_tour_panel.ts").as_posix()}';

declare global {{
  interface Window {{
    __POI_HARNESS__: Record<string, any>;
    __XSS_PWNED__?: boolean;
  }}
}}

const events = {{
  routeHere: [] as any[],
  addTourStop: [] as any[],
  startTour: [] as any[],
  spoken: [] as Array<{{ text: string; meta?: any }}>,
}};

const map = new maplibregl.Map({{
  container: 'map',
  center: [-107.6714, 38.0228],
  zoom: 12.2,
  attributionControl: false,
  style: {{
    version: 8,
    sources: {{}},
    layers: [
      {{
        id: 'bg',
        type: 'background',
        paint: {{ 'background-color': '#dfe6de' }},
      }},
    ],
  }},
}});

const uiRoot = document.getElementById('ui-root')!;
const controller = attachDrivePoiTour({{
  map,
  container: uiRoot,
  onRouteHere: (wp) => events.routeHere.push(wp),
  onAddTourStop: (wp) => events.addTourStop.push(wp),
  onStartTour: (wps) => events.startTour.push(wps),
  speakText: (text: string) => events.spoken.push({{ text }}),
}});

// Also capture rich meta via controller options directly for testing
const origSpeak = controller.speakSummary.bind(controller);
controller.speakSummary = (text: string, meta?: {{ title?: string; kind?: 'manual' | 'proximity' }}) => {{
  events.spoken.push({{ text, meta }});
  return origSpeak(text, meta);
}};

const readyPromise = new Promise<void>((resolve) => {{
  if (map.isStyleLoaded()) resolve();
  else map.once('load', () => resolve());
}});

window.__POI_HARNESS__ = {{
  map,
  controller,
  events,
  WikiGuideService,
  parseWikivoyageItinerary,
  extractReaderArticleFromHtml,
  sanitizeWikiHtml,
  DRIVE_TOURS_STORAGE_KEY,
  ready: async () => {{
    await readyPromise;
    await controller.init();
    return controller.getStatus();
  }},
  projectPoiScreenPoint: (poiId: string) => {{
    const poi = controller.getPois().find((p) => p.id === poiId);
    if (!poi) return null;
    const pt = map.project([poi.lon, poi.lat]);
    const rect = map.getCanvas().getBoundingClientRect();
    return {{ x: rect.left + pt.x, y: rect.top + pt.y }};
  }},
}};
""",
        encoding="utf-8",
    )

    esbuild_bin = VIEWER_DIR / "node_modules" / ".bin" / "esbuild"
    assert esbuild_bin.exists(), f"Missing esbuild at {esbuild_bin}"
    env = dict(os.environ)
    env["NODE_PATH"] = str(VIEWER_DIR / "node_modules")
    res = subprocess.run(
        [
            str(esbuild_bin),
            str(entry_ts),
            "--bundle",
            "--format=esm",
            "--target=es2022",
            f"--outfile={out_dir / 'harness.js'}",
        ],
        cwd=str(VIEWER_DIR),
        env=env,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"esbuild failed:\n{res.stdout}\n{res.stderr}")

    (out_dir / "index.html").write_text(
        """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Drive Phase 2 POI &amp; Wiki Tour Test Harness</title>
  <link rel="stylesheet" href="/harness.css" />
  <style>
    html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; }
    #map { position: fixed; inset: 0; width: 100%; height: 100%; }
  </style>
</head>
<body data-theme="day">
  <div id="map"></div>
  <div id="ui-root"></div>
  <script type="module" src="/harness.js"></script>
</body>
</html>
""",
        encoding="utf-8",
    )


@pytest.fixture(scope="module")
def offline_wiki_poi_server(tmp_path_factory: pytest.TempPathFactory) -> Generator[dict[str, Any], None, None]:
    work = tmp_path_factory.mktemp("drive_poi_wiki_e2e")
    static_dir = work / "www"
    _build_harness_bundle(static_dir)

    # 1. Build synthetic Wikivoyage ZIM
    wv_id = "wikivoyage_en_co_2026-12"
    wv_zim = _write_synthetic_zim(
        work / f"{wv_id}.zim",
        name=wv_id,
        title="Wikivoyage Colorado (Offline)",
        language="eng",
        entries=[
            ("A/Ouray", "Ouray", "text/html; charset=utf-8", OURAY_WIKIVOYAGE_HTML.encode("utf-8")),
            ("A/Ouray,_Colorado", "Ouray, Colorado", "text/html; charset=utf-8", OURAY_WIKIVOYAGE_HTML.encode("utf-8")),
            ("A/San_Juan_Skyway", "San Juan Skyway", "text/html; charset=utf-8", SAN_JUAN_SKYWAY_HTML.encode("utf-8")),
            ("A/Box_Canyon_Falls", "Box Canyon Falls", "text/html; charset=utf-8", BOX_CANYON_FALLS_HTML.encode("utf-8")),
            ("I/ouray_banner.svg", "ouray_banner.svg", "image/svg+xml", OURAY_BANNER_SVG),
        ],
    )

    # 2. Build synthetic Wikipedia ZIM
    wp_id = "wikipedia_en_co_2026-12"
    wp_zim = _write_synthetic_zim(
        work / f"{wp_id}.zim",
        name=wp_id,
        title="Wikipedia Colorado (Offline)",
        language="eng",
        entries=[
            ("A/Yankee_Boy_Basin", "Yankee Boy Basin", "text/html; charset=utf-8", YANKEE_BOY_BASIN_WIKI_HTML.encode("utf-8")),
            ("A/Imogene_Pass", "Imogene Pass", "text/html; charset=utf-8", IMOGENE_PASS_WIKI_HTML.encode("utf-8")),
            (
                "A/Viewpoint",
                "Viewpoint",
                "text/html; charset=utf-8",
                b"<!doctype html><html><body><h1 id='firstHeading'>Viewpoint</h1><div class='mw-parser-output'><p>Generic dictionary article for viewpoint.</p></div></body></html>",
            ),
            (
                "A/Parking",
                "Parking",
                "text/html; charset=utf-8",
                b"<!doctype html><html><body><h1 id='firstHeading'>Parking</h1><div class='mw-parser-output'><p>Generic dictionary article for parking.</p></div></body></html>",
            ),
        ],
    )

    # 3. Build real synthetic `nosignal_pois_core` ZIM via `build_pois_zim()`
    pois_id = "nosignal_pois_core_us_co_2026-12"
    poi_records = [
        normalize_poi_record(
            poi_id="gnis:ouray",
            name="Ouray",
            category="town",
            subcategory="municipality",
            lat=38.02280,
            lon=-107.67140,
            elev_m=2373.0,
            source_dataset="usgs_gnis",
            license_class="public_domain",
            attribution="USGS GNIS",
        ),
        normalize_poi_record(
            poi_id="gnis:box-canyon",
            name="Box Canyon",
            category="landmark",
            subcategory="waterfall",
            lat=38.01760,
            lon=-107.67680,
            elev_m=2410.0,
            source_dataset="usgs_gnis",
            license_class="public_domain",
            attribution="USGS GNIS",
        ),
        normalize_poi_record(
            poi_id="usfs:yankee-boy-th",
            name="Yankee Boy Basin",
            category="trailhead",
            subcategory="4x4",
            lat=37.97502,
            lon=-107.72374,
            elev_m=2981.0,
            source_dataset="usfs_rec",
            license_class="public_domain",
            attribution="USDA Forest Service",
        ),
        normalize_poi_record(
            poi_id="ridb:amphitheater-cg",
            name="Amphitheater Campground",
            category="campground",
            subcategory="developed_camp",
            lat=38.02110,
            lon=-107.66020,
            elev_m=2560.0,
            source_dataset="ridb",
            license_class="public_domain",
            attribution="Recreation.gov RIDB",
        ),
        normalize_poi_record(
            poi_id="ov:ouray-fuel",
            name="Ouray Mountain Fuel",
            category="gas_station",
            subcategory="fuel",
            lat=38.02650,
            lon=-107.67180,
            elev_m=2365.0,
            source_dataset="overture_places",
            license_class="cdla_permissive_2_0",
            attribution="Overture Maps Foundation",
        ),
    ]
    pois_zim = work / f"{pois_id}.zim"
    build_pois_zim(
        "us-co-ouray",
        poi_records,
        pack_kind="core",
        version="2026-12",
        zim_path=pois_zim,
        dist_dir=work / "pois_dist",
        emit_mvt=False,
    )

    archives: dict[str, Archive] = {
        wv_id: Archive(str(wv_zim)),
        wp_id: Archive(str(wp_zim)),
        pois_id: Archive(str(pois_zim)),
    }
    suggest_index: dict[str, list[tuple[str, str]]] = {
        wv_id: [
            ("Ouray", "A/Ouray"),
            ("Ouray, Colorado", "A/Ouray,_Colorado"),
            ("San Juan Skyway", "A/San_Juan_Skyway"),
            ("Box Canyon Falls", "A/Box_Canyon_Falls"),
        ],
        wp_id: [
            ("Yankee Boy Basin", "A/Yankee_Boy_Basin"),
            ("Imogene Pass", "A/Imogene_Pass"),
            ("Viewpoint", "A/Viewpoint"),
            ("Parking", "A/Parking"),
        ],
    }

    catalog_json = {
        "packs": [
            {
                "id": wv_id,
                "filename": f"{wv_id}.zim",
                "title": "Wikivoyage Colorado (Offline)",
                "language": "en",
                "content_base": f"/content/{wv_id}/",
            },
            {
                "id": wp_id,
                "filename": f"{wp_id}.zim",
                "title": "Wikipedia Colorado (Offline)",
                "language": "en",
                "content_base": f"/content/{wp_id}/",
            },
            {
                "id": pois_id,
                "filename": f"{pois_id}.zim",
                "title": "NoSignal POIs (CORE): Ouray",
                "layerKind": "pois",
                "content_base": f"/content/{pois_id}/",
            },
        ]
    }

    opds_entries = []
    for pack in catalog_json["packs"]:
        opds_entries.append(
            f"<entry>"
            f"<id>urn:uuid:{xml_escape(pack['id'])}</id>"
            f"<name>{xml_escape(pack['id'])}</name>"
            f"<title>{xml_escape(pack['title'])}</title>"
            f"<language>eng</language>"
            f'<link rel="alternate" type="text/html" href="{xml_escape(pack["content_base"])}" />'
            f"</entry>"
        )
    opds_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        f"{''.join(opds_entries)}"
        "</feed>"
    ).encode("utf-8")

    class KiwixTestHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path == "/api/catalog.json":
                self._send(200, json.dumps(catalog_json).encode("utf-8"), "application/json")
                return

            if path == "/catalog/v2/entries":
                self._send(200, opds_xml, "application/atom+xml; charset=utf-8")
                return

            if path == "/suggest":
                qs = urllib.parse.parse_qs(parsed.query)
                zim_id = (qs.get("content") or [""])[0]
                term = (qs.get("term") or [""])[0].strip().lower()
                matches = []
                for title, entry_path in suggest_index.get(zim_id, []):
                    if term and term in title.lower():
                        matches.append({"value": title, "label": title, "kind": "path", "path": entry_path})
                self._send(200, json.dumps(matches).encode("utf-8"), "application/json")
                return

            if path.startswith("/content/"):
                rest = path[len("/content/") :]
                parts = rest.split("/", 1)
                zim_id = urllib.parse.unquote(parts[0])
                inner = urllib.parse.unquote(parts[1]) if len(parts) > 1 else ""
                arc = archives.get(zim_id)
                if arc is None:
                    self._send(404, b"Unknown ZIM", "text/plain")
                    return
                candidates = [inner] if inner else ["index.html"]
                for cand in candidates:
                    try:
                        entry = arc.get_entry_by_path(cand)
                        item = entry.get_item()
                        self._send(200, bytes(item.content), item.mimetype)
                        return
                    except KeyError:
                        continue
                self._send(404, b"Entry not found", "text/plain")
                return

            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            file_path = (static_dir / rel).resolve()
            if file_path.is_file() and str(file_path).startswith(str(static_dir.resolve())):
                ctype = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
                self._send(200, file_path.read_bytes(), ctype)
                return

            self._send(404, b"Not found", "text/plain")

    class ReusableTCPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with ReusableTCPServer(("127.0.0.1", 0), KiwixTestHandler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield {"base_url": f"http://127.0.0.1:{port}", "wv_id": wv_id, "wp_id": wp_id, "pois_id": pois_id}
        finally:
            httpd.shutdown()


def _install_airgap_guard(page: Page) -> tuple[list[str], list[str]]:
    external_requests: list[str] = []
    page_errors: list[str] = []

    def intercept(route: Route) -> None:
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

    page.route("**/*", intercept)
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    return external_requests, page_errors


def test_offline_wiki_discovery_priority_sanitization_and_itinerary_parser(
    offline_wiki_poi_server: dict[str, Any],
) -> None:
    """Verify catalog discovery, strict priority lookup, HTML sanitization, and Wikivoyage itinerary parsing."""
    base_url = offline_wiki_poi_server["base_url"]

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--enable-webgl", "--ignore-gpu-blocklist", "--use-gl=angle", "--use-angle=swiftshader"],
        )
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        external_requests, page_errors = _install_airgap_guard(page)

        page.goto(f"{base_url}/", wait_until="load")
        page.wait_for_function("() => Boolean(window.__POI_HARNESS__)", timeout=15000)

        results = page.evaluate(
            """async () => {
              const { WikiGuideService } = window.__POI_HARNESS__;

              // 1. Discover via JSON catalog AND OPDS XML separately
              const svcJson = new WikiGuideService();
              const jsonPacks = await svcJson.discover(['/api/catalog.json']);

              const svcOpds = new WikiGuideService();
              const opdsPacks = await svcOpds.discover(['/catalog/v2/entries']);

              // 2. Priority (a): explicit wikivoyage & wikipedia tags
              const tagWv = await svcJson.resolveForPoi({
                name: 'Unrelated Display Name',
                wikivoyage: 'en:Ouray,_Colorado',
              });
              const tagWp = await svcJson.resolveForPoi({
                name: 'Imogene 4x4 Summit',
                tags: { wikipedia: 'en:Imogene_Pass' },
              });

              // 3. Priority (b): direct probe wikivoyage -> fallback wikipedia
              const directWv = await svcJson.resolveForPoi({ name: 'Ouray' });
              const directWpFallback = await svcJson.resolveForPoi({ name: 'Yankee Boy Basin' });

              // 4. Priority (c): Kiwix /suggest fuzzy lookup fallback
              const fuzzyWv = await svcJson.resolveForPoi({ name: 'Box Canyon' });

              // 4b. Generic POI Wikipedia filter: untagged generic category titles MUST be skipped,
              //     while generic display names WITH an explicit wikipedia/wikivoyage tag still resolve.
              const genericViewpoint = await svcJson.resolveForPoi({ name: 'Viewpoint' });
              const genericParking = await svcJson.resolveForPoi({ name: 'Parking' });
              const genericTrailhead = await svcJson.resolveForPoi({ name: 'Trailhead' });
              const genericPicnic = await svcJson.resolveForPoi({ name: 'Picnic Site' });
              const genericWithExplicitTag = await svcJson.resolveForPoi({
                name: 'Viewpoint',
                wikipedia: 'en:Imogene_Pass',
              });

              // 5. Wikivoyage Itinerary Parser (San Juan Skyway)
              const itinerary = await svcJson.fetchWikivoyageItinerary('San Juan Skyway');

              return {
                jsonPacks,
                opdsPacks,
                tagWv,
                tagWp,
                directWv,
                directWpFallback,
                fuzzyWv,
                genericViewpoint,
                genericParking,
                genericTrailhead,
                genericPicnic,
                genericWithExplicitTag,
                itinerary,
                xssPwned: Boolean(window.__XSS_PWNED__),
              };
            }"""
        )

        # Catalog discovery via both endpoints
        assert [pk["kind"] for pk in results["jsonPacks"]] == ["wikivoyage", "wikipedia"]
        assert [pk["kind"] for pk in results["opdsPacks"]] == ["wikivoyage", "wikipedia"]

        # Priority (a): explicit tags
        assert results["tagWv"]["resolutionMethod"] == "explicit-tag"
        assert results["tagWv"]["sourceKind"] == "wikivoyage"
        assert results["tagWv"]["title"] == "Ouray"

        assert results["tagWp"]["resolutionMethod"] == "explicit-tag"
        assert results["tagWp"]["sourceKind"] == "wikipedia"
        assert results["tagWp"]["title"] == "Imogene Pass"
        assert "13,114-foot" in results["tagWp"]["leadSummary"]

        # Priority (b): direct probe Wikivoyage & Wikipedia fallback
        direct_wv = results["directWv"]
        assert direct_wv["resolutionMethod"] == "direct-probe"
        assert direct_wv["sourceKind"] == "wikivoyage"
        assert "Switzerland of America" in direct_wv["leadSummary"]
        assert "[1]" not in direct_wv["leadSummary"]
        assert direct_wv["leadImageUrl"] == f"{base_url}/content/{offline_wiki_poi_server['wv_id']}/I/ouray_banner.svg"
        assert direct_wv["articleUrl"] == f"{base_url}/content/{offline_wiki_poi_server['wv_id']}/A/Ouray"

        section_keys = {s["key"] for s in direct_wv["sections"]}
        assert {"see", "do", "eat", "sleep", "stay-safe", "get-in"}.issubset(section_keys)

        # Strict sanitization verification: zero scripts, zero event handlers, zero external URLs
        all_html = direct_wv["leadHtml"] + "".join(s["sanitizedHtml"] for s in direct_wv["sections"])
        for forbidden in ("<script", "onerror=", "onclick=", "javascript:", "tracker.evil.example", "external.example.com"):
            assert forbidden not in all_html.lower(), f"Sanitizer leaked forbidden token: {forbidden}"
        assert results["xssPwned"] is False

        direct_wp = results["directWpFallback"]
        assert direct_wp["resolutionMethod"] == "direct-probe"
        assert direct_wp["sourceKind"] == "wikipedia"
        assert "Mount Sneffels" in direct_wp["leadSummary"]

        # Priority (c): Kiwix /suggest fuzzy fallback
        fuzzy = results["fuzzyWv"]
        assert fuzzy["resolutionMethod"] == "kiwix-suggest"
        assert fuzzy["sourceKind"] == "wikivoyage"
        assert fuzzy["title"] == "Box Canyon Falls"

        # Generic POI Wikipedia filter: untagged category names must return None, explicit tags still work
        assert results["genericViewpoint"] is None
        assert results["genericParking"] is None
        assert results["genericTrailhead"] is None
        assert results["genericPicnic"] is None
        assert results["genericWithExplicitTag"] is not None
        assert results["genericWithExplicitTag"]["resolutionMethod"] == "explicit-tag"
        assert results["genericWithExplicitTag"]["title"] == "Imogene Pass"

        # Wikivoyage Itinerary Parser
        itin = results["itinerary"]
        assert itin is not None
        assert itin["title"] == "San Juan Skyway"
        stops = itin["stops"]
        assert [s["name"] for s in stops] == ["Ouray", "Red Mountain Pass", "Silverton", "Telluride"]
        assert abs(stops[0]["lat"] - 38.0228) < 1e-4 and abs(stops[0]["lon"] - (-107.6714)) < 1e-4
        assert abs(stops[1]["lat"] - 37.8994) < 1e-4 and abs(stops[1]["lon"] - (-107.7120)) < 1e-4
        assert abs(stops[2]["lat"] - 37.8119) < 1e-4 and abs(stops[2]["lon"] - (-107.6645)) < 1e-4
        assert abs(stops[3]["lat"] - 37.9375) < 1e-4 and abs(stops[3]["lon"] - (-107.8123)) < 1e-4
        assert "11,018-foot" in stops[1]["description"]

        assert external_requests == [], f"Unexpected external requests: {external_requests}"
        assert page_errors == [], f"Unexpected page errors: {page_errors}"
        browser.close()


def test_drive_poi_overlay_popout_tours_and_proximity_audio_e2e(
    offline_wiki_poi_server: dict[str, Any],
) -> None:
    """Air-gapped E2E test: POI tap -> Popout Side Pane -> Tour Builder -> Proximity Audio -> OLED & Mobile."""
    base_url = offline_wiki_poi_server["base_url"]

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--enable-webgl", "--ignore-gpu-blocklist", "--use-gl=angle", "--use-angle=swiftshader"],
        )
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        external_requests, page_errors = _install_airgap_guard(page)

        page.goto(f"{base_url}/", wait_until="load")
        page.wait_for_function("() => Boolean(window.__POI_HARNESS__)", timeout=15000)
        init_status = page.evaluate("() => window.__POI_HARNESS__.ready()")
        assert init_status["poiCount"] == 5
        assert init_status["wikiPacks"] == 2
        # Phase 4: POIs default OFF until explicitly enabled by the user
        assert init_status["poisVisible"] is False
        assert page.get_by_test_id("poi-cat-fuel").is_hidden()

        # 1. Enable POIs overlay, verify category filter chips appear & toggle cleanly
        page.get_by_test_id("poi-layer-toggle").click()
        assert page.evaluate("() => window.__POI_HARNESS__.controller.getStatus().poisVisible") is True
        assert page.get_by_test_id("poi-cat-fuel").is_visible()
        page.get_by_test_id("poi-cat-fuel").click()
        assert page.get_by_test_id("poi-cat-fuel").get_attribute("aria-pressed") == "false"
        page.get_by_test_id("poi-layer-toggle").click()
        assert page.evaluate("() => window.__POI_HARNESS__.controller.getStatus().poisVisible") is False
        assert page.get_by_test_id("poi-cat-fuel").is_hidden()
        page.get_by_test_id("poi-layer-toggle").click()
        assert page.evaluate("() => window.__POI_HARNESS__.controller.getStatus().poisVisible") is True

        # 2. Tap real POI (`gnis:ouray`) on the MapLibre canvas -> opens Popout Side Pane
        page.evaluate(
            """() => new Promise((resolve) => {
              const m = window.__POI_HARNESS__.map;
              if (m.areTilesLoaded() && !m.isMoving()) {
                requestAnimationFrame(() => requestAnimationFrame(resolve));
              } else {
                m.once('idle', () => resolve());
              }
            })"""
        )
        pt = page.evaluate("() => window.__POI_HARNESS__.projectPoiScreenPoint('gnis:ouray')")
        assert pt is not None
        page.mouse.click(pt["x"], pt["y"])

        page.get_by_test_id("poi-side-pane").wait_for(state="visible", timeout=10000)
        page.get_by_test_id("wiki-lead-summary").wait_for(state="visible", timeout=10000)
        assert page.get_by_test_id("poi-detail-title").inner_text() == "Ouray"
        assert "Switzerland of America" in page.get_by_test_id("wiki-lead-summary").inner_text()
        assert page.get_by_test_id("wiki-lead-image").is_visible()
        assert page.locator("[data-wiki-section='see']").is_visible()
        assert page.locator("[data-wiki-section='stay-safe']").is_visible()

        # Verify >= 56px gloved touch targets on primary action buttons
        for tid in ("poi-layer-toggle", "poi-action-route", "poi-action-add-tour", "poi-action-read-guide", "poi-action-read-aloud"):
            box = page.get_by_test_id(tid).bounding_box()
            assert box is not None and box["height"] >= 56.0, f"Touch target {tid} height {box} < 56px"

        # 3. Switch between Clean Reader View & Full Offline Article sandboxed iframe
        page.get_by_test_id("poi-action-read-guide").click()
        iframe_loc = page.get_by_test_id("wiki-offline-iframe")
        iframe_loc.wait_for(state="visible", timeout=5000)
        assert iframe_loc.get_attribute("sandbox") == "allow-same-origin"
        assert f"/content/{offline_wiki_poi_server['wv_id']}/A/Ouray" in (
            iframe_loc.get_attribute("data-article-url") or ""
        )
        assert "Ouray" in (iframe_loc.content_frame.locator("h1").inner_text())
        page.get_by_test_id("poi-action-read-guide").click()
        page.get_by_test_id("wiki-lead-summary").wait_for(state="visible", timeout=5000)

        # 4. Route Here, Read Aloud & + Add to Tour callbacks
        page.get_by_test_id("poi-action-route").click()
        page.get_by_test_id("poi-action-read-aloud").click()
        page.get_by_test_id("poi-action-add-tour").click()

        ev_snapshot = page.evaluate("() => window.__POI_HARNESS__.events")
        assert len(ev_snapshot["routeHere"]) == 1 and ev_snapshot["routeHere"][0]["name"] == "Ouray"
        assert len(ev_snapshot["addTourStop"]) == 1 and ev_snapshot["addTourStop"][0]["name"] == "Ouray"
        assert any("Switzerland of America" in s["text"] for s in ev_snapshot["spoken"])

        # 5. Guided Tours Tab: Save to localStorage, Import Wikivoyage Itinerary, Export JSON/GPX, Start Tour
        page.get_by_test_id("poi-tab-tours").click()
        page.get_by_test_id("tour-name-input").fill("Ouray Highlights")
        page.get_by_test_id("tour-save-btn").click()

        stored_raw = page.evaluate(
            "() => window.localStorage.getItem(window.__POI_HARNESS__.DRIVE_TOURS_STORAGE_KEY)"
        )
        assert stored_raw is not None
        stored = json.loads(stored_raw)
        assert len(stored) == 1 and stored[0]["name"] == "Ouray Highlights"
        assert len(stored[0]["stops"]) == 1

        # Import San Juan Skyway Wikivoyage Itinerary
        page.get_by_test_id("tour-itinerary-input").fill("San Juan Skyway")
        page.get_by_test_id("tour-itinerary-import-btn").click()
        page.wait_for_function(
            "() => window.__POI_HARNESS__.controller.getActiveTour().stops.length === 4",
            timeout=10000,
        )
        assert "Imported 4 stops" in page.get_by_test_id("tour-itinerary-status").inner_text()

        # Verify Start Tour callback + JSON & GPX exports
        page.get_by_test_id("tour-start-btn").click()
        exports = page.evaluate(
            """() => ({
              started: window.__POI_HARNESS__.events.startTour,
              jsonStr: window.__POI_HARNESS__.controller.exportActiveTourJson(),
              gpxStr: window.__POI_HARNESS__.controller.exportActiveTourGpx(),
            })"""
        )
        assert len(exports["started"]) == 1
        assert [w["name"] for w in exports["started"][0]] == ["Ouray", "Red Mountain Pass", "Silverton", "Telluride"]
        exported_json = json.loads(exports["jsonStr"])
        assert exported_json["schema"] == "nosignalmaps.drive.tour.v1"
        assert len(exported_json["tour"]["stops"]) == 4
        assert "<gpx " in exports["gpxStr"] and "<wpt " in exports["gpxStr"] and "Red Mountain Pass" in exports["gpxStr"]

        # 6. Proximity Audio Guide trigger (< 800 m of Red Mountain Pass)
        prox_res = page.evaluate(
            "() => window.__POI_HARNESS__.controller.onGpsFix(37.8998, -107.7118, 2.0)"
        )
        assert prox_res["triggered"] is not None
        assert prox_res["triggered"]["name"] == "Red Mountain Pass"
        assert prox_res["triggered"]["distanceM"] < 800
        assert prox_res["triggered"]["spoke"] is True
        assert prox_res["motionLocked"] is False
        assert page.get_by_test_id("poi-proximity-card").is_visible()
        assert "11,018-foot" in page.get_by_test_id("poi-proximity-summary").inner_text()

        spoken_all = page.evaluate("() => window.__POI_HARNESS__.events.spoken")
        assert any(
            s.get("meta", {}).get("kind") == "proximity" and "Red Mountain Pass" in s["text"]
            for s in spoken_all
        )

        # 7. Passenger Mode Driver Safety Lock (> 10 mph -> ~18 mph = 8.0 m/s)
        fast_res = page.evaluate(
            "() => window.__POI_HARNESS__.controller.onGpsFix(37.8500, -107.6800, 8.0)"
        )
        assert fast_res["motionLocked"] is True
        assert page.get_by_test_id("poi-side-pane").get_attribute("data-motion-locked") == "true"
        assert page.get_by_test_id("poi-motion-lock-banner").is_visible()

        page.get_by_test_id("poi-passenger-unlock-btn").click()
        assert page.get_by_test_id("poi-side-pane").get_attribute("data-motion-locked") == "false"
        assert page.get_by_test_id("poi-motion-lock-banner").is_hidden()

        # 8. True #000000 OLED Red-Light Theme check (zero backdrop-blur!)
        oled_styles = page.evaluate(
            """() => {
              document.body.setAttribute('data-theme', 'red-light');
              window.__POI_HARNESS__.controller.setTheme('red-light');
              const pane = document.querySelector('[data-testid="poi-side-pane"]');
              const cs = getComputedStyle(pane);
              return {
                backgroundColor: cs.backgroundColor,
                backdropFilter: cs.backdropFilter,
                boxShadow: cs.boxShadow,
              };
            }"""
        )
        assert oled_styles["backgroundColor"] == "rgb(0, 0, 0)"
        assert oled_styles["backdropFilter"] in ("none", "")
        assert oled_styles["boxShadow"] == "none"

        # 9. Mobile Viewport Collapsible Bottom Sheet & Zero Horizontal Overflow
        page.set_viewport_size({"width": 390, "height": 844})
        page.get_by_test_id("poi-sheet-handle").wait_for(state="visible", timeout=5000)
        # Verify sheet handle is clickable even while proximity card is visible, then dismiss card
        page.get_by_test_id("poi-sheet-handle").click()
        assert page.get_by_test_id("poi-side-pane").get_attribute("data-sheet-collapsed") == "true"
        page.get_by_test_id("poi-sheet-handle").click()
        assert page.get_by_test_id("poi-side-pane").get_attribute("data-sheet-collapsed") == "false"
        page.get_by_test_id("poi-proximity-dismiss").click()
        assert page.get_by_test_id("poi-proximity-card").is_hidden()

        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 2, f"Unexpected mobile horizontal overflow: {overflow}px"

        assert external_requests == [], f"Unexpected external requests: {external_requests}"
        assert page_errors == [], f"Unexpected page errors: {page_errors}"
        browser.close()
