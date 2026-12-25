"""Tests for FieldNotes v2.0 Desktop Extension API (`terrazim/mission/fieldnotes_api.py`)."""

from __future__ import annotations

import io
import json
from pathlib import Path
import re
import time
from typing import Any

import pytest

from terrazim.fieldnotes.schema import NON_SOLAS_NOTICE, SCHEMA_V2, encode_geohash
from terrazim.fieldnotes.security import (
    Ed25519Keypair,
    canonical_json,
    check_viewer_dist_budget,
    sign_event,
    verify_event,
)
from terrazim.mission.fieldnotes_api import (
    BUNDLE_SCHEMA_V2,
    handle_fieldnotes_get,
    handle_fieldnotes_post,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeHandler:
    """Minimal HTTP handler double matching `terrazim/mission/server.py` handler surface."""

    def __init__(self, path: str, body: bytes = b"", *, store_path: Path | None = None) -> None:
        self.path = path
        self.headers = {"Content-Length": str(len(body))}
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.status: int | None = None
        self.resp_headers: dict[str, str] = {}
        self.fieldnotes_store_path = store_path

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, key: str, val: str) -> None:
        self.resp_headers[key.lower()] = val

    def end_headers(self) -> None:
        return None

    def response_bytes(self) -> bytes:
        return self.wfile.getvalue()

    def response_json(self) -> dict[str, Any]:
        return json.loads(self.response_bytes().decode("utf-8"))


def _make_signed_note(
    kp: Ed25519Keypair,
    *,
    note_id: str = "fn_test_1",
    title: str = "Creek Washout",
    category: str = "hazard",
    domain: str = "general",
    severity: int = 4,
    lat: float = 37.7459,
    lon: float = -119.5936,
    body_md: str = "Foot crossing intact 40m upstream.",
    source_feed_id: str = "local",
    observed_at: float | None = None,
) -> dict[str, Any]:
    ts = int(time.time()) if observed_at is None else observed_at
    is_hazard = category == "hazard"
    sev_map = {1: "info", 2: "caution", 3: "warning", 4: "danger", 5: "critical"}
    attrs: dict[str, Any] = {"severity_level": severity}
    if is_hazard:
        attrs["severity"] = sev_map[severity]
    ev = {
        "schema": SCHEMA_V2,
        "id": note_id,
        "poi_id": note_id,
        "record_type": "hazard" if is_hazard else "poi",
        "domain": domain,
        "category": category,
        "severity": severity,
        "title": title,
        "body_md": body_md,
        "lat": lat,
        "lon": lon,
        "elevation": 1240,
        "geohash": encode_geohash(lat, lon, precision=7),
        "created_at": ts,
        "observed_at": ts,
        "ttl_seconds": 7 * 86_400 if is_hazard else None,
        "license": "CC0-1.0",
        "source_feed_id": source_feed_id,
        "trust_tier": "community",
        "attributes": attrs,
        "notice": NON_SOLAS_NOTICE if is_hazard else None,
        "parent_ids": [],
        "media": [],
    }
    return sign_event(ev, kp)


def test_fieldnotes_get_post_persistence_and_filters(tmp_path: Path) -> None:
    store_file = tmp_path / "fieldnotes_store.json"
    kp = Ed25519Keypair.generate()

    # 1. Empty GET returns 200 with 0 notes
    h_empty = _FakeHandler("/api/fieldnotes", store_path=store_file)
    assert handle_fieldnotes_get(h_empty, "/api/fieldnotes") is True
    assert h_empty.status == 200
    assert h_empty.response_json()["count"] == 0
    assert h_empty.response_json()["notes"] == []

    # 2. POST a valid signed hazard note -> 201 and persists to disk
    ev1 = _make_signed_note(kp, note_id="fn_1", title="Landslide", category="hazard", severity=5)
    h_post1 = _FakeHandler("/api/fieldnotes", store_path=store_file)
    assert handle_fieldnotes_post(h_post1, "/api/fieldnotes", ev1) is True
    assert h_post1.status == 201
    res1 = h_post1.response_json()
    assert res1["accepted"] == 1
    assert res1["duplicates"] == 0
    assert res1["event_ids"] == [ev1["event_id"]]
    assert store_file.is_file()

    # 3. Duplicate POST is idempotent -> 200 with duplicates == 1
    h_dup = _FakeHandler("/api/fieldnotes", store_path=store_file)
    assert handle_fieldnotes_post(h_dup, "/api/fieldnotes", ev1) is True
    assert h_dup.status == 200
    assert h_dup.response_json()["accepted"] == 0
    assert h_dup.response_json()["duplicates"] == 1

    # 4. POST a signed bundle containing a second note (water)
    ev2 = _make_signed_note(
        kp,
        note_id="fn_2",
        title="Cold Creek Spring",
        category="water",
        domain="backcountry",
        severity=1,
        body_md="Strong year-round flow.",
    )
    unsigned_bundle = {
        "schema": BUNDLE_SCHEMA_V2,
        "exported_at": int(time.time()),
        "author_pubkey": kp.public_key_hex,
        "signature_alg": "ed25519",
        "events": [ev1, ev2],
    }
    bundle = {
        **unsigned_bundle,
        "signature": kp.sign(canonical_json(unsigned_bundle)).hex(),
    }
    h_bundle = _FakeHandler("/api/fieldnotes", store_path=store_file)
    assert handle_fieldnotes_post(h_bundle, "/api/fieldnotes", bundle) is True
    assert h_bundle.status == 201
    assert h_bundle.response_json()["accepted"] == 1
    assert h_bundle.response_json()["duplicates"] == 1

    # 5. GET with category & min_severity & search filters
    h_cat = _FakeHandler("/api/fieldnotes?category=water", store_path=store_file)
    assert handle_fieldnotes_get(h_cat, "/api/fieldnotes") is True
    assert h_cat.status == 200
    assert h_cat.response_json()["count"] == 1
    assert h_cat.response_json()["notes"][0]["id"] == "fn_2"

    h_sev = _FakeHandler("/api/fieldnotes?min_severity=4", store_path=store_file)
    assert handle_fieldnotes_get(h_sev, "/api/fieldnotes") is True
    assert h_sev.response_json()["count"] == 1
    assert h_sev.response_json()["notes"][0]["id"] == "fn_1"

    # Stored event still passes strict Ed25519 verify_event
    stored_note = h_sev.response_json()["notes"][0]
    ok_sig, reason = verify_event(stored_note)
    assert ok_sig is True, reason


