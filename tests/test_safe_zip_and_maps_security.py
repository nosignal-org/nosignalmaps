"""Regression tests for Phase 1 NoSignalMaps security hardening (Zip Slip, zip bombs, CSP, workflow injection)."""

from __future__ import annotations

import io
from pathlib import Path
import re
import stat
import zipfile

import pytest

from terrazim.fetch.safe_zip import safe_extract_zip

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_zip_bytes(entries: list[tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in entries:
            zi = zipfile.ZipInfo(name)
            if mode:
                zi.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(zi, data)
    return buf.getvalue()


def test_safe_extract_zip_allows_clean_nested_archive(tmp_path: Path) -> None:
    raw = _make_zip_bytes([("sub/dir/tile.txt", b"hello terrain", 0o100644)])
    dest = tmp_path / "out"
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        extracted = safe_extract_zip(zf, dest)
    assert len(extracted) == 1
    assert (dest / "sub" / "dir" / "tile.txt").read_bytes() == b"hello terrain"


@pytest.mark.parametrize(
    "bad_name",
    [
        "../escape.txt",
        "sub/../../escape.txt",
        "/etc/passwd",
        "\\windows\\system32\\evil.dll",
        "C:evil.txt",
        "C:/evil.txt",
    ],
)
def test_safe_extract_zip_blocks_zip_slip_and_bad_paths(tmp_path: Path, bad_name: str) -> None:
    raw = _make_zip_bytes([(bad_name, b"pwn", 0o100644)])
    dest = tmp_path / "extract"
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        with pytest.raises(ValueError, match="Unsafe"):
            safe_extract_zip(zf, dest)
    assert not (tmp_path / "escape.txt").exists()


def test_safe_extract_zip_blocks_null_byte_in_member_name(tmp_path: Path) -> None:
    from terrazim.fetch.safe_zip import _validate_zip_member

    zi = zipfile.ZipInfo("placeholder.txt")
    zi.filename = "dir/null\x00byte.txt"
    with pytest.raises(ValueError, match="Unsafe"):
        _validate_zip_member(zi, tmp_path.resolve())


def test_safe_extract_zip_blocks_prefix_sibling_escape(tmp_path: Path) -> None:
    raw = _make_zip_bytes([("../extract_evil/pwn.txt", b"pwn", 0o100644)])
    dest = tmp_path / "extract"
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        with pytest.raises(ValueError, match="Unsafe"):
            safe_extract_zip(zf, dest)
    assert not (tmp_path / "extract_evil" / "pwn.txt").exists()


def test_safe_extract_zip_blocks_symlinks(tmp_path: Path) -> None:
    symlink_mode = stat.S_IFLNK | 0o777
    raw = _make_zip_bytes([("evil_link", b"/etc/passwd", symlink_mode)])
    dest = tmp_path / "extract"
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        with pytest.raises(ValueError, match="symlink"):
            safe_extract_zip(zf, dest)


def test_safe_extract_zip_blocks_zip_bomb_and_file_count_cap(tmp_path: Path) -> None:
    bomb = _make_zip_bytes([("bomb.bin", b"\x00" * (2 * 1024 * 1024), 0o100644)])
    dest = tmp_path / "bomb_out"
    with zipfile.ZipFile(io.BytesIO(bomb), "r") as zf:
        with pytest.raises(ValueError, match="max_total_bytes"):
            safe_extract_zip(zf, dest, max_total_bytes=64 * 1024)
    assert not (dest / "bomb.bin").exists()

    many = _make_zip_bytes([(f"f{i}.txt", b"x", 0o100644) for i in range(12)])
    with zipfile.ZipFile(io.BytesIO(many), "r") as zf:
        with pytest.raises(ValueError, match="max_files"):
            safe_extract_zip(zf, tmp_path / "many_out", max_files=10)


def test_offline_viewers_enforce_airgapped_csp_meta() -> None:
    for rel in ("viewer/index.html", "viewer/ham.html", "viewer/topo.html", "viewer/drive.html"):
        html = (REPO_ROOT / rel).read_text(encoding="utf-8")
        m = re.search(
            r'http-equiv="Content-Security-Policy"\s+content="([^"]+)"',
            html,
            re.IGNORECASE | re.DOTALL,
        )
        assert m is not None, f"Missing CSP meta tag in {rel}"
        csp = m.group(1)
        assert "default-src 'self'" in csp
        assert "script-src 'self'" in csp
        assert "connect-src 'self'" in csp
        assert "object-src 'none'" in csp
        assert "base-uri 'none'" in csp
        assert "unsafe-eval" not in csp
        # Only viewer/index.html and viewer/drive.html may allow https://tile.openstreetmap.org
        # strictly inside img-src for the Online OSM Starter Basemap (0 offline packs + online).
        csp_without_osm_img = csp
        if rel in ("viewer/index.html", "viewer/drive.html"):
            csp_without_osm_img = csp.replace(
                "img-src 'self' data: blob: https://tile.openstreetmap.org",
                "img-src 'self' data: blob:",
            )
        assert "http:" not in csp_without_osm_img and "https:" not in csp_without_osm_img, (
            f"Unexpected external origin in CSP for {rel}: {csp}"
        )


def test_release_workflow_avoids_inline_input_shell_interpolation() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "nosignalmesh-release.yml"
    text = wf_path.read_text(encoding="utf-8")
    in_run = False
    run_indent = 0
    for idx, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if re.match(r"^-?\s*run:\s*\|", stripped):
            in_run = True
            run_indent = indent
            continue
        if in_run:
            if stripped and indent <= run_indent:
                in_run = False
            elif "${{ github.event.inputs." in line or "${{ inputs." in line:
                pytest.fail(
                    f"Unsafe inline workflow input interpolation inside run block at line {idx}: {line.strip()}"
                )
