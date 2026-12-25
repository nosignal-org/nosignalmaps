"""Black-box unit and policy tests for terrazim.mesh (BLAKE3, policy, quotas, schedules, LEDBAT, bwprobe, inventory)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import threading
import time

from libzim.writer import Compression, Creator, Hint, Item, StringProvider
import pytest

from terrazim.mesh import (
    BWPROBE_HARD_MAX_BYTES,
    BWPROBE_HARD_MAX_DURATION_S,
    CHUNK_SIZE_BYTES,
    Blake3Hasher,
    MeshNodeService,
    PolicyEngine,
    PolicyValidationError,
    PureBlake3Hasher,
    TokenBucket,
    blake3_digest,
    blake3_file,
    blake3_hex,
    chunk_count_for_size,
    hash_file_blake3_and_sha256,
    is_lan_ip,
    is_request_lan_exempt,
    parse_strict_json,
    resolve_effective_ip,
    verify_chunk_range,
    verify_file_blake3,
)
from terrazim.mesh.blake3 import _ChunkState, _IV


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _BytesItem(Item):
    def __init__(self, path: str, mimetype: str, data: bytes) -> None:
        super().__init__()
        self._path = path
        self._mime = mimetype
        self._data = data

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._path

    def get_mimetype(self) -> str:
        return self._mime

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 0}


def _create_synthetic_zim_and_idx(
    downloads_dir: Path,
    *,
    filename: str = "terrazim_us-ca-synthetic.zim",
    payload_size: int = 8192,
) -> tuple[Path, Path]:
    downloads_dir.mkdir(parents=True, exist_ok=True)
    zim_path = downloads_dir / filename
    map_cfg = {
        "region": "us-ca-synthetic",
        "title": "Synthetic Yosemite Test Region",
        "bounds": [-119.7, 37.6, -119.4, 37.9],
    }
    blob_payload = bytes((i * 37) % 251 for i in range(payload_size))

    with Creator(zim_path).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "terrazim_us_ca_synthetic")
        creator.add_metadata("Title", "Synthetic Yosemite Test Region")
        creator.add_item(_BytesItem("index.html", "text/html", b"<html><body>synthetic</body></html>"))
        creator.add_item(
            _BytesItem("map-config.json", "application/json", json.dumps(map_cfg).encode("utf-8"))
        )
        creator.add_item(_BytesItem("tiles/0/0/0.bin", "application/octet-stream", blob_payload))

    idx_path = Path(f"{zim_path}.idx")
    idx_path.write_text(
        json.dumps(
            {
                "region": "us-ca-synthetic",
                "title": "Synthetic Yosemite Test Region",
                "tile_count": 42,
                "bounds": [-119.7, 37.6, -119.4, 37.9],
            }
        ),
        encoding="utf-8",
    )
    return zim_path, idx_path


def _json_body(resp_body: bytes) -> dict:
    return json.loads(resp_body.decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. Official BLAKE3 test vectors, streaming parity, 1 KiB chunks, corruption
# ---------------------------------------------------------------------------


# Official BLAKE3 test_vectors.json inputs use byte pattern (i % 251)
_OFFICIAL_BLAKE3_VECTORS: list[tuple[bytes, str]] = [
    (
        b"",
        "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262",
    ),
    (
        b"abc",
        "6437b3ac38465133ffb63b75273a8db548c558465d79db03fd359c6cd5bd9d85",
    ),
    (
        bytes(i % 251 for i in range(1024)),
        "42214739f095a406f3fc83deb889744ac00df831c10daa55189b5d121c855af7",
    ),
    (
        bytes(i % 251 for i in range(1025)),
        "d00278ae47eb27b34faecf67b4fe263f82d5412916c1ffd97c8cb7fb814b8444",
    ),
    (
        bytes(i % 251 for i in range(2049)),
        "5f4d72f40d7a5f82b15ca2b2e44b1de3c2ef86c426c95c1af0b6879522563030",
    ),
]


@pytest.mark.parametrize(("payload", "expected_hex"), _OFFICIAL_BLAKE3_VECTORS)
def test_official_blake3_vectors_oneshot_and_streaming(payload: bytes, expected_hex: str) -> None:
    digest = blake3_digest(payload)
    assert len(digest) == 32
    assert digest.hex() == expected_hex
    assert blake3_hex(payload) == expected_hex

    # Streaming parity across irregular slice sizes
    for step in (1, 13, 64, 65, 511, 1024):
        pure = PureBlake3Hasher()
        wrapper = Blake3Hasher()
        for off in range(0, len(payload), step):
            chunk = payload[off : off + step]
            pure.update(chunk)
            wrapper.update(chunk)
        assert pure.hexdigest() == expected_hex
        assert wrapper.hexdigest() == expected_hex


def test_blake3_chunk_counts_file_hashing_range_and_corruption(tmp_path: Path) -> None:
    assert chunk_count_for_size(0) == 0
    assert chunk_count_for_size(1) == 1
    assert chunk_count_for_size(1024) == 1
    assert chunk_count_for_size(1025) == 2
    assert chunk_count_for_size(2048) == 2
    assert chunk_count_for_size(2049) == 3

    with pytest.raises(ValueError):
        chunk_count_for_size(-1)
    with pytest.raises(ValueError):
        chunk_count_for_size(10, chunk_size=0)

    payload = bytes(i % 251 for i in range(2049))
    fpath = tmp_path / "sample.bin"
    fpath.write_bytes(payload)

    root_hex, count = blake3_file(fpath)
    assert root_hex == _OFFICIAL_BLAKE3_VECTORS[-1][1]
    assert count == 3

    combined = hash_file_blake3_and_sha256(fpath)
    assert combined["blake3_root"] == root_hex
    assert combined["sha256"] == hashlib.sha256(payload).hexdigest()
    assert combined["size_bytes"] == 2049
    assert combined["chunk_size_bytes"] == CHUNK_SIZE_BYTES == 1024
    assert combined["chunk_count"] == 3

    ok_res = verify_file_blake3(fpath, root_hex)
    assert ok_res["verified"] is True
    assert ok_res["chunk_count"] == 3
    assert ok_res["verified_chunks"] == 3
    assert ok_res["size_bytes"] == 2049

    # Single-chunk root verification via verify_chunk_range
    single_chunk = payload[:1024]
    assert verify_chunk_range(
        single_chunk,
        0,
        _OFFICIAL_BLAKE3_VECTORS[2][1],
        is_root=True,
    ) is True
    assert verify_chunk_range(
        single_chunk,
        1,
        _OFFICIAL_BLAKE3_VECTORS[2][1],
        is_root=True,
    ) is False

    # Multi-chunk leaf CV verification for chunk index 1 and 2
    for idx in (0, 1, 2):
        chunk_slice = payload[idx * 1024 : (idx + 1) * 1024]
        cs = _ChunkState(_IV, idx, 0)
        cs.update(memoryview(chunk_slice))
        cv_words = cs.output().chaining_value()
        cv_hex = b"".join(w.to_bytes(4, "little") for w in cv_words).hex()
        assert verify_chunk_range(chunk_slice, idx, cv_hex, is_root=False) is True
        assert verify_chunk_range(chunk_slice, idx + 1, cv_hex, is_root=False) is False

    with pytest.raises(ValueError):
        verify_chunk_range(b"x", -1, "00" * 32)
    with pytest.raises(ValueError):
        verify_chunk_range(b"x" * 1025, 0, "00" * 32)

    # Corrupt 1 byte on disk and assert verification fails
    corrupted = bytearray(payload)
    corrupted[1500] ^= 0x01
    fpath.write_bytes(bytes(corrupted))
    bad_res = verify_file_blake3(fpath, root_hex)
    assert bad_res["verified"] is False
    assert bad_res["verified_chunks"] == 0
    assert bad_res["computed_blake3_root"] != root_hex


# ---------------------------------------------------------------------------
# 2. Token-bucket rate limits, strict JSON, IP & LAN/mDNS exemption
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_json",
    [
        b'{"global_upload_kib_s": NaN}',
        b'{"global_upload_kib_s": Infinity}',
        b'{"global_upload_kib_s": -Infinity}',
    ],
)
def test_strict_json_rejects_non_finite_constants(raw_json: bytes, tmp_path: Path) -> None:
    with pytest.raises(PolicyValidationError) as exc_info:
        parse_strict_json(raw_json)
    assert exc_info.value.status == 422

    svc = MeshNodeService(state_dir=tmp_path / "state")
    try:
        resp = svc.dispatch_request("PUT", "/api/mesh/config/rate-limits", body_bytes=raw_json)
        assert resp.status == 422
    finally:
        svc.close()


@pytest.mark.parametrize(
    "payload",
    [
        {"global_upload_kib_s": True},
        {"global_download_kib_s": False},
        {"target_rtt_ms": True},
        {"global_upload_kib_s": 500, "per_peer_upload_kib_s": 501},
        {"global_download_kib_s": 1000, "per_peer_download_kib_s": 1200},
        {"target_rtt_ms": 9.9},
        {"target_rtt_ms": 5000.1},
        {"backoff_factor": 0.0},
        {"backoff_factor": 1.0},
        {"global_upload_kib_s": -1},
        {"unknown_field": 123},
        {},
    ],
)
def test_rate_limits_validation_rejects_invalid_and_cross_field_422(
    payload: dict, tmp_path: Path
) -> None:
    svc = MeshNodeService(state_dir=tmp_path / "state")
    try:
        resp = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/rate-limits",
            body_bytes=json.dumps(payload).encode("utf-8"),
        )
        assert resp.status == 422
    finally:
        svc.close()


def test_rate_limits_allow_unlimited_global_with_per_peer_cap(tmp_path: Path) -> None:
    svc = MeshNodeService(state_dir=tmp_path / "state")
    try:
        resp = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/rate-limits",
            body_bytes=json.dumps(
                {"global_upload_kib_s": 0, "per_peer_upload_kib_s": 512}
            ).encode("utf-8"),
        )
        assert resp.status == 200
        data = _json_body(resp.body)
        assert data["rate_limits"]["global_upload_kib_s"] == 0.0
        assert data["rate_limits"]["per_peer_upload_kib_s"] == 512.0
    finally:
        svc.close()


def test_token_bucket_deterministic_refill_and_throttling() -> None:
    bucket = TokenBucket(rate_bytes_per_sec=1000.0, capacity_bytes=2000.0)
    t0 = 1000.0
    bucket._last_refill = t0
    assert bucket.consume(2000, now_monotonic=t0) == 0.0
    wait_s = bucket.consume(500, now_monotonic=t0)
    assert wait_s == pytest.approx(0.5, abs=1e-6)
    # After 2.5 seconds at 1000 B/s, deficit (-500) + 2500 = 2000 capacity
    assert bucket.consume(1000, now_monotonic=t0 + 2.5) == 0.0


def test_lan_ip_classification_rfc1918_and_rfc5737_test_nets() -> None:
    # LAN / loopback / link-local / ULA -> True
    for ip in (
        "127.0.0.1",
        "10.0.0.5",
        "172.16.0.1",
        "172.31.255.254",
        "192.168.1.42",
        "169.254.10.2",
        "::1",
        "fd12:3456:789a::1",
        "fe80::1",
    ):
        assert is_lan_ip(ip) is True, ip

    # RFC 5737 TEST-NET-1/2/3 & public IPs -> False
    for ip in (
        "192.0.2.1",
        "198.51.100.42",
        "203.0.113.99",
        "8.8.8.8",
        "1.1.1.1",
        "172.32.0.1",
        "not-an-ip",
        None,
    ):
        assert is_lan_ip(ip) is False, ip


def test_reverse_proxy_x_real_ip_prevents_wan_lan_mdns_spoofing(tmp_path: Path) -> None:
    # Behind nginx/Docker bridge (172.18.0.2), X-Real-IP carries real WAN IP
    wan_behind_proxy = {"X-Real-IP": "198.51.100.25", "X-TerraZIM-Transport": "lan_mdns"}
    assert resolve_effective_ip("172.18.0.2", wan_behind_proxy) == "198.51.100.25"
    assert is_request_lan_exempt("172.18.0.2", wan_behind_proxy, True) is False

    # X-Forwarded-For fallback when X-Real-IP absent
    assert (
        is_request_lan_exempt(
            "127.0.0.1",
            {"X-Forwarded-For": "203.0.113.7, 172.18.0.2", "X-TerraZIM-Transport": "lan_mdns"},
            True,
        )
        is False
    )

    # Untrusted WAN client spoofing X-Real-IP cannot claim LAN IP
    spoofed_headers = {"X-Real-IP": "192.168.1.50", "X-TerraZIM-Transport": "lan_mdns"}
    assert resolve_effective_ip("203.0.113.5", spoofed_headers) == "203.0.113.5"
    assert is_request_lan_exempt("203.0.113.5", spoofed_headers, True) is False

    # Trusted proxy forwarding genuine LAN peer
    lan_behind_proxy = {"X-Real-IP": "10.0.0.12", "X-TerraZIM-Transport": "lan_mdns"}
    assert is_request_lan_exempt("172.18.0.2", lan_behind_proxy, True) is True
    assert is_request_lan_exempt("172.18.0.2", lan_behind_proxy, False) is False

    # End-to-end /range request checking X-TerraZIM-Exempt-Lan & WAN vs LAN counters
    dl_dir = tmp_path / "downloads"
    _create_synthetic_zim_and_idx(dl_dir, payload_size=8192)
    svc = MeshNodeService(downloads_dir=dl_dir, state_dir=tmp_path / "state")
    try:
        inv = svc.get_inventory()
        root = inv["archives"][0]["blake3_root"]

        # Spoofed lan_mdns from WAN behind nginx proxy -> NOT exempt
        r_wan = svc.dispatch_request(
            "GET",
            f"/api/mesh/blobs/{root}/range?offset=0&length=1024",
            client_ip="172.18.0.2",
            headers={"X-Real-IP": "192.0.2.55", "X-TerraZIM-Transport": "lan_mdns"},
        )
        assert r_wan.status == 206
        assert r_wan.headers["X-TerraZIM-Exempt-Lan"] == "false"

        # Real LAN client -> exempt
        r_lan = svc.dispatch_request(
            "GET",
            f"/api/mesh/blobs/{root}/range?offset=0&length=2048",
            client_ip="172.18.0.2",
            headers={"X-Real-IP": "192.168.1.99", "X-TerraZIM-Transport": "lan_mdns"},
        )
        assert r_lan.status == 206
        assert r_lan.headers["X-TerraZIM-Exempt-Lan"] == "true"

        stats = svc.get_stats()
        assert stats["data_shared"]["wan_upload_bytes"] == 1024
        assert stats["data_shared"]["lan_upload_bytes"] == 2048
        assert stats["data_shared"]["wan_exempt_lan_bytes"] == 2048
        assert stats["quota_usage"]["daily_upload_bytes"] == 1024
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 3. Rolling daily & monthly WAN quotas + 429 QUOTA_EXHAUSTED
# ---------------------------------------------------------------------------


def test_quotas_cross_field_422_and_rollover_and_429_exhaustion(tmp_path: Path) -> None:
    dl_dir = tmp_path / "downloads"
    _create_synthetic_zim_and_idx(dl_dir, payload_size=8192)
    svc = MeshNodeService(downloads_dir=dl_dir, state_dir=tmp_path / "state")
    try:
        # Cross-field 422: monthly * 1024 < daily
        bad_up = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/quotas",
            body_bytes=json.dumps(
                {"daily_upload_limit_mib": 2048, "monthly_upload_limit_gib": 1}
            ).encode("utf-8"),
        )
        assert bad_up.status == 422

        bad_down = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/quotas",
            body_bytes=json.dumps(
                {"daily_download_limit_mib": 3000, "monthly_download_limit_gib": 2}
            ).encode("utf-8"),
        )
        assert bad_down.status == 422

        # Deterministic quota rollover across midnight and month boundary
        t_day1 = datetime(2026, 1, 31, 23, 50, tzinfo=timezone.utc)
        svc.policy.update_quotas(
            {
                "daily_upload_limit_mib": 1.0,
                "monthly_upload_limit_gib": 1.0,
                "reset_daily_counters": True,
                "reset_monthly_counters": True,
            },
            now=t_day1,
        )
        svc.policy.record_transfer(
            {
                "priority": "P2",
                "direction": "upload",
                "transport": "quic_direct",
                "bytes_total": 500_000,
                "bytes_done": 500_000,
            },
            now=t_day1,
        )
        s1 = svc.policy.get_stats_payload(now=t_day1)
        assert s1["quota_usage"]["daily_upload_bytes"] == 500_000
        assert s1["quota_usage"]["monthly_upload_bytes"] == 500_000

        # Next month (2026-02-01) rolls both daily and monthly counters
        t_next_month = datetime(2026, 2, 1, 0, 5, tzinfo=timezone.utc)
        s2 = svc.policy.get_stats_payload(now=t_next_month)
        assert s2["quota_usage"]["daily_upload_bytes"] == 0
        assert s2["quota_usage"]["monthly_upload_bytes"] == 0

        # Next day within same month rolls daily only while retaining monthly
        svc.policy.record_transfer(
            {
                "priority": "P2",
                "direction": "upload",
                "transport": "quic_direct",
                "bytes_total": 200_000,
                "bytes_done": 200_000,
            },
            now=t_next_month,
        )
        t_day3 = t_next_month + timedelta(days=1)
        s3 = svc.policy.get_stats_payload(now=t_day3)
        assert s3["quota_usage"]["daily_upload_bytes"] == 0
        assert s3["quota_usage"]["monthly_upload_bytes"] == 200_000

        # Exhaust WAN upload quota and verify 429 QUOTA_EXHAUSTED on WAN /range vs 206 on LAN
        svc.policy.update_quotas(
            {
                "daily_upload_limit_mib": 0.001,  # ~1048.5 bytes
                "monthly_upload_limit_gib": 1.0,
                "reset_daily_counters": True,
            }
        )
        inv = svc.get_inventory()
        root = inv["archives"][0]["blake3_root"]

        first_wan = svc.dispatch_request(
            "GET",
            f"/api/mesh/blobs/{root}/range?offset=0&length=2048",
            client_ip="198.51.100.10",
        )
        assert first_wan.status == 206

        second_wan = svc.dispatch_request(
            "GET",
            f"/api/mesh/blobs/{root}/range?offset=0&length=1024",
            client_ip="198.51.100.10",
        )
        assert second_wan.status == 429
        assert _json_body(second_wan.body)["code"] == "QUOTA_EXHAUSTED"

        # LAN/mDNS peer remains exempt despite exhausted WAN quota
        lan_resp = svc.dispatch_request(
            "GET",
            f"/api/mesh/blobs/{root}/range?offset=0&length=1024",
            client_ip="192.168.1.25",
            headers={"X-TerraZIM-Transport": "lan_mdns"},
        )
        assert lan_resp.status == 206
        assert lan_resp.headers["X-TerraZIM-Exempt-Lan"] == "true"
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 4. Time-of-day schedules (ZoneInfo, overnight wrap-around, overlap, paused)
# ---------------------------------------------------------------------------


def test_schedules_timezone_overnight_wrap_overlap_paused_and_unscheduled(tmp_path: Path) -> None:
    dl_dir = tmp_path / "downloads"
    _create_synthetic_zim_and_idx(dl_dir, payload_size=4096)
    svc = MeshNodeService(downloads_dir=dl_dir, state_dir=tmp_path / "state")
    try:
        # Invalid timezone -> 422
        r_tz = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/schedules",
            body_bytes=json.dumps({"enabled": True, "timezone": "Mars/Olympus", "windows": []}).encode("utf-8"),
        )
        assert r_tz.status == 422
        assert _json_body(r_tz.body)["code"] == "INVALID_TIMEZONE"

        # Paused window with non-zero rate -> 422
        r_paused_bad = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/schedules",
            body_bytes=json.dumps(
                {
                    "enabled": True,
                    "timezone": "America/Los_Angeles",
                    "windows": [
                        {
                            "id": "w_pause",
                            "label": "Paused",
                            "mode": "paused",
                            "start_hhmm": "12:00",
                            "end_hhmm": "14:00",
                            "days": ["mon"],
                            "upload_kib_s": 100,
                            "download_kib_s": 0,
                        }
                    ],
                }
            ).encode("utf-8"),
        )
        assert r_paused_bad.status == 422
        assert _json_body(r_paused_bad.body)["code"] == "PAUSED_WINDOW_NONZERO_RATE"

        # Same-day overlap including overnight wrap-around spill (fri 22:00-06:00 spills onto sat 00:00-06:00)
        r_overlap = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/schedules",
            body_bytes=json.dumps(
                {
                    "enabled": True,
                    "timezone": "America/Los_Angeles",
                    "windows": [
                        {
                            "id": "w_night",
                            "label": "Night",
                            "mode": "off_peak",
                            "start_hhmm": "22:00",
                            "end_hhmm": "06:00",
                            "days": ["fri"],
                            "upload_kib_s": 4096,
                            "download_kib_s": 4096,
                        },
                        {
                            "id": "w_sat_early",
                            "label": "Sat Early",
                            "mode": "peak",
                            "start_hhmm": "05:30",
                            "end_hhmm": "09:00",
                            "days": ["sat"],
                            "upload_kib_s": 128,
                            "download_kib_s": 256,
                        },
                    ],
                }
            ).encode("utf-8"),
        )
        assert r_overlap.status == 422
        assert _json_body(r_overlap.body)["code"] == "SCHEDULE_OVERLAP"

        # Valid overnight wrap-around + adjacent sat window + paused Sunday window
        r_ok = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/schedules",
            body_bytes=json.dumps(
                {
                    "enabled": True,
                    "timezone": "America/Los_Angeles",
                    "windows": [
                        {
                            "id": "w_night",
                            "label": "Friday Night Off-Peak",
                            "mode": "off_peak",
                            "start_hhmm": "22:00",
                            "end_hhmm": "06:00",
                            "days": ["fri"],
                            "upload_kib_s": 4096,
                            "download_kib_s": 8192,
                        },
                        {
                            "id": "w_sat_morning",
                            "label": "Sat Morning",
                            "mode": "peak",
                            "start_hhmm": "06:00",
                            "end_hhmm": "09:00",
                            "days": ["sat"],
                            "upload_kib_s": 128,
                            "download_kib_s": 256,
                        },
                        {
                            "id": "w_sun_pause",
                            "label": "Sunday Pause",
                            "mode": "paused",
                            "start_hhmm": "00:00",
                            "end_hhmm": "23:59",
                            "days": ["sun"],
                            "upload_kib_s": 0,
                            "download_kib_s": 0,
                        },
                    ],
                }
            ).encode("utf-8"),
        )
        assert r_ok.status == 200

        # 2026-01-16 is Friday. America/Los_Angeles is PST (UTC-8).
        # Friday 23:30 PST == Saturday 2026-01-17 07:30 UTC
        fri_night_utc = datetime(2026, 1, 17, 7, 30, tzinfo=timezone.utc)
        eff_fri = svc.policy.evaluate_effective_policy(now=fri_night_utc)
        assert eff_fri["schedule_mode"] == "off_peak"
        assert eff_fri["active_window_id"] == "w_night"
        assert eff_fri["effective_upload_kib_s"] == 4096.0

        # Saturday 03:00 PST == Saturday 2026-01-17 11:00 UTC (spilled from Friday 22:00-06:00)
        sat_spill_utc = datetime(2026, 1, 17, 11, 0, tzinfo=timezone.utc)
        eff_spill = svc.policy.evaluate_effective_policy(now=sat_spill_utc)
        assert eff_spill["schedule_mode"] == "off_peak"
        assert eff_spill["active_window_id"] == "w_night"

        # Saturday 06:00 PST == Saturday 2026-01-17 14:00 UTC -> transitions to w_sat_morning
        sat_morn_utc = datetime(2026, 1, 17, 14, 0, tzinfo=timezone.utc)
        eff_sat = svc.policy.evaluate_effective_policy(now=sat_morn_utc)
        assert eff_sat["schedule_mode"] == "peak"
        assert eff_sat["active_window_id"] == "w_sat_morning"
        assert eff_sat["effective_upload_kib_s"] == 128.0

        # Saturday 10:00 PST == Saturday 2026-01-17 18:00 UTC -> unscheduled fallback to global rate_limits
        sat_unsched_utc = datetime(2026, 1, 17, 18, 0, tzinfo=timezone.utc)
        eff_unsched = svc.policy.evaluate_effective_policy(now=sat_unsched_utc)
        assert eff_unsched["schedule_mode"] == "unscheduled"
        assert eff_unsched["active_window_id"] is None
        assert eff_unsched["effective_upload_kib_s"] == 2048.0

        # Sunday 12:00 PST == Sunday 2026-01-18 20:00 UTC -> paused
        sun_pause_utc = datetime(2026, 1, 18, 20, 0, tzinfo=timezone.utc)
        eff_pause = svc.policy.evaluate_effective_policy(now=sun_pause_utc)
        assert eff_pause["schedule_mode"] == "paused"
        assert eff_pause["effective_upload_kib_s"] == 0.0
        with pytest.raises(PolicyValidationError) as exc_pause:
            svc.policy.check_and_consume_wan_range(
                1024,
                is_lan_exempt=False,
                now=sun_pause_utc,
            )
        assert exc_pause.value.status == 429
        assert exc_pause.value.code == "SCHEDULE_PAUSED"

        # LAN exempt still passes during paused schedule
        lan_ok = svc.policy.check_and_consume_wan_range(
            1024,
            is_lan_exempt=True,
            now=sun_pause_utc,
        )
        assert lan_ok["exempt_lan"] is True
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 5. LEDBAT RTT/AIMD backoff & P0/P1/P2 queue tracking
# ---------------------------------------------------------------------------


def test_ledbat_rtt_aimd_backoff_and_priority_queues(tmp_path: Path) -> None:
    svc = MeshNodeService(state_dir=tmp_path / "state")
    try:
        svc.policy.update_rate_limits(
            {
                "global_upload_kib_s": 2000.0,
                "global_download_kib_s": 4000.0,
                "ledbat_enabled": True,
                "target_rtt_ms": 100.0,
                "backoff_factor": 0.6,
            }
        )

        # Low RTT samples -> no backoff
        for rtt in (20.0, 40.0, 80.0):
            led = svc.policy.record_ledbat_rtt(rtt)
        assert led["backoff_active"] is False
        assert led["effective_upload_kib_s"] == 2000.0
        assert led["effective_download_kib_s"] == 4000.0

        # Spike RTT above target_rtt_ms -> AIMD backoff applies backoff_factor=0.6
        for _ in range(10):
            led = svc.policy.record_ledbat_rtt(220.0)
        assert led["observed_rtt_p95_ms"] > 100.0
        assert led["backoff_active"] is True
        assert led["effective_upload_kib_s"] == pytest.approx(1200.0)
        assert led["effective_download_kib_s"] == pytest.approx(2400.0)

        # Disabling LEDBAT removes backoff even with high RTT samples
        svc.policy.update_rate_limits({"ledbat_enabled": False})
        stats_no_ledbat = svc.get_stats()
        assert stats_no_ledbat["ledbat"]["backoff_active"] is False
        assert stats_no_ledbat["ledbat"]["effective_upload_kib_s"] == 2000.0

        # P0 / P1 / P2 queue tracking via /api/mesh/transfers/record
        for body in (
            {
                "transfer_id": "tx-p0",
                "priority": "P0",
                "direction": "download",
                "peer_node_id": "peer-lan-1",
                "transport": "lan_mdns",
                "archive": "alert.json",
                "kind": "alert_doc",
                "bytes_total": 512,
                "bytes_done": 512,
                "state": "completed",
            },
            {
                "transfer_id": "tx-p1",
                "priority": "P1",
                "direction": "upload",
                "peer_node_id": "peer-wan-1",
                "transport": "quic_direct",
                "archive": "terrazim_us-ca-yosemite.zim",
                "kind": "zim_idx_range",
                "bytes_total": 4096,
                "bytes_done": 2048,
                "state": "active",
            },
            {
                "transfer_id": "tx-p2",
                "priority": "P2",
                "direction": "upload",
                "peer_node_id": "peer-wan-1",
                "transport": "iroh_relay",
                "archive": "terrazim_us-ca-yosemite.zim",
                "kind": "full_zim",
                "bytes_total": 8192,
                "bytes_done": 0,
                "state": "queued",
            },
        ):
            r = svc.dispatch_request(
                "POST",
                "/api/mesh/transfers/record",
                body_bytes=json.dumps(body).encode("utf-8"),
            )
            assert r.status == 200

        transfers = svc.get_transfers()
        assert transfers["queues"]["P0"]["completed"] == 1
        assert transfers["queues"]["P1"]["active"] == 1
        assert transfers["queues"]["P2"]["queued"] == 1
        assert len(transfers["active"]) == 2
        assert len(transfers["recent"]) == 1

        peers = svc.get_peers()
        by_id = {p["node_id"]: p for p in peers["peers"]}
        assert by_id["peer-lan-1"]["exempt_from_wan_caps"] is True
        assert by_id["peer-wan-1"]["exempt_from_wan_caps"] is False
    finally:
        svc.close()


def test_transfer_lifecycle_transitions_recompute_queue_counts(tmp_path: Path) -> None:
    svc = MeshNodeService(state_dir=tmp_path / "state")
    try:
        def _post_tx(body: dict) -> dict:
            resp = svc.dispatch_request(
                "POST",
                "/api/mesh/transfers/record",
                body_bytes=json.dumps(body).encode("utf-8"),
            )
            assert resp.status == 200
            return _json_body(resp.body)

        # 1. queued -> active -> completed lifecycle on P2
        _post_tx(
            {
                "transfer_id": "tx-life-1",
                "priority": "P2",
                "direction": "upload",
                "peer_node_id": "peer-life",
                "transport": "quic_direct",
                "archive": "terrazim_us-ca-synthetic.zim",
                "kind": "full_zim",
                "bytes_total": 4096,
                "bytes_done": 0,
                "state": "queued",
            }
        )
        t_q = svc.get_transfers()
        assert t_q["queues"]["P2"]["queued"] == 1
        assert t_q["queues"]["P2"]["active"] == 0
        assert t_q["queues"]["P2"]["completed"] == 0

        _post_tx(
            {
                "transfer_id": "tx-life-1",
                "priority": "P2",
                "direction": "upload",
                "peer_node_id": "peer-life",
                "transport": "quic_direct",
                "archive": "terrazim_us-ca-synthetic.zim",
                "kind": "full_zim",
                "bytes_total": 4096,
                "bytes_done": 2048,
                "state": "active",
            }
        )
        t_a = svc.get_transfers()
        assert t_a["queues"]["P2"]["queued"] == 0
        assert t_a["queues"]["P2"]["active"] == 1
        assert t_a["queues"]["P2"]["completed"] == 0

        _post_tx(
            {
                "transfer_id": "tx-life-1",
                "priority": "P2",
                "direction": "upload",
                "peer_node_id": "peer-life",
                "transport": "quic_direct",
                "archive": "terrazim_us-ca-synthetic.zim",
                "kind": "full_zim",
                "bytes_total": 4096,
                "bytes_done": 4096,
                "state": "completed",
            }
        )
        t_c = svc.get_transfers()
        assert t_c["queues"]["P2"]["queued"] == 0
        assert t_c["queues"]["P2"]["active"] == 0
        assert t_c["queues"]["P2"]["completed"] == 1
        assert all(item["transfer_id"] != "tx-life-1" for item in t_c["active"])
        assert any(item["transfer_id"] == "tx-life-1" and item["state"] == "completed" for item in t_c["recent"])

        # 2. throttled -> failed lifecycle on P1
        _post_tx(
            {
                "transfer_id": "tx-life-2",
                "priority": "P1",
                "direction": "download",
                "peer_node_id": "peer-life",
                "transport": "iroh_relay",
                "archive": "terrazim_us-ca-synthetic.zim",
                "kind": "zim_idx_range",
                "bytes_total": 2048,
                "bytes_done": 1024,
                "state": "throttled",
            }
        )
        t_th = svc.get_transfers()
        assert t_th["queues"]["P1"]["queued"] == 0
        assert t_th["queues"]["P1"]["active"] == 1

        _post_tx(
            {
                "transfer_id": "tx-life-2",
                "priority": "P1",
                "direction": "download",
                "peer_node_id": "peer-life",
                "transport": "iroh_relay",
                "archive": "terrazim_us-ca-synthetic.zim",
                "kind": "zim_idx_range",
                "bytes_total": 2048,
                "bytes_done": 1024,
                "state": "failed",
            }
        )
        t_fail = svc.get_transfers()
        assert t_fail["queues"]["P1"]["queued"] == 0
        assert t_fail["queues"]["P1"]["active"] == 0
        assert t_fail["queues"]["P1"]["completed"] == 0
        assert all(item["transfer_id"] != "tx-life-2" for item in t_fail["active"])
        assert any(item["transfer_id"] == "tx-life-2" and item["state"] == "failed" for item in t_fail["recent"])
        assert svc.get_stats()["data_shared"]["transfers_failed"] == 1
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 6. /openmapzim/bwprobe/1 strict 409 lock & bounded execution
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("relay_mode", "network_mode"),
    [
        ("disabled", "internet_mesh"),
        ("disabled", "lan_mdns"),
        ("default", "airgapped"),
        ("default", "lan_mdns"),
        ("default", "metered"),
    ],
)
def test_bwprobe_strict_409_lock_in_forbidden_modes(
    relay_mode: str, network_mode: str, tmp_path: Path
) -> None:
    svc = MeshNodeService(
        state_dir=tmp_path / f"state_{relay_mode}_{network_mode}",
        relay_mode=relay_mode,
        network_mode=network_mode,
    )
    try:
        # Explicitly requesting bwprobe_enabled=True in forbidden mode -> 409 Conflict
        r_enable = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/policy",
            body_bytes=json.dumps(
                {
                    "relay_mode": relay_mode,
                    "network_mode": network_mode,
                    "bwprobe_enabled": True,
                }
            ).encode("utf-8"),
        )
        assert r_enable.status == 409
        assert _json_body(r_enable.body)["code"] == "BWPROBE_FORBIDDEN_IN_MODE"

        # Running bwprobe in forbidden mode -> 409 Conflict
        r_run = svc.dispatch_request("POST", "/api/mesh/bwprobe/run", body_bytes=b"{}")
        assert r_run.status == 409
        assert _json_body(r_run.body)["code"] == "BWPROBE_FORBIDDEN_IN_MODE"

        status_payload = _json_body(svc.dispatch_request("GET", "/api/mesh/bwprobe/status").body)
        assert status_payload["bwprobe_allowed"] is False
        assert status_payload["bwprobe_enabled"] is False
    finally:
        svc.close()


def test_bwprobe_bounded_execution_when_permitted(tmp_path: Path) -> None:
    svc = MeshNodeService(state_dir=tmp_path / "state")
    try:
        # Hard cap validation on policy config
        r_bad_dur = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/policy",
            body_bytes=json.dumps({"bwprobe_max_duration_s": 3.5}).encode("utf-8"),
        )
        assert r_bad_dur.status == 422

        r_bad_bytes = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/policy",
            body_bytes=json.dumps({"bwprobe_max_bytes": BWPROBE_HARD_MAX_BYTES + 1}).encode("utf-8"),
        )
        assert r_bad_bytes.status == 422

        # Enable internet_mesh + default relay, still disabled until bwprobe_enabled=True
        svc.dispatch_request(
            "PUT",
            "/api/mesh/config/policy",
            body_bytes=json.dumps(
                {"relay_mode": "default", "network_mode": "internet_mesh"}
            ).encode("utf-8"),
        )
        r_disabled = svc.dispatch_request("POST", "/api/mesh/bwprobe/run", body_bytes=b"{}")
        assert r_disabled.status == 409
        assert _json_body(r_disabled.body)["code"] == "BWPROBE_DISABLED"

        # Enable bwprobe and verify bounded run
        r_pol = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/policy",
            body_bytes=json.dumps({"bwprobe_enabled": True}).encode("utf-8"),
        )
        assert r_pol.status == 200

        t0 = time.monotonic()
        r_run = svc.dispatch_request(
            "POST",
            "/api/mesh/bwprobe/run",
            body_bytes=json.dumps({"duration_s": 60.0, "bytes": 64 * 1024 * 1024}).encode("utf-8"),
        )
        elapsed = time.monotonic() - t0
        assert r_run.status == 200
        assert elapsed <= BWPROBE_HARD_MAX_DURATION_S

        data = _json_body(r_run.body)
        probe = data["probe"]
        assert probe["protocol"] == "/openmapzim/bwprobe/1"
        assert probe["duration_s"] <= BWPROBE_HARD_MAX_DURATION_S
        assert probe["bytes"] <= BWPROBE_HARD_MAX_BYTES
        assert probe["upload_kib_s"] > 0.0
        assert probe["download_kib_s"] > 0.0
    finally:
        svc.close()


# ---------------------------------------------------------------------------
# 7. Synthetic .zim + .zim.idx inventory scanning, non-blocking verify, 409/416
# ---------------------------------------------------------------------------


def test_inventory_scanning_nonblocking_verify_range_bounds_and_corruption_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dl_dir = tmp_path / "downloads"
    zim_path, _idx_path = _create_synthetic_zim_and_idx(dl_dir, payload_size=6144)
    svc = MeshNodeService(downloads_dir=dl_dir, state_dir=tmp_path / "state")
    try:
        inv_resp = svc.dispatch_request("GET", "/api/mesh/inventory")
        assert inv_resp.status == 200
        inv = _json_body(inv_resp.body)
        assert inv["schema"] == "openmapzim.inventory.v1"
        assert inv["archive_count"] == 1
        assert inv["verified_count"] == 1

        arc = inv["archives"][0]
        root = arc["blake3_root"]
        assert len(root) == 64
        assert arc["filename"] == zim_path.name
        assert arc["project"] == "terrazim"
        assert arc["region"] == "us-ca-synthetic"
        assert arc["idx_present"] is True
        assert arc["idx_filename"] == f"{zim_path.name}.idx"
        assert arc["idx_tile_count"] == 42
        assert arc["bounds"] == [-119.7, 37.6, -119.4, 37.9]
        assert arc["chunk_size_bytes"] == 1024
        assert arc["iroh_ticket"].startswith(f"iroh://{svc.identity['short_id']}@")
        assert arc["iroh_ticket"].endswith(f"/{root}")
        assert len(arc["iroh_ticket"]) < 200

        # Non-blocking verification: policy.lock MUST NOT be held while hashing runs
        lock_acquired_during_hash = {"ok": False}
        orig_verify = verify_file_blake3

        def _spy_verify(path: Path, expected_root: str, *, chunk_size: int = 1024) -> dict:
            entered = threading.Event()
            acquired = {"val": False}

            def _try_lock() -> None:
                got = svc.policy.lock.acquire(blocking=False)
                acquired["val"] = got
                if got:
                    svc.policy.lock.release()
                entered.set()

            t = threading.Thread(target=_try_lock)
            t.start()
            entered.wait(timeout=2.0)
            t.join(timeout=2.0)
            lock_acquired_during_hash["ok"] = acquired["val"]
            return orig_verify(path, expected_root, chunk_size=chunk_size)

        monkeypatch.setattr("terrazim.mesh.inventory.verify_file_blake3", _spy_verify)
        v_ok = svc.dispatch_request("GET", f"/api/mesh/blobs/{root}/verify")
        assert v_ok.status == 200
        assert lock_acquired_during_hash["ok"] is True
        v_data = _json_body(v_ok.body)
        assert v_data["verified"] is True
        assert v_data["verified_chunks"] == arc["chunk_count"]

        # Range bounds & clamping
        size_bytes = arc["size_bytes"]
        r_400_neg = svc.dispatch_request("GET", f"/api/mesh/blobs/{root}/range?offset=-1&length=10")
        assert r_400_neg.status == 400
        r_400_big = svc.dispatch_request("GET", f"/api/mesh/blobs/{root}/range?offset=0&length=4194305")
        assert r_400_big.status == 400
        r_400_nan = svc.dispatch_request("GET", f"/api/mesh/blobs/{root}/range?offset=abc&length=10")
        assert r_400_nan.status == 400
        r_404 = svc.dispatch_request("GET", f"/api/mesh/blobs/{'0'*64}/range?offset=0&length=10")
        assert r_404.status == 404
        r_416 = svc.dispatch_request("GET", f"/api/mesh/blobs/{root}/range?offset={size_bytes}&length=10")
        assert r_416.status == 416

        tail_offset = size_bytes - 100
        r_clamp = svc.dispatch_request("GET", f"/api/mesh/blobs/{root}/range?offset={tail_offset}&length=500")
        assert r_clamp.status == 206
        assert len(r_clamp.body) == 100
        assert r_clamp.body == zim_path.read_bytes()[tail_offset:]

        # Corrupt archive on disk (same size) -> verify returns 409 BLAKE3_MISMATCH
        raw_bytes = bytearray(zim_path.read_bytes())
        raw_bytes[len(raw_bytes) // 2] ^= 0xFF
        zim_path.write_bytes(bytes(raw_bytes))

        v_corrupt = svc.dispatch_request("GET", f"/api/mesh/blobs/{root}/verify")
        assert v_corrupt.status == 409
        vc_data = _json_body(v_corrupt.body)
        assert vc_data["verified"] is False
        assert vc_data["code"] == "BLAKE3_MISMATCH"
    finally:
        svc.close()


def test_strict_json_rejects_oversized_int_without_unhandled_valueerror(tmp_path: Path) -> None:
    """Regression: >4300-digit JSON integers must return structured 400/422, not raise ValueError."""
    raw = b'{"global_upload_kib_s": ' + b"9" * 5000 + b"}"
    with pytest.raises(PolicyValidationError) as exc_info:
        parse_strict_json(raw)
    assert exc_info.value.status in (400, 422)

    svc = MeshNodeService(state_dir=tmp_path / "state")
    try:
        resp = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/rate-limits",
            body_bytes=raw,
        )
        assert resp.status in (400, 422)
    finally:
        svc.close()


def test_native_and_pure_blake3_match_multichunk() -> None:
    """Native Blake3Hasher and PureBlake3Hasher must agree bit-for-bit across multiple 1 KiB chunks."""
    payload = bytes((i * 73 + 19) % 251 for i in range(5123))

    native_oneshot = Blake3Hasher(payload).hexdigest()
    pure_oneshot = PureBlake3Hasher(payload).hexdigest()
    assert native_oneshot == pure_oneshot

    native_stream = Blake3Hasher()
    pure_stream = PureBlake3Hasher()
    for offset in range(0, len(payload), 777):
        chunk = payload[offset : offset + 777]
        native_stream.update(chunk)
        pure_stream.update(chunk)
    assert native_stream.hexdigest() == pure_stream.hexdigest() == native_oneshot


def test_concurrent_scan_inventory_hashes_each_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent cold scan_inventory(refresh=False) calls serialize via _scan_lock and share cache."""
    downloads_dir = tmp_path / "downloads"
    _create_synthetic_zim_and_idx(downloads_dir)

    import terrazim.mesh.inventory as inv_mod

    orig_hash = inv_mod.hash_file_blake3_and_sha256
    hash_calls = 0
    calls_lock = threading.Lock()
    entered_hash = threading.Event()

    def _counting_hash(path: Path | str, *, chunk_size: int = CHUNK_SIZE_BYTES) -> dict:
        nonlocal hash_calls
        with calls_lock:
            hash_calls += 1
        entered_hash.set()
        time.sleep(0.05)
        return orig_hash(path, chunk_size=chunk_size)

    monkeypatch.setattr(inv_mod, "hash_file_blake3_and_sha256", _counting_hash)

    svc = MeshNodeService(
        downloads_dir=downloads_dir,
        state_dir=tmp_path / "state",
    )
    try:
        results: list[dict] = []
        errors: list[BaseException] = []

        def _run_scan() -> None:
            try:
                results.append(
                    svc.inventory.scan_inventory(
                        refresh=False,
                        short_id=svc.identity["short_id"],
                    )
                )
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        t1 = threading.Thread(target=_run_scan)
        t2 = threading.Thread(target=_run_scan)
        t1.start()
        assert entered_hash.wait(timeout=2.0)
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        assert not errors
        assert len(results) == 2
        assert hash_calls == 1
        assert results[0]["archive_count"] == 1
        assert results[1]["archive_count"] == 1
        assert results[0]["archives"][0]["blake3_root"] == results[1]["archives"][0]["blake3_root"]
        assert (tmp_path / "state" / "blake3_cache.json").is_file()
    finally:
        svc.close()


