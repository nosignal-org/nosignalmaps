"""Click CLI entrypoint for NoSignalMaps Forge (`nosignalmaps-forge`, legacy alias `terrazim`)."""

from __future__ import annotations

import functools
import http.server
import json
import logging
import mimetypes
import socketserver
from pathlib import Path
from typing import Any

import click
from libzim.reader import Archive

from terrazim.config import (
    DATA_DIR,
    DIST_DIR,
    PILOT_BBOX,
    PILOT_DATA_DIR,
    PILOT_DIST_DIR,
    PILOT_MANIFEST_PATH,
    PILOT_PAD_DEG,
    PILOT_PMTILES_PATH,
    PILOT_REGION,
    PILOT_TILES_DIR,
    PILOT_ZIM_PATH,
    STORAGE_ESTIMATES_PATH,
    VIEWER_DIR,
)
from terrazim.fetch.dem import fetch_pilot_dem_bundle
from terrazim.fetch.hydrography import fetch_nhd_hydrography
from terrazim.mission.bullseye import build_bullseye_package, parse_rings_spec
from terrazim.regions import get_region, list_regions
from terrazim.storage.estimator import (
    SCALE_ORDER,
    compare_ecosystems,
    generate_storage_estimates_json,
)
from terrazim.tiles.chunked_builder import build_region_chunked
from terrazim.tiles.pmtiles_export import export_pilot_pmtiles
from terrazim.tiles.terrain_rgb import render_tiered_terrain_tiles
from terrazim.zim.basemap_pack import build_basemap_zim
from terrazim.zim.imagery_pack import build_imagery_uhd_pilot, build_imagery_uhd_region, build_imagery_zim
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.streetzim_merge import build_map_config, merge_streetzim_layer
from terrazim.zim.tracks_pack import build_tracks_zim
from terrazim.zim.trails_pack import build_trails_zim
from terrazim.zim.viewer_pack import pack_viewer_zim
from terrazim.zim.ui_pack import pack_ui_zim


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


@click.group()
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose logging.")
def main(verbose: bool) -> None:
    """NoSignalMaps Forge (`nosignalmaps-forge`, legacy alias `terrazim`): offline 1m LiDAR & multi-tier terrain ZIM/PMTiles compiler for NoSignalMaps & NoSignalMesh."""
    _configure_logging(verbose)


@main.command("fetch-pilot")
@click.option("--data-dir", type=click.Path(path_type=Path), default=PILOT_DATA_DIR)
@click.option("--force", is_flag=True, help="Re-fetch existing GeoTIFF clips.")
def cmd_fetch_pilot(data_dir: Path, force: bool) -> None:
    """Fetch & clip Copernicus 30m, USGS 10m, USGS 1m LiDAR, and POIs for Yosemite."""
    res = fetch_pilot_dem_bundle(data_dir=data_dir, bbox=PILOT_BBOX, pad_deg=PILOT_PAD_DEG, force=force)
    click.echo(json.dumps(res, indent=2))


@main.command("build-pilot")
@click.option("--data-dir", type=click.Path(path_type=Path), default=PILOT_DATA_DIR)
@click.option("--dist-dir", type=click.Path(path_type=Path), default=PILOT_DIST_DIR)
@click.option("--workers", type=int, default=4, show_default=True)
@click.option("--no-compare", is_flag=True, help="Skip z14-15 terrain-30m-compare tree.")
def cmd_build_pilot(data_dir: Path, dist_dir: Path, workers: int, no_compare: bool) -> None:
    """Render tiered lossless WebP Terrain-RGB tiles, manifest.json, and PMTiles v3."""
    tiles_dir = dist_dir / "tiles"
    manifest_path = dist_dir / "manifest.json"
    pmtiles_path = dist_dir / "terrazim_yosemite_terrain.pmtiles"

    manifest = render_tiered_terrain_tiles(
        bbox=PILOT_BBOX,
        cop30_path=data_dir / "cop30.tif",
        usgs10m_path=data_dir / "usgs10m.tif",
        usgs1m_path=data_dir / "usgs1m.tif",
        output_dir=tiles_dir,
        manifest_path=manifest_path,
        generate_compare=not no_compare,
        workers=workers,
        region=PILOT_REGION,
    )
    export_pilot_pmtiles(tiles_root=tiles_dir, pmtiles_path=pmtiles_path, bounds=PILOT_BBOX)
    generate_storage_estimates_json(STORAGE_ESTIMATES_PATH, manifest_path=manifest_path)

    click.echo(
        json.dumps(
            {
                "manifest_path": str(manifest_path),
                "pmtiles_path": str(pmtiles_path),
                "pmtiles_bytes": pmtiles_path.stat().st_size,
                "tiers": {
                    k: {"tiles": v["tile_count"], "bytes": v["total_bytes"]}
                    for k, v in manifest["tiers"].items()
                },
            },
            indent=2,
        )
    )


@main.command("pack-zim")
@click.option("--output", "-o", type=click.Path(path_type=Path), default=PILOT_ZIM_PATH)
@click.option("--viewer-dir", type=click.Path(path_type=Path), default=VIEWER_DIR / "dist")
@click.option("--tiles-dir", type=click.Path(path_type=Path), default=PILOT_TILES_DIR)
@click.option("--data-dir", type=click.Path(path_type=Path), default=PILOT_DATA_DIR)
@click.option("--pmtiles", type=click.Path(path_type=Path), default=None)
@click.option("--streetzim-zim", type=click.Path(path_type=Path), default=None)
@click.option("--vector-tiles-dir", type=click.Path(path_type=Path), default=None)
@click.option(
    "--bundle-trails",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Optional trails GeoJSON path to embed directly into data/trails_roads.geojson.",
)
@click.option(
    "--data-only/--bundle-viewer",
    default=False,
    show_default=True,
    help="Emit lightweight <4KB fallback HTML stub instead of bundling viewer/dist/.",
)
@click.option("--workers", type=int, default=4, show_default=True)
def cmd_pack_zim(
    output: Path,
    viewer_dir: Path,
    tiles_dir: Path,
    data_dir: Path,
    pmtiles: Path | None,
    streetzim_zim: Path | None,
    vector_tiles_dir: Path | None,
    bundle_trails: Path | None,
    data_only: bool,
    workers: int,
) -> None:
    """Pack viewer, map-config.json, POIs, and Terrain-RGB tiles into a Kiwix-ready .zim."""
    pois_file = data_dir / "backcountry_pois.geojson"
    base_cfg = build_map_config(
        has_lidar=(tiles_dir / "terrain-lidar").exists(),
        has_compare_30m=(tiles_dir / "terrain-30m-compare").exists(),
        has_bundled_vector=vector_tiles_dir is not None and vector_tiles_dir.exists(),
        pmtiles_rel=pmtiles.name if (not data_only and pmtiles and pmtiles.exists()) else None,
    )
    merged_cfg = merge_streetzim_layer(
        map_config=base_cfg,
        streetzim_zim_path=streetzim_zim,
        bundled_vector_dir=vector_tiles_dir,
        bundled_poi_paths=[pois_file] if pois_file.exists() else None,
        staging_dir=None if data_only else (viewer_dir if viewer_dir.exists() else None),
    )
    result = pack_zim_archive(
        output,
        ZimMetadata(),
        viewer_staging_dir=None if data_only else viewer_dir,
        terrain_base_dir=tiles_dir / "terrain-base",
        terrain_lidar_dir=tiles_dir / "terrain-lidar",
        terrain_compare_dir=tiles_dir / "terrain-30m-compare",
        vector_tiles_dir=vector_tiles_dir,
        data_dir=data_dir,
        pmtiles_path=None if data_only else pmtiles,
        map_config=merged_cfg,
        bundle_trails_path=bundle_trails,
        data_only=data_only,
        workers=workers,
    )
    click.echo(json.dumps(result, indent=2))


@main.command("pack-viewer")
@click.option(
    "--viewer-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=VIEWER_DIR / "dist",
    show_default=True,
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    default=DIST_DIR / "openmapzim_viewer.zim",
    show_default=True,
)
@click.option("--workers", type=int, default=4, show_default=True)
def cmd_pack_viewer(viewer_dir: Path, output: Path, workers: int) -> None:
    """Pack standalone `openmapzim_viewer.zim` (< 1.5 MB) with catalog-composer config."""
    result = pack_viewer_zim(viewer_dir=viewer_dir, output_path=output, workers=workers)
    click.echo(json.dumps(result, indent=2))


@main.command("pack-ui")
@click.option(
    "--profile",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
    help="Path to declarative openmapzim.ui-profile.v1 JSON file.",
)
@click.option(
    "--viewer-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=VIEWER_DIR / "dist",
    show_default=True,
)
@click.option(
    "--theme-css",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Optional air-gapped theme CSS stylesheet (zero external URLs).",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    default=None,
    help="Output .zim path (defaults to dist/nosignal_ui_<profile>.zim).",
)
@click.option("--workers", type=int, default=4, show_default=True)
def cmd_pack_ui(
    profile: Path,
    viewer_dir: Path,
    theme_css: Path | None,
    output: Path | None,
    workers: int,
) -> None:
    """Pack standalone `nosignal_ui_<profile>.zim` (< 2.0 MB) UI profile archive."""
    resolved_out = output
    if resolved_out is None:
        prof_data = json.loads(profile.read_text(encoding="utf-8"))
        slug = str(prof_data.get("id", "custom")).strip().lower()
        resolved_out = DIST_DIR / f"nosignal_ui_{slug}.zim"
    result = pack_ui_zim(
        viewer_dir=viewer_dir,
        profile_path=profile,
        output_path=resolved_out,
        theme_css_path=theme_css,
        workers=workers,
    )
    click.echo(json.dumps(result, indent=2))


@main.command("estimate-storage")
@click.option("--output", "-o", type=click.Path(path_type=Path), default=STORAGE_ESTIMATES_PATH)
@click.option("--manifest", type=click.Path(path_type=Path), default=PILOT_MANIFEST_PATH)
@click.option("--scale", type=click.Choice(SCALE_ORDER), default=None)
@click.option("--lidar-pct", type=float, default=None)
@click.option("--streetzim/--no-streetzim", default=True)
def cmd_estimate_storage(
    output: Path,
    manifest: Path,
    scale: str | None,
    lidar_pct: float | None,
    streetzim: bool,
) -> None:
    """Generate docs/storage_estimates.json and optionally inspect one scale scenario."""
    payload = generate_storage_estimates_json(output, manifest_path=manifest)
    if scale is not None:
        comp = compare_ecosystems(
            scale,
            lidar_coverage_pct=lidar_pct,
            include_streetzim=streetzim,
            constants=payload["unit_constants"],
        )
        click.echo(json.dumps(comp, indent=2))
        return

    summary = {
        "output": str(output),
        "calibrated_from_manifest": payload["unit_constants"]["calibrated_from_manifest"],
        "scales": {
            sid: {
                "terrazim_recommended": payload["matrix"][sid]["recommended"]["platforms"]["terrazim"]["total_human"],
                "stock_atak": payload["matrix"][sid]["recommended"]["platforms"]["stock_atak"]["total_human"],
                "streetzim_standalone": payload["matrix"][sid]["recommended"]["platforms"]["streetzim_standalone"]["total_human"],
            }
            for sid in SCALE_ORDER
        },
    }
    click.echo(json.dumps(summary, indent=2))


class _ZimHTTPHandler(http.server.BaseHTTPRequestHandler):
    archive: Archive

    def do_GET(self) -> None:  # noqa: N802
        rel = self.path.split("?", 1)[0].lstrip("/") or "index.html"
        if not self.archive.has_entry_by_path(rel):
            self.send_error(404, f"Not found in ZIM: {rel}")
            return
        entry = self.archive.get_entry_by_path(rel)
        if entry.is_redirect:
            entry = entry.get_redirect_entry()
        item = entry.get_item()
        data = bytes(item.content)
        ctype = item.mimetype or mimetypes.guess_type(rel)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)


