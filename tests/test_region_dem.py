"""Unit tests for region registry, Copernicus URL math, TNM pagination/dedup, and POIs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from terrazim.cli import main
from terrazim.fetch.region_dem import (
    build_region_pois_geojson,
    deduplicate_tnm_items,
    discover_copernicus_30m_urls,
    discover_region_sources,
    discover_usgs_tnm_products,
)
from terrazim.regions import REGIONS, get_region, list_regions


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeTnmSession:
    def __init__(self, pages: dict[tuple[str, int], dict[str, Any]]) -> None:
        self.pages = pages
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, params: dict[str, Any], timeout: int = 30) -> _FakeResponse:
        self.calls.append({"url": url, "params": dict(params), "timeout": timeout})
        dataset = params["datasets"]
        offset = int(params["offset"])
        return _FakeResponse(self.pages.get((dataset, offset), {"total": 0, "items": []}))


def test_builtin_regions_and_pisgah_spec() -> None:
    expected_slugs = {
        "us-ca-yosemite",
        "us-nc-pisgah",
        "us-co-front-range",
        "us-ut-moab",
        "us-wy-tetons",
        "us-ut-zion",
        "us-ut-bryce",
    }
    assert expected_slugs.issubset(set(REGIONS.keys()))
    assert {r.slug for r in list_regions()} >= expected_slugs
    assert {"us-conus-nw", "us-conus-sw", "us-conus-central", "us-conus-ne", "us-conus-se"}.issubset(set(REGIONS.keys()))

    pisgah = get_region("us-nc-pisgah")
    assert pisgah.title == "Pisgah National Forest & Looking Glass Rock, NC"
    assert pisgah.bbox == (-82.90, 35.22, -82.68, 35.38)
    assert pisgah.center == (-82.785, 35.300)
    assert pisgah.default_zoom == pytest.approx(13.2)
    assert pisgah.chunk_deg == pytest.approx(0.12)
    assert pisgah.default_mission_bbox == (-82.82, 35.28, -82.75, 35.33)
    assert len(pisgah.pois) == 8
    assert {p.name for p in pisgah.pois} >= {
        "Looking Glass Rock",
        "Shining Rock",
        "Black Balsam Knob",
        "Cradle of Forestry",
        "Sliding Rock",
        "Moore Cove Falls",
        "Davidson River Campground",
        "Brevard Ridge GMRS Repeater",
    }
    presets = [lp.to_dict() for lp in pisgah.los_presets]
    assert presets == [
        {
            "id": "looking_glass_black_balsam",
            "label": "Looking Glass Rock -> Black Balsam Knob",
            "a": [-82.7931, 35.2977],
            "b": [-82.8746, 35.3278],
        },
        {
            "id": "cradle_davidson",
            "label": "Cradle of Forestry -> Davidson River",
            "a": [-82.7798, 35.3497],
            "b": [-82.7248, 35.2764],
        },
    ]

    with pytest.raises(KeyError):
        get_region("nonexistent-region")


def test_copernicus_30m_urls_sw_corner_hemisphere_edges() -> None:
    # Pisgah NC: lat [35.22, 35.38], lon [-82.90, -82.68] -> SW corner N35 W083
    pisgah_urls = discover_copernicus_30m_urls((-82.90, 35.22, -82.68, 35.38))
    assert pisgah_urls == [
        "https://copernicus-dem-30m.s3.amazonaws.com/"
        "Copernicus_DSM_COG_10_N35_00_W083_00_DEM/"
        "Copernicus_DSM_COG_10_N35_00_W083_00_DEM.tif"
    ]

    # Yosemite CA: (-119.65, 37.70, -119.50, 37.78) -> N37 W120
    yos_urls = discover_copernicus_30m_urls((-119.65, 37.70, -119.50, 37.78))
    assert len(yos_urls) == 1
    assert "N37_00_W120_00_DEM" in yos_urls[0]

    # Exact integer cell boundaries should not spill into adjacent cells
    exact_urls = discover_copernicus_30m_urls((-83.0, 35.0, -82.0, 36.0))
    assert len(exact_urls) == 1
    assert "N35_00_W083_00_DEM" in exact_urls[0]

    # Crossing equator + prime meridian (S/N and W/E)
    cross_urls = discover_copernicus_30m_urls((-0.5, -1.5, 0.5, 0.5))
    stems = [u.split("/")[-2] for u in cross_urls]
    assert stems == [
        "Copernicus_DSM_COG_10_S02_00_W001_00_DEM",
        "Copernicus_DSM_COG_10_S02_00_E000_00_DEM",
        "Copernicus_DSM_COG_10_S01_00_W001_00_DEM",
        "Copernicus_DSM_COG_10_S01_00_E000_00_DEM",
        "Copernicus_DSM_COG_10_N00_00_W001_00_DEM",
        "Copernicus_DSM_COG_10_N00_00_E000_00_DEM",
    ]

    # Pure SE quadrant
    se_urls = discover_copernicus_30m_urls((10.2, -33.8, 11.1, -32.9))
    se_stems = [u.split("/")[-2] for u in se_urls]
    assert se_stems == [
        "Copernicus_DSM_COG_10_S34_00_E010_00_DEM",
        "Copernicus_DSM_COG_10_S34_00_E011_00_DEM",
        "Copernicus_DSM_COG_10_S33_00_E010_00_DEM",
        "Copernicus_DSM_COG_10_S33_00_E011_00_DEM",
    ]


def test_tnm_pagination_and_revision_deduplication(tmp_path: Path) -> None:
    ds_10m = "National Elevation Dataset (NED) 1/3 arc-second"
    ds_1m = "Digital Elevation Model (DEM) 1 meter"

    page0_items = [
        {
            "title": "USGS 1/3 arc-second n36w083 20110601",
            "publicationDate": "2011-06-01",
            "downloadURL": "https://prd-tnm.s3.amazonaws.com/n36w083/USGS_13_n36w083_20110601.tif",
        }
    ] + [
        {
            "title": f"USGS 1/3 arc-second n35w0{80 + (i % 10)} 20200101",
            "publicationDate": "2020-01-01",
            "downloadURL": f"https://prd-tnm.s3.amazonaws.com/USGS_13_n35w0{80 + (i % 10)}_20200101.tif",
        }
        for i in range(99)
    ]
    page1_items = [
        {
            "title": "USGS 1/3 arc-second n36w083 20220504",
            "publicationDate": "2022-05-04",
            "downloadURL": "https://prd-tnm.s3.amazonaws.com/n36w083/USGS_13_n36w083_20220504.tif",
        }
    ]

    session = _FakeTnmSession(
        {
            (ds_10m, 0): {"total": 101, "items": page0_items},
            (ds_10m, 100): {"total": 101, "items": page1_items},
            (ds_1m, 0): {
                "total": 3,
                "items": [
                    {
                        "title": "USGS 1M 17 x33y391 NC Phase2 2014",
                        "publicationDate": "2014-03-01",
                        "downloadURL": "https://prd-tnm.s3.amazonaws.com/USGS_1M_17_x33y391_NC_2014.tif",
                    },
                    {
                        "title": "USGS 1M 17 x33y391 NC Phase4 2020",
                        "publicationDate": "2020-08-15",
                        "downloadURL": "https://prd-tnm.s3.amazonaws.com/USGS_1M_17_x33y391_NC_2020.tif",
                    },
                    {
                        "title": "USGS 1M 18 x33y391 Adjacent Zone 2019",
                        "publicationDate": "2019-05-01",
                        "downloadURL": "https://prd-tnm.s3.amazonaws.com/USGS_1M_18_x33y391_2019.tif",
                    },
                ],
            },
        }
    )

    raw_10m = discover_usgs_tnm_products((-82.90, 35.22, -82.68, 35.38), ds_10m, session=session)
    assert len(raw_10m) == 101
    assert [c["params"]["offset"] for c in session.calls] == [0, 100]

    dedup_10m = deduplicate_tnm_items(raw_10m, kind="10m")
    n36w083_urls = [it["downloadURL"] for it in dedup_10m if "n36w083" in it["downloadURL"]]
    assert n36w083_urls == ["https://prd-tnm.s3.amazonaws.com/n36w083/USGS_13_n36w083_20220504.tif"]

    # Also test title-only date deduplication (no publicationDate)
    title_only = deduplicate_tnm_items(
        [
            {"title": "USGS 13 n36w083 20110601", "downloadURL": "https://ex/USGS_13_n36w083_20110601.tif"},
            {"title": "USGS 13 n36w083 20220504", "downloadURL": "https://ex/USGS_13_n36w083_20220504.tif"},
        ],
        kind="10m",
    )
    assert len(title_only) == 1
    assert "20220504" in title_only[0]["downloadURL"]

    # Test 1m deduplication preserves distinct UTM zones for identical xXXyYYY
    dedup_1m = deduplicate_tnm_items(session.pages[(ds_1m, 0)]["items"], kind="1m")
    assert len(dedup_1m) == 2
    assert {it["downloadURL"] for it in dedup_1m} == {
        "https://prd-tnm.s3.amazonaws.com/USGS_1M_17_x33y391_NC_2020.tif",
        "https://prd-tnm.s3.amazonaws.com/USGS_1M_18_x33y391_2019.tif",
    }

    # Test discover_region_sources + JSON cache
    cache_file = tmp_path / "sources_cache.json"
    res = discover_region_sources((-82.90, 35.22, -82.68, 35.38), cache_path=cache_file, session=session)
    assert cache_file.exists()
    assert res["counts"]["cop30"] == 1
    assert res["counts"]["usgs1m"] == 2
    assert "https://prd-tnm.s3.amazonaws.com/n36w083/USGS_13_n36w083_20220504.tif" in res["usgs10m_urls"]

    # Subsequent call reads from cache without hitting session
    calls_before = len(session.calls)
    res_cached = discover_region_sources((-82.90, 35.22, -82.68, 35.38), cache_path=cache_file, session=session)
    assert len(session.calls) == calls_before
    assert res_cached == res


def test_build_region_pois_geojson_and_cli_list_regions() -> None:
    pisgah = get_region("us-nc-pisgah")
    fc = build_region_pois_geojson(pisgah)
    assert fc["type"] == "FeatureCollection"
    assert len(fc["features"]) == 8
    lg = next(f for f in fc["features"] if f["properties"]["name"] == "Looking Glass Rock")
    assert lg["geometry"] == {"type": "Point", "coordinates": [-82.7931, 35.2977]}
    assert lg["properties"]["mgrs"].startswith("17S")

    runner = CliRunner()
    cli_res = runner.invoke(main, ["list-regions"])
    assert cli_res.exit_code == 0, cli_res.output
    parsed = json.loads(cli_res.output)
    assert len(parsed) == len(REGIONS)
    assert {r["slug"] for r in parsed} == set(REGIONS.keys())


def test_discover_region_sources_falls_back_on_tnm_error_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _ErrorTnmSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, params: dict[str, Any] | None = None, timeout: int = 30) -> Any:
            self.calls += 1

            class _Resp:
                status_code = 200

                def raise_for_status(self) -> None:
                    return None

                def json(self) -> dict[str, Any]:
                    return {"error": "Expecting value: line 1 column 1 (char 0)"}

            return _Resp()

    monkeypatch.setattr(
        "terrazim.fetch.region_dem.discover_usgs_10m_s3_urls",
        lambda bbox, session=None: ["https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/13/TIFF/current/n36w083/USGS_13_n36w083.tif"],
    )
    monkeypatch.setattr(
        "terrazim.fetch.region_dem.discover_usgs_1m_index_fallback",
        lambda bbox, session=None: [
            "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1m/Projects/NC_Phase5_2018_A18/TIFF/USGS_1M_17_x33y391_NC_Phase5_2018_A18.tif",
        ],
    )

    sess = _ErrorTnmSession()
    res = discover_region_sources(
        (-82.90, 35.22, -82.68, 35.38),
        cache_path=tmp_path / "fallback_cache.json",
        session=sess,
    )
    assert sess.calls >= 2
    assert res["counts"]["cop30"] == 1
    assert res["counts"]["usgs10m"] == 1
    assert res["counts"]["usgs1m"] == 1
    assert "USGS_13_n36w083.tif" in res["usgs10m_urls"][0]
    assert "NC_Phase5_2018_A18" in res["usgs1m_urls"][0]
