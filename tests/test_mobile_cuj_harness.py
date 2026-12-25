"""Unit & local-HTTP integration tests for the Mobile CUJ Validation Suite.

Covers:
  - ZIM magic header classification (`ZIM\\x04`, `NSMSLIC1`, `ZIDX`, unknown)
  - Simulator `missions/` sandbox forensics
  - DNS TXT `_nosignalmesh.<domain>` record parser
  - XCUITest stdout parser (`[CUJ_RESULT]` markers + XCTest `Test Case` lines)
  - Simulator unified log audit (clean vs Swift/ObjC/JS exceptions + loopback hits)
  - Live local HTTP 206 + CORS validation for CUJ-9 (`probe_mesh_node`)
  - Live local HTTP 206 + CORS validation for CUJ-5 (`probe_r2_and_bootstrap`)
  - Markdown/JSON report generation and non-zero exit codes on failures
  - Public-repo hygiene verification on the CUJ suite files
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import threading
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "run_mobile_cuj_validation.py"
SWIFT_UI_TEST_PATH = (
    REPO_ROOT
    / "apps"
    / "mobile-companion"
    / "ios"
    / "App"
    / "AppUITests"
    / "MobileCujUITests.swift"
)


def _load_cuj_module() -> Any:
    spec = importlib.util.spec_from_file_location("run_mobile_cuj_validation", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


cuj = _load_cuj_module()


# ---------------------------------------------------------------------------
# Magic-Byte & Sandbox Forensics
# ---------------------------------------------------------------------------


def test_classify_zim_magic_headers() -> None:
    assert cuj.classify_zim_magic(b"ZIM\x04\x06\x00\x00\x00") == "ZIMv4"
    assert cuj.classify_zim_magic(b"NSMSLIC1\x01\x00\x00\x00") == "NSMSLIC1"
    assert cuj.classify_zim_magic(b"ZIDX\x00\x01\x00\x00") == "ZIDX"
    assert cuj.classify_zim_magic(b"PK\x03\x04") == "unknown"
    assert cuj.classify_zim_magic(b"") == "unknown"


def test_inspect_missions_dir_counts_full_and_sliced_zims(tmp_path: Path) -> None:
    missions = tmp_path / "missions"
    missions.mkdir()
    cuj.write_minimal_synthetic_zim(missions / "world_base.zim")
    (missions / "zion_slice.zim").write_bytes(b"NSMSLIC1" + b"\x00" * 512)
    cuj.write_minimal_synthetic_zim_idx(missions / "zion_slice.zim.idx")
    (missions / "corrupt.zim").write_bytes(b"BAD!" + b"\x00" * 64)

    info = cuj.inspect_missions_dir(missions)
    assert info["exists"] is True
    assert info["full_zim_count"] == 1
    assert info["slice_zim_count"] == 1
    assert info["unknown_zim_count"] == 1
    assert len(info["zim_files"]) == 3
    assert len(info["idx_files"]) == 1
    assert info["idx_files"][0]["magic"] == "ZIDX"


# ---------------------------------------------------------------------------
# DNS TXT Parser
# ---------------------------------------------------------------------------


def test_parse_dns_txt_record_valid_and_invalid() -> None:
    pk = "8ac279054ac5f08f94328fdd5aac058a05aff1a33f081aae2d594afff7561545"
    raw = f'"v=nsm1;url=https://bootstrap.nosignalmaps.com/v1/bootstrap.json;pk={pk}"'
    parsed = cuj.parse_dns_txt_record(raw)
    assert parsed["valid"] is True
    assert parsed["version"] == "nsm1"
    assert parsed["url"] == "https://bootstrap.nosignalmaps.com/v1/bootstrap.json"
    assert parsed["pk"] == pk

    bad = cuj.parse_dns_txt_record('"v=spf1 include:_spf.example.com ~all"')
    assert bad["valid"] is False
    assert bad["valid_pk"] is False


# ---------------------------------------------------------------------------
# XCUITest Output & Log Forensics Parsers
# ---------------------------------------------------------------------------


def test_parse_xcuitest_output_combines_markers_and_durations() -> None:
    sample_output = "\n".join(
        [
            '[CUJ_RESULT] {"cuj":"CUJ-1","detail":"webView=true, dock=true","status":"PASS"}',
            "Test Case '-[AppUITests.MobileCujUITests testCUJ1_ColdLaunchAndBundledWorldMap]' passed (6.421 seconds).",
            '[CUJ_RESULT] {"cuj":"CUJ-6","detail":"los=true, viewshed=true, route=true","status":"PASS"}',
            "Test Case '-[AppUITests.MobileCujUITests testCUJ6_MobileTacticalToolsLive]' passed (14.200 seconds).",
            "Test Case '-[AppUITests.MobileCujUITests testCUJ7_FieldNotesV2Live]' failed (3.150 seconds).",
        ]
    )
    outcomes = cuj.parse_xcuitest_output(sample_output)
    assert outcomes["CUJ-1"].status == "PASS"
    assert outcomes["CUJ-1"].duration_s == pytest.approx(6.421)
    assert "webView=true" in outcomes["CUJ-1"].detail
    assert outcomes["CUJ-6"].status == "PASS"
    assert outcomes["CUJ-7"].status == "FAIL"


def test_audit_simulator_logs_clean_and_dirty() -> None:
    clean_log = "\n".join(
        [
            "2026-12-25 01:20:01 App NoSignalLoopback listening on http://127.0.0.1:49210",
            "2026-12-25 01:20:02 App GET /content/world_base/tiles/4/3/6 200 OK",
        ]
    )
    clean_audit = cuj.audit_simulator_logs(clean_log)
    assert clean_audit["clean"] is True
    assert clean_audit["exception_count"] == 0
    assert clean_audit["loopback_activity_hits"] >= 2

    dirty_log = "\n".join(
        [
            "2026-12-25 01:20:01 App Unhandled Promise Rejection: TypeError: null is not an object",
            "2026-12-25 01:20:02 App Fatal error: unexpectedly found nil while unwrapping an Optional",
        ]
    )
    dirty_audit = cuj.audit_simulator_logs(dirty_log)
    assert dirty_audit["clean"] is False
    assert dirty_audit["exception_count"] == 2


# ---------------------------------------------------------------------------
# Local Real-Socket HTTP Integration Tests (CUJ-9 & CUJ-5)
# ---------------------------------------------------------------------------


def _start_test_server(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[ThreadingHTTPServer, str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, f"http://127.0.0.1:{port}"


def _make_mock_mesh_and_r2_handler(
    *,
    enable_cors: bool = True,
    enable_206: bool = True,
    pubkey_hex: str = "8ac279054ac5f08f94328fdd5aac058a05aff1a33f081aae2d594afff7561545",
) -> type[BaseHTTPRequestHandler]:
    zim_bytes = b"ZIM\x04\x06\x00\x00\x00" + (b"\x00" * 512)
    idx_bytes = b"ZIDX\x00\x01\x00\x00" + (b"\x00" * 256)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _write_cors(self) -> None:
            if not enable_cors:
                return
            origin = self.headers.get("Origin")
            if origin in cuj.CORS_ORIGINS:
                self.send_header("Access-Control-Allow-Origin", origin)
            else:
                self.send_header("Access-Control-Allow-Origin", "*")

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self._write_cors()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_blob(self, blob: bytes) -> None:
            rng = self.headers.get("Range")
            if rng and enable_206 and rng.startswith("bytes="):
                spec = rng.split("=", 1)[1]
                start_s, end_s = spec.split("-", 1)
                start = int(start_s)
                end = min(len(blob) - 1, int(end_s) if end_s else len(blob) - 1)
                chunk = blob[start : end + 1]
                self.send_response(206)
                self._write_cors()
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(blob)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            self.send_response(200)
            self._write_cors()
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._write_cors()
            self.end_headers()

        def do_GET(self) -> None:
            base = f"http://127.0.0.1:{self.server.server_address[1]}"
            if self.path == "/api/mesh/health":
                self._send_json(200, {"ok": True, "node_connected": True, "mdns_enabled": True})
            elif self.path in ("/api/catalog.json", "/v1/catalog.json"):
                self._send_json(
                    200,
                    {
                        "packs": [
                            {
                                "filename": "sample_pack.zim",
                                "title": "Sample Pack",
                                "project": "terrain",
                                "url": f"{base}/downloads/sample_pack.zim",
                                "idx_url": f"{base}/downloads/sample_pack.zim.idx",
                                "size_bytes": len(zim_bytes),
                            }
                        ]
                    },
                )
            elif self.path == "/v1/bootstrap.json":
                self._send_json(
                    200,
                    {
                        "schema": "nosignalmaps.bootstrap.v1",
                        "channel": "prod",
                        "catalog_seq": 42,
                        "issued_at": "2026-12-01T00:00:00Z",
                        "expires_at": "2027-12-01T00:00:00Z",
                        "catalog_url": f"{base}/v1/catalog.json",
                        "mesh_seeds": [{"endpoint_id": "a" * 64, "role": "seed"}],
                        "http_mirrors": [{"id": "r2", "label": "Test Mirror", "url": f"{base}/downloads", "priority": 1}],
                        "seed_gate": {"url": f"{base}/seed-gate/lease", "requires_token": False},
                        "publisher_pubkey": pubkey_hex,
                        "signature_alg": "ed25519",
                        "signature": "b" * 128,
                    },
                )
            elif self.path == "/seed-gate/lease":
                self._send_json(400, {"error": "missing_fields"})
            elif self.path == "/v1/directory.json":
                self._send_json(200, {"profiles": [{"id": "alpine", "name": "Alpine"}]})
            elif self.path == "/privacy":
                body = (b"<html><body><h1>NoSignalMaps Privacy Policy</h1>" + b"Zero tracking. " * 20 + b"</body></html>")
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/downloads/sample_pack.zim":
                self._send_blob(zim_bytes)
            elif self.path == "/downloads/sample_pack.zim.idx":
                self._send_blob(idx_bytes)
            else:
                self.send_response(404)
                self.end_headers()

    return Handler


def test_probe_three_node_matrix_pass_and_fail() -> None:
    srv_ok, url_ok = _start_test_server(_make_mock_mesh_and_r2_handler(enable_cors=True, enable_206=True))
    srv_bad, url_bad = _start_test_server(_make_mock_mesh_and_r2_handler(enable_cors=True, enable_206=False))
    try:
        outcome_pass = cuj.probe_three_node_matrix([("node_a", url_ok)])
        assert outcome_pass.status == "PASS"
        assert outcome_pass.evidence["nodes"][0]["catalog"]["pack_count"] == 1
        assert outcome_pass.evidence["nodes"][0]["range_206_zim"]["status"] == 206
        assert outcome_pass.evidence["nodes"][0]["range_206_zim"]["magic"] == "ZIMv4"
        assert outcome_pass.evidence["nodes"][0]["range_206_idx"]["status"] == 206

        outcome_fail = cuj.probe_three_node_matrix([("node_a", url_ok), ("node_b", url_bad)])
        assert outcome_fail.status == "FAIL"
        assert outcome_fail.evidence["failed_count"] == 1
    finally:
        srv_ok.shutdown()
        srv_bad.shutdown()


def test_probe_r2_and_bootstrap_pass_and_cors_failure() -> None:
    pk = "8ac279054ac5f08f94328fdd5aac058a05aff1a33f081aae2d594afff7561545"
    fake_dns = lambda _host: (
        True,
        [f'"v=nsm1;url=https://bootstrap.nosignalmaps.com/v1/bootstrap.json;pk={pk}"'],
        "",
    )

    srv_ok, base_ok = _start_test_server(_make_mock_mesh_and_r2_handler(enable_cors=True, enable_206=True, pubkey_hex=pk))
    srv_nocors, base_nocors = _start_test_server(
        _make_mock_mesh_and_r2_handler(enable_cors=False, enable_206=True, pubkey_hex=pk)
    )
    try:
        res_ok = cuj.probe_r2_and_bootstrap(
            bootstrap_url=f"{base_ok}/v1/bootstrap.json",
            ui_directory_url=f"{base_ok}/v1/directory.json",
            privacy_url=f"{base_ok}/privacy",
            dns_query_fn=fake_dns,
        )
        assert res_ok.status == "PASS", res_ok.detail
        assert res_ok.evidence["dns_txt"]["passed"] is True
        assert res_ok.evidence["http_mirrors"]["passed"] is True
        assert res_ok.evidence["seed_gate"]["passed"] is True
        assert res_ok.evidence["ui_directory"]["passed"] is True
        assert res_ok.evidence["privacy_page"]["passed"] is True

        res_bad = cuj.probe_r2_and_bootstrap(
            bootstrap_url=f"{base_nocors}/v1/bootstrap.json",
            ui_directory_url=f"{base_nocors}/v1/directory.json",
            privacy_url=f"{base_nocors}/privacy",
            dns_query_fn=fake_dns,
        )
        assert res_bad.status == "FAIL"
        assert "CORS" in res_bad.detail
    finally:
        srv_ok.shutdown()
        srv_nocors.shutdown()


# ---------------------------------------------------------------------------
# Report Generation, Exit Codes & Public Repo Hygiene
# ---------------------------------------------------------------------------


def test_report_generation_and_exit_codes(tmp_path: Path) -> None:
    outcomes = [
        cuj.CujOutcome(cuj="CUJ-1", title=cuj.CUJ_TITLES["CUJ-1"], status="PASS", duration_s=4.2, detail="ok"),
        cuj.CujOutcome(cuj="CUJ-5", title=cuj.CUJ_TITLES["CUJ-5"], status="FAIL", duration_s=1.8, detail="CORS missing"),
    ]
    assert cuj.compute_exit_code(outcomes) == 1
    assert cuj.compute_exit_code([outcomes[0]]) == 0

    report = {
        "schema": "nosignalmaps.mobile_cuj_report.v1",
        "generated_at": "2026-12-25T00:00:00Z",
        "exit_code": 1,
        "simulator": {"udid": "SIM-1234"},
        "simulator_sandbox": {"found": True, "full_zim_count": 1, "slice_zim_count": 1, "idx_files": [{"name": "a.zim.idx"}]},
        "simulator_logs": {"total_lines": 50, "exception_count": 0, "loopback_activity_hits": 12},
        "screenshots": ["sim_before_cuj.png", "sim_after_cuj.png"],
        "cujs": [o.to_dict() for o in outcomes],
    }
    json_path, md_path = cuj.write_reports(tmp_path, report)
    assert json_path.is_file()
    assert md_path.is_file()
    md = md_path.read_text(encoding="utf-8")
    assert "`CUJ-1`" in md and "**PASS**" in md
    assert "`CUJ-5`" in md and "**FAIL**" in md
    assert "NSMSLIC1" in md


def test_cuj_suite_files_contain_no_private_literals() -> None:
    import re

    forbidden = [
        re.compile(r"\b10\.10\.\d+\.\d+\b"),
        re.compile(r"/Users/[A-Za-z0-9._-]+/"),
        re.compile(r"\bBL-\d+\b"),
    ]
    for path in (SCRIPT_PATH, SWIFT_UI_TEST_PATH, Path(__file__)):
        text = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            if 're.compile(r"/Users/' in line or 're.compile(r"\\b10\\.10' in line:
                continue
            for pat in forbidden:
                assert not pat.search(line), f"Forbidden literal in {path.name}:{line_no}: {line.strip()}"
