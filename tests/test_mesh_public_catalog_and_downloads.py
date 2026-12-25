"""Verify zero-auth read-only catalog & streaming downloads while admin routes stay locked."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import urllib.error
import urllib.request

from terrazim.mesh.node import create_mesh_server


def test_public_catalog_and_range_downloads_with_auth_enabled(tmp_path: Path) -> None:
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    zim_bytes = b"ZIM_TEST_PAYLOAD_0123456789ABCDEF" * 16
    zim_path = dl_dir / "nosignal_terrain_demo.zim"
    zim_path.write_bytes(zim_bytes)
    idx_path = dl_dir / "nosignal_terrain_demo.zim.idx"
    idx_path.write_text(
        json.dumps(
            {
                "title": "Demo Terrain",
                "region": "us-ut-demo",
                "bounds": [-113.1, 37.1, -112.9, 37.3],
                "tile_count": 120,
                "size_bytes": len(zim_bytes),
                "tiers": {"terrain-base": {}},
                "sha256": "cd" * 32,
            }
        ),
        encoding="utf-8",
    )
    # Must NEVER be listed or served publicly
    (dl_dir / "personal_tracks_private.zim").write_bytes(b"SECRET_TRACK")

    server = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=dl_dir,
        state_dir=state_dir,
        auth_enabled=True,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. /api/catalog.json works with ZERO auth and omits personal_tracks*
        with urllib.request.urlopen(f"{base}/api/catalog.json", timeout=3) as resp:
            assert resp.status == 200
            cat = json.loads(resp.read().decode("utf-8"))
        assert cat["schema"] == "nosignal.catalog.v1"
        names = [p["filename"] for p in cat["packs"]]
        assert names == ["nosignal_terrain_demo.zim"]
        assert cat["packs"][0]["bounds"] == [-113.1, 37.1, -112.9, 37.3]
        assert cat["packs"][0]["tiers"] == ["terrain-base"]

        # 2. /downloads/ HTML listing works with ZERO auth and omits personal_tracks*
        with urllib.request.urlopen(f"{base}/downloads/", timeout=3) as resp:
            assert resp.status == 200
            html_body = resp.read().decode("utf-8")
        assert "nosignal_terrain_demo.zim" in html_body
        assert "nosignal_terrain_demo.zim.idx" in html_body
        assert "personal_tracks_private.zim" not in html_body

        # 3. GET full file works with ZERO auth
        with urllib.request.urlopen(f"{base}/downloads/nosignal_terrain_demo.zim", timeout=3) as resp:
            assert resp.status == 200
            assert resp.headers.get("Accept-Ranges") == "bytes"
            assert resp.read() == zim_bytes

        # 4. HEAD works with ZERO auth
        head_req = urllib.request.Request(f"{base}/downloads/nosignal_terrain_demo.zim", method="HEAD")
        with urllib.request.urlopen(head_req, timeout=3) as resp:
            assert resp.status == 200
            assert int(resp.headers.get("Content-Length", "0")) == len(zim_bytes)
            assert resp.read() == b""

        # 5. Range 206 streaming works with ZERO auth
        rng_req = urllib.request.Request(
            f"{base}/downloads/nosignal_terrain_demo.zim",
            headers={"Range": "bytes=4-15"},
        )
        with urllib.request.urlopen(rng_req, timeout=3) as resp:
            assert resp.status == 206
            assert resp.headers.get("Content-Range") == f"bytes 4-15/{len(zim_bytes)}"
            assert resp.read() == zim_bytes[4:16]

        # 6. personal_tracks* and traversal paths are blocked
        for blocked_path in (
            "/downloads/personal_tracks_private.zim",
            "/downloads/../state/admin_auth.json",
            "/downloads/not_a_zim.txt",
        ):
            try:
                urllib.request.urlopen(f"{base}{blocked_path}", timeout=3)
                raise AssertionError(f"Expected HTTP error for {blocked_path}")
            except urllib.error.HTTPError as err:
                assert err.code in (401, 403, 404)

        # 7. Admin routes REMAIN locked behind auth
        try:
            urllib.request.urlopen(f"{base}/api/mesh/config", timeout=3)
            raise AssertionError("Admin route /api/mesh/config must remain 401")
        except urllib.error.HTTPError as err:
            assert err.code == 401
    finally:
        server.shutdown()
        server.server_close()
