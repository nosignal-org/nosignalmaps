#!/usr/bin/env python3
"""Phased live 3-site OpenMapZIM / Iroh mesh validation runner (T1-T10).

Drives a Primary Seeder, Replica Node, and 3rd Edge Peer over public-WAN
Option A (default relays, zero VPN, zero port forwards), persists structured
telemetry to ``--metrics-out``, and leaves pause points between phases for
browser visual verification.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests


DEFAULT_METRICS_PATH = Path(
    os.environ.get("TERRA_METRICS_OUT", "live_mesh_metrics.json")
)


def load_metrics(path: Path) -> dict[str, Any]:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "schema": "openmapzim.live_3site_validation.v1",
        "started_at": datetime.now(ZoneInfo("UTC")).isoformat(),
        "sites": {},
        "tests": {},
    }


def save_metrics(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = datetime.now(ZoneInfo("UTC")).isoformat()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def api_req(
    base_url: str,
    method: str,
    path: str,
    json_body: dict[str, Any] | None = None,
    *,
    timeout: float = 45.0,
) -> tuple[int, dict[str, Any]]:
    url = f"{base_url.rstrip('/')}{path}"
    resp = requests.request(method, url, json=json_body, timeout=timeout)
    try:
        body = resp.json()
    except Exception:
        body = {"raw_text": resp.text}
    return resp.status_code, body


def is_public_ip_str(addr_str: str) -> tuple[bool, str]:
    host = addr_str.strip()
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    else:
        if ":" in host and host.count(":") == 1:
            host = host.split(":", 1)[0]
    ip = ipaddress.ip_address(host)
    cgnat = ipaddress.ip_network("100.64.0.0/10")
    is_cgnat = isinstance(ip, ipaddress.IPv4Address) and ip in cgnat
    is_priv = ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or is_cgnat
    return (not is_priv, str(ip))


def audit_addr_no_vpn(addr_payload: dict[str, Any], label: str) -> dict[str, Any]:
    raw_addrs = ((addr_payload.get("endpoint_addr") or {}).get("addrs")) or []
    leaked: list[str] = []
    relay_urls: list[str] = []
    public_ips: list[str] = []
    for item in raw_addrs:
        if isinstance(item, dict):
            if "Relay" in item:
                relay_urls.append(str(item["Relay"]))
            elif "Ip" in item:
                ok, parsed = is_public_ip_str(str(item["Ip"]))
                if ok:
                    public_ips.append(str(item["Ip"]))
                else:
                    leaked.append(f"non-public:{item['Ip']}({parsed})")
        elif isinstance(item, str):
            if item.startswith("http"):
                relay_urls.append(item)
    assert not leaked, f"[{label}] Leaked non-public IPs in endpoint_addr: {leaked}"
    assert addr_payload.get("relay_url") or relay_urls, f"[{label}] Missing relay_url!"
    assert addr_payload.get("endpoint_id") != addr_payload.get("private_sync_endpoint_id"), (
        f"[{label}] Public endpoint_id collided with private_sync_endpoint_id!"
    )
    return {
        "site_name": addr_payload.get("site_name", label),
        "endpoint_id": addr_payload["endpoint_id"],
        "short_id": addr_payload.get("short_id"),
        "private_sync_endpoint_id": addr_payload.get("private_sync_endpoint_id"),
        "relay_url": addr_payload.get("relay_url") or relay_urls[0],
        "public_addrs": public_ips,
        "leaked_private_addrs": leaked,
        "seeded_count": len(addr_payload.get("seeded_blobs") or []),
        "max_storage_mib": addr_payload.get("max_storage_mib"),
    }


def wait_for_job(
    base_url: str,
    job_id: str,
    *,
    timeout_s: float = 240.0,
    poll_interval_s: float = 0.75,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        st, body = api_req(base_url, "GET", "/api/node/sync/jobs", timeout=20.0)
        if st == 200:
            for job in body.get("jobs", []):
                if job.get("job_id") == job_id:
                    last_job = job
                    if job.get("status") in ("completed", "failed", "quota_exhausted", "schedule_paused"):
                        return job
                    break
        time.sleep(poll_interval_s)
    raise TimeoutError(f"Timed out waiting for job {job_id}: last={last_job}")


def get_job(base_url: str, job_id: str) -> dict[str, Any] | None:
    st, body = api_req(base_url, "GET", "/api/node/sync/jobs", timeout=15.0)
    if st != 200:
        return None
    for job in body.get("jobs", []):
        if job.get("job_id") == job_id:
            return job
    return None


def find_blob(addr_payload: dict[str, Any], filename: str) -> dict[str, Any]:
    for b in addr_payload.get("seeded_blobs") or []:
        if b.get("filename") == filename and b.get("complete"):
            return b
    raise KeyError(f"Seeded blob {filename!r} not found")


def reset_nominal(base_url: str, *, bwprobe_enabled: bool = False) -> None:
    api_req(
        base_url,
        "PUT",
        "/api/node/config/policy",
        {
            "relay_mode": "default",
            "network_mode": "internet_mesh",
            "lan_mdns_exempt": False,
            "bwprobe_enabled": bwprobe_enabled,
        },
    )
    api_req(
        base_url,
        "PUT",
        "/api/node/config/rate-limits",
        {
            "global_upload_kib_s": 0,
            "global_download_kib_s": 0,
            "per_peer_upload_kib_s": 0,
            "per_peer_download_kib_s": 0,
            "ledbat_enabled": True,
            "target_rtt_ms": 100.0,
            "backoff_factor": 0.7,
        },
    )
    api_req(
        base_url,
        "PUT",
        "/api/node/config/quotas",
        {
            "daily_upload_limit_mib": 0,
            "daily_download_limit_mib": 0,
            "monthly_upload_limit_gib": 0,
            "monthly_download_limit_gib": 0,
        },
    )
    api_req(
        base_url,
        "PUT",
        "/api/node/config/schedules",
        {"enabled": False, "timezone": "America/New_York", "windows": []},
    )


def start_pull(
    target_url: str,
    blob: dict[str, Any],
    peers: list[dict[str, Any]],
    *,
    origin_peer_id: str | None = None,
    piece_size_bytes: int | None = None,
    force_relay_only: bool = False,
) -> tuple[int, dict[str, Any]]:
    payload: dict[str, Any] = {
        "blake3_root": blob["blake3_root"],
        "size_bytes": int(blob["size_bytes"]),
        "filename": blob["filename"],
        "peers": peers,
        "force_relay_only": force_relay_only,
    }
    if origin_peer_id:
        payload["origin_peer_id"] = origin_peer_id
    if piece_size_bytes:
        payload["piece_size_bytes"] = piece_size_bytes
    return api_req(target_url, "POST", "/api/node/sync/pull", payload, timeout=30.0)


def phase_bootstrap(args: argparse.Namespace, data: dict[str, Any]) -> None:
    reset_nominal(args.seeder, bwprobe_enabled=False)
    reset_nominal(args.replica, bwprobe_enabled=False)
    reset_nominal(args.peer, bwprobe_enabled=False)

    sites: dict[str, Any] = {}
    addrs_raw: dict[str, Any] = {}
    for name, url in (("seeder", args.seeder), ("replica", args.replica), ("peer", args.peer)):
        st, addr = api_req(url, "GET", "/api/node/addr", timeout=20.0)
        assert st == 200, f"{name} /api/node/addr HTTP {st}: {addr}"
        st_m, metrics = api_req(url, "GET", "/api/node/summary", timeout=20.0)
        assert st_m == 200, f"{name} /api/node/summary HTTP {st_m}"
        info = audit_addr_no_vpn(addr, name)
        info["base_url"] = url
        info["endpoint_addr"] = addr["endpoint_addr"]
        info["summary"] = metrics
        sites[name] = info
        addrs_raw[name] = addr

    ids = {v["endpoint_id"] for v in sites.values()}
    assert len(ids) == 3, f"Expected 3 unique endpoint IDs, got {len(ids)}"

    seeder_blobs = addrs_raw["seeder"].get("seeded_blobs") or []
    zims = [b for b in seeder_blobs if b["filename"].endswith(".zim") and b["complete"]]
    idxs = [b for b in seeder_blobs if b["filename"].endswith(".zim.idx") and b["complete"]]
    assert len(zims) >= 12, f"Expected >=12 seeded .zim on seeder, got {len(zims)}: {[b['filename'] for b in zims]}"
    assert len(idxs) >= 5, f"Expected >=5 .zim.idx on seeder, got {len(idxs)}"
    assert len(addrs_raw["replica"].get("seeded_blobs") or []) == 0, "Replica should start with 0 blobs"
    assert len(addrs_raw["peer"].get("seeded_blobs") or []) == 0, "Edge peer should start with 0 blobs"

    data["sites"] = {
        k: {
            "base_url": v["base_url"],
            "endpoint_id": v["endpoint_id"],
            "short_id": v["short_id"],
            "private_sync_endpoint_id": v["private_sync_endpoint_id"],
            "relay_url": v["relay_url"],
            "public_addrs": v["public_addrs"],
            "endpoint_addr": v["endpoint_addr"],
            "max_storage_mib": v["max_storage_mib"],
            "seeded_count": v["seeded_count"],
        }
        for k, v in sites.items()
    }
    data["seeder_catalog"] = seeder_blobs
    data["tests"]["T1"] = {
        "passed": True,
        "unique_endpoint_ids": len(ids),
        "seeder_zim_count": len(zims),
        "seeder_idx_count": len(idxs),
        "seeder_total_bytes": sum(int(b["size_bytes"]) for b in seeder_blobs),
        "replica_initial_blobs": 0,
        "peer_initial_blobs": 0,
        "leaked_private_addrs_total": 0,
        "relays": {k: v["relay_url"] for k, v in sites.items()},
    }

    t2_results = []
    for r_mode, n_mode in (
        ("disabled", "lan_mdns"),
        ("disabled", "metered"),
        ("custom", "airgapped"),
    ):
        body_pol: dict[str, Any] = {"relay_mode": r_mode, "network_mode": n_mode, "bwprobe_enabled": True}
        if r_mode == "custom":
            body_pol["custom_relay_url"] = "https://relay.example.invalid"
        st_p, res_p = api_req(args.seeder, "PUT", "/api/node/config/policy", body_pol)
        st_b, res_b = api_req(args.seeder, "POST", "/api/node/bwprobe/run", {"duration_s": 1.0, "bytes": 262144})
        assert st_b == 409, f"Expected 409 in {r_mode}/{n_mode}, got {st_b}: {res_b}"
        t2_results.append({"relay_mode": r_mode, "network_mode": n_mode, "policy_status": st_p, "bwprobe_status": st_b, "code": res_b.get("code")})

    reset_nominal(args.seeder, bwprobe_enabled=False)
    data["tests"]["T2"] = {"passed": True, "checks": t2_results}
    print(json.dumps({"T1": data["tests"]["T1"], "T2": data["tests"]["T2"]}, indent=2))


def phase_probe(args: argparse.Namespace, data: dict[str, Any]) -> None:
    for url in (args.seeder, args.replica, args.peer):
        api_req(url, "PUT", "/api/node/config/policy", {"relay_mode": "default", "network_mode": "internet_mesh", "lan_mdns_exempt": False, "bwprobe_enabled": True})

    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]

    st_rc, res_rc = api_req(
        args.replica,
        "POST",
        "/api/node/bwprobe/run",
        {"duration_s": 2.0, "bytes": 4 * 1024 * 1024, "peer_addr": seeder_addr},
        timeout=30.0,
    )
    assert st_rc == 200, f"Replica->Seeder bwprobe HTTP {st_rc}: {res_rc}"
    p_rc = res_rc["probe"]
    assert 0 < float(p_rc["duration_s"]) <= 3.05
    assert 0 < int(p_rc["bytes_transferred"]) <= 8 * 1024 * 1024

    st_pc, res_pc = api_req(
        args.peer,
        "POST",
        "/api/node/bwprobe/run",
        {"duration_s": 2.0, "bytes": 4 * 1024 * 1024, "peer_addr": seeder_addr},
        timeout=30.0,
    )
    assert st_pc == 200, f"Peer->Seeder bwprobe HTTP {st_pc}: {res_pc}"
    p_pc = res_pc["probe"]
    assert 0 < float(p_pc["duration_s"]) <= 3.05
    assert 0 < int(p_pc["bytes_transferred"]) <= 8 * 1024 * 1024

    data["tests"]["T3"] = {
        "passed": True,
        "replica_to_seeder": p_rc,
        "peer_to_seeder": p_pc,
    }
    print(json.dumps(data["tests"]["T3"], indent=2))


def phase_t4_start(args: argparse.Namespace, data: dict[str, Any]) -> None:
    reset_nominal(args.seeder, bwprobe_enabled=True)
    reset_nominal(args.replica, bwprobe_enabled=True)
    st, r = api_req(
        args.seeder,
        "PUT",
        "/api/node/config/rate-limits",
        {
            "global_upload_kib_s": 512,
            "per_peer_upload_kib_s": 256,
            "global_download_kib_s": 0,
            "per_peer_download_kib_s": 0,
            "ledbat_enabled": True,
            "target_rtt_ms": 100.0,
            "backoff_factor": 0.7,
        },
    )
    assert st == 200, f"T4 rate-limit set failed: {r}"

    blob = next(b for b in data["seeder_catalog"] if b["filename"] == "terrazim_us-nc-pisgah.zim")
    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]
    st_p, res_p = start_pull(args.replica, blob, [seeder_addr], origin_peer_id=seeder_id, piece_size_bytes=256 * 1024)
    assert st_p == 202, f"T4 start_pull failed HTTP {st_p}: {res_p}"
    job_id = res_p["job"]["job_id"]

    time.sleep(6.0)
    mid_job = get_job(args.replica, job_id) or {}
    _, seeder_sum = api_req(args.seeder, "GET", "/api/node/summary", timeout=15.0)
    _, replica_sum = api_req(args.replica, "GET", "/api/node/summary", timeout=15.0)

    data["tests"]["T4"] = {
        "job_id": job_id,
        "filename": blob["filename"],
        "size_bytes": blob["size_bytes"],
        "expected_blake3": blob["blake3_root"],
        "throttled_sample": {
            "progress_pct": mid_job.get("progress_pct"),
            "throughput_kib_s": mid_job.get("throughput_kib_s"),
            "pieces_done": mid_job.get("pieces_done"),
            "pieces_total": mid_job.get("pieces_total"),
            "path_kinds": mid_job.get("path_kinds"),
            "observed_rtt_ms": mid_job.get("observed_rtt_ms"),
            "seeder_effective_upload_kib_s": (seeder_sum.get("effective_policy") or {}).get("effective_upload_kib_s"),
            "replica_wan_download_bytes": (replica_sum.get("data_shared") or {}).get("wan_download_bytes"),
        },
    }
    print(json.dumps(data["tests"]["T4"], indent=2))


def phase_t4_finish(args: argparse.Namespace, data: dict[str, Any]) -> None:
    t4 = data["tests"]["T4"]
    job_id = t4["job_id"]

    job_before_lift = get_job(args.replica, job_id) or {}
    st, r = api_req(
        args.seeder,
        "PUT",
        "/api/node/config/rate-limits",
        {"global_upload_kib_s": 2048, "per_peer_upload_kib_s": 2048},
    )
    assert st == 200, f"T4 lift failed: {r}"
    time.sleep(5.0)
    job_mid_2048 = get_job(args.replica, job_id) or {}

    api_req(
        args.seeder,
        "PUT",
        "/api/node/config/rate-limits",
        {"global_upload_kib_s": 0, "per_peer_upload_kib_s": 0},
    )
    final_job = wait_for_job(args.replica, job_id, timeout_s=180.0)
    assert final_job["status"] == "completed" and final_job["verified"], f"T4 failed: {final_job}"

    t4["throttled_before_lift"] = {
        "throughput_kib_s": job_before_lift.get("throughput_kib_s"),
        "progress_pct": job_before_lift.get("progress_pct"),
    }
    t4["mid_2048_sample"] = {
        "throughput_kib_s": job_mid_2048.get("throughput_kib_s"),
        "progress_pct": job_mid_2048.get("progress_pct"),
    }
    t4["completed"] = final_job
    t4["passed"] = True
    print(json.dumps({"throttled_before_lift": t4["throttled_before_lift"], "mid_2048_sample": t4["mid_2048_sample"], "status": final_job["status"], "verified": final_job["verified"]}, indent=2))


def _et_window_covering_now(mode: str, up_kib: int, down_kib: int, label: str) -> dict[str, Any]:
    now_et = datetime.now(ZoneInfo("America/New_York"))
    start_dt = now_et - timedelta(minutes=2)
    end_dt = now_et + timedelta(minutes=12)
    day_map = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    days = sorted({day_map[start_dt.weekday()], day_map[now_et.weekday()], day_map[end_dt.weekday()]})
    return {
        "enabled": True,
        "timezone": "America/New_York",
        "windows": [
            {
                "id": f"live-{mode}",
                "label": label,
                "mode": mode,
                "start_hhmm": start_dt.strftime("%H:%M"),
                "end_hhmm": end_dt.strftime("%H:%M"),
                "days": days,
                "upload_kib_s": up_kib,
                "download_kib_s": down_kib,
                "require_unmetered_ac": False,
            }
        ],
    }


def phase_t5_peak(args: argparse.Namespace, data: dict[str, Any]) -> None:
    reset_nominal(args.seeder, bwprobe_enabled=True)
    sched_peak = _et_window_covering_now("peak", 384, 384, "Live Peak Throttle")
    st, res = api_req(args.seeder, "PUT", "/api/node/config/schedules", sched_peak)
    assert st == 200, f"T5 peak schedule HTTP {st}: {res}"

    _, seed_sum = api_req(args.seeder, "GET", "/api/node/summary", timeout=15.0)
    eff = seed_sum.get("effective_policy") or {}
    assert eff.get("schedule_mode") == "peak", f"Expected schedule_mode=peak, got {eff}"
    assert float(eff.get("effective_upload_kib_s", 0)) == 384.0, f"Expected 384 KiB/s, got {eff}"

    blob = next(b for b in data["seeder_catalog"] if b["filename"] == "terrazim_imagery_us-nc-pisgah.zim")
    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]
    st_p, res_p = start_pull(args.replica, blob, [seeder_addr], origin_peer_id=seeder_id, piece_size_bytes=256 * 1024)
    assert st_p == 202, f"T5 peak pull HTTP {st_p}: {res_p}"
    job_id = res_p["job"]["job_id"]
    time.sleep(3.5)
    sample_job = get_job(args.replica, job_id) or {}

    data["tests"]["T5"] = {
        "job_id": job_id,
        "filename": blob["filename"],
        "peak_policy": eff,
        "peak_sample": sample_job,
    }
    print(json.dumps({"peak_policy": eff, "peak_progress": sample_job.get("progress_pct"), "peak_throughput": sample_job.get("throughput_kib_s")}, indent=2))


def phase_t5_finish(args: argparse.Namespace, data: dict[str, Any]) -> None:
    t5 = data["tests"]["T5"]
    wait_for_job(args.replica, t5["job_id"], timeout_s=120.0)

    sched_paused = _et_window_covering_now("paused", 0, 0, "Live Schedule Paused")
    st, res = api_req(args.seeder, "PUT", "/api/node/config/schedules", sched_paused)
    assert st == 200, f"T5 paused schedule HTTP {st}: {res}"
    _, seed_sum_paused = api_req(args.seeder, "GET", "/api/node/summary", timeout=15.0)
    assert (seed_sum_paused.get("effective_policy") or {}).get("schedule_mode") == "paused"

    bryce_img = next(b for b in data["seeder_catalog"] if b["filename"] == "terrazim_imagery_us-ut-bryce.zim")
    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]
    st_p2, res_p2 = start_pull(args.replica, bryce_img, [seeder_addr], origin_peer_id=seeder_id, piece_size_bytes=256 * 1024)
    assert st_p2 == 202
    paused_job = wait_for_job(args.replica, res_p2["job"]["job_id"], timeout_s=60.0)
    assert paused_job["status"] == "schedule_paused" and paused_job.get("error_code") == "SCHEDULE_PAUSED", (
        f"Expected SCHEDULE_PAUSED, got {paused_job}"
    )

    sched_off = _et_window_covering_now("off_peak", 4096, 4096, "Live Off-Peak Boost")
    st_o, _ = api_req(args.seeder, "PUT", "/api/node/config/schedules", sched_off)
    assert st_o == 200
    _, seed_sum_off = api_req(args.seeder, "GET", "/api/node/summary", timeout=15.0)
    eff_off = seed_sum_off.get("effective_policy") or {}
    assert eff_off.get("schedule_mode") == "off_peak"

    st_p3, res_p3 = start_pull(args.replica, bryce_img, [seeder_addr], origin_peer_id=seeder_id, piece_size_bytes=256 * 1024)
    assert st_p3 == 202
    off_job = wait_for_job(args.replica, res_p3["job"]["job_id"], timeout_s=120.0)
    assert off_job["status"] == "completed" and off_job["verified"], f"T5 off_peak failed: {off_job}"

    api_req(args.seeder, "PUT", "/api/node/config/schedules", {"enabled": False, "timezone": "America/New_York", "windows": []})
    t5["paused_job"] = paused_job
    t5["off_peak_policy"] = eff_off
    t5["off_peak_job"] = off_job
    t5["passed"] = True
    print(json.dumps({"paused_code": paused_job.get("error_code"), "off_peak_mode": eff_off.get("schedule_mode"), "off_peak_verified": off_job.get("verified")}, indent=2))


def phase_t6_ledbat(args: argparse.Namespace, data: dict[str, Any]) -> None:
    reset_nominal(args.seeder, bwprobe_enabled=True)
    api_req(
        args.seeder,
        "PUT",
        "/api/node/config/rate-limits",
        {
            "global_upload_kib_s": 2048,
            "per_peer_upload_kib_s": 2048,
            "ledbat_enabled": True,
            "target_rtt_ms": 20.0,
            "backoff_factor": 0.7,
        },
    )
    bryce = next(b for b in data["seeder_catalog"] if b["filename"] == "terrazim_us-ut-bryce.zim")
    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]
    st, res = start_pull(args.replica, bryce, [seeder_addr], origin_peer_id=seeder_id, piece_size_bytes=256 * 1024)
    assert st == 202
    job = wait_for_job(args.replica, res["job"]["job_id"], timeout_s=120.0)
    assert job["status"] == "completed" and job["verified"]

    _, seed_sum_backed = api_req(args.seeder, "GET", "/api/node/summary", timeout=15.0)
    ledbat_backed = seed_sum_backed.get("ledbat") or {}
    assert ledbat_backed.get("backoff_active") is True, f"Expected backoff_active=True, got {ledbat_backed}"
    assert float(ledbat_backed.get("aimd_scale", 1.0)) < 1.0, f"Expected aimd_scale<1.0, got {ledbat_backed}"
    assert float(ledbat_backed.get("observed_rtt_p50_ms", 0.0)) > 20.0, f"Expected RTT>20ms, got {ledbat_backed}"

    api_req(args.seeder, "PUT", "/api/node/config/rate-limits", {"target_rtt_ms": 100.0, "global_upload_kib_s": 0, "per_peer_upload_kib_s": 0})
    zion_img = next(b for b in data["seeder_catalog"] if b["filename"] == "terrazim_imagery_us-ut-zion.zim")
    st2, res2 = start_pull(args.replica, zion_img, [seeder_addr], origin_peer_id=seeder_id, piece_size_bytes=256 * 1024)
    assert st2 == 202
    wait_for_job(args.replica, res2["job"]["job_id"], timeout_s=120.0)
    _, seed_sum_rec = api_req(args.seeder, "GET", "/api/node/summary", timeout=15.0)
    ledbat_rec = seed_sum_rec.get("ledbat") or {}

    data["tests"]["T6"] = {
        "passed": True,
        "backed_off": ledbat_backed,
        "recovered": ledbat_rec,
        "job_summary": {
            "job_id": job["job_id"],
            "observed_rtt_ms": job.get("observed_rtt_ms"),
            "throughput_kib_s": job.get("throughput_kib_s"),
        },
    }
    print(json.dumps(data["tests"]["T6"], indent=2))


def phase_t7_exhaust(args: argparse.Namespace, data: dict[str, Any]) -> None:
    reset_nominal(args.seeder, bwprobe_enabled=True)
    st, qres = api_req(
        args.seeder,
        "PUT",
        "/api/node/config/quotas",
        {"daily_upload_limit_mib": 10, "reset_daily_counters": True},
    )
    assert st == 200, f"T7 quota setup failed: {qres}"

    zion = next(b for b in data["seeder_catalog"] if b["filename"] == "terrazim_us-ut-zion.zim")
    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]
    st_p, res_p = start_pull(args.replica, zion, [seeder_addr], origin_peer_id=seeder_id, piece_size_bytes=256 * 1024)
    assert st_p == 202
    halted_job = wait_for_job(args.replica, res_p["job"]["job_id"], timeout_s=120.0)
    assert halted_job["status"] == "quota_exhausted" and halted_job.get("error_code") == "QUOTA_EXHAUSTED", (
        f"Expected quota_exhausted, got {halted_job}"
    )
    assert int(halted_job.get("pieces_done", 0)) > 0, "Expected partial progress before hitting 10 MiB quota"

    _, seed_sum = api_req(args.seeder, "GET", "/api/node/summary", timeout=15.0)
    data["tests"]["T7"] = {
        "filename": zion["filename"],
        "halted_job": halted_job,
        "seeder_quota_at_halt": seed_sum.get("quota_usage"),
    }
    print(json.dumps({"status": halted_job["status"], "pieces_done": halted_job["pieces_done"], "pieces_total": halted_job["pieces_total"], "daily_upload_bytes": (seed_sum.get("quota_usage") or {}).get("daily_upload_bytes")}, indent=2))


def phase_t7_resume(args: argparse.Namespace, data: dict[str, Any]) -> None:
    t7 = data["tests"]["T7"]
    api_req(args.seeder, "PUT", "/api/node/config/quotas", {"daily_upload_limit_mib": 0})
    zion = next(b for b in data["seeder_catalog"] if b["filename"] == "terrazim_us-ut-zion.zim")
    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]
    st_p, res_p = start_pull(args.replica, zion, [seeder_addr], origin_peer_id=seeder_id, piece_size_bytes=256 * 1024)
    assert st_p == 202
    resumed_job = wait_for_job(args.replica, res_p["job"]["job_id"], timeout_s=120.0)
    assert resumed_job["status"] == "completed" and resumed_job["verified"], f"T7 resume failed: {resumed_job}"
    assert int(resumed_job.get("skipped_verified_pieces", 0)) > 0, f"Expected skipped_verified_pieces > 0, got {resumed_job}"

    t7["resumed_job"] = resumed_job
    t7["passed"] = True
    print(json.dumps({"skipped_verified_pieces": resumed_job["skipped_verified_pieces"], "pieces_total": resumed_job["pieces_total"], "bytes_downloaded_on_resume": resumed_job["bytes_downloaded"], "verified": resumed_job["verified"]}, indent=2))


def phase_t8_replicate_replica(args: argparse.Namespace, data: dict[str, Any]) -> None:
    reset_nominal(args.seeder, bwprobe_enabled=True)
    reset_nominal(args.replica, bwprobe_enabled=True)

    _, rep_addr_now = api_req(args.replica, "GET", "/api/node/addr", timeout=15.0)
    have_roots = {b["blake3_root"] for b in (rep_addr_now.get("seeded_blobs") or []) if b.get("complete")}
    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]

    jobs = []
    for blob in data["seeder_catalog"]:
        if blob["blake3_root"] in have_roots:
            continue
        st, res = start_pull(args.replica, blob, [seeder_addr], origin_peer_id=seeder_id)
        assert st == 202, f"T8 pull failed for {blob['filename']}: {res}"
        jobs.append((blob["filename"], res["job"]["job_id"]))

    completed = {}
    for fname, jid in jobs:
        j = wait_for_job(args.replica, jid, timeout_s=180.0)
        assert j["status"] == "completed" and j["verified"], f"T8 job failed for {fname}: {j}"
        completed[fname] = j

    st_imp, imp_res = api_req(args.replica, "POST", "/api/node/blobs/import-dir", {}, timeout=30.0)
    assert st_imp == 200, f"Replica import-dir failed: {imp_res}"

    _, rep_addr_after = api_req(args.replica, "GET", "/api/node/addr", timeout=15.0)
    seeder_roots = {b["filename"]: b["blake3_root"] for b in data["seeder_catalog"] if b.get("complete")}
    replica_roots = {b["filename"]: b["blake3_root"] for b in (rep_addr_after.get("seeded_blobs") or []) if b.get("complete")}
    mismatches = {k: (v, replica_roots.get(k)) for k, v in seeder_roots.items() if replica_roots.get(k) != v}
    assert not mismatches, f"T8 BLAKE3 parity mismatches on replica: {mismatches}"

    data["sites"]["replica"]["endpoint_addr"] = rep_addr_after["endpoint_addr"]
    data["tests"]["T8"] = {
        "passed": True,
        "replicated_count_this_phase": len(completed),
        "total_seeder_blobs": len(seeder_roots),
        "total_replica_blobs": len(replica_roots),
        "blake3_mismatches": 0,
        "jobs": completed,
    }
    print(json.dumps({"total_replica_blobs": len(replica_roots), "blake3_mismatches": 0}, indent=2))


def phase_t9a_peer_cap(args: argparse.Namespace, data: dict[str, Any]) -> None:
    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    replica_addr = data["sites"]["replica"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]

    st_p, _ = api_req(args.peer, "PUT", "/api/node/config/policy", {"max_storage_mib": 60, "bwprobe_enabled": True})
    assert st_p == 200

    first_batch = [
        "openmapzim_viewer.zim",
        "openmapzim_world_base.zim",
        "openmapzim_world_base.zim.idx",
        "terrazim_us-ut-zion.zim",
        "terrazim_us-ut-zion.zim.idx",
        "terrazim_us-ut-bryce.zim",
        "terrazim_us-ut-bryce.zim.idx",
    ]
    pulled = {}
    for fname in first_batch:
        blob = next(b for b in data["seeder_catalog"] if b["filename"] == fname)
        st, res = start_pull(args.peer, blob, [seeder_addr, replica_addr], origin_peer_id=seeder_id, piece_size_bytes=256 * 1024)
        assert st == 202, f"T9a pull {fname} rejected HTTP {st}: {res}"
        j = wait_for_job(args.peer, res["job"]["job_id"], timeout_s=120.0)
        assert j["status"] == "completed" and j["verified"], f"T9a job {fname} failed: {j}"
        pulled[fname] = j

    pisgah = next(b for b in data["seeder_catalog"] if b["filename"] == "terrazim_us-nc-pisgah.zim")
    st_507, res_507 = start_pull(args.peer, pisgah, [seeder_addr, replica_addr], origin_peer_id=seeder_id)
    assert st_507 == 507 and res_507.get("code") == "STORAGE_BUDGET_EXCEEDED", (
        f"Expected HTTP 507 STORAGE_BUDGET_EXCEEDED, got {st_507}: {res_507}"
    )

    _, peer_sum = api_req(args.peer, "GET", "/api/node/summary", timeout=15.0)
    data["tests"]["T9a"] = {
        "passed": True,
        "max_storage_mib": 60,
        "storage_budget": peer_sum.get("storage_budget"),
        "rejected_status": st_507,
        "rejected_body": res_507,
        "pulled": list(pulled.keys()),
    }
    print(json.dumps({"storage_budget": peer_sum.get("storage_budget"), "rejected_status": st_507, "rejected_code": res_507.get("code")}, indent=2))


def phase_t9b_start(args: argparse.Namespace, data: dict[str, Any]) -> None:
    st_p, _ = api_req(args.peer, "PUT", "/api/node/config/policy", {"max_storage_mib": 200, "bwprobe_enabled": True})
    assert st_p == 200

    skip_for_t10 = {"terrazim_us-ca-yosemite.zim"}
    _, peer_addr_now = api_req(args.peer, "GET", "/api/node/addr", timeout=15.0)
    have_roots = {b["blake3_root"] for b in (peer_addr_now.get("seeded_blobs") or []) if b.get("complete")}

    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    replica_addr = data["sites"]["replica"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]

    swarm_jobs = []
    for blob in data["seeder_catalog"]:
        if blob["blake3_root"] in have_roots or blob["filename"] in skip_for_t10:
            continue
        st, res = start_pull(
            args.peer,
            blob,
            [seeder_addr, replica_addr],
            origin_peer_id=seeder_id,
            piece_size_bytes=256 * 1024,
        )
        assert st == 202, f"T9b start_pull {blob['filename']} HTTP {st}: {res}"
        swarm_jobs.append({"filename": blob["filename"], "job_id": res["job"]["job_id"]})

    time.sleep(1.5)
    _, peer_jobs_mid = api_req(args.peer, "GET", "/api/node/sync/jobs", timeout=15.0)
    data["tests"]["T9b"] = {
        "jobs_submitted": swarm_jobs,
        "mid_snapshot": [j for j in peer_jobs_mid.get("jobs", []) if j["job_id"] in {x["job_id"] for x in swarm_jobs}],
    }
    print(json.dumps({"submitted": len(swarm_jobs), "jobs": swarm_jobs}, indent=2))


def phase_t9b_finish(args: argparse.Namespace, data: dict[str, Any]) -> None:
    t9b = data["tests"]["T9b"]
    finished = {}
    for item in t9b["jobs_submitted"]:
        j = wait_for_job(args.peer, item["job_id"], timeout_s=180.0)
        assert j["status"] == "completed" and j["verified"], f"T9b job failed for {item['filename']}: {j}"
        finished[item["filename"]] = j

    _, peer_sum = api_req(args.peer, "GET", "/api/node/summary", timeout=15.0)
    t9b["completed_jobs"] = finished
    t9b["peer_summary_post_swarm"] = peer_sum

    pisgah_job = finished["terrazim_us-nc-pisgah.zim"]
    phases = pisgah_job.get("phases_visited") or []
    print(
        json.dumps(
            {
                "completed_count": len(finished),
                "pisgah_phases": phases,
                "pisgah_peer_contributions": pisgah_job.get("peer_contributions"),
                "pisgah_origin_upload_ratio": pisgah_job.get("origin_upload_ratio"),
                "pisgah_path_kinds": pisgah_job.get("path_kinds"),
                "pisgah_rtt_ms": pisgah_job.get("observed_rtt_ms"),
            },
            indent=2,
        )
    )


def phase_t10_relay_only(args: argparse.Namespace, data: dict[str, Any]) -> None:
    seeder_addr = data["sites"]["seeder"]["endpoint_addr"]
    replica_addr = data["sites"]["replica"]["endpoint_addr"]
    seeder_id = data["sites"]["seeder"]["endpoint_id"]
    yosemite = next(b for b in data["seeder_catalog"] if b["filename"] == "terrazim_us-ca-yosemite.zim")

    st, res = start_pull(
        args.peer,
        yosemite,
        [seeder_addr, replica_addr],
        origin_peer_id=seeder_id,
        piece_size_bytes=256 * 1024,
        force_relay_only=True,
    )
    assert st == 202, f"T10 force_relay_only HTTP {st}: {res}"
    job = wait_for_job(args.peer, res["job"]["job_id"], timeout_s=180.0)
    assert job["status"] == "completed" and job["verified"], f"T10 failed: {job}"
    assert "iroh_relay" in (job.get("path_kinds") or []), f"Expected iroh_relay path, got {job.get('path_kinds')}"

    api_req(args.peer, "POST", "/api/node/blobs/import-dir", {}, timeout=30.0)
    _, peer_addr_after = api_req(args.peer, "GET", "/api/node/addr", timeout=15.0)
    seeder_roots = {b["filename"]: b["blake3_root"] for b in data["seeder_catalog"] if b.get("complete")}
    peer_roots = {b["filename"]: b["blake3_root"] for b in (peer_addr_after.get("seeded_blobs") or []) if b.get("complete")}
    mismatches = {k: (v, peer_roots.get(k)) for k, v in seeder_roots.items() if peer_roots.get(k) != v}
    assert not mismatches, f"Peer BLAKE3 parity mismatch: {mismatches}"

    data["tests"]["T9b"]["passed"] = True
    data["tests"]["T9b"]["total_peer_blobs_with_t10"] = len(peer_roots)
    data["tests"]["T9b"]["blake3_mismatches"] = 0
    data["tests"]["T10"] = {
        "passed": True,
        "job": job,
        "peer_final_blob_count": len(peer_roots),
    }

    for name, url in (("seeder", args.seeder), ("replica", args.replica), ("peer", args.peer)):
        _, s = api_req(url, "GET", "/api/node/summary", timeout=15.0)
        data["sites"][name]["final_summary"] = s

    print(
        json.dumps(
            {
                "T10_status": job["status"],
                "T10_path_kinds": job.get("path_kinds"),
                "T10_throughput_kib_s": job.get("throughput_kib_s"),
                "T10_rtt_ms": job.get("observed_rtt_ms"),
                "peer_final_blobs": len(peer_roots),
                "blake3_mismatches": 0,
            },
            indent=2,
        )
    )


PHASES = {
    "bootstrap": phase_bootstrap,
    "probe": phase_probe,
    "t4-start": phase_t4_start,
    "t4-finish": phase_t4_finish,
    "t5-peak": phase_t5_peak,
    "t5-finish": phase_t5_finish,
    "t6-ledbat": phase_t6_ledbat,
    "t7-exhaust": phase_t7_exhaust,
    "t7-resume": phase_t7_resume,
    "t8-replicate-replica": phase_t8_replicate_replica,
    "t9a-peer-cap": phase_t9a_peer_cap,
    "t9b-start": phase_t9b_start,
    "t9b-finish": phase_t9b_finish,
    "t10-relay-only": phase_t10_relay_only,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Live 3-site Iroh mesh validation runner")
    parser.add_argument("--phase", required=True, choices=list(PHASES.keys()))
    parser.add_argument("--seeder", default=os.environ.get("TERRA_SEEDER_URL", "https://seeder.example.org"))
    parser.add_argument("--replica", default=os.environ.get("TERRA_REPLICA_URL", "https://replica.example.org"))
    parser.add_argument("--peer", default=os.environ.get("TERRA_PEER_URL", "http://192.0.2.10:8121"))
    parser.add_argument("--metrics-out", type=Path, default=DEFAULT_METRICS_PATH)
    args = parser.parse_args()

    data = load_metrics(args.metrics_out)
    try:
        PHASES[args.phase](args, data)
    finally:
        save_metrics(args.metrics_out, data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
