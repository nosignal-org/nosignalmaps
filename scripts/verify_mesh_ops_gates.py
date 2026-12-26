#!/usr/bin/env python3
"""Phase 3 Operational Validation Gate harness for NoSignalMesh / NoSignalDrop.

Supports read-only preflight readiness probing, structured evidence validation
and recording for the three operational gates:
  - SG-14: Private R2 Seed-Gate live check, Proof-of-Seeding audit + >=10-seeder
           auto-shutoff, monthly R2 Class A/B ops budget check, and sibling
           .outboard HTTP 200 verification on R2 & Archive.org <70 GB wave URLs.
  - WAN-T1-T10: 3-site public-WAN validation evidence including explicit
           relay-cliff WebSeed takeover assertion (64 KiB/s forced relay paired
           with concurrent HTTP 206 WebSeed bulk GB throughput).
  - FMD-V14: Physical-device Airplane Mode drill evidence (iOS/Android devices,
           1-scan QR join, captive HTTP 206 /drop speed & BLAKE3 match,
           personal_tracks* 403/blocked isolation proof, and Android hotspot
           cross-OS handoff).

Also emits copy-paste-ready Markdown snippets formatted for okf/log.md and the
three operational contract documents via --emit-okf-snippet.

Stdlib-only (no third-party runtime dependencies).
"""

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any, Callable, Iterable
import urllib.error
import urllib.parse
import urllib.request

SCHEMA_EVIDENCE = "nosignalmesh.ops-validation-evidence.v1"
SCHEMA_PREFLIGHT = "nosignalmesh.ops-preflight.v1"
SCHEMA_REPORT = "nosignalmesh.ops-validation-report.v1"

ALL_GATES: tuple[str, ...] = ("SG-14", "WAN-T1-T10", "FMD-V14")

DEFAULT_BOOTSTRAP_DNS_RECORD = "_nosignalmesh.nosignalmaps.com"
DEFAULT_DOH_ENDPOINTS: tuple[str, ...] = (
    "https://cloudflare-dns.com/dns-query",
    "https://dns.google/resolve",
)

# Canonical Seed-Gate & Archive.org limits (matching rust/openmapzim-iroh/src/seed_gate.rs)
R2_DEFAULT_BUCKET = "nosignalmesh-seed-private"
R2_MAX_PRESIGN_EXPIRES_S = 900
R2_MIN_SATURATION_SEEDERS = 10
R2_AUDIT_MIN_CHUNKS = 2
R2_AUDIT_MAX_LATENCY_S = 5.0
R2_MAX_CLASS_A_OPS_MONTHLY = 800_000
R2_MAX_CLASS_B_OPS_MONTHLY = 8_500_000
ARCHIVE_WAVE_MAX_BYTES = 70_000_000_000  # strict < 70 GB
VALID_AUDIT_ALPNS = ("/nosignalmesh/bao-range/1", "/openmapzim/bao-range/1")

# Canonical WAN & Relay-Cliff limits
WAN_REQUIRED_TESTS: tuple[str, ...] = (
    "T1",
    "T2",
    "T3",
    "T4",
    "T5",
    "T6",
    "T7",
    "T8",
    "T9a",
    "T9b",
    "T10",
)
EXPECTED_3SITE_PHASES: tuple[str, ...] = (
    "bootstrap",
    "probe",
    "t4-start",
    "t4-finish",
    "t5-peak",
    "t5-finish",
    "t6-ledbat",
    "t7-exhaust",
    "t7-resume",
    "t8-replicate-replica",
    "t9a-peer-cap",
    "t9b-start",
    "t9b-finish",
    "t10-relay-only",
)
RELAY_CLIFF_MAX_CAP_KIB_S = 64.0
RELAY_CLIFF_MIN_SPEEDUP_FACTOR = 4.0
RELAY_CLIFF_MIN_WEBSEED_SHARE = 0.80
RELAY_CLIFF_MIN_BULK_BYTES = 1_000_000_000  # 1 GB bulk throughput proof

# Canonical Field Mission Drop limits
FMD_QR_PREFIX = "nosignalmaps://m?v=1&d="
FMD_MAX_QR_URI_BYTES = 520

# Secret environment variable names (checked for presence ONLY; NEVER printed)
R2_CORE_SECRET_ENV_VARS: tuple[str, ...] = (
    "CLOUDFLARE_ACCOUNT_ID",
    "CLOUDFLARE_R2_ACCESS_KEY_ID",
    "CLOUDFLARE_R2_SECRET_ACCESS_KEY",
)
OPTIONAL_SECRET_ENV_VARS: tuple[str, ...] = (
    "OPENMAPZIM_SEED_TOKEN",
    "NOSIGNAL_SEED_TOKEN",
    "CLOUDFLARE_API_TOKEN",
    "IROH_RELAY_ACCESS_TOKEN",
    "OPENMAPZIM_CUSTOM_RELAY_TOKEN",
)
ALL_SECRET_ENV_VARS: tuple[str, ...] = R2_CORE_SECRET_ENV_VARS + OPTIONAL_SECRET_ENV_VARS

