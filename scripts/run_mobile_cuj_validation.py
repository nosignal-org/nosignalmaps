#!/usr/bin/env python3
"""End-to-End Mobile CUJ Validation Orchestrator for NoSignalMaps & NoSignalMesh.

Runs real, zero-mock validation across three layers:
  1. Live 3-Node Site Matrix (CUJ-9): /api/mesh/health, /api/catalog.json,
     HTTP 206 Partial Content byte-range reads on .zim + .zim.idx, and CORS checks.
  2. Live Cloudflare R2 & Bootstrap Waterfall Matrix (CUJ-5): DNS TXT
     _nosignalmesh.<domain>, bootstrap.json, catalog.json, http_mirrors (HTTP 206 +
     Accept-Ranges + capacitor://localhost & https://localhost CORS), seed_gate,
     ui.nosignalmaps.com/v1/directory.json, and nosignalmaps.com/privacy.
  3. Real iOS Simulator XCUITest execution (`MobileCujUITests`: CUJ-1, CUJ-2, CUJ-3,
     CUJ-4, CUJ-6, CUJ-7, CUJ-8) with optional ephemeral local `nosignalmesh-node`
     Bonjour canary, Simulator sandbox inspection (`ZIM\\x04` and `NSMSLIC1` files
     under `Library/Application Support/nosignalmaps/missions/`), Simulator unified
     log forensics, before/after PNG screenshots, and JSON + Markdown reports.

Note: Never hardcode private homelab IPs, personal domains, or home paths here.
Pass site URLs and local paths via CLI flags or `CUJ_*` environment variables.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator
from urllib.parse import urljoin, urlparse
import urllib.error
import urllib.request

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT_DIR = REPO_ROOT / "build" / "cuj-reports"
DEFAULT_BUNDLE_ID = "org.nosignalmaps.app"
DEFAULT_BOOTSTRAP_DOMAIN = "nosignalmaps.com"
DEFAULT_BOOTSTRAP_URL = "https://bootstrap.nosignalmaps.com/v1/bootstrap.json"
DEFAULT_UI_DIRECTORY_URL = "https://ui.nosignalmaps.com/v1/directory.json"
DEFAULT_PRIVACY_URL = "https://nosignalmaps.com/privacy"

CORS_ORIGINS = ("capacitor://localhost", "https://localhost")
ZIM_MAGIC_FULL = b"ZIM\x04"
ZIM_MAGIC_SLICE = b"NSMSLIC1"
ZIM_IDX_MAGIC = b"ZIDX"

CUJ_TITLES: dict[str, str] = {
    "CUJ-1": "Cold Launch & Bundled Offline World Map",
    "CUJ-2": "LAN Scan & Manual Mesh Server Connection",
    "CUJ-3": "Area-Sliced NSMSLIC1 Download + Mount + Tile Verify",
    "CUJ-4": "Full-File .zim Download + Mount",
    "CUJ-5": "Live Cloudflare R2 & Bootstrap Waterfall Matrix",
    "CUJ-6": "Mobile Tactical Tools Live in WKWebView (LOS/Viewshed/Route)",
    "CUJ-7": "FieldNotes v2.0 Live Signed Creation & Persistence",
    "CUJ-8": "iOS Background -> Foreground Loopback Survival",
    "CUJ-9": "Live 3-Node Site Matrix (Health, Catalog, HTTP 206 .zim/.idx)",
}

XCTEST_METHOD_TO_CUJ: dict[str, str] = {
    "testCUJ1_ColdLaunchAndBundledWorldMap": "CUJ-1",
    "testCUJ2_LanScanAndManualMeshServer": "CUJ-2",
    "testCUJ3_AreaSlicedDownloadAndMount": "CUJ-3",
    "testCUJ4_FullFileZimDownloadAndMount": "CUJ-4",
    "testCUJ6_MobileTacticalToolsLive": "CUJ-6",
    "testCUJ7_FieldNotesV2Live": "CUJ-7",
    "testCUJ8_BackgroundForegroundLoopbackSurvival": "CUJ-8",
}

EXCEPTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("swift_fatal", re.compile(r"\bFatal error:|precondition failure|Unexpectedly found nil", re.IGNORECASE)),
    ("objc_exception", re.compile(r"\bNSException\b|Terminating app due to uncaught exception", re.IGNORECASE)),
    ("crash_signal", re.compile(r"\b(?:SIGABRT|SIGSEGV|EXC_BAD_ACCESS|EXC_CRASH)\b")),
    ("js_uncaught", re.compile(r"\b(?:Uncaught\s+(?:Error|TypeError|ReferenceError|SyntaxError)|Unhandled\s+Promise\s+Rejection)\b", re.IGNORECASE)),
)

LOOPBACK_ACTIVITY_PATTERN = re.compile(
    r"(?:127\.0\.0\.1:\d+|loopback|/tiles/\d+/\d+/\d+|/content/[A-Za-z0-9._-]+|NoSignalLoopback)",
    re.IGNORECASE,
)


@dataclass
class HttpResponse:
    url: str
    status: int
    headers: dict[str, str]
    body: bytes
    latency_ms: float
    error: str | None = None

    def header(self, name: str) -> str:
        target = name.lower()
        for k, v in self.headers.items():
            if k.lower() == target:
                return v
        return ""

    def json_body(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


@dataclass
class CujOutcome:
    cuj: str
    title: str
    status: str  # PASS | FAIL | BLOCKED | SKIPPED
    detail: str = ""
    duration_s: float = 0.0
    required: bool = True
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cuj": self.cuj,
            "title": self.title,
            "status": self.status,
            "required": self.required,
            "duration_s": round(self.duration_s, 2),
            "detail": self.detail,
            "evidence": self.evidence,
        }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    max_bytes: int = 2 * 1024 * 1024,
) -> HttpResponse:
    req_headers = {"User-Agent": "NoSignalMaps-CUJ-Validator/0.1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, method=method, headers=req_headers)
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes)
            hdrs = {k: v for k, v in resp.headers.items()}
            return HttpResponse(
                url=url,
                status=int(resp.status),
                headers=hdrs,
                body=data,
                latency_ms=round((time.monotonic() - t0) * 1000.0, 1),
            )
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read(65536)
        except Exception:
            pass
        hdrs = {k: v for k, v in (exc.headers.items() if exc.headers else [])}
        return HttpResponse(
            url=url,
            status=int(exc.code),
            headers=hdrs,
            body=body,
            latency_ms=round((time.monotonic() - t0) * 1000.0, 1),
            error=f"HTTP {exc.code}: {exc.reason}",
        )
    except Exception as exc:
        return HttpResponse(
            url=url,
            status=0,
            headers={},
            body=b"",
            latency_ms=round((time.monotonic() - t0) * 1000.0, 1),
            error=f"{type(exc).__name__}: {exc}",
        )


def cors_header_allows_origin(acao: str, origin: str) -> bool:
    val = acao.strip()
    return val == "*" or val.lower() == origin.lower()


def probe_cors_origins(
    url: str,
    *,
    extra_headers: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    all_ok = True
    for origin in CORS_ORIGINS:
        hdrs = {"Origin": origin}
        if extra_headers:
            hdrs.update(extra_headers)
        resp = http_request(url, headers=hdrs, timeout=timeout)
        acao = resp.header("Access-Control-Allow-Origin")
        ok = resp.status in (200, 206) and cors_header_allows_origin(acao, origin)
        if not ok:
            all_ok = False
        results[origin] = {
            "status": resp.status,
            "access_control_allow_origin": acao or None,
            "accept_ranges": resp.header("Accept-Ranges") or None,
            "content_range": resp.header("Content-Range") or None,
            "ok": ok,
            "error": resp.error,
        }
    return {"all_ok": all_ok, "origins": results}


# ---------------------------------------------------------------------------
# Magic-Byte Classification & Simulator Sandbox Forensics
# ---------------------------------------------------------------------------


def classify_zim_magic(header: bytes) -> str:
    if header.startswith(ZIM_MAGIC_SLICE):
        return "NSMSLIC1"
    if header.startswith(ZIM_MAGIC_FULL):
        return "ZIMv4"
    if header.startswith(ZIM_IDX_MAGIC):
        return "ZIDX"
    return "unknown"


def inspect_missions_dir(missions_dir: Path) -> dict[str, Any]:
    result: dict[str, Any] = {
        "missions_dir": str(missions_dir),
        "exists": missions_dir.is_dir(),
        "zim_files": [],
        "idx_files": [],
        "full_zim_count": 0,
        "slice_zim_count": 0,
        "unknown_zim_count": 0,
        "total_bytes": 0,
    }
    if not missions_dir.is_dir():
        return result

    for path in sorted(missions_dir.rglob("*")):
        if not path.is_file():
            continue
        name = path.name
        size = path.stat().st_size
        if name.endswith(".zim.idx"):
            with path.open("rb") as fh:
                hdr = fh.read(16)
            result["idx_files"].append(
                {
                    "name": name,
                    "size_bytes": size,
                    "magic": classify_zim_magic(hdr),
                    "header_hex": hdr[:8].hex(),
                }
            )
            result["total_bytes"] += size
        elif name.endswith(".zim"):
            with path.open("rb") as fh:
                hdr = fh.read(16)
            kind = classify_zim_magic(hdr)
            result["zim_files"].append(
                {
                    "name": name,
                    "size_bytes": size,
                    "magic": kind,
                    "header_hex": hdr[:8].hex(),
                }
            )
            result["total_bytes"] += size
            if kind == "ZIMv4":
                result["full_zim_count"] += 1
            elif kind == "NSMSLIC1":
                result["slice_zim_count"] += 1
            else:
                result["unknown_zim_count"] += 1
    return result


def write_minimal_synthetic_zim(path: Path) -> None:
    """Write a minimal structurally tagged ZIM\\x04 file for local Bonjour canary tests."""
    # Standard 80-byte ZIM v6 header starting with ZIM\x04 magic (little-endian 0x044d495a)
    # Followed by padding so HTTP 206 Range: bytes=0-63 always succeeds cleanly.
    header = bytearray(80)
    header[0:4] = ZIM_MAGIC_FULL
    struct.pack_into("<HH", header, 4, 6, 0)  # major=6, minor=0
    body = bytes(header) + (b"\x00" * 4096)
    path.write_bytes(body)


def write_minimal_synthetic_zim_idx(path: Path) -> None:
    """Write a minimal ZIDX sidecar header for HTTP 206 probe checks."""
    payload = ZIM_IDX_MAGIC + b"\x00\x01\x00\x00" + (b"\x00" * 256)
    path.write_bytes(payload)


# ---------------------------------------------------------------------------
# DNS TXT Parsing & CUJ-5 (Cloudflare R2 & Bootstrap Waterfall Matrix)
# ---------------------------------------------------------------------------


def parse_dns_txt_record(raw_txt: str) -> dict[str, Any]:
    """Parse `_nosignalmesh.<domain>` TXT record (`v=nsm1;url=...;pk=<64-hex>`)."""
    cleaned = raw_txt.strip().strip('"').replace('" "', "").replace('""', "")
    fields: dict[str, str] = {}
    for token in cleaned.split(";"):
        token = token.strip()
        if "=" in token:
            k, v = token.split("=", 1)
            fields[k.strip().lower()] = v.strip()
    version = fields.get("v", "")
    url = fields.get("url", "")
    pk = fields.get("pk", "")
    valid_pk = bool(re.fullmatch(r"[0-9a-f]{64}", pk))
    valid_url = url.startswith("https://")
    valid = version == "nsm1" and valid_url and valid_pk
    return {
        "raw": cleaned,
        "version": version,
        "url": url,
        "pk": pk,
        "valid_pk": valid_pk,
        "valid_url": valid_url,
        "valid": valid,
    }


def query_dns_txt(hostname: str, timeout: float = 10.0) -> tuple[bool, list[str], str]:
    dig_bin = shutil.which("dig")
    if dig_bin:
        try:
            proc = subprocess.run(
                [dig_bin, "+short", "+time=5", "+tries=2", "TXT", hostname],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
            return (proc.returncode == 0 and bool(lines), lines, proc.stderr.strip())
        except Exception as exc:
            return (False, [], str(exc))
    nslookup_bin = shutil.which("nslookup")
    if nslookup_bin:
        try:
            proc = subprocess.run(
                [nslookup_bin, "-type=TXT", hostname],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            lines = re.findall(r'text\s*=\s*"([^"]+)"', proc.stdout)
            return (bool(lines), lines, proc.stderr.strip())
        except Exception as exc:
            return (False, [], str(exc))
    return (False, [], "Neither dig nor nslookup found on PATH")


def extract_catalog_packs(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [p for p in payload if isinstance(p, dict)]
    if isinstance(payload, dict):
        for key in ("packs", "archives", "items", "maps", "files"):
            val = payload.get(key)
            if isinstance(val, list):
                return [p for p in val if isinstance(p, dict)]
    return []


def resolve_pack_urls(base_url: str, pack: dict[str, Any]) -> tuple[str | None, str | None]:
    raw_url = pack.get("url") or pack.get("download_url") or pack.get("href")
    filename = pack.get("filename") or pack.get("file") or pack.get("name")
    zim_url: str | None = None
    if isinstance(raw_url, str) and raw_url.strip():
        zim_url = urljoin(base_url.rstrip("/") + "/", raw_url.strip())
    elif isinstance(filename, str) and filename.strip():
        zim_url = f"{base_url.rstrip('/')}/downloads/{filename.strip().lstrip('/')}"

    raw_idx = pack.get("idx_url") or pack.get("idxUrl")
    idx_url: str | None = None
    if isinstance(raw_idx, str) and raw_idx.strip():
        idx_url = urljoin(base_url.rstrip("/") + "/", raw_idx.strip())
    elif zim_url and zim_url.endswith(".zim"):
        idx_url = f"{zim_url}.idx"
    return zim_url, idx_url


def probe_range_206(
    url: str,
    *,
    expect_magic: tuple[str, ...] | None = None,
    check_cors: bool = True,
    timeout: float = 20.0,
) -> dict[str, Any]:
    hdrs = {"Range": "bytes=0-63"}
    if check_cors:
        cors_check = probe_cors_origins(url, extra_headers=hdrs, timeout=timeout)
        # Re-read bytes cleanly with first origin to inspect magic
        resp = http_request(url, headers={**hdrs, "Origin": CORS_ORIGINS[0]}, timeout=timeout, max_bytes=256)
    else:
        cors_check = None
        resp = http_request(url, headers=hdrs, timeout=timeout, max_bytes=256)

    magic = classify_zim_magic(resp.body)
    accept_ranges = resp.header("Accept-Ranges")
    content_range = resp.header("Content-Range")
    status_ok = resp.status == 206
    bytes_ok = len(resp.body) > 0
    magic_ok = True if not expect_magic else (magic in expect_magic)
    cors_ok = True if not check_cors else bool(cors_check and cors_check["all_ok"])
    passed = status_ok and bytes_ok and magic_ok and cors_ok

    diag: list[str] = []
    if not status_ok:
        diag.append(f"expected HTTP 206, got {resp.status}" + (f" ({resp.error})" if resp.error else ""))
    if not bytes_ok:
        diag.append("empty response body")
    if expect_magic and not magic_ok:
        diag.append(f"unexpected magic '{magic}' (expected one of {expect_magic})")
    if check_cors and not cors_ok:
        diag.append("CORS failed for capacitor://localhost and/or https://localhost")

    return {
        "url": url,
        "passed": passed,
        "status": resp.status,
        "latency_ms": resp.latency_ms,
        "bytes_read": len(resp.body),
        "magic": magic,
        "accept_ranges": accept_ranges or None,
        "content_range": content_range or None,
        "cors": cors_check,
        "diagnostic": "; ".join(diag) if diag else "OK",
    }


def probe_r2_and_bootstrap(
    *,
    bootstrap_domain: str = DEFAULT_BOOTSTRAP_DOMAIN,
    bootstrap_url: str = DEFAULT_BOOTSTRAP_URL,
    ui_directory_url: str = DEFAULT_UI_DIRECTORY_URL,
    privacy_url: str = DEFAULT_PRIVACY_URL,
    dns_query_fn: Any = query_dns_txt,
    timeout: float = 20.0,
) -> CujOutcome:
    t0 = time.monotonic()
    checks: dict[str, Any] = {}
    failures: list[str] = []

    # 1. DNS TXT _nosignalmesh.<domain>
    dns_host = f"_nosignalmesh.{bootstrap_domain}"
    dns_ok, dns_lines, dns_err = dns_query_fn(dns_host)
    parsed_dns: dict[str, Any] | None = None
    for line in dns_lines:
        cand = parse_dns_txt_record(line)
        if cand["valid"]:
            parsed_dns = cand
            break
    if parsed_dns is None and dns_lines:
        parsed_dns = parse_dns_txt_record(dns_lines[0])
    dns_passed = bool(dns_ok and parsed_dns and parsed_dns["valid"])
    checks["dns_txt"] = {
        "host": dns_host,
        "passed": dns_passed,
        "records": dns_lines,
        "parsed": parsed_dns,
        "error": dns_err or None,
    }
    if not dns_passed:
        failures.append(f"DNS TXT {dns_host}: {dns_err or 'missing or malformed v=nsm1 record'}")

    # 2. bootstrap.json + CORS
    bs_resp = http_request(bootstrap_url, headers={"Origin": CORS_ORIGINS[0]}, timeout=timeout)
    bs_cors = probe_cors_origins(bootstrap_url, timeout=timeout)
    bs_json: dict[str, Any] = {}
    bs_diag: list[str] = []
    if bs_resp.status != 200:
        bs_diag.append(f"HTTP {bs_resp.status} ({bs_resp.error or 'non-200'})")
    else:
        try:
            raw = bs_resp.json_body()
            if isinstance(raw, dict):
                bs_json = raw
            else:
                bs_diag.append("bootstrap.json root is not an object")
        except Exception as exc:
            bs_diag.append(f"invalid JSON: {exc}")

    if bs_json:
        for req_key in ("schema", "channel", "catalog_seq", "publisher_pubkey", "signature_alg", "signature"):
            if req_key not in bs_json:
                bs_diag.append(f"missing key '{req_key}'")
        if bs_json.get("signature_alg") and str(bs_json.get("signature_alg")).lower() != "ed25519":
            bs_diag.append(f"unexpected signature_alg={bs_json.get('signature_alg')}")
        if parsed_dns and parsed_dns.get("valid") and bs_json.get("publisher_pubkey"):
            if str(bs_json["publisher_pubkey"]).lower() != str(parsed_dns["pk"]).lower():
                bs_diag.append("publisher_pubkey mismatch vs DNS TXT pk")
    if not bs_cors["all_ok"]:
        bs_diag.append("CORS failed for capacitor://localhost and/or https://localhost")

    bs_passed = not bs_diag
    checks["bootstrap_json"] = {
        "url": bootstrap_url,
        "passed": bs_passed,
        "status": bs_resp.status,
        "latency_ms": bs_resp.latency_ms,
        "channel": bs_json.get("channel"),
        "catalog_seq": bs_json.get("catalog_seq"),
        "mesh_seed_count": len(bs_json.get("mesh_seeds") or []),
        "http_mirror_count": len(bs_json.get("http_mirrors") or []),
        "has_seed_gate": bool(bs_json.get("seed_gate")),
        "cors": bs_cors,
        "diagnostic": "; ".join(bs_diag) if bs_diag else "OK",
    }
    if not bs_passed:
        failures.append(f"bootstrap.json: {'; '.join(bs_diag)}")

    # 3. catalog.json + CORS
    catalog_url = str(bs_json.get("catalog_url") or urljoin(bootstrap_url, "catalog.json"))
    cat_resp = http_request(catalog_url, headers={"Origin": CORS_ORIGINS[0]}, timeout=timeout)
    cat_cors = probe_cors_origins(catalog_url, timeout=timeout)
    cat_packs: list[dict[str, Any]] = []
    cat_diag: list[str] = []
    if cat_resp.status != 200:
        cat_diag.append(f"HTTP {cat_resp.status} ({cat_resp.error or 'non-200'})")
    else:
        try:
            cat_packs = extract_catalog_packs(cat_resp.json_body())
            if not cat_packs:
                cat_diag.append("catalog.json contains 0 packs")
        except Exception as exc:
            cat_diag.append(f"invalid JSON: {exc}")
    if not cat_cors["all_ok"]:
        cat_diag.append("CORS failed for capacitor://localhost and/or https://localhost")

    cat_passed = not cat_diag
    checks["catalog_json"] = {
        "url": catalog_url,
        "passed": cat_passed,
        "status": cat_resp.status,
        "latency_ms": cat_resp.latency_ms,
        "pack_count": len(cat_packs),
        "cors": cat_cors,
        "diagnostic": "; ".join(cat_diag) if cat_diag else "OK",
    }
    if not cat_passed:
        failures.append(f"catalog.json: {'; '.join(cat_diag)}")

    # 4. http_mirrors HTTP 206 + Accept-Ranges + CORS on a .zim pack (and .zim.idx if present)
    mirrors = bs_json.get("http_mirrors") or []
    mirror_results: list[dict[str, Any]] = []
    sample_pack = next(
        (p for p in cat_packs if str(p.get("filename", "")).endswith(".zim") and (p.get("idx_url") or p.get("idxUrl"))),
        next((p for p in cat_packs if str(p.get("filename", "")).endswith(".zim")), None),
    )

    if mirrors and sample_pack:
        fname = str(sample_pack.get("filename", "")).lstrip("/")
        for mirror in mirrors:
            m_url = str(mirror.get("url", "")).rstrip("/")
            if not m_url:
                continue
            target_zim = f"{m_url}/{fname}" if fname else m_url
            m_probe = probe_range_206(target_zim, expect_magic=("ZIMv4", "NSMSLIC1"), check_cors=True, timeout=timeout)
            m_probe["mirror_id"] = mirror.get("id")
            m_probe["mirror_label"] = mirror.get("label")
            mirror_results.append(m_probe)
    elif sample_pack:
        raw_pack_url = sample_pack.get("url") or sample_pack.get("download_url")
        if isinstance(raw_pack_url, str) and raw_pack_url.strip().startswith(("http://", "https://")):
            mirror_results.append(
                probe_range_206(raw_pack_url.strip(), expect_magic=("ZIMv4", "NSMSLIC1"), check_cors=True, timeout=timeout)
            )

    mirrors_passed = bool(mirror_results) and any(m["passed"] for m in mirror_results)
    checks["http_mirrors"] = {
        "passed": mirrors_passed,
        "probed_count": len(mirror_results),
        "results": mirror_results,
        "diagnostic": (
            "OK"
            if mirrors_passed
            else (
                "; ".join(f"{m.get('url')}: {m.get('diagnostic')}" for m in mirror_results)
                if mirror_results
                else "No http_mirrors configured in bootstrap.json (http_mirror_count=0) and catalog packs have no direct HTTP URL"
            )
        ),
    }
    if not mirrors_passed:
        failures.append(f"http_mirrors 206/CORS: {checks['http_mirrors']['diagnostic']}")

    # 5. seed_gate reachability check
    seed_gate = bs_json.get("seed_gate")
    if isinstance(seed_gate, dict) and seed_gate.get("url"):
        sg_url = str(seed_gate["url"])
        sg_resp = http_request(sg_url, method="OPTIONS", headers={"Origin": CORS_ORIGINS[0]}, timeout=timeout)
        if sg_resp.status == 0 or sg_resp.status == 405:
            sg_resp = http_request(sg_url, method="GET", headers={"Origin": CORS_ORIGINS[0]}, timeout=timeout)
        # Seed-Gate rejects unauthenticated GET with 400/401/403/405 or returns 200/204; status > 0 & < 500 proves live edge
        sg_ok = 200 <= sg_resp.status < 500
        checks["seed_gate"] = {
            "url": sg_url,
            "passed": sg_ok,
            "status": sg_resp.status,
            "latency_ms": sg_resp.latency_ms,
            "requires_token": seed_gate.get("requires_token"),
            "diagnostic": "OK" if sg_ok else (sg_resp.error or f"HTTP {sg_resp.status}"),
        }
        if not sg_ok:
            failures.append(f"seed_gate ({sg_url}): {checks['seed_gate']['diagnostic']}")
    else:
        checks["seed_gate"] = {
            "url": None,
            "passed": True,
            "diagnostic": "No seed_gate advertised in bootstrap.json",
        }

    # 6. ui.nosignalmaps.com/v1/directory.json
    ui_resp = http_request(ui_directory_url, headers={"Origin": CORS_ORIGINS[0]}, timeout=timeout)
    ui_cors = probe_cors_origins(ui_directory_url, timeout=timeout)
    ui_diag: list[str] = []
    ui_count = 0
    if ui_resp.status != 200:
        ui_diag.append(f"HTTP {ui_resp.status} ({ui_resp.error or 'non-200'})")
    else:
        try:
            ui_json = ui_resp.json_body()
            if isinstance(ui_json, dict):
                entries = ui_json.get("profiles") or ui_json.get("uis") or ui_json.get("items") or []
                ui_count = len(entries) if isinstance(entries, list) else 0
            elif isinstance(ui_json, list):
                ui_count = len(ui_json)
            else:
                ui_diag.append("unexpected JSON type")
        except Exception as exc:
            ui_diag.append(f"invalid JSON: {exc}")
    if not ui_cors["all_ok"]:
        ui_diag.append("CORS failed for capacitor://localhost and/or https://localhost")
    ui_passed = not ui_diag
    checks["ui_directory"] = {
        "url": ui_directory_url,
        "passed": ui_passed,
        "status": ui_resp.status,
        "latency_ms": ui_resp.latency_ms,
        "entry_count": ui_count,
        "cors": ui_cors,
        "diagnostic": "; ".join(ui_diag) if ui_diag else "OK",
    }
    if not ui_passed:
        failures.append(f"ui directory: {'; '.join(ui_diag)}")

    # 7. nosignalmaps.com/privacy
    priv_resp = http_request(privacy_url, timeout=timeout)
    priv_ok = priv_resp.status == 200 and len(priv_resp.body) > 100
    checks["privacy_page"] = {
        "url": privacy_url,
        "passed": priv_ok,
        "status": priv_resp.status,
        "latency_ms": priv_resp.latency_ms,
        "bytes": len(priv_resp.body),
        "diagnostic": "OK" if priv_ok else (priv_resp.error or f"HTTP {priv_resp.status}, {len(priv_resp.body)} bytes"),
    }
    if not priv_ok:
        failures.append(f"privacy page: {checks['privacy_page']['diagnostic']}")

    status = "PASS" if not failures else "FAIL"
    detail = (
        f"All 7 R2/bootstrap checks passed (seq={bs_json.get('catalog_seq')}, "
        f"catalog={len(cat_packs)} packs, mirrors={len(mirror_results)}, ui_entries={ui_count})"
        if not failures
        else "; ".join(failures)
    )
    return CujOutcome(
        cuj="CUJ-5",
        title=CUJ_TITLES["CUJ-5"],
        status=status,
        detail=detail,
        duration_s=time.monotonic() - t0,
        evidence=checks,
    )


# ---------------------------------------------------------------------------
# CUJ-9: Live 3-Node Site Matrix
# ---------------------------------------------------------------------------


def probe_mesh_node(name: str, base_url: str, *, timeout: float = 15.0) -> dict[str, Any]:
    clean_url = base_url.strip().rstrip("/")
    t0 = time.monotonic()
    issues: list[str] = []

    # 1. /api/mesh/health (fallback /api/health)
    health_url = f"{clean_url}/api/mesh/health"
    health_resp = http_request(health_url, timeout=timeout)
    if health_resp.status == 404:
        health_url = f"{clean_url}/api/health"
        health_resp = http_request(health_url, timeout=timeout)
    health_json: Any = None
    if health_resp.status == 200:
        try:
            health_json = health_resp.json_body()
        except Exception:
            health_json = {"raw": health_resp.body.decode("utf-8", errors="replace")[:200]}
    else:
        issues.append(f"health HTTP {health_resp.status} ({health_resp.error or 'unreachable'})")

    # 2. /api/catalog.json + CORS
    cat_url = f"{clean_url}/api/catalog.json"
    cat_resp = http_request(cat_url, headers={"Origin": CORS_ORIGINS[0]}, timeout=timeout)
    cat_cors = probe_cors_origins(cat_url, timeout=timeout)
    packs: list[dict[str, Any]] = []
    if cat_resp.status == 200:
        try:
            packs = extract_catalog_packs(cat_resp.json_body())
            if not packs:
                issues.append("catalog.json returned 0 packs")
        except Exception as exc:
            issues.append(f"catalog.json invalid JSON: {exc}")
    else:
        issues.append(f"catalog.json HTTP {cat_resp.status} ({cat_resp.error or 'error'})")

    # 3. HTTP 206 Partial Content on .zim and .zim.idx
    zim_probe: dict[str, Any] | None = None
    idx_probe: dict[str, Any] | None = None
    chosen_pack = next(
        (p for p in packs if str(p.get("filename", "")).endswith(".zim") and (p.get("idx_url") or p.get("idxUrl"))),
        next((p for p in packs if str(p.get("filename", "")).endswith(".zim")), None),
    )
    if chosen_pack:
        zim_url, idx_url = resolve_pack_urls(clean_url, chosen_pack)
        if zim_url:
            zim_probe = probe_range_206(zim_url, expect_magic=("ZIMv4", "NSMSLIC1"), check_cors=False, timeout=timeout)
            if not zim_probe["passed"]:
                issues.append(f".zim 206 failed: {zim_probe['diagnostic']}")
        if idx_url:
            idx_probe = probe_range_206(idx_url, expect_magic=None, check_cors=False, timeout=timeout)
            # Only fail idx check if catalog explicitly advertised idx_url
            advertised_idx = bool(chosen_pack.get("idx_url") or chosen_pack.get("idxUrl"))
            if advertised_idx and not idx_probe["passed"]:
                issues.append(f".zim.idx 206 failed: {idx_probe['diagnostic']}")
    elif packs:
        issues.append("no .zim entry found in catalog.json")

    status = "PASS" if not issues else ("BLOCKED" if health_resp.status == 0 and cat_resp.status == 0 else "FAIL")
    return {
        "name": name,
        "base_url": clean_url,
        "status": status,
        "latency_ms": round((time.monotonic() - t0) * 1000.0, 1),
        "health": {
            "url": health_url,
            "status": health_resp.status,
            "payload": health_json,
        },
        "catalog": {
            "url": cat_url,
            "status": cat_resp.status,
            "pack_count": len(packs),
            "cors_ok": cat_cors["all_ok"],
        },
        "range_206_zim": zim_probe,
        "range_206_idx": idx_probe,
        "diagnostic": "OK" if not issues else "; ".join(issues),
    }


def probe_three_node_matrix(nodes: list[tuple[str, str]], *, timeout: float = 15.0) -> CujOutcome:
    t0 = time.monotonic()
    if not nodes:
        return CujOutcome(
            cuj="CUJ-9",
            title=CUJ_TITLES["CUJ-9"],
            status="BLOCKED",
            required=False,
            detail="No site nodes configured (pass --seeder-url / --replica-url / --edge-url or --node NAME=URL)",
            duration_s=0.0,
            evidence={"nodes": []},
        )

    results = [probe_mesh_node(name, url, timeout=timeout) for name, url in nodes]
    failed = [r for r in results if r["status"] == "FAIL"]
    blocked = [r for r in results if r["status"] == "BLOCKED"]
    passed = [r for r in results if r["status"] == "PASS"]

    if not failed and not blocked:
        overall = "PASS"
    elif failed:
        overall = "FAIL"
    else:
        overall = "BLOCKED"

    summary_parts = [
        f"{r['name']}={r['status']}(packs={r['catalog']['pack_count']},206={(r['range_206_zim'] or {}).get('status')})"
        for r in results
    ]
    return CujOutcome(
        cuj="CUJ-9",
        title=CUJ_TITLES["CUJ-9"],
        status=overall,
        detail=", ".join(summary_parts),
        duration_s=time.monotonic() - t0,
        evidence={
            "passed_count": len(passed),
            "failed_count": len(failed),
            "blocked_count": len(blocked),
            "nodes": results,
        },
    )


# ---------------------------------------------------------------------------
# Local Ephemeral nosignalmesh-node Bonjour Canary (CUJ-2)
# ---------------------------------------------------------------------------


def find_free_tcp_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def discover_mesh_node_binary(explicit: str | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_bin = os.environ.get("CUJ_MESH_NODE_BIN", "").strip()
    if env_bin:
        candidates.append(Path(env_bin).expanduser())
    candidates.extend(
        [
            REPO_ROOT / "rust" / "openmapzim-iroh" / "target" / "aarch64-apple-darwin" / "release" / "nosignalmesh-node",
            REPO_ROOT / "rust" / "openmapzim-iroh" / "target" / "release" / "nosignalmesh-node",
            REPO_ROOT / "rust" / "openmapzim-iroh" / "target" / "debug" / "nosignalmesh-node",
        ]
    )
    which_bin = shutil.which("nosignalmesh-node")
    if which_bin:
        candidates.append(Path(which_bin))
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    return None


@contextmanager
def ephemeral_bonjour_canary(
    binary: Path,
    *,
    zim_source_dir: Path | None = None,
    startup_timeout_s: float = 20.0,
) -> Iterator[dict[str, Any]]:
    listen_port = find_free_tcp_port("127.0.0.1")
    drop_port = find_free_tcp_port("0.0.0.0")
    tmpdir = Path(tempfile.mkdtemp(prefix="nsm_cuj_canary_"))
    state_dir = tmpdir / "state"
    downloads_dir = tmpdir / "downloads"
    state_dir.mkdir(parents=True, exist_ok=True)
    downloads_dir.mkdir(parents=True, exist_ok=True)

    staged_files: list[str] = []
    if zim_source_dir and zim_source_dir.is_dir():
        for src in sorted(zim_source_dir.iterdir()):
            if src.is_file() and (src.name.endswith(".zim") or src.name.endswith(".zim.idx")):
                dst = downloads_dir / src.name
                os.symlink(src.resolve(), dst)
                staged_files.append(src.name)

    if not any(f.endswith(".zim") for f in staged_files):
        synth_zim = downloads_dir / "cuj_canary_world_base.zim"
        synth_idx = downloads_dir / "cuj_canary_world_base.zim.idx"
        write_minimal_synthetic_zim(synth_zim)
        write_minimal_synthetic_zim_idx(synth_idx)
        staged_files.extend([synth_zim.name, synth_idx.name])

    log_path = tmpdir / "canary.log"
    cmd = [
        str(binary),
        "--listen",
        f"127.0.0.1:{listen_port}",
        "--drop-listen",
        f"0.0.0.0:{drop_port}",
        "--state-dir",
        str(state_dir),
        "--downloads-dir",
        str(downloads_dir),
        "--no-open",
        "--auth-disabled",
        "--relay-mode",
        "disabled",
        "--network-mode",
        "lan_mdns",
        "--site-name",
        "cuj-bonjour-canary",
    ]
    log_fh = log_path.open("wb")
    proc = subprocess.Popen(cmd, stdout=log_fh, stderr=subprocess.STDOUT)
    drop_url = f"http://127.0.0.1:{drop_port}"
    console_url = f"http://127.0.0.1:{listen_port}"
    ready = False
    mdns_enabled = False
    mdns_services: list[str] = []
    deadline = time.monotonic() + startup_timeout_s
    try:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            drop_resp = http_request(f"{drop_url}/api/mesh/health", timeout=2.0)
            console_resp = http_request(f"{console_url}/api/mesh/health", timeout=2.0)
            if drop_resp.status == 200 and console_resp.status == 200:
                ready = True
                try:
                    c_json = console_resp.json_body()
                    if isinstance(c_json, dict):
                        mdns_enabled = bool(c_json.get("mdns_enabled"))
                        mdns_services = list(c_json.get("mdns_services") or [])
                except Exception:
                    pass
                break
            time.sleep(0.35)
        yield {
            "ready": ready,
            "pid": proc.pid,
            "drop_url": drop_url,
            "console_url": console_url,
            "drop_port": drop_port,
            "listen_port": listen_port,
            "mdns_enabled": mdns_enabled,
            "mdns_services": mdns_services,
            "staged_files": staged_files,
            "log_path": str(log_path),
        }
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        log_fh.close()
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# iOS Simulator Controls, XCUITest Runner & Log Forensics
# ---------------------------------------------------------------------------


def detect_booted_simulator_udid(explicit: str | None = None) -> tuple[str | None, str]:
    if explicit:
        return explicit.strip(), "explicit"
    env_udid = os.environ.get("CUJ_SIM_UDID", "").strip()
    if env_udid:
        return env_udid, "env:CUJ_SIM_UDID"
    try:
        proc = subprocess.run(
            ["xcrun", "simctl", "list", "devices", "booted", "-j"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            return None, proc.stderr.strip() or "xcrun simctl failed"
        data = json.loads(proc.stdout)
        booted: list[tuple[str, str]] = []
        for runtime, devices in (data.get("devices") or {}).items():
            if "iOS" not in runtime:
                continue
            for dev in devices:
                if dev.get("state") == "Booted" and dev.get("isAvailable", True):
                    booted.append((str(dev["udid"]), str(dev.get("name", ""))))
        # Prefer iPhone over iPad if multiple booted simulators exist
        for udid, name in booted:
            if "iphone" in name.lower():
                return udid, name
        if booted:
            return booted[0][0], booted[0][1]
        return None, "No booted iOS Simulator found"
    except Exception as exc:
        return None, str(exc)


def capture_simulator_screenshot(udid: str, out_path: Path) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            ["xcrun", "simctl", "io", udid, "screenshot", str(out_path)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        return proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0
    except Exception:
        return False


def inspect_simulator_container(udid: str, bundle_id: str = DEFAULT_BUNDLE_ID) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            ["xcrun", "simctl", "get_app_container", udid, bundle_id, "data"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {
                "found": False,
                "error": proc.stderr.strip() or "app container not found",
            }
        container = Path(proc.stdout.strip())
        missions_dir = container / "Library" / "Application Support" / "nosignalmaps" / "missions"
        info = inspect_missions_dir(missions_dir)
        info["found"] = True
        info["container_root"] = str(container)
        return info
    except Exception as exc:
        return {"found": False, "error": str(exc)}


def audit_simulator_logs(log_text: str) -> dict[str, Any]:
    exceptions: list[dict[str, str]] = []
    loopback_hits = 0
    for line in log_text.splitlines():
        if LOOPBACK_ACTIVITY_PATTERN.search(line):
            loopback_hits += 1
        for kind, pat in EXCEPTION_PATTERNS:
            if pat.search(line):
                exceptions.append({"kind": kind, "line": line.strip()[:240]})
                break
    return {
        "total_lines": len(log_text.splitlines()),
        "exception_count": len(exceptions),
        "exceptions": exceptions[:25],
        "loopback_activity_hits": loopback_hits,
        "clean": len(exceptions) == 0,
    }


def collect_simulator_logs(udid: str, start_time_str: str, *, timeout: float = 30.0) -> dict[str, Any]:
    predicate = 'process == "App" OR subsystem CONTAINS "nosignal"'
    try:
        proc = subprocess.run(
            [
                "xcrun",
                "simctl",
                "spawn",
                udid,
                "log",
                "show",
                "--start",
                start_time_str,
                "--predicate",
                predicate,
                "--style",
                "compact",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        audit = audit_simulator_logs(proc.stdout)
        audit["returncode"] = proc.returncode
        if proc.returncode != 0 and proc.stderr.strip():
            audit["stderr"] = proc.stderr.strip()[:300]
        return audit
    except Exception as exc:
        return {
            "total_lines": 0,
            "exception_count": 0,
            "exceptions": [],
            "loopback_activity_hits": 0,
            "clean": True,
            "error": str(exc),
        }


def parse_xcuitest_output(stdout_text: str) -> dict[str, CujOutcome]:
    """Extract per-CUJ outcomes from `[CUJ_RESULT]` markers and XCTest `Test Case` lines."""
    outcomes: dict[str, CujOutcome] = {}
    marker_re = re.compile(r"\[CUJ_RESULT\]\s*(\{.*\})")
    testcase_re = re.compile(
        r"Test Case '-\[(?:AppUITests\.)?MobileCujUITests\s+(testCUJ\d+_[A-Za-z0-9_]+)\]'\s+(passed|failed|skipped)\s+\(([\d.]+)\s+seconds\)",
        re.IGNORECASE,
    )

    for line in stdout_text.splitlines():
        m_marker = marker_re.search(line)
        if m_marker:
            try:
                payload = json.loads(m_marker.group(1))
                cuj = str(payload.get("cuj", "")).upper()
                if cuj in CUJ_TITLES:
                    outcomes[cuj] = CujOutcome(
                        cuj=cuj,
                        title=CUJ_TITLES[cuj],
                        status=str(payload.get("status", "FAIL")).upper(),
                        detail=str(payload.get("detail", "")),
                    )
            except Exception:
                pass

        m_tc = testcase_re.search(line)
        if m_tc:
            method, raw_state, dur_str = m_tc.group(1), m_tc.group(2).lower(), m_tc.group(3)
            cuj = XCTEST_METHOD_TO_CUJ.get(method)
            if not cuj:
                continue
            dur = float(dur_str)
            mapped = "PASS" if raw_state == "passed" else ("BLOCKED" if raw_state == "skipped" else "FAIL")
            if cuj in outcomes:
                outcomes[cuj].duration_s = dur
                # XCTest failure overrides marker if assertion tripped afterwards
                if mapped == "FAIL":
                    outcomes[cuj].status = "FAIL"
            else:
                outcomes[cuj] = CujOutcome(
                    cuj=cuj,
                    title=CUJ_TITLES[cuj],
                    status=mapped,
                    duration_s=dur,
                    detail=f"XCTest {raw_state} ({dur:.2f}s)",
                )
    return outcomes


def run_xcode_cuj_tests(
    *,
    workspace: Path,
    scheme: str,
    sim_udid: str,
    report_dir: Path,
    test_without_building: bool = False,
    derived_data: Path | None = None,
    lan_server_url: str | None = None,
    pack_query: str = "Zion",
    full_pack_filter: str | None = None,
    skip_offlan_r2: bool = False,
    require_lan: bool = False,
    only_cujs: set[str] | None = None,
    timeout_s: float = 900.0,
) -> tuple[int, str, Path]:
    xcresult = report_dir / "MobileCuj.xcresult"
    if xcresult.exists():
        shutil.rmtree(xcresult, ignore_errors=True)

    action = "test-without-building" if test_without_building else "test"
    cmd = [
        "xcodebuild",
        action,
        "-workspace",
        str(workspace),
        "-scheme",
        scheme,
        "-destination",
        f"id={sim_udid}",
        "-resultBundlePath",
        str(xcresult),
    ]
    if derived_data:
        cmd.extend(["-derivedDataPath", str(derived_data)])

    if only_cujs:
        selected = [
            f"AppUITests/MobileCujUITests/{method}"
            for method, cuj in XCTEST_METHOD_TO_CUJ.items()
            if cuj in only_cujs
        ]
        for spec in selected:
            cmd.append(f"-only-testing:{spec}")
    else:
        cmd.append("-only-testing:AppUITests/MobileCujUITests")

    env = os.environ.copy()
    env["TEST_RUNNER_CUJ_TEST_PACK_QUERY"] = pack_query
    if lan_server_url:
        env["TEST_RUNNER_CUJ_LAN_SERVER_URL"] = lan_server_url
    if full_pack_filter:
        env["TEST_RUNNER_CUJ_FULL_PACK_FILTER"] = full_pack_filter
    if skip_offlan_r2:
        env["TEST_RUNNER_CUJ_SKIP_OFFLAN_R2"] = "1"
    if require_lan:
        env["TEST_RUNNER_CUJ_REQUIRE_LAN"] = "1"

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout_s,
        check=False,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    (report_dir / "xcodebuild-cuj.log").write_text(combined, encoding="utf-8")
    return proc.returncode, combined, xcresult


# ---------------------------------------------------------------------------
# Report Generation & Exit Code Policy
# ---------------------------------------------------------------------------


def compute_exit_code(outcomes: list[CujOutcome], *, fail_on_blocked: bool = False) -> int:
    for item in outcomes:
        if item.required and item.status == "FAIL":
            return 1
        if fail_on_blocked and item.required and item.status == "BLOCKED":
            return 2
    return 0


def generate_markdown_report(report: dict[str, Any]) -> str:
    lines: list[str] = [
        "# NoSignalMaps Mobile CUJ Validation Report",
        "",
        f"- **Generated (UTC):** `{report['generated_at']}`",
        f"- **Simulator UDID:** `{report.get('simulator', {}).get('udid') or 'N/A'}`",
        f"- **Overall Exit Code:** `{report['exit_code']}`",
        "",
        "## CUJ Summary Matrix (CUJ-1 through CUJ-9)",
        "",
        "| CUJ | Validation Scenario | Status | Duration (s) | Diagnostic / Evidence |",
        "| --- | --- | --- | ---: | --- |",
    ]
    for item in report["cujs"]:
        detail = str(item.get("detail", "")).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{item['cuj']}` | {item['title']} | **{item['status']}** | {item['duration_s']:.2f} | {detail} |"
        )

    sandbox = report.get("simulator_sandbox") or {}
    if sandbox:
        lines.extend(
            [
                "",
                "## Simulator Sandbox Forensics (`Library/Application Support/nosignalmaps/missions/`)",
                "",
                f"- **Found:** `{sandbox.get('found')}`",
                f"- **Full `.zim` (`ZIM\\x04`) count:** `{sandbox.get('full_zim_count', 0)}`",
                f"- **Area-Sliced `.zim` (`NSMSLIC1`) count:** `{sandbox.get('slice_zim_count', 0)}`",
                f"- **`.zim.idx` count:** `{len(sandbox.get('idx_files') or [])}`",
            ]
        )

    logs = report.get("simulator_logs") or {}
    if logs:
        lines.extend(
            [
                "",
                "## Simulator Unified Log Audit",
                "",
                f"- **Lines scanned:** `{logs.get('total_lines', 0)}`",
                f"- **Uncaught Swift/JS exceptions:** `{logs.get('exception_count', 0)}`",
                f"- **Loopback `127.0.0.1` activity hits:** `{logs.get('loopback_activity_hits', 0)}`",
            ]
        )

    shots = report.get("screenshots") or []
    if shots:
        lines.extend(["", "## Captured Screenshots", ""])
        for s in shots:
            lines.append(f"- `{s}`")

    lines.append("")
    return "\n".join(lines)


def write_reports(report_dir: Path, report: dict[str, Any]) -> tuple[Path, Path]:
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / "mobile-cuj-report.json"
    md_path = report_dir / "mobile-cuj-report.md"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_path.write_text(generate_markdown_report(report), encoding="utf-8")
    return json_path, md_path


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Run real End-to-End Mobile CUJ Validation (iOS Simulator + 3-Node Mesh + Cloudflare R2)."
    )
    p.add_argument("--seeder-url", default=os.environ.get("CUJ_SEEDER_URL", ""), help="Primary seeder mesh node base URL")
    p.add_argument("--replica-url", default=os.environ.get("CUJ_REPLICA_URL", ""), help="Replica mesh node base URL")
    p.add_argument("--edge-url", default=os.environ.get("CUJ_EDGE_URL", ""), help="Edge mesh node base URL")
    p.add_argument(
        "--node",
        action="append",
        default=[],
        metavar="NAME=URL",
        help="Named mesh node to probe in CUJ-9 (repeatable, or set CUJ_SITE_NODES='name=url,...')",
    )
    p.add_argument("--bootstrap-domain", default=DEFAULT_BOOTSTRAP_DOMAIN, help="Domain for _nosignalmesh TXT lookup")
    p.add_argument("--bootstrap-url", default=DEFAULT_BOOTSTRAP_URL, help="Signed bootstrap.json URL")
    p.add_argument("--ui-directory-url", default=DEFAULT_UI_DIRECTORY_URL, help="Community UI directory.json URL")
    p.add_argument("--privacy-url", default=DEFAULT_PRIVACY_URL, help="Privacy policy URL")

    p.add_argument("--sim-udid", default="", help="Booted iOS Simulator UDID (auto-detected if omitted)")
    p.add_argument("--bundle-id", default=DEFAULT_BUNDLE_ID, help="iOS app bundle identifier")
    p.add_argument(
        "--workspace",
        default=str(REPO_ROOT / "apps" / "mobile-companion" / "ios" / "App" / "App.xcworkspace"),
        help="Path to App.xcworkspace",
    )
    p.add_argument("--scheme", default="App", help="Xcode scheme containing AppUITests")
    p.add_argument("--derived-data", default="", help="Optional Xcode DerivedData path")
    p.add_argument(
        "--test-without-building",
        action="store_true",
        help="Use `xcodebuild test-without-building` instead of `xcodebuild test`",
    )
    p.add_argument("--lan-server-url", default=os.environ.get("CUJ_LAN_SERVER_URL", ""), help="LAN server URL passed to MobileCujUITests")
    p.add_argument("--pack-query", default=os.environ.get("CUJ_TEST_PACK_QUERY", "Zion"), help="Offline gazetteer query for CUJ-3")
    p.add_argument("--full-pack-filter", default=os.environ.get("CUJ_FULL_PACK_FILTER", ""), help="Pack filter substring for CUJ-4")
    p.add_argument("--require-lan", action="store_true", help="Fail CUJ-2/3/4 if no LAN server is reachable")

    p.add_argument(
        "--spawn-bonjour-canary",
        action="store_true",
        help="Spawn an ephemeral local nosignalmesh-node with mDNS enabled for CUJ-2 Bonjour validation",
    )
    p.add_argument("--mesh-node-bin", default="", help="Path to nosignalmesh-node binary")
    p.add_argument("--canary-zim-dir", default=os.environ.get("CUJ_CANARY_ZIM_DIR", ""), help="Directory of .zim/.zim.idx files for canary")

    p.add_argument("--skip-xcode", action="store_true", help="Skip iOS Simulator XCUITest execution")
    p.add_argument("--skip-r2", action="store_true", help="Skip CUJ-5 live Cloudflare R2 & bootstrap probes")
    p.add_argument("--skip-nodes", action="store_true", help="Skip CUJ-9 3-node site matrix probes")
    p.add_argument("--only-cuj", default="", help="Comma-separated CUJ IDs to run (e.g. CUJ-1,CUJ-5,CUJ-9)")
    p.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR), help="Directory for JSON/Markdown reports and screenshots")
    p.add_argument("--fail-on-blocked", action="store_true", help="Return non-zero exit code if any required CUJ is BLOCKED")
    return p


def collect_configured_nodes(args: argparse.Namespace) -> list[tuple[str, str]]:
    nodes: list[tuple[str, str]] = []
    if args.seeder_url.strip():
        nodes.append(("seeder", args.seeder_url.strip()))
    if args.replica_url.strip():
        nodes.append(("replica", args.replica_url.strip()))
    if args.edge_url.strip():
        nodes.append(("edge", args.edge_url.strip()))
    env_nodes = os.environ.get("CUJ_SITE_NODES", "").strip()
    if env_nodes:
        for item in env_nodes.split(","):
            if "=" in item:
                name, url = item.split("=", 1)
                if name.strip() and url.strip():
                    nodes.append((name.strip(), url.strip()))
    for item in args.node:
        if "=" in item:
            name, url = item.split("=", 1)
            if name.strip() and url.strip():
                nodes.append((name.strip(), url.strip()))
    return nodes


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    report_dir = Path(args.report_dir).resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    only_cujs: set[str] | None = (
        {c.strip().upper() for c in args.only_cuj.split(",") if c.strip()}
        if args.only_cuj.strip()
        else None
    )

    outcomes_by_id: dict[str, CujOutcome] = {}
    screenshots: list[str] = []
    canary_info: dict[str, Any] | None = None
    sim_info: dict[str, Any] = {}
    sandbox_info: dict[str, Any] = {}
    log_audit: dict[str, Any] = {}

    # 1. CUJ-9: Live 3-Node Site Matrix
    if not args.skip_nodes and (only_cujs is None or "CUJ-9" in only_cujs):
        nodes = collect_configured_nodes(args)
        outcomes_by_id["CUJ-9"] = probe_three_node_matrix(nodes)
    else:
        outcomes_by_id["CUJ-9"] = CujOutcome(
            cuj="CUJ-9", title=CUJ_TITLES["CUJ-9"], status="SKIPPED", required=False, detail="Skipped by CLI flags"
        )

    # 2. CUJ-5: Live Cloudflare R2 & Bootstrap Waterfall Matrix
    if not args.skip_r2 and (only_cujs is None or "CUJ-5" in only_cujs):
        outcomes_by_id["CUJ-5"] = probe_r2_and_bootstrap(
            bootstrap_domain=args.bootstrap_domain,
            bootstrap_url=args.bootstrap_url,
            ui_directory_url=args.ui_directory_url,
            privacy_url=args.privacy_url,
        )
    else:
        outcomes_by_id["CUJ-5"] = CujOutcome(
            cuj="CUJ-5", title=CUJ_TITLES["CUJ-5"], status="SKIPPED", required=False, detail="Skipped by CLI flags"
        )

    # 3. Real iOS Simulator XCUITest (CUJ-1, 2, 3, 4, 6, 7, 8)
    sim_cujs = [c for c in ("CUJ-1", "CUJ-2", "CUJ-3", "CUJ-4", "CUJ-6", "CUJ-7", "CUJ-8") if only_cujs is None or c in only_cujs]
    if not args.skip_xcode and sim_cujs:
        sim_udid, sim_label = detect_booted_simulator_udid(args.sim_udid or None)
        sim_info = {"udid": sim_udid, "label": sim_label}
        workspace = Path(args.workspace).resolve()
        if not sim_udid:
            for cid in sim_cujs:
                outcomes_by_id[cid] = CujOutcome(
                    cuj=cid, title=CUJ_TITLES[cid], status="BLOCKED", detail=f"No booted Simulator: {sim_label}"
                )
        elif not workspace.exists():
            for cid in sim_cujs:
                outcomes_by_id[cid] = CujOutcome(
                    cuj=cid, title=CUJ_TITLES[cid], status="BLOCKED", detail=f"Workspace not found: {workspace}"
                )
        else:
            before_png = report_dir / "sim_before_cuj.png"
            if capture_simulator_screenshot(sim_udid, before_png):
                screenshots.append(str(before_png))

            run_start_local = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            @contextmanager
            def maybe_canary() -> Iterator[dict[str, Any] | None]:
                if not args.spawn_bonjour_canary:
                    yield None
                    return
                mesh_bin = discover_mesh_node_binary(args.mesh_node_bin or None)
                if not mesh_bin:
                    yield {"ready": False, "error": "nosignalmesh-node binary not found"}
                    return
                zim_src = Path(args.canary_zim_dir).expanduser() if args.canary_zim_dir.strip() else None
                with ephemeral_bonjour_canary(mesh_bin, zim_source_dir=zim_src) as info:
                    yield info

            with maybe_canary() as c_info:
                canary_info = c_info
                effective_lan_url = args.lan_server_url.strip() or (
                    c_info["drop_url"] if (c_info and c_info.get("ready")) else ""
                )
                rc, xc_output, xcresult_path = run_xcode_cuj_tests(
                    workspace=workspace,
                    scheme=args.scheme,
                    sim_udid=sim_udid,
                    report_dir=report_dir,
                    test_without_building=args.test_without_building,
                    derived_data=Path(args.derived_data).resolve() if args.derived_data.strip() else None,
                    lan_server_url=effective_lan_url or None,
                    pack_query=args.pack_query,
                    full_pack_filter=args.full_pack_filter.strip() or None,
                    skip_offlan_r2=args.skip_r2,
                    require_lan=args.require_lan or bool(effective_lan_url),
                    only_cujs=set(sim_cujs) if only_cujs is not None else None,
                )
                sim_info["xcodebuild_returncode"] = rc
                sim_info["xcresult"] = str(xcresult_path)

            after_png = report_dir / "sim_after_cuj.png"
            if capture_simulator_screenshot(sim_udid, after_png):
                screenshots.append(str(after_png))

            sandbox_info = inspect_simulator_container(sim_udid, args.bundle_id)
            log_audit = collect_simulator_logs(sim_udid, run_start_local)

            parsed_ui = parse_xcuitest_output(xc_output)
            for cid in sim_cujs:
                if cid in parsed_ui:
                    outcome = parsed_ui[cid]
                else:
                    outcome = CujOutcome(
                        cuj=cid,
                        title=CUJ_TITLES[cid],
                        status="FAIL" if rc != 0 else "BLOCKED",
                        detail=f"No XCTest result emitted (xcodebuild rc={rc})",
                    )
                # Enrich CUJ-3 and CUJ-4 with real Simulator sandbox magic-byte verification
                if cid == "CUJ-3" and outcome.status == "PASS" and sandbox_info.get("found"):
                    slice_cnt = int(sandbox_info.get("slice_zim_count", 0))
                    outcome.evidence["sandbox_slice_zim_count"] = slice_cnt
                    if slice_cnt == 0:
                        outcome.status = "FAIL"
                        outcome.detail += " | SANDBOX CHECK FAILED: 0 NSMSLIC1 .zim files found in missions/"
                if cid == "CUJ-4" and outcome.status == "PASS" and sandbox_info.get("found"):
                    full_cnt = int(sandbox_info.get("full_zim_count", 0))
                    outcome.evidence["sandbox_full_zim_count"] = full_cnt
                    if full_cnt == 0:
                        outcome.status = "FAIL"
                        outcome.detail += " | SANDBOX CHECK FAILED: 0 ZIMv4 .zim files found in missions/"
                if outcome.status == "PASS" and log_audit.get("exception_count", 0) > 0:
                    outcome.evidence["log_exceptions"] = log_audit["exception_count"]
                outcomes_by_id[cid] = outcome
    else:
        for cid in ("CUJ-1", "CUJ-2", "CUJ-3", "CUJ-4", "CUJ-6", "CUJ-7", "CUJ-8"):
            if cid not in outcomes_by_id:
                outcomes_by_id[cid] = CujOutcome(
                    cuj=cid, title=CUJ_TITLES[cid], status="SKIPPED", required=False, detail="Skipped by CLI flags"
                )

    ordered_outcomes = [outcomes_by_id[f"CUJ-{i}"] for i in range(1, 10) if f"CUJ-{i}" in outcomes_by_id]
    exit_code = compute_exit_code(ordered_outcomes, fail_on_blocked=args.fail_on_blocked)

    report = {
        "schema": "nosignalmaps.mobile_cuj_report.v1",
        "generated_at": utc_now_iso(),
        "exit_code": exit_code,
        "summary": {
            "pass": sum(1 for o in ordered_outcomes if o.status == "PASS"),
            "fail": sum(1 for o in ordered_outcomes if o.status == "FAIL"),
            "blocked": sum(1 for o in ordered_outcomes if o.status == "BLOCKED"),
            "skipped": sum(1 for o in ordered_outcomes if o.status == "SKIPPED"),
        },
        "simulator": sim_info,
        "bonjour_canary": canary_info,
        "simulator_sandbox": sandbox_info,
        "simulator_logs": log_audit,
        "screenshots": screenshots,
        "cujs": [o.to_dict() for o in ordered_outcomes],
    }

    json_path, md_path = write_reports(report_dir, report)
    print(f"CUJ Validation Report written to:\n  JSON: {json_path}\n  MD:   {md_path}")
    for o in ordered_outcomes:
        print(f"  [{o.status:7s}] {o.cuj}: {o.detail}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
