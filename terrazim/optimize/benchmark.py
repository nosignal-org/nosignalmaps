"""Single-pack benchmark runner projecting corpus-wide savings and wall-clock time."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from libzim.reader import Archive

from terrazim.optimize.clip import compute_kept_tiles_for_polygon
from terrazim.optimize.codecs import should_strip_coarse_tile
from terrazim.optimize.repack import _classify_tile_path, repack_zim_polygon_clip

OPTIMIZE_BENCHMARK_SCHEMA = "nosignal.optimize-benchmark.v1"


def _detect_pack_profile(src_zim: Path) -> tuple[int, set[str]]:
    arch = Archive(str(src_zim))
    count = 0
    kinds: set[str] = set()
    for entry in arch.iter_by_path():
        cls = _classify_tile_path(entry.path)
        if cls is not None:
            count += 1
            kinds.add(cls[4])
    return count, kinds


def _variant_label(
    halo_tiles: int,
    terrain_codec: str,
    landcover_codec: str,
    strip_coarse_z_below: int | None,
) -> str:
    parts = [f"clip_h{halo_tiles}"]
    if terrain_codec != "keep":
        parts.append(f"t_{terrain_codec}")
    if landcover_codec != "keep":
        parts.append(f"lc_{landcover_codec}")
    if strip_coarse_z_below is not None:
        parts.append(f"strip_z{strip_coarse_z_below}")
    if len(parts) == 1:
        parts.append("keep")
    return "_".join(parts)


def benchmark_pack(
    src_zim: Path,
    *,
    region_slug: str,
    work_dir: Path,
    polygon_geom: Any | None = None,
    halo_tiles: int = 2,
    terrain_codecs: tuple[str, ...] = ("keep", "webp_lossless_m4_q90", "webp_lossless_m6_q100"),
    landcover_codecs: tuple[str, ...] = ("keep", "png_indexed4", "png_indexed4_oxipng", "webp_lossless_m6"),
    strip_coarse_z_below: int | None = None,
    corpus_tile_count: int = 39_445_385,
    corpus_disk_bytes: int = 587_378_000_000,
    workers: int = 4,
) -> dict[str, Any]:
    """Run non-destructive codec + clip benchmark variants against a single `.zim` archive."""
    src_zim = Path(src_zim)
    work_dir = Path(work_dir)
    if not src_zim.is_file():
        raise FileNotFoundError(f"Source ZIM not found: {src_zim}")
    work_dir.mkdir(parents=True, exist_ok=True)

    baseline_bytes = src_zim.stat().st_size
    baseline_tile_count, kinds = _detect_pack_profile(src_zim)

    # Build applicable variant matrix based on tile kinds in src_zim
    plan: list[tuple[str, str, int | None]] = []
    if "terrain" in kinds:
        for tc in terrain_codecs:
            plan.append((tc, "keep", strip_coarse_z_below))
    elif "landcover" in kinds:
        for lc in landcover_codecs:
            plan.append(("keep", lc, strip_coarse_z_below))
    else:
        plan.append(("keep", "keep", None))
        if strip_coarse_z_below is not None:
            plan.append(("keep", "keep", strip_coarse_z_below))

    variants: list[dict[str, Any]] = []
    for tc, lc, strip_z in plan:
        name = _variant_label(halo_tiles, tc, lc, strip_z)
        out_zim = work_dir / f"{region_slug}_{name}.zim"
        rep = repack_zim_polygon_clip(
            src_zim,
            out_zim,
            region_slug=region_slug,
            polygon_geom=polygon_geom,
            halo_tiles=halo_tiles,
            terrain_codec=tc,
            landcover_codec=lc,
            strip_coarse_z_below=strip_z,
            emit_idx=True,
            compute_blake3=False,
            dry_run=False,
            workers=workers,
        )
        kept = int(rep["tiles"]["kept_total"])
        out_bytes = int(rep["bytes"]["dst_zim_bytes"])
        savings_bytes = int(rep["bytes"]["bytes_saved"])
        savings_pct = float(rep["bytes"]["savings_pct"])
        wall_s = max(float(rep["wall_clock_seconds"]), 1e-6)
        tiles_per_sec = round(kept / wall_s, 2) if kept > 0 else 0.0
        variants.append(
            {
                "name": name,
                "halo_tiles": halo_tiles,
                "terrain_codec": tc,
                "landcover_codec": lc,
                "strip_coarse_z_below": strip_z,
                "kept_tiles": kept,
                "output_bytes": out_bytes,
                "savings_bytes": savings_bytes,
                "savings_pct": savings_pct,
                "max_abs_error_m": float(rep["integrity"]["max_abs_error_m"]),
                "mismatched_pixels": int(rep["integrity"]["mismatched_pixels"]),
                "wall_clock_seconds": round(wall_s, 4),
                "tiles_per_sec": tiles_per_sec,
            }
        )

    best = max(variants, key=lambda v: v["savings_bytes"])
    ratio = (best["output_bytes"] / baseline_bytes) if baseline_bytes > 0 else 1.0
    projected_corpus_bytes = int(round(corpus_disk_bytes * ratio))
    projected_savings_bytes = int(corpus_disk_bytes - projected_corpus_bytes)
    best_tps = float(best["tiles_per_sec"])
    projected_hours = (
        round((corpus_tile_count / best_tps) / 3600.0, 2) if best_tps > 0 else 0.0
    )

    return {
        "schema": OPTIMIZE_BENCHMARK_SCHEMA,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "region": region_slug,
        "src_zim": src_zim.name,
        "baseline_bytes": baseline_bytes,
        "baseline_tile_count": baseline_tile_count,
        "workers": int(workers),
        "variants": variants,
        "projection": {
            "corpus_tile_count": int(corpus_tile_count),
            "corpus_disk_bytes": int(corpus_disk_bytes),
            "recommended_variant": best["name"],
            "projected_corpus_bytes": projected_corpus_bytes,
            "projected_savings_bytes": projected_savings_bytes,
            "projected_wall_clock_hours": projected_hours,
        },
    }


def validate_optimize_benchmark(payload: dict[str, Any]) -> list[str]:
    """Validate a `nosignal.optimize-benchmark.v1` payload; return list of errors (empty if valid)."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["payload must be a dict"]

    if payload.get("schema") != OPTIMIZE_BENCHMARK_SCHEMA:
        errors.append(
            f"schema must be {OPTIMIZE_BENCHMARK_SCHEMA!r}, got {payload.get('schema')!r}"
        )

    required_top = (
        "schema",
        "generated_at",
        "region",
        "src_zim",
        "baseline_bytes",
        "baseline_tile_count",
        "variants",
        "projection",
        "workers",
    )
    for k in required_top:
        if k not in payload:
            errors.append(f"missing required top-level key: {k}")

    variants = payload.get("variants")
    if not isinstance(variants, list) or not variants:
        errors.append("variants must be a non-empty list")
    else:
        for i, v in enumerate(variants):
            for vk in (
                "name",
                "halo_tiles",
                "terrain_codec",
                "landcover_codec",
                "kept_tiles",
                "output_bytes",
                "savings_bytes",
                "savings_pct",
                "max_abs_error_m",
                "mismatched_pixels",
                "wall_clock_seconds",
                "tiles_per_sec",
            ):
                if vk not in v:
                    errors.append(f"variants[{i}] missing key: {vk}")

    proj = payload.get("projection")
    if not isinstance(proj, dict):
        errors.append("projection must be a dict")
    else:
        for pk in (
            "corpus_tile_count",
            "corpus_disk_bytes",
            "recommended_variant",
            "projected_corpus_bytes",
            "projected_savings_bytes",
            "projected_wall_clock_hours",
        ):
            if pk not in proj:
                errors.append(f"projection missing key: {pk}")

    return errors


