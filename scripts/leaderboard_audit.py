#!/usr/bin/env python3
"""Local DuckDB / SQLite3 anti-cheat audit and Parquet sink blueprint validator.

Executes the exact SQL statements in ``deploy/leaderboard-worker/audit.sql`` using
``duckdb`` when installed, and otherwise parses and executes the exact SQL
statements inside Python stdlib ``sqlite3`` so offline validation and SQLite/DuckDB
queries cannot drift.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Iterable

try:
    import duckdb as _duckdb  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional runtime
    _duckdb = None

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_AUDIT_SQL_PATH = REPO_ROOT / "deploy" / "leaderboard-worker" / "audit.sql"
DEFAULT_PIPELINE_SINK_PATH = REPO_ROOT / "deploy" / "leaderboard-worker" / "pipeline_sink.json"

REQUIRED_TELEMETRY_COLUMNS = (
    "seeder_lid",
    "downloader_lid",
    "pack_blake3_root",
    "pack_size_bytes",
    "verified_bytes",
    "credited_bytes",
    "hour_epoch",
    "rarity_multiplier",
    "asn_hmac",
    "receipt_sha256",
    "ingested_at",
    "dt",
    "hr",
)

FORBIDDEN_PII_COLUMNS = {
    "ip",
    "ip_address",
    "client_ip",
    "remote_addr",
    "endpoint_id",
    "shipping_address",
    "email",
    "name",
    "phone",
}

_QUERY_HEADER_RE = re.compile(r"^--\s*@query:\s*([A-Za-z0-9_]+)\s*$")


@dataclass(frozen=True)
class SinkValidationResult:
    valid: bool
    bucket: str
    format: str
    partition_fields: list[str]
    path_pattern: str
    columns: list[str]
    errors: list[str]


def validate_pipeline_sink(
    sink_path: Path | str = DEFAULT_PIPELINE_SINK_PATH,
) -> dict[str, Any]:
    """Validate the Basin Pipelines R2 Apache Parquet sink blueprint and zero-PII schema."""
    p = Path(sink_path)
    data = json.loads(p.read_text(encoding="utf-8"))
    errors: list[str] = []

    dest = data.get("destination") or {}
    if dest.get("type") != "r2":
        errors.append(f"destination.type must be 'r2', got {dest.get('type')!r}")
    if dest.get("format") != "parquet":
        errors.append(f"destination.format must be 'parquet', got {dest.get('format')!r}")

    part = dest.get("partitioning") or {}
    part_fields = list(part.get("fields") or [])
    if "dt" not in part_fields or "hr" not in part_fields:
        errors.append(f"partitioning.fields must include 'dt' and 'hr', got {part_fields!r}")
    path_pattern = str(part.get("path_pattern") or "")
    if "dt=" not in path_pattern or "hr=" not in path_pattern:
        errors.append(f"partitioning.path_pattern must contain dt= and hr=, got {path_pattern!r}")

    columns_raw = data.get("columns") or []
    column_names = [str(c.get("name") or "") for c in columns_raw if isinstance(c, dict)]
    col_set = set(column_names)
    for req in REQUIRED_TELEMETRY_COLUMNS:
        if req not in col_set:
            errors.append(f"missing required telemetry column: {req}")
    for col in column_names:
        if col.lower() in FORBIDDEN_PII_COLUMNS:
            errors.append(f"forbidden PII column present in sink schema: {col}")

    priv = data.get("privacy_invariants") or {}
    if priv.get("raw_ip_persisted") is not False:
        errors.append("privacy_invariants.raw_ip_persisted must be false")
    if priv.get("pii_fields_allowed") is not False:
        errors.append("privacy_invariants.pii_fields_allowed must be false")

    result = SinkValidationResult(
        valid=len(errors) == 0,
        bucket=str(dest.get("bucket") or ""),
        format=str(dest.get("format") or ""),
        partition_fields=part_fields,
        path_pattern=path_pattern,
        columns=column_names,
        errors=errors,
    )
    if errors:
        raise ValueError("Invalid pipeline_sink.json: " + "; ".join(errors))
    return asdict(result)


def parse_audit_queries(sql_path: Path | str = DEFAULT_AUDIT_SQL_PATH) -> dict[str, str]:
    """Parse named ``-- @query: <name>`` SQL statements from ``audit.sql``."""
    text = Path(sql_path).read_text(encoding="utf-8")
    queries: dict[str, str] = {}
    current_name: str | None = None
    buf: list[str] = []

    for line in text.splitlines():
        m = _QUERY_HEADER_RE.match(line.strip())
        if m:
            if current_name is not None:
                stmt = "\n".join(buf).strip().rstrip(";").strip()
                if stmt:
                    queries[current_name] = stmt
            current_name = m.group(1)
            buf = []
            continue
        if current_name is not None:
            buf.append(line)

    if current_name is not None:
        stmt = "\n".join(buf).strip().rstrip(";").strip()
        if stmt:
            queries[current_name] = stmt

    expected = {"closed_loop_clusters", "pack_cap_violations", "sybil_asn_bursts"}
    missing = expected - set(queries)
    if missing:
        raise ValueError(f"{sql_path} missing expected audit queries: {sorted(missing)}")
    return queries


def load_receipt_records(input_path: Path | str) -> list[dict[str, Any]]:
    """Load telemetry receipt records from JSON, JSONL, or Parquet."""
    p = Path(input_path)
    suffix = p.suffix.lower()
    if suffix == ".parquet":
        if _duckdb is not None:
            conn = _duckdb.connect(":memory:")
            rel = conn.execute("SELECT * FROM read_parquet(?)", [str(p)])
            cols = [d[0] for d in rel.description]
            return [dict(zip(cols, row)) for row in rel.fetchall()]
        try:
            import pyarrow.parquet as pq  # type: ignore[import-not-found]

            return pq.read_table(p).to_pylist()
        except ImportError as exc:
            raise RuntimeError(
                "Reading .parquet files requires duckdb or pyarrow; pass .json/.jsonl in offline stdlib mode"
            ) from exc

    raw = p.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    if suffix in {".jsonl", ".ndjson"}:
        return [json.loads(line) for line in raw.splitlines() if line.strip()]

    parsed = json.loads(raw)
    if isinstance(parsed, list):
        return [dict(r) for r in parsed]
    if isinstance(parsed, dict):
        if isinstance(parsed.get("records"), list):
            return [dict(r) for r in parsed["records"]]
        if isinstance(parsed.get("receipts"), list):
            return [dict(r) for r in parsed["receipts"]]
    raise ValueError(f"Unsupported JSON structure in {p}")


def _normalize_record(rec: dict[str, Any]) -> dict[str, Any]:
    for forbidden in FORBIDDEN_PII_COLUMNS:
        if forbidden in rec and rec[forbidden] is not None:
            raise ValueError(f"Telemetry record contains forbidden PII field {forbidden!r}")
    verified = int(rec["verified_bytes"])
    credited = int(rec.get("credited_bytes", verified))
    hour_epoch = int(rec["hour_epoch"])
    pack_size = int(rec["pack_size_bytes"])
    rarity = float(rec.get("rarity_multiplier", 1.0))
    return {
        "seeder_lid": str(rec["seeder_lid"]),
        "downloader_lid": str(rec["downloader_lid"]),
        "pack_blake3_root": str(rec["pack_blake3_root"]),
        "pack_size_bytes": pack_size,
        "verified_bytes": verified,
        "credited_bytes": credited,
        "hour_epoch": hour_epoch,
        "rarity_multiplier": rarity,
        "asn_hmac": str(rec["asn_hmac"]),
        "receipt_sha256": str(rec.get("receipt_sha256", "")),
        "ingested_at": str(rec.get("ingested_at", "2026-12-19T00:00:00Z")),
        "dt": str(rec.get("dt", "2026-12-19")),
        "hr": str(rec.get("hr", "00")),
    }


def _create_sqlite_staging(conn: sqlite3.Connection, records: Iterable[dict[str, Any]]) -> int:
    conn.execute(
        """
        CREATE TABLE receipts_parquet (
            seeder_lid TEXT NOT NULL,
            downloader_lid TEXT NOT NULL,
            pack_blake3_root TEXT NOT NULL,
            pack_size_bytes INTEGER NOT NULL,
            verified_bytes INTEGER NOT NULL,
            credited_bytes INTEGER NOT NULL,
            hour_epoch INTEGER NOT NULL,
            rarity_multiplier REAL NOT NULL,
            asn_hmac TEXT NOT NULL,
            receipt_sha256 TEXT NOT NULL,
            ingested_at TEXT NOT NULL,
            dt TEXT NOT NULL,
            hr TEXT NOT NULL
        )
        """
    )
    rows = [_normalize_record(r) for r in records]
    conn.executemany(
        """
        INSERT INTO receipts_parquet (
            seeder_lid, downloader_lid, pack_blake3_root, pack_size_bytes,
            verified_bytes, credited_bytes, hour_epoch, rarity_multiplier,
            asn_hmac, receipt_sha256, ingested_at, dt, hr
        ) VALUES (
            :seeder_lid, :downloader_lid, :pack_blake3_root, :pack_size_bytes,
            :verified_bytes, :credited_bytes, :hour_epoch, :rarity_multiplier,
            :asn_hmac, :receipt_sha256, :ingested_at, :dt, :hr
        )
        """,
        rows,
    )
    conn.commit()
    return len(rows)


def _run_queries_sqlite3(
    records: Iterable[dict[str, Any]],
    queries: dict[str, str],
) -> tuple[int, dict[str, list[dict[str, Any]]]]:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        count = _create_sqlite_staging(conn, records)
        findings: dict[str, list[dict[str, Any]]] = {}
        for name, sql in queries.items():
            cur = conn.execute(sql)
            findings[name] = [dict(row) for row in cur.fetchall()]
        return count, findings
    finally:
        conn.close()


def _run_queries_duckdb(
    records: Iterable[dict[str, Any]],
    queries: dict[str, str],
    parquet_path: Path | None = None,
) -> tuple[int, dict[str, list[dict[str, Any]]]]:
    assert _duckdb is not None
    conn = _duckdb.connect(":memory:")
    try:
        if parquet_path is not None and parquet_path.suffix.lower() == ".parquet":
            conn.execute(
                "CREATE OR REPLACE TEMP VIEW receipts_parquet AS SELECT * FROM read_parquet(?)",
                [str(parquet_path)],
            )
            count_row = conn.execute("SELECT COUNT(*) FROM receipts_parquet").fetchone()
            count = int(count_row[0]) if count_row else 0
        else:
            rows = [_normalize_record(r) for r in records]
            conn.execute(
                """
                CREATE TABLE receipts_parquet (
                    seeder_lid VARCHAR,
                    downloader_lid VARCHAR,
                    pack_blake3_root VARCHAR,
                    pack_size_bytes BIGINT,
                    verified_bytes BIGINT,
                    credited_bytes BIGINT,
                    hour_epoch BIGINT,
                    rarity_multiplier DOUBLE,
                    asn_hmac VARCHAR,
                    receipt_sha256 VARCHAR,
                    ingested_at VARCHAR,
                    dt VARCHAR,
                    hr VARCHAR
                )
                """
            )
            if rows:
                conn.executemany(
                    "INSERT INTO receipts_parquet VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            r["seeder_lid"],
                            r["downloader_lid"],
                            r["pack_blake3_root"],
                            r["pack_size_bytes"],
                            r["verified_bytes"],
                            r["credited_bytes"],
                            r["hour_epoch"],
                            r["rarity_multiplier"],
                            r["asn_hmac"],
                            r["receipt_sha256"],
                            r["ingested_at"],
                            r["dt"],
                            r["hr"],
                        )
                        for r in rows
                    ],
                )
            count = len(rows)

        findings: dict[str, list[dict[str, Any]]] = {}
        for name, sql in queries.items():
            rel = conn.execute(sql)
            cols = [d[0] for d in rel.description]
            findings[name] = [dict(zip(cols, row)) for row in rel.fetchall()]
        return count, findings
    finally:
        conn.close()


def run_audit(
    records_or_path: Path | str | list[dict[str, Any]],
    *,
    audit_sql_path: Path | str = DEFAULT_AUDIT_SQL_PATH,
    pipeline_sink_path: Path | str = DEFAULT_PIPELINE_SINK_PATH,
    engine: str = "auto",
) -> dict[str, Any]:
    """Run anti-cheat queries from ``audit.sql`` and validate ``pipeline_sink.json``."""
    sink_meta = validate_pipeline_sink(pipeline_sink_path)
    queries = parse_audit_queries(audit_sql_path)

    parquet_path: Path | None = None
    if isinstance(records_or_path, (Path, str)):
        p = Path(records_or_path)
        if p.suffix.lower() == ".parquet":
            parquet_path = p
            records = [] if _duckdb is not None and engine != "sqlite3" else load_receipt_records(p)
        else:
            records = load_receipt_records(p)
    else:
        records = list(records_or_path)

    selected_engine = engine
    if selected_engine == "auto":
        selected_engine = "duckdb" if _duckdb is not None else "sqlite3"

    if selected_engine == "duckdb":
        if _duckdb is None:
            raise RuntimeError("duckdb engine requested but duckdb package is not installed")
        count, findings = _run_queries_duckdb(records, queries, parquet_path=parquet_path)
    elif selected_engine == "sqlite3":
        count, findings = _run_queries_sqlite3(records, queries)
    else:
        raise ValueError(f"Unsupported engine {engine!r}; expected 'auto', 'duckdb', or 'sqlite3'")

    clean = all(len(rows) == 0 for rows in findings.values())
    return {
        "engine": selected_engine,
        "audit_sql_path": str(audit_sql_path),
        "record_count": count,
        "pipeline_sink_valid": sink_meta["valid"],
        "pipeline_sink": sink_meta,
        "findings": findings,
        "clean": clean,
    }


def _smoke_records() -> list[dict[str, Any]]:
    pack_a = "aa" * 32
    pack_b = "bb" * 32
    return [
        # Healthy seeder: 3 distinct downloaders across 3 ASNs, <= 60% share, within 1x cap
        {
            "seeder_lid": "11" * 12,
            "downloader_lid": "21" * 12,
            "pack_blake3_root": pack_a,
            "pack_size_bytes": 131072,
            "verified_bytes": 32768,
            "credited_bytes": 32768,
            "hour_epoch": 500000,
            "asn_hmac": "asn_h1",
        },
        {
            "seeder_lid": "11" * 12,
            "downloader_lid": "22" * 12,
            "pack_blake3_root": pack_a,
            "pack_size_bytes": 131072,
            "verified_bytes": 32768,
            "credited_bytes": 32768,
            "hour_epoch": 500000,
            "asn_hmac": "asn_h2",
        },
        {
            "seeder_lid": "11" * 12,
            "downloader_lid": "23" * 12,
            "pack_blake3_root": pack_a,
            "pack_size_bytes": 131072,
            "verified_bytes": 32768,
            "credited_bytes": 32768,
            "hour_epoch": 500000,
            "asn_hmac": "asn_h3",
        },
        # Reciprocal closed-loop wash pair + 1x pack cap breach
        {
            "seeder_lid": "aa" * 12,
            "downloader_lid": "bb" * 12,
            "pack_blake3_root": pack_b,
            "pack_size_bytes": 65536,
            "verified_bytes": 65536,
            "credited_bytes": 65536,
            "hour_epoch": 500001,
            "asn_hmac": "asn_wash1",
        },
        {
            "seeder_lid": "aa" * 12,
            "downloader_lid": "bb" * 12,
            "pack_blake3_root": pack_b,
            "pack_size_bytes": 65536,
            "verified_bytes": 32768,
            "credited_bytes": 32768,
            "hour_epoch": 500002,
            "asn_hmac": "asn_wash1",
        },
        {
            "seeder_lid": "bb" * 12,
            "downloader_lid": "aa" * 12,
            "pack_blake3_root": pack_b,
            "pack_size_bytes": 65536,
            "verified_bytes": 65536,
            "credited_bytes": 65536,
            "hour_epoch": 500001,
            "asn_hmac": "asn_wash2",
        },
        # Sybil single-ASN burst (3 distinct downloaders on identical asn_hmac)
        {
            "seeder_lid": "cc" * 12,
            "downloader_lid": "d1" * 12,
            "pack_blake3_root": pack_a,
            "pack_size_bytes": 131072,
            "verified_bytes": 16384,
            "credited_bytes": 16384,
            "hour_epoch": 500003,
            "asn_hmac": "asn_sybil_same",
        },
        {
            "seeder_lid": "cc" * 12,
            "downloader_lid": "d2" * 12,
            "pack_blake3_root": pack_a,
            "pack_size_bytes": 131072,
            "verified_bytes": 16384,
            "credited_bytes": 16384,
            "hour_epoch": 500003,
            "asn_hmac": "asn_sybil_same",
        },
        {
            "seeder_lid": "cc" * 12,
            "downloader_lid": "d3" * 12,
            "pack_blake3_root": pack_a,
            "pack_size_bytes": 131072,
            "verified_bytes": 16384,
            "credited_bytes": 16384,
            "hour_epoch": 500003,
            "asn_hmac": "asn_sybil_same",
        },
    ]


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run NoSignalMesh seeder leaderboard DuckDB/SQLite anti-cheat audit and validate R2 Parquet sink.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        help="Path to receipts JSON, JSONL, or Parquet file.",
    )
    parser.add_argument(
        "--audit-sql",
        type=Path,
        default=DEFAULT_AUDIT_SQL_PATH,
        help="Path to canonical audit.sql file.",
    )
    parser.add_argument(
        "--pipeline-sink",
        type=Path,
        default=DEFAULT_PIPELINE_SINK_PATH,
        help="Path to Cloudflare Basin pipeline_sink.json blueprint.",
    )
    parser.add_argument(
        "--engine",
        choices=("auto", "duckdb", "sqlite3"),
        default="auto",
        help="SQL audit engine ('auto' uses duckdb when installed, else sqlite3).",
    )
    parser.add_argument(
        "--validate-sink-only",
        action="store_true",
        help="Only validate pipeline_sink.json and audit.sql syntax without reading receipts.",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Run an embedded synthetic smoke audit covering wash-trading, pack caps, and Sybil ASN bursts.",
    )
    parser.add_argument(
        "--fail-on-findings",
        action="store_true",
        help="Exit with status 2 if any anti-cheat audit findings are detected.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON output (always printed cleanly to stdout).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.validate_sink_only:
        sink_res = validate_pipeline_sink(args.pipeline_sink)
        queries = parse_audit_queries(args.audit_sql)
        print(
            json.dumps(
                {
                    "pipeline_sink_valid": sink_res["valid"],
                    "pipeline_sink": sink_res,
                    "audit_queries": sorted(queries.keys()),
                },
                indent=2,
            )
        )
        return 0

    if args.smoke:
        report = run_audit(
            _smoke_records(),
            audit_sql_path=args.audit_sql,
            pipeline_sink_path=args.pipeline_sink,
            engine=args.engine,
        )
        print(json.dumps(report, indent=2))
        assert report["pipeline_sink_valid"] is True
        assert any(r["seeder_lid"] == "aa" * 12 for r in report["findings"]["closed_loop_clusters"])
        assert any(r["seeder_lid"] == "aa" * 12 for r in report["findings"]["pack_cap_violations"])
        assert any(r["asn_hmac"] == "asn_sybil_same" for r in report["findings"]["sybil_asn_bursts"])
        assert not any(r["seeder_lid"] == "11" * 12 for r in report["findings"]["closed_loop_clusters"])
        return 0

    if args.input is None:
        parser.error("Provide --input <path>, --smoke, or --validate-sink-only")

    report = run_audit(
        args.input,
        audit_sql_path=args.audit_sql,
        pipeline_sink_path=args.pipeline_sink,
        engine=args.engine,
    )
    print(json.dumps(report, indent=2))
    if args.fail_on_findings and not report["clean"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
