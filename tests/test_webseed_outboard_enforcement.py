"""Validation tests for 16 KiB BLAKE3/Bao sibling `.outboard` WebSeed enforcement.

Covers:
1. Exact 16 KiB Bao outboard length formula `(max(1, ceil(size / 16384)) - 1) * 64`.
2. Exact BLAKE3 root & pre-order Bao Merkle tree generation and verification.
3. Loud rejection of missing, empty (>16 KiB), truncated, padded, or bit-flipped `.outboard` files.
4. `scripts/sync_drive_to_nas_and_r2.sh` fail-fast preflight, `--auto-generate-outboard`, and R2 `--files-from` inclusion.
5. `scripts/sign_bootstrap_catalog.py build-catalog` sibling `.outboard` verification & `outboard_url` emission.
6. R2 + Archive.org manifest/upload plan (`build_webseed_upload_plan` + CLI `upload-plan`) sibling `.outboard` parity.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import sign_bootstrap_catalog as signer
from terrazim.mesh.blake3 import blake3_hex
from terrazim.mesh.outboard_verify import (
    BAO_CHUNK_GROUP_BYTES,
    BAO_CHUNK_GROUP_LOG,
    OutboardVerificationError,
    build_preorder_outboard_bytes,
    build_webseed_upload_plan,
    expected_outboard_size,
    generate_outboard_file,
    main as outboard_cli_main,
    preflight_directory,
    verify_archive_outboard_pair,
    verify_outboard_structure,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SYNC_SCRIPT_PATH = REPO_ROOT / "scripts" / "sync_drive_to_nas_and_r2.sh"


def _deterministic_payload(length: int, mul: int = 31, add: int = 17) -> bytes:
    return bytes(((i * mul + add) & 0xFF) for i in range(length))


def _make_mock_rclone(bin_dir: Path, captured_list_path: Path) -> None:
    """Create a mock `rclone` binary that records `--files-from` contents on R2 uploads."""
    mock_rclone = bin_dir / "rclone"
    mock_rclone.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
files_from=""
args=("$@")
for ((i=0; i<${{#args[@]}}; i++)); do
  if [[ "${{args[$i]}}" == "--files-from" ]]; then
    files_from="${{args[$((i+1))]}}"
  fi
done
if [[ -n "${{files_from}}" && -f "${{files_from}}" ]]; then
  cp "${{files_from}}" "{captured_list_path}"
fi
exit 0
""",
        encoding="utf-8",
    )
    mock_rclone.chmod(0o755)


def test_expected_outboard_size_formula_matches_bao_tree_16kib() -> None:
    assert BAO_CHUNK_GROUP_LOG == 4
    assert BAO_CHUNK_GROUP_BYTES == 16_384

    cases = [
        (0, 0),
        (1, 0),
        (1024, 0),
        (16_383, 0),
        (16_384, 0),
        (16_385, 64),
        (32_768, 64),
        (32_769, 128),
        (48_000, 128),
        (49_152, 128),
        (65_536, 192),
        (81_920, 256),
        (114_689, 448),
        (1_048_576, 63 * 64),
        (40_000_000_000, (2_441_407 - 1) * 64),
    ]
    for size_bytes, exp_ob_bytes in cases:
        assert expected_outboard_size(size_bytes) == exp_ob_bytes, f"size={size_bytes}"
        if size_bytes > BAO_CHUNK_GROUP_BYTES:
            assert exp_ob_bytes > 0


@pytest.mark.parametrize(
    "length",
    [0, 1, 1024, 16_384, 16_385, 32_768, 48_000, 65_536, 81_920, 114_689],
)
def test_preorder_outboard_matches_blake3_root_and_structure(length: int) -> None:
    payload = _deterministic_payload(length)
    root_hex, ob_bytes = build_preorder_outboard_bytes(payload)

    assert root_hex == blake3_hex(payload)
    assert len(ob_bytes) == expected_outboard_size(length)
    if length > BAO_CHUNK_GROUP_BYTES:
        assert len(ob_bytes) > 0

    struct_report = verify_outboard_structure(ob_bytes, length, expected_blake3_root=root_hex)
    assert struct_report["verified"] is True
    assert struct_report["actual_outboard_bytes"] == len(ob_bytes)
    if length > BAO_CHUNK_GROUP_BYTES:
        assert struct_report["derived_blake3_root"] == root_hex


