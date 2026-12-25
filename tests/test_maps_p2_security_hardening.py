"""Phase 2 NoSignalMaps Security Hardening regression tests.

Covers:
1. FieldNotes Ed25519 constant-time/cryptography backend, RFC 8032 vector,
   small-order torsion point rejection, and fixpoint HTMLParser markdown sanitization.
2. Safe XML parsing (`terrazim.xml_safety`) and migration of `tracks_pack.py`,
   `pois_overture.py`, and `region_dem.py`.
3. Non-root `USER nosignal` across all 6 Python Dockerfiles.
4. Android `file_paths.xml` scoped FileProvider rules (no root `.` exposure).
"""

from __future__ import annotations

import pathlib
import re
import xml.etree.ElementTree as ET

import pytest

from terrazim.fieldnotes.security import (
    ED25519_BACKEND,
    _L,
    ed25519_public_key_from_seed,
    ed25519_sign,
    ed25519_verify,
    sanitize_markdown,
)
from terrazim.xml_safety import safe_xml_fromstring
from terrazim.zim.tracks_pack import _parse_gpx_to_features, _parse_kml_to_features

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1. FieldNotes Ed25519 & Markdown Sanitization
# ---------------------------------------------------------------------------


def test_ed25519_rfc8032_vector1():
    """RFC 8032 Section 7.1 TEST 1 (empty message) verifies with active backend."""
    assert ED25519_BACKEND in ("cryptography", "pure_python_consttime")
    seed = bytes.fromhex(
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
    )
    expected_pub = bytes.fromhex(
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    )
    expected_sig = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )

    assert ed25519_public_key_from_seed(seed) == expected_pub
    sig = ed25519_sign(seed, b"")
    assert sig == expected_sig
    assert ed25519_verify(expected_pub, b"", expected_sig) is True


def test_ed25519_rejects_tamper_malleability_and_small_order_points():
    seed = bytes(range(32))
    pub = ed25519_public_key_from_seed(seed)
    msg = b"nosignal-fieldnotes-integrity-test"
    sig = ed25519_sign(seed, msg)

    assert ed25519_verify(pub, msg, sig) is True

    # Tampered message
    assert ed25519_verify(pub, msg + b"x", sig) is False

    # Malleable s >= L rejected
    s_int = int.from_bytes(sig[32:], "little")
    malleated_sig = (
        sig[:32] + (s_int + _L).to_bytes(32, "little", signed=False)
        if s_int + _L < (1 << 256)
        else sig[:32] + _L.to_bytes(32, "little")
    )
    assert ed25519_verify(pub, msg, malleated_sig) is False

    # Small-order / identity torsion points (order 1 and order 2/4/8) MUST be rejected
    small_order_points = [
        bytes(32),  # 0x00 * 32 (invalid / small-order encoding)
        bytes([1]) + bytes(31),  # neutral point (0, 1)
        bytes([0xEC]) + bytes([0xFF] * 30) + bytes([0x7F]),  # order-2 point (0, -1)
    ]
    zero_s = bytes(32)
    for bad_pt in small_order_points:
        assert ed25519_verify(bad_pt, msg, bad_pt + zero_s) is False
        assert ed25519_verify(pub, msg, bad_pt + sig[32:]) is False


def test_sanitize_markdown_defeats_nested_tags_and_dangerous_schemes():
    # Nested tag reconstruction bypass against naive single-pass regexes
    nested = "<scr<script>ipt>alert(1)</scr</script>ipt>Hello"
    cleaned_nested = sanitize_markdown(nested)
    assert "<script" not in cleaned_nested.lower()
    assert "alert(1)" not in cleaned_nested.lower() or "<" not in cleaned_nested
    assert "<" not in cleaned_nested and ">" not in cleaned_nested
    assert "Hello" in cleaned_nested

    # Script / style / svg / iframe subtrees completely stripped
    for payload in [
        "<script>fetch('https://evil.example')</script>Trail clear",
        "<img src=x onerror=alert(1)>Safe text",
        "<svg/onload=alert(1)>Water flowing",
        "<iframe src='javascript:alert(1)'>bad</iframe>Camp open",
        "Check &#x6a;avascript:alert(1) now",
        "Click [here](javascript:alert(1)) or [x](data:text/html,<script>1</script>)",
        "Click [evil](vbscript:msgbox(1))",
    ]:
        out = sanitize_markdown(payload)
        low = out.lower()
        assert "<script" not in low
        assert "onerror=" not in low
        assert "onload=" not in low
        assert "javascript:" not in low
        assert "vbscript:" not in low
        assert "data:text/html" not in low
        assert "<" not in out

    # Benign markdown preserved
    benign = "Bridge out at **mile 4.2** — see [NPS alert](https://nps.gov/yose) for detour."
    cleaned_benign = sanitize_markdown(benign)
    assert "**mile 4.2**" in cleaned_benign
    assert "[NPS alert](https://nps.gov/yose)" in cleaned_benign


