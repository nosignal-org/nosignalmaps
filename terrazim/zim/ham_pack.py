"""openZIM 6.3 packagers for volatility-tiered HamZIM packs (H2), RF Clutter (H5), and HAM-UI (< 2.0 MB)."""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import math
from pathlib import Path
import time
from typing import Any, Iterable

from libzim.writer import Compression, Creator, Hint, Item, StringProvider
import numpy as np
from PIL import Image

from terrazim.config import DIST_DIR, VIEWER_DIR
from terrazim.fetch.ham_feeds import (
    CISA_NIFOG_POCKET_CARD,
    NCDXF_BEACONS,
    build_geomagnetic_auroral_contours,
    validate_ham_source,
)
from terrazim.zim.pack import MAX_DESC_LEN, MAX_TITLE_LEN, generate_illustration_48x48
from terrazim.zim.tile_alias import TileAliaser
from terrazim.zim.ui_pack import MAX_HAM_UI_ZIM_BYTES, pack_ham_ui_zim  # noqa: F401
from terrazim.zim.viewer_pack import build_data_only_stub_html
from terrazim.zim.zim_index import build_zim_spatial_index

HAM_CONFIG_SCHEMA = "openmapzim.ham-config.v1"
RF_CLUTTER_CONFIG_SCHEMA = "openmapzim.rf-clutter-config.v1"


class _BytesZimItem(Item):
    """openZIM item backed by in-memory bytes."""

    def __init__(
        self,
        path: str,
        title: str,
        mimetype: str,
        data: bytes,
        *,
        compress: bool = False,
        front: bool = False,
    ) -> None:
        super().__init__()
        self._path = path
        self._title = title
        self._mimetype = mimetype
        self._data = data
        self._compress = compress
        self._front = front

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {
            Hint.FRONT_ARTICLE: 1 if self._front else 0,
            Hint.COMPRESS: 1 if self._compress else 0,
        }


def _lonlat_to_tile(lon: float, lat: float, zoom: int) -> tuple[int, int]:
    n = 1 << zoom
    lat_c = max(-85.0511, min(85.0511, float(lat)))
    x = int(max(0, min(n - 1, math.floor(((lon + 180.0) / 360.0) * n))))
    lat_rad = math.radians(lat_c)
    y_frac = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0
    y = int(max(0, min(n - 1, math.floor(y_frac * n))))
    return x, y


def _station_to_feature(st: dict[str, Any]) -> dict[str, Any]:
    props = {k: v for k, v in st.items() if k not in ("lat", "lon")}
    return {
        "type": "Feature",
        "id": st["id"],
        "geometry": {"type": "Point", "coordinates": [float(st["lon"]), float(st["lat"])]},
        "properties": props,
    }


def _compute_bounds(stations: list[dict[str, Any]]) -> list[float] | None:
    if not stations:
        return None
    lons = [float(s["lon"]) for s in stations]
    lats = [float(s["lat"]) for s in stations]
    min_lon, max_lon = min(lons), max(lons)
    min_lat, max_lat = min(lats), max(lats)
    if min_lon == max_lon:
        min_lon -= 0.05
        max_lon += 0.05
    if min_lat == max_lat:
        min_lat -= 0.05
        max_lat += 0.05
    return [round(min_lon, 5), round(min_lat, 5), round(max_lon, 5), round(max_lat, 5)]


def _validate_station_sources(stations: list[dict[str, Any]]) -> list[str]:
    srcs: set[str] = set()
    for st in stations:
        src = str(st.get("source") or "")
        srcs.add(validate_ham_source(src))
    return sorted(srcs)


def _tile_stations_geojson(
    stations: list[dict[str, Any]],
    *,
    tile_zoom: int = 6,
) -> dict[str, bytes]:
    buckets: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for st in stations:
        tx, ty = _lonlat_to_tile(float(st["lon"]), float(st["lat"]), tile_zoom)
        buckets.setdefault((tx, ty), []).append(_station_to_feature(st))

    out: dict[str, bytes] = {}
    for (tx, ty), feats in sorted(buckets.items()):
        path = f"tiles/{tile_zoom}/{tx}/{ty}.geojson"
        payload = {"type": "FeatureCollection", "features": feats}
        out[path] = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return out


