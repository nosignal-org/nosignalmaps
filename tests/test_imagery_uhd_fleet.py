"""Tests for US-region-optimized Preset B ImageryZIM pipeline, masks & US-only GCP fleet."""

from __future__ import annotations

import json
import sqlite3
import struct
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import mercantile
import numpy as np
import pytest
import rasterio
from click.testing import CliRunner
from libzim.reader import Archive
from PIL import Image
from rasterio.crs import CRS
from rasterio.transform import from_bounds
from rasterio.warp import transform_bounds
from shapely import wkb as shapely_wkb
from shapely.geometry import LineString, Polygon, box

from terrazim.cli import main as cli_main
from terrazim.fetch.imagery import encode_image_tile, fetch_naip_cog_worklist, naip_gdal_env_options
from terrazim.fetch.tile_worklist import (
    DEFAULT_COASTAL_CHUNK_DEG,
    DEFAULT_Z18_CHUNK_DEG,
    TileChunk,
    TileWorklist,
    build_fl_keys_miami_pilot_worklists,
    partition_into_chunks,
)
from terrazim.fetch.us_imagery_masks import (
    ALL_LAND_STATE_CODES,
    COASTAL_UHD_REGIONS,
    LAND_UHD_REGIONS,
    assign_uhd_packs_to_land_regions,
    build_us_imagery_region_worklist,
    load_census_gazetteer,
    read_gpkg_polygons,
    select_z17_urban_geoids,
)
from terrazim.uhd_lidar import UHD_PACKS
from terrazim.zim.imagery_pack import build_imagery_uhd_region, pack_imagery_worklist_zims
from terrazim.zim.zim_index import verify_zero_tile_overlap

ROOT = Path(__file__).resolve().parents[1]


def _make_textured_rgb(seed: int = 1, size: int = 256) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(30, 225, size=(size, size, 3), dtype=np.uint8)


def _save_webp(path: Path, arr: np.ndarray, quality: int = 72) -> bytes:
    raw = encode_image_tile(Image.fromarray(arr, mode="RGB"), tile_format="webp", quality=quality)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return raw


def test_z18_subchunks_separated_at_005_deg() -> None:
    coastal_wl, _land_wl = build_fl_keys_miami_pilot_worklists()
    assert coastal_wl.chunk_deg == DEFAULT_COASTAL_CHUNK_DEG
    assert DEFAULT_Z18_CHUNK_DEG == pytest.approx(0.05)

    # Every chunk containing z18 tiles must be a tight 0.05° z18-only sub-chunk
    z18_chunks = [ch for ch in coastal_wl.chunks if any(t[0] >= 18 for t in ch.tiles)]
    main_chunks = [ch for ch in coastal_wl.chunks if any(t[0] < 18 for t in ch.tiles)]
    assert z18_chunks, "Expected separate z18 sub-chunks"
    assert main_chunks, "Expected separate z14-z17 chunks"
    assert not set(c.chunk_id for c in z18_chunks).intersection(c.chunk_id for c in main_chunks)

    for ch in z18_chunks:
        assert "_z18_" in ch.chunk_id
        assert all(t[0] >= 18 for t in ch.tiles)
        w, s, e, n = ch.bbox
        assert (e - w) == pytest.approx(0.05, abs=1e-6)
        assert (n - s) == pytest.approx(0.05, abs=1e-6)

    for ch in main_chunks:
        assert all(t[0] < 18 for t in ch.tiles)
        w, s, e, n = ch.bbox
        assert (e - w) == pytest.approx(DEFAULT_COASTAL_CHUNK_DEG, abs=1e-6)

    # Direct test of partition_into_chunks separation
    t17 = mercantile.tile(-80.15, 25.77, 17)
    t18 = mercantile.tile(-80.15, 25.77, 18)
    parts = partition_into_chunks([(17, t17.x, t17.y), (18, t18.x, t18.y)], 0.25, "coastal-uhd")
    assert len(parts) == 2
    assert max(t[0] for t in parts[0].tiles) == 17
    assert min(t[0] for t in parts[1].tiles) == 18