SENSITIVE_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "x-amz-signature",
        "x-amz-credential",
        "x-amz-security-token",
        "signature",
        "token",
        "access_token",
        "api_key",
        "apikey",
        "secret",
        "password",
        "auth",
    }
)

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(X-Amz-Signature|X-Amz-Credential|X-Amz-Security-Token|"
    r"CLOUDFLARE_R2_SECRET_ACCESS_KEY|CLOUDFLARE_R2_ACCESS_KEY_ID|"
    r"CLOUDFLARE_ACCOUNT_ID|CLOUDFLARE_API_TOKEN|OPENMAPZIM_SEED_TOKEN|"
    r"NOSIGNAL_SEED_TOKEN|IROH_RELAY_ACCESS_TOKEN|OPENMAPZIM_CUSTOM_RELAY_TOKEN)"
    r"([=:]\s*)([^\s&\"'`,;]+)"
)
BEARER_RE = re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9._~+/=-]{8,})")
AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
GH_TOKEN_RE = re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{36,}\b")
PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
)
R2_LEAK_RE = re.compile(
    r"(?i)(r2\.cloudflarestorage\.com|x-amz-signature|x-amz-expires)"
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and bool(HEX64_RE.fullmatch(value))


def _url_host_is_ip_literal(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return True
    host = (parsed.hostname or "").strip()
    if not host:
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_https_non_ip_url(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = urllib.parse.urlsplit(value.strip())
    except ValueError:
        return False
    return parsed.scheme == "https" and bool(parsed.hostname) and not _url_host_is_ip_literal(value)


def sanitize_url(url: str) -> str:
    """Strip userinfo and sensitive query parameters from a URL for safe reporting."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return "<invalid-url>"
    netloc = parsed.hostname or ""
    if ":" in netloc and not netloc.startswith("["):
        netloc = f"[{netloc}]"
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    if parsed.query:
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        safe_pairs = [
            (k, "[REDACTED]" if k.lower() in SENSITIVE_QUERY_KEYS else v)
            for k, v in pairs
        ]
        query = urllib.parse.urlencode(safe_pairs)
    else:
        query = ""
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, query, ""))


def collect_secret_values_from_env(env: dict[str, str] | None = None) -> tuple[str, ...]:
    """Collect non-empty secret env values solely for redaction guards."""
    source = env if env is not None else os.environ
    vals: list[str] = []
    for name in ALL_SECRET_ENV_VARS:
        raw = source.get(name, "").strip()
        if len(raw) >= 4:
            vals.append(raw)
    return tuple(sorted(set(vals), key=len, reverse=True))


def redact_secrets_in_text(text: str, secret_values: Iterable[str] = ()) -> str:
    """Ensure no secret values, tokens, PEM blocks, or presigned signatures appear in text."""
    out = PEM_BLOCK_RE.sub("[REDACTED_PRIVATE_KEY]", text)
    out = AWS_KEY_RE.sub("[REDACTED_AWS_KEY]", out)
    out = GH_TOKEN_RE.sub("[REDACTED_GH_TOKEN]", out)
    out = BEARER_RE.sub(r"\1[REDACTED]", out)
    out = SECRET_ASSIGNMENT_RE.sub(r"\1\2[REDACTED]", out)
    for secret in sorted((s for s in secret_values if s and len(s) >= 4), key=len, reverse=True):
        out = out.replace(secret, "[REDACTED]")
    return out


def sanitize_for_output(obj: Any, secret_values: Iterable[str] = ()) -> Any:
    """Recursively sanitize nested JSON structures before emission."""
    secrets = tuple(s for s in secret_values if s and len(s) >= 4)
    if isinstance(obj, str):
        return redact_secrets_in_text(obj, secrets)
    if isinstance(obj, list):
        return [sanitize_for_output(item, secrets) for item in obj]
    if isinstance(obj, tuple):
        return [sanitize_for_output(item, secrets) for item in obj]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            key_s = str(k)
            if key_s.lower() in SENSITIVE_QUERY_KEYS or key_s in ALL_SECRET_ENV_VARS:
                cleaned[key_s] = "[REDACTED]" if isinstance(v, str) and v else v
            else:
                cleaned[key_s] = sanitize_for_output(v, secrets)
        return cleaned
    return obj


# ---------------------------------------------------------------------------
# DNS TXT Parser & DoH Preflight Probe
# ---------------------------------------------------------------------------


def _unquote_dns_txt_data(raw: str) -> str:
    """Match rust/openmapzim-iroh/src/bootstrap_client.rs::unquote_dns_txt_data."""
    out: list[str] = []
    in_quotes = False
    escaped = False
    for ch in raw:
        if escaped:
            out.append(ch)
            escaped = False
        elif ch == "\\" and in_quotes:
            escaped = True
        elif ch == '"':
            in_quotes = not in_quotes
        elif in_quotes:
            out.append(ch)
        elif not ch.isspace():
            out.append(ch)
    return "".join(out)


def parse_dns_txt_pointer(raw: str) -> dict[str, str]:
    """Strict parser for _nosignalmesh.nosignalmaps.com TXT bootstrap pointer.

    Expected format:
      v=nsm1;url=https://bootstrap.nosignalmaps.com/v1/bootstrap.json;pk=<64-lowercase-hex>
    """
    unquoted = _unquote_dns_txt_data(raw)
    seen: set[str] = set()
    version: str | None = None
    url: str | None = None
    pk: str | None = None

    for part in unquoted.split(";"):
        trimmed = part.strip()
        if not trimmed:
            continue
        if "=" not in trimmed:
            raise ValueError(f"malformed TXT token: {trimmed!r}")
        k, v = trimmed.split("=", 1)
        key = k.strip().lower()
        val = v.strip()
        if key in seen:
            raise ValueError(f"duplicate TXT key: {key}")
        seen.add(key)
        if key == "v":
            version = val
        elif key == "url":
            url = val
        elif key == "pk":
            if not _is_hex64(val):
                raise ValueError("pk must be 64 lowercase hex chars")
            pk = val

    if version is None:
        raise ValueError("missing v field")
    if version != "nsm1":
        raise ValueError(f"unsupported TXT version: {version}")
    if url is None or not _is_https_non_ip_url(url):
        raise ValueError("url must be a valid non-IP https URL")
    if pk is None:
        raise ValueError("missing pk field")

    return {"v": version, "url": url, "pk": pk}


def default_doh_fetch(url: str, timeout_s: float) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/dns-json",
            "User-Agent": "NoSignalMesh-OpsPreflight/1.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def probe_dns_txt_doh(
    record: str = DEFAULT_BOOTSTRAP_DNS_RECORD,
    *,
    endpoints: tuple[str, ...] = DEFAULT_DOH_ENDPOINTS,
    timeout_s: float = 5.0,
    fetcher: Callable[[str, float], dict[str, Any]] | None = None,
    skip_network: bool = False,
) -> dict[str, Any]:
    """Read-only DoH TXT probe for the NoSignalMesh bootstrap DNS pointer."""
    if skip_network:
        return {
            "record": record,
            "status": "skipped",
            "valid_pointer": False,
            "pointer": None,
            "endpoint_used": None,
            "errors": [],
        }

    fetch_fn = fetcher or default_doh_fetch
    errors: list[str] = []

    for endpoint in endpoints:
        query = urllib.parse.urlencode({"name": record, "type": "TXT"})
        url = f"{endpoint}?{query}"
        try:
            payload = fetch_fn(url, timeout_s)
        except Exception as exc:  # noqa: BLE001 - safe offline fallback
            errors.append(f"{endpoint}: {type(exc).__name__}: {exc}")
            continue

        rcode = payload.get("Status")
        answers = payload.get("Answer") or []
        txt_records: list[str] = []
        for ans in answers:
            if not isinstance(ans, dict):
                continue
            # Type 16 = TXT
            if ans.get("type") in (16, "TXT") and isinstance(ans.get("data"), str):
                txt_records.append(ans["data"])

        parsed_valid: dict[str, str] | None = None
        parse_errors: list[str] = []
        for raw_txt in txt_records:
            try:
                parsed_valid = parse_dns_txt_pointer(raw_txt)
                break
            except ValueError as exc:
                parse_errors.append(str(exc))

        if parsed_valid is not None:
            return {
                "record": record,
                "status": "ok",
                "rcode": rcode,
                "valid_pointer": True,
                "pointer": parsed_valid,
                "txt_count": len(txt_records),
                "endpoint_used": endpoint,
                "errors": errors,
            }

        return {
            "record": record,
            "status": "missing_or_invalid_txt",
            "rcode": rcode,
            "valid_pointer": False,
            "pointer": None,
            "txt_count": len(txt_records),
            "parse_errors": parse_errors,
            "endpoint_used": endpoint,
            "errors": errors,
        }

    return {
        "record": record,
        "status": "unreachable",
        "valid_pointer": False,
        "pointer": None,
        "endpoint_used": None,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Read-Only Preflight Checks
# ---------------------------------------------------------------------------


def _parse_int_env(env: dict[str, str], name: str, default: int) -> tuple[int | None, str | None]:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default, None
    try:
        return int(raw.strip()), None
    except ValueError:
        return None, f"{name} is not a valid integer"


def check_r2_seed_gate_env(
    repo_root: Path,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Read-only check of R2 Seed-Gate env readiness without exposing secret values."""
    source = dict(os.environ) if env is None else dict(env)
    issues: list[str] = []

    secret_presence: dict[str, dict[str, Any]] = {}
    for var in R2_CORE_SECRET_ENV_VARS:
        secret_presence[var] = {
            "required_for_live_r2": True,
            "configured": bool(source.get(var, "").strip()),
        }
    for var in OPTIONAL_SECRET_ENV_VARS:
        secret_presence[var] = {
            "required_for_live_r2": False,
            "configured": bool(source.get(var, "").strip()),
        }

    missing_core = [
        var for var in R2_CORE_SECRET_ENV_VARS if not secret_presence[var]["configured"]
    ]
    credentials_ready = len(missing_core) == 0

    bucket = (source.get("R2_BUCKET_NAME") or R2_DEFAULT_BUCKET).strip()
    if not bucket or "/" in bucket or "\\" in bucket:
        issues.append("R2_BUCKET_NAME must be a non-empty bucket identifier without slashes")

    presign_s, err = _parse_int_env(source, "R2_PRESIGN_EXPIRES_S", R2_MAX_PRESIGN_EXPIRES_S)
    if err:
        issues.append(err)
    elif presign_s is not None and not (1 <= presign_s <= R2_MAX_PRESIGN_EXPIRES_S):
        issues.append(
            f"R2_PRESIGN_EXPIRES_S={presign_s} outside contract bound 1..{R2_MAX_PRESIGN_EXPIRES_S}"
        )

    sat_seeders, err = _parse_int_env(
        source, "R2_MAX_VERIFIED_SEEDERS_PER_PACK", R2_MIN_SATURATION_SEEDERS
    )
    if err:
        issues.append(err)
    elif sat_seeders is not None and sat_seeders < R2_MIN_SATURATION_SEEDERS:
        issues.append(
            f"R2_MAX_VERIFIED_SEEDERS_PER_PACK={sat_seeders} below minimum {R2_MIN_SATURATION_SEEDERS}"
        )

    class_a_cap, err = _parse_int_env(
        source, "R2_MAX_CLASS_A_OPS_MONTHLY", R2_MAX_CLASS_A_OPS_MONTHLY
    )
    if err:
        issues.append(err)
    elif class_a_cap is not None and not (1 <= class_a_cap <= R2_MAX_CLASS_A_OPS_MONTHLY):
        issues.append(
            f"R2_MAX_CLASS_A_OPS_MONTHLY={class_a_cap} outside 1..{R2_MAX_CLASS_A_OPS_MONTHLY}"
        )

    class_b_cap, err = _parse_int_env(
        source, "R2_MAX_CLASS_B_OPS_MONTHLY", R2_MAX_CLASS_B_OPS_MONTHLY
    )
    if err:
        issues.append(err)
    elif class_b_cap is not None and not (1 <= class_b_cap <= R2_MAX_CLASS_B_OPS_MONTHLY):
        issues.append(
            f"R2_MAX_CLASS_B_OPS_MONTHLY={class_b_cap} outside 1..{R2_MAX_CLASS_B_OPS_MONTHLY}"
        )

    ingest_script = repo_root / "scripts" / "sync_drive_to_nas_and_r2.sh"
    ingest_present = ingest_script.is_file()
    ingest_exec = ingest_present and os.access(ingest_script, os.X_OK)
    if not ingest_present:
        issues.append("missing scripts/sync_drive_to_nas_and_r2.sh")
    elif not ingest_exec:
        issues.append("scripts/sync_drive_to_nas_and_r2.sh is not executable")

    return {
        "credentials_ready": credentials_ready,
        "missing_core_env_vars": missing_core,
        "secret_env_status": secret_presence,
        "config": {
            "r2_bucket_name": bucket,
            "r2_presign_expires_s": presign_s,
            "r2_max_verified_seeders_per_pack": sat_seeders,
            "r2_max_class_a_ops_monthly": class_a_cap,
            "r2_max_class_b_ops_monthly": class_b_cap,
            "ingest_script_present": ingest_present,
            "ingest_script_executable": ingest_exec,
        },
        "config_valid": len(issues) == 0,
        "issues": issues,
    }


def check_deploy_and_binaries(repo_root: Path) -> dict[str, Any]:
    """Read-only inventory of compose stacks, Dockerfiles, and local CLI binaries."""
    expected_bundles = {
        "seeder_compose": "deploy/seeder-node/docker-compose.yml",
        "seeder_single_compose": "deploy/seeder-node/docker-compose.single.yml",
        "replica_compose": "deploy/replica-node/docker-compose.yml",
        "peer_compose": "deploy/peer-node/docker-compose.yml",
        "relay_dmz_compose": "deploy/relay-dmz/docker-compose.yml",
        "relay_dmz_readme": "deploy/relay-dmz/README.md",
        "dockerfile_nosignalmesh": "deploy/Dockerfile.nosignalmesh",
        "dockerfile_iroh": "deploy/Dockerfile.iroh",
    }
    bundle_status: dict[str, bool] = {}
    missing_bundles: list[str] = []
    for key, rel in expected_bundles.items():
        exists = (repo_root / rel).is_file()
        bundle_status[key] = exists
        if not exists:
            missing_bundles.append(rel)

    replica_compose_path = repo_root / "deploy" / "replica-node" / "docker-compose.yml"
    seed_bootstrap_profile = False
    if replica_compose_path.is_file():
        seed_bootstrap_profile = "seed-bootstrap" in replica_compose_path.read_text(
            encoding="utf-8", errors="replace"
        )

    relay_readme_path = repo_root / "deploy" / "relay-dmz" / "README.md"
    relay_64kib_cap_documented = False
    if relay_readme_path.is_file():
        relay_64kib_cap_documented = "65536" in relay_readme_path.read_text(
            encoding="utf-8", errors="replace"
        )

    rust_target_bins = [
        repo_root / "rust" / "openmapzim-iroh" / "target" / "release" / "nosignalmesh-node",
        repo_root / "rust" / "openmapzim-iroh" / "target" / "debug" / "nosignalmesh-node",
    ]
    local_node_bin = next((p for p in rust_target_bins if p.is_file() and os.access(p, os.X_OK)), None)
    path_node_bin = shutil.which("nosignalmesh-node")

    tools = {
        "nosignalmesh_node_in_path": bool(path_node_bin),
        "nosignalmesh_node_in_target": local_node_bin is not None,
        "docker": bool(shutil.which("docker")),
        "rclone": bool(shutil.which("rclone")),
        "cargo": bool(shutil.which("cargo")),
        "python3": bool(shutil.which("python3")),
    }

    return {
        "bundles": bundle_status,
        "all_bundles_present": len(missing_bundles) == 0,
        "missing_bundles": missing_bundles,
        "replica_seed_bootstrap_profile_present": seed_bootstrap_profile,
        "relay_dmz_64kib_cap_documented": relay_64kib_cap_documented,
        "tools": tools,
    }


def check_live_3site_runner_sanity(
    repo_root: Path,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Read-only AST & syntax sanity check on scripts/run_live_3site_mesh_validation.py."""
    source_env = dict(os.environ) if env is None else dict(env)
    script_path = repo_root / "scripts" / "run_live_3site_mesh_validation.py"
    if not script_path.is_file():
        return {
            "present": False,
            "syntax_ok": False,
            "phases_found": [],
            "missing_phases": list(EXPECTED_3SITE_PHASES),
            "site_urls_configured": {},
            "issues": ["missing scripts/run_live_3site_mesh_validation.py"],
        }

    issues: list[str] = []
    text = script_path.read_text(encoding="utf-8")
    syntax_ok = False
    phases_found: list[str] = []
    try:
        compile(text, str(script_path), "exec")
        tree = ast.parse(text, filename=str(script_path))
        syntax_ok = True
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "PHASES":
                        if isinstance(node.value, ast.Dict):
                            for key_node in node.value.keys:
                                if isinstance(key_node, ast.Constant) and isinstance(
                                    key_node.value, str
                                ):
                                    phases_found.append(key_node.value)
    except SyntaxError as exc:
        issues.append(f"syntax error: {exc}")

    missing_phases = [p for p in EXPECTED_3SITE_PHASES if p not in phases_found]
    if missing_phases:
        issues.append(f"missing expected PHASES: {missing_phases}")

    site_urls_configured: dict[str, dict[str, Any]] = {}
    for env_var in ("TERRA_SEEDER_URL", "TERRA_REPLICA_URL", "TERRA_PEER_URL"):
        val = source_env.get(env_var, "").strip()
        site_urls_configured[env_var] = {
            "configured": bool(val),
            "sanitized_url": sanitize_url(val) if val else None,
        }

    return {
        "present": True,
        "syntax_ok": syntax_ok,
        "phases_found": phases_found,
        "missing_phases": missing_phases,
        "site_urls_configured": site_urls_configured,
        "all_site_urls_configured": all(
            v["configured"] for v in site_urls_configured.values()
        ),
        "issues": issues,
    }


def run_preflight(
    repo_root: Path,
    *,
    env: dict[str, str] | None = None,
    dns_record: str = DEFAULT_BOOTSTRAP_DNS_RECORD,
    doh_timeout_s: float = 5.0,
    skip_network: bool = False,
    doh_fetcher: Callable[[str, float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute all safe read-only Phase 3 preflight probes."""
    source_env = dict(os.environ) if env is None else dict(env)
    secret_values = collect_secret_values_from_env(source_env)

    r2_check = check_r2_seed_gate_env(repo_root, env=source_env)
    dns_check = probe_dns_txt_doh(
        record=dns_record,
        timeout_s=doh_timeout_s,
        fetcher=doh_fetcher,
        skip_network=skip_network,
    )
    bundles_check = check_deploy_and_binaries(repo_root)
    runner_check = check_live_3site_runner_sanity(repo_root, env=source_env)

    blocking_gaps: list[str] = []
    warnings: list[str] = []

    if not r2_check["credentials_ready"]:
        blocking_gaps.append(
            "SG-14 live R2 credentials unset: " + ", ".join(r2_check["missing_core_env_vars"])
        )
    if not r2_check["config_valid"]:
        blocking_gaps.extend(f"SG-14 config: {item}" for item in r2_check["issues"])
    if not bundles_check["all_bundles_present"]:
        blocking_gaps.append(
            "Missing deploy bundles: " + ", ".join(bundles_check["missing_bundles"])
        )
    if not runner_check["syntax_ok"] or runner_check["missing_phases"]:
        blocking_gaps.extend(f"WAN runner: {item}" for item in runner_check["issues"])
    if not runner_check["all_site_urls_configured"]:
        warnings.append(
            "WAN-T1-T10 live endpoint env vars (TERRA_SEEDER_URL, TERRA_REPLICA_URL, "
            "TERRA_PEER_URL) not all configured in current shell"
        )
    if dns_check["status"] == "unreachable":
        warnings.append(f"DNS TXT DoH probe for {dns_record} unreachable (offline or blocked)")
    elif dns_check["status"] == "missing_or_invalid_txt":
        warnings.append(f"DNS TXT record {dns_record} missing valid v=nsm1 bootstrap pointer")
    if not (
        bundles_check["tools"]["nosignalmesh_node_in_path"]
        or bundles_check["tools"]["nosignalmesh_node_in_target"]
    ):
        warnings.append("Local nosignalmesh-node binary not found in PATH or target/")

    ready_local_assets = (
        r2_check["config_valid"]
        and bundles_check["all_bundles_present"]
        and runner_check["syntax_ok"]
        and not runner_check["missing_phases"]
    )
    ready_live_r2 = ready_local_assets and r2_check["credentials_ready"]
    ready_live_wan = ready_local_assets and runner_check["all_site_urls_configured"]

    if ready_live_r2 and ready_live_wan and dns_check["valid_pointer"]:
        overall_status = "ready"
    elif ready_local_assets:
        overall_status = "partial_env_pending"
    else:
        overall_status = "not_ready"

    report = {
        "schema": SCHEMA_PREFLIGHT,
        "checked_at_utc": _utc_now_iso(),
        "overall_status": overall_status,
        "readiness": {
            "local_repo_assets_ready": ready_local_assets,
            "live_r2_cutover_ready": ready_live_r2,
            "live_3site_wan_ready": ready_live_wan,
            "dns_txt_bootstrap_verified": dns_check["valid_pointer"],
        },
        "checks": {
            "r2_seed_gate_env": r2_check,
            "dns_txt_bootstrap": dns_check,
            "deploy_and_binaries": bundles_check,
            "live_3site_runner": runner_check,
        },
        "blocking_gaps": blocking_gaps,
        "warnings": warnings,
    }
    return sanitize_for_output(report, secret_values)


# ---------------------------------------------------------------------------
# Phase 3 Evidence Validators (SG-14, WAN-T1-T10, FMD-V14)
# ---------------------------------------------------------------------------


def _require_dict(obj: Any, path: str, errors: list[str]) -> dict[str, Any]:
    if not isinstance(obj, dict):
        errors.append(f"{path}: expected object")
        return {}
    return obj


def _require_bool_true(obj: dict[str, Any], key: str, path: str, errors: list[str]) -> None:
    if obj.get(key) is not True:
        errors.append(f"{path}.{key}: must be true (got {obj.get(key)!r})")


def _require_number(
    obj: dict[str, Any], key: str, path: str, errors: list[str]
) -> float | None:
    val = obj.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        errors.append(f"{path}.{key}: must be a number (got {val!r})")
        return None
    return float(val)


def _require_int(obj: dict[str, Any], key: str, path: str, errors: list[str]) -> int | None:
    val = obj.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        errors.append(f"{path}.{key}: must be an integer (got {val!r})")
        return None
    return val


def validate_sg14_evidence(payload: Any) -> dict[str, Any]:
    """Validate SG-14 R2 Seed-Gate live cutover & Archive.org <70 GB wave evidence."""
    errors: list[str] = []
    data = _require_dict(payload, "SG-14", errors)

    bucket_name = data.get("bucket_name")
    if not isinstance(bucket_name, str) or not bucket_name.strip() or "/" in bucket_name:
        errors.append("SG-14.bucket_name: must be a non-empty bucket name without slashes")

    # 1. Private R2 bucket live check
    r2_priv = _require_dict(data.get("r2_private_bucket"), "SG-14.r2_private_bucket", errors)
    _require_bool_true(r2_priv, "r2_dev_public_disabled", "SG-14.r2_private_bucket", errors)
    unauth_status = _require_int(
        r2_priv, "unauthenticated_get_status", "SG-14.r2_private_bucket", errors
    )
    if unauth_status is not None and unauth_status not in (401, 403):
        errors.append(
            f"SG-14.r2_private_bucket.unauthenticated_get_status: must be 401 or 403 (got {unauth_status})"
        )
    presigned_status = _require_int(
        r2_priv, "presigned_get_status", "SG-14.r2_private_bucket", errors
    )
    if presigned_status is not None and presigned_status not in (200, 206):
        errors.append(
            f"SG-14.r2_private_bucket.presigned_get_status: must be 200 or 206 (got {presigned_status})"
        )
    presign_ttl = _require_int(r2_priv, "presign_expires_s", "SG-14.r2_private_bucket", errors)
    if presign_ttl is not None and not (1 <= presign_ttl <= R2_MAX_PRESIGN_EXPIRES_S):
        errors.append(
            f"SG-14.r2_private_bucket.presign_expires_s: must be within 1..{R2_MAX_PRESIGN_EXPIRES_S} (got {presign_ttl})"
        )
    _require_bool_true(
        r2_priv, "zero_r2_url_leak_in_bootstrap", "SG-14.r2_private_bucket", errors
    )

    if "public_hygiene_passed" in data and data.get("public_hygiene_passed") is not True:
        errors.append("SG-14.public_hygiene_passed: must be true when provided")

    # 2. Proof-of-Seeding audit + >=10-seeder auto-shutoff
    pos = _require_dict(data.get("proof_of_seeding"), "SG-14.proof_of_seeding", errors)
    audit_alpn = pos.get("audit_alpn")
    if audit_alpn not in VALID_AUDIT_ALPNS:
        errors.append(
            f"SG-14.proof_of_seeding.audit_alpn: must be one of {VALID_AUDIT_ALPNS} (got {audit_alpn!r})"
        )
    chunks = _require_int(pos, "chunks_verified", "SG-14.proof_of_seeding", errors)
    if chunks is not None and chunks < R2_AUDIT_MIN_CHUNKS:
        errors.append(
            f"SG-14.proof_of_seeding.chunks_verified: must be >= {R2_AUDIT_MIN_CHUNKS} (got {chunks})"
        )
    latency_s = _require_number(pos, "audit_latency_s", "SG-14.proof_of_seeding", errors)
    if latency_s is not None and not (0.0 < latency_s < R2_AUDIT_MAX_LATENCY_S):
        errors.append(
            f"SG-14.proof_of_seeding.audit_latency_s: must be strictly in (0, {R2_AUDIT_MAX_LATENCY_S}) s (got {latency_s})"
        )
    _require_bool_true(pos, "healthy_seeder_passed", "SG-14.proof_of_seeding", errors)
    unhealthy_status = _require_int(
        pos, "unhealthy_seeder_rejected_status", "SG-14.proof_of_seeding", errors
    )
    if unhealthy_status is not None and unhealthy_status != 403:
        errors.append(
            f"SG-14.proof_of_seeding.unhealthy_seeder_rejected_status: must be 403 (got {unhealthy_status})"
        )

    shutoff = _require_dict(pos.get("auto_shutoff"), "SG-14.proof_of_seeding.auto_shutoff", errors)
    sat_threshold = _require_int(
        shutoff, "saturation_threshold", "SG-14.proof_of_seeding.auto_shutoff", errors
    )
    verified_seeders = _require_int(
        shutoff, "verified_seeders_count", "SG-14.proof_of_seeding.auto_shutoff", errors
    )
    if sat_threshold is not None and sat_threshold < R2_MIN_SATURATION_SEEDERS:
        errors.append(
            f"SG-14.proof_of_seeding.auto_shutoff.saturation_threshold: must be >= {R2_MIN_SATURATION_SEEDERS} (got {sat_threshold})"
        )
    if verified_seeders is not None:
        required_min = max(R2_MIN_SATURATION_SEEDERS, sat_threshold or R2_MIN_SATURATION_SEEDERS)
        if verified_seeders < required_min:
            errors.append(
                f"SG-14.proof_of_seeding.auto_shutoff.verified_seeders_count: must be >= {required_min} to trigger auto-shutoff (got {verified_seeders})"
            )
    _require_bool_true(
        shutoff, "shutoff_triggered", "SG-14.proof_of_seeding.auto_shutoff", errors
    )
    shutoff_status = _require_int(
        shutoff, "shutoff_http_status", "SG-14.proof_of_seeding.auto_shutoff", errors
    )
    if shutoff_status is not None and shutoff_status != 403:
        errors.append(
            f"SG-14.proof_of_seeding.auto_shutoff.shutoff_http_status: must be 403 (got {shutoff_status})"
        )
    if shutoff.get("shutoff_reason") != "swarm_healthy":
        errors.append(
            f"SG-14.proof_of_seeding.auto_shutoff.shutoff_reason: must be 'swarm_healthy' (got {shutoff.get('shutoff_reason')!r})"
        )
    _require_bool_true(
        shutoff, "active_peers_zero_ip", "SG-14.proof_of_seeding.auto_shutoff", errors
    )

    # 3. R2 Class A/B ops monthly budget check
    ops = _require_dict(data.get("r2_ops_budget"), "SG-14.r2_ops_budget", errors)
    class_a = _require_int(ops, "class_a_ops_monthly", "SG-14.r2_ops_budget", errors)
    class_a_lim = _require_int(ops, "class_a_limit_monthly", "SG-14.r2_ops_budget", errors)
    class_b = _require_int(ops, "class_b_ops_monthly", "SG-14.r2_ops_budget", errors)
    class_b_lim = _require_int(ops, "class_b_limit_monthly", "SG-14.r2_ops_budget", errors)
    if class_a_lim is not None and not (1 <= class_a_lim <= R2_MAX_CLASS_A_OPS_MONTHLY):
        errors.append(
            f"SG-14.r2_ops_budget.class_a_limit_monthly: must be within 1..{R2_MAX_CLASS_A_OPS_MONTHLY} (got {class_a_lim})"
        )
    if class_b_lim is not None and not (1 <= class_b_lim <= R2_MAX_CLASS_B_OPS_MONTHLY):
        errors.append(
            f"SG-14.r2_ops_budget.class_b_limit_monthly: must be within 1..{R2_MAX_CLASS_B_OPS_MONTHLY} (got {class_b_lim})"
        )
    if class_a is not None and class_a_lim is not None:
        if class_a < 0 or class_a > class_a_lim:
            errors.append(
                f"SG-14.r2_ops_budget.class_a_ops_monthly: {class_a} exceeds monthly limit {class_a_lim}"
            )
    if class_b is not None and class_b_lim is not None:
        if class_b < 0 or class_b > class_b_lim:
            errors.append(
                f"SG-14.r2_ops_budget.class_b_ops_monthly: {class_b} exceeds monthly limit {class_b_lim}"
            )
    _require_bool_true(ops, "budget_state_persisted", "SG-14.r2_ops_budget", errors)

    # 4. Sibling .outboard HTTP 200 verification on R2
    r2_outboards = data.get("r2_outboard_checks")
    if not isinstance(r2_outboards, list) or len(r2_outboards) == 0:
        errors.append("SG-14.r2_outboard_checks: must be a non-empty list of R2 .outboard proofs")
        r2_outboards = []
    for idx, item in enumerate(r2_outboards):
        prefix = f"SG-14.r2_outboard_checks[{idx}]"
        entry = _require_dict(item, prefix, errors)
        fname = entry.get("filename")
        if not isinstance(fname, str) or not fname.strip() or "/" in fname or "\\" in fname:
            errors.append(f"{prefix}.filename: must be a safe basename")
        if not _is_hex64(entry.get("blake3_root")):
            errors.append(f"{prefix}.blake3_root: must be 64 lowercase hex chars")
        data_st = _require_int(entry, "data_http_status", prefix, errors)
        if data_st is not None and data_st not in (200, 206):
            errors.append(f"{prefix}.data_http_status: must be 200 or 206 (got {data_st})")
        ob_name = entry.get("outboard_filename")
        if not isinstance(ob_name, str) or not ob_name.endswith(".outboard"):
            errors.append(f"{prefix}.outboard_filename: must end with '.outboard' (got {ob_name!r})")
        ob_st = _require_int(entry, "outboard_http_status", prefix, errors)
        if ob_st is not None and ob_st != 200:
            errors.append(f"{prefix}.outboard_http_status: sibling .outboard must return HTTP 200 (got {ob_st})")
        ob_size = _require_int(entry, "outboard_size_bytes", prefix, errors)
        if ob_size is not None and ob_size <= 0:
            errors.append(f"{prefix}.outboard_size_bytes: must be > 0 (got {ob_size})")

    # 5. Archive.org <70 GB wave URLs + sibling .outboard HTTP 200 verification
    waves = data.get("archive_org_waves")
    if not isinstance(waves, list) or len(waves) == 0:
        errors.append("SG-14.archive_org_waves: must be a non-empty list of <70 GB Archive.org waves")
        waves = []
    total_archive_files = 0
    for w_idx, wave_raw in enumerate(waves):
        w_prefix = f"SG-14.archive_org_waves[{w_idx}]"
        wave = _require_dict(wave_raw, w_prefix, errors)
        wave_id = wave.get("wave_id")
        if not isinstance(wave_id, str) or not wave_id.strip():
            errors.append(f"{w_prefix}.wave_id: must be a non-empty string")
        item_url = wave.get("item_url")
        if not _is_https_non_ip_url(item_url) or "archive.org" not in (
            urllib.parse.urlsplit(str(item_url)).hostname or ""
        ):
            errors.append(f"{w_prefix}.item_url: must be an https archive.org URL")
        total_bytes = _require_int(wave, "total_bytes", w_prefix, errors)
        if total_bytes is not None and not (0 < total_bytes < ARCHIVE_WAVE_MAX_BYTES):
            errors.append(
                f"{w_prefix}.total_bytes: must be strictly < {ARCHIVE_WAVE_MAX_BYTES} (70 GB), got {total_bytes}"
            )
        _require_bool_true(wave, "paired_zim_and_idx", w_prefix, errors)

        files = wave.get("files")
        if not isinstance(files, list) or len(files) == 0:
            errors.append(f"{w_prefix}.files: must be a non-empty list")
            files = []
        sum_file_bytes = 0
        for f_idx, f_raw in enumerate(files):
            total_archive_files += 1
            f_prefix = f"{w_prefix}.files[{f_idx}]"
            f_entry = _require_dict(f_raw, f_prefix, errors)
            if not isinstance(f_entry.get("filename"), str) or not f_entry["filename"].strip():
                errors.append(f"{f_prefix}.filename: must be a non-empty string")
            if not _is_hex64(f_entry.get("blake3_root")):
                errors.append(f"{f_prefix}.blake3_root: must be 64 lowercase hex chars")
            d_url = f_entry.get("data_url")
            if not _is_https_non_ip_url(d_url) or "archive.org" not in (
                urllib.parse.urlsplit(str(d_url)).hostname or ""
            ):
                errors.append(f"{f_prefix}.data_url: must be an https archive.org URL")
            d_st = _require_int(f_entry, "data_http_status", f_prefix, errors)
            if d_st is not None and d_st not in (200, 206):
                errors.append(f"{f_prefix}.data_http_status: must be 200 or 206 (got {d_st})")
            o_url = f_entry.get("outboard_url")
            if (
                not _is_https_non_ip_url(o_url)
                or "archive.org" not in (urllib.parse.urlsplit(str(o_url)).hostname or "")
                or not urllib.parse.urlsplit(str(o_url)).path.endswith(".outboard")
            ):
                errors.append(
                    f"{f_prefix}.outboard_url: must be an https archive.org URL ending with '.outboard'"
                )
            o_st = _require_int(f_entry, "outboard_http_status", f_prefix, errors)
            if o_st is not None and o_st != 200:
                errors.append(
                    f"{f_prefix}.outboard_http_status: Archive.org sibling .outboard must return HTTP 200 (got {o_st})"
                )
            f_size = _require_int(f_entry, "size_bytes", f_prefix, errors)
            if f_size is not None:
                if f_size <= 0:
                    errors.append(f"{f_prefix}.size_bytes: must be > 0 (got {f_size})")
                else:
                    sum_file_bytes += f_size
        if total_bytes is not None and sum_file_bytes >= ARCHIVE_WAVE_MAX_BYTES:
            errors.append(
                f"{w_prefix}.files: aggregate size {sum_file_bytes} exceeds <70 GB cap"
            )

    # Guard against leaked R2 presigned credentials in public bootstrap artifacts if attached
    checked_public = data.get("public_bootstrap_sample")
    if isinstance(checked_public, str) and R2_LEAK_RE.search(checked_public):
        errors.append(
            "SG-14.public_bootstrap_sample: leaked R2 endpoint or presigned signature parameter"
        )

    return {
        "gate": "SG-14",
        "passed": len(errors) == 0,
        "errors": errors,
        "summary": {
            "bucket_name": bucket_name if isinstance(bucket_name, str) else None,
            "verified_seeders_count": verified_seeders,
            "saturation_threshold": sat_threshold,
            "class_a_ops_monthly": class_a,
            "class_b_ops_monthly": class_b,
            "r2_outboard_checked_count": len(r2_outboards),
            "archive_org_wave_count": len(waves),
            "archive_org_file_count": total_archive_files,
        },
    }


def validate_wan_t1_t10_evidence(payload: Any) -> dict[str, Any]:
    """Validate WAN-T1-T10 3-site public-WAN run + relay-cliff WebSeed takeover evidence."""
    errors: list[str] = []
    data = _require_dict(payload, "WAN-T1-T10", errors)

    # 1. 3-site identity & zero private IP leak check
    sites = _require_dict(data.get("sites"), "WAN-T1-T10.sites", errors)
    seen_endpoint_ids: set[str] = set()
    for role in ("seeder", "replica", "peer"):
        s_prefix = f"WAN-T1-T10.sites.{role}"
        site = _require_dict(sites.get(role), s_prefix, errors)
        ep_id = site.get("endpoint_id")
        priv_id = site.get("private_sync_endpoint_id")
        if not _is_hex64(ep_id):
            errors.append(f"{s_prefix}.endpoint_id: must be 64 lowercase hex chars")
        else:
            seen_endpoint_ids.add(ep_id)
        if not _is_hex64(priv_id):
            errors.append(f"{s_prefix}.private_sync_endpoint_id: must be 64 lowercase hex chars")
        elif ep_id == priv_id:
            errors.append(f"{s_prefix}: endpoint_id must differ from private_sync_endpoint_id")

        leaked = site.get("leaked_private_addrs")
        if isinstance(leaked, list):
            if len(leaked) != 0:
                errors.append(f"{s_prefix}.leaked_private_addrs: must be empty (got {len(leaked)})")
        elif isinstance(leaked, int) and not isinstance(leaked, bool):
            if leaked != 0:
                errors.append(f"{s_prefix}.leaked_private_addrs: must be 0 (got {leaked})")
        else:
            errors.append(f"{s_prefix}.leaked_private_addrs: must be 0 or []")

        if not _is_https_non_ip_url(site.get("relay_url")):
            errors.append(f"{s_prefix}.relay_url: must be a non-IP https relay URL")

    if len(seen_endpoint_ids) != 3:
        errors.append(
            f"WAN-T1-T10.sites: expected 3 unique endpoint_ids across seeder/replica/peer (got {len(seen_endpoint_ids)})"
        )

    # 2. T1-T10 test assertions
    tests = _require_dict(data.get("tests"), "WAN-T1-T10.tests", errors)
    passed_tests: list[str] = []
    for test_id in WAN_REQUIRED_TESTS:
        t_prefix = f"WAN-T1-T10.tests.{test_id}"
        entry = _require_dict(tests.get(test_id), t_prefix, errors)
        if entry.get("passed") is True:
            passed_tests.append(test_id)
        else:
            errors.append(f"{t_prefix}.passed: must be true (got {entry.get('passed')!r})")

    t1 = tests.get("T1") if isinstance(tests.get("T1"), dict) else {}
    if t1.get("leaked_private_addrs_total") not in (None, 0):
        errors.append(
            f"WAN-T1-T10.tests.T1.leaked_private_addrs_total: must be 0 (got {t1.get('leaked_private_addrs_total')!r})"
        )

    t7 = tests.get("T7") if isinstance(tests.get("T7"), dict) else {}
    resumed_job = t7.get("resumed_job") if isinstance(t7.get("resumed_job"), dict) else {}
    skipped_pieces = t7.get("skipped_verified_pieces", resumed_job.get("skipped_verified_pieces"))
    if skipped_pieces is not None and (
        isinstance(skipped_pieces, bool) or not isinstance(skipped_pieces, int) or skipped_pieces <= 0
    ):
        errors.append(
            f"WAN-T1-T10.tests.T7.skipped_verified_pieces: must be > 0 (got {skipped_pieces!r})"
        )

    for parity_id in ("T8", "T9b"):
        t_entry = tests.get(parity_id) if isinstance(tests.get(parity_id), dict) else {}
        if "blake3_mismatches" in t_entry and t_entry.get("blake3_mismatches") != 0:
            errors.append(
                f"WAN-T1-T10.tests.{parity_id}.blake3_mismatches: must be 0 (got {t_entry.get('blake3_mismatches')!r})"
            )

    t9a = tests.get("T9a") if isinstance(tests.get("T9a"), dict) else {}
    if "rejected_status" in t9a and t9a.get("rejected_status") != 507:
        errors.append(
            f"WAN-T1-T10.tests.T9a.rejected_status: must be 507 (got {t9a.get('rejected_status')!r})"
        )

    t9b = tests.get("T9b") if isinstance(tests.get("T9b"), dict) else {}
    if "origin_upload_ratio" in t9b:
        ratio = t9b.get("origin_upload_ratio")
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not (0.0 <= float(ratio) < 1.0):
            errors.append(
                f"WAN-T1-T10.tests.T9b.origin_upload_ratio: must be in [0.0, 1.0) (got {ratio!r})"
            )

    t10 = tests.get("T10") if isinstance(tests.get("T10"), dict) else {}
    t10_paths = t10.get("path_kinds")
    if t10_paths is None and isinstance(t10.get("job"), dict):
        t10_paths = t10["job"].get("path_kinds")
    if not isinstance(t10_paths, list) or "iroh_relay" not in t10_paths:
        errors.append("WAN-T1-T10.tests.T10: path_kinds must include 'iroh_relay'")

    # 3. Explicit Relay-Cliff WebSeed Takeover Proof
    rc = _require_dict(
        data.get("relay_cliff_webseed"), "WAN-T1-T10.relay_cliff_webseed", errors
    )
    _require_bool_true(rc, "forced_relay_only", "WAN-T1-T10.relay_cliff_webseed", errors)
    _require_bool_true(rc, "webseed_concurrent_enabled", "WAN-T1-T10.relay_cliff_webseed", errors)
    _require_bool_true(rc, "webseed_http_206_verified", "WAN-T1-T10.relay_cliff_webseed", errors)
    _require_bool_true(rc, "blake3_verified", "WAN-T1-T10.relay_cliff_webseed", errors)
    if rc.get("stalled_at_relay_cap") is not False:
        errors.append(
            f"WAN-T1-T10.relay_cliff_webseed.stalled_at_relay_cap: must be false (got {rc.get('stalled_at_relay_cap')!r})"
        )

    relay_cap = _require_number(
        rc, "relay_cap_kib_s", "WAN-T1-T10.relay_cliff_webseed", errors
    )
    if relay_cap is not None and not (0.0 < relay_cap <= RELAY_CLIFF_MAX_CAP_KIB_S):
        errors.append(
            f"WAN-T1-T10.relay_cliff_webseed.relay_cap_kib_s: must be in (0, {RELAY_CLIFF_MAX_CAP_KIB_S}] KiB/s (got {relay_cap})"
        )

    rc_paths = rc.get("path_kinds")
    if not isinstance(rc_paths, list):
        errors.append("WAN-T1-T10.relay_cliff_webseed.path_kinds: must be a list")
    else:
        if "iroh_relay" not in rc_paths:
            errors.append("WAN-T1-T10.relay_cliff_webseed.path_kinds: must include 'iroh_relay'")
        if "http_range_webseed" not in rc_paths:
            errors.append(
                "WAN-T1-T10.relay_cliff_webseed.path_kinds: must include 'http_range_webseed'"
            )

    relay_bytes = _require_int(rc, "relay_bytes", "WAN-T1-T10.relay_cliff_webseed", errors)
    webseed_bytes = _require_int(rc, "webseed_bytes", "WAN-T1-T10.relay_cliff_webseed", errors)
    total_bytes: int | None = None
    webseed_share: float | None = None
    if relay_bytes is not None and relay_bytes < 0:
        errors.append(f"WAN-T1-T10.relay_cliff_webseed.relay_bytes: must be >= 0 (got {relay_bytes})")
    if webseed_bytes is not None and webseed_bytes <= 0:
        errors.append(
            f"WAN-T1-T10.relay_cliff_webseed.webseed_bytes: must be > 0 (got {webseed_bytes})"
        )
    if relay_bytes is not None and webseed_bytes is not None and relay_bytes >= 0 and webseed_bytes > 0:
        total_bytes = relay_bytes + webseed_bytes
        if total_bytes < RELAY_CLIFF_MIN_BULK_BYTES:
            errors.append(
                f"WAN-T1-T10.relay_cliff_webseed: total transferred bytes ({total_bytes}) must be >= {RELAY_CLIFF_MIN_BULK_BYTES} (1 GB bulk proof)"
            )
        webseed_share = webseed_bytes / total_bytes
        if webseed_share < RELAY_CLIFF_MIN_WEBSEED_SHARE:
            errors.append(
                f"WAN-T1-T10.relay_cliff_webseed: WebSeed byte share {webseed_share:.3f} below required {RELAY_CLIFF_MIN_WEBSEED_SHARE:.2f}"
            )

    relay_kib = _require_number(
        rc, "relay_throughput_kib_s", "WAN-T1-T10.relay_cliff_webseed", errors
    )
    webseed_kib = _require_number(
        rc, "webseed_throughput_kib_s", "WAN-T1-T10.relay_cliff_webseed", errors
    )
    agg_kib = _require_number(
        rc, "aggregate_throughput_kib_s", "WAN-T1-T10.relay_cliff_webseed", errors
    )
    if relay_kib is not None and relay_kib < 0:
        errors.append(
            f"WAN-T1-T10.relay_cliff_webseed.relay_throughput_kib_s: must be >= 0 (got {relay_kib})"
        )
    if relay_cap is not None and relay_cap > 0:
        min_bulk_kib = relay_cap * RELAY_CLIFF_MIN_SPEEDUP_FACTOR
        if relay_kib is not None and relay_kib > relay_cap * 1.25:
            errors.append(
                f"WAN-T1-T10.relay_cliff_webseed.relay_throughput_kib_s: {relay_kib} exceeds constrained relay cap envelope ({relay_cap * 1.25:.1f} KiB/s)"
            )
        if webseed_kib is not None and webseed_kib <= min_bulk_kib:
            errors.append(
                f"WAN-T1-T10.relay_cliff_webseed.webseed_throughput_kib_s: {webseed_kib} KiB/s must exceed {min_bulk_kib:.1f} KiB/s to prove bulk takeover"
            )
        if agg_kib is not None and agg_kib <= min_bulk_kib:
            errors.append(
                f"WAN-T1-T10.relay_cliff_webseed.aggregate_throughput_kib_s: {agg_kib} KiB/s stalled near relay cap (must exceed {min_bulk_kib:.1f} KiB/s)"
            )

    return {
        "gate": "WAN-T1-T10",
        "passed": len(errors) == 0,
        "errors": errors,
        "summary": {
            "tests_passed_count": len(passed_tests),
            "tests_required_count": len(WAN_REQUIRED_TESTS),
            "relay_cap_kib_s": relay_cap,
            "aggregate_throughput_kib_s": agg_kib,
            "webseed_throughput_kib_s": webseed_kib,
            "webseed_share": round(webseed_share, 4) if webseed_share is not None else None,
            "relay_cliff_total_bytes": total_bytes,
        },
    }


def validate_fmd_v14_evidence(payload: Any) -> dict[str, Any]:
    """Validate FMD-V14 physical-device Airplane Mode drill evidence."""
    errors: list[str] = []
    data = _require_dict(payload, "FMD-V14", errors)

    _require_bool_true(data, "airplane_mode_verified", "FMD-V14", errors)

    # 1. Physical iOS & Android devices
    devices = data.get("devices")
    if not isinstance(devices, list) or len(devices) < 2:
        errors.append("FMD-V14.devices: must list at least 2 physical devices (iOS + Android)")
        devices = []
    platforms_seen: set[str] = set()
    for idx, dev_raw in enumerate(devices):
        d_prefix = f"FMD-V14.devices[{idx}]"
        dev = _require_dict(dev_raw, d_prefix, errors)
        plat = dev.get("platform")
        if plat not in ("ios", "android", "server", "browser"):
            errors.append(f"{d_prefix}.platform: invalid platform {plat!r}")
        else:
            platforms_seen.add(plat)
        if not isinstance(dev.get("model"), str) or not dev["model"].strip():
            errors.append(f"{d_prefix}.model: must be a non-empty device model string")
        if not isinstance(dev.get("os_version"), str) or not dev["os_version"].strip():
            errors.append(f"{d_prefix}.os_version: must be a non-empty OS version string")
        if plat in ("ios", "android"):
            _require_bool_true(dev, "airplane_mode", d_prefix, errors)
            _require_bool_true(dev, "cellular_disabled", d_prefix, errors)
            _require_bool_true(dev, "internet_disabled", d_prefix, errors)

    if "ios" not in platforms_seen:
        errors.append("FMD-V14.devices: must include at least one physical iOS device")
    if "android" not in platforms_seen:
        errors.append("FMD-V14.devices: must include at least one physical Android device")

    # 2. QR scan join
    qr = _require_dict(data.get("qr_scan_join"), "FMD-V14.qr_scan_join", errors)
    if qr.get("qr_uri_prefix") != FMD_QR_PREFIX:
        errors.append(
            f"FMD-V14.qr_scan_join.qr_uri_prefix: must be {FMD_QR_PREFIX!r} (got {qr.get('qr_uri_prefix')!r})"
        )
    qr_bytes = _require_int(qr, "qr_uri_bytes", "FMD-V14.qr_scan_join", errors)
    if qr_bytes is not None and not (1 <= qr_bytes <= FMD_MAX_QR_URI_BYTES):
        errors.append(
            f"FMD-V14.qr_scan_join.qr_uri_bytes: must be within 1..{FMD_MAX_QR_URI_BYTES} (got {qr_bytes})"
        )
    _require_bool_true(qr, "one_scan_join_passed", "FMD-V14.qr_scan_join", errors)
    _require_bool_true(qr, "ios_nehotspot_join_passed", "FMD-V14.qr_scan_join", errors)
    _require_bool_true(qr, "android_wifi_specifier_join_passed", "FMD-V14.qr_scan_join", errors)

    # 3. Captive HTTP 206 /drop transfer speed & BLAKE3 match
    drop = _require_dict(data.get("captive_drop_http_206"), "FMD-V14.captive_drop_http_206", errors)
    drop_path = drop.get("drop_path")
    if not isinstance(drop_path, str) or not drop_path.startswith("/drop"):
        errors.append(
            f"FMD-V14.captive_drop_http_206.drop_path: must start with '/drop' (got {drop_path!r})"
        )
    http_st = _require_int(drop, "http_status", "FMD-V14.captive_drop_http_206", errors)
    if http_st is not None and http_st != 206:
        errors.append(
            f"FMD-V14.captive_drop_http_206.http_status: must be 206 Partial Content (got {http_st})"
        )
    pack_name = drop.get("pack_filename")
    if not isinstance(pack_name, str) or not pack_name.strip():
        errors.append("FMD-V14.captive_drop_http_206.pack_filename: must be a non-empty filename")
    else:
        low_pack = pack_name.lower()
        if low_pack.endswith(".zip"):
            errors.append(
                "FMD-V14.captive_drop_http_206.pack_filename: native format boundary forbids .zip on wire"
            )
        if not (low_pack.endswith(".zim") or low_pack.endswith(".zim.idx")):
            errors.append(
                f"FMD-V14.captive_drop_http_206.pack_filename: expected .zim or .zim.idx (got {pack_name!r})"
            )
        if low_pack.startswith("personal_tracks") or "/" in pack_name or "\\" in pack_name:
            errors.append(
                f"FMD-V14.captive_drop_http_206.pack_filename: forbidden pack filename {pack_name!r}"
            )
    size_bytes = _require_int(drop, "size_bytes", "FMD-V14.captive_drop_http_206", errors)
    if size_bytes is not None and size_bytes <= 0:
        errors.append(f"FMD-V14.captive_drop_http_206.size_bytes: must be > 0 (got {size_bytes})")
    duration_s = _require_number(drop, "duration_s", "FMD-V14.captive_drop_http_206", errors)
    if duration_s is not None and duration_s <= 0:
        errors.append(f"FMD-V14.captive_drop_http_206.duration_s: must be > 0 (got {duration_s})")
    speed_mib_s = _require_number(
        drop, "transfer_speed_mib_s", "FMD-V14.captive_drop_http_206", errors
    )
    if speed_mib_s is not None and speed_mib_s <= 0:
        errors.append(
            f"FMD-V14.captive_drop_http_206.transfer_speed_mib_s: must be > 0 (got {speed_mib_s})"
        )
    exp_b3 = drop.get("expected_blake3_root")
    obs_b3 = drop.get("observed_blake3_root")
    if not _is_hex64(exp_b3):
        errors.append("FMD-V14.captive_drop_http_206.expected_blake3_root: must be 64 lowercase hex chars")
    if not _is_hex64(obs_b3):
        errors.append("FMD-V14.captive_drop_http_206.observed_blake3_root: must be 64 lowercase hex chars")
    if _is_hex64(exp_b3) and _is_hex64(obs_b3) and exp_b3 != obs_b3:
        errors.append(
            "FMD-V14.captive_drop_http_206: observed_blake3_root does not match expected_blake3_root"
        )
    _require_bool_true(drop, "blake3_match", "FMD-V14.captive_drop_http_206", errors)

    # 4. personal_tracks* 403/blocked isolation proof
    pt = _require_dict(
        data.get("personal_tracks_isolation"), "FMD-V14.personal_tracks_isolation", errors
    )
    manifest_pt = _require_int(
        pt, "manifest_personal_tracks_count", "FMD-V14.personal_tracks_isolation", errors
    )
    if manifest_pt is not None and manifest_pt != 0:
        errors.append(
            f"FMD-V14.personal_tracks_isolation.manifest_personal_tracks_count: must be 0 (got {manifest_pt})"
        )
    drop_pt = _require_int(
        pt, "drop_listing_personal_tracks_count", "FMD-V14.personal_tracks_isolation", errors
    )
    if drop_pt is not None and drop_pt != 0:
        errors.append(
            f"FMD-V14.personal_tracks_isolation.drop_listing_personal_tracks_count: must be 0 (got {drop_pt})"
        )
    probe_path = pt.get("direct_drop_request_path")
    if not isinstance(probe_path, str) or "personal_tracks" not in probe_path.lower():
        errors.append(
            "FMD-V14.personal_tracks_isolation.direct_drop_request_path: must record a negative probe targeting personal_tracks*"
        )
    direct_status = _require_int(
        pt, "direct_drop_http_status", "FMD-V14.personal_tracks_isolation", errors
    )
    if direct_status is not None and direct_status != 403:
        errors.append(
            f"FMD-V14.personal_tracks_isolation.direct_drop_http_status: must be 403 Forbidden (got {direct_status})"
        )
    _require_bool_true(pt, "blocked", "FMD-V14.personal_tracks_isolation", errors)
    _require_bool_true(pt, "quic_manifest_only_acl_rejected", "FMD-V14.personal_tracks_isolation", errors)

    # 5. Cross-OS Android LocalOnlyHotspot -> iOS handoff
    handoff = _require_dict(
        data.get("cross_os_android_hotspot_handoff"),
        "FMD-V14.cross_os_android_hotspot_handoff",
        errors,
    )
    if handoff.get("sender_platform") != "android":
        errors.append(
            f"FMD-V14.cross_os_android_hotspot_handoff.sender_platform: must be 'android' (got {handoff.get('sender_platform')!r})"
        )
    if handoff.get("receiver_platform") != "ios":
        errors.append(
            f"FMD-V14.cross_os_android_hotspot_handoff.receiver_platform: must be 'ios' (got {handoff.get('receiver_platform')!r})"
        )
    if handoff.get("transport") != "android_local_only_hotspot":
        errors.append(
            f"FMD-V14.cross_os_android_hotspot_handoff.transport: must be 'android_local_only_hotspot' (got {handoff.get('transport')!r})"
        )
    _require_bool_true(handoff, "handoff_passed", "FMD-V14.cross_os_android_hotspot_handoff", errors)
    _require_bool_true(handoff, "blake3_match", "FMD-V14.cross_os_android_hotspot_handoff", errors)
    _require_bool_true(
        handoff,
        "layer_checklist_opt_out_verified",
        "FMD-V14.cross_os_android_hotspot_handoff",
        errors,
    )
    _require_bool_true(handoff, "no_zip_on_wire", "FMD-V14.cross_os_android_hotspot_handoff", errors)

    # Optional guardrails verification if included
    if "guardrails" in data:
        gr = _require_dict(data.get("guardrails"), "FMD-V14.guardrails", errors)
        if "idle_auto_stop_s" in gr:
            idle_s = _require_int(gr, "idle_auto_stop_s", "FMD-V14.guardrails", errors)
            if idle_s is not None and idle_s < 600:
                errors.append(f"FMD-V14.guardrails.idle_auto_stop_s: must be >= 600 (got {idle_s})")
        if "idle_auto_stop_verified" in gr:
            _require_bool_true(gr, "idle_auto_stop_verified", "FMD-V14.guardrails", errors)
        if "resumed_after_disconnect" in gr:
            _require_bool_true(gr, "resumed_after_disconnect", "FMD-V14.guardrails", errors)

    return {
        "gate": "FMD-V14",
        "passed": len(errors) == 0,
        "errors": errors,
        "summary": {
            "device_count": len(devices),
            "platforms": sorted(platforms_seen),
            "pack_filename": pack_name if isinstance(pack_name, str) else None,
            "transfer_speed_mib_s": speed_mib_s,
            "personal_tracks_http_status": direct_status,
            "cross_os_handoff_passed": handoff.get("handoff_passed") is True,
        },
    }


GATE_VALIDATORS: dict[str, Callable[[Any], dict[str, Any]]] = {
    "SG-14": validate_sg14_evidence,
    "WAN-T1-T10": validate_wan_t1_t10_evidence,
    "FMD-V14": validate_fmd_v14_evidence,
}


def validate_evidence_bundle(
    bundle: Any,
    *,
    required_gates: Iterable[str] = ALL_GATES,
    secret_values: Iterable[str] = (),
) -> dict[str, Any]:
    """Validate a Phase 3 structured JSON evidence bundle across selected gates."""
    top_errors: list[str] = []
    if not isinstance(bundle, dict):
        return {
            "schema": SCHEMA_REPORT,
            "validated_at_utc": _utc_now_iso(),
            "passed": False,
            "errors": ["root: evidence bundle must be a JSON object"],
            "gates": {},
        }

    if bundle.get("schema") != SCHEMA_EVIDENCE:
        top_errors.append(
            f"root.schema: expected {SCHEMA_EVIDENCE!r} (got {bundle.get('schema')!r})"
        )
    if not isinstance(bundle.get("recorded_at_utc"), str) or not bundle["recorded_at_utc"].strip():
        top_errors.append("root.recorded_at_utc: must be a non-empty RFC 3339 timestamp string")
    if not isinstance(bundle.get("commit_sha"), str) or not bundle["commit_sha"].strip():
        top_errors.append("root.commit_sha: must be a non-empty git commit SHA string")

    gates_obj = bundle.get("gates")
    if not isinstance(gates_obj, dict):
        top_errors.append("root.gates: must be a JSON object mapping gate IDs to evidence payloads")
        gates_obj = {}

    requested = tuple(required_gates)
    gate_results: dict[str, dict[str, Any]] = {}
    all_passed = len(top_errors) == 0

    for gate_id in requested:
        validator = GATE_VALIDATORS.get(gate_id)
        if validator is None:
            top_errors.append(f"unknown gate requested: {gate_id!r}")
            all_passed = False
            continue
        if gate_id not in gates_obj:
            gate_results[gate_id] = {
                "gate": gate_id,
                "passed": False,
                "errors": [f"{gate_id}: missing from evidence bundle"],
                "summary": {},
            }
            all_passed = False
            continue
        res = validator(gates_obj[gate_id])
        gate_results[gate_id] = res
        if not res["passed"]:
            all_passed = False

    report = {
        "schema": SCHEMA_REPORT,
        "validated_at_utc": _utc_now_iso(),
        "release_version": bundle.get("release_version"),
        "commit_sha": bundle.get("commit_sha"),
        "recorded_at_utc": bundle.get("recorded_at_utc"),
        "passed": all_passed,
        "errors": top_errors,
        "gates": gate_results,
    }
    return sanitize_for_output(report, secret_values)


# ---------------------------------------------------------------------------
# OKF Markdown Snippet Generator (--emit-okf-snippet)
# ---------------------------------------------------------------------------


def _format_gb(num_bytes: int | float | None) -> str:
    if num_bytes is None:
        return "n/a"
    return f"{num_bytes / 1_000_000_000:.2f} GB"


def emit_okf_snippet(
    bundle: dict[str, Any],
    report: dict[str, Any],
    *,
    secret_values: Iterable[str] = (),
) -> str:
    """Render copy-paste-ready Markdown blocks for okf/log.md and contract docs."""
    recorded = str(bundle.get("recorded_at_utc") or _utc_now_iso())
    date_prefix = recorded[:10] if len(recorded) >= 10 else _utc_now_iso()[:10]
    commit_sha = str(bundle.get("commit_sha") or "uncommitted")[:12]
    release_ver = str(bundle.get("release_version") or "0.1.0")
    overall = "PASS" if report.get("passed") else "FAIL"
    gates_data = bundle.get("gates") if isinstance(bundle.get("gates"), dict) else {}
    gate_reports = report.get("gates") if isinstance(report.get("gates"), dict) else {}

    lines: list[str] = [
        f"<!-- Generated by scripts/verify_mesh_ops_gates.py ({SCHEMA_REPORT}, status={overall}) -->",
        "",
        "### 1. Paste into `okf/log.md`",
        "",
        f"## {date_prefix} — Record Phase 3 Operational Validation Gates (`SG-14`, `WAN-T1-T10`, `FMD-V14`) (`{commit_sha}`)",
        "",
        f"* Recorded Phase 3 live operational validation evidence (`v{release_ver}`, status: **`{overall}`**) via `scripts/verify_mesh_ops_gates.py`:",
    ]

    if "SG-14" in gate_reports:
        sg = gate_reports["SG-14"]
        s = sg.get("summary") or {}
        st = "PASS" if sg.get("passed") else "FAIL"
        lines.append(
            f"  * **`SG-14` (`{st}` — [R2 Seed-Gate Contract](roadmap/r2-seed-gate-contract.md)):** "
            f"Private bucket `{s.get('bucket_name', R2_DEFAULT_BUCKET)}` verified, "
            f"Proof-of-Seeding auto-shutoff triggered at `{s.get('verified_seeders_count')}/{s.get('saturation_threshold')}` seeders, "
            f"monthly R2 ops `{s.get('class_a_ops_monthly')}` Class A / `{s.get('class_b_ops_monthly')}` Class B, "
            f"`{s.get('r2_outboard_checked_count')}` R2 + `{s.get('archive_org_file_count')}` Archive.org (`{s.get('archive_org_wave_count')}` `<70 GB` waves) sibling `.outboard` HTTP `200` checks passed."
        )

    if "WAN-T1-T10" in gate_reports:
        wan = gate_reports["WAN-T1-T10"]
        s = wan.get("summary") or {}
        st = "PASS" if wan.get("passed") else "FAIL"
        share_pct = (
            f"{s['webseed_share'] * 100:.1f}%"
            if isinstance(s.get("webseed_share"), (int, float))
            else "n/a"
        )
        lines.append(
            f"  * **`WAN-T1-T10` (`{st}` — [3-Site Public-WAN Iroh Mesh](deployments/three-site-public-wan-mesh.md)):** "
            f"`{s.get('tests_passed_count')}/{s.get('tests_required_count')}` public-WAN tests passed with `0` leaked private IPs; "
            f"relay-cliff proof under `{s.get('relay_cap_kib_s')} KiB/s` forced relay achieved `{s.get('aggregate_throughput_kib_s')} KiB/s` aggregate "
            f"(`{s.get('webseed_throughput_kib_s')} KiB/s` concurrent HTTP `206` WebSeed carrying `{share_pct}` of `{_format_gb(s.get('relay_cliff_total_bytes'))}`)."
        )

    if "FMD-V14" in gate_reports:
        fmd = gate_reports["FMD-V14"]
        s = fmd.get("summary") or {}
        st = "PASS" if fmd.get("passed") else "FAIL"
        plats = ", ".join(s.get("platforms") or [])
        lines.append(
            f"  * **`FMD-V14` (`{st}` — [Field Mission Drop Contract](roadmap/field-mission-drop-contract.md)):** "
            f"Airplane Mode drill verified across `{s.get('device_count')}` physical devices (`{plats}`); "
            f"captive HTTP `206` `/drop` delivered `{s.get('pack_filename')}` at `{s.get('transfer_speed_mib_s')} MiB/s` with BLAKE3 match, "
            f"`personal_tracks*` blocked (`HTTP {s.get('personal_tracks_http_status')}`), and cross-OS Android `LocalOnlyHotspot` -> iOS handoff verified."
        )

    # Contract-doc specific snippets
    if "SG-14" in gates_data and "SG-14" in gate_reports:
        sg_raw = gates_data["SG-14"]
        sg_rep = gate_reports["SG-14"]
        s = sg_rep.get("summary") or {}
        pos = sg_raw.get("proof_of_seeding") or {}
        shutoff = pos.get("auto_shutoff") or {}
        ops = sg_raw.get("r2_ops_budget") or {}
        lines.extend(
            [
                "",
                "### 2. Paste into `okf/roadmap/r2-seed-gate-contract.md`",
                "",
                f"#### Live Operational Cutover Evidence (`SG-14`, `{date_prefix}`, `{commit_sha}`)",
                "",
                "| Check | Observed Result | Status |",
                "| :--- | :--- | :---: |",
                f"| Private R2 Bucket (`{s.get('bucket_name', R2_DEFAULT_BUCKET)}`) | `r2.dev` disabled, unauth HTTP `{(sg_raw.get('r2_private_bucket') or {}).get('unauthenticated_get_status')}`, SigV4 TTL `{(sg_raw.get('r2_private_bucket') or {}).get('presign_expires_s')} s` | `{'PASS' if sg_rep.get('passed') else 'FAIL'}` |",
                f"| Proof-of-Seeding & Auto-Shutoff | `{pos.get('audit_alpn')}`, `{pos.get('chunks_verified')}` chunks in `{pos.get('audit_latency_s')} s`; `403 {shutoff.get('shutoff_reason')}` at `{shutoff.get('verified_seeders_count')}/{shutoff.get('saturation_threshold')}` seeders | `{'PASS' if sg_rep.get('passed') else 'FAIL'}` |",
                f"| Monthly R2 Class A/B Ops Budget | Class A `{ops.get('class_a_ops_monthly')}/{ops.get('class_a_limit_monthly')}`, Class B `{ops.get('class_b_ops_monthly')}/{ops.get('class_b_limit_monthly')}` | `{'PASS' if sg_rep.get('passed') else 'FAIL'}` |",
                f"| Sibling `.outboard` HTTP `200` (R2 + Archive.org `<70 GB` Waves) | `{s.get('r2_outboard_checked_count')}` R2 packs + `{s.get('archive_org_wave_count')}` Archive.org waves (`{s.get('archive_org_file_count')}` files) all HTTP `200` | `{'PASS' if sg_rep.get('passed') else 'FAIL'}` |",
            ]
        )

    if "WAN-T1-T10" in gates_data and "WAN-T1-T10" in gate_reports:
        wan_raw = gates_data["WAN-T1-T10"]
        wan_rep = gate_reports["WAN-T1-T10"]
        s = wan_rep.get("summary") or {}
        rc = wan_raw.get("relay_cliff_webseed") or {}
        lines.extend(
            [
                "",
                "### 3. Paste into `okf/deployments/three-site-public-wan-mesh.md`",
                "",
                f"#### Live 3-Site Public-WAN & Relay-Cliff Evidence (`WAN-T1-T10`, `{date_prefix}`, `{commit_sha}`)",
                "",
                "| Metric | Observed Value | Status |",
                "| :--- | :--- | :---: |",
                f"| 3-Site Matrix (`T1`–`T10`) | `{s.get('tests_passed_count')}/{s.get('tests_required_count')}` passed, `0` private IP leaks | `{'PASS' if wan_rep.get('passed') else 'FAIL'}` |",
                f"| Relay-Cliff Forced Cap | `force_relay_only={rc.get('forced_relay_only')}`, relay cap `{rc.get('relay_cap_kib_s')} KiB/s` (measured `{rc.get('relay_throughput_kib_s')} KiB/s`) | `{'PASS' if wan_rep.get('passed') else 'FAIL'}` |",
                f"| Concurrent HTTP `206` WebSeed Takeover | `{rc.get('webseed_throughput_kib_s')} KiB/s` WebSeed / `{rc.get('aggregate_throughput_kib_s')} KiB/s` aggregate across `{_format_gb(s.get('relay_cliff_total_bytes'))}`, BLAKE3 verified | `{'PASS' if wan_rep.get('passed') else 'FAIL'}` |",
            ]
        )

    if "FMD-V14" in gates_data and "FMD-V14" in gate_reports:
        fmd_raw = gates_data["FMD-V14"]
        fmd_rep = gate_reports["FMD-V14"]
        drop = fmd_raw.get("captive_drop_http_206") or {}
        pt = fmd_raw.get("personal_tracks_isolation") or {}
        ho = fmd_raw.get("cross_os_android_hotspot_handoff") or {}
        dev_list = ", ".join(
            f"{d.get('model')} ({d.get('platform')} {d.get('os_version')})"
            for d in (fmd_raw.get("devices") or [])
            if isinstance(d, dict)
        )
        lines.extend(
            [
                "",
                "### 4. Paste into `okf/roadmap/field-mission-drop-contract.md`",
                "",
                f"#### Physical-Device Airplane Mode Drill Evidence (`FMD-V14`, `{date_prefix}`, `{commit_sha}`)",
                "",
                "| Check | Observed Result | Status |",
                "| :--- | :--- | :---: |",
                f"| Physical Devices (Airplane Mode) | {dev_list} | `{'PASS' if fmd_rep.get('passed') else 'FAIL'}` |",
                f"| Captive HTTP `206` `/drop` & BLAKE3 | `{drop.get('pack_filename')}` (`{_format_gb(drop.get('size_bytes'))}`), HTTP `{drop.get('http_status')}`, `{drop.get('transfer_speed_mib_s')} MiB/s`, BLAKE3 match=`{drop.get('blake3_match')}` | `{'PASS' if fmd_rep.get('passed') else 'FAIL'}` |",
                f"| `personal_tracks*` Isolation | `0` in manifest/listing, direct probe HTTP `{pt.get('direct_drop_http_status')}`, QUIC `manifest_only` ACL rejected=`{pt.get('quic_manifest_only_acl_rejected')}` | `{'PASS' if fmd_rep.get('passed') else 'FAIL'}` |",
                f"| Cross-OS Android Hotspot -> iOS | `{ho.get('transport')}` handoff=`{ho.get('handoff_passed')}`, layer opt-out=`{ho.get('layer_checklist_opt_out_verified')}`, no `.zip` on wire=`{ho.get('no_zip_on_wire')}` | `{'PASS' if fmd_rep.get('passed') else 'FAIL'}` |",
            ]
        )

    lines.append("")
    return redact_secrets_in_text("\n".join(lines), secret_values)


# ---------------------------------------------------------------------------
# Template & Record-Evidence Helpers
# ---------------------------------------------------------------------------


def build_evidence_template() -> dict[str, Any]:
    """Return a clean skeleton evidence JSON for operators running Phase 3 drills."""
    sample_root = "0" * 64
    return {
        "schema": SCHEMA_EVIDENCE,
        "recorded_at_utc": _utc_now_iso(),
        "release_version": "0.1.0",
        "commit_sha": "REPLACE_WITH_GIT_SHA",
        "operator_notes": "Populate with live Phase 3 gate measurements (zero secrets or private IPs).",
        "gates": {
            "SG-14": {
                "bucket_name": R2_DEFAULT_BUCKET,
                "public_hygiene_passed": True,
                "r2_private_bucket": {
                    "r2_dev_public_disabled": True,
                    "unauthenticated_get_status": 403,
                    "presigned_get_status": 200,
                    "presign_expires_s": 900,
                    "zero_r2_url_leak_in_bootstrap": True,
                },
                "proof_of_seeding": {
                    "audit_alpn": "/nosignalmesh/bao-range/1",
                    "chunks_verified": 3,
                    "audit_latency_s": 1.2,
                    "healthy_seeder_passed": True,
                    "unhealthy_seeder_rejected_status": 403,
                    "auto_shutoff": {
                        "saturation_threshold": 10,
                        "verified_seeders_count": 10,
                        "shutoff_triggered": True,
                        "shutoff_http_status": 403,
                        "shutoff_reason": "swarm_healthy",
                        "active_peers_zero_ip": True,
                    },
                },
                "r2_ops_budget": {
                    "class_a_ops_monthly": 1200,
                    "class_a_limit_monthly": R2_MAX_CLASS_A_OPS_MONTHLY,
                    "class_b_ops_monthly": 45000,
                    "class_b_limit_monthly": R2_MAX_CLASS_B_OPS_MONTHLY,
                    "budget_state_persisted": True,
                },
                "r2_outboard_checks": [
                    {
                        "filename": "terrazim_us-ut-zion.zim",
                        "blake3_root": sample_root,
                        "data_http_status": 206,
                        "outboard_filename": "terrazim_us-ut-zion.zim.outboard",
                        "outboard_http_status": 200,
                        "outboard_size_bytes": 90112,
                    }
                ],
                "archive_org_waves": [
                    {
                        "wave_id": "2026-12-wave-01",
                        "item_url": "https://archive.org/details/nosignalmaps-2026-12-wave-01",
                        "total_bytes": 62_000_000_000,
                        "paired_zim_and_idx": True,
                        "files": [
                            {
                                "filename": "terrazim_us-ut-zion.zim",
                                "blake3_root": sample_root,
                                "data_url": "https://archive.org/download/nosignalmaps-2026-12-wave-01/terrazim_us-ut-zion.zim",
                                "data_http_status": 206,
                                "outboard_url": "https://archive.org/download/nosignalmaps-2026-12-wave-01/terrazim_us-ut-zion.zim.outboard",
                                "outboard_http_status": 200,
                                "size_bytes": 23_068_672,
                            }
                        ],
                    }
                ],
            },
            "WAN-T1-T10": {
                "sites": {
                    "seeder": {
                        "endpoint_id": "1" * 64,
                        "private_sync_endpoint_id": "a" * 64,
                        "leaked_private_addrs": 0,
                        "relay_url": "https://relay.example.org",
                    },
                    "replica": {
                        "endpoint_id": "2" * 64,
                        "private_sync_endpoint_id": "b" * 64,
                        "leaked_private_addrs": 0,
                        "relay_url": "https://relay.example.org",
                    },
                    "peer": {
                        "endpoint_id": "3" * 64,
                        "private_sync_endpoint_id": "c" * 64,
                        "leaked_private_addrs": 0,
                        "relay_url": "https://relay.example.org",
                    },
                },
                "tests": {
                    "T1": {"passed": True, "leaked_private_addrs_total": 0},
                    "T2": {"passed": True},
                    "T3": {"passed": True},
                    "T4": {"passed": True},
                    "T5": {"passed": True},
                    "T6": {"passed": True},
                    "T7": {"passed": True, "skipped_verified_pieces": 40},
                    "T8": {"passed": True, "blake3_mismatches": 0},
                    "T9a": {"passed": True, "rejected_status": 507},
                    "T9b": {"passed": True, "blake3_mismatches": 0, "origin_upload_ratio": 0.48},
                    "T10": {"passed": True, "path_kinds": ["iroh_relay"]},
                },
                "relay_cliff_webseed": {
                    "forced_relay_only": True,
                    "relay_cap_kib_s": 64.0,
                    "webseed_concurrent_enabled": True,
                    "webseed_http_206_verified": True,
                    "path_kinds": ["iroh_relay", "http_range_webseed"],
                    "relay_bytes": 8_388_608,
                    "webseed_bytes": 1_491_611_392,
                    "relay_throughput_kib_s": 61.5,
                    "webseed_throughput_kib_s": 14800.0,
                    "aggregate_throughput_kib_s": 14861.5,
                    "stalled_at_relay_cap": False,
                    "blake3_verified": True,
                },
            },
            "FMD-V14": {
                "airplane_mode_verified": True,
                "devices": [
                    {
                        "role": "sender",
                        "platform": "android",
                        "model": "Pixel 9",
                        "os_version": "Android 15",
                        "airplane_mode": True,
                        "cellular_disabled": True,
                        "internet_disabled": True,
                    },
                    {
                        "role": "receiver",
                        "platform": "ios",
                        "model": "iPhone 16 Pro",
                        "os_version": "iOS 18.2",
                        "airplane_mode": True,
                        "cellular_disabled": True,
                        "internet_disabled": True,
                    },
                ],
                "qr_scan_join": {
                    "qr_uri_prefix": FMD_QR_PREFIX,
                    "qr_uri_bytes": 248,
                    "one_scan_join_passed": True,
                    "ios_nehotspot_join_passed": True,
                    "android_wifi_specifier_join_passed": True,
                },
                "captive_drop_http_206": {
                    "drop_path": "/drop/file/" + sample_root + "/terrazim_us-ut-zion.zim",
                    "http_status": 206,
                    "pack_filename": "terrazim_us-ut-zion.zim",
                    "size_bytes": 23_068_672,
                    "duration_s": 1.4,
                    "transfer_speed_mib_s": 15.7,
                    "expected_blake3_root": sample_root,
                    "observed_blake3_root": sample_root,
                    "blake3_match": True,
                },
                "personal_tracks_isolation": {
                    "manifest_personal_tracks_count": 0,
                    "drop_listing_personal_tracks_count": 0,
                    "direct_drop_request_path": "/drop/file/" + sample_root + "/personal_tracks.zim",
                    "direct_drop_http_status": 403,
                    "blocked": True,
                    "quic_manifest_only_acl_rejected": True,
                },
                "cross_os_android_hotspot_handoff": {
                    "sender_platform": "android",
                    "receiver_platform": "ios",
                    "transport": "android_local_only_hotspot",
                    "handoff_passed": True,
                    "blake3_match": True,
                    "layer_checklist_opt_out_verified": True,
                    "no_zip_on_wire": True,
                },
                "guardrails": {
                    "idle_auto_stop_s": 600,
                    "idle_auto_stop_verified": True,
                    "resumed_after_disconnect": True,
                },
            },
        },
    }


def merge_live_3site_metrics(
    bundle: dict[str, Any], live_metrics: dict[str, Any]
) -> dict[str, Any]:
    """Merge live_mesh_metrics.json from run_live_3site_mesh_validation.py into WAN-T1-T10."""
    merged = json.loads(json.dumps(bundle))
    gates = merged.setdefault("gates", {})
    wan = gates.setdefault("WAN-T1-T10", {})

    src_sites = live_metrics.get("sites") or {}
    if isinstance(src_sites, dict):
        dst_sites = wan.setdefault("sites", {})
        for role in ("seeder", "replica", "peer"):
            src = src_sites.get(role)
            if not isinstance(src, dict):
                continue
            dst_sites[role] = {
                "endpoint_id": src.get("endpoint_id"),
                "private_sync_endpoint_id": src.get("private_sync_endpoint_id"),
                "leaked_private_addrs": src.get("leaked_private_addrs", 0),
                "relay_url": src.get("relay_url"),
            }

    src_tests = live_metrics.get("tests") or {}
    if isinstance(src_tests, dict):
        dst_tests = wan.setdefault("tests", {})
        for test_id in WAN_REQUIRED_TESTS:
            if test_id in src_tests:
                dst_tests[test_id] = src_tests[test_id]

    return merged


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def _parse_gates_arg(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return ALL_GATES
    gates = tuple(g.strip() for g in raw.split(",") if g.strip())
    unknown = [g for g in gates if g not in GATE_VALIDATORS]
    if unknown:
        raise ValueError(f"Unknown gate IDs: {unknown}. Allowed: {list(ALL_GATES)}")
    return gates


def _print_preflight_human(report: dict[str, Any]) -> None:
    print(f"NoSignalMesh Phase 3 Preflight ({report['checked_at_utc']})")
    print(f"Overall status: {report['overall_status']}")
    r = report["readiness"]
    print(
        f"  Local repo assets ready : {r['local_repo_assets_ready']}\n"
        f"  Live R2 cutover ready   : {r['live_r2_cutover_ready']}\n"
        f"  Live 3-site WAN ready   : {r['live_3site_wan_ready']}\n"
        f"  DNS TXT bootstrap valid : {r['dns_txt_bootstrap_verified']}"
    )
    if report["blocking_gaps"]:
        print("Blocking gaps:")
        for gap in report["blocking_gaps"]:
            print(f"  - {gap}")
    if report["warnings"]:
        print("Warnings:")
        for warn in report["warnings"]:
            print(f"  - {warn}")


def _print_validation_human(report: dict[str, Any]) -> None:
    status = "PASS" if report["passed"] else "FAIL"
    print(f"Phase 3 Operational Gate Validation: {status}")
    for err in report.get("errors") or []:
        print(f"  [bundle] {err}")
    for gate_id, g_res in (report.get("gates") or {}).items():
        g_status = "PASS" if g_res.get("passed") else "FAIL"
        print(f"  [{gate_id}] {g_status}")
        for err in g_res.get("errors") or []:
            print(f"    - {err}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Phase 3 Operational Validation Gate harness (SG-14 R2 Seed-Gate + "
            "Archive.org cutover, WAN T1-T10 & relay-cliff WebSeed takeover, "
            "and FMD-V14 Airplane Mode physical-device drill)."
        )
    )
    parser.add_argument(
        "--mode",
        choices=("preflight", "record-evidence", "validate-evidence", "template"),
        default=None,
        help="Operation mode (defaults to validate-evidence if --validate-evidence is set, else preflight).",
    )
    parser.add_argument(
        "--validate-evidence",
        type=Path,
        default=None,
        help="Path to a structured Phase 3 evidence JSON bundle to validate.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Input evidence JSON path for --mode record-evidence.",
    )
    parser.add_argument(
        "--wan-metrics",
        type=Path,
        default=None,
        help="Optional live_mesh_metrics.json from run_live_3site_mesh_validation.py to merge into WAN-T1-T10.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Destination path for --mode record-evidence sanitized bundle output.",
    )
    parser.add_argument(
        "--gates",
        default=None,
        help="Comma-separated subset of gates to validate (SG-14,WAN-T1-T10,FMD-V14).",
    )
    parser.add_argument(
        "--emit-okf-snippet",
        action="store_true",
        help="Emit copy-paste-ready Markdown blocks formatted for okf/log.md and contract docs.",
    )
    parser.add_argument(
        "--okf-snippet-out",
        type=Path,
        default=None,
        help="Optional file path to write the generated OKF Markdown snippet.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON output to stdout.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root directory for preflight asset checks.",
    )
    parser.add_argument(
        "--dns-record",
        default=DEFAULT_BOOTSTRAP_DNS_RECORD,
        help=f"Bootstrap DNS TXT record to probe in preflight (default: {DEFAULT_BOOTSTRAP_DNS_RECORD}).",
    )
    parser.add_argument(
        "--doh-timeout",
        type=float,
        default=5.0,
        help="Timeout in seconds for read-only DoH TXT probe (default: 5.0).",
    )
    parser.add_argument(
        "--skip-network",
        action="store_true",
        help="Skip live DoH network probe during preflight.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="In preflight mode, exit 1 unless overall_status == 'ready'.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    mode = args.mode
    if mode is None:
        mode = "validate-evidence" if args.validate_evidence is not None else "preflight"

    secret_values = collect_secret_values_from_env()

    if mode == "template":
        tmpl = build_evidence_template()
        print(json.dumps(tmpl, indent=2))
        return 0

    if mode == "preflight":
        report = run_preflight(
            args.repo_root.resolve(),
            dns_record=args.dns_record,
            doh_timeout_s=args.doh_timeout,
            skip_network=args.skip_network,
        )
        if args.json:
            print(redact_secrets_in_text(json.dumps(report, indent=2), secret_values))
        else:
            _print_preflight_human(report)
        if args.strict and report["overall_status"] != "ready":
            return 1
        return 0

    try:
        required_gates = _parse_gates_arg(args.gates)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    evidence_path = args.validate_evidence or args.input
    if evidence_path is None:
        print(
            "error: --validate-evidence <json> or --input <json> is required for this mode",
            file=sys.stderr,
        )
        return 2
    if not evidence_path.is_file():
        print(f"error: evidence file not found: {evidence_path}", file=sys.stderr)
        return 1

    try:
        bundle = json.loads(evidence_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"error: invalid JSON in {evidence_path}: {exc}", file=sys.stderr)
        return 1

    if args.wan_metrics is not None:
        if not args.wan_metrics.is_file():
            print(f"error: --wan-metrics file not found: {args.wan_metrics}", file=sys.stderr)
            return 1
        live_metrics = json.loads(args.wan_metrics.read_text(encoding="utf-8"))
        bundle = merge_live_3site_metrics(bundle, live_metrics)

    sanitized_bundle = sanitize_for_output(bundle, secret_values)
    report = validate_evidence_bundle(
        sanitized_bundle,
        required_gates=required_gates,
        secret_values=secret_values,
    )

    if mode == "record-evidence" and args.out is not None:
        if report["passed"]:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            serialized = redact_secrets_in_text(
                json.dumps(sanitized_bundle, indent=2) + "\n", secret_values
            )
            tmp = args.out.with_suffix(args.out.suffix + ".tmp")
            tmp.write_text(serialized, encoding="utf-8")
            tmp.replace(args.out)

    snippet: str | None = None
    if args.emit_okf_snippet:
        snippet = emit_okf_snippet(sanitized_bundle, report, secret_values=secret_values)
        if args.okf_snippet_out is not None:
            args.okf_snippet_out.parent.mkdir(parents=True, exist_ok=True)
            args.okf_snippet_out.write_text(snippet, encoding="utf-8")

    if args.json:
        output_obj = dict(report)
        if snippet is not None and args.okf_snippet_out is None:
            output_obj["okf_snippet"] = snippet
        print(redact_secrets_in_text(json.dumps(output_obj, indent=2), secret_values))
    elif snippet is not None and args.okf_snippet_out is None:
        print(snippet)
    else:
        _print_validation_human(report)

    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
