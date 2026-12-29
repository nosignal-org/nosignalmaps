"""TDD suite for zero-bloat Hi-Res ImageryZIM Coastal-vs-Land pipeline & FL Keys/Miami pilot."""

from __future__ import annotations

import json
import subprocess
import tarfile
from pathlib import Path
from typing import Any

from unittest.mock import patch

import numpy as np
import pytest
from click.testing import CliRunner
from libzim.reader import Archive
from PIL import Image

from terrazim.cli import main as cli_main
from terrazim.fetch import imagery as imagery_mod
from terrazim.fetch.imagery import (
    NaipSasTokenManager,
    _BoundedCogCache,
    _clip_tile_from_naip_items,
    dedup_naip_items_by_quad,
    encode_image_tile,
    evaluate_tile_purity,
    fetch_naip_cog_worklist,
    naip_gdal_env_options,
    paginate_pc_naip_stac,
)
from terrazim.fetch.tile_worklist import (
    DEFAULT_COASTAL_CHUNK_DEG,
    DEFAULT_LAND_CHUNK_DEG,
    FL_KEYS_MIAMI_PILOT_PRESET,
    TileChunk,
    TileWorklist,
    build_fl_keys_miami_pilot_worklists,
    build_imagery_worklists_from_masks,
    morton_encode,
    morton_sort_tiles,
)
from terrazim.zim.imagery_pack import build_imagery_uhd_pilot, pack_imagery_worklist_zims
from terrazim.zim.zim_index import (
    validate_imagery_license_purity,
    verify_zero_tile_overlap,
    verify_zim_qa,
)

ROOT = Path(__file__).resolve().parents[1]


def _make_textured_tile(seed: int = 1, size: int = 64) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(30, 225, size=(size, size, 3), dtype=np.uint8)


def _save_webp(path: Path, arr: np.ndarray, quality: int = 72) -> bytes:
    encoded = encode_image_tile(Image.fromarray(arr, mode="RGB"), tile_format="webp", quality=quality)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded)
    return encoded


def test_morton_ordering_and_determinism() -> None:
    assert morton_encode(0, 0) == 0
    assert morton_encode(1, 0) == 1
    assert morton_encode(0, 1) == 2
    assert morton_encode(1, 1) == 3
    assert morton_encode(2, 0) == 4
    tiles = [(15, 1, 1), (14, 0, 1), (14, 1, 0), (14, 0, 0), (14, 1, 1), (14, 1, 0)]
    ordered = morton_sort_tiles(tiles)
    assert ordered == [(14, 0, 0), (14, 1, 0), (14, 0, 1), (14, 1, 1), (15, 1, 1)]


def test_fl_keys_miami_pilot_worklists_dedup_and_chunks(tmp_path: Path) -> None:
    coastal_wl, land_wl = build_fl_keys_miami_pilot_worklists()

    assert coastal_wl.chunk_deg == DEFAULT_COASTAL_CHUNK_DEG
    assert land_wl.chunk_deg == DEFAULT_LAND_CHUNK_DEG
    assert coastal_wl.dedup_owner == "coastal"
    assert land_wl.dedup_owner == "coastal"

    # Must include z14-z17 plus z18 harbor boxes
    assert {14, 15, 16, 17, 18}.issubset(set(coastal_wl.zooms))
    assert set(coastal_wl.tiles_by_zoom()[18])
    assert "key_west_bight" in FL_KEYS_MIAMI_PILOT_PRESET["harbor_z18_boxes"]
    assert "government_cut_portmiami" in FL_KEYS_MIAMI_PILOT_PRESET["harbor_z18_boxes"]

    # Strict dedup: T_land[z] = T_land_raw[z] - T_coastal[z]
    assert land_wl.metadata["dedup_removed_count"] > 0
    assert coastal_wl.tile_key_set().intersection(land_wl.tile_key_set()) == set()
    assert len(land_wl.tiles) > 0

    # Round-trip JSON serialization preserves exact Morton ordering
    saved = coastal_wl.save_json(tmp_path / "coastal.json")
    reloaded = TileWorklist.load_json(saved)
    assert reloaded.tiles == coastal_wl.tiles
    assert len(reloaded.chunks) == len(coastal_wl.chunks)


def test_arbitrary_geojson_mask_compilation(tmp_path: Path) -> None:
    coastal_gj = tmp_path / "coastal.geojson"
    land_gj = tmp_path / "land.geojson"
    coastal_gj.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "shore"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[-80.20, 25.75], [-80.17, 25.75], [-80.17, 25.78], [-80.20, 25.78], [-80.20, 25.75]]],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    land_gj.write_text(
        json.dumps(
            {
                "type": "Feature",
                "properties": {"name": "urban"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[-80.28, 25.74], [-80.18, 25.74], [-80.18, 25.79], [-80.28, 25.79], [-80.28, 25.74]]],
                },
            }
        ),
        encoding="utf-8",
    )
    c_wl, l_wl = build_imagery_worklists_from_masks(
        coastal_gj,
        land_gj,
        coastal_zooms=[14, 15],
        land_zooms=[14, 15],
        harbor_boxes=[[-80.19, 25.76, -80.18, 25.77]],
        harbor_zoom=18,
    )
    assert 18 in c_wl.tiles_by_zoom()
    assert l_wl.metadata["dedup_removed_count"] > 0
    assert c_wl.tile_key_set().intersection(l_wl.tile_key_set()) == set()