@main.command("serve-demo")
@click.option("--directory", "-d", type=click.Path(path_type=Path), default=PILOT_DIST_DIR)
@click.option("--zim", type=click.Path(path_type=Path), default=None, help="Serve directly from a .zim archive.")
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", type=int, default=8088, show_default=True)
def cmd_serve_demo(directory: Path, zim: Path | None, host: str, port: int) -> None:
    """Serve `dist/yosemite` or a `.zim` archive over local HTTP."""
    if zim is not None:
        archive = Archive(str(zim))

        class _BoundZimHandler(_ZimHTTPHandler):
            pass

        _BoundZimHandler.archive = archive
        click.echo(f"Serving ZIM archive {zim} at http://{host}:{port}/")
        with socketserver.TCPServer((host, port), _BoundZimHandler) as httpd:
            httpd.serve_forever()
        return

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    click.echo(f"Serving directory {directory} at http://{host}:{port}/")
    with socketserver.TCPServer((host, port), handler) as httpd:
        httpd.serve_forever()


@main.command("serve-mission-api")
@click.option("--host", default="0.0.0.0", show_default=True)
@click.option("--port", type=int, default=8092, show_default=True)
@click.option("--tiles-dir", type=click.Path(path_type=Path), default=PILOT_TILES_DIR)
@click.option(
    "--pois-geojson",
    type=click.Path(path_type=Path),
    default=PILOT_DIST_DIR / "data" / "backcountry_pois.geojson",
)
@click.option("--viewer-dir", type=click.Path(path_type=Path), default=VIEWER_DIR / "dist")
@click.option("--regions-root", type=click.Path(path_type=Path), default=None, envvar="TERRAZIM_REGIONS_ROOT")
@click.option("--downloads-dir", type=click.Path(path_type=Path), default=None, envvar="TERRAZIM_DOWNLOADS_DIR")
@click.option("--cache-dir", type=click.Path(path_type=Path), default=None, envvar="TERRAZIM_CACHE_DIR")
@click.option("--max-tiles", type=int, default=250, show_default=True)
@click.option(
    "--max-bullseye-tiles",
    type=int,
    default=25000,
    show_default=True,
    envvar="TERRAZIM_MAX_BULLSEYE_TILES",
)
@click.option("--workers", type=int, default=2, show_default=True)
@click.option(
    "--openmapzim-node-url",
    default=None,
    envvar="OPENMAPZIM_NODE_URL",
    help="Optional upstream openmapzim-node HTTP base URL for paired container mode.",
)
@click.option(
    "--mesh-state-dir",
    type=click.Path(path_type=Path),
    default=None,
    envvar="TERRAZIM_MESH_STATE_DIR",
    help="State directory for embedded mesh service when --openmapzim-node-url is unset.",
)
def cmd_serve_mission_api(
    host: str,
    port: int,
    tiles_dir: Path,
    pois_geojson: Path,
    viewer_dir: Path,
    regions_root: Path | None,
    downloads_dir: Path | None,
    cache_dir: Path | None,
    max_tiles: int,
    max_bullseye_tiles: int,
    workers: int,
    openmapzim_node_url: str | None,
    mesh_state_dir: Path | None,
) -> None:
    """Serve the TerraZIM Mission Slicer, TAK Data Package, and Mesh HTTP API."""
    from terrazim.mission.server import run_mission_server

    click.echo(f"Starting TerraZIM Mission API at http://{host}:{port}/ (tiles={tiles_dir})")
    run_mission_server(
        host=host,
        port=port,
        tiles_dir=tiles_dir,
        pois_geojson_path=pois_geojson if pois_geojson.exists() else None,
        viewer_dir=viewer_dir if viewer_dir.exists() else None,
        regions_root=regions_root,
        downloads_dir=downloads_dir,
        cache_dir=cache_dir,
        max_tiles=max_tiles,
        max_bullseye_tiles=max_bullseye_tiles,
        workers=workers,
        openmapzim_node_url=openmapzim_node_url,
        mesh_state_dir=mesh_state_dir,
    )


@main.command("openmapzim-node")
@click.option("--host", default="0.0.0.0", show_default=True, envvar="OPENMAPZIM_HOST")
@click.option("--port", type=int, default=8093, show_default=True, envvar="OPENMAPZIM_PORT")
@click.option("--regions-root", type=click.Path(path_type=Path), default=None, envvar="OPENMAPZIM_REGIONS_ROOT")
@click.option("--downloads-dir", type=click.Path(path_type=Path), default=None, envvar="OPENMAPZIM_DOWNLOADS_DIR")
@click.option("--cache-dir", type=click.Path(path_type=Path), default=None, envvar="OPENMAPZIM_CACHE_DIR")
@click.option("--state-dir", type=click.Path(path_type=Path), default=None, envvar="OPENMAPZIM_STATE_DIR")
@click.option("--advertise-addr", default=None, envvar="OPENMAPZIM_ADVERTISE_ADDR")
@click.option(
    "--relay-mode",
    type=click.Choice(["disabled", "default"]),
    default=None,
    envvar="OPENMAPZIM_RELAY_MODE",
)
@click.option(
    "--network-mode",
    type=click.Choice(["airgapped", "lan_mdns", "metered", "internet_mesh"]),
    default=None,
    envvar="OPENMAPZIM_NETWORK_MODE",
)
def cmd_openmapzim_node(
    host: str,
    port: int,
    regions_root: Path | None,
    downloads_dir: Path | None,
    cache_dir: Path | None,
    state_dir: Path | None,
    advertise_addr: str | None,
    relay_mode: str | None,
    network_mode: str | None,
) -> None:
    """Serve the OpenMapZIM Iroh/BLAKE3 mesh node HTTP telemetry and control daemon."""
    from terrazim.mesh.node import run_mesh_server

    click.echo(f"Starting openmapzim-node at http://{host}:{port}/")
    run_mesh_server(
        host=host,
        port=port,
        downloads_dir=downloads_dir,
        regions_root=regions_root,
        cache_dir=cache_dir,
        state_dir=state_dir,
        advertise_addr=advertise_addr,
        relay_mode=relay_mode,
        network_mode=network_mode,
    )


def _parse_bbox_arg(raw: str) -> tuple[float, float, float, float]:
    cleaned = raw.strip().strip("[]()")
    parts = [p for p in cleaned.replace(",", " ").split() if p]
    if len(parts) != 4:
        raise click.BadParameter("Expected 4 numbers 'west,south,east,north'.")
    try:
        w, s, e, n = (float(p) for p in parts)
    except ValueError as exc:
        raise click.BadParameter(f"Invalid float in bbox: {exc}") from exc
    if w >= e or s >= n:
        raise click.BadParameter(f"Invalid bbox ordering (require west < east and south < north): {raw}")
    return (w, s, e, n)


@main.command("list-regions")
def cmd_list_regions() -> None:
    """List built-in TerraZIM regional presets."""
    payload = [spec.to_dict() for spec in list_regions()]
    click.echo(json.dumps(payload, indent=2))


@main.command("build-region")
@click.argument("slug")
@click.option("--bbox", "bbox_raw", type=str, default=None, help="Optional w,s,e,n bbox override.")
@click.option("--workers", type=int, default=4, show_default=True)
@click.option("--chunk-deg", type=float, default=None, help="Chunk size in degrees.")
@click.option(
    "--selective-lidar-slope-deg",
    type=float,
    default=None,
    help="Skip z14-15 LiDAR tiles whose max slope is below this angle (degrees).",
)
@click.option(
    "--viewer-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Optional built viewer/dist directory to stage.",
)
@click.option(
    "--dist-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Output directory (defaults to dist/<slug>).",
)
@click.option(
    "--zim-path",
    type=click.Path(path_type=Path),
    default=None,
    help="Output .zim path when --pack-zim is enabled.",
)
@click.option("--pack-zim/--no-pack-zim", default=False, show_default=True, help="Pack Kiwix-ready .zim archive.")
@click.option("--compare/--no-compare", default=True, show_default=True, help="Render z14-15 terrain-30m-compare.")
@click.option("--overwrite/--resume", default=True, show_default=True, help="Overwrite existing tiles (default) or resume.")
@click.option("--hydrography/--no-hydrography", default=True, show_default=True, help="Bundle USGS NHD rivers, creeks, and waterbodies.")
@click.option(
    "--data-only/--bundle-viewer",
    default=False,
    show_default=True,
    help="Emit lightweight <4KB fallback HTML stub instead of bundling viewer/dist/.",
)
@click.option(
    "--bundle-trails",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Optional trails GeoJSON path to embed directly into data/trails_roads.geojson.",
)
@click.option(
    "--checkpoint-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Directory for chunk tarball checkpoints & resume state.",
)
@click.option(
    "--checkpoint-every",
    type=int,
    default=15,
    show_default=True,
    help="Flush a checkpoint tarball every N completed chunks.",
)
@click.option(
    "--pmtiles/--no-pmtiles",
    "export_pmtiles",
    default=True,
    show_default=True,
    help="Export companion .pmtiles archive alongside tiles.",
)
def cmd_build_region(
    slug: str,
    bbox_raw: str | None,
    workers: int,
    chunk_deg: float | None,
    selective_lidar_slope_deg: float | None,
    viewer_dir: Path | None,
    dist_dir: Path | None,
    zim_path: Path | None,
    pack_zim: bool,
    compare: bool,
    overwrite: bool,
    hydrography: bool,
    data_only: bool,
    bundle_trails: Path | None,
    checkpoint_dir: Path | None,
    checkpoint_every: int,
    export_pmtiles: bool,
) -> None:
    """Build a multi-tier Terrain-RGB tile tree, PMTiles v3, and optional .zim for a region."""
    try:
        region = get_region(slug)
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc

    parsed_bbox = _parse_bbox_arg(bbox_raw) if bbox_raw is not None else None
    resolved_dist = dist_dir or (DIST_DIR / region.slug)
    resolved_viewer = viewer_dir
    if not data_only and resolved_viewer is None and pack_zim and (VIEWER_DIR / "dist" / "index.html").exists():
        resolved_viewer = VIEWER_DIR / "dist"

    manifest = build_region_chunked(
        region,
        bbox=parsed_bbox,
        dist_dir=resolved_dist,
        viewer_dir=resolved_viewer,
        zim_path=zim_path,
        pack_zim=pack_zim,
        workers=workers,
        chunk_deg=chunk_deg,
        selective_lidar_slope_deg=selective_lidar_slope_deg,
        generate_compare=compare,
        overwrite=overwrite,
        include_hydrography=hydrography,
        data_only=data_only,
        bundle_trails_path=bundle_trails,
        checkpoint_dir=checkpoint_dir,
        checkpoint_every=checkpoint_every,
        export_pmtiles=export_pmtiles,
    )
    click.echo(
        json.dumps(
            {
                "region": manifest["region"],
                "manifest_path": str(resolved_dist / "manifest.json"),
                "pmtiles_path": manifest["pmtiles_path"],
                "pmtiles_bytes": manifest["pmtiles_bytes"],
                "zim_path": manifest.get("zim_path"),
                "data_only": manifest.get("data_only", False),
                "chunks_processed": manifest["chunks_processed"],
                "skipped_flat_lidar_tiles": manifest["skipped_flat_lidar_tiles"],
                "peak_scratch_bytes": manifest["peak_scratch_bytes"],
                "wall_clock_seconds": manifest["wall_clock_seconds"],
                "tiles_per_second": manifest["tiles_per_second"],
                "tiers": {
                    k: {"tiles": v["tile_count"], "bytes": v["total_bytes"]}
                    for k, v in manifest["tiers"].items()
                },
            },
            indent=2,
        )
    )


