"""Automated consistency checks for the NoSignalMaps & NoSignalMesh brand architecture."""

from __future__ import annotations

from pathlib import Path
import tomllib

from terrazim.mesh.inventory import _infer_project

REPO_ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIST = REPO_ROOT / "viewer" / "dist"


def test_brand_architecture_doc_contains_canonical_matrix() -> None:
    doc = REPO_ROOT / "docs" / "BRAND_ARCHITECTURE.md"
    assert doc.is_file(), "Missing docs/BRAND_ARCHITECTURE.md"
    text = doc.read_text(encoding="utf-8")
    for token in (
        "NoSignalMaps",
        "NoSignalMesh",
        "NoSignalDrop",
        "nosignalmesh-node",
        "nosignalmaps-forge",
        "nosignalmaps-slicer",
        "nosignalmesh-seed-private",
        "nosignalmesh://",
        "nosignalmaps://",
        "org.nosignalmaps.app",
    ):
        assert token in text, f"docs/BRAND_ARCHITECTURE.md missing token: {token}"


def test_no_stale_terrazim_seed_private_references_remain() -> None:
    scan_dirs = ("docs", "scripts", "deploy", "site", "terrazim", "rust", "okf")
    hits: list[str] = []
    for rel_dir in scan_dirs:
        base = REPO_ROOT / rel_dir
        if not base.is_dir():
            continue
        for fpath in base.rglob("*"):
            if not fpath.is_file() or "target" in fpath.parts or "__pycache__" in fpath.parts:
                continue
            if fpath.relative_to(REPO_ROOT).as_posix() == "okf/log.md":
                continue
            if fpath.suffix.lower() in {".png", ".jpg", ".webp", ".woff2", ".zim", ".idx", ".svg"}:
                continue
            try:
                text = fpath.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if "terrazim-seed-private" in text:
                hits.append(str(fpath.relative_to(REPO_ROOT)))
    assert hits == [], f"Stale 'terrazim-seed-private' references found in: {hits}"


def test_inventory_classifier_supports_canonical_and_legacy_filenames() -> None:
    cases = {
        "nosignal_terrain_us_ut_1m_2026-12.zim": "terrazim",
        "terrazim_us-ut-zion.zim": "terrazim",
        "nosignal_viewer_core_2026-12.zim": "viewer",
        "nosignal_ui_overland_2026-12.zim": "viewer",
        "openmapzim_viewer.zim": "viewer",
        "nosignal_basemap_world_hybrid_2026-12.zim": "basemap",
        "openmapzim_world_base.zim": "basemap",
        "nosignal_trails_ut_2026-12.zim": "trails",
        "terrazim_trails_ut.zim": "trails",
        "nosignal_imagery_ut_1m_2026-12.zim": "imagery",
        "terrazim_imagery_ut.zim": "imagery",
        "nosignal_lands_ut_2026-12.zim": "boundaries",
        "terrazim_public_lands_ut.zim": "boundaries",
        "nosignal_marine_pacific_2026-12.zim": "marinezim",
        "marinezim_us.zim": "marinezim",
        "streetzim_us.zim": "streetzim",
        "osm-united-states-2026-11-05.zim": "streetzim",
    }
    for filename, expected in cases.items():
        actual = _infer_project(filename)
        assert actual == expected, f"{filename}: expected {expected!r}, got {actual!r}"


def test_package_manifests_and_mobile_config_branded_with_aliases() -> None:
    py = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = py["project"]["scripts"]
    assert "nosignalmaps-forge" in scripts
    assert "nosignalmaps-slicer" in scripts
    assert "terrazim" in scripts

    cap = (REPO_ROOT / "apps" / "mobile-companion" / "capacitor.config.ts").read_text(encoding="utf-8")
    assert "org.nosignalmaps.app" in cap
    assert "NoSignalMaps" in cap

    cargo = tomllib.loads((REPO_ROOT / "rust" / "openmapzim-iroh" / "Cargo.toml").read_text(encoding="utf-8"))
    bins = {b["name"] for b in cargo["bin"]}
    assert "nosignalmesh-node" in bins
    assert "openmapzim-iroh" in bins


