"""Unit tests for chunked multi-region builder, selective slope filtering, and build-region CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import mercantile
import numpy as np
import pytest
import rasterio
from click.testing import CliRunner
from libzim.reader import Archive
from pmtiles.reader import MmapSource, Reader
from rasterio.crs import CRS
from rasterio.transform import from_bounds
from rasterio.warp import transform_bounds

from terrazim.cli import main
from terrazim.regions import RegionLosPreset, RegionPoi, RegionSpec, get_region
from terrazim.tiles.chunked_builder import (
    assign_tiles_to_chunks,
    build_region_chunked,
    split_bbox_into_chunks,
)
from terrazim.tiles.terrain_rgb import NODATA_ELEV


def _write_synthetic_dem(
    path: Path,
    bounds: tuple[float, float, float, float],
    arr: np.ndarray,
    *,
    crs_epsg: int = 4326,
    nodata: float = NODATA_ELEV,
) -> Path:
    h, w = arr.shape
    transform = from_bounds(*bounds, w, h)
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=h,
        width=w,
        count=1,
        dtype="float32",
        crs=CRS.from_epsg(crs_epsg),
        transform=transform,
        nodata=nodata,
    ) as dst:
        dst.write(arr.astype(np.float32), 1)
    return path


def test_split_bbox_into_chunks_and_unique_tile_assignment() -> None:
    pisgah = get_region("us-nc-pisgah")
    chunks = split_bbox_into_chunks(pisgah.bbox, pisgah.chunk_deg)
    # 0.22 / 0.12 = 2 cols, 0.16 / 0.12 = 2 rows -> 4 chunks
    assert len(chunks) == 4
    assert chunks[0][0] == pisgah.bbox[0]
    assert chunks[0][1] == pisgah.bbox[1]
    assert chunks[-1][2] == pisgah.bbox[2]
    assert chunks[-1][3] == pisgah.bbox[3]

    zooms = (12, 13, 14)
    assigned = assign_tiles_to_chunks(pisgah.bbox, chunks, zooms)
    assert len(assigned) == 4

    seen: set[tuple[int, int, int]] = set()
    for chunk_dict in assigned:
        for _, tiles in chunk_dict.items():
            for t in tiles:
                assert t not in seen, f"Duplicate tile assignment across chunks: {t}"
                seen.add(t)

    expected = {
        (t.z, t.x, t.y)
        for z in zooms
        for t in mercantile.tiles(*pisgah.bbox, [z])
    }
    assert seen == expected


def test_build_region_chunked_cleanup_pmtiles_map_config_and_zim(tmp_path: Path) -> None:
    # Compact synthetic region centered on Pisgah subset so chunk_deg=0.05 produces 4 chunks fast
    region = RegionSpec(
        slug="us-nc-pisgah-mini",
        title="Pisgah Mini Test",
        bbox=(-82.84, 35.26, -82.76, 35.34),
        center=(-82.80, 35.30),
        default_zoom=13.2,
        pad_deg=0.015,
        chunk_deg=0.05,
        min_zoom=12,
        max_zoom=13,
        lidar_min_zoom=14,
        lidar_max_zoom=14,
        default_mission_bbox=(-82.82, 35.28, -82.78, 35.32),
        pois=(RegionPoi("Looking Glass Rock", -82.7931, 35.2977, "summit_wall", 1209.0),),
        los_presets=(
            RegionLosPreset(
                id="looking_glass_black_balsam",
                label="Looking Glass Rock -> Black Balsam Knob",
                a=(-82.7931, 35.2977),
                b=(-82.8746, 35.3278),
            ),
        ),
    )

    dem_bbox = (-82.90, 35.20, -82.70, 35.40)
    cop30 = _write_synthetic_dem(tmp_path / "src" / "cop30.tif", dem_bbox, np.full((64, 64), 800.0, dtype=np.float32))
    u10 = _write_synthetic_dem(tmp_path / "src" / "usgs10m.tif", dem_bbox, np.full((64, 64), 1000.0, dtype=np.float32))
    u1 = _write_synthetic_dem(tmp_path / "src" / "usgs1m.tif", dem_bbox, np.full((64, 64), 1200.0, dtype=np.float32))

    viewer_dir = tmp_path / "viewer_dist"
    viewer_dir.mkdir(parents=True)
    (viewer_dir / "index.html").write_text(
        "<!doctype html><html><head><title>TerraZIM</title></head><body>viewer</body></html>",
        encoding="utf-8",
    )
    (viewer_dir / "map-config.json").write_text('{"region":"stale-yosemite"}', encoding="utf-8")

    dist_dir = tmp_path / "dist" / region.slug
    scratch_dir = tmp_path / "scratch"
    zim_path = tmp_path / f"terrazim_{region.slug}.zim"

    manifest = build_region_chunked(
        region,
        dist_dir=dist_dir,
        scratch_dir=scratch_dir,
        viewer_dir=viewer_dir,
        zim_path=zim_path,
        pack_zim=True,
        workers=2,
        generate_compare=True,
        use_vsicurl=False,
        sources={
            "cop30_urls": [str(cop30)],
            "usgs10m_urls": [str(u10)],
            "usgs1m_urls": [str(u1)],
            "counts": {"cop30": 1, "usgs10m": 1, "usgs1m": 1},
        },
    )

    # Zero temporary .tif files left in scratch or dist
    assert list(scratch_dir.rglob("*.tif")) if scratch_dir.exists() else [] == []
    assert list(dist_dir.rglob("*.tif")) == []

    # Manifest checks
    assert manifest["chunks_processed"] == 4
    assert manifest["peak_scratch_bytes"] > 0
    assert manifest["wall_clock_seconds"] > 0
    assert manifest["tiles_per_second"] > 0
    assert manifest["workers"] == 2
    assert manifest["skipped_flat_lidar_tiles"] == 0
    assert manifest["tiers"]["terrain-base"]["tile_count"] > 0
    assert manifest["tiers"]["terrain-lidar"]["tile_count"] > 0
    assert (
        manifest["tiers"]["terrain-30m-compare"]["tile_count"]
        == manifest["tiers"]["terrain-lidar"]["tile_count"]
    )
    assert (dist_dir / "manifest.json").exists()

    # PMTiles v3 readback
    pm_path = dist_dir / f"terrazim_{region.slug}_terrain.pmtiles"
    assert pm_path.exists()
    with open(pm_path, "rb") as f:
        reader = Reader(MmapSource(f))
        hdr = reader.header()
        meta = reader.metadata()
        assert hdr["min_zoom"] == 12
        assert hdr["max_zoom"] == 14
        assert meta["tile_count"] == (
            manifest["tiers"]["terrain-base"]["tile_count"]
            + manifest["tiers"]["terrain-lidar"]["tile_count"]
        )

    # map-config.json & POIs
    cfg = json.loads((dist_dir / "map-config.json").read_text(encoding="utf-8"))
    assert cfg["region"] == region.slug
    assert cfg["center"] == [-82.80, 35.30]
    assert cfg["zoom"] == pytest.approx(13.2)
    assert cfg["bounds"] == list(region.bbox)
    assert cfg["defaultMissionBbox"] == [-82.82, 35.28, -82.78, 35.32]
    assert cfg["losPresets"] == [
        {
            "id": "looking_glass_black_balsam",
            "label": "Looking Glass Rock -> Black Balsam Knob",
            "a": [-82.7931, 35.2977],
            "b": [-82.8746, 35.3278],
        }
    ]
    pois_gj = json.loads((dist_dir / "data" / "backcountry_pois.geojson").read_text(encoding="utf-8"))
    assert pois_gj["type"] == "FeatureCollection"
    assert len(pois_gj["features"]) == 1

    # Packed .zim checks
    assert zim_path.exists()
    arc = Archive(str(zim_path))
    assert arc.has_entry_by_path("map-config.json")
    zim_cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert zim_cfg["region"] == region.slug
    assert zim_cfg["losPresets"] == cfg["losPresets"]
    assert arc.has_entry_by_path("data/backcountry_pois.geojson")


def test_selective_lidar_slope_skips_flat_and_keeps_cliff(tmp_path: Path) -> None:
    # Pick two horizontally adjacent z=14 tiles in Pisgah: west tile flat (0 deg), east tile 45 deg cliff
    z = 14
    t_flat = mercantile.Tile(4423, 6486, z)
    t_cliff = mercantile.Tile(4424, 6486, z)
    b_flat = mercantile.bounds(t_flat)
    b_cliff = mercantile.bounds(t_cliff)
    # Inset slightly from outer tile boundaries so mercantile.tiles yields strictly these 2 tiles
    region_bbox = (
        (b_flat.west + b_flat.east) * 0.5,
        (b_flat.south + b_flat.north) * 0.5 - 0.001,
        (b_cliff.west + b_cliff.east) * 0.5,
        (b_flat.south + b_flat.north) * 0.5 + 0.001,
    )
    assert [(t.z, t.x, t.y) for t in mercantile.tiles(*region_bbox, [z])] == [
        (z, t_flat.x, t_flat.y),
        (z, t_cliff.x, t_cliff.y),
    ]

    region = RegionSpec(
        slug="slope-filter-test",
        title="Slope Filter Test",
        bbox=region_bbox,
        center=((region_bbox[0] + region_bbox[2]) * 0.5, (region_bbox[1] + region_bbox[3]) * 0.5),
        min_zoom=13,
        max_zoom=13,
        lidar_min_zoom=14,
        lidar_max_zoom=14,
        chunk_deg=0.5,
    )

    # Build EPSG:3857 raster covering both tiles + pad: left half flat 500m, right half 45° ramp (dz/dx = 1.0)
    full_4326 = (b_flat.west - 0.02, b_flat.south - 0.02, b_cliff.east + 0.02, b_cliff.north + 0.02)
    b3857 = transform_bounds(CRS.from_epsg(4326), CRS.from_epsg(3857), *full_4326, densify_pts=16)
    # Start the 45° ramp 150m inside t_cliff so t_flat's 2px halo & cubic kernel stay 100% flat (0.0°)
    split_x = mercantile.xy_bounds(t_cliff).left + 150.0

    cols, rows = 512, 256
    xs = np.linspace(b3857[0], b3857[2], cols, dtype=np.float32)
    lat_mid = (b_flat.south + b_flat.north) * 0.5
    # Web Mercator horizontal scale factor cos(lat): true ground meters = dx_3857 * cos(lat)
    # so to produce true 45 deg terrain slope (dz / d_ground = 1.0), dz / dx_3857 = cos(lat).
    slope_3857 = float(np.cos(np.radians(lat_mid)))
    ramp_1d = np.where(xs <= split_x, 500.0, 500.0 + (xs - split_x) * slope_3857).astype(np.float32)
    arr = np.broadcast_to(ramp_1d[None, :], (rows, cols)).copy()

    dem_3857 = _write_synthetic_dem(tmp_path / "slope_3857.tif", b3857, arr, crs_epsg=3857)
    dist_dir = tmp_path / "dist"
    manifest = build_region_chunked(
        region,
        dist_dir=dist_dir,
        scratch_dir=tmp_path / "scratch",
        workers=1,
        selective_lidar_slope_deg=15.0,
        generate_compare=True,
        use_vsicurl=False,
        sources={
            "cop30_urls": [str(dem_3857)],
            "usgs10m_urls": [],
            "usgs1m_urls": [str(dem_3857)],
            "counts": {"cop30": 1, "usgs10m": 0, "usgs1m": 1},
        },
    )

    assert manifest["skipped_flat_lidar_tiles"] == 1
    assert manifest["tiers"]["terrain-lidar"]["tile_count"] == 1
    assert manifest["tiers"]["terrain-30m-compare"]["tile_count"] == 1

    flat_webp = dist_dir / "tiles" / "terrain-lidar" / str(z) / str(t_flat.x) / f"{t_flat.y}.webp"
    cliff_webp = dist_dir / "tiles" / "terrain-lidar" / str(z) / str(t_cliff.x) / f"{t_cliff.y}.webp"
    assert not flat_webp.exists(), "Flat 0.0 deg tile must be skipped"
    assert cliff_webp.exists(), "Steep 45 deg cliff tile must be kept"


def test_cli_build_region_wires_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def _fake_build(region: Any, **kwargs: Any) -> dict[str, Any]:
        captured["region"] = region.slug
        captured.update(kwargs)
        return {
            "region": region.slug,
            "pmtiles_path": str(Path(kwargs["dist_dir"]) / f"terrazim_{region.slug}_terrain.pmtiles"),
            "pmtiles_bytes": 1234,
            "zim_path": str(kwargs["zim_path"]) if kwargs.get("pack_zim") else None,
            "chunks_processed": 4,
            "skipped_flat_lidar_tiles": 2,
            "peak_scratch_bytes": 4096,
            "wall_clock_seconds": 0.5,
            "tiles_per_second": 20.0,
            "tiers": {"terrain-base": {"tile_count": 10, "total_bytes": 5000}},
        }

    monkeypatch.setattr("terrazim.cli.build_region_chunked", _fake_build)
    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "build-region",
            "us-nc-pisgah",
            "--bbox",
            "-82.88,35.24,-82.70,35.36",
            "--workers",
            "2",
            "--chunk-deg",
            "0.1",
            "--selective-lidar-slope-deg",
            "12.5",
            "--dist-dir",
            str(tmp_path / "out"),
            "--zim-path",
            str(tmp_path / "pisgah.zim"),
            "--no-pack-zim",
            "--no-compare",
        ],
    )
    assert res.exit_code == 0, res.output
    out = json.loads(res.output)
    assert out["region"] == "us-nc-pisgah"
    assert captured["bbox"] == (-82.88, 35.24, -82.70, 35.36)
    assert captured["workers"] == 2
    assert captured["chunk_deg"] == pytest.approx(0.1)
    assert captured["selective_lidar_slope_deg"] == pytest.approx(12.5)
    assert captured["pack_zim"] is False
    assert captured["generate_compare"] is False
    assert captured["overwrite"] is True


def test_build_region_chunked_overwrites_stale_tiles_and_computes_elev(tmp_path: Path) -> None:
    region = RegionSpec(
        slug="us-nc-pisgah-overwrite",
        title="Overwrite Test",
        bbox=(-82.81, 35.29, -82.78, 35.31),
        center=(-82.795, 35.30),
        pad_deg=0.01,
        chunk_deg=0.1,
        min_zoom=13,
        max_zoom=13,
        lidar_min_zoom=14,
        lidar_max_zoom=14,
    )
    dem_bbox = (-82.85, 35.25, -82.75, 35.35)
    # 30m DEM flat 800m vs 1m LiDAR sloped 1000..1300m
    cop30 = _write_synthetic_dem(tmp_path / "cop30.tif", dem_bbox, np.full((64, 64), 800.0, dtype=np.float32))
    xs = np.linspace(1000.0, 1300.0, 128, dtype=np.float32)
    lidar_arr = np.broadcast_to(xs[None, :], (128, 128)).copy()
    u1 = _write_synthetic_dem(tmp_path / "usgs1m.tif", dem_bbox, lidar_arr)

    dist_dir = tmp_path / "dist"
    lidar_tiles = list(mercantile.tiles(*region.bbox, [14]))
    assert lidar_tiles
    stale_tile = (
        dist_dir
        / "tiles"
        / "terrain-lidar"
        / str(lidar_tiles[0].z)
        / str(lidar_tiles[0].x)
        / f"{lidar_tiles[0].y}.webp"
    )
    stale_tile.parent.mkdir(parents=True, exist_ok=True)
    stale_bytes = b"STALE-DUMMY-TILE-BYTES"
    stale_tile.write_bytes(stale_bytes)

    manifest = build_region_chunked(
        region,
        dist_dir=dist_dir,
        scratch_dir=tmp_path / "scratch",
        workers=1,
        overwrite=True,
        generate_compare=True,
        use_vsicurl=False,
        sources={
            "cop30_urls": [str(cop30)],
            "usgs10m_urls": [],
            "usgs1m_urls": [str(u1)],
            "counts": {"cop30": 1, "usgs10m": 0, "usgs1m": 1},
        },
    )

    assert stale_tile.exists()
    assert stale_tile.read_bytes() != stale_bytes
    assert manifest["elev_min_m"] is not None and manifest["elev_min_m"] >= 790.0
    assert manifest["elev_max_m"] is not None and manifest["elev_max_m"] > 1050.0
    assert (
        manifest["tiers"]["terrain-lidar"]["total_bytes"]
        != manifest["tiers"]["terrain-30m-compare"]["total_bytes"]
    )