@main.command("fetch-hydrography")
@click.argument("slug")
@click.option("--bbox", "bbox_raw", type=str, default=None, help="Optional w,s,e,n bbox override.")
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    default=None,
    help="Output GeoJSON path (defaults to dist/<slug>/data/hydrography.geojson).",
)
def cmd_fetch_hydrography(slug: str, bbox_raw: str | None, output: Path | None) -> None:
    """Fetch clipped USGS NHD rivers, creeks, and waterbodies GeoJSON for a region."""
    try:
        region = get_region(slug)
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc
    target_bbox = _parse_bbox_arg(bbox_raw) if bbox_raw is not None else region.bbox
    out_path = output or (DIST_DIR / region.slug / "data" / "hydrography.geojson")
    fc = fetch_nhd_hydrography(target_bbox, output_path=out_path)
    meta = dict(fc.get("metadata") or {})
    meta["output"] = str(out_path)
    meta["bytes"] = out_path.stat().st_size if out_path.exists() else 0
    click.echo(json.dumps(meta, indent=2))


@main.command("build-trails-zim")
@click.argument("slug")
@click.option("--bbox", "bbox_raw", type=str, default=None, help="Optional w,s,e,n bbox override.")
@click.option("--dist-dir", type=click.Path(path_type=Path), default=None, help="Staging output directory.")
@click.option("--zim-path", type=click.Path(path_type=Path), default=None, help="Output .zim path.")
@click.option(
    "--data-only/--bundle-viewer",
    default=False,
    show_default=True,
    help="Emit lightweight <4KB fallback HTML stub instead of full trails index page.",
)
@click.option(
    "--source",
    "pack_kind",
    type=click.Choice(["fed", "osm"], case_sensitive=False),
    default="fed",
    show_default=True,
    help="Trails pack license domain: 'fed' (Public Domain) or 'osm' (ODbL 1.0 isolated).",
)
@click.option("--bulk-dir", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None)
@click.option("--pbf-path", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.option("--dem-path", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.option("--mvt/--no-mvt", "emit_mvt", default=False, show_default=True)
@click.option("--build-idx/--no-idx", "write_idx", default=False, show_default=True)
def cmd_build_trails_zim(
    slug: str,
    bbox_raw: str | None,
    dist_dir: Path | None,
    zim_path: Path | None,
    data_only: bool,
    pack_kind: str,
    bulk_dir: Path | None,
    pbf_path: Path | None,
    dem_path: Path | None,
    emit_mvt: bool,
    write_idx: bool,
) -> None:
    """Build an optional sibling Hiking Trails & Fire Roads .zim for a region."""
    try:
        region = get_region(slug)
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc
    parsed_bbox = _parse_bbox_arg(bbox_raw) if bbox_raw is not None else None
    trails_data = None
    if pack_kind == "osm" and pbf_path is not None:
        from terrazim.fetch.trails_osm import fetch_osm_trails_from_pbf

        work = (dist_dir or (DIST_DIR / "trails" / f"osm_{region.slug}")) / "_osm_work"
        trails_data = fetch_osm_trails_from_pbf(pbf_path, work, bbox=parsed_bbox or region.bbox)
    elif pack_kind == "fed" and bulk_dir is not None:
        from terrazim.fetch.trails import fetch_trails_bulk

        trails_data = fetch_trails_bulk(parsed_bbox or region.bbox, bulk_dir)
    kwargs: dict[str, Any] = {
        "bbox": parsed_bbox,
        "dist_dir": dist_dir,
        "zim_path": zim_path,
        "data_only": data_only,
    }
    if trails_data is not None:
        kwargs["trails_data"] = trails_data
    if pack_kind != "fed":
        kwargs["pack_kind"] = pack_kind
    if dem_path is not None:
        kwargs["dem_path"] = dem_path
    if emit_mvt:
        kwargs["emit_mvt"] = True
    if write_idx:
        kwargs["write_idx"] = True
    result = build_trails_zim(region, **kwargs)
    click.echo(json.dumps(result, indent=2))


@main.command("build-imagery-zim")
@click.argument("slug")
@click.option("--bbox", "bbox_raw", type=str, default=None, help="Optional w,s,e,n bbox override.")
@click.option("--dist-dir", type=click.Path(path_type=Path), default=None, help="Staging output directory.")
@click.option("--zim-path", type=click.Path(path_type=Path), default=None, help="Output .zim path.")
@click.option("--min-zoom", type=int, default=0, show_default=True)
@click.option("--max-zoom", type=int, default=15, show_default=True)
@click.option("--split-zoom", type=int, default=12, show_default=True)
@click.option("--webp-quality", type=int, default=75, show_default=True)
@click.option("--workers", type=int, default=16, show_default=True)
@click.option("--taper-quality/--no-taper-quality", default=False, show_default=True, help="Taper quality by zoom (80 -> 72 -> 65).")
@click.option("--entropy-gate-min-zoom", type=int, default=None, help="Skip flat/uniform tiles at or above this zoom (e.g. 11).")
@click.option("--entropy-gate-std", type=float, default=4.5, show_default=True, help="Grayscale std-dev threshold for entropy gating.")
@click.option("--format", "tile_format", type=click.Choice(["webp", "avif"], case_sensitive=False), default="webp", show_default=True)
@click.option("--max-rps", type=float, default=0.0, show_default=True, help="Adaptive per-process request rate cap (0 = uncapped).")
@click.option("--source-mode", type=click.Choice(["auto", "eox", "naip-cog"], case_sensitive=False), default="auto", show_default=True)
@click.option("--skip-existing/--no-skip-existing", default=True, show_default=True, help="Resume by skipping already staged non-empty tiles.")
@click.option("--emit-idx/--no-emit-idx", default=True, show_default=True, help="Emit .zim.idx spatial byte-offset sidecar.")
@click.option("--uhd/--no-uhd", default=False, show_default=True, help="Slice z16-z19 2024 NAIP COG tiles for focal UHD regions.")
@click.option(
    "--data-only/--bundle-viewer",
    default=False,
    show_default=True,
    help="Emit lightweight <4KB fallback HTML stub instead of full imagery index page.",
)
def cmd_build_imagery_zim(
    slug: str,
    bbox_raw: str | None,
    dist_dir: Path | None,
    zim_path: Path | None,
    min_zoom: int,
    max_zoom: int,
    split_zoom: int,
    webp_quality: int,
    workers: int,
    taper_quality: bool,
    entropy_gate_min_zoom: int | None,
    entropy_gate_std: float,
    tile_format: str,
    max_rps: float,
    source_mode: str,
    skip_existing: bool,
    emit_idx: bool,
    uhd: bool,
    data_only: bool,
) -> None:
    """Build an optional sibling EOX S2 (CC-BY-NC-SA 4.0) + USGS NAIP satellite imagery .zim."""
    if str(source_mode).lower() != "naip-cog":
        import logging as _logging

        _logging.getLogger(__name__).warning(
            "EOX Sentinel-2 Cloudless 2023 is licensed under CC-BY-NC-SA 4.0 "
            "(NonCommercial ShareAlike). Use --source-mode naip-cog for US Public Domain imagery only."
        )
    try:
        region = get_region(slug)
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc
    parsed_bbox = _parse_bbox_arg(bbox_raw) if bbox_raw is not None else None
    result = build_imagery_zim(
        region,
        bbox=parsed_bbox,
        dist_dir=dist_dir,
        zim_path=zim_path,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        split_zoom=split_zoom,
        webp_quality=webp_quality,
        workers=workers,
        taper_quality=taper_quality,
        entropy_gate_min_zoom=entropy_gate_min_zoom,
        entropy_gate_std=entropy_gate_std,
        tile_format=tile_format,
        max_rps=max_rps,
        source_mode=source_mode,
        skip_existing=skip_existing,
        emit_idx=emit_idx,
        include_uhd=uhd,
        data_only=data_only,
    )
    click.echo(json.dumps(result, indent=2))


@main.command("build-imagery-uhd-pilot")
@click.option("--region", type=str, default="fl-keys-miami-pilot", show_default=True, help="Pilot preset region ID.")
@click.option(
    "--format",
    "tile_format",
    type=click.Choice(["webp", "avif"], case_sensitive=False),
    default="webp",
    show_default=True,
)
@click.option("--taper-quality/--no-taper-quality", default=True, show_default=True)
@click.option("--webp-quality", type=int, default=72, show_default=True)
@click.option("--work-dir", type=click.Path(path_type=Path), default=None, help="Resumable work/checkpoint directory.")
@click.option("--dist-dir", type=click.Path(path_type=Path), default=None, help="Output directory for .zim, .zim.idx, and pilot_qa_report.json.")
@click.option("--max-workers", type=int, default=8, show_default=True)
@click.option("--max-open-cogs", type=int, default=4, show_default=True)
@click.option("--version-tag", type=str, default=None, help="YYYY-MM version tag embedded in output filenames.")
@click.option("--skip-existing/--no-skip-existing", default=True, show_default=True)
@click.option("--coastal-mask", type=click.Path(path_type=Path), default=None, help="Optional GeoJSON/Shapefile coastal mask override.")
@click.option("--land-mask", type=click.Path(path_type=Path), default=None, help="Optional GeoJSON/Shapefile land mask override.")
def cmd_build_imagery_uhd_pilot(
    region: str,
    tile_format: str,
    taper_quality: bool,
    webp_quality: int,
    work_dir: Path | None,
    dist_dir: Path | None,
    max_workers: int,
    max_open_cogs: int,
    version_tag: str | None,
    skip_existing: bool,
    coastal_mask: Path | None,
    land_mask: Path | None,
) -> None:
    """Build disjoint Coastal-UHD and Miami-Dade Land-UHD ImageryZIM pilot packs + QA report."""
    try:
        result = build_imagery_uhd_pilot(
            region=region,
            tile_format=tile_format,
            taper_quality=taper_quality,
            webp_quality=webp_quality,
            work_dir=work_dir,
            dist_dir=dist_dir,
            max_workers=max_workers,
            max_open_cogs=max_open_cogs,
            version_tag=version_tag,
            skip_existing=skip_existing,
            coastal_mask_path=coastal_mask,
            land_mask_path=land_mask,
        )
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2))


