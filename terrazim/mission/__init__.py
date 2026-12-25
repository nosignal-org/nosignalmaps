"""Mission Slicer, shaded MBTiles exporter, TAK Data Package builder, and HTTP API."""

from __future__ import annotations

from typing import Any

from terrazim.mission.garmin_kmz import (
    GARMIN_KMZ_CONTENT_TYPE,
    GARMIN_MAX_TILE_BYTES,
    GARMIN_MAX_TILE_PX,
    GARMIN_PROFILES,
    GARMIN_TARGET_FOLDER,
    VALID_GARMIN_MODES,
    estimate_garmin_kmz,
    export_garmin_kmz,
    is_baseline_jpeg,
)
from terrazim.mission.slicer import (
    VALID_RENDER_MODES,
    build_mission_kml,
    build_tak_manifest_xml,
    build_tak_mission_package,
    estimate_mission_package,
    filter_pois_for_polygon,
    parse_mission_geometry,
    render_shaded_mbtiles,
    select_intersecting_tiles,
)
from terrazim.mission.tak_client import TakMartiClient, TakServerConfig

_SERVER_EXPORTS = frozenset({
    "MAX_SLICE_TILES",
    "MissionServerConfig",
    "SlicerMetricsTracker",
    "create_mission_server",
    "make_mission_handler",
    "run_mission_server",
})


def __getattr__(name: str) -> Any:
    if name in _SERVER_EXPORTS:
        from terrazim.mission import server

        return getattr(server, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "GARMIN_KMZ_CONTENT_TYPE",
    "GARMIN_MAX_TILE_BYTES",
    "GARMIN_MAX_TILE_PX",
    "GARMIN_PROFILES",
    "GARMIN_TARGET_FOLDER",
    "MAX_SLICE_TILES",
    "MissionServerConfig",
    "SlicerMetricsTracker",
    "TakMartiClient",
    "TakServerConfig",
    "VALID_GARMIN_MODES",
    "VALID_RENDER_MODES",
    "build_mission_kml",
    "build_tak_manifest_xml",
    "build_tak_mission_package",
    "create_mission_server",
    "estimate_garmin_kmz",
    "estimate_mission_package",
    "export_garmin_kmz",
    "filter_pois_for_polygon",
    "is_baseline_jpeg",
    "make_mission_handler",
    "parse_mission_geometry",
    "render_shaded_mbtiles",
    "run_mission_server",
    "select_intersecting_tiles",
]