def test_stac_pagination_and_no_8_cap() -> None:
    calls: list[tuple[str, str]] = []

    class _Resp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    class _Session:
        def post(self, url: str, json: dict[str, Any] | None = None, timeout: int = 25) -> _Resp:
            calls.append(("POST", url))
            if not (json or {}).get("token"):
                feats = [
                    {
                        "id": f"fl_m_250800{i}_nw_17_060_20240101",
                        "properties": {"datetime": "2024-01-01T00:00:00Z"},
                        "assets": {"image": {"href": f"https://example.invalid/naip_{i}.tif"}},
                    }
                    for i in range(6)
                ]
                return _Resp(
                    {
                        "features": feats,
                        "links": [
                            {
                                "rel": "next",
                                "method": "POST",
                                "href": url,
                                "merge": True,
                                "body": {"token": "page2"},
                            }
                        ],
                    }
                )
            feats2 = [
                {
                    "id": f"fl_m_250800{i}_nw_17_060_20240201",
                    "properties": {"datetime": "2024-02-01T00:00:00Z"},
                    "assets": {"image": {"href": f"https://example.invalid/naip_{i}.tif"}},
                }
                for i in range(6, 12)
            ]
            # Also include one older duplicate of quad 0 to verify newest-wins dedup
            feats2.append(
                {
                    "id": "fl_m_2508000_nw_17_060_20200101",
                    "properties": {"datetime": "2020-01-01T00:00:00Z"},
                    "assets": {"image": {"href": "https://example.invalid/naip_0_old.tif"}},
                }
            )
            return _Resp({"features": feats2, "links": []})

    items = paginate_pc_naip_stac((-80.3, 25.6, -80.1, 25.8), session=_Session(), limit=6)
    assert len(calls) == 2
    assert len(items) == 13
    deduped = dedup_naip_items_by_quad(items)
    # All 12 unique quads kept (NO >= 8 cap!)
    assert len(deduped) == 12
    assert all("old" not in it["assets"]["image"]["href"] for it in deduped)


