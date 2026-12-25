"""openZIM 6.3 packager for Global Base Map (`openmapzim_world_base.zim`).

Has zero top-level `rasterio` or `terrazim.fetch.basemap` imports so container
environments without GDAL/rasterio can inspect or pack pre-staged basemaps.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from libzim.writer import Compression, Creator, Hint

from terrazim.config import DATA_DIR, DIST_DIR, VIEWER_DIR
from terrazim.zim.pack import (
    MAX_DESC_LEN,
    MAX_TITLE_LEN,
    ZimMetadata,
    _TerraZimItem,
    _extract_html_title,
    _guess_mimetype,
    _iter_files,
    should_compress_entry,
)
from terrazim.zim.tile_alias import TileAliaser
from terrazim.zim.viewer_pack import build_data_only_stub_html
from terrazim.zim.zim_index import build_zim_spatial_index

logger = logging.getLogger(__name__)

WORLD_MERCATOR_BOUNDS: list[float] = [-180.0, -85.0511, 180.0, 85.0511]

_TIER_TITLES: dict[str, str] = {
    "relief": "World Base Map (Relief + Vectors)",
    "satellite": "World Base Map (Satellite + Vectors)",
    "hybrid": "World Base Map (Hybrid 3D Terrain + Vectors)",
}

_DEFAULT_ATTRIBUTIONS: dict[str, str] = {
    "relief": "Natural Earth (Public Domain)",
    "satellite": (
        "Sentinel-2 cloudless - https://s2maps.eu by EOX IT Services GmbH "
        "(Contains modified Copernicus Sentinel data 2023; CC-BY-NC-SA 4.0 — NonCommercial) · Natural Earth (Public Domain)"
    ),
    "hybrid": "Mapzen / Tilezen Global Terrarium DEM (Public Domain) · Natural Earth (Public Domain)",
}


def build_basemap_map_config(
    *,
    tier: str = "relief",
    min_zoom: int = 0,
    max_zoom: int = 6,
    vector_max_zoom: int | None = None,
    webp_quality: int = 75,
    data_only: bool = True,
    attribution: str | None = None,
    counts: dict[str, int] | None = None,
    has_basemap_tiles: bool = True,
    has_terrain_tiles: bool = False,
    has_vectors_geojson: bool = True,
    has_mvt_tiles: bool = False,
) -> dict[str, Any]:
    """Build authoritative `openmapzim.basemap-config.v1` `map-config.json` payload."""
    norm_tier = str(tier or "relief").strip().lower()
    if norm_tier not in _TIER_TITLES:
        raise ValueError(f"Unsupported basemap tier {tier!r}; expected 'relief', 'satellite', or 'hybrid'.")

    eff_counts = {
        "raster_tiles": int((counts or {}).get("raster_tiles", 0)),
        "terrain_tiles": int((counts or {}).get("terrain_tiles", 0)),
        "vector_tiles": int((counts or {}).get("vector_tiles", 0)),
        "vector_features": int((counts or {}).get("vector_features", 0)),
    }
    eff_vec_max = int(vector_max_zoom) if vector_max_zoom is not None else (8 if norm_tier == "hybrid" else max(6, int(max_zoom)))

    sources: dict[str, str] = {}
    if has_basemap_tiles:
        sources["basemap"] = "tiles/basemap/{z}/{x}/{y}.webp"
    if has_vectors_geojson:
        sources["basemapVectors"] = "data/basemap_vectors.geojson"
    if norm_tier == "hybrid" and has_terrain_tiles:
        sources["terrainBase"] = "tiles/terrain-base/{z}/{x}/{y}.webp"
    if has_mvt_tiles:
        sources["basemapMvt"] = "tiles/basemap-vector/{z}/{x}/{y}.pbf"

    cfg: dict[str, Any] = {
        "schema": "openmapzim.basemap-config.v1",
        "project": "basemap",
        "layerKind": "basemap",
        "tier": norm_tier,
        "region": "world-base",
        "title": _TIER_TITLES[norm_tier],
        "bounds": list(WORLD_MERCATOR_BOUNDS),
        "center": [-98.5795, 39.8283],
        "zoom": 3.0,
        "minZoom": int(min_zoom),
        "maxZoom": int(max_zoom),
        "vectorMaxZoom": eff_vec_max,
        "tileSize": 256,
        "format": "webp",
        "webpQuality": int(webp_quality),
        "dataOnly": bool(data_only),
        "attribution": attribution or _DEFAULT_ATTRIBUTIONS[norm_tier],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts": eff_counts,
        "sources": sources,
    }
    if norm_tier == "hybrid" and has_terrain_tiles:
        cfg["terrainMinZoom"] = int(min_zoom)
        cfg["terrainMaxZoom"] = int(max_zoom)
        cfg["hasTerrainDem"] = True
        cfg["datums"] = {
            "elevation": "EGM96",
            "encoding": "mapbox-terrain-rgb",
        }
    return cfg


def pack_basemap_zim(
    output_zim: Path,
    *,
    tier: str = "relief",
    basemap_tiles_dir: Path | None = None,
    terrain_base_dir: Path | None = None,
    mvt_tiles_dir: Path | None = None,
    vectors_geojson_path: Path | None = None,
    viewer_staging_dir: Path | None = None,
    min_zoom: int = 0,
    max_zoom: int = 6,
    vector_max_zoom: int | None = None,
    webp_quality: int = 75,
    attribution: str | None = None,
    vector_features: int | None = None,
    data_only: bool = True,
    workers: int = 8,
    build_idx: bool = True,
    cluster_size: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    """Pack staged global basemap tiles + compacted GeoJSON into `openmapzim_world_base.zim`."""
    out_zim = Path(output_zim)
    out_zim.parent.mkdir(parents=True, exist_ok=True)
    if out_zim.exists():
        out_zim.unlink()

    v_dir = Path(viewer_staging_dir) if viewer_staging_dir is not None else None
    if not data_only and (v_dir is None or not (v_dir / "index.html").is_file()):
        raise FileNotFoundError(f"Missing index.html in viewer_staging_dir: {v_dir}")

    vec_path = Path(vectors_geojson_path) if vectors_geojson_path is not None else None
    has_vec_geojson = vec_path is not None and vec_path.is_file()
    feat_count = vector_features
    if feat_count is None and has_vec_geojson and vec_path is not None:
        try:
            gj = json.loads(vec_path.read_text(encoding="utf-8"))
            feat_count = len(gj.get("features") or [])
        except Exception:
            feat_count = 0

    b_dir = Path(basemap_tiles_dir) if basemap_tiles_dir is not None else None
    t_dir = Path(terrain_base_dir) if terrain_base_dir is not None else None
    m_dir = Path(mvt_tiles_dir) if mvt_tiles_dir is not None else None

    raster_files = sorted(b_dir.rglob("*.webp")) if (b_dir is not None and b_dir.is_dir()) else []
    terrain_files = sorted(t_dir.rglob("*.webp")) if (t_dir is not None and t_dir.is_dir()) else []
    mvt_files = sorted(m_dir.rglob("*.pbf")) if (m_dir is not None and m_dir.is_dir()) else []

    counts = {
        "raster_tiles": len(raster_files),
        "terrain_tiles": len(terrain_files),
        "vector_tiles": len(mvt_files),
        "vector_features": int(feat_count or 0),
    }

    map_config = build_basemap_map_config(
        tier=tier,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        vector_max_zoom=vector_max_zoom,
        webp_quality=webp_quality,
        data_only=data_only,
        attribution=attribution,
        counts=counts,
        has_basemap_tiles=len(raster_files) > 0,
        has_terrain_tiles=len(terrain_files) > 0,
        has_vectors_geojson=has_vec_geojson,
        has_mvt_tiles=len(mvt_files) > 0,
    )

    zim_title = "OpenMapZIM World Base"[:MAX_TITLE_LEN]
    zim_desc = "Global offline basemap (relief/satellite/hybrid) for OpenMapZIM"[:MAX_DESC_LEN]
    meta = ZimMetadata(
        name="openmapzim_world_base",
        title=zim_title,
        description=zim_desc,
        long_description=(
            f"Global offline OpenMapZIM basemap ({map_config['tier']} tier, z{min_zoom}-z{max_zoom}) "
            "with Natural Earth vector overlays for bottom-of-stack Mercator & 3D Globe rendering."
        ),
        tags="basemap;world;global;relief;satellite;natural-earth;eox;openmapzim;terrazim",
        source=map_config["attribution"],
    )
    meta.validate()

    aliaser = TileAliaser()
    seen_paths: set[str] = set()
    pending_redirects: list[tuple[str, str]] = []

    with (
        Creator(out_zim)
        .config_compression(Compression.zstd)
        .config_clustersize(cluster_size)
        .config_nbworkers(max(1, int(workers)))
        .config_indexing(True, meta.language) as creator
    ):
        creator.set_mainpath("index.html")
        for m_key, m_val in meta.as_dict().items():
            creator.add_metadata(m_key, m_val)
        creator.add_illustration(meta.illustration_48x48, 48, 48)

        def _add_file(src_path: Path, zim_rel: str) -> None:
            zim_rel = zim_rel.lstrip("/")
            if zim_rel in seen_paths or src_path.suffix.lower() == ".pmtiles":
                return
            seen_paths.add(zim_rel)
            is_html = src_path.suffix.lower() in (".html", ".htm")
            title = _extract_html_title(src_path, src_path.stem) if is_html else ""
            comp = 1 if should_compress_entry(src_path, src_path.stat().st_size) else 0
            creator.add_item(
                _TerraZimItem(
                    zim_rel,
                    _guess_mimetype(src_path),
                    title,
                    src_path=src_path,
                    hints={Hint.FRONT_ARTICLE: 1 if is_html else 0, Hint.COMPRESS: comp},
                )
            )

        if data_only:
            stub_html = build_data_only_stub_html(
                project="basemap",
                title=map_config["title"],
                region="world-base",
                bounds=WORLD_MERCATOR_BOUNDS,
                extra_summary=(
                    f"Tier: {map_config['tier']} | z{min_zoom}-z{max_zoom} | "
                    f"{counts['raster_tiles']:,} raster tiles, {counts['vector_features']:,} vector features"
                ),
            )
            seen_paths.add("index.html")
            creator.add_item(
                _TerraZimItem(
                    "index.html",
                    "text/html",
                    map_config["title"],
                    raw_bytes=stub_html.encode("utf-8"),
                    hints={Hint.FRONT_ARTICLE: 1, Hint.COMPRESS: 1},
                )
            )
        elif v_dir is not None:
            for fpath in _iter_files(v_dir):
                rel = fpath.relative_to(v_dir).as_posix()
                if rel == "map-config.json" or fpath.suffix.lower() == ".pmtiles":
                    continue
                _add_file(fpath, rel)

        seen_paths.add("map-config.json")
        creator.add_item(
            _TerraZimItem(
                "map-config.json",
                "application/json",
                "",
                raw_bytes=json.dumps(map_config, indent=2).encode("utf-8"),
                hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
            )
        )

        if has_vec_geojson and vec_path is not None:
            _add_file(vec_path, "data/basemap_vectors.geojson")

        def _pack_tiles(files: list[Path], root: Path | None, zim_prefix: str, kind: str, mimetype: str) -> None:
            if root is None or not files:
                return
            for fpath in files:
                if not fpath.is_file():
                    continue
                rel_sub = fpath.relative_to(root).as_posix()
                zim_path = f"{zim_prefix}/{rel_sub}".lstrip("/")
                if zim_path in seen_paths:
                    continue
                seen_paths.add(zim_path)
                raw = fpath.read_bytes()
                is_alias, canonical = aliaser.register(zim_path, raw, kind=kind)
                if is_alias:
                    pending_redirects.append((zim_path, canonical))
                else:
                    comp = 1 if should_compress_entry(fpath.suffix, len(raw)) else 0
                    creator.add_item(
                        _TerraZimItem(
                            zim_path,
                            mimetype,
                            "",
                            raw_bytes=raw,
                            hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: comp},
                        )
                    )

        _pack_tiles(raster_files, b_dir, "tiles/basemap", "raster", "image/webp")
        _pack_tiles(terrain_files, t_dir, "tiles/terrain-base", "raster", "image/webp")
        _pack_tiles(mvt_files, m_dir, "tiles/basemap-vector", "vector", "application/x-protobuf")

        for alias_path, target_path in pending_redirects:
            creator.add_redirection(alias_path, "", target_path, {Hint.FRONT_ARTICLE: 0})

    idx_path: Path | None = None
    idx_bytes = 0
    if build_idx:
        idx_path = Path(f"{out_zim}.idx")
        build_zim_spatial_index(out_zim, idx_path)
        idx_bytes = idx_path.stat().st_size if idx_path.is_file() else 0

    return {
        "tier": map_config["tier"],
        "zim_path": str(out_zim),
        "idx_path": str(idx_path) if idx_path is not None else None,
        "size_bytes": out_zim.stat().st_size,
        "idx_bytes": idx_bytes,
        "data_only": bool(data_only),
        "min_zoom": int(min_zoom),
        "max_zoom": int(max_zoom),
        "counts": counts,
        "tile_alias": aliaser.stats(),
        "map_config": map_config,
    }


def build_basemap_zim(
    *,
    tier: str = "relief",
    min_zoom: int = 0,
    max_zoom: int | None = None,
    webp_quality: int = 75,
    workers: int = 8,
    dist_dir: Path | None = None,
    output_zim: Path | None = None,
    cache_dir: Path | None = None,
    tiles_dir: Path | None = None,
    dem_tiles_dir: Path | None = None,
    vectors_dir: Path | None = None,
    data_only: bool = True,
    viewer_dir: Path | None = None,
    build_idx: bool = True,
    session: Any | None = None,
    source_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Fetch/stage basemap assets and pack `openmapzim_world_base.zim` + `.zim.idx`."""
    from terrazim.fetch.basemap import stage_basemap_assets

    resolved_dist = Path(dist_dir) if dist_dir is not None else (DIST_DIR / "basemap")
    resolved_output = Path(output_zim) if output_zim is not None else (DIST_DIR / "openmapzim_world_base.zim")
    resolved_cache = Path(cache_dir) if cache_dir is not None else (DATA_DIR / "basemap_cache")
    resolved_viewer = Path(viewer_dir) if viewer_dir is not None else (VIEWER_DIR / "dist")

    staged = stage_basemap_assets(
        tier=tier,
        dist_dir=resolved_dist,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        webp_quality=webp_quality,
        workers=workers,
        cache_dir=resolved_cache,
        tiles_dir=tiles_dir,
        dem_tiles_dir=dem_tiles_dir,
        vectors_dir=vectors_dir,
        session=session,
        source_urls=source_urls,
    )

    return pack_basemap_zim(
        resolved_output,
        tier=staged["tier"],
        basemap_tiles_dir=Path(staged["basemap_tiles_dir"]) if staged.get("basemap_tiles_dir") else None,
        terrain_base_dir=Path(staged["terrain_base_dir"]) if staged.get("terrain_base_dir") else None,
        mvt_tiles_dir=Path(staged["mvt_tiles_dir"]) if staged.get("mvt_tiles_dir") else None,
        vectors_geojson_path=Path(staged["vectors_geojson_path"]) if staged.get("vectors_geojson_path") else None,
        viewer_staging_dir=None if data_only else resolved_viewer,
        min_zoom=staged["min_zoom"],
        max_zoom=staged["max_zoom"],
        vector_max_zoom=staged["vector_max_zoom"],
        webp_quality=webp_quality,
        attribution=staged["attribution"],
        vector_features=staged["counts"]["vector_features"],
        data_only=data_only,
        workers=workers,
        build_idx=build_idx,
    )
