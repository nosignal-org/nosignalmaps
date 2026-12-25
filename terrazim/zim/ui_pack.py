"""openZIM packager for standalone `< 2.0 MB` community UI profile archives (`nosignal_ui_<profile>.zim`).

Declarative UI profiles conform to `openmapzim.ui-profile.v1` and contain zero
executable plugins or external network references, keeping both web archives and
native iOS/Android profile imports compliant with Apple App Store Guideline 2.5.2.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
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

UI_PROFILE_SCHEMA: str = "openmapzim.ui-profile.v1"
MAX_UI_ZIM_BYTES: int = 2_097_152  # strictly < 2.0 MiB
MAX_HAM_UI_ZIM_BYTES: int = 2_000_000  # strictly < 2.0 MB decimal for HAM-UI
MAX_TOPO_UI_ZIM_BYTES: int = 2_000_000  # strictly < 2.0 MB decimal for Topo 2D UI
MAX_DRIVE_UI_ZIM_BYTES: int = 2_000_000  # strictly < 2.0 MB decimal for Drive Nav UI
MAX_THEME_CSS_BYTES: int = 131_072  # 128 KiB optional custom theme CSS cap

VALID_THEMES: frozenset[str] = frozenset({"day", "dim-night", "red-light"})
VALID_MVUM_FILTERS: frozenset[str] = frozenset({"all", "4x4", "high_clearance", "moto", "open_now"})
VALID_LAND_MODES: frozenset[str] = frozenset({"topo_sun", "topo_paper", "slope_grade", "elev_band", "lidar_mono"})
REGISTERED_WIDGET_IDS: frozenset[str] = frozenset(
    {
        "inclinometer",
        "mvum_chips",
        "convoy_toggle",
        "rf_los_shortcut",
        "oled_red_light",
        "trail_card",
        "hazard_legend",
        "solar_shortcut",
        "cache_pill",
        "oled_battery_saver",
        "marine_depth_card",
        "vhf_ch16_shortcut",
        "compass_wmm25",
    }
)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,47}$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_HEX_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_EXTERNAL_URL_RE = re.compile(r"(?:https?://|(?<![a-z0-9:])//[a-z0-9.-]+)", re.IGNORECASE)
_DANGEROUS_CSS_RE = re.compile(r"(@import|url\s*\(|expression\s*\(|javascript:|<script|</style)", re.IGNORECASE)


def default_ui_zim_filename(profile_id: str) -> str:
    """Return canonical UI profile archive filename `nosignal_ui_<profile>.zim`."""
    slug = profile_id.strip().lower()
    if not _SLUG_RE.match(slug):
        raise ValueError(f"Invalid profile id for filename: {profile_id!r}")
    return f"nosignal_ui_{slug}.zim"


def _scan_strings_forbidden(value: Any, path: str, errors: list[str]) -> None:
    if isinstance(value, str):
        if _EXTERNAL_URL_RE.search(value):
            errors.append(f"{path}: external URLs are forbidden in air-gapped UI profiles")
        if _DANGEROUS_CSS_RE.search(value):
            errors.append(f"{path}: unsafe CSS or script token rejected")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _scan_strings_forbidden(item, f"{path}[{idx}]", errors)
    elif isinstance(value, dict):
        for key, item in value.items():
            _scan_strings_forbidden(item, f"{path}.{key}", errors)


def _check_hex(obj: dict[str, Any], key: str, path: str, errors: list[str]) -> None:
    val = obj.get(key)
    if not isinstance(val, str) or not _HEX_COLOR_RE.match(val):
        errors.append(f"{path}.{key}: expected hex color (#RGB, #RRGGBB, or #RRGGBBAA)")


def validate_ui_profile_dict(raw: Any) -> list[str]:
    """Validate a parsed `openmapzim.ui-profile.v1` dictionary, returning error strings."""
    errors: list[str] = []
    if not isinstance(raw, dict):
        return ["profile root must be a JSON object"]

    _scan_strings_forbidden(raw, "profile", errors)

    if raw.get("schema") != UI_PROFILE_SCHEMA:
        errors.append(f'schema: must equal "{UI_PROFILE_SCHEMA}"')

    pid = raw.get("id")
    if not isinstance(pid, str) or not _SLUG_RE.match(pid):
        errors.append("id: must match ^[a-z0-9][a-z0-9_-]{1,47}$")

    name = raw.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 64:
        errors.append("name: must be a non-empty string up to 64 characters")

    version = raw.get("version")
    if not isinstance(version, str) or not _SEMVER_RE.match(version):
        errors.append("version: must match semver X.Y.Z")

    desc = raw.get("description")
    if desc is not None and (not isinstance(desc, str) or len(desc) > 240):
        errors.append("description: must be a string up to 240 characters")

    author = raw.get("author")
    if author is not None and (not isinstance(author, str) or len(author) > 64):
        errors.append("author: must be a string up to 64 characters")

    display = raw.get("display")
    if not isinstance(display, dict):
        errors.append("display: required object missing")
    else:
        if display.get("defaultTheme") not in VALID_THEMES:
            errors.append('display.defaultTheme: must be "day", "dim-night", or "red-light"')
        for bkey in ("oledMode", "batterySaver", "disableBackdropBlur"):
            if not isinstance(display.get(bkey), bool):
                errors.append(f"display.{bkey}: must be boolean")

    touch = raw.get("touch")
    if not isinstance(touch, dict):
        errors.append("touch: required object missing")
    else:
        if not isinstance(touch.get("glovedMode"), bool):
            errors.append("touch.glovedMode: must be boolean")
        mt = touch.get("minTargetPx")
        if (
            isinstance(mt, bool)
            or not isinstance(mt, (int, float))
            or not math.isfinite(mt)
            or mt < 44
            or mt > 96
        ):
            errors.append("touch.minTargetPx: must be a number between 44 and 96")

    tokens = raw.get("tokens")
    if not isinstance(tokens, dict):
        errors.append("tokens: required object missing")
    else:
        for ckey in (
            "accent",
            "accentContrast",
            "bgPanel",
            "bgElevated",
            "border",
            "textPrimary",
            "textMuted",
        ):
            _check_hex(tokens, ckey, "tokens", errors)
        radius = tokens.get("radiusPx")
        if (
            isinstance(radius, bool)
            or not isinstance(radius, (int, float))
            or not math.isfinite(radius)
            or radius < 0
            or radius > 24
        ):
            errors.append("tokens.radiusPx: must be a number between 0 and 24")
        fscale = tokens.get("fontScale")
        if (
            isinstance(fscale, bool)
            or not isinstance(fscale, (int, float))
            or not math.isfinite(fscale)
            or fscale < 0.85
            or fscale > 1.35
        ):
            errors.append("tokens.fontScale: must be a number between 0.85 and 1.35")

    palettes = raw.get("palettes")
    if palettes is not None:
        if not isinstance(palettes, dict):
            errors.append("palettes: must be an object")
        else:
            td = palettes.get("trailDifficulty")
            if td is not None:
                if not isinstance(td, dict):
                    errors.append("palettes.trailDifficulty: must be an object")
                else:
                    for k in ("easy", "moderate", "hard", "extreme"):
                        _check_hex(td, k, "palettes.trailDifficulty", errors)
            sh = palettes.get("slopeHazard")
            if sh is not None:
                if not isinstance(sh, dict):
                    errors.append("palettes.slopeHazard: must be an object")
                else:
                    for k in ("low", "moderate", "elevated", "high", "extreme"):
                        _check_hex(sh, k, "palettes.slopeHazard", errors)

    widgets = raw.get("widgets")
    if not isinstance(widgets, list):
        errors.append("widgets: required array missing")
    else:
        for wid in widgets:
            if not isinstance(wid, str) or wid not in REGISTERED_WIDGET_IDS:
                errors.append(f"widgets: unknown widget id {wid!r}")

    defaults = raw.get("defaults")
    if defaults is not None:
        if not isinstance(defaults, dict):
            errors.append("defaults: must be an object")
        else:
            lm = defaults.get("landMode")
            if lm is not None and lm not in VALID_LAND_MODES:
                errors.append("defaults.landMode: invalid land mode")
            mf = defaults.get("mvumFilter")
            if mf is not None and mf not in VALID_MVUM_FILTERS:
                errors.append("defaults.mvumFilter: invalid MVUM filter")

    return errors


def validate_theme_css(css_text: str) -> list[str]:
    """Reject external URLs, `@import`, or script tokens in optional profile theme CSS."""
    errors: list[str] = []
    if len(css_text.encode("utf-8")) > MAX_THEME_CSS_BYTES:
        errors.append(f"theme CSS exceeds {MAX_THEME_CSS_BYTES} bytes")
    if _EXTERNAL_URL_RE.search(css_text):
        errors.append("theme CSS must not reference external URLs")
    if _DANGEROUS_CSS_RE.search(css_text):
        errors.append("theme CSS contains forbidden directive (@import, url(), expression(), or script tag)")
    return errors


def pack_ui_zim(
    viewer_dir: Path,
    profile_path: Path,
    output_path: Path | None = None,
    *,
    theme_css_path: Path | None = None,
    workers: int = 4,
    max_bytes: int = MAX_UI_ZIM_BYTES,
) -> dict[str, Any]:
    """Pack `viewer/dist/`, `ui-profile.json`, and optional theme CSS into `< 2.0 MB` `.zim`."""
    viewer_dir = Path(viewer_dir)
    if not (viewer_dir / "index.html").is_file():
        raise FileNotFoundError(f"Missing index.html in viewer_dir: {viewer_dir}")

    profile_path = Path(profile_path)
    if not profile_path.is_file():
        raise FileNotFoundError(f"Missing profile JSON: {profile_path}")

    profile_raw_text = profile_path.read_text(encoding="utf-8")
    try:
        profile_data = json.loads(profile_raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid UI profile JSON: {exc}") from exc

    profile_errors = validate_ui_profile_dict(profile_data)
    if profile_errors:
        raise ValueError("Invalid UI profile: " + "; ".join(profile_errors))

    theme_css_bytes: bytes | None = None
    if theme_css_path is not None:
        css_file = Path(theme_css_path)
        if not css_file.is_file():
            raise FileNotFoundError(f"Missing theme CSS file: {css_file}")
        css_text = css_file.read_text(encoding="utf-8")
        css_errors = validate_theme_css(css_text)
        if css_errors:
            raise ValueError("Invalid theme CSS: " + "; ".join(css_errors))
        theme_css_bytes = css_text.encode("utf-8")

    profile_id: str = profile_data["id"]
    profile_name: str = profile_data["name"].strip()
    target_output = (
        Path(output_path)
        if output_path is not None
        else Path.cwd() / default_ui_zim_filename(profile_id)
    )
    target_output.parent.mkdir(parents=True, exist_ok=True)
    if target_output.exists():
        target_output.unlink()

    all_files = _iter_files(viewer_dir)
    total_viewer_bytes = sum(p.stat().st_size for p in all_files)

    viewer_cfg: dict[str, Any] = {
        "schema": "openmapzim.viewer-config.v1",
        "project": "ui-profile",
        "title": f"NoSignalMaps UI — {profile_name}",
        "composerMode": "catalog",
        "catalogEndpoints": ["/api/catalog.json", "/catalog/v2/entries"],
        "uiProfile": "ui-profile.json",
        "uiProfileId": profile_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources": {},
    }
    if theme_css_bytes is not None:
        viewer_cfg["uiThemeCss"] = "ui-theme.css"

    raw_cfg = json.dumps(viewer_cfg, indent=2).encode("utf-8")
    raw_profile = json.dumps(profile_data, indent=2).encode("utf-8")

    zim_name = f"nosignal_ui_{profile_id}".replace("-", "_")
    zim_title = f"NoSignalMaps UI: {profile_name}"[:MAX_TITLE_LEN]
    desc = (
        profile_data.get("description")
        or f"Offline declarative UI profile archive ({profile_name})"
    )[:MAX_DESC_LEN]

    stats: dict[str, int] = {
        "html_front_articles": 0,
        "viewer_assets": 0,
        "uncompressed_entries": 0,
        "zstd_entries": 0,
    }
    seen_paths: set[str] = set()

    with (
        Creator(target_output)
        .config_compression(Compression.zstd)
        .config_clustersize(2 * 1024 * 1024)
        .config_nbworkers(max(1, int(workers)))
        .config_indexing(True, "eng") as creator
    ):
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", zim_name)
        creator.add_metadata("Title", zim_title)
        creator.add_metadata("Description", desc)
        creator.add_metadata(
            "LongDescription",
            f"Standalone air-gapped NoSignalMaps UI profile archive for {profile_name} "
            "(openmapzim.ui-profile.v1 declarative JSON/CSS).",
        )
        creator.add_metadata("Creator", "NoSignalMaps")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", f"ui-profile;nosignalmaps;openmapzim;offline;{profile_id}")
        creator.add_metadata("Source", "NoSignalMaps UI Profiles")
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        for fpath in all_files:
            rel = fpath.relative_to(viewer_dir).as_posix().lstrip("/")
            if fpath.suffix.lower() == ".pmtiles":
                continue
            if rel in ("map-config.json", "ui-profile.json", "ui-theme.css"):
                continue
            if rel in seen_paths:
                continue
            seen_paths.add(rel)

            is_html = fpath.suffix.lower() in (".html", ".htm")
            mimetype = _guess_mimetype(fpath)
            title = _extract_html_title(fpath, fpath.stem) if is_html else ""
            compress_flag = 1 if should_compress_entry(fpath, fpath.stat().st_size) else 0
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
                    hints={
                        Hint.FRONT_ARTICLE: 1 if is_html else 0,
                        Hint.COMPRESS: compress_flag,
                    },
                )
            )

        creator.add_item(
            _TerraZimItem(
                "map-config.json",
                "application/json",
                "",
                raw_bytes=raw_cfg,
                hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
            )
        )
        creator.add_item(
            _TerraZimItem(
                "ui-profile.json",
                "application/json",
                "",
                raw_bytes=raw_profile,
                hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
            )
        )
        stats["zstd_entries"] += 2
        stats["viewer_assets"] += 2

        if theme_css_bytes is not None:
            creator.add_item(
                _TerraZimItem(
                    "ui-theme.css",
                    "text/css",
                    "",
                    raw_bytes=theme_css_bytes,
                    hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
                )
            )
            stats["zstd_entries"] += 1
            stats["viewer_assets"] += 1

    final_bytes = target_output.stat().st_size
    if final_bytes >= max_bytes:
        target_output.unlink(missing_ok=True)
        raise ValueError(
            f"UI ZIM archive size {final_bytes} bytes must be strictly < {max_bytes} bytes"
        )

    return {
        "zim_path": str(target_output),
        "size_bytes": final_bytes,
        "viewer_bytes": total_viewer_bytes,
        "profile_id": profile_id,
        "schema": UI_PROFILE_SCHEMA,
        "has_theme_css": theme_css_bytes is not None,
        "counts": stats,
        "map_config": viewer_cfg,
    }


def pack_ham_ui_zim(
    viewer_dir: Path,
    profile_path: Path,
    output_path: Path | None = None,
    *,
    theme_css_path: Path | None = None,
    workers: int = 4,
    max_bytes: int = MAX_HAM_UI_ZIM_BYTES,
) -> dict[str, Any]:
    """Pack standalone HAM-UI (`viewer/dist-ham/` + `ham_field.json`) into `< 2,000,000` B `.zim`."""
    resolved_out = (
        Path(output_path) if output_path is not None else Path.cwd() / "nosignal_ui_ham.zim"
    )
    return pack_ui_zim(
        viewer_dir=viewer_dir,
        profile_path=profile_path,
        output_path=resolved_out,
        theme_css_path=theme_css_path,
        workers=workers,
        max_bytes=min(int(max_bytes), MAX_HAM_UI_ZIM_BYTES),
    )


def pack_topo_ui_zim(
    viewer_dir: Path,
    profile_path: Path,
    output_path: Path | None = None,
    *,
    theme_css_path: Path | None = None,
    workers: int = 4,
    max_bytes: int = MAX_TOPO_UI_ZIM_BYTES,
) -> dict[str, Any]:
    """Pack standalone Topo 2D UI (`viewer/dist-topo/` + `topo_2d.json`) into `< 2,000,000` B `.zim`."""
    resolved_out = (
        Path(output_path) if output_path is not None else Path.cwd() / "nosignal_ui_topo.zim"
    )
    return pack_ui_zim(
        viewer_dir=viewer_dir,
        profile_path=profile_path,
        output_path=resolved_out,
        theme_css_path=theme_css_path,
        workers=workers,
        max_bytes=min(int(max_bytes), MAX_TOPO_UI_ZIM_BYTES),
    )


def pack_drive_ui_zim(
    viewer_dir: Path,
    profile_path: Path,
    output_path: Path | None = None,
    *,
    theme_css_path: Path | None = None,
    workers: int = 4,
    max_bytes: int = MAX_DRIVE_UI_ZIM_BYTES,
) -> dict[str, Any]:
    """Pack standalone Drive Turn-by-Turn UI (`viewer/dist-drive/` + `drive_nav.json`) into `< 2,000,000` B `.zim`."""
    resolved_out = (
        Path(output_path) if output_path is not None else Path.cwd() / "nosignal_ui_drive.zim"
    )
    return pack_ui_zim(
        viewer_dir=viewer_dir,
        profile_path=profile_path,
        output_path=resolved_out,
        theme_css_path=theme_css_path,
        workers=workers,
        max_bytes=min(int(max_bytes), MAX_DRIVE_UI_ZIM_BYTES),
    )
