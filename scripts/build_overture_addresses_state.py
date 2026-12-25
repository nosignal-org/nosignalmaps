#!/usr/bin/env python3
"""Build per-state offline Overture Maps Addresses `.zim` packs (`CDLA-Permissive-2.0`).

Pipeline (strictly CDLA-Permissive-2.0 — zero ODbL or non-commercial license taint):
  1. Query Overture Maps GeoParquet (`theme=addresses/type=address/*.parquet`) via DuckDB
     (`httpfs` + `spatial` + Parquet bbox row-group pushdown) or a local `--input-parquet`
     file, clipped strictly to `UsStateSpec.bounds`, `country='US'`, and state code.
  2. Normalize street names (canonical USPS street types & directionals) and build a
     compact, adaptive prefix-sharded lookup index (`addresses/shards/{prefix}.json`,
     `addresses/postcodes/{zip5}.json`, `addresses/manifest.json`) enabling < 5 ms
     single-entry offline lookups such as `"123 Main St, Moab, UT"`.
  3. Pack into a `--data-only` `nosignal_addresses_us_<abbr>_<YYYY-MM>.zim` archive with
     `map-config.json` (`layerKind: "addresses"`, `project: "addresses"`,
     `license: "CDLA-Permissive-2.0"`).

Examples:
  # Utah pilot against public Overture Maps S3 (auto-discovers latest release)
  python3 scripts/build_overture_addresses_state.py --state utah --output-dir ./dist/addresses --threads 32

  # All 50 US states + DC
  python3 scripts/build_overture_addresses_state.py --all-us --output-dir ./dist/addresses --threads 32

  # Offline build from a local GeoParquet extract
  python3 scripts/build_overture_addresses_state.py --state utah --input-parquet ./utah_addresses.parquet --output-dir ./dist/addresses
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

# Allow direct execution (`python3 scripts/build_overture_addresses_state.py`) from any CWD.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from libzim.reader import Archive
from libzim.writer import Compression, Creator, Hint, Item, StringProvider

from build_streetzim_state import US_STATES, UsStateSpec, resolve_state_spec
from terrazim.fetch.pois_overture import (
    OVERTURE_DEFAULT_RELEASE,
    OVERTURE_S3_BUCKET,
    discover_latest_overture_release,
)
from terrazim.zim.pack import generate_illustration_48x48
from terrazim.zim.viewer_pack import build_data_only_stub_html

ADDRESSES_LICENSE_ID = "CDLA-Permissive-2.0"
ADDRESSES_ATTRIBUTION = "Overture Maps Foundation (CDLA-Permissive-2.0)"
ADDRESSES_SCHEMA_V1 = "nosignal.addresses.v1"
ADDRESSES_INDEX_SCHEMA_V1 = "nosignal.addresses.index.v1"

DEFAULT_MAX_SHARD_RECORDS = 8_000
DEFAULT_SUBSHARD_LEN = 3

_DIRECTIONALS: dict[str, str] = {
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
    "northeast": "ne",
    "northwest": "nw",
    "southeast": "se",
    "southwest": "sw",
    "n": "n",
    "s": "s",
    "e": "e",
    "w": "w",
    "ne": "ne",
    "nw": "nw",
    "se": "se",
    "sw": "sw",
}

_STREET_SUFFIXES: dict[str, str] = {
    "street": "st",
    "str": "st",
    "st": "st",
    "avenue": "ave",
    "av": "ave",
    "ave": "ave",
    "boulevard": "blvd",
    "blvd": "blvd",
    "road": "rd",
    "rd": "rd",
    "drive": "dr",
    "drv": "dr",
    "dr": "dr",
    "lane": "ln",
    "ln": "ln",
    "court": "ct",
    "ct": "ct",
    "circle": "cir",
    "cir": "cir",
    "place": "pl",
    "pl": "pl",
    "trail": "trl",
    "trl": "trl",
    "parkway": "pkwy",
    "pkwy": "pkwy",
    "highway": "hwy",
    "hwy": "hwy",
    "terrace": "ter",
    "ter": "ter",
    "way": "way",
    "loop": "loop",
    "route": "rte",
    "rte": "rte",
    "canyon": "cyn",
    "cyn": "cyn",
}

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_ZIP5_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
_HOUSE_NUM_RE = re.compile(r"^(\d+[a-zA-Z0-9/-]*)\s+(.+)$")
_STATE_ABBR_SET = frozenset(st.abbr.lower() for st in US_STATES)
_DISALLOWED_SOURCE_TOKENS = ("odbl", "cc-by-nc", "cc by-nc", "non-commercial", "openstreetmap")


@dataclass(frozen=True)
class AddressRecord:
    number: str
    street: str
    city: str
    state: str
    postcode: str
    lat: float
    lon: float
    unit: str = ""


def overture_addresses_s3_glob(release: str | None = None) -> str:
    """Return the Overture Maps public S3 GeoParquet glob for the `addresses` theme."""
    rel = release or OVERTURE_DEFAULT_RELEASE
    return f"s3://{OVERTURE_S3_BUCKET}/release/{rel}/theme=addresses/type=address/*.parquet"


def default_addresses_filename(state: UsStateSpec, version_tag: str) -> str:
    tag = version_tag.strip()
    return f"nosignal_addresses_us_{state.abbr}_{tag}.zim"


def normalize_text(text: str) -> str:
    cleaned = _NON_ALNUM_RE.sub(" ", (text or "").lower())
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


def normalize_street_name(street: str) -> str:
    """Normalize a street name using canonical USPS directionals & street suffixes."""
    norm = normalize_text(street)
    if not norm:
        return ""
    tokens = norm.split(" ")
    out: list[str] = []
    for idx, tok in enumerate(tokens):
        if idx == 0 and len(tokens) > 1 and tok in _DIRECTIONALS:
            out.append(_DIRECTIONALS[tok])
        elif idx == len(tokens) - 1 and len(tokens) > 1 and tok in _STREET_SUFFIXES:
            out.append(_STREET_SUFFIXES[tok])
        elif idx == len(tokens) - 1 and len(tokens) > 2 and tok in _DIRECTIONALS:
            out.append(_DIRECTIONALS[tok])
        elif idx == len(tokens) - 2 and len(tokens) > 2 and tok in _STREET_SUFFIXES:
            out.append(_STREET_SUFFIXES[tok])
        else:
            out.append(tok)
    return " ".join(out)


def core_street_token(norm_street: str) -> str:
    """Return the primary sortable street key, ignoring a leading directional when followed by a name."""
    if not norm_street:
        return ""
    tokens = norm_street.split(" ")
    if len(tokens) >= 2 and tokens[0] in _DIRECTIONALS:
        tokens = tokens[1:]
    joined = "".join(tokens)
    return re.sub(r"[^a-z0-9]", "", joined)


def street_shard_prefix(
    norm_street: str,
    *,
    prefix_len: int = 2,
    subsharded_prefixes: set[str] | frozenset[str] = frozenset(),
    subshard_len: int = DEFAULT_SUBSHARD_LEN,
) -> str:
    """Compute the shard filename key (`[a-z0-9]{1,N}` or `_`) for a normalized street name."""
    core = core_street_token(norm_street)
    if not core:
        return "_"
    base = core[:prefix_len]
    if base in subsharded_prefixes:
        return core[:subshard_len]
    return base


def normalize_postcode(raw: Any) -> str:
    if raw is None:
        return ""
    s = str(raw).strip()
    m = _ZIP5_RE.search(s)
    if m:
        return m.group(1)
    digits = re.sub(r"\D+", "", s)
    return digits[:5] if len(digits) >= 5 else ""


def _extract_state_and_city(
    address_levels: Any,
    postal_city: Any,
) -> tuple[str, str]:
    """Extract `(state_token, city)` from Overture `address_levels` list + `postal_city`."""
    state_tok = ""
    city = str(postal_city).strip() if postal_city else ""
    if isinstance(address_levels, (list, tuple)):
        vals: list[str] = []
        for entry in address_levels:
            if isinstance(entry, dict):
                v = entry.get("value")
            else:
                v = entry
            if isinstance(v, str) and v.strip():
                vals.append(v.strip())
        if vals:
            # Overture US address_levels[0] is state (e.g. "UT" or "US-UT" or "Utah")
            state_tok = vals[0]
            if not city and len(vals) >= 2:
                city = vals[-1]
    elif isinstance(address_levels, str) and address_levels.strip():
        state_tok = address_levels.strip()
    return state_tok, city


def _state_token_matches(state_tok: str, state: UsStateSpec) -> bool:
    """Return True if `state_tok` is empty (rely on bounds) or matches `state`."""
    if not state_tok:
        return True
    norm = state_tok.strip().lower()
    if norm.startswith("us-"):
        norm = norm[3:]
    return norm in (state.abbr.lower(), state.slug.lower(), state.title.lower())


def _has_disallowed_license_source(sources_val: Any) -> bool:
    """Reject any record carrying ODbL / OpenStreetMap / NC markers (strict CDLA-Permissive-2.0)."""
    if not sources_val:
        return False
    blob = json.dumps(sources_val, default=str).lower()
    return any(tok in blob for tok in _DISALLOWED_SOURCE_TOKENS)


def query_overture_addresses_parquet(
    state: UsStateSpec,
    *,
    parquet_glob: str | None = None,
    release: str | None = None,
    threads: int | None = None,
    memory_limit_gb: int | None = None,
    limit: int | None = None,
) -> list[AddressRecord]:
    """Query local or S3 Overture Maps Addresses GeoParquet via DuckDB with spatial bbox pushdown."""
    import duckdb

    w, s, e, n = (float(v) for v in state.bounds)
    target = parquet_glob or overture_addresses_s3_glob(release)
    is_remote = target.startswith(("s3://", "http://", "https://"))

    con = duckdb.connect()
    try:
        num_threads = threads if threads and threads > 0 else (os.cpu_count() or 4)
        con.execute(f"PRAGMA threads={int(num_threads)};")
        if memory_limit_gb and memory_limit_gb > 0:
            con.execute(f"SET memory_limit='{int(memory_limit_gb)}GB';")

        if is_remote:
            try:
                con.execute("LOAD httpfs;")
            except Exception:
                con.execute("INSTALL httpfs; LOAD httpfs;")
            con.execute("SET s3_region='us-west-2';")
            con.execute("SET s3_access_key_id='';")
            con.execute("SET s3_secret_access_key='';")

        desc_rows = con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?, hive_partitioning=false) LIMIT 0",
            [target],
        ).fetchall()
        cols = {str(r[0]).lower(): str(r[1]) for r in desc_rows}

        if "street" not in cols:
            raise ValueError(f"Overture addresses parquet missing 'street' column: {sorted(cols)}")

        # Spatial column resolution (prefer Parquet bbox pushdown; fallback to geometry / lat+lon)
        if "bbox" in cols:
            lon_expr = "(bbox.xmin + bbox.xmax) * 0.5"
            lat_expr = "(bbox.ymin + bbox.ymax) * 0.5"
            where_spatial = "bbox.xmin <= ? AND bbox.xmax >= ? AND bbox.ymin <= ? AND bbox.ymax >= ?"
            spatial_params: list[Any] = [e, w, n, s]
        elif "geometry" in cols:
            try:
                con.execute("LOAD spatial;")
            except Exception:
                con.execute("INSTALL spatial; LOAD spatial;")
            geom_type = cols["geometry"].upper()
            g_expr = "ST_GeomFromWKB(geometry)" if "BLOB" in geom_type else "geometry"
            lon_expr = f"ST_X(ST_Centroid({g_expr}))"
            lat_expr = f"ST_Y(ST_Centroid({g_expr}))"
            where_spatial = (
                f"ST_X(ST_Centroid({g_expr})) BETWEEN ? AND ? "
                f"AND ST_Y(ST_Centroid({g_expr})) BETWEEN ? AND ?"
            )
            spatial_params = [w, e, s, n]
        elif "lon" in cols and "lat" in cols:
            lon_expr = "CAST(lon AS DOUBLE)"
            lat_expr = "CAST(lat AS DOUBLE)"
            where_spatial = "lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?"
            spatial_params = [w, e, s, n]
        else:
            raise ValueError(
                f"Overture addresses parquet missing spatial columns ('bbox', 'geometry', or 'lat'/'lon'): {sorted(cols)}"
            )

        num_expr = "COALESCE(CAST(number AS VARCHAR), '')" if "number" in cols else "''"
        unit_expr = "COALESCE(CAST(unit AS VARCHAR), '')" if "unit" in cols else "''"
        postcode_expr = "COALESCE(CAST(postcode AS VARCHAR), '')" if "postcode" in cols else "''"

        # Vectorized state & city extraction in DuckDB C++ (avoids millions of nested Python dicts)
        levels_type = cols.get("address_levels", "").upper()
        has_struct_levels = "address_levels" in cols and "STRUCT" in levels_type
        if has_struct_levels:
            state_tok_expr = "COALESCE(trim(CAST(address_levels[1].value AS VARCHAR)), '')"
            level_city_expr = (
                "CASE WHEN len(address_levels) >= 2 "
                "THEN COALESCE(trim(CAST(address_levels[len(address_levels)].value AS VARCHAR)), '') "
                "ELSE '' END"
            )
        elif "address_levels" in cols:
            state_tok_expr = "COALESCE(trim(CAST(address_levels[1] AS VARCHAR)), '')"
            level_city_expr = "''"
        elif "state" in cols:
            state_tok_expr = "COALESCE(trim(CAST(state AS VARCHAR)), '')"
            level_city_expr = "''"
        else:
            state_tok_expr = "''"
            level_city_expr = "''"

        if "postal_city" in cols:
            city_expr = f"COALESCE(NULLIF(trim(CAST(postal_city AS VARCHAR)), ''), {level_city_expr}, '')"
        elif "city" in cols:
            city_expr = f"COALESCE(NULLIF(trim(CAST(city AS VARCHAR)), ''), {level_city_expr}, '')"
        else:
            city_expr = level_city_expr

        country_clause = "AND UPPER(COALESCE(country, 'US')) = 'US'" if "country" in cols else ""
        # Vectorized license purity pushdown (zero ODbL / OSM / NC taint)
        license_clause = (
            "AND NOT regexp_matches(lower(COALESCE(CAST(sources AS VARCHAR), '')), "
            "'(odbl|cc-by-nc|cc by-nc|non-commercial|openstreetmap)')"
            if "sources" in cols
            else ""
        )
        state_clause = (
            f"AND ({state_tok_expr} = '' OR lower({state_tok_expr}) IN (?, ?, ?, ?))"
            if state_tok_expr != "''"
            else ""
        )
        state_params: list[Any] = (
            [state.abbr.lower(), f"us-{state.abbr.lower()}", state.slug.lower(), state.title.lower()]
            if state_clause
            else []
        )
        limit_clause = f"LIMIT {int(limit)}" if limit is not None and limit > 0 else ""

        sql = f"""
            SELECT
                {num_expr} AS house_number,
                street,
                {unit_expr} AS unit_val,
                {postcode_expr} AS postcode_val,
                {city_expr} AS city_val,
                {lon_expr} AS lon_val,
                {lat_expr} AS lat_val
            FROM read_parquet(?, hive_partitioning=false)
            WHERE {where_spatial}
              AND street IS NOT NULL
              AND length(trim(street)) > 0
              {country_clause}
              {state_clause}
              {license_clause}
            {limit_clause}
        """
        rows = con.execute(sql, [target, *spatial_params, *state_params]).fetchall()
    finally:
        con.close()

    records: list[AddressRecord] = []
    seen_keys: set[tuple[str, str, str, str, str]] = set()
    state_abbr_upper = state.abbr.upper()

    for house_num, street, unit_val, postcode_val, city_val, lon_val, lat_val in rows:
        if lon_val is None or lat_val is None:
            continue
        lon = float(lon_val)
        lat = float(lat_val)
        if not (w <= lon <= e and s <= lat <= n):
            continue

        street_clean = _MULTI_SPACE_RE.sub(" ", str(street).strip())
        if not street_clean:
            continue
        num_clean = _MULTI_SPACE_RE.sub(" ", str(house_num or "").strip())
        unit_clean = _MULTI_SPACE_RE.sub(" ", str(unit_val or "").strip())
        zip5 = normalize_postcode(postcode_val)
        city_clean = _MULTI_SPACE_RE.sub(" ", str(city_val or "").strip())

        dedup_key = (
            num_clean.lower(),
            normalize_street_name(street_clean),
            unit_clean.lower(),
            city_clean.lower(),
            zip5,
        )
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        records.append(
            AddressRecord(
                number=num_clean,
                street=street_clean,
                city=city_clean,
                state=state_abbr_upper,
                postcode=zip5,
                lat=round(lat, 6),
                lon=round(lon, 6),
                unit=unit_clean,
            )
        )

    return records


def build_prefix_shards(
    records: list[AddressRecord],
    *,
    max_shard_records: int = DEFAULT_MAX_SHARD_RECORDS,
    subshard_len: int = DEFAULT_SUBSHARD_LEN,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
    """Build compact adaptive prefix shards + postcode directory shards.

    Returns `(street_shards, postcode_shards, sorted_subsharded_prefixes)`.
    """
    # Pass 1: count 2-char bucket sizes to identify prefixes needing sub-sharding
    base_counts: dict[str, int] = defaultdict(int)
    norm_cache: list[tuple[str, AddressRecord]] = []
    for rec in records:
        ns = normalize_street_name(rec.street)
        norm_cache.append((ns, rec))
        p2 = street_shard_prefix(ns, prefix_len=2)
        base_counts[p2] += 1

    subsharded = sorted(
        p for p, cnt in base_counts.items() if p != "_" and cnt > max_shard_records
    )
    subsharded_set = set(subsharded)

    # Pass 2: group by shard -> (street, city, postcode) -> list of [number, unit, lat, lon]
    grouped: dict[str, dict[tuple[str, str, str], list[list[Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    pc_cities: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    pc_prefixes: dict[str, set[str]] = defaultdict(set)
    pc_coords: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])  # sum_lat, sum_lon, cnt

    for ns, rec in norm_cache:
        prefix = street_shard_prefix(
            ns,
            prefix_len=2,
            subsharded_prefixes=subsharded_set,
            subshard_len=subshard_len,
        )
        grouped[prefix][(rec.street, rec.city, rec.postcode)].append(
            [rec.number, rec.unit, rec.lat, rec.lon]
        )
        if rec.postcode:
            if rec.city:
                pc_cities[rec.postcode][rec.city] += 1
            pc_prefixes[rec.postcode].add(prefix)
            acc = pc_coords[rec.postcode]
            acc[0] += rec.lat
            acc[1] += rec.lon
            acc[2] += 1.0

    street_shards: dict[str, dict[str, Any]] = {}
    for prefix in sorted(grouped.keys()):
        groups_out: list[list[Any]] = []
        for (street_disp, city_disp, zip5), entries in sorted(
            grouped[prefix].items(),
            key=lambda kv: (kv[0][0].lower(), kv[0][1].lower(), kv[0][2]),
        ):
            entries.sort(key=lambda e: (_natural_num_key(e[0]), e[1]))
            groups_out.append([street_disp, city_disp, zip5, entries])
        street_shards[prefix] = {
            "p": prefix,
            "g": groups_out,
        }

    postcode_shards: dict[str, dict[str, Any]] = {}
    for zip5 in sorted(pc_coords.keys()):
        sum_lat, sum_lon, cnt = pc_coords[zip5]
        cities_ranked = sorted(
            pc_cities[zip5].items(), key=lambda kv: (-kv[1], kv[0])
        )
        postcode_shards[zip5] = {
            "postcode": zip5,
            "cities": [c for c, _ in cities_ranked[:5]],
            "count": int(cnt),
            "lat": round(sum_lat / max(1.0, cnt), 6),
            "lon": round(sum_lon / max(1.0, cnt), 6),
            "prefixes": sorted(pc_prefixes[zip5]),
        }

    return street_shards, postcode_shards, subsharded


def _natural_num_key(num: str) -> tuple[int, str]:
    m = re.match(r"^(\d+)", num or "")
    return (int(m.group(1)) if m else 0, num or "")


class _CompressedBytesItem(Item):
    """libzim Item storing compact JSON/HTML with Zstd cluster compression enabled."""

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
            Hint.COMPRESS: 1,
        }


def pack_addresses_to_zim(
    records: list[AddressRecord],
    output_zim: Path,
    *,
    state: UsStateSpec,
    version_tag: str,
    overture_release: str = OVERTURE_DEFAULT_RELEASE,
    max_shard_records: int = DEFAULT_MAX_SHARD_RECORDS,
    subshard_len: int = DEFAULT_SUBSHARD_LEN,
) -> dict[str, Any]:
    """Pack extracted Overture addresses into a `CDLA-Permissive-2.0` prefix-sharded `.zim`."""
    output_zim = Path(output_zim)
    output_zim.parent.mkdir(parents=True, exist_ok=True)

    street_shards, postcode_shards, subsharded = build_prefix_shards(
        records,
        max_shard_records=max_shard_records,
        subshard_len=subshard_len,
    )

    built_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    today_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    map_config = {
        "schema": ADDRESSES_SCHEMA_V1,
        "layerKind": "addresses",
        "project": "addresses",
        "region": f"us_{state.abbr}",
        "state": state.title,
        "stateAbbr": state.abbr.upper(),
        "versionTag": version_tag,
        "overtureRelease": overture_release,
        "bounds": [round(v, 6) for v in state.bounds],
        "license": ADDRESSES_LICENSE_ID,
        "attribution": ADDRESSES_ATTRIBUTION,
        "source": "overture-maps-addresses",
        "addressCount": len(records),
        "shardCount": len(street_shards),
        "postcodeCount": len(postcode_shards),
        "indexFormat": "prefix-shard-v1",
        "indexManifest": "addresses/manifest.json",
        "shardPathTemplate": "addresses/shards/{prefix}.json",
        "postcodePathTemplate": "addresses/postcodes/{postcode}.json",
        "dataOnly": True,
        "builtAt": built_at,
    }

    manifest = {
        "schema": ADDRESSES_INDEX_SCHEMA_V1,
        "region": f"us_{state.abbr}",
        "state": state.title,
        "state_abbr": state.abbr.upper(),
        "license": ADDRESSES_LICENSE_ID,
        "attribution": ADDRESSES_ATTRIBUTION,
        "overture_release": overture_release,
        "address_count": len(records),
        "shard_count": len(street_shards),
        "postcode_count": len(postcode_shards),
        "prefix_len": 2,
        "subshard_len": subshard_len,
        "subsharded_prefixes": subsharded,
        "shards": {
            p: sum(len(g[3]) for g in payload["g"])
            for p, payload in street_shards.items()
        },
        "built_at": built_at,
    }

    stub_html = build_data_only_stub_html(
        project="addresses",
        title=f"NoSignalMaps Addresses — {state.title}",
        region=f"us_{state.abbr}",
        bounds=list(state.bounds),
        extra_summary=(
            f"{len(records):,} offline street addresses ({len(street_shards)} prefix shards) · "
            f"{ADDRESSES_ATTRIBUTION}"
        ),
    )

    tmp_zim = output_zim.with_suffix(".zim.tmp")
    if tmp_zim.exists():
        tmp_zim.unlink()

    creator = Creator(tmp_zim)
    creator.config_indexing(False, "eng")
    creator.config_compression(Compression.zstd)
    creator.config_clustersize(512 * 1024)
    creator.config_nbworkers(min(8, os.cpu_count() or 2))

    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"nosignal_addresses_us_{state.abbr}")
        creator.add_metadata("Title", f"NoSignalMaps Addresses — {state.title} ({state.abbr.upper()})")
        creator.add_metadata(
            "Description",
            (
                f"Offline prefix-sharded street addresses for {state.title} ({len(records):,} addresses). "
                f"Source: {ADDRESSES_ATTRIBUTION}. Pure permissive dataset with zero ODbL taint."
            ),
        )
        creator.add_metadata("Creator", "NoSignalMaps / Overture Maps Foundation")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_metadata("Date", today_date)
        creator.add_metadata("Language", "eng")
        creator.add_metadata("License", ADDRESSES_LICENSE_ID)
        creator.add_metadata(
            "Tags",
            f"nosignalmaps;layer:addresses;project:addresses;region:us_{state.abbr};license:{ADDRESSES_LICENSE_ID};data-only",
        )
        creator.add_metadata("Illustration_48x48@1", generate_illustration_48x48())

        creator.add_item(
            _CompressedBytesItem(
                "index.html",
                stub_html.encode("utf-8"),
                "text/html; charset=utf-8",
                title=f"NoSignalMaps Addresses — {state.title}",
                front=True,
            )
        )
        creator.add_item(
            _CompressedBytesItem(
                "map-config.json",
                json.dumps(map_config, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
                "application/json",
            )
        )
        creator.add_item(
            _CompressedBytesItem(
                "addresses/manifest.json",
                json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
                "application/json",
            )
        )

        for prefix, shard_payload in street_shards.items():
            raw = json.dumps(shard_payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            creator.add_item(
                _CompressedBytesItem(
                    f"addresses/shards/{prefix}.json",
                    raw,
                    "application/json",
                )
            )

        for zip5, pc_payload in postcode_shards.items():
            raw = json.dumps(pc_payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            creator.add_item(
                _CompressedBytesItem(
                    f"addresses/postcodes/{zip5}.json",
                    raw,
                    "application/json",
                )
            )

    os.replace(tmp_zim, output_zim)

    sha256_hex = _sha256_file(output_zim)
    size_bytes = output_zim.stat().st_size

    return {
        "state": state.slug,
        "abbr": state.abbr,
        "region": f"us_{state.abbr}",
        "layer_kind": "addresses",
        "license": ADDRESSES_LICENSE_ID,
        "overture_release": overture_release,
        "output_zim": str(output_zim),
        "size_bytes": size_bytes,
        "sha256": sha256_hex,
        "address_count": len(records),
        "shard_count": len(street_shards),
        "postcode_count": len(postcode_shards),
        "subsharded_prefixes": subsharded,
        "bounds": [round(v, 6) for v in state.bounds],
    }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Fast Offline Address Lookup (< 5 ms per query)
# ---------------------------------------------------------------------------


def parse_address_query(query: str) -> dict[str, str]:
    """Parse free-form US address query like `'123 Main St, Moab, UT 84532'`."""
    raw = (query or "").strip()
    zip5 = ""
    m_zip = _ZIP5_RE.search(raw)
    if m_zip:
        zip5 = m_zip.group(1)
        raw = (raw[: m_zip.start()] + " " + raw[m_zip.end() :]).strip()

    parts = [p.strip() for p in raw.split(",") if p.strip()]
    street_part = parts[0] if parts else raw
    city = ""
    state = ""

    if len(parts) >= 2:
        rest_tokens = normalize_text(" ".join(parts[1:])).split()
        if rest_tokens and rest_tokens[-1] in _STATE_ABBR_SET:
            state = rest_tokens.pop().upper()
        city = " ".join(rest_tokens)
    else:
        # Handle comma-less query like "123 Main St Moab UT"
        norm_all = normalize_text(street_part)
        toks = norm_all.split()
        if len(toks) >= 4 and toks[-1] in _STATE_ABBR_SET:
            state = toks.pop().upper()
            # Find last street suffix to split street vs city
            suffix_idx = -1
            for i in range(1, len(toks)):
                if toks[i] in _STREET_SUFFIXES:
                    suffix_idx = i
            if 1 <= suffix_idx < len(toks) - 1:
                city = " ".join(toks[suffix_idx + 1 :])
                street_part = " ".join(toks[: suffix_idx + 1])

    house_num = ""
    street_raw = street_part.strip()
    m_num = _HOUSE_NUM_RE.match(street_raw)
    if m_num:
        house_num = m_num.group(1).strip()
        street_raw = m_num.group(2).strip()

    return {
        "number": house_num,
        "street_norm": normalize_street_name(street_raw),
        "city_norm": normalize_text(city),
        "state": state,
        "postcode": zip5,
    }


class AddressZimReader:
    """Fast single-shard reader for `nosignal_addresses_us_*.zim` archives (< 5 ms lookup)."""

    def __init__(self, zim_path: Path | str) -> None:
        self.zim_path = Path(zim_path)
        self._archive = Archive(str(self.zim_path))
        self.map_config: dict[str, Any] = json.loads(self._read_entry("map-config.json"))
        self.manifest: dict[str, Any] = json.loads(self._read_entry("addresses/manifest.json"))
        self._subsharded = frozenset(self.manifest.get("subsharded_prefixes", []))
        self._prefix_len = int(self.manifest.get("prefix_len", 2))
        self._subshard_len = int(self.manifest.get("subshard_len", DEFAULT_SUBSHARD_LEN))
        self._state_abbr = str(self.manifest.get("state_abbr", "")).upper()

    def _read_entry(self, path: str) -> bytes:
        entry = self._archive.get_entry_by_path(path)
        return bytes(entry.get_item().content)

    def _read_json_optional(self, path: str) -> dict[str, Any] | None:
        try:
            return json.loads(self._read_entry(path))
        except KeyError:
            return None

    def lookup(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        """Look up a US address query via at most 1 ZIM shard read."""
        parsed = parse_address_query(query)
        q_num = parsed["number"].lower()
        q_street = parsed["street_norm"]
        q_city = parsed["city_norm"]
        q_zip = parsed["postcode"]

        # Pure postcode lookup when no street was supplied
        if not q_street and q_zip:
            pc = self._read_json_optional(f"addresses/postcodes/{q_zip}.json")
            if not pc:
                return []
            city_disp = pc["cities"][0] if pc.get("cities") else ""
            return [
                {
                    "number": "",
                    "unit": "",
                    "street": "",
                    "city": city_disp,
                    "state": self._state_abbr,
                    "postcode": q_zip,
                    "lat": pc["lat"],
                    "lon": pc["lon"],
                    "formatted": f"{city_disp}, {self._state_abbr} {q_zip}".strip(", "),
                    "score": 1.0,
                }
            ]

        if not q_street:
            return []

        prefix = street_shard_prefix(
            q_street,
            prefix_len=self._prefix_len,
            subsharded_prefixes=self._subsharded,
            subshard_len=self._subshard_len,
        )
        shard = self._read_json_optional(f"addresses/shards/{prefix}.json")
        if not shard:
            return []

        q_core = core_street_token(q_street)
        scored: list[tuple[float, dict[str, Any]]] = []
        for group in shard.get("g", []):
            st_disp, city_disp, zip5, entries = group
            st_norm = normalize_street_name(st_disp)
            st_core = core_street_token(st_norm)

            if st_norm == q_street:
                st_score = 1.0
            elif st_core == q_core:
                st_score = 0.92
            elif st_norm.startswith(q_street) or q_street in st_norm:
                st_score = 0.78
            elif q_core and st_core.startswith(q_core):
                st_score = 0.70
            else:
                continue

            city_norm = normalize_text(city_disp)
            if q_city:
                if city_norm == q_city:
                    st_score += 0.35
                elif city_norm.startswith(q_city):
                    st_score += 0.18
                else:
                    st_score -= 0.25

            if q_zip:
                st_score += 0.40 if zip5 == q_zip else -0.25

            for num, unit, lat, lon in entries:
                num_l = str(num).lower()
                if q_num:
                    if num_l == q_num:
                        num_bonus = 0.50
                    elif num_l.startswith(q_num):
                        num_bonus = 0.20
                    else:
                        continue
                else:
                    num_bonus = 0.0

                total_score = round(st_score + num_bonus, 4)
                addr_line = f"{num} {st_disp}".strip()
                if unit:
                    addr_line = f"{addr_line} #{unit}"
                tail = f"{city_disp}, {self._state_abbr} {zip5}".strip().strip(",")
                formatted = f"{addr_line}, {tail}" if tail else addr_line
                scored.append(
                    (
                        total_score,
                        {
                            "number": num,
                            "unit": unit,
                            "street": st_disp,
                            "city": city_disp,
                            "state": self._state_abbr,
                            "postcode": zip5,
                            "lat": lat,
                            "lon": lon,
                            "formatted": formatted,
                            "score": total_score,
                        },
                    )
                )

        scored.sort(key=lambda item: (-item[0], _natural_num_key(item[1]["number"])))
        return [item[1] for item in scored[:limit]]


def lookup_address_in_zim(
    zim_path: Path | str,
    query: str,
    *,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Convenience helper opening `zim_path` and returning ranked offline address matches."""
    return AddressZimReader(zim_path).lookup(query, limit=limit)


