"""Verification tests for multi-region spec, remote Docker builder, and GCP Spot dry-run."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "docs" / "MULTI_REGION_SPEC.md"
DOCKERFILE_PATH = REPO_ROOT / "deploy" / "builder" / "Dockerfile.builder"
REMOTE_BUILD_SCRIPT_PATH = REPO_ROOT / "scripts" / "build_region_remote.sh"
FLEET_SCRIPT_PATH = REPO_ROOT / "scripts" / "gcp_fleet_build.sh"


def _extract_plan_json(stdout: str) -> dict:
    start_marker = "--- PLAN_JSON_BEGIN ---"
    end_marker = "--- PLAN_JSON_END ---"
    assert start_marker in stdout and end_marker in stdout, "Missing JSON plan markers in output"
    raw = stdout.split(start_marker, 1)[1].split(end_marker, 1)[0].strip()
    return json.loads(raw)


def test_scripts_exist_executable_and_pass_bash_syntax() -> None:
    for script in (REMOTE_BUILD_SCRIPT_PATH, FLEET_SCRIPT_PATH):
        assert script.exists(), f"Missing script: {script}"
        assert os.access(script, os.X_OK), f"Script is not executable: {script}"
        res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"bash -n failed for {script}: {res.stderr}"


def test_gcp_fleet_dry_run_regions_and_zero_cloud_calls(tmp_path: Path) -> None:
    # Stub gcloud to fail immediately if anything tries to invoke it during --dry-run
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_gcloud = fake_bin / "gcloud"
    fake_gcloud.write_text("#!/usr/bin/env bash\necho 'gcloud MUST NOT be called in --dry-run' >&2\nexit 99\n", encoding="utf-8")
    fake_gcloud.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

    proc = subprocess.run(
        [
            str(FLEET_SCRIPT_PATH),
            "--dry-run",
            "--regions",
            "us-nc-pisgah,us-co-front-range",
            "--selective-lidar-slope-deg",
            "5",
            "--workers",
            "48",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Dry-run failed: {proc.stderr}\n{proc.stdout}"
    assert "us-nc-pisgah" in proc.stdout
    assert "us-co-front-range" in proc.stdout

    plan = _extract_plan_json(proc.stdout)
    assert plan["region_count"] == 2
    slugs = [r["region"] for r in plan["regions"]]
    assert slugs == ["us-nc-pisgah", "us-co-front-range"]

    for entry in plan["regions"]:
        assert len(entry["bbox"]) == 4
        assert entry["estimated_area_km2"] > 0
        assert entry["estimated_tiles"] > 0
        assert entry["estimated_zim_gb"] > 0
        assert entry["machine_type"] in ("c4d-standard-48-lssd", "n4d-standard-48")
        assert entry["estimated_wall_minutes"] > 0
        lo, hi = entry["estimated_spot_usd_range"]
        assert 0 < lo <= hi


def test_gcp_fleet_waves_dry_run() -> None:
    for wave in ("pilot", "west", "east", "conus"):
        proc = subprocess.run(
            [str(FLEET_SCRIPT_PATH), "--dry-run", "--wave", wave, "--selective-lidar-slope-deg", "8"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Wave {wave} dry-run failed: {proc.stderr}"
        plan = _extract_plan_json(proc.stdout)
        assert plan["wave"] == wave
        assert plan["region_count"] >= 1


def test_gcp_fleet_refuses_live_run_without_confirm_billable(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_gcloud = fake_bin / "gcloud"
    fake_gcloud.write_text("#!/usr/bin/env bash\necho 'gcloud MUST NOT be called without --confirm-billable' >&2\nexit 99\n", encoding="utf-8")
    fake_gcloud.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

    proc = subprocess.run(
        [str(FLEET_SCRIPT_PATH), "--regions", "us-nc-pisgah"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0, "Live run without --confirm-billable MUST fail"
    assert "--confirm-billable" in proc.stderr


def test_dockerfile_builder_structure() -> None:
    assert DOCKERFILE_PATH.exists(), f"Missing Dockerfile: {DOCKERFILE_PATH}"
    content = DOCKERFILE_PATH.read_text(encoding="utf-8")
    assert "python:3.12-slim" in content
    assert "amd64" in content
    for pkg in (
        "rasterio",
        "shapely",
        "pyproj",
        "numpy",
        "mercantile",
        "pmtiles",
        "Pillow",
        "requests",
        "libzim",
        "beautifulsoup4",
        "lxml",
        "click",
    ):
        assert pkg in content, f"Missing dependency {pkg} in Dockerfile.builder"
    assert "pyproject.toml" in content
    assert "WORKDIR /app" in content
    assert 'VOLUME ["/out"]' in content
    assert "ENTRYPOINT" in content


def test_remote_build_script_contract() -> None:
    content = REMOTE_BUILD_SCRIPT_PATH.read_text(encoding="utf-8")
    for expected in (
        "us-nc-pisgah",
        "user@builder.example.org",
        "TERRA_BUILDER_BASE",
        "/mnt/runner-work/terrazim-builder",
        "Dockerfile.builder",
        "viewer/dist/",
        "terrazim build-region",
        "--selective-lidar-slope-deg",
        "--viewer-dir /app/viewer_dist",
        "--dist-dir /out/",
        "--zim-path /out/",
        "--pack-zim",
        "df -h /",
        "manifest.json",
    ):
        assert expected in content, f"Missing expected contract token '{expected}' in build_region_remote.sh"


def test_multi_region_spec_sections_present() -> None:
    assert SPEC_PATH.exists(), f"Missing spec: {SPEC_PATH}"
    text = SPEC_PATH.read_text(encoding="utf-8")
    for required_phrase in (
        "Copernicus",
        "1° × 1°",
        "tnmaccess.nationalmap.gov/api/v1/products",
        "0.12°",
        "0.25°",
        "< 4 GiB",
        "--selective-lidar-slope-deg",
        "StreetZIM",
        "OpenMapTiles",
        "Remote Build",
        "57 GiB",
        "c4d-standard-48-lssd",
        "us-nc-pisgah",
        "Self-Hosted Seeder",
        "/browser",
        "--confirm-billable",
    ):
        assert required_phrase in text, f"Missing required phrase '{required_phrase}' in MULTI_REGION_SPEC.md"


def test_fetch_and_clip_geotiff_missing_ok_returns_none_on_404(tmp_path: Path, monkeypatch) -> None:
    import rasterio
    import requests
    from terrazim.fetch import dem

    def fake_open(*args, **kwargs):
        raise rasterio.errors.RasterioIOError("HTTP response code: 404")

    def boom_stream(*args, **kwargs):
        raise AssertionError("Should not fall back to streaming HTTP download on 404 when missing_ok=True")

    monkeypatch.setattr(dem.rasterio, "open", fake_open)
    monkeypatch.setattr(dem, "_streaming_download", boom_stream)

    res = dem.fetch_and_clip_geotiff(
        "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N25_00_W097_00_DEM/Copernicus_DSM_COG_10_N25_00_W097_00_DEM.tif",
        (-97.5, 25.2, -97.1, 25.6),
        tmp_path / "clip.tif",
        use_vsicurl=True,
        missing_ok=True,
    )
    assert res is None

    class FakeResp:
        status_code = 404

    def fake_404_stream(url: str, dest: Path, timeout: int = 60):
        raise requests.HTTPError("404 Not Found", response=FakeResp())

    monkeypatch.setattr(dem, "_streaming_download", fake_404_stream)
    res2 = dem.fetch_and_clip_geotiff(
        "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N25_00_W097_00_DEM/Copernicus_DSM_COG_10_N25_00_W097_00_DEM.tif",
        (-97.5, 25.2, -97.1, 25.6),
        tmp_path / "clip2.tif",
        use_vsicurl=False,
        missing_ok=True,
    )
    assert res2 is None


def test_coastal_404_and_ocean_chunk_skip_in_chunked_builder(tmp_path: Path, monkeypatch) -> None:
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds
    from terrazim.regions import RegionSpec
    from terrazim.tiles import chunked_builder

    # Create one local land DEM GeoTIFF covering (-83.0, 35.0, -82.0, 36.0)
    land_tif = tmp_path / "land.tif"
    arr = np.full((64, 64), 450.0, dtype=np.float32)
    with rasterio.open(
        land_tif,
        "w",
        driver="GTiff",
        height=64,
        width=64,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_bounds(-83.0, 35.0, -82.0, 36.0, 64, 64),
        nodata=-9999.0,
    ) as dst:
        dst.write(arr, 1)

    ocean_url = "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N35_00_W075_00_DEM/Copernicus_DSM_COG_10_N35_00_W075_00_DEM.tif"
    land_url = "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N35_00_W083_00_DEM/Copernicus_DSM_COG_10_N35_00_W083_00_DEM.tif"

    from terrazim.fetch import dem as fetch_dem
    orig_clip = fetch_dem.fetch_and_clip_geotiff

    def fake_fetch_and_clip(url: str, bbox_4326, out_path: Path, *, use_vsicurl: bool = True, nodata: float = -9999.0, missing_ok: bool = False):
        if url == ocean_url:
            assert missing_ok is True
            return None
        if url == land_url:
            return orig_clip(str(land_tif), bbox_4326, out_path, use_vsicurl=False, nodata=nodata, missing_ok=missing_ok)
        return None

    tnm_calls = []

    def fake_discover(bbox, *args, **kwargs):
        tnm_calls.append(bbox)
        return {"cop30_urls": [], "usgs10m_urls": [], "usgs1m_urls": []}

    monkeypatch.setattr(chunked_builder, "fetch_and_clip_geotiff", fake_fetch_and_clip)
    monkeypatch.setattr(chunked_builder, "discover_region_sources", fake_discover)
    monkeypatch.setattr(chunked_builder, "build_region_pois_geojson", lambda reg, output_path: output_path)

    reg = RegionSpec(
        slug="us-test-coast",
        title="Test Coast",
        bbox=(-82.8, 35.1, -74.6, 35.6),
        center=(-78.7, 35.35),
        min_zoom=8,
        max_zoom=12,
        lidar_min_zoom=14,
        lidar_max_zoom=14,
        chunk_deg=2.0,
    )
    out_dir = tmp_path / "dist"
    manifest = chunked_builder.build_region_chunked(
        reg,
        dist_dir=out_dir,
        workers=1,
        data_only=True,
        generate_compare=False,
        include_hydrography=False,
        sources={
            "cop30_urls": [land_url, ocean_url],
            "usgs10m_urls": [],
            "usgs1m_urls": [],
            "per_chunk_discovery": True,
        },
    )
    assert manifest["tiers"]["terrain-base"]["tile_count"] > 0
    # Open-ocean chunks must skip per-chunk TNM discovery completely
    assert len(tnm_calls) < len(chunked_builder.split_bbox_into_chunks(reg.bbox, reg.chunk_deg))


def test_gcp_fleet_conus_states_wave_and_detached_runner(tmp_path: Path) -> None:
    from terrazim.regions import REGIONS

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_gcloud = fake_bin / "gcloud"
    fake_gcloud.write_text("#!/usr/bin/env bash\nexit 99\n", encoding="utf-8")
    fake_gcloud.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

    proc = subprocess.run(
        [str(FLEET_SCRIPT_PATH), "--dry-run", "--wave", "conus-states", "--selective-lidar-slope-deg", "8"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"conus-states dry-run failed: {proc.stderr}\n{proc.stdout}"
    plan = _extract_plan_json(proc.stdout)
    assert plan["wave"] == "conus-states"
    assert plan["region_count"] == 44
    assert plan["max_run_duration"] == "86400s"
    assert plan["max_parallel"] == 8
    slugs = [r["region"] for r in plan["regions"]]
    assert "us-tx-west" in slugs and "us-tx-east" in slugs and "us-fl" in slugs and "us-ca" in slugs
    for slug in slugs:
        assert slug in REGIONS, f"conus-states slug {slug!r} missing from terrazim.regions.REGIONS"

    script_src = FLEET_SCRIPT_PATH.read_text(encoding="utf-8")
    assert "trap cleanup_local_only EXIT" in script_src
    assert "trap cleanup_vms EXIT" not in script_src
    assert "systemd-run --unit=terrazim-build" in script_src
    assert "discover_live_vms" in script_src
    assert "trap self_delete EXIT" in script_src

    for extra_wave, expected_count, must_contain in [
        ("us-all", 49, ("us-hi", "us-ak-southcentral")),
        ("canada", 7, ("ca-bc", "ca-on", "ca-qc")),
        ("north-america", 56, ("us-ca", "us-hi", "us-ak-aleutians", "ca-yt-nt")),
    ]:
        p2 = subprocess.run(
            [str(FLEET_SCRIPT_PATH), "--dry-run", "--wave", extra_wave, "--selective-lidar-slope-deg", "8"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert p2.returncode == 0, f"{extra_wave} dry-run failed: {p2.stderr}"
        pl2 = _extract_plan_json(p2.stdout)
        assert pl2["region_count"] == expected_count
        s2 = {r["region"] for r in pl2["regions"]}
        for slug in must_contain:
            assert slug in s2 and slug in REGIONS


def test_fast_lossless_webp_bit_exact_roundtrip() -> None:
    import io
    import numpy as np
    from PIL import Image
    from terrazim.tiles.terrain_rgb import decode_terrain_rgb, encode_terrain_rgb

    rng = np.random.default_rng(42)
    # 0.1m quantized steps spanning [-50.0 m, 4392.3 m]
    elev_m = (rng.integers(-500, 43924, size=(256, 256), dtype=np.int32) / 10.0).astype(np.float64)
    rgb = encode_terrain_rgb(elev_m)
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="WEBP", lossless=True, quality=50, method=1)
    buf.seek(0)
    reloaded = np.asarray(Image.open(buf).convert("RGB"), dtype=np.uint8)
    assert np.array_equal(rgb, reloaded)
    decoded = decode_terrain_rgb(reloaded)
    assert float(np.max(np.abs(decoded - elev_m))) < 1e-6


def test_chunked_builder_checkpoint_write_and_resume(tmp_path: Path, monkeypatch) -> None:
    import io
    import tarfile
    import numpy as np
    import pytest
    import rasterio
    from rasterio.transform import from_bounds
    from terrazim.fetch import dem as fetch_dem
    from terrazim.regions import RegionSpec
    from terrazim.tiles import chunked_builder

    dem_tif = tmp_path / "dem.tif"
    grad = np.linspace(300.0, 1400.0, 128 * 128, dtype=np.float32).reshape((128, 128))
    with rasterio.open(
        dem_tif,
        "w",
        driver="GTiff",
        height=128,
        width=128,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_bounds(-83.2, 34.8, -81.8, 36.2, 128, 128),
        nodata=-9999.0,
    ) as dst:
        dst.write(grad, 1)

    cop_url = "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N35_00_W083_00_DEM/Copernicus_DSM_COG_10_N35_00_W083_00_DEM.tif"
    orig_clip = fetch_dem.fetch_and_clip_geotiff
    fail_state = {"fail_chunk": None, "clip_calls": 0, "discover_calls": 0}

    def fake_clip(url: str, bbox_4326, out_path: Path, *, use_vsicurl: bool = True, nodata: float = -9999.0, missing_ok: bool = False):
        fail_state["clip_calls"] += 1
        if fail_state["fail_chunk"] and fail_state["fail_chunk"] in str(out_path):
            raise RuntimeError("Simulated Spot preemption")
        return orig_clip(str(dem_tif), bbox_4326, out_path, use_vsicurl=False, nodata=nodata, missing_ok=missing_ok)

    def fake_discover(bbox, *args, **kwargs):
        fail_state["discover_calls"] += 1
        return {"cop30_urls": [], "usgs10m_urls": [], "usgs1m_urls": []}

    def fake_pois(reg, output_path: Path) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
        return output_path

    monkeypatch.setattr(chunked_builder, "fetch_and_clip_geotiff", fake_clip)
    monkeypatch.setattr(chunked_builder, "discover_region_sources", fake_discover)
    monkeypatch.setattr(chunked_builder, "build_region_pois_geojson", fake_pois)

    reg = RegionSpec(
        slug="us-test-ckpt",
        title="Test Checkpoint",
        bbox=(-83.0, 35.0, -82.6, 35.4),
        center=(-82.8, 35.2),
        min_zoom=10,
        max_zoom=12,
        lidar_min_zoom=14,
        lidar_max_zoom=14,
        chunk_deg=0.2,
        selective_lidar_slope_deg=0.0,
    )
    src_spec = {
        "cop30_urls": [cop_url],
        "usgs10m_urls": [],
        "usgs1m_urls": [],
        "per_chunk_discovery": True,
    }

    # 1. Cold baseline for parity check
    cold_manifest = chunked_builder.build_region_chunked(
        reg,
        dist_dir=tmp_path / "dist_cold",
        workers=1,
        data_only=True,
        generate_compare=False,
        include_hydrography=False,
        sources=src_spec,
    )
    cold_clip_calls = fail_state["clip_calls"]

    # 2. Simulate Spot preemption on chunk 2 (after checkpoint_every=2 flushed coarse_base.tar + chunk_batch_0001.tar)
    ckpt_dir = tmp_path / "ckpts"
    fail_state["clip_calls"] = 0
    fail_state["discover_calls"] = 0
    fail_state["fail_chunk"] = "chunk_0002"
    with pytest.raises(RuntimeError, match="Simulated Spot preemption"):
        chunked_builder.build_region_chunked(
            reg,
            dist_dir=tmp_path / "dist_interrupted",
            workers=1,
            data_only=True,
            generate_compare=False,
            include_hydrography=False,
            sources=src_spec,
            checkpoint_dir=ckpt_dir,
            checkpoint_every=2,
        )

    assert (ckpt_dir / "checkpoint_state.json").exists()
    assert (ckpt_dir / "coarse_base.tar").exists()
    assert (ckpt_dir / "chunk_batch_0001.tar").exists()
    interrupted_state = json.loads((ckpt_dir / "checkpoint_state.json").read_text(encoding="utf-8"))
    assert interrupted_state["coarse_done"] is True
    assert interrupted_state["completed_chunks"] == [0, 1]

    # 3. Resume on a fresh VM directory using the checkpoint directory
    fail_state["clip_calls"] = 0
    fail_state["discover_calls"] = 0
    fail_state["fail_chunk"] = None
    resumed_dist = tmp_path / "dist_resumed"
    resumed_manifest = chunked_builder.build_region_chunked(
        reg,
        dist_dir=resumed_dist,
        workers=1,
        data_only=True,
        generate_compare=False,
        include_hydrography=False,
        sources=src_spec,
        checkpoint_dir=ckpt_dir,
        checkpoint_every=2,
    )
    assert fail_state["discover_calls"] == 2  # Skipped chunks 0 and 1
    assert fail_state["clip_calls"] < cold_clip_calls  # Skipped coarse pass + chunks 0 and 1
    assert resumed_manifest["tiers"]["terrain-base"]["tile_count"] == cold_manifest["tiers"]["terrain-base"]["tile_count"]
    assert resumed_manifest["tiers"]["terrain-lidar"]["tile_count"] == cold_manifest["tiers"]["terrain-lidar"]["tile_count"]
    assert resumed_manifest["pmtiles_bytes"] > 0

    # 4. Path-traversal guard on checkpoint extraction
    bad_tar = tmp_path / "bad.tar"
    with tarfile.open(bad_tar, "w") as tf:
        info = tarfile.TarInfo(name="../evil.txt")
        data = b"nope"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    with pytest.raises(ValueError, match="Unsafe"):
        chunked_builder._safe_extract_checkpoint_tar(bad_tar, tmp_path / "extract_target")


def test_gcp_fleet_checkpoint_and_continue_contract() -> None:
    script_src = FLEET_SCRIPT_PATH.read_text(encoding="utf-8")
    for token in (
        "--checkpoint-dir /out/checkpoints",
        "--checkpoint-every {checkpoint_every}",
        'CHECKPOINT_EVERY="15"',
        "--no-pmtiles",
        "REGION_VCPU_LIMIT",
        '"c4-"',
        "us-south1-a",
        "us-west1-a",
        "c4d-standard-16-lssd",
        "c4-standard-16-lssd",
        "c4d-standard-16",
        "c4-standard-16",
        "try_reserve_region",
        "on_preempt",
        "sync_checkpoints",
        "/root/rclone.conf",
        'rclone --config "${{RCLONE_CFG}}" purge',
        "REQUIRE_UPLOAD",
        "--drive-chunk-size 128M",
        "--retries 15",
        "sleep 120",
        "range(3)",
        "failed_regions",
    ):
        assert token in script_src, f"Missing '{token}' in gcp_fleet_build.sh"
    assert "/dev/shm/rclone.conf" not in script_src, "Unsafe /dev/shm/rclone.conf reference still present"


def test_gcp_fleet_16vcpu_dry_run_and_canada_no_pmtiles(tmp_path: Path, monkeypatch) -> None:
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds
    from terrazim.fetch import dem as fetch_dem
    from terrazim.regions import RegionSpec
    from terrazim.tiles import chunked_builder

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_gcloud = fake_bin / "gcloud"
    fake_gcloud.write_text("#!/usr/bin/env bash\nexit 99\n", encoding="utf-8")
    fake_gcloud.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

    proc = subprocess.run(
        [
            str(FLEET_SCRIPT_PATH),
            "--dry-run",
            "--wave",
            "north-america",
            "--workers",
            "16",
            "--max-parallel",
            "20",
            "--selective-lidar-slope-deg",
            "8",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"16-vCPU dry-run failed: {proc.stderr}\n{proc.stdout}"
    plan = _extract_plan_json(proc.stdout)
    assert plan["region_count"] == 56
    assert plan["workers"] == 16
    assert plan["max_parallel"] == 20
    for entry in plan["regions"]:
        assert entry["machine_type"] in ("c4d-standard-16-lssd", "n4d-standard-16")

    # Verify export_pmtiles=False and ca-* TNM discovery skip
    dem_tif = tmp_path / "ca_dem.tif"
    arr = np.full((64, 64), 700.0, dtype=np.float32)
    with rasterio.open(
        dem_tif,
        "w",
        driver="GTiff",
        height=64,
        width=64,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_bounds(-120.2, 49.8, -119.3, 50.7, 64, 64),
        nodata=-9999.0,
    ) as dst:
        dst.write(arr, 1)

    orig_clip = fetch_dem.fetch_and_clip_geotiff
    discover_calls = []

    monkeypatch.setattr(
        chunked_builder,
        "fetch_and_clip_geotiff",
        lambda url, bbox_4326, out_path, *, use_vsicurl=True, nodata=-9999.0, missing_ok=False: orig_clip(
            str(dem_tif), bbox_4326, out_path, use_vsicurl=False, nodata=nodata, missing_ok=missing_ok
        ),
    )
    monkeypatch.setattr(
        chunked_builder,
        "discover_region_sources",
        lambda bbox, *a, **kw: discover_calls.append(bbox) or {"cop30_urls": [], "usgs10m_urls": [], "usgs1m_urls": []},
    )
    monkeypatch.setattr(
        chunked_builder,
        "build_region_pois_geojson",
        lambda reg, output_path: output_path.parent.mkdir(parents=True, exist_ok=True)
        or output_path.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
        or output_path,
    )

    reg = RegionSpec(
        slug="ca-test-bc",
        title="Canada Test",
        bbox=(-120.0, 50.0, -119.5, 50.5),
        center=(-119.75, 50.25),
        min_zoom=10,
        max_zoom=11,
        lidar_min_zoom=14,
        lidar_max_zoom=14,
        chunk_deg=0.25,
        selective_lidar_slope_deg=0.0,
    )
    manifest = chunked_builder.build_region_chunked(
        reg,
        dist_dir=tmp_path / "dist_ca",
        workers=1,
        data_only=True,
        generate_compare=False,
        include_hydrography=False,
        export_pmtiles=False,
        sources={
            "cop30_urls": ["https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N50_00_W120_00_DEM/Copernicus_DSM_COG_10_N50_00_W120_00_DEM.tif"],
            "usgs10m_urls": [],
            "usgs1m_urls": [],
            "per_chunk_discovery": True,
        },
    )
    assert discover_calls == []
    assert manifest["pmtiles_path"] is None
    assert manifest["pmtiles_bytes"] == 0
    assert not list((tmp_path / "dist_ca").glob("*.pmtiles"))


def test_canada_native_30m_specs_and_roadmap_docs() -> None:
    from terrazim.regions import REGIONS

    ca_slugs = [s for s in REGIONS if s.startswith("ca-")]
    assert len(ca_slugs) == 7
    for slug in ca_slugs:
        spec = REGIONS[slug]
        assert spec.min_zoom == 8 and spec.max_zoom == 13, f"{slug} should be z8-z13"
        assert spec.lidar_max_zoom < spec.lidar_min_zoom, f"{slug} must skip upsampled z14-z15"
        assert spec.chunk_deg == 1.0, f"{slug} should use chunk_deg=1.0"

    spec_text = SPEC_PATH.read_text(encoding="utf-8")
    for required in ("NRCan HRDEM", "ArcticDEM", "openmapzim.bootstrap.v1", "750 GB / 24h"):
        assert required in spec_text, f"Missing '{required}' in MULTI_REGION_SPEC.md"