def test_naip_gdal_high_rtt_env_tuning() -> None:
    env = naip_gdal_env_options()
    assert env["CPL_VSIL_CURL_CHUNK_SIZE"] == "2097152"
    assert env["GDAL_INGESTED_BYTES_AT_OPEN"] == "65536"
    assert env["VSI_CACHE"] == "TRUE"
    assert env["VSI_CACHE_SIZE"] == "268435456"
    assert env["CPL_VSIL_CURL_NON_CACHED"] == "/vsicurl/"
    assert env["GDAL_HTTP_MERGE_CONSECUTIVE_RANGES"] == "YES"
    assert env["GDAL_HTTP_MULTIPLEX"] == "YES"
    assert env["GDAL_HTTP_MAX_RETRY"] == "5"
    assert env["GDAL_DISABLE_READDIR_ON_OPEN"] == "EMPTY_DIR"


def test_pipelined_chunk_prefetch_and_default_workers(tmp_path: Path) -> None:
    # Build two separate 0.05° chunks backed by real local synthetic 4-band GeoTIFFs
    src_tifs: dict[str, Path] = {}
    stac_items: list[dict[str, Any]] = []
    chunks: list[TileChunk] = []
    all_tiles: list[tuple[int, int, int]] = []

    for idx, lon in enumerate((-80.20, -80.12)):
        lat = 25.74
        t = mercantile.tile(lon, lat, 15)
        ll = mercantile.bounds(t)
        b3857 = transform_bounds(CRS.from_epsg(4326), CRS.from_epsg(3857), ll.west, ll.south, ll.east, ll.north, densify_pts=8)
        tif_path = tmp_path / f"src_{idx}.tif"
        arr = np.zeros((4, 256, 256), dtype=np.uint8)
        rng = np.random.default_rng(200 + idx)
        arr[:3] = rng.integers(40, 220, size=(3, 256, 256), dtype=np.uint8)
        arr[3] = 255
        with rasterio.open(
            tif_path,
            "w",
            driver="GTiff",
            width=256,
            height=256,
            count=4,
            dtype="uint8",
            crs=CRS.from_epsg(3857),
            transform=from_bounds(*b3857, 256, 256),
        ) as dst:
            dst.write(arr)
        href = f"https://naipeuwest.blob.core.windows.net/naip/pipe_{idx}.tif"
        src_tifs[href] = tif_path
        stac_items.append(
            {
                "id": f"fl_m_250800{idx}_nw_17_060_20250101",
                "bbox": [ll.west, ll.south, ll.east, ll.north],
                "properties": {"datetime": "2025-01-01T00:00:00Z"},
                "assets": {"image": {"href": href}},
            }
        )
        tile_key = (t.z, t.x, t.y)
        all_tiles.append(tile_key)
        chunks.append(TileChunk(f"pipe_c{idx}", "coastal-uhd", (ll.west, ll.south, ll.east, ll.north), (tile_key,)))

    wl = TileWorklist(
        name="pipeline_test",
        tier="coastal-uhd",
        dedup_owner="coastal",
        chunk_deg=0.05,
        zooms=[15],
        tiles=all_tiles,
        chunks=chunks,
        coverage_boxes=[[-80.25, 25.70, -80.05, 25.80]],
        uhd_boxes=[[-80.25, 25.70, -80.05, 25.80]],
    )

    class _FakeTokMgr:
        refresh_count = 1

        def sign_href(self, href: str) -> str:
            return f"{href}?sig=ok"

        def force_refresh(self) -> str:
            self.refresh_count += 1
            return "sig=fresh"

    opened_threads: list[int] = []
    t_lock = threading.Lock()

    def _opener(path_or_url: str) -> Any:
        if path_or_url.startswith("https://"):
            base = path_or_url.split("?", 1)[0]
            with t_lock:
                opened_threads.append(threading.get_ident())
            time.sleep(0.05)
            return rasterio.open(str(src_tifs[base]))
        return rasterio.open(path_or_url)

    res = fetch_naip_cog_worklist(
        wl,
        tmp_path / "tiles",
        prefetch_local_cogs=True,
        prefetch_mode="windowed_rgb",
        pipeline_prefetch=True,
        max_workers=6,
        cog_cache_dir=tmp_path / "cog_cache",
        token_manager=_FakeTokMgr(),  # type: ignore[arg-type]
        stac_items=stac_items,
        cog_opener=_opener,
    )
    assert res["total_tiles"] == 2
    assert res["failed_tiles"] == 0
    assert res["prefetch_workers"] == 12  # min(16, max(8, 6*2))
    assert res["prefetch_pipelined_chunks"] == 1
    assert res["chunks_no_coverage"] == 0


