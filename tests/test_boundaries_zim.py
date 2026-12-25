"""Offline unit, ZIM, CLI, and Playwright E2E tests for public lands & open parcels boundaries."""

from __future__ import annotations

import http.server
import io
import json
import mimetypes
import socketserver
import threading
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import numpy as np
import pytest
from click.testing import CliRunner
from libzim.reader import Archive
from PIL import Image
from playwright.sync_api import sync_playwright

from terrazim.cli import main as cli_main
from terrazim.config import VIEWER_DIR
from terrazim.fetch.boundaries import (
    BLOCKED_COMMERCIAL_AGGREGATORS,
    BOUNDARIES_SCHEMA,
    TIER1_ADAPTERS,
    TIER2_ADAPTERS,
    TIER3_ADAPTERS,
    list_boundary_adapters,
    load_and_normalize_boundaries_file,
    merge_boundary_collections,
    normalize_boundaries_collection,
    reject_commercial_aggregator,
)
from terrazim.zim.boundaries_pack import (
    BOUNDARIES_CONFIG_SCHEMA,
    build_boundaries_zim,
    read_boundary_entry_by_zim_index,
)


def _rect_poly(w: float, s: float, e: float, n: float) -> dict[str, Any]:
    return {
        "type": "Polygon",
        "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
    }


def _flat_terrain_rgb_webp() -> bytes:
    elev = 1400.0
    encoded = int(round((elev + 10000.0) * 10.0))
    rgb = np.zeros((256, 256, 3), dtype=np.uint8)
    rgb[:, :, 0] = (encoded >> 16) & 0xFF
    rgb[:, :, 1] = (encoded >> 8) & 0xFF
    rgb[:, :, 2] = encoded & 0xFF
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="WEBP", lossless=True)
    return buf.getvalue()


def test_adapter_registry_covers_all_three_tiers() -> None:
    expected_t1 = {"blm_sma", "usgs_padus", "mapland_easements"}
    expected_t2 = {
        "utah_ugrc",
        "montana_cadastral",
        "nc_onemap",
        "colorado_parcels",
        "minnesota_parcels",
        "arkansas_parcels",
        "wisconsin_parcels",
        "massachusetts_parcels",
    }
    expected_t3 = {
        "county_municipal",
        "nps_wilderness_roadless",
        "wildlife_gmu",
        "faa_sua",
        "noaa_iho_mpa",
    }
    assert set(TIER1_ADAPTERS) == expected_t1
    assert set(TIER2_ADAPTERS) == expected_t2
    assert set(TIER3_ADAPTERS) == expected_t3
    assert len(list_boundary_adapters()) == len(expected_t1) + len(expected_t2) + len(expected_t3)


def test_tier1_normalization_emits_unified_schema() -> None:
    raw = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _rect_poly(-119.62, 37.72, -119.59, 37.75),
                "properties": {
                    "SMA_ID": "BLM-UT-001",
                    "ADMIN_AGENCY_CODE": "BLM",
                    "ADMIN_UNIT_NAME": "Sierra Field Office",
                    "Pub_Access": "OA",
                    "UPDATE_DATE": "2026-10-15",
                },
            }
        ],
    }
    norm = normalize_boundaries_collection(raw, source_id="blm_sma")
    meta = norm["metadata"]
    assert meta["schema"] == BOUNDARIES_SCHEMA
    assert meta["layer_kind"] == "boundaries"
    assert meta["not_legal_survey"] is True
    assert meta["pii_stripped"] is True
    assert meta["source_ids"] == ["blm_sma"]
    assert meta["license_classes"] == ["public_domain"]
    assert meta["feature_count"] == 1

    props = norm["features"][0]["properties"]
    assert props["parcel_id"] == "BLM-UT-001"
    assert props["acreage"] > 0  # geodesically computed
    assert props["ownership_class"] == "blm"
    assert props["managing_agency"] == "BLM"
    assert props["public_access"] == "open"
    assert props["designation"] == "Sierra Field Office"
    assert props["source_updated_at"] == "2026-10-15"
    assert props["not_legal_survey"] is True
    assert props["pii_stripped"] is True
    assert props["source_tier"] == "tier1"
    assert props["license_class"] == "public_domain"


