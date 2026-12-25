"""Deterministic virtual-radio BLE Mesh CoT simulation and framing validation suite.

Validates:
- Existing compact `<= 128 B` `TZB1` `LiveBeacon` binary framing in Rust
  (`rust/openmapzim-iroh/src/private_sync.rs`) and TypeScript
  (`apps/mobile-companion/src/private_sync_client.ts`).
- Cross-runtime Rust <-> TypeScript `TZB1` wire-format parity check (surfaces any real
  offset/encoding divergence honestly rather than masking it).
- MIL-STD-2525 CoT 2.0 XML `<event>` rendering (`terrazim/mission/tak_client.py`) and
  TypeScript CoT affiliation classification / parsing (`apps/mobile-companion/src/cot_snapshot.ts`).
- Deterministic 4-truck trail convoy (`Truck 1 -> Truck 2 -> Truck 3 -> Truck 4`) virtual
  BLE radio simulation with configurable range, packet loss, `TTL = 3` multi-hop relay,
  seen-packet deduplication, replay rejection, and AEAD convoy group-key anti-spoofing.
- Explicit backlog/hardware status audit confirming native `CoreBluetooth` / Android BLE
  advertising & scanning plugins are not yet implemented and are hardware-gated on iOS.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import hmac
import json
import math
from pathlib import Path
import random
import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET

import pytest

from terrazim.mesh.blake3 import blake3_digest
from terrazim.mission.tak_client import build_cot_beacon_xml

REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_CRATE_DIR = REPO_ROOT / "rust" / "openmapzim-iroh"
COMPANION_DIR = REPO_ROOT / "apps" / "mobile-companion"
ESBUILD_BIN = COMPANION_DIR / "node_modules" / ".bin" / "esbuild"
TS_PRIVATE_SYNC = COMPANION_DIR / "src" / "private_sync_client.ts"
TS_COT_SNAPSHOT = COMPANION_DIR / "src" / "cot_snapshot.ts"
IOS_INFO_PLIST = COMPANION_DIR / "ios" / "App" / "App" / "Info.plist"

TZB1_MAGIC = b"TZB1"
BEACON_MAX_BYTES = 128
BLE_DEFAULT_TTL = 3
BLE_CONVOY_RANGE_M = 80.0

# Status matrix documenting native plugin backlog vs simulated/built components.
BLE_CONVOY_COMPONENT_STATUS: dict[str, str] = {
    "tzb1_rust_framing": "BUILT (rust/openmapzim-iroh/src/private_sync.rs)",
    "tzb1_ts_framing": "BUILT (apps/mobile-companion/src/private_sync_client.ts)",
    "iroh_gossip_ip_transport": "BUILT (private_sync.rs isolated EndpointId, TLS 1.3)",
    "cot_xml_render_and_parse": "BUILT (tak_client.py + cot_snapshot.ts)",
    "native_ios_corebluetooth_plugin": "BACKLOG_UNIMPLEMENTED (hardware-gated on iOS; Simulator lacks BLE)",
    "native_android_ble_plugin": "BACKLOG_UNIMPLEMENTED (BluetoothLeAdvertiser / BluetoothLeScanner)",
    "native_aead_convoy_key_exchange": "BACKLOG_UNIMPLEMENTED (trailhead QR shared key + AEAD)",
}


# ---------------------------------------------------------------------------
# Reference Rust `TZB1` codec (mirrors rust/openmapzim-iroh/src/private_sync.rs:113-179)
# ---------------------------------------------------------------------------

def encode_rust_tzb1_beacon(
    sender_short_id: bytes,
    timestamp_ms: int,
    lat: float,
    lon: float,
    alt_m: float,
    speed_mps: float,
    heading_deg: float,
    battery_pct: int,
    callsign: str,
) -> bytes:
    assert len(sender_short_id) == 8
    cs = callsign.encode("utf-8")[:16]
    lat_e7 = round(lat * 1e7)
    lon_e7 = round(lon * 1e7)
    alt_dm = round(alt_m * 10.0)
    speed_cms = min(65535, round(max(0.0, speed_mps) * 100.0))
    heading_cdeg = min(65535, round((heading_deg % 360.0) * 100.0))
    buf = (
        TZB1_MAGIC
        + bytes([1])
        + sender_short_id
        + struct.pack("<qiiiHHBB", timestamp_ms, lat_e7, lon_e7, alt_dm, speed_cms, heading_cdeg, min(100, max(0, battery_pct)), len(cs))
        + cs
    )
    if len(buf) > BEACON_MAX_BYTES:
        raise ValueError(f"beacon exceeded max size {BEACON_MAX_BYTES}: {len(buf)}")
    return buf


def decode_rust_tzb1_beacon(raw: bytes) -> dict:
    if len(raw) < 39 or len(raw) > BEACON_MAX_BYTES:
        raise ValueError(f"invalid beacon frame length: {len(raw)}")
    if raw[:4] != TZB1_MAGIC:
        raise ValueError("invalid beacon magic")
    if raw[4] != 1:
        raise ValueError(f"unsupported beacon version {raw[4]}")
    sender_short_id = raw[5:13]
    timestamp_ms, lat_e7, lon_e7, alt_dm, speed_cms, heading_cdeg, battery_pct, cs_len = struct.unpack(
        "<qiiiHHBB", raw[13:39]
    )
    if len(raw) < 39 + cs_len:
        raise ValueError("truncated beacon callsign")
    callsign = raw[39 : 39 + cs_len].decode("utf-8")
    return {
        "sender_short_id": sender_short_id,
        "timestamp_ms": timestamp_ms,
        "lat": lat_e7 / 1e7,
        "lon": lon_e7 / 1e7,
        "alt_m": alt_dm / 10.0,
        "speed_mps": speed_cms / 100.0,
        "heading_deg": heading_cdeg / 100.0,
        "battery_pct": battery_pct,
        "callsign": callsign,
    }


def _run_node_ts(entry_ts: Path, runner_js: str) -> dict:
    """Bundle a real TypeScript module with esbuild and execute via Node."""
    if not ESBUILD_BIN.is_file() or shutil.which("node") is None:
        pytest.skip("node/esbuild not available for live TS execution")
    script = f"""