def test_viewer_dist_stays_under_1_5_mb_budget() -> None:
    assert VIEWER_DIST.is_dir(), "viewer/dist/ missing; build viewer first"
    total_bytes = sum(p.stat().st_size for p in VIEWER_DIST.rglob("*") if p.is_file())
    assert total_bytes < 1_572_864, f"viewer/dist/ exceeded 1.5 MiB budget: {total_bytes} bytes"


def test_no_stale_legacy_brand_leaks_in_mesh_ui() -> None:
    mesh_ui_files = (
        REPO_ROOT / "site" / "mesh" / "index.html",
        REPO_ROOT / "site" / "mesh" / "docs.html",
        REPO_ROOT / "site" / "mesh" / "mesh.js",
    )
    forbidden = ("openmapzim-iroh", "terrazim drop")
    hits: list[str] = []
    for path in mesh_ui_files:
        assert path.is_file(), f"Missing mesh UI file: {path.relative_to(REPO_ROOT)}"
        lowered = path.read_text(encoding="utf-8").lower()
        for token in forbidden:
            if token in lowered:
                hits.append(f"{path.relative_to(REPO_ROOT)}: {token!r}")
    assert hits == [], f"Stale legacy brand strings leaked into site/mesh/ UI: {hits}"


def test_brand_audit_report_exists_with_three_buckets() -> None:
    report = REPO_ROOT / "docs" / "BRAND_AUDIT_REPORT.md"
    assert report.is_file(), "Missing docs/BRAND_AUDIT_REPORT.md"
    text = report.read_text(encoding="utf-8")
    for heading in (
        "Bucket A — Intentional Backwards-Compatibility Aliases",
        "Bucket B — Fixed Now (Stale User-Facing / Docs / UI Labels)",
        "Bucket C — Deferred Breaking Renames",
    ):
        assert heading in text, f"docs/BRAND_AUDIT_REPORT.md missing section: {heading}"


def test_ffi_and_mobile_companion_rebrand_invariants() -> None:
    scripts_dir = REPO_ROOT / "scripts"
    stale_ffi_hits: list[str] = []
    for fpath in scripts_dir.rglob("*"):
        if not fpath.is_file() or "__pycache__" in fpath.parts:
            continue
        try:
            text = fpath.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if "OpenMapZimIrohFFI" in text:
            stale_ffi_hits.append(str(fpath.relative_to(REPO_ROOT)))
    assert stale_ffi_hits == [], f"Stale 'OpenMapZimIrohFFI' references in scripts/: {stale_ffi_hits}"

    build_script = scripts_dir / "build_mobile_uniffi.sh"
    assert build_script.is_file(), "Missing scripts/build_mobile_uniffi.sh"
    assert "NoSignalMeshFFI.xcframework" in build_script.read_text(encoding="utf-8"), (
        "scripts/build_mobile_uniffi.sh must emit NoSignalMeshFFI.xcframework"
    )

    companion_root = REPO_ROOT / "apps" / "mobile-companion"
    skip_dirs = {".build", "build", ".gradle", "node_modules", "__pycache__"}
    scan_targets = (
        companion_root / "src",
        companion_root / "ios",
        companion_root / "android",
        companion_root / "README.md",
    )
    stale_bundle_hits: list[str] = []
    for target in scan_targets:
        if not target.exists():
            continue
        files = [target] if target.is_file() else list(target.rglob("*"))
        for fpath in files:
            if not fpath.is_file():
                continue
            rel_parts = set(fpath.relative_to(companion_root).parts)
            if rel_parts & skip_dirs:
                continue
            try:
                text = fpath.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if "org.terrazim.companion" in text:
                stale_bundle_hits.append(str(fpath.relative_to(REPO_ROOT)))
    assert stale_bundle_hits == [], (
        f"Stale 'org.terrazim.companion' references in mobile companion: {stale_bundle_hits}"
    )
