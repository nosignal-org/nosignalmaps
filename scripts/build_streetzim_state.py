#!/usr/bin/env python3
"""Build fresh, range-sliceable per-state StreetZIM `.zim` + `.zim.idx` archives from Geofabrik OSM.

Pipeline (zero non-commercial license taint — strictly ODbL 1.0 OSM + CC-BY 4.0 OpenMapTiles):
  1. Download fresh Geofabrik state extract (`https://download.geofabrik.de/north-america/us/<slug>-latest.osm.pbf`)
     unless `--mbtiles <path>` is supplied.
  2. Compile OpenMapTiles `z0–z14` gzipped `.pbf` vector tiles into `.mbtiles` using containerized
     Planetiler (`ghcr.io/onthegomap/planetiler:latest`) with full `water`, `waterway`, `water_name`,
     `transportation`, `transportation_name`, `building`, `place`, `poi`, `park`, `landuse`,
     `landcover`, `mountain_peak`, and `boundary` layers.
  3. Pack gzipped `.pbf` tiles (converting MBTiles TMS `tile_row` -> XYZ `y` and deduplicating
     identical blobs via openZIM redirects) into a `--data-only` `nosignal_streets_us_<abbr>_YYYY-MM.zim`
     using uncompressed openZIM clusters (`Compression.none`) so HTTP `206` byte-range `.zim.idx` /
     `NSMSLIC1` slicing works natively without repacking or size penalty.
  4. Generate the companion `.zim.idx` via `terrazim.zim.zim_index.build_zim_spatial_index()` and
     assert `range_sliceable is True` and `layer_kind == "streets"`.

Examples:
  # Utah pilot (downloads fresh Geofabrik extract -> Planetiler Docker -> ZIM + .zim.idx)
  python3 scripts/build_streetzim_state.py --state utah --output-dir ./dist/streets

  # All 50 US states + DC sequentially (sharing Planetiler lakes/natural-earth cache in --work-dir)
  python3 scripts/build_streetzim_state.py --all-us --output-dir ./dist/streets --work-dir ./work/streets

  # Pack an already-built Planetiler .mbtiles without Docker/network
  python3 scripts/build_streetzim_state.py --state utah --mbtiles /tmp/utah.mbtiles --output-dir ./dist/streets
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
from typing import Any

# Allow direct execution (`python3 scripts/build_streetzim_state.py`) from any CWD.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from libzim.writer import Compression, Creator, Hint, Item, StringProvider

from terrazim.zim.pack import generate_illustration_48x48
from terrazim.zim.viewer_pack import build_data_only_stub_html
from terrazim.zim.zim_index import build_zim_spatial_index

GEOFABRIK_US_BASE_URL = "https://download.geofabrik.de/north-america/us"
DEFAULT_PLANETILER_IMAGE = "ghcr.io/onthegomap/planetiler:latest"
STREETZIM_LICENSE = (
    "Map data: © OpenStreetMap contributors (ODbL 1.0, https://www.openstreetmap.org/copyright); "
    "Tile schema: OpenMapTiles (CC-BY 4.0, https://openmaptiles.org)"
)
STREETZIM_ATTRIBUTION = "© OpenStreetMap contributors (ODbL 1.0) · OpenMapTiles (CC-BY 4.0)"
_GZIP_MAGIC = b"\x1f\x8b"
DEFAULT_WARN_TILE_COUNT = 2_000_000
DEFAULT_WARN_IDX_BYTES = 32 * 1024 * 1024  # 32 MiB


@dataclass(frozen=True)
class UsStateSpec:
    slug: str
    abbr: str
    title: str
    bounds: tuple[float, float, float, float]  # [west, south, east, north]


# All 50 US states + District of Columbia matching Geofabrik `north-america/us/<slug>-latest.osm.pbf`.
US_STATES: tuple[UsStateSpec, ...] = (
    UsStateSpec("alabama", "al", "Alabama", (-88.4732, 30.1444, -84.8891, 35.0080)),
    UsStateSpec("alaska", "ak", "Alaska", (-179.1489, 51.2142, -129.9795, 71.3651)),
    UsStateSpec("arizona", "az", "Arizona", (-114.8165, 31.3322, -109.0452, 37.0043)),
    UsStateSpec("arkansas", "ar", "Arkansas", (-94.6179, 33.0041, -89.6444, 36.4997)),
    UsStateSpec("california", "ca", "California", (-124.4820, 32.5288, -114.1312, 42.0095)),
    UsStateSpec("colorado", "co", "Colorado", (-109.0603, 36.9924, -102.0415, 41.0034)),
    UsStateSpec("connecticut", "ct", "Connecticut", (-73.7278, 40.9509, -71.7869, 42.0506)),
    UsStateSpec("delaware", "de", "Delaware", (-75.7890, 38.4510, -75.0489, 39.8390)),
    UsStateSpec("district-of-columbia", "dc", "District of Columbia", (-77.1198, 38.7916, -76.9094, 38.9958)),
    UsStateSpec("florida", "fl", "Florida", (-87.6349, 24.3963, -79.9743, 31.0009)),
    UsStateSpec("georgia", "ga", "Georgia", (-85.6052, 30.3558, -80.7514, 35.0007)),
    UsStateSpec("hawaii", "hi", "Hawaii", (-160.2471, 18.9104, -154.8068, 22.2356)),
    UsStateSpec("idaho", "id", "Idaho", (-117.2430, 41.9881, -111.0435, 49.0011)),
    UsStateSpec("illinois", "il", "Illinois", (-91.5131, 36.9703, -87.0199, 42.5085)),
    UsStateSpec("indiana", "in", "Indiana", (-88.0978, 37.7717, -84.7846, 41.7614)),
    UsStateSpec("iowa", "ia", "Iowa", (-96.6397, 40.3755, -90.1401, 43.5012)),
    UsStateSpec("kansas", "ks", "Kansas", (-102.0517, 36.9930, -94.5884, 40.0032)),
    UsStateSpec("kentucky", "ky", "Kentucky", (-89.5715, 36.4971, -81.9649, 39.1475)),
    UsStateSpec("louisiana", "la", "Louisiana", (-94.0431, 28.9286, -88.8170, 33.0195)),
    UsStateSpec("maine", "me", "Maine", (-71.0839, 42.9778, -66.9499, 47.4597)),
    UsStateSpec("maryland", "md", "Maryland", (-79.4877, 37.9117, -75.0489, 39.7230)),
    UsStateSpec("massachusetts", "ma", "Massachusetts", (-73.5081, 41.1871, -69.8589, 42.8868)),
    UsStateSpec("michigan", "mi", "Michigan", (-90.4181, 41.6961, -82.1229, 48.3061)),
    UsStateSpec("minnesota", "mn", "Minnesota", (-97.2392, 43.4994, -89.4892, 49.3844)),
    UsStateSpec("mississippi", "ms", "Mississippi", (-91.6550, 30.1461, -88.0979, 34.9961)),
    UsStateSpec("missouri", "mo", "Missouri", (-95.7747, 35.9957, -89.0988, 40.6136)),
    UsStateSpec("montana", "mt", "Montana", (-116.0500, 44.3582, -104.0391, 49.0014)),
    UsStateSpec("nebraska", "ne", "Nebraska", (-104.0535, 39.9999, -95.3083, 43.0017)),
    UsStateSpec("nevada", "nv", "Nevada", (-120.0057, 35.0019, -114.0396, 42.0022)),
    UsStateSpec("new-hampshire", "nh", "New Hampshire", (-72.5572, 42.6970, -70.6106, 45.3055)),
    UsStateSpec("new-jersey", "nj", "New Jersey", (-75.5636, 38.7887, -73.8851, 41.3574)),
    UsStateSpec("new-mexico", "nm", "New Mexico", (-109.0502, 31.3323, -103.0020, 37.0002)),
    UsStateSpec("new-york", "ny", "New York", (-79.7626, 40.4774, -71.7775, 45.0159)),
    UsStateSpec("north-carolina", "nc", "North Carolina", (-84.3219, 33.7529, -75.4001, 36.5881)),
    UsStateSpec("north-dakota", "nd", "North Dakota", (-104.0489, 45.9351, -96.5545, 49.0006)),
    UsStateSpec("ohio", "oh", "Ohio", (-84.8203, 38.4032, -80.5187, 42.3271)),
    UsStateSpec("oklahoma", "ok", "Oklahoma", (-103.0026, 33.6158, -94.4307, 37.0023)),
    UsStateSpec("oregon", "or", "Oregon", (-124.7035, 41.9918, -116.4633, 46.2920)),
    UsStateSpec("pennsylvania", "pa", "Pennsylvania", (-80.5199, 39.7198, -74.6895, 42.5161)),
    UsStateSpec("rhode-island", "ri", "Rhode Island", (-71.9072, 41.1463, -71.0886, 42.0188)),
    UsStateSpec("south-carolina", "sc", "South Carolina", (-83.3539, 32.0335, -78.4993, 35.2154)),
    UsStateSpec("south-dakota", "sd", "South Dakota", (-104.0577, 42.4796, -96.4366, 45.9455)),
    UsStateSpec("tennessee", "tn", "Tennessee", (-90.3103, 34.9829, -81.6469, 36.6781)),
    UsStateSpec("texas", "tx", "Texas", (-106.6456, 25.8374, -93.5083, 36.5007)),
    UsStateSpec("utah", "ut", "Utah", (-114.0530, 36.9979, -109.0411, 42.0016)),
    UsStateSpec("vermont", "vt", "Vermont", (-73.4377, 42.7269, -71.4646, 45.0167)),
    UsStateSpec("virginia", "va", "Virginia", (-83.6754, 36.5407, -75.1664, 39.4660)),
    UsStateSpec("washington", "wa", "Washington", (-124.8489, 45.5435, -116.9156, 49.0025)),
    UsStateSpec("west-virginia", "wv", "West Virginia", (-82.6447, 37.2015, -77.7195, 40.6388)),
    UsStateSpec("wisconsin", "wi", "Wisconsin", (-92.8894, 42.4919, -86.2495, 47.3098)),
    UsStateSpec("wyoming", "wy", "Wyoming", (-111.0569, 40.9947, -104.0522, 45.0059)),
)

_STATE_BY_KEY: dict[str, UsStateSpec] = {}
for _st in US_STATES:
    _STATE_BY_KEY[_st.slug] = _st
    _STATE_BY_KEY[_st.abbr] = _st
    _STATE_BY_KEY[_st.slug.replace("-", "_")] = _st
    _STATE_BY_KEY[_st.title.lower()] = _st


def resolve_state_spec(name: str) -> UsStateSpec:
    """Resolve a US state by slug (`utah`, `north-carolina`), abbreviation (`ut`, `nc`), or title."""
    key = name.strip().lower().replace("_", "-")
    spec = _STATE_BY_KEY.get(key) or _STATE_BY_KEY.get(name.strip().lower())
    if spec is None:
        raise ValueError(
            f"Unknown US state {name!r}. Pass a state slug (e.g. 'utah', 'north-carolina') "
            f"or 2-letter abbreviation (e.g. 'ut', 'nc'). Use --list-states to view all 51."
        )
    return spec


def geofabrik_pbf_url(state: UsStateSpec) -> str:
    return f"{GEOFABRIK_US_BASE_URL}/{state.slug}-latest.osm.pbf"


def geofabrik_poly_url(state: UsStateSpec) -> str:
    return f"{GEOFABRIK_US_BASE_URL}/{state.slug}.poly"


def sanitize_osm_poly_for_bounds(
    poly_text: str,
    bounds: tuple[float, float, float, float],
) -> str:
    """Filter out disconnected Osmosis `.poly` rings wholly outside `bounds` (e.g. Alaska antimeridian Ring 2)."""
    w, s, e, n = bounds
    lines = poly_text.splitlines()
    if len(lines) < 4:
        return poly_text
    header = lines[0].strip() or "none"
    kept_rings: list[tuple[str, list[str]]] = []
    idx = 1
    while idx < len(lines):
        ring_name = lines[idx].strip()
        idx += 1
        if not ring_name or ring_name == "END":
            continue
        coords: list[str] = []
        lons: list[float] = []
        lats: list[float] = []
        while idx < len(lines):
            raw = lines[idx]
            idx += 1
            stripped = raw.strip()
            if stripped == "END":
                break
            if not stripped:
                continue
            parts = stripped.split()
            if len(parts) == 2:
                try:
                    lon, lat = float(parts[0]), float(parts[1])
                    lons.append(lon)
                    lats.append(lat)
                except ValueError:
                    pass
            coords.append(raw)
        if not coords:
            continue
        if lons and lats:
            r_min_lon, r_max_lon = min(lons), max(lons)
            r_min_lat, r_max_lat = min(lats), max(lats)
            intersects = not (r_max_lon < w or r_min_lon > e or r_max_lat < s or r_min_lat > n)
            if not intersects:
                continue
        kept_rings.append((ring_name, coords))

    if not kept_rings:
        return poly_text

    out_lines = [header]
    for ring_name, coords in kept_rings:
        out_lines.append(ring_name)
        out_lines.extend(coords)
        out_lines.append("END")
    out_lines.append("END")
    return "\n".join(out_lines) + "\n"


def default_output_filename(state: UsStateSpec, version_tag: str) -> str:
    tag = version_tag.strip()
    return f"nosignal_streets_us_{state.abbr}_{tag}.zim"


class _RawBytesItem(Item):
    """Minimal libzim writer item with explicit `Hint.COMPRESS = 0` for HTTP 206 byte-range slicing."""

    def __init__(
        self,
        path: str,
        data: bytes,
        mimetype: str,
        *,
        title: str = "",
        front: bool = False,
    ) -> None:
        super().__init__()
        self._path = path
        self._data = data
        self._mimetype = mimetype
        self._title = title
        self._front = front

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> Any:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {
            Hint.FRONT_ARTICLE: 1 if self._front else 0,
            Hint.COMPRESS: 0,
        }


def _ensure_gzipped_pbf(tile_data: bytes) -> bytes:
    """Ensure every stored `.pbf` blob is individually gzip-compressed (`0x1f 0x8b`)."""
    if tile_data[:2] == _GZIP_MAGIC:
        return tile_data
    return gzip.compress(tile_data, compresslevel=6, mtime=0)


def _read_mbtiles_metadata(conn: sqlite3.Connection) -> dict[str, str]:
    cur = conn.cursor()
    try:
        rows = cur.execute("SELECT name, value FROM metadata").fetchall()
    except sqlite3.Error:
        return {}
    return {str(k): str(v) for k, v in rows if k is not None and v is not None}


def _fmt_coord(val: float) -> str:
    txt = f"{val:.6f}".rstrip("0").rstrip(".")
    return "0" if txt in ("", "-0") else txt


def format_planetiler_bounds(bounds: tuple[float, float, float, float]) -> str:
    """Format validated non-wrapping `[west, south, east, north]` bounds for Planetiler `--bounds=`."""
    w, s, e, n = bounds
    if not (-180.0 <= w < e <= 180.0 and -90.0 <= s < n <= 90.0):
        raise ValueError(f"Invalid non-wrapping bounds {bounds!r}; expected -180<=w<e<=180, -90<=s<n<=90")
    return ",".join(_fmt_coord(v) for v in (w, s, e, n))


def check_streetzim_sanity(
    tile_count: int,
    idx_size_bytes: int,
    *,
    state: UsStateSpec,
    warn_tile_count: int = DEFAULT_WARN_TILE_COUNT,
    warn_idx_bytes: int = DEFAULT_WARN_IDX_BYTES,
    max_idx_bytes: int | None = None,
) -> list[str]:
    """Emit loud stderr warnings when tile count or `.zim.idx` size suggests antimeridian wrap/bloat."""
    warnings: list[str] = []
    if tile_count > warn_tile_count:
        warnings.append(
            f"SANITY WARNING [{state.abbr}]: tile_count={tile_count:,} exceeds {warn_tile_count:,} "
            f"(possible antimeridian/ocean wrap — verify Planetiler --bounds={format_planetiler_bounds(state.bounds)})."
        )
    if idx_size_bytes > warn_idx_bytes:
        idx_mib = idx_size_bytes / (1024 * 1024)
        warn_mib = warn_idx_bytes / (1024 * 1024)
        warnings.append(
            f"SANITY WARNING [{state.abbr}]: .zim.idx size={idx_mib:.1f} MiB ({idx_size_bytes:,} B) "
            f"exceeds {warn_mib:.0f} MiB (expected <=10 MiB even for TX/CA — check --bounds clipping)."
        )
    for msg in warnings:
        print(f"WARNING: {msg}", file=sys.stderr, flush=True)
    if max_idx_bytes is not None and idx_size_bytes > max_idx_bytes:
        raise RuntimeError(
            f".zim.idx size {idx_size_bytes:,} B exceeds --max-idx-mb limit {max_idx_bytes:,} B for {state.slug}"
        )
    return warnings


def _parse_mbtiles_bounds(meta: dict[str, str], fallback: tuple[float, float, float, float]) -> list[float]:
    raw = meta.get("bounds", "").strip()
    if raw:
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) == 4:
            try:
                vals = [float(p) for p in parts]
                fallback_span = fallback[2] - fallback[0]
                if (
                    -180.0 <= vals[0] < vals[2] <= 180.0
                    and -90.0 <= vals[1] < vals[3] <= 90.0
                    and not (vals[2] - vals[0] > 180.0 and fallback_span <= 180.0)
                ):
                    return [round(v, 6) for v in vals]
            except ValueError:
                pass
    return [round(v, 6) for v in fallback]


def pack_mbtiles_to_streetzim(
    mbtiles_path: Path,
    output_zim_path: Path,
    *,
    state: UsStateSpec,
    version_tag: str | None = None,
    max_zoom: int | None = None,
    build_date: str | None = None,
    cluster_size_bytes: int = 2 * 1024 * 1024,
    deduplicate_tiles: bool = True,
    warn_tile_count: int = DEFAULT_WARN_TILE_COUNT,
    warn_idx_bytes: int = DEFAULT_WARN_IDX_BYTES,
    max_idx_bytes: int | None = None,
) -> dict[str, Any]:
    """Pack an OpenMapTiles `.mbtiles` into an uncompressed-cluster StreetZIM `.zim` + `.zim.idx`.

    - Converts MBTiles TMS `tile_row` to XYZ `y = (1 << z) - 1 - tile_row`.
    - Stores individually gzipped `.pbf` blobs at `tiles/{z}/{x}/{y}.pbf` inside `Compression.none`
      openZIM clusters so HTTP `206` byte-range slicing (`NSMSLIC1`) works natively.
    - Emits `map-config.json` with `layerKind: "streets"`, `schema: "openmaptiles"`, `dataOnly: true`,
      and strictly clean `ODbL 1.0` + `CC-BY 4.0` OpenMapTiles licensing (zero NC satellite assets).
    - Builds and validates the companion `.zim.idx` via `build_zim_spatial_index()`.
    """
    mbtiles_path = Path(mbtiles_path)
    if not mbtiles_path.is_file():
        raise FileNotFoundError(f"MBTiles file not found: {mbtiles_path}")

    output_zim_path = Path(output_zim_path)
    output_zim_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zim_path = output_zim_path.with_name(f".{output_zim_path.name}.tmp")
    idx_path = Path(f"{output_zim_path}.idx")

    now_utc = datetime.now(timezone.utc)
    iso_date = build_date or now_utc.strftime("%Y-%m-%d")
    resolved_tag = version_tag or now_utc.strftime("%Y-%m")

    conn = sqlite3.connect(f"file:{mbtiles_path}?mode=ro", uri=True)
    try:
        mb_meta = _read_mbtiles_metadata(conn)
        bounds = _parse_mbtiles_bounds(mb_meta, state.bounds)
        cur = conn.cursor()
        z_row = cur.execute("SELECT MIN(zoom_level), MAX(zoom_level), COUNT(*) FROM tiles").fetchone()
        if not z_row or not z_row[2]:
            raise ValueError(f"MBTiles archive contains 0 tiles: {mbtiles_path}")
        db_min_z = int(z_row[0])
        db_max_z = int(z_row[1])
        effective_max_z = min(db_max_z, int(max_zoom)) if max_zoom is not None else db_max_z

        center = [
            round((bounds[0] + bounds[2]) / 2.0, 5),
            round((bounds[1] + bounds[3]) / 2.0, 5),
        ]
        zim_name = f"nosignal_streets_us_{state.abbr}"
        zim_title = f"OSM Streets & Waterways — {state.title}"
        zim_desc = (
            f"Offline OpenStreetMap streets, roads, rivers, creeks, lakes, labels & 3D buildings "
            f"for {state.title} (z{db_min_z}–z{effective_max_z}, vector-only, ODbL 1.0)."
        )

        map_config: dict[str, Any] = {
            "schema": "openmaptiles",
            "layerKind": "streets",
            "layerType": "streets",
            "project": "streetzim",
            "region": f"us_{state.abbr}",
            "state": state.slug,
            "stateAbbr": state.abbr.upper(),
            "title": zim_title,
            "description": zim_desc,
            "bounds": bounds,
            "center": center,
            "minZoom": db_min_z,
            "maxZoom": effective_max_z,
            "vectorMaxZoom": effective_max_z,
            "tileEncoding": "gzip",
            "tileFormat": "pbf",
            "dataOnly": True,
            "versionTag": resolved_tag,
            "buildDate": iso_date,
            "generator": "nosignalmaps-streetzim-state/1.0 (planetiler+openmaptiles)",
            "license": STREETZIM_LICENSE,
            "attribution": STREETZIM_ATTRIBUTION,
            "sources": {
                "streets": "tiles/{z}/{x}/{y}.pbf",
                "vector": "tiles/{z}/{x}/{y}.pbf",
            },
        }
        if mb_meta.get("json"):
            try:
                vector_meta = json.loads(mb_meta["json"])
                if isinstance(vector_meta, dict) and isinstance(vector_meta.get("vector_layers"), list):
                    map_config["vectorLayers"] = [
                        str(layer.get("id"))
                        for layer in vector_meta["vector_layers"]
                        if isinstance(layer, dict) and layer.get("id")
                    ]
            except json.JSONDecodeError:
                pass

        stub_html = build_data_only_stub_html(
            "streetzim",
            zim_title,
            f"us_{state.abbr}",
            bounds,
            extra_summary=(
                f"Vector-only OpenMapTiles MVT z{db_min_z}–z{effective_max_z} · {STREETZIM_ATTRIBUTION}"
            ),
        )

        if tmp_zim_path.exists():
            tmp_zim_path.unlink()

        unique_blobs = 0
        dedup_redirects = 0
        total_tiles = 0
        total_pbf_bytes = 0
        seen_hashes: dict[bytes, str] = {}

        try:
            with (
                Creator(tmp_zim_path)
                .config_compression(Compression.none)
                .config_clustersize(cluster_size_bytes)
                .config_indexing(False, "eng") as creator
            ):
                creator.set_mainpath("index.html")
                creator.add_metadata("Name", zim_name)
                creator.add_metadata("Title", zim_title[:60])
                creator.add_metadata("Description", zim_desc[:120])
                creator.add_metadata("Language", "eng")
                creator.add_metadata("Date", iso_date)
                creator.add_metadata("Creator", "OpenStreetMap contributors")
                creator.add_metadata("Publisher", "NoSignalMaps")
                creator.add_metadata("License", STREETZIM_LICENSE)
                creator.add_metadata("Scraper", "nosignalmaps-streetzim-state/1.0")
                creator.add_metadata("Tags", "maps;osm;streets;waterways;offline;_pictures:no;_ftindex:no")
                try:
                    creator.add_illustration(48, generate_illustration_48x48())
                except Exception:
                    pass

                creator.add_item(
                    _RawBytesItem(
                        "index.html",
                        stub_html.encode("utf-8"),
                        "text/html",
                        title=zim_title,
                        front=True,
                    )
                )
                creator.add_item(
                    _RawBytesItem(
                        "map-config.json",
                        json.dumps(map_config, indent=2).encode("utf-8"),
                        "application/json",
                    )
                )

                query = (
                    "SELECT zoom_level, tile_column, tile_row, tile_data "
                    "FROM tiles WHERE zoom_level <= ? "
                    "ORDER BY zoom_level, tile_column, tile_row"
                )
                for z_val, x_val, tms_y_val, raw_blob in cur.execute(query, (effective_max_z,)):
                    if not raw_blob:
                        continue
                    z = int(z_val)
                    x = int(x_val)
                    y_xyz = (1 << z) - 1 - int(tms_y_val)
                    gz_blob = _ensure_gzipped_pbf(bytes(raw_blob))
                    tile_path = f"tiles/{z}/{x}/{y_xyz}.pbf"
                    total_tiles += 1

                    if deduplicate_tiles:
                        digest = hashlib.blake2b(gz_blob, digest_size=16).digest()
                        first_path = seen_hashes.get(digest)
                        if first_path is not None:
                            creator.add_redirection(tile_path, "", first_path, {Hint.FRONT_ARTICLE: 0})
                            dedup_redirects += 1
                            continue
                        seen_hashes[digest] = tile_path

                    creator.add_item(
                        _RawBytesItem(tile_path, gz_blob, "application/x-protobuf")
                    )
                    unique_blobs += 1
                    total_pbf_bytes += len(gz_blob)
        except Exception:
            if tmp_zim_path.exists():
                tmp_zim_path.unlink(missing_ok=True)
            raise

        os.replace(tmp_zim_path, output_zim_path)
    finally:
        conn.close()

    idx_payload = build_zim_spatial_index(output_zim_path, idx_path)
    if not idx_payload.get("range_sliceable"):
        raise RuntimeError(
            f"Generated ZIM is not range_sliceable: {idx_payload.get('range_slicing_warning')}"
        )
    if idx_payload.get("layer_kind") != "streets":
        raise RuntimeError(f"Expected layer_kind='streets', got {idx_payload.get('layer_kind')!r}")

    idx_size_bytes = idx_path.stat().st_size
    sanity_warnings = check_streetzim_sanity(
        total_tiles,
        idx_size_bytes,
        state=state,
        warn_tile_count=warn_tile_count,
        warn_idx_bytes=warn_idx_bytes,
        max_idx_bytes=max_idx_bytes,
    )

    result: dict[str, Any] = {
        "state": state.slug,
        "abbr": state.abbr,
        "zim_path": str(output_zim_path),
        "idx_path": str(idx_path),
        "zim_size_bytes": output_zim_path.stat().st_size,
        "idx_size_bytes": idx_size_bytes,
        "tile_count": total_tiles,
        "unique_blobs": unique_blobs,
        "dedup_redirects": dedup_redirects,
        "pbf_bytes": total_pbf_bytes,
        "bounds": idx_payload["bounds"],
        "layer_kind": idx_payload["layer_kind"],
        "range_sliceable": idx_payload["range_sliceable"],
        "sha256": idx_payload["sha256"],
    }
    if sanity_warnings:
        result["sanity_warnings"] = sanity_warnings
    return result


def download_geofabrik_pbf(
    state: UsStateSpec,
    dest_path: Path,
    *,
    force: bool = False,
) -> Path:
    """Download a fresh Geofabrik US state `.osm.pbf` extract atomically."""
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.is_file() and dest_path.stat().st_size > 0 and not force:
        return dest_path

    url = geofabrik_pbf_url(state)
    tmp_path = dest_path.with_name(f".{dest_path.name}.part")
    curl_bin = shutil.which("curl")
    if curl_bin:
        cmd = [curl_bin, "-fSL", "--retry", "3", "--retry-delay", "2", "-o", str(tmp_path), url]
        subprocess.run(cmd, check=True)
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "NoSignalMaps-StreetZIM-Builder/1.0"})
        with urllib.request.urlopen(req, timeout=300) as resp, tmp_path.open("wb") as out:
            shutil.copyfileobj(resp, out, length=1024 * 1024)
    os.replace(tmp_path, dest_path)
    return dest_path


def download_geofabrik_poly(
    state: UsStateSpec,
    dest_path: Path,
    *,
    force: bool = False,
    clip_to_bounds: bool = True,
) -> Path:
    """Download a Geofabrik Osmosis `.poly` boundary file atomically (clipping antimeridian-wrapping rings)."""
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.is_file() and dest_path.stat().st_size > 0 and not force:
        return dest_path

    url = geofabrik_poly_url(state)
    tmp_path = dest_path.with_name(f".{dest_path.name}.part")
    curl_bin = shutil.which("curl")
    if curl_bin:
        cmd = [curl_bin, "-fSL", "--retry", "3", "--retry-delay", "2", "-o", str(tmp_path), url]
        subprocess.run(cmd, check=True)
        raw_text = tmp_path.read_text(encoding="utf-8")
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "NoSignalMaps-StreetZIM-Builder/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw_text = resp.read().decode("utf-8")

    final_text = sanitize_osm_poly_for_bounds(raw_text, state.bounds) if clip_to_bounds else raw_text
    tmp_path.write_text(final_text, encoding="utf-8")
    os.replace(tmp_path, dest_path)
    return dest_path


def build_planetiler_docker_command(
    *,
    work_dir: Path,
    pbf_filename: str,
    mbtiles_filename: str,
    bounds: tuple[float, float, float, float] | None = None,
    polygon_path: Path | None = None,
    skip_filled_tiles: bool = False,
    max_zoom: int = 14,
    java_xmx: str = "32g",
    planetiler_image: str = DEFAULT_PLANETILER_IMAGE,
) -> list[str]:
    """Construct the containerized Planetiler command compiling OpenMapTiles z0–z14 MVT."""
    resolved_work = work_dir.resolve()
    extra_mounts: list[str] = []
    polygon_arg: str | None = None
    if polygon_path is not None:
        resolved_poly = Path(polygon_path).resolve()
        try:
            rel = resolved_poly.relative_to(resolved_work)
            polygon_arg = f"--polygon=/data/{rel.as_posix()}"
        except ValueError:
            container_poly = f"/data/{resolved_poly.name}"
            extra_mounts.extend(["-v", f"{resolved_poly}:{container_poly}:ro"])
            polygon_arg = f"--polygon={container_poly}"

    cmd = [
        "docker",
        "run",
        "--rm",
        "-e",
        f"JAVA_TOOL_OPTIONS=-Xmx{java_xmx}",
        "-v",
        f"{resolved_work}:/data",
        *extra_mounts,
        planetiler_image,
        f"--osm-path=/data/{pbf_filename}",
        f"--output=/data/{mbtiles_filename}",
        "--download",
        "--download-dir=/data/sources",
        "--force",
        f"--maxzoom={max_zoom}",
    ]
    if bounds is not None:
        cmd.append(f"--bounds={format_planetiler_bounds(bounds)}")
    if polygon_arg is not None:
        cmd.append(polygon_arg)
    if skip_filled_tiles:
        cmd.append("--skip-filled-tiles")
    return cmd


def build_state_streetzim(
    state: UsStateSpec,
    *,
    output_dir: Path,
    work_dir: Path,
    version_tag: str,
    max_zoom: int = 14,
    java_xmx: str = "32g",
    planetiler_image: str = DEFAULT_PLANETILER_IMAGE,
    mbtiles_override: Path | None = None,
    polygon_path: Path | None = None,
    fetch_polygon: bool = False,
    skip_filled_tiles: bool = False,
    skip_download: bool = False,
    keep_mbtiles: bool = False,
    max_idx_bytes: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """End-to-end state build: Geofabrik PBF -> Planetiler `.mbtiles` -> `.zim` + `.zim.idx`."""
    output_dir = Path(output_dir)
    work_dir = Path(work_dir)
    out_zim = output_dir / default_output_filename(state, version_tag)
    pbf_name = f"{state.slug}-latest.osm.pbf"
    mbtiles_name = f"{state.slug}-openmaptiles.mbtiles"
    pbf_path = work_dir / pbf_name
    mbtiles_path = Path(mbtiles_override) if mbtiles_override is not None else (work_dir / mbtiles_name)
    resolved_polygon_path = (
        Path(polygon_path)
        if polygon_path is not None
        else ((work_dir / f"{state.slug}.poly") if fetch_polygon else None)
    )

    docker_cmd = build_planetiler_docker_command(
        work_dir=work_dir,
        pbf_filename=pbf_name,
        mbtiles_filename=mbtiles_name,
        bounds=state.bounds,
        polygon_path=resolved_polygon_path,
        skip_filled_tiles=skip_filled_tiles,
        max_zoom=max_zoom,
        java_xmx=java_xmx,
        planetiler_image=planetiler_image,
    )

    if dry_run:
        plan: dict[str, Any] = {
            "dry_run": True,
            "state": state.slug,
            "abbr": state.abbr,
            "bounds": list(state.bounds),
            "geofabrik_url": geofabrik_pbf_url(state),
            "pbf_path": str(pbf_path),
            "mbtiles_path": str(mbtiles_path),
            "output_zim": str(out_zim),
            "output_idx": f"{out_zim}.idx",
            "planetiler_cmd": docker_cmd,
        }
        if resolved_polygon_path is not None:
            plan["polygon_path"] = str(resolved_polygon_path)
            if fetch_polygon and polygon_path is None:
                plan["polygon_url"] = geofabrik_poly_url(state)
        return plan

    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    if mbtiles_override is None:
        if not skip_download:
            download_geofabrik_pbf(state, pbf_path)
        elif not pbf_path.is_file():
            raise FileNotFoundError(f"--skip-download set, but PBF does not exist: {pbf_path}")
        if resolved_polygon_path is not None:
            if polygon_path is not None:
                if not resolved_polygon_path.is_file():
                    raise FileNotFoundError(f"--polygon file does not exist: {resolved_polygon_path}")
            elif fetch_polygon:
                download_geofabrik_poly(state, resolved_polygon_path)
        subprocess.run(docker_cmd, check=True)

    summary = pack_mbtiles_to_streetzim(
        mbtiles_path,
        out_zim,
        state=state,
        version_tag=version_tag,
        max_zoom=max_zoom,
        max_idx_bytes=max_idx_bytes,
    )

    if mbtiles_override is None and not keep_mbtiles and mbtiles_path.exists():
        mbtiles_path.unlink(missing_ok=True)

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build fresh per-state OpenMapTiles StreetZIM (.zim + .zim.idx) from Geofabrik OSM."
    )
    target_grp = parser.add_mutually_exclusive_group()
    target_grp.add_argument(
        "--state",
        action="append",
        dest="states",
        help="US state slug or 2-letter abbr (repeatable, e.g. --state utah --state co).",
    )
    target_grp.add_argument(
        "--all-us",
        action="store_true",
        help="Build all 50 US states + DC sequentially.",
    )
    target_grp.add_argument(
        "--list-states",
        action="store_true",
        help="List all 51 supported US state slugs/abbreviations and exit.",
    )
    parser.add_argument(
        "--mbtiles",
        type=Path,
        default=None,
        help="Pack an existing Planetiler OpenMapTiles .mbtiles (skips Geofabrik + Docker; requires single --state).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("./dist/streets"),
        help="Directory to write nosignal_streets_us_<abbr>_YYYY-MM.zim and .zim.idx (default: ./dist/streets).",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=Path("./work/streetzim"),
        help="Working cache directory for Geofabrik PBFs, Planetiler natural-earth/lake data, and temp .mbtiles.",
    )
    parser.add_argument(
        "--version-tag",
        default=datetime.now(timezone.utc).strftime("%Y-%m"),
        help="Release version tag embedded in filename & map-config.json (default: current UTC YYYY-MM).",
    )
    parser.add_argument(
        "--maxzoom",
        type=int,
        default=14,
        help="Maximum OpenMapTiles vector zoom level (default: 14).",
    )
    parser.add_argument(
        "--java-xmx",
        default="32g",
        help="JVM max heap passed to Planetiler Docker (default: 32g).",
    )
    parser.add_argument(
        "--planetiler-image",
        default=DEFAULT_PLANETILER_IMAGE,
        help=f"Planetiler container image (default: {DEFAULT_PLANETILER_IMAGE}).",
    )
    parser.add_argument(
        "--polygon",
        type=Path,
        default=None,
        help="Path to an Osmosis .poly file passed to Planetiler --polygon= (requires single --state).",
    )
    parser.add_argument(
        "--fetch-polygon",
        action="store_true",
        help="Download Geofabrik <state>.poly into --work-dir (clipping antimeridian rings) and pass --polygon= to Planetiler.",
    )
    parser.add_argument(
        "--skip-filled-tiles",
        action="store_true",
        help="Pass --skip-filled-tiles to Planetiler to drop pure polygon-fill tiles (e.g. open Bering Sea ocean tiles in Alaska).",
    )
    parser.add_argument(
        "--skip-download",
        action="store_true",
        help="Reuse existing <state>-latest.osm.pbf in --work-dir without downloading.",
    )
    parser.add_argument(
        "--keep-mbtiles",
        action="store_true",
        help="Keep intermediate Planetiler .mbtiles files in --work-dir after packing.",
    )
    parser.add_argument(
        "--max-idx-mb",
        type=float,
        default=None,
        help="Optional hard fail-safe limit for .zim.idx size in MiB (raises if exceeded; warnings always fire above 32 MiB).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned URLs, Docker commands, and output paths as JSON without executing.",
    )

    args = parser.parse_args(argv)

    if args.list_states:
        for st in US_STATES:
            print(f"{st.abbr:2s}  {st.slug:22s}  {st.title}")
        return 0

    if args.all_us:
        selected = list(US_STATES)
    elif args.states:
        selected = [resolve_state_spec(s) for s in args.states]
    else:
        parser.error("Specify --state <name>, --all-us, or --list-states.")

    if args.mbtiles is not None and len(selected) != 1:
        parser.error("--mbtiles requires exactly one --state.")
    if args.polygon is not None and len(selected) != 1:
        parser.error("--polygon requires exactly one --state.")

    max_idx_bytes = int(args.max_idx_mb * 1024 * 1024) if args.max_idx_mb is not None else None

    results: list[dict[str, Any]] = []
    for st in selected:
        res = build_state_streetzim(
            st,
            output_dir=args.output_dir,
            work_dir=args.work_dir,
            version_tag=args.version_tag,
            max_zoom=args.maxzoom,
            java_xmx=args.java_xmx,
            planetiler_image=args.planetiler_image,
            mbtiles_override=args.mbtiles,
            polygon_path=args.polygon,
            fetch_polygon=args.fetch_polygon,
            skip_filled_tiles=args.skip_filled_tiles,
            skip_download=args.skip_download,
            keep_mbtiles=args.keep_mbtiles,
            max_idx_bytes=max_idx_bytes,
            dry_run=args.dry_run,
        )
        results.append(res)

    print(json.dumps(results[0] if len(results) == 1 else results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
