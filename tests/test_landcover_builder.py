"""Unit and synthetic COG seam tests for ESA WorldCover RF clutter / topo landcover builder."""

from __future__ import annotations

import io
import json
from pathlib import Path

from libzim.reader import Archive
import numpy as np
from PIL import Image
import pytest
import rasterio
from rasterio.transform import from_bounds

from terrazim.fetch.landcover import (
    CLUTTER_CLASSES,
    ESA_TO_CLUTTER_LUT,
    NODATA_SENTINEL,
    _downsample_2x_categorical,
    encode_clutter_png,
    iter_worldcover_region_tiles,
    resolve_landcover_wave,
    worldcover_tile_key,
    worldcover_tile_keys_for_bbox,
)
from terrazim.zim.ham_pack import build_rf_clutter_zim_streaming


def test_wave_resolution_north_america_count() -> None:
    na = resolve_landcover_wave("north-america")
    us = resolve_landcover_wave("us-all")
    ca = resolve_landcover_wave("canada")
    assert len(na) == 56
    assert len(us) == 49
    assert len(ca) == 7
    assert set(na) == set(us) | set(ca)


def test_worldcover_tile_keys_for_bbox_edge_cases() -> None:
    assert worldcover_tile_key(36, -84) == "N36W084"
    assert worldcover_tile_key(69, -150) == "N69W150"
    assert worldcover_tile_key(-3, 6) == "S03E006"

    # Exact single 3x3 cell inside Pisgah
    assert worldcover_tile_keys_for_bbox((-82.9, 35.22, -82.68, 35.38)) == ["N33W084"]

    # Straddles -84° meridian and 36° parallel
    keys = worldcover_tile_keys_for_bbox((-84.5, 35.5, -83.5, 36.5))
    assert keys == ["N33W084", "N33W087", "N36W084", "N36W087"]

    # Arctic Alaska tile N69W150
    ak_keys = worldcover_tile_keys_for_bbox((-149.5, 69.2, -148.5, 70.1))
    assert ak_keys == ["N69W150"]

    # Aleutians near -180
    al_keys = worldcover_tile_keys_for_bbox((-179.9, 51.2, -177.5, 52.0))
    assert "N51W180" in al_keys
    assert "N51W177" not in al_keys  # -177.5 is inside W180 cell [-180, -177)


def test_esa_lut_and_categorical_downsample() -> None:
    assert set(CLUTTER_CLASSES.keys()) == {"0", "1", "2", "3", "4", "5", "6", "7", "8"}
    assert ESA_TO_CLUTTER_LUT[0] == NODATA_SENTINEL
    assert ESA_TO_CLUTTER_LUT[10] == 3   # tree cover -> forest
    assert ESA_TO_CLUTTER_LUT[20] == 2   # shrubland -> shrub
    assert ESA_TO_CLUTTER_LUT[30] == 0   # grassland -> open
    assert ESA_TO_CLUTTER_LUT[40] == 0   # cropland -> open
    assert ESA_TO_CLUTTER_LUT[50] == 5   # built-up -> urban
    assert ESA_TO_CLUTTER_LUT[60] == 7   # bare -> bare_rock_sand
    assert ESA_TO_CLUTTER_LUT[70] == 8   # snow/ice -> snow_ice
    assert ESA_TO_CLUTTER_LUT[80] == 1   # water -> water
    assert ESA_TO_CLUTTER_LUT[90] == 6   # wetland -> wetland
    assert ESA_TO_CLUTTER_LUT[95] == 3   # mangroves -> forest
    assert ESA_TO_CLUTTER_LUT[100] == 0  # moss/lichen -> open

    block = np.array(
        [
            [3, 3, 255, 255],
            [3, 5, 255, 1],
            [6, 6, 7, 8],
            [1, 6, 0, 2],
        ],
        dtype=np.uint8,
    )
    ds = _downsample_2x_categorical(block)
    assert ds.shape == (2, 2)
    assert int(ds[0, 0]) == 3  # majority forest
    assert int(ds[0, 1]) == 1  # single valid pixel beats nodata
    assert int(ds[1, 0]) == 6  # majority wetland
    assert int(ds[1, 1]) == 7  # tie breaks to first valid