const esbuild = require("esbuild");
const vm = require("vm");
const built = esbuild.buildSync({{
  entryPoints: [{json.dumps(str(entry_ts))}],
  bundle: true,
  format: "cjs",
  platform: "neutral",
  write: false,
}});
const mod = {{ exports: {{}} }};
const fn = new Function("exports", "require", "module", built.outputFiles[0].text);
fn(mod.exports, require, mod);
const target = mod.exports;
{runner_js}
"""
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=COMPANION_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node TS execution failed:\n{proc.stderr}\n{proc.stdout}"
    return json.loads(proc.stdout.strip())


# ---------------------------------------------------------------------------
# Simulation-only AEAD envelope (HMAC-SHA256 CTR + Encrypt-then-MAC, immutable AAD)
# NOTE: Production native plugin should use ChaCha20-Poly1305 / AES-256-GCM.
# ---------------------------------------------------------------------------

def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hmac.new(key, nonce + counter.to_bytes(4, "little"), hashlib.sha256).digest())
        counter += 1
    return bytes(out[:length])


def seal_convoy_frame(group_key: bytes, packet_id: int, origin_id: bytes, ttl: int, plaintext: bytes) -> dict:
    """Wrap a `TZB1` plaintext frame in an authenticated encrypted relay envelope.

    `ttl` is mutable per hop, so only immutable fields (`packet_id`, `origin_id`, ciphertext)
    are covered by the authentication tag.
    """
    assert len(group_key) == 32
    assert len(origin_id) == 8
    nonce = hashlib.sha256(origin_id + packet_id.to_bytes(4, "little")).digest()[:12]
    ks = _keystream(group_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, ks))
    aad = b"NSMBLE1" + origin_id + packet_id.to_bytes(4, "little")
    tag = hmac.new(group_key, aad + nonce + ciphertext, hashlib.sha256).digest()[:16]
    return {
        "origin_id": origin_id,
        "packet_id": packet_id,
        "ttl": ttl,
        "nonce": nonce,
        "ciphertext": ciphertext,
        "tag": tag,
        "hop_count": 0,
    }


def open_convoy_frame(group_key: bytes, envelope: dict) -> bytes | None:
    """Verify AEAD tag and decrypt; return None for wrong key or tampered payload."""
    aad = b"NSMBLE1" + envelope["origin_id"] + envelope["packet_id"].to_bytes(4, "little")
    expected_tag = hmac.new(
        group_key,
        aad + envelope["nonce"] + envelope["ciphertext"],
        hashlib.sha256,
    ).digest()[:16]
    if not hmac.compare_digest(expected_tag, envelope["tag"]):
        return None
    ks = _keystream(group_key, envelope["nonce"], len(envelope["ciphertext"]))
    return bytes(a ^ b for a, b in zip(envelope["ciphertext"], ks))


def _distance_m(pos_a: tuple[float, float], pos_b: tuple[float, float]) -> float:
    """Great-circle distance in meters."""
    lat1, lon1 = pos_a
    lat2, lon2 = pos_b
    r = 6_371_000.0
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(d_lat / 2.0) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2.0) ** 2
    )
    return r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


@dataclass
class BleTruckNode:
    callsign: str
    sender_short_id: bytes
    pos: tuple[float, float]
    group_key: bytes
    alt_m: float = 1520.0
    speed_mps: float = 7.5
    heading_deg: float = 90.0
    battery_pct: int = 88
    seq: int = 0
    seen_packets: set[tuple[bytes, int]] = field(default_factory=set)
    received_beacons: dict[str, dict] = field(default_factory=dict)
    dropped_bad_auth: int = 0
    dropped_duplicate: int = 0
    dropped_ttl_zero: int = 0
    relayed_count: int = 0

    def create_beacon_envelope(self, timestamp_ms: int, ttl: int = BLE_DEFAULT_TTL) -> dict:
        self.seq += 1
        frame = encode_rust_tzb1_beacon(
            sender_short_id=self.sender_short_id,
            timestamp_ms=timestamp_ms,
            lat=self.pos[0],
            lon=self.pos[1],
            alt_m=self.alt_m,
            speed_mps=self.speed_mps,
            heading_deg=self.heading_deg,
            battery_pct=self.battery_pct,
            callsign=self.callsign,
        )
        assert len(frame) <= BEACON_MAX_BYTES
        env = seal_convoy_frame(self.group_key, self.seq, self.sender_short_id, ttl, frame)
        self.seen_packets.add((self.sender_short_id, self.seq))
        return env

    def receive_envelope(self, env: dict) -> dict | None:
        """Process an incoming BLE frame; returns forwarded copy if it should be relayed."""
        key = (env["origin_id"], env["packet_id"])
        if key in self.seen_packets:
            self.dropped_duplicate += 1
            return None

        plaintext = open_convoy_frame(self.group_key, env)
        if plaintext is None:
            self.dropped_bad_auth += 1
            return None

        try:
            beacon = decode_rust_tzb1_beacon(plaintext)
        except ValueError:
            self.dropped_bad_auth += 1
            return None

        self.seen_packets.add(key)
        self.received_beacons[beacon["callsign"]] = beacon

        if env["ttl"] <= 1:
            self.dropped_ttl_zero += 1
            return None

        self.relayed_count += 1
        forwarded = dict(env)
        forwarded["ttl"] = env["ttl"] - 1
        forwarded["hop_count"] = env["hop_count"] + 1
        return forwarded


class VirtualBleRadioMesh:
    """Deterministic multi-hop BLE radio medium with range & packet-loss modeling."""

    def __init__(self, nodes: list[BleTruckNode], radio_range_m: float = BLE_CONVOY_RANGE_M, loss_prob: float = 0.0, seed: int = 42) -> None:
        self.nodes = nodes
        self.radio_range_m = radio_range_m
        self.loss_prob = loss_prob
        self.rng = random.Random(seed)
        self.tx_attempts = 0
        self.tx_dropped_loss = 0

    def broadcast_flood(self, origin: BleTruckNode, envelope: dict) -> int:
        queue: list[tuple[BleTruckNode, dict]] = [(origin, envelope)]
        deliveries = 0
        while queue:
            sender, env = queue.pop(0)
            for peer in self.nodes:
                if peer is sender:
                    continue
                if _distance_m(sender.pos, peer.pos) > self.radio_range_m:
                    continue
                self.tx_attempts += 1
                if self.loss_prob > 0.0 and self.rng.random() < self.loss_prob:
                    self.tx_dropped_loss += 1
                    continue
                deliveries += 1
                forwarded = peer.receive_envelope(env)
                if forwarded is not None:
                    queue.append((peer, forwarded))
        return deliveries


# ---------------------------------------------------------------------------
# 1. Existing TZB1 framing (Rust + TS) and cross-runtime parity check
# ---------------------------------------------------------------------------

def test_rust_private_sync_beacon_unit_gate() -> None:
    """Executes real Rust `private_sync::tests::compact_beacon_under_128_bytes_and_deterministic_merge`."""
    proc = subprocess.run(
        ["cargo", "test", "--offline", "private_sync::tests::compact_beacon_under_128_bytes_and_deterministic_merge"],
        cwd=RUST_CRATE_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"cargo test failed:\n{proc.stdout}\n{proc.stderr}"
    assert "compact_beacon_under_128_bytes_and_deterministic_merge ... ok" in proc.stdout


def test_tzb1_rust_and_ts_encoders_stay_within_128_bytes() -> None:
    """Both Rust and TypeScript `TZB1` encoders emit `<= 128 B` frames with `TZB1` magic."""
    rust_frame = encode_rust_tzb1_beacon(
        sender_short_id=bytes.fromhex("0102030405060708"),
        timestamp_ms=1_765_900_000_000,
        lat=37.259,
        lon=-112.951,
        alt_m=1520.5,
        speed_mps=7.5,
        heading_deg=90.25,
        battery_pct=84,
        callsign="TRUCK-1",
    )
    assert rust_frame[:4] == TZB1_MAGIC
    assert len(rust_frame) <= BEACON_MAX_BYTES
    decoded = decode_rust_tzb1_beacon(rust_frame)
    assert decoded["callsign"] == "TRUCK-1"
    assert abs(decoded["lat"] - 37.259) < 1e-6
    assert abs(decoded["lon"] - (-112.951)) < 1e-6

    ts_res = _run_node_ts(
        TS_PRIVATE_SYNC,
        """
