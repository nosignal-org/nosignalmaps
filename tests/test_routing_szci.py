"""Unit & cross-border integration tests for SZCI v3 spatial routing compiler & multi-archive router."""

from __future__ import annotations

import json
from pathlib import Path
import struct
import sys

from libzim.reader import Archive
from libzim.writer import Compression

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import build_routing_state as brs  # noqa: E402
from terrazim.zim.routing_szci import (  # noqa: E402
    GEOM_REVERSED_BIT,
    MultiArchiveSzciRouter,
    RawOsmWay,
    RawTurnRestriction,
    SZCI_MAGIC,
    SZRC_MAGIC,
    SZTR_MAGIC,
    TURN_CAR_BIT,
    compile_szci_v3_artifacts,
    decode_geom_points,
    encode_geom_points,
    pack_szci_artifacts_to_zim,
    parse_szci_v3_index,
    parse_szrc_v2_cell,
)
from terrazim.zim.zim_index import build_zim_spatial_index  # noqa: E402


def _e7(lat: float, lon: float) -> tuple[int, int]:
    return (int(round(lat * 1e7)), int(round(lon * 1e7)))


def test_szci_v3_szrc_v2_binary_format_geom_turns_modes_and_street_shards(tmp_path: Path) -> None:
    # Small city grid with:
    # - curved degree-2 geometry on Main St
    # - oneway Elm St (motorway/car forward only, walk/bike both directions!)
    # - pedestrian footway / steps (walk ok, car forbidden)
    # - turn restriction at node 2
    nodes = {
        1: _e7(37.2000, -113.0000),
        11: _e7(37.2020, -112.9980),  # intermediate shape point (contracted into geomBlob!)
        2: _e7(37.2050, -112.9950),
        3: _e7(37.2050, -112.9850),
        4: _e7(37.2100, -112.9950),
    }
    ways = [
        RawOsmWay(100, (1, 11, 2), highway="primary", name="Main St", ref="UT 9", maxspeed="45 mph"),
        RawOsmWay(101, (2, 3), highway="residential", name="Elm St", oneway="yes"),
        RawOsmWay(102, (2, 4), highway="steps", name="Canyon Steps"),
    ]
    turns = [RawTurnRestriction(from_node=1, via_node=2, to_node=3, flags=TURN_CAR_BIT)]

    art = compile_szci_v3_artifacts(nodes, ways, turn_restrictions=turns)
    assert art.num_nodes == 4  # node 11 contracted into geom!
    assert art.index_bin[:4] == SZCI_MAGIC
    idx = parse_szci_v3_index(art.index_bin)
    assert idx.version == 3
    assert idx.cell_scale == 10
    assert idx.num_nodes == 4
    assert idx.num_cells >= 1

    # Verify SZRC v2 + zigzag geom + SZTR v1 trailer bytes
    c0 = art.cell_bins[0]
    assert c0[:4] == SZRC_MAGIC
    assert SZTR_MAGIC in c0
    parsed_c0 = parse_szrc_v2_cell(idx, 0, c0)
    assert parsed_c0.geom_count >= 1
    pts = decode_geom_points(encode_geom_points([(-1129980000, 372020000), (-1129970000, 372030000)]))
    assert abs(pts[0][0] - (-112.998)) < 1e-6 and abs(pts[1][1] - 37.203) < 1e-6

    # Verify prefix-sharded streets & intersections
    s_idx = json.loads(art.streets_index_json.decode("utf-8"))
    assert s_idx["streetCount"] >= 3
    assert s_idx["intersectionCount"] >= 1
    assert "el" in art.street_shards_json

    out_zim = tmp_path / "nosignal_routing_us_ut_test.zim"
    summary = pack_szci_artifacts_to_zim(
        art,
        out_zim,
        zim_name="nosignal_routing_us_ut",
        title="OSM Offline Routing — Utah",
        region="us_ut",
        version_tag="test",
        compression=Compression.none,
    )
    assert summary["layer_kind"] == "routing"
    assert out_zim.is_file()

    # Check zim_index classifies layer_kind="routing" cleanly
    zidx = build_zim_spatial_index(out_zim)
    assert zidx["layer_kind"] == "routing"

    # Check ODbL license cleanliness
    arc = Archive(str(out_zim))
    lic = arc.get_metadata("License").decode("utf-8")
    assert "ODbL 1.0" in lic
    assert "NC" not in lic.upper()

    router = MultiArchiveSzciRouter([out_zim])
    # Car drives 1 -> 2 -> 3 cleanly (with contracted intermediate shape point restored!)
    r_drive = router.route(37.2000, -113.0000, 37.2050, -112.9850, travel="drive")
    assert r_drive is not None
    assert len(r_drive.coords) >= 4  # includes restored node 11!
    assert "Elm St" in r_drive.roads

    # Car CANNOT drive reverse on oneway Elm St (3 -> 1) or up steps (1 -> 4)
    assert router._astar(_e7(37.2050, -112.9850), _e7(37.2000, -113.0000), travel="drive") is None
    assert router._astar(_e7(37.2000, -113.0000), _e7(37.2100, -112.9950), travel="drive") is None

    # Walk CAN go reverse on Elm St (3 -> 1) AND up Canyon Steps (1 -> 4)!
    r_walk_rev = router.route(37.2050, -112.9850, 37.2000, -113.0000, travel="walk")
    assert r_walk_rev is not None and r_walk_rev.distance_m > 1000
    r_walk_steps = router.route(37.2000, -113.0000, 37.2100, -112.9950, travel="walk")
    assert r_walk_steps is not None and "Canyon Steps" in r_walk_steps.roads

    # Bike CAN go reverse on Elm St
    r_bike_rev = router.route(37.2050, -112.9850, 37.2000, -113.0000, travel="bike")
    assert r_bike_rev is not None


