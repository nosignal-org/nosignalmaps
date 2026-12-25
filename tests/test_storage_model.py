"""Tests for TerraZIM storage estimator & docs/storage_estimates.json."""

from __future__ import annotations

import json
from pathlib import Path

from terrazim.config import STORAGE_ESTIMATES_PATH
from terrazim.storage.estimator import (
    SCALE_ORDER,
    SCALES,
    TREX_MAX_TILES_PER_BAKE,
    calibrate_unit_constants,
    compare_ecosystems,
    estimate_terrazim_size,
    generate_storage_estimates_json,
)


def test_five_scales_strictly_monotonic() -> None:
    assert len(SCALE_ORDER) == 5
    constants = calibrate_unit_constants()

    sizes_no_sz = [
        estimate_terrazim_size(sid, lidar_coverage_pct=50.0, include_streetzim=False, constants=constants)["total_bytes"]
        for sid in SCALE_ORDER
    ]
    sizes_with_sz = [
        estimate_terrazim_size(sid, lidar_coverage_pct=50.0, include_streetzim=True, constants=constants)["total_bytes"]
        for sid in SCALE_ORDER
    ]
    assert sizes_no_sz == sorted(sizes_no_sz)
    assert len(set(sizes_no_sz)) == 5
    assert sizes_with_sz == sorted(sizes_with_sz)
    assert len(set(sizes_with_sz)) == 5


def test_streetzim_and_lidar_toggles_increase_size_accurately() -> None:
    constants = calibrate_unit_constants()
    for sid in SCALE_ORDER:
        without_sz = estimate_terrazim_size(sid, lidar_coverage_pct=25.0, include_streetzim=False, constants=constants)
        with_sz = estimate_terrazim_size(sid, lidar_coverage_pct=25.0, include_streetzim=True, constants=constants)
        assert with_sz["total_bytes"] - without_sz["total_bytes"] == SCALES[sid]["streetzim_bytes"]

        lidar_0 = estimate_terrazim_size(sid, lidar_coverage_pct=0.0, include_streetzim=False, constants=constants)
        lidar_100 = estimate_terrazim_size(sid, lidar_coverage_pct=100.0, include_streetzim=False, constants=constants)
        assert lidar_100["total_bytes"] > lidar_0["total_bytes"]
        assert lidar_0["breakdown_bytes"]["tier_1m_lidar_z14_15"] == 0


def test_terrazim_smaller_than_stock_atak_across_all_scales() -> None:
    constants = calibrate_unit_constants()
    for sid in SCALE_ORDER:
        for pct in (0.0, SCALES[sid]["default_lidar_pct"], 100.0):
            for sz in (False, True):
                comp = compare_ecosystems(
                    sid,
                    lidar_coverage_pct=pct,
                    include_streetzim=sz,
                    constants=constants,
                )
                tz_bytes = comp["platforms"]["terrazim"]["total_bytes"]
                stock_bytes = comp["platforms"]["stock_atak"]["total_bytes"]
                assert tz_bytes < stock_bytes, (
                    f"Expected TerraZIM ({tz_bytes}) < Stock ATAK ({stock_bytes}) "
                    f"at scale={sid}, lidar={pct}%, streetzim={sz}"
                )


def test_trex_single_bake_cap_modeled_accurately() -> None:
    constants = calibrate_unit_constants()
    city = compare_ecosystems("city", constants=constants)["platforms"]["trex_map_server"]
    assert city["single_bake_capped"] is False
    assert city["bakes_required"] == 1

    continent = compare_ecosystems("continent", constants=constants)["platforms"]["trex_map_server"]
    assert continent["single_bake_capped"] is True
    assert continent["max_tiles_per_bake"] == TREX_MAX_TILES_PER_BAKE
    assert continent["bakes_required"] > 1000
    assert continent["single_bake_bytes"] <= 500_000_000


def test_storage_estimates_json_schema(tmp_path: Path) -> None:
    out_file = tmp_path / "storage_estimates.json"
    payload = generate_storage_estimates_json(out_file)
    assert out_file.exists()
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert loaded["schema"] == "terrazim.storage-estimates.v1"
    assert loaded["scale_order"] == list(SCALE_ORDER)
    for sid in SCALE_ORDER:
        assert sid in loaded["scales"]
        assert sid in loaded["matrix"]
        rec = loaded["matrix"][sid]["recommended"]
        assert set(rec["platforms"].keys()) == {
            "terrazim",
            "trex_map_server",
            "stock_atak",
            "project_nomad",
            "streetzim_standalone",
        }
    assert loaded["archive_org_streetzim_benchmarks"]["conus"]["bytes"] == 34_880_000_000

    # Also verify canonical docs/storage_estimates.json if already generated
    if STORAGE_ESTIMATES_PATH.exists():
        docs_loaded = json.loads(STORAGE_ESTIMATES_PATH.read_text(encoding="utf-8"))
        assert docs_loaded["schema"] == "terrazim.storage-estimates.v1"
        assert docs_loaded["scale_order"] == list(SCALE_ORDER)