def test_fieldnotes_post_rejects_tampering_xss_personal_tracks_and_oversize(tmp_path: Path) -> None:
    store_file = tmp_path / "fieldnotes_store.json"
    kp = Ed25519Keypair.generate()

    # 1. Tampered signature rejected
    ev = _make_signed_note(kp, note_id="fn_bad_sig")
    tampered = dict(ev, title="Tampered After Signing")
    h1 = _FakeHandler("/api/fieldnotes", store_path=store_file)
    assert handle_fieldnotes_post(h1, "/api/fieldnotes", tampered) is True
    assert h1.status == 400
    assert "mismatch" in h1.response_json()["error"] or "invalid" in h1.response_json()["error"]

    # 2. Signed XSS/HTML payload rejected
    xss_ev = _make_signed_note(
        kp,
        note_id="fn_xss",
        title="<script>alert(1)</script>Hazard",
        body_md="Click javascript:alert(1)",
    )
    h2 = _FakeHandler("/api/fieldnotes", store_path=store_file)
    assert handle_fieldnotes_post(h2, "/api/fieldnotes", xss_ev) is True
    assert h2.status == 400
    assert "unsafe" in h2.response_json()["error"]

    # 3. personal_tracks rejected
    pt_ev = _make_signed_note(kp, note_id="fn_pt", source_feed_id="personal_tracks_2026")
    h3 = _FakeHandler("/api/fieldnotes", store_path=store_file)
    assert handle_fieldnotes_post(h3, "/api/fieldnotes", pt_ev) is True
    assert h3.status == 400
    assert "personal_tracks_forbidden" in h3.response_json()["error"]

    # 4. Oversized payload (> 8 KiB) rejected
    big_ev = _make_signed_note(kp, note_id="fn_big", body_md="A" * 9000)
    h4 = _FakeHandler("/api/fieldnotes", store_path=store_file)
    assert handle_fieldnotes_post(h4, "/api/fieldnotes", big_ev) is True
    assert h4.status == 400
    assert "too_large" in h4.response_json()["error"]

    # 5. Tampered bundle envelope rejected
    valid_ev = _make_signed_note(kp, note_id="fn_valid")
    bad_bundle = {
        "schema": BUNDLE_SCHEMA_V2,
        "exported_at": int(time.time()),
        "author_pubkey": kp.public_key_hex,
        "signature_alg": "ed25519",
        "signature": "00" * 64,
        "events": [valid_ev],
    }
    h5 = _FakeHandler("/api/fieldnotes", store_path=store_file)
    assert handle_fieldnotes_post(h5, "/api/fieldnotes", bad_bundle) is True
    assert h5.status == 400
    assert "bundle_invalid_signature" in h5.response_json()["error"]

    # Store must still be empty after all rejections
    assert not store_file.exists()


def test_lazy_desktop_assets_csp_safe_and_zero_external_urls() -> None:
    # 1. Serve /api/catalog/fieldnotes-ui.js
    h_js = _FakeHandler("/api/catalog/fieldnotes-ui.js")
    assert handle_fieldnotes_get(h_js, "/api/catalog/fieldnotes-ui.js") is True
    assert h_js.status == 200
    assert "javascript" in h_js.resp_headers["content-type"]
    assert "connect-src 'self'" in h_js.resp_headers["content-security-policy"]
    assert h_js.resp_headers["x-content-type-options"] == "nosniff"
    js_text = h_js.response_bytes().decode("utf-8")
    assert len(js_text) > 1000
    # Strict CSP hygiene checks
    assert "eval(" not in js_text
    assert "new Function" not in js_text
    assert "http://" not in js_text
    assert "https://" not in js_text
    assert not re.search(r"\bon[a-z]+\s*=", js_text, re.IGNORECASE)
    assert "innerHTML" not in js_text

    # 2. Serve /api/catalog/fieldnotes-ui.css
    h_css = _FakeHandler("/api/catalog/fieldnotes-ui.css")
    assert handle_fieldnotes_get(h_css, "/api/catalog/fieldnotes-ui.css") is True
    assert h_css.status == 200
    assert "text/css" in h_css.resp_headers["content-type"]
    css_text = h_css.response_bytes().decode("utf-8")
    assert len(css_text) > 500
    assert "http://" not in css_text
    assert "https://" not in css_text
    assert "@import" not in css_text
    assert "url(" not in css_text
    assert "theme-oled" in css_text

    # 3. Unrelated routes return False so server.py falls through cleanly
    h_other = _FakeHandler("/api/mission/health")
    assert handle_fieldnotes_get(h_other, "/api/mission/health") is False
    assert handle_fieldnotes_post(h_other, "/api/mission/estimate", {}) is False

    # 4. viewer/dist/ budget remains untouched and < 1.5 MB
    dist_dir = REPO_ROOT / "viewer" / "dist"
    if dist_dir.is_dir():
        budget = check_viewer_dist_budget(dist_dir)
        assert budget["within_budget"] is True
        assert budget["zero_crdt_wasm"] is True