def test_cross_border_tahoe_ca_nv_merges_shared_border_cell(tmp_path: Path) -> None:
    """Prove Tahoe CA <-> NV routes seamlessly across two independent state packs sharing a border cell."""
    # Border at Stateline (~38.9588, -119.9410) sits inside cell (latIdx=389, lonIdx=-1200) in BOTH packs!
    ca_nodes = {
        1: _e7(38.9399, -119.9772),  # South Lake Tahoe, CA
        2: _e7(38.9588, -119.9410),  # Stateline CA/NV border (shared cell & exact coord!)
    }
    ca_ways = [RawOsmWay(10, (1, 2), highway="primary", name="Lake Tahoe Blvd", ref="US 50")]

    nv_nodes = {
        2: _e7(38.9588, -119.9410),  # Same border node in NV pack
        3: _e7(38.9750, -119.9200),  # Zephyr Cove, NV (also in or adjacent to border cell)
        4: _e7(39.1638, -119.7674),  # Carson City, NV
    }
    nv_ways = [
        RawOsmWay(20, (2, 3), highway="primary", name="US 50", ref="US 50"),
        RawOsmWay(21, (3, 4), highway="primary", name="US 50", ref="US 50"),
    ]

    ca_zim = tmp_path / "nosignal_routing_us_ca_2026-12.zim"
    nv_zim = tmp_path / "nosignal_routing_us_nv_2026-12.zim"
    pack_szci_artifacts_to_zim(
        compile_szci_v3_artifacts(ca_nodes, ca_ways),
        ca_zim,
        zim_name="nosignal_routing_us_ca",
        title="California Routing",
        region="us_ca",
    )
    pack_szci_artifacts_to_zim(
        compile_szci_artifacts_to_zim := compile_szci_v3_artifacts(nv_nodes, nv_ways),
        nv_zim,
        zim_name="nosignal_routing_us_nv",
        title="Nevada Routing",
        region="us_nv",
    )
    assert compile_szci_artifacts_to_zim.num_nodes == 3

    router = MultiArchiveSzciRouter([ca_zim, nv_zim])
    assert router.shared_border_cells >= 1

    res = router.route(38.9399, -119.9772, 39.1638, -119.7674, travel="drive")
    assert res is not None
    assert set(res.archives_used) == {"nosignal_routing_us_ca_2026-12", "nosignal_routing_us_nv_2026-12"}
    assert res.distance_m > 25_000