@pytest.mark.parametrize("adapter_id", sorted(TIER2_ADAPTERS.keys()))
def test_tier2_state_adapters_strip_all_pii_fields_by_default(adapter_id: str) -> None:
    pii_payload = {
        "owner": "SYNTHETIC_OWNER_ALPHA",
        "owner_name": "SYNTHETIC_OWNER_BETA",
        "OWN_NAME": "SYNTHETIC_OWNER_GAMMA",
        "mail_addr": "123 Example Private Rd",
        "mailing_address": "PO Box 9999 Exampleton",
        "mail_city": "Exampleton",
        "mail_state": "UT",
        "mail_zip": "84000",
        "taxpayer": "SYNTHETIC_TAXPAYER",
        "deed_holder": "SYNTHETIC_DEED_HOLDER",
        "grantee": "SYNTHETIC_GRANTEE",
        "grantor": "SYNTHETIC_GRANTOR",
        "street_address": "456 Secret Ln",
        "situs_addr": "456 Secret Ln",
        "phone": "555-0100",
        "email": "resident@example.invalid",
        "ssn": "000-00-0000",
        "nested_contact": {
            "owner_name": "NESTED_SECRET_OWNER",
            "billing_address": "789 Hidden Way",
            "phone_number": "555-0199",
            "non_pii_note": "ok",
        },
    }
    raw = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _rect_poly(-119.60, 37.73, -119.58, 37.74),
                "properties": {
                    "parcel_id": f"{adapter_id.upper()}-P1",
                    "ACRES": 42.5,
                    "ownership_class": "private",
                    "UPDATED_AT": "2026-11-01",
                    **pii_payload,
                },
            }
        ],
    }
    norm = normalize_boundaries_collection(raw, source_id=adapter_id, strip_pii=True)
    serialized = json.dumps(norm)
    for secret in (
        "SYNTHETIC_OWNER_ALPHA",
        "SYNTHETIC_OWNER_BETA",
        "SYNTHETIC_OWNER_GAMMA",
        "123 Example Private Rd",
        "PO Box 9999 Exampleton",
        "SYNTHETIC_TAXPAYER",
        "SYNTHETIC_DEED_HOLDER",
        "SYNTHETIC_GRANTEE",
        "SYNTHETIC_GRANTOR",
        "456 Secret Ln",
        "555-0100",
        "resident@example.invalid",
        "000-00-0000",
        "NESTED_SECRET_OWNER",
        "789 Hidden Way",
        "555-0199",
    ):
        assert secret not in serialized, f"PII leak detected for {adapter_id}: {secret}"

    props = norm["features"][0]["properties"]
    assert props["parcel_id"] == f"{adapter_id.upper()}-P1"
    assert props["acreage"] == 42.5
    assert props["ownership_class"] == "private"
    assert props["public_access"] == "closed"
    assert props["pii_stripped"] is True
    assert props["not_legal_survey"] is True
    assert props["source_tier"] == "tier2"
    assert norm["metadata"]["stripped_pii_field_count"] >= 10


@pytest.mark.parametrize(
    ("adapter_id", "expected_class"),
    [
        ("county_municipal", "admin"),
        ("nps_wilderness_roadless", "nps"),
        ("wildlife_gmu", "wildlife_gmu"),
        ("faa_sua", "airspace"),
        ("noaa_iho_mpa", "water_mpa"),
    ],
)
def test_tier3_adapters_normalize_expected_classes(adapter_id: str, expected_class: str) -> None:
    raw = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _rect_poly(-119.63, 37.71, -119.60, 37.73),
                "properties": {"id": f"{adapter_id}-01", "NAME": f"Test {adapter_id}"},
            }
        ],
    }
    norm = normalize_boundaries_collection(raw, source_id=adapter_id)
    props = norm["features"][0]["properties"]
    assert props["ownership_class"] == expected_class
    assert props["source_tier"] == "tier3"
    assert props["not_legal_survey"] is True
    assert props["acreage"] > 0


