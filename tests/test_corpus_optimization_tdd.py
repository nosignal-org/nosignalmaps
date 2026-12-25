"""TDD & baseline codec-invariant tests for the NoSignalMaps Corpus Optimization effort.

Aligned to:
- docs/CORPUS_OPTIMIZATION_SPEC.md (`terrazim.optimize.*`, CLI commands, JSON schemas)
- docs/CORPUS_OPTIMIZATION_VALIDATION_SPEC.md (gates `OPT-01`..`OPT-25`)

Structure:
- **Group 1 — Baseline & Codec Invariant Tests (MUST PASS IMMEDIATELY; zero xfail):**
  Verifies existing repo `REGIONS` overlap geometry, lossless Terrain-RGB WebP roundtrips,
  landcover 4-bit indexed grayscale-palette PNG / lossless WebP class-index roundtrips,
  synthetic 2-state overlapping `.zim + .zim.idx` archiving with `TileAliaser` redirects,
  and backwards-compatibility / hygiene invariants.
- **Group 2 — Optimization Contract Tests for `terrazim.optimize.*` & CLI (MUST PASS):**
  Covers `OPT-01`–`OPT-25` end-to-end against the implemented `terrazim/optimize/` package
  and CLI subcommands.
"""

from __future__ import annotations

import io
import json
import math
from pathlib import Path
import re
from typing import Any

from click.testing import CliRunner
from libzim.reader import Archive
from libzim.writer import Compression, Creator, Hint, Item, StringProvider
import numpy as np
from PIL import Image
import pytest
from shapely.geometry import box

from terrazim.cli import main as cli_main
from terrazim.regions import REGIONS
from terrazim.tiles.terrain_rgb import decode_terrain_rgb, encode_terrain_rgb
from terrazim.zim.ham_pack import RF_CLUTTER_CLASSES, RF_CLUTTER_CONFIG_SCHEMA
from terrazim.zim.tile_alias import TileAliaser
from terrazim.zim.zim_index import build_zim_spatial_index, read_tile_by_zim_index


# ---------------------------------------------------------------------------
# Shared synthetic test helpers (offline, self-contained, zero external I/O)
# ---------------------------------------------------------------------------


class _BytesItem(Item):
    """Minimal libzim writer item backed by in-memory bytes."""

    def __init__(
        self,
        path: str,
        title: str,
        mimetype: str,
        data: bytes,
        *,
        compress: bool = False,
        front: bool = False,
    ) -> None:
        super().__init__()
        self._path = path
        self._title = title
        self._mimetype = mimetype
        self._data = data
        self._compress = compress
        self._front = front

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {
            Hint.FRONT_ARTICLE: 1 if self._front else 0,
            Hint.COMPRESS: 1 if self._compress else 0,
        }


def _make_synthetic_elevation_tile(size: int = 256) -> np.ndarray:
    """Build a synthetic 256x256 DEM tile with flat plateau, smooth slope, ridge, and cliff."""
    y, x = np.mgrid[0:size, 0:size].astype(np.float64)
    elev = 1200.0 + 3.5 * x + 1.8 * y + 120.0 * np.sin(x / 19.0) * np.cos(y / 23.0)
    # Steep cliff discontinuity
    elev[128:, :] += 245.3
    # Flat lake plateau (triggers small-tile / high-compressibility patterns)
    elev[16:64, 16:64] = 812.4
    # Quantize to 0.1 m Terrain-RGB grid so encode/decode roundtrip is exact
    return np.round(elev, 1)


def _encode_terrain_webp(rgb: np.ndarray, *, method: int, quality: int) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(
        buf,
        format="WEBP",
        lossless=True,
        quality=quality,
        method=method,
    )
    return buf.getvalue()


def _make_synthetic_landcover_tile(size: int = 256) -> np.ndarray:
    """Build a synthetic 256x256 landcover class tile covering all classes 0..8."""
    arr = np.zeros((size, size), dtype=np.uint8)
    band = size // 9
    for cls in range(9):
        start = cls * band
        end = size if cls == 8 else (cls + 1) * band
        arr[start:end, :] = cls
    # Add high-frequency checkerboard block mixing all classes 0..8
    yy, xx = np.mgrid[0:36, 0:36]
    arr[10:46, 10:46] = ((xx + yy) % 9).astype(np.uint8)
    return arr


def _encode_landcover_grayscale_png(arr: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr.astype(np.uint8), mode="L").save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def _encode_landcover_indexed4_png(arr: np.ndarray) -> bytes:
    """Encode 4-bit indexed PNG with identity grayscale palette (c, c, c) for c=0..15.

    Matches viewer/src/protocol/landcover_proto.ts (`decodeGrayscaleTile`) which reads the
    decoded RGBA Red channel directly.
    """
    palette: list[int] = []
    for c in range(16):
        palette.extend((c, c, c))
    # Pad palette to 256 RGB entries (PIL requires 768 ints or exact length for mode='P')
    palette.extend((0, 0, 0) * (256 - 16))
    img = Image.fromarray(np.clip(arr.astype(np.uint8), 0, 15), mode="P")
    img.putpalette(palette)
    buf = io.BytesIO()
    img.save(buf, format="PNG", bits=4, optimize=True, compress_level=9)
    return buf.getvalue()


def _encode_landcover_lossless_webp(arr: np.ndarray, *, method: int = 6) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr.astype(np.uint8), mode="L").save(
        buf,
        format="WEBP",
        lossless=True,
        quality=100,
        method=method,
    )
    return buf.getvalue()


def _build_synthetic_state_zim(
    zim_path: Path,
    *,
    region: str,
    bbox: tuple[float, float, float, float],
    terrain_tiles: dict[tuple[int, int, int], bytes],
    companion_files: dict[str, bytes] | None = None,
    write_idx: bool = True,
) -> dict[str, Any]:
    """Create a synthetic uncompressed `.zim` (+ optional `.zim.idx`) using `TileAliaser`."""
    zim_path.parent.mkdir(parents=True, exist_ok=True)
    zim_path.unlink(missing_ok=True)

    aliaser = TileAliaser()
    pending_redirects: list[tuple[str, str]] = []
    cfg = {
        "schema": "terrazim.map-config.v1",
        "region": region,
        "title": f"Synthetic {region}",
        "bounds": list(bbox),
        "sources": {"terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp"},
    }

    creator = (
        Creator(str(zim_path))
        .config_nbworkers(1)
        .config_clustersize(512 * 1024)
        .config_compression(Compression.none)
    )
    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"terrazim_{region.replace('-', '_')}")
        creator.add_metadata("Title", f"Synthetic {region}")
        creator.add_metadata("Region", region)
        creator.add_metadata("Description", f"Synthetic test archive for {region}")
        creator.add_metadata("Creator", "NoSignalMaps Test")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", "2026-12-23")

        creator.add_item(
            _BytesItem("index.html", region, "text/html", f"<html>{region}</html>".encode("utf-8"), front=True)
        )
        creator.add_item(
            _BytesItem("map-config.json", "Map Config", "application/json", json.dumps(cfg).encode("utf-8"))
        )
        for comp_path, comp_data in sorted((companion_files or {}).items()):
            creator.add_item(_BytesItem(comp_path, comp_path, "application/octet-stream", comp_data))

        for (z, x, y), blob in sorted(terrain_tiles.items()):
            rel_path = f"tiles/terrain-base/{z}/{x}/{y}.webp"
            is_alias, canonical = aliaser.register(rel_path, blob, kind="raster")
            if is_alias:
                pending_redirects.append((rel_path, canonical))
            else:
                creator.add_item(_BytesItem(rel_path, rel_path, "image/webp", blob))

        for alias_path, target_path in sorted(pending_redirects):
            creator.add_redirection(alias_path, "", target_path, {Hint.FRONT_ARTICLE: 0})

    idx_payload: dict[str, Any] | None = None
    idx_path = Path(f"{zim_path}.idx")
    if write_idx:
        idx_payload = build_zim_spatial_index(zim_path, idx_path)

    return {
        "zim_path": zim_path,
        "idx_path": idx_path if write_idx else None,
        "idx_payload": idx_payload,
        "alias_stats": aliaser.stats(),
        "redirects": pending_redirects,
    }