def build_ham_live_zim(
    region: str,
    stations: list[dict[str, Any]],
    *,
    satellites: list[dict[str, Any]] | None = None,
    transponders: list[dict[str, Any]] | None = None,
    zim_path: Path | None = None,
    title: str | None = None,
    tile_zoom: int = 6,
    write_idx: bool = True,
) -> dict[str, Any]:
    """Build `--data-only` `ham_live_<region>.zim` (+ optional `.zim.idx`)."""
    sources = _validate_station_sources(stations)
    slug = region.strip().lower().replace("_", "-")
    slug_under = slug.replace("-", "_")
    out_zim = Path(zim_path) if zim_path is not None else (DIST_DIR / f"ham_live_{slug_under}.zim")
    out_zim.parent.mkdir(parents=True, exist_ok=True)
    if out_zim.exists():
        out_zim.unlink()

    full_title = (title or f"HamZIM Live: {slug}").strip()
    bounds = _compute_bounds(stations) or [-125.0, 24.0, -66.0, 50.0]

    map_config: dict[str, Any] = {
        "schema": HAM_CONFIG_SCHEMA,
        "layerKind": "ham",
        "packTier": "ham_live",
        "region": slug,
        "title": full_title,
        "dataOnly": True,
        "bounds": bounds,
        "center": [round((bounds[0] + bounds[2]) * 0.5, 5), round((bounds[1] + bounds[3]) * 0.5, 5)],
        "sourceIds": sources,
        "counts": {
            "stations": len(stations),
            "satellites": len(satellites or []),
            "transponders": len(transponders or []),
        },
        "sources": {
            "hamStations": "index/stations.json",
            "satellites": "satellites/amateur.json",
            "tiles": f"tiles/{tile_zoom}/{{x}}/{{y}}.geojson",
        },
    }

    stub_html = build_data_only_stub_html(
        project="ham",
        title=full_title,
        region=slug,
        bounds=bounds,
        extra_summary=f"{len(stations)} live RF stations · {len(satellites or [])} satellites · Open-data only.",
    )
    tile_blobs = _tile_stations_geojson(stations, tile_zoom=tile_zoom)
    sat_payload = {
        "schema": "openmapzim.ham-satellites.v1",
        "satellites": satellites or [],
        "transponders": transponders or [],
    }
    idx_payload_json = {"schema": "openmapzim.ham-stations-index.v1", "stations": stations}

    creator = Creator(str(out_zim))
    creator.config_nbworkers(2)
    creator.config_compression(Compression.none if write_idx else Compression.zstd)
    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"ham_live_{slug_under}")
        creator.add_metadata("Title", full_title[:MAX_TITLE_LEN])
        creator.add_metadata("Description", f"Live open-data RF stations & TLEs for {slug}"[:MAX_DESC_LEN])
        creator.add_metadata("Creator", "NoSignalMaps")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", "ham;amateur-radio;rf;offline;nosignalmaps")
        creator.add_metadata("Source", ", ".join(sources) or "open-data")
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        creator.add_item(_BytesZimItem("index.html", full_title, "text/html", stub_html.encode("utf-8"), front=True))
        creator.add_item(
            _BytesZimItem(
                "map-config.json",
                "Map Config",
                "application/json",
                json.dumps(map_config, separators=(",", ":")).encode("utf-8"),
            )
        )
        creator.add_item(
            _BytesZimItem(
                "index/stations.json",
                "Stations Index",
                "application/json",
                json.dumps(idx_payload_json, separators=(",", ":")).encode("utf-8"),
            )
        )
        creator.add_item(
            _BytesZimItem(
                "satellites/amateur.json",
                "Amateur Satellites",
                "application/json",
                json.dumps(sat_payload, separators=(",", ":")).encode("utf-8"),
            )
        )
        for rel_path, blob in tile_blobs.items():
            creator.add_item(_BytesZimItem(rel_path, rel_path, "application/geo+json", blob))

    idx_path: Path | None = None
    if write_idx:
        idx_path = Path(f"{out_zim}.idx")
        build_zim_spatial_index(out_zim, idx_path)

    return {
        "zim_path": str(out_zim),
        "zim_bytes": out_zim.stat().st_size,
        "idx_path": str(idx_path) if idx_path else None,
        "layer_kind": "ham",
        "pack_tier": "ham_live",
        "data_only": True,
        "station_count": len(stations),
        "satellite_count": len(satellites or []),
        "tile_count": len(tile_blobs),
        "source_ids": sources,
        "pmtiles_emitted": False,
    }


