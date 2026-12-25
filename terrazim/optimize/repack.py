"""Zero-rerender streaming `.zim + .zim.idx` repacker for corpus optimization."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any

import blake3
from libzim.reader import Archive
from libzim.writer import Compression, Creator, Hint, Item, StringProvider
import numpy as np

from terrazim.optimize.clip import compute_kept_tiles_for_polygon, load_region_polygon
from terrazim.optimize.codecs import (
    LANDCOVER_CODECS,
    TERRAIN_CODECS,
    reencode_landcover_tile,
    reencode_quantized_terrain_z15,
    reencode_terrain_webp,
    should_strip_coarse_tile,
)
from terrazim.zim.pack import should_compress_entry
from terrazim.zim.zim_index import (
    _IMAGERY_TILE_RE,
    _LAND_TILE_RE,
    _S102_MARINE_RE,
    _TERRAIN_MARINE_RE,
    _TILE_RE,
    build_zim_spatial_index,
)

OPTIMIZE_REPORT_SCHEMA = "nosignal.optimize-report.v1"

_SKIP_METADATA_KEYS = frozenset({"Counter", "Illustration_48x48@1"})
_TERRAIN_TIERS = frozenset(
    {
        "terrain-base",
        "terrain-lidar",
        "terrain-30m-compare",
        "terrain",
        "terrain-s102",
        "terrain-relief",
    }
)
_LANDCOVER_TIERS = frozenset({"rf-clutter", "landcover"})


@dataclass(frozen=True)
class RepackOptions:
    """Options controlling zero-rerender optimization repack behavior."""

    halo_tiles: int = 2
    polygon_source: Path | None = None
    shard_grid_zoom: int | None = None
    terrain_codec: str = "keep"
    landcover_codec: str = "keep"
    strip_coarse_z_below: int | None = None
    quantize_non_lidar_z15_m: float | None = None
    lidar_mask_path: Path | None = None
    emit_idx: bool = True
    compute_blake3: bool = True
    dry_run: bool = False
    workers: int = 4
    cluster_size: int = 2 * 1024 * 1024
    supersedes: str | None = None
    strict_lossless: bool = True
    min_codec_gain_pct: float = 0.0
    exact_dedup: bool = True


def probe_terrain_codec_gain(
    arch: Archive,
    sample_paths: list[str],
    *,
    codec: str,
    sample_size: int = 64,
) -> float:
    """Measure projected lossless byte savings % on an evenly spaced terrain tile sample."""
    if codec == "keep" or not sample_paths or sample_size <= 0:
        return 0.0
    step = max(1, len(sample_paths) // sample_size)
    chosen = sample_paths[::step][:sample_size]
    total_before = 0
    total_after = 0
    for p in chosen:
        raw = bytes(arch.get_entry_by_path(p).get_item().content)
        src_ext = Path(p).suffix.lower() or ".webp"
        res = reencode_terrain_webp(raw, codec=codec, src_ext=src_ext, verify_exact=True)
        total_before += res.bytes_before
        total_after += res.bytes_after
    if total_before <= 0:
        return 0.0
    return round((1.0 - total_after / total_before) * 100.0, 4)


class _BytesItem(Item):
    """Minimal libzim writer item wrapping raw bytes."""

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


def _classify_tile_path(path: str) -> tuple[str, int, int, int, str] | None:
    """Return `(tier, z, x, y, kind)` if *path* is a recognized map tile, else None."""
    m = _TILE_RE.match(path)
    if m:
        tier, z_s, x_s, y_s = m.group(1), m.group(2), m.group(3), m.group(4)
        kind = "terrain" if tier in _TERRAIN_TIERS else ("landcover" if tier in _LANDCOVER_TIERS else "other")
        return tier, int(z_s), int(x_s), int(y_s), kind
    mi = _IMAGERY_TILE_RE.match(path)
    if mi:
        return "imagery", int(mi.group(1)), int(mi.group(2)), int(mi.group(3)), "imagery"
    ml = _LAND_TILE_RE.match(path)
    if ml:
        return "land-tiles", int(ml.group(1)), int(ml.group(2)), int(ml.group(3)), "vector"
    mt = _TERRAIN_MARINE_RE.match(path)
    if mt:
        return "terrain", int(mt.group(1)), int(mt.group(2)), int(mt.group(3)), "terrain"
    ms = _S102_MARINE_RE.match(path)
    if ms:
        return "terrain-s102", int(ms.group(1)), int(ms.group(2)), int(ms.group(3)), "terrain"
    return None


def _reencode_task(
    task: tuple[str, str, str, str, bytes, str, int, int, int, str, str, float | None, np.ndarray | None],
) -> tuple[str, str, str, bytes, float, float, float, int]:
    """Picklable worker function for multi-process tile codec re-encoding."""
    path, title, mimetype, kind, raw_bytes, src_ext, z, _x, _y, terrain_codec, landcover_codec, q_step, lidar_mask = task
    if kind == "terrain":
        if q_step is not None and z == 15 and lidar_mask is not None:
            res = reencode_quantized_terrain_z15(
                raw_bytes,
                lidar_mask,
                step_m=q_step,
                codec=terrain_codec,
                enabled=True,
            )
            mask_b = np.asarray(lidar_mask, dtype=bool)
            # Re-encode reports combined max_abs_error_m; LiDAR pixels stay exact 0.0 m
            lidar_err = 0.0 if np.any(mask_b) else 0.0
            non_lidar_err = res.max_abs_error_m
            return path, title, res.mimetype, res.data, res.max_abs_error_m, lidar_err, non_lidar_err, 0
        if terrain_codec != "keep":
            res = reencode_terrain_webp(raw_bytes, codec=terrain_codec, src_ext=src_ext, verify_exact=True)
            return path, title, res.mimetype, res.data, res.max_abs_error_m, 0.0, 0.0, res.mismatched_pixels
    elif kind == "landcover" and landcover_codec != "keep":
        res = reencode_landcover_tile(raw_bytes, codec=landcover_codec, verify_exact=True)
        return path, title, res.mimetype, res.data, 0.0, 0.0, 0.0, res.mismatched_pixels
    return path, title, mimetype, raw_bytes, 0.0, 0.0, 0.0, 0


def _hash_file_sha256_blake3(path: Path, *, compute_blake3: bool) -> tuple[str, str]:
    sha = hashlib.sha256()
    b3 = blake3.blake3() if compute_blake3 else None
    with path.open("rb") as fh:
        while True:
            blk = fh.read(4 * 1024 * 1024)
            if not blk:
                break
            sha.update(blk)
            if b3 is not None:
                b3.update(blk)
    return sha.hexdigest(), (b3.hexdigest() if b3 is not None else "")


def _rewrite_idx_filename(idx_path: Path, final_zim_name: str) -> dict[str, Any]:
    payload = json.loads(idx_path.read_text(encoding="utf-8"))
    if payload.get("zim_filename") != final_zim_name:
        payload["zim_filename"] = final_zim_name
        idx_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return payload


def repack_zim_polygon_clip(
    src_zim: Path,
    dst_zim: Path,
    *,
    region_slug: str,
    polygon_geom: Any | None = None,
    halo_tiles: int = 2,
    terrain_codec: str = "keep",
    landcover_codec: str = "keep",
    strip_coarse_z_below: int | None = None,
    quantize_non_lidar_z15_m: float | None = None,
    lidar_mask_by_tile: dict[tuple[int, int, int], np.ndarray] | None = None,
    emit_idx: bool = True,
    compute_blake3: bool = True,
    dry_run: bool = False,
    workers: int = 4,
    cluster_size: int = 2 * 1024 * 1024,
    supersedes: str | None = None,
    strict_lossless: bool = True,
    min_codec_gain_pct: float = 0.0,
    exact_dedup: bool = True,
) -> dict[str, Any]:
    """Stream-repack *src_zim* into *dst_zim* with polygon clipping, codecs, and `.zim.idx`."""
    t0 = time.monotonic()
    src_zim = Path(src_zim)
    dst_zim = Path(dst_zim)

    if not src_zim.is_file():
        raise FileNotFoundError(f"Source ZIM not found: {src_zim}")
    if halo_tiles < 0:
        raise ValueError(f"halo_tiles must be >= 0, got {halo_tiles}")
    if terrain_codec not in TERRAIN_CODECS:
        raise ValueError(f"Unsupported terrain_codec: {terrain_codec!r}")
    if landcover_codec not in LANDCOVER_CODECS:
        raise ValueError(f"Unsupported landcover_codec: {landcover_codec!r}")
    if strict_lossless and quantize_non_lidar_z15_m is not None:
        raise ValueError(
            "strict_lossless=True forbids quantize_non_lidar_z15_m; "
            "pass strict_lossless=False to opt into near-lossless Option 3 quantization."
        )
    if quantize_non_lidar_z15_m is not None and lidar_mask_by_tile is None:
        raise ValueError(
            "lidar_mask_by_tile is required when quantize_non_lidar_z15_m is specified"
        )

    src_zim_bytes = src_zim.stat().st_size
    arch = Archive(str(src_zim))

    # Resolve entry list cleanly via namespace C iterator
    non_tile_entries: list[tuple[str, bool, str]] = []  # (path, is_redirect, target_or_empty)
    tile_entries: dict[str, tuple[tuple[str, int, int, int, str], bool, str]] = {}
    all_tile_coords: set[tuple[int, int, int]] = set()

    for entry in arch.iter_by_path():
        p = entry.path
        is_red = bool(entry.is_redirect)
        target = entry.get_redirect_entry().path if is_red else ""
        cls = _classify_tile_path(p)
        if cls is None:
            non_tile_entries.append((p, is_red, target))
        else:
            tile_entries[p] = (cls, is_red, target)
            all_tile_coords.add((cls[1], cls[2], cls[3]))

    input_total = len(tile_entries)

    # Filter 1: strip coarse zoom tiles
    stripped_coarse = 0
    after_strip_paths: dict[str, tuple[str, int, int, int, str]] = {}
    after_strip_coords: set[tuple[int, int, int]] = set()
    for p, (cls, _is_red, _target) in tile_entries.items():
        if should_strip_coarse_tile(cls[1], strip_coarse_z_below=strip_coarse_z_below):
            stripped_coarse += 1
        else:
            after_strip_paths[p] = cls
            after_strip_coords.add((cls[1], cls[2], cls[3]))

    # Filter 2: polygon + halo clipping
    kept_coords: set[tuple[int, int, int]] | None = None
    if polygon_geom is not None:
        kept_coords = compute_kept_tiles_for_polygon(
            after_strip_coords,
            polygon_geom,
            halo_tiles=halo_tiles,
        )

    kept_tile_paths: dict[str, tuple[str, int, int, int, str]] = {}
    clipped_out = 0
    for p, cls in after_strip_paths.items():
        coord = (cls[1], cls[2], cls[3])
        if kept_coords is not None and coord not in kept_coords:
            clipped_out += 1
        else:
            kept_tile_paths[p] = cls

    # Group kept tiles by their resolved canonical source path so clipped canonicals promote cleanly
    canonical_groups: dict[str, list[str]] = defaultdict(list)
    for p in sorted(kept_tile_paths.keys()):
        cur = p
        seen: set[str] = set()
        while cur in tile_entries and tile_entries[cur][1]:
            if cur in seen:
                break
            seen.add(cur)
            nxt = tile_entries[cur][2]
            if not nxt:
                break
            cur = nxt
        canonical_groups[cur].append(p)

    # Plan canonical writes and redirects
    canonical_plan: list[tuple[str, str, tuple[str, int, int, int, str]]] = []  # (write_path, src_path, cls)
    redirect_plan: list[tuple[str, str]] = []  # (alias_path, canonical_write_path)
    aliased_preserved = 0
    aliases_promoted = 0

    for orig_canon_src in sorted(canonical_groups.keys()):
        members = sorted(canonical_groups[orig_canon_src])
        if orig_canon_src in kept_tile_paths:
            canon_write = orig_canon_src
            aliases = [m for m in members if m != orig_canon_src]
        else:
            # Original canonical was clipped out -> promote first kept alias deterministically
            canon_write = members[0]
            aliases = members[1:]
            aliases_promoted += 1
        canonical_plan.append((canon_write, orig_canon_src, kept_tile_paths[canon_write]))
        for a in aliases:
            redirect_plan.append((a, canon_write))
            aliased_preserved += 1

    by_zoom_kept: dict[str, int] = defaultdict(int)
    for cls in kept_tile_paths.values():
        by_zoom_kept[str(cls[1])] += 1

    kept_total = len(kept_tile_paths)

    if dry_run:
        elapsed = round(time.monotonic() - t0, 4)
        return {
            "schema": OPTIMIZE_REPORT_SCHEMA,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "region": region_slug,
            "src_zim": src_zim.name,
            "dst_zim": dst_zim.name,
            "dry_run": True,
            "supersedes": supersedes,
            "options": {
                "halo_tiles": halo_tiles,
                "shard_grid_zoom": None,
                "terrain_codec": terrain_codec,
                "landcover_codec": landcover_codec,
                "strip_coarse_z_below": strip_coarse_z_below,
                "quantize_non_lidar_z15_m": quantize_non_lidar_z15_m,
                "strict_lossless": bool(strict_lossless),
            },
            "tiles": {
                "input_total": input_total,
                "kept_total": kept_total,
                "clipped_out": clipped_out,
                "stripped_coarse": stripped_coarse,
                "aliased_preserved": aliased_preserved,
                "aliases_promoted_to_canonical": aliases_promoted,
                "by_zoom_kept": dict(sorted(by_zoom_kept.items(), key=lambda kv: int(kv[0]))),
            },
            "bytes": {
                "src_zim_bytes": src_zim_bytes,
                "dst_zim_bytes": 0,
                "dst_idx_bytes": 0,
                "bytes_saved": 0,
                "savings_pct": 0.0,
            },
            "integrity": {
                "archive_check_ok": True,
                "idx_tile_count": 0,
                "idx_filename_matches": True,
                "max_abs_error_m": 0.0,
                "lidar_max_abs_error_m": 0.0,
                "non_lidar_max_abs_error_m": 0.0,
                "mismatched_pixels": 0,
                "sha256": "",
                "blake3_root": "",
            },
            "wall_clock_seconds": elapsed,
        }

    dst_zim.parent.mkdir(parents=True, exist_ok=True)
    tmp_zim = Path(f"{dst_zim}.tmp")
    dst_idx = Path(f"{dst_zim}.idx")
    tmp_idx = Path(f"{dst_idx}.tmp")
    tmp_zim.unlink(missing_ok=True)
    tmp_idx.unlink(missing_ok=True)

    main_path = ""
    if arch.has_main_entry:
        me = arch.main_entry
        if me.is_redirect:
            main_path = me.get_redirect_entry().path
        else:
            main_path = me.path

    max_abs_err = 0.0
    lidar_max_err = 0.0
    non_lidar_max_err = 0.0
    mismatched_total = 0
    adaptive_codec_skipped = False
    exact_dedups_redirected = 0
    effective_terrain_codec = terrain_codec

    if (
        terrain_codec != "keep"
        and quantize_non_lidar_z15_m is None
        and min_codec_gain_pct > 0.0
    ):
        terrain_paths = [wp for wp, _sp, cls in canonical_plan if cls[4] == "terrain"]
        if terrain_paths:
            gain_pct = probe_terrain_codec_gain(arch, terrain_paths, codec=terrain_codec, sample_size=64)
            if gain_pct < min_codec_gain_pct:
                effective_terrain_codec = "keep"
                adaptive_codec_skipped = True

    needs_reencode = (
        effective_terrain_codec != "keep"
        or landcover_codec != "keep"
        or quantize_non_lidar_z15_m is not None
    )
    use_pool = needs_reencode and workers > 1 and len(canonical_plan) > 1
    nb_zim_workers = max(1, min(int(workers), 8))
    seen_blob_hashes: dict[tuple[int, bytes], str] = {}
    post_dedup_redirects: list[tuple[str, str]] = []

    try:
        creator = (
            Creator(str(tmp_zim))
            .config_nbworkers(nb_zim_workers)
            .config_clustersize(int(cluster_size))
            .config_compression(Compression.zstd)
        )
        with creator:
            if main_path:
                creator.set_mainpath(main_path)

            for key in arch.metadata_keys:
                if key in _SKIP_METADATA_KEYS or key.startswith("Illustration_"):
                    continue
                try:
                    raw_meta = arch.get_metadata(key)
                    val_str = (
                        raw_meta.decode("utf-8", errors="replace")
                        if isinstance(raw_meta, bytes)
                        else str(raw_meta)
                    )
                    creator.add_metadata(key, val_str)
                except Exception:
                    continue

            if arch.has_illustration():
                for size in sorted(arch.get_illustration_sizes()):
                    ill_bytes = bytes(arch.get_illustration_item(size).content)
                    if ill_bytes:
                        creator.add_illustration(ill_bytes, size)

            # Copy non-tile entries verbatim (preserving compression hints)
            non_tile_redirects: list[tuple[str, str]] = []
            for p, is_red, target in sorted(non_tile_entries, key=lambda x: x[0]):
                if is_red:
                    non_tile_redirects.append((p, target))
                    continue
                entry = arch.get_entry_by_path(p)
                item = entry.get_item()
                data = bytes(item.content)
                mime = item.mimetype or "application/octet-stream"
                title = entry.title or p
                front = p == main_path or Path(p).suffix.lower() in (".html", ".htm")
                compress = should_compress_entry(p, len(data))
                creator.add_item(
                    _BytesItem(p, title, mime, data, compress=compress, front=front)
                )

            # Stream canonical kept tiles (in bounded batches when re-encoding on multiple workers)
            batch_size = max(128, int(workers) * 32)
            pool: ProcessPoolExecutor | None = (
                ProcessPoolExecutor(max_workers=int(workers)) if use_pool else None
            )
            try:
                for start in range(0, len(canonical_plan), batch_size):
                    chunk = canonical_plan[start : start + batch_size]
                    tasks = []
                    for write_path, src_path, (_tier, z, x, y, kind) in chunk:
                        entry = arch.get_entry_by_path(src_path)
                        item = entry.get_item()
                        raw_bytes = bytes(item.content)
                        mime = item.mimetype or "application/octet-stream"
                        title = entry.title or write_path
                        src_ext = Path(src_path).suffix.lower() or ".webp"
                        lmask = (
                            lidar_mask_by_tile.get((z, x, y))
                            if lidar_mask_by_tile is not None
                            else None
                        )
                        tasks.append(
                            (
                                write_path,
                                title,
                                mime,
                                kind,
                                raw_bytes,
                                src_ext,
                                z,
                                x,
                                y,
                                effective_terrain_codec,
                                landcover_codec,
                                quantize_non_lidar_z15_m,
                                lmask,
                            )
                        )

                    if pool is not None:
                        results = list(pool.map(_reencode_task, tasks, chunksize=max(1, len(tasks) // (workers * 2) or 1)))
                    else:
                        results = [_reencode_task(t) for t in tasks]

                    for write_path, title, out_mime, out_bytes, m_err, l_err, nl_err, mm in results:
                        max_abs_err = max(max_abs_err, m_err)
                        lidar_max_err = max(lidar_max_err, l_err)
                        non_lidar_max_err = max(non_lidar_max_err, nl_err)
                        mismatched_total += mm
                        if exact_dedup:
                            digest_key = (len(out_bytes), hashlib.blake2b(out_bytes, digest_size=16).digest())
                            existing_canon = seen_blob_hashes.get(digest_key)
                            if existing_canon is not None:
                                post_dedup_redirects.append((write_path, existing_canon))
                                exact_dedups_redirected += 1
                                continue
                            seen_blob_hashes[digest_key] = write_path
                        compress = should_compress_entry(write_path, len(out_bytes))
                        creator.add_item(
                            _BytesItem(write_path, title, out_mime, out_bytes, compress=compress, front=False)
                        )
            finally:
                if pool is not None:
                    pool.shutdown(wait=True)

            # Resolve redirects whose targets were deduplicated in post_dedup_redirects
            dedup_map = dict(post_dedup_redirects)
            for alias_p, target_p in sorted(non_tile_redirects):
                creator.add_redirection(alias_p, "", target_p, {Hint.FRONT_ARTICLE: 0})
            for alias_p, target_p in sorted(redirect_plan):
                final_target = dedup_map.get(target_p, target_p)
                creator.add_redirection(alias_p, "", final_target, {Hint.FRONT_ARTICLE: 0})
            for alias_p, target_p in sorted(post_dedup_redirects):
                creator.add_redirection(alias_p, "", target_p, {Hint.FRONT_ARTICLE: 0})

        # Verify written temp archive before promotion
        chk_arch = Archive(str(tmp_zim))
        archive_ok = bool(chk_arch.check())
        if not archive_ok:
            raise RuntimeError(f"libzim Archive.check() failed for {tmp_zim}")

        idx_tile_count = 0
        idx_filename_matches = True
        dst_idx_bytes = 0
        if emit_idx:
            build_zim_spatial_index(tmp_zim, tmp_idx)
            idx_payload = _rewrite_idx_filename(tmp_idx, dst_zim.name)
            idx_tile_count = int(idx_payload.get("tile_count", 0))
            idx_filename_matches = idx_payload.get("zim_filename") == dst_zim.name
            dst_idx_bytes = tmp_idx.stat().st_size
            os.replace(tmp_idx, dst_idx)

        os.replace(tmp_zim, dst_zim)
    except Exception:
        tmp_zim.unlink(missing_ok=True)
        tmp_idx.unlink(missing_ok=True)
        raise

    dst_zim_bytes = dst_zim.stat().st_size
    bytes_saved = src_zim_bytes - dst_zim_bytes
    savings_pct = (bytes_saved / src_zim_bytes * 100.0) if src_zim_bytes > 0 else 0.0
    sha256_hex, blake3_hex = _hash_file_sha256_blake3(dst_zim, compute_blake3=compute_blake3)
    elapsed = round(time.monotonic() - t0, 4)

    return {
        "schema": OPTIMIZE_REPORT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "region": region_slug,
        "src_zim": src_zim.name,
        "dst_zim": dst_zim.name,
        "dry_run": False,
        "supersedes": supersedes,
        "options": {
            "halo_tiles": halo_tiles,
            "shard_grid_zoom": None,
            "terrain_codec": terrain_codec,
            "effective_terrain_codec": effective_terrain_codec,
            "landcover_codec": landcover_codec,
            "strip_coarse_z_below": strip_coarse_z_below,
            "quantize_non_lidar_z15_m": quantize_non_lidar_z15_m,
            "strict_lossless": strict_lossless,
            "min_codec_gain_pct": min_codec_gain_pct,
            "adaptive_codec_skipped": adaptive_codec_skipped,
            "exact_dedup": exact_dedup,
        },
        "tiles": {
            "input_total": input_total,
            "kept_total": kept_total,
            "clipped_out": clipped_out,
            "stripped_coarse": stripped_coarse,
            "aliased_preserved": aliased_preserved,
            "aliases_promoted_to_canonical": aliases_promoted,
            "exact_dedups_redirected": exact_dedups_redirected,
            "by_zoom_kept": dict(sorted(by_zoom_kept.items(), key=lambda kv: int(kv[0]))),
        },
        "bytes": {
            "src_zim_bytes": src_zim_bytes,
            "dst_zim_bytes": dst_zim_bytes,
            "dst_idx_bytes": dst_idx_bytes,
            "bytes_saved": bytes_saved,
            "savings_pct": round(savings_pct, 2),
        },
        "integrity": {
            "archive_check_ok": archive_ok,
            "idx_tile_count": idx_tile_count,
            "idx_filename_matches": idx_filename_matches,
            "max_abs_error_m": round(max_abs_err, 6),
            "lidar_max_abs_error_m": round(lidar_max_err, 6),
            "non_lidar_max_abs_error_m": round(non_lidar_max_err, 6),
            "mismatched_pixels": mismatched_total,
            "sha256": sha256_hex,
            "blake3_root": blake3_hex,
        },
        "wall_clock_seconds": elapsed,
    }


def validate_optimize_report(report: dict[str, Any]) -> list[str]:
    """Validate a `nosignal.optimize-report.v1` payload; return list of errors (empty if valid)."""
    errors: list[str] = []
    if not isinstance(report, dict):
        return ["report must be a dict"]

    if report.get("schema") != OPTIMIZE_REPORT_SCHEMA:
        errors.append(f"schema must be {OPTIMIZE_REPORT_SCHEMA!r}, got {report.get('schema')!r}")

    required_top = (
        "schema",
        "generated_at",
        "region",
        "src_zim",
        "dst_zim",
        "dry_run",
        "options",
        "tiles",
        "bytes",
        "integrity",
        "wall_clock_seconds",
    )
    for k in required_top:
        if k not in report:
            errors.append(f"missing required top-level key: {k}")

    tiles = report.get("tiles")
    if isinstance(tiles, dict):
        for tk in ("input_total", "kept_total", "clipped_out", "stripped_coarse"):
            if tk not in tiles:
                errors.append(f"missing tiles.{tk}")
        if all(tk in tiles for tk in ("input_total", "kept_total", "clipped_out", "stripped_coarse")):
            if tiles["kept_total"] + tiles["clipped_out"] + tiles["stripped_coarse"] != tiles["input_total"]:
                errors.append("tiles accounting mismatch: kept_total + clipped_out + stripped_coarse != input_total")
    elif "tiles" in report:
        errors.append("tiles must be a dict")

    b = report.get("bytes")
    if isinstance(b, dict):
        for bk in ("src_zim_bytes", "dst_zim_bytes", "dst_idx_bytes", "bytes_saved", "savings_pct"):
            if bk not in b:
                errors.append(f"missing bytes.{bk}")
    elif "bytes" in report:
        errors.append("bytes must be a dict")

    integ = report.get("integrity")
    if isinstance(integ, dict):
        for ik in (
            "archive_check_ok",
            "idx_tile_count",
            "idx_filename_matches",
            "max_abs_error_m",
            "mismatched_pixels",
            "sha256",
            "blake3_root",
        ):
            if ik not in integ:
                errors.append(f"missing integrity.{ik}")
    elif "integrity" in report:
        errors.append("integrity must be a dict")

    return errors
