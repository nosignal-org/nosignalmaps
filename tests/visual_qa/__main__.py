"""CLI runner for the NoSignalMaps Playwright Visual & Look-and-Feel QA Harness.

Usage:
    python -m tests.visual_qa --out-dir build/visual-qa
    python -m tests.visual_qa --real-zims-dir /path/to/zims --out-dir build/visual-qa
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

from tests.visual_qa.scenarios import run_visual_qa_suite


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the NoSignalMaps Visual & Look-and-Feel QA gallery suite."
    )
    parser.add_argument(
        "--real-zims-dir",
        type=Path,
        default=None,
        help="Optional directory of real local .zim packs (mounted read-only via symlinks).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("build/visual-qa"),
        help="Output directory for screenshots and visual_qa_report.html.",
    )
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="nosignal-vqa-") as td:
        results, globals_, report_path = run_visual_qa_suite(
            Path(td),
            out_dir=args.out_dir,
            real_zims_dir=args.real_zims_dir,
        )

    all_asserts = [a for r in results for a in r.assertions] + globals_
    failed = [a for a in all_asserts if not a.passed]
    print(f"Visual QA complete: {len(all_asserts) - len(failed)}/{len(all_asserts)} assertions passed.")
    if report_path:
        print(f"HTML Gallery Report: {report_path}")
    for r in results:
        if r.screenshot_path:
            print(f"Screenshot: {r.screenshot_path} | {r.caption}")
    for a in failed:
        print(f"FAIL [{a.name}]: {a.detail}", file=sys.stderr)
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
