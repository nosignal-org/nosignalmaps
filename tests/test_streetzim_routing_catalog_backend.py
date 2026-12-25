"""Backend tests for StreetZIM/Routing/Addresses inventory classification, catalog emission, and storage estimation."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import urllib.request

from libzim.writer import Creator, Hint, Item, StringProvider
import mercantile
import pytest

from terrazim.mesh.inventory import _infer_project
from terrazim.mission.server import (
    MissionServerConfig,
    _build_catalog_payload,
    _clear_catalog_cache,
    create_mission_server,
)
from terrazim.storage.estimator import (
    LAYER_STORE_CATALOG,
    SCALES,
    STREETZIM_BYTES_PER_KM2,
    estimate_layer_store_cart,
    normalize_store_layer_id,
)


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


def _write_test_zim(path: Path, map_config: dict | None = None, *, title: str | None = None) -> None:
    with Creator(str(path)).config_indexing(False, "eng") as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", path.stem)
        creator.add_metadata("Title", title or (map_config or {}).get("title") or path.stem)
        creator.add_item(_MemItem("index.html", "Index", "text/html", b"<html></html>"))
        if map_config is not None:
            creator.add_item(
                _MemItem(
                    "map-config.json",
                    "Map Config",
                    "application/json",
                    json.dumps(map_config).encode("utf-8"),
                )
            )


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("nosignal_routing_us_ut_2026-12.zim", "routing"),
        ("nosignal_routing_us_highways_2026-12.zim", "routing"),
        ("routing_us_ca_2026-12.zim", "routing"),
        ("custom_pack_routing_west.zim", "routing"),
        ("/var/data/NoSignal_Routing_US_CA.zim", "routing"),
        ("nosignal_addresses_us_ut_2026-12.zim", "addresses"),
        ("addresses_us_ca_2026-12.zim", "addresses"),
        ("overture_addresses_us_tx_2026-12.zim", "addresses"),
        ("regional_addresses_west.zim", "addresses"),
        ("/mnt/sd/NoSignal_Addresses_US_NV.zim", "addresses"),
        ("nosignal_streets_us_ut_2026-12.zim", "streetzim"),
        ("regional_streets_us_ca.zim", "streetzim"),
        ("streetzim_us_ca_2026-12.zim", "streetzim"),
        ("osm-us-west.zim", "streetzim"),
    ],
)
def test_infer_project_matches_rust_zim_scan(filename: str, expected: str) -> None:
    assert _infer_project(filename) == expected


def test_catalog_emits_routing_addresses_and_streets_metadata(tmp_path: Path) -> None:
    _clear_catalog_cache()
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    # 1. Per-state StreetZIM vector-only pack + .zim.idx
    streets_zim = downloads / "nosignal_streets_us_ut_2026-12.zim"
    _write_test_zim(
        streets_zim,
        {
            "schema": "openmaptiles",
            "layerKind": "streets",
            "layerType": "streets",
            "project": "streetzim",
            "region": "us_ut",
            "title": "Utah Streets (Vector-Only)",
            "bounds": [-114.05, 37.0, -109.04, 42.0],
            "dataOnly": True,
            "generator": "nosignalmaps-streetzim-state/1.0 (planetiler+openmaptiles)",
        },
    )
    (downloads / f"{streets_zim.name}.idx").write_text(
        json.dumps(
            {
                "schema": "terrazim.zim-idx.v1",
                "region": "us_ut",
                "title": "Utah Streets (Vector-Only)",
                "bounds": [-114.05, 37.0, -109.04, 42.0],
                "layer_kind": "streets",
                "tile_count": 4200,
                "data_only": True,
                "tiers": {"streets": {}},
            }
        ),
        encoding="utf-8",
    )

    # 2. Per-state SZCI v3 Routing pack (camelCase map-config keys)
    routing_ut = downloads / "nosignal_routing_us_ut_2026-12.zim"
    _write_test_zim(
        routing_ut,
        {
            "schema": "nosignalmaps.routing-szci.v3",
            "layerKind": "routing",
            "layerType": "routing",
            "project": "routing",
            "region": "us_ut",
            "title": "OSM Offline Routing — Utah",
            "bounds": [-114.05, 37.0, -109.04, 42.0],
            "dataOnly": True,
            "hasRouting": True,
            "routingModes": ["drive", "walk", "bike"],
            "arterialBackbone": False,
            "generator": "nosignalmaps-routing-szci/1.0",
        },
    )

    # 3. CONUS Highways arterial backbone routing pack (snake_case map-config keys)
    routing_hw = downloads / "nosignal_routing_us_highways_2026-12.zim"
    _write_test_zim(
        routing_hw,
        {
            "schema": "nosignalmaps.routing-szci.v3",
            "layer_kind": "routing",
            "project": "routing",
            "region": "us_highways",
            "title": "US Highways Arterial Backbone",
            "bounds": [-124.8, 24.5, -66.9, 49.4],
            "dataOnly": True,
            "has_routing": True,
            "routing_modes": ["drive"],
            "arterial_backbone": True,
            "generator": "nosignalmaps-routing-szci/1.0",
        },
    )

    # 4. Per-state Overture Maps Addresses pack
    addr_ut = downloads / "nosignal_addresses_us_ut_2026-12.zim"
    _write_test_zim(
        addr_ut,
        {
            "schema": "nosignalmaps.overture-addresses.v1",
            "layerKind": "addresses",
            "project": "addresses",
            "region": "us_ut",
            "title": "Overture Addresses — Utah",
            "bounds": [-114.05, 37.0, -109.04, 42.0],
            "dataOnly": True,
            "generator": "nosignalmaps-overture-addresses/1.0",
        },
    )

    # 5. Streets pack without explicit layerKind in map-config.json still preserves layer_kind="streets"
    streets_nv = downloads / "nosignal_streets_us_nv_2026-12.zim"
    _write_test_zim(
        streets_nv,
        {
            "region": "us_nv",
            "title": "Nevada Streets",
            "bounds": [-120.0, 35.0, -114.04, 42.0],
            "dataOnly": True,
        },
    )

    cfg = MissionServerConfig(
        tiles_dir=tmp_path / "tiles",
        downloads_dir=downloads,
        cache_dir=tmp_path / "cache",
    )
    payload = _build_catalog_payload(cfg)
    by_name = {p["filename"]: p for p in payload["packs"]}

    st_ut = by_name["nosignal_streets_us_ut_2026-12.zim"]
    assert st_ut["project"] == "streetzim"
    assert st_ut["layer_kind"] == "streets"
    assert st_ut["generator"] == "nosignalmaps-streetzim-state/1.0 (planetiler+openmaptiles)"
    assert "has_routing" not in st_ut

    st_nv = by_name["nosignal_streets_us_nv_2026-12.zim"]
    assert st_nv["project"] == "streetzim"
    assert st_nv["layer_kind"] == "streets"

    rt_ut = by_name["nosignal_routing_us_ut_2026-12.zim"]
    assert rt_ut["project"] == "routing"
    assert rt_ut["layer_kind"] == "routing"
    assert rt_ut["has_routing"] is True
    assert rt_ut["routing_modes"] == ["drive", "walk", "bike"]
    assert rt_ut["arterial_backbone"] is False
    assert rt_ut["generator"] == "nosignalmaps-routing-szci/1.0"

    rt_hw = by_name["nosignal_routing_us_highways_2026-12.zim"]
    assert rt_hw["project"] == "routing"
    assert rt_hw["layer_kind"] == "routing"
    assert rt_hw["has_routing"] is True
    assert rt_hw["routing_modes"] == ["drive"]
    assert rt_hw["arterial_backbone"] is True
    assert rt_hw["generator"] == "nosignalmaps-routing-szci/1.0"

    ad_ut = by_name["nosignal_addresses_us_ut_2026-12.zim"]
    assert ad_ut["project"] == "addresses"
    assert ad_ut["layer_kind"] == "addresses"
    assert ad_ut["generator"] == "nosignalmaps-overture-addresses/1.0"
    assert "has_routing" not in ad_ut

    # Also verify over live HTTP GET /api/catalog.json
    server = create_mission_server(host="127.0.0.1", port=0, config=cfg)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/catalog.json", timeout=5) as resp:
            assert resp.status == 200
            http_cat = json.loads(resp.read().decode("utf-8"))
        http_by_name = {p["filename"]: p for p in http_cat["packs"]}
        assert http_by_name["nosignal_routing_us_ut_2026-12.zim"]["routing_modes"] == ["drive", "walk", "bike"]
        assert http_by_name["nosignal_routing_us_highways_2026-12.zim"]["arterial_backbone"] is True
        assert http_by_name["nosignal_addresses_us_ut_2026-12.zim"]["layer_kind"] == "addresses"
        assert http_by_name["nosignal_streets_us_ut_2026-12.zim"]["layer_kind"] == "streets"
    finally:
        server.shutdown()
        server.server_close()


def test_storage_estimator_aliases_catalog_and_recalibration() -> None:
    assert normalize_store_layer_id("streets") == "streetzim"
    assert normalize_store_layer_id("routing-szci") == "routing"
    assert normalize_store_layer_id("szci-routing") == "routing"
    assert normalize_store_layer_id("addresses-overture") == "addresses"
    assert normalize_store_layer_id("address") == "addresses"

    sz_spec = LAYER_STORE_CATALOG["streetzim"]
    assert sz_spec["archive_prefixes"] == ("nosignal_streets_", "streetzim_", "osm-")
    assert sz_spec["idx_tiers"] == ("streets", "streetzim", "vector")
    assert SCALES["continent"]["streetzim_bytes"] == 10_770_000_000
    assert STREETZIM_BYTES_PER_KM2 < 3_000.0
    assert sz_spec["full_region_bytes"] < 1_000_000_000

    rt_spec = LAYER_STORE_CATALOG["routing"]
    assert rt_spec["archive_prefixes"] == ("nosignal_routing_", "routing_")
    assert rt_spec["idx_tiers"] == ()
    assert 100_000_000 <= rt_spec["full_region_bytes"] <= 300_000_000

    addr_spec = LAYER_STORE_CATALOG["addresses"]
    assert addr_spec["archive_prefixes"] == ("nosignal_addresses_", "addresses_", "overture_addresses_")
    assert addr_spec["idx_tiers"] == ()
    assert 25_000_000 <= addr_spec["full_region_bytes"] <= 60_000_000


def test_estimate_layer_store_cart_matches_streets_routing_and_addresses_archives(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    # Exact `.zim.idx` tile matching for `nosignal_streets_us_ut_2026-12.zim.idx` (tier `"streets"`)
    t12_in = mercantile.tile(-111.89, 40.76, 12)
    t14_in = mercantile.tile(-111.89, 40.76, 14)
    t12_out = mercantile.tile(-118.25, 34.05, 12)
    idx_payload = {
        "schema": "terrazim.idx.v1",
        "region": "us_ut",
        "bounds": [-114.05, 37.0, -109.04, 42.0],
        "layer_kind": "streets",
        "tiers": {
            "streets": {
                f"12/{t12_in.x}/{t12_in.y}": [1024, 18500],
                f"14/{t14_in.x}/{t14_in.y}": [19524, 24000],
                f"12/{t12_out.x}/{t12_out.y}": [43524, 77777],
            }
        },
    }
    (downloads / "nosignal_streets_us_ut_2026-12.zim.idx").write_text(
        json.dumps(idx_payload),
        encoding="utf-8",
    )

    # Polygon around Salt Lake City using aliases ("streets", "routing-szci", "addresses-overture")
    poly_est = estimate_layer_store_cart(
        {
            "area_mode": "polygon",
            "polygon": [
                [-112.10, 40.60],
                [-111.70, 40.60],
                [-111.70, 40.90],
                [-112.10, 40.90],
                [-112.10, 40.60],
            ],
            "layers": [
                {"id": "streets"},
                {"id": "routing-szci"},
                {"id": "addresses-overture"},
            ],
        },
        search_dirs=[downloads],
    )
    by_id = {item["id"]: item for item in poly_est["layer_breakdown"]}
    assert by_id["streetzim"]["source"] == "zim_idx_exact"
    assert by_id["streetzim"]["exact_bytes"] == (18500 + 24000 + 32768)
    assert by_id["routing"]["source"] == "analytical_calibrated"
    assert by_id["routing"]["estimated_bytes"] > 4_000_000
    assert by_id["addresses"]["source"] == "analytical_calibrated"
    assert by_id["addresses"]["estimated_bytes"] > 1_500_000

    # Full-region mode picks up on-disk archive sizes matching prefixes + region_id
    def _write_sparse(path: Path, size_bytes: int) -> None:
        with path.open("wb") as fh:
            fh.truncate(size_bytes)

    _write_sparse(downloads / "nosignal_streets_us_ca_2026-12.zim", 750_000_000)
    _write_sparse(downloads / "nosignal_routing_us_ca_2026-12.zim", 220_000_000)
    _write_sparse(downloads / "nosignal_addresses_us_ca_2026-12.zim", 58_000_000)

    full_est = estimate_layer_store_cart(
        {
            "area_mode": "full_region",
            "region_id": "us-ca",
            "layers": [
                {"id": "streets"},
                {"id": "szci-routing"},
                {"id": "address"},
            ],
        },
        search_dirs=[downloads],
    )
    full_by_id = {item["id"]: item for item in full_est["layer_breakdown"]}
    assert full_by_id["streetzim"]["estimated_bytes"] == 750_000_000
    assert full_by_id["routing"]["estimated_bytes"] == 220_000_000
    assert full_by_id["addresses"]["estimated_bytes"] == 58_000_000