const frame = target.encodeCompactBeaconFrame("0102030405060708", {
  lat: 37.259,
  lon: -112.951,
  altM: 1520.5,
  speedMps: 7.5,
  headingDeg: 90.25,
  batteryPct: 84,
  callsign: "TRUCK-1",
});
console.log(JSON.stringify({ bytes: Array.from(frame), maxBytes: target.MAX_LIVE_BEACON_FRAME_BYTES }));
""",
    )
    ts_frame = bytes(ts_res["bytes"])
    assert ts_res["maxBytes"] == BEACON_MAX_BYTES
    assert ts_frame[:4] == TZB1_MAGIC
    assert len(ts_frame) <= BEACON_MAX_BYTES


def test_cross_runtime_tzb1_rust_ts_wire_parity() -> None:
    """REAL BUG CHECK: TS `encodeCompactBeaconFrame` MUST be decodable by Rust `LiveBeacon::decode`.

    Currently `private_sync_client.ts` omits the version byte (`raw[4]=1`) and `timestamp_ms`,
    and encodes `lat`/`lon` as `float64` instead of `i32` `1e7` fixed-point — so Rust rejects
    TS-encoded `TZB1` frames as incompatible! Reported honestly without silencing.
    """
    ts_res = _run_node_ts(
        TS_PRIVATE_SYNC,
        """