def _shard_path_for_callsign(callsign: str) -> str:
    clean = "".join(ch for ch in callsign.strip().upper() if ch.isalnum())
    if not clean:
        return "uls/_/__.json"
    c0 = clean[0]
    c1 = clean[1] if len(clean) >= 2 else "_"
    c2 = clean[2] if len(clean) >= 3 else "_"
    return f"uls/{c0}/{c1}{c2}.json"


def build_ham_callsigns_zim(
    region: str,
    callsigns: list[dict[str, Any]],
    *,
    zim_path: Path | None = None,
    title: str | None = None,
    workers: int = 2,
) -> dict[str, Any]:
    """Build prefix-sharded `--data-only` `ham_callsigns_<region>.zim` (`uls/{c0}/{c1}{c2}.json`)."""
    sources: set[str] = set()
    shards: dict[str, list[dict[str, Any]]] = {}
    for rec in callsigns:
        src = str(rec.get("source") or "fcc_uls")
        sources.add(validate_ham_source(src))
        call = str(rec.get("callsign") or "").strip().upper()
        if not call:
            continue
        shard_path = _shard_path_for_callsign(call)
        shards.setdefault(shard_path, []).append(rec)

    slug = region.strip().lower().replace("_", "-")
    slug_under = slug.replace("-", "_")
    out_zim = Path(zim_path) if zim_path is not None else (DIST_DIR / f"ham_callsigns_{slug_under}.zim")
    out_zim.parent.mkdir(parents=True, exist_ok=True)
    if out_zim.exists():
        out_zim.unlink()

    full_title = (title or f"HamZIM Callsigns: {slug.upper()}").strip()
    map_config: dict[str, Any] = {
        "schema": HAM_CONFIG_SCHEMA,
        "layerKind": "ham",
        "packTier": "ham_callsigns",
        "region": slug,
        "title": full_title,
        "dataOnly": True,
        "sourceIds": sorted(sources),
        "counts": {"callsigns": len(callsigns), "shards": len(shards)},
        "sources": {"hamCallsigns": "uls/{c0}/{c1}{c2}.json"},
    }
    stub_html = build_data_only_stub_html(
        project="ham",
        title=full_title,
        region=slug,
        bounds=None,
        extra_summary=f"{len(callsigns)} active callsigns across {len(shards)} prefix shards.",
    )

    creator = Creator(str(out_zim))
    creator.config_nbworkers(max(1, int(workers)))
    creator.config_compression(Compression.zstd)
    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"ham_callsigns_{slug_under}")
        creator.add_metadata("Title", full_title[:MAX_TITLE_LEN])
        creator.add_metadata("Description", f"Offline prefix-sharded callsign directory ({slug})"[:MAX_DESC_LEN])
        creator.add_metadata("Creator", "NoSignalMaps")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", "ham;callsigns;uls;ised;offline;nosignalmaps")
        creator.add_metadata("Source", ", ".join(sorted(sources)) or "fcc_uls")
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        creator.add_item(_BytesZimItem("index.html", full_title, "text/html", stub_html.encode("utf-8"), compress=True, front=True))
        creator.add_item(
            _BytesZimItem(
                "map-config.json",
                "Map Config",
                "application/json",
                json.dumps(map_config, separators=(",", ":")).encode("utf-8"),
                compress=True,
            )
        )
        for path, rows in sorted(shards.items()):
            rows_sorted = sorted(rows, key=lambda r: str(r.get("callsign") or ""))
            payload = {"prefix": path, "records": rows_sorted}
            creator.add_item(
                _BytesZimItem(
                    path,
                    path,
                    "application/json",
                    json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                    compress=True,
                )
            )

    return {
        "zim_path": str(out_zim),
        "zim_bytes": out_zim.stat().st_size,
        "layer_kind": "ham",
        "pack_tier": "ham_callsigns",
        "data_only": True,
        "callsign_count": len(callsigns),
        "shard_count": len(shards),
        "source_ids": sorted(sources),
        "pmtiles_emitted": False,
    }