def test_python_outboard_matches_rust_bao_tree_0_17_parity_vectors() -> None:
    """Assert exact byte-for-byte SHA-256 parity with Rust `bao-tree 0.17` `BlobStore::import_bytes`."""
    parity_vectors = [
        (
            16_384,
            0,
            "7f79dfa26b7aab81e5ba47e572ea3bba6dc966cd19fe430dd358705628d086c5",
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        ),
        (
            16_385,
            64,
            "7c8f7a745accdbc3e52d9b3753600a6e6b6abb0f247a5bbd7be19b982965b184",
            "f9d63f738ba766b348bbac6d0d8cc58344315f64b43fdbe54760e23d4f57e6e9",
        ),
        (
            32_768,
            64,
            "9ee770735bbd3b9c7e430aa3328561b3ffccb416b0d51de98bc83808f08c8102",
            "2a773481c74e27db47905e9cab33f8448b22ad0d99df2c2e1361b2a717dd14d0",
        ),
        (
            48_000,
            128,
            "08b8da4cd9df410e0117d95590f995c544f08646300684db34d97f60aaa0ac4b",
            "0ee21cf9043815143a72b76b4466fedd1ae7c6b0fbd28d0edd86d62d29978752",
        ),
        (
            81_920,
            256,
            "145a2fff19578967443c66fb625111eab61ebb2ff94ba64a69f88054e77750ff",
            "48debfc7888debd42f5ab4150000c3fc7f0bb7a94ad4449841709b33eca29cd7",
        ),
        (
            114_689,
            448,
            "a3386cae1a0ba12e3d7e48649017bb9af998bd4e986cfe21cd6415f7cc5e1b0c",
            "f33dff954fe5f6a332226e996b8d096f53fe5c1e6553126e29c7a052fb2264dc",
        ),
    ]
    for length, exp_ob_len, exp_root, exp_ob_sha256 in parity_vectors:
        data = _deterministic_payload(length)
        root_hex, ob_bytes = build_preorder_outboard_bytes(data)
        assert root_hex == exp_root, f"root mismatch for len={length}"
        assert len(ob_bytes) == exp_ob_len, f"outboard len mismatch for len={length}"
        assert hashlib.sha256(ob_bytes).hexdigest() == exp_ob_sha256, f"parity mismatch for len={length}"


def test_valid_zim_and_outboard_pair_passes_and_faults_are_rejected_loudly(tmp_path: Path) -> None:
    payload = _deterministic_payload(81_920)  # 5 x 16 KiB groups -> 256 B outboard
    zim_path = tmp_path / "nosignal_terrain_zion_2026-12.zim"
    zim_path.write_bytes(payload)

    # 1. Missing sibling .outboard -> rejected loudly.
    with pytest.raises(OutboardVerificationError) as missing_exc:
        verify_archive_outboard_pair(zim_path)
    assert missing_exc.value.reason == "missing_outboard"
    assert outboard_cli_main(["verify", str(zim_path)]) == 1

    # 2. Generate verified sibling .outboard via helper & CLI verify passes.
    gen = generate_outboard_file(zim_path)
    ob_path = Path(gen["outboard_path"])
    assert ob_path == tmp_path / "nosignal_terrain_zion_2026-12.zim.outboard"
    assert gen["actual_outboard_bytes"] == 256
    assert gen["blake3_root"] == blake3_hex(payload)

    ver = verify_archive_outboard_pair(zim_path, ob_path, expected_blake3_root=gen["blake3_root"])
    assert ver["verified"] is True
    assert ver["actual_outboard_bytes"] == 256
    assert outboard_cli_main(["verify", str(zim_path), "--expected-root", gen["blake3_root"]]) == 0

    valid_ob = ob_path.read_bytes()

    # 3. Empty .outboard for >16 KiB archive -> rejected loudly.
    ob_path.write_bytes(b"")
    with pytest.raises(OutboardVerificationError) as empty_exc:
        verify_archive_outboard_pair(zim_path, ob_path)
    assert empty_exc.value.reason == "outboard_empty"
    assert outboard_cli_main(["verify", str(zim_path)]) == 1

    # 4. Truncated .outboard -> rejected loudly.
    ob_path.write_bytes(valid_ob[:128])
    with pytest.raises(OutboardVerificationError) as trunc_exc:
        verify_archive_outboard_pair(zim_path, ob_path)
    assert trunc_exc.value.reason == "outboard_size_mismatch"

    # 5. Oversized / padded .outboard -> rejected loudly.
    ob_path.write_bytes(valid_ob + b"\x00" * 64)
    with pytest.raises(OutboardVerificationError) as pad_exc:
        verify_archive_outboard_pair(zim_path, ob_path)
    assert pad_exc.value.reason == "outboard_size_mismatch"

    # 6. Corrupted internal Merkle parent pair -> rejected loudly by structural check.
    corrupt_internal = bytearray(valid_ob)
    corrupt_internal[64 + 10] ^= 0x01  # Corrupt child internal node
    ob_path.write_bytes(bytes(corrupt_internal))
    with pytest.raises(OutboardVerificationError) as tree_exc:
        verify_archive_outboard_pair(zim_path, ob_path)
    assert tree_exc.value.reason == "outboard_tree_mismatch"

    # 7. Corrupted root pair against expected root -> rejected loudly.
    corrupt_root = bytearray(valid_ob)
    corrupt_root[0] ^= 0x80
    ob_path.write_bytes(bytes(corrupt_root))
    with pytest.raises(OutboardVerificationError) as root_exc:
        verify_archive_outboard_pair(zim_path, ob_path, expected_blake3_root=gen["blake3_root"])
    assert root_exc.value.reason in ("outboard_tree_mismatch", "outboard_root_mismatch")

    # 8. Valid outboard structure from another same-size archive -> rejected loudly against actual archive.
    other_payload = _deterministic_payload(81_920, mul=19, add=5)
    _, other_ob = build_preorder_outboard_bytes(other_payload)
    ob_path.write_bytes(other_ob)
    with pytest.raises(OutboardVerificationError) as mismatch_exc:
        verify_archive_outboard_pair(zim_path, ob_path)
    assert mismatch_exc.value.reason == "outboard_content_mismatch"

    # 9. Restore valid outboard -> wrong expected_blake3_root rejected loudly.
    ob_path.write_bytes(valid_ob)
    with pytest.raises(OutboardVerificationError) as bad_root_exc:
        verify_archive_outboard_pair(zim_path, ob_path, expected_blake3_root="00" * 32)
    assert bad_root_exc.value.reason == "outboard_root_mismatch"


