"""Playwright Visual & Look-and-Feel Validation Suite for NoSignalMaps.

Runs fast unit tests on every visual assertion primitive & HTML report builder, plus the
full Desktop Playwright Visual QA suite against either portable synthetic multi-layer ZIMs
(default in CI) OR real local ZIMs when `NOSIGNAL_REAL_ZIMS_DIR` is set (mounted read-only).

Optional env vars:
- `NOSIGNAL_REAL_ZIMS_DIR`: path to real local `.zim` packs (NEVER modified).
- `NOSIGNAL_VISUAL_QA_OUT_DIR`: directory to write `visual_qa_report.html` + PNG screenshots.
- `NOSIGNALMESH_NODE_BIN` / `CUJ_STARTER_ZIM_DIR`: sidecar binary & starter UI ZIM overrides.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import numpy as np
from PIL import Image
import pytest

from tests.test_release_cuj_e2e import _find_nosignalmesh_node
from tests.visual_qa.assertions import (
    AssertionResult,
    analyze_image_metrics,
    assert_canonical_layer_zorder,
    assert_canvas_not_blank,
    assert_modes_visually_distinct,
    assert_no_dark_relief_slab,
    compute_image_rms_diff,
)
from tests.visual_qa.report import ScenarioResult, write_html_report
from tests.visual_qa.scenarios import run_visual_qa_suite


def _png_from_rgb(arr: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr.astype(np.uint8), mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def test_visual_assertions_primitives() -> None:
    """Fast unit tests proving pixel entropy, distinctness, rainbow spectrum, and z-order checks catch real regressions."""
    # 1. Flat single-color canvas MUST fail assert_canvas_not_blank
    flat_blue = np.full((200, 300, 3), [40, 90, 140], dtype=np.uint8)
    res_flat = assert_canvas_not_blank(_png_from_rgb(flat_blue), label="flat_blue")
    assert res_flat.passed is False

    # 2. Rich multi-hue spectrum MUST pass assert_canvas_not_blank & detect multiple hue buckets
    yy, xx = np.mgrid[0:200, 0:300].astype(np.float32)
    rainbow = np.zeros((200, 300, 3), dtype=np.uint8)
    rainbow[:, :, 0] = np.clip(128 + 120 * np.sin(xx / 35.0), 0, 255).astype(np.uint8)
    rainbow[:, :, 1] = np.clip(128 + 120 * np.sin(xx / 35.0 + 2.1), 0, 255).astype(np.uint8)
    rainbow[:, :, 2] = np.clip(128 + 120 * np.sin(xx / 35.0 + 4.2), 0, 255).astype(np.uint8)
    rainbow_png = _png_from_rgb(rainbow)
    res_rich = assert_canvas_not_blank(rainbow_png, label="rainbow")
    assert res_rich.passed is True
    m_rich = analyze_image_metrics(rainbow_png)
    assert m_rich.distinct_hue_buckets >= 6 and m_rich.vivid_color_pixel_ratio >= 0.5

    # 3. Pairwise distinctness catches identical images and passes genuinely different ones
    assert assert_modes_visually_distinct(rainbow_png, rainbow_png, "a", "b").passed is False
    assert compute_image_rms_diff(rainbow_png, _png_from_rgb(flat_blue)) > 30.0
    assert assert_modes_visually_distinct(rainbow_png, _png_from_rgb(flat_blue), "rainbow", "flat").passed is True

    # 4. Red OLED night-watch detector catches dark red-dominant screenshots
    red_oled = np.full((200, 300, 3), [130, 12, 10], dtype=np.uint8)
    m_red = analyze_image_metrics(_png_from_rgb(red_oled), crop_box=(0.0, 0.0, 1.0, 1.0))
    assert m_red.red_dominance_ratio > 0.9

    # 4b. Dark forest-green (#283d32) & midnight-navy (#0d1033) PR #98 slab guards
    dark_forest = np.full((200, 300, 3), [40, 61, 50], dtype=np.uint8)
    assert assert_no_dark_relief_slab(_png_from_rgb(dark_forest), label="dark_forest").passed is False
    midnight_ocean = np.full((200, 300, 3), [13, 16, 51], dtype=np.uint8)
    assert assert_no_dark_relief_slab(_png_from_rgb(midnight_ocean), label="midnight_ocean").passed is False
    bright_daylight = np.full((200, 300, 3), [212, 224, 198], dtype=np.uint8)
    assert assert_no_dark_relief_slab(_png_from_rgb(bright_daylight), label="bright_daylight", min_luma_mean=95.0).passed is True

    # 5. Canonical z-order catches buried marine bathymetry relief under water fills
    buried_layers = [
        {"id": "bg-dark", "idx": 0},
        {"id": "terrazim-relief-layer", "idx": 1},
        {"id": "terrazim-marine-relief-layer", "idx": 2},
        {"id": "terrazim-imagery-layer", "idx": 3},
        {"id": "streetzim-mvt-water", "idx": 4},
        {"id": "streetzim-mvt-roads", "idx": 5},
        {"id": "terrazim-marine-depth-contours", "idx": 6},
    ]
    res_buried = assert_canonical_layer_zorder(buried_layers, mode_name="marine", has_marine=True)
    assert res_buried.passed is False
    assert "marine_relief" in res_buried.detail

    good_layers = [
        {"id": "bg-dark", "idx": 0},
        {"id": "terrazim-relief-layer", "idx": 1},
        {"id": "terrazim-imagery-layer", "idx": 2},
        {"id": "terrazim-hydro-waterbody-fill", "idx": 3},
        {"id": "streetzim-mvt-water", "idx": 4},
        {"id": "terrazim-marine-fill", "idx": 5},
        {"id": "terrazim-marine-relief-layer", "idx": 6},
        {"id": "streetzim-mvt-roads", "idx": 7},
        {"id": "terrazim-marine-depth-contours", "idx": 8},
        {"id": "terrazim-marine-soundings", "idx": 9},
        {"id": "nosignal-coverage-outlines-line", "idx": 10},
    ]
    res_good = assert_canonical_layer_zorder(good_layers, mode_name="marine", has_marine=True)
    assert res_good.passed is True


def test_visual_qa_html_report_generation(tmp_path: Path) -> None:
    """Verify self-contained HTML contact-sheet gallery and companion JSON report generation."""
    arr = np.full((120, 180, 3), [80, 140, 190], dtype=np.uint8)
    arr[20:100, 40:140] = [210, 160, 70]
    png = _png_from_rgb(arr)
    shot = tmp_path / "vqa_sample.png"
    shot.write_bytes(png)

    res = ScenarioResult(
        scenario_id="sample_marine",
        title="Marine Sample",
        caption="Sample vivid bathymetry card",
        mode="marine",
        viewport=(1440, 900),
        screenshot_path=shot,
        screenshot_bytes=png,
        assertions=[AssertionResult("canvas_not_blank", True, "entropy=2.40b")],
        extra_metrics={"entropy": "2.40b", "layers": 14},
    )
    out_html = write_html_report(
        [res],
        tmp_path / "visual_qa_report.html",
        suite_meta={"dataset": "unit_test"},
        global_assertions=[AssertionResult("distinct:a_vs_b", True, "rms_diff=42.1")],
    )
    assert out_html.is_file()
    html_text = out_html.read_text(encoding="utf-8")
    assert "ALL PASS" in html_text
    assert "data:image/png;base64," in html_text
    assert "Sample vivid bathymetry card" in html_text
    assert out_html.with_suffix(".json").is_file()


def test_visual_look_and_feel_desktop_e2e(tmp_path: Path) -> None:
    """End-to-end Playwright Visual & Look-and-Feel QA across all 5 modes, Day-mode guard,
    canonical z-order, layout overlap checks, Download Drawer telemetry, and live hot-reload."""
    pytest.importorskip("playwright.sync_api")
    if _find_nosignalmesh_node() is None:
        pytest.skip("Compiled nosignalmesh-node binary not found (set NOSIGNALMESH_NODE_BIN).")

    real_dir_raw = os.environ.get("NOSIGNAL_REAL_ZIMS_DIR", "").strip()
    real_dir = Path(real_dir_raw) if real_dir_raw else None

    out_dir_raw = os.environ.get("NOSIGNAL_VISUAL_QA_OUT_DIR", "").strip()
    out_dir = Path(out_dir_raw) if out_dir_raw else (tmp_path / "visual_qa_report")

    results, globals_, report_path = run_visual_qa_suite(
        tmp_path,
        out_dir=out_dir,
        real_zims_dir=real_dir,
    )
    assert report_path is not None and report_path.is_file()

    failures = [a for r in results for a in r.assertions if not a.passed] + [
        a for a in globals_ if not a.passed
    ]
    assert not failures, (
        f"Visual & Look-and-Feel QA failed ({len(failures)} assertions; report={report_path}):\n"
        + "\n".join(f"  - [{a.name}] {a.detail}" for a in failures)
    )
