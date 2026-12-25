"""Contract and staging-script tests for Proof-of-Seeding R2 Seed-Gate specs."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = REPO_ROOT / "docs"
PRD_PATH = DOCS_DIR / "SEED_GATE_PRD_AND_PLAN.md"
SPEC_PATH = DOCS_DIR / "SEED_GATE_SPEC.md"
VALIDATION_PATH = DOCS_DIR / "SEED_GATE_VALIDATION_SPEC.md"
SYNC_SCRIPT_PATH = REPO_ROOT / "scripts" / "sync_drive_to_nas_and_r2.sh"

REQUIRED_TOKENS = (
    "openmapzim/bao-range/1",
    "X-Amz-Expires",
    "swarm_healthy",
    "seeder_audit_failed",
    "seeder_unreachable",
    "metered_not_allowed",
    "token_revoked",
    "quota_exceeded",
    "replay_detected",
    "invalid_signature",
    "scripts/sync_drive_to_nas_and_r2.sh",
    "CLOUDFLARE_ACCOUNT_ID",
    "CLOUDFLARE_R2_ACCESS_KEY_ID",
    "CLOUDFLARE_R2_SECRET_ACCESS_KEY",
    "nosignalmesh-seed-private",
    "R2_MAX_VERIFIED_SEEDERS_PER_PACK",
    "openmapzim.bootstrap.v1",
)


def test_seed_gate_docs_exist_and_contain_required_contracts() -> None:
    for path in (PRD_PATH, SPEC_PATH, VALIDATION_PATH):
        assert path.is_file(), f"Missing Seed-Gate doc: {path}"

    combined = "\n".join(
        path.read_text(encoding="utf-8") for path in (PRD_PATH, SPEC_PATH, VALIDATION_PATH)
    )
    missing = [token for token in REQUIRED_TOKENS if token not in combined]
    assert not missing, f"Missing required Seed-Gate contract tokens: {missing}"


def test_seed_gate_validation_matrix_covers_sg01_through_sg14() -> None:
    text = VALIDATION_PATH.read_text(encoding="utf-8")
    expected_ids = [f"SG-{i:02d}" for i in range(1, 15)]
    missing = [test_id for test_id in expected_ids if test_id not in text]
    assert not missing, f"Missing validation test IDs in SEED_GATE_VALIDATION_SPEC.md: {missing}"


def test_seed_gate_spec_covers_endpoints_and_status_codes() -> None:
    spec_text = SPEC_PATH.read_text(encoding="utf-8")
    for required in (
        "POST /api/seed-gate/lease",
        "GET /api/seed-gate/status",
        "400 Bad Request",
        "401 Unauthorized",
        "403 Forbidden",
        "404 Not Found",
        "429 Too Many Requests",
        "503 Service Unavailable",
        'signature_alg": "ed25519"',
    ):
        assert required in spec_text, f"Missing contract entry in SEED_GATE_SPEC.md: {required}"


def test_sync_drive_to_nas_and_r2_script_syntax_help_and_dry_run(tmp_path: Path) -> None:
    if not SYNC_SCRIPT_PATH.exists():
        pytest.fail(f"Expected staging script not found: {SYNC_SCRIPT_PATH}")

    assert os.access(SYNC_SCRIPT_PATH, os.X_OK), (
        f"Script is not executable: {SYNC_SCRIPT_PATH}"
    )

    syntax = subprocess.run(
        ["bash", "-n", str(SYNC_SCRIPT_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert syntax.returncode == 0, f"bash -n failed: {syntax.stderr}"

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CLOUDFLARE_") and k != "OPENMAPZIM_SEED_TOKEN"
    }

    help_res = subprocess.run(
        [str(SYNC_SCRIPT_PATH), "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert help_res.returncode == 0, f"--help failed: {help_res.stderr}\n{help_res.stdout}"

    staging_dir = tmp_path / "_drive_staging"
    downloads_dir = tmp_path / "downloads"
    staging_dir.mkdir()
    downloads_dir.mkdir()

    dry_res = subprocess.run(
        [
            str(SYNC_SCRIPT_PATH),
            "--staging-dir",
            str(staging_dir),
            "--downloads-dir",
            str(downloads_dir),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=15,
        check=False,
    )
    assert dry_res.returncode == 0, f"--dry-run failed: {dry_res.stderr}\n{dry_res.stdout}"


def test_sync_script_supports_bwlimit_sharding_and_nosignalmesh_defaults(tmp_path: Path) -> None:
    staging_dir = tmp_path / "_drive_staging"
    downloads_dir = tmp_path / "downloads"
    staging_dir.mkdir()
    downloads_dir.mkdir()

    # Create synthetic complete pairs so sharding is exercised deterministically.
    for i in range(6):
        zim = staging_dir / f"terrazim_pack_{i}.zim"
        idx = staging_dir / f"terrazim_pack_{i}.zim.idx"
        zim.write_bytes(b"zimdata")
        idx.write_bytes(b"{}")

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CLOUDFLARE_") and k != "OPENMAPZIM_SEED_TOKEN"
    }

    # Defaults should reflect nosignalmesh-seed-private and packs/maps/terrain/2026-12.
    help_res = subprocess.run(
        [str(SYNC_SCRIPT_PATH), "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert help_res.returncode == 0
    assert "nosignalmesh-seed-private" in help_res.stdout
    assert "packs/maps/terrain/2026-12" in help_res.stdout
    assert "--pull-bwlimit" in help_res.stdout
    assert "--r2-bwlimit" in help_res.stdout
    assert "--r2-shard" in help_res.stdout

    # Valid --pull-bwlimit, --r2-bwlimit, and --r2-shard 0/2 dry-run.
    dry_res = subprocess.run(
        [
            str(SYNC_SCRIPT_PATH),
            "--staging-dir",
            str(staging_dir),
            "--downloads-dir",
            str(downloads_dir),
            "--push-r2",
            "--pull-bwlimit",
            "45M",
            "--r2-bwlimit",
            "06:00,120M 00:00,off",
            "--r2-shard",
            "0/2",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert dry_res.returncode == 0, f"dry-run failed: {dry_res.stderr}\n{dry_res.stdout}"
    assert "--bwlimit 45M" in dry_res.stdout
    assert "--stats-log-level NOTICE" in dry_res.stdout
    assert "r2:nosignalmesh-seed-private/packs/maps/terrain/2026-12" in dry_res.stdout
    assert "r2_bwlimit=06:00,120M 00:00,off" in dry_res.stdout
    assert "shard=0/2" in dry_res.stdout

    # Invalid --r2-shard 2/2 must fail with exit code 2.
    bad_shard = subprocess.run(
        [
            str(SYNC_SCRIPT_PATH),
            "--staging-dir",
            str(staging_dir),
            "--downloads-dir",
            str(downloads_dir),
            "--r2-shard",
            "2/2",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert bad_shard.returncode == 2
