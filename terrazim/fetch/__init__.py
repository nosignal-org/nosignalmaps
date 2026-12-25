"""Elevation and vector POI data fetching for TerraZIM."""

from __future__ import annotations

from typing import Any

_DEM_EXPORTS = frozenset({"fetch_pilot_dem_bundle", "generate_backcountry_pois"})


def __getattr__(name: str) -> Any:
    if name in _DEM_EXPORTS:
        from terrazim.fetch import dem

        return getattr(dem, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["fetch_pilot_dem_bundle", "generate_backcountry_pois"]
