"""openZIM 6.3 packager for standalone `openmapzim_viewer.zim` and data-only HTML stubs."""

from __future__ import annotations

import html
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from libzim.writer import Compression, Creator, Hint

from terrazim.zim.pack import (
    MAX_DESC_LEN,
    MAX_TITLE_LEN,
    _TerraZimItem,
    _extract_html_title,
    _guess_mimetype,
    _iter_files,
    generate_illustration_48x48,
    should_compress_entry,
)

logger = logging.getLogger(__name__)

MAX_VIEWER_BUNDLE_BYTES: int = 3_145_728
MAX_VIEWER_ZIM_BYTES: int = 2_000_000
MAX_DATA_ONLY_STUB_BYTES: int = 4096

VIEWER_ZIM_NAME: str = "openmapzim_viewer"
VIEWER_ZIM_TITLE: str = "OpenMapZIM Field Viewer"


def build_data_only_stub_html(
    project: str,
    title: str,
    region: str,
    bounds: list[float] | None,
    *,
    extra_summary: str = "",
) -> str:
    """Build an ultra-lightweight (< 4096 B) fallback HTML stub for `--data-only` ZIMs.

    Summarizes installed layer metadata and links to `../openmapzim_viewer/index.html`
    with zero external requests or heavy JS/CSS dependencies.
    """
    bounds_str = (
        f"[{', '.join(f'{float(b):.4f}' for b in bounds)}]"
        if bounds and len(bounds) == 4
        else "unspecified"
    )
    safe_project = html.escape((project or "terrazim")[:48], quote=True)
    safe_title = html.escape((title or "OpenMapZIM Data Layer")[:120], quote=True)
    safe_region = html.escape((region or "custom")[:80], quote=True)
    safe_bounds = html.escape(bounds_str, quote=True)
    safe_extra = html.escape((extra_summary or "")[:200], quote=True)
    extra_p = f"<p class=\"m\">{safe_extra}</p>" if safe_extra else ""

    doc = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"/>"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"/>"
        f"<title>{safe_title}</title>"
        "<style>"
        "body{margin:0;font-family:system-ui,-apple-system,sans-serif;background:#0b1015;color:#e6edf3;padding:1.5rem}"
        ".c{max-width:600px;margin:0 auto;background:#141b23;border:1px solid #263341;border-radius:10px;padding:1.25rem}"
        "h1{margin:0 0 .5rem;font-size:1.2rem}p,li{color:#9eb0c2;font-size:.92rem;line-height:1.45}"
        ".b{display:inline-block;margin-top:.75rem;padding:.55rem .95rem;border-radius:6px;"
        "background:#2fd180;color:#07130d;text-decoration:none;font-weight:700}"
        "code{color:#e6edf3}"
        "</style></head><body><main class=\"c\">"
        f"<h1>{safe_title}</h1>"
        "<p>Data-only OpenMapZIM archive (no bundled viewer JS/CSS).</p>"
        "<ul>"
        f"<li>Project: <code>{safe_project}</code></li>"
        f"<li>Region: <code>{safe_region}</code></li>"
        f"<li>Bounds: <code>{safe_bounds}</code></li>"
        "<li>Config: <code>map-config.json</code></li>"
        "</ul>"
        f"{extra_p}"
        "<a class=\"b\" href=\"../openmapzim_viewer/index.html\">Open in OpenMapZIM Field Viewer</a>"
        "</main></body></html>"
    )
    if len(doc.encode("utf-8")) >= MAX_DATA_ONLY_STUB_BYTES:
        doc = (
            "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"/>"
            f"<title>{safe_title[:64]}</title></head><body>"
            f"<h1>{safe_title[:64]}</h1>"
            f"<p>Project: {safe_project} | Region: {safe_region} | Bounds: {safe_bounds}</p>"
            "<p><a href=\"../openmapzim_viewer/index.html\">Open in OpenMapZIM Field Viewer</a></p>"
            "</body></html>"
        )
    return doc