def estimate_pack_savings_from_idx(
    idx_path: Path,
    zim_size_bytes: int,
    polygon_geom: Any,
    *,
    halo_tiles: int = 2,
    strip_coarse_z_below: int | None = None,
) -> dict[str, Any]:
    """Estimate exact polygon-clip & coarse-strip byte savings from a `.zim.idx` sidecar.

    Deduplicates shared canonical `(offset, length)` spans so `TileAliaser` redirects are
    never double-counted, and promotes any span referenced by a kept alias tile so
    conservation holds exactly:
    `raw_kept_bytes + clip_saved_bytes + strip_saved_bytes == raw_input_bytes`.
    """
    idx_path = Path(idx_path)
    if not idx_path.is_file():
        raise FileNotFoundError(f"Index file not found: {idx_path}")
    if halo_tiles < 0:
        raise ValueError(f"halo_tiles must be >= 0, got {halo_tiles}")

    payload = json.loads(idx_path.read_text(encoding="utf-8"))
    tiers = payload.get("tiers") or {}

    all_entries: list[tuple[int, int, int, tuple[int, int]]] = []  # (z, x, y, (off, length))
    span_len: dict[tuple[int, int], int] = {}
    all_coords: set[tuple[int, int, int]] = set()

    for _tier_name, tile_map in sorted(tiers.items()):
        if not isinstance(tile_map, dict):
            continue
        for zxy_key, rng in tile_map.items():
            if not isinstance(rng, list) or len(rng) != 2:
                continue
            parts = zxy_key.split("/")
            if len(parts) != 3:
                continue
            z, x, y = int(parts[0]), int(parts[1]), int(parts[2])
            off, length = int(rng[0]), int(rng[1])
            if off < 0 or length <= 0:
                continue
            span = (off, length)
            span_len[span] = length
            all_entries.append((z, x, y, span))
            all_coords.add((z, x, y))

    input_tiles = len(all_entries)
    after_strip_entries: list[tuple[int, int, int, tuple[int, int]]] = []
    after_strip_coords: set[tuple[int, int, int]] = set()
    stripped_coarse_tiles = 0

    for z, x, y, span in all_entries:
        if should_strip_coarse_tile(z, strip_coarse_z_below=strip_coarse_z_below):
            stripped_coarse_tiles += 1
        else:
            after_strip_entries.append((z, x, y, span))
            after_strip_coords.add((z, x, y))

    kept_coords = (
        compute_kept_tiles_for_polygon(after_strip_coords, polygon_geom, halo_tiles=halo_tiles)
        if polygon_geom is not None
        else set(after_strip_coords)
    )

    kept_tiles = 0
    clipped_tiles = 0
    kept_spans: set[tuple[int, int]] = set()
    after_strip_spans: set[tuple[int, int]] = set()
    kept_span_zoom: dict[tuple[int, int], int] = {}
    clipped_span_zoom: dict[tuple[int, int], int] = {}

    for z, x, y, span in sorted(after_strip_entries, key=lambda e: (e[0], e[1], e[2], e[3])):
        after_strip_spans.add(span)
        if (z, x, y) in kept_coords:
            kept_tiles += 1
            kept_spans.add(span)
            kept_span_zoom.setdefault(span, z)
        else:
            clipped_tiles += 1
            clipped_span_zoom.setdefault(span, z)

    raw_input_bytes = sum(span_len.values())
    raw_kept_bytes = sum(span_len[s] for s in kept_spans)
    clipped_only_spans = after_strip_spans - kept_spans
    stripped_only_spans = set(span_len.keys()) - after_strip_spans
    clip_saved_bytes = sum(span_len[s] for s in clipped_only_spans)
    strip_saved_bytes = sum(span_len[s] for s in stripped_only_spans)

    by_zoom_kept_bytes: dict[int, int] = defaultdict(int)
    for s in kept_spans:
        by_zoom_kept_bytes[kept_span_zoom[s]] += span_len[s]

    by_zoom_clipped_bytes: dict[int, int] = defaultdict(int)
    for s in clipped_only_spans:
        by_zoom_clipped_bytes[clipped_span_zoom[s]] += span_len[s]

    zim_overhead_bytes = max(0, int(zim_size_bytes) - raw_input_bytes)
    est_post_bytes = raw_kept_bytes + zim_overhead_bytes

    return {
        "input_tiles": input_tiles,
        "kept_tiles": kept_tiles,
        "clipped_tiles": clipped_tiles,
        "stripped_coarse_tiles": stripped_coarse_tiles,
        "raw_input_bytes": raw_input_bytes,
        "raw_kept_bytes": raw_kept_bytes,
        "clip_saved_bytes": clip_saved_bytes,
        "strip_saved_bytes": strip_saved_bytes,
        "est_post_bytes": est_post_bytes,
        "zim_overhead_bytes": zim_overhead_bytes,
        "by_zoom_kept_bytes": {str(z): int(b) for z, b in sorted(by_zoom_kept_bytes.items())},
        "by_zoom_clipped_bytes": {str(z): int(b) for z, b in sorted(by_zoom_clipped_bytes.items())},
    }
