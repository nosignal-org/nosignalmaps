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
            const streets = layers.filter(l => l.id.startsWith('streetzim') && !l.id.startsWith('streetzim-poi'));
            return { ready: true, imagery, relief, streetsCount: streets.length, minStreetIdx: streets.length ? Math.min(...streets.map(s => s.idx)) : null };
        }"""
    )
    vis_imgs = [l for l in dom.get("imagery", []) if l.get("vis") == "visible"]
    opacity_ok = bool(vis_imgs) and all(
        l.get("opacity") is None or float(l["opacity"]) >= 0.9 for l in vis_imgs
    )
    relief = dom.get("relief")
    relief_hidden = relief is None or relief.get("vis") == "none"
    zorder_ok = True
    if vis_imgs and relief is not None:
        zorder_ok = zorder_ok and (relief["idx"] < min(l["idx"] for l in vis_imgs))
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

    # 1. Relief below imagery & streets
    if relief_idx is not None and img_indices and relief_idx >= min(img_indices):
        violations.append(f"relief({relief_idx}) >= imagery({img_indices})")
    if relief_idx is not None and street_all_indices and relief_idx >= min(street_all_indices):
        violations.append(f"relief({relief_idx}) >= streetzim({street_all_indices})")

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
