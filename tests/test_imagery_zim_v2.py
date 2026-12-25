"""Offline validation tests for ImageryZIM v2 compression, rate limiting, .zim.idx, COG, and GCP fleet."""

from __future__ import annotations

import io
import json
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from click.testing import CliRunner
from libzim.reader import Archive
from PIL import Image

from terrazim.cli import main as cli_main
from terrazim.fetch import imagery as imagery_mod
from terrazim.fetch.imagery import (
    AdaptiveRateLimiter,
    fetch_imagery_tiles,
    fetch_naip_cog_tiles,
    imagery_url_for_tile,
    quality_for_zoom,
    should_entropy_gate_tile,
    transcode_imagery_tile,
)
from terrazim.regions import RegionSpec
from terrazim.zim.imagery_pack import build_imagery_zim
from terrazim.zim.zim_index import read_tile_by_zim_index

ROOT = Path(__file__).resolve().parents[1]


def _make_jpeg_bytes(rgb_array: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(rgb_array, mode="RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _flat_tile_bytes() -> bytes:
    return _make_jpeg_bytes(np.full((256, 256, 3), (18, 42, 74), dtype=np.uint8))


def _textured_tile_bytes() -> bytes:
    rng = np.random.default_rng(7)
    arr = rng.integers(20, 235, size=(256, 256, 3), dtype=np.uint8)
    return _make_jpeg_bytes(arr)


def test_im01_quality_for_zoom_taper() -> None:
    assert quality_for_zoom(0, taper=True) == 80
    assert quality_for_zoom(12, taper=True) == 80
    assert quality_for_zoom(13, taper=True) == 72
    assert quality_for_zoom(15, taper=True) == 72
    assert quality_for_zoom(16, taper=True) == 65
    assert quality_for_zoom(19, taper=True) == 65
    assert quality_for_zoom(13, base_quality=77, taper=False) == 77


def test_im02_entropy_gating_skips_flat_at_high_zoom_only() -> None:
    flat = Image.fromarray(np.full((64, 64, 3), 24, dtype=np.uint8), mode="RGB")
    rng = np.random.default_rng(1)
    tex = Image.fromarray(rng.integers(0, 255, size=(64, 64, 3), dtype=np.uint8), mode="RGB")

    # Parent tile below min_zoom is never gated
    skip_low, _ = should_entropy_gate_tile(flat, 10, min_zoom=11, std_threshold=4.5)
    assert skip_low is False
    # Flat tile at z >= 11 is gated
    skip_hi, std_hi = should_entropy_gate_tile(flat, 11, min_zoom=11, std_threshold=4.5)
    assert skip_hi is True
    assert std_hi < 4.5
    # Textured tile is preserved
    skip_tex, std_tex = should_entropy_gate_tile(tex, 13, min_zoom=11, std_threshold=4.5)
    assert skip_tex is False
    assert std_tex > 4.5


def test_im03_avif_guard_or_encode() -> None:
    raw = _textured_tile_bytes()
    with patch.object(imagery_mod, "_avif_supported", return_value=False):
        with pytest.raises(RuntimeError, match="AVIF"):
            transcode_imagery_tile(raw, tile_format="avif", quality=70)
    webp = transcode_imagery_tile(raw, tile_format="webp", quality=72)
    assert webp[:4] == b"RIFF" and webp[8:12] == b"WEBP"


def test_im04_im07_im09_fetch_resume_pack_and_zim_idx(tmp_path: Path) -> None:
    flat = _flat_tile_bytes()
    textured = _textured_tile_bytes()
    calls: list[str] = []

    class _FakeResp:
        def __init__(self, content: bytes, status_code: int = 200, headers: dict | None = None) -> None:
            self.content = content
            self.status_code = status_code
            self.headers = headers or {}

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class _FakeSession:
        def get(self, url: str, timeout: int = 20) -> _FakeResp:
            calls.append(url)
            # First tile alternates flat vs textured by x parity
            if "/11/" in url:
                return _FakeResp(flat)
            return _FakeResp(textured)

    bbox = (-119.58, 37.72, -119.55, 37.75)
    tiles_dir = tmp_path / "tiles"
    res1 = fetch_imagery_tiles(
        bbox,
        tiles_dir,
        min_zoom=10,
        max_zoom=12,
        split_zoom=12,
        source_mode="eox",
        taper_quality=True,
        entropy_gate_min_zoom=11,
        entropy_gate_std=4.5,
        skip_existing=True,
        session=_FakeSession(),
    )
    assert res1["gated_tiles"] >= 1
    assert res1["total_tiles"] >= 1
    assert res1["taper_quality"] is True
    assert all("tiles.maps.eox.at" in u for u in calls)

    # IM-09: Re-running skips existing staged tiles
    prev_calls = len(calls)
    res2 = fetch_imagery_tiles(
        bbox,
        tiles_dir,
        min_zoom=10,
        max_zoom=12,
        split_zoom=12,
        source_mode="eox",
        taper_quality=True,
        entropy_gate_min_zoom=11,
        entropy_gate_std=4.5,
        skip_existing=True,
        session=_FakeSession(),
    )
    assert res2["skipped_existing"] == res1["total_tiles"]
    # Only the previously gated tiles (not written on disk) are re-checked
    assert (len(calls) - prev_calls) == res1["gated_tiles"]

    # IM-04 & IM-07: Pack ZIM with .zim.idx and verify raw byte equality
    region = RegionSpec(
        slug="test-img-v2",
        title="Test Imagery V2",
        bbox=bbox,
        center=(-119.565, 37.735),
        default_zoom=12,
        pad_deg=0.0,
    )
    zim_path = tmp_path / "nosignal_imagery_test_z12_2026-12.zim"
    pack_res = build_imagery_zim(
        region,
        dist_dir=tmp_path / "dist",
        zim_path=zim_path,
        tiles_dir=tiles_dir,
        min_zoom=10,
        max_zoom=12,
        split_zoom=12,
        taper_quality=True,
        entropy_gate_min_zoom=11,
        source_mode="eox",
        emit_idx=True,
        data_only=True,
    )
    assert zim_path.is_file()
    idx_path = Path(pack_res["idx_path"])
    assert idx_path.is_file()
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    assert "imagery" in idx_data["tiers"]
    assert idx_data["tile_count"] == pack_res["stats"]["total_tiles"]

    archive = Archive(str(zim_path))
    cfg = json.loads(bytes(archive.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["tileFormat"] == "webp"
    assert cfg["taperQuality"] is True
    assert cfg["entropyGate"]["enabled"] is True
    assert cfg["sourceMode"] == "eox"
    assert cfg["dataOnly"] is True

    sample_key = next(iter(idx_data["tiers"]["imagery"].keys()))
    z_s, x_s, y_s = (int(p) for p in sample_key.split("/"))
    raw_via_idx = read_tile_by_zim_index(zim_path, idx_data, "imagery", z_s, x_s, y_s)
    raw_via_libzim = bytes(archive.get_entry_by_path(f"tiles/{sample_key}.webp").get_item().content)
    assert raw_via_idx == raw_via_libzim


def test_im05_adaptive_rate_limiter_and_429_retry(tmp_path: Path) -> None:
    lim = AdaptiveRateLimiter(max_rps=10.0, min_rps=1.0, recovery_step=0.5, recovery_streak=3)
    delay = lim.on_rate_limited(retry_after_s=1.0, attempt=0)
    assert delay == 1.0
    assert lim.current_rps == 5.0
    assert lim.rate_limit_hits == 1
    for _ in range(3):
        lim.on_success()
    assert lim.current_rps == 5.5

    # Verify fetch_imagery_tiles retries HTTP 429 cleanly
    attempts = {"n": 0}
    tex = _textured_tile_bytes()

    class _Resp429:
        def __init__(self, code: int, body: bytes = b"", headers: dict | None = None) -> None:
            self.status_code = code
            self.content = body
            self.headers = headers or {}

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class _Session429:
        def get(self, url: str, timeout: int = 20) -> _Resp429:
            attempts["n"] += 1
            if attempts["n"] == 1:
                return _Resp429(429, headers={"Retry-After": "1"})
            return _Resp429(200, tex)

    fast_lim = AdaptiveRateLimiter(max_rps=50.0, min_rps=1.0)
    with patch.object(time, "sleep", return_value=None):
        res = fetch_imagery_tiles(
            (-119.58, 37.72, -119.57, 37.73),
            tmp_path / "rl_tiles",
            min_zoom=10,
            max_zoom=10,
            split_zoom=12,
            source_mode="eox",
            rate_limiter=fast_lim,
            session=_Session429(),
        )
    assert res["rate_limit_hits"] == 1
    assert res["total_tiles"] == 1
    assert res["failed_tiles"] == 0


def test_im06_source_routing_and_naip_cog_mock(tmp_path: Path) -> None:
    src_eox, url_eox = imagery_url_for_tile(13, 100, 200, split_zoom=12, source_mode="eox")
    assert src_eox == "eox_s2" and "tiles.maps.eox.at" in url_eox
    src_usgs, url_usgs = imagery_url_for_tile(14, 100, 200, split_zoom=12, source_mode="auto")
    assert src_usgs == "usgs_naip" and "basemap.nationalmap.gov" in url_usgs

    empty = fetch_naip_cog_tiles((-119.58, 37.72, -119.57, 37.73), [], tmp_path / "cog")
    assert empty["tile_count"] == 0


def test_im10_cli_flags_and_fleet_guardrail() -> None:
    runner = CliRunner()
    h = runner.invoke(cli_main, ["build-imagery-zim", "--help"])
    assert h.exit_code == 0
    for flag in (
        "--taper-quality",
        "--entropy-gate-min-zoom",
        "--format",
        "--max-rps",
        "--source-mode",
        "--emit-idx",
    ):
        assert flag in h.output

    script = ROOT / "scripts" / "gcp_imagery_fleet_build.sh"
    # Refuses billable run without --confirm-billable
    blocked = subprocess.run(["bash", str(script), "--regions", "us-nj"], capture_output=True, text=True)
    assert blocked.returncode != 0

    # Dry-run succeeds with zero cloud calls and valid JSON plan
    dry = subprocess.run(
        ["bash", str(script), "--regions", "us-nj,us-ma-ct-ri", "--max-zoom", "13", "--dry-run"],
        capture_output=True,
        text=True,
    )
    assert dry.returncode == 0, dry.stderr
    assert "PLAN_JSON_BEGIN" in dry.stdout
    raw_json = dry.stdout.split("--- PLAN_JSON_BEGIN ---", 1)[1].split("--- PLAN_JSON_END ---", 1)[0].strip()
    plan = json.loads(raw_json)
    assert plan["region_count"] == 2
    assert plan["max_zoom"] == 13
    assert plan["taper_quality"] is True
    assert plan["entropy_gate_min_zoom"] == 11
    assert plan["max_rps"] == 10.0
