"""openZIM 6.3 packager, SQLite (R*Tree + FTS5) builder, and Ed25519 `.poidelta.json.gz` engine for POIs."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from typing import Any

from libzim.writer import Compression, Creator, Hint, Item, StringProvider

from terrazim.config import DIST_DIR
from terrazim.fetch.ham_batch import ed25519_sign, ed25519_verify, generate_ed25519_keypair
from terrazim.fetch.pois_common import (
    ODBL_POI_SOURCES,
    POI_RECORD_SCHEMA,
    validate_poi_pack_licenses,
)
from terrazim.zim.boundaries_pack import _extract_uncompressed_entry_ranges, _file_sha256
from terrazim.zim.pack import MAX_DESC_LEN, MAX_TITLE_LEN, generate_illustration_48x48
from terrazim.zim.viewer_pack import build_data_only_stub_html

POIS_CONFIG_SCHEMA = "nosignal.pois-config.v1"
POI_DELTA_SCHEMA = "nosignal.poi-delta.v1"

POIS_DB_DDL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS meta_versions (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pois (
  poi_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  category TEXT NOT NULL,
  subcategory TEXT NOT NULL DEFAULT '',
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  elev_m REAL,
  source_dataset TEXT NOT NULL,
  license_class TEXT NOT NULL,
  attribution TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  tags_json TEXT NOT NULL DEFAULT '{}'
);

CREATE VIRTUAL TABLE IF NOT EXISTS pois_rtree USING rtree(
  rowid, min_lon, max_lon, min_lat, max_lat
);

CREATE VIRTUAL TABLE IF NOT EXISTS pois_fts USING fts5(
  name, category, subcategory, source_dataset,
  content='pois', content_rowid='rowid'
);
"""


class _BytesZimItem(Item):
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
        self._path = path.lstrip("/")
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