def test_fetch_gracefully_skips_zero_coverage_chunks(tmp_path: Path) -> None:
    t = mercantile.tile(-66.10, 18.45, 15)
    wl = TileWorklist(
        name="pr_zero_cov",
        tier="coastal-uhd",
        dedup_owner="coastal",
        chunk_deg=0.25,
        zooms=[15],
        tiles=[(t.z, t.x, t.y)],
        chunks=[TileChunk("pr_c0", "coastal-uhd", (-66.2, 18.3, -65.95, 18.55), ((t.z, t.x, t.y),))],
    )

    class _FakeTokMgr:
        refresh_count = 0

        def sign_href(self, href: str) -> str:
            return href

    res = fetch_naip_cog_worklist(
        wl,
        tmp_path / "tiles",
        stac_items=[],
        token_manager=_FakeTokMgr(),  # type: ignore[arg-type]
        max_workers=4,
    )
    assert res["total_tiles"] == 0
    assert res["failed_tiles"] == 0
    assert res["chunks_no_coverage"] == 1
    assert res["chunks_completed"] == 1
    assert res["prefetch_workers"] == 8  # min(16, max(8, 4*2))


def test_us_region_registry_and_cli_list_regions() -> None:
    coastal_slugs = {r.slug for r in COASTAL_UHD_REGIONS}
    assert coastal_slugs == {
        "us-se-fl-keys",
        "us-se-atlantic",
        "us-ne-midatl",
        "us-ne-north",
        "us-gulf-east",
        "us-gulf-west",
        "us-gl-west",
        "us-gl-east",
        "us-west-socal",
        "us-west-norcal",
        "us-west-pnw",
        "us-caribbean-pr-usvi",
        "us-pacific-hawaii",
    }
    total_jobs = len(COASTAL_UHD_REGIONS) + len(LAND_UHD_REGIONS)
    assert 45 <= total_jobs <= 55

    # Exact coverage of all 48 CONUS states + DC + HI (only split states NY/FL/TX/CA appear twice)
    seen_states: dict[str, int] = {}
    for reg in LAND_UHD_REGIONS:
        for st in reg.states:
            seen_states[st] = seen_states.get(st, 0) + 1
    assert set(seen_states.keys()) == ALL_LAND_STATE_CODES
    split_states = {st for st, cnt in seen_states.items() if cnt > 1}
    assert split_states == {"NY", "FL", "TX", "CA"}
    assert all(seen_states[st] == 2 for st in split_states)

    # All 27 active UHD_PACKS assigned exactly once; 15 flagship z16+z17 packs present
    pack_map = assign_uhd_packs_to_land_regions()
    assigned_ids = [p.id for plist in pack_map.values() for p in plist]
    assert len(assigned_ids) == 27
    assert set(assigned_ids) == set(UHD_PACKS.keys())
    z17_packs = [p.id for plist in pack_map.values() for p in plist if 17 in p.zooms]
    assert len(z17_packs) == 15

    # CLI --list-regions returns both coastal and land registries
    runner = CliRunner()
    res = runner.invoke(cli_main, ["build-imagery-uhd-region", "--list-regions"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["schema"] == "terrazim.imagery-uhd-regions.v1"
    assert len(data["coastal"]) == 13
    assert len(data["land"]) == len(LAND_UHD_REGIONS)

    h = runner.invoke(cli_main, ["build-imagery-uhd-region", "--help"])
    assert h.exit_code == 0
    for flag in ("--kind", "--region", "--format", "--taper-quality", "--work-dir", "--dist-dir", "--max-workers", "--list-regions"):
        assert flag in h.output


def test_census_gazetteer_z17_filter_and_gpkg_reader(tmp_path: Path) -> None:
    gaz_txt = tmp_path / "2020_Gaz_ua_national.txt"
    rows = [
        "GEOID\tNAME\tPOP\tALAND\tALAND_SQMI\tINTPTLAT\tINTPTLONG",
        # >= 50k pop -> included at z17
        "00001\tMetro Big, FL\t120000\t300000000\t115.8\t25.78\t-80.20",
        # < 50k pop, density >= 1,000/km2 -> included at z17
        "00002\tDense Town, FL\t20000\t15000000\t5.79\t26.10\t-80.15",
        # Small sparse urban area -> z14-z16 only!
        "00003\tSmall Sparse, FL\t8000\t20000000\t7.72\t27.00\t-81.00",
    ]
    gaz_txt.write_text("\n".join(rows), encoding="utf-8")
    recs = load_census_gazetteer(gaz_txt)
    assert recs["00001"]["primary_state"] == "FL"
    assert recs["00002"]["pop_density_km2"] > 1000.0
    z17_ids = select_z17_urban_geoids(recs, min_pop=50_000, top_n=1, min_density_km2=1_000.0)
    assert "00001" in z17_ids
    assert "00002" in z17_ids
    assert "00003" not in z17_ids

    # Synthetic NOAA S-102 catalog GeoPackage read via stdlib sqlite3
    gpkg = tmp_path / "s102_catalog.gpkg"
    con = sqlite3.connect(str(gpkg))
    con.execute("CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT)")
    con.execute("INSERT INTO gpkg_geometry_columns VALUES ('cells', 'geom')")
    con.execute("CREATE TABLE cells (geom BLOB)")
    poly_wkb = shapely_wkb.dumps(box(-80.20, 25.70, -80.10, 25.80))
    gp_blob = b"GP\x00\x01" + struct.pack("<I", 4326) + poly_wkb
    con.execute("INSERT INTO cells VALUES (?)", (gp_blob,))
    con.commit()
    con.close()
    polys = read_gpkg_polygons(gpkg, bbox_filters=[(-80.25, 25.65, -80.05, 25.85)])
    assert len(polys) == 1
    assert polys[0].area == pytest.approx(0.01, abs=1e-6)


def test_coastal_and_land_region_masks_zero_overlap_and_pof_pack(tmp_path: Path) -> None:
    # Shared coastline along Biscayne Bay seam
    shore_gj = tmp_path / "shore.geojson"
    shore_gj.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [[-80.16, 25.70], [-80.16, 25.82]],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    land_gj = tmp_path / "land_urban.geojson"
    land_gj.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[-80.30, 25.71], [-80.15, 25.71], [-80.15, 25.81], [-80.30, 25.81], [-80.30, 25.71]]],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    coastal_wl = build_us_imagery_region_worklist(
        "coastal",
        "us-se-fl-keys",
        mask_cache_dir=tmp_path / "masks",
        coastline_zip_path=shore_gj,
        coastal_mask_override=shore_gj,
        use_s102=False,
    )
    land_wl = build_us_imagery_region_worklist(
        "land",
        "us-land-fl-south",
        mask_cache_dir=tmp_path / "masks",
        coastal_mask_override=shore_gj,
        land_mask_override=land_gj,
        uhd_packs_override=[],
        use_s102=False,
    )

    assert len(coastal_wl.tiles) > 0
    assert len(land_wl.tiles) > 0
    assert land_wl.metadata["dedup_removed_count"] > 0
    assert coastal_wl.tile_key_set().intersection(land_wl.tile_key_set()) == set()

    # Verify build_imagery_uhd_region packs v2 manifest, .zim.idx, Public-Domain, and pNNofMM shards
    c_tiles = tmp_path / "c_tiles"
    arr = _make_textured_rgb(seed=55, size=64)
    for z, x, y in coastal_wl.tiles[:4]:
        _save_webp(c_tiles / str(z) / str(x) / f"{y}.webp", arr)

    manifest = build_imagery_uhd_region(
        kind="coastal",
        region="us-se-fl-keys",
        work_dir=tmp_path / "work",
        dist_dir=tmp_path / "dist",
        version_tag="2026-12",
        coastal_mask_path=shore_gj,
        tiles_dir=c_tiles,
        use_s102=False,
    )
    assert manifest["all_checks_passed"] is True
    assert manifest["schema"] == "terrazim.imagery-config.v2"
    assert manifest["license"] == "Public-Domain"
    assert manifest["commercialUseAllowed"] is True
    zim_path = Path(manifest["shards"][0]["zim_path"])
    assert zim_path.name == "nosignal_imagery_coastal_us_se_fl_keys_2026-12.zim"
    assert Path(f"{zim_path}.idx").is_file()
    assert (tmp_path / "dist" / "manifest.json").is_file()

    # Verify multi-shard _pNNofMM_ naming
    sizes = [p.stat().st_size for p in c_tiles.rglob("*.webp")]
    multi = pack_imagery_worklist_zims(
        coastal_wl,
        c_tiles,
        tmp_path / "multi" / "nosignal_imagery_uhd_us_land_fl_south_2026-12.zim",
        title="Florida South Land UHD",
        region_slug="us-land-fl-south",
        layer_type="imagery-land-uhd",
        shard_naming="pof",
        version_tag="2026-12",
        max_shard_bytes=int(sum(sizes) * 0.60),
    )
    assert len(multi) >= 2
    assert "_p01of" in Path(multi[0]["zim_path"]).name
    assert Path(multi[0]["zim_path"]).name.endswith("_2026-12.zim")