# ---------------------------------------------------------------------------
# 2. Safe XML Parsing & Module Migrations
# ---------------------------------------------------------------------------


def test_safe_xml_rejects_xxe_entity_expansion_and_oversize():
    xxe_payload = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        "<root>&xxe;</root>"
    )
    with pytest.raises(ValueError, match="DTD|ENTITY"):
        safe_xml_fromstring(xxe_payload)

    # UTF-16 encoded DOCTYPE must also be caught
    with pytest.raises(ValueError, match="DTD|ENTITY"):
        safe_xml_fromstring(xxe_payload.encode("utf-16"))

    # Oversize XML rejected before parsing
    big = "<root>" + ("a" * 2048) + "</root>"
    with pytest.raises(ValueError, match="max_bytes"):
        safe_xml_fromstring(big, max_bytes=1024)

    # Valid XML succeeds
    root = safe_xml_fromstring("<gpx version='1.1'><trk><name>OK</name></trk></gpx>")
    assert root.tag == "gpx"


def test_tracks_pack_rejects_xxe_and_parses_valid_gpx_kml():
    xxe_gpx = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE gpx [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<gpx version="1.1"><trk><name>&xxe;</name>'
        '<trkseg><trkpt lat="37.7" lon="-119.5"/></trkseg></trk></gpx>'
    )
    with pytest.raises(ValueError, match="DTD|ENTITY"):
        _parse_gpx_to_features(xxe_gpx)

    xxe_kml = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE kml [<!ENTITY bomb "aaaa">]>'
        '<kml><Document><Placemark><name>&bomb;</name>'
        "<LineString><coordinates>-119.5,37.7,0 -119.6,37.8,0</coordinates></LineString>"
        "</Placemark></Document></kml>"
    )
    with pytest.raises(ValueError, match="DTD|ENTITY"):
        _parse_kml_to_features(xxe_kml)

    valid_gpx = (
        '<?xml version="1.0"?>'
        '<gpx version="1.1"><trk><name>Mist Trail</name>'
        '<trkseg><trkpt lat="37.73" lon="-119.55"><ele>1250</ele></trkpt>'
        '<trkpt lat="37.74" lon="-119.54"><ele>1400</ele></trkpt></trkseg></trk></gpx>'
    )
    feats = _parse_gpx_to_features(valid_gpx)
    assert len(feats) == 1
    assert feats[0]["properties"]["name"] == "Mist Trail"


def test_xml_modules_have_no_bare_et_fromstring():
    for rel in (
        "terrazim/zim/tracks_pack.py",
        "terrazim/fetch/pois_overture.py",
        "terrazim/fetch/region_dem.py",
    ):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "safe_xml_fromstring" in src, f"{rel} missing safe_xml_fromstring"
        assert "ET.fromstring(" not in src, f"{rel} still calls bare ET.fromstring("


# ---------------------------------------------------------------------------
# 3. Non-root Dockerfiles
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel_path",
    [
        "deploy/builder/Dockerfile.builder",
        "deploy/seeder-node/Dockerfile.slicer",
        "deploy/seeder-node/Dockerfile.openmapzim",
        "deploy/replica-node/Dockerfile.slicer",
        "deploy/replica-node/Dockerfile.openmapzim",
        "deploy/peer-node/Dockerfile.openmapzim",
    ],
)
def test_python_dockerfiles_run_as_non_root_nosignal(rel_path: str):
    content = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    assert re.search(r"^\s*USER\s+nosignal\b", content, re.MULTILINE), (
        f"{rel_path} must switch to non-root USER nosignal"
    )
    assert "useradd" in content or "adduser" in content, (
        f"{rel_path} must create the nosignal user"
    )


# ---------------------------------------------------------------------------
# 4. Android FileProvider Scoped Paths
# ---------------------------------------------------------------------------


def test_android_file_paths_do_not_expose_root():
    fp_xml = REPO_ROOT / "apps/mobile-companion/android/app/src/main/res/xml/file_paths.xml"
    root = ET.fromstring(fp_xml.read_text(encoding="utf-8"))
    paths = [child.attrib.get("path", "") for child in root]
    assert len(paths) >= 4
    for p in paths:
        assert p not in ("", ".", "./", "/"), f"Overly broad FileProvider path exposed: {p!r}"
        assert ".." not in p
