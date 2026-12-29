"""Packer for optional sibling Satellite / Aerial Imagery .zim archives (EOX S2 + USGS NAIP)."""

from __future__ import annotations

import html
import json
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from libzim.writer import Compression, Creator, Hint, Item, StringProvider

from terrazim.config import DIST_DIR
from terrazim.fetch.imagery import (
    COMBINED_ATTRIBUTION,
    EOX_ATTRIBUTION,
    NAIP_COG_ATTRIBUTION,
    USGS_ATTRIBUTION,
    build_nested_uhd_bboxes,
    fetch_imagery_tiles,
    fetch_naip_cog_tiles,
    fetch_naip_cog_uhd_tiles,
    fetch_naip_cog_worklist,
)
from terrazim.fetch.tile_worklist import (
    TileWorklist,
    build_fl_keys_miami_pilot_worklists,
    build_imagery_worklists_from_masks,
    morton_encode,
)
from terrazim.regions import RegionSpec, get_region
from terrazim.zim.pack import MAX_DESC_LEN, MAX_TITLE_LEN, generate_illustration_48x48
from terrazim.zim.viewer_pack import build_data_only_stub_html
from terrazim.zim.zim_index import (
    MAX_IDX_BYTES,
    build_zim_spatial_index,
    validate_imagery_license_purity,
    verify_zero_tile_overlap,
    verify_zim_qa,
)

MAX_SHARD_BYTES = int(3.5 * 1024 * 1024 * 1024)  # 3.5 GiB FAT32-safe ceiling
PRIORITY_RANK_BY_LAYER_TYPE: dict[str, int] = {
    "imagery-coastal-uhd": 31,
    "imagery-land-uhd": 30,
    "imagery-regional": 28,
}


def _morton_sort_tile_paths(tiles_dir: Path) -> list[tuple[tuple[int, int, int], Path]]:
    items: list[tuple[tuple[int, int, int], Path]] = []
    for p in list(tiles_dir.rglob("*.webp")) + list(tiles_dir.rglob("*.avif")):
        if not p.is_file():
            continue
        rel = p.relative_to(tiles_dir).parts
        if len(rel) >= 3:
            try:
                z = int(rel[0])
                x = int(rel[1])
                y = int(Path(rel[2]).stem)
                items.append(((z, x, y), p))
                continue
            except ValueError:
                pass
        items.append(((0, 0, 0), p))
    items.sort(key=lambda pair: (pair[0][0], morton_encode(pair[0][1], pair[0][2]), pair[0][1], pair[0][2], str(pair[1])))
    return items


class _ImageryBytesItem(Item):
    def __init__(
        self,
        zim_path: str,
        mimetype: str,
        title: str,
        data: bytes,
        *,
        front_article: bool = False,
        compress: bool = True,
    ) -> None:
        super().__init__()
        self._path = zim_path.lstrip("/")
        self._mimetype = mimetype
        self._title = title
        self._data = data
        self._hints = {
            Hint.FRONT_ARTICLE: 1 if front_article else 0,
            Hint.COMPRESS: 1 if compress else 0,
        }

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return self._hints


def _scan_existing_tiles(
    tiles_dir: Path,
    *,
    split_zoom: int,
    webp_quality: int,
    tile_format: str = "webp",
) -> dict[str, Any]:
    eox_tiles = 0
    usgs_tiles = 0
    total_bytes = 0
    by_zoom: dict[str, dict[str, int]] = {}
    fmt = str(tile_format or "webp").strip().lower()
    for p in sorted(list(tiles_dir.rglob("*.webp")) + list(tiles_dir.rglob("*.avif"))):
        if not p.is_file():
            continue
        rel = p.relative_to(tiles_dir).parts
        try:
            z = int(rel[0])
        except (IndexError, ValueError):
            z = 0
        sz = p.stat().st_size
        total_bytes += sz
        if z <= split_zoom:
            eox_tiles += 1
        else:
            usgs_tiles += 1
        entry = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
        entry["tile_count"] += 1
        entry["total_bytes"] += sz
    return {
        "eox_tiles": eox_tiles,
        "usgs_tiles": usgs_tiles,
        "total_tiles": eox_tiles + usgs_tiles,
        "failed_tiles": 0,
        "total_bytes": total_bytes,
        "webp_quality": int(webp_quality),
        "tile_format": fmt,
        "gated_tiles": 0,
        "rate_limit_hits": 0,
        "attribution": COMBINED_ATTRIBUTION,
        "by_zoom": dict(sorted(by_zoom.items(), key=lambda kv: int(kv[0]))),
    }


