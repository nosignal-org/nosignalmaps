"""Hardware-free end-to-end phone-to-phone NoSignalMesh / NoSignalDrop simulation suite.

Covers:
- Two-node and three-node `.zim` + `.zim.idx` transfers over real uncompressed openZIM 6.3
  archives with PACE Bullseye concentric ring slicing and arbitrary AOI polygon slicing.
- BLAKE3 root and 16 KiB BAO chunk-group verification, delta deduplication, persistent
  bitfield resume-after-disconnect, and strict zero-`.zip` P2P wire enforcement.
- Captive `/drop` HTTP `206 Partial Content` fallback, air-gapped HTML check,
  `personal_tracks*` hard-block isolation, and mobile share guardrails (`600s` idle,
  `<20%` unplugged, charging override).
- Mission QR URI encode/decode round-trips (`nosignalmaps://m?v=1&d=...`, legacy
  `terrazim://m?v=1&d=...`), `260 B` inline-to-manifest auto-pivot, `520 B` hard cap,
  and offline V1-V15 SVG rendering.
- Cross-runtime parity with Rust `lan_drop::tests` (real QUIC loopback 2-node + 3-node)
  and explicit separation of software-verified gates vs physical-hardware gates (`FMD-V14`).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import zlib

from libzim.writer import Compression, Creator, Hint, Item, StringProvider
import pytest

from terrazim.mesh.blake3 import blake3_digest, blake3_hex
from terrazim.mesh.mission_drop import (
    BAO_CHUNK_GROUP_BYTES,
    INLINE_QR_PIVOT_BYTES,
    MAX_QR_URI_BYTES,
    WifiHotspotSpec,
    build_mission_manifest,
    build_mission_qr_uri,
    decode_mission_qr_uri,
    evaluate_mobile_share_guardrails,
    filter_manifest_packs,
    format_wifi_qr_string,
    plan_virtual_range_pull,
    select_field_transport,
    select_qr_mode,
    validate_mission_manifest,
)
from terrazim.mesh.node import MeshNodeService
from terrazim.mesh.qr_svg import encode_qr_svg
from terrazim.zim.zim_index import build_zim_spatial_index

REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_CRATE_DIR = REPO_ROOT / "rust" / "openmapzim-iroh"

_EXTERNAL_URL_RE = re.compile(r"https?://[^\s\"'<>)]+", re.IGNORECASE)
_ALLOWED_XML_NS = {"http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink"}

# Explicit software-verified vs physical-hardware-gated matrix (FMD-V14).
SOFTWARE_VERIFIED_GATES: dict[str, str] = {
    "FMD-V01": "1-scan QR round-trip (nosignalmaps://m?v=1&d=...) + offline V1-V15 SVG render",
    "FMD-V02": "WifiHotspotSpec validation + WIFI:T:... stock-camera fallback formatter",
    "FMD-V03": "260 B inline-to-manifest auto-pivot + 520 B hard URI cap",
    "FMD-V04": "Legacy terrazim:// decode compatibility + re-encode upgrade",
    "FMD-V05": "MissionManifest v1 schema, expiry, <=4096 B, and layer opt-out filtering",
    "FMD-V06": "Captive /drop HTML air-gap + HTTP 206 Partial Content range fallback",
    "FMD-V07": "Virtual .zim.idx PACE Bullseye & polygon range slicing, dedup, zero .zip",
    "FMD-V08": "personal_tracks* hard-block isolation + path traversal rejection",
    "FMD-V09": "Two-node & three-node chunk striping, BLAKE3 verification, resume-after-disconnect",
    "FMD-V11": "Smart transport selection matrix (server, LAN, Android, iOS)",
    "FMD-V12": "Mobile share guardrails (600s idle auto-stop, <20% unplugged, charging override)",
    "FMD-V13": "Rust QUIC loopback parity (lan_drop::tests 2-node + 3-node rally swarm)",
}

HARDWARE_REQUIRED_GATES: dict[str, str] = {
    "FMD-V14-iOS-Hotspot": "NEHotspotConfigurationManager live Wi-Fi join confirmation sheet (iOS physical device)",
    "FMD-V14-Android-LOHS": "WifiManager.startLocalOnlyHotspot AP broadcast & WifiNetworkSpecifier bind (Android physical device)",
    "FMD-V14-AWDL-Multipeer": "Off-grid Apple MultipeerConnectivity / AWDL peer discovery & bulk transfer (2 physical iOS devices)",
    "FMD-V14-Field-RF": "Zero-cell trailhead latency/throughput & battery drain telemetry (physical field test)",
}


# ---------------------------------------------------------------------------
# Helpers: Real openZIM 6.3 + .zim.idx fixture & spatial geometry selectors
# ---------------------------------------------------------------------------

class _BytesItem(Item):
    def __init__(self, path: str, title: str, mimetype: str, data: bytes) -> None:
        super().__init__()
        self._path = path
        self._title = title
        self._mimetype = mimetype
        self._data = data

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {Hint.COMPRESS: 0}


def _lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 1 << z
    x = int((lon + 180.0) / 360.0 * n)
    lat_rad = math.radians(max(-85.05112878, min(85.05112878, lat)))
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def _tile_center_lonlat(z: int, x: int, y: int) -> tuple[float, float]:
    n = float(1 << z)
    lon = ((x + 0.5) / n) * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 0.5) / n))))
    return lon, lat


def _haversine_miles(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    earth_r_mi = 3958.7613
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(d_lat / 2.0) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2.0) ** 2
    )
    return earth_r_mi * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _point_in_polygon(lon: float, lat: float, ring: list[tuple[float, float]]) -> bool:
    """Standard ray-casting point-in-polygon check."""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        intersects = ((yi > lat) != (yj > lat)) and (
            lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def _build_real_zim_and_idx(tmp_path: Path, name: str = "zion_mission.zim") -> tuple[Path, Path, dict]:
    """Create a real uncompressed openZIM 6.3 archive with deterministic tiles + `.zim.idx`."""
    zim_path = tmp_path / name
    # Center around Zion Canyon (-112.95, 37.26) plus an outer ring and far-away outlier tiles.
    center_lon, center_lat = -112.95, 37.26
    x15, y15 = _lonlat_to_tile(center_lon, center_lat, 15)
    x12, y12 = _lonlat_to_tile(center_lon, center_lat, 12)
    x10, y10 = _lonlat_to_tile(center_lon, center_lat, 10)
    # Far outlier (~200+ miles away, near Salt Lake City)
    far_x15, far_y15 = _lonlat_to_tile(-111.89, 40.76, 15)
    # Second distinct AOI tile inside a diagonal polygon (~8 miles NE of center)
    poly_x15, poly_y15 = _lonlat_to_tile(-112.84, 37.33, 15)

    # Make payloads multi-KiB so tiles span distinct 16 KiB BAO chunk groups.
    def _tile_bytes(label: str, size: int = 20_000) -> bytes:
        seed = hashlib.sha256(label.encode("utf-8")).digest()
        repeats = (size // len(seed)) + 1
        return (seed * repeats)[:size]

    tile_specs = [
        ("terrain-rgb", 15, x15, y15, _tile_bytes("core-15-a")),
        ("terrain-rgb", 15, x15 + 1, y15, _tile_bytes("core-15-b")),
        ("terrain-rgb", 12, x12, y12, _tile_bytes("ring-12")),
        ("terrain-rgb", 10, x10, y10, _tile_bytes("outer-10")),
        ("terrain-rgb", 15, poly_x15, poly_y15, _tile_bytes("poly-ne-15")),
        ("terrain-rgb", 15, far_x15, far_y15, _tile_bytes("far-slc-15")),
    ]

    map_config = {
        "schema": "openmapzim.map-config.v1",
        "title": "Zion Field Drop Test",
        "region": "us-ut-zion",
        "bounds": [-113.2, 37.1, -111.8, 40.9],
        "layers": ["terrain-rgb"],
    }

    with Creator(str(zim_path)).config_compression(Compression.none).config_indexing(False, "eng") as creator:
        creator.set_mainpath("map-config.json")
        creator.add_metadata("Name", "terrazim_zion_sim")
        creator.add_metadata("Title", "Zion Field Drop Test")
        creator.add_metadata("Region", "us-ut-zion")
        creator.add_item(
            _BytesItem(
                "map-config.json",
                "Map Config",
                "application/json",
                json.dumps(map_config).encode("utf-8"),
            )
        )
        for tier, z, x, y, payload in tile_specs:
            creator.add_item(
                _BytesItem(
                    f"tiles/{tier}/{z}/{x}/{y}.png",
                    f"{tier} {z}/{x}/{y}",
                    "image/png",
                    payload,
                )
            )

    idx_path = Path(f"{zim_path}.idx")
    idx_data = build_zim_spatial_index(zim_path, idx_path)
    return zim_path, idx_path, idx_data


def _select_bullseye_tiles(idx: dict, lon: float, lat: float, rings: list[tuple[float, int, int]]) -> list[dict]:
    out = []
    for tier, coords in idx["tiers"].items():
        for key, (offset, length) in coords.items():
            z, x, y = (int(p) for p in key.split("/"))
            tlon, tlat = _tile_center_lonlat(z, x, y)
            dist_mi = _haversine_miles(lon, lat, tlon, tlat)
            if any(z_min <= z <= z_max and dist_mi <= rad_mi for rad_mi, z_min, z_max in rings):
                out.append({"tile": f"{tier}/{key}", "offset": offset, "length": length})
    return sorted(out, key=lambda item: item["offset"])


def _select_polygon_tiles(idx: dict, polygon: list[tuple[float, float]]) -> list[dict]:
    out = []
    for tier, coords in idx["tiers"].items():
        for key, (offset, length) in coords.items():
            z, x, y = (int(p) for p in key.split("/"))
            tlon, tlat = _tile_center_lonlat(z, x, y)
            if _point_in_polygon(tlon, tlat, polygon):
                out.append({"tile": f"{tier}/{key}", "offset": offset, "length": length})
    return sorted(out, key=lambda item: item["offset"])


# ---------------------------------------------------------------------------
# Simulated virtual phone peer with 16 KiB BAO chunk store & wire audit
# ---------------------------------------------------------------------------

@dataclass
class VirtualPhonePeer:
    name: str
    chunk_size: int = BAO_CHUNK_GROUP_BYTES
    blobs: dict[str, bytearray] = field(default_factory=dict)
    total_sizes: dict[str, int] = field(default_factory=dict)
    chunk_hashes: dict[str, dict[int, bytes]] = field(default_factory=dict)
    bitfields: dict[str, set[int]] = field(default_factory=dict)
    bytes_uploaded: int = 0
    chunks_uploaded: int = 0
    wire_frames: list[str] = field(default_factory=list)

    def seed_bytes(self, data: bytes) -> str:
        root = blake3_hex(data)
        self.blobs[root] = bytearray(data)
        self.total_sizes[root] = len(data)
        hashes: dict[int, bytes] = {}
        owned: set[int] = set()
        num_chunks = (len(data) + self.chunk_size - 1) // self.chunk_size
        for c_idx in range(num_chunks):
            s = c_idx * self.chunk_size
            e = min(len(data), s + self.chunk_size)
            hashes[c_idx] = blake3_digest(data[s:e])
            owned.add(c_idx)
        self.chunk_hashes[root] = hashes
        self.bitfields[root] = owned
        return root

    def init_partial(self, root: str, total_size: int, expected_chunk_hashes: dict[int, bytes]) -> None:
        if root not in self.blobs:
            self.blobs[root] = bytearray(total_size)
            self.total_sizes[root] = total_size
            self.chunk_hashes[root] = dict(expected_chunk_hashes)
            self.bitfields[root] = set()

    def serve_chunk(self, root: str, c_idx: int, filename: str) -> bytes:
        assert not filename.lower().endswith(".zip"), f"Forbidden .zip on P2P wire: {filename}"
        assert c_idx in self.bitfields.get(root, set()), f"{self.name} lacks chunk {c_idx}"
        s = c_idx * self.chunk_size
        e = min(self.total_sizes[root], s + self.chunk_size)
        chunk = bytes(self.blobs[root][s:e])
        self.bytes_uploaded += len(chunk)
        self.chunks_uploaded += 1
        self.wire_frames.append(f"bao:{filename}:{c_idx}:{len(chunk)}")
        return chunk

    def pull_chunk_from(self, peer: VirtualPhonePeer, root: str, c_idx: int, filename: str) -> bool:
        """Pull single 16 KiB chunk with delta dedup & BLAKE3 chunk verification."""
        if c_idx in self.bitfields.get(root, set()):
            return False  # Already owned locally (delta dedup)
        raw = peer.serve_chunk(root, c_idx, filename)
        expected = self.chunk_hashes[root][c_idx]
        if blake3_digest(raw) != expected:
            raise ValueError(f"BLAKE3 mismatch on chunk {c_idx} from {peer.name}")
        s = c_idx * self.chunk_size
        self.blobs[root][s : s + len(raw)] = raw
        self.bitfields[root].add(c_idx)
        return True

    def verify_complete(self, root: str) -> bool:
        total = self.total_sizes[root]
        expected_chunks = (total + self.chunk_size - 1) // self.chunk_size
        if len(self.bitfields[root]) != expected_chunks:
            return False
        return blake3_hex(bytes(self.blobs[root])) == root


def _find_disallowed_urls(text: str) -> list[str]:
    return [u for u in _EXTERNAL_URL_RE.findall(text) if u.rstrip("/").lower() not in _ALLOWED_XML_NS]


# ---------------------------------------------------------------------------
# 1. Two-node & three-node .zim + .zim.idx transfers
# ---------------------------------------------------------------------------

def test_two_node_pace_bullseye_and_polygon_range_slicing_zero_zip(tmp_path: Path) -> None:
    """Two-node phone drop pulls only PACE Bullseye & AOI polygon byte ranges with delta dedup."""
    zim_path, _idx_path, idx_data = _build_real_zim_and_idx(tmp_path)
    zim_bytes = zim_path.read_bytes()
    assert idx_data["tile_count"] == 6

    phone_a = VirtualPhonePeer("Phone-A-Origin")
    phone_b = VirtualPhonePeer("Phone-B-Receiver")
    root = phone_a.seed_bytes(zim_bytes)
    phone_b.init_partial(root, len(zim_bytes), phone_a.chunk_hashes[root])

    # PACE Bullseye centered at Zion Canyon (-112.95, 37.26):
    # Inner 2 mi z15-16, mid 10 mi z12-13, outer 30 mi z10-11 (excludes far SLC & NE z15 tiles).
    bullseye_tiles = _select_bullseye_tiles(
        idx_data,
        lon=-112.95,
        lat=37.26,
        rings=[(2.0, 15, 16), (10.0, 12, 13), (30.0, 10, 11)],
    )
    bullseye_names = {t["tile"] for t in bullseye_tiles}
    assert len(bullseye_tiles) == 4, f"Unexpected bullseye selection: {bullseye_names}"
    assert all("far" not in n for n in bullseye_names)

    # Plan coalesced 16 KiB range pull via production mission_drop planner.
    idx_entries_flat = []
    for tier, coords in idx_data["tiers"].items():
        for k, (off, length) in coords.items():
            idx_entries_flat.append(
                {
                    "tile": f"{tier}/{k}",
                    "offset": off,
                    "length": length,
                    "chunk_hash": blake3_hex(zim_bytes[off : off + length]),
                }
            )
    plan_bullseye = plan_virtual_range_pull(idx_entries_flat, [t["tile"] for t in bullseye_tiles])
    assert plan_bullseye["zip_created"] is False
    assert plan_bullseye["transfer_format"] == "bao_range_virtual"
    assert plan_bullseye["bytes_to_fetch"] < len(zim_bytes)
    assert plan_bullseye["bytes_saved"] > 0

    # Pull planned 16 KiB chunk groups from Phone A -> Phone B.
    pulled_chunks = 0
    for rng in plan_bullseye["missing_ranges"]:
        c_start = rng["start"] // BAO_CHUNK_GROUP_BYTES
        c_end = rng["end"] // BAO_CHUNK_GROUP_BYTES
        for c_idx in range(c_start, c_end):
            if phone_b.pull_chunk_from(phone_a, root, c_idx, zim_path.name):
                pulled_chunks += 1
    assert pulled_chunks == plan_bullseye["chunks_needed"]

    # Verify extracted bullseye tile bytes match the real openZIM archive verbatim.
    for t in bullseye_tiles:
        off, length = t["offset"], t["length"]
        assert bytes(phone_b.blobs[root][off : off + length]) == zim_bytes[off : off + length]

    # Now pull an arbitrary AOI polygon covering core + NE tile (~8 mi NE).
    polygon = [
        (-112.97, 37.24),
        (-112.80, 37.24),
        (-112.80, 37.36),
        (-112.97, 37.36),
        (-112.97, 37.24),
    ]
    poly_tiles = _select_polygon_tiles(idx_data, polygon)
    poly_names = {t["tile"] for t in poly_tiles}
    assert len(poly_tiles) >= 2
    assert any("15/" in n for n in poly_names)

    # Delta dedup: chunks already fetched during PACE Bullseye are skipped.
    uploads_before_poly = phone_a.bytes_uploaded
    skipped_dedup = 0
    fetched_new = 0
    for t in poly_tiles:
        c_start = t["offset"] // BAO_CHUNK_GROUP_BYTES
        c_end = (t["offset"] + t["length"] + BAO_CHUNK_GROUP_BYTES - 1) // BAO_CHUNK_GROUP_BYTES
        for c_idx in range(c_start, c_end):
            if phone_b.pull_chunk_from(phone_a, root, c_idx, zim_path.name):
                fetched_new += 1
            else:
                skipped_dedup += 1
    assert skipped_dedup > 0, "Expected delta dedup to skip already-owned bullseye chunks"
    assert fetched_new > 0, "Expected polygon pull to fetch NE tile chunks not in bullseye"
    assert phone_a.bytes_uploaded > uploads_before_poly

    # Verify zero .zip files created or transmitted on the wire.
    assert list(tmp_path.glob("*.zip")) == []
    assert all(".zip" not in frame.lower() for frame in phone_a.wire_frames)


def test_two_node_resume_after_disconnect_and_corrupt_chunk_rejection(tmp_path: Path) -> None:
    """Mid-transfer disconnect resumes from persisted bitfield; tampered chunk fails BLAKE3."""
    payload = bytes(((i * 31 + 17) % 251) for i in range(12 * BAO_CHUNK_GROUP_BYTES))
    phone_a = VirtualPhonePeer("Phone-A")
    phone_b = VirtualPhonePeer("Phone-B")
    root = phone_a.seed_bytes(payload)
    phone_b.init_partial(root, len(payload), phone_a.chunk_hashes[root])

    # Phase 1: transfer first 5 chunks, then simulate disconnect.
    for c_idx in range(5):
        assert phone_b.pull_chunk_from(phone_a, root, c_idx, "region_zion.zim") is True
    assert not phone_b.verify_complete(root)
    persisted_bitfield = set(phone_b.bitfields[root])
    assert persisted_bitfield == {0, 1, 2, 3, 4}

    # Tamper simulation: corrupt chunk 5 in transit -> MUST raise BLAKE3 mismatch.
    rogue = VirtualPhonePeer("Rogue-Peer")
    bad_payload = bytearray(payload)
    bad_payload[5 * BAO_CHUNK_GROUP_BYTES + 10] ^= 0xFF
    rogue_root = rogue.seed_bytes(bytes(bad_payload))
    with pytest.raises(ValueError, match="BLAKE3 mismatch"):
        raw = rogue.serve_chunk(rogue_root, 5, "region_zion.zim")
        if blake3_digest(raw) != phone_b.chunk_hashes[root][5]:
            raise ValueError("BLAKE3 mismatch")
    assert 5 not in phone_b.bitfields[root]

    # Phase 2: reconnect and resume across ALL indices 0..11; chunks 0..4 MUST be skipped.
    uploads_before_resume = phone_a.chunks_uploaded
    for c_idx in range(12):
        phone_b.pull_chunk_from(phone_a, root, c_idx, "region_zion.zim")
    assert phone_a.chunks_uploaded - uploads_before_resume == 7
    assert phone_b.verify_complete(root)
    assert bytes(phone_b.blobs[root]) == payload


def test_three_node_rally_swarm_striping_bounds_origin_egress_and_verifies_blake3(tmp_path: Path) -> None:
    """Three-node drop (Origin -> Phone B & Phone C) shares chunks P2P so origin uploads ~1.0x."""
    zim_path, _idx_path, _idx_data = _build_real_zim_and_idx(tmp_path, name="rally_pack.zim")
    data = zim_path.read_bytes()
    num_chunks = (len(data) + BAO_CHUNK_GROUP_BYTES - 1) // BAO_CHUNK_GROUP_BYTES
    assert num_chunks >= 4

    origin = VirtualPhonePeer("Phone-A-Origin")
    phone_b = VirtualPhonePeer("Phone-B-Receiver")
    phone_c = VirtualPhonePeer("Phone-C-Receiver")
    root = origin.seed_bytes(data)
    phone_b.init_partial(root, len(data), origin.chunk_hashes[root])
    phone_c.init_partial(root, len(data), origin.chunk_hashes[root])

    # Phase 1: disjoint round-robin stripe from origin (even chunks -> B, odd chunks -> C).
    for c_idx in range(num_chunks):
        target = phone_b if c_idx % 2 == 0 else phone_c
        target.pull_chunk_from(origin, root, c_idx, zim_path.name)
    assert origin.bytes_uploaded == len(data), "Phase 1 must upload archive exactly once"

    # Phase 2: peer-to-peer chunk exchange (B <-> C) with zero further origin uploads.
    for c_idx in range(num_chunks):
        if c_idx % 2 == 0:
            phone_c.pull_chunk_from(phone_b, root, c_idx, zim_path.name)
        else:
            phone_b.pull_chunk_from(phone_c, root, c_idx, zim_path.name)

    assert origin.bytes_uploaded == len(data)
    assert origin.bytes_uploaded < 2 * len(data)
    assert phone_b.bytes_uploaded > 0 and phone_c.bytes_uploaded > 0
    assert phone_b.verify_complete(root) and phone_c.verify_complete(root)
    assert all(".zip" not in f.lower() for f in origin.wire_frames + phone_b.wire_frames + phone_c.wire_frames)


# ---------------------------------------------------------------------------
# 2. Captive /drop HTTP 206 fallback, personal_tracks* block, & guardrails
# ---------------------------------------------------------------------------

def test_captive_drop_http_206_resume_isolation_and_airgap(tmp_path: Path) -> None:
    """Captive /drop returns air-gapped HTML, HTTP 206 range slices, and 403 on personal_tracks*."""
    downloads = tmp_path / "downloads"
    state = tmp_path / "state"
    downloads.mkdir()
    state.mkdir()

    zim_path, _idx_path, _idx_data = _build_real_zim_and_idx(downloads, name="region_zion.zim")
    pack_bytes = zim_path.read_bytes()
    (downloads / "personal_tracks.zim").write_bytes(b"PRIVATE_USER_TRACKS")
    (downloads / "PERSONAL_TRACKS_ARCHIVE.zim").write_bytes(b"PRIVATE_USER_TRACKS_2")
    (downloads / "unlisted_secret.zim").write_bytes(b"UNLISTED_PACK")

    svc = MeshNodeService(
        downloads_dir=downloads,
        state_dir=state,
        auth_enabled=False,
    )
    try:
        manifest = build_mission_manifest(
            mission_name="Zion Phone Drop",
            created_at="2026-12-19T12:00:00Z",
            expires_at="2099-12-31T23:59:59Z",
            aoi={"mode": "full_pack", "bounds": [-113.2, 37.1, -112.8, 37.4]},
            packs=[
                {
                    "filename": "region_zion.zim",
                    "layer": "terrain",
                    "format": "zim",
                    "blake3_root": blake3_hex(pack_bytes),
                    "size_bytes": len(pack_bytes),
                    "required": True,
                }
            ],
            fallback_http_url="http://192.168.49.1:8094/drop",
        )
        r_pub = svc.dispatch_request(
            "POST",
            "/api/mesh/manifests",
            body_bytes=json.dumps(manifest).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert r_pub.status == 201, r_pub.body
        root = json.loads(r_pub.body)["manifest_root"]

        # Air-gapped captive /drop HTML page has zero external URLs.
        r_html = svc.dispatch_request("GET", f"/drop/{root}")
        assert r_html.status == 200
        assert _find_disallowed_urls(r_html.body.decode("utf-8")) == []

        # Reconstruct full .zim over chunked HTTP 206 Partial Content requests (simulating resume fallback).
        rebuilt = bytearray()
        cursor = 0
        chunk_len = 16_384
        while cursor < len(pack_bytes):
            end = min(len(pack_bytes) - 1, cursor + chunk_len - 1)
            r_part = svc.dispatch_request(
                "GET",
                f"/drop/file/{root}/region_zion.zim",
                headers={"Range": f"bytes={cursor}-{end}"},
            )
            assert r_part.status == 206
            assert r_part.headers.get("Content-Range") == f"bytes {cursor}-{end}/{len(pack_bytes)}"
            assert r_part.headers.get("Accept-Ranges") == "bytes"
            rebuilt.extend(r_part.body)
            cursor = end + 1
        assert blake3_hex(bytes(rebuilt)) == blake3_hex(pack_bytes)

        # Hard-block isolation for personal_tracks*, uppercase variants, traversal, and unlisted files.
        for forbidden in [
            "personal_tracks.zim",
            "PERSONAL_TRACKS_ARCHIVE.zim",
            "unlisted_secret.zim",
            "../region_zion.zim",
        ]:
            r_forb = svc.dispatch_request("GET", f"/drop/file/{root}/{forbidden}")
            assert r_forb.status in (400, 403, 404), f"Expected block for {forbidden}, got {r_forb.status}"
            assert r_forb.status != 200

        # Manifest validation itself hard-rejects personal_tracks* and traversal.
        for bad_name in ["personal_tracks.zim", "PERSONAL_TRACKS_2026.zim", "../x.zim"]:
            bad = json.loads(json.dumps(manifest))
            bad["packs"][0]["filename"] = bad_name
            with pytest.raises(ValueError, match="Forbidden pack filename"):
                validate_mission_manifest(bad)

        # Layer opt-out preserves required packs and drops optional unchecked packs.
        multi = json.loads(json.dumps(manifest))
        multi["packs"].append(
            {
                "filename": "zion_imagery.zim",
                "layer": "imagery",
                "format": "zim",
                "blake3_root": "2" * 64,
                "size_bytes": 512,
                "required": False,
            }
        )
        assert [p["filename"] for p in filter_manifest_packs(multi, ["terrain"])] == ["region_zion.zim"]
    finally:
        svc.close()


def test_mobile_share_guardrails_and_platform_transport_matrix() -> None:
    """Enforces 600s idle auto-stop, <20% battery cutoff, charging override, and iOS/Android matrix."""
    assert evaluate_mobile_share_guardrails(599, 20, charging=False)["allow_seeding"] is True
    assert evaluate_mobile_share_guardrails(600, 100, charging=True)["allow_seeding"] is False
    assert "idle_timeout_600s" in evaluate_mobile_share_guardrails(600, 80, charging=False)["reasons"]
    assert evaluate_mobile_share_guardrails(10, 19, charging=False)["allow_seeding"] is False
    assert "low_battery_under_20pct" in evaluate_mobile_share_guardrails(10, 19, charging=False)["reasons"]

    charging_low = evaluate_mobile_share_guardrails(10, 15, charging=True)
    assert charging_low["allow_seeding"] is True
    assert "low_battery_charging" in charging_low["warnings"]

    ios_offgrid = select_field_transport("ios", on_shared_lan=False, has_cell_signal=False)
    assert ios_offgrid["hotspot_api"] == "NEHotspotConfigurationManager"
    assert ios_offgrid["peer_fallback"] == "MultipeerConnectivity"
    assert ios_offgrid["personal_hotspot_available"] is False

    ios_lan = select_field_transport("ios", on_shared_lan=True, has_cell_signal=False)
    assert ios_lan["transport"] == "lan_direct"
    assert ios_lan["embed_wifi_tuple"] is False

    android_offgrid = select_field_transport("android", on_shared_lan=False, has_cell_signal=False)
    assert android_offgrid["hotspot_api"] == "WifiManager.startLocalOnlyHotspot"
    assert android_offgrid["fallback_http_path"] == "/drop"


# ---------------------------------------------------------------------------
# 3. QR URI encode/decode, legacy compat, 260 B pivot, and 520 B hard cap
# ---------------------------------------------------------------------------

def test_qr_uri_roundtrip_legacy_compat_pivot_and_hard_cap() -> None:
    """Validates nosignalmaps:// & legacy terrazim:// QR URIs, 260 B pivot, 520 B cap, and SVG."""
    manifest_root = "b" * 64
    wifi = WifiHotspotSpec(ssid="NSM-DROP", password="trailpassword1", security="WPA2")
    assert format_wifi_qr_string("NSM-DROP", "trailpassword1", "WPA2") == "WIFI:T:WPA;S:NSM-DROP;P:trailpassword1;;"

    uri = build_mission_qr_uri(
        f"iroh://0123456789ab@192.168.49.1:8093/{'c' * 64}",
        m=manifest_root,
        n="Zion-Drop",
        b=[-113.1, 37.1, -112.8, 37.4],
        p=[[0, 37.26, -112.95, 7]],
        l=["terrain", "trails"],
        z=15,
        w=wifi,
        s="http://192.168.49.1:8094/drop",
        t="9042",
    )
    assert uri.startswith("nosignalmaps://m?v=1&d=")
    assert len(uri.encode("utf-8")) <= MAX_QR_URI_BYTES
    decoded = decode_mission_qr_uri(uri)
    assert decoded["m"] == manifest_root
    assert decoded["w"] == ["NSM-DROP", "trailpassword1", "WPA2"]
    ver, svg = encode_qr_svg(uri)
    assert 1 <= ver <= 15
    assert svg.startswith("<svg ") and "</svg>" in svg

    # Legacy terrazim:// decode compatibility + re-encode upgrade.
    legacy_payload = {"iroh": f"iroh://aabbccddeeff@127.0.0.1:8093/{'d' * 64}", "n": "Old-Drop", "l": ["trails"], "z": 14}
    b64 = base64.urlsafe_b64encode(zlib.compress(json.dumps(legacy_payload, separators=(",", ":")).encode(), 9)).decode().rstrip("=")
    legacy_uri = f"terrazim://m?v=1&d={b64}"
    legacy_dec = decode_mission_qr_uri(legacy_uri)
    assert legacy_dec["n"] == "Old-Drop"
    assert build_mission_qr_uri(legacy_dec["iroh"], n=legacy_dec["n"]).startswith("nosignalmaps://m?v=1&d=")

    # 260 B inline-to-manifest auto-pivot.
    tiny = {"iroh": "iroh://0123456789ab@192.168.1.2:8093/deadbeef", "n": "Small", "l": ["trails"], "z": 15}
    assert select_qr_mode(inline_payload=tiny, packs=[{"filename": "one.zim"}])["mode"] == "inline"
    assert select_qr_mode(inline_payload=tiny, packs=[{"filename": "one.zim"}, {"filename": "two.zim"}])["mode"] == "manifest"
    large = dict(tiny, g="".join(hashlib.sha256(f"poly-{i}".encode()).hexdigest() for i in range(6)))
    res_large = select_qr_mode(inline_payload=large, packs=[{"filename": "one.zim"}])
    assert res_large["inline_bytes"] > INLINE_QR_PIVOT_BYTES
    assert res_large["mode"] == "manifest"

    # 520 B hard cap enforced.
    incompressible = "".join(hashlib.sha256(str(i).encode()).hexdigest() for i in range(24))
    with pytest.raises(ValueError, match="hard budget"):
        build_mission_qr_uri("iroh://0123456789ab@192.168.1.2:8093/" + "f" * 64, g=incompressible, enforce_budget=True)