const frame = target.encodeCompactBeaconFrame("0102030405060708", {
  lat: 37.259,
  lon: -112.951,
  altM: 1520.5,
  speedMps: 7.5,
  headingDeg: 90.25,
  batteryPct: 84,
  callsign: "TRUCK-1",
});
console.log(JSON.stringify({ bytes: Array.from(frame) }));
""",
    )
    ts_frame = bytes(ts_res["bytes"])
    decoded = decode_rust_tzb1_beacon(ts_frame)
    assert decoded["callsign"] == "TRUCK-1"
    assert abs(decoded["lat"] - 37.259) < 1e-6


# ---------------------------------------------------------------------------
# 2. MIL-STD-2525 CoT XML rendering & TS classification validation
# ---------------------------------------------------------------------------

def test_mil_std_2525_cot_xml_render_and_ts_affiliation_classification() -> None:
    """Python CoT XML `<event>` rendering aligns with TS `cot_snapshot.ts` MIL-STD-2525 rules."""
    beacon = {
        "sender_short_id": [1, 2, 3, 4, 5, 6, 7, 8],
        "timestamp_ms": 1_765_900_000_000,
        "lat": 37.259,
        "lon": -112.951,
        "alt_m": 1520.5,
        "speed_mps": 7.5,
        "heading_deg": 90.2,
        "battery_pct": 88,
        "callsign": "TRUCK-1",
    }
    xml_text = build_cot_beacon_xml(beacon)
    ev = ET.fromstring(xml_text)
    assert ev.tag == "event"
    assert ev.attrib["version"] == "2.0"
    assert ev.attrib["type"] == "a-f-G-U-C"
    assert ev.find("./detail/contact").attrib["callsign"] == "TRUCK-1"
    assert ev.find("./detail/status").attrib["battery"] == "88"
    assert float(ev.find("./point").attrib["lat"]) == pytest.approx(37.259, abs=1e-6)

    ts_res = _run_node_ts(
        TS_COT_SNAPSHOT,
        """