def pack_viewer_zim(
    viewer_dir: Path,
    output_path: Path,
    workers: int = 4,
) -> dict[str, Any]:
    """Pack `viewer/dist/` (< 3.0 MiB uncompressed) into standalone `openmapzim_viewer.zim` (< 2.0 MB compressed)."""
    viewer_dir = Path(viewer_dir)
    if not (viewer_dir / "index.html").is_file():
        raise FileNotFoundError(f"Missing index.html in viewer_dir: {viewer_dir}")

    all_files = _iter_files(viewer_dir)
    total_viewer_bytes = sum(p.stat().st_size for p in all_files)
    if total_viewer_bytes >= MAX_VIEWER_BUNDLE_BYTES:
        raise ValueError(
            f"viewer_dir total size {total_viewer_bytes} bytes must be strictly < {MAX_VIEWER_BUNDLE_BYTES} bytes"
        )

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()

    viewer_cfg: dict[str, Any] = {
        "schema": "openmapzim.viewer-config.v1",
        "project": "viewer",
        "title": VIEWER_ZIM_TITLE,
        "composerMode": "catalog",
        "catalogEndpoints": ["/api/catalog.json", "/catalog/v2/entries"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources": {},
    }
    raw_cfg = json.dumps(viewer_cfg, indent=2).encode("utf-8")

    stats: dict[str, int] = {
        "html_front_articles": 0,
        "viewer_assets": 0,
        "pmtiles_bundled": 0,
        "uncompressed_entries": 0,
        "zstd_entries": 0,
    }
    seen_paths: set[str] = set()

    assert len(VIEWER_ZIM_TITLE) <= MAX_TITLE_LEN
    desc = "Standalone decoupled OpenMapZIM 3D Terrain & Multi-ZIM Field Viewer"
    assert len(desc) <= MAX_DESC_LEN

    with (
        Creator(output_path)
        .config_compression(Compression.zstd)
        .config_clustersize(2 * 1024 * 1024)
        .config_nbworkers(max(1, int(workers)))
        .config_indexing(True, "eng") as creator
    ):
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", VIEWER_ZIM_NAME)
        creator.add_metadata("Title", VIEWER_ZIM_TITLE)
        creator.add_metadata("Description", desc)
        creator.add_metadata(
            "LongDescription",
            "Standalone decoupled OpenMapZIM 3D WebGL Terrain-RGB, Multi-ZIM Catalog Composer, "
            "and offline route planning viewer archive.",
        )
        creator.add_metadata("Creator", "TerraZIM")
        creator.add_metadata("Publisher", "TerraZIM")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", "viewer;openmapzim;terrazim;maps;offline;catalog")
        creator.add_metadata("Source", "OpenMapZIM / TerraZIM")
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        for fpath in all_files:
            rel = fpath.relative_to(viewer_dir).as_posix().lstrip("/")
            if fpath.suffix.lower() == ".pmtiles":
                continue  # Maintain 0 .pmtiles inside .zim
            if rel == "map-config.json":
                continue  # Emit authoritative openmapzim.viewer-config.v1 below
            if rel in seen_paths:
                continue
            seen_paths.add(rel)

            ext = fpath.suffix.lower()
            is_html = ext in (".html", ".htm")
            mimetype = _guess_mimetype(fpath)
            title = _extract_html_title(fpath, fpath.stem) if is_html else ""
            compress_flag = 1 if should_compress_entry(fpath, fpath.stat().st_size) else 0
            hints: dict[Hint, int] = {
                Hint.FRONT_ARTICLE: 1 if is_html else 0,
                Hint.COMPRESS: compress_flag,
            }
            if is_html:
                stats["html_front_articles"] += 1
            if compress_flag:
                stats["zstd_entries"] += 1
            else:
                stats["uncompressed_entries"] += 1
            stats["viewer_assets"] += 1

            creator.add_item(
                _TerraZimItem(
                    rel,
                    mimetype,
                    title,
                    src_path=fpath,
                    hints=hints,
                )
            )

        seen_paths.add("map-config.json")
        stats["zstd_entries"] += 1
        stats["viewer_assets"] += 1
        creator.add_item(
            _TerraZimItem(
                "map-config.json",
                "application/json",
                "",
                raw_bytes=raw_cfg,
                hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
            )
        )

    out_size = output_path.stat().st_size
    if out_size >= MAX_VIEWER_ZIM_BYTES:
        output_path.unlink(missing_ok=True)
        raise ValueError(
            f"packed viewer ZIM size {out_size} bytes must be strictly < {MAX_VIEWER_ZIM_BYTES} bytes"
        )

    return {
        "zim_path": str(output_path),
        "size_bytes": out_size,
        "viewer_bytes": total_viewer_bytes,
        "counts": stats,
        "map_config": viewer_cfg,
    }