@pytest.mark.parametrize("vendor", ["regrid", "reportall", "lightbox", "corelogic", "attom"])
def test_commercial_aggregators_rejected_everywhere(vendor: str) -> None:
    assert vendor in BLOCKED_COMMERCIAL_AGGREGATORS
    with pytest.raises(ValueError, match="rejected"):
        reject_commercial_aggregator(vendor)

    with pytest.raises(ValueError, match="rejected"):
        normalize_boundaries_collection(
            {"type": "FeatureCollection", "features": []},
            source_id=f"{vendor}_parcels",
        )

    with pytest.raises(ValueError, match="rejected"):
        normalize_boundaries_collection(
            {
                "type": "FeatureCollection",
                "metadata": {"provider": f"https://api.{vendor}.example/v1/parcels"},
                "features": [],
            },
            source_id="utah_ugrc",
        )


def test_bbox_clipping_and_invalid_geometry_dropping() -> None:
    raw = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "geometry": _rect_poly(-119.62, 37.72, -119.58, 37.76), "properties": {"id": "IN"}},
            {"type": "Feature", "geometry": _rect_poly(-110.0, 40.0, -109.9, 40.1), "properties": {"id": "OUT"}},
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-119.6, 37.74]}, "properties": {"id": "PT"}},
            {"type": "Feature", "geometry": None, "properties": {"id": "EMPTY"}},
        ],
    }
    norm = normalize_boundaries_collection(raw, source_id="blm_sma", bbox=(-119.61, 37.73, -119.59, 37.75))
    assert norm["metadata"]["feature_count"] == 1
    assert norm["metadata"]["dropped_outside_bbox"] == 1
    assert norm["metadata"]["dropped_invalid_geometry"] == 2
    assert norm["features"][0]["properties"]["parcel_id"] == "IN"


def test_build_boundaries_zim_and_idx_roundtrip_without_pmtiles(tmp_path: Path) -> None:
    t1 = normalize_boundaries_collection(
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": _rect_poly(-119.64, 37.72, -119.61, 37.76),
                    "properties": {"SMA_ID": "BLM-1", "ADMIN_UNIT_NAME": "Merced Canyon BLM", "Pub_Access": "open"},
                },
                {
                    "type": "Feature",
                    "geometry": _rect_poly(-119.61, 37.72, -119.58, 37.76),
                    "properties": {
                        "SMA_ID": "USFS-1",
                        "ownership_class": "usfs",
                        "ADMIN_AGENCY_CODE": "U.S. Forest Service",
                        "ADMIN_UNIT_NAME": "Sierra National Forest",
                        "Pub_Access": "open",
                    },
                },
            ],
        },
        source_id="blm_sma",
    )
    t2 = normalize_boundaries_collection(
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": _rect_poly(-119.58, 37.73, -119.55, 37.75),
                    "properties": {
                        "PARCEL_ID": "UT-PRIV-77",
                        "ownership_class": "private",
                        "owner_name": "MUST_NOT_APPEAR",
                        "mailing_address": "999 Redacted Ave",
                    },
                }
            ],
        },
        source_id="utah_ugrc",
    )
    merged = merge_boundary_collections([t1, t2])
    out_zim = tmp_path / "nosignal_lands_test.zim"
    stage_dir = tmp_path / "stage"
    result = build_boundaries_zim("test-region", merged, zim_path=out_zim, dist_dir=stage_dir, data_only=True)

    assert out_zim.is_file()
    idx_path = Path(f"{out_zim}.idx")
    assert idx_path.is_file()
    assert result["layer_kind"] == "boundaries"
    assert result["data_only"] is True
    assert result["not_legal_survey"] is True
    assert result["pii_stripped"] is True
    assert result["pmtiles_emitted"] is False
    assert result["feature_count"] == 3
    assert "data/boundaries.geojson" in result["idx_entries"]

    # Zero duplicate .pmtiles anywhere under tmp_path
    assert list(tmp_path.rglob("*.pmtiles")) == []

    # Read back archive entries via libzim
    archive = Archive(str(out_zim))
    mc = json.loads(bytes(archive.get_entry_by_path("map-config.json").get_item().content).decode("utf-8"))
    assert mc["schema"] == BOUNDARIES_CONFIG_SCHEMA
    assert mc["layerKind"] == "boundaries"
    assert mc["dataOnly"] is True
    assert mc["notLegalSurvey"] is True
    assert mc["piiStripped"] is True
    assert "Not a legal survey" in mc["disclaimer"]

    stub_bytes = bytes(archive.get_entry_by_path("index.html").get_item().content)
    assert len(stub_bytes) < 4096

    geo_bytes = bytes(archive.get_entry_by_path("data/boundaries.geojson").get_item().content)
    assert b"MUST_NOT_APPEAR" not in geo_bytes
    assert b"999 Redacted Ave" not in geo_bytes

    # Verify .zim.idx byte-range slice matches exact GeoJSON bytes
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    assert idx_data["layer_kind"] == "boundaries"
    assert idx_data["not_legal_survey"] is True
    assert idx_data["pii_stripped"] is True
    assert idx_data["feature_count"] == 3
    assert idx_data["tiers"] == {}
    sliced = read_boundary_entry_by_zim_index(out_zim, idx_data, "data/boundaries.geojson")
    assert sliced == geo_bytes