def test_sas_token_auto_refresh_before_expiry() -> None:
    now = {"t": 1000.0}
    issued = {"n": 0}

    class _TokResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._p = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._p

    class _TokSession:
        def get(self, url: str, timeout: int = 25) -> _TokResp:
            issued["n"] += 1
            # 2026-01-01T00:00:00Z is far in future; test explicit epoch via ISO string matching now + 600s
            from datetime import datetime, timezone

            exp = datetime.fromtimestamp(now["t"] + 600.0, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            return _TokResp({"token": f"sv=2023-01-01&se={exp}&sig=tok{issued['n']}", "msft:expiry": exp})

    mgr = NaipSasTokenManager(session=_TokSession(), refresh_margin_s=180.0, now_fn=lambda: now["t"])
    u1 = mgr.sign_href("https://example.invalid/a.tif")
    assert "sig=tok1" in u1
    assert mgr.refresh_count == 1

    # Within TTL -> cached token reused
    now["t"] += 200.0
    u2 = mgr.sign_href(u1)
    assert "sig=tok1" in u2
    assert mgr.refresh_count == 1

    # Within refresh margin (< 180s remaining) -> auto-refreshes and replaces old sig
    now["t"] += 250.0
    u3 = mgr.sign_href(u1)
    assert "sig=tok2" in u3 and "sig=tok1" not in u3
    assert mgr.refresh_count == 2


def test_bounded_cog_cache_eviction() -> None:
    events: list[tuple[str, str]] = []

    class _FakeDs:
        def __init__(self, url: str) -> None:
            self.url = url

        def close(self) -> None:
            events.append(("close", self.url))

    def _opener(url: str) -> _FakeDs:
        events.append(("open", url))
        return _FakeDs(url)

    cache = _BoundedCogCache(max_open=2, opener=_opener)
    cache.get("a", "a?sig=1")
    cache.get("b", "b?sig=1")
    assert len(cache) == 2
    cache.get("c", "c?sig=1")
    assert len(cache) == 2
    assert ("close", "a?sig=1") in events
    # Rotating SAS token on b closes old handle and reopens
    cache.get("b", "b?sig=2")
    assert ("close", "b?sig=1") in events
    assert ("open", "b?sig=2") in events
    cache.close_all()
    assert len(cache) == 0


def test_tile_purity_gates() -> None:
    # 1. Partial black-border tile (< 99% valid) rejected
    partial = _make_textured_tile(seed=3, size=100)
    partial[:5, :, :] = 0  # 5% black border => valid_frac = 0.95
    rej, reason, stats = evaluate_tile_purity(Image.fromarray(partial, mode="RGB"), 16)
    assert rej is True
    assert reason == "partial_border"
    assert stats["valid_frac"] < 0.99

    # 2. Cloud-white tile (mean_luma > 240 && std < 10) rejected
    cloud = np.full((64, 64, 3), 248, dtype=np.uint8)
    rej_c, reason_c, _ = evaluate_tile_purity(Image.fromarray(cloud, mode="RGB"), 16)
    assert rej_c is True
    assert reason_c == "cloud_white"

    # 3. Mild coastal water gradient: std ~3.5 (between 3.0 and 4.5)
    #    Rejected for land (std < 4.5), ACCEPTED for coastal shallow water (std < 3.0)!
    ramp = np.zeros((64, 64, 3), dtype=np.uint8)
    vals = np.linspace(60, 72, 64, dtype=np.uint8)  # std ~= 3.52, dyn_range = 12 < 18
    ramp[:, :, 0] = vals[None, :]
    ramp[:, :, 1] = vals[None, :] + 10
    ramp[:, :, 2] = vals[None, :] + 25
    img_ramp = Image.fromarray(ramp, mode="RGB")
    rej_land, reason_land, _ = evaluate_tile_purity(img_ramp, 16, coastal_mode=False)
    rej_coast, reason_coast, _ = evaluate_tile_purity(img_ramp, 16, coastal_mode=True)
    assert rej_land is True and reason_land == "low_entropy"
    assert rej_coast is False and reason_coast is None

    # 4. Textured tile accepted
    tex = _make_textured_tile(seed=9, size=64)
    rej_t, reason_t, _ = evaluate_tile_purity(Image.fromarray(tex, mode="RGB"), 16)
    assert rej_t is False and reason_t is None


def test_fetch_naip_cog_worklist_resume_tarballs_and_telemetry(tmp_path: Path) -> None:
    tiles = [(16, 18100, 27900), (16, 18101, 27900), (16, 18100, 27901)]
    wl = TileWorklist(
        name="mini_coastal",
        tier="coastal-uhd",
        dedup_owner="coastal",
        chunk_deg=0.25,
        zooms=[16],
        tiles=tiles,
        chunks=[TileChunk("mini_c1", "coastal-uhd", (-80.2, 25.7, -80.1, 25.8), tuple(tiles))],
        coverage_boxes=[[-80.2, 25.7, -80.1, 25.8]],
        uhd_boxes=[[-80.2, 25.7, -80.1, 25.8]],
    )

    stac_items = [
        {
            "id": "fl_m_2508001_nw_17_060_20240101",
            "bbox": [-85.0, 20.0, -75.0, 30.0],
            "properties": {"datetime": "2024-01-01T00:00:00Z"},
            "assets": {"image": {"href": "https://example.invalid/mock.tif"}},
        }
    ]

    class _FakeTokMgr:
        refresh_count = 1

        def sign_href(self, href: str) -> str:
            return f"{href}?sig=ok"

    class _FakeDs:
        def close(self) -> None:
            return None

    tex_hwc = _make_textured_tile(seed=42, size=256)
    cloud_hwc = np.full((256, 256, 3), 248, dtype=np.uint8)

    def _pixel_reader(_ds: Any, tile: Any, _dst_crs: Any) -> np.ndarray:
        arr = cloud_hwc if tile.x == 18101 else tex_hwc
        return np.transpose(arr, (2, 0, 1))

    out_tiles = tmp_path / "tiles"
    tar_dir = tmp_path / "chunks"
    telemetry = tmp_path / "build_result.json"

    res1 = fetch_naip_cog_worklist(
        wl,
        out_tiles,
        chunk_tarball_dir=tar_dir,
        telemetry_path=telemetry,
        token_manager=_FakeTokMgr(),  # type: ignore[arg-type]
        stac_items=stac_items,
        cog_opener=lambda _u: _FakeDs(),
        pixel_reader=_pixel_reader,
        max_workers=2,
        skip_existing=True,
    )
    assert res1["total_tiles"] == 2
    assert res1["gated_tiles"] == 1
    assert res1["rejected_by_reason"]["cloud_white"] == 1
    assert res1["tiles_per_sec"] > 0
    assert res1["bytes_per_tile"] > 0
    assert telemetry.is_file()
    disk_tel = json.loads(telemetry.read_text(encoding="utf-8"))
    assert disk_tel["tiles_per_sec"] == res1["tiles_per_sec"]
    assert disk_tel["bytes_per_tile"] == res1["bytes_per_tile"]
    tar_path = tar_dir / "mini_c1.tar"
    assert tar_path.is_file()
    with tarfile.open(tar_path, "r") as tf:
        assert len(tf.getnames()) == 2

    # Remove extracted tile directory and resume purely from chunk tarball
    for p in list(out_tiles.rglob("*.webp")):
        p.unlink()
    res2 = fetch_naip_cog_worklist(
        wl,
        out_tiles,
        chunk_tarball_dir=tar_dir,
        telemetry_path=telemetry,
        token_manager=_FakeTokMgr(),  # type: ignore[arg-type]
        stac_items=[],
        skip_existing=True,
    )
    assert res2["chunks_skipped"] == 1
    assert res2["skipped_existing"] == 2
    assert res2["total_tiles"] == 2
    assert len(list(out_tiles.rglob("*.webp"))) == 2


def test_pack_v2_uncompressed_sharding_and_idx_cap(tmp_path: Path) -> None:
    tiles = [(16, 18100, 27900), (16, 18101, 27900), (16, 18100, 27901), (16, 18101, 27901)]
    tiles_dir = tmp_path / "tiles"
    tile_sizes = []
    for idx, (z, x, y) in enumerate(tiles):
        raw = _save_webp(tiles_dir / str(z) / str(x) / f"{y}.webp", _make_textured_tile(seed=100 + idx, size=128))
        tile_sizes.append(len(raw))

    wl = TileWorklist(
        name="shard_test",
        tier="coastal-uhd",
        dedup_owner="coastal",
        chunk_deg=0.25,
        zooms=[16],
        tiles=morton_sort_tiles(tiles),
        chunks=[],
        coverage_boxes=[[-80.2, 25.7, -80.1, 25.8]],
        uhd_boxes=[[-80.2, 25.7, -80.1, 25.8]],
    )
    # Force >= 2 shards using tight max_shard_bytes
    tight_cap = int(sum(tile_sizes) * 0.65)
    shards = pack_imagery_worklist_zims(
        wl,
        tiles_dir,
        tmp_path / "nosignal_imagery_coastal_test_2026-12.zim",
        title="Test Coastal Shard",
        region_slug="test-coastal-shard",
        layer_type="imagery-coastal-uhd",
        tier="coastal-uhd",
        priority_rank=31,
        max_shard_bytes=tight_cap,
    )
    assert len(shards) >= 2
    for s in shards:
        assert "_part" in Path(s["zim_path"]).name
        assert s["qa"]["ok"] is True
        assert s["qa"]["compressed_tile_count"] == 0
        assert s["qa"]["range_sliceable"] is True
        assert s["qa"]["archive_check_ok"] is True
        arc = Archive(s["zim_path"])
        cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
        assert cfg["schema"] == "terrazim.imagery-config.v2"
        assert cfg["layerKind"] == "imagery"
        assert cfg["layerType"] == "imagery-coastal-uhd"
        assert cfg["priorityRank"] == 31
        assert cfg["dedupOwner"] == "coastal"
        assert cfg["license"] == "Public-Domain"
        assert cfg["commercialUseAllowed"] is True
        assert cfg["uhdCoverageBoxes"] == [[-80.2, 25.7, -80.1, 25.8]]
        assert len(cfg["sourcesList"]) >= 1

    # Assert .zim.idx <= max_idx_bytes fails closed
    with pytest.raises(ValueError, match="exceeds cap"):
        verify_zim_qa(shards[0]["zim_path"], shards[0]["idx_path"], max_idx_bytes=16)


def test_qa_license_purity_and_zero_overlap_fail_closed() -> None:
    with pytest.raises(ValueError, match="License purity gate FAILED"):
        validate_imagery_license_purity(
            {
                "license": "CC-BY-NC-SA-4.0",
                "commercialUseAllowed": True,
                "sourcesList": [],
            }
        )
    with pytest.raises(ValueError, match="License purity gate FAILED"):
        validate_imagery_license_purity(
            {
                "license": "Public-Domain",
                "commercialUseAllowed": True,
                "sourcesList": [{"name": "EOX", "license": "CC-BY-NC-SA-4.0"}],
            }
        )
    ok = validate_imagery_license_purity(
        {
            "license": "Public-Domain",
            "commercialUseAllowed": True,
            "sourcesList": [{"name": "USDA NAIP", "license": "Public-Domain"}],
        },
        require_commercial_safe=True,
    )
    assert ok["ok"] is True

    # Zero-overlap verifier hard-fails on duplicate keys
    c_idx = {"zim_filename": "coastal.zim", "tiers": {"imagery": {"16/1/2": [0, 10], "16/1/3": [10, 10]}}}
    l_idx_bad = {"zim_filename": "land.zim", "tiers": {"imagery": {"16/1/3": [0, 10], "16/1/4": [10, 10]}}}
    with pytest.raises(ValueError, match="overlap"):
        verify_zero_tile_overlap(c_idx, l_idx_bad, raise_on_overlap=True)

    l_idx_ok = {"zim_filename": "land.zim", "tiers": {"imagery": {"16/1/4": [0, 10]}}}
    ov = verify_zero_tile_overlap(c_idx, l_idx_ok)
    assert ov["ok"] is True and ov["overlap_count"] == 0


def test_build_imagery_uhd_pilot_end_to_end_and_cli(tmp_path: Path) -> None:
    coastal_wl, land_wl = build_fl_keys_miami_pilot_worklists()
    c_tiles = tmp_path / "c_tiles"
    l_tiles = tmp_path / "l_tiles"

    # Stage small valid subset of disjoint tiles matching both worklists
    sample_arr = _make_textured_tile(seed=77, size=64)
    for z, x, y in coastal_wl.tiles[:6]:
        _save_webp(c_tiles / str(z) / str(x) / f"{y}.webp", sample_arr)
    for z, x, y in land_wl.tiles[:6]:
        _save_webp(l_tiles / str(z) / str(x) / f"{y}.webp", sample_arr)

    report = build_imagery_uhd_pilot(
        region="fl-keys-miami-pilot",
        tile_format="webp",
        taper_quality=True,
        work_dir=tmp_path / "work",
        dist_dir=tmp_path / "dist",
        version_tag="2026-12",
        coastal_tiles_dir=c_tiles,
        land_tiles_dir=l_tiles,
    )
    assert report["all_checks_passed"] is True
    assert report["dedup_removed_from_land"] > 0

    c_zim = tmp_path / "dist" / "nosignal_imagery_coastal_fl_keys_miami_pilot_2026-12.zim"
    l_zim = tmp_path / "dist" / "nosignal_imagery_uhd_miami_dade_pilot_2026-12.zim"
    qa_path = tmp_path / "dist" / "pilot_qa_report.json"
    assert c_zim.is_file() and Path(f"{c_zim}.idx").is_file()
    assert l_zim.is_file() and Path(f"{l_zim}.idx").is_file()
    assert qa_path.is_file()

    # Cross-pack overlap is strictly zero
    assert report["cross_pack_overlap_checks"][0]["overlap_count"] == 0

    # Verify v2 metadata in both packs
    c_cfg = json.loads(bytes(Archive(str(c_zim)).get_entry_by_path("map-config.json").get_item().content))
    l_cfg = json.loads(bytes(Archive(str(l_zim)).get_entry_by_path("map-config.json").get_item().content))
    assert c_cfg["layerType"] == "imagery-coastal-uhd" and c_cfg["priorityRank"] == 31
    assert l_cfg["layerType"] == "imagery-land-uhd" and l_cfg["priorityRank"] == 30
    assert c_cfg["commercialUseAllowed"] is True and l_cfg["commercialUseAllowed"] is True

    # CLI help check
    runner = CliRunner()
    h = runner.invoke(cli_main, ["build-imagery-uhd-pilot", "--help"])
    assert h.exit_code == 0
    for flag in ("--region", "--format", "--taper-quality", "--work-dir", "--dist-dir", "--max-workers"):
        assert flag in h.output


def test_gcp_imagery_uhd_pilot_script_guardrails() -> None:
    script = ROOT / "scripts" / "gcp_imagery_uhd_pilot.sh"
    src = script.read_text(encoding="utf-8")

    # Blocked without --confirm-billable
    blocked = subprocess.run(["bash", str(script), "--region", "fl-keys-miami-pilot"], capture_output=True, text=True)
    assert blocked.returncode != 0

    # Dry-run succeeds with zero cloud calls and valid JSON plan
    dry = subprocess.run(
        ["bash", str(script), "--region", "fl-keys-miami-pilot", "--machine-type", "c4d-standard-16", "--dry-run"],
        capture_output=True,
        text=True,
    )
    assert dry.returncode == 0, dry.stderr
    raw_json = dry.stdout.split("--- PLAN_JSON_BEGIN ---", 1)[1].split("--- PLAN_JSON_END ---", 1)[0].strip()
    plan = json.loads(raw_json)
    assert plan["region_preset"] == "fl-keys-miami-pilot"
    assert plan["machine_type"] == "c4d-standard-16"
    assert plan["boot_disk_type"] == "hyperdisk-balanced"
    assert plan["rclone_config_remote_path"] == "/root/rclone.conf"
    assert "gdrive:TerraZIM/releases/2026-12-imagery-uhd-pilot/fl-keys-miami" in plan["rclone_remote"]

    # Security / lifecycle invariants
    assert "/dev/shm/rclone.conf" not in src
    assert "/root/rclone.conf" in src
    assert "systemd-run --unit=imagery-uhd-pilot" in src
    assert "trap self_delete EXIT" in src
    assert "GCP_PROJECT_ID" in src
    assert "c2d-highcpu-32" in src
    assert "--scopes=cloud-platform" in src
    assert "--instance-termination-action=DELETE" in src
    assert "compute.googleapis.internal" not in src
    assert "compute.googleapis.com/compute/v1/projects/" in src
    assert "%{http_code}" in src
    assert "shutdown -h now" in src
    assert plan["zones"] == ["us-west2-a", "us-west3-a", "us-west4-a", "us-south1-a", "us-south1-b"]


def test_naip_gdal_env_options_disable_negative_cache() -> None:
    env = naip_gdal_env_options()
    assert env["GDAL_DISABLE_READDIR_ON_OPEN"] == "EMPTY_DIR"
    assert env["CPL_VSIL_CURL_NON_CACHED"] == "/vsicurl/"
    assert env["GDAL_HTTP_MAX_RETRY"] == "5"
    assert env["GDAL_HTTP_RETRY_DELAY"] == "2"
    assert env["GDAL_HTTP_MULTIPLEX"] == "YES"
    assert env["GDAL_CACHEMAX"] == 256 * 1024 * 1024


def test_local_chunk_cog_prefetch_reuse_and_cleanup(tmp_path: Path) -> None:
    # Two adjacent chunks share the same intersecting STAC COG
    t_c1 = [(16, 18100, 27900), (16, 18101, 27900)]
    t_c2 = [(16, 18102, 27900)]
    wl = TileWorklist(
        name="prefetch_test",
        tier="coastal-uhd",
        dedup_owner="coastal",
        chunk_deg=0.25,
        zooms=[16],
        tiles=t_c1 + t_c2,
        chunks=[
            TileChunk("pf_c1", "coastal-uhd", (-80.2, 25.7, -80.1, 25.8), tuple(t_c1)),
            TileChunk("pf_c2", "coastal-uhd", (-80.1, 25.7, -80.0, 25.8), tuple(t_c2)),
        ],
        coverage_boxes=[[-80.2, 25.7, -80.0, 25.8]],
        uhd_boxes=[[-80.2, 25.7, -80.0, 25.8]],
    )
    stac_items = [
        {
            "id": "fl_m_2508001_nw_17_060_20250101",
            "bbox": [-85.0, 20.0, -75.0, 30.0],
            "properties": {"datetime": "2025-01-01T00:00:00Z"},
            "assets": {"image": {"href": "https://naipeuwest.blob.core.windows.net/naip/shared.tif"}},
        }
    ]
    downloads: list[str] = []
    opened_paths: list[str] = []

    class _FakeTokMgr:
        refresh_count = 1

        def sign_href(self, href: str) -> str:
            return f"{href}?sig=ok"

        def force_refresh(self) -> str:
            self.refresh_count += 1
            return "sig=fresh"

    class _FakeDs:
        def close(self) -> None:
            return None

    def _downloader(raw_href: str, _signed: str, dest: Path) -> int:
        downloads.append(raw_href)
        payload = b"TIFF-LOCAL-BYTES"
        dest.write_bytes(payload)
        return len(payload)

    def _opener(path_str: str) -> _FakeDs:
        opened_paths.append(path_str)
        return _FakeDs()

    tex_hwc = _make_textured_tile(seed=11, size=256)
    cog_cache_dir = tmp_path / "cog_cache"
    telemetry = tmp_path / "build_result.json"

    res = fetch_naip_cog_worklist(
        wl,
        tmp_path / "tiles",
        cog_cache_dir=cog_cache_dir,
        prefetch_local_cogs=True,
        cleanup_chunk_cogs=True,
        telemetry_path=telemetry,
        token_manager=_FakeTokMgr(),  # type: ignore[arg-type]
        stac_items=stac_items,
        cog_downloader=_downloader,
        cog_opener=_opener,
        pixel_reader=lambda _ds, _t, _crs: np.transpose(tex_hwc, (2, 0, 1)),
        max_workers=2,
    )
    assert res["prefetch_mode"] == "download"
    assert res["total_tiles"] == 3
    assert res["failed_tiles"] == 0
    # Shared COG downloaded ONCE across 2 chunks (reused in chunk 2)
    assert len(downloads) == 1
    assert res["prefetched_cogs"] == 1
    assert res["prefetched_reused"] == 1
    assert res["prefetched_bytes"] == len(b"TIFF-LOCAL-BYTES")
    # Tiles rendered from local file paths, NOT remote HTTPS URLs
    assert opened_paths and all(not p.startswith("https://") for p in opened_paths)
    # Cleaned up automatically after last referencing chunk completed
    assert list(cog_cache_dir.glob("*.tif*")) == []


def test_vsicurl_retry_on_403_refreshes_sas_and_clears_cache() -> None:
    import mercantile
    from rasterio.crs import CRS

    attempts: list[str] = []
    cache_clears = {"n": 0}

    class _FakeTokMgr:
        def __init__(self) -> None:
            self.tok = "sig=stale"
            self.refresh_count = 1

        def sign_href(self, href: str) -> str:
            return f"{href}?{self.tok}"

        def force_refresh(self) -> str:
            self.tok = "sig=fresh"
            self.refresh_count += 1
            return self.tok

    class _FakeDs:
        def close(self) -> None:
            return None

    def _opener(url: str) -> _FakeDs:
        attempts.append(url)
        if "sig=stale" in url:
            raise RuntimeError("HTTP 403 Forbidden: SAS expired")
        return _FakeDs()

    tex_hwc = _make_textured_tile(seed=22, size=256)
    cache = _BoundedCogCache(max_open=2, opener=_opener)
    tok_mgr = _FakeTokMgr()
    retry_stats: dict[str, int] = {"auth_retries": 0, "transient_retries": 0}

    with patch.object(imagery_mod, "_clear_vsi_curl_cache", side_effect=lambda: cache_clears.__setitem__("n", cache_clears["n"] + 1) or True):
        canvas, painted = _clip_tile_from_naip_items(
            mercantile.Tile(x=18100, y=27900, z=16),
            [("https://example.invalid/naip.tif", (-1e7, -1e7, 1e7, 1e7))],
            cog_cache=cache,
            token_mgr=tok_mgr,  # type: ignore[arg-type]
            dst_crs=CRS.from_epsg(3857),
            local_cog_paths=None,
            retry_stats=retry_stats,
            pixel_reader=lambda _ds, _t, _crs: np.transpose(tex_hwc, (2, 0, 1)),
        )
    assert painted is True
    assert canvas.shape == (3, 256, 256)
    assert len(attempts) == 2
    assert "sig=stale" in attempts[0] and "sig=fresh" in attempts[1]
    assert tok_mgr.refresh_count == 2
    assert cache_clears["n"] == 1
    assert retry_stats["auth_retries"] == 1


def test_dedup_naip_items_normalizes_state_gsd_and_multidate_ids() -> None:
    from terrazim.fetch.imagery import normalize_naip_quad_key

    assert normalize_naip_quad_key("m_2408127_nw_17_030_20251023") == "m_2408127_nw_17"
    assert normalize_naip_quad_key("fl_m_2408127_nw_17_030_20230116_20230530") == "m_2408127_nw_17"
    assert normalize_naip_quad_key("fl_m_2408127_nw_17_060_20190402") == "m_2408127_nw_17"

    # Collapse 2023 multi-date + 2025 + 2021 060 variants into 1 item (2025 0.30m!)
    single_quad = [
        {
            "id": "fl_m_2408127_nw_17_030_20230116_20230530",
            "properties": {"datetime": "2023-05-30T00:00:00Z"},
            "assets": {"image": {"href": "https://example.invalid/2023_030.tif"}},
        },
        {
            "id": "m_2408127_nw_17_030_20251023",
            "properties": {"datetime": "2025-10-23T00:00:00Z"},
            "assets": {"image": {"href": "https://example.invalid/2025_030.tif"}},
        },
        {
            "id": "m_2408127_nw_17_060_20210101",
            "properties": {"datetime": "2021-01-01T00:00:00Z"},
            "assets": {"image": {"href": "https://example.invalid/2021_060.tif"}},
        },
    ]
    res_single = dedup_naip_items_by_quad(single_quad)
    assert len(res_single) == 1
    assert res_single[0]["id"] == "m_2408127_nw_17_030_20251023"

    # Tie on datetime: finer GSD (030) must beat coarser GSD (060)
    tie_quad = [
        {
            "id": "fl_m_2408126_se_17_060_20251023",
            "properties": {"datetime": "2025-10-23T00:00:00Z"},
            "assets": {"image": {"href": "https://example.invalid/se_060.tif"}},
        },
        {
            "id": "m_2408126_se_17_030_20251023",
            "properties": {"datetime": "2025-10-23T00:00:00Z"},
            "assets": {"image": {"href": "https://example.invalid/se_030.tif"}},
        },
    ]
    res_tie = dedup_naip_items_by_quad(tie_quad)
    assert len(res_tie) == 1
    assert res_tie[0]["assets"]["image"]["href"] == "https://example.invalid/se_030.tif"


def test_windowed_rgb_overview_prefetch_reads_3_bands_at_chunk_res(tmp_path: Path) -> None:
    import mercantile
    import rasterio
    from rasterio.crs import CRS
    from rasterio.transform import from_bounds
    from rasterio.warp import transform_bounds

    from terrazim.fetch.imagery import prefetch_chunk_cogs

    # Create a real local 4-band (RGB+NIR) 0.30m-like synthetic GeoTIFF
    src_tif = tmp_path / "src_4band.tif"
    w, s, e, n = (-80.22, 25.72, -80.18, 25.76)
    b3857 = transform_bounds(CRS.from_epsg(4326), CRS.from_epsg(3857), w, s, e, n, densify_pts=8)
    width = 1024
    height = 1024
    arr = np.zeros((4, height, width), dtype=np.uint8)
    arr[0] = 120
    arr[1] = 160
    arr[2] = 90
    arr[3] = 250  # NIR band must NOT be read/written!
    with rasterio.open(
        src_tif,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=4,
        dtype="uint8",
        crs=CRS.from_epsg(3857),
        transform=from_bounds(*b3857, width, height),
    ) as dst:
        dst.write(arr)

    # Chunk covers a small sub-window at z16 (~2.15 m/px vs ~4.3 m/px src here, or use tiny tile box)
    t = mercantile.tile(-80.20, 25.74, 15)
    xb = mercantile.xy_bounds(t)
    chunk_b = (xb.left, xb.bottom, xb.right, xb.top)
    read_calls: list[dict[str, Any]] = []

    def _spy_opener(url: str) -> Any:
        real_ds = rasterio.open(str(src_tif))
        orig_read = real_ds.read

        def _spy_read(indexes: Any, window: Any = None, out_shape: Any = None, **kw: Any) -> Any:
            read_calls.append({"indexes": list(indexes), "window": window, "out_shape": out_shape})
            return orig_read(indexes, window=window, out_shape=out_shape, **kw)

        real_ds.read = _spy_read  # type: ignore[method-assign]
        return real_ds

    class _FakeTokMgr:
        refresh_count = 1

        def sign_href(self, href: str) -> str:
            return f"{href}?sig=ok"

        def force_refresh(self) -> str:
            self.refresh_count += 1
            return "sig=fresh"

    cache_dir = tmp_path / "win_cache"
    local_paths, stats = prefetch_chunk_cogs(
        [("https://naipeuwest.blob.core.windows.net/naip/src_4band.tif", b3857)],
        chunk_b,
        cache_dir,
        token_mgr=_FakeTokMgr(),  # type: ignore[arg-type]
        chunk_id="c01",
        max_zoom=15,
        prefetch_mode="windowed_rgb",
        cog_opener=_spy_opener,
    )
    assert stats["prefetch_mode"] == "windowed_rgb"
    assert stats["prefetched_cogs"] == 1
    assert len(read_calls) == 1
    assert read_calls[0]["indexes"] == [1, 2, 3]
    out_tif = next(iter(local_paths.values()))
    assert out_tif.is_file()
    with rasterio.open(out_tif) as check_ds:
        assert check_ds.count == 3
        assert check_ds.width < width
        assert check_ds.height < height
        assert check_ds.read(1).mean() == pytest.approx(120.0, abs=1.0)


def test_paginate_pc_naip_stac_retries_429_and_503_with_retry_after() -> None:
    from terrazim.fetch.imagery import paginate_pc_naip_stac

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> None:
            self.status_code = status_code
            self._payload = payload or {}
            self.headers = headers or {}

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> dict[str, Any]:
            return self._payload

    responses = [
        _FakeResp(429, headers={"Retry-After": "3"}),
        _FakeResp(503),
        _FakeResp(200, payload={"features": [{"id": "hi_m_2115701_nw_04_060_20220101"}], "links": []}),
    ]
    calls = {"n": 0}
    sleeps: list[float] = []

    class _FakeSession:
        def post(self, _url: str, json: Any = None, timeout: int = 25) -> _FakeResp:
            del json, timeout
            resp = responses[calls["n"]]
            calls["n"] += 1
            return resp

    items = paginate_pc_naip_stac(
        (-158.0, 21.2, -157.7, 21.5),
        session=_FakeSession(),
        sleep_fn=lambda d: sleeps.append(d),
    )
    assert len(items) == 1
    assert items[0]["id"] == "hi_m_2115701_nw_04_060_20220101"
    assert calls["n"] == 3
    assert len(sleeps) == 2
    assert sleeps[0] == 3.0
    assert sleeps[1] >= 1.5


def test_naip_sas_token_manager_retries_429_with_retry_after() -> None:
    from terrazim.fetch.imagery import NaipSasTokenManager

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> None:
            self.status_code = status_code
            self._payload = payload or {}
            self.headers = headers or {}

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> dict[str, Any]:
            return self._payload

    responses = [
        _FakeResp(429, headers={"Retry-After": "2"}),
        _FakeResp(200, payload={"token": "se=2099-01-01T00%3A00%3A00Z&sig=ok"}),
    ]
    calls = {"n": 0}
    sleeps: list[float] = []

    class _FakeSession:
        def get(self, _url: str, timeout: int = 25) -> _FakeResp:
            del timeout
            resp = responses[calls["n"]]
            calls["n"] += 1
            return resp

    mgr = NaipSasTokenManager(
        session=_FakeSession(),
        sleep_fn=lambda d: sleeps.append(d),
    )
    tok = mgr.get_token()
    assert tok == "se=2099-01-01T00%3A00%3A00Z&sig=ok"
    assert calls["n"] == 2
    assert sleeps == [2.0]
    assert mgr.refresh_count == 1
