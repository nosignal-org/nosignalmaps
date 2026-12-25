"""TDD tests for StreetZIM `.zim.idx` spatial indexing, compressed-cluster detection, and HTTP 206 range slicing."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

from click.testing import CliRunner
from libzim.writer import Compression, Creator, Hint, Item, StringProvider

from terrazim.cli import main as cli_main
from terrazim.zim.zim_index import build_zim_spatial_index, read_tile_by_zim_index


class _BytesItem(Item):
    def __init__(
        self,
        path: str,
        data: bytes,
        mimetype: str,
        *,
        front: bool = False,
        compress: bool = False,
    ) -> None:
        super().__init__()
        self._path = path
        self._data = data
        self._mimetype = mimetype
        self._front = front
        self._compress = compress

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._path if self._front else ""

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> Any:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {
            Hint.FRONT_ARTICLE: 1 if self._front else 0,
            Hint.COMPRESS: 1 if self._compress else 0,
        }


def _make_streetzim_archive(
    path: Path,
    *,
    compression: Compression = Compression.none,
    include_bounds: bool = False,
    tile_entries: list[tuple[str, bytes]] | None = None,
) -> dict[str, bytes]:
    """Create a synthetic OpenZIM 6.3 StreetZIM archive containing gzipped MVT `.pbf`/`.mvt` tiles."""
    if tile_entries is None:
        tile_entries = [
            ("tiles/8/47/99.pbf", gzip.compress(b"MVT-ZION-Z8-WATER-TRANSPORTATION")),
            ("tiles/12/762/1590.pbf", gzip.compress(b"MVT-ZION-Z12-ROADS-BUILDINGS-PLACE")),
            ("tiles/streets/14/3050/6360.pbf", gzip.compress(b"MVT-ZION-Z14-STREETS-PREFIX")),
            ("tiles/13/1525/3180.mvt", gzip.compress(b"MVT-ZION-Z13-MVT-EXT")),
        ]
    map_cfg: dict[str, Any] = {
        "region": "us-ut",
        "title": "Utah OSM Streets",
        "project": "streetzim",
        "tileLanguages": ["en", "local"],
        "dataOnly": True,
    }
    if include_bounds:
        map_cfg["bounds"] = [-114.05, 37.0, -109.04, 42.0]

    compress_hint = compression != Compression.none
    with (
        Creator(path)
        .config_compression(compression)
        .config_clustersize(1024 * 1024)
        .config_indexing(False, "eng") as creator
    ):
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "streetzim_us_ut")
        creator.add_metadata("Title", "Utah OSM Streets")
        creator.add_metadata("Description", "Synthetic StreetZIM vector tile archive")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", "2026-12-25")
        creator.add_item(
            _BytesItem("index.html", b"<html><title>Streets</title></html>", "text/html", front=True)
        )
        creator.add_item(
            _BytesItem("map-config.json", json.dumps(map_cfg).encode("utf-8"), "application/json")
        )
        for tile_path, payload in tile_entries:
            creator.add_item(
                _BytesItem(
                    tile_path,
                    payload,
                    "application/x-protobuf",
                    compress=compress_hint,
                )
            )
        # Include a TileAliaser redirect to verify redirect target offset resolution
        creator.add_redirection(
            "tiles/12/762/1591.pbf",
            "",
            "tiles/12/762/1590.pbf",
            {Hint.FRONT_ARTICLE: 0},
        )
    return dict(tile_entries)


def test_streetzim_zim_index_uncompressed_emits_streets_tier_bounds_and_exact_gzip_ranges(
    tmp_path: Path,
) -> None:
    zim_path = tmp_path / "osm-united-states-utah-2026-12-25.zim"
    tiles = _make_streetzim_archive(zim_path, compression=Compression.none, include_bounds=False)

    idx_path = tmp_path / f"{zim_path.name}.idx"
    payload = build_zim_spatial_index(zim_path, idx_path)

    assert idx_path.is_file()
    on_disk = json.loads(idx_path.read_text(encoding="utf-8"))
    assert on_disk["schema"] == "terrazim.zim-idx.v1"
    assert on_disk["layer_kind"] == "streets"
    assert on_disk["tile_count"] == 5
    assert on_disk["compressed_tile_count"] == 0
    assert on_disk["range_sliceable"] is True
    assert "range_slicing_warning" not in on_disk

    # Bounds should be computed from the highest-zoom tile envelope when map-config omits bounds
    bounds = on_disk["bounds"]
    assert isinstance(bounds, list) and len(bounds) == 4
    assert -114.0 < bounds[0] < bounds[2] < -112.0
    assert 37.0 < bounds[1] < bounds[3] < 38.0

    streets_tier = on_disk["tiers"]["streets"]
    assert set(streets_tier.keys()) == {
        "8/47/99",
        "12/762/1590",
        "12/762/1591",
        "13/1525/3180",
        "14/3050/6360",
    }

    # Verify byte offsets point directly at raw gzipped .pbf bytes inside the .zim (HTTP 206 ready)
    raw_z12 = read_tile_by_zim_index(zim_path, payload, "streets", 12, 762, 1590)
    assert raw_z12 == tiles["tiles/12/762/1590.pbf"]
    assert raw_z12 is not None and raw_z12[:2] == b"\x1f\x8b"
    assert gzip.decompress(raw_z12) == b"MVT-ZION-Z12-ROADS-BUILDINGS-PLACE"

    # Redirect entry resolves to identical gzipped blob bytes
    assert read_tile_by_zim_index(zim_path, payload, "streets", 12, 762, 1591) == raw_z12
    assert (
        read_tile_by_zim_index(zim_path, payload, "streetzim", 14, 3050, 6360)
        == tiles["tiles/streets/14/3050/6360.pbf"]
    )
    assert (
        read_tile_by_zim_index(zim_path, payload, "streets", 13, 1525, 3180)
        == tiles["tiles/13/1525/3180.mvt"]
    )

    # Simulate HTTP 206 byte-range slice copy into an NSMSLIC1 local slice archive
    off, length = streets_tier["12/762/1590"]
    with zim_path.open("rb") as fh:
        fh.seek(off)
        sliced_bytes = fh.read(length)
    assert sliced_bytes == tiles["tiles/12/762/1590.pbf"]


def test_streetzim_zim_index_detects_compressed_clusters_and_warns_cli(tmp_path: Path) -> None:
    zim_path = tmp_path / "streetzim_us_ut_compressed.zim"
    _make_streetzim_archive(zim_path, compression=Compression.zstd, include_bounds=True)

    runner = CliRunner()
    res = runner.invoke(cli_main, ["build-zim-index", str(zim_path)])
    assert res.exit_code == 0, res.output

    # Click's default CliRunner mixes stdout/stderr unless separated; verify warning + JSON payload
    assert "compressed cluster" in res.output
    json_start = res.output.find("{")
    assert json_start >= 0
    cli_json = json.loads(res.output[json_start:])
    assert cli_json["layer_kind"] == "streets"
    assert cli_json["tile_count"] == 0
    assert cli_json["compressed_tile_count"] == 5
    assert cli_json["range_sliceable"] is False
    assert "Compression.none" in cli_json["warning"]

    on_disk = json.loads(Path(f"{zim_path}.idx").read_text(encoding="utf-8"))
    assert on_disk["layer_kind"] == "streets"
    assert on_disk["bounds"] == [-114.05, 37.0, -109.04, 42.0]
    assert on_disk["compressed_tile_count"] == 5
    assert on_disk["range_sliceable"] is False
    assert "Zstd" in on_disk["range_slicing_warning"]


def test_marine_enc_pbf_tiles_stay_in_marine_enc_tier(tmp_path: Path) -> None:
    zim_path = tmp_path / "nosignal_marine_enc_fl_keys.zim"
    enc_pbf = gzip.compress(b"MARINE-ENC-VECTOR-TILE")
    with (
        Creator(zim_path)
        .config_compression(Compression.none)
        .config_clustersize(1024 * 1024)
        .config_indexing(False, "eng") as creator
    ):
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "nosignal_marine_enc_fl_keys")
        creator.add_metadata("Title", "FL Keys ENC")
        creator.add_item(_BytesItem("index.html", b"<html>ENC</html>", "text/html", front=True))
        creator.add_item(
            _BytesItem(
                "map-config.json",
                json.dumps({"project": "marinezim", "bounds": [-82.5, 24.4, -80.5, 25.5]}).encode("utf-8"),
                "application/json",
            )
        )
        creator.add_item(_BytesItem("tiles/12/1120/1756.pbf", enc_pbf, "application/x-protobuf"))

    idx_data = build_zim_spatial_index(zim_path)
    assert "marine-enc" in idx_data["tiers"]
    assert "streets" not in idx_data["tiers"]
    assert read_tile_by_zim_index(zim_path, idx_data, "marine-enc", 12, 1120, 1756) == enc_pbf