console.log(JSON.stringify({
  friendly: target.classifyCotAffiliation("a-f-G-U-C"),
  hostile: target.classifyCotAffiliation("a-h-G"),
  neutral: target.classifyCotAffiliation("a-n-G"),
  unknown: target.classifyCotAffiliation("a-u-G"),
  waypoint: target.classifyCotAffiliation("b-m-p-w"),
}));
""",
    )
    assert ts_res["friendly"] == {"affiliation": "friendly", "color": "#38bdf8"}
    assert ts_res["hostile"]["affiliation"] == "hostile"
    assert ts_res["neutral"]["affiliation"] == "neutral"
    assert ts_res["unknown"]["affiliation"] == "unknown"
    assert ts_res["waypoint"]["affiliation"] == "waypoint"


# ---------------------------------------------------------------------------
# 3. 4-truck virtual BLE Mesh CoT convoy simulation
# ---------------------------------------------------------------------------

def _make_four_truck_convoy(group_key: bytes, spacing_m: float = 65.0) -> list[BleTruckNode]:
    """Place 4 trucks along an east-west trail separated by `spacing_m` meters."""
    base_lat, base_lon = 37.259, -112.951
    deg_lon_per_m = 1.0 / (111_320.0 * math.cos(math.radians(base_lat)))
    trucks = []
    for i in range(4):
        trucks.append(
            BleTruckNode(
                callsign=f"TRUCK-{i + 1}",
                sender_short_id=(i + 1).to_bytes(8, "big"),
                pos=(base_lat, base_lon + i * spacing_m * deg_lon_per_m),
                group_key=group_key,
                battery_pct=92 - i * 4,
            )
        )
    return trucks


def test_four_truck_convoy_ttl3_multihop_relay_dedup_and_cot_output() -> None:
    """Truck 1 -> Truck 2 -> Truck 3 -> Truck 4 relays across 3 hops with zero storms."""
    group_key = blake3_digest(b"trailhead-qr-convoy-key-2026")
    trucks = _make_four_truck_convoy(group_key, spacing_m=65.0)
    mesh = VirtualBleRadioMesh(trucks, radio_range_m=80.0, loss_prob=0.0, seed=7)

    # Confirm linear topology: Truck 1 cannot reach Truck 3 or Truck 4 directly.
    assert _distance_m(trucks[0].pos, trucks[1].pos) <= 80.0
    assert _distance_m(trucks[0].pos, trucks[2].pos) > 80.0
    assert _distance_m(trucks[0].pos, trucks[3].pos) > 80.0

    # Each truck broadcasts its position once with TTL = 3.
    ts = 1_765_900_010_000
    for truck in trucks:
        env = truck.create_beacon_envelope(ts, ttl=BLE_DEFAULT_TTL)
        mesh.broadcast_flood(truck, env)

    # Truck 4 MUST have received Truck 1's beacon after 3 hops, plus Trucks 2 and 3.
    assert set(trucks[3].received_beacons.keys()) == {"TRUCK-1", "TRUCK-2", "TRUCK-3"}
    assert set(trucks[0].received_beacons.keys()) == {"TRUCK-2", "TRUCK-3", "TRUCK-4"}
    assert trucks[3].relayed_count == 0 or trucks[3].dropped_ttl_zero >= 1
    assert all(t.dropped_bad_auth == 0 for t in trucks)
    assert all(t.dropped_duplicate >= 1 for t in trucks)

    # Convert every convoy beacon received by Truck 4 into valid MIL-STD-2525 CoT XML.
    for callsign, beacon in trucks[3].received_beacons.items():
        cot_xml = build_cot_beacon_xml(beacon)
        ev = ET.fromstring(cot_xml)
        assert ev.attrib["type"] == "a-f-G-U-C"
        assert ev.find("./detail/contact").attrib["callsign"] == callsign


def test_four_truck_convoy_ttl_exhaustion_blocks_insufficient_ttl() -> None:
    """With TTL = 2, Truck 1 reaches Trucks 2 & 3 but stops before Truck 4 (3 hops away)."""
    group_key = blake3_digest(b"trailhead-qr-convoy-key-ttl")
    trucks = _make_four_truck_convoy(group_key, spacing_m=65.0)
    mesh = VirtualBleRadioMesh(trucks, radio_range_m=80.0, loss_prob=0.0, seed=11)

    env = trucks[0].create_beacon_envelope(1_765_900_020_000, ttl=2)
    mesh.broadcast_flood(trucks[0], env)

    assert "TRUCK-1" in trucks[1].received_beacons
    assert "TRUCK-1" in trucks[2].received_beacons
    assert "TRUCK-1" not in trucks[3].received_beacons
    assert trucks[2].dropped_ttl_zero == 1


def test_four_truck_convoy_aead_rejects_wrong_key_tampering_and_replay() -> None:
    """Non-convoy wrong-key beacons, tampered frames, and replays are dropped immediately."""
    group_key = blake3_digest(b"convoy-alpha-key")
    wrong_key = blake3_digest(b"stranger-camp-key")
    trucks = _make_four_truck_convoy(group_key, spacing_m=65.0)
    mesh = VirtualBleRadioMesh(trucks, radio_range_m=80.0, loss_prob=0.0, seed=19)

    # 1. Spoofer using wrong convoy group key placed right next to Truck 1.
    spoofer = BleTruckNode("SPOOF-1", b"\xde\xad\xbe\xef\x00\x00\x00\x01", trucks[0].pos, wrong_key)
    spoof_env = spoofer.create_beacon_envelope(1_765_900_030_000, ttl=3)
    mesh.broadcast_flood(spoofer, spoof_env)
    assert all("SPOOF-1" not in t.received_beacons for t in trucks)
    assert trucks[0].dropped_bad_auth == 1

    # 2. Tampered ciphertext bit-flip on a legitimate Truck 1 frame.
    bad_auth_before = trucks[1].dropped_bad_auth
    assert bad_auth_before == 1  # Truck 2 is within 80 m of spoofer at Truck 1's position.
    good_env = trucks[0].create_beacon_envelope(1_765_900_031_000, ttl=3)
    tampered = dict(good_env)
    ct = bytearray(good_env["ciphertext"])
    ct[10] ^= 0x01
    tampered["ciphertext"] = bytes(ct)
    assert trucks[1].receive_envelope(tampered) is None
    assert trucks[1].dropped_bad_auth == bad_auth_before + 1
    assert "TRUCK-1" not in trucks[1].received_beacons

    # 3. Legitimate delivery succeeds, then replay of the exact same envelope is dropped.
    assert trucks[1].receive_envelope(good_env) is not None
    assert "TRUCK-1" in trucks[1].received_beacons
    dups_before = trucks[1].dropped_duplicate
    assert trucks[1].receive_envelope(good_env) is None
    assert trucks[1].dropped_duplicate == dups_before + 1


def test_four_truck_convoy_lossy_radio_converges_over_periodic_cadence() -> None:
    """Under 25% per-hop packet loss, periodic 20s convoy broadcasts converge all 4 trucks."""
    group_key = blake3_digest(b"convoy-lossy-key")
    trucks = _make_four_truck_convoy(group_key, spacing_m=65.0)
    mesh = VirtualBleRadioMesh(trucks, radio_range_m=80.0, loss_prob=0.25, seed=2026)

    for tick in range(10):
        ts = 1_765_900_000_000 + tick * 20_000
        for truck in trucks:
            env = truck.create_beacon_envelope(ts, ttl=BLE_DEFAULT_TTL)
            mesh.broadcast_flood(truck, env)

    assert mesh.tx_dropped_loss > 0, "Expected simulated packet drops at 25% loss rate"
    for truck in trucks:
        expected_peers = {t.callsign for t in trucks if t is not truck}
        assert set(truck.received_beacons.keys()) == expected_peers


# ---------------------------------------------------------------------------
# 4. Backlog & iOS hardware-gating audit
# ---------------------------------------------------------------------------

def test_native_ble_plugin_backlog_and_ios_hardware_gate_status() -> None:
    """Documents honestly that native CoreBluetooth / Android BLE plugins remain unimplemented."""
    plist_text = IOS_INFO_PLIST.read_text(encoding="utf-8")
    has_bg_ble = "bluetooth-central" in plist_text and "bluetooth-peripheral" in plist_text
    assert has_bg_ble is False, "If Info.plist now declares BLE background modes, update status matrix!"
    assert "BACKLOG_UNIMPLEMENTED" in BLE_CONVOY_COMPONENT_STATUS["native_ios_corebluetooth_plugin"]
    assert "BACKLOG_UNIMPLEMENTED" in BLE_CONVOY_COMPONENT_STATUS["native_android_ble_plugin"]


@pytest.mark.skip(
    reason=(
        "HARDWARE_REQUIRED — BLE Mesh CoT native CoreBluetooth / Android BLE plugin is unimplemented (backlog) "
        "and hardware-gated on iOS because iOS Simulator lacks Bluetooth radio hardware."
    )
)
def test_native_ble_corebluetooth_multi_device_convoy_smoke() -> None:
    """Hardware-gated smoke test placeholder for future native BLE convoy plugin."""
    assert False, "Requires physical iOS/Android devices with BLE hardware"
