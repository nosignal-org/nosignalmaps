"""Regression tests enforcing NoSignalMesh documentation honesty and OKF link hygiene."""

from __future__ import annotations

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = REPO_ROOT / "docs"
OKF_DIR = REPO_ROOT / "okf"
COMPARISON_DOC = DOCS_DIR / "NOSIGNALMESH_VS_BITTORRENT.md"

BANNED_CLAIMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("zero_ip_nat_overclaim", re.compile(r"zero-ip\s+nat", re.IGNORECASE)),
    (
        "zero_bittorrent_ip_leaks_overclaim",
        re.compile(r"zero\s+bittorrent\s+ip\s+leaks", re.IGNORECASE),
    ),
)

LEADING_SLASH_OKF_LINK_RE = re.compile(r"\]\(/[^)\s]+\.md(?:#[^)\s]*)?\)")


def _iter_mesh_docs_and_okf_files() -> list[Path]:
    files: list[Path] = sorted(DOCS_DIR.glob("NOSIGNALMESH_*.md"))
    files.extend(sorted(OKF_DIR.rglob("*.md")))
    return files


def test_no_banned_misleading_claims_in_mesh_docs_and_okf() -> None:
    files = _iter_mesh_docs_and_okf_files()
    assert files, "Expected NOSIGNALMESH_*.md and okf/**/*.md files to exist"

    violations: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT).as_posix()
        for line_no, line in enumerate(text.splitlines(), 1):
            for rule_name, pattern in BANNED_CLAIMS:
                if pattern.search(line):
                    violations.append(f"{rel}:{line_no} [{rule_name}]: {line.strip()[:120]}")

    assert not violations, "Banned misleading claims found:\n" + "\n".join(violations)


def test_nosignalmesh_vs_bittorrent_doc_exists_with_required_sections() -> None:
    assert COMPARISON_DOC.is_file(), f"Missing canonical comparison doc: {COMPARISON_DOC}"
    text = COMPARISON_DOC.read_text(encoding="utf-8")

    required_headings = (
        "## Where BitTorrent Wins",
        "## Where NoSignalMesh Wins",
        "## Hybrid Coexistence",
        "## Deliberate Non-Goals",
    )
    missing_headings = [h for h in required_headings if h not in text]
    assert not missing_headings, f"Missing required headings in {COMPARISON_DOC.name}: {missing_headings}"

    required_tokens = (
        "BEP 52",
        "BEP 19",
        "BEP 29",
        "BEP 55",
        "128 GiB",
        "sequential single-peer",
        "SG-14",
        "T1",
        "T10",
        "FMD-V14",
        "Zero-IP signed catalogs",
        "packet-layer IPs",
    )
    missing_tokens = [tok for tok in required_tokens if tok not in text]
    assert not missing_tokens, f"Missing required honesty tokens in {COMPARISON_DOC.name}: {missing_tokens}"


def test_okf_has_zero_leading_slash_internal_markdown_links() -> None:
    okf_files = sorted(OKF_DIR.rglob("*.md"))
    assert okf_files, "Expected okf/**/*.md files to exist"

    violations: list[str] = []
    for path in okf_files:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT).as_posix()
        for line_no, line in enumerate(text.splitlines(), 1):
            match = LEADING_SLASH_OKF_LINK_RE.search(line)
            if match:
                violations.append(f"{rel}:{line_no}: {match.group(0)}")

    assert not violations, "Leading-slash internal links found in okf/:\n" + "\n".join(violations)


def test_audited_doc_vs_code_drifts_are_resolved() -> None:
    guide_text = (DOCS_DIR / "NOSIGNALMESH_GUIDE.md").read_text(encoding="utf-8")
    sidecar_okf = (OKF_DIR / "roadmap" / "rust-iroh-sidecar-contract.md").read_text(encoding="utf-8")
    mobile_okf = (OKF_DIR / "viewer-and-clients" / "mobile-companion-and-itak.md").read_text(encoding="utf-8")

    # Stale futures_lite::future::race Endgame claim must not remain.
    for path in _iter_mesh_docs_and_okf_files():
        text = path.read_text(encoding="utf-8")
        assert "futures_lite::future::race" not in text, (
            f"Stale futures_lite::future::race Endgame claim remains in {path.relative_to(REPO_ROOT)}"
        )

    # Delay-delta LedbatState semantics documented in guide & OKF sidecar contract.
    assert "base_rtt_ms" in guide_text and "queuing_delay_ms" in guide_text
    assert "base_rtt_ms" in sidecar_okf and "queuing_delay_ms" in sidecar_okf

    # Endgame STOP_SENDING per-piece AbortHandle cancellation documented cleanly.
    assert "AbortHandle" in sidecar_okf and "STOP_SENDING" in sidecar_okf

    # Mobile deliberate sequential single-peer failover documented explicitly.
    assert "sequential single-peer" in mobile_okf.lower()
    assert "pull_mesh_blob_to_file" in mobile_okf
