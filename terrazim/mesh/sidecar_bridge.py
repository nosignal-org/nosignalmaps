"""HTTP bridge between Python `openmapzim-node` and Rust `openmapzim-iroh` sidecar (`M8` / `M10`)."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any

import requests

logger = logging.getLogger(__name__)


def resolve_sidecar_url(explicit_url: str | None = None) -> str | None:
    """Resolve `OPENMAPZIM_IROH_SIDECAR_URL` from explicit argument or environment."""
    raw = explicit_url if explicit_url is not None else os.environ.get("OPENMAPZIM_IROH_SIDECAR_URL", "")
    cleaned = str(raw or "").strip().rstrip("/")
    return cleaned or None


class SidecarClient:
    """Graceful HTTP client for the optional Rust `openmapzim-iroh` sidecar."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = 2.0,
        session: Any | None = None,
        auth_token_provider: Callable[[], str | None] | None = None,
    ) -> None:
        self._explicit_url = base_url
        self.timeout = float(timeout)
        self._session = session or requests
        self._auth_token_provider = auth_token_provider

    def _auth_headers(self) -> dict[str, str]:
        if self._auth_token_provider is None:
            return {}
        try:
            tok = self._auth_token_provider()
        except Exception:
            return {}
        if tok and isinstance(tok, str):
            cleaned = tok.strip()
            if cleaned:
                return {"Authorization": f"Bearer {cleaned}"}
        return {}

    @property
    def base_url(self) -> str | None:
        return resolve_sidecar_url(self._explicit_url)

    def _get_json(self, path: str, *, timeout: float | None = None) -> dict[str, Any] | None:
        url = self.base_url
        if not url:
            return None
        try:
            hdrs = self._auth_headers()
            kwargs: dict[str, Any] = {"timeout": timeout or self.timeout}
            if hdrs:
                kwargs["headers"] = hdrs
            resp = self._session.get(f"{url}{path}", **kwargs)
            if getattr(resp, "status_code", 200) >= 400:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except Exception as exc:
            logger.debug("Sidecar GET %s unavailable: %s", path, exc)
            return None

    def _post_json(
        self,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, Any]] | None:
        url = self.base_url
        if not url:
            return None
        try:
            hdrs = self._auth_headers()
            kwargs: dict[str, Any] = {
                "json": payload if payload is not None else {},
                "timeout": timeout or self.timeout,
            }
            if hdrs:
                kwargs["headers"] = hdrs
            resp = self._session.post(f"{url}{path}", **kwargs)
            status = int(getattr(resp, "status_code", 200))
            try:
                body = resp.json()
                if not isinstance(body, dict):
                    body = {"data": body}
            except Exception:
                body = {"error": getattr(resp, "text", "")}
            return status, body
        except Exception as exc:
            logger.debug("Sidecar POST %s unavailable: %s", path, exc)
            return None

    def get_health(self) -> dict[str, Any] | None:
        """Query `GET /sidecar/health` or return `None` if unset/unreachable."""
        data = self._get_json("/sidecar/health")
        if data is None:
            return None
        return {
            "status": data.get("status", "ok"),
            "site_name": data.get("site_name", "local"),
            "endpoint_id": data.get("endpoint_id"),
            "private_sync_endpoint_id": data.get("private_sync_endpoint_id"),
            "relay_mode": data.get("relay_mode"),
            "network_mode": data.get("network_mode"),
            "bwprobe_allowed": data.get("bwprobe_allowed"),
            "bwprobe_enabled": data.get("bwprobe_enabled"),
            "custom_relay_url": data.get("custom_relay_url"),
            "custom_alpn": data.get("custom_alpn"),
            "strip_private_addrs": bool(data.get("strip_private_addrs", False)),
            "active_swarms": int(data.get("active_swarms") or 0),
            "seeded_blobs_count": int(data.get("seeded_blobs_count") or 0),
            "max_storage_mib": int(data.get("max_storage_mib") or 0),
            "storage_used_bytes": int(data.get("storage_used_bytes") or 0),
        }

    def get_addr(self) -> dict[str, Any] | None:
        """Query `GET /sidecar/addr` for public `EndpointAddr` and seeded BLAKE3 blobs."""
        return self._get_json("/sidecar/addr")

    def get_bootstrap(self) -> dict[str, Any] | None:
        """Query `GET /sidecar/bootstrap` for signed zero-IP bootstrap catalog and `openmapzim://` tickets."""
        return self._get_json("/sidecar/bootstrap")

    def import_bootstrap(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Import a zero-IP bootstrap catalog or `openmapzim://` ticket via `POST /sidecar/bootstrap/import`."""
        return self._post_json("/sidecar/bootstrap/import", payload, timeout=10.0)

    def register_peer(self, endpoint_addr: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Register a peer `EndpointAddr` in sidecar lookup via `POST /sidecar/peers/register`."""
        return self._post_json("/sidecar/peers/register", {"endpoint_addr": endpoint_addr}, timeout=5.0)

    def lan_drop_offer(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Prepare a LAN Drop offer via `POST /sidecar/lan-drop/offer`."""
        return self._post_json("/sidecar/lan-drop/offer", payload, timeout=10.0)

    def lan_drop_pull(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Pull `.zim.idx` tile slices via `POST /sidecar/lan-drop/pull`."""
        return self._post_json("/sidecar/lan-drop/pull", payload, timeout=15.0)

    def private_allow_peer(self, endpoint_addr: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Allowlist a private sync peer via `POST /sidecar/private-tracks/allow-peer`."""
        return self._post_json("/sidecar/private-tracks/allow-peer", {"endpoint_addr": endpoint_addr}, timeout=5.0)

    def private_doc_create(self, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]] | None:
        """Create a private `iroh-docs` replica via `POST /sidecar/private-tracks/doc/create`."""
        return self._post_json("/sidecar/private-tracks/doc/create", payload or {}, timeout=10.0)

    def private_doc_join(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Join an invite-only `iroh-docs` replica via `POST /sidecar/private-tracks/doc/join`."""
        return self._post_json("/sidecar/private-tracks/doc/join", payload, timeout=10.0)

    def get_metrics(self) -> dict[str, Any] | None:
        """Query `GET /sidecar/metrics` for live QUIC counters, LEDBAT RTT, peers, and budget."""
        return self._get_json("/sidecar/metrics")

    def get_swarm(self) -> dict[str, Any] | None:
        """Query `GET /sidecar/swarm` matching `rust/openmapzim-iroh/src/swarm.rs::SwarmTelemetry`."""
        data = self._get_json("/sidecar/swarm")
        if data is None:
            return None
        return {
            "piece_rarity_distribution": dict(data.get("piece_rarity_distribution") or {}),
            "origin_upload_ratio": float(data.get("origin_upload_ratio") or 0.0),
            "endgame_duplicate_bytes": int(data.get("endgame_duplicate_bytes") or 0),
            "peer_backoff_scores": dict(data.get("peer_backoff_scores") or {}),
            "custom_relay_url": data.get("custom_relay_url"),
            "custom_alpn": data.get("custom_alpn"),
            "active_swarms": int(data.get("active_swarms") or 0),
        }

    def import_dir(self) -> tuple[int, dict[str, Any]] | None:
        """Trigger `POST /sidecar/blobs/import-dir` to re-scan downloads into BAO BlobStore."""
        return self._post_json("/sidecar/blobs/import-dir", {}, timeout=30.0)

    def start_sync_pull(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Start an async swarm/range pull via `POST /sidecar/sync/pull`."""
        return self._post_json("/sidecar/sync/pull", payload, timeout=10.0)

    def get_sync_jobs(self) -> dict[str, Any] | None:
        """Query `GET /sidecar/sync/jobs` for running/completed/failed pull jobs."""
        return self._get_json("/sidecar/sync/jobs")

    def run_bwprobe(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Execute a real QUIC `/openmapzim/bwprobe/1` probe via `POST /sidecar/bwprobe/run`."""
        return self._post_json("/sidecar/bwprobe/run", payload, timeout=12.0)

    def put_policy(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Sync policy/limits/quotas/schedules via `PUT /sidecar/policy`.

        Returns `(status_code, json_body)` when sidecar responded, or `None` when unset/unreachable.
        """
        url = self.base_url
        if not url:
            return None
        try:
            hdrs = self._auth_headers()
            kwargs: dict[str, Any] = {"json": payload, "timeout": self.timeout}
            if hdrs:
                kwargs["headers"] = hdrs
            resp = self._session.put(f"{url}/sidecar/policy", **kwargs)
            status = int(getattr(resp, "status_code", 200))
            try:
                body = resp.json()
                if not isinstance(body, dict):
                    body = {"data": body}
            except Exception:
                body = {"error": getattr(resp, "text", "")}
            return status, body
        except Exception as exc:
            logger.debug("Sidecar PUT /sidecar/policy unavailable: %s", exc)
            return None

    def get_private_tracks_outbox(self) -> dict[str, Any] | None:
        """Query `GET /sidecar/private-tracks/outbox` for synced TrackSegments and LiveBeacons."""
        data = self._get_json("/sidecar/private-tracks/outbox")
        if data is None:
            return None
        return {
            "private_sync_endpoint_id": data.get("private_sync_endpoint_id"),
            "tracks": list(data.get("tracks") or []),
            "beacons": list(data.get("beacons") or []),
        }

    def post_private_tracks_ingest(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Forward a segment/beacon to `POST /sidecar/private-tracks/ingest`."""
        return self._post_json("/sidecar/private-tracks/ingest", payload)

    def get_leaderboard_status(self) -> dict[str, Any] | None:
        """Query `GET /api/leaderboard/status` on the sidecar."""
        return self._get_json("/api/leaderboard/status")

    def post_leaderboard_receipt(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Submit a verified 140 B NSR1 receipt to `POST /api/leaderboard/receipt`."""
        return self._post_json("/api/leaderboard/receipt", payload, timeout=10.0)

    def post_leaderboard_flush(self, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]] | None:
        """Flush queued leaderboard receipts via `POST /api/leaderboard/receipts/flush`."""
        return self._post_json("/api/leaderboard/receipts/flush", payload or {}, timeout=20.0)

    def post_leaderboard_claim_sign(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """Sign a handle-claim challenge via `POST /api/leaderboard/claim-sign`."""
        return self._post_json("/api/leaderboard/claim-sign", payload, timeout=10.0)
