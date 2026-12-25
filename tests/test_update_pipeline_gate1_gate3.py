"""TDD & Offline Validation Tests for Update Pipeline Gates 1 & 3 (UP-01..UP-11, UP-24)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
from typing import Any

from libzim.reader import Archive
import pytest
from shapely.geometry import box

from terrazim.fetch.ham_batch import ed25519_sign, generate_ed25519_keypair
from terrazim.mesh.node import MeshNodeService
from terrazim.mission.server import MissionServerConfig, _build_catalog_payload
from terrazim.mission.slicer import resolve_tile_from_zim_stack, slice_tiles_from_zim_stack
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.zim_index import build_zim_spatial_index

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_signed_release_catalog(
    seed: bytes,
    pub: bytes,
    *,
    seq: int = 1,
    expires_delta_s: int = 3600,
    packs: list[dict[str, Any]] | None = None,
    addendums: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    unsigned = {
        "schema": "nosignal.deltas.v1",
        "publisher_pubkey": pub.hex(),
        "catalog_seq": seq,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_at": (now + timedelta(seconds=expires_delta_s)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "packs": packs
        if packs is not None
        else [
            {
                "id": "terrain-zion",
                "filename": "nosignal_terrain_us_ut_zion_2026-12.zim",
                "layer": "terrain",
                "region": "us-ut-zion",
                "blake3_root": "aa" * 32,
                "size_bytes": 65536,
            }
        ],
        "addendums": addendums or [],
        "structured_deltas": [],
    }
    canon = json.dumps(unsigned, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig = ed25519_sign(seed, canon)
    return {
        **unsigned,
        "signature_alg": "ed25519",
        "signature": sig.hex(),
    }


def _build_tiny_terrain_zim(
    tmp_path: Path,
    filename: str,
    tiles: dict[tuple[int, int, int], bytes],
    *,
    map_config: dict[str, Any],
) -> tuple[Path, Path]:
    tiles_dir = tmp_path / f"tiles_{filename.replace('.', '_')}"
    for (z, x, y), raw in tiles.items():
        p = tiles_dir / str(z) / str(x) / f"{y}.webp"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    zim_path = tmp_path / filename
    pack_zim_archive(
        zim_path,
        ZimMetadata(name=zim_path.stem[:28], title=zim_path.stem[:28]),
        terrain_base_dir=tiles_dir,
        map_config=map_config,
        data_only=True,
        workers=1,
    )
    idx_path = Path(f"{zim_path}.idx")
    build_zim_spatial_index(zim_path, output_idx_path=idx_path)
    return zim_path, idx_path


def test_up01_to_up05_python_release_catalog_verify_pins_anti_rollback_expiry_and_tamper(
    tmp_path: Path,
) -> None:
    svc = MeshNodeService(
        regions_root=tmp_path / "regions",
        downloads_dir=tmp_path / "downloads",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
        auth_enabled=False,
    )
    official_seed, official_pub = generate_ed25519_keypair()
    rogue_seed, rogue_pub = generate_ed25519_keypair()

    # UP-01: Unpinned rogue key rejected with 422 UNTRUSTED_PUBLISHER_KEY
    rogue_cat = _make_signed_release_catalog(rogue_seed, rogue_pub, seq=1)
    st, body = svc.verify_release_catalog(
        rogue_cat,
        trusted_publisher_keys=[official_pub.hex()],
        allow_unpinned_community_keys=False,
    )
    assert st == 422
    assert body["code"] == "UNTRUSTED_PUBLISHER_KEY"

    # Opt-in community key accepted with trust_tier=community
    st_c, body_c = svc.verify_release_catalog(
        rogue_cat,
        trusted_publisher_keys=[official_pub.hex()],
        allow_unpinned_community_keys=True,
    )
    assert st_c == 200
    assert body_c["verified"] is True
    assert body_c["trust_tier"] == "community"

    # Official key seq=5 accepted
    cat_seq5 = _make_signed_release_catalog(official_seed, official_pub, seq=5)
    st5, body5 = svc.verify_release_catalog(
        cat_seq5, trusted_publisher_keys=[official_pub.hex()]
    )
    assert st5 == 200
    assert body5["trust_tier"] == "official"
    assert body5["catalog_seq"] == 5

    # UP-03: Rollback (seq=4) and replay (seq=5) rejected with STALE_CATALOG_SEQ
    cat_seq4 = _make_signed_release_catalog(official_seed, official_pub, seq=4)
    st4, body4 = svc.verify_release_catalog(
        cat_seq4, trusted_publisher_keys=[official_pub.hex()]
    )
    assert st4 == 422
    assert body4["code"] == "STALE_CATALOG_SEQ"

    st_rep, body_rep = svc.verify_release_catalog(
        cat_seq5, trusted_publisher_keys=[official_pub.hex()]
    )
    assert st_rep == 422
    assert body_rep["code"] == "STALE_CATALOG_SEQ"

    # UP-04: Expired catalog rejected with EXPIRED_CATALOG
    cat_exp = _make_signed_release_catalog(
        official_seed, official_pub, seq=6, expires_delta_s=-120
    )
    st_exp, body_exp = svc.verify_release_catalog(
        cat_exp, trusted_publisher_keys=[official_pub.hex()]
    )
    assert st_exp == 422
    assert body_exp["code"] == "EXPIRED_CATALOG"

    # UP-05: Tampered payload rejected with INVALID_SIGNATURE
    cat_tampered = _make_signed_release_catalog(official_seed, official_pub, seq=7)
    cat_tampered["packs"][0]["blake3_root"] = "ff" * 32
    st_bad, body_bad = svc.verify_release_catalog(
        cat_tampered, trusted_publisher_keys=[official_pub.hex()]
    )
    assert st_bad == 422
    assert body_bad["code"] == "INVALID_SIGNATURE"


def test_up06_server_catalog_exposes_addendum_and_supersedes_metadata(tmp_path: Path) -> None:
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir(parents=True)
    base_cfg = {
        "schema": "terrazim.map-config.v1",
        "project": "terrazim",
        "layerKind": "terrazim",
        "region": "us-ut-zion",
        "title": "Zion Base",
        "bounds": [-113.2, 37.1, -112.8, 37.5],
        "dataOnly": True,
    }
    add_cfg = {
        **base_cfg,
        "title": "Zion Addendum 2",
        "addendumOf": "nosignal_terrain_us_ut_zion_2026-01",
        "addendumSeq": 2,
        "supersedes": "nosignal_terrain_us_ut_zion_2025-01",
    }
    _build_tiny_terrain_zim(
        dl_dir,
        "nosignal_terrain_us_ut_zion_2026-01.zim",
        {(12, 760, 1580): b"RIFF\x00\x00\x00\x00WEBPVP8L_BASE_TILE_PAYLOAD_123456"},
        map_config=base_cfg,
    )
    _build_tiny_terrain_zim(
        dl_dir,
        "nosignal_terrain_us_ut_zion_2026-01_add2.zim",
        {(12, 760, 1580): b"RIFF\x00\x00\x00\x00WEBPVP8L_ADD2_TILE_PAYLOAD_999999"},
        map_config=add_cfg,
    )

    cfg = MissionServerConfig(
        regions_root=tmp_path / "regions",
        downloads_dir=dl_dir,
        cache_dir=tmp_path / "cache",
    )
    payload = _build_catalog_payload(cfg)
    by_name = {p["filename"]: p for p in payload["packs"]}
    add_pack = by_name["nosignal_terrain_us_ut_zion_2026-01_add2.zim"]
    assert add_pack["addendum_of"] == "nosignal_terrain_us_ut_zion_2026-01"
    assert add_pack["addendum_seq"] == 2
    assert add_pack["supersedes"] == "nosignal_terrain_us_ut_zion_2025-01"
    assert add_pack["layer_kind"] == "terrazim"


def test_up07_mission_slicer_merges_base_and_addendum_tiles_for_atak(tmp_path: Path) -> None:
    base_tile_a = b"RIFF_BASE_TILE_12_760_1580_" + b"A" * 800
    base_tile_b = b"RIFF_BASE_TILE_12_760_1581_" + b"B" * 800
    add1_tile_a = b"RIFF_ADD1_TILE_12_760_1580_" + b"C" * 800
    add2_tile_a = b"RIFF_ADD2_TILE_12_760_1580_" + b"D" * 800

    base_zim, base_idx = _build_tiny_terrain_zim(
        tmp_path,
        "base.zim",
        {(12, 760, 1580): base_tile_a, (12, 760, 1581): base_tile_b},
        map_config={"region": "us-ut-zion", "bounds": [-113.5, 36.8, -112.5, 37.8]},
    )
    add1_zim, _ = _build_tiny_terrain_zim(
        tmp_path,
        "add1.zim",
        {(12, 760, 1580): add1_tile_a},
        map_config={"region": "us-ut-zion", "addendumOf": "base", "addendumSeq": 1},
    )
    add2_zim, _ = _build_tiny_terrain_zim(
        tmp_path,
        "add2.zim",
        {(12, 760, 1580): add2_tile_a},
        map_config={"region": "us-ut-zion", "addendumOf": "base", "addendumSeq": 2},
    )

    # Low-level stack lookup check
    base_idx_data = json.loads(base_idx.read_text(encoding="utf-8"))
    add2_idx_data = json.loads(Path(f"{add2_zim}.idx").read_text(encoding="utf-8"))
    assert resolve_tile_from_zim_stack(
        [(add2_zim, add2_idx_data), (base_zim, base_idx_data)], "terrain-base", 12, 760, 1580
    ) == add2_tile_a
    assert resolve_tile_from_zim_stack(
        [(add2_zim, add2_idx_data), (base_zim, base_idx_data)], "terrain-base", 12, 760, 1581
    ) == base_tile_b

    # Full slice merge (deliberately pass add1, add2 out of order to verify addendumSeq DESC sorting)
    out_tiles = tmp_path / "merged_tiles"
    res = slice_tiles_from_zim_stack(
        box(-180.0, -85.0, 180.0, 85.0),
        base_zim,
        addendum_zim_paths=[add1_zim, add2_zim],
        out_tiles_dir=out_tiles,
        min_zoom=8,
        max_zoom=15,
    )
    assert res["stack_order"] == ["add2.zim", "add1.zim", "base.zim"]
    assert res["total_tiles"] == 2
    assert res["addendum_tiles_applied"] == 1
    assert (out_tiles / "terrain-base" / "12" / "760" / "1580.webp").read_bytes() == add2_tile_a
    assert (out_tiles / "terrain-base" / "12" / "760" / "1581.webp").read_bytes() == base_tile_b


def test_up11_sync_script_compose_and_gcp_version_tag_dry_run(tmp_path: Path) -> None:
    sync_script = REPO_ROOT / "scripts" / "sync_drive_to_nas_and_r2.sh"
    gcp_terrain = REPO_ROOT / "scripts" / "gcp_fleet_build.sh"
    gcp_imagery = REPO_ROOT / "scripts" / "gcp_imagery_fleet_build.sh"
    replica_compose = REPO_ROOT / "deploy" / "replica-node" / "docker-compose.yml"

    # Syntax check all 3 bash scripts
    for sc in (sync_script, gcp_terrain, gcp_imagery):
        chk = subprocess.run(["bash", "-n", str(sc)], capture_output=True, text=True, check=False)
        assert chk.returncode == 0, f"bash -n failed for {sc}: {chk.stderr}"

    # Verify --version-tag appears in both GCP fleet script help outputs
    for sc in (gcp_terrain, gcp_imagery):
        hlp = subprocess.run(["bash", str(sc), "--help"], capture_output=True, text=True, check=False)
        assert hlp.returncode == 0
        assert "--version-tag" in hlp.stdout

    # Verify replica-seed-bootstrap defines explicit seed-bootstrap command
    compose_txt = replica_compose.read_text(encoding="utf-8")
    assert "replica-seed-bootstrap:" in compose_txt
    assert "- seed-bootstrap" in compose_txt

    # Dry-run sync_drive_to_nas_and_r2.sh with multi-layer prefix, idx-optional pack, .outboard & manifests
    staging = tmp_path / "staging"
    downloads = tmp_path / "downloads"
    (staging / "manifests" / "2026-12").mkdir(parents=True)
    (staging / "nosignal_marine_bathy_fl_2026-12.zim").write_bytes(b"ZIM_DATA")
    (staging / "nosignal_marine_bathy_fl_2026-12.zim.idx").write_bytes(b"{}")
    (staging / "nosignal_marine_bathy_fl_2026-12.zim.outboard").write_bytes(b"OB_BYTES")
    (staging / "nosignal_marine_charts_fl_2026-12.zim").write_bytes(b"CHARTS_NO_IDX")
    (staging / "manifests" / "2026-12" / "catalog.json").write_text("{}", encoding="utf-8")

    dry = subprocess.run(
        [
            "bash",
            str(sync_script),
            "--staging-dir",
            str(staging),
            "--downloads-dir",
            str(downloads),
            "--layer",
            "marine",
            "--version-tag",
            "2026-12",
            "--push-r2",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry.returncode == 0, f"dry-run failed: {dry.stderr}\n{dry.stdout}"
    assert "packs/maps/marine/2026-12" in dry.stdout
    assert "nosignal_marine_charts_fl_2026-12.zim" in dry.stdout
    assert "nosignal_marine_bathy_fl_2026-12.zim.outboard" in dry.stdout
    assert "manifests/2026-12/" in dry.stdout


def test_up24_viewer_dist_budget_strictly_under_1_5_mb() -> None:
    dist_dir = REPO_ROOT / "viewer" / "dist"
    if not dist_dir.is_dir():
        pytest.skip("viewer/dist not built yet")
    total_bytes = sum(p.stat().st_size for p in dist_dir.rglob("*") if p.is_file())
    assert total_bytes < 1_500_000, f"viewer/dist exceeded 1.5 MB budget: {total_bytes} bytes"
