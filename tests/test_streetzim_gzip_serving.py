"""Unit tests verifying `Content-Encoding: gzip` on gzipped `.pbf`/`.mvt` vector tiles in `terrazim.mission.server`."""

from __future__ import annotations

import gzip
import http.client
import threading
from pathlib import Path
from typing import Any

from libzim.writer import Compression, Creator, Hint, Item, StringProvider

from terrazim.mission.server import MissionServerConfig, create_mission_server


class _BytesItem(Item):
    def __init__(self, path: str, data: bytes, mimetype: str, *, front: bool = False) -> None:
        super().__init__()
        self._path = path
        self._data = data
        self._mimetype = mimetype
        self._front = front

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
            Hint.COMPRESS: 0,
        }


def test_mission_server_sets_gzip_content_encoding_only_for_gzipped_vector_tiles(tmp_path: Path) -> None:
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    zim_path = downloads_dir / "nosignal_streets_us_ut_test.zim"

    gzip_pbf = gzip.compress(b"MVT-ZION-GZIPPED-VECTOR-TILE")
    raw_pbf = b"\x1a\x0aMVT-ZION-UNCOMPRESSED-VECTOR-TILE"
    non_vector_gzip = gzip.compress(b"NOT-A-VECTOR-TILE")

    with (
        Creator(zim_path)
        .config_compression(Compression.none)
        .config_clustersize(1024 * 1024)
        .config_indexing(False, "eng") as creator
    ):
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "nosignal_streets_us_ut_test")
        creator.add_metadata("Title", "Utah Streets Test")
        creator.add_item(_BytesItem("index.html", b"<html>Streets</html>", "text/html", front=True))
        creator.add_item(_BytesItem("tiles/12/762/1590.pbf", gzip_pbf, "application/x-protobuf"))
        creator.add_item(_BytesItem("tiles/12/762/1591.pbf", raw_pbf, "application/x-protobuf"))
        creator.add_item(_BytesItem("tiles/13/1525/3180.mvt", gzip_pbf, "application/x-protobuf"))
        creator.add_item(_BytesItem("data/blob.bin", non_vector_gzip, "application/octet-stream"))

    cfg = MissionServerConfig(
        downloads_dir=downloads_dir,
        cache_dir=tmp_path / "cache",
    )
    server = create_mission_server(host="127.0.0.1", port=0, config=cfg)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

        # 1. Gzipped .pbf (direct + tiles/streets/ alias) and .mvt -> Content-Encoding: gzip
        for req_path in (
            "/content/nosignal_streets_us_ut_test/tiles/12/762/1590.pbf",
            "/content/nosignal_streets_us_ut_test/tiles/streets/12/762/1590.pbf",
            "/content/nosignal_streets_us_ut_test/tiles/13/1525/3180.mvt",
        ):
            conn.request("GET", req_path)
            resp = conn.getresponse()
            body = resp.read()
            assert resp.status == 200, f"expected 200 for {req_path}"
            assert resp.getheader("Content-Encoding") == "gzip", f"missing gzip header on {req_path}"
            assert resp.getheader("Content-Type") == "application/x-protobuf"
            assert body == gzip_pbf

        # 2. Uncompressed .pbf -> NO Content-Encoding header
        conn.request("GET", "/content/nosignal_streets_us_ut_test/tiles/12/762/1591.pbf")
        resp_raw = conn.getresponse()
        body_raw = resp_raw.read()
        assert resp_raw.status == 200
        assert resp_raw.getheader("Content-Encoding") is None
        assert body_raw == raw_pbf

        # 3. Non-vector gzipped binary -> NO Content-Encoding header
        conn.request("GET", "/content/nosignal_streets_us_ut_test/data/blob.bin")
        resp_bin = conn.getresponse()
        body_bin = resp_bin.read()
        assert resp_bin.status == 200
        assert resp_bin.getheader("Content-Encoding") is None
        assert body_bin == non_vector_gzip

        conn.close()
    finally:
        server.shutdown()
        server.server_close()