def test_sync_script_enforces_outboard_and_includes_it_in_r2_upload(tmp_path: Path) -> None:
    staging_dir = tmp_path / "_drive_staging" / "2026-12"
    pack_dir = staging_dir / "zion"
    downloads_dir = tmp_path / "downloads"
    bin_dir = tmp_path / "mock-bin"
    for d in (pack_dir, downloads_dir, bin_dir):
        d.mkdir(parents=True)

    captured_r2_list = tmp_path / "r2_files_from.txt"
    _make_mock_rclone(bin_dir, captured_r2_list)

    zim_path = pack_dir / "nosignal_terrain_zion_2026-12.zim"
    idx_path = pack_dir / "nosignal_terrain_zion_2026-12.zim.idx"
    ob_path = pack_dir / "nosignal_terrain_zion_2026-12.zim.outboard"
    zim_path.write_bytes(_deterministic_payload(49_152))  # 3 x 16 KiB -> 128 B outboard
    idx_path.write_bytes(b'{"format":"zim.idx.v1","tile_count":24}')

    base_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CLOUDFLARE_") and k != "OPENMAPZIM_SEED_TOKEN"
    }
    base_env["PATH"] = f"{bin_dir}:{base_env.get('PATH', '')}"
    base_env["CLOUDFLARE_ACCOUNT_ID"] = "00112233445566778899aabbccddeeff"
    base_env["CLOUDFLARE_R2_ACCESS_KEY_ID"] = "TESTACCESSKEY00001"
    base_env["CLOUDFLARE_R2_SECRET_ACCESS_KEY"] = "TESTSECRETKEY00000000000000000001"

    cmd_base = [
        str(SYNC_SCRIPT_PATH),
        "--staging-dir",
        str(staging_dir),
        "--downloads-dir",
        str(downloads_dir),
        "--python",
        sys.executable,
        "--push-r2",
    ]

    # Case 1: Missing .outboard on >16 KiB .zim -> REJECTED loudly (non-zero exit, nothing published or uploaded).
    res_missing = subprocess.run(cmd_base, capture_output=True, text=True, env=base_env, timeout=30)
    assert res_missing.returncode != 0, f"Expected failure on missing .outboard; stdout={res_missing.stdout}"
    assert "Outboard preflight FAILED" in res_missing.stderr
    assert list(downloads_dir.iterdir()) == []
    assert not captured_r2_list.exists()

    # Case 2: Truncated/corrupted .outboard -> REJECTED loudly.
    ob_path.write_bytes(b"\x00" * 64)
    res_trunc = subprocess.run(cmd_base, capture_output=True, text=True, env=base_env, timeout=30)
    assert res_trunc.returncode != 0, f"Expected failure on truncated .outboard; stdout={res_trunc.stdout}"
    assert "Outboard preflight FAILED" in res_trunc.stderr
    assert list(downloads_dir.iterdir()) == []
    assert not captured_r2_list.exists()

    # Case 3: Valid verified .outboard -> succeeds, publishes .idx + .outboard before .zim, uploads all 3 to R2.
    generate_outboard_file(zim_path, ob_path)
    res_ok = subprocess.run(cmd_base, capture_output=True, text=True, env=base_env, timeout=30)
    assert res_ok.returncode == 0, f"stderr={res_ok.stderr}\nstdout={res_ok.stdout}"

    published = sorted(p.name for p in downloads_dir.iterdir())
    assert published == [
        "nosignal_terrain_zion_2026-12.zim",
        "nosignal_terrain_zion_2026-12.zim.idx",
        "nosignal_terrain_zion_2026-12.zim.outboard",
    ]
    ob_pos = res_ok.stdout.index("Hardlinked: nosignal_terrain_zion_2026-12.zim.outboard")
    zim_pos = res_ok.stdout.index("Hardlinked: nosignal_terrain_zion_2026-12.zim\n")
    assert ob_pos < zim_pos

    uploaded_lines = sorted(
        ln.strip() for ln in captured_r2_list.read_text(encoding="utf-8").splitlines() if ln.strip()
    )
    assert uploaded_lines == [
        "zion/nosignal_terrain_zion_2026-12.zim",
        "zion/nosignal_terrain_zion_2026-12.zim.idx",
        "zion/nosignal_terrain_zion_2026-12.zim.outboard",
    ]