def test_gcp_imagery_uhd_fleet_us_only_guardrail_and_dry_run() -> None:
    script = ROOT / "scripts" / "gcp_imagery_uhd_fleet.sh"
    src = script.read_text(encoding="utf-8")

    # Syntax check
    chk = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert chk.returncode == 0, chk.stderr

    # Hard-reject europe-* zone (even in --dry-run!)
    eu_block = subprocess.run(
        ["bash", str(script), "--zones", "europe-west4-a", "--dry-run"],
        capture_output=True,
        text=True,
    )
    assert eu_block.returncode != 0
    assert "US-ONLY POLICY VIOLATION" in eu_block.stderr

    # Hard-reject asia-* zone
    asia_block = subprocess.run(
        ["bash", str(script), "--zones", "asia-east1-a", "--dry-run"],
        capture_output=True,
        text=True,
    )
    assert asia_block.returncode != 0

    # Blocked without --confirm-billable
    blocked = subprocess.run(
        ["bash", str(script), "--wave", "coastal", "--regions", "us-se-fl-keys"],
        capture_output=True,
        text=True,
    )
    assert blocked.returncode != 0

    # Dry-run succeeds with zero cloud calls and valid JSON plan
    dry = subprocess.run(
        [
            "bash",
            str(script),
            "--wave",
            "all",
            "--release-dir",
            "gdrive:TerraZIM/releases/2026-12-imagery-uhd",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
    )
    assert dry.returncode == 0, dry.stderr
    raw_json = dry.stdout.split("--- PLAN_JSON_BEGIN ---", 1)[1].split("--- PLAN_JSON_END ---", 1)[0].strip()
    plan = json.loads(raw_json)
    assert plan["us_only_policy"] is True
    assert plan["allowed_regions"] == [
        "us-east4",
        "us-south1",
        "us-central1",
        "us-east5",
        "us-east1",
        "us-west1",
        "us-west2",
        "us-west3",
        "us-west4",
    ]
    assert all(not z.startswith("europe-") for z in plan["candidate_zones"])
    assert plan["machine_type"] == "e2-standard-4"
    assert plan["machine_fallbacks"] == ["e2-standard-4", "e2-standard-2", "n2d-standard-4", "n2-standard-4"]
    assert plan["max_parallel"] == 36
    assert plan["stagger_seconds"] == 5
    assert plan["boot_disk_gb"] == 60
    assert plan["boot_disk_type"] == "pd-balanced"
    assert plan["max_workers"] == 4
    assert plan["prefetch_workers"] == 16
    assert plan["max_run_duration"] == "86400s"
    assert plan["max_retries"] == 4
    assert plan["quota_safety_buffers"]["preemptible_cpus"] == 8
    assert plan["quota_safety_buffers"]["in_use_addresses"] == 1
    assert plan["quota_safety_buffers"]["e2_cpus_tracked"] is True
    assert plan["job_count"] == len(COASTAL_UHD_REGIONS) + len(LAND_UHD_REGIONS)
    assert plan["rclone_config_remote_path"] == "/root/rclone.conf"
    assert plan["systemd_unit"] == "imagery-uhd-region"

    # Security / lifecycle invariants
    assert "/dev/shm/rclone.conf" not in src
    assert "remote_has_complete_region" in src
    assert "PREEMPTIBLE_CPUS" in src
    assert "IN_USE_ADDRESSES" in src
    assert "E2_CPUS" in src
    assert "--prefetch-workers" in src
    assert "gcloud compute regions describe" in src
    assert "systemd-run --unit=imagery-uhd-region" in src
    assert "trap self_delete EXIT" in src
    assert "compute.googleapis.com/compute/v1/projects/" in src
    assert "shutdown -h now" in src
    assert "--instance-termination-action=DELETE" in src
    assert "--scopes=cloud-platform" in src
    assert "nsm-img-uhd-" in src
    assert "marinezim-build-" in src  # only in comments/audit note, never deleted!
