"""Automated public-release hygiene gate verifying zero secrets, PII, or backlog ID leaks.

Public-safe generic patterns live in this file; optional private operator patterns
(homelab hostnames, personal WAN IPs, cloud project IDs) are loaded from an excluded
JSON file (`PRIVATE_HYGIENE_PATTERNS` env var or `okf/private_hygiene_patterns.json`
when present locally) so zero private literals are ever committed or exported to public
repositories.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

REPO_ROOT = Path(__file__).resolve().parents[1]

# Paths excluded from public release exports (kept strictly private)
EXCLUDED_PREFIXES = (
    "docs/BACKLOG.md",
    "okf/",
    ".archify/",
    ".gcp_reports/",
    ".wrangler/",
    ".impeccable/",
    "terrazim.egg-info/",
    "local_preview/",
    "viewer/dist/",
    "viewer/dist-ham/",
    "viewer/dist-topo/",
    "viewer/dist-drive/",
    "apps/mobile-companion/node_modules/",
    "apps/mobile-companion/dist/",
    "apps/nosignalmesh-ui/node_modules/",
    "apps/nosignalmesh-ui/dist/",
    "viewer/node_modules/",
    "rust/openmapzim-iroh/target/",
    "data/",
    "dist/",
)

TEXT_SUFFIXES_SKIP = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".woff2",
    ".ttf",
    ".otf",
    ".zim",
    ".idx",
    ".pmtiles",
    ".tif",
    ".tiff",
    ".gz",
    ".zip",
    ".pbf",
}

GENERIC_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("backlog_id", re.compile(r"\bBL-\d+\b")),
    ("macos_home_path", re.compile(r"/Users/[A-Za-z0-9._-]+/")),
    ("aws_access_key", re.compile("AKIA" + "[0-9A-Z]{16}")),
    ("pem_private_key", re.compile("-----BEGIN " + "[A-Z ]*PRIVATE KEY-----")),
    ("github_token", re.compile("gh[pousr]_" + "[A-Za-z0-9_]{36,}")),
)

GENERIC_LINE_ALLOWLIST: tuple[re.Pattern[str], ...] = (
    # Documentation placeholder paths like /Users/you/... or /Users/<user>/...
    re.compile(r"/Users/(?:you|user|username|alice|bob|<[^>]+>)/", re.IGNORECASE),
    # Regex self-reference inside this hygiene test module
    re.compile(r're\.compile\(r"/Users/'),
)


def _private_patterns_path() -> Path | None:
    override = os.environ.get("PRIVATE_HYGIENE_PATTERNS", "").strip()
    if override:
        p = Path(override).resolve()
        return p if p.is_file() else None
    default = REPO_ROOT / "okf" / "private_hygiene_patterns.json"
    return default if default.is_file() else None


def load_hygiene_rules() -> tuple[
    tuple[tuple[str, re.Pattern[str]], ...],
    tuple[re.Pattern[str], ...],
]:
    patterns: list[tuple[str, re.Pattern[str]]] = list(GENERIC_FORBIDDEN_PATTERNS)
    allowlist: list[re.Pattern[str]] = list(GENERIC_LINE_ALLOWLIST)

    priv_path = _private_patterns_path()
    if priv_path is not None:
        raw = json.loads(priv_path.read_text(encoding="utf-8"))
        for entry in raw.get("patterns", []):
            flags = re.IGNORECASE if entry.get("ignorecase") else 0
            patterns.append((str(entry["name"]), re.compile(str(entry["regex"]), flags)))
        for entry in raw.get("geographic_line_allowlist", []):
            flags = re.IGNORECASE if entry.get("ignorecase") else 0
            allowlist.append(re.compile(str(entry["regex"]), flags))

    return tuple(patterns), tuple(allowlist)


FORBIDDEN_PATTERNS, GEOGRAPHIC_LINE_ALLOWLIST = load_hygiene_rules()


def _scan_root() -> Path:
    override = (
        os.environ.get("NOSIGNAL_HYGIENE_ROOT", "").strip()
        or os.environ.get("TERRA_HYGIENE_ROOT", "").strip()
    )
    return Path(override).resolve() if override else REPO_ROOT


def _candidate_files(root: Path) -> list[Path]:
    git_dir = root / ".git"
    if git_dir.exists():
        res = subprocess.run(
            ["git", "-C", str(root), "ls-files"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return [root / rel for rel in res.stdout.splitlines() if rel.strip()]
    return [p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts]


def test_public_release_tree_contains_zero_pii_homelab_or_backlog_ids() -> None:
    root = _scan_root()
    if root != REPO_ROOT:
        assert not (root / ".git").exists(), (
            f"Exported public tree must not contain .git directory or worktree pointer: {root / '.git'}"
        )
        assert not (root / "okf").exists(), (
            f"Exported public tree must not contain private okf/ directory: {root / 'okf'}"
        )
    patterns, allowlist = load_hygiene_rules()
    violations: list[str] = []

    for fpath in sorted(_candidate_files(root)):
        if not fpath.is_file():
            continue
        rel = fpath.relative_to(root).as_posix()
        if any(rel == pref or rel.startswith(pref) for pref in EXCLUDED_PREFIXES):
            continue
        if fpath.suffix.lower() in TEXT_SUFFIXES_SKIP:
            continue
        try:
            text = fpath.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for line_no, line in enumerate(text.splitlines(), 1):
            for rule_name, pat in patterns:
                if pat.search(line):
                    if any(a.search(line) for a in allowlist):
                        continue
                    violations.append(f"{rel}:{line_no} [{rule_name}]: {line.strip()[:120]}")

    assert not violations, "Public repo hygiene check failed:\n" + "\n".join(violations[:40])
