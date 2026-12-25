"""Acceptance tests for the standalone `< 2.0 MB` Topo 2D UI archive (`nosignal_ui_topo.zim`)."""

from __future__ import annotations

import json
from pathlib import Path
import re

from libzim.reader import Archive

from terrazim.zim.ui_pack import MAX_TOPO_UI_ZIM_BYTES, pack_topo_ui_zim, validate_ui_profile_dict

REPO_ROOT = Path(__file__).resolve().parents[1]
TOPO_DIST = REPO_ROOT / "viewer" / "dist-topo"
TOPO_PROFILE = REPO_ROOT / "viewer" / "src" / "ui_profiles" / "topo_2d.json"


def test_topo_profile_valid() -> None:
    raw = json.loads(TOPO_PROFILE.read_text(encoding="utf-8"))
    errors = validate_ui_profile_dict(raw)
    assert errors == []
    assert raw["id"] == "topo"
    assert raw["defaults"]["landMode"] == "topo_paper"


def test_pack_topo_ui_zim_budget_fonts_and_airgap(tmp_path: Path) -> None:
    assert TOPO_DIST.is_dir(), "Run `npm run build:topo` inside viewer/ first"
    out_zim = tmp_path / "nosignal_ui_topo.zim"
    res = pack_topo_ui_zim(viewer_dir=TOPO_DIST, profile_path=TOPO_PROFILE, output_path=out_zim)

    assert res["size_bytes"] < MAX_TOPO_UI_ZIM_BYTES
    assert res["profile_id"] == "topo"

    arch = Archive(str(out_zim))
    assert arch.check() is True
    assert arch.has_entry_by_path("index.html")
    assert arch.has_entry_by_path("map-config.json")
    assert arch.has_entry_by_path("ui-profile.json")
    assert arch.has_entry_by_path("fonts/Noto Sans Regular/0-255.pbf")
    assert arch.has_entry_by_path("fonts/Noto Sans Bold/0-255.pbf")

    html = bytes(arch.get_entry_by_path("index.html").get_item().content).decode("utf-8")
    assert not re.search(r"https?://", html, re.IGNORECASE)

    cfg = json.loads(bytes(arch.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["schema"] == "openmapzim.viewer-config.v1"
    assert cfg["uiProfileId"] == "topo"