@main.command("build-imagery-uhd-region")
@click.option("--kind", type=click.Choice(["coastal", "land"], case_sensitive=False), default=None, help="Region tier: coastal or land.")
@click.option("--region", type=str, default=None, help="Regional slug (see --list-regions).")
@click.option("--list-regions", "do_list_regions", is_flag=True, help="Print full Coastal-UHD and Land/Shore-UHD region registry JSON and exit.")
@click.option(
    "--format",
    "tile_format",
    type=click.Choice(["webp", "avif"], case_sensitive=False),
    default="webp",
    show_default=True,
)
@click.option("--taper-quality/--no-taper-quality", default=True, show_default=True)
@click.option("--webp-quality", type=int, default=72, show_default=True)
@click.option("--work-dir", type=click.Path(path_type=Path), default=None, help="Resumable work/checkpoint directory.")
@click.option("--dist-dir", type=click.Path(path_type=Path), default=None, help="Output directory for .zim shards, .zim.idx, and manifest.json.")
@click.option("--max-workers", type=int, default=8, show_default=True)
@click.option("--max-open-cogs", type=int, default=4, show_default=True)
@click.option("--prefetch-workers", type=int, default=None, help="Override background COG prefetch worker count (default: min(16, max(8, max_workers*2))).")
@click.option("--version-tag", type=str, default=None, help="YYYY-MM version tag embedded in output filenames.")
@click.option("--skip-existing/--no-skip-existing", default=True, show_default=True)
@click.option("--mask-cache-dir", type=click.Path(path_type=Path), default=None, help="Cache directory for Census TIGER / NOAA S-102 masks.")
@click.option("--uac-zip", type=click.Path(path_type=Path), default=None, help="Optional local tl_2020_us_uac20.zip override.")
@click.option("--gazetteer-path", type=click.Path(path_type=Path), default=None, help="Optional local 2020_Gaz_ua_national.txt override.")
@click.option("--pop-xlsx", type=click.Path(path_type=Path), default=None, help="Optional local 2020_Census_ua_list_all.xlsx override.")
@click.option("--coastline-zip", type=click.Path(path_type=Path), default=None, help="Optional local tl_2020_us_coastline.zip override.")
@click.option("--s102-catalog", type=click.Path(path_type=Path), default=None, help="Optional local NOAA S-102 catalog .gpkg override.")
@click.option("--disable-s102", is_flag=True, help="Skip NOAA S-102 catalog and use pure coastline buffer fallback.")
@click.option("--coastal-mask", type=click.Path(path_type=Path), default=None, help="Optional GeoJSON/Shapefile coastal mask override.")
@click.option("--land-mask", type=click.Path(path_type=Path), default=None, help="Optional GeoJSON/Shapefile land mask override.")
def cmd_build_imagery_uhd_region(
    kind: str | None,
    region: str | None,
    do_list_regions: bool,
    tile_format: str,
    taper_quality: bool,
    webp_quality: int,
    work_dir: Path | None,
    dist_dir: Path | None,
    max_workers: int,
    max_open_cogs: int,
    prefetch_workers: int | None,
    version_tag: str | None,
    skip_existing: bool,
    mask_cache_dir: Path | None,
    uac_zip: Path | None,
    gazetteer_path: Path | None,
    pop_xlsx: Path | None,
    coastline_zip: Path | None,
    s102_catalog: Path | None,
    disable_s102: bool,
    coastal_mask: Path | None,
    land_mask: Path | None,
) -> None:
    """Build one Full-US Preset B Coastal-UHD or Land/Shore-UHD ImageryZIM region."""
    if do_list_regions:
        from terrazim.fetch.us_imagery_masks import (
            COASTAL_UHD_REGIONS,
            LAND_UHD_REGIONS,
            assign_uhd_packs_to_land_regions,
        )

        pack_map = assign_uhd_packs_to_land_regions()
        payload = {
            "schema": "terrazim.imagery-uhd-regions.v1",
            "coastal": [r.to_dict() for r in COASTAL_UHD_REGIONS],
            "land": [
                {**r.to_dict(), "uhd_lidar_packs": [p.id for p in pack_map.get(r.slug, [])]}
                for r in LAND_UHD_REGIONS
            ],
        }
        click.echo(json.dumps(payload, indent=2))
        return

    if not kind or not region:
        raise click.UsageError("Both --kind (coastal|land) and --region <slug> are required (or pass --list-regions).")

    try:
        result = build_imagery_uhd_region(
            kind=kind,
            region=region,
            tile_format=tile_format,
            taper_quality=taper_quality,
            webp_quality=webp_quality,
            work_dir=work_dir,
            dist_dir=dist_dir,
            max_workers=max_workers,
            max_open_cogs=max_open_cogs,
            prefetch_workers=prefetch_workers,
            version_tag=version_tag,
            skip_existing=skip_existing,
            mask_cache_dir=mask_cache_dir,
            uac_zip_path=uac_zip,
            gazetteer_txt_path=gazetteer_path,
            pop_xlsx_path=pop_xlsx,
            coastline_zip_path=coastline_zip,
            s102_catalog_path=s102_catalog,
            use_s102=not disable_s102,
            coastal_mask_path=coastal_mask,
            land_mask_path=land_mask,
        )
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2))


def _parse_pin_arg(raw: str, idx: int) -> dict[str, Any]:
    parts = [p.strip() for p in raw.split(",", 3)]
    if len(parts) < 2:
        raise click.BadParameter(f"Expected '<lon>,<lat>[,role[,name]]', got {raw!r}")
    try:
        lon = float(parts[0])
        lat = float(parts[1])
    except ValueError as exc:
        raise click.BadParameter(f"Invalid lon/lat in --pin {raw!r}: {exc}") from exc
    loc: dict[str, Any] = {"lon": lon, "lat": lat}
    if len(parts) >= 3 and parts[2]:
        loc["role"] = parts[2].lower()
    if len(parts) >= 4 and parts[3]:
        loc["name"] = parts[3]
    return loc


@main.command("build-bullseye")
@click.option(
    "--pin",
    "pins",
    multiple=True,
    required=True,
    help="PACE location pin '<lon>,<lat>[,role[,name]]' (repeat 1..4 times).",
)
@click.option(
    "--rings",
    "rings_spec",
    type=str,
    default=None,
    help="Concentric ring spec, e.g. '1:15-16,5:14-15,25:12-13,100:8-11'.",
)
@click.option("--seed-zim", type=click.Path(exists=True, path_type=Path), default=None)
@click.option("--tiles-dir", type=click.Path(path_type=Path), default=PILOT_TILES_DIR, show_default=True)
@click.option("--viewer-dir", type=click.Path(path_type=Path), default=None)
@click.option("--data-only/--bundle-viewer", default=False, show_default=True)
@click.option("--include-mbtiles/--no-mbtiles", default=False, show_default=True)
@click.option("--uhd-topup/--no-uhd-topup", default=False, show_default=True)
@click.option("--mission-name", default="TerraZIM PACE Bullseye", show_default=True)
@click.option("--workers", type=int, default=2, show_default=True)
@click.option("--output", "-o", type=click.Path(path_type=Path), default=None, help="Output .zip or .zim path.")
def cmd_build_bullseye(
    pins: tuple[str, ...],
    rings_spec: str | None,
    seed_zim: Path | None,
    tiles_dir: Path,
    viewer_dir: Path | None,
    data_only: bool,
    include_mbtiles: bool,
    uhd_topup: bool,
    mission_name: str,
    workers: int,
    output: Path | None,
) -> None:
    """Build an optional 1-4 pin PACE Concentric Bullseye `.zip` or standalone `.zim`."""
    if len(pins) > 4:
        raise click.BadParameter("At most 4 --pin locations (Primary, Alternate, Contingency, Emergency) are allowed.")
    parsed_rings = parse_rings_spec(rings_spec) if rings_spec is not None else None
    locations: list[dict[str, Any]] = []
    for idx, p in enumerate(pins):
        loc = _parse_pin_arg(p, idx)
        if parsed_rings is not None:
            loc["rings"] = list(parsed_rings)
        locations.append(loc)

    try:
        result = build_bullseye_package(
            locations,
            output,
            seed_zim=seed_zim,
            tiles_dir=tiles_dir,
            viewer_dir=viewer_dir,
            mission_name=mission_name,
            data_only=data_only,
            include_mbtiles=include_mbtiles,
            uhd_topup=uhd_topup,
            workers=workers,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2))


@main.command("pack-tracks")
@click.argument("input_path", type=click.Path(exists=True, path_type=Path))
@click.option("--output", "-o", type=click.Path(path_type=Path), default=None, help="Output personal_tracks.zim path.")
@click.option("--title", type=str, default=None, help="Optional archive title.")
@click.option("--data-only/--bundle-viewer", default=False, show_default=True)
@click.option("--workers", type=int, default=2, show_default=True)
def cmd_pack_tracks(
    input_path: Path,
    output: Path | None,
    title: str | None,
    data_only: bool,
    workers: int,
) -> None:
    """Pack a `.gpx`, `.kml`, or `.geojson` file into a standalone read-only `personal_tracks.zim`."""
    result = build_tracks_zim(
        input_path,
        output,
        title=title,
        data_only=data_only,
        workers=workers,
    )
    click.echo(json.dumps(result, indent=2))


@main.command("build-zim-index")
@click.argument("zim_path", type=click.Path(exists=True, path_type=Path))
@click.option("--out", "-o", type=click.Path(path_type=Path), default=None, help="Output .zim.idx path.")
def cmd_build_zim_index(zim_path: Path, out: Path | None) -> None:
    """Emit a compact `<archive>.zim.idx` JSON spatial byte-offset sidecar."""
    from terrazim.zim.zim_index import build_zim_spatial_index

    payload = build_zim_spatial_index(zim_path, out)
    idx_out = out or Path(f"{zim_path}.idx")
    warning = payload.get("range_slicing_warning")
    if warning:
        click.echo(f"WARNING: {warning}", err=True)
    result: dict[str, object] = {
        "zim_path": str(zim_path),
        "idx_path": str(idx_out),
        "idx_bytes": idx_out.stat().st_size,
        "layer_kind": payload.get("layer_kind"),
        "bounds": payload.get("bounds"),
        "tile_count": payload["tile_count"],
        "compressed_tile_count": payload.get("compressed_tile_count", 0),
        "range_sliceable": payload.get("range_sliceable", False),
        "tiers": {k: len(v) for k, v in payload["tiers"].items()},
        "sha256": payload["sha256"],
    }
    if warning:
        result["warning"] = warning
    click.echo(json.dumps(result, indent=2))


@main.command("build-basemap")
@click.option(
    "--tier",
    type=click.Choice(["relief", "satellite", "hybrid"], case_sensitive=False),
    default="relief",
    show_default=True,
    help="Global basemap tier: relief (Natural Earth), satellite (EOX S2), or hybrid (Terrarium DEM + vectors).",
)
@click.option("--min-zoom", type=int, default=0, show_default=True)
@click.option("--max-zoom", type=int, default=None, help="Max raster/DEM zoom (defaults to 6).")
@click.option("--webp-quality", type=int, default=75, show_default=True)
@click.option("--workers", type=int, default=8, show_default=True)
@click.option("--dist-dir", type=click.Path(path_type=Path), default=DIST_DIR / "basemap", show_default=True)
@click.option(
    "--output",
    "-o",
    "--zim-path",
    "output",
    type=click.Path(path_type=Path),
    default=DIST_DIR / "openmapzim_world_base.zim",
    show_default=True,
)
@click.option("--cache-dir", type=click.Path(path_type=Path), default=DATA_DIR / "basemap_cache", show_default=True)
@click.option("--tiles-dir", type=click.Path(path_type=Path), default=None)
@click.option("--dem-tiles-dir", type=click.Path(path_type=Path), default=None)
@click.option("--vectors-dir", type=click.Path(path_type=Path), default=None)
@click.option(
    "--data-only/--bundle-viewer",
    default=True,
    show_default=True,
    help="Emit lightweight <4KB fallback HTML stub instead of bundling viewer/dist/.",
)
@click.option("--viewer-dir", type=click.Path(path_type=Path), default=VIEWER_DIR / "dist", show_default=True)
@click.option("--build-idx/--no-idx", default=True, show_default=True, help="Emit companion <output>.idx spatial index.")
def cmd_build_basemap(
    tier: str,
    min_zoom: int,
    max_zoom: int | None,
    webp_quality: int,
    workers: int,
    dist_dir: Path,
    output: Path,
    cache_dir: Path | None,
    tiles_dir: Path | None,
    dem_tiles_dir: Path | None,
    vectors_dir: Path | None,
    data_only: bool,
    viewer_dir: Path,
    build_idx: bool,
) -> None:
    """Build modular `--data-only` Global Base Map ZIM (`openmapzim_world_base.zim`)."""
    result = build_basemap_zim(
        tier=tier.lower(),
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        webp_quality=webp_quality,
        workers=workers,
        dist_dir=dist_dir,
        output_zim=output,
        cache_dir=cache_dir,
        tiles_dir=tiles_dir,
        dem_tiles_dir=dem_tiles_dir,
        vectors_dir=vectors_dir,
        data_only=data_only,
        viewer_dir=viewer_dir,
        build_idx=build_idx,
    )
    click.echo(json.dumps(result, indent=2))