# ---------------------------------------------------------------------------
# 4. Cross-runtime Rust QUIC loopback 2-node & 3-node test gate
# ---------------------------------------------------------------------------

def test_rust_quic_loopback_two_and_three_node_lan_drop_parity() -> None:
    """Executes real Rust `lan_drop::tests` (QUIC loopback 2-node + 3-node rally swarm)."""
    proc = subprocess.run(
        ["cargo", "test", "--offline", "lan_drop::tests"],
        cwd=RUST_CRATE_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"cargo test lan_drop::tests failed:\n{proc.stdout}\n{proc.stderr}"
    assert "lan_drop_loopback_zim_idx_and_bullseye_pull ... ok" in proc.stdout
    assert "lan_rally_swarm_three_peers_converge_and_bound_origin_egress ... ok" in proc.stdout


# ---------------------------------------------------------------------------
# 5. Explicit software-vs-hardware verification matrix markers
# ---------------------------------------------------------------------------

def test_software_vs_hardware_matrix_is_explicitly_documented() -> None:
    """Confirms every gate is classified as software-verified or physical-hardware-gated."""
    assert len(SOFTWARE_VERIFIED_GATES) >= 12
    assert len(HARDWARE_REQUIRED_GATES) == 4
    assert set(SOFTWARE_VERIFIED_GATES).isdisjoint(HARDWARE_REQUIRED_GATES)


@pytest.mark.skip(
    reason=(
        "HARDWARE_REQUIRED — FMD-V14 physical hardware required: NEHotspotConfigurationManager live Wi-Fi join, "
        "Android LocalOnlyHotspot AP broadcast, and off-grid Apple AWDL/MultipeerConnectivity "
        "cannot execute in software-only CI or iOS Simulator."
    )
)
def test_fmd_v14_physical_hotspot_and_awdl_radio_smoke() -> None:
    """Placeholder gate explicitly documenting FMD-V14 hardware-only radio verification."""
    assert False, "Requires two physical devices off-grid"
