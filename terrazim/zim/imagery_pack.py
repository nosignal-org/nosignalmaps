"""Packer for optional sibling Satellite / Aerial Imagery .zim archives (EOX S2 + USGS NAIP)."""

from __future__ import annotations

import html
import json
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from libzim.writer import Creator, Hint, Item, StringProvider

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
)
from terrazim.regions import RegionSpec, get_region
from terrazim.zim.pack import MAX_DESC_LEN, MAX_TITLE_LEN, generate_illustration_48x48
from terrazim.zim.viewer_pack import build_data_only_stub_html
from terrazim.zim.zim_index import build_zim_spatial_index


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
    map_config: dict[str, Any] = {
        "schema": "terrazim.imagery-config.v1",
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

        for tile_path in sorted(list(staged_tiles.rglob("*.webp")) + list(staged_tiles.rglob("*.avif"))):
            if not tile_path.is_file():
                continue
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
        idx_info = {
            "idx_path": str(idx_path),
            "idx_bytes": idx_path.stat().st_size,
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
