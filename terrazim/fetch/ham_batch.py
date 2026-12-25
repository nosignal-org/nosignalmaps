"""Phase H3 automated CPU-only HamZIM batch runner, SQLite (R*Tree + FTS5) builder,
Ed25519 signed delta generator/applier (`.hamdelta.json.gz`), and pre-publish sanity gates.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import secrets
import sqlite3
from typing import Any

from terrazim.fetch.ham_feeds import validate_ham_source

HAM_DELTA_SCHEMA = "openmapzim.ham-delta.v1"

# =============================================================================
# Pure-Python RFC 8032 Ed25519 (stdlib-only, zero external dependencies)
# =============================================================================

_ED_Q = 2**255 - 19
_ED_L = 2**252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, _ED_Q - 2, _ED_Q)) % _ED_Q
_ED_I = pow(2, (_ED_Q - 1) // 4, _ED_Q)


def _ed_xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_ED_D * y * y + 1, _ED_Q - 2, _ED_Q)
    x = pow(xx, (_ED_Q + 3) // 8, _ED_Q)
    if (x * x - xx) % _ED_Q != 0:
        x = (x * _ED_I) % _ED_Q
    if x % 2 != 0:
        x = _ED_Q - x
    return x


_ED_BY = (4 * pow(5, _ED_Q - 2, _ED_Q)) % _ED_Q
_ED_BX = _ed_xrecover(_ED_BY)
_ED_B = (_ED_BX % _ED_Q, _ED_BY % _ED_Q, 1, (_ED_BX * _ED_BY) % _ED_Q)


def _ed_add(p: tuple[int, int, int, int], q: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = ((y1 - x1) * (y2 - x2)) % _ED_Q
    b = ((y1 + x1) * (y2 + x2)) % _ED_Q
    c = (2 * _ED_D * t1 * t2) % _ED_Q
    d = (2 * z1 * z2) % _ED_Q
    e = (b - a) % _ED_Q
    f = (d - c) % _ED_Q
    g = (d + c) % _ED_Q
    h = (b + a) % _ED_Q
    return ((e * f) % _ED_Q, (g * h) % _ED_Q, (f * g) % _ED_Q, (e * h) % _ED_Q)


def _ed_scalarmult(p: tuple[int, int, int, int], e: int) -> tuple[int, int, int, int]:
    res = (0, 1, 1, 0)
    cur = p
    k = e
    while k > 0:
        if k & 1:
            res = _ed_add(res, cur)
        cur = _ed_add(cur, cur)
        k >>= 1
    return res


def _ed_encodepoint(p: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = p
    zi = pow(z, _ED_Q - 2, _ED_Q)
    xp = (x * zi) % _ED_Q
    yp = (y * zi) % _ED_Q
    bits = yp | ((xp & 1) << 255)
    return bits.to_bytes(32, "little")


def _ed_decodepoint(s: bytes) -> tuple[int, int, int, int] | None:
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = (y >> 255) & 1
    y &= (1 << 255) - 1
    if y >= _ED_Q:
        return None
    u = (y * y - 1) % _ED_Q
    v = (_ED_D * y * y + 1) % _ED_Q
    v3 = pow(v, 3, _ED_Q)
    v7 = pow(v, 7, _ED_Q)
    x = (u * v3 * pow((u * v7) % _ED_Q, (_ED_Q - 5) // 8, _ED_Q)) % _ED_Q
    if (v * x * x) % _ED_Q != u:
        x = (x * _ED_I) % _ED_Q
    if (v * x * x) % _ED_Q != u:
        return None
    if (x & 1) != sign:
        if x == 0:
            return None
        x = _ED_Q - x
    return (x, y, 1, (x * y) % _ED_Q)


def _ed_secret_expand(seed: bytes) -> tuple[int, bytes]:
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def generate_ed25519_keypair(seed: bytes | None = None) -> tuple[bytes, bytes]:
    """Return `(seed_32b, pubkey_32b)`."""
    sk = seed if seed is not None else secrets.token_bytes(32)
    a, _ = _ed_secret_expand(sk)
    pk = _ed_encodepoint(_ed_scalarmult(_ED_B, a))
    return sk, pk


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _ed_secret_expand(seed)
    pk = _ed_encodepoint(_ed_scalarmult(_ED_B, a))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _ED_L
    r_pt = _ed_encodepoint(_ed_scalarmult(_ED_B, r))
    k = int.from_bytes(hashlib.sha512(r_pt + pk + message).digest(), "little") % _ED_L
    s = (r + k * a) % _ED_L
    return r_pt + s.to_bytes(32, "little")


def ed25519_verify(pubkey: bytes, message: bytes, signature: bytes) -> bool:
    if len(pubkey) != 32 or len(signature) != 64:
        return False
    a_pt = _ed_decodepoint(pubkey)
    r_pt = _ed_decodepoint(signature[:32])
    if a_pt is None or r_pt is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _ED_L:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + pubkey + message).digest(), "little") % _ED_L
    lhs = _ed_scalarmult(_ED_B, s)
    rhs = _ed_add(r_pt, _ed_scalarmult(a_pt, k))
    return _ed_encodepoint(lhs) == _ed_encodepoint(rhs)


# =============================================================================
# HAMZIM_SPEC.md §6.2 SQLite DDL (`R*Tree` + `FTS5` + BYO Overlay Tables)
# =============================================================================

HAM_DB_DDL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS meta_versions (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stations (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  callsign TEXT,
  name TEXT NOT NULL,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  elev_m REAL,
  freq_mhz REAL,
  offset_mhz REAL,
  tone_ctcss REAL,
  mode TEXT,
  source TEXT NOT NULL,
  meta_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS satellites (
  norad_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  tle_line1 TEXT NOT NULL,
  tle_line2 TEXT NOT NULL,
  epoch_iso TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS transponders (
  id TEXT PRIMARY KEY,
  norad_id INTEGER NOT NULL REFERENCES satellites(norad_id),
  description TEXT,
  uplink_mhz REAL,
  downlink_mhz REAL,
  mode TEXT,
  ctcss_hz REAL,
  invert INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'satnogs'
);

CREATE VIRTUAL TABLE IF NOT EXISTS stations_rtree USING rtree(
  rowid, min_lon, max_lon, min_lat, max_lat
);

CREATE TABLE IF NOT EXISTS callsigns (
  callsign TEXT PRIMARY KEY,
  country TEXT NOT NULL DEFAULT 'US',
  name TEXT NOT NULL,
  license_class TEXT,
  city TEXT,
  state TEXT,
  zip TEXT,
  grid4 TEXT,
  status TEXT NOT NULL DEFAULT 'A',
  updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS callsigns_fts USING fts5(
  callsign, name, city, state,
  content='callsigns', content_rowid='rowid'
);

CREATE TABLE IF NOT EXISTS user_chirp_channels (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel_no INTEGER,
  name TEXT NOT NULL,
  freq_mhz REAL NOT NULL,
  duplex TEXT,
  offset_mhz REAL,
  tone_mode TEXT,
  ctcss_tx REAL,
  ctcss_rx REAL,
  dtcs_code TEXT,
  mode TEXT,
  lat REAL,
  lon REAL,
  elev_m REAL,
  comment TEXT,
  source TEXT NOT NULL DEFAULT 'local_byo',
  imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_dmr_ids (
  radio_id INTEGER PRIMARY KEY,
  callsign TEXT NOT NULL,
  name TEXT,
  city TEXT,
  state TEXT,
  country TEXT,
  source TEXT NOT NULL DEFAULT 'local_byo',
  imported_at TEXT NOT NULL
);
"""