def _make_synthetic_two_state_overlap_fixture(tmp_path: Path) -> dict[str, Any]:
    """Build two synthetic overlapping state `.zim + .zim.idx` packs with alias tiles."""
    # Two adjacent overlapping rectangular bboxes around (lon -84..-81, lat 35..37)
    bbox_a = (-84.0, 35.0, -82.0, 37.0)
    bbox_b = (-82.5, 35.0, -80.5, 37.0)

    # Small flat uniform WebP (< 640 B) so TileAliaser deduplicates it cleanly
    flat_rgb = np.full((64, 64, 3), 120, dtype=np.uint8)
    flat_webp = _encode_terrain_webp(flat_rgb, method=1, quality=50)
    assert len(flat_webp) <= TileAliaser.raster_max_bytes if hasattr(TileAliaser, "raster_max_bytes") else len(flat_webp) <= 640

    # Detailed Terrain-RGB WebP (> 640 B) so it stays canonical
    elev = _make_synthetic_elevation_tile(256)
    detail_webp = _encode_terrain_webp(encode_terrain_rgb(elev), method=1, quality=50)

    # z=8 tile coordinates spanning overlap strip (shared tiles at x=69,70)
    tiles_a = {
        (8, 68, 100): detail_webp,
        (8, 69, 100): flat_webp,  # canonical small tile in A
        (8, 69, 101): flat_webp,  # aliased to (8, 69, 100)
        (8, 70, 100): detail_webp,  # shared overlap tile
    }
    tiles_b = {
        (8, 69, 100): flat_webp,
        (8, 70, 100): detail_webp,
        (8, 71, 100): detail_webp,
        (8, 71, 101): flat_webp,
    }
    companion = {"assets/notes.txt": b"offline-companion-asset"}

    pack_a = _build_synthetic_state_zim(
        tmp_path / "terrazim_state_a.zim",
        region="state-a",
        bbox=bbox_a,
        terrain_tiles=tiles_a,
        companion_files=companion,
    )
    pack_b = _build_synthetic_state_zim(
        tmp_path / "terrazim_state_b.zim",
        region="state-b",
        bbox=bbox_b,
        terrain_tiles=tiles_b,
        companion_files=companion,
    )
    return {
        "pack_a": pack_a,
        "pack_b": pack_b,
        "bbox_a": bbox_a,
        "bbox_b": bbox_b,
        "tiles_a": tiles_a,
        "tiles_b": tiles_b,
        "flat_webp": flat_webp,
        "detail_webp": detail_webp,
    }


