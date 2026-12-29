"""Reusable Playwright Visual & Look-and-Feel Assertion Primitives.

Every check returns a structured `AssertionResult` (passed, name, detail, metrics) so
callers can both assert strictly in pytest AND record rich diagnostics into the HTML
Visual Review Gallery (`tests/visual_qa/report.py`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import io
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class ImageMetrics:
    """Pixel-level visual metrics extracted from a screenshot or map-canvas crop."""

    width: int
    height: int
    luminance_mean: float
    luminance_std: float
    entropy_bits: float
    distinct_rgb_buckets: int
    distinct_hue_buckets: int
    mean_rgb: tuple[float, float, float]
    red_dominance_ratio: float
    vivid_color_pixel_ratio: float
    mint_cyan_washout_ratio: float
    dark_forest_slab_ratio: float = 0.0
    midnight_ocean_slab_ratio: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "luminance_mean": round(self.luminance_mean, 2),
            "luminance_std": round(self.luminance_std, 2),
            "entropy_bits": round(self.entropy_bits, 2),
            "distinct_rgb_buckets": self.distinct_rgb_buckets,
            "distinct_hue_buckets": self.distinct_hue_buckets,
            "mean_rgb": [round(v, 1) for v in self.mean_rgb],
            "red_dominance_ratio": round(self.red_dominance_ratio, 4),
            "vivid_color_pixel_ratio": round(self.vivid_color_pixel_ratio, 4),
            "mint_cyan_washout_ratio": round(self.mint_cyan_washout_ratio, 4),
            "dark_forest_slab_ratio": round(self.dark_forest_slab_ratio, 4),
            "midnight_ocean_slab_ratio": round(self.midnight_ocean_slab_ratio, 4),
        }


@dataclass
class AssertionResult:
    """Structured outcome of a single visual or layout check."""

    name: str
    passed: bool
    detail: str
    metrics: dict[str, Any] = field(default_factory=dict)

    def raise_if_failed(self) -> None:
        if not self.passed:
            raise AssertionError(f"[{self.name}] {self.detail} (metrics={self.metrics})")


def _decode_rgb_array(
    png_bytes: bytes,
    crop_box: tuple[float, float, float, float] | None = None,
) -> np.ndarray:
    """Decode PNG bytes to an HxWx3 uint8 RGB numpy array.

    `crop_box` accepts fractional `(x0, y0, x1, y1)` in `[0.0, 1.0]` so callers can
    inspect the central map canvas without top/bottom chrome affecting color statistics.
    """
    with Image.open(io.BytesIO(png_bytes)) as img:
        rgb = img.convert("RGB")
        if crop_box is not None:
            w, h = rgb.size
            x0 = max(0, min(w - 1, int(round(crop_box[0] * w))))
            y0 = max(0, min(h - 1, int(round(crop_box[1] * h))))
            x1 = max(x0 + 1, min(w, int(round(crop_box[2] * w))))
            y1 = max(y0 + 1, min(h, int(round(crop_box[3] * h))))
            rgb = rgb.crop((x0, y0, x1, y1))
        return np.asarray(rgb, dtype=np.uint8)


def analyze_image_metrics(
    png_bytes: bytes,
    crop_box: tuple[float, float, float, float] | None = (0.06, 0.10, 0.90, 0.86),
) -> ImageMetrics:
    """Compute luminance, entropy, RGB/hue bucket richness, and washout ratios."""
    arr = _decode_rgb_array(png_bytes, crop_box=crop_box)
    h, w, _ = arr.shape
    f = arr.astype(np.float32)
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]

    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    luma_mean = float(np.mean(luma))
    luma_std = float(np.std(luma))

    hist, _ = np.histogram(luma, bins=64, range=(0.0, 256.0))
    probs = hist[hist > 0].astype(np.float64) / float(h * w)
    entropy_bits = float(-np.sum(probs * np.log2(probs)))

    # Quantize RGB into 16x16x16 bins to measure distinct color richness
    q_rgb = ((arr[:, :, 0] >> 4).astype(np.uint16) << 8) | (
        (arr[:, :, 1] >> 4).astype(np.uint16) << 4
    ) | (arr[:, :, 2] >> 4).astype(np.uint16)
    distinct_rgb_buckets = int(np.unique(q_rgb).size)

    # Compute HSV saturation & hue buckets on colorful pixels (sat >= 0.22, val >= 0.15)
    cmax = np.maximum(np.maximum(r, g), b) / 255.0
    cmin = np.minimum(np.minimum(r, g), b) / 255.0
    delta = cmax - cmin
    sat = np.where(cmax > 1e-5, delta / np.maximum(cmax, 1e-5), 0.0)
    vivid_mask = (sat >= 0.24) & (cmax >= 0.16)
    vivid_ratio = float(np.mean(vivid_mask))

    if np.any(vivid_mask):
        rr = r[vivid_mask] / 255.0
        gg = g[vivid_mask] / 255.0
        bb = b[vivid_mask] / 255.0
        mx = cmax[vivid_mask]
        dl = np.maximum(delta[vivid_mask], 1e-5)
        hue = np.zeros_like(mx)
        m_r = mx == rr
        m_g = (~m_r) & (mx == gg)
        m_b = (~m_r) & (~m_g)
        hue[m_r] = ((gg[m_r] - bb[m_r]) / dl[m_r]) % 6.0
        hue[m_g] = ((bb[m_g] - rr[m_g]) / dl[m_g]) + 2.0
        hue[m_b] = ((rr[m_b] - gg[m_b]) / dl[m_b]) + 4.0
        hue_deg = (hue * 60.0) % 360.0
        # 24 hue buckets (15 deg each), require >= 0.15% of total pixels per bucket to ignore anti-aliasing noise
        hue_bins = np.floor(hue_deg / 15.0).astype(np.int32)
        counts = np.bincount(hue_bins, minlength=24)
        min_px = max(12, int(h * w * 0.0015))
        distinct_hue_buckets = int(np.sum(counts >= min_px))
    else:
        distinct_hue_buckets = 0

    # Red OLED / night-watch detector: dark pixels where red strongly dominates green & blue
    red_dom_mask = (r > 55.0) & (r > g * 1.65 + 18.0) & (r > b * 1.65 + 18.0)
    red_dominance_ratio = float(np.mean(red_dom_mask))

    # Mint-green / cyan terrain relief washout detector
    mint_mask = (g > 155.0) & (g > r * 1.18 + 12.0) & (b > 110.0) & (sat >= 0.20)
    mint_cyan_washout_ratio = float(np.mean(mint_mask))

    # Opaque dark forest-green (#283d32) relief slab detector (PR #98 regression guard)
    dark_forest_mask = (r >= 18.0) & (r <= 62.0) & (g >= 35.0) & (g <= 84.0) & (b >= 24.0) & (b <= 70.0) & (g >= r + 6.0) & (luma <= 76.0)
    dark_forest_slab_ratio = float(np.mean(dark_forest_mask))

    # Pitch-black / midnight-navy (#0d1033) global marine ocean box detector (PR #98 regression guard)
    midnight_ocean_mask = (r <= 34.0) & (g <= 38.0) & (b >= 20.0) & (b <= 78.0) & (b >= r + 8.0) & (luma <= 42.0)
    midnight_ocean_slab_ratio = float(np.mean(midnight_ocean_mask))

    return ImageMetrics(
        width=w,
        height=h,
        luminance_mean=luma_mean,
        luminance_std=luma_std,
        entropy_bits=entropy_bits,
        distinct_rgb_buckets=distinct_rgb_buckets,
        distinct_hue_buckets=distinct_hue_buckets,
        mean_rgb=(float(np.mean(r)), float(np.mean(g)), float(np.mean(b))),
        red_dominance_ratio=red_dominance_ratio,
        vivid_color_pixel_ratio=vivid_ratio,
        mint_cyan_washout_ratio=mint_cyan_washout_ratio,
        dark_forest_slab_ratio=dark_forest_slab_ratio,
        midnight_ocean_slab_ratio=midnight_ocean_slab_ratio,
    )


def compute_image_rms_diff(
    png_a: bytes,
    png_b: bytes,
    crop_box: tuple[float, float, float, float] | None = (0.06, 0.10, 0.90, 0.86),
) -> float:
    """Compute per-channel RGB Root-Mean-Square pixel difference between two screenshots."""
    a = _decode_rgb_array(png_a, crop_box=crop_box).astype(np.float32)
    b = _decode_rgb_array(png_b, crop_box=crop_box).astype(np.float32)
    if a.shape != b.shape:
        with Image.open(io.BytesIO(png_b)) as ib:
            b = np.asarray(ib.convert("RGB").resize((a.shape[1], a.shape[0])), dtype=np.float32)
    diff = a - b
    return float(math.sqrt(float(np.mean(diff * diff))))


def assert_canvas_not_blank(
    png_bytes: bytes,
    *,
    label: str,
    min_entropy: float = 0.85,
    min_luma_std: float = 3.0,
    min_rgb_buckets: int = 8,
    crop_box: tuple[float, float, float, float] | None = (0.06, 0.10, 0.90, 0.86),
) -> AssertionResult:
    """Assert rendered map viewport is NOT blank, black, flat, or single-color."""
    m = analyze_image_metrics(png_bytes, crop_box=crop_box)
    ok = (
        m.entropy_bits >= min_entropy
        and m.luminance_std >= min_luma_std
        and m.distinct_rgb_buckets >= min_rgb_buckets
    )
    detail = (
        f"{label}: entropy={m.entropy_bits:.2f}b (min {min_entropy}), "
        f"luma_std={m.luminance_std:.1f} (min {min_luma_std}), "
        f"rgb_buckets={m.distinct_rgb_buckets} (min {min_rgb_buckets})"
    )
    return AssertionResult(name=f"canvas_not_blank:{label}", passed=ok, detail=detail, metrics=m.to_dict())


def assert_modes_visually_distinct(
    png_a: bytes,
    png_b: bytes,
    name_a: str,
    name_b: str,
    *,
    min_rms: float = 3.5,
    crop_box: tuple[float, float, float, float] | None = (0.06, 0.10, 0.90, 0.86),
) -> AssertionResult:
    """Assert two rendered view modes look genuinely distinct in pixel color/geometry."""
    rms = compute_image_rms_diff(png_a, png_b, crop_box=crop_box)
    ma = analyze_image_metrics(png_a, crop_box=crop_box)
    mb = analyze_image_metrics(png_b, crop_box=crop_box)
    mean_rgb_delta = math.sqrt(sum((x - y) ** 2 for x, y in zip(ma.mean_rgb, mb.mean_rgb)))
    ok = rms >= min_rms
    detail = (
        f"{name_a} vs {name_b}: rms_diff={rms:.2f} (min {min_rms}), "
        f"mean_rgb_delta={mean_rgb_delta:.1f}, hue_buckets={ma.distinct_hue_buckets}->{mb.distinct_hue_buckets}"
    )
    return AssertionResult(
        name=f"distinct:{name_a}_vs_{name_b}",
        passed=ok,
        detail=detail,
        metrics={
            "rms_diff": round(rms, 2),
            "mean_rgb_delta": round(mean_rgb_delta, 2),
            "hue_buckets_a": ma.distinct_hue_buckets,
            "hue_buckets_b": mb.distinct_hue_buckets,
        },
    )


def assert_day_mode_guard(
    page: Any,
    map_frame: Any,
    png_bytes: bytes,
    *,
    context_label: str,
    max_red_dominance: float = 0.25,
) -> AssertionResult:
    """Assert neither the Desktop shell nor the viewer jumped into Red OLED / Night mode."""
    shell_state = page.evaluate(
        """() => ({
            bodyClass: document.body.className || '',
            dataTheme: document.body.getAttribute('data-theme') || document.documentElement.getAttribute('data-theme') || '',
        })"""
    )
    viewer_state = map_frame.evaluate(
        """() => {
            const b = document.body;
            const nightEl = document.getElementById('toggle-night-mode');
            const hud = document.getElementById('ui-profile-hud');
            const hudBg = hud && !hud.hidden ? getComputedStyle(hud).backgroundColor : '';
            return {
                bodyClass: b.className || '',
                dataTheme: b.getAttribute('data-theme') || document.documentElement.getAttribute('data-theme') || '',
                dataOled: b.getAttribute('data-oled') || '',
                dataUiProfile: b.getAttribute('data-ui-profile') || '',
                nightChecked: nightEl ? Boolean(nightEl.checked) : false,
                hudBg,
            };
        }"""
    )
    metrics = analyze_image_metrics(png_bytes, crop_box=(0.0, 0.0, 1.0, 1.0))

    bad_tokens = ("theme-red-light", "red-light", "theme-night", "oled-night")
    v_cls = str(viewer_state.get("bodyClass", "")).lower()
    s_cls = str(shell_state.get("bodyClass", "")).lower()
    v_theme = str(viewer_state.get("dataTheme", "")).lower()
    v_oled = str(viewer_state.get("dataOled", "")).lower()

    forced_night = (
        any(tok in v_cls for tok in bad_tokens)
        or any(tok in s_cls for tok in bad_tokens)
        or v_theme in ("red-light", "night", "dark-red")
        or v_oled == "true"
        or bool(viewer_state.get("nightChecked"))
    )
    pixel_red_oled = metrics.red_dominance_ratio > max_red_dominance and metrics.luminance_mean < 60.0

    ok = (not forced_night) and (not pixel_red_oled)
    detail = (
        f"{context_label}: dataTheme={v_theme!r}, dataOled={v_oled!r}, "
        f"profile={viewer_state.get('dataUiProfile')!r}, red_dom={metrics.red_dominance_ratio:.3f}, "
        f"luma_mean={metrics.luminance_mean:.1f}"
    )
    return AssertionResult(
        name=f"day_mode_guard:{context_label}",
        passed=ok,
        detail=detail,
        metrics={
            "viewer_state": viewer_state,
            "shell_state": shell_state,
            "red_dominance_ratio": round(metrics.red_dominance_ratio, 4),
            "luminance_mean": round(metrics.luminance_mean, 2),
        },
    )


def assert_vivid_bathymetry_spectrum(
    png_bytes: bytes,
    map_frame: Any,
    *,
    label: str = "marine_s102_bathymetry",
    crop_box: tuple[float, float, float, float] | None = (0.08, 0.12, 0.84, 0.84),
    require_enc_features: bool = True,
    min_hue_buckets: int = 2,
    min_vivid_ratio: float = 0.08,
) -> AssertionResult:
    """Assert vivid multi-hue S-102 bathymetry (NOT flat monochrome teal) + rendered ENC contours/soundings."""
    m = analyze_image_metrics(png_bytes, crop_box=crop_box)
    dom = map_frame.evaluate(
        """() => {
            const mp = window.__TERRAZIM_DEMO__?.map;
            if (!mp) return { ready: false };
            const layers = (mp.getStyle()?.layers || []).map((l, idx) => ({
                id: l.id,
                idx,
                vis: (() => { try { return mp.getLayoutProperty(l.id, 'visibility') || 'visible'; } catch { return 'visible'; } })(),
            }));
            const marineRelief = layers.find(l => l.id === 'terrazim-marine-relief-layer') || null;
            const contourLayers = layers.filter(l => l.id.includes('marine') && l.id.includes('depth-contour') && l.vis === 'visible').map(l => l.id);
            const soundingLayers = layers.filter(l => l.id.includes('marine') && l.id.includes('sounding') && l.vis === 'visible').map(l => l.id);
            let contourFeatCount = 0;
            let soundingFeatCount = 0;
            try {
                if (contourLayers.length) contourFeatCount = mp.queryRenderedFeatures({ layers: contourLayers }).length;
            } catch {}
            try {
                if (soundingLayers.length) soundingFeatCount = mp.queryRenderedFeatures({ layers: soundingLayers }).length;
            } catch {}
            return {
                ready: true,
                marineRelief,
                contourLayers,
                soundingLayers,
                contourFeatCount,
                soundingFeatCount,
            };
        }"""
    )
    relief_vis = bool(dom.get("marineRelief") and dom["marineRelief"].get("vis") == "visible")
    has_enc_layers = bool(dom.get("contourLayers") or dom.get("soundingLayers"))
    enc_rendered = (dom.get("contourFeatCount", 0) + dom.get("soundingFeatCount", 0)) > 0
    vivid_ok = m.distinct_hue_buckets >= min_hue_buckets and m.vivid_color_pixel_ratio >= min_vivid_ratio

    ok = relief_vis and vivid_ok and (not require_enc_features or (has_enc_layers and enc_rendered))
    detail = (
        f"{label}: relief_vis={relief_vis}, hue_buckets={m.distinct_hue_buckets} (min {min_hue_buckets}), "
        f"vivid_ratio={m.vivid_color_pixel_ratio:.3f} (min {min_vivid_ratio}), "
        f"enc_contours={dom.get('contourFeatCount', 0)} ({len(dom.get('contourLayers', []))} lyrs), "
        f"enc_soundings={dom.get('soundingFeatCount', 0)} ({len(dom.get('soundingLayers', []))} lyrs)"
    )
    return AssertionResult(
        name=f"vivid_bathymetry:{label}",
        passed=ok,
        detail=detail,
        metrics={"image": m.to_dict(), "dom": dom},
    )


def assert_satellite_imagery_visible(
    png_bytes: bytes,
    map_frame: Any,
    *,
    imagery_http_200_count: int,
    label: str = "3d_hybrid_satellite",
    crop_box: tuple[float, float, float, float] | None = (0.08, 0.14, 0.88, 0.84),
    max_mint_washout: float = 0.35,
) -> AssertionResult:
    """Assert Satellite Imagery loaded (HTTP 200), opaque >= 0.9, relief hidden, and zero mint-green washout."""
    m = analyze_image_metrics(png_bytes, crop_box=crop_box)
    dom = map_frame.evaluate(
        """() => {
            const mp = window.__TERRAZIM_DEMO__?.map;
            if (!mp) return { ready: false };
            const layers = (mp.getStyle()?.layers || []).map((l, idx) => {
                let vis = 'visible';
                let opacity = null;
                try { vis = mp.getLayoutProperty(l.id, 'visibility') || 'visible'; } catch {}
                try { if (l.type === 'raster') opacity = mp.getPaintProperty(l.id, 'raster-opacity'); } catch {}
                return { id: l.id, idx, vis, opacity };
            });
            const imagery = layers.filter(l => l.id === 'terrazim-imagery-layer' || l.id.startsWith('terrazim-imagery-layer-'));
            const relief = layers.find(l => l.id === 'terrazim-relief-layer') || null;
            const colorRelief = layers.find(l => l.id === 'terrazim-color-relief-layer') || null;
            const streets = layers.filter(l => l.id.startsWith('streetzim') && !l.id.startsWith('streetzim-poi'));
            return { ready: true, imagery, relief, colorRelief, streetsCount: streets.length, minStreetIdx: streets.length ? Math.min(...streets.map(s => s.idx)) : null };
        }"""
    )
    vis_imgs = [l for l in dom.get("imagery", []) if l.get("vis") == "visible"]
    opacity_ok = bool(vis_imgs) and all(
        l.get("opacity") is None or float(l["opacity"]) >= 0.9 for l in vis_imgs
    )
    relief = dom.get("relief")
    color_relief = dom.get("colorRelief")
    # Strictly require BOTH hillshade AND GPU color-relief layers hidden under 3D Hybrid imagery
    # (prevents wasted GPU pass and opaque #283d32 slab bleed-through outside slice edges).
    relief_hidden = (relief is None or relief.get("vis") == "none") and (
        color_relief is None or color_relief.get("vis") == "none"
    )
    zorder_ok = True
    if vis_imgs and relief is not None:
        zorder_ok = zorder_ok and (relief["idx"] < min(l["idx"] for l in vis_imgs))
    if vis_imgs and color_relief is not None:
        zorder_ok = zorder_ok and (color_relief["idx"] < min(l["idx"] for l in vis_imgs))
    if vis_imgs and dom.get("minStreetIdx") is not None:
        zorder_ok = zorder_ok and (max(l["idx"] for l in vis_imgs) < dom["minStreetIdx"])
    washout_ok = m.mint_cyan_washout_ratio <= max_mint_washout

    ok = (
        imagery_http_200_count > 0
        and opacity_ok
        and relief_hidden
        and zorder_ok
        and washout_ok
        and m.distinct_rgb_buckets >= 16
    )
    detail = (
        f"{label}: http_200_tiles={imagery_http_200_count}, vis_img_layers={len(vis_imgs)}, "
        f"opacity_ok={opacity_ok}, relief_hidden={relief_hidden}, zorder_ok={zorder_ok}, "
        f"mint_washout={m.mint_cyan_washout_ratio:.3f}, rgb_buckets={m.distinct_rgb_buckets}"
    )
    return AssertionResult(
        name=f"satellite_imagery:{label}",
        passed=ok,
        detail=detail,
        metrics={"image": m.to_dict(), "dom": dom, "imagery_http_200_count": imagery_http_200_count},
    )


def assert_topo_contours_and_grid(
    map_frame: Any,
    *,
    toggle_grid: bool = True,
    require_contour_features: bool = False,
) -> AssertionResult:
    """Assert `terrazim-contours*` vector contour layers are visible in Topo and Coord/MGRS grid toggles cleanly."""
    before = map_frame.evaluate(
        """() => {
            const mp = window.__TERRAZIM_DEMO__?.map;
            if (!mp) return { ready: false };
            const layers = (mp.getStyle()?.layers || []).map(l => ({
                id: l.id,
                vis: (() => { try { return mp.getLayoutProperty(l.id, 'visibility') || 'visible'; } catch { return 'visible'; } })(),
            }));
            const contourLyrs = layers.filter(l => l.id.includes('contour') && !l.id.includes('marine'));
            const visContourIds = contourLyrs.filter(l => l.vis === 'visible').map(l => l.id);
            let contourFeats = 0;
            try {
                if (visContourIds.length) contourFeats = mp.queryRenderedFeatures({ layers: visContourIds }).length;
            } catch {}
            const toggleContours = document.querySelector('#toggle-topo-contours, [data-testid="toggle-topo-contours"]');
            const toggleGrid = document.querySelector('#toggle-coord-grid, [data-testid="toggle-coord-grid"]');
            return {
                ready: true,
                contourLyrs,
                visContourIds,
                contourFeats,
                hasContoursToggle: Boolean(toggleContours),
                contoursChecked: toggleContours ? Boolean(toggleContours.checked) : null,
                hasGridToggle: Boolean(toggleGrid),
                gridCheckedBefore: toggleGrid ? Boolean(toggleGrid.checked) : null,
            };
        }"""
    )

    grid_after: dict[str, Any] = {}
    if toggle_grid and before.get("hasGridToggle"):
        map_frame.evaluate(
            """() => {
                const el = document.querySelector('#toggle-coord-grid, [data-testid="toggle-coord-grid"]');
                if (el && !el.checked) {
                    el.checked = true;
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                }
            }"""
        )
        map_frame.wait_for_timeout(450)
        grid_after = map_frame.evaluate(
            """() => {
                const mp = window.__TERRAZIM_DEMO__?.map;
                const layers = (mp?.getStyle()?.layers || []).map(l => ({
                    id: l.id,
                    vis: (() => { try { return mp.getLayoutProperty(l.id, 'visibility') || 'visible'; } catch { return 'visible'; } })(),
                }));
                const gridLyrs = layers.filter(l => l.id.includes('coord-grid') || l.id.includes('mgrs-grid'));
                const visGridIds = gridLyrs.filter(l => l.vis === 'visible').map(l => l.id);
                let gridFeats = 0;
                try {
                    if (visGridIds.length) gridFeats = mp.queryRenderedFeatures({ layers: visGridIds }).length;
                } catch {}
                return { gridLyrs, visGridIds, gridFeats };
            }"""
        )
        # Restore grid toggle off so subsequent screenshots remain clean
        map_frame.evaluate(
            """() => {
                const el = document.querySelector('#toggle-coord-grid, [data-testid="toggle-coord-grid"]');
                if (el && el.checked) {
                    el.checked = false;
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                }
            }"""
        )
        map_frame.wait_for_timeout(200)

    contours_ok = len(before.get("visContourIds", [])) >= 1 and (
        not require_contour_features or before.get("contourFeats", 0) > 0
    )
    grid_ok = (not toggle_grid) or (
        before.get("hasGridToggle") and len(grid_after.get("visGridIds", [])) >= 1
    )
    ok = contours_ok and grid_ok
    detail = (
        f"topo_contours={before.get('visContourIds', [])} (feats={before.get('contourFeats', 0)}), "
        f"toggles=(contours:{before.get('hasContoursToggle')}, grid:{before.get('hasGridToggle')}), "
        f"grid_visible={grid_after.get('visGridIds', [])} (feats={grid_after.get('gridFeats', 0)})"
    )
    return AssertionResult(
        name="topo_contours_and_grid",
        passed=ok,
        detail=detail,
        metrics={"before": before, "grid_after": grid_after},
    )


def _rects_overlap(a: dict[str, float], b: dict[str, float], margin: float = 2.0) -> bool:
    return not (
        a["right"] <= b["left"] + margin
        or b["right"] <= a["left"] + margin
        or a["bottom"] <= b["top"] + margin
        or b["bottom"] <= a["top"] + margin
    )


def assert_zero_ui_overlap(
    page: Any,
    map_frame: Any,
    *,
    viewport_label: str,
) -> AssertionResult:
    """Verify zero illegal overlaps & zero clipped chrome controls across shell + viewer."""
    shell_boxes = page.evaluate(
        """() => {
            const vw = window.innerWidth;
            const vh = window.innerHeight;
            const grab = (name, sel) => {
                const el = document.querySelector(sel);
                if (!el) return null;
                const st = getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') < 0.05) return null;
                const r = el.getBoundingClientRect();
                if (r.width < 2 || r.height < 2) return null;
                return { name, left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
            };
            const mapFrameEl = document.getElementById('map-frame');
            const fr = mapFrameEl ? mapFrameEl.getBoundingClientRect() : { left: 0, top: 0 };
            return {
                vw,
                vh,
                frameOffset: { left: fr.left, top: fr.top },
                boxes: [
                    grab('floating-search-bar', '#floating-search-bar, [data-testid="floating-search-bar"]'),
                    grab('icon-rail', '#icon-rail, [data-testid="icon-rail"]'),
                    grab('view-mode-dock', '#view-mode-dock, [data-testid="view-mode-dock"]'),
                    grab('download-drawer', '#download-drawer:not(.hidden)'),
                    grab('mesh-drawer', '#mesh-drawer:not(.hidden)'),
                ].filter(Boolean),
            };
        }"""
    )

    off_x = float(shell_boxes["frameOffset"]["left"])
    off_y = float(shell_boxes["frameOffset"]["top"])

    viewer_boxes = map_frame.evaluate(
        """() => {
            const grab = (name, sel) => {
                const el = document.querySelector(sel);
                if (!el || el.hidden) return null;
                if (el.classList.contains('collapsed')) return null;
                const st = getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') < 0.05) return null;
                const r = el.getBoundingClientRect();
                if (r.width < 2 || r.height < 2 || r.right <= 0) return null;
                return { name, left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
            };
            return [
                grab('layers-sidebar', '#sidebar'),
                grab('ui-profile-hud', '#ui-profile-hud, [data-testid="ui-profile-hud"]'),
                grab('telemetry-bar', '#telemetry-bar, [data-testid="telemetry-bar"]'),
            ].filter(Boolean);
        }"""
    )

    boxes: dict[str, dict[str, float]] = {}
    for b in shell_boxes["boxes"]:
        boxes[b["name"]] = b
    for b in viewer_boxes:
        boxes[b["name"]] = {
            **b,
            "left": b["left"] + off_x,
            "right": b["right"] + off_x,
            "top": b["top"] + off_y,
            "bottom": b["bottom"] + off_y,
        }

    vw, vh = float(shell_boxes["vw"]), float(shell_boxes["vh"])
    clipped: list[str] = []
    for name, b in boxes.items():
        if b["left"] < -2 or b["top"] < -2 or b["right"] > vw + 2 or b["bottom"] > vh + 2:
            clipped.append(f"{name}({b['left']:.0f},{b['top']:.0f},{b['right']:.0f},{b['bottom']:.0f} vs {vw:.0f}x{vh:.0f})")

    forbidden_pairs = [
        ("floating-search-bar", "icon-rail"),
        ("floating-search-bar", "ui-profile-hud"),
        ("floating-search-bar", "download-progress-pill"),
        ("ui-profile-hud", "icon-rail"),
        ("ui-profile-hud", "view-mode-dock"),
        ("icon-rail", "view-mode-dock"),
        ("view-mode-dock", "download-drawer"),
        ("view-mode-dock", "mesh-drawer"),
        ("layers-sidebar", "icon-rail"),
        ("layers-sidebar", "view-mode-dock"),
        ("layers-sidebar", "ui-profile-hud"),
    ]
    overlaps: list[str] = []
    for a_name, b_name in forbidden_pairs:
        if a_name in boxes and b_name in boxes:
            if _rects_overlap(boxes[a_name], boxes[b_name]):
                overlaps.append(f"{a_name}<->{b_name}")

    ok = not clipped and not overlaps
    detail = f"{viewport_label} ({int(vw)}x{int(vh)}): checked={sorted(boxes.keys())}, overlaps={overlaps}, clipped={clipped}"
    return AssertionResult(
        name=f"zero_ui_overlap:{viewport_label}",
        passed=ok,
        detail=detail,
        metrics={"viewport": [int(vw), int(vh)], "boxes": boxes, "overlaps": overlaps, "clipped": clipped},
    )


def assert_canonical_layer_zorder(
    layers: list[dict[str, Any]],
    *,
    mode_name: str,
    has_marine: bool = False,
) -> AssertionResult:
    """Verify strict bottom -> top MapLibre layer z-order invariants."""
    by_id = {l["id"]: int(l["idx"]) for l in layers}
    violations: list[str] = []

    relief_idx = by_id.get("terrazim-relief-layer")
    color_relief_idx = by_id.get("terrazim-color-relief-layer")
    marine_relief_idx = by_id.get("terrazim-marine-relief-layer")
    img_indices = [
        int(l["idx"])
        for l in layers
        if l["id"] == "terrazim-imagery-layer" or l["id"].startswith("terrazim-imagery-layer-")
    ]
    water_fill_indices = [
        int(l["idx"])
        for l in layers
        if (l["id"].startswith("streetzim") and l["id"].endswith("-water"))
        or l["id"] == "terrazim-hydro-waterbody-fill"
        or (l["id"].startswith("terrazim-marine-") and l["id"].endswith("-fill"))
        or l["id"] == "terrazim-marine-fill"
    ]
    street_road_indices = [
        int(l["idx"])
        for l in layers
        if l["id"].startswith("streetzim")
        and l["id"].endswith(("-roads-casing", "-roads", "-buildings"))
    ]
    street_all_indices = [
        int(l["idx"])
        for l in layers
        if l["id"].startswith("streetzim") and not l["id"].startswith("streetzim-poi")
    ]
    marine_overlay_indices = [
        int(l["idx"])
        for l in layers
        if l["id"].startswith("terrazim-marine-")
        and any(
            k in l["id"]
            for k in ("depth-contour", "sounding", "aton", "hazard", "route", "bridge", "place")
        )
    ]
    trail_indices = [int(l["idx"]) for l in layers if l["id"].startswith("terrazim-trails-")]
    cov_idx = by_id.get("nosignal-coverage-outlines-line")

    # 1. Relief (both hillshade & MapLibre 6.23 GPU color-relief) below imagery & streets
    if relief_idx is not None and img_indices and relief_idx >= min(img_indices):
        violations.append(f"relief({relief_idx}) >= imagery({img_indices})")
    if color_relief_idx is not None and img_indices and color_relief_idx >= min(img_indices):
        violations.append(f"color_relief({color_relief_idx}) >= imagery({img_indices})")
    if relief_idx is not None and street_all_indices and relief_idx >= min(street_all_indices):
        violations.append(f"relief({relief_idx}) >= streetzim({street_all_indices})")
    if color_relief_idx is not None and street_all_indices and color_relief_idx >= min(street_all_indices):
        violations.append(f"color_relief({color_relief_idx}) >= streetzim({street_all_indices})")

    # 2. Imagery strictly below streets
    if img_indices and street_all_indices and max(img_indices) >= min(street_all_indices):
        violations.append(f"imagery({img_indices}) >= streetzim({street_all_indices})")

    # 3. Hero S-102 Marine bathymetry strictly ABOVE all flat water fills & imagery,
    #    and strictly BELOW roads/buildings AND NOAA ENC depth contours/soundings!
    if has_marine and marine_relief_idx is not None:
        if water_fill_indices and marine_relief_idx <= max(water_fill_indices):
            violations.append(
                f"marine_relief({marine_relief_idx}) <= water_fills({water_fill_indices})"
            )
        if img_indices and marine_relief_idx <= max(img_indices):
            violations.append(
                f"marine_relief({marine_relief_idx}) <= imagery({img_indices})"
            )
        if street_road_indices and marine_relief_idx >= min(street_road_indices):
            violations.append(
                f"marine_relief({marine_relief_idx}) >= street_roads({street_road_indices})"
            )
        if marine_overlay_indices and marine_relief_idx >= min(marine_overlay_indices):
            violations.append(
                f"marine_relief({marine_relief_idx}) >= marine_enc_overlays({marine_overlay_indices})"
            )

    # 4. Trails above street MVT base & below coverage outlines
    if street_road_indices and trail_indices and max(street_road_indices) >= min(trail_indices):
        violations.append(f"street_roads({street_road_indices}) >= trails({trail_indices})")
    if cov_idx is not None and street_all_indices and max(street_all_indices) >= cov_idx:
        violations.append(f"streetzim({street_all_indices}) >= coverage({cov_idx})")

    ok = len(violations) == 0
    detail = (
        f"[{mode_name}] canonical z-order OK (layers={len(layers)}, marine_relief={marine_relief_idx})"
        if ok
        else f"[{mode_name}] Z-ORDER VIOLATIONS: {'; '.join(violations)}"
    )
    return AssertionResult(
        name=f"layer_zorder:{mode_name}",
        passed=ok,
        detail=detail,
        metrics={
            "total_layers": len(layers),
            "relief_idx": relief_idx,
            "marine_relief_idx": marine_relief_idx,
            "img_indices": img_indices,
            "water_fill_indices": water_fill_indices,
            "street_road_indices": street_road_indices,
            "marine_overlay_indices": marine_overlay_indices,
            "violations": violations,
        },
    )


def assert_download_telemetry_and_hot_reload(
    *,
    page: Any,
    node_base_url: str,
    zim_dir: Path,
    write_slice_fn: Any,
    raw_http_fn: Any,
    node_port: int,
) -> AssertionResult:
    """Verify BOTH:
    (a) Download Drawer live telemetry (`MB/s` speed, progress bar, `LAN mDNS` / `P2P Peers` / `R2 CDN` badges),
    (b) Overwriting a slice `.zim` on disk immediately serves the updated `map-config.json` & new tile
        with HTTP 200 (zero stale `ZimRegistry` cache, zero sidecar restart!).
    """
    # Part A: Live ZimRegistry overwrite hot-reload on a real running nosignalmesh-node!
    slice_name = "slice_nosignal_imagery_us_qa_hotreload_z13.zim"
    slice_id = slice_name[:-4]
    slice_path = zim_dir / slice_name
    tile_v1 = "tiles/imagery/13/2216/3436.webp"
    tile_v2 = "tiles/imagery/13/2217/3436.webp"

    write_slice_fn(
        slice_path,
        title="QA Hot-Reload Imagery v1",
        region="us-fl",
        bounds=[-83.0, 27.4, -82.3, 28.0],
        extra_entries={tile_v1: ("image/png", b"\x89PNG\r\n\x1a\nV1PAYLOAD")},
    )

    st_cfg1, _, body_cfg1 = raw_http_fn("127.0.0.1", node_port, "GET", f"/content/{slice_id}/map-config.json")
    st_t1, _, _ = raw_http_fn("127.0.0.1", node_port, "GET", f"/content/{slice_id}/{tile_v1}")
    st_t2_before, _, _ = raw_http_fn("127.0.0.1", node_port, "GET", f"/content/{slice_id}/{tile_v2}")

    # Overwrite the exact same file path on disk with 2 tiles (simulating delta-merge overwrite!)
    import time

    time.sleep(0.05)
    write_slice_fn(
        slice_path,
        title="QA Hot-Reload Imagery v2",
        region="us-fl",
        bounds=[-83.0, 27.4, -82.3, 28.0],
        extra_entries={
            tile_v1: ("image/png", b"\x89PNG\r\n\x1a\nV1PAYLOAD"),
            tile_v2: ("image/png", b"\x89PNG\r\n\x1a\nV2NEW_TILE_DATA"),
        },
    )

    st_cfg2, _, body_cfg2 = raw_http_fn("127.0.0.1", node_port, "GET", f"/content/{slice_id}/map-config.json")
    st_t2_after, _, body_t2_after = raw_http_fn("127.0.0.1", node_port, "GET", f"/content/{slice_id}/{tile_v2}")

    cfg2_json = {}
    try:
        cfg2_json = json.loads(body_cfg2.decode("utf-8"))
    except Exception:
        pass

    hot_reload_ok = (
        st_cfg1 == 200
        and st_t1 == 200
        and st_t2_before == 404
        and st_cfg2 == 200
        and cfg2_json.get("tileCount") == 2
        and st_t2_after == 200
        and b"V2NEW_TILE_DATA" in body_t2_after
    )

    # Part B: Verify Download Drawer Active Transfers telemetry (`MB/s`, progress bar, LAN / P2P / R2 badges)
    mock_jobs = {
        "jobs": [
            {
                "id": "job-qa-fl-bathy",
                "filename": "marinezim_s102_uhd_us_gulf.zim",
                "status": "running",
                "bytes_downloaded": 420_000_000,
                "size_bytes": 1_000_000_000,
                "progress_pct": 42.0,
                "throughput_kib_s": 14336.0,  # 14.0 MB/s
                "path_kinds": ["lan_mdns", "quic_direct", "webseed_http"],
                "peer_contributions": [
                    {"peer_id": "lan-peer-01", "path_kind": "lan_mdns", "bytes": 250_000_000},
                    {"peer_id": "p2p-peer-02", "path_kind": "quic_direct", "bytes": 120_000_000},
                    {"peer_id": "webseed_http", "path_kind": "webseed_http", "bytes": 50_000_000},
                ],
            }
        ]
    }

    def _intercept_jobs(route: Any) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_jobs),
        )

    page.route("**/api/mesh/sync/jobs", _intercept_jobs)
    drawer_ok = False
    pill_ok = False
    drawer_text = ""
    pill_text = ""
    try:
        # Open Download Area drawer FIRST so activePanel === 'download' accelerates pollSyncJobs to 1s
        btn_dl = page.locator("#rail-download, [data-testid='rail-download']").first
        if btn_dl.count() > 0:
            btn_dl.evaluate("el => el.click()")

        # Poll up to 6s for BOTH Desktop top-bar #live-dl-pill AND #store-frame ActiveTransfersPanel
        for _ in range(15):
            page.wait_for_timeout(450)
            pill_el = page.locator("#live-dl-pill, [data-testid='live-dl-pill']").first
            if pill_el.count() == 0:
                pill_ok = True
            elif pill_el.is_visible():
                pill_text = (pill_el.inner_text() or "").strip()
                pill_ok = (("MB/s" in pill_text) or ("KB/s" in pill_text)) and (
                    "%" in pill_text or "LAN" in pill_text or "P2P" in pill_text or "R2" in pill_text
                )
            store_frame = None
            for fr in page.frames:
                if "view=store" in fr.url or "/mesh/" in fr.url:
                    store_frame = fr
                    break
            if store_frame is not None:
                try:
                    drawer_text = store_frame.evaluate("() => document.body.innerText || ''")
                except Exception:
                    drawer_text = ""
                has_speed = ("MB/s" in drawer_text) or ("KB/s" in drawer_text)
                has_lan = "LAN" in drawer_text
                has_p2p = "P2P" in drawer_text
                has_r2 = "R2" in drawer_text
                drawer_ok = has_speed and has_lan and has_p2p and has_r2
            if pill_ok and drawer_ok:
                break

        # Close Download drawer cleanly
        if btn_dl.count() > 0:
            btn_dl.evaluate("el => el.click()")
            page.wait_for_timeout(250)
    finally:
        page.unroute("**/api/mesh/sync/jobs", _intercept_jobs)

    # Clean up temporary hot-reload ZIM
    try:
        slice_path.unlink(missing_ok=True)
    except Exception:
        pass

    ok = hot_reload_ok and drawer_ok and pill_ok
    detail = (
        f"hot_reload_ok={hot_reload_ok} (cfg1={st_cfg1}, t2_before={st_t2_before}, cfg2_tiles={cfg2_json.get('tileCount')}, t2_after={st_t2_after}), "
        f"pill_ok={pill_ok} ({pill_text!r}), "
        f"drawer_telemetry_ok={drawer_ok} (speed={'MB/s' in drawer_text}, LAN={'LAN' in drawer_text}, P2P={'P2P' in drawer_text}, R2={'R2' in drawer_text})"
    )
    return AssertionResult(
        name="download_telemetry_and_hot_reload",
        passed=ok,
        detail=detail,
        metrics={
            "hot_reload_ok": hot_reload_ok,
            "pill_ok": pill_ok,
            "pill_text": pill_text,
            "drawer_ok": drawer_ok,
            "cfg1_status": st_cfg1,
            "t2_before_status": st_t2_before,
            "cfg2_status": st_cfg2,
            "cfg2_tile_count": cfg2_json.get("tileCount"),
            "t2_after_status": st_t2_after,
        },
    )


def assert_standalone_ui_zims_v623(
    *,
    context: Any,
    node_base_url: str,
    ui_pack_ids: list[str],
    expected_maplibre_prefix: str = "6.23",
    out_dir: Path | None = None,
) -> tuple[list[AssertionResult], dict[str, bytes]]:
    """Verify every standalone Kiwix UI ZIM (`openmapzim_viewer`, `nosignal_ui_drive`,
    `nosignal_ui_ham`, `nosignal_ui_topo`) boots cleanly on MapLibre 6.23.x with zero
    uncaught JS/CSP errors and Day-mode default."""
    results: list[AssertionResult] = []
    shots: dict[str, bytes] = {}
    for pack_id in ui_pack_ids:
        pg = context.new_page()
        pg.set_viewport_size({"width": 1280, "height": 800})
        page_errs: list[str] = []
        console_errs: list[str] = []
        maplibre_versions: set[str] = set()
        pg.on("pageerror", lambda e: page_errs.append(str(e)))
        pg.on(
            "console",
            lambda m: console_errs.append(m.text)
            if m.type == "error"
            and m.text.strip() != "Error"
            and "status of 404" not in m.text
            and "Failed to load resource: the server responded with a status of 404" not in m.text
            else None,
        )

        def _on_resp(resp: Any, vers: set[str] = maplibre_versions) -> None:
            u = resp.url.lower()
            if resp.status == 200 and u.endswith(".js") and ("maplibre" in u or "assets/" in u):
                try:
                    txt = resp.text()
                    if "6.23.1" in txt:
                        vers.add("6.23.1")
                    elif "6.23." in txt:
                        vers.add("6.23.x")
                except Exception:
                    pass

        pg.on("response", _on_resp)
        try:
            url = f"{node_base_url}/content/{pack_id}/index.html"
            resp = pg.goto(url, wait_until="domcontentloaded", timeout=15000)
            http_status = resp.status if resp is not None else 0
            pg.wait_for_timeout(1600)
            dom_info = pg.evaluate(
                """() => {
                    const canvas = document.querySelector('canvas');
                    const rect = canvas ? canvas.getBoundingClientRect() : null;
                    const mpVer =
                        window.__TERRAZIM_DEMO__?.map?.version ||
                        window.maplibregl?.version ||
                        '';
                    const bodyTheme = document.body.getAttribute('data-theme') || '';
                    const bodyCls = document.body.className || '';
                    return {
                        title: document.title || '',
                        hasCanvas: Boolean(rect && rect.width > 100 && rect.height > 100),
                        canvasSize: rect ? [Math.round(rect.width), Math.round(rect.height)] : [0, 0],
                        mpVer: String(mpVer || ''),
                        bodyTheme,
                        bodyCls,
                    };
                }"""
            )
            if dom_info.get("mpVer"):
                maplibre_versions.add(str(dom_info["mpVer"]))
            png = pg.screenshot()
            shots[pack_id] = png
            if out_dir is not None:
                (out_dir / f"vqa_standalone_{pack_id}.png").write_bytes(png)

            img_m = analyze_image_metrics(png, crop_box=(0.05, 0.08, 0.95, 0.92))
            ver_ok = any(v.startswith(expected_maplibre_prefix) for v in maplibre_versions)
            not_red_oled = "theme-red-light" not in str(dom_info.get("bodyCls", "")).lower()
            ok = (
                http_status == 200
                and bool(dom_info.get("hasCanvas"))
                and ver_ok
                and not_red_oled
                and len(page_errs) == 0
                and len(console_errs) == 0
                and img_m.distinct_rgb_buckets >= 6
            )
            results.append(
                AssertionResult(
                    name=f"standalone_ui_zim:{pack_id}",
                    passed=ok,
                    detail=(
                        f"{pack_id}: HTTP {http_status}, canvas={dom_info.get('canvasSize')}, "
                        f"maplibre={sorted(maplibre_versions)}, day_ok={not_red_oled}, "
                        f"js_errs={len(page_errs)}, console_errs={len(console_errs)}, rgb_buckets={img_m.distinct_rgb_buckets}"
                    ),
                    metrics={
                        "http_status": http_status,
                        "dom": dom_info,
                        "maplibre_versions": sorted(maplibre_versions),
                        "page_errors": page_errs[:3],
                        "console_errors": console_errs[:3],
                        "image": img_m.to_dict(),
                    },
                )
            )
        finally:
            pg.close()
    return results, shots


def assert_mobile_ui_parity(
    *,
    context: Any,
    mobile_base_url: str,
    viewports: tuple[tuple[str, tuple[int, int]], ...] = (
        ("phone_390x844", (390, 844)),
        ("tablet_1024x768", (1024, 768)),
    ),
    expected_maplibre_prefix: str = "6.23",
    out_dir: Path | None = None,
) -> tuple[list[tuple[str, tuple[int, int], Path | None, bytes, list[AssertionResult]]], list[AssertionResult]]:
    """Validate Cross-Device Mobile UI Parity (`390x844` phone & `1024x768` tablet):
    - Exact 5-mode View Dock (`Streets | Topo | 3D Hybrid | 3D LiDAR | Marine`)
    - Day-first default (zero Red OLED / night auto-jump across launch & modes)
    - Full-bleed map-first canvas (`>= 85%` viewport unobstructed, drawers collapsed)
    - Zero UI overlap & zero clipped controls
    - MapLibre 6.23.x + zero uncaught JS errors
    """
    scenario_tuples: list[tuple[str, tuple[int, int], Path | None, bytes, list[AssertionResult]]] = []
    extra_globals: list[AssertionResult] = []
    required_modes = ("streets", "topo", "3d-hybrid", "3d-lidar", "marine")

    for vp_label, (vw, vh) in viewports:
        pg = context.new_page()
        pg.set_viewport_size({"width": vw, "height": vh})
        page_errs: list[str] = []
        maplibre_versions: set[str] = set()
        pg.on("pageerror", lambda e: page_errs.append(str(e)))

        def _on_resp(resp: Any, vers: set[str] = maplibre_versions) -> None:
            u = resp.url.lower()
            if resp.status == 200 and u.endswith(".js"):
                try:
                    txt = resp.text()
                    if "6.23.1" in txt:
                        vers.add("6.23.1")
                    elif "6.23." in txt:
                        vers.add("6.23.x")
                except Exception:
                    pass

        pg.on("response", _on_resp)
        try:
            pg.goto(f"{mobile_base_url}/index.html", wait_until="domcontentloaded", timeout=15000)
            pg.wait_for_timeout(1800)

            dom = pg.evaluate(
                """() => {
                    const vw = window.innerWidth;
                    const vh = window.innerHeight;
                    const dock = document.querySelector('#view-mode-dock, [data-testid="mobile-view-dock"], [data-testid="view-mode-dock"]');
                    const dockBtns = Array.from(document.querySelectorAll('[data-view-mode], [data-testid^="view-btn-"], [id^="view-btn-"]'));
                    const modeKeys = dockBtns.map(b => b.getAttribute('data-view-mode') || (b.id || '').replace(/^view-btn-/, '') || (b.getAttribute('data-testid') || '').replace(/^view-btn-/, ''));
                    const grab = (name, sel) => {
                        const el = document.querySelector(sel);
                        if (!el || el.hidden) return null;
                        const st = getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') < 0.05) return null;
                        const r = el.getBoundingClientRect();
                        if (r.width < 2 || r.height < 2) return null;
                        return { name, left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
                    };
                    const mapEl = document.querySelector('#map, .maplibregl-map, canvas');
                    const mr = mapEl ? mapEl.getBoundingClientRect() : null;
                    const mapCoverage = mr ? ((mr.width * mr.height) / Math.max(1, vw * vh)) : 0;
                    const openSheets = Array.from(document.querySelectorAll('.sheet.open, .drawer.open, [data-sheet-open="true"]')).length;
                    const bodyCls = (document.body.className || '').toLowerCase();
                    const dataTheme = (document.body.getAttribute('data-theme') || document.documentElement.getAttribute('data-theme') || '').toLowerCase();
                    const dataOled = (document.body.getAttribute('data-oled') || document.body.getAttribute('data-oled-mode') || '').toLowerCase();
                    return {
                        vw,
                        vh,
                        hasDock: Boolean(dock),
                        modeKeys: Array.from(new Set(modeKeys)),
                        mapCoverage: Number(mapCoverage.toFixed(3)),
                        openSheets,
                        bodyCls,
                        dataTheme,
                        dataOled,
                        boxes: [
                            grab('top-bar', '#floating-search-bar, .search-pill, .mobile-top-bar, [data-testid="mobile-top-bar"], header.floating-top, .top-search-row'),
                            grab('view-dock', '#view-mode-dock, [data-testid="mobile-view-dock"], [data-testid="view-mode-dock"]'),
                            grab('right-rail', '#icon-rail, [data-testid="mobile-map-rail"], .mobile-right-rail, .right-rail, [data-testid="mobile-right-rail"]'),
                        ].filter(Boolean),
                    };
                }"""
            )
            png = pg.screenshot()
            shot_path = (out_dir / f"vqa_mobile_{vp_label}.png") if out_dir else None
            if shot_path is not None:
                shot_path.write_bytes(png)

            img_m = analyze_image_metrics(png, crop_box=(0.0, 0.0, 1.0, 1.0))
            found_modes = set(dom.get("modeKeys", []))
            missing_modes = [m for m in required_modes if m not in found_modes]
            dock_ok = bool(dom.get("hasDock")) and len(missing_modes) == 0

            forced_night = (
                "theme-red-light" in dom.get("bodyCls", "")
                or "red-light" in dom.get("bodyCls", "")
                or dom.get("dataTheme", "") in ("red-light", "night", "dark-red")
                or dom.get("dataOled", "") == "true"
                or (img_m.red_dominance_ratio > 0.25 and img_m.luminance_mean < 60.0)
            )
            day_ok = not forced_night
            fullbleed_ok = float(dom.get("mapCoverage", 0.0)) >= 0.85 and int(dom.get("openSheets", 0)) == 0

            boxes = {b["name"]: b for b in dom.get("boxes", [])}
            clipped: list[str] = []
            for name, b in boxes.items():
                if b["left"] < -2 or b["top"] < -2 or b["right"] > vw + 2 or b["bottom"] > vh + 2:
                    clipped.append(f"{name}({b['left']:.0f},{b['top']:.0f},{b['right']:.0f},{b['bottom']:.0f})")
            overlaps: list[str] = []
            for a_name, b_name in (("top-bar", "view-dock"), ("top-bar", "right-rail"), ("right-rail", "view-dock")):
                if a_name in boxes and b_name in boxes and _rects_overlap(boxes[a_name], boxes[b_name]):
                    overlaps.append(f"{a_name}<->{b_name}")
            layout_ok = not clipped and not overlaps

            # Exercise cycling all 5 mobile view modes & assert Day-mode guard stays intact (esp. Marine!)
            mode_day_ok = True
            for mkey in required_modes:
                btn = pg.locator(
                    f"[data-view-mode='{mkey}'], #view-btn-{mkey}, [data-testid='view-btn-{mkey}']"
                ).first
                if btn.count() > 0:
                    btn.evaluate("el => el.click()")
                    pg.wait_for_timeout(200)
                    bcls = pg.evaluate("() => (document.body.className || '').toLowerCase()")
                    dth = pg.evaluate("() => (document.body.getAttribute('data-theme') || '').toLowerCase()")
                    if "red-light" in bcls or dth in ("red-light", "night"):
                        mode_day_ok = False

            ver_ok = any(v.startswith(expected_maplibre_prefix) for v in maplibre_versions)

            checks = [
                AssertionResult(
                    name=f"mobile_5mode_dock:{vp_label}",
                    passed=dock_ok,
                    detail=f"hasDock={dom.get('hasDock')}, modes={sorted(found_modes)}, missing={missing_modes}",
                ),
                AssertionResult(
                    name=f"mobile_day_first_guard:{vp_label}",
                    passed=day_ok and mode_day_ok,
                    detail=f"launch_day_ok={day_ok}, all_5_modes_day_ok={mode_day_ok}, theme={dom.get('dataTheme')!r}, red_dom={img_m.red_dominance_ratio:.3f}",
                ),
                AssertionResult(
                    name=f"mobile_fullbleed_and_layout:{vp_label}",
                    passed=fullbleed_ok and layout_ok,
                    detail=f"mapCoverage={dom.get('mapCoverage')}, openSheets={dom.get('openSheets')}, overlaps={overlaps}, clipped={clipped}",
                ),
                AssertionResult(
                    name=f"mobile_maplibre_and_js:{vp_label}",
                    passed=ver_ok and len(page_errs) == 0,
                    detail=f"maplibre={sorted(maplibre_versions)}, page_errors={len(page_errs)}",
                    metrics={"page_errors": page_errs[:3]},
                ),
            ]
            scenario_tuples.append((vp_label, (vw, vh), shot_path, png, checks))
        finally:
            pg.close()

    return scenario_tuples, extra_globals


def assert_no_dark_relief_slab(
    png_bytes: bytes,
    *,
    label: str,
    max_dark_forest: float = 0.18,
    max_midnight_ocean: float = 0.18,
    min_luma_mean: float | None = None,
    crop_box: tuple[float, float, float, float] | None = (0.06, 0.10, 0.90, 0.86),
) -> AssertionResult:
    """Guard against PR #98 dark-box regressions:
    - Opaque dark forest-green (`#283d32`) land relief slabs covering low-elevation regions/oceans.
    - Pitch-black / midnight-navy (`#0d1033`) global marine ocean squares at regional/continental zooms.
    - Optionally enforce bright daylight mean luminance (e.g. for `Topo` and `3D LiDAR` land).
    """
    m = analyze_image_metrics(png_bytes, crop_box=crop_box)
    forest_ok = m.dark_forest_slab_ratio <= max_dark_forest
    ocean_ok = m.midnight_ocean_slab_ratio <= max_midnight_ocean
    luma_ok = True if min_luma_mean is None else (m.luminance_mean >= min_luma_mean)
    ok = forest_ok and ocean_ok and luma_ok
    detail = (
        f"{label}: dark_forest={m.dark_forest_slab_ratio:.3f} (max {max_dark_forest}), "
        f"midnight_ocean={m.midnight_ocean_slab_ratio:.3f} (max {max_midnight_ocean}), "
        f"luma_mean={m.luminance_mean:.1f}"
        + (f" (min {min_luma_mean})" if min_luma_mean is not None else "")
    )
    return AssertionResult(
        name=f"no_dark_relief_slab:{label}",
        passed=ok,
        detail=detail,
        metrics=m.to_dict(),
    )


def assert_color_relief_visibility(
    map_frame: Any,
    *,
    mode_name: str,
    has_imagery: bool = False,
) -> AssertionResult:
    """Enforce exact `terrazim-color-relief-layer` / `terrazim-relief-layer` /
    `terrazim-gpu-relief-layer` / `terrazim-marine-relief-layer` visibility per View Dock mode (#694)."""
    vis_map = map_frame.evaluate(
        """() => {
            const m = window.__TERRAZIM_DEMO__?.map;
            if (!m) return {};
            const ids = [
                'terrazim-color-relief-layer',
                'terrazim-relief-layer',
                'terrazim-gpu-relief-layer',
                'terrazim-marine-relief-layer',
            ];
            const out = {};
            for (const id of ids) {
                if (!m.getLayer(id)) out[id] = 'absent';
                else out[id] = m.getLayoutProperty(id, 'visibility') || 'visible';
            }
            return out;
        }"""
    )
    cr = vis_map.get("terrazim-color-relief-layer", "absent")
    hl = vis_map.get("terrazim-relief-layer", "absent")
    gp = vis_map.get("terrazim-gpu-relief-layer", "absent")
    mr = vis_map.get("terrazim-marine-relief-layer", "absent")

    violations: list[str] = []
    if mode_name == "streets":
        for k, v in (("color-relief", cr), ("hillshade", hl), ("gpu-relief", gp), ("marine-relief", mr)):
            if v == "visible":
                violations.append(f"{k} must be 'none' in streets (got 'visible')")
    elif mode_name == "3d-hybrid" and has_imagery:
        for k, v in (("color-relief", cr), ("hillshade", hl), ("gpu-relief", gp)):
            if v == "visible":
                violations.append(f"{k} must be 'none' under 3D Hybrid imagery (got 'visible')")
    elif mode_name in ("topo", "3d-lidar"):
        if cr != "visible" and hl != "visible":
            violations.append(f"land relief must be 'visible' in {mode_name} (color={cr}, hillshade={hl})")
        if mr == "visible":
            violations.append(f"marine-relief must be 'none' by default in {mode_name} (got 'visible')")
    elif mode_name == "marine":
        if mr != "visible":
            violations.append(f"marine-relief must be 'visible' in marine mode (got {mr!r})")

    ok = len(violations) == 0
    detail = (
        f"[{mode_name}] color={cr}, hillshade={hl}, gpu={gp}, marine={mr}"
        if ok
        else f"[{mode_name}] RELIEF VISIBILITY VIOLATIONS: {'; '.join(violations)} ({vis_map})"
    )
    return AssertionResult(
        name=f"color_relief_visibility:{mode_name}",
        passed=ok,
        detail=detail,
        metrics=vis_map,
    )
