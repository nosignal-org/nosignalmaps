"""Unit tests for tests/perf_benchmark/bench_maplibre_ab.py (no external ZIMs required)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from tests.perf_benchmark.bench_maplibre_ab import (
    aggregate_trials,
    compute_deltas,
    compute_percentile,
    parse_ps_cputime_seconds,
    pct_delta,
    render_comparison_chart,
    stage_readonly_zims,
)


def test_parse_ps_cputime_seconds() -> None:
    assert abs(parse_ps_cputime_seconds("0:04.01") - 4.01) < 1e-6
    assert abs(parse_ps_cputime_seconds("2:15.50") - 135.50) < 1e-6
    assert abs(parse_ps_cputime_seconds("1:02:03") - 3723.0) < 1e-6
    assert abs(parse_ps_cputime_seconds("1-00:01:00") - 86460.0) < 1e-6
    assert parse_ps_cputime_seconds("") == 0.0


def test_percentiles_and_deltas() -> None:
    vals = [10.0, 16.0, 16.5, 17.0, 35.0]
    assert compute_percentile(vals, 0.50) == 16.5
    assert compute_percentile(vals, 0.95) == 35.0
    assert pct_delta(100.0, 40.0, lower_is_better=True) == 60.0
    assert pct_delta(30.0, 60.0, lower_is_better=False) == 100.0
    assert pct_delta(0.0, 10.0) is None


def test_stage_readonly_zims_swaps_only_viewer_zim(tmp_path: Path) -> None:
    src = tmp_path / "src_zims"
    src.mkdir()
    (src / "openmapzim_viewer.zim").write_bytes(b"OLD_SRC")
    (src / "nosignal_ui_drive.zim").write_bytes(b"DRIVE")
    (src / "terrazim_us_fl.zim").write_bytes(b"DEM")
    (src / "terrazim_us_fl.zim.idx").write_bytes(b"IDX")

    target_viewer = tmp_path / "target_viewer.zim"
    target_viewer.write_bytes(b"TARGET_VIEWER")

    stage = tmp_path / "stage"
    mounted = stage_readonly_zims(src, target_viewer, stage)
    assert mounted == ["openmapzim_viewer.zim", "terrazim_us_fl.zim"]
    assert (stage / "openmapzim_viewer.zim").resolve() == target_viewer.resolve()
    assert (stage / "terrazim_us_fl.zim").is_symlink()
    assert (stage / "terrazim_us_fl.zim.idx").is_symlink()
    assert not (stage / "nosignal_ui_drive.zim").exists()


def test_aggregate_and_render_comparison_chart(tmp_path: Path) -> None:
    def _fake_trial(fps: float, p95: float, cpu: float, idle_cpu: float, cpu_s: float, rss: float) -> dict:
        return {
            "mounted_zim_count": 18,
            "webgl": {"renderer": "ANGLE Metal Synthetic"},
            "cold_load": {"first_frame_ms": 220.0, "cold_load_idle_ms": 1400.0, "tiles": {"p50_ms": 4.0, "p95_ms": 12.0}, "worker_spawns": 2},
            "stress_flight": {
                "fps_mean": fps,
                "fps_p5": fps * 0.7,
                "fps_p50": fps,
                "frame_ms_p50": 1000.0 / fps,
                "frame_ms_p95": p95,
                "frame_ms_p99": p95 * 1.2,
                "jank_gt_33ms": 12 if p95 > 33 else 1,
                "jank_gt_50ms": 4 if p95 > 33 else 0,
                "jank_pct_gt_33ms": 3.0 if p95 > 33 else 0.2,
                "long_tasks_count": 6 if p95 > 33 else 1,
                "long_tasks_total_ms": 500.0 if p95 > 33 else 60.0,
                "js_heap_mb": 120.0,
                "worker_spawns": 4 if cpu > 80 else 1,
                "tiles": {"p50_ms": 5.0, "p95_ms": 15.0},
                "proc": {
                    "cpu_total_mean_pct": cpu,
                    "cpu_total_peak_pct": cpu * 1.4,
                    "cpu_renderer_mean_pct": cpu * 0.6,
                    "cpu_gpu_mean_pct": cpu * 0.3,
                    "cpu_seconds_total": cpu_s * 0.6,
                    "rss_peak_mb": rss,
                    "rss_mean_mb": rss * 0.9,
                },
            },
            "idle_3d_hybrid": {
                "idle_gpu_paint_fps": 0.2,
                "proc": {"cpu_total_mean_pct": idle_cpu, "cpu_gpu_mean_pct": idle_cpu * 0.3, "cpu_seconds_total": cpu_s * 0.2},
            },
            "idle_marine_s102": {
                "idle_gpu_paint_fps": 0.2,
                "proc": {"cpu_total_mean_pct": idle_cpu, "cpu_gpu_mean_pct": idle_cpu * 0.3, "cpu_seconds_total": cpu_s * 0.2},
            },
            "energy_proxy": {"combined_cpu_seconds": cpu_s},
        }

    old_agg = aggregate_trials([_fake_trial(38.0, 44.0, 145.0, 14.0, 26.0, 720.0)])
    new_agg = aggregate_trials([_fake_trial(58.0, 19.0, 52.0, 2.5, 9.0, 510.0)])
    deltas = compute_deltas(old_agg, new_agg)
    assert deltas["stress_fps_mean_pct"] > 50.0
    assert deltas["combined_energy_savings_pct"] > 60.0

    report = {
        "host": {"platform": "macOS-test", "machine": "arm64"},
        "webgl_renderer": "ANGLE Metal Synthetic",
        "config": {"rounds": 3, "mounted_zim_count": 18},
        "builds": {
            "old_v013": {"maplibre_version": "5.24.2", "sha256": "a" * 64},
            "new_v014": {"maplibre_version": "6.23.1", "sha256": "b" * 64},
        },
        "summary": {"old_v013": old_agg, "new_v014": new_agg, "deltas": deltas},
    }
    out_png = tmp_path / "chart.png"
    render_comparison_chart(report, out_png)
    assert out_png.exists() and out_png.stat().st_size > 20_000
    with Image.open(out_png) as im:
        assert im.size == (2400, 1440)