def _lonlat_to_tile_xy(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 1 << z
    x = int(math.floor((lon + 180.0) / 360.0 * n))
    lat_rad = math.radians(max(-85.0511, min(85.0511, lat)))
    y = int(math.floor((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n))
    return x, y


# ===========================================================================
# GROUP 1: BASELINE & CODEC INVARIANT TESTS (MUST PASS IMMEDIATELY)
# ===========================================================================


def test_opt02_regions_bbox_overlap_audit() -> None:
    """OPT-02: Audit pairwise bbox overlaps in `terrazim.regions.REGIONS`."""
    specs = list(REGIONS.values())
    assert len(specs) >= 56, f"Expected full regional catalog, got {len(specs)}"

    total_area = 0.0
    for spec in specs:
        w, s, e, n = spec.bbox
        assert w < e and s < n
        total_area += (e - w) * (n - s)

    overlapping_pairs = 0
    overlap_area = 0.0
    for i in range(len(specs)):
        w1, s1, e1, n1 = specs[i].bbox
        for j in range(i + 1, len(specs)):
            w2, s2, e2, n2 = specs[j].bbox
            ix = min(e1, e2) - max(w1, w2)
            iy = min(n1, n2) - max(s1, s2)
            if ix > 0.0 and iy > 0.0:
                overlapping_pairs += 1
                overlap_area += ix * iy

    assert overlapping_pairs > 0
    assert total_area > 0.0
    assert overlap_area > 0.0
    # Repo currently matches verified baseline: 70 RegionSpec defs, 232 strict overlapping pairs
    assert len(specs) == 70
    assert overlapping_pairs == 232


def test_opt08_opt09_terrain_rgb_lossless_webp_roundtrip() -> None:
    """OPT-08/OPT-09: Lossless WebP Terrain-RGB roundtrip exactness across effort presets."""
    elev = _make_synthetic_elevation_tile(256)
    rgb = encode_terrain_rgb(elev)
    ref_elev = decode_terrain_rgb(rgb)

    presets = [
        ("baseline_m1_q50", 1, 50),
        ("m4_q90", 4, 90),
        ("m6_q100", 6, 100),
    ]
    sizes: dict[str, int] = {}
    for label, method, quality in presets:
        blob = _encode_terrain_webp(rgb, method=method, quality=quality)
        assert len(blob) > 0
        sizes[label] = len(blob)

        dec_rgb = np.asarray(Image.open(io.BytesIO(blob)).convert("RGB"), dtype=np.uint8)
        assert np.array_equal(dec_rgb, rgb), f"RGB mismatch for {label}"

        dec_elev = decode_terrain_rgb(dec_rgb)
        max_abs_err = float(np.max(np.abs(dec_elev - ref_elev)))
        assert max_abs_err == 0.0, f"Codec elevation error {max_abs_err} m for {label}"
        assert float(np.max(np.abs(np.round(dec_elev, 1) - elev))) == 0.0

    # Higher effort presets must remain compact (no runaway inflation over baseline)
    assert sizes["m4_q90"] <= sizes["baseline_m1_q50"] * 1.05
    assert sizes["m6_q100"] <= sizes["baseline_m1_q50"] * 1.05


def test_opt10_landcover_class_index_roundtrip() -> None:
    """OPT-10: Landcover classes 0..8 roundtrip with 0 mismatched pixels (direct + RGBA R-channel)."""
    arr = _make_synthetic_landcover_tile(256)
    assert set(np.unique(arr).tolist()) == set(range(9))

    encoders = {
        "gray_png_l6": _encode_landcover_grayscale_png(arr),
        "indexed4_png_identity": _encode_landcover_indexed4_png(arr),
        "webp_lossless_m6": _encode_landcover_lossless_webp(arr, method=6),
    }

    for name, blob in encoders.items():
        assert len(blob) > 0
        img = Image.open(io.BytesIO(blob))

        # Direct grayscale / index read
        direct = np.asarray(img.convert("L"), dtype=np.uint8)
        assert direct.shape == arr.shape
        assert int(np.count_nonzero(direct != arr)) == 0, f"Direct mismatch for {name}"

        # Browser canvas / `decodeGrayscaleTile` RGBA Red-channel parity
        rgba = np.asarray(img.convert("RGBA"), dtype=np.uint8)
        red = rgba[..., 0]
        assert int(np.count_nonzero(red != arr)) == 0, f"RGBA Red-channel mismatch for {name}"


def test_opt16_opt17_synthetic_two_state_zim_idx_and_tile_aliaser(tmp_path: Path) -> None:
    """OPT-16/OPT-17: Verify synthetic 2-state `.zim + .zim.idx`, libzim check, and `TileAliaser`."""
    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    pack_a = fx["pack_a"]
    pack_b = fx["pack_b"]

    assert pack_a["alias_stats"]["aliased_tiles"] >= 1
    assert len(pack_a["redirects"]) >= 1

    for pack, expected_tiles in ((pack_a, fx["tiles_a"]), (pack_b, fx["tiles_b"])):
        zim_path: Path = pack["zim_path"]
        idx_payload: dict[str, Any] = pack["idx_payload"]

        arch = Archive(str(zim_path))
        assert arch.check() is True

        assert idx_payload["zim_filename"] == zim_path.name
        assert idx_payload["tile_count"] == len(expected_tiles)
        assert isinstance(idx_payload["sha256"], str) and len(idx_payload["sha256"]) == 64

        for (z, x, y), expected_bytes in expected_tiles.items():
            # Verify byte-offset slice from `.zim.idx` matches both archive read and source bytes
            sliced = read_tile_by_zim_index(zim_path, idx_payload, "terrain-base", z, x, y)
            assert sliced == expected_bytes
            entry = arch.get_entry_by_path(f"tiles/terrain-base/{z}/{x}/{y}.webp")
            assert bytes(entry.get_item().content) == expected_bytes

    # Confirm actual redirect entry exists in pack_a for the aliased small tile
    arch_a = Archive(str(pack_a["zim_path"]))
    alias_entry = arch_a.get_entry_by_path("tiles/terrain-base/8/69/101.webp")
    assert alias_entry.is_redirect is True
    assert alias_entry.get_redirect_entry().path == "tiles/terrain-base/8/69/100.webp"


def test_opt19_rf_clutter_backwards_compat_constants() -> None:
    """OPT-19: Existing `rf_clutter_*` schema & class map remain intact."""
    assert RF_CLUTTER_CONFIG_SCHEMA == "openmapzim.rf-clutter-config.v1"
    assert set(RF_CLUTTER_CLASSES.keys()) == {str(i) for i in range(9)}


def test_opt25_hygiene_self_check() -> None:
    """OPT-25: Verify this TDD file contains zero private IPs, user paths, or token literals."""
    text = Path(__file__).read_text(encoding="utf-8")
    private_ip_pat = re.compile(r"\b10" + r"\.10\.\d{1,3}\.\d{1,3}\b")
    user_home_pat = re.compile(r"/" + r"Users/")
    token_pat = re.compile(
        r"\b("
        + "gh" + "p_[A-Za-z0-9]{20,}|"
        + "AK" + "IA[0-9A-Z]{16}|"
        + "s" + "k-[A-Za-z0-9]{20,}"
        + r")\b"
    )
    assert private_ip_pat.search(text) is None
    assert user_home_pat.search(text) is None
    assert token_pat.search(text) is None


# ===========================================================================
# GROUP 2: TDD CONTRACT TESTS FOR UNIMPLEMENTED `terrazim.optimize.*` & CLI
# ===========================================================================


def test_opt07_optimize_package_constants() -> None:
    """OPT-01/OPT-07: `terrazim.optimize` exports schema constants, defaults, and dataclasses."""
    from terrazim.optimize import (
        DEFAULT_HALO_TILES,
        DEFAULT_LANDCOVER_CODEC,
        DEFAULT_TERRAIN_CODEC,
        OPTIMIZE_BENCHMARK_SCHEMA,
        OPTIMIZE_REPORT_SCHEMA,
    )
    from terrazim.optimize.clip import PolygonClipConfig
    from terrazim.optimize.codecs import CodecResult
    from terrazim.optimize.repack import RepackOptions

    assert OPTIMIZE_REPORT_SCHEMA == "nosignal.optimize-report.v1"
    assert OPTIMIZE_BENCHMARK_SCHEMA == "nosignal.optimize-benchmark.v1"
    assert DEFAULT_HALO_TILES == 2
    assert DEFAULT_TERRAIN_CODEC == "webp_lossless_m4_q90"
    assert DEFAULT_LANDCOVER_CODEC == "png_indexed4_oxipng"

    cfg = PolygonClipConfig(region_slug="us-co")
    assert cfg.halo_tiles == 2
    opts = RepackOptions()
    assert opts.terrain_codec == "keep" and opts.dry_run is False
    cr = CodecResult(
        data=b"",
        ext=".webp",
        mimetype="image/webp",
        codec="keep",
        bytes_before=0,
        bytes_after=0,
    )
    assert cr.max_abs_error_m == 0.0 and cr.mismatched_pixels == 0


def test_opt01_benchmark_pack_schema_and_projection(tmp_path: Path) -> None:
    """OPT-01: `benchmark_pack` emits valid `nosignal.optimize-benchmark.v1` JSON + projection."""
    from terrazim.optimize.benchmark import benchmark_pack, validate_optimize_benchmark

    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    report = benchmark_pack(
        fx["pack_a"]["zim_path"],
        region_slug="state-a",
        work_dir=tmp_path / "bench_work",
        polygon_geom=box(*fx["bbox_a"]),
        halo_tiles=2,
        terrain_codecs=("keep", "webp_lossless_m4_q90"),
        landcover_codecs=("keep",),
        workers=1,
    )

    assert report["schema"] == "nosignal.optimize-benchmark.v1"
    assert validate_optimize_benchmark(report) == []
    assert report["baseline_bytes"] > 0
    assert report["baseline_tile_count"] == len(fx["tiles_a"])
    assert len(report["variants"]) >= 1
    assert report["projection"]["projected_wall_clock_hours"] >= 0.0


def test_opt03_repack_polygon_clip_halo_and_interior_completeness(tmp_path: Path) -> None:
    """OPT-03: Polygon clip preserves all interior tiles + `halo_tiles` (1..2), drops far exterior."""
    from terrazim.optimize.clip import compute_kept_tiles_for_polygon, tile_in_polygon_halo
    from terrazim.optimize.repack import repack_zim_polygon_clip

    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    inner_poly = box(-83.9, 35.2, -82.8, 36.8)
    all_tiles = set(fx["tiles_a"].keys())

    kept_h1 = compute_kept_tiles_for_polygon(all_tiles, inner_poly, halo_tiles=1)
    kept_h2 = compute_kept_tiles_for_polygon(all_tiles, inner_poly, halo_tiles=2)
    assert kept_h1.issubset(kept_h2)
    ix, iy = _lonlat_to_tile_xy(-83.2, 36.0, 8)
    assert tile_in_polygon_halo(8, ix, iy, inner_poly, halo_tiles=2) is True

    dst = tmp_path / "state_a_clipped.zim"
    report = repack_zim_polygon_clip(
        fx["pack_a"]["zim_path"],
        dst,
        region_slug="state-a",
        polygon_geom=inner_poly,
        halo_tiles=2,
        emit_idx=True,
        workers=1,
    )
    assert report["schema"] == "nosignal.optimize-report.v1"
    assert report["tiles"]["kept_total"] == len(kept_h2)
    assert report["tiles"]["kept_total"] + report["tiles"]["clipped_out"] == report["tiles"]["input_total"]


def test_opt04_residual_overlap_stats_and_shard_keys() -> None:
    """OPT-04: `compute_residual_overlap_stats` & `tile_to_shard_key` verify <= 1.5% residual overlap."""
    from terrazim.optimize.clip import compute_residual_overlap_stats, tile_to_shard_key

    key = tile_to_shard_key(12, 1024, 1536, shard_zoom=6)
    assert isinstance(key, str) and len(key) > 0

    tiles_a = {(12, x, 100) for x in range(100)}
    tiles_b = {(12, x, 100) for x in range(99, 199)}  # 1 shared tile out of 200 -> 0.5%
    stats = compute_residual_overlap_stats({"pack_a": tiles_a, "pack_b": tiles_b})
    overlap_pct = stats.get("overlap_pct", stats.get("duplicate_pct", 0.0))
    assert overlap_pct <= 1.5


def test_opt05_cross_border_seam_continuity(tmp_path: Path) -> None:
    """OPT-05: Shared border seam tiles remain identical with 0.0 m error after halo=2 clip."""
    from terrazim.optimize.repack import repack_zim_polygon_clip

    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    border_a = box(-84.0, 35.0, -82.25, 37.0)
    border_b = box(-82.25, 35.0, -80.5, 37.0)

    out_a = tmp_path / "seam_a.zim"
    out_b = tmp_path / "seam_b.zim"
    repack_zim_polygon_clip(fx["pack_a"]["zim_path"], out_a, region_slug="state-a", polygon_geom=border_a, halo_tiles=2, workers=1)
    repack_zim_polygon_clip(fx["pack_b"]["zim_path"], out_b, region_slug="state-b", polygon_geom=border_b, halo_tiles=2, workers=1)

    arch_a = Archive(str(out_a))
    arch_b = Archive(str(out_b))
    seam_path = "tiles/terrain-base/8/69/100.webp"
    assert arch_a.has_entry_by_path(seam_path)
    assert arch_b.has_entry_by_path(seam_path)
    assert bytes(arch_a.get_entry_by_path(seam_path).get_item().content) == bytes(
        arch_b.get_entry_by_path(seam_path).get_item().content
    )


def test_opt06_deterministic_repack_and_alias_promotion(tmp_path: Path) -> None:
    """OPT-06: Preserves companions/metadata and promotes kept alias if canonical target is clipped."""
    from terrazim.optimize.repack import repack_zim_polygon_clip

    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    # Polygon covers only row y=101 (alias tile) and not y=100 (original canonical tile)
    alias_only_poly = box(-83.0, 34.5, -82.0, 35.5)

    out1 = tmp_path / "det_1.zim"
    out2 = tmp_path / "det_2.zim"
    r1 = repack_zim_polygon_clip(fx["pack_a"]["zim_path"], out1, region_slug="state-a", polygon_geom=alias_only_poly, halo_tiles=0, workers=1)
    r2 = repack_zim_polygon_clip(fx["pack_a"]["zim_path"], out2, region_slug="state-a", polygon_geom=alias_only_poly, halo_tiles=0, workers=1)

    assert r1["tiles"]["kept_total"] == r2["tiles"]["kept_total"]
    arch = Archive(str(out1))
    assert arch.check() is True
    assert arch.has_entry_by_path("assets/notes.txt")
    assert bytes(arch.get_entry_by_path("assets/notes.txt").get_item().content) == b"offline-companion-asset"
    assert arch.has_entry_by_path("map-config.json")


def test_opt07_optimize_report_schema_validation() -> None:
    """OPT-07: `validate_optimize_report` accepts valid v1 report and rejects malformed payloads."""
    from terrazim.optimize.repack import validate_optimize_report

    valid_report: dict[str, Any] = {
        "schema": "nosignal.optimize-report.v1",
        "generated_at": "2026-12-23T12:00:00Z",
        "region": "us-co",
        "src_zim": "terrazim_us_co.zim",
        "dst_zim": "terrazim_us_co_opt.zim",
        "dry_run": False,
        "options": {
            "halo_tiles": 2,
            "shard_grid_zoom": None,
            "terrain_codec": "webp_lossless_m4_q90",
            "landcover_codec": "keep",
            "strip_coarse_z_below": None,
            "quantize_non_lidar_z15_m": None,
        },
        "tiles": {
            "input_total": 100,
            "kept_total": 75,
            "clipped_out": 25,
            "stripped_coarse": 0,
            "aliased_preserved": 5,
            "aliases_promoted_to_canonical": 1,
            "by_zoom_kept": {"8": 75},
        },
        "bytes": {
            "src_zim_bytes": 1000,
            "dst_zim_bytes": 700,
            "dst_idx_bytes": 100,
            "bytes_saved": 300,
            "savings_pct": 30.0,
        },
        "integrity": {
            "archive_check_ok": True,
            "idx_tile_count": 75,
            "idx_filename_matches": True,
            "max_abs_error_m": 0.0,
            "lidar_max_abs_error_m": 0.0,
            "non_lidar_max_abs_error_m": 0.0,
            "mismatched_pixels": 0,
            "sha256": "0" * 64,
            "blake3_root": "0" * 64,
        },
        "wall_clock_seconds": 1.2,
    }
    assert validate_optimize_report(valid_report) == []

    bad_report = dict(valid_report, schema="wrong.schema.v0")
    assert len(validate_optimize_report(bad_report)) > 0

    missing_keys: dict[str, Any] = {"schema": "nosignal.optimize-report.v1"}
    assert len(validate_optimize_report(missing_keys)) > 0


def test_opt08_opt09_reencode_terrain_webp_exact_and_delta() -> None:
    """OPT-08/OPT-09: `reencode_terrain_webp` preserves 0.0 m error and reports byte delta."""
    from terrazim.optimize.codecs import TERRAIN_CODECS, reencode_terrain_webp

    elev = _make_synthetic_elevation_tile(256)
    baseline = _encode_terrain_webp(encode_terrain_rgb(elev), method=1, quality=50)

    for codec in TERRAIN_CODECS:
        res = reencode_terrain_webp(baseline, codec=codec, verify_exact=True)
        assert res.codec == codec
        assert res.bytes_before == len(baseline)
        assert res.bytes_after == len(res.data) and res.bytes_after > 0
        assert res.max_abs_error_m == 0.0


def test_opt10_opt11_reencode_landcover_tile_identity_palette() -> None:
    """OPT-10/OPT-11: `reencode_landcover_tile` keeps 0 mismatched pixels and RGBA R-channel parity."""
    from terrazim.optimize.codecs import LANDCOVER_CODECS, reencode_landcover_tile

    arr = _make_synthetic_landcover_tile(256)
    baseline = _encode_landcover_grayscale_png(arr)

    for codec in LANDCOVER_CODECS:
        res = reencode_landcover_tile(baseline, codec=codec, verify_exact=True)
        assert res.codec == codec
        assert res.mismatched_pixels == 0
        rgba = np.asarray(Image.open(io.BytesIO(res.data)).convert("RGBA"), dtype=np.uint8)
        assert int(np.count_nonzero(rgba[..., 0] != arr)) == 0


def test_opt12_imagery_strip_coarse_z_below_8(tmp_path: Path) -> None:
    """OPT-12: `should_strip_coarse_tile` and repack drop imagery `z0-z7` while retaining `z>=8`."""
    from terrazim.optimize.codecs import should_strip_coarse_tile
    from terrazim.optimize.repack import repack_zim_polygon_clip

    for z in range(8):
        assert should_strip_coarse_tile(z, strip_coarse_z_below=8) is True
    for z in range(8, 16):
        assert should_strip_coarse_tile(z, strip_coarse_z_below=8) is False
    assert should_strip_coarse_tile(3, strip_coarse_z_below=None) is False

    tile_blob = _encode_terrain_webp(np.full((32, 32, 3), 90, dtype=np.uint8), method=1, quality=50)
    src_zim = _build_synthetic_state_zim(
        tmp_path / "imagery_coarse.zim",
        region="state-a",
        bbox=(-180.0, -85.0, 180.0, 85.0),
        terrain_tiles={(2, 1, 1): tile_blob, (7, 30, 50): tile_blob, (8, 69, 100): tile_blob},
    )["zim_path"]

    dst_zim = tmp_path / "imagery_stripped.zim"
    report = repack_zim_polygon_clip(
        src_zim,
        dst_zim,
        region_slug="state-a",
        strip_coarse_z_below=8,
        workers=1,
    )
    assert report["tiles"]["stripped_coarse"] == 2
    arch = Archive(str(dst_zim))
    assert not arch.has_entry_by_path("tiles/terrain-base/2/1/1.webp")
    assert not arch.has_entry_by_path("tiles/terrain-base/7/30/50.webp")
    assert arch.has_entry_by_path("tiles/terrain-base/8/69/100.webp")


def test_opt13_quantize_non_lidar_z15_opt_in_guard(tmp_path: Path) -> None:
    """OPT-13: Priority 3 quantization is disabled by default and requires explicit LiDAR mask."""
    from terrazim.optimize.codecs import quantize_non_lidar_z15, reencode_quantized_terrain_z15
    from terrazim.optimize.repack import repack_zim_polygon_clip

    elev = _make_synthetic_elevation_tile(256)
    mask = np.zeros((256, 256), dtype=bool)
    out, stats = quantize_non_lidar_z15(elev, mask, z=15, step_m=0.5, enabled=False)
    assert np.array_equal(out, elev)
    assert stats.get("max_abs_error_m", 0.0) == 0.0

    raw = _encode_terrain_webp(encode_terrain_rgb(elev), method=1, quality=50)
    res = reencode_quantized_terrain_z15(raw, mask, step_m=0.5, enabled=False)
    assert res.max_abs_error_m == 0.0

    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    with pytest.raises(ValueError):
        repack_zim_polygon_clip(
            fx["pack_a"]["zim_path"],
            tmp_path / "should_fail.zim",
            region_slug="state-a",
            quantize_non_lidar_z15_m=0.5,
            lidar_mask_by_tile=None,
        )


def test_opt14_opt15_quantize_non_lidar_z15_mask_and_bounds() -> None:
    """OPT-14/OPT-15: Strict LiDAR mask keeps 0.0 m error; non-LiDAR z15 bounded <= 0.25 m."""
    from terrazim.optimize.codecs import quantize_non_lidar_z15, reencode_quantized_terrain_z15

    elev = _make_synthetic_elevation_tile(256)
    lidar_mask = np.zeros((256, 256), dtype=bool)
    lidar_mask[:, :128] = True  # left half is 1 m LiDAR

    # z14 must remain completely untouched
    out14, _ = quantize_non_lidar_z15(elev, lidar_mask, z=14, step_m=0.5, enabled=True)
    assert np.array_equal(out14, elev)

    # z15 quantizes only ~lidar_mask
    out15, _stats = quantize_non_lidar_z15(elev, lidar_mask, z=15, step_m=0.5, enabled=True)
    lidar_err = float(np.max(np.abs(out15[lidar_mask] - elev[lidar_mask])))
    non_lidar_err = float(np.max(np.abs(out15[~lidar_mask] - elev[~lidar_mask])))
    assert lidar_err == 0.0
    assert non_lidar_err <= 0.25

    raw = _encode_terrain_webp(encode_terrain_rgb(elev), method=1, quality=50)
    ref_elev = decode_terrain_rgb(encode_terrain_rgb(elev))
    res = reencode_quantized_terrain_z15(raw, lidar_mask, step_m=0.5, enabled=True)
    dec = decode_terrain_rgb(np.asarray(Image.open(io.BytesIO(res.data)).convert("RGB"), dtype=np.uint8))
    assert float(np.max(np.abs(dec[lidar_mask] - ref_elev[lidar_mask]))) == 0.0
    assert float(np.max(np.abs(dec[~lidar_mask] - ref_elev[~lidar_mask]))) <= 0.25 + 1e-9


def test_opt16_opt17_opt18_repack_idx_range_and_no_pmtiles(tmp_path: Path) -> None:
    """OPT-16/OPT-17/OPT-18: Repacked archive passes `Archive.check()`, Range slice parity, 0 `.pmtiles`."""
    from terrazim.optimize.repack import repack_zim_polygon_clip

    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    dst = tmp_path / "range_check.zim"
    report = repack_zim_polygon_clip(
        fx["pack_a"]["zim_path"],
        dst,
        region_slug="state-a",
        polygon_geom=box(*fx["bbox_a"]),
        halo_tiles=2,
        emit_idx=True,
        workers=1,
    )

    assert report["integrity"]["archive_check_ok"] is True
    assert report["integrity"]["idx_filename_matches"] is True
    assert not list(tmp_path.glob("*.pmtiles"))

    idx_path = Path(f"{dst}.idx")
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    arch = Archive(str(dst))
    assert arch.check() is True

    with dst.open("rb") as fh:
        for zxy, span in idx_data["tiers"]["terrain-base"].items():
            off, length = span
            fh.seek(off)
            raw_slice = fh.read(length)
            entry_bytes = bytes(arch.get_entry_by_path(f"tiles/terrain-base/{zxy}.webp").get_item().content)
            assert raw_slice == entry_bytes


def test_opt20_opt21_marinezim_overlap_contract_helper() -> None:
    """OPT-20/OPT-21: Residual overlap audit verifies S-102 UHD <= 1.5% threshold helper."""
    from terrazim.optimize.clip import compute_residual_overlap_stats

    s102_a = {(14, x, 10) for x in range(100)}
    s102_b = {(14, x, 10) for x in range(99, 199)}
    stats = compute_residual_overlap_stats({"s102_a": s102_a, "s102_b": s102_b})
    overlap_pct = stats.get("overlap_pct", stats.get("duplicate_pct", 0.0))
    assert overlap_pct <= 1.5


def test_opt22_opt23_opt24_repack_dry_run_and_atomic_tmp_semantics(tmp_path: Path) -> None:
    """OPT-22/OPT-23/OPT-24: `--dry-run` writes zero files; real run leaves 0 `.tmp` & sets `supersedes`."""
    from terrazim.optimize.repack import repack_zim_polygon_clip

    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    dst_dry = tmp_path / "dry_run_out.zim"
    dry_report = repack_zim_polygon_clip(
        fx["pack_a"]["zim_path"],
        dst_dry,
        region_slug="state-a",
        polygon_geom=box(*fx["bbox_a"]),
        dry_run=True,
        workers=1,
    )
    assert dry_report["dry_run"] is True
    assert not dst_dry.exists()
    assert not Path(f"{dst_dry}.tmp").exists()
    assert not Path(f"{dst_dry}.idx").exists()

    dst_real = tmp_path / "real_out.zim"
    real_report = repack_zim_polygon_clip(
        fx["pack_a"]["zim_path"],
        dst_real,
        region_slug="state-a",
        polygon_geom=box(*fx["bbox_a"]),
        compute_blake3=True,
        supersedes="terrazim_state_a",
        workers=1,
    )
    assert dst_real.is_file()
    assert Path(f"{dst_real}.idx").is_file()
    assert not Path(f"{dst_real}.tmp").exists()
    assert not Path(f"{dst_real}.idx.tmp").exists()
    assert real_report["supersedes"] == "terrazim_state_a"
    assert len(real_report["integrity"]["sha256"]) == 64
    assert len(real_report["integrity"]["blake3_root"]) == 64


def test_opt01_cli_optimize_pack_wave_and_benchmark_dry_run(tmp_path: Path) -> None:
    """OPT-01/OPT-07/OPT-24: CLI `optimize-pack`, `optimize-wave`, `benchmark-pack` `--dry-run`."""
    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    src_zim = fx["pack_a"]["zim_path"]
    runner = CliRunner()

    r_pack = runner.invoke(
        cli_main,
        [
            "optimize-pack",
            str(src_zim),
            "--region",
            "state-a",
            "--halo-tiles",
            "2",
            "--terrain-codec",
            "webp_lossless_m4_q90",
            "--landcover-codec",
            "keep",
            "--dry-run",
        ],
    )
    assert r_pack.exit_code == 0, r_pack.output
    pack_doc = json.loads(r_pack.output)
    assert pack_doc["schema"] == "nosignal.optimize-report.v1"
    assert pack_doc["dry_run"] is True

    r_wave = runner.invoke(
        cli_main,
        [
            "optimize-wave",
            "--input-dir",
            str(tmp_path),
            "--output-dir",
            str(tmp_path / "staged"),
            "--layer",
            "terrain",
            "--halo-tiles",
            "2",
            "--dry-run",
        ],
    )
    assert r_wave.exit_code == 0, r_wave.output

    r_bench = runner.invoke(
        cli_main,
        [
            "benchmark-pack",
            str(src_zim),
            "--region",
            "state-a",
            "--work-dir",
            str(tmp_path / "bench"),
            "--halo-tiles",
            "2",
            "--terrain-codec",
            "keep",
            "--terrain-codec",
            "webp_lossless_m4_q90",
            "--dry-run",
        ],
    )
    assert r_bench.exit_code == 0, r_bench.output


# ===========================================================================
# GROUP 3: ENHANCEMENT VERIFICATION TESTS (SEAM, IDX ESTIMATOR, STRICT GUARD)
# ===========================================================================


def _build_generic_tile_zim(
    zim_path: Path,
    *,
    region: str,
    tiles: dict[str, tuple[str, bytes]],
    redirects: dict[str, str] | None = None,
) -> Path:
    """Create a minimal uncompressed `.zim` archive with arbitrary tile paths and optional redirects."""
    zim_path.parent.mkdir(parents=True, exist_ok=True)
    zim_path.unlink(missing_ok=True)
    creator = (
        Creator(str(zim_path))
        .config_nbworkers(1)
        .config_clustersize(512 * 1024)
        .config_compression(Compression.none)
    )
    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", region)
        creator.add_metadata("Title", f"Synthetic {region}")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", "2026-12-23")
        creator.add_item(_BytesItem("index.html", region, "text/html", b"<html>ok</html>", front=True))
        for path, (mime, data) in sorted(tiles.items()):
            creator.add_item(_BytesItem(path, path, mime, data))
        for alias_path, target_path in sorted((redirects or {}).items()):
            creator.add_redirection(alias_path, "", target_path, {Hint.FRONT_ARTICLE: 0})
    return zim_path


def test_opt05_verify_cross_border_seam_terrain_parity_and_defects(tmp_path: Path) -> None:
    """OPT-05: `verify_cross_border_seam` validates terrain parity, redirects, mismatches, and gaps."""
    from terrazim.optimize.clip import verify_cross_border_seam

    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    # Thin box overlapping shared z=8 tile column x=69..70 (around lon -82.25)
    border_geom = box(-82.5, 35.5, -82.0, 36.5)

    res_ok = verify_cross_border_seam(
        fx["pack_a"]["zim_path"],
        fx["pack_b"]["zim_path"],
        border_geom,
        layer="terrain",
    )
    assert res_ok["layer"] == "terrain"
    assert res_ok["ok"] is True
    assert res_ok["shared_seam_tiles"] >= 1
    assert res_ok["missing_in_a"] == 0
    assert res_ok["missing_in_b"] == 0
    assert res_ok["byte_mismatches"] == 0
    assert res_ok["max_abs_error_m"] == 0.0

    # Tampered elevation tile (+1.0 m) on seam must fail with max_abs_error_m >= 0.99
    elev = _make_synthetic_elevation_tile(256)
    elev_shifted = np.round(elev + 1.0, 1)
    bad_webp = _encode_terrain_webp(encode_terrain_rgb(elev_shifted), method=1, quality=50)
    seam_tiles_bad = dict(fx["tiles_b"])
    seam_tiles_bad[(8, 69, 100)] = bad_webp
    seam_tiles_bad[(8, 70, 100)] = bad_webp
    pack_bad = _build_synthetic_state_zim(
        tmp_path / "terrazim_state_b_bad.zim",
        region="state-b-bad",
        bbox=fx["bbox_b"],
        terrain_tiles=seam_tiles_bad,
        write_idx=False,
    )
    res_bad = verify_cross_border_seam(
        fx["pack_a"]["zim_path"],
        pack_bad["zim_path"],
        border_geom,
        layer="terrain",
    )
    assert res_bad["ok"] is False
    assert res_bad["byte_mismatches"] >= 1
    assert res_bad["max_abs_error_m"] >= 0.99

    # Missing seam tile in archive B must fail with missing_in_b >= 1
    seam_tiles_missing = {k: v for k, v in fx["tiles_b"].items() if k != (8, 69, 100)}
    pack_missing = _build_synthetic_state_zim(
        tmp_path / "terrazim_state_b_missing.zim",
        region="state-b-missing",
        bbox=fx["bbox_b"],
        terrain_tiles=seam_tiles_missing,
        write_idx=False,
    )
    res_miss = verify_cross_border_seam(
        fx["pack_a"]["zim_path"],
        pack_missing["zim_path"],
        border_geom,
        layer="terrain",
    )
    assert res_miss["ok"] is False
    assert res_miss["missing_in_b"] >= 1


def test_opt05_opt10_opt12_verify_cross_border_seam_landcover_and_imagery(tmp_path: Path) -> None:
    """OPT-05/OPT-10/OPT-12: Seam verifier checks landcover Red-channel and imagery RGB parity."""
    from terrazim.optimize.clip import verify_cross_border_seam

    border_geom = box(-82.5, 35.5, -82.0, 36.5)

    # Landcover pair (with TileAliaser-style redirect in archive A)
    lc_arr = _make_synthetic_landcover_tile(256)
    lc_arr_bad = lc_arr.copy()
    lc_arr_bad[0, 0] = (lc_arr_bad[0, 0] + 1) % 9
    lc_good_png = _encode_landcover_indexed4_png(lc_arr)
    lc_bad_png = _encode_landcover_indexed4_png(lc_arr_bad)

    lc_a = _build_generic_tile_zim(
        tmp_path / "lc_a.zim",
        region="lc-a",
        tiles={"tiles/rf-clutter/8/69/99.png": ("image/png", lc_good_png)},
        redirects={"tiles/rf-clutter/8/69/100.png": "tiles/rf-clutter/8/69/99.png"},
    )
    lc_b_ok = _build_generic_tile_zim(
        tmp_path / "lc_b_ok.zim",
        region="lc-b-ok",
        tiles={"tiles/rf-clutter/8/69/100.png": ("image/png", lc_good_png)},
    )
    lc_b_bad = _build_generic_tile_zim(
        tmp_path / "lc_b_bad.zim",
        region="lc-b-bad",
        tiles={"tiles/rf-clutter/8/69/100.png": ("image/png", lc_bad_png)},
    )

    res_lc_ok = verify_cross_border_seam(lc_a, lc_b_ok, border_geom, layer="landcover")
    assert res_lc_ok["ok"] is True
    assert res_lc_ok["shared_seam_tiles"] >= 1
    assert res_lc_ok["mismatched_pixels"] == 0

    res_lc_bad = verify_cross_border_seam(lc_a, lc_b_bad, border_geom, layer="landcover")
    assert res_lc_bad["ok"] is False
    assert res_lc_bad["mismatched_pixels"] >= 1
    assert res_lc_bad["byte_mismatches"] >= 1

    # Imagery pair (`tiles/{z}/{x}/{y}.webp`)
    img_rgb = np.full((64, 64, 3), 140, dtype=np.uint8)
    img_rgb_bad = img_rgb.copy()
    img_rgb_bad[5, 5, 1] = 141
    img_good = _encode_terrain_webp(img_rgb, method=1, quality=50)
    img_bad = _encode_terrain_webp(img_rgb_bad, method=1, quality=50)

    im_a = _build_generic_tile_zim(
        tmp_path / "im_a.zim",
        region="im-a",
        tiles={"tiles/8/69/100.webp": ("image/webp", img_good)},
    )
    im_b_ok = _build_generic_tile_zim(
        tmp_path / "im_b_ok.zim",
        region="im-b-ok",
        tiles={"tiles/8/69/100.webp": ("image/webp", img_good)},
    )
    im_b_bad = _build_generic_tile_zim(
        tmp_path / "im_b_bad.zim",
        region="im-b-bad",
        tiles={"tiles/8/69/100.webp": ("image/webp", img_bad)},
    )

    res_im_ok = verify_cross_border_seam(im_a, im_b_ok, border_geom, layer="imagery")
    assert res_im_ok["ok"] is True
    assert res_im_ok["mismatched_pixels"] == 0

    res_im_bad = verify_cross_border_seam(im_a, im_b_bad, border_geom, layer="imagery")
    assert res_im_bad["ok"] is False
    assert res_im_bad["mismatched_pixels"] >= 1


def test_opt01_opt03_opt12_estimate_pack_savings_from_idx_dedup(tmp_path: Path) -> None:
    """OPT-01/OPT-03/OPT-12: `estimate_pack_savings_from_idx` deduplicates canonical spans & conserves bytes."""
    from terrazim.optimize.benchmark import estimate_pack_savings_from_idx

    # Synthetic `.zim.idx` exercising:
    # - shared span [100, 300]: canonical tile (8/10/10) CLIPPED, alias tile (8/69/100) KEPT -> MUST be kept once
    # - shared span [400, 500]: both tiles (8/1/1, 8/2/2) CLIPPED -> MUST be counted ONCE in clip_saved_bytes
    # - coarse z=3 tile [900, 200]: STRIPPED when strip_coarse_z_below=8
    # - unique kept tile (8/69/101) [1100, 400]: KEPT
    # Unique raw sum = 300 + 500 + 200 + 400 = 1400 bytes
    idx_payload = {
        "schema": "terrazim.zim-idx.v1",
        "zim_filename": "synthetic.zim",
        "tiers": {
            "terrain-base": {
                "8/10/10": [100, 300],
                "8/69/100": [100, 300],
                "8/1/1": [400, 500],
                "8/2/2": [400, 500],
                "3/1/2": [900, 200],
                "8/69/101": [1100, 400],
            }
        },
    }
    idx_path = tmp_path / "synthetic.zim.idx"
    idx_path.write_text(json.dumps(idx_payload), encoding="utf-8")

    # Polygon covers tiles 8/69/100 (lat 35.461..36.598) and 8/69/101 (lat 34.307..35.461) and excludes 8/10/10, 8/1/1, 8/2/2
    poly = box(-83.0, 35.0, -82.0, 36.2)
    est = estimate_pack_savings_from_idx(
        idx_path,
        zim_size_bytes=1600,
        polygon_geom=poly,
        halo_tiles=0,
        strip_coarse_z_below=8,
    )

    assert est["input_tiles"] == 6
    assert est["stripped_coarse_tiles"] == 1
    assert est["kept_tiles"] == 2
    assert est["clipped_tiles"] == 3
    assert est["raw_input_bytes"] == 1400
    assert est["raw_kept_bytes"] == 700  # 300 (promoted shared span) + 400
    assert est["clip_saved_bytes"] == 500  # 500 counted once, NOT 1000
    assert est["strip_saved_bytes"] == 200
    assert est["raw_kept_bytes"] + est["clip_saved_bytes"] + est["strip_saved_bytes"] == est["raw_input_bytes"]
    assert est["zim_overhead_bytes"] == 200
    assert est["est_post_bytes"] == 900
    assert est["by_zoom_kept_bytes"] == {"8": 700}
    assert est["by_zoom_clipped_bytes"] == {"8": 500}

    # Also verify against a real `.zim.idx` produced by `build_zim_spatial_index`
    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    real_est = estimate_pack_savings_from_idx(
        fx["pack_a"]["idx_path"],
        zim_size_bytes=fx["pack_a"]["zim_path"].stat().st_size,
        polygon_geom=box(*fx["bbox_a"]),
        halo_tiles=2,
    )
    assert real_est["raw_kept_bytes"] + real_est["clip_saved_bytes"] + real_est["strip_saved_bytes"] == real_est["raw_input_bytes"]
    assert real_est["input_tiles"] == len(fx["tiles_a"])


def test_opt13_strict_lossless_guard_and_reexports(tmp_path: Path) -> None:
    """OPT-13/OPT-14/OPT-15: `strict_lossless=True` blocks quantization even on dry-run; exports present."""
    import terrazim.optimize as opt
    from terrazim.optimize.repack import RepackOptions, repack_zim_polygon_clip

    assert callable(opt.verify_cross_border_seam)
    assert callable(opt.estimate_pack_savings_from_idx)
    assert RepackOptions().strict_lossless is True

    fx = _make_synthetic_two_state_overlap_fixture(tmp_path)
    dummy_mask = {(8, 68, 100): np.ones((256, 256), dtype=bool)}

    # Default strict_lossless=True must reject quantization even on dry_run=True and with a mask provided
    with pytest.raises(ValueError):
        repack_zim_polygon_clip(
            fx["pack_a"]["zim_path"],
            tmp_path / "blocked.zim",
            region_slug="state-a",
            quantize_non_lidar_z15_m=0.5,
            lidar_mask_by_tile=dummy_mask,
            dry_run=True,
        )

    # Opting out of strict_lossless STILL requires an explicit lidar_mask_by_tile
    with pytest.raises(ValueError):
        repack_zim_polygon_clip(
            fx["pack_a"]["zim_path"],
            tmp_path / "blocked_no_mask.zim",
            region_slug="state-a",
            strict_lossless=False,
            quantize_non_lidar_z15_m=0.5,
            lidar_mask_by_tile=None,
            dry_run=True,
        )

    # Dry-run records strict_lossless flag cleanly in options
    rep_strict = repack_zim_polygon_clip(
        fx["pack_a"]["zim_path"],
        tmp_path / "ok_strict.zim",
        region_slug="state-a",
        dry_run=True,
    )
    assert rep_strict["options"]["strict_lossless"] is True

    rep_opt_out = repack_zim_polygon_clip(
        fx["pack_a"]["zim_path"],
        tmp_path / "ok_opt_out.zim",
        region_slug="state-a",
        strict_lossless=False,
        quantize_non_lidar_z15_m=0.5,
        lidar_mask_by_tile=dummy_mask,
        dry_run=True,
    )
    assert rep_opt_out["options"]["strict_lossless"] is False


def test_opt04_alaska_and_texas_substate_polygons_disjoint(tmp_path: Path) -> None:
    """OPT-04: Alaska (4 sub-state) and Texas (2 sub-state) partitions are pairwise disjoint with 100% coverage."""
    from shapely.ops import unary_union
    from terrazim.optimize.clip import load_region_polygon

    ak_box = box(-179.9, 51.2, -129.95, 71.4)
    tx_box = box(-106.65, 25.84, -93.51, 36.5)
    geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"iso_3166_2": "US-AK"},
                "geometry": ak_box.__geo_interface__,
            },
            {
                "type": "Feature",
                "properties": {"iso_3166_2": "US-TX"},
                "geometry": tx_box.__geo_interface__,
            },
        ],
    }
    poly_path = tmp_path / "ak_tx.geojson"
    poly_path.write_text(json.dumps(geojson), encoding="utf-8")

    ak_slugs = ("us-ak-aleutians", "us-ak-interior-west", "us-ak-southcentral", "us-ak-southeast")
    ak_geoms = [load_region_polygon(s, polygon_source=poly_path) for s in ak_slugs]
    for i in range(len(ak_geoms)):
        assert not ak_geoms[i].is_empty
        for j in range(i + 1, len(ak_geoms)):
            assert ak_geoms[i].intersection(ak_geoms[j]).area == 0.0, (
                f"Expected disjoint {ak_slugs[i]} vs {ak_slugs[j]}"
            )
    expected_ak = ak_box.intersection(unary_union([box(*REGIONS[s].bbox) for s in ak_slugs]))
    assert abs(unary_union(ak_geoms).area - expected_ak.area) < 1e-9

    tx_e = load_region_polygon("us-tx-east", polygon_source=poly_path)
    tx_w = load_region_polygon("us-tx-west", polygon_source=poly_path)
    assert tx_e.intersection(tx_w).area == 0.0
    expected_tx = tx_box.intersection(unary_union([box(*REGIONS["us-tx-east"].bbox), box(*REGIONS["us-tx-west"].bbox)]))
    assert abs(unary_union([tx_e, tx_w]).area - expected_tx.area) < 1e-9