def test_cli_build_boundaries_success_and_rejects_aggregator(tmp_path: Path) -> None:
    raw_in = tmp_path / "sample_blm.geojson"
    raw_in.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": _rect_poly(-119.62, 37.72, -119.59, 37.75),
                        "properties": {"SMA_ID": "CLI-1", "ADMIN_UNIT_NAME": "CLI Public Land", "owner_name": "DROP_ME"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    out_zim = tmp_path / "nosignal_lands_cli.zim"
    runner = CliRunner()
    res = runner.invoke(
        cli_main,
        ["build-boundaries", "cli-test", "--input", f"blm_sma={raw_in}", "-o", str(out_zim)],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["layer_kind"] == "boundaries"
    assert payload["feature_count"] == 1
    assert out_zim.is_file()
    assert Path(f"{out_zim}.idx").is_file()

    # Blocked commercial aggregator must exit non-zero
    bad = runner.invoke(
        cli_main,
        ["build-boundaries", "cli-bad", "--input", f"regrid={raw_in}", "-o", str(tmp_path / "bad.zim")],
    )
    assert bad.exit_code != 0
    assert "regrid" in bad.output.lower()


def _make_e2e_site_root(tmp_path: Path) -> Path:
    site = tmp_path / "e2e_site"
    site.mkdir(parents=True, exist_ok=True)
    terrain_dir = site / "content" / "nosignal_terrain_test"
    lands_dir = site / "content" / "nosignal_lands_test"
    (terrain_dir / "tiles" / "terrain-base" / "12" / "686").mkdir(parents=True, exist_ok=True)
    (terrain_dir / "data").mkdir(parents=True, exist_ok=True)
    (lands_dir / "data").mkdir(parents=True, exist_ok=True)

    webp = _flat_terrain_rgb_webp()
    for tx in (686, 687):
        for ty in (1583, 1584):
            p = terrain_dir / "tiles" / "terrain-base" / "12" / str(tx) / f"{ty}.webp"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(webp)

    terrain_cfg = {
        "schema": "terrazim.map-config.v1",
        "project": "terrazim",
        "layerKind": "terrazim",
        "region": "test-region",
        "title": "Test Terrain",
        "bounds": [-119.65, 37.70, -119.50, 37.78],
        "center": [-119.575, 37.74],
        "zoom": 12.5,
        "minZoom": 10,
        "maxZoom": 14,
        "baseMaxZoom": 12,
        "dataOnly": True,
        "sources": {
            "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
            "backcountryPois": "data/backcountry_pois.geojson",
        },
    }
    (terrain_dir / "map-config.json").write_text(json.dumps(terrain_cfg), encoding="utf-8")
    (terrain_dir / "data" / "backcountry_pois.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": []}), encoding="utf-8"
    )

    # Multi-class synthetic boundaries collection (BLM, USFS, NPS, USFWS, State, Tribal, Private)
    specs = [
        ("BLM-101", "blm", "Bureau of Land Management", "Canyon WSA", "open", -119.64, 37.745, -119.615, 37.77),
        ("USFS-202", "usfs", "U.S. Forest Service", "Sierra National Forest", "open", -119.615, 37.745, -119.59, 37.77),
        ("NPS-303", "nps", "National Park Service", "Yosemite Wilderness", "open", -119.59, 37.745, -119.565, 37.77),
        ("FWS-404", "usfws", "U.S. Fish & Wildlife Service", "Riparian Refuge", "permitted", -119.565, 37.745, -119.54, 37.77),
        ("ST-505", "state_trust", "State Trust Lands", "Section 16 Trust", "permitted", -119.64, 37.715, -119.605, 37.745),
        ("TRB-606", "tribal", "Tribal Land Authority", "Trust Reservation", "restricted", -119.605, 37.715, -119.57, 37.745),
        ("PRIV-707", "private", "County Recorder Parcel", "Private Fee Parcel", "closed", -119.57, 37.715, -119.535, 37.745),
    ]
    raw_fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": _rect_poly(w, s, e, n),
                "properties": {
                    "parcel_id": pid,
                    "ownership_class": own,
                    "managing_agency": agency,
                    "designation": desig,
                    "public_access": access,
                    "UPDATED_AT": "2026-12-01",
                    "owner_name": "REDACTED_OWNER",
                },
            }
            for pid, own, agency, desig, access, w, s, e, n in specs
        ],
    }
    norm_fc = normalize_boundaries_collection(raw_fc, source_id="blm_sma")
    build_boundaries_zim(
        "test-region",
        norm_fc,
        zim_path=site / "nosignal_lands_test.zim",
        dist_dir=lands_dir,
        title="Test Public Lands & Parcels",
        data_only=True,
    )

    catalog = {
        "schema": "nosignal.catalog.v1",
        "packs": [
            {
                "filename": "nosignal_terrain_test.zim",
                "title": "Test Terrain",
                "region": "test-region",
                "layerKind": "terrazim",
                "content_base": "/content/nosignal_terrain_test/",
                "bounds": [-119.65, 37.70, -119.50, 37.78],
                "data_only": True,
            },
            {
                "filename": "nosignal_lands_test.zim",
                "title": "Test Public Lands & Parcels",
                "region": "test-region",
                "content_base": "/content/nosignal_lands_test/",
                "bounds": [-119.64, 37.715, -119.535, 37.77],
                "data_only": True,
            },
        ],
    }
    api_dir = site / "api"
    api_dir.mkdir(exist_ok=True)
    (api_dir / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    return site


def test_viewer_boundaries_layer_popup_legend_and_oled_airgapped(tmp_path: Path) -> None:
    viewer_dist = VIEWER_DIR / "dist"
    assert (viewer_dist / "index.html").is_file(), "Build viewer/dist before running E2E test."
    total_dist_bytes = sum(p.stat().st_size for p in viewer_dist.rglob("*") if p.is_file())
    assert total_dist_bytes < 1_572_864, f"viewer/dist exceeds 1.5 MB budget: {total_dist_bytes} bytes"

    site_root = _make_e2e_site_root(tmp_path)
    fallback_webp = _flat_terrain_rgb_webp()
    missing_paths: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            path = unquote(urlparse(self.path).path)
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path.startswith("/content/nosignal_terrain_test/tiles/") and path.endswith(".webp"):
                candidate = site_root / path.lstrip("/")
                data = candidate.read_bytes() if candidate.is_file() else fallback_webp
                self.send_response(200)
                self.send_header("Content-Type", "image/webp")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/catalog/v2/entries":
                body = b"<feed/>"
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/map-config.json":
                body = json.dumps({"schema": "openmapzim.viewer-config.v1", "composerMode": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/" or path == "/index.html":
                target = viewer_dist / "index.html"
            elif path.startswith("/assets/"):
                target = viewer_dist / path.lstrip("/")
            elif path == "/api/catalog.json":
                target = site_root / "api" / "catalog.json"
            elif path.startswith("/content/"):
                target = site_root / path.lstrip("/")
            else:
                missing_paths.append(path)
                self.send_error(404)
                return

            if not target.is_file():
                missing_paths.append(path)
                self.send_error(404)
                return
            data = target.read_bytes()
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if target.suffix == ".geojson":
                ctype = "application/geo+json"
            elif target.suffix == ".js":
                ctype = "application/javascript"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with socketserver.TCPServer(("127.0.0.1", 0), _Handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            external_requests: list[str] = []
            console_errors: list[str] = []
            page_errors: list[str] = []

            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=[
                        "--use-gl=angle",
                        "--use-angle=swiftshader",
                        "--enable-webgl",
                        "--enable-unsafe-swiftshader",
                        "--ignore-gpu-blocklist",
                    ],
                )
                context = browser.new_context(viewport={"width": 1280, "height": 800})
                page = context.new_page()

                def _route(route: Any) -> None:
                    req_url = route.request.url
                    parsed = urlparse(req_url)
                    if parsed.scheme in ("http", "https") and parsed.hostname not in ("127.0.0.1", "localhost"):
                        external_requests.append(req_url)
                        route.abort()
                        return
                    route.continue_()

                page.route("**/*", _route)
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )

                page.goto(f"http://127.0.0.1:{port}/?catalog=/api/catalog.json", wait_until="domcontentloaded")
                page.wait_for_function("() => Boolean(window.__NOSIGNALMAPS_DEMO__ && window.__TERRAZIM_DEMO__)", timeout=15000)
                page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.ready()")

                # CatalogComposer classification check
                entries = page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.getCatalogEntries()")
                lands_entries = [e for e in entries if e["id"] == "nosignal_lands_test"]
                assert len(lands_entries) == 1
                assert lands_entries[0]["layerKind"] == "boundaries"

                # Boundaries status & layers attached
                status = page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.getBoundariesStatus()")
                assert status["loaded"] is True
                assert status["visible"] is True
                assert status["featureCount"] == 7
                assert status["notLegalSurvey"] is True
                assert status["piiStripped"] is True

                for lid in (
                    "nosignal-boundaries-fill",
                    "nosignal-boundaries-hatch",
                    "nosignal-boundaries-outline",
                    "nosignal-boundaries-dashed-outline",
                ):
                    vis = page.evaluate("(id) => window.__NOSIGNALMAPS_DEMO__.getLayerVisibility(id)", lid)
                    assert vis == "visible", f"Expected {lid} visible, got {vis}"

                # Legend toggle opens and displays all 7 stewardship swatches + notice
                page.locator('[data-testid="btn-boundaries-legend"]').click()
                assert page.locator('[data-testid="boundaries-legend-body"]').is_visible()
                swatch_keys = page.evaluate(
                    "() => Array.from(document.querySelectorAll('.boundaries-swatch-row')).map(el => el.getAttribute('data-ownership'))"
                )
                assert swatch_keys == ["blm", "usfs", "nps", "usfws", "state", "tribal", "private"]
                legend_text = page.locator('[data-testid="boundaries-legend"]').inner_text()
                assert "Not a legal survey" in legend_text
                assert "7 parcels" in legend_text

                # Layer toggle hides and shows layers cleanly
                page.locator('[data-testid="toggle-boundaries-layer"]').click()
                assert page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.getLayerVisibility('nosignal-boundaries-fill')") == "none"
                page.locator('[data-testid="toggle-boundaries-layer"]').click()
                assert page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.getLayerVisibility('nosignal-boundaries-fill')") == "visible"

                # Open popup for BLM parcel and verify required fields + notice
                opened = page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.openBoundaryPopup('BLM-101')")
                assert opened is not None
                popup = page.locator('[data-testid="boundary-popup"]')
                popup.wait_for(state="visible", timeout=5000)
                popup_text = popup.inner_text()
                assert "Bureau of Land Management" in popup_text
                assert "Canyon WSA" in popup_text
                assert "Open" in popup_text
                assert "BLM-101" in popup_text
                assert "Not a legal survey" in popup_text
                assert "REDACTED_OWNER" not in popup_text

                # Red-Light OLED mode check (#000000 bg and zero backdrop-filter)
                page.evaluate("() => window.__NOSIGNALMAPS_DEMO__.setThemeMode('red-light')")
                oled_styles = page.evaluate(
                    """() => {
                      const legend = getComputedStyle(document.querySelector('[data-testid="boundaries-legend"]'));
                      const popupEl = getComputedStyle(document.querySelector('[data-testid="boundary-popup"]'));
                      return {
                        legendBg: legend.backgroundColor,
                        legendBlur: legend.backdropFilter,
                        popupBg: popupEl.backgroundColor,
                        popupBlur: popupEl.backdropFilter,
                      };
                    }"""
                )
                assert oled_styles["legendBg"] == "rgb(0, 0, 0)"
                assert oled_styles["popupBg"] == "rgb(0, 0, 0)"
                assert oled_styles["legendBlur"] == "none"
                assert oled_styles["popupBlur"] == "none"

                # Collapse legend cleanly
                page.locator('[data-testid="btn-boundaries-legend"]').click()
                assert not page.locator('[data-testid="boundaries-legend-body"]').is_visible()

                browser.close()

            assert external_requests == [], f"Unexpected external requests: {external_requests}"
            assert page_errors == [], f"Unexpected page errors: {page_errors}"
            assert console_errors == [], f"Unexpected console errors: {console_errors} (404s: {missing_paths})"
        finally:
            httpd.shutdown()
            thread.join(timeout=5)


def test_up20_boundaries_download_etag_caching_and_cli_fetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """UP-20: boundaries_download caches with ETag/Last-Modified, rejects aggregators, and wires CLI --fetch."""
    from terrazim.fetch.boundaries_download import (
        BOUNDARY_DOWNLOAD_URLS,
        fetch_boundary_source,
    )

    assert "blm_sma" in BOUNDARY_DOWNLOAD_URLS
    assert "usgs_padus" in BOUNDARY_DOWNLOAD_URLS

    with pytest.raises(ValueError, match="rejected"):
        fetch_boundary_source("regrid", cache_dir=tmp_path)

    sample_fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[-112.0, 37.2], [-111.9, 37.2], [-111.9, 37.3], [-112.0, 37.3], [-112.0, 37.2]]],
                },
                "properties": {"SMA_ID": "BLM-UT-99", "ADMIN_AGENCY_CODE": "BLM", "ADMIN_UNIT_NAME": "Moab FO"},
            }
        ],
    }
    payload = json.dumps(sample_fc).encode("utf-8")

    class _Resp:
        def __init__(self, status_code: int, body: bytes, headers: dict[str, str]) -> None:
            self.status_code = status_code
            self._body = body
            self.headers = headers

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def iter_content(self, chunk_size: int = 65536):
            yield self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    seen_headers: list[dict[str, str]] = []

    class _Sess:
        def get(self, url: str, headers: dict[str, str] | None = None, stream: bool = True, timeout: int = 30):
            h = dict(headers or {})
            seen_headers.append(h)
            if h.get("If-None-Match") == '"blm-v1"':
                return _Resp(304, b"", {"ETag": '"blm-v1"'})
            return _Resp(200, payload, {"ETag": '"blm-v1"', "Last-Modified": "Mon, 21 Dec 2026 00:00:00 GMT"})

    sess = _Sess()
    r1 = fetch_boundary_source("blm_sma", cache_dir=tmp_path / "bcache", session=sess, url_override="https://example.org/blm.geojson")
    assert r1["status"] == "downloaded"
    assert Path(r1["path"]).is_file()

    r2 = fetch_boundary_source("blm_sma", cache_dir=tmp_path / "bcache", session=sess, url_override="https://example.org/blm.geojson")
    assert r2["status"] == "not_modified"
    assert seen_headers[1].get("If-None-Match") == '"blm-v1"'

    # CLI --fetch wiring check
    monkeypatch.setattr(
        "terrazim.fetch.boundaries_download.fetch_boundary_source",
        lambda source_id, **kw: {"source_id": source_id, "path": str(r1["path"]), "status": "cached"},
    )
    from terrazim.cli import main as cli_main

    runner = CliRunner()
    out_zim = tmp_path / "fetched_lands.zim"
    cli_res = runner.invoke(
        cli_main,
        [
            "build-boundaries",
            "us-ut-moab",
            "--fetch",
            "--adapter",
            "blm_sma",
            "--cache-dir",
            str(tmp_path / "bcache"),
            "-o",
            str(out_zim),
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert out_zim.is_file()
