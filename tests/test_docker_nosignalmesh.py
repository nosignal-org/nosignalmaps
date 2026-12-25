"""Contract tests for fast static-musl NoSignalMesh Dockerfiles, Compose stacks, and GHCR release workflow."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "rel_path",
    [
        "deploy/Dockerfile.nosignalmesh",
        "deploy/Dockerfile.iroh",
    ],
)
def test_rust_dockerfiles_use_fast_static_musl_binary_packaging(rel_path: str) -> None:
    df_path = REPO_ROOT / rel_path
    assert df_path.is_file(), f"Missing {rel_path}"
    content = df_path.read_text(encoding="utf-8")

    # Default mode must fetch prebuilt static-musl binaries rather than compiling from scratch.
    assert "ARG BINARY_SOURCE=release" in content
    assert "FROM --platform=$BUILDPLATFORM alpine:" in content
    assert "AS fetch-release" in content
    assert "AS fetch-local" in content
    assert "AS fetch-source" in content
    assert "FROM fetch-${BINARY_SOURCE} AS binary" in content

    # Multi-arch static-musl target mapping and SHA-256 verification.
    for triple in (
        "x86_64-unknown-linux-musl",
        "aarch64-unknown-linux-musl",
        "armv7-unknown-linux-musleabihf",
    ):
        assert triple in content, f"{rel_path} missing target {triple}"
    assert "SHA256SUMS.txt" in content
    assert "sha256sum -c -" in content

    # Minimal non-root runtime with canonical binary + legacy symlink + healthcheck.
    assert re.search(r"^\s*USER\s+nosignalmesh:nosignalmesh\b", content, re.MULTILINE)
    assert "/usr/local/bin/nosignalmesh-node" in content
    assert "/usr/local/bin/openmapzim-iroh" in content
    assert "NOSIGNAL_NO_OPEN=true" in content
    assert "HEALTHCHECK" in content
    assert "/api/mesh/health" in content
    assert "http://[::1]:8094/api/mesh/health" in content
    assert "EXPOSE 8094 8095 11204/udp" in content


@pytest.mark.parametrize(
    "compose_rel",
    [
        "deploy/seeder-node/docker-compose.single.yml",
        "deploy/seeder-node/docker-compose.yml",
        "deploy/replica-node/docker-compose.yml",
        "deploy/peer-node/docker-compose.yml",
    ],
)
def test_compose_stacks_reference_ghcr_image_and_validate(compose_rel: str) -> None:
    compose_path = REPO_ROOT / compose_rel
    assert compose_path.is_file(), f"Missing {compose_rel}"
    text = compose_path.read_text(encoding="utf-8")

    assert "ghcr.io/nosignal-org/nosignalmesh-node:latest" in text
    assert "openmapzim-iroh:local" not in text, f"Stale local-only image still present in {compose_rel}"

    if shutil.which("docker"):
        res = subprocess.run(
            ["docker", "compose", "-f", str(compose_path), "config", "--quiet"],
            cwd=str(compose_path.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"docker compose config failed for {compose_rel}: {res.stderr}"


def test_single_compose_with_local_build_override_validates() -> None:
    single = REPO_ROOT / "deploy" / "seeder-node" / "docker-compose.single.yml"
    override = REPO_ROOT / "deploy" / "seeder-node" / "docker-compose.build.yml"
    assert single.is_file() and override.is_file()

    override_text = override.read_text(encoding="utf-8")
    assert "deploy/Dockerfile.nosignalmesh" in override_text
    assert "BINARY_SOURCE" in override_text

    if shutil.which("docker"):
        res = subprocess.run(
            ["docker", "compose", "-f", str(single), "-f", str(override), "config", "--quiet"],
            cwd=str(single.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"docker compose override config failed: {res.stderr}"


def test_release_workflow_and_export_script_include_multiarch_docker() -> None:
    gh_wf = (REPO_ROOT / ".github" / "workflows" / "nosignalmesh-release.yml").read_text(encoding="utf-8")
    assert "publish-docker:" in gh_wf
    assert "packages: write" in gh_wf
    assert "linux/amd64,linux/arm64,linux/arm/v7" in gh_wf
    assert "deploy/Dockerfile.nosignalmesh" in gh_wf
    assert "BINARY_SOURCE=local" in gh_wf
    assert "ghcr.io" in gh_wf

    export_sh = (REPO_ROOT / "scripts" / "export_public_nosignalmesh.sh").read_text(encoding="utf-8")
    assert "deploy/Dockerfile.nosignalmesh" in export_sh
    assert '${TARGET_DIR}/Dockerfile' in export_sh
    assert "scripts/build_nosignalmesh_release.sh" in export_sh
    chk = subprocess.run(
        ["bash", "-n", str(REPO_ROOT / "scripts" / "export_public_nosignalmesh.sh")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert chk.returncode == 0, chk.stderr
