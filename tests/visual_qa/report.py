"""Self-Contained HTML Visual Review Gallery Report (`visual_qa_report.html`).

Emits a single zero-CDN HTML contact sheet showing side-by-side full-window screenshots,
pass/fail badges, pixel/entropy/RMS/hue metrics, rendered feature counts, and layout
overlap diagnostics so engineers and reviewers can inspect every mode in seconds.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import html
import json
from pathlib import Path
from typing import Any

from tests.visual_qa.assertions import AssertionResult


@dataclass
class ScenarioResult:
    """Captured screenshot + assertions + metadata for a single Visual QA scenario."""

    scenario_id: str
    title: str
    caption: str
    mode: str
    viewport: tuple[int, int]
    screenshot_path: Path | None
    screenshot_bytes: bytes | None = None
    assertions: list[AssertionResult] = field(default_factory=list)
    extra_metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return all(a.passed for a in self.assertions)


def _img_data_uri(result: ScenarioResult) -> str:
    raw = result.screenshot_bytes
    if raw is None and result.screenshot_path is not None and result.screenshot_path.is_file():
        raw = result.screenshot_path.read_bytes()
    if not raw:
        return ""
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def write_html_report(
    results: list[ScenarioResult],
    out_path: Path,
    *,
    title: str = "NoSignalMaps Visual & Look-and-Feel QA Report",
    suite_meta: dict[str, Any] | None = None,
    global_assertions: list[AssertionResult] | None = None,
    embed_images: bool = True,
) -> Path:
    """Write a self-contained HTML contact-sheet gallery + companion JSON summary."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    g_asserts = list(global_assertions or [])
    all_asserts = [a for r in results for a in r.assertions] + g_asserts
    passed_count = sum(1 for a in all_asserts if a.passed)
    failed_count = len(all_asserts) - passed_count
    overall_ok = failed_count == 0
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    cards_html: list[str] = []
    for res in results:
        status_cls = "pass" if res.passed else "fail"
        status_txt = "PASS" if res.passed else "FAIL"
        img_src = ""
        if embed_images:
            img_src = _img_data_uri(res)
        elif res.screenshot_path is not None:
            img_src = html.escape(res.screenshot_path.name)

        checks_li = []
        for a in res.assertions:
            c_cls = "pass" if a.passed else "fail"
            c_mark = "PASS" if a.passed else "FAIL"
            checks_li.append(
                f"<li class='{c_cls}'><span class='pill {c_cls}'>{c_mark}</span> "
                f"<strong>{html.escape(a.name)}</strong>: {html.escape(a.detail)}</li>"
            )

        metric_chips = []
        for k, v in (res.extra_metrics or {}).items():
            metric_chips.append(
                f"<span class='chip'><b>{html.escape(str(k))}:</b> {html.escape(str(v))}</span>"
            )

        img_block = (
            f"<a href='{img_src}' target='_blank' rel='noopener'>"
            f"<img src='{img_src}' alt='{html.escape(res.caption)}' loading='lazy' /></a>"
            if img_src
            else "<div class='no-img'>No screenshot captured</div>"
        )

        cards_html.append(
            f"""
            <article class="card {status_cls}" data-scenario="{html.escape(res.scenario_id)}">
              <header class="card-head">
                <div>
                  <h2>{html.escape(res.title)}</h2>
                  <p class="caption">{html.escape(res.caption)} · <code>{html.escape(res.mode)}</code> · {res.viewport[0]}×{res.viewport[1]}</p>
                </div>
                <span class="badge {status_cls}">{status_txt}</span>
              </header>
              <div class="shot-wrap">{img_block}</div>
              <div class="chips">{''.join(metric_chips)}</div>
              <ul class="checks">{''.join(checks_li)}</ul>
            </article>
            """
        )

    global_rows = []
    for a in g_asserts:
        c_cls = "pass" if a.passed else "fail"
        global_rows.append(
            f"<tr class='{c_cls}'><td><span class='pill {c_cls}'>{'PASS' if a.passed else 'FAIL'}</span></td>"
            f"<td><code>{html.escape(a.name)}</code></td><td>{html.escape(a.detail)}</td></tr>"
        )

    meta_items = [
        f"<span><b>Generated:</b> {html.escape(ts)}</span>",
        f"<span><b>Scenarios:</b> {len(results)}</span>",
        f"<span><b>Assertions:</b> {passed_count}/{len(all_asserts)} passed</span>",
    ]
    for k, v in (suite_meta or {}).items():
        meta_items.append(f"<span><b>{html.escape(str(k))}:</b> {html.escape(str(v))}</span>")

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title)}</title>
<style>
  :root {{
    --bg: #f4f6f9; --surface: #ffffff; --ink: #111827; --muted: #4b5563;
    --border: #d8dee9; --pass-bg: #dcfce7; --pass-ink: #166534;
    --fail-bg: #fee2e2; --fail-ink: #991b1b; --chip-bg: #eef2f6;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--ink); }}
  .topbar {{ background: var(--surface); border-bottom: 1px solid var(--border); padding: 18px 24px; display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }}
  .topbar h1 {{ margin: 0; font-size: 20px; }}
  .meta {{ display: flex; flex-wrap: wrap; gap: 14px; color: var(--muted); font-size: 13px; margin-top: 6px; }}
  .badge {{ display: inline-block; padding: 4px 12px; border-radius: 999px; font-weight: 700; font-size: 12px; letter-spacing: 0.04em; }}
  .badge.pass, .pill.pass {{ background: var(--pass-bg); color: var(--pass-ink); }}
  .badge.fail, .pill.fail {{ background: var(--fail-bg); color: var(--fail-ink); }}
  .pill {{ display: inline-block; padding: 1px 7px; border-radius: 4px; font-weight: 700; font-size: 11px; margin-right: 4px; }}
  main {{ max-width: 1680px; margin: 0 auto; padding: 20px 24px 48px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(560px, 1fr)); gap: 20px; }}
  .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; box-shadow: 0 1px 3px rgba(15,23,42,0.06); display: flex; flex-direction: column; }}
  .card.fail {{ border-color: #ef4444; }}
  .card-head {{ padding: 14px 16px; display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; border-bottom: 1px solid var(--border); }}
  .card-head h2 {{ margin: 0; font-size: 16px; }}
  .caption {{ margin: 4px 0 0; color: var(--muted); font-size: 12.5px; }}
  .shot-wrap {{ background: #0f172a; border-bottom: 1px solid var(--border); }}
  .shot-wrap img {{ display: block; width: 100%; height: auto; }}
  .no-img {{ padding: 40px; text-align: center; color: #94a3b8; }}
  .chips {{ padding: 10px 16px 0; display: flex; flex-wrap: wrap; gap: 6px; }}
  .chip {{ background: var(--chip-bg); border-radius: 6px; padding: 3px 8px; font-size: 12px; color: #1f2937; }}
  .checks {{ margin: 10px 0 14px; padding: 0 16px; list-style: none; display: flex; flex-direction: column; gap: 6px; font-size: 12.5px; }}
  .checks li {{ padding: 6px 8px; border-radius: 6px; background: #f8fafc; border: 1px solid #e5e7eb; }}
  .checks li.fail {{ background: #fef2f2; border-color: #fecaca; }}
  .global-sec {{ margin-top: 28px; background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }}
  .global-sec h2 {{ margin: 0 0 12px; font-size: 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  tr.fail td {{ background: #fef2f2; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
</style>
</head>
<body>
  <header class="topbar">
    <div>
      <h1>{html.escape(title)}</h1>
      <div class="meta">{''.join(meta_items)}</div>
    </div>
    <span class="badge {'pass' if overall_ok else 'fail'}">{'ALL PASS' if overall_ok else f'{failed_count} FAILED'}</span>
  </header>
  <main>
    <section class="grid">
      {''.join(cards_html)}
    </section>
    {f'''<section class="global-sec">
      <h2>Cross-Mode &amp; Telemetry Assertions</h2>
      <table>
        <thead><tr><th>Status</th><th>Assertion</th><th>Detail</th></tr></thead>
        <tbody>{''.join(global_rows)}</tbody>
      </table>
    </section>''' if global_rows else ''}
  </main>
</body>
</html>
"""
    out_path.write_text(doc, encoding="utf-8")

    # Emit companion JSON report for CI parsing
    json_path = out_path.with_suffix(".json")
    summary = {
        "generated_at": ts,
        "overall_passed": overall_ok,
        "passed_assertions": passed_count,
        "total_assertions": len(all_asserts),
        "suite_meta": suite_meta or {},
        "scenarios": [
            {
                "scenario_id": r.scenario_id,
                "title": r.title,
                "caption": r.caption,
                "mode": r.mode,
                "viewport": list(r.viewport),
                "screenshot": str(r.screenshot_path) if r.screenshot_path else None,
                "passed": r.passed,
                "extra_metrics": r.extra_metrics,
                "assertions": [
                    {"name": a.name, "passed": a.passed, "detail": a.detail, "metrics": a.metrics}
                    for a in r.assertions
                ],
            }
            for r in results
        ],
        "global_assertions": [
            {"name": a.name, "passed": a.passed, "detail": a.detail, "metrics": a.metrics}
            for a in g_asserts
        ],
    }
    json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return out_path
