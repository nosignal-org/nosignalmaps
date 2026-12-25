"""Tests for authenticated Node -> Sidecar bridge and admin_auth.json sync."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from terrazim.mesh.auth import AUTH_CONFIG_FILENAME, AuthManager
from terrazim.mesh.node import MeshNodeService
from terrazim.mesh.sidecar_bridge import SidecarClient


def test_auth_manager_mint_service_token_and_sync_iroh(tmp_path: Path) -> None:
    state_dir = tmp_path / "mesh-state"
    iroh_dir = state_dir / "iroh"
    iroh_dir.mkdir(parents=True)

    disabled = AuthManager(state_dir, enabled=False)
    assert disabled.mint_service_token() is None

    mgr = AuthManager(state_dir, enabled=True, iterations=1_000)
    tok = mgr.mint_service_token()
    assert isinstance(tok, str) and tok.startswith("v1.")
    assert mgr.verify_token(tok) is True

    # Must mirror admin_auth.json into state_dir/iroh/admin_auth.json.
    node_auth = json.loads((state_dir / AUTH_CONFIG_FILENAME).read_text(encoding="utf-8"))
    iroh_auth = json.loads((iroh_dir / AUTH_CONFIG_FILENAME).read_text(encoding="utf-8"))
    assert iroh_auth == node_auth

    # Password rotation must keep iroh/admin_auth.json synchronized.
    old_secret = iroh_auth["session_secret_hex"]
    st, body, _ = mgr.change_password(
        {
            "current_password": mgr.bootstrap_password or "",
            "new_password": "RotatedStrongPassword!42",
        }
    )
    assert st == 200 and body["must_change_password"] is False
    iroh_auth_after = json.loads((iroh_dir / AUTH_CONFIG_FILENAME).read_text(encoding="utf-8"))
    assert iroh_auth_after["session_secret_hex"] != old_secret
    assert iroh_auth_after["must_change_password"] is False

    # Existing state_dir where iroh/admin_auth.json is stale gets re-synced on open.
    (iroh_dir / AUTH_CONFIG_FILENAME).write_text('{"stale": true}\n', encoding="utf-8")
    AuthManager(state_dir, enabled=True, iterations=1_000)
    iroh_auth_reloaded = json.loads((iroh_dir / AUTH_CONFIG_FILENAME).read_text(encoding="utf-8"))
    assert iroh_auth_reloaded == iroh_auth_after


def test_sidecar_client_bearer_headers_and_backcompat() -> None:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"status": "ok"}

    # With auth_token_provider: Authorization header attached on GET, POST, and PUT.
    sess_auth = MagicMock()
    sess_auth.get.return_value = resp
    sess_auth.post.return_value = resp
    sess_auth.put.return_value = resp
    client_auth = SidecarClient(
        "http://127.0.0.1:8094",
        session=sess_auth,
        auth_token_provider=lambda: "v1.9999999999.abc.def",
    )
    assert client_auth.get_metrics() == {"status": "ok"}
    assert client_auth.import_dir() == (200, {"status": "ok"})
    assert client_auth.put_policy({"relay_mode": "default"}) == (200, {"status": "ok"})

    expected = {"Authorization": "Bearer v1.9999999999.abc.def"}
    assert sess_auth.get.call_args.kwargs["headers"] == expected
    assert sess_auth.post.call_args.kwargs["headers"] == expected
    assert sess_auth.put.call_args.kwargs["headers"] == expected

    # Without auth_token_provider: headers kwarg omitted for backwards compatibility.
    sess_plain = MagicMock()
    sess_plain.get.return_value = resp
    sess_plain.post.return_value = resp
    sess_plain.put.return_value = resp
    client_plain = SidecarClient("http://127.0.0.1:8094", session=sess_plain)
    assert client_plain.get_metrics() == {"status": "ok"}
    assert client_plain.import_dir() == (200, {"status": "ok"} )
    assert client_plain.put_policy({"relay_mode": "default"}) == (200, {"status": "ok"})
    assert "headers" not in sess_plain.get.call_args.kwargs
    assert "headers" not in sess_plain.post.call_args.kwargs
    assert "headers" not in sess_plain.put.call_args.kwargs


def test_mesh_node_service_wires_auth_token_provider_to_sidecar(tmp_path: Path) -> None:
    svc = MeshNodeService(
        state_dir=tmp_path / "state",
        downloads_dir=tmp_path / "downloads",
        sidecar_url="http://127.0.0.1:8094",
        auth_enabled=True,
    )
    try:
        tok = svc.sidecar._auth_headers().get("Authorization", "")
        assert tok.startswith("Bearer v1.")
        assert svc.auth.verify_token(tok.removeprefix("Bearer ")) is True
    finally:
        svc.close()