def build_ham_static_zim(
    region: str,
    stations: list[dict[str, Any]],
    *,
    cty_entities: list[dict[str, Any]] | None = None,
    zim_path: Path | None = None,
    title: str | None = None,
    tile_zoom: int = 6,
    write_idx: bool = True,
) -> dict[str, Any]:
    """Build `--data-only` `ham_static_<region>.zim` (SOTA, HIFLD, DDOF, Beacons, RFI, Auroral, CTY, NIFOG)."""
    sources = _validate_station_sources(stations)
    slug = region.strip().lower().replace("_", "-")
    slug_under = slug.replace("-", "_")
    out_zim = Path(zim_path) if zim_path is not None else (DIST_DIR / f"ham_static_{slug_under}.zim")
    out_zim.parent.mkdir(parents=True, exist_ok=True)
    if out_zim.exists():
        out_zim.unlink()

    full_title = (title or f"HamZIM Static: {slug}").strip()
    bounds = _compute_bounds(stations) or [-125.0, 24.0, -66.0, 50.0]

    map_config: dict[str, Any] = {
        "schema": HAM_CONFIG_SCHEMA,
        "layerKind": "ham",
        "packTier": "ham_static",
        "region": slug,
        "title": full_title,
        "dataOnly": True,
        "bounds": bounds,
        "sourceIds": sources,
        "counts": {"stations": len(stations), "cty_entities": len(cty_entities or [])},
        "sources": {
            "hamStations": "index/stations.json",
            "auroralOval": "static/auroral_oval.geojson",
            "cty": "static/cty.json",
            "ncdxf": "static/ncdxf.json",
            "nifog": "static/nifog.json",
        },
    }
    stub_html = build_data_only_stub_html(
        project="ham",
        title=full_title,
        region=slug,
        bounds=bounds,
        extra_summary=f"{len(stations)} static summits/HIFLD/beacons/RFI sites · Open-data only.",
    )
    tile_blobs = _tile_stations_geojson(stations, tile_zoom=tile_zoom)
    auroral = build_geomagnetic_auroral_contours()

    creator = Creator(str(out_zim))
    creator.config_nbworkers(2)
    creator.config_compression(Compression.none if write_idx else Compression.zstd)
    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"ham_static_{slug_under}")
        creator.add_metadata("Title", full_title[:MAX_TITLE_LEN])
        creator.add_metadata("Description", f"Static SOTA, HIFLD, FAA DDOF, Beacons & RFI pack for {slug}"[:MAX_DESC_LEN])
        creator.add_metadata("Creator", "NoSignalMaps")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", "ham;sota;hifld;beacons;static;offline;nosignalmaps")
        creator.add_metadata("Source", ", ".join(sources) or "open-data")
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        creator.add_item(_BytesZimItem("index.html", full_title, "text/html", stub_html.encode("utf-8"), front=True))
        creator.add_item(
            _BytesZimItem("map-config.json", "Map Config", "application/json", json.dumps(map_config, separators=(",", ":")).encode("utf-8"))
        )
        creator.add_item(
            _BytesZimItem("index/stations.json", "Static Stations", "application/json", json.dumps({"stations": stations}, separators=(",", ":")).encode("utf-8"))
        )
        creator.add_item(
            _BytesZimItem("static/auroral_oval.geojson", "Auroral Oval", "application/geo+json", json.dumps(auroral, separators=(",", ":")).encode("utf-8"))
        )
        creator.add_item(
            _BytesZimItem("static/cty.json", "AD1C CTY", "application/json", json.dumps({"entities": cty_entities or []}, separators=(",", ":")).encode("utf-8"))
        )
        creator.add_item(
            _BytesZimItem("static/ncdxf.json", "NCDXF Beacons", "application/json", json.dumps({"beacons": list(NCDXF_BEACONS)}, separators=(",", ":")).encode("utf-8"))
        )
        creator.add_item(
            _BytesZimItem("static/nifog.json", "CISA NIFOG", "application/json", json.dumps(CISA_NIFOG_POCKET_CARD, separators=(",", ":")).encode("utf-8"))
        )
        for rel_path, blob in tile_blobs.items():
            creator.add_item(_BytesZimItem(rel_path, rel_path, "application/geo+json", blob))

    idx_path: Path | None = None
    if write_idx:
        idx_path = Path(f"{out_zim}.idx")
        build_zim_spatial_index(out_zim, idx_path)

    return {
        "zim_path": str(out_zim),
        "zim_bytes": out_zim.stat().st_size,
        "idx_path": str(idx_path) if idx_path else None,
        "layer_kind": "ham",
        "pack_tier": "ham_static",
        "data_only": True,
        "station_count": len(stations),
        "tile_count": len(tile_blobs),
        "source_ids": sources,
        "pmtiles_emitted": False,
    }