def test_read_idx_header_metadata_skips_huge_tiers_payload(tmp_path: Path) -> None:
    """Header-only parser extracts metadata without loading >2 MiB of 'tiers' tile offsets."""
    import terrazim.mesh.inventory as inv_mod

    idx_path = tmp_path / "terrazim_huge.zim.idx"
    header = (
        '{"schema":"terrazim.zim-idx.v1","zim_filename":"terrazim_huge.zim",'
        '"region":"us-mt","title":"Montana","bounds":[-116.05,44.36,-104.04,49.0],'
        '"tile_count":872061,"data_only":true,"tiers":{"terrain-base":{'
    )
    filler = '"10/1/1":[1,2],' * 200_000
    idx_path.write_text(header + filler + '"10/1/2":[3,4]}}', encoding="utf-8")
    idx_size = idx_path.stat().st_size
    assert idx_size > 2 * 1024 * 1024

    meta = inv_mod._read_idx_header_metadata(idx_path, idx_bytes=idx_size)
    assert meta["region"] == "us-mt"
    assert meta["title"] == "Montana"
    assert meta["bounds"] == [-116.05, 44.36, -104.04, 49.0]
    assert meta["tile_count"] == 872061
    assert meta["data_only"] is True


def test_scan_inventory_caches_idx_metadata_on_repeat_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeat scan_inventory(refresh=False) calls reuse cached .zim.idx metadata with 0 re-reads."""
    import terrazim.mesh.inventory as inv_mod

    downloads_dir = tmp_path / "downloads"
    _create_synthetic_zim_and_idx(downloads_dir)

    orig_reader = inv_mod._read_idx_header_metadata
    read_calls = 0

    def _counting_reader(idx_path: Path, idx_bytes: int | None = None) -> dict:
        nonlocal read_calls
        read_calls += 1
        return orig_reader(idx_path, idx_bytes=idx_bytes)

    monkeypatch.setattr(inv_mod, "_read_idx_header_metadata", _counting_reader)

    svc = MeshNodeService(
        downloads_dir=downloads_dir,
        state_dir=tmp_path / "state",
    )
    try:
        inv1 = svc.inventory.scan_inventory(refresh=False, short_id=svc.identity["short_id"])
        assert inv1["archive_count"] == 1
        assert read_calls == 1

        inv2 = svc.inventory.scan_inventory(refresh=False, short_id=svc.identity["short_id"])
        assert inv2["archive_count"] == 1
        assert read_calls == 1
        assert inv2["archives"][0]["title"] == inv1["archives"][0]["title"]
        assert inv2["archives"][0]["region"] == inv1["archives"][0]["region"]
    finally:
        svc.close()


def test_get_storage_payload_does_not_hash_uncached_zim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """get_storage_payload() sums .zim sizes directly via stat() without BLAKE3 hashing."""
    import terrazim.mesh.inventory as inv_mod

    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True)
    zim_file = downloads_dir / "terrazim_uncached.zim"
    zim_file.write_bytes(b"Z" * 4096)

    def _boom(*args, **kwargs):
        raise AssertionError("get_storage_payload() must not call hash_file_blake3_and_sha256")

    monkeypatch.setattr(inv_mod, "hash_file_blake3_and_sha256", _boom)

    svc = MeshNodeService(
        downloads_dir=downloads_dir,
        state_dir=tmp_path / "state",
    )
    try:
        storage = svc.inventory.get_storage_payload(short_id=svc.identity["short_id"])
        assert storage["pinned_archives_bytes"] == 4096
        assert storage["downloads_bytes"] == 4096
    finally:
        svc.close()


def test_infer_project_classifies_knowledge_manuals_and_streetzim() -> None:
    from terrazim.mesh.inventory import _infer_project

    assert _infer_project("osm-united-states-2026-11-05.zim") == "streetzim"
    assert _infer_project("streetzim_us.zim") == "streetzim"
    assert _infer_project("field-manual-vault_eng_2026-11.zim") == "manuals"
    assert _infer_project("wikipedia_en_all_maxi_2026-08.zim") == "knowledge"
    assert _infer_project("wikipedia_en_medicine_maxi_2026-10.zim") == "knowledge"
    assert _infer_project("ifixit_en_all_2026-12.zim") == "knowledge"
    assert _infer_project("terrazim_us_ut.zim") == "terrazim"