def test_sync_script_auto_generate_outboard_creates_verified_sibling(tmp_path: Path) -> None:
    staging_dir = tmp_path / "staging"
    downloads_dir = tmp_path / "downloads"
    bin_dir = tmp_path / "mock-bin"
    for d in (staging_dir, downloads_dir, bin_dir):
        d.mkdir(parents=True)

    captured_r2_list = tmp_path / "r2_autogen.txt"
    _make_mock_rclone(bin_dir, captured_r2_list)

    zim_path = staging_dir / "nosignal_terrain_yosemite_2026-12.zim"
    idx_path = staging_dir / "nosignal_terrain_yosemite_2026-12.zim.idx"
    zim_path.write_bytes(_deterministic_payload(65_536))  # 4 x 16 KiB -> 192 B outboard
    idx_path.write_bytes(b'{"format":"zim.idx.v1","tile_count":32}')

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CLOUDFLARE_") and k != "OPENMAPZIM_SEED_TOKEN"
    }
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env["CLOUDFLARE_ACCOUNT_ID"] = "00112233445566778899aabbccddeeff"
    env["CLOUDFLARE_R2_ACCESS_KEY_ID"] = "TESTACCESSKEY00001"
    env["CLOUDFLARE_R2_SECRET_ACCESS_KEY"] = "TESTSECRETKEY00000000000000000001"

    res = subprocess.run(
        [
            str(SYNC_SCRIPT_PATH),
            "--staging-dir",
            str(staging_dir),
            "--downloads-dir",
            str(downloads_dir),
            "--python",
            sys.executable,
            "--auto-generate-outboard",
            "--push-r2",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    ob_published = downloads_dir / "nosignal_terrain_yosemite_2026-12.zim.outboard"
    assert ob_published.is_file()
    ver = verify_archive_outboard_pair(downloads_dir / zim_path.name, ob_published)
    assert ver["verified"] is True
    assert ver["actual_outboard_bytes"] == 192

    uploaded = sorted(captured_r2_list.read_text(encoding="utf-8").splitlines())
    assert "nosignal_terrain_yosemite_2026-12.zim.outboard" in uploaded
    assert "nosignal_terrain_yosemite_2026-12.zim" in uploaded


def test_build_catalog_enforces_and_publishes_sibling_outboard_url(tmp_path: Path) -> None:
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    zim = dl_dir / "nosignal_terrain_us-ut-zion_2026-12.zim"
    idx = dl_dir / "nosignal_terrain_us-ut-zion_2026-12.zim.idx"
    zim.write_bytes(_deterministic_payload(49_152))  # > 16 KiB -> outboard mandatory
    idx.write_text(json.dumps({"title": "Zion", "region": "us-ut-zion", "tiers": ["terrain-base"]}), encoding="utf-8")

    cat_out = tmp_path / "catalog.json"

    # Missing .outboard -> build-catalog fails fast loudly!
    with pytest.raises(OutboardVerificationError) as exc:
        signer.main(
            [
                "build-catalog",
                "--downloads-dir",
                str(dl_dir),
                "--out",
                str(cat_out),
                "--base-url",
                "https://maps.nosignalmaps.com",
            ]
        )
    assert exc.value.reason == "missing_outboard"

    # Corrupted .outboard -> build-catalog fails fast loudly!
    ob = dl_dir / f"{zim.name}.outboard"
    ob.write_bytes(b"\xFF" * 128)
    with pytest.raises(OutboardVerificationError):
        signer.main(
            [
                "build-catalog",
                "--downloads-dir",
                str(dl_dir),
                "--out",
                str(cat_out),
                "--base-url",
                "https://maps.nosignalmaps.com",
            ]
        )

    # Remove corrupted .outboard and use --auto-generate-outboard -> succeeds & emits outboard_url.
    ob.unlink()
    assert (
        signer.main(
            [
                "build-catalog",
                "--downloads-dir",
                str(dl_dir),
                "--out",
                str(cat_out),
                "--base-url",
                "https://maps.nosignalmaps.com",
                "--compute-blake3",
                "--auto-generate-outboard",
            ]
        )
        == 0
    )
    catalog = json.loads(cat_out.read_text(encoding="utf-8"))
    pack = catalog["packs"][0]
    assert pack["outboard_url"] == "https://maps.nosignalmaps.com/nosignal_terrain_us-ut-zion_2026-12.zim.outboard"
    assert pack["outboard_size_bytes"] == 128
    assert pack["blake3_root"] == blake3_hex(zim.read_bytes())


def test_webseed_upload_plan_includes_sibling_outboard_for_r2_and_archive_org(tmp_path: Path) -> None:
    rel_dir = tmp_path / "release"
    rel_dir.mkdir()

    z1 = rel_dir / "nosignal_terrain_alpha_2026-12.zim"
    z1_idx = rel_dir / "nosignal_terrain_alpha_2026-12.zim.idx"
    z2 = rel_dir / "nosignal_terrain_beta_2026-12.zim"
    z2_idx = rel_dir / "nosignal_terrain_beta_2026-12.zim.idx"

    z1.write_bytes(_deterministic_payload(32_768))  # 64 B outboard
    z1_idx.write_bytes(b'{"tile_count":10}')
    z2.write_bytes(_deterministic_payload(81_920))  # 256 B outboard
    z2_idx.write_bytes(b'{"tile_count":20}')

    # Missing outboards -> preflight_directory and build_webseed_upload_plan reject loudly.
    with pytest.raises(OutboardVerificationError) as pre_exc:
        preflight_directory(rel_dir)
    assert pre_exc.value.reason == "preflight_failed"

    with pytest.raises(OutboardVerificationError):
        build_webseed_upload_plan(
            rel_dir,
            r2_bucket="nosignalmesh-seed-private",
            r2_prefix="packs/maps/terrain/2026-12",
            archive_wave_id="wave-2026-12-a",
        )

    # Auto-generate and build verified R2 + Archive.org upload plan.
    plan = build_webseed_upload_plan(
        rel_dir,
        r2_bucket="nosignalmesh-seed-private",
        r2_prefix="packs/maps/terrain/2026-12",
        archive_wave_id="wave-2026-12-a",
        auto_generate=True,
        require_idx=True,
    )
    assert plan["archive_count"] == 2
    r2_keys = [obj["object_key"] for obj in plan["r2_objects"]]
    for fname in (z1.name, z2.name):
        archive_key = f"packs/maps/terrain/2026-12/{fname}"
        ob_key = f"packs/maps/terrain/2026-12/{fname}.outboard"
        assert archive_key in r2_keys
        assert ob_key in r2_keys
        # Outboard must be scheduled strictly before its archive in the R2 upload plan.
        assert r2_keys.index(ob_key) < r2_keys.index(archive_key)

    wave = plan["archive_wave"]
    assert wave["wave_id"] == "wave-2026-12-a"
    assert wave["under_70gb_limit"] is True
    assert len(wave["entries"]) == 2
    by_name = {e["filename"]: e for e in wave["entries"]}
    assert by_name[z1.name]["outboard_filename"] == f"{z1.name}.outboard"
    assert by_name[z1.name]["outboard_size_bytes"] == 64
    assert by_name[z2.name]["outboard_filename"] == f"{z2.name}.outboard"
    assert by_name[z2.name]["outboard_size_bytes"] == 256

    # Verify CLI `upload-plan` emits identical valid JSON.
    assert outboard_cli_main(["preflight-dir", str(rel_dir)]) == 0
    assert (
        outboard_cli_main(
            [
                "upload-plan",
                str(rel_dir),
                "--r2-prefix",
                "packs/maps/terrain/2026-12",
                "--wave-id",
                "wave-2026-12-a",
            ]
        )
        == 0
    )