def test_opt08_terrain_m5_q95_and_landcover_oxipng_max_lossless() -> None:
    """OPT-08/OPT-10: New `webp_lossless_m5_q95` and `png_indexed4_oxipng_max` codecs stay strictly lossless."""
    from terrazim.optimize.codecs import (
        LANDCOVER_CODECS,
        TERRAIN_CODECS,
        reencode_landcover_tile,
        reencode_terrain_webp,
    )

    assert "webp_lossless_m5_q95" in TERRAIN_CODECS
    assert "png_indexed4_oxipng_max" in LANDCOVER_CODECS

    elev = _make_synthetic_elevation_tile(256)
    raw_terr = _encode_terrain_webp(encode_terrain_rgb(elev), method=1, quality=50)
    res_t = reencode_terrain_webp(raw_terr, codec="webp_lossless_m5_q95", verify_exact=True)
    assert res_t.max_abs_error_m == 0.0
    assert res_t.mismatched_pixels == 0

    lc = _make_synthetic_landcover_tile(256)
    raw_lc = _encode_landcover_grayscale_png(lc)
    res_lc = reencode_landcover_tile(raw_lc, codec="png_indexed4_oxipng_max", verify_exact=True)
    assert res_lc.mismatched_pixels == 0
    rgba = np.asarray(Image.open(io.BytesIO(res_lc.data)).convert("RGBA"), dtype=np.uint8)
    assert int(np.count_nonzero(rgba[..., 0] != lc)) == 0