def test_encode_clutter_png_uniform_and_mixed() -> None:
    forest = np.full((256, 256), 3, dtype=np.uint8)
    raw_forest = encode_clutter_png(forest)
    dec = np.asarray(Image.open(io.BytesIO(raw_forest)))
    assert dec.shape == (256, 256)
    assert np.all(dec == 3)

    mixed = np.zeros((256, 256), dtype=np.uint8)
    mixed[:10, :10] = 6
    mixed[10:20, 10:20] = NODATA_SENTINEL
    raw_mixed = encode_clutter_png(mixed)
    dec_mixed = np.asarray(Image.open(io.BytesIO(raw_mixed)))
    assert int(dec_mixed[0, 0]) == 6
    assert int(dec_mixed[12, 12]) == 0  # nodata converted to open on PNG write


def _write_synthetic_cog(path: Path, bounds: tuple[float, float, float, float], val: int) -> None:
    w, s, e, n = bounds
    data = np.full((512, 512), val, dtype=np.uint8)
    transform = from_bounds(w, s, e, n, 512, 512)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=512,
        width=512,
        count=1,
        dtype="uint8",
        crs="EPSG:4326",
        transform=transform,
    ) as dst:
        dst.write(data, 1)


def test_synthetic_two_cog_seam_streaming_zim_and_idx(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    left_key = "N33W087"
    right_key = "N33W084"
    left_tif = cache_dir / f"ESA_WorldCover_10m_2021_v200_{left_key}_Map.tif"
    right_tif = cache_dir / f"ESA_WorldCover_10m_2021_v200_{right_key}_Map.tif"

    # Left tile: ESA 10 (forest -> 3), Right tile: ESA 90 (wetland -> 6)
    _write_synthetic_cog(left_tif, (-87.0, 33.0, -84.0, 36.0), 10)
    _write_synthetic_cog(right_tif, (-84.0, 33.0, -81.0, 36.0), 90)

    # Straddles -84.0° meridian cleanly
    bbox = (-84.25, 34.4, -83.75, 34.8)
    cog_map = {left_key: left_tif, right_key: right_tif}

    out_zim = tmp_path / "rf_clutter_seam.zim"
    tiles_iter = iter_worldcover_region_tiles(
        bbox,
        cache_dir,
        min_zoom=6,
        max_zoom=13,
        workers=2,
        cog_map=cog_map,
    )
    res = build_rf_clutter_zim_streaming(
        "seam-test",
        tiles_iter,
        bounds=list(bbox),
        min_zoom=6,
        max_zoom=13,
        source_id="worldcover",
        zim_path=out_zim,
        write_idx=True,
    )

    assert res["tile_count"] > 0
    assert res["aliased_tiles"] > 0
    assert res["idx_tile_count"] == res["tile_count"]
    assert res["layer_kind"] == "rf_clutter"

    arch = Archive(str(out_zim))
    assert arch.check() is True

    cfg = json.loads(bytes(arch.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["attribution"] == "ESA WorldCover 2021 v200 (CC-BY 4.0)"
    assert cfg["classes"]["6"] == "wetland"
    assert cfg["classes"]["7"] == "bare_rock_sand"
    assert cfg["classes"]["8"] == "snow_ice"

    idx_data = json.loads(Path(f"{out_zim}.idx").read_text(encoding="utf-8"))
    z13_tiles = {k: v for k, v in idx_data["tiers"]["rf-clutter"].items() if k.startswith("13/")}
    assert len(z13_tiles) > 0

    # Verify byte ranges in .zim.idx decode to valid PNGs containing both forest (3) and wetland (6)
    seen_vals: set[int] = set()
    with out_zim.open("rb") as f:
        for _xy, span in z13_tiles.items():
            off, length = span
            f.seek(off)
            blob = f.read(length)
            assert blob[:8] == b"\x89PNG\r\n\x1a\n"
            arr = np.asarray(Image.open(io.BytesIO(blob)))
            seen_vals.update(int(v) for v in np.unique(arr))
            # Check no nodata hole along the seam inside the tile bbox
            assert arr.shape == (256, 256)
    assert 3 in seen_vals
    assert 6 in seen_vals
    assert 0 not in seen_vals
