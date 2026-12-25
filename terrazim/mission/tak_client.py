"""TAK Server Marti Data Package & Mission API client."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote
import xml.etree.ElementTree as ET

import requests


def _parse_bool_env(val: str | None, default: bool = True) -> bool:
    if val is None or not val.strip():
        return default
    return val.strip().lower() not in ("0", "false", "no", "off")


@dataclass(frozen=True)
class TakServerConfig:
    """Connection and mTLS configuration for a TAK Server Marti endpoint."""

    base_url: str
    client_cert: str | Path | None = None
    client_key: str | Path | None = None
    ca_cert: str | Path | None = None
    verify_ssl: bool = True
    timeout: float = 60.0

    def __post_init__(self) -> None:
        normalized = self.base_url.strip().rstrip("/")
        if not normalized:
            raise ValueError("TakServerConfig.base_url must not be empty.")
        object.__setattr__(self, "base_url", normalized)

    @classmethod
    def from_env(cls) -> TakServerConfig | None:
        """Build configuration from ``TAK_SERVER_URL`` and optional mTLS env vars, or return ``None`` if unset."""
        base_url = os.environ.get("TAK_SERVER_URL", "").strip()
        if not base_url:
            return None
        return cls(
            base_url=base_url,
            client_cert=os.environ.get("TAK_CLIENT_CERT") or None,
            client_key=os.environ.get("TAK_CLIENT_KEY") or None,
            ca_cert=os.environ.get("TAK_CA_CERT") or None,
            verify_ssl=_parse_bool_env(os.environ.get("TAK_VERIFY_SSL"), default=True),
        )


class TakMartiClient:
    """Client for TAK Server Marti Data Package upload and Mission attachment."""

    def __init__(
        self,
        config: TakServerConfig,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config
        self.session = session or requests.Session()
        if config.client_cert:
            if config.client_key:
                self.session.cert = (str(config.client_cert), str(config.client_key))
            else:
                self.session.cert = str(config.client_cert)
        if config.ca_cert:
            self.session.verify = str(config.ca_cert)
        else:
            self.session.verify = bool(config.verify_ssl)

    def upload_data_package(
        self,
        zip_path: Path | str,
        creator_uid: str = "terrazim-slicer",
    ) -> str:
        """Upload a Mission Package ``.zip`` to ``/Marti/sync/missionupload`` and return its SHA-256 ``Hash``."""
        pkg = Path(zip_path)
        if not pkg.exists():
            raise FileNotFoundError(f"Mission package zip not found: {pkg}")

        url = f"{self.config.base_url}/Marti/sync/missionupload"
        params = {
            "filename": pkg.name,
            "creatorUid": creator_uid,
        }
        with open(pkg, "rb") as f:
            resp = self.session.post(
                url,
                params=params,
                files={"assetfile": (pkg.name, f, "application/zip")},
                timeout=self.config.timeout,
            )
        resp.raise_for_status()

        content_hash = ""
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                content_hash = str(
                    payload.get("Hash")
                    or payload.get("hash")
                    or (payload.get("data") or {}).get("hash")
                    or (payload.get("data") or {}).get("Hash")
                    or ""
                ).strip()
        except ValueError:
            content_hash = resp.text.strip()

        if not content_hash:
            raise ValueError(f"TAK Marti upload succeeded but no Hash was returned: {resp.text[:256]}")
        return content_hash

    def attach_to_mission(
        self,
        mission_name: str,
        content_hash: str,
        creator_uid: str = "terrazim-slicer",
    ) -> dict[str, Any]:
        """Attach an uploaded Data Package hash to a TAK Mission via ``PUT /Marti/api/missions/{name}/contents``."""
        encoded_mission = quote(mission_name, safe="")
        url = f"{self.config.base_url}/Marti/api/missions/{encoded_mission}/contents"
        resp = self.session.put(
            url,
            params={"creatorUid": creator_uid},
            json={"hashes": [content_hash]},
            timeout=self.config.timeout,
        )
        resp.raise_for_status()
        try:
            data = resp.json()
            if isinstance(data, dict):
                return data
            return {"status": "ok", "data": data}
        except ValueError:
            return {"status": "ok", "status_code": resp.status_code}

    def publish_mission_package(
        self,
        zip_path: Path | str,
        mission_name: str,
        creator_uid: str = "terrazim-slicer",
    ) -> dict[str, Any]:
        """Upload a Mission Package ``.zip`` to Marti and attach it to ``mission_name``."""
        content_hash = self.upload_data_package(zip_path, creator_uid=creator_uid)
        attach_res = self.attach_to_mission(mission_name, content_hash, creator_uid=creator_uid)
        return {
            "status": "published",
            "mission_name": mission_name,
            "hash": content_hash,
            "creator_uid": creator_uid,
            "attach_response": attach_res,
        }

    def send_cot_beacon(
        self,
        beacon: dict[str, Any],
        *,
        stale_seconds: int = 120,
    ) -> dict[str, Any]:
        """Forward an opt-in live beacon as Cursor-on-Target (CoT) XML to TAK Server."""
        cot_xml = build_cot_beacon_xml(beacon, stale_seconds=stale_seconds)
        url = f"{self.config.base_url}/Marti/api/cot"
        resp = self.session.post(
            url,
            data=cot_xml.encode("utf-8"),
            headers={"Content-Type": "application/xml; charset=utf-8"},
            timeout=self.config.timeout,
        )
        resp.raise_for_status()
        return {
            "status": "forwarded",
            "status_code": int(getattr(resp, "status_code", 200)),
            "cot_xml": cot_xml,
        }


def build_cot_beacon_xml(
    beacon: dict[str, Any],
    *,
    stale_seconds: int = 120,
    how: str = "m-g",
) -> str:
    """Build Cursor-on-Target (CoT) 2.0 XML (`<event type="a-f-G-U-C" ...>`) for an opt-in beacon."""
    lat = float(beacon["lat"])
    lon = float(beacon["lon"])
    alt_m = float(beacon.get("alt_m", 0.0))
    speed_mps = max(0.0, float(beacon.get("speed_mps", 0.0)))
    heading_deg = float(beacon.get("heading_deg", 0.0)) % 360.0
    callsign = str(beacon.get("callsign") or "TERRA-1").strip() or "TERRA-1"
    battery_pct = int(beacon.get("battery_pct", 100))

    raw_sender = beacon.get("sender_short_id")
    if isinstance(raw_sender, (list, tuple)):
        sender_hex = "".join(f"{int(b) & 0xFF:02x}" for b in raw_sender)
    elif isinstance(raw_sender, str) and raw_sender.strip():
        sender_hex = raw_sender.strip()
    else:
        sender_hex = callsign.lower().replace(" ", "-")
    uid = str(beacon.get("uid") or f"terrazim-{sender_hex}")

    ts_ms = beacon.get("timestamp_ms")
    if ts_ms is not None:
        now_dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=timezone.utc)
    else:
        now_dt = datetime.now(timezone.utc)
    stale_dt = now_dt + timedelta(seconds=max(10, int(stale_seconds)))
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ"
    time_s = now_dt.strftime(fmt)
    stale_s = stale_dt.strftime(fmt)

    event = ET.Element(
        "event",
        {
            "version": "2.0",
            "uid": uid,
            "type": "a-f-G-U-C",
            "how": how,
            "time": time_s,
            "start": time_s,
            "stale": stale_s,
        },
    )
    ET.SubElement(
        event,
        "point",
        {
            "lat": f"{lat:.6f}",
            "lon": f"{lon:.6f}",
            "hae": f"{alt_m:.1f}",
            "ce": "10.0",
            "le": "15.0",
        },
    )
    detail = ET.SubElement(event, "detail")
    ET.SubElement(detail, "contact", {"callsign": callsign})
    ET.SubElement(detail, "track", {"speed": f"{speed_mps:.2f}", "course": f"{heading_deg:.1f}"})
    ET.SubElement(detail, "status", {"battery": str(max(0, min(100, battery_pct)))})
    ET.SubElement(detail, "__group", {"name": "Cyan", "role": "Team Member"})
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(event, encoding="unicode")


def forward_cot_beacon(
    beacon: dict[str, Any],
    *,
    tak_config: TakServerConfig | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any] | None:
    """Best-effort CoT forwarding when `TAK_SERVER_URL` (or explicit `tak_config`) is configured."""
    cfg = tak_config or TakServerConfig.from_env()
    if cfg is None:
        return None
    client = TakMartiClient(cfg, session=session)
    return client.send_cot_beacon(beacon)