def build_state_addresses_zim(
    state: UsStateSpec,
    *,
    output_dir: Path,
    version_tag: str,
    release: str = "auto",
    input_parquet: str | None = None,
    threads: int | None = None,
    memory_limit_gb: int | None = None,
    max_shard_records: int = DEFAULT_MAX_SHARD_RECORDS,
    limit: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """End-to-end state build: Overture GeoParquet -> DuckDB -> prefix-sharded `.zim`."""
    output_dir = Path(output_dir)
    out_zim = output_dir / default_addresses_filename(state, version_tag)

    resolved_release = release
    if input_parquet is None:
        if not resolved_release or resolved_release == "auto":
            if dry_run:
                resolved_release = OVERTURE_DEFAULT_RELEASE
            else:
                resolved_release = discover_latest_overture_release()
        source_glob = overture_addresses_s3_glob(resolved_release)
    else:
        resolved_release = resolved_release if resolved_release and resolved_release != "auto" else "local"
        source_glob = str(input_parquet)

    if dry_run:
        return {
            "dry_run": True,
            "state": state.slug,
            "abbr": state.abbr,
            "region": f"us_{state.abbr}",
            "bounds": list(state.bounds),
            "license": ADDRESSES_LICENSE_ID,
            "overture_release": resolved_release,
            "source_parquet": source_glob,
            "output_zim": str(out_zim),
            "threads": threads or (os.cpu_count() or 4),
        }

    t0 = time.perf_counter()
    records = query_overture_addresses_parquet(
        state,
        parquet_glob=source_glob,
        release=resolved_release,
        threads=threads,
        memory_limit_gb=memory_limit_gb,
        limit=limit,
    )
    query_s = round(time.perf_counter() - t0, 2)

    t1 = time.perf_counter()
    summary = pack_addresses_to_zim(
        records,
        out_zim,
        state=state,
        version_tag=version_tag,
        overture_release=resolved_release,
        max_shard_records=max_shard_records,
    )
    pack_s = round(time.perf_counter() - t1, 2)
    summary["query_seconds"] = query_s
    summary["pack_seconds"] = pack_s
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build per-state CDLA-Permissive-2.0 Overture Maps Addresses `.zim` archives."
    )
    target_grp = parser.add_mutually_exclusive_group()
    target_grp.add_argument(
        "--state",
        action="append",
        dest="states",
        help="US state slug or 2-letter abbr (repeatable, e.g. --state utah --state nv).",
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
        "--input-parquet",
        type=str,
        default=None,
        help="Optional local Parquet file or glob (skips S3 network; ideal for offline/CI builds).",
    )
    parser.add_argument(
        "--release",
        type=str,
        default="auto",
        help="Overture Maps S3 release prefix (default: auto-discover latest release).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("./dist/addresses"),
        help="Directory to write nosignal_addresses_us_<abbr>_YYYY-MM.zim (default: ./dist/addresses).",
    )
    parser.add_argument(
        "--version-tag",
        type=str,
        default=datetime.now(timezone.utc).strftime("%Y-%m"),
        help="Version tag suffix for output filename (default: YYYY-MM).",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=os.cpu_count() or 4,
        help="DuckDB worker threads (default: all CPU cores).",
    )
    parser.add_argument(
        "--memory-limit-gb",
        type=int,
        default=None,
        help="Optional DuckDB memory limit in GiB (e.g. 64).",
    )
    parser.add_argument(
        "--max-shard-records",
        type=int,
        default=DEFAULT_MAX_SHARD_RECORDS,
        help=f"Sub-shard 2-char street prefixes exceeding this count (default: {DEFAULT_MAX_SHARD_RECORDS}).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max row limit per state (for quick smoke tests).",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip states whose output .zim already exists in --output-dir.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print build plan JSON without querying S3 or writing ZIM files.",
    )
    args = parser.parse_args(argv)

    if args.list_states:
        for st in US_STATES:
            print(f"{st.abbr:2s}  {st.slug:22s}  {st.title}  bounds={list(st.bounds)}")
        return 0

    if args.all_us:
        targets = list(US_STATES)
    elif args.states:
        targets = [resolve_state_spec(s) for s in args.states]
    else:
        parser.error("Specify --state <name>, --all-us, or --list-states.")
        return 2

    results: list[dict[str, Any]] = []
    for state in targets:
        out_zim = args.output_dir / default_addresses_filename(state, args.version_tag)
        if args.resume and not args.dry_run and out_zim.is_file() and out_zim.stat().st_size > 0:
            results.append({"state": state.slug, "abbr": state.abbr, "skipped": True, "output_zim": str(out_zim)})
            continue
        summary = build_state_addresses_zim(
            state,
            output_dir=args.output_dir,
            version_tag=args.version_tag,
            release=args.release,
            input_parquet=args.input_parquet,
            threads=args.threads,
            memory_limit_gb=args.memory_limit_gb,
            max_shard_records=args.max_shard_records,
            limit=args.limit,
            dry_run=args.dry_run,
        )
        results.append(summary)

    print(json.dumps({"built": len(results), "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
