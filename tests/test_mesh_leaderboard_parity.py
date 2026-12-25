"""Unit and HTTP parity tests for Python leaderboard opt-in, /api/leaderboard/*, and sidecar forwarding."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import threading
from typing import Any

import pytest
import requests

from terrazim.mesh.auth import verify_ed25519
from terrazim.mesh.blake3 import blake3_digest
from terrazim.mesh.leaderboard import (
    BAO_MILESTONE_BYTES,
    CALLSIGN_ADJECTIVES,
    CALLSIGN_NOUNS,
    MAX_PENDING_RECEIPTS,
    RECEIPT_FRAME_BYTES,
    LeaderboardIdentity,
    LeaderboardReceiptQueue,
    derive_callsign,
    derive_lid_bytes,
    derive_lid_hex,
    verify_receipt_frame,
)
from terrazim.mesh.node import MeshNodeService, create_mesh_server
from terrazim.mesh.policy import PolicyConfig, PolicyEngine
from terrazim.mission.server import MissionServerConfig, create_mission_server


def _auth_headers(svc: MeshNodeService, password: str) -> dict[str, str]:
    login = svc.dispatch_request(
        "POST",
        "/api/mesh/auth/login",
        body_bytes=json.dumps({"username": "admin", "password": password}).encode("utf-8"),
    )
    assert login.status == 200
    body = json.loads(login.body.decode("utf-8"))
    tok = body.get("session_token")
    if tok:
        hdrs = {"Authorization": f"Bearer {tok}"}
    else:
        cookie = login.headers.get("Set-Cookie", "")
        cookie_pair = cookie.split(";", 1)[0]
        hdrs = {"Cookie": cookie_pair}
    if body.get("must_change_password"):
        chg = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/change-password",
            body_bytes=json.dumps(
                {"current_password": password, "new_password": f"{password}-New!"}
            ).encode("utf-8"),
            headers=hdrs,
        )
        assert chg.status == 200
        chg_body = json.loads(chg.body.decode("utf-8"))
        if chg_body.get("session_token"):
            return {"Authorization": f"Bearer {chg_body['session_token']}"}
        cookie = chg.headers.get("Set-Cookie", "")
        if cookie:
            return {"Cookie": cookie.split(";", 1)[0]}
    return hdrs


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeSession:
    def __init__(self, responses: dict[str, tuple[int, dict[str, Any]]] | None = None) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self._responses = responses or {}

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("GET", url, kwargs))
        st, body = self._responses.get(url, (200, {"status": "ok", "active": False}))
        return _FakeResponse(st, body)

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("POST", url, kwargs))
        st, body = self._responses.get(
            url,
            (200, {"accepted": 1, "duplicates": 0, "rejected": 0}),
        )
        return _FakeResponse(st, body)

    def put(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("PUT", url, kwargs))
        st, body = self._responses.get(url, (200, {"status": "ok"}))
        return _FakeResponse(st, body)


def test_policy_defaults_missing_key_and_active_gate(tmp_path: Path) -> None:
    cfg_path = tmp_path / "mesh_config.json"
    # Simulate legacy mesh_config.json missing leaderboard_opt_in
    cfg_path.write_text(
        json.dumps(
            {
                "rate_limits": {},
                "quotas": {},
                "schedules": {"enabled": False, "timezone": "UTC", "windows": []},
                "policy": {"relay_mode": "disabled", "network_mode": "lan_mdns"},
            }
        ),
        encoding="utf-8",
    )
    eng = PolicyEngine(tmp_path)
    cfg = eng.get_config_payload()
    assert cfg["policy"]["leaderboard_opt_in"] is False
    assert cfg["effective_policy"]["leaderboard_opt_in"] is False
    assert cfg["effective_policy"]["leaderboard_active"] is False
    assert eng.is_leaderboard_active() is False

    # Opt-in alone in lan_mdns/disabled stays inactive
    res = eng.update_policy({"leaderboard_opt_in": True})
    assert res["policy"]["leaderboard_opt_in"] is True
    assert res["effective_policy"]["leaderboard_active"] is False
    assert eng.is_leaderboard_active() is False

    # internet_mesh + relay=disabled stays inactive
    res = eng.update_policy({"network_mode": "internet_mesh", "relay_mode": "disabled"})
    assert res["effective_policy"]["leaderboard_active"] is False

    # metered + relay=default stays inactive
    res = eng.update_policy({"network_mode": "metered", "relay_mode": "default"})
    assert res["effective_policy"]["leaderboard_active"] is False

    # airgapped + relay=default stays inactive
    res = eng.update_policy({"network_mode": "airgapped", "relay_mode": "default"})
    assert res["effective_policy"]["leaderboard_active"] is False

    # ONLY internet_mesh + default + opt_in=True activates leaderboard
    res = eng.update_policy({"network_mode": "internet_mesh", "relay_mode": "default"})
    assert res["effective_policy"]["leaderboard_active"] is True
    assert eng.is_leaderboard_active() is True

    # Persists across reload
    eng2 = PolicyEngine(tmp_path)
    assert eng2.is_leaderboard_active() is True


def test_isolated_leaderboard_identity_lid_and_callsign_spec(tmp_path: Path) -> None:
    fake_node_pub = "aa" * 32
    fake_priv_pub = "bb" * 32
    fake_secret = "cc" * 32
    (tmp_path / "node_key.json").write_text(
        json.dumps({"node_id": fake_node_pub, "secret_hex": fake_secret}),
        encoding="utf-8",
    )
    (tmp_path / "private_sync_key.json").write_text(
        json.dumps({"node_id": fake_priv_pub, "secret_hex": "dd" * 32}),
        encoding="utf-8",
    )

    ident = LeaderboardIdentity.load_or_create(tmp_path)
    assert (tmp_path / "leaderboard_key.json").is_file()
    assert ident.pubkey_hex != fake_node_pub
    assert ident.pubkey_hex != fake_priv_pub
    assert ident.secret_bytes.hex() != fake_secret
    assert len(ident.lid_hex) == 24
    assert ident.lid_hex == ident.lid_hex.lower()

    expected_lid = blake3_digest(b"nosignal-lid-v1:" + ident.pubkey_bytes)[:12]
    assert ident.lid_bytes == expected_lid
    assert derive_lid_bytes(ident.pubkey_bytes) == expected_lid
    assert derive_lid_hex(ident.pubkey_bytes) == expected_lid.hex()

    expected_adj = CALLSIGN_ADJECTIVES[expected_lid[0] % len(CALLSIGN_ADJECTIVES)]
    expected_noun = CALLSIGN_NOUNS[expected_lid[1] % len(CALLSIGN_NOUNS)]
    expected_tail = expected_lid[10:12].hex().upper()
    assert ident.callsign == f"{expected_adj}-{expected_noun}-{expected_tail}"
    assert derive_callsign(expected_lid) == ident.callsign

    # Reload returns exact same identity
    reloaded = LeaderboardIdentity.load_or_create(tmp_path)
    assert reloaded.pubkey_hex == ident.pubkey_hex
    assert reloaded.lid_hex == ident.lid_hex
    assert reloaded.callsign == ident.callsign

    # Claimed collision regenerates isolated key
    (tmp_path / "leaderboard_key.json").write_text(
        json.dumps({"secret_hex": fake_secret, "created_at": "2026-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    regen = LeaderboardIdentity.load_or_create(tmp_path)
    assert regen.secret_bytes.hex() != fake_secret


def test_nsr1_frame_validation_and_claim_sign_rfc8032() -> None:
    seeder = LeaderboardIdentity.in_memory()
    downloader = LeaderboardIdentity.in_memory()
    pack_root = hashlib.sha256(b"demo-pack").digest()

    frame = downloader.sign_receipt(seeder.lid_bytes, pack_root, BAO_MILESTONE_BYTES * 4, 490_000)
    assert len(frame) == RECEIPT_FRAME_BYTES == 140
    assert frame[:4] == b"NSR1"

    parsed = verify_receipt_frame(frame, downloader.pubkey_bytes)
    assert parsed.seeder_lid == seeder.lid_bytes
    assert parsed.downloader_lid == downloader.lid_bytes
    assert parsed.pack_blake3_root == pack_root
    assert parsed.verified_bytes == BAO_MILESTONE_BYTES * 4
    assert parsed.hour_epoch == 490_000

    # Tampered payload byte (aligned hour_epoch) rejected by signature verification
    bad_payload = bytearray(frame)
    bad_payload[68] ^= 0x01
    with pytest.raises(ValueError, match="invalid_signature"):
        verify_receipt_frame(bytes(bad_payload), downloader.pubkey_bytes)

    # Unaligned verified_bytes rejected
    bad_align = bytearray(frame)
    bad_align[60] ^= 0x01
    with pytest.raises(ValueError, match="unaligned_bao_milestone"):
        verify_receipt_frame(bytes(bad_align), downloader.pubkey_bytes)

    # Tampered signature rejected
    bad_sig = bytearray(frame)
    bad_sig[139] ^= 0x80
    with pytest.raises(ValueError, match="invalid_signature"):
        verify_receipt_frame(bytes(bad_sig), downloader.pubkey_bytes)

    # Bad magic rejected
    bad_magic = b"NOPE" + frame[4:]
    with pytest.raises(ValueError, match="invalid_frame_header"):
        verify_receipt_frame(bad_magic, downloader.pubkey_bytes)

    # Self-seeding & unaligned milestone rejected
    with pytest.raises(ValueError, match="self_seeding_forbidden"):
        downloader.sign_receipt(downloader.lid_bytes, pack_root, BAO_MILESTONE_BYTES, 490_000)
    with pytest.raises(ValueError, match="unaligned_bao_milestone"):
        downloader.sign_receipt(seeder.lid_bytes, pack_root, BAO_MILESTONE_BYTES + 1, 490_000)

    # Claim-sign verifies with strict RFC 8032 verifier over exact domain prefix
    claim = seeder.sign_claim("nonce-xyz-42", "Alpine_Operator-7")
    assert claim["alg"] == "ed25519"
    assert claim["lid"] == seeder.lid_hex
    assert claim["leaderboard_pubkey"] == seeder.pubkey_hex
    assert verify_ed25519(
        seeder.pubkey_bytes,
        b"nosignal-claim-v1:nonce-xyz-42\0Alpine_Operator-7",
        bytes.fromhex(claim["signature"]),
    )


def test_receipt_queue_dedup_bounded_and_privacy_gated_flush(tmp_path: Path) -> None:
    seeder = LeaderboardIdentity.load_or_create(tmp_path)
    downloader = LeaderboardIdentity.in_memory()
    queue = LeaderboardReceiptQueue.open(tmp_path)
    pack_root = b"\x44" * 32

    frame = downloader.sign_receipt(seeder.lid_bytes, pack_root, BAO_MILESTONE_BYTES * 2, 490_001)
    q1 = queue.enqueue_verified_receipt(
        downloader.pubkey_bytes,
        frame,
        pack_size_bytes=BAO_MILESTONE_BYTES * 8,
        expected_seeder_lid=seeder.lid_bytes,
    )
    q2 = queue.enqueue_verified_receipt(
        downloader.pubkey_bytes,
        frame,
        pack_size_bytes=BAO_MILESTONE_BYTES * 8,
        expected_seeder_lid=seeder.lid_bytes,
    )
    assert q1["receipt_frame_hex"] == q2["receipt_frame_hex"]
    assert queue.pending_count() == 1

    # Opt-out policy emits zero outbound HTTP calls
    pol_off = PolicyEngine(tmp_path / "off")
    sess = _FakeSession()
    with pytest.raises(RuntimeError, match="leaderboard_inactive"):
        queue.flush_to_endpoint(pol_off, seeder, "https://lb.example.test", session=sess)
    assert sess.calls == []

    # Active policy flushes cleanly and clears queue
    pol_on = PolicyEngine(
        tmp_path / "on",
        default_network_mode="internet_mesh",
        default_relay_mode="default",
    )
    pol_on.update_policy({"leaderboard_opt_in": True})
    summary = queue.flush_to_endpoint(pol_on, seeder, "https://lb.example.test", session=sess)
    assert summary["status"] == "ok"
    assert summary["sent"] == 1
    assert summary["accepted"] == 1
    assert summary["pending_receipts"] == 0
    assert len(sess.calls) == 1
    method, url, kw = sess.calls[0]
    assert method == "POST"
    assert url == "https://lb.example.test/v1/receipts/batch"
    assert kw["json"]["seeder_pubkey"] == seeder.pubkey_hex
    assert len(kw["json"]["receipts"]) == 1

    # Queue persists bounded state file
    assert (tmp_path / "leaderboard_receipts.json").is_file()
    assert MAX_PENDING_RECEIPTS == 4096


def test_http_standalone_auth_privacy_gate_and_toggle_persistence(tmp_path: Path) -> None:
    svc = MeshNodeService(state_dir=tmp_path, auth_enabled=True, admin_init_password="TestPassword#2026")
    try:
        # Unauthenticated calls to all /api/leaderboard/* endpoints are rejected with 401
        for method, path in [
            ("GET", "/api/leaderboard/status"),
            ("POST", "/api/leaderboard/receipt"),
            ("POST", "/api/leaderboard/receipts/flush"),
            ("POST", "/api/leaderboard/claim-sign"),
        ]:
            r = svc.dispatch_request(method, path, body_bytes=b"{}")
            assert r.status == 401, f"expected 401 for {method} {path}, got {r.status}"

        hdrs = _auth_headers(svc, "TestPassword#2026")

        # Default state: inactive, IDs hidden as null, disclosure included
        st_resp = svc.dispatch_request("GET", "/api/leaderboard/status", headers=hdrs)
        assert st_resp.status == 200
        st = json.loads(st_resp.body.decode("utf-8"))
        assert st["active"] is False
        assert st["leaderboard_opt_in"] is False
        assert st["seeder_lid"] is None
        assert st["leaderboard_pubkey"] is None
        assert st["callsign"] is None
        assert st["max_pending_receipts"] == 4096
        assert st["disclosure"]["frame_bytes"] == 140
        assert st["disclosure"]["frame_magic"] == "NSR1"
        field_names = [f["name"] for f in st["disclosure"]["collected_fields"]]
        for expected in (
            "magic",
            "seeder_lid",
            "downloader_lid",
            "pack_blake3_root",
            "verified_bytes",
            "hour_epoch",
            "sig_downloader",
            "asn_hmac",
        ):
            assert expected in field_names

        # Summary embeds leaderboard snapshot
        sum_resp = svc.dispatch_request("GET", "/api/mesh/summary", headers=hdrs)
        assert sum_resp.status == 200
        summary = json.loads(sum_resp.body.decode("utf-8"))
        assert summary["leaderboard"]["active"] is False
        assert summary["leaderboard"]["seeder_lid"] is None

        # Inactive receipt & flush return 409 LEADERBOARD_INACTIVE
        r_rec = svc.dispatch_request("POST", "/api/leaderboard/receipt", body_bytes=b"{}", headers=hdrs)
        assert r_rec.status == 409
        assert json.loads(r_rec.body.decode("utf-8"))["code"] == "LEADERBOARD_INACTIVE"

        r_flush = svc.dispatch_request("POST", "/api/leaderboard/receipts/flush", body_bytes=b"{}", headers=hdrs)
        assert r_flush.status == 409
        assert json.loads(r_flush.body.decode("utf-8"))["code"] == "LEADERBOARD_INACTIVE"

        # Enable internet_mesh + default + leaderboard_opt_in via PUT /api/mesh/config/policy
        r_pol = svc.dispatch_request(
            "PUT",
            "/api/mesh/config/policy",
            body_bytes=json.dumps(
                {
                    "network_mode": "internet_mesh",
                    "relay_mode": "default",
                    "leaderboard_opt_in": True,
                }
            ).encode("utf-8"),
            headers=hdrs,
        )
        assert r_pol.status == 200
        pol_body = json.loads(r_pol.body.decode("utf-8"))
        assert pol_body["policy"]["leaderboard_opt_in"] is True
        assert pol_body["effective_policy"]["leaderboard_active"] is True

        # Active status reveals isolated callsign/LID/pubkey distinct from node_id
        st_active = json.loads(
            svc.dispatch_request("GET", "/api/leaderboard/status", headers=hdrs).body.decode("utf-8")
        )
        assert st_active["active"] is True
        assert len(st_active["seeder_lid"]) == 24
        assert len(st_active["leaderboard_pubkey"]) == 64
        assert st_active["leaderboard_pubkey"] != svc.identity["node_id"]
        assert "-" in st_active["callsign"]

        # Valid 140 B NSR1 frame accepted via base64
        dl = LeaderboardIdentity.in_memory()
        frame = dl.sign_receipt(
            svc.leaderboard.identity.lid_bytes,
            b"\x11" * 32,
            BAO_MILESTONE_BYTES * 2,
            490_005,
        )
        r_ok = svc.dispatch_request(
            "POST",
            "/api/leaderboard/receipt",
            body_bytes=json.dumps(
                {
                    "downloader_pubkey": dl.pubkey_hex,
                    "receipt_frame_b64": base64.b64encode(frame).decode("ascii"),
                    "pack_size_bytes": BAO_MILESTONE_BYTES * 10,
                }
            ).encode("utf-8"),
            headers=hdrs,
        )
        assert r_ok.status == 200
        ok_body = json.loads(r_ok.body.decode("utf-8"))
        assert ok_body["status"] == "queued"
        assert ok_body["pending_receipts"] == 1

        # Claim sign validates handle and signs exact message
        r_bad_handle = svc.dispatch_request(
            "POST",
            "/api/leaderboard/claim-sign",
            body_bytes=json.dumps({"nonce": "n1", "handle": "x"}).encode("utf-8"),
            headers=hdrs,
        )
        assert r_bad_handle.status == 422
        assert json.loads(r_bad_handle.body.decode("utf-8"))["code"] == "INVALID_HANDLE"

        r_claim = svc.dispatch_request(
            "POST",
            "/api/leaderboard/claim-sign",
            body_bytes=json.dumps({"nonce": "n-123", "handle": "TrailOp_1"}).encode("utf-8"),
            headers=hdrs,
        )
        assert r_claim.status == 200
        claim = json.loads(r_claim.body.decode("utf-8"))
        assert verify_ed25519(
            bytes.fromhex(claim["leaderboard_pubkey"]),
            b"nosignal-claim-v1:n-123\0TrailOp_1",
            bytes.fromhex(claim["signature"]),
        )
    finally:
        svc.close()


def test_policy_forwards_leaderboard_opt_in_to_sidecar_and_mission_proxy(tmp_path: Path) -> None:
    node_srv = create_mesh_server(
        host="127.0.0.1",
        port=0,
        state_dir=tmp_path / "node-state",
        auth_enabled=False,
    )
    node_port = node_srv.server_address[1]
    node_thread = threading.Thread(target=node_srv.serve_forever, daemon=True)
    node_thread.start()

    # Attach fake sidecar client on node_srv to verify put_policy forwarding
    fake_sc = _FakeSession()
    node_srv.mesh_service.sidecar._explicit_url = "http://127.0.0.1:9999"
    node_srv.mesh_service.sidecar._session = fake_sc

    mission_srv = create_mission_server(
        host="127.0.0.1",
        port=0,
        config=MissionServerConfig(
            tiles_dir=tmp_path / "tiles",
            openmapzim_node_url=f"http://127.0.0.1:{node_port}",
        ),
    )
    mission_port = mission_srv.server_address[1]
    mission_thread = threading.Thread(target=mission_srv.serve_forever, daemon=True)
    mission_thread.start()
    try:
        # Paired mission server proxies /api/leaderboard/status
        resp = requests.get(f"http://127.0.0.1:{mission_port}/api/leaderboard/status", timeout=5.0)
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

        # Paired mission server proxies PUT /api/mesh/config/policy and node forwards leaderboard_opt_in to sidecar
        pol_resp = requests.put(
            f"http://127.0.0.1:{mission_port}/api/mesh/config/policy",
            json={"leaderboard_opt_in": True, "network_mode": "internet_mesh", "relay_mode": "default"},
            timeout=5.0,
        )
        assert pol_resp.status_code == 200
        assert pol_resp.json()["effective_policy"]["leaderboard_active"] is True
        put_calls = [c for c in fake_sc.calls if c[0] == "PUT" and c[1].endswith("/sidecar/policy")]
        assert len(put_calls) == 1
        assert put_calls[0][2]["json"]["leaderboard_opt_in"] is True
    finally:
        mission_srv.shutdown()
        mission_srv.server_close()
        node_srv.shutdown()
        node_srv.server_close()