RF_CLUTTER_CLASSES: dict[str, str] = {
    "0": "open",
    "1": "water",
    "2": "shrub",
    "3": "forest",
    "4": "suburban",
    "5": "urban",
    "6": "wetland",
    "7": "bare_rock_sand",
    "8": "snow_ice",
}


def build_rf_clutter_zim(
    region: str,
    clutter_tiles: dict[tuple[int, int, int], np.ndarray],
    *,
    bounds: list[float] | None = None,
    source_id: str = "nlcd",
    zim_path: Path | None = None,
    title: str | None = None,
    write_idx: bool = True,
) -> dict[str, Any]:
    """Build Phase H5 `--data-only` `rf_clutter_<region>.zim` + `.zim.idx` with 4-bit clutter class PNG tiles."""
    validate_ham_source(source_id)
    slug = region.strip().lower().replace("_", "-")
    slug_under = slug.replace("-", "_")
    out_zim = Path(zim_path) if zim_path is not None else (DIST_DIR / f"rf_clutter_{slug_under}.zim")
    out_zim.parent.mkdir(parents=True, exist_ok=True)
    if out_zim.exists():
        out_zim.unlink()

    full_title = (title or f"RF Clutter: {slug}").strip()
    map_config: dict[str, Any] = {
        "schema": RF_CLUTTER_CONFIG_SCHEMA,
        "layerKind": "rf_clutter",
        "region": slug,
        "title": full_title,
        "dataOnly": True,
        "bounds": bounds,
        "sourceIds": [source_id],
        "classes": dict(RF_CLUTTER_CLASSES),
        "sources": {"rfClutter": "tiles/rf-clutter/{z}/{x}/{y}.png"},
    }
    if source_id == "worldcover":
        map_config["attribution"] = "ESA WorldCover 2021 v200 (CC-BY 4.0)"
    stub_html = build_data_only_stub_html(
        project="rf_clutter",
        title=full_title,
        region=slug,
        bounds=bounds,
        extra_summary=f"{len(clutter_tiles)} 4-bit RF clutter tiles ({source_id}).",
    )

    creator = Creator(str(out_zim))
    creator.config_nbworkers(2)
    creator.config_compression(Compression.none if write_idx else Compression.zstd)
    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"rf_clutter_{slug_under}")
        creator.add_metadata("Title", full_title[:MAX_TITLE_LEN])
        creator.add_metadata("Description", f"4-bit RF foliage/urban clutter tiles for {slug}"[:MAX_DESC_LEN])
        creator.add_metadata("Creator", "NoSignalMaps")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", "rf;clutter;nlcd;worldcover;itu-r-p833;nosignalmaps")
        creator.add_metadata("Source", source_id)
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        creator.add_item(_BytesZimItem("index.html", full_title, "text/html", stub_html.encode("utf-8"), front=True))
        creator.add_item(
            _BytesZimItem("map-config.json", "Map Config", "application/json", json.dumps(map_config, separators=(",", ":")).encode("utf-8"))
        )

        for (z, x, y), arr in sorted(clutter_tiles.items()):
            clamped = np.clip(np.asarray(arr, dtype=np.uint8), 0, 15)
            buf = io.BytesIO()
            Image.fromarray(clamped, mode="L").save(buf, format="PNG", compress_level=6)
            rel_path = f"tiles/rf-clutter/{int(z)}/{int(x)}/{int(y)}.png"
            creator.add_item(_BytesZimItem(rel_path, rel_path, "image/png", buf.getvalue()))

    idx_path: Path | None = None
    idx_payload: dict[str, Any] | None = None
    if write_idx:
        idx_path = Path(f"{out_zim}.idx")
        idx_payload = build_zim_spatial_index(out_zim, idx_path)

    return {
        "zim_path": str(out_zim),
        "zim_bytes": out_zim.stat().st_size,
        "idx_path": str(idx_path) if idx_path else None,
        "tile_count": len(clutter_tiles),
        "idx_tile_count": int((idx_payload or {}).get("tile_count", 0)),
        "layer_kind": "rf_clutter",
        "data_only": True,
        "pmtiles_emitted": False,
    }