@main.command("build-boundaries")
@click.argument("region")
@click.option(
    "--input",
    "-i",
    "inputs",
    multiple=True,
    required=False,
    help="Offline GeoJSON input path, optionally prefixed with '<adapter_id>=<path>'. Repeat for multi-tier packs.",
)
@click.option(
    "--fetch",
    is_flag=True,
    default=False,
    help="Automatically download/cache the selected open-data --adapter source before building.",
)
@click.option(
    "--cache-dir",
    type=click.Path(path_type=Path),
    default=DIST_DIR / "cache" / "boundaries",
    show_default=True,
    help="Cache directory for --fetch downloads (ETag/Last-Modified).",
)
@click.option(
    "--adapter",
    default="blm_sma",
    show_default=True,
    help="Default open-data adapter when --input omits an '<adapter_id>=' prefix.",
)
@click.option("--bbox", "bbox_raw", type=str, default=None, help="Optional w,s,e,n bbox clip override.")
@click.option("--title", type=str, default=None, help="Optional archive title.")
@click.option("--dist-dir", type=click.Path(path_type=Path), default=None, help="Optional staging directory.")
@click.option(
    "--output",
    "-o",
    "--zim-path",
    "output",
    type=click.Path(path_type=Path),
    default=None,
    help="Output .zim path (defaults to dist/nosignal_lands_<region>.zim).",
)
@click.option(
    "--data-only/--bundle-viewer",
    default=True,
    show_default=True,
    help="Emit lightweight <4KB fallback HTML stub with zero duplicate viewer bundle.",
)
@click.option("--build-idx/--no-idx", default=True, show_default=True, help="Emit companion <output>.idx sidecar.")
@click.option(
    "--strip-pii/--no-strip-pii",
    default=True,
    show_default=True,
    help="Strip residential owner names, mailing addresses, and contact PII by default.",
)
@click.option("--cell-deg", type=float, default=0.25, show_default=True, help="Spatial index grid cell size (deg).")
def cmd_build_boundaries(
    region: str,
    inputs: tuple[str, ...],
    fetch: bool,
    cache_dir: Path,
    adapter: str,
    bbox_raw: str | None,
    title: str | None,
    dist_dir: Path | None,
    output: Path | None,
    data_only: bool,
    build_idx: bool,
    strip_pii: bool,
    cell_deg: float,
) -> None:
    """Build a `--data-only` Public Lands, Open Parcels & Boundaries `.zim` (+ `.zim.idx`)."""
    from terrazim.fetch.boundaries import (
        load_and_normalize_boundaries_file,
        merge_boundary_collections,
        reject_commercial_aggregator,
    )
    from terrazim.fetch.boundaries_download import fetch_boundary_source
    from terrazim.zim.boundaries_pack import build_boundaries_zim

    parsed_bbox = _parse_bbox_arg(bbox_raw) if bbox_raw is not None else None
    resolved_inputs = list(inputs)
    if fetch:
        try:
            dl = fetch_boundary_source(adapter, cache_dir=cache_dir)
            resolved_inputs.append(f"{adapter}={dl['path']}")
        except (ValueError, KeyError) as exc:
            raise click.ClickException(str(exc)) from exc
    if not resolved_inputs:
        raise click.ClickException("Provide at least one --input <path> or pass --fetch.")

    normalized_parts: list[dict[str, Any]] = []
    try:
        reject_commercial_aggregator(adapter)
        for raw_spec in resolved_inputs:
            if "=" in raw_spec:
                src_id, path_str = raw_spec.split("=", 1)
                src_id = src_id.strip()
                in_path = Path(path_str.strip())
            else:
                src_id = adapter.strip()
                in_path = Path(raw_spec.strip())
            reject_commercial_aggregator(src_id, str(in_path))
            if not in_path.is_file():
                raise click.ClickException(f"Boundaries input file not found: {in_path}")
            normalized_parts.append(
                load_and_normalize_boundaries_file(
                    in_path,
                    source_id=src_id,
                    bbox=parsed_bbox,
                    strip_pii=strip_pii,
                )
            )
    except (ValueError, KeyError) as exc:
        raise click.ClickException(str(exc)) from exc

    merged = (
        normalized_parts[0]
        if len(normalized_parts) == 1
        else merge_boundary_collections(normalized_parts)
    )
    result = build_boundaries_zim(
        region,
        merged,
        zim_path=output,
        dist_dir=dist_dir,
        title=title,
        data_only=data_only,
        write_idx=build_idx,
        cell_deg=cell_deg,
    )
    click.echo(json.dumps(result, indent=2))


