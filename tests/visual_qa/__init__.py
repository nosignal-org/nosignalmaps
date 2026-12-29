"""Extensible Playwright Visual & Look-and-Feel QA Harness for NoSignalMaps.

Focuses on what the user actually sees and experiences (pixel color/entropy/distinctness,
Day-mode chrome guard, vivid S-102 bathymetry spectrum, Satellite Imagery visibility,
Topo Contours & Coord/MGRS Grid, canonical MapLibre layer z-order, zero UI overlaps across
viewports, live Download Drawer telemetry, and live ZimRegistry hot-reload) rather than
brittle menu text assertions.
"""

from tests.visual_qa.assertions import (
    AssertionResult,
    ImageMetrics,
    analyze_image_metrics,
    assert_canonical_layer_zorder,
    assert_canvas_not_blank,
    assert_color_relief_visibility,
    assert_day_mode_guard,
    assert_download_telemetry_and_hot_reload,
    assert_mobile_ui_parity,
    assert_modes_visually_distinct,
    assert_no_dark_relief_slab,
    assert_satellite_imagery_visible,
    assert_standalone_ui_zims_v623,
    assert_topo_contours_and_grid,
    assert_vivid_bathymetry_spectrum,
    assert_zero_ui_overlap,
    compute_image_rms_diff,
)
from tests.visual_qa.report import ScenarioResult, write_html_report
from tests.visual_qa.scenarios import (
    DEFAULT_SCENARIOS,
    VisualScenario,
    run_visual_qa_suite,
    stage_visual_qa_zims,
)

__all__ = [
    "AssertionResult",
    "DEFAULT_SCENARIOS",
    "ImageMetrics",
    "ScenarioResult",
    "VisualScenario",
    "analyze_image_metrics",
    "assert_canonical_layer_zorder",
    "assert_canvas_not_blank",
    "assert_color_relief_visibility",
    "assert_day_mode_guard",
    "assert_download_telemetry_and_hot_reload",
    "assert_mobile_ui_parity",
    "assert_modes_visually_distinct",
    "assert_no_dark_relief_slab",
    "assert_satellite_imagery_visible",
    "assert_standalone_ui_zims_v623",
    "assert_topo_contours_and_grid",
    "assert_vivid_bathymetry_spectrum",
    "assert_zero_ui_overlap",
    "compute_image_rms_diff",
    "run_visual_qa_suite",
    "stage_visual_qa_zims",
    "write_html_report",
]
