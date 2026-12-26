"""Unit, mock, secret-hygiene, and CLI E2E tests for scripts/verify_mesh_ops_gates.py.

Covers Phase 3 Operational Validation Gates:
  - SG-14 (Private R2 Seed-Gate + Archive.org <70 GB waves + sibling .outboard HTTP 200)
  - WAN-T1-T10 (3-site public-WAN soak + 64 KiB/s relay-cliff HTTP 206 WebSeed takeover)
  - FMD-V14 (Physical-device Airplane Mode drill + personal_tracks* 403 isolation + Android->iOS)
  - Read-only preflight probe, DNS TXT DoH parser, secret hygiene, and --emit-okf-snippet.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "verify_mesh_ops_gates.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("verify_mesh_ops_gates", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = _load_module()


def _valid_bundle() -> dict[str, Any]:
    bundle = MOD.build_evidence_template()
    bundle["commit_sha"] = "abc1234def5678"
    return bundle


# ---------------------------------------------------------------------------
# SG-14 Gate Tests
# ---------------------------------------------------------------------------


def test_sg14_valid_evidence_passes() -> None:
    bundle = _valid_bundle()
    res = MOD.validate_sg14_evidence(bundle["gates"]["SG-14"])
    assert res["passed"] is True, res["errors"]
    assert res["summary"]["verified_seeders_count"] == 10
    assert res["summary"]["r2_outboard_checked_count"] == 1
    assert res["summary"]["archive_org_wave_count"] == 1


def test_sg14_missing_or_non200_outboard_fails() -> None:
    # Case A: R2 sibling .outboard returns 404
    sg_r2_404 = copy.deepcopy(_valid_bundle()["gates"]["SG-14"])
    sg_r2_404["r2_outboard_checks"][0]["outboard_http_status"] = 404
    res_r2 = MOD.validate_sg14_evidence(sg_r2_404)
    assert res_r2["passed"] is False
    assert any("outboard_http_status" in e for e in res_r2["errors"])

    # Case B: R2 r2_outboard_checks completely omitted
    sg_missing_r2 = copy.deepcopy(_valid_bundle()["gates"]["SG-14"])
    sg_missing_r2["r2_outboard_checks"] = []
    res_empty = MOD.validate_sg14_evidence(sg_missing_r2)
    assert res_empty["passed"] is False
    assert any("r2_outboard_checks" in e for e in res_empty["errors"])

    # Case C: Archive.org sibling .outboard returns 404 or missing .outboard suffix
    sg_arch_404 = copy.deepcopy(_valid_bundle()["gates"]["SG-14"])
    sg_arch_404["archive_org_waves"][0]["files"][0]["outboard_http_status"] = 404
    sg_arch_404["archive_org_waves"][0]["files"][0]["outboard_url"] = (
        "https://archive.org/download/nosignalmaps-2026-12-wave-01/terrazim_us-ut-zion.zim"
    )
    res_arch = MOD.validate_sg14_evidence(sg_arch_404)
    assert res_arch["passed"] is False
    assert any("outboard_url" in e for e in res_arch["errors"])
    assert any("outboard_http_status" in e for e in res_arch["errors"])


def test_sg14_auto_shutoff_under_10_seeders_fails() -> None:
    sg = copy.deepcopy(_valid_bundle()["gates"]["SG-14"])
    sg["proof_of_seeding"]["auto_shutoff"]["verified_seeders_count"] = 9
    res = MOD.validate_sg14_evidence(sg)
    assert res["passed"] is False
    assert any("verified_seeders_count" in e and ">= 10" in e for e in res["errors"])

    # Lowering threshold below 10 is also rejected
    sg_low_thresh = copy.deepcopy(_valid_bundle()["gates"]["SG-14"])
    sg_low_thresh["proof_of_seeding"]["auto_shutoff"]["saturation_threshold"] = 5
    sg_low_thresh["proof_of_seeding"]["auto_shutoff"]["verified_seeders_count"] = 5
    res2 = MOD.validate_sg14_evidence(sg_low_thresh)
    assert res2["passed"] is False
    assert any("saturation_threshold" in e for e in res2["errors"])


def test_sg14_ops_budget_and_archive_wave_70gb_and_presign_limits() -> None:
    sg = copy.deepcopy(_valid_bundle()["gates"]["SG-14"])
    sg["r2_private_bucket"]["r2_dev_public_disabled"] = False
    sg["r2_private_bucket"]["presign_expires_s"] = 1800
    sg["r2_ops_budget"]["class_a_ops_monthly"] = 900_000
    sg["r2_ops_budget"]["class_b_ops_monthly"] = 9_000_000
    sg["proof_of_seeding"]["audit_latency_s"] = 5.4
    sg["archive_org_waves"][0]["total_bytes"] = 70_000_000_000  # must be strictly < 70 GB
    sg["public_bootstrap_sample"] = "https://acct.r2.cloudflarestorage.com/pack?X-Amz-Signature=abc"

    res = MOD.validate_sg14_evidence(sg)
    assert res["passed"] is False
    joined = "\n".join(res["errors"])
    assert "r2_dev_public_disabled" in joined
    assert "presign_expires_s" in joined
    assert "class_a_ops_monthly" in joined
    assert "class_b_ops_monthly" in joined
    assert "audit_latency_s" in joined
    assert "70 GB" in joined
    assert "public_bootstrap_sample" in joined


# ---------------------------------------------------------------------------
# WAN-T1-T10 Gate Tests (including Relay-Cliff WebSeed Takeover)
# ---------------------------------------------------------------------------


def test_wan_t1_t10_valid_evidence_passes() -> None:
    bundle = _valid_bundle()
    res = MOD.validate_wan_t1_t10_evidence(bundle["gates"]["WAN-T1-T10"])
    assert res["passed"] is True, res["errors"]
    assert res["summary"]["tests_passed_count"] == 11
    assert res["summary"]["webseed_share"] > 0.95


def test_wan_missing_relay_cliff_webseed_proof_fails() -> None:
    # Case A: relay_cliff_webseed section missing entirely
    wan_missing = copy.deepcopy(_valid_bundle()["gates"]["WAN-T1-T10"])
    del wan_missing["relay_cliff_webseed"]
    res_missing = MOD.validate_wan_t1_t10_evidence(wan_missing)
    assert res_missing["passed"] is False
    assert any("relay_cliff_webseed" in e for e in res_missing["errors"])

    # Case B: Stalled at 64 KiB/s relay cap with no HTTP 206 WebSeed takeover
    wan_stalled = copy.deepcopy(_valid_bundle()["gates"]["WAN-T1-T10"])
    wan_stalled["relay_cliff_webseed"].update(
        {
            "webseed_concurrent_enabled": False,
            "webseed_http_206_verified": False,
            "path_kinds": ["iroh_relay"],
            "relay_bytes": 50_000_000,
            "webseed_bytes": 0,
            "relay_throughput_kib_s": 62.0,
            "webseed_throughput_kib_s": 0.0,
            "aggregate_throughput_kib_s": 62.0,
            "stalled_at_relay_cap": True,
        }
    )
    res_stalled = MOD.validate_wan_t1_t10_evidence(wan_stalled)
    assert res_stalled["passed"] is False
    joined = "\n".join(res_stalled["errors"])
    assert "webseed_http_206_verified" in joined
    assert "http_range_webseed" in joined
    assert "stalled_at_relay_cap" in joined
    assert "aggregate_throughput_kib_s" in joined


def test_wan_private_ip_leak_and_missing_test_fails() -> None:
    wan = copy.deepcopy(_valid_bundle()["gates"]["WAN-T1-T10"])
    wan["sites"]["replica"]["leaked_private_addrs"] = ["192.168.1.50"]
    wan["sites"]["peer"]["endpoint_id"] = wan["sites"]["seeder"]["endpoint_id"]
    wan["tests"]["T9a"]["rejected_status"] = 200
    wan["tests"]["T10"]["passed"] = False

    res = MOD.validate_wan_t1_t10_evidence(wan)
    assert res["passed"] is False
    joined = "\n".join(res["errors"])
    assert "leaked_private_addrs" in joined
    assert "3 unique endpoint_ids" in joined
    assert "rejected_status" in joined
    assert "T10.passed" in joined


def test_merge_live_3site_metrics_populates_wan_section() -> None:
    base = _valid_bundle()
    base["gates"]["WAN-T1-T10"]["tests"]["T8"] = {"passed": False}
    live_metrics = {
        "schema": "openmapzim.live_3site_validation.v1",
        "sites": base["gates"]["WAN-T1-T10"]["sites"],
        "tests": {
            "T8": {"passed": True, "blake3_mismatches": 0, "total_replica_blobs": 17},
        },
    }
    merged = MOD.merge_live_3site_metrics(base, live_metrics)
    res = MOD.validate_wan_t1_t10_evidence(merged["gates"]["WAN-T1-T10"])
    assert res["passed"] is True, res["errors"]


# ---------------------------------------------------------------------------
# FMD-V14 Gate Tests
# ---------------------------------------------------------------------------


def test_fmd_v14_valid_evidence_passes() -> None:
    bundle = _valid_bundle()
    res = MOD.validate_fmd_v14_evidence(bundle["gates"]["FMD-V14"])
    assert res["passed"] is True, res["errors"]
    assert res["summary"]["personal_tracks_http_status"] == 403
    assert res["summary"]["cross_os_handoff_passed"] is True


def test_fmd_v14_missing_personal_tracks_isolation_fails() -> None:
    # Case A: personal_tracks_isolation omitted
    fmd_missing = copy.deepcopy(_valid_bundle()["gates"]["FMD-V14"])
    del fmd_missing["personal_tracks_isolation"]
    res_missing = MOD.validate_fmd_v14_evidence(fmd_missing)
    assert res_missing["passed"] is False
    assert any("personal_tracks_isolation" in e for e in res_missing["errors"])

    # Case B: personal_tracks.zim leaked in listing or returned HTTP 200
    fmd_leaked = copy.deepcopy(_valid_bundle()["gates"]["FMD-V14"])
    fmd_leaked["personal_tracks_isolation"].update(
        {
            "manifest_personal_tracks_count": 1,
            "drop_listing_personal_tracks_count": 1,
            "direct_drop_http_status": 200,
            "blocked": False,
            "quic_manifest_only_acl_rejected": False,
        }
    )
    res_leaked = MOD.validate_fmd_v14_evidence(fmd_leaked)
    assert res_leaked["passed"] is False
    joined = "\n".join(res_leaked["errors"])
    assert "manifest_personal_tracks_count" in joined
    assert "drop_listing_personal_tracks_count" in joined
    assert "direct_drop_http_status" in joined
    assert "quic_manifest_only_acl_rejected" in joined


def test_fmd_v14_zip_on_wire_blake3_mismatch_and_missing_ios_fail() -> None:
    fmd = copy.deepcopy(_valid_bundle()["gates"]["FMD-V14"])
    fmd["devices"] = [d for d in fmd["devices"] if d["platform"] == "android"]
    fmd["captive_drop_http_206"]["http_status"] = 200
    fmd["captive_drop_http_206"]["pack_filename"] = "terrazim_us-ut-zion.zip"
    fmd["captive_drop_http_206"]["observed_blake3_root"] = "f" * 64
    fmd["cross_os_android_hotspot_handoff"]["handoff_passed"] = False

    res = MOD.validate_fmd_v14_evidence(fmd)
    assert res["passed"] is False
    joined = "\n".join(res["errors"])
    assert "physical iOS device" in joined
    assert "206 Partial Content" in joined
    assert "forbids .zip on wire" in joined
    assert "observed_blake3_root does not match" in joined
    assert "handoff_passed" in joined


# ---------------------------------------------------------------------------
# DNS TXT Parser & Preflight Secret Hygiene Tests
# ---------------------------------------------------------------------------


def test_dns_txt_parser_and_mocked_doh_probe() -> None:
    pk = "8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c"
    raw = f'"v=nsm1;url=https://bootstrap.nosignalmaps.com/v1/bootstrap.json;pk={pk}"'
    parsed = MOD.parse_dns_txt_pointer(raw)
    assert parsed == {
        "v": "nsm1",
        "url": "https://bootstrap.nosignalmaps.com/v1/bootstrap.json",
        "pk": pk,
    }

    with pytest.raises(ValueError, match="non-IP https"):
        MOD.parse_dns_txt_pointer(f"v=nsm1;url=https://198.51.100.10/boot.json;pk={pk}")

    with pytest.raises(ValueError, match="64 lowercase hex"):
        MOD.parse_dns_txt_pointer(
            "v=nsm1;url=https://bootstrap.nosignalmaps.com/v1/bootstrap.json;pk=nothex"
        )

    def fake_doh_ok(_url: str, _timeout: float) -> dict[str, Any]:
        return {"Status": 0, "Answer": [{"type": 16, "data": raw}]}

    probe_ok = MOD.probe_dns_txt_doh(fetcher=fake_doh_ok)
    assert probe_ok["status"] == "ok"
    assert probe_ok["valid_pointer"] is True
    assert probe_ok["pointer"]["pk"] == pk

    def fake_doh_fail(_url: str, _timeout: float) -> dict[str, Any]:
        raise OSError("network disabled")

    probe_offline = MOD.probe_dns_txt_doh(fetcher=fake_doh_fail)
    assert probe_offline["status"] == "unreachable"
    assert probe_offline["valid_pointer"] is False


def test_preflight_and_okf_snippet_secret_hygiene() -> None:
    sentinels = {
        "CLOUDFLARE_ACCOUNT_ID": "SENTINEL_CF_ACCT_9f8e7d6c5b4a",
        "CLOUDFLARE_R2_ACCESS_KEY_ID": "SENTINEL_R2_ACCESS_KEY_12345678",
        "CLOUDFLARE_R2_SECRET_ACCESS_KEY": "SENTINEL_R2_SECRET_VALUE_87654321",
        "OPENMAPZIM_SEED_TOKEN": "SENTINEL_SEED_TOKEN_ABCDEF123456",
        "IROH_RELAY_ACCESS_TOKEN": "SENTINEL_RELAY_TOKEN_ZYX987654",
        "CLOUDFLARE_API_TOKEN": "SENTINEL_CF_API_TOKEN_55556666",
    }
    synthetic_aws = "AK" + "IA" + "1234567890ABCDEF"
    env_with_secrets = dict(sentinels)
    env_with_secrets["TERRA_SEEDER_URL"] = (
        f"https://user:pass@seeder.example.org/mesh/?token={sentinels['OPENMAPZIM_SEED_TOKEN']}"
    )

    preflight = MOD.run_preflight(
        REPO_ROOT,
        env=env_with_secrets,
        skip_network=True,
    )
    serialized_preflight = json.dumps(preflight, indent=2)
    assert preflight["checks"]["r2_seed_gate_env"]["credentials_ready"] is True
    for secret_val in sentinels.values():
        assert secret_val not in serialized_preflight
    assert "user:pass" not in serialized_preflight

    # Verify Markdown OKF snippet also never leaks secrets or presigned signatures
    bundle = _valid_bundle()
    bundle["operator_notes"] = (
        f"note with {sentinels['CLOUDFLARE_R2_SECRET_ACCESS_KEY']} "
        f"X-Amz-Signature=deadbeefcafebabe12345678 Bearer supersecretbearertoken999 {synthetic_aws}"
    )
    secret_vals = tuple(sentinels.values())
    sanitized = MOD.sanitize_for_output(bundle, secret_vals)
    report = MOD.validate_evidence_bundle(sanitized, secret_values=secret_vals)
    snippet = MOD.emit_okf_snippet(sanitized, report, secret_values=secret_vals)

    combined_out = json.dumps(report) + "\n" + snippet
    for secret_val in sentinels.values():
        assert secret_val not in combined_out
    assert "deadbeefcafebabe12345678" not in combined_out
    assert "supersecretbearertoken999" not in combined_out
    assert synthetic_aws not in combined_out
    assert "### 1. Paste into `okf/log.md`" in snippet
    assert "### 2. Paste into `okf/roadmap/r2-seed-gate-contract.md`" in snippet
    assert "### 3. Paste into `okf/deployments/three-site-public-wan-mesh.md`" in snippet
    assert "### 4. Paste into `okf/roadmap/field-mission-drop-contract.md`" in snippet


# ---------------------------------------------------------------------------
# End-to-End CLI Invocation Tests
# ---------------------------------------------------------------------------


def test_cli_preflight_json_and_secret_hygiene() -> None:
    env = os.environ.copy()
    secret_sentinel = "CLI_SENTINEL_R2_SECRET_XYZ987654321"
    env["CLOUDFLARE_ACCOUNT_ID"] = "CLI_SENTINEL_ACCT_11223344"
    env["CLOUDFLARE_R2_ACCESS_KEY_ID"] = "CLI_SENTINEL_KEY_55667788"
    env["CLOUDFLARE_R2_SECRET_ACCESS_KEY"] = secret_sentinel

    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--mode",
            "preflight",
            "--skip-network",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert secret_sentinel not in proc.stdout
    assert secret_sentinel not in proc.stderr
    assert "CLI_SENTINEL_ACCT_11223344" not in proc.stdout
    assert "CLI_SENTINEL_KEY_55667788" not in proc.stdout

    parsed = json.loads(proc.stdout)
    assert parsed["schema"] == MOD.SCHEMA_PREFLIGHT
    assert parsed["readiness"]["local_repo_assets_ready"] is True
    assert parsed["readiness"]["live_r2_cutover_ready"] is True
    assert parsed["checks"]["live_3site_runner"]["syntax_ok"] is True
    assert parsed["checks"]["live_3site_runner"]["missing_phases"] == []


def test_cli_validate_evidence_pass_fail_and_record(tmp_path: Path) -> None:
    # 1. Passing bundle with --validate-evidence + --emit-okf-snippet
    valid_path = tmp_path / "valid_evidence.json"
    valid_path.write_text(json.dumps(_valid_bundle(), indent=2), encoding="utf-8")

    ok_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--validate-evidence",
            str(valid_path),
            "--emit-okf-snippet",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    ok_json = json.loads(ok_proc.stdout)
    assert ok_json["schema"] == MOD.SCHEMA_REPORT
    assert ok_json["passed"] is True
    assert set(ok_json["gates"].keys()) == {"SG-14", "WAN-T1-T10", "FMD-V14"}
    assert "okf/log.md" in ok_json["okf_snippet"]

    # 2. Failing bundle (multiple gate failures) exits 1
    bad_bundle = _valid_bundle()
    bad_bundle["gates"]["SG-14"]["proof_of_seeding"]["auto_shutoff"]["verified_seeders_count"] = 4
    bad_bundle["gates"]["WAN-T1-T10"]["relay_cliff_webseed"]["webseed_http_206_verified"] = False
    bad_bundle["gates"]["FMD-V14"]["personal_tracks_isolation"]["direct_drop_http_status"] = 200
    bad_path = tmp_path / "bad_evidence.json"
    bad_path.write_text(json.dumps(bad_bundle, indent=2), encoding="utf-8")

    fail_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--validate-evidence",
            str(bad_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail_proc.returncode == 1
    fail_json = json.loads(fail_proc.stdout)
    assert fail_json["passed"] is False
    assert fail_json["gates"]["SG-14"]["passed"] is False
    assert fail_json["gates"]["WAN-T1-T10"]["passed"] is False
    assert fail_json["gates"]["FMD-V14"]["passed"] is False

    # 3. --mode record-evidence writes sanitized JSON + OKF Markdown snippet file
    recorded_out = tmp_path / "recorded.json"
    snippet_out = tmp_path / "okf_snippet.md"
    rec_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--mode",
            "record-evidence",
            "--input",
            str(valid_path),
            "--out",
            str(recorded_out),
            "--emit-okf-snippet",
            "--okf-snippet-out",
            str(snippet_out),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert rec_proc.returncode == 0, rec_proc.stderr
    assert recorded_out.is_file()
    assert snippet_out.is_file()
    assert "SG-14" in snippet_out.read_text(encoding="utf-8")