def test_opt06_repack_exact_dedup_and_adaptive_skip(tmp_path: Path) -> None:
    """OPT-06/OPT-09: Post-reencode `exact_dedup` creates redirects; `min_codec_gain_pct` skips low-gain packs."""
    from terrazim.optimize.repack import repack_zim_polygon_clip

    # Build a synthetic pack with two IDENTICAL large tiles (> 640 B, beyond TileAliaser threshold)
    elev = _make_synthetic_elevation_tile(256)
    big_webp = _encode_terrain_webp(encode_terrain_rgb(elev), method=1, quality=50)
    assert len(big_webp) > 640

    src_zim = _build_synthetic_state_zim(
        tmp_path / "dedup_src.zim",
        region="state-a",
        bbox=(-84.0, 35.0, -82.0, 37.0),
        terrain_tiles={
            (8, 68, 100): big_webp,
            (8, 68, 101): big_webp,
        },
    )["zim_path"]

    dst_zim = tmp_path / "dedup_out.zim"
    rep = repack_zim_polygon_clip(
        src_zim,
        dst_zim,
        region_slug="state-a",
        terrain_codec="keep",
        exact_dedup=True,
        workers=1,
    )
    assert rep["tiles"]["exact_dedups_redirected"] == 1
    assert rep["integrity"]["archive_check_ok"] is True
    assert rep["integrity"]["idx_tile_count"] == 2
    arch = Archive(str(dst_zim))
    e1 = arch.get_entry_by_path("tiles/terrain-base/8/68/101.webp")
    assert e1.is_redirect is True
    assert bytes(e1.get_redirect_entry().get_item().content) == big_webp

    # Adaptive skip: require 99% lossless gain -> must automatically switch to "keep"
    dst_skip = tmp_path / "skip_out.zim"
    rep_skip = repack_zim_polygon_clip(
        src_zim,
        dst_skip,
        region_slug="state-a",
        terrain_codec="webp_lossless_m4_q90",
        min_codec_gain_pct=99.0,
        workers=1,
    )
    assert rep_skip["options"]["adaptive_codec_skipped"] is True
    assert rep_skip["options"]["effective_terrain_codec"] == "keep"