def test_cross_border_slc_to_las_vegas_via_az_and_via_conus_highways_backbone(tmp_path: Path) -> None:
    """Prove Salt Lake City -> Las Vegas routes BOTH via UT+AZ+NV AND via UT+NV+us_highways (no AZ pack!)."""
    # Simplified I-15 corridor: SLC (UT) -> St. George (UT/AZ border) -> Virgin River Gorge (AZ) -> Mesquite (AZ/NV border) -> Las Vegas (NV)
    ut_nodes = {
        1: _e7(40.7608, -111.8910),  # SLC local street
        2: _e7(40.7500, -111.9000),  # I-15 SLC ramp
        3: _e7(37.0010, -113.6200),  # I-15 UT/AZ border
    }
    ut_ways = [
        RawOsmWay(100, (1, 2), highway="residential", name="State St"),
        RawOsmWay(101, (2, 3), highway="motorway", name="Interstate 15", ref="I 15", oneway="no"),
    ]

    az_nodes = {
        3: _e7(37.0010, -113.6200),  # I-15 UT/AZ border
        4: _e7(36.9000, -113.8500),  # Virgin River Gorge, AZ
        5: _e7(36.8055, -114.0500),  # I-15 AZ/NV border (Mesquite)
    }
    az_ways = [
        RawOsmWay(201, (3, 4, 5), highway="motorway", name="Interstate 15", ref="I 15", oneway="no"),
    ]

    nv_nodes = {
        5: _e7(36.8055, -114.0500),  # I-15 AZ/NV border
        6: _e7(36.1750, -115.1450),  # I-15 Vegas ramp
        7: _e7(36.1699, -115.1398),  # Las Vegas local street
    }
    nv_ways = [
        RawOsmWay(301, (5, 6), highway="motorway", name="Interstate 15", ref="I 15", oneway="no"),
        RawOsmWay(302, (6, 7), highway="residential", name="Las Vegas Blvd"),
    ]

    # CONUS arterial backbone merges all motorway/trunk/primary edges across UT, AZ, NV
    hw_nodes = {**ut_nodes, **az_nodes, **nv_nodes}
    hw_ways = [ut_ways[1], az_ways[0], nv_ways[0]]

    ut_zim = tmp_path / "nosignal_routing_us_ut_2026-12.zim"
    az_zim = tmp_path / "nosignal_routing_us_az_2026-12.zim"
    nv_zim = tmp_path / "nosignal_routing_us_nv_2026-12.zim"
    hw_zim = tmp_path / "nosignal_routing_us_highways_2026-12.zim"

    pack_szci_artifacts_to_zim(
        compile_szci_v3_artifacts(ut_nodes, ut_ways), ut_zim, zim_name="nosignal_routing_us_ut", title="UT", region="us_ut"
    )
    pack_szci_artifacts_to_zim(
        compile_szci_v3_artifacts(az_nodes, az_ways), az_zim, zim_name="nosignal_routing_us_az", title="AZ", region="us_az"
    )
    pack_szci_artifacts_to_zim(
        compile_szci_v3_artifacts(nv_nodes, nv_ways), nv_zim, zim_name="nosignal_routing_us_nv", title="NV", region="us_nv"
    )
    pack_szci_artifacts_to_zim(
        compile_szci_v3_artifacts(hw_nodes, hw_ways),
        hw_zim,
        zim_name="nosignal_routing_us_highways",
        title="US Highways",
        region="us_highways",
        arterial_only=True,
    )

    # Case A: UT + NV alone CANNOT cross missing 29-mile AZ gap
    router_gap = MultiArchiveSzciRouter([ut_zim, nv_zim])
    assert router_gap.route(40.7608, -111.8910, 36.1699, -115.1398, travel="drive") is None

    # Case B: UT + AZ + NV routes end-to-end across all 3 state packs!
    router_3state = MultiArchiveSzciRouter([ut_zim, az_zim, nv_zim])
    res_3 = router_3state.route(40.7608, -111.8910, 36.1699, -115.1398, travel="drive")
    assert res_3 is not None
    assert len(res_3.archives_used) == 3
    assert "State St" in res_3.roads and "Las Vegas Blvd" in res_3.roads

    # Case C: UT + NV + us_highways (NO AZ pack!) bridges the AZ Virgin River Gorge seamlessly!
    router_backbone = MultiArchiveSzciRouter([ut_zim, nv_zim, hw_zim])
    res_hw = router_backbone.route(40.7608, -111.8910, 36.1699, -115.1398, travel="drive")
    assert res_hw is not None
    assert "nosignal_routing_us_highways_2026-12" in res_hw.archives_used
    assert "State St" in res_hw.roads and "Las Vegas Blvd" in res_hw.roads
    assert abs(res_hw.distance_m - res_3.distance_m) < 5.0


def test_build_routing_state_cli_dry_run_and_verify_corridor(tmp_path: Path, capsys: object) -> None:
    rc = brs.main(
        [
            "--state",
            "utah",
            "--state",
            "nevada",
            "--highways-conus",
            "--pbf-dir",
            str(tmp_path / "work"),
            "--output-dir",
            str(tmp_path / "dist"),
            "--version-tag",
            "2026-12",
            "--dry-run",
        ]
    )
    assert rc == 0
    plan = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert len(plan["states"]) == 2
    assert plan["highways_conus_zim"].endswith("nosignal_routing_us_highways_2026-12.zim")