@main.command("build-ham-live")
@click.argument("region")
@click.option("--stations-json", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
@click.option("--tle-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.option("--output", "-o", "--zim-path", "output", type=click.Path(path_type=Path), default=None)
@click.option("--title", type=str, default=None)
@click.option("--build-idx/--no-idx", default=True, show_default=True)
@click.option(
    "--allow-noncommercial-or-tos",
    is_flag=True,
    default=False,
    help="Explicitly allow non-OSI program/ToS feeds (pota, sota, hearham, ad1c_cty) for personal/non-commercial builds.",
)
def cmd_build_ham_live(
    region: str,
    stations_json: Path,
    tle_file: Path | None,
    output: Path | None,
    title: str | None,
    build_idx: bool,
    allow_noncommercial_or_tos: bool,
) -> None:
    """Build `--data-only` `ham_live_<region>.zim` (+ `.zim.idx`)."""
    from terrazim.fetch.ham_feeds import parse_celestrak_tle_text, validate_ham_source
    from terrazim.zim.ham_pack import build_ham_live_zim

    raw = json.loads(stations_json.read_text(encoding="utf-8"))
    stations = raw.get("stations", raw) if isinstance(raw, dict) else raw
    try:
        for st in stations:
            if isinstance(st, dict) and st.get("source"):
                validate_ham_source(
                    str(st["source"]),
                    allow_noncommercial_or_tos=allow_noncommercial_or_tos,
                )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    sats: list[dict[str, Any]] = []
    tps: list[dict[str, Any]] = []
    if tle_file is not None:
        sats, tps = parse_celestrak_tle_text(tle_file.read_text(encoding="utf-8"))
    try:
        res = build_ham_live_zim(
            region,
            list(stations),
            satellites=sats,
            transponders=tps,
            zim_path=output,
            title=title,
            write_idx=build_idx,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


@main.command("build-ham-callsigns")
@click.argument("region")
@click.option("--callsigns-json", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
@click.option("--output", "-o", "--zim-path", "output", type=click.Path(path_type=Path), default=None)
@click.option("--title", type=str, default=None)
@click.option("--workers", type=int, default=2, show_default=True)
def cmd_build_ham_callsigns(
    region: str,
    callsigns_json: Path,
    output: Path | None,
    title: str | None,
    workers: int,
) -> None:
    """Build prefix-sharded `--data-only` `ham_callsigns_<region>.zim`."""
    from terrazim.zim.ham_pack import build_ham_callsigns_zim

    raw = json.loads(callsigns_json.read_text(encoding="utf-8"))
    rows = raw.get("callsigns", raw) if isinstance(raw, dict) else raw
    try:
        res = build_ham_callsigns_zim(region, list(rows), zim_path=output, title=title, workers=workers)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


@main.command("build-ham-static")
@click.argument("region")
@click.option("--stations-json", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
@click.option("--cty-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.option("--output", "-o", "--zim-path", "output", type=click.Path(path_type=Path), default=None)
@click.option("--title", type=str, default=None)
@click.option("--build-idx/--no-idx", default=True, show_default=True)
@click.option(
    "--allow-noncommercial-or-tos",
    is_flag=True,
    default=False,
    help="Explicitly allow non-OSI program/ToS feeds (pota, sota, hearham, ad1c_cty) for personal/non-commercial builds.",
)
def cmd_build_ham_static(
    region: str,
    stations_json: Path,
    cty_file: Path | None,
    output: Path | None,
    title: str | None,
    build_idx: bool,
    allow_noncommercial_or_tos: bool,
) -> None:
    """Build `--data-only` `ham_static_<region>.zim`."""
    from terrazim.fetch.ham_feeds import parse_ad1c_cty_dat, validate_ham_source
    from terrazim.zim.ham_pack import build_ham_static_zim

    raw = json.loads(stations_json.read_text(encoding="utf-8"))
    stations = raw.get("stations", raw) if isinstance(raw, dict) else raw
    try:
        for st in stations:
            if isinstance(st, dict) and st.get("source"):
                validate_ham_source(
                    str(st["source"]),
                    allow_noncommercial_or_tos=allow_noncommercial_or_tos,
                )
        if cty_file is not None:
            validate_ham_source("ad1c_cty", allow_noncommercial_or_tos=allow_noncommercial_or_tos)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    cty_entities = parse_ad1c_cty_dat(cty_file.read_text(encoding="utf-8")) if cty_file else []
    try:
        res = build_ham_static_zim(
            region,
            list(stations),
            cty_entities=cty_entities,
            zim_path=output,
            title=title,
            write_idx=build_idx,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


@main.command("build-rf-clutter")
@click.argument("region")
@click.option("--clutter-json", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.option("--from-worldcover", is_flag=True, default=False, help="Fetch/tile ESA WorldCover 2021 (10 m) COGs.")
@click.option("--source-id", default="nlcd", show_default=True)
@click.option("--min-zoom", type=int, default=6, show_default=True)
@click.option("--max-zoom", type=int, default=13, show_default=True)
@click.option("--workers", type=int, default=8, show_default=True)
@click.option(
    "--cache-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("data/worldcover-cache"),
    show_default=True,
)
@click.option("--skip-existing", is_flag=True, default=False, help="Skip if output .zim and .zim.idx already exist.")
@click.option("--output", "-o", "--zim-path", "output", type=click.Path(path_type=Path), default=None)
@click.option("--build-idx/--no-idx", default=True, show_default=True)
def cmd_build_rf_clutter(
    region: str,
    clutter_json: Path | None,
    from_worldcover: bool,
    source_id: str,
    min_zoom: int,
    max_zoom: int,
    workers: int,
    cache_dir: Path,
    skip_existing: bool,
    output: Path | None,
    build_idx: bool,
) -> None:
    """Build `--data-only` `rf_clutter_<region>.zim` (+ `.zim.idx`) 4-bit clutter class tiles."""
    if from_worldcover:
        from terrazim.config import DIST_DIR
        from terrazim.fetch.landcover import build_worldcover_region_zim

        slug = region.strip().lower().replace("_", "-")
        slug_under = slug.replace("-", "_")
        out_zim = Path(output) if output is not None else (DIST_DIR / f"nosignal_landcover_{slug_under}.zim")
        idx_path = Path(f"{out_zim}.idx")
        if skip_existing and out_zim.is_file() and out_zim.stat().st_size > 0 and (not build_idx or idx_path.is_file()):
            click.echo(json.dumps({"region": slug, "zim_path": str(out_zim), "skipped": True}, indent=2))
            return

        def _prog(done: int, total: int, emitted: int) -> None:
            click.echo(f"[rf-clutter:{slug}] blocks {done}/{total} tiles={emitted}", err=True)

        try:
            res = build_worldcover_region_zim(
                slug,
                cache_dir=cache_dir,
                zim_path=out_zim,
                min_zoom=min_zoom,
                max_zoom=max_zoom,
                workers=workers,
                write_idx=build_idx,
                progress_cb=_prog,
            )
        except (ValueError, KeyError, RuntimeError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, indent=2))
        return

    if clutter_json is None:
        raise click.ClickException("Provide either --clutter-json <file> or --from-worldcover.")

    import numpy as np
    from terrazim.zim.ham_pack import build_rf_clutter_zim

    raw = json.loads(clutter_json.read_text(encoding="utf-8"))
    tiles: dict[tuple[int, int, int], Any] = {}
    for key, matrix in (raw.get("tiles") or {}).items():
        z_s, x_s, y_s = key.split("/")
        tiles[(int(z_s), int(x_s), int(y_s))] = np.asarray(matrix, dtype=np.uint8)
    try:
        res = build_rf_clutter_zim(
            region,
            tiles,
            bounds=raw.get("bounds"),
            source_id=source_id,
            zim_path=output,
            write_idx=build_idx,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


@main.command("build-rf-clutter-wave")
@click.option(
    "--wave",
    default="north-america",
    show_default=True,
    help="Wave name: pilot, conus-states, us-all, canada, north-america, conus.",
)
@click.option("--regions", default=None, help="Explicit comma-separated region slugs (overrides --wave).")
@click.option("--min-zoom", type=int, default=6, show_default=True)
@click.option("--max-zoom", type=int, default=13, show_default=True)
@click.option("--parallel-regions", type=int, default=4, show_default=True)
@click.option("--workers-per-region", type=int, default=8, show_default=True)
@click.option("--download-workers", type=int, default=24, show_default=True)
@click.option(
    "--cache-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("data/worldcover-cache"),
    show_default=True,
)
@click.option(
    "--out-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("dist/rf-clutter"),
    show_default=True,
)
@click.option("--skip-existing", is_flag=True, default=True, show_default=True)
@click.option("--no-skip-existing", is_flag=True, default=False)
@click.option("--summary-json", type=click.Path(path_type=Path), default=None)
def cmd_build_rf_clutter_wave(
    wave: str,
    regions: str | None,
    min_zoom: int,
    max_zoom: int,
    parallel_regions: int,
    workers_per_region: int,
    download_workers: int,
    cache_dir: Path,
    out_dir: Path,
    skip_existing: bool,
    no_skip_existing: bool,
    summary_json: Path | None,
) -> None:
    """Download ESA WorldCover COGs once and build a full wave of `rf_clutter_<region>.zim` packs."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import os
    import subprocess
    import sys
    import time

    from libzim.reader import Archive

    from terrazim.fetch.landcover import (
        bbox_area_approx_km2,
        ensure_worldcover_cogs,
        resolve_landcover_wave,
        worldcover_tile_keys_for_bbox,
    )
    from terrazim.regions import REGIONS

    t_start = time.monotonic()
    do_skip = skip_existing and not no_skip_existing
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    if regions:
        slugs = [s.strip().lower().replace("_", "-") for s in regions.split(",") if s.strip()]
    else:
        slugs = resolve_landcover_wave(wave)

    missing_slugs = [s for s in slugs if s not in REGIONS]
    if missing_slugs:
        raise click.ClickException(f"Unknown region slug(s): {', '.join(missing_slugs)}")

    # Sort largest-area-first (LPT) so long poles start immediately.
    slugs = sorted(slugs, key=lambda s: bbox_area_approx_km2(REGIONS[s].bbox), reverse=True)

    all_keys: set[str] = set()
    for s in slugs:
        all_keys.update(worldcover_tile_keys_for_bbox(REGIONS[s].bbox))

    click.echo(
        f"[wave] regions={len(slugs)} zoom=z{min_zoom}-z{max_zoom} "
        f"parallel={parallel_regions}x{workers_per_region} unique_cogs={len(all_keys)}",
        err=True,
    )

    t_dl = time.monotonic()

    def _dl_prog(done: int, total: int, key: str, status: str) -> None:
        click.echo(f"[download] {done}/{total} ({key}: {status})", err=True)

    cog_map = ensure_worldcover_cogs(
        sorted(all_keys),
        cache_dir,
        max_workers=download_workers,
        progress_cb=_dl_prog,
    )
    present_cogs = sum(1 for v in cog_map.values() if v is not None)
    missing_cogs = len(cog_map) - present_cogs
    dl_secs = round(time.monotonic() - t_dl, 2)
    click.echo(
        f"[download] done in {dl_secs}s: {present_cogs} present, {missing_cogs} ocean/missing",
        err=True,
    )

    def _run_one(slug: str) -> dict[str, Any]:
        slug_under = slug.replace("-", "_")
        out_zim = out_dir / f"nosignal_landcover_{slug_under}.zim"
        idx_path = Path(f"{out_zim}.idx")
        if do_skip and out_zim.is_file() and out_zim.stat().st_size > 0 and idx_path.is_file():
            arch = Archive(str(out_zim))
            if arch.check():
                idx_obj = json.loads(idx_path.read_text(encoding="utf-8"))
                return {
                    "region": slug,
                    "status": "skipped",
                    "zim_path": str(out_zim),
                    "zim_bytes": out_zim.stat().st_size,
                    "idx_bytes": idx_path.stat().st_size,
                    "idx_tile_count": int(idx_obj.get("tile_count", 0)),
                    "verified": True,
                }

        cmd = [
            sys.executable,
            "-m",
            "terrazim.cli",
            "build-rf-clutter",
            slug,
            "--from-worldcover",
            "--min-zoom",
            str(min_zoom),
            "--max-zoom",
            str(max_zoom),
            "--workers",
            str(workers_per_region),
            "--cache-dir",
            str(cache_dir),
            "-o",
            str(out_zim),
        ]
        env = dict(os.environ)
        env["OMP_NUM_THREADS"] = "1"
        env["GDAL_NUM_THREADS"] = "1"
        env["OPENBLAS_NUM_THREADS"] = "1"
        env["MKL_NUM_THREADS"] = "1"
        env["NUMEXPR_NUM_THREADS"] = "1"

        t0 = time.monotonic()
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
        elapsed = round(time.monotonic() - t0, 2)
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "")[-1200:]
            return {
                "region": slug,
                "status": "failed",
                "returncode": proc.returncode,
                "wall_clock_seconds": elapsed,
                "error": err_tail,
                "verified": False,
            }

        try:
            out_txt = proc.stdout.strip()
            brace = out_txt.find("{")
            payload = json.loads(out_txt[brace:] if brace >= 0 else out_txt)
        except Exception:
            payload = {}

        verified = False
        if out_zim.is_file() and idx_path.is_file():
            verified = bool(Archive(str(out_zim)).check())
        return {
            **payload,
            "region": slug,
            "status": "built" if verified else "verify_failed",
            "zim_path": str(out_zim),
            "zim_bytes": out_zim.stat().st_size if out_zim.is_file() else 0,
            "idx_bytes": idx_path.stat().st_size if idx_path.is_file() else 0,
            "wall_clock_seconds": elapsed,
            "verified": verified,
        }

    results: list[dict[str, Any]] = []
    completed = 0
    total = len(slugs)
    eff_par = max(1, min(int(parallel_regions), total))
    with ThreadPoolExecutor(max_workers=eff_par) as pool:
        futs = {pool.submit(_run_one, s): s for s in slugs}
        for fut in as_completed(futs):
            res = fut.result()
            results.append(res)
            completed += 1
            mb = res.get("zim_bytes", 0) / (1024 * 1024)
            click.echo(
                f"[wave] {completed}/{total} {res['region']}: {res['status']} "
                f"tiles={res.get('tile_count', res.get('idx_tile_count', 0))} "
                f"size={mb:.1f}MB t={res.get('wall_clock_seconds', 0)}s",
                err=True,
            )

    results_sorted = sorted(results, key=lambda r: r["region"])
    failed = [r for r in results_sorted if not r.get("verified")]
    summary = {
        "wave": "custom" if regions else wave,
        "min_zoom": min_zoom,
        "max_zoom": max_zoom,
        "total_regions": total,
        "verified": total - len(failed),
        "failed": len(failed),
        "cogs_present": present_cogs,
        "cogs_missing": missing_cogs,
        "download_seconds": dl_secs,
        "total_wall_clock_seconds": round(time.monotonic() - t_start, 2),
        "total_zim_bytes": sum(int(r.get("zim_bytes", 0)) for r in results_sorted),
        "total_idx_bytes": sum(int(r.get("idx_bytes", 0)) for r in results_sorted),
        "total_tiles": sum(int(r.get("tile_count", r.get("idx_tile_count", 0))) for r in results_sorted),
        "total_aliased_tiles": sum(int(r.get("aliased_tiles", 0)) for r in results_sorted),
        "regions": results_sorted,
    }
    sum_path = summary_json if summary_json is not None else (out_dir / f"{wave.replace('-', '_')}_landcover_summary.json")
    sum_path.parent.mkdir(parents=True, exist_ok=True)
    sum_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    click.echo(json.dumps({k: v for k, v in summary.items() if k != "regions"}, indent=2))
    if failed:
        raise click.ClickException(f"{len(failed)} region(s) failed verification; see {sum_path}")


@main.command("pack-ham-ui")
@click.option(
    "--viewer-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=VIEWER_DIR / "dist-ham",
    show_default=True,
)
@click.option(
    "--profile",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=VIEWER_DIR / "src" / "ui_profiles" / "ham_field.json",
    show_default=True,
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    default=DIST_DIR / "nosignal_ui_ham.zim",
    show_default=True,
)
@click.option("--workers", type=int, default=4, show_default=True)
def cmd_pack_ham_ui(viewer_dir: Path, profile: Path, output: Path, workers: int) -> None:
    """Pack standalone `nosignal_ui_ham.zim` (< 2.0 MB) HAM-UI archive."""
    from terrazim.zim.ham_pack import pack_ham_ui_zim

    res = pack_ham_ui_zim(viewer_dir=viewer_dir, profile_path=profile, output_path=output, workers=workers)
    click.echo(json.dumps(res, indent=2))


@main.command("pack-topo-ui")
@click.option(
    "--viewer-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=VIEWER_DIR / "dist-topo",
    show_default=True,
)
@click.option(
    "--profile",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=VIEWER_DIR / "src" / "ui_profiles" / "topo_2d.json",
    show_default=True,
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    default=DIST_DIR / "nosignal_ui_topo.zim",
    show_default=True,
)
@click.option("--workers", type=int, default=4, show_default=True)
def cmd_pack_topo_ui(viewer_dir: Path, profile: Path, output: Path, workers: int) -> None:
    """Pack standalone `nosignal_ui_topo.zim` (< 2.0 MB) flat 2D Topo UI archive."""
    from terrazim.zim.ui_pack import pack_topo_ui_zim

    res = pack_topo_ui_zim(viewer_dir=viewer_dir, profile_path=profile, output_path=output, workers=workers)
    click.echo(json.dumps(res, indent=2))


@main.command("pack-drive-ui")
@click.option(
    "--viewer-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=VIEWER_DIR / "dist-drive",
    show_default=True,
)
@click.option(
    "--profile",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=VIEWER_DIR / "src" / "ui_profiles" / "drive_nav.json",
    show_default=True,
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    default=DIST_DIR / "nosignal_ui_drive.zim",
    show_default=True,
)
@click.option("--workers", type=int, default=4, show_default=True)
def cmd_pack_drive_ui(viewer_dir: Path, profile: Path, output: Path, workers: int) -> None:
    """Pack standalone `nosignal_ui_drive.zim` (< 2.0 MB) Driving Turn-by-Turn UI archive."""
    from terrazim.zim.ui_pack import pack_drive_ui_zim

    res = pack_drive_ui_zim(viewer_dir=viewer_dir, profile_path=profile, output_path=output, workers=workers)
    click.echo(json.dumps(res, indent=2))


@main.command("ham-batch")
@click.option("--stations-json", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
@click.option("--callsigns-json", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
@click.option("--output-dir", "-o", type=click.Path(path_type=Path), default=DIST_DIR / "ham_batch", show_default=True)
@click.option("--version", default="2026-12-18", show_default=True)
@click.option("--sequence", type=int, default=1, show_default=True)
def cmd_ham_batch(
    stations_json: Path,
    callsigns_json: Path,
    output_dir: Path,
    version: str,
    sequence: int,
) -> None:
    """Run CPU-only HamZIM SQLite (`R*Tree` + `FTS5`) & Ed25519 batch pipeline."""
    from terrazim.fetch.ham_batch import run_ham_batch

    st_raw = json.loads(stations_json.read_text(encoding="utf-8"))
    cs_raw = json.loads(callsigns_json.read_text(encoding="utf-8"))
    stations = st_raw.get("stations", st_raw) if isinstance(st_raw, dict) else st_raw
    callsigns = cs_raw.get("callsigns", cs_raw) if isinstance(cs_raw, dict) else cs_raw
    try:
        res = run_ham_batch(
            output_dir,
            list(stations),
            list(callsigns),
            version=version,
            sequence=sequence,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


@main.command("build-pois-zim")
@click.argument("region")
@click.option("--pois-json", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
@click.option(
    "--pack-kind",
    type=click.Choice(["core", "osm"], case_sensitive=False),
    default="core",
    show_default=True,
)
@click.option("--version", default="2026-12", show_default=True)
@click.option("--output", "-o", "--zim-path", "output", type=click.Path(path_type=Path), default=None)
@click.option("--title", type=str, default=None)
@click.option("--mvt/--no-mvt", "emit_mvt", default=True, show_default=True)
@click.option("--build-idx/--no-idx", "write_idx", default=True, show_default=True)
def cmd_build_pois_zim(
    region: str,
    pois_json: Path,
    pack_kind: str,
    version: str,
    output: Path | None,
    title: str | None,
    emit_mvt: bool,
    write_idx: bool,
) -> None:
    """Build `--data-only` `nosignal_pois_{core|osm}_<region>.zim` (+ `.zim.idx`)."""
    from terrazim.zim.pois_pack import build_pois_zim

    raw = json.loads(pois_json.read_text(encoding="utf-8"))
    rows = raw.get("pois", raw) if isinstance(raw, dict) else raw
    try:
        res = build_pois_zim(
            region,
            list(rows),
            pack_kind=pack_kind.lower(),
            version=version,
            zim_path=output,
            title=title,
            emit_mvt=emit_mvt,
            write_idx=write_idx,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


@main.command("poi-batch")
@click.option("--pois-json", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
@click.option(
    "--pack-kind",
    type=click.Choice(["core", "osm"], case_sensitive=False),
    default="core",
    show_default=True,
)
@click.option("--output-dir", "-o", type=click.Path(path_type=Path), default=DIST_DIR / "poi_batch", show_default=True)
@click.option("--version", default="2026-12", show_default=True)
@click.option("--sequence", type=int, default=1, show_default=True)
def cmd_poi_batch(
    pois_json: Path,
    pack_kind: str,
    output_dir: Path,
    version: str,
    sequence: int,
) -> None:
    """Run CPU-only POI SQLite (`R*Tree` + `FTS5`) & Ed25519 `.poidelta.json.gz` batch pipeline."""
    from terrazim.zim.pois_pack import run_poi_batch

    raw = json.loads(pois_json.read_text(encoding="utf-8"))
    rows = raw.get("pois", raw) if isinstance(raw, dict) else raw
    try:
        res = run_poi_batch(
            output_dir,
            list(rows),
            pack_kind=pack_kind.lower(),
            version=version,
            sequence=sequence,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


@main.command("export-garmin-kmz")
@click.option("--bbox", "bbox_raw", type=str, required=True, help="WGS84 bounding box 'west,south,east,north'.")
@click.option("--output", "-o", type=click.Path(path_type=Path), default=None, help="Output .kmz file path.")
@click.option(
    "--profile",
    type=click.Choice(["watch", "handheld"], case_sensitive=False),
    default="watch",
    show_default=True,
    help="Target Garmin device profile (watch: 100 tiles, handheld: 500 tiles).",
)
@click.option(
    "--mode",
    type=click.Choice(["hillshade", "slope", "imagery", "satellite"], case_sensitive=False),
    default="hillshade",
    show_default=True,
    help="Map render mode.",
)
@click.option("--zoom", type=int, default=13, show_default=True, help="Requested zoom level (auto-downscales to fit).")
@click.option("--draw-order", type=int, default=50, show_default=True, help="KML DrawOrder (0-100).")
@click.option("--tile-px", type=int, default=512, show_default=True, help="Tile pixel size (capped at 1024).")
@click.option("--quality", type=int, default=85, show_default=True, help="Baseline JPEG quality (1-95).")
@click.option("--tiles-dir", type=click.Path(path_type=Path), default=PILOT_TILES_DIR, show_default=True)
@click.option("--imagery-dir", type=click.Path(path_type=Path), default=None)
@click.option("--zim", "zim_path", type=click.Path(exists=True, path_type=Path), default=None)
@click.option("--mission-name", default="NoSignalMaps Garmin Custom Map", show_default=True)
@click.option("--estimate-only", is_flag=True, help="Print budget estimate JSON without writing .kmz.")
def cmd_export_garmin_kmz(
    bbox_raw: str,
    output: Path | None,
    profile: str,
    mode: str,
    zoom: int,
    draw_order: int,
    tile_px: int,
    quality: int,
    tiles_dir: Path,
    imagery_dir: Path | None,
    zim_path: Path | None,
    mission_name: str,
    estimate_only: bool,
) -> None:
    """Export a Garmin Custom Maps `.kmz` (copy to `GARMIN/CustomMaps/`)."""
    from terrazim.mission.garmin_kmz import estimate_garmin_kmz, export_garmin_kmz

    bbox = list(_parse_bbox_arg(bbox_raw))
    try:
        if estimate_only:
            res = estimate_garmin_kmz(
                bbox,
                profile=profile,
                mode=mode,
                requested_zoom=zoom,
                draw_order=draw_order,
                tile_px=tile_px,
                jpeg_quality=quality,
                tiles_dir=tiles_dir,
                zim_path=zim_path,
            )
            click.echo(json.dumps(res, indent=2))
            return
        if output is None:
            raise click.UsageError("Option '--output' / '-o' is required unless '--estimate-only' is set.")
        res = export_garmin_kmz(
            bbox,
            output,
            profile=profile,
            mode=mode,
            requested_zoom=zoom,
            draw_order=draw_order,
            tile_px=tile_px,
            jpeg_quality=quality,
            mission_name=mission_name,
            tiles_dir=tiles_dir,
            imagery_dir=imagery_dir,
            zim_path=zim_path,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


def _discover_optimize_region_slug(zim_path: Path, layer: str) -> str | None:
    """Infer canonical region slug from a production `.zim` filename."""
    import re

    stem = zim_path.stem
    prefixes = (
        ("terrazim_", ("terrain", "all")),
        ("nosignal_imagery_", ("imagery", "all")),
        ("nosignal_landcover_", ("landcover", "all")),
        ("rf_clutter_", ("landcover", "all")),
        ("nosignal_marine_bathy_", ("marine_bathy", "all")),
    )
    for prefix, allowed_layers in prefixes:
        if stem.startswith(prefix) and layer in allowed_layers:
            rest = stem[len(prefix) :]
            # Strip trailing _z<N>_YYYY-MM or _YYYY-MM suffixes if present
            rest = re.sub(r"_z\d+_\d{4}-\d{2}$", "", rest)
            rest = re.sub(r"_\d{4}-\d{2}$", "", rest)
            rest = re.sub(r"_opt$", "", rest)
            return rest.replace("_", "-")
    return None


@main.command("optimize-pack")
@click.argument("input_zim", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("-o", "--output", "output_zim", type=click.Path(dir_okay=False, path_type=Path), default=None)
@click.option("--region", "region_slug", required=True, help="Canonical region slug (e.g. us-co, us-nc).")
@click.option("--polygon-source", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.option("--halo-tiles", type=int, default=2, show_default=True)
@click.option("--shard-grid-zoom", type=click.Choice(["5", "6"]), default=None)
@click.option(
    "--terrain-codec",
    type=click.Choice(["keep", "webp_lossless_m4_q90", "webp_lossless_m5_q95", "webp_lossless_m6_q100", "oxipng"]),
    default="keep",
    show_default=True,
)
@click.option(
    "--landcover-codec",
    type=click.Choice(["keep", "png_indexed4", "png_indexed4_oxipng", "png_indexed4_oxipng_max", "webp_lossless_m6"]),
    default="keep",
    show_default=True,
)
@click.option("--min-codec-gain-pct", type=float, default=0.0, show_default=True)
@click.option("--strip-coarse-z-below", type=int, default=None)
@click.option("--quantize-non-lidar-z15-m", type=float, default=None)
@click.option("--lidar-mask-dir", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None)
@click.option("--build-idx/--no-idx", default=True, show_default=True)
@click.option("--supersedes", default=None, help="Previous pack ID for nosignal.catalog.v1.")
@click.option("--report-json", type=click.Path(dir_okay=False, path_type=Path), default=None)
@click.option("--workers", type=int, default=4, show_default=True)
@click.option("--dry-run", is_flag=True, help="Compute report without writing output files.")
def cmd_optimize_pack(
    input_zim: Path,
    output_zim: Path | None,
    region_slug: str,
    polygon_source: Path | None,
    halo_tiles: int,
    shard_grid_zoom: str | None,
    terrain_codec: str,
    landcover_codec: str,
    min_codec_gain_pct: float,
    strip_coarse_z_below: int | None,
    quantize_non_lidar_z15_m: float | None,
    lidar_mask_dir: Path | None,
    build_idx: bool,
    supersedes: str | None,
    report_json: Path | None,
    workers: int,
    dry_run: bool,
) -> None:
    """Zero-rerender polygon-clip and lossless codec repack for a single `.zim` archive."""
    from terrazim.optimize.clip import load_region_polygon
    from terrazim.optimize.repack import repack_zim_polygon_clip

    if output_zim is None and not dry_run:
        raise click.UsageError("Option '--output' / '-o' is required unless '--dry-run' is set.")
    if quantize_non_lidar_z15_m is not None and lidar_mask_dir is None:
        raise click.ClickException("--lidar-mask-dir is required when --quantize-non-lidar-z15-m is set.")

    dst_zim = output_zim if output_zim is not None else input_zim.with_name(f"{input_zim.stem}_opt.zim")
    polygon_geom = load_region_polygon(region_slug, polygon_source=polygon_source) if polygon_source is not None else None
    try:
        report = repack_zim_polygon_clip(
            input_zim,
            dst_zim,
            region_slug=region_slug,
            polygon_geom=polygon_geom,
            halo_tiles=halo_tiles,
            terrain_codec=terrain_codec,
            landcover_codec=landcover_codec,
            strip_coarse_z_below=strip_coarse_z_below,
            quantize_non_lidar_z15_m=quantize_non_lidar_z15_m,
            lidar_mask_by_tile=None,
            emit_idx=build_idx,
            compute_blake3=not dry_run,
            dry_run=dry_run,
            workers=workers,
            supersedes=supersedes,
            min_codec_gain_pct=min_codec_gain_pct,
        )
    except (ValueError, FileNotFoundError, KeyError) as exc:
        raise click.ClickException(str(exc)) from exc

    if shard_grid_zoom is not None:
        report["options"]["shard_grid_zoom"] = int(shard_grid_zoom)

    text = json.dumps(report, indent=2)
    if report_json is not None and not dry_run:
        report_json.parent.mkdir(parents=True, exist_ok=True)
        report_json.write_text(text + "\n", encoding="utf-8")
    click.echo(text)


@main.command("optimize-wave")
@click.option("--input-dir", type=click.Path(exists=True, file_okay=False, path_type=Path), required=True)
@click.option("--output-dir", type=click.Path(file_okay=False, path_type=Path), required=True)
@click.option(
    "--layer",
    type=click.Choice(["terrain", "imagery", "landcover", "marine_bathy", "all"]),
    default="all",
    show_default=True,
)
@click.option("--regions", default=None, help="Comma-separated region slugs (default: all matching).")
@click.option("--polygon-source", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.option("--halo-tiles", type=int, default=2, show_default=True)
@click.option("--shard-grid-zoom", type=click.Choice(["5", "6"]), default=None)
@click.option(
    "--terrain-codec",
    type=click.Choice(["keep", "webp_lossless_m4_q90", "webp_lossless_m5_q95", "webp_lossless_m6_q100", "oxipng"]),
    default="keep",
    show_default=True,
)
@click.option(
    "--landcover-codec",
    type=click.Choice(["keep", "png_indexed4", "png_indexed4_oxipng", "png_indexed4_oxipng_max", "webp_lossless_m6"]),
    default="keep",
    show_default=True,
)
@click.option("--min-codec-gain-pct", type=float, default=0.0, show_default=True)
@click.option("--strip-coarse-z-below", type=int, default=None)
@click.option("--quantize-non-lidar-z15-m", type=float, default=None)
@click.option("--lidar-mask-dir", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None)
@click.option("--build-idx/--no-idx", default=True, show_default=True)
@click.option("--parallel-packs", type=int, default=2, show_default=True)
@click.option("--workers-per-pack", type=int, default=4, show_default=True)
@click.option("--summary-json", type=click.Path(dir_okay=False, path_type=Path), default=None)
@click.option("--dry-run", is_flag=True, help="Plan optimization wave without writing files.")
def cmd_optimize_wave(
    input_dir: Path,
    output_dir: Path,
    layer: str,
    regions: str | None,
    polygon_source: Path | None,
    halo_tiles: int,
    shard_grid_zoom: str | None,
    terrain_codec: str,
    landcover_codec: str,
    min_codec_gain_pct: float,
    strip_coarse_z_below: int | None,
    quantize_non_lidar_z15_m: float | None,
    lidar_mask_dir: Path | None,
    build_idx: bool,
    parallel_packs: int,
    workers_per_pack: int,
    summary_json: Path | None,
    dry_run: bool,
) -> None:
    """Batch-repack matching `.zim` packs concurrently (LPT largest-first scheduling)."""
    from concurrent.futures import ThreadPoolExecutor

    from terrazim.optimize.clip import load_region_polygon
    from terrazim.optimize.repack import repack_zim_polygon_clip

    if quantize_non_lidar_z15_m is not None and lidar_mask_dir is None:
        raise click.ClickException("--lidar-mask-dir is required when --quantize-non-lidar-z15-m is set.")

    wanted = (
        {r.strip().lower() for r in regions.split(",") if r.strip()}
        if regions
        else None
    )

    jobs: list[tuple[Path, str, int]] = []
    for p in sorted(input_dir.glob("*.zim")):
        slug = _discover_optimize_region_slug(p, layer)
        if slug is None:
            continue
        if wanted is not None and slug not in wanted:
            continue
        jobs.append((p, slug, p.stat().st_size))

    # Longest Processing Time first (largest packs start immediately)
    jobs.sort(key=lambda item: item[2], reverse=True)

    def _run_one(item: tuple[Path, str, int]) -> dict[str, Any]:
        src_path, slug, _sz = item
        poly = load_region_polygon(slug, polygon_source=polygon_source) if polygon_source is not None else None
        dst_path = output_dir / src_path.name
        rep = repack_zim_polygon_clip(
            src_path,
            dst_path,
            region_slug=slug,
            polygon_geom=poly,
            halo_tiles=halo_tiles,
            terrain_codec=terrain_codec,
            landcover_codec=landcover_codec,
            strip_coarse_z_below=strip_coarse_z_below,
            quantize_non_lidar_z15_m=quantize_non_lidar_z15_m,
            lidar_mask_by_tile=None,
            emit_idx=build_idx,
            compute_blake3=not dry_run,
            dry_run=dry_run,
            workers=workers_per_pack,
            min_codec_gain_pct=min_codec_gain_pct,
        )
        if shard_grid_zoom is not None:
            rep["options"]["shard_grid_zoom"] = int(shard_grid_zoom)
        return rep

    reports: list[dict[str, Any]] = []
    if jobs:
        with ThreadPoolExecutor(max_workers=max(1, parallel_packs)) as ex:
            reports = list(ex.map(_run_one, jobs))

    summary = {
        "schema": "nosignal.optimize-wave.v1",
        "layer": layer,
        "dry_run": dry_run,
        "pack_count": len(reports),
        "total_src_bytes": sum(int(r["bytes"]["src_zim_bytes"]) for r in reports),
        "total_dst_bytes": sum(int(r["bytes"]["dst_zim_bytes"]) for r in reports),
        "total_bytes_saved": sum(int(r["bytes"]["bytes_saved"]) for r in reports),
        "packs": reports,
    }
    text = json.dumps(summary, indent=2)
    if summary_json is not None and not dry_run:
        summary_json.parent.mkdir(parents=True, exist_ok=True)
        summary_json.write_text(text + "\n", encoding="utf-8")
    click.echo(text)


@main.command("benchmark-pack")
@click.argument("input_zim", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--region", "region_slug", required=True, help="Canonical region slug (e.g. us-co, us-nc).")
@click.option("--work-dir", type=click.Path(file_okay=False, path_type=Path), required=True)
@click.option("--polygon-source", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.option("--halo-tiles", type=int, default=2, show_default=True)
@click.option(
    "--terrain-codec",
    "terrain_codecs",
    multiple=True,
    default=("keep", "webp_lossless_m4_q90", "webp_lossless_m6_q100"),
    show_default=True,
)
@click.option(
    "--landcover-codec",
    "landcover_codecs",
    multiple=True,
    default=("keep", "png_indexed4", "png_indexed4_oxipng", "webp_lossless_m6"),
    show_default=True,
)
@click.option("--strip-coarse-z-below", type=int, default=None)
@click.option("--workers", type=int, default=4, show_default=True)
@click.option("--output-json", type=click.Path(dir_okay=False, path_type=Path), default=None)
@click.option("--dry-run", is_flag=True, help="Emit candidate benchmark matrix without re-encoding.")
def cmd_benchmark_pack(
    input_zim: Path,
    region_slug: str,
    work_dir: Path,
    polygon_source: Path | None,
    halo_tiles: int,
    terrain_codecs: tuple[str, ...],
    landcover_codecs: tuple[str, ...],
    strip_coarse_z_below: int | None,
    workers: int,
    output_json: Path | None,
    dry_run: bool,
) -> None:
    """Run non-destructive single-state clip/codec benchmark and project corpus runtime."""
    from datetime import datetime, timezone

    from terrazim.optimize.benchmark import OPTIMIZE_BENCHMARK_SCHEMA, benchmark_pack
    from terrazim.optimize.clip import load_region_polygon

    if dry_run:
        payload = {
            "schema": OPTIMIZE_BENCHMARK_SCHEMA,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "region": region_slug,
            "src_zim": input_zim.name,
            "dry_run": True,
            "baseline_bytes": input_zim.stat().st_size,
            "baseline_tile_count": 0,
            "workers": int(workers),
            "variants": [
                {
                    "name": f"clip_h{halo_tiles}_{tc}",
                    "halo_tiles": halo_tiles,
                    "terrain_codec": tc,
                    "landcover_codec": "keep",
                    "strip_coarse_z_below": strip_coarse_z_below,
                }
                for tc in terrain_codecs
            ],
            "projection": {
                "corpus_tile_count": 39_445_385,
                "corpus_disk_bytes": 587_378_000_000,
                "recommended_variant": f"clip_h{halo_tiles}_{terrain_codecs[0]}",
                "projected_corpus_bytes": 0,
                "projected_savings_bytes": 0,
                "projected_wall_clock_hours": 0.0,
            },
        }
        click.echo(json.dumps(payload, indent=2))
        return

    polygon_geom = load_region_polygon(region_slug, polygon_source=polygon_source) if polygon_source is not None else None
    try:
        payload = benchmark_pack(
            input_zim,
            region_slug=region_slug,
            work_dir=work_dir,
            polygon_geom=polygon_geom,
            halo_tiles=halo_tiles,
            terrain_codecs=tuple(terrain_codecs),
            landcover_codecs=tuple(landcover_codecs),
            strip_coarse_z_below=strip_coarse_z_below,
            workers=workers,
        )
    except (ValueError, FileNotFoundError, KeyError) as exc:
        raise click.ClickException(str(exc)) from exc

    text = json.dumps(payload, indent=2)
    if output_json is not None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(text + "\n", encoding="utf-8")
    click.echo(text)


@main.command("uhd-manifest")
@click.option("--pack", "pack_arg", required=True, help="UHD pack id (or 'all' for all 27 staged packs).")
@click.option("--out-dir", type=click.Path(file_okay=False, path_type=Path), required=True)
def cmd_uhd_manifest(pack_arg: str, out_dir: Path) -> None:
    """Pre-fetch & validate static USGS 3DEP 1m GeoTIFF source manifests."""
    from terrazim.uhd_lidar import UHD_PACKS, build_source_manifest

    targets = sorted(UHD_PACKS) if pack_arg.strip().lower() == "all" else [p.strip() for p in pack_arg.split(",") if p.strip()]
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for pid in targets:
        m = build_source_manifest(pid, out_dir / f"{pid}.source_manifest.json")
        summary.append({"id": pid, "items": m["item_count"], "projects": m["project_count"]})
        click.echo(f"[uhd-manifest] {pid}: {m['item_count']} 1m GeoTIFFs across {m['project_count']} projects")
    click.echo(json.dumps({"count": len(summary), "manifests": summary}, indent=2))


@main.command("uhd-build-shard")
@click.argument("pack_id", type=str)
@click.option("--source-manifest", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
@click.option("--shard-id", type=int, default=0, show_default=True)
@click.option("--shard-count", type=int, default=1, show_default=True)
@click.option("--out-dir", type=click.Path(file_okay=False, path_type=Path), required=True)
@click.option("--workers", type=int, default=8, show_default=True)
@click.option("--zooms", type=str, default=None, help="Optional comma-separated override (e.g. '16' or '16,17').")
@click.option("--chunk-deg", type=float, default=0.15, show_default=True)
@click.option("--slope-deg", type=float, default=None)
@click.option("--webp-method", type=int, default=6, show_default=True)
@click.option("--webp-quality", type=int, default=100, show_default=True)
@click.option("--gdal-cache-mb", type=int, default=256, show_default=True)
@click.option("--gcs-prefix", type=str, default=None, help="Optional gs:// prefix for immediate chunk backup.")
@click.option("--max-chunks", type=int, default=None, help="Limit active chunks processed (micro smoke test).")
def cmd_uhd_build_shard(
    pack_id: str,
    source_manifest: Path,
    shard_id: int,
    shard_count: int,
    out_dir: Path,
    workers: int,
    zooms: str | None,
    chunk_deg: float,
    slope_deg: float | None,
    webp_method: int,
    webp_quality: int,
    gdal_cache_mb: int,
    gcs_prefix: str | None,
    max_chunks: int | None,
) -> None:
    """Build one checksum-checkpointed shard of a USGS 3DEP 1m UHD overlay pack."""
    from terrazim.uhd_lidar import build_uhd_shard

    z_tuple = tuple(int(x.strip()) for x in zooms.split(",") if x.strip()) if zooms else None
    try:
        res = build_uhd_shard(
            pack_id,
            source_manifest,
            shard_id=shard_id,
            shard_count=shard_count,
            out_dir=out_dir,
            workers=workers,
            zooms=z_tuple,
            chunk_deg=chunk_deg,
            slope_deg=slope_deg,
            webp_method=webp_method,
            webp_quality=webp_quality,
            gdal_cache_mb=gdal_cache_mb,
            gcs_prefix=gcs_prefix,
            max_chunks=max_chunks,
        )
    except (ValueError, KeyError, FileNotFoundError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


@main.command("uhd-assemble")
@click.argument("pack_id", type=str)
@click.option("--chunks-dir", type=click.Path(exists=True, file_okay=False, path_type=Path), required=True)
@click.option("--out-dir", type=click.Path(file_okay=False, path_type=Path), required=True)
@click.option("--workers", type=int, default=8, show_default=True)
@click.option("--expected-chunks", type=int, default=None)
def cmd_uhd_assemble(
    pack_id: str,
    chunks_dir: Path,
    out_dir: Path,
    workers: int,
    expected_chunks: int | None,
) -> None:
    """Verify dual-hashed chunks and deterministically assemble .zim + .zim.idx."""
    from terrazim.uhd_lidar import assemble_uhd_pack

    try:
        res = assemble_uhd_pack(
            pack_id,
            chunks_dir,
            out_dir,
            workers=workers,
            expected_chunks=expected_chunks,
        )
    except (ValueError, KeyError, FileNotFoundError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
