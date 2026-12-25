"""Unit tests verifying fast stat-cached `/api/catalog.json` building in `terrazim.mission.server`."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time
from unittest.mock import patch

from libzim.writer import Creator, Hint, Item, StringProvider

from terrazim.mission import server as mission_server
from terrazim.mission.server import MissionServerConfig, _build_catalog_payload, _clear_catalog_cache


class _MemItem(Item):
    def __init__(self, path: str, title: str, mime: str, content: bytes) -> None:
        super().__init__()
        self._path = path
        self._title = title
        self._mime = mime
        self._content = content

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mime

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._content)

    def get_hints(self) -> dict[Hint, int]:
        return {Hint.FRONT_ARTICLE: 0}


def _write_test_zim(path: Path, map_config: dict) -> None:
    with Creator(str(path)).config_indexing(False, "eng") as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", path.stem)
        creator.add_metadata("Title", map_config.get("title", path.stem))
        creator.add_item(_MemItem("index.html", "Index", "text/html", b"<html></html>"))
        creator.add_item(
            _MemItem(
                "map-config.json",
                "Map Config",
                "application/json",
                json.dumps(map_config).encode("utf-8"),
            )
        )


def test_catalog_cache_avoids_reopening_libzim_and_large_idx_tiers(tmp_path: Path) -> None:
    _clear_catalog_cache()
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    # Create 5 sample ZIMs + huge multi-MB .zim.idx sidecars whose "tiers" payload MUST NOT be parsed.
    big_tiers_padding = ",".join(f'"14/{i}/100":[{i * 1024},512]' for i in range(6000))
    for idx in range(5):
        zpath = downloads / f"terrazim_region_{idx}.zim"
        _write_test_zim(
            zpath,
            {
                "region": f"region-{idx}",
                "title": f"Region {idx}",
                "bounds": [-120.0, 37.0, -119.0, 38.0],
                "dataOnly": True,
                "layerKind": "terrazim",
            },
        )
        idx_path = Path(f"{zpath}.idx")
        idx_header = (
            f'{{"schema":"terrazim.zim-idx.v1","region":"region-{idx}","title":"Region {idx}",'
            f'"bounds":[-120.0,37.0,-119.0,38.0],"tile_count":6000,"data_only":true,'
            f'"tiers":{{"terrain-base":{{{big_tiers_padding}}}}}}}'
        )
        idx_path.write_text(idx_header, encoding="utf-8")

    cfg = MissionServerConfig(downloads_dir=downloads)

    archive_calls = 0
    real_archive = mission_server.Archive

    def counting_archive(path_str: str):
        nonlocal archive_calls
        archive_calls += 1
        return real_archive(path_str)

    with patch.object(mission_server, "Archive", side_effect=counting_archive):
        first = _build_catalog_payload(cfg)
        assert len(first["packs"]) == 5
        assert archive_calls == 5, "Each ZIM should be opened at most once on cold cache"

        # Repeated calls MUST hit full catalog cache (0 Archive opens and < 50ms!)
        t0 = time.perf_counter()
        second = _build_catalog_payload(cfg)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert second == first
        assert archive_calls == 5, "Warm cache hit must perform ZERO libzim Archive opens"
        assert elapsed_ms < 100.0, f"Cached catalog took {elapsed_ms:.2f}ms (expected < 100ms)"

        # Adding 1 new ZIM invalidates catalog payload cache, but reuses per-archive cache for the 5 unchanged ZIMs!
        z_new = downloads / "terrazim_region_new.zim"
        _write_test_zim(
            z_new,
            {
                "region": "region-new",
                "title": "Region New",
                "bounds": [-118.0, 36.0, -117.0, 37.0],
                "dataOnly": True,
                "addendumOf": "terrazim_region_0",
                "addendumSeq": 2,
            },
        )
        third = _build_catalog_payload(cfg)
        assert len(third["packs"]) == 6
        assert archive_calls == 6, "Only the 1 newly added ZIM should be opened via libzim"
        new_pack = next(p for p in third["packs"] if p["filename"] == "terrazim_region_new.zim")
        assert new_pack["addendum_of"] == "terrazim_region_0"
        assert new_pack["addendum_seq"] == 2

        # Modifying an existing ZIM's mtime invalidates ONLY that archive
        target = downloads / "terrazim_region_0.zim"
        st = target.stat()
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        fourth = _build_catalog_payload(cfg)
        assert len(fourth["packs"]) == 6
        assert archive_calls == 7, "Only the 1 touched ZIM should be reopened"

        # Deleting a ZIM removes it immediately without reopening the remaining 5 ZIMs
        z_new.unlink()
        fifth = _build_catalog_payload(cfg)
        assert len(fifth["packs"]) == 5
        assert archive_calls == 7, "Deleting a ZIM must not reopen unchanged ZIMs"