def _upsert_station_row(conn: sqlite3.Connection, st: dict[str, Any]) -> None:
    validate_ham_source(str(st.get("source") or ""))
    lat = float(st["lat"])
    lon = float(st["lon"])
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise ValueError(f"Out-of-range WGS84 coords for station {st.get('id')}: ({lat}, {lon})")
    meta_raw = st.get("meta_json") or st.get("metaJson")
    if meta_raw is None:
        meta_raw = json.dumps(st.get("meta") or {}, separators=(",", ":"), sort_keys=True)
    elif isinstance(meta_raw, dict):
        meta_raw = json.dumps(meta_raw, separators=(",", ":"), sort_keys=True)
    updated_at = str(st.get("updated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    existing = conn.execute("SELECT rowid FROM stations WHERE id = ?", (st["id"],)).fetchone()
    if existing is not None:
        conn.execute("DELETE FROM stations_rtree WHERE rowid = ?", (existing[0],))

    conn.execute(
        """
        INSERT INTO stations (
          id, kind, callsign, name, lat, lon, elev_m, freq_mhz, offset_mhz,
          tone_ctcss, mode, source, meta_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
          kind=excluded.kind,
          callsign=excluded.callsign,
          name=excluded.name,
          lat=excluded.lat,
          lon=excluded.lon,
          elev_m=excluded.elev_m,
          freq_mhz=excluded.freq_mhz,
          offset_mhz=excluded.offset_mhz,
          tone_ctcss=excluded.tone_ctcss,
          mode=excluded.mode,
          source=excluded.source,
          meta_json=excluded.meta_json,
          updated_at=excluded.updated_at
        """,
        (
            st["id"],
            st["kind"],
            st.get("callsign"),
            st.get("name") or st["id"],
            lat,
            lon,
            st.get("elev_m", st.get("elevM")),
            st.get("freq_mhz", st.get("freqMhz")),
            st.get("offset_mhz", st.get("offsetMhz")),
            st.get("tone_ctcss", st.get("toneCtcss")),
            st.get("mode"),
            st["source"],
            meta_raw,
            updated_at,
        ),
    )
    rowid = conn.execute("SELECT rowid FROM stations WHERE id = ?", (st["id"],)).fetchone()[0]
    conn.execute(
        "INSERT INTO stations_rtree (rowid, min_lon, max_lon, min_lat, max_lat) VALUES (?, ?, ?, ?, ?)",
        (rowid, lon, lon, lat, lat),
    )


def _delete_station_row(conn: sqlite3.Connection, station_id: str) -> None:
    row = conn.execute("SELECT rowid FROM stations WHERE id = ?", (station_id,)).fetchone()
    if row is not None:
        conn.execute("DELETE FROM stations_rtree WHERE rowid = ?", (row[0],))
        conn.execute("DELETE FROM stations WHERE id = ?", (station_id,))


def _upsert_callsign_row(conn: sqlite3.Connection, cs: dict[str, Any]) -> None:
    if cs.get("source"):
        validate_ham_source(str(cs["source"]))
    call = str(cs["callsign"]).strip().upper()
    if not call:
        raise ValueError("Callsign primary key must be non-empty")
    country = str(cs.get("country") or "US")
    name = str(cs.get("name") or call)
    lic = str(cs.get("license_class", cs.get("licenseClass")) or "")
    city = str(cs.get("city") or "")
    state = str(cs.get("state") or "")
    zip_code = str(cs.get("zip") or "")
    grid4 = str(cs.get("grid4") or "")
    status = str(cs.get("status") or "A")
    updated_at = str(cs.get("updated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    existing = conn.execute(
        "SELECT rowid, callsign, name, city, state FROM callsigns WHERE callsign = ?",
        (call,),
    ).fetchone()
    if existing is not None:
        conn.execute(
            "INSERT INTO callsigns_fts(callsigns_fts, rowid, callsign, name, city, state) VALUES('delete', ?, ?, ?, ?, ?)",
            (existing[0], existing[1], existing[2], existing[3] or "", existing[4] or ""),
        )

    conn.execute(
        """
        INSERT INTO callsigns (
          callsign, country, name, license_class, city, state, zip, grid4, status, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(callsign) DO UPDATE SET
          country=excluded.country,
          name=excluded.name,
          license_class=excluded.license_class,
          city=excluded.city,
          state=excluded.state,
          zip=excluded.zip,
          grid4=excluded.grid4,
          status=excluded.status,
          updated_at=excluded.updated_at
        """,
        (call, country, name, lic, city, state, zip_code, grid4, status, updated_at),
    )
    rowid = conn.execute("SELECT rowid FROM callsigns WHERE callsign = ?", (call,)).fetchone()[0]
    conn.execute(
        "INSERT INTO callsigns_fts (rowid, callsign, name, city, state) VALUES (?, ?, ?, ?, ?)",
        (rowid, call, name, city, state),
    )


def _delete_callsign_row(conn: sqlite3.Connection, callsign: str) -> None:
    call = callsign.strip().upper()
    existing = conn.execute(
        "SELECT rowid, callsign, name, city, state FROM callsigns WHERE callsign = ?",
        (call,),
    ).fetchone()
    if existing is not None:
        conn.execute(
            "INSERT INTO callsigns_fts(callsigns_fts, rowid, callsign, name, city, state) VALUES('delete', ?, ?, ?, ?, ?)",
            (existing[0], existing[1], existing[2], existing[3] or "", existing[4] or ""),
        )
        conn.execute("DELETE FROM callsigns WHERE callsign = ?", (call,))


def build_ham_sqlite(
    db_path: Path,
    stations: list[dict[str, Any]],
    callsigns: list[dict[str, Any]],
    *,
    satellites: list[dict[str, Any]] | None = None,
    transponders: list[dict[str, Any]] | None = None,
    base_version: str = "2026-12-18",
    sequence: int = 1,
) -> dict[str, Any]:
    """Build or rebuild `ham_db.sqlite` (`R*Tree` + `FTS5`) cleanly."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(HAM_DB_DDL)
        with conn:
            for st in stations:
                _upsert_station_row(conn, st)
            for cs in callsigns:
                _upsert_callsign_row(conn, cs)
            for sat in satellites or []:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO satellites (norad_id, name, tle_line1, tle_line2, epoch_iso, status)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(sat["norad_id"]),
                        sat["name"],
                        sat["tle_line1"],
                        sat["tle_line2"],
                        sat.get("epoch_iso") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        sat.get("status") or "active",
                    ),
                )
            for tp in transponders or []:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO transponders (id, norad_id, description, uplink_mhz, downlink_mhz, mode, ctcss_hz, invert, source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tp["id"],
                        int(tp["norad_id"]),
                        tp.get("description") or "",
                        tp.get("uplink_mhz"),
                        tp.get("downlink_mhz"),
                        tp.get("mode"),
                        tp.get("ctcss_hz"),
                        int(tp.get("invert") or 0),
                        tp.get("source") or "satnogs",
                    ),
                )
            conn.executemany(
                "INSERT OR REPLACE INTO meta_versions (key, value) VALUES (?, ?)",
                [
                    ("base_version", base_version),
                    ("last_delta_seq", str(sequence)),
                    ("schema_version", "1"),
                ],
            )
    finally:
        conn.close()

    return {
        "db_path": str(db_path),
        "db_bytes": db_path.stat().st_size,
        "station_count": len(stations),
        "callsign_count": len(callsigns),
        "satellite_count": len(satellites or []),
        "base_version": base_version,
        "sequence": sequence,
    }


def _canonical_ops_bytes(payload_no_sig: dict[str, Any]) -> bytes:
    return json.dumps(payload_no_sig, separators=(",", ":"), sort_keys=True).encode("utf-8")


def compute_ham_delta(
    prev_stations: list[dict[str, Any]],
    next_stations: list[dict[str, Any]],
    prev_callsigns: list[dict[str, Any]],
    next_callsigns: list[dict[str, Any]],
    *,
    base_version: str,
    target_version: str,
    sequence: int,
    signing_seed: bytes,
    sources: list[str] | None = None,
    out_delta_path: Path | None = None,
) -> dict[str, Any]:
    """Compute a minimal Ed25519-signed `.hamdelta.json.gz` patch (`openmapzim.ham-delta.v1`)."""
    for src in sources or []:
        validate_ham_source(src)

    def _station_sig(s: dict[str, Any]) -> tuple[Any, ...]:
        return (
            s.get("kind"),
            s.get("callsign"),
            s.get("name"),
            round(float(s["lat"]), 6),
            round(float(s["lon"]), 6),
            s.get("elev_m"),
            s.get("freq_mhz"),
            s.get("offset_mhz"),
            s.get("tone_ctcss"),
            s.get("mode"),
            s.get("source"),
            s.get("meta_json"),
        )

    def _call_sig(c: dict[str, Any]) -> tuple[Any, ...]:
        return (
            c.get("country", "US"),
            c.get("name"),
            c.get("license_class", c.get("licenseClass", "")),
            c.get("city", ""),
            c.get("state", ""),
            c.get("zip", ""),
            c.get("grid4", ""),
            c.get("status", "A"),
        )

    prev_st_map = {s["id"]: s for s in prev_stations}
    next_st_map = {s["id"]: s for s in next_stations}
    st_upserts = [
        next_st_map[sid]
        for sid in sorted(next_st_map)
        if sid not in prev_st_map or _station_sig(prev_st_map[sid]) != _station_sig(next_st_map[sid])
    ]
    st_deletes = sorted(sid for sid in prev_st_map if sid not in next_st_map)

    prev_cs_map = {str(c["callsign"]).upper(): c for c in prev_callsigns}
    next_cs_map = {str(c["callsign"]).upper(): c for c in next_callsigns}
    cs_upserts = [
        next_cs_map[call]
        for call in sorted(next_cs_map)
        if call not in prev_cs_map or _call_sig(prev_cs_map[call]) != _call_sig(next_cs_map[call])
    ]
    cs_deletes = sorted(call for call in prev_cs_map if call not in next_cs_map)

    for st in st_upserts:
        validate_ham_source(str(st.get("source") or ""))
    for cs in cs_upserts:
        if cs.get("source"):
            validate_ham_source(str(cs["source"]))

    unsigned_body = {
        "schema": HAM_DELTA_SCHEMA,
        "baseVersion": base_version,
        "targetVersion": target_version,
        "sequence": int(sequence),
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": sorted(sources or []),
        "ops": {
            "stations": {"upsert": st_upserts, "delete": st_deletes},
            "callsigns": {"upsert": cs_upserts, "delete": cs_deletes},
        },
    }
    canon = _canonical_ops_bytes(unsigned_body)
    sha256_hex = hashlib.sha256(canon).hexdigest()
    sig_bytes = ed25519_sign(signing_seed, canon)
    signed_doc = dict(unsigned_body)
    signed_doc["sha256"] = sha256_hex
    signed_doc["sigEd25519"] = base64.b64encode(sig_bytes).decode("ascii")

    gz_bytes = gzip.compress(json.dumps(signed_doc, separators=(",", ":")).encode("utf-8"), mtime=0)
    if out_delta_path is not None:
        out_p = Path(out_delta_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(gz_bytes)

    return {
        "delta": signed_doc,
        "gz_bytes": gz_bytes,
        "gz_size": len(gz_bytes),
        "delta_path": str(out_delta_path) if out_delta_path else None,
        "station_upserts": len(st_upserts),
        "station_deletes": len(st_deletes),
        "callsign_upserts": len(cs_upserts),
        "callsign_deletes": len(cs_deletes),
    }


def apply_ham_delta_to_sqlite(
    db_path: Path,
    delta_gz_bytes: bytes,
    public_key_bytes: bytes,
) -> dict[str, Any]:
    """Verify Ed25519 signature + SHA256 and apply `.hamdelta.json.gz` in a single `BEGIN IMMEDIATE` transaction."""
    raw = gzip.decompress(delta_gz_bytes)
    doc = json.loads(raw.decode("utf-8"))
    if doc.get("schema") != HAM_DELTA_SCHEMA:
        raise ValueError(f"Invalid delta schema: {doc.get('schema')!r}")

    sig_b64 = doc.get("sigEd25519")
    sha_claimed = doc.get("sha256")
    if not isinstance(sig_b64, str) or not isinstance(sha_claimed, str):
        raise ValueError("Missing sha256 or sigEd25519 in hamdelta payload")

    unsigned = {k: v for k, v in doc.items() if k not in ("sha256", "sigEd25519")}
    canon = _canonical_ops_bytes(unsigned)
    sha_actual = hashlib.sha256(canon).hexdigest()
    if sha_actual != sha_claimed:
        raise ValueError("HamDelta SHA-256 mismatch; aborting without modifying SQLite")

    sig_bytes = base64.b64decode(sig_b64)
    if not ed25519_verify(public_key_bytes, canon, sig_bytes):
        raise ValueError("HamDelta Ed25519 signature verification failed; transaction aborted")

    ops = doc.get("ops") or {}
    st_ops = ops.get("stations") or {}
    cs_ops = ops.get("callsigns") or {}

    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for sid in st_ops.get("delete") or []:
            _delete_station_row(conn, str(sid))
        for st in st_ops.get("upsert") or []:
            _upsert_station_row(conn, st)
        for call in cs_ops.get("delete") or []:
            _delete_callsign_row(conn, str(call))
        for cs in cs_ops.get("upsert") or []:
            _upsert_callsign_row(conn, cs)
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

    return {
        "applied": True,
        "sequence": doc.get("sequence"),
        "target_version": doc.get("targetVersion"),
    }


def check_batch_sanity_gates(
    stations: list[dict[str, Any]],
    callsigns: list[dict[str, Any]],
    *,
    prev_manifest: dict[str, Any] | None = None,
    max_drop_ratio: float = 0.15,
    max_surge_ratio: float = 2.0,
) -> None:
    """Enforce pre-publish sanity gates: allowlist, valid WGS84, and row-count drift guard."""
    for st in stations:
        validate_ham_source(str(st.get("source") or ""))
        lat = float(st["lat"])
        lon = float(st["lon"])
        if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError(f"Sanity gate failed: out-of-range WGS84 coords on {st.get('id')}")
    for cs in callsigns:
        if cs.get("source"):
            validate_ham_source(str(cs["source"]))
        if not str(cs.get("callsign") or "").strip():
            raise ValueError("Sanity gate failed: empty callsign primary key")

    if prev_manifest:
        for label, cur_count, prev_key in (
            ("stations", len(stations), "station_count"),
            ("callsigns", len(callsigns), "callsign_count"),
        ):
            prev_count = int(prev_manifest.get(prev_key) or 0)
            if prev_count > 0:
                drop_ratio = (prev_count - cur_count) / prev_count
                if drop_ratio > max_drop_ratio:
                    raise ValueError(
                        f"Sanity gate aborted publish: {label} dropped {drop_ratio * 100:.1f}% "
                        f"({prev_count} -> {cur_count}, max allowed drop {max_drop_ratio * 100:.0f}%)"
                    )
                surge_ratio = (cur_count - prev_count) / prev_count
                if surge_ratio > max_surge_ratio:
                    raise ValueError(
                        f"Sanity gate aborted publish: {label} surged {surge_ratio * 100:.1f}% "
                        f"({prev_count} -> {cur_count}, max allowed surge {max_surge_ratio * 100:.0f}%)"
                    )


def run_ham_batch(
    output_dir: Path,
    stations: list[dict[str, Any]],
    callsigns: list[dict[str, Any]],
    *,
    satellites: list[dict[str, Any]] | None = None,
    transponders: list[dict[str, Any]] | None = None,
    prev_stations: list[dict[str, Any]] | None = None,
    prev_callsigns: list[dict[str, Any]] | None = None,
    prev_manifest: dict[str, Any] | None = None,
    signing_seed: bytes | None = None,
    version: str = "2026-12-18",
    sequence: int = 1,
) -> dict[str, Any]:
    """Execute CPU-only HamZIM batch pipeline with pre-publish sanity gates and Ed25519 signing."""
    check_batch_sanity_gates(stations, callsigns, prev_manifest=prev_manifest)

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    seed, pubkey = generate_ed25519_keypair(signing_seed)

    db_path = out_dir / "ham_db.sqlite"
    db_info = build_ham_sqlite(
        db_path,
        stations,
        callsigns,
        satellites=satellites,
        transponders=transponders,
        base_version=version,
        sequence=sequence,
    )

    delta_info: dict[str, Any] | None = None
    if prev_stations is not None or prev_callsigns is not None:
        delta_path = out_dir / f"ham_delta_{version.replace('-', '')}.hamdelta.json.gz"
        delta_info = compute_ham_delta(
            prev_stations or [],
            stations,
            prev_callsigns or [],
            callsigns,
            base_version=str((prev_manifest or {}).get("version") or "prev"),
            target_version=version,
            sequence=sequence,
            signing_seed=seed,
            out_delta_path=delta_path,
        )

    manifest = {
        "schema": "openmapzim.ham-batch-manifest.v1",
        "version": version,
        "sequence": sequence,
        "station_count": len(stations),
        "callsign_count": len(callsigns),
        "satellite_count": len(satellites or []),
        "db_path": str(db_path),
        "db_bytes": db_info["db_bytes"],
        "delta_path": delta_info["delta_path"] if delta_info else None,
        "delta_bytes": delta_info["gz_size"] if delta_info else 0,
        "public_key_hex": pubkey.hex(),
    }
    manifest_bytes = json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode("utf-8")
    manifest["sigEd25519"] = base64.b64encode(ed25519_sign(seed, manifest_bytes)).decode("ascii")
    (out_dir / "ham_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
