"""Tests for RFC 8032 Ed25519 operator key auth, split drop-only listener, and /drop layout."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import time

import pytest
import requests

from terrazim.mesh.auth import (
    AUTH_CONFIG_FILENAME,
    SESSION_COOKIE_NAME,
    _ED25519_B,
    _ED25519_L,
    _ED25519_P,
    _ed25519_scalar_mul,
    verify_ed25519,
)
from terrazim.mesh.blake3 import blake3_hex
from terrazim.mesh.mission_drop import build_mission_manifest
from terrazim.mesh.node import MeshNodeService

REPO_ROOT = Path(__file__).resolve().parents[1]
NODE_BIN = REPO_ROOT / "rust" / "openmapzim-iroh" / "target" / "debug" / "nosignalmesh-node"


def _ed25519_point_compress(pt: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = pt
    inv_z = pow(z, _ED25519_P - 2, _ED25519_P)
    ax = (x * inv_z) % _ED25519_P
    ay = (y * inv_z) % _ED25519_P
    out = bytearray(ay.to_bytes(32, "little"))
    if ax & 1:
        out[31] |= 0x80
    return bytes(out)


def _ed25519_expand_secret(seed: bytes) -> tuple[int, bytes, bytes]:
    h = hashlib.sha512(seed).digest()
    a = bytearray(h[:32])
    a[0] &= 248
    a[31] &= 127
    a[31] |= 64
    scalar = int.from_bytes(a, "little")
    pub = _ed25519_point_compress(_ed25519_scalar_mul(_ED25519_B, scalar))
    return scalar, h[32:], pub


def _ed25519_sign(seed: bytes, message: bytes) -> tuple[bytes, bytes]:
    scalar, prefix, pub = _ed25519_expand_secret(seed)
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _ED25519_L
    r_bytes = _ed25519_point_compress(_ed25519_scalar_mul(_ED25519_B, r))
    k = int.from_bytes(hashlib.sha512(r_bytes + pub + message).digest(), "little") % _ED25519_L
    s = (r + k * scalar) % _ED25519_L
    return pub, r_bytes + s.to_bytes(32, "little")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _extract_cookie(set_cookie: str) -> str:
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie
    return set_cookie.split(";", 1)[0].strip()


def _wait_http_ok(url: str, timeout_s: float = 15.0) -> requests.Response:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            r = requests.get(url, timeout=1.0)
            if r.status_code == 200:
                return r
        except requests.RequestException as exc:
            last_err = exc
        time.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {url}: {last_err}")


def test_rfc8032_ed25519_vector_1() -> None:
    # RFC 8032 Section 7.1, TEST 1
    sk = bytes.fromhex(
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
    )
    pk = bytes.fromhex(
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    )
    sig = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )
    derived_pk, derived_sig = _ed25519_sign(sk, b"")
    assert derived_pk == pk
    assert derived_sig == sig
    assert verify_ed25519(pk, b"", sig) is True

    # Tampered signature or message fails
    bad_sig = bytearray(sig)
    bad_sig[0] ^= 0x01
    assert verify_ed25519(pk, b"", bytes(bad_sig)) is False
    assert verify_ed25519(pk, b"x", sig) is False
    assert verify_ed25519(pk[:31], b"", sig) is False
    assert verify_ed25519(pk, b"", sig[:63]) is False


def test_python_operator_key_lifecycle_replay_lockout_and_revoke(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    state = tmp_path / "state"
    downloads.mkdir()
    state.mkdir()

    # Legacy admin_auth.json without operator_keys must remain compatible.
    bootstrap_pw = "KeyAuthInit!2026"
    rotated_pw = "KeyAuthRotated!2026"
    salt = bytes.fromhex("00112233445566778899aabbccddeeff")
    digest = hashlib.pbkdf2_hmac("sha256", bootstrap_pw.encode("utf-8"), salt, 1_000)
    auth_path = state / AUTH_CONFIG_FILENAME
    auth_path.write_text(
        json.dumps(
            {
                "schema": "nosignalmesh.auth.v1",
                "username": "admin",
                "password_salt_hex": salt.hex(),
                "password_hash_hex": digest.hex(),
                "pbkdf2_iterations": 1_000,
                "must_change_password": True,
                "session_secret_hex": "aa" * 32,
                "updated_at": "2026-12-19T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    svc = MeshNodeService(
        downloads_dir=downloads,
        state_dir=state,
        auth_enabled=True,
    )
    try:
        seed = bytes([42]) * 32
        pub_bytes, _ = _ed25519_sign(seed, b"")
        pub_hex = pub_bytes.hex()

        # 1. Unauthenticated registration -> 401
        r_unauth = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/keys",
            body_bytes=json.dumps({"label": "ops-key", "public_key_hex": pub_hex}).encode("utf-8"),
        )
        assert r_unauth.status == 401

        # 2. Login with bootstrap password; must_change_password blocks /api/mesh/auth/keys with 403
        r_login = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/login",
            body_bytes=json.dumps({"username": "admin", "password": bootstrap_pw}).encode("utf-8"),
            client_ip="127.0.0.1",
        )
        assert r_login.status == 200
        boot_cookie = _extract_cookie(r_login.headers["Set-Cookie"])
        r_blocked = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/keys",
            body_bytes=json.dumps({"label": "ops-key", "public_key_hex": pub_hex}).encode("utf-8"),
            headers={"Cookie": boot_cookie},
        )
        assert r_blocked.status == 403
        assert json.loads(r_blocked.body)["code"] == "PASSWORD_CHANGE_REQUIRED"

        # 3. Rotate bootstrap password to unlock full operator session
        r_rot = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/change-password",
            body_bytes=json.dumps(
                {"current_password": bootstrap_pw, "new_password": rotated_pw}
            ).encode("utf-8"),
            headers={"Cookie": boot_cookie},
        )
        assert r_rot.status == 200
        admin_headers = {"Cookie": _extract_cookie(r_rot.headers["Set-Cookie"])}

        # 4. Register Ed25519 key -> 201 and persists with 0600 mode
        r_reg = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/keys",
            body_bytes=json.dumps({"label": "ops-key", "public_key_hex": pub_hex}).encode("utf-8"),
            headers=admin_headers,
        )
        assert r_reg.status == 201, r_reg.body
        reg = json.loads(r_reg.body)
        key_id = reg["key_id"]
        assert key_id == hashlib.sha256(pub_bytes).hexdigest()[:16]
        assert reg["label"] == "ops-key"
        assert stat.S_IMODE(auth_path.stat().st_mode) == 0o600

        # 5. List keys
        r_list = svc.dispatch_request("GET", "/api/mesh/auth/keys", headers=admin_headers)
        assert r_list.status == 200
        assert [k["key_id"] for k in json.loads(r_list.body)["keys"]] == [key_id]

        # 6. Exempt challenge + valid Ed25519 signature unlocks /api/mesh/summary
        r_chal = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/challenge",
            body_bytes=json.dumps({"key_id": key_id}).encode("utf-8"),
        )
        assert r_chal.status == 200
        chal = json.loads(r_chal.body)
        assert chal["expires_in_s"] == 60
        assert chal["message"] == f"nosignalmesh-auth-v1:{chal['nonce']}:{key_id}"

        _, sig_bytes = _ed25519_sign(seed, chal["message"].encode("utf-8"))
        r_ver = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/verify-key",
            body_bytes=json.dumps(
                {
                    "key_id": key_id,
                    "nonce": chal["nonce"],
                    "signature_hex": sig_bytes.hex(),
                }
            ).encode("utf-8"),
            client_ip="192.0.2.50",
        )
        assert r_ver.status == 200, r_ver.body
        set_cookie = r_ver.headers.get("Set-Cookie", "")
        assert "HttpOnly" in set_cookie and "SameSite=Strict" in set_cookie
        key_tok = json.loads(r_ver.body)["token"]

        r_sum = svc.dispatch_request(
            "GET",
            "/api/mesh/summary",
            headers={"Authorization": f"Bearer {key_tok}"},
        )
        assert r_sum.status == 200

        # 7. Replay of same nonce -> 401 INVALID_CHALLENGE
        r_replay = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/verify-key",
            body_bytes=json.dumps(
                {
                    "key_id": key_id,
                    "nonce": chal["nonce"],
                    "signature_hex": sig_bytes.hex(),
                }
            ).encode("utf-8"),
            client_ip="192.0.2.50",
        )
        assert r_replay.status == 401
        assert json.loads(r_replay.body)["code"] == "INVALID_CHALLENGE"

        # 8. Tampered signature -> 401 and lockout after 5 failures
        for _ in range(5):
            rc = svc.dispatch_request(
                "POST",
                "/api/mesh/auth/challenge",
                body_bytes=json.dumps({"key_id": key_id}).encode("utf-8"),
            )
            cv = json.loads(rc.body)
            _, s2 = _ed25519_sign(seed, cv["message"].encode("utf-8"))
            bad = bytearray(s2)
            bad[10] ^= 0xFF
            rv = svc.dispatch_request(
                "POST",
                "/api/mesh/auth/verify-key",
                body_bytes=json.dumps(
                    {"key_id": key_id, "nonce": cv["nonce"], "signature_hex": bytes(bad).hex()}
                ).encode("utf-8"),
                client_ip="198.51.100.77",
            )
            assert rv.status == 401
            assert json.loads(rv.body)["code"] == "INVALID_SIGNATURE"

        r_locked = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/verify-key",
            body_bytes=json.dumps(
                {"key_id": key_id, "nonce": "00", "signature_hex": "00"}
            ).encode("utf-8"),
            client_ip="198.51.100.77",
        )
        assert r_locked.status == 429
        assert json.loads(r_locked.body)["code"] == "AUTH_LOCKED"

        # 9. Revoke key -> pending challenge fails with 401, new challenge fails with 404
        rc_pending = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/challenge",
            body_bytes=json.dumps({"key_id": key_id}).encode("utf-8"),
        )
        pending_chal = json.loads(rc_pending.body)
        _, pending_sig = _ed25519_sign(seed, pending_chal["message"].encode("utf-8"))

        r_del = svc.dispatch_request(
            "DELETE",
            f"/api/mesh/auth/keys/{key_id}",
            headers=admin_headers,
        )
        assert r_del.status == 200

        r_ver_revoked = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/verify-key",
            body_bytes=json.dumps(
                {
                    "key_id": key_id,
                    "nonce": pending_chal["nonce"],
                    "signature_hex": pending_sig.hex(),
                }
            ).encode("utf-8"),
            client_ip="192.0.2.51",
        )
        assert r_ver_revoked.status == 401

        r_chal_after = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/challenge",
            body_bytes=json.dumps({"key_id": key_id}).encode("utf-8"),
        )
        assert r_chal_after.status == 404

        # 10. Captive /drop/<root> HTML exposes side-by-side desktop QR layout (184x184) & Copy URI
        pack_bytes = b"ZIM_DEMO_DATA" * 64
        (downloads / "region_demo.zim").write_bytes(pack_bytes)
        manifest = build_mission_manifest(
            mission_name="Desktop Fold Check",
            created_at="2026-12-19T00:00:00Z",
            expires_at="2099-12-31T23:59:59Z",
            aoi={"mode": "full_pack", "bounds": [-113.1, 37.1, -112.9, 37.3]},
            packs=[
                {
                    "filename": "region_demo.zim",
                    "layer": "terrain",
                    "format": "zim",
                    "blake3_root": blake3_hex(pack_bytes),
                    "size_bytes": len(pack_bytes),
                    "required": True,
                }
            ],
        )
        r_pub = svc.dispatch_request(
            "POST",
            "/api/mesh/manifests",
            body_bytes=json.dumps(manifest).encode("utf-8"),
            headers=admin_headers,
        )
        assert r_pub.status == 201
        root = json.loads(r_pub.body)["manifest_root"]
        r_drop = svc.dispatch_request("GET", f"/drop/{root}")
        assert r_drop.status == 200
        drop_html = r_drop.body.decode("utf-8")
        assert "@media (min-width:641px)" in drop_html
        assert 'class="qr-row"' in drop_html
        assert "Copy URI" in drop_html
        assert 'width="184"' in drop_html
    finally:
        svc.close()


@pytest.mark.skipif(not NODE_BIN.is_file(), reason="nosignalmesh-node binary not built")
def test_rust_split_drop_listen_isolation_and_ed25519_auth(tmp_path: Path) -> None:
    state_dir = tmp_path / "rust-state"
    downloads_dir = tmp_path / "rust-downloads"
    state_dir.mkdir()
    downloads_dir.mkdir()

    admin_port = _free_port()
    drop_port = _free_port()
    bootstrap_pw = "RustSplitInit!2026"
    rotated_pw = "RustSplitAdmin!2026"

    # Seed admin_auth.json with fast PBKDF2 iterations for debug binary test speed
    # (and omit operator_keys to verify backward compatibility on the live binary).
    salt = bytes.fromhex("11223344556677889900aabbccddeeff")
    digest = hashlib.pbkdf2_hmac("sha256", bootstrap_pw.encode("utf-8"), salt, 1_000)
    (state_dir / AUTH_CONFIG_FILENAME).write_text(
        json.dumps(
            {
                "schema": "nosignalmesh.auth.v1",
                "username": "admin",
                "password_salt_hex": salt.hex(),
                "password_hash_hex": digest.hex(),
                "pbkdf2_iterations": 1_000,
                "must_change_password": True,
                "session_secret_hex": "bb" * 32,
                "updated_at": "2026-12-19T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["NOSIGNAL_DROP_LISTEN"] = f"127.0.0.1:{drop_port}"

    proc = subprocess.Popen(
        [
            str(NODE_BIN),
            "--listen",
            f"127.0.0.1:{admin_port}",
            "--drop-listen",
            f"127.0.0.1:{drop_port}",
            "--state-dir",
            str(state_dir),
            "--downloads-dir",
            str(downloads_dir),
            "--network-mode",
            "airgapped",
            "--relay-mode",
            "disabled",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        admin_base = f"http://127.0.0.1:{admin_port}"
        drop_base = f"http://127.0.0.1:{drop_port}"

        _wait_http_ok(f"{admin_base}/api/mesh/health")
        _wait_http_ok(f"{drop_base}/api/mesh/health")

        # Drop-only listener serves /drop, /api/mesh/health, /api/mesh/addr
        assert requests.get(f"{drop_base}/drop", timeout=2.0).status_code == 200
        assert requests.get(f"{drop_base}/api/mesh/health", timeout=2.0).status_code == 200
        assert requests.get(f"{drop_base}/api/mesh/addr", timeout=2.0).status_code == 200

        # Drop-only listener blocks ALL admin/control/auth routes with 404
        for blocked in (
            "/api/mesh/config",
            "/api/mesh/summary",
            "/api/mesh/auth/status",
            "/api/mesh/auth/keys",
            "/api/mesh/files/example.zim/inspect",
            "/mesh/",
            "/metrics",
        ):
            r = requests.get(f"{drop_base}{blocked}", timeout=2.0)
            assert r.status_code == 404, f"expected 404 for GET {blocked} on drop port, got {r.status_code}"

        for blocked_post in (
            "/api/mesh/auth/login",
            "/api/mesh/auth/challenge",
            "/api/mesh/auth/verify-key",
            "/api/mesh/manifests",
        ):
            r = requests.post(f"{drop_base}{blocked_post}", json={}, timeout=2.0)
            assert r.status_code == 404, f"expected 404 for POST {blocked_post} on drop port, got {r.status_code}"

        # Admin port supports Ed25519 challenge-response auth end-to-end
        r_login = requests.post(
            f"{admin_base}/api/mesh/auth/login",
            json={"username": "admin", "password": bootstrap_pw},
            timeout=5.0,
        )
        assert r_login.status_code == 200
        old_tok = r_login.json()["token"]
        r_rot = requests.post(
            f"{admin_base}/api/mesh/auth/change-password",
            json={"current_password": bootstrap_pw, "new_password": rotated_pw},
            headers={"Authorization": f"Bearer {old_tok}"},
            timeout=5.0,
        )
        assert r_rot.status_code == 200
        admin_tok = r_rot.json()["token"]

        seed = bytes([99]) * 32
        pub_bytes, _ = _ed25519_sign(seed, b"")
        r_reg = requests.post(
            f"{admin_base}/api/mesh/auth/keys",
            json={"label": "rust-test-key", "public_key_hex": pub_bytes.hex()},
            headers={"Authorization": f"Bearer {admin_tok}"},
            timeout=5.0,
        )
        assert r_reg.status_code == 201, r_reg.text
        key_id = r_reg.json()["key_id"]

        r_chal = requests.post(
            f"{admin_base}/api/mesh/auth/challenge",
            json={"key_id": key_id},
            timeout=5.0,
        )
        assert r_chal.status_code == 200
        chal = r_chal.json()
        _, sig_bytes = _ed25519_sign(seed, chal["message"].encode("utf-8"))

        r_ver = requests.post(
            f"{admin_base}/api/mesh/auth/verify-key",
            json={"key_id": key_id, "nonce": chal["nonce"], "signature_hex": sig_bytes.hex()},
            timeout=5.0,
        )
        assert r_ver.status_code == 200, r_ver.text
        key_tok = r_ver.json()["token"]

        r_sum = requests.get(
            f"{admin_base}/api/mesh/summary",
            headers={"Authorization": f"Bearer {key_tok}"},
            timeout=5.0,
        )
        assert r_sum.status_code == 200
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