def _render_imagery_index_html(region: RegionSpec, stats: dict[str, Any], min_zoom: int, max_zoom: int, split_zoom: int) -> str:
    safe_title = html.escape(region.title)
    target_terrain_href = f"../terrazim_{region.slug.replace('-', '_')}/index.html"
    mb = stats["total_bytes"] / (1024 * 1024)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{safe_title} · Satellite &amp; Aerial Imagery</title>
  <style>
    body {{ margin:0; font-family: system-ui, -apple-system, sans-serif; background:#0b1015; color:#e6edf3; padding:2rem; }}
    .card {{ max-width:740px; margin:0 auto; background:#141b23; border:1px solid #263341; border-radius:10px; padding:1.5rem 1.75rem; }}
    h1 {{ margin:0 0 0.5rem; font-size:1.35rem; }}
    p {{ color:#9eb0c2; line-height:1.55; }}
    .stats {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:0.75rem; margin:1.2rem 0; }}
    .stat {{ background:#0e141a; border:1px solid #22303d; border-radius:8px; padding:0.75rem; }}
    .stat strong {{ display:block; font-size:1.2rem; color:#2fd180; }}
    .btn {{ display:inline-block; background:#2fd180; color:#07130d; text-decoration:none; font-weight:700; padding:0.65rem 1rem; border-radius:6px; margin-top:0.4rem; }}
    .attr {{ margin-top:1.25rem; padding:0.85rem 1rem; border-radius:8px; background:#0e141a; border:1px solid #22303d; font-size:0.85rem; color:#c8d5e2; }}
  </style>
</head>
<body>
  <main class="card">
    <h1>{safe_title} — Satellite &amp; Aerial Imagery ZIM</h1>
    <p>Optional sibling WebP imagery archive for TerraZIM stacking EOX Sentinel-2 Cloudless (z{min_zoom}–z{split_zoom}, 10m global) and USGS National Map Orthoimagery / NAIP (z{split_zoom + 1}–z{max_zoom}, 0.6–1.0m, WebP q={stats['webp_quality']}). When mounted alongside TerraZIM in Kiwix, it automatically drapes over the 3D 1m LiDAR terrain mesh with blend control.</p>
    <div class="stats">
      <div class="stat"><span>EOX S2 (z{min_zoom}–z{split_zoom})</span><strong>{stats['eox_tiles']:,} tiles</strong></div>
      <div class="stat"><span>USGS NAIP (z{split_zoom + 1}–z{max_zoom})</span><strong>{stats['usgs_tiles']:,} tiles</strong></div>
      <div class="stat"><span>Packed Tile Data</span><strong>{mb:.2f} MiB</strong></div>
    </div>
    <a class="btn" href="{target_terrain_href}">Open Paired 3D LiDAR + Satellite Viewer</a>
    <div class="attr">
      <strong>Imagery Attribution</strong><br />
      &bull; {html.escape(EOX_ATTRIBUTION)}<br />
      &bull; {html.escape(USGS_ATTRIBUTION)}
    </div>
  </main>
</body>
</html>
"""


def build_imagery_zim(
    region_or_slug: RegionSpec | str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
    dist_dir: Path | None = None,
    zim_path: Path | None = None,
    tiles_dir: Path | None = None,
    min_zoom: int = 0,
    max_zoom: int = 15,
    split_zoom: int = 12,
    webp_quality: int = 75,
    workers: int = 16,
    taper_quality: bool = False,
    entropy_gate_min_zoom: int | None = None,
    entropy_gate_std: float = 4.5,
    tile_format: str = "webp",
    max_rps: float = 0.0,
    source_mode: str = "auto",
    skip_existing: bool = True,
    emit_idx: bool = True,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
    include_uhd: bool = False,
    data_only: bool = False,
    config_schema: str = "v1",
    layer_type: str | None = None,
    tier: str | None = None,
    dedup_owner: str | None = None,
    priority_rank: int | None = None,
    uhd_coverage_boxes: list[list[float]] | None = None,
    sources_list: list[dict[str, Any]] | None = None,
    max_idx_bytes: int = MAX_IDX_BYTES,
) -> dict[str, Any]:
    """Fetch satellite/aerial tiles (+ optional tapered compression, entropy gate, AVIF, `.zim.idx`)."""
    region = get_region(region_or_slug) if isinstance(region_or_slug, str) else region_or_slug
    target_bbox = tuple(float(v) for v in (bbox if bbox is not None else region.bbox))  # type: ignore[assignment]
    out_dir = Path(dist_dir) if dist_dir is not None else (DIST_DIR / "imagery" / region.slug)
    out_dir.mkdir(parents=True, exist_ok=True)
    staged_tiles = Path(tiles_dir) if tiles_dir is not None else (out_dir / "tiles")
    fmt = str(tile_format or "webp").strip().lower()
    src_mode = str(source_mode or "auto").strip().lower()

    uhd_info: dict[str, Any] | None = None
    eff_max_zoom = int(max_zoom)
    if tiles_dir is not None and staged_tiles.exists():
        stats = _scan_existing_tiles(
            staged_tiles,
            split_zoom=split_zoom,
            webp_quality=webp_quality,
            tile_format=fmt,
        )
    elif src_mode == "naip_cog" or src_mode == "naip-cog":
        base_zooms = [z for z in range(int(min_zoom), min(int(max_zoom), int(split_zoom)) + 1)]
        cog_zooms = [z for z in range(max(int(min_zoom), int(split_zoom) + 1), int(max_zoom) + 1)]
        if base_zooms:
            stats = fetch_imagery_tiles(
                target_bbox,
                staged_tiles,
                min_zoom=min(base_zooms),
                max_zoom=max(base_zooms),
                split_zoom=max(base_zooms),
                webp_quality=webp_quality,
                workers=workers,
                taper_quality=taper_quality,
                entropy_gate_min_zoom=entropy_gate_min_zoom,
                entropy_gate_std=entropy_gate_std,
                tile_format=fmt,
                max_rps=max_rps,
                source_mode="eox",
                skip_existing=skip_existing,
                progress_callback=progress_callback,
            )
        else:
            stats = {
                "eox_tiles": 0,
                "usgs_tiles": 0,
                "total_tiles": 0,
                "failed_tiles": 0,
                "gated_tiles": 0,
                "gated_bytes_saved": 0,
                "skipped_existing": 0,
                "rate_limit_hits": 0,
                "tile_format": fmt,
                "taper_quality": bool(taper_quality),
                "total_bytes": 0,
                "webp_quality": int(webp_quality),
                "attribution": NAIP_COG_ATTRIBUTION,
                "by_zoom": {},
            }
        if cog_zooms:
            cog_res = fetch_naip_cog_tiles(
                target_bbox,
                cog_zooms,
                staged_tiles,
                taper_quality=taper_quality,
                entropy_gate_min_zoom=entropy_gate_min_zoom,
                entropy_gate_std=entropy_gate_std,
                tile_format=fmt,
                webp_quality=webp_quality,
            )
            stats["usgs_tiles"] += int(cog_res["tile_count"])
            stats["total_tiles"] += int(cog_res["tile_count"])
            stats["gated_tiles"] = int(stats.get("gated_tiles", 0)) + int(cog_res.get("gated_tiles", 0))
            stats["total_bytes"] += int(cog_res["total_bytes"])
            stats["by_zoom"].update(cog_res["by_zoom"])
    else:
        stats = fetch_imagery_tiles(
            target_bbox,
            staged_tiles,
            min_zoom=min_zoom,
            max_zoom=max_zoom,
            split_zoom=split_zoom,
            webp_quality=webp_quality,
            workers=workers,
            taper_quality=taper_quality,
            entropy_gate_min_zoom=entropy_gate_min_zoom,
            entropy_gate_std=entropy_gate_std,
            tile_format=fmt,
            max_rps=max_rps,
            source_mode=src_mode,
            skip_existing=skip_existing,
            progress_callback=progress_callback,
        )
        if include_uhd and region.focal_uhd_bbox is not None:
            focal_zoom_bboxes = build_nested_uhd_bboxes(region.focal_uhd_bbox, target_bbox)
            uhd_res = fetch_naip_cog_uhd_tiles(
                focal_zoom_bboxes,
                staged_tiles,
                webp_quality=max(webp_quality, 78),
            )
            if uhd_res["tile_count"] > 0:
                stats["usgs_tiles"] += int(uhd_res["tile_count"])
                stats["total_tiles"] += int(uhd_res["tile_count"])
                stats["total_bytes"] += int(uhd_res["total_bytes"])
                stats["by_zoom"].update(uhd_res["by_zoom"])
                eff_max_zoom = 19
                uhd_info = {
                    "minZoom": 16,
                    "maxZoom": 19,
                    "bounds": list(region.focal_uhd_bbox),
                    "zoomBounds": uhd_res["zoom_bounds"],
                    "tileCount": int(uhd_res["tile_count"]),
                    "bytes": int(uhd_res["total_bytes"]),
                    "source": NAIP_COG_ATTRIBUTION,
                }

    attribution = EOX_ATTRIBUTION if src_mode == "eox" else COMBINED_ATTRIBUTION
    if uhd_info is not None or src_mode in ("naip_cog", "naip-cog"):
        attribution = f"{attribution} · {NAIP_COG_ATTRIBUTION}"

    uses_eox = bool(stats.get("eox_tiles", 0) > 0 or src_mode == "eox")
    schema_ver = str(config_schema or "v1").strip().lower()
    use_v2 = schema_ver in ("v2", "terrazim.imagery-config.v2") or layer_type is not None or tier is not None
    resolved_layer_type = layer_type or ("imagery-regional" if use_v2 else None)
    resolved_priority = (
        int(priority_rank)
        if priority_rank is not None
        else (PRIORITY_RANK_BY_LAYER_TYPE.get(resolved_layer_type, 28) if resolved_layer_type else None)
    )
    resolved_sources_list = sources_list
    if use_v2 and resolved_sources_list is None:
        resolved_sources_list = (
            [{"id": "eox_s2", "name": "EOX Sentinel-2 Cloudless 2023", "license": "CC-BY-NC-SA-4.0"}]
            if uses_eox
            else [{"id": "usgs_naip_cog", "name": "USDA NAIP COG via Planetary Computer", "license": "Public-Domain"}]
        )
    map_config: dict[str, Any] = {
        "schema": "terrazim.imagery-config.v2" if use_v2 else "terrazim.imagery-config.v1",
        "project": "imagery",
        "region": region.slug,
        "title": f"{region.title} · Satellite & Aerial Imagery",
        "bounds": list(target_bbox),
        "minZoom": int(min_zoom),
        "maxZoom": int(eff_max_zoom),
        "splitZoom": int(split_zoom),
        "tileSize": 256,
        "format": fmt,
        "tileFormat": fmt,
        "webpQuality": int(webp_quality),
        "taperQuality": bool(taper_quality),
        "entropyGate": {
            "enabled": entropy_gate_min_zoom is not None,
            "minZoom": entropy_gate_min_zoom,
            "stdThreshold": float(entropy_gate_std),
        },
        "sourceMode": src_mode,
        "gatedTiles": int(stats.get("gated_tiles", 0)),
        "rateLimitHits": int(stats.get("rate_limit_hits", 0)),
        "license": "CC-BY-NC-SA-4.0" if uses_eox else "Public-Domain",
        "commercialUseAllowed": not uses_eox,
        "attribution": attribution,
        "eoxAttribution": EOX_ATTRIBUTION,
        "usgsAttribution": USGS_ATTRIBUTION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts": {
            "eox_tiles": stats["eox_tiles"],
            "usgs_tiles": stats["usgs_tiles"],
            "total_tiles": stats["total_tiles"],
            "failed_tiles": stats["failed_tiles"],
            "gated_tiles": int(stats.get("gated_tiles", 0)),
        },
        "sources": {
            "imagery": f"tiles/{{z}}/{{x}}/{{y}}.{fmt}",
        },
    }
    if use_v2:
        map_config["layerKind"] = "imagery"
        map_config["layerType"] = resolved_layer_type
        map_config["tier"] = tier or resolved_layer_type.replace("imagery-", "")
        map_config["dedupOwner"] = dedup_owner or "coastal"
        map_config["priorityRank"] = resolved_priority
        map_config["uhdCoverageBoxes"] = uhd_coverage_boxes if uhd_coverage_boxes is not None else [list(target_bbox)]
        map_config["sourcesList"] = resolved_sources_list
        validate_imagery_license_purity(map_config, require_commercial_safe=False)
    if uhd_info is not None:
        map_config["uhd"] = uhd_info
    if data_only:
        map_config["dataOnly"] = True
    map_cfg_bytes = json.dumps(map_config, indent=2).encode("utf-8")
    (out_dir / "map-config.json").write_bytes(map_cfg_bytes)

    if data_only:
        html_bytes = build_data_only_stub_html(
            project="imagery",
            title=f"{region.title} · Satellite & Aerial Imagery",
            region=region.slug,
            bounds=list(target_bbox),
            extra_summary=f"{stats['total_tiles']:,} WebP tiles (z{min_zoom}-z{eff_max_zoom})",
        ).encode("utf-8")
    else:
        html_bytes = _render_imagery_index_html(region, stats, min_zoom, max_zoom, split_zoom).encode("utf-8")
    (out_dir / "index.html").write_bytes(html_bytes)

    resolved_zim = Path(zim_path) if zim_path is not None else (DIST_DIR / f"terrazim_imagery_{region.slug}.zim")
    resolved_zim.parent.mkdir(parents=True, exist_ok=True)

    zim_title_prefix = region.title.split("&")[0].split(",")[0].strip()
    zim_title = f"{zim_title_prefix} Satellite"[:MAX_TITLE_LEN]
    zim_desc = (
        f"EOX S2 (CC-BY-NC-SA 4.0) + USGS NAIP imagery ({stats['total_tiles']} WebP q={webp_quality})"
    )[:MAX_DESC_LEN]

    with Creator(str(resolved_zim)).config_indexing(False, "eng") as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"terrazim_imagery_{region.slug.replace('-', '_')}")
        creator.add_metadata("Title", zim_title)
        creator.add_metadata("Description", zim_desc)
        creator.add_metadata("Creator", "TerraZIM")
        creator.add_metadata("Publisher", "TerraZIM")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", "satellite;aerial;imagery;sentinel2;eox;naip;usgs;terrazim")
        creator.add_metadata("Source", attribution)
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        creator.add_item(_ImageryBytesItem("index.html", "text/html", f"{zim_title_prefix} Satellite", html_bytes, front_article=True, compress=True))
        creator.add_item(_ImageryBytesItem("map-config.json", "application/json", "", map_cfg_bytes, compress=True))

        for (_zxy, tile_path) in _morton_sort_tile_paths(staged_tiles):
            rel = f"tiles/{tile_path.relative_to(staged_tiles).as_posix()}"
            mime = "image/avif" if tile_path.suffix.lower() == ".avif" else "image/webp"
            # Lossy WebP/AVIF tiles are stored uncompressed in ZIM for zero-copy mmap/Range reads
            creator.add_item(
                _ImageryBytesItem(
                    rel,
                    mime,
                    "",
                    tile_path.read_bytes(),
                    compress=False,
                )
            )

    idx_info: dict[str, Any] = {}
    if emit_idx:
        idx_path = Path(f"{resolved_zim}.idx")
        idx_payload = build_zim_spatial_index(resolved_zim, output_idx_path=idx_path)
        idx_size = idx_path.stat().st_size
        if idx_size > int(max_idx_bytes):
            raise ValueError(f".zim.idx exceeds cap: {idx_size} bytes > {int(max_idx_bytes)} bytes ({idx_path})")
        idx_info = {
            "idx_path": str(idx_path),
            "idx_bytes": idx_size,
            "idx_tile_count": int(idx_payload.get("tile_count", 0)),
        }

    return {
        "region": region.slug,
        "dist_dir": str(out_dir),
        "zim_path": str(resolved_zim),
        "zim_bytes": resolved_zim.stat().st_size,
        "data_only": bool(data_only),
        **idx_info,
        "stats": stats,
    }


def _shard_tile_items(
    sorted_items: list[tuple[tuple[int, int, int], Path]],
    max_shard_bytes: int,
) -> list[list[tuple[tuple[int, int, int], Path]]]:
    """Split Morton-ordered tiles into FAT32-safe shards <= *max_shard_bytes* (accounting for header overhead)."""
    if not sorted_items:
        return [[]]
    overhead_reserve = min(int(max_shard_bytes * 0.05), 8 * 1024 * 1024)
    budget = max(1, int(max_shard_bytes) - overhead_reserve)
    shards: list[list[tuple[tuple[int, int, int], Path]]] = []
    cur: list[tuple[tuple[int, int, int], Path]] = []
    cur_bytes = 0
    for item in sorted_items:
        sz = item[1].stat().st_size
        if cur and (cur_bytes + sz) > budget:
            shards.append(cur)
            cur = []
            cur_bytes = 0
        cur.append(item)
        cur_bytes += sz
    if cur:
        shards.append(cur)
    return shards


def pack_imagery_worklist_zims(
    worklist: TileWorklist,
    tiles_dir: Path,
    base_zim_path: Path,
    *,
    title: str,
    region_slug: str,
    layer_type: str,
    tier: str | None = None,
    dedup_owner: str = "coastal",
    priority_rank: int | None = None,
    tile_format: str = "webp",
    webp_quality: int = 72,
    taper_quality: bool = True,
    max_shard_bytes: int = MAX_SHARD_BYTES,
    max_idx_bytes: int = MAX_IDX_BYTES,
    shard_naming: str = "part",
    version_tag: str | None = None,
    sources_list: list[dict[str, Any]] | None = None,
    license_id: str = "Public-Domain",
    commercial_use_allowed: bool = True,
    require_commercial_safe: bool = True,
) -> list[dict[str, Any]]:
    """Pack Morton-ordered tiles for a `TileWorklist` into `terrazim.imagery-config.v2` ZIM shard(s).

    Strictly packs tiles with `Compression.none` + `Hint.COMPRESS: 0` (`comp=1`), shards
    at `<= max_shard_bytes` (default `3.5 GiB` FAT32-safe), asserts `.zim.idx <= 64 MiB`,
    and runs fail-closed QA (`Archive.check()`, `range_sliceable`, `compressed_tile_count == 0`,
    and license purity gate).
    """
    fmt = str(tile_format or "webp").strip().lower()
    resolved_tier = tier or worklist.tier or layer_type.replace("imagery-", "")
    resolved_priority = (
        int(priority_rank)
        if priority_rank is not None
        else PRIORITY_RANK_BY_LAYER_TYPE.get(layer_type, 28)
    )
    resolved_sources = sources_list or [
        {
            "id": "usda_naip_cog",
            "name": "USDA NAIP 0.6m COG via Microsoft Planetary Computer",
            "license": "Public-Domain",
            "attribution": NAIP_COG_ATTRIBUTION,
        }
    ]
    attribution = " · ".join(str(s.get("attribution") or s.get("name") or "") for s in resolved_sources if s)
    if not attribution:
        attribution = NAIP_COG_ATTRIBUTION

    # Pre-check license purity BEFORE writing any ZIM bytes
    probe_cfg = {
        "license": license_id,
        "commercialUseAllowed": bool(commercial_use_allowed),
        "attribution": attribution,
        "sourcesList": resolved_sources,
    }
    validate_imagery_license_purity(probe_cfg, require_commercial_safe=require_commercial_safe)

    allowed_keys = worklist.tile_key_set()
    all_sorted = _morton_sort_tile_paths(Path(tiles_dir))
    filtered_items = [pair for pair in all_sorted if pair[0] in allowed_keys] if allowed_keys else all_sorted
    if not filtered_items:
        raise ValueError(f"No staged tiles found in {tiles_dir} matching worklist {worklist.name}")

    shards = _shard_tile_items(filtered_items, max_shard_bytes=max_shard_bytes)
    base_path = Path(base_zim_path)
    base_path.parent.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    for shard_idx, shard_items in enumerate(shards, start=1):
        if len(shards) == 1:
            shard_zim = base_path
        elif shard_naming == "pof":
            # nosignal_imagery_coastal_<slug>_pNNofMM_<YYYY-MM>.zim
            stem = base_path.stem
            if version_tag and stem.endswith(f"_{version_tag}"):
                prefix = stem[: -(len(version_tag) + 1)]
                shard_zim = base_path.with_name(
                    f"{prefix}_p{shard_idx:02d}of{len(shards):02d}_{version_tag}{base_path.suffix}"
                )
            else:
                shard_zim = base_path.with_name(
                    f"{stem}_p{shard_idx:02d}of{len(shards):02d}{base_path.suffix}"
                )
        else:
            shard_zim = base_path.with_name(f"{base_path.stem}_part{shard_idx:02d}{base_path.suffix}")

        by_zoom: dict[str, dict[str, int]] = {}
        shard_bytes = 0
        zooms_present: set[int] = set()
        for (z, _x, _y), p in shard_items:
            sz = p.stat().st_size
            shard_bytes += sz
            zooms_present.add(z)
            ze = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
            ze["tile_count"] += 1
            ze["total_bytes"] += sz

        min_z = min(zooms_present)
        max_z = max(zooms_present)
        map_config: dict[str, Any] = {
            "schema": "terrazim.imagery-config.v2",
            "project": "imagery",
            "region": region_slug,
            "title": title,
            "bounds": list(worklist.bounds),
            "minZoom": int(min_z),
            "maxZoom": int(max_z),
            "splitZoom": int(max_z),
            "tileSize": 256,
            "format": fmt,
            "tileFormat": fmt,
            "webpQuality": int(webp_quality),
            "taperQuality": bool(taper_quality),
            "sourceMode": "naip-cog",
            "layerKind": "imagery",
            "layerType": layer_type,
            "tier": resolved_tier,
            "dedupOwner": dedup_owner,
            "priorityRank": resolved_priority,
            "uhdCoverageBoxes": list(worklist.uhd_boxes or worklist.coverage_boxes),
            "license": license_id,
            "commercialUseAllowed": bool(commercial_use_allowed),
            "attribution": attribution,
            "sourcesList": resolved_sources,
            "shardIndex": shard_idx,
            "shardCount": len(shards),
            "dataOnly": True,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "counts": {
                "eox_tiles": 0,
                "usgs_tiles": len(shard_items),
                "total_tiles": len(shard_items),
                "by_zoom": dict(sorted(by_zoom.items(), key=lambda kv: int(kv[0]))),
            },
            "sources": {
                "imagery": f"tiles/{{z}}/{{x}}/{{y}}.{fmt}",
            },
        }
        validate_imagery_license_purity(map_config, require_commercial_safe=require_commercial_safe)
        cfg_bytes = json.dumps(map_config, indent=2).encode("utf-8")
        html_bytes = build_data_only_stub_html(
            project="imagery",
            title=title,
            region=region_slug,
            bounds=list(worklist.bounds),
            extra_summary=f"{len(shard_items):,} {fmt.upper()} tiles (z{min_z}-z{max_z}, {layer_type})",
        ).encode("utf-8")

        zim_title = title[:MAX_TITLE_LEN]
        zim_desc = (
            f"{layer_type} Public-Domain NAIP imagery ({len(shard_items)} {fmt.upper()} tiles, z{min_z}-z{max_z})"
        )[:MAX_DESC_LEN]

        with Creator(str(shard_zim)).config_indexing(False, "eng").config_compression(Compression.none) as creator:
            creator.set_mainpath("index.html")
            creator.add_metadata("Name", shard_zim.stem)
            creator.add_metadata("Title", zim_title)
            creator.add_metadata("Description", zim_desc)
            creator.add_metadata("Creator", "TerraZIM")
            creator.add_metadata("Publisher", "TerraZIM")
            creator.add_metadata("Language", "eng")
            creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
            creator.add_metadata("Tags", f"satellite;imagery;naip;public-domain;{resolved_tier};terrazim")
            creator.add_metadata("Source", attribution)
            creator.add_illustration(generate_illustration_48x48(), 48, 48)

            creator.add_item(_ImageryBytesItem("index.html", "text/html", zim_title, html_bytes, front_article=True, compress=False))
            creator.add_item(_ImageryBytesItem("map-config.json", "application/json", "", cfg_bytes, compress=False))

            for (_zxy, tile_path) in shard_items:
                rel = f"tiles/{tile_path.relative_to(tiles_dir).as_posix()}"
                mime = "image/avif" if tile_path.suffix.lower() == ".avif" else "image/webp"
                creator.add_item(_ImageryBytesItem(rel, mime, "", tile_path.read_bytes(), compress=False))

        idx_path = Path(f"{shard_zim}.idx")
        build_zim_spatial_index(shard_zim, output_idx_path=idx_path)
        qa = verify_zim_qa(
            shard_zim,
            idx_path,
            max_idx_bytes=max_idx_bytes,
            require_commercial_safe=require_commercial_safe,
        )
        results.append(
            {
                "zim_path": str(shard_zim),
                "zim_bytes": shard_zim.stat().st_size,
                "idx_path": str(idx_path),
                "idx_bytes": idx_path.stat().st_size,
                "tile_count": len(shard_items),
                "packed_tile_bytes": shard_bytes,
                "layer_type": layer_type,
                "tier": resolved_tier,
                "priority_rank": resolved_priority,
                "shard_index": shard_idx,
                "shard_count": len(shards),
                "qa": qa,
            }
        )

    return results


def build_imagery_uhd_pilot(
    *,
    region: str = "fl-keys-miami-pilot",
    tile_format: str = "webp",
    taper_quality: bool = True,
    webp_quality: int = 72,
    work_dir: Path | None = None,
    dist_dir: Path | None = None,
    max_workers: int = 8,
    max_open_cogs: int = 4,
    max_shard_bytes: int = MAX_SHARD_BYTES,
    max_idx_bytes: int = MAX_IDX_BYTES,
    version_tag: str | None = None,
    skip_existing: bool = True,
    coastal_mask_path: Path | None = None,
    land_mask_path: Path | None = None,
    coastal_tiles_dir: Path | None = None,
    land_tiles_dir: Path | None = None,
    fetch_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build disjoint Coastal-UHD and Miami-Dade Land-UHD ImageryZIM pilot packs + QA report."""
    ver = version_tag or datetime.now(timezone.utc).strftime("%Y-%m")
    resolved_dist = Path(dist_dir) if dist_dir is not None else (DIST_DIR / "imagery-uhd-pilot" / region)
    resolved_work = Path(work_dir) if work_dir is not None else (resolved_dist / "work")
    resolved_dist.mkdir(parents=True, exist_ok=True)
    resolved_work.mkdir(parents=True, exist_ok=True)

    if coastal_mask_path is not None and land_mask_path is not None:
        coastal_wl, land_wl = build_imagery_worklists_from_masks(coastal_mask_path, land_mask_path)
    elif region == "fl-keys-miami-pilot":
        coastal_wl, land_wl = build_fl_keys_miami_pilot_worklists()
    else:
        raise ValueError(
            f"Unknown pilot region preset {region!r}; expected 'fl-keys-miami-pilot' "
            "or pass both --coastal-mask and --land-mask."
        )

    coastal_wl.save_json(resolved_work / "coastal_worklist.json")
    land_wl.save_json(resolved_work / "land_worklist.json")

    c_tiles_dir = Path(coastal_tiles_dir) if coastal_tiles_dir is not None else (resolved_work / "tiles_coastal")
    l_tiles_dir = Path(land_tiles_dir) if land_tiles_dir is not None else (resolved_work / "tiles_land")
    active_fetch = fetch_fn or fetch_naip_cog_worklist

    if coastal_tiles_dir is not None and c_tiles_dir.exists():
        c_telemetry: dict[str, Any] = {"stage": "pre_staged", "tiles_dir": str(c_tiles_dir)}
    else:
        c_telemetry = active_fetch(
            coastal_wl,
            c_tiles_dir,
            tile_format=tile_format,
            taper_quality=taper_quality,
            webp_quality=webp_quality,
            coastal_mode=True,
            max_workers=max_workers,
            max_open_cogs=max_open_cogs,
            skip_existing=skip_existing,
            chunk_tarball_dir=resolved_work / "chunks_coastal",
            telemetry_path=resolved_work / "build_result_coastal.json",
        )

    if land_tiles_dir is not None and l_tiles_dir.exists():
        l_telemetry: dict[str, Any] = {"stage": "pre_staged", "tiles_dir": str(l_tiles_dir)}
    else:
        l_telemetry = active_fetch(
            land_wl,
            l_tiles_dir,
            tile_format=tile_format,
            taper_quality=taper_quality,
            webp_quality=webp_quality,
            coastal_mode=False,
            max_workers=max_workers,
            max_open_cogs=max_open_cogs,
            skip_existing=skip_existing,
            chunk_tarball_dir=resolved_work / "chunks_land",
            telemetry_path=resolved_work / "build_result_land.json",
        )

    coastal_base = resolved_dist / f"nosignal_imagery_coastal_fl_keys_miami_pilot_{ver}.zim"
    land_base = resolved_dist / f"nosignal_imagery_uhd_miami_dade_pilot_{ver}.zim"

    coastal_shards = pack_imagery_worklist_zims(
        coastal_wl,
        c_tiles_dir,
        coastal_base,
        title="FL Keys + Miami Coastal UHD Imagery",
        region_slug="fl-keys-miami-coastal-pilot",
        layer_type="imagery-coastal-uhd",
        tier="coastal-uhd",
        dedup_owner="coastal",
        priority_rank=31,
        tile_format=tile_format,
        webp_quality=webp_quality,
        taper_quality=taper_quality,
        max_shard_bytes=max_shard_bytes,
        max_idx_bytes=max_idx_bytes,
    )
    land_shards = pack_imagery_worklist_zims(
        land_wl,
        l_tiles_dir,
        land_base,
        title="Miami-Dade Land UHD Imagery",
        region_slug="miami-dade-land-pilot",
        layer_type="imagery-land-uhd",
        tier="land-uhd",
        dedup_owner="coastal",
        priority_rank=30,
        tile_format=tile_format,
        webp_quality=webp_quality,
        taper_quality=taper_quality,
        max_shard_bytes=max_shard_bytes,
        max_idx_bytes=max_idx_bytes,
    )

    overlap_checks: list[dict[str, Any]] = []
    for cs in coastal_shards:
        for ls in land_shards:
            ov = verify_zero_tile_overlap(cs["idx_path"], ls["idx_path"], raise_on_overlap=True)
            overlap_checks.append(
                {
                    "coastal_idx": Path(cs["idx_path"]).name,
                    "land_idx": Path(ls["idx_path"]).name,
                    **ov,
                }
            )

    report: dict[str, Any] = {
        "schema": "terrazim.imagery-uhd-pilot-qa.v1",
        "region": region,
        "version_tag": ver,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tile_format": tile_format,
        "taper_quality": bool(taper_quality),
        "dedup_owner": "coastal",
        "dedup_removed_from_land": int(land_wl.metadata.get("dedup_removed_count", 0)),
        "coastal_worklist_tiles": len(coastal_wl.tiles),
        "coastal_worklist_chunks": len(coastal_wl.chunks),
        "land_worklist_tiles": len(land_wl.tiles),
        "land_worklist_chunks": len(land_wl.chunks),
        "coastal_shards": coastal_shards,
        "land_shards": land_shards,
        "coastal_telemetry": c_telemetry,
        "land_telemetry": l_telemetry,
        "cross_pack_overlap_checks": overlap_checks,
        "all_checks_passed": True,
    }
    report_path = resolved_dist / "pilot_qa_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    report["qa_report_path"] = str(report_path)
    return report


def build_imagery_uhd_region(
    *,
    kind: str,
    region: str,
    tile_format: str = "webp",
    taper_quality: bool = True,
    webp_quality: int = 72,
    work_dir: Path | None = None,
    dist_dir: Path | None = None,
    max_workers: int = 8,
    max_open_cogs: int = 4,
    prefetch_workers: int | None = None,
    max_shard_bytes: int = MAX_SHARD_BYTES,
    max_idx_bytes: int = MAX_IDX_BYTES,
    version_tag: str | None = None,
    skip_existing: bool = True,
    mask_cache_dir: Path | None = None,
    uac_zip_path: Path | None = None,
    gazetteer_txt_path: Path | None = None,
    pop_xlsx_path: Path | None = None,
    coastline_zip_path: Path | None = None,
    s102_catalog_path: Path | None = None,
    use_s102: bool = True,
    coastal_mask_path: Path | None = None,
    land_mask_path: Path | None = None,
    tiles_dir: Path | None = None,
    fetch_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build one Full-US Preset B Coastal-UHD or deduplicated Land/Shore-UHD ImageryZIM region.

    Packs Morton-ordered, `Compression.none` (`comp=1`), FAT32-safe `<= 3.5 GiB` shards:
      - `nosignal_imagery_coastal_<slug>[_pNNofMM]_<YYYY-MM>.zim` + `.zim.idx`
      - `nosignal_imagery_uhd_<slug>[_pNNofMM]_<YYYY-MM>.zim` + `.zim.idx`
    along with `manifest.json` (`terrazim.imagery-config.v2`, `Public-Domain`,
    `commercialUseAllowed: true`), running `verify_zim_qa()` fail-closed on every shard.
    """
    from terrazim.fetch.us_imagery_masks import (
        DEFAULT_MASK_CACHE_DIR,
        build_us_imagery_region_worklist,
        get_uhd_imagery_region,
    )

    spec = get_uhd_imagery_region(kind, region)
    ver = version_tag or datetime.now(timezone.utc).strftime("%Y-%m")
    resolved_dist = Path(dist_dir) if dist_dir is not None else (DIST_DIR / "imagery-uhd" / f"{spec.kind}-{spec.slug}")
    resolved_work = Path(work_dir) if work_dir is not None else (resolved_dist / "work")
    resolved_dist.mkdir(parents=True, exist_ok=True)
    resolved_work.mkdir(parents=True, exist_ok=True)

    wl = build_us_imagery_region_worklist(
        spec.kind,
        spec.slug,
        mask_cache_dir=mask_cache_dir or DEFAULT_MASK_CACHE_DIR,
        uac_zip_path=uac_zip_path,
        gazetteer_txt_path=gazetteer_txt_path,
        pop_xlsx_path=pop_xlsx_path,
        coastline_zip_path=coastline_zip_path,
        s102_catalog_path=s102_catalog_path,
        use_s102=use_s102,
        coastal_mask_override=coastal_mask_path,
        land_mask_override=land_mask_path,
    )
    wl_path = resolved_work / f"{spec.kind}_{spec.slug}_worklist.json"
    wl.save_json(wl_path)

    r_tiles_dir = Path(tiles_dir) if tiles_dir is not None else (resolved_work / f"tiles_{spec.kind}_{spec.slug}")
    active_fetch = fetch_fn or fetch_naip_cog_worklist
    if tiles_dir is not None and r_tiles_dir.exists():
        telemetry: dict[str, Any] = {"stage": "pre_staged", "tiles_dir": str(r_tiles_dir)}
    else:
        telemetry = active_fetch(
            wl,
            r_tiles_dir,
            tile_format=tile_format,
            taper_quality=taper_quality,
            webp_quality=webp_quality,
            coastal_mode=(spec.kind == "coastal"),
            max_workers=max_workers,
            max_open_cogs=max_open_cogs,
            prefetch_workers=prefetch_workers,
            skip_existing=skip_existing,
            chunk_tarball_dir=resolved_work / f"chunks_{spec.kind}_{spec.slug}",
            telemetry_path=resolved_work / f"build_result_{spec.kind}_{spec.slug}.json",
        )

    base_zim = resolved_dist / f"{spec.filename_prefix}_{ver}.zim"
    sources_list = [
        {
            "id": "usda_naip_cog",
            "name": "USDA NAIP 0.6m/0.3m COG via Microsoft Planetary Computer",
            "license": "Public-Domain",
            "attribution": NAIP_COG_ATTRIBUTION,
        }
    ]
    shards = pack_imagery_worklist_zims(
        wl,
        r_tiles_dir,
        base_zim,
        title=spec.title,
        region_slug=spec.slug,
        layer_type=spec.layer_type,
        tier=spec.tier,
        dedup_owner="coastal",
        priority_rank=spec.priority_rank,
        tile_format=tile_format,
        webp_quality=webp_quality,
        taper_quality=taper_quality,
        max_shard_bytes=max_shard_bytes,
        max_idx_bytes=max_idx_bytes,
        shard_naming="pof",
        version_tag=ver,
        sources_list=sources_list,
        license_id="Public-Domain",
        commercial_use_allowed=True,
        require_commercial_safe=True,
    )

    manifest: dict[str, Any] = {
        "schema": "terrazim.imagery-config.v2",
        "kind": spec.kind,
        "region": spec.slug,
        "title": spec.title,
        "version_tag": ver,
        "layerKind": "imagery",
        "layerType": spec.layer_type,
        "tier": spec.tier,
        "dedupOwner": "coastal",
        "priorityRank": spec.priority_rank,
        "license": "Public-Domain",
        "commercialUseAllowed": True,
        "sourcesList": sources_list,
        "bounds": list(wl.bounds),
        "uhdCoverageBoxes": list(wl.uhd_boxes or wl.coverage_boxes),
        "tileFormat": str(tile_format).lower(),
        "taperQuality": bool(taper_quality),
        "webpQuality": int(webp_quality),
        "worklist_tiles": len(wl.tiles),
        "worklist_chunks": len(wl.chunks),
        "dedup_removed_from_land": int(wl.metadata.get("dedup_removed_count", 0)),
        "shard_count": len(shards),
        "shards": shards,
        "telemetry": telemetry,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "all_checks_passed": True,
    }
    manifest_path = resolved_dist / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    manifest["manifest_path"] = str(manifest_path)
    return manifest