def build_rf_clutter_zim_streaming(
    region: str,
    png_tile_iter: Iterable[tuple[int, int, int, bytes]],
    *,
    bounds: list[float] | None = None,
    min_zoom: int = 6,
    max_zoom: int = 13,
    source_id: str = "worldcover",
    zim_path: Path | None = None,
    title: str | None = None,
    write_idx: bool = True,
    zim_workers: int = 2,
    cluster_size: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    """Stream pre-encoded PNG tiles into `--data-only` `rf_clutter_<region>.zim` with `TileAliaser` dedup.

    Writes atomically via `.tmp` files and emits `<zim>.idx` when `write_idx=True`.
    """
    t0 = time.monotonic()
    validate_ham_source(source_id)
    slug = region.strip().lower().replace("_", "-")
    slug_under = slug.replace("-", "_")
    out_zim = Path(zim_path) if zim_path is not None else (DIST_DIR / f"nosignal_landcover_{slug_under}.zim")
    out_zim.parent.mkdir(parents=True, exist_ok=True)
    tmp_zim = Path(f"{out_zim}.tmp")
    tmp_zim.unlink(missing_ok=True)

    full_title = (title or f"Landcover & RF Clutter: {slug}").strip()
    map_config: dict[str, Any] = {
        "schema": RF_CLUTTER_CONFIG_SCHEMA,
        "layerKind": "rf_clutter",
        "region": slug,
        "title": full_title,
        "dataOnly": True,
        "bounds": bounds,
        "minZoom": int(min_zoom),
        "maxZoom": int(max_zoom),
        "tileSize": 256,
        "sourceIds": [source_id],
        "classes": dict(RF_CLUTTER_CLASSES),
        "sources": {"rfClutter": "tiles/rf-clutter/{z}/{x}/{y}.png"},
    }
    if source_id == "worldcover":
        map_config["attribution"] = "ESA WorldCover 2021 v200 (CC-BY 4.0)"

    stub_html = build_data_only_stub_html(
        project="rf_clutter",
        title=full_title,
        region=slug,
        bounds=bounds,
        extra_summary=f"4-bit landcover & RF clutter tiles z{min_zoom}-z{max_zoom} ({source_id}).",
    )

    aliaser = TileAliaser()
    seen_paths: set[str] = set()
    pending_redirects: list[tuple[str, str]] = []
    tile_count = 0

    try:
        creator = (
            Creator(str(tmp_zim))
            .config_nbworkers(max(1, int(zim_workers)))
            .config_clustersize(int(cluster_size))
            .config_compression(Compression.none if write_idx else Compression.zstd)
        )
        with creator:
            creator.set_mainpath("index.html")
            creator.add_metadata("Name", f"rf_clutter_{slug_under}")
            creator.add_metadata("Title", full_title[:MAX_TITLE_LEN])
            creator.add_metadata(
                "Description",
                f"4-bit landcover & RF clutter tiles z{min_zoom}-z{max_zoom} for {slug}"[:MAX_DESC_LEN],
            )
            creator.add_metadata("Creator", "NoSignalMaps")
            creator.add_metadata("Publisher", "NoSignalMaps")
            creator.add_metadata("Language", "eng")
            creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
            creator.add_metadata("Tags", "rf;clutter;landcover;topo;worldcover;itu-r-p833;nosignalmaps")
            creator.add_metadata(
                "Source",
                "ESA WorldCover 2021 v200 (CC-BY 4.0)" if source_id == "worldcover" else source_id,
            )
            creator.add_illustration(generate_illustration_48x48(), 48, 48)

            creator.add_item(_BytesZimItem("index.html", full_title, "text/html", stub_html.encode("utf-8"), front=True))
            creator.add_item(
                _BytesZimItem(
                    "map-config.json",
                    "Map Config",
                    "application/json",
                    json.dumps(map_config, separators=(",", ":")).encode("utf-8"),
                )
            )

            for z, x, y, png_bytes in png_tile_iter:
                rel_path = f"tiles/rf-clutter/{int(z)}/{int(x)}/{int(y)}.png"
                if rel_path in seen_paths:
                    continue
                seen_paths.add(rel_path)
                tile_count += 1
                is_alias, canonical = aliaser.register(rel_path, png_bytes, kind="raster")
                if is_alias:
                    pending_redirects.append((rel_path, canonical))
                else:
                    creator.add_item(_BytesZimItem(rel_path, rel_path, "image/png", png_bytes))

            for alias_path, target_path in pending_redirects:
                creator.add_redirection(alias_path, "", target_path, {Hint.FRONT_ARTICLE: 0})

        if tile_count == 0:
            raise ValueError(f"No landcover tiles generated for region {slug!r}")

        tmp_zim.replace(out_zim)
    except Exception:
        tmp_zim.unlink(missing_ok=True)
        raise

    idx_path: Path | None = None
    idx_payload: dict[str, Any] | None = None
    if write_idx:
        idx_path = Path(f"{out_zim}.idx")
        tmp_idx = Path(f"{idx_path}.tmp")
        tmp_idx.unlink(missing_ok=True)
        try:
            idx_payload = build_zim_spatial_index(out_zim, tmp_idx)
            tmp_idx.replace(idx_path)
        except Exception:
            tmp_idx.unlink(missing_ok=True)
            raise

    alias_stats = aliaser.stats()
    return {
        "region": slug,
        "zim_path": str(out_zim),
        "zim_bytes": out_zim.stat().st_size,
        "idx_path": str(idx_path) if idx_path else None,
        "idx_bytes": idx_path.stat().st_size if idx_path and idx_path.is_file() else 0,
        "tile_count": tile_count,
        "canonical_tiles": alias_stats["canonical_tiles"],
        "aliased_tiles": alias_stats["aliased_tiles"],
        "bytes_saved": alias_stats["bytes_saved"],
        "idx_tile_count": int((idx_payload or {}).get("tile_count", 0)),
        "min_zoom": int(min_zoom),
        "max_zoom": int(max_zoom),
        "layer_kind": "rf_clutter",
        "data_only": True,
        "pmtiles_emitted": False,
        "wall_clock_seconds": round(time.monotonic() - t0, 2),
    }


def default_ham_ui_paths() -> tuple[Path, Path]:
    return VIEWER_DIR / "dist-ham", VIEWER_DIR / "src" / "ui_profiles" / "ham_field.json"