def _canonical_json_bytes(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _compute_bounds(records: list[dict[str, Any]]) -> list[float]:
    if not records:
        return [-125.0, 24.0, -66.0, 50.0]
    lons = [float(r["lon"]) for r in records]
    lats = [float(r["lat"]) for r in records]
    w, e = min(lons), max(lons)
    s, n = min(lats), max(lats)
    if w == e:
        w -= 0.01
        e += 0.01
    if s == n:
        s -= 0.01
        n += 0.01
    return [round(w, 5), round(s, 5), round(e, 5), round(n, 5)]


def build_pois_sqlite(
    db_path: Path,
    records: list[dict[str, Any]],
    *,
    pack_kind: str = "core",
    base_version: str = "2026-12",
    sequence: int = 1,
) -> dict[str, Any]:
    """Build `pois.sqlite` with `pois`, `pois_rtree` (R*Tree), and `pois_fts` (FTS5)."""
    sources = validate_poi_pack_licenses(records, pack_kind=pack_kind)
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    dedup: dict[str, dict[str, Any]] = {}
    for rec in records:
        dedup[str(rec["poi_id"])] = rec
    ordered = list(dedup.values())

    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(POIS_DB_DDL)
        with conn:
            conn.executemany(
                """
                INSERT INTO pois (
                  poi_id, name, category, subcategory, lat, lon, elev_m,
                  source_dataset, license_class, attribution, updated_at, tags_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(r["poi_id"]),
                        str(r["name"]),
                        str(r["category"]),
                        str(r.get("subcategory") or ""),
                        float(r["lat"]),
                        float(r["lon"]),
                        r.get("elev_m"),
                        str(r["source_dataset"]),
                        str(r["license_class"]),
                        str(r.get("attribution") or ""),
                        str(r.get("updated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
                        str(r.get("tags_json") or "{}"),
                    )
                    for r in ordered
                ],
            )
            # Bulk populate R*Tree & FTS5 from inserted rowids (fast even at 100k+ rows)
            conn.execute(
                """
                INSERT INTO pois_rtree (rowid, min_lon, max_lon, min_lat, max_lat)
                SELECT rowid, lon, lon, lat, lat FROM pois
                """
            )
            conn.execute("INSERT INTO pois_fts(pois_fts) VALUES('rebuild')")
            conn.executemany(
                "INSERT OR REPLACE INTO meta_versions (key, value) VALUES (?, ?)",
                [
                    ("schema", POI_RECORD_SCHEMA),
                    ("pack_kind", pack_kind),
                    ("base_version", base_version),
                    ("last_delta_seq", str(sequence)),
                    ("sources", ",".join(sources)),
                ],
            )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode = DELETE")
    finally:
        conn.close()

    return {
        "db_path": str(db_path),
        "db_bytes": db_path.stat().st_size,
        "poi_count": len(ordered),
        "pack_kind": pack_kind,
        "sources": sources,
        "base_version": base_version,
        "sequence": sequence,
    }


def check_poi_sanity_gates(
    records: list[dict[str, Any]],
    *,
    pack_kind: str,
    prev_manifest: dict[str, Any] | None = None,
    max_drop_ratio: float = 0.15,
    max_surge_ratio: float = 2.0,
) -> list[str]:
    """Enforce open-data license isolation, WGS84 validity, and >15% drop / >200% surge gates."""
    sources = validate_poi_pack_licenses(records, pack_kind=pack_kind)
    for rec in records:
        lat = float(rec["lat"])
        lon = float(rec["lon"])
        if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError(f"Sanity gate failed: invalid WGS84 coords on {rec.get('poi_id')}")
    if prev_manifest:
        prev_count = int(prev_manifest.get("poi_count") or 0)
        cur_count = len(records)
        if prev_count > 0:
            drop_ratio = (prev_count - cur_count) / prev_count
            if drop_ratio > max_drop_ratio:
                raise ValueError(
                    f"Sanity gate aborted publish: POIs dropped {drop_ratio * 100:.1f}% "
                    f"({prev_count} -> {cur_count}, max allowed drop {max_drop_ratio * 100:.0f}%)"
                )
            surge_ratio = (cur_count - prev_count) / prev_count
            if surge_ratio > max_surge_ratio:
                raise ValueError(
                    f"Sanity gate aborted publish: POIs surged {surge_ratio * 100:.1f}% "
                    f"({prev_count} -> {cur_count}, max allowed surge {max_surge_ratio * 100:.0f}%)"
                )
    return sources


def compute_poi_delta(
    prev_records: list[dict[str, Any]],
    next_records: list[dict[str, Any]],
    *,
    pack_kind: str = "core",
    base_version: str,
    target_version: str,
    sequence: int,
    signing_seed: bytes,
    out_delta_path: Path | None = None,
) -> dict[str, Any]:
    """Compute a minimal Ed25519-signed `.poidelta.json.gz` patch (`nosignal.poi-delta.v1`)."""
    validate_poi_pack_licenses(prev_records, pack_kind=pack_kind)
    sources = validate_poi_pack_licenses(next_records, pack_kind=pack_kind)

    def _sig(r: dict[str, Any]) -> tuple[Any, ...]:
        return (
            r.get("name"),
            r.get("category"),
            r.get("subcategory"),
            round(float(r["lat"]), 6),
            round(float(r["lon"]), 6),
            r.get("elev_m"),
            r.get("source_dataset"),
            r.get("license_class"),
            r.get("tags_json"),
        )

    prev_map = {str(r["poi_id"]): r for r in prev_records}
    next_map = {str(r["poi_id"]): r for r in next_records}
    upserts = [
        next_map[pid]
        for pid in sorted(next_map)
        if pid not in prev_map or _sig(prev_map[pid]) != _sig(next_map[pid])
    ]
    deletes = sorted(pid for pid in prev_map if pid not in next_map)

    unsigned = {
        "schema": POI_DELTA_SCHEMA,
        "packKind": pack_kind,
        "baseVersion": base_version,
        "targetVersion": target_version,
        "sequence": int(sequence),
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": sources,
        "ops": {"upsert": upserts, "delete": deletes},
    }
    canon = _canonical_json_bytes(unsigned)
    sha256_hex = hashlib.sha256(canon).hexdigest()
    sig_bytes = ed25519_sign(signing_seed, canon)
    signed = dict(unsigned)
    signed["sha256"] = sha256_hex
    signed["sigEd25519"] = base64.b64encode(sig_bytes).decode("ascii")

    gz_bytes = gzip.compress(json.dumps(signed, separators=(",", ":")).encode("utf-8"), mtime=0)
    if out_delta_path is not None:
        out_p = Path(out_delta_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(gz_bytes)

    return {
        "delta": signed,
        "gz_bytes": gz_bytes,
        "gz_size": len(gz_bytes),
        "delta_path": str(out_delta_path) if out_delta_path else None,
        "upserts": len(upserts),
        "deletes": len(deletes),
    }


def apply_poi_delta_to_sqlite(
    db_path: Path,
    delta_gz_bytes: bytes,
    public_key_bytes: bytes,
) -> dict[str, Any]:
    """Verify Ed25519 signature + SHA-256 and apply `.poidelta.json.gz` atomically to `pois.sqlite`."""
    doc = json.loads(gzip.decompress(delta_gz_bytes).decode("utf-8"))
    if doc.get("schema") != POI_DELTA_SCHEMA:
        raise ValueError(f"Invalid POI delta schema: {doc.get('schema')!r}")
    sig_b64 = doc.get("sigEd25519")
    sha_claimed = doc.get("sha256")
    if not isinstance(sig_b64, str) or not isinstance(sha_claimed, str):
        raise ValueError("Missing sha256 or sigEd25519 in poidelta payload")

    unsigned = {k: v for k, v in doc.items() if k not in ("sha256", "sigEd25519")}
    canon = _canonical_json_bytes(unsigned)
    if hashlib.sha256(canon).hexdigest() != sha_claimed:
        raise ValueError("PoiDelta SHA-256 mismatch; transaction aborted")
    if not ed25519_verify(public_key_bytes, canon, base64.b64decode(sig_b64)):
        raise ValueError("PoiDelta Ed25519 signature verification failed; transaction aborted")

    pack_kind = str(doc.get("packKind") or "core")
    ops = doc.get("ops") or {}
    upserts = ops.get("upsert") or []
    deletes = ops.get("delete") or []
    validate_poi_pack_licenses(upserts, pack_kind=pack_kind)

    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for pid in deletes:
            row = conn.execute(
                "SELECT rowid, name, category, subcategory, source_dataset FROM pois WHERE poi_id = ?",
                (str(pid),),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "INSERT INTO pois_fts(pois_fts, rowid, name, category, subcategory, source_dataset) "
                    "VALUES('delete', ?, ?, ?, ?, ?)",
                    row,
                )
                conn.execute("DELETE FROM pois_rtree WHERE rowid = ?", (row[0],))
                conn.execute("DELETE FROM pois WHERE poi_id = ?", (str(pid),))
        for rec in upserts:
            pid = str(rec["poi_id"])
            existing = conn.execute(
                "SELECT rowid, name, category, subcategory, source_dataset FROM pois WHERE poi_id = ?",
                (pid,),
            ).fetchone()
            if existing is not None:
                conn.execute(
                    "INSERT INTO pois_fts(pois_fts, rowid, name, category, subcategory, source_dataset) "
                    "VALUES('delete', ?, ?, ?, ?, ?)",
                    existing,
                )
                conn.execute("DELETE FROM pois_rtree WHERE rowid = ?", (existing[0],))
            lat, lon = float(rec["lat"]), float(rec["lon"])
            conn.execute(
                """
                INSERT INTO pois (
                  poi_id, name, category, subcategory, lat, lon, elev_m,
                  source_dataset, license_class, attribution, updated_at, tags_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(poi_id) DO UPDATE SET
                  name=excluded.name, category=excluded.category, subcategory=excluded.subcategory,
                  lat=excluded.lat, lon=excluded.lon, elev_m=excluded.elev_m,
                  source_dataset=excluded.source_dataset, license_class=excluded.license_class,
                  attribution=excluded.attribution, updated_at=excluded.updated_at, tags_json=excluded.tags_json
                """,
                (
                    pid,
                    str(rec["name"]),
                    str(rec["category"]),
                    str(rec.get("subcategory") or ""),
                    lat,
                    lon,
                    rec.get("elev_m"),
                    str(rec["source_dataset"]),
                    str(rec["license_class"]),
                    str(rec.get("attribution") or ""),
                    str(rec.get("updated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
                    str(rec.get("tags_json") or "{}"),
                ),
            )
            rowid = conn.execute("SELECT rowid FROM pois WHERE poi_id = ?", (pid,)).fetchone()[0]
            conn.execute(
                "INSERT INTO pois_rtree (rowid, min_lon, max_lon, min_lat, max_lat) VALUES (?, ?, ?, ?, ?)",
                (rowid, lon, lon, lat, lat),
            )
            conn.execute(
                "INSERT INTO pois_fts (rowid, name, category, subcategory, source_dataset) VALUES (?, ?, ?, ?, ?)",
                (rowid, str(rec["name"]), str(rec["category"]), str(rec.get("subcategory") or ""), str(rec["source_dataset"])),
            )
        conn.execute(
            "INSERT OR REPLACE INTO meta_versions (key, value) VALUES ('base_version', ?)",
            (str(doc.get("targetVersion") or ""),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta_versions (key, value) VALUES ('last_delta_seq', ?)",
            (str(doc.get("sequence") or 0),),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {"applied": True, "sequence": doc.get("sequence"), "target_version": doc.get("targetVersion")}


def run_poi_batch(
    output_dir: Path,
    records: list[dict[str, Any]],
    *,
    pack_kind: str = "core",
    prev_records: list[dict[str, Any]] | None = None,
    prev_manifest: dict[str, Any] | None = None,
    signing_seed: bytes | None = None,
    version: str = "2026-12",
    sequence: int = 1,
) -> dict[str, Any]:
    """Run CPU-only POI batch pipeline: sanity gates -> `pois.sqlite` -> signed `.poidelta.json.gz`."""
    sources = check_poi_sanity_gates(records, pack_kind=pack_kind, prev_manifest=prev_manifest)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    seed, pubkey = generate_ed25519_keypair(signing_seed)

    db_path = out_dir / "pois.sqlite"
    db_info = build_pois_sqlite(db_path, records, pack_kind=pack_kind, base_version=version, sequence=sequence)

    delta_info: dict[str, Any] | None = None
    if prev_records is not None:
        delta_path = out_dir / f"pois_{pack_kind}_{version.replace('-', '')}.poidelta.json.gz"
        delta_info = compute_poi_delta(
            prev_records,
            records,
            pack_kind=pack_kind,
            base_version=str((prev_manifest or {}).get("version") or "prev"),
            target_version=version,
            sequence=sequence,
            signing_seed=seed,
            out_delta_path=delta_path,
        )

    manifest = {
        "schema": "nosignal.poi-batch-manifest.v1",
        "pack_kind": pack_kind,
        "version": version,
        "sequence": sequence,
        "poi_count": db_info["poi_count"],
        "sources": sources,
        "db_path": str(db_path),
        "db_bytes": db_info["db_bytes"],
        "delta_path": delta_info["delta_path"] if delta_info else None,
        "delta_bytes": delta_info["gz_size"] if delta_info else 0,
        "public_key_hex": pubkey.hex(),
    }
    sig = ed25519_sign(seed, _canonical_json_bytes(manifest))
    manifest["sigEd25519"] = base64.b64encode(sig).decode("ascii")
    (out_dir / "poi_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _build_prefix_search_shards(records: list[dict[str, Any]]) -> tuple[dict[str, bytes], list[str]]:
    shards: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        clean = re.sub(r"[^a-z0-9]+", "", str(rec["name"]).lower())
        prefix = clean[:2] if len(clean) >= 2 else (clean[:1] or "_")
        shards.setdefault(prefix, []).append(
            {
                "id": rec["poi_id"],
                "n": rec["name"],
                "c": rec["category"],
                "s": rec.get("subcategory") or "",
                "lat": rec["lat"],
                "lon": rec["lon"],
                "src": rec["source_dataset"],
            }
        )
    out: dict[str, bytes] = {}
    names = sorted(shards)
    for pfx in names:
        rows = sorted(shards[pfx], key=lambda r: (r["n"].lower(), r["id"]))
        out[f"search/{pfx}.json"] = json.dumps(rows, separators=(",", ":")).encode("utf-8")
    return out, names


def _build_pois_mvt_tiles(records: list[dict[str, Any]], work_dir: Path, *, max_zoom: int = 14) -> dict[str, bytes]:
    tippecanoe_bin = shutil.which("tippecanoe")
    if not tippecanoe_bin or not records:
        return {}
    geojsonl = work_dir / "pois.geojsonl"
    with geojsonl.open("w", encoding="utf-8") as fh:
        for r in records:
            feat = {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                "properties": {
                    "id": r["poi_id"],
                    "name": r["name"],
                    "category": r["category"],
                    "subcategory": r.get("subcategory") or "",
                    "source": r["source_dataset"],
                    "elev_m": r.get("elev_m"),
                },
            }
            fh.write(json.dumps(feat, separators=(",", ":")) + "\n")
    mbtiles = work_dir / "pois.mbtiles"
    subprocess.run(
        [
            tippecanoe_bin,
            "-Z4",
            f"-z{max_zoom}",
            "--no-tile-compression",
            "--drop-densest-as-needed",
            "--read-parallel",
            "--force",
            "-l",
            "pois",
            "-o",
            str(mbtiles),
            str(geojsonl),
        ],
        check=True,
    )
    tiles: dict[str, bytes] = {}
    conn = sqlite3.connect(str(mbtiles))
    try:
        for z, x, tms_y, data in conn.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles"):
            xyz_y = (1 << z) - 1 - tms_y
            tiles[f"tiles/{z}/{x}/{xyz_y}.pbf"] = bytes(data)
    finally:
        conn.close()
    return tiles


def build_pois_zim(
    region: str,
    records: list[dict[str, Any]],
    *,
    pack_kind: str = "core",
    version: str = "2026-12",
    zim_path: Path | None = None,
    dist_dir: Path | None = None,
    title: str | None = None,
    emit_mvt: bool = True,
    write_idx: bool = True,
) -> dict[str, Any]:
    """Build `--data-only` `nosignal_pois_{core|osm}_<region>_<YYYY-MM>.zim` (+ `.zim.idx`)."""
    sources = validate_poi_pack_licenses(records, pack_kind=pack_kind)
    slug = region.strip().lower().replace("_", "-")
    slug_under = slug.replace("-", "_")
    out_dir = Path(dist_dir) if dist_dir is not None else (DIST_DIR / "pois" / f"{pack_kind}_{slug}")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_zim = Path(zim_path) if zim_path is not None else (DIST_DIR / f"nosignal_pois_{pack_kind}_{slug_under}_{version}.zim")
    out_zim.parent.mkdir(parents=True, exist_ok=True)
    if out_zim.exists():
        out_zim.unlink()

    db_path = out_dir / "data" / "pois.sqlite"
    db_info = build_pois_sqlite(db_path, records, pack_kind=pack_kind, base_version=version, sequence=1)

    is_odbl = pack_kind == "osm" or any(s in ODBL_POI_SOURCES for s in sources)
    license_label = "ODbL-1.0" if is_odbl else "Permissive / Public Domain / CDLA-Permissive-2.0"
    attribution = (
        "© OpenStreetMap contributors (ODbL 1.0)"
        if is_odbl
        else "Overture Maps Foundation, USGS, RIDB, USFS, NPS, BLM, FAA, NREL"
    )
    bounds = _compute_bounds(records)
    full_title = (title or f"NoSignal POIs ({pack_kind.upper()}): {slug}").strip()

    fc_bytes = json.dumps(
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": r["poi_id"],
                    "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                    "properties": {
                        "poi_id": r["poi_id"],
                        "name": r["name"],
                        "category": r["category"],
                        "subcategory": r.get("subcategory") or "",
                        "source_dataset": r["source_dataset"],
                        "elev_m": r.get("elev_m"),
                    },
                }
                for r in records[:25_000]
            ],
        },
        separators=(",", ":"),
    ).encode("utf-8")

    shard_blobs, shard_names = _build_prefix_search_shards(records)
    search_manifest = json.dumps(
        {"shards": shard_names, "total_records": db_info["poi_count"]},
        separators=(",", ":"),
    ).encode("utf-8")

    mvt_tiles = _build_pois_mvt_tiles(records, out_dir) if emit_mvt else {}

    sources_map: dict[str, str] = {
        "poisSqlite": "data/pois.sqlite",
        "poisGeojson": "data/pois.geojson",
        "searchManifest": "search/manifest.json",
    }
    if mvt_tiles:
        sources_map["tiles"] = "tiles/{z}/{x}/{y}.pbf"

    map_config: dict[str, Any] = {
        "schema": POIS_CONFIG_SCHEMA,
        "layerKind": "pois",
        "packKind": pack_kind,
        "region": slug,
        "version": version,
        "title": full_title,
        "dataOnly": True,
        "licenseClass": "odbl_1_0" if is_odbl else "permissive",
        "license": license_label,
        "attribution": attribution,
        "bounds": bounds,
        "center": [round((bounds[0] + bounds[2]) * 0.5, 5), round((bounds[1] + bounds[3]) * 0.5, 5)],
        "sourceDatasets": sources,
        "counts": {"pois": db_info["poi_count"], "mvt_tiles": len(mvt_tiles), "search_shards": len(shard_names)},
        "sources": sources_map,
    }
    cfg_bytes = json.dumps(map_config, indent=2).encode("utf-8")
    stub_html = build_data_only_stub_html(
        project="pois",
        title=full_title,
        region=slug,
        bounds=bounds,
        extra_summary=f"{db_info['poi_count']:,} POIs ({pack_kind}) · {license_label} · {attribution}",
    ).encode("utf-8")

    creator = Creator(str(out_zim))
    creator.config_nbworkers(2)
    creator.config_compression(Compression.none if write_idx else Compression.zstd)
    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"nosignal_pois_{pack_kind}_{slug_under}")
        creator.add_metadata("Title", full_title[:MAX_TITLE_LEN])
        creator.add_metadata("Description", f"{db_info['poi_count']} offline POIs ({pack_kind}, {license_label})"[:MAX_DESC_LEN])
        creator.add_metadata("Creator", "NoSignalMaps")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", f"pois;{pack_kind};{'odbl' if is_odbl else 'open-data'};nosignalmaps")
        creator.add_metadata("Source", attribution)
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        creator.add_item(_BytesZimItem("index.html", full_title, "text/html", stub_html, front=True))
        creator.add_item(_BytesZimItem("map-config.json", "", "application/json", cfg_bytes))
        creator.add_item(_BytesZimItem("data/pois.sqlite", "", "application/vnd.sqlite3", db_path.read_bytes()))
        creator.add_item(_BytesZimItem("data/pois.geojson", "", "application/geo+json", fc_bytes))
        creator.add_item(_BytesZimItem("search/manifest.json", "", "application/json", search_manifest))
        for spath, sbytes in shard_blobs.items():
            creator.add_item(_BytesZimItem(spath, "", "application/json", sbytes))
        for tpath, tbytes in sorted(mvt_tiles.items()):
            creator.add_item(_BytesZimItem(tpath, "", "application/vnd.mapbox-vector-tile", tbytes))

    idx_path: Path | None = None
    if write_idx:
        zim_ver, entry_ranges = _extract_uncompressed_entry_ranges(
            out_zim,
            frozenset({"map-config.json", "data/pois.sqlite", "data/pois.geojson", "search/manifest.json"}),
        )
        idx_payload = {
            "schema": "terrazim.zim-idx.v1",
            "layer_kind": "pois",
            "pack_kind": pack_kind,
            "zim_filename": out_zim.name,
            "zim_version": zim_ver,
            "size_bytes": out_zim.stat().st_size,
            "sha256": _file_sha256(out_zim),
            "region": slug,
            "title": full_title,
            "bounds": bounds,
            "poi_count": db_info["poi_count"],
            "tile_count": len(mvt_tiles),
            "tiers": {},
            "entries": dict(sorted(entry_ranges.items())),
        }
        idx_path = Path(f"{out_zim}.idx")
        idx_path.write_text(json.dumps(idx_payload, separators=(",", ":")), encoding="utf-8")

    return {
        "region": slug,
        "pack_kind": pack_kind,
        "zim_path": str(out_zim),
        "idx_path": str(idx_path) if idx_path else None,
        "zim_bytes": out_zim.stat().st_size,
        "poi_count": db_info["poi_count"],
        "mvt_tile_count": len(mvt_tiles),
        "sources": sources,
        "license_class": "odbl_1_0" if is_odbl else "permissive",
    }
