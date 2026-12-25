"""Private track auto-archiving (`.gpx` / `.kml`) under `<state_dir>/private-tracks/`."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
from typing import Any
import xml.etree.ElementTree as ET

from terrazim.mesh.policy import atomic_write_json

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _safe_slug(raw: str, fallback: str = "track") -> str:
    cleaned = _SAFE_ID_RE.sub("_", (raw or "").strip()).strip("._-")
    return cleaned[:80] or fallback


def _iso_from_ms(ts_ms: int | float | None) -> str:
    if ts_ms is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _date_dir_from_ms(ts_ms: int | float | None) -> str:
    if ts_ms is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")
    dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%d")


def render_segment_gpx(segment: dict[str, Any]) -> str:
    """Render a `TrackSegment` dict as GPX 1.1 XML (or return provided valid `gpx_xml`)."""
    raw_gpx = segment.get("gpx_xml")
    if isinstance(raw_gpx, str) and "<gpx" in raw_gpx and "<trkpt" in raw_gpx:
        return raw_gpx

    name = str(segment.get("name") or segment.get("track_id") or "Personal Track")
    points = segment.get("points") or []

    gpx = ET.Element(
        "gpx",
        {
            "version": "1.1",
            "creator": "TerraZIM Private Sync",
            "xmlns": "http://www.topografix.com/GPX/1/1",
        },
    )
    meta = ET.SubElement(gpx, "metadata")
    ET.SubElement(meta, "name").text = name
    ET.SubElement(meta, "time").text = _iso_from_ms(segment.get("recorded_at_ms"))

    trk = ET.SubElement(gpx, "trk")
    ET.SubElement(trk, "name").text = name
    trkseg = ET.SubElement(trk, "trkseg")
    for pt in points:
        if not isinstance(pt, dict):
            continue
        lat = float(pt["lat"])
        lon = float(pt["lon"])
        trkpt = ET.SubElement(trkseg, "trkpt", {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}"})
        if pt.get("ele_m") is not None:
            ET.SubElement(trkpt, "ele").text = f"{float(pt['ele_m']):.2f}"
        if pt.get("timestamp_ms") is not None:
            ET.SubElement(trkpt, "time").text = _iso_from_ms(pt["timestamp_ms"])
        if pt.get("grade_pct") is not None:
            ext = ET.SubElement(trkpt, "extensions")
            ET.SubElement(ext, "grade_pct").text = f"{float(pt['grade_pct']):.2f}"

    ET.indent(gpx, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(gpx, encoding="unicode") + "\n"


def render_segment_kml(segment: dict[str, Any]) -> str:
    """Render a `TrackSegment` dict as OGC KML 2.2 XML."""
    name = str(segment.get("name") or segment.get("track_id") or "Personal Track")
    points = segment.get("points") or []

    kml = ET.Element("kml", {"xmlns": "http://www.opengis.net/kml/2.2"})
    doc = ET.SubElement(kml, "Document")
    ET.SubElement(doc, "name").text = name

    pm = ET.SubElement(doc, "Placemark")
    ET.SubElement(pm, "name").text = name
    ET.SubElement(pm, "description").text = (
        f"track_id={segment.get('track_id', '')} seq={segment.get('seq', 0)} points={len(points)}"
    )
    ls = ET.SubElement(pm, "LineString")
    ET.SubElement(ls, "tessellate").text = "1"
    if any(isinstance(p, dict) and p.get("ele_m") is not None for p in points):
        ET.SubElement(ls, "altitudeMode").text = "absolute"

    coord_parts: list[str] = []
    for pt in points:
        if not isinstance(pt, dict):
            continue
        lon = float(pt["lon"])
        lat = float(pt["lat"])
        ele = float(pt["ele_m"]) if pt.get("ele_m") is not None else 0.0
        coord_parts.append(f"{lon:.6f},{lat:.6f},{ele:.2f}")
    ET.SubElement(ls, "coordinates").text = " ".join(coord_parts)

    ET.indent(kml, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(kml, encoding="unicode") + "\n"


class PrivateTrackArchiver:
    """Manages dated `.gpx`/`.kml` archiving under `<state_dir>/private-tracks/`."""

    def __init__(self, state_dir: Path, lock: threading.RLock | None = None) -> None:
        self.state_dir = Path(state_dir)
        self.archive_root = self.state_dir / "private-tracks"
        self.index_path = self.archive_root / "archive_index.json"
        self.lock = lock or threading.RLock()
        self._segments: dict[str, dict[str, Any]] = {}
        self._beacons: list[dict[str, Any]] = []
        self._load_index()

    def _load_index(self) -> None:
        with self.lock:
            if self.index_path.is_file():
                try:
                    data = json.loads(self.index_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        segs = data.get("segments")
                        if isinstance(segs, dict):
                            self._segments = {str(k): dict(v) for k, v in segs.items() if isinstance(v, dict)}
                        bcs = data.get("beacons")
                        if isinstance(bcs, list):
                            self._beacons = [dict(b) for b in bcs if isinstance(b, dict)][-200:]
                except Exception:
                    pass

    def _save_index(self) -> None:
        atomic_write_json(
            self.index_path,
            {
                "schema": "terrazim.private-tracks-archive.v1",
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "segments": self._segments,
                "beacons": self._beacons[-200:],
            },
        )

    def archive_segment(self, segment: dict[str, Any]) -> dict[str, Any]:
        """Validate and archive a track segment into dated `.gpx` and `.kml` files."""
        if not isinstance(segment, dict):
            raise ValueError("Track segment must be a JSON object.")
        track_id = str(segment.get("track_id") or "").strip()
        if not track_id:
            raise ValueError("Track segment requires non-empty 'track_id'.")
        seq = int(segment.get("seq", 0))
        if seq < 0:
            raise ValueError("Track segment 'seq' must be >= 0.")
        points = segment.get("points")
        if not isinstance(points, list) or not points:
            raise ValueError("Track segment requires at least 1 point in 'points'.")
        for idx, pt in enumerate(points):
            if not isinstance(pt, dict) or "lat" not in pt or "lon" not in pt:
                raise ValueError(f"Point {idx} must contain 'lat' and 'lon'.")
            lat = float(pt["lat"])
            lon = float(pt["lon"])
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                raise ValueError(f"Point {idx} coordinates out of WGS84 range: ({lon}, {lat})")

        recorded_at_ms = segment.get("recorded_at_ms")
        date_folder = _date_dir_from_ms(recorded_at_ms)
        safe_id = _safe_slug(track_id, "track")
        stem = f"{safe_id}_seq{seq:04d}"

        target_dir = self.archive_root / date_folder
        target_dir.mkdir(parents=True, exist_ok=True)
        gpx_path = target_dir / f"{stem}.gpx"
        kml_path = target_dir / f"{stem}.kml"

        gpx_xml = render_segment_gpx(segment)
        kml_xml = render_segment_kml(segment)
        gpx_path.write_text(gpx_xml, encoding="utf-8")
        kml_path.write_text(kml_xml, encoding="utf-8")

        rec = {
            "track_id": track_id,
            "seq": seq,
            "name": str(segment.get("name") or track_id),
            "recorded_at_ms": recorded_at_ms,
            "point_count": len(points),
            "date": date_folder,
            "gpx_path": str(gpx_path.relative_to(self.state_dir)),
            "kml_path": str(kml_path.relative_to(self.state_dir)),
            "archived_at": datetime.now(timezone.utc).isoformat(),
        }
        key = f"{track_id}:{seq}"
        with self.lock:
            self._segments[key] = rec
            self._save_index()
        return rec

    def archive_beacon(self, beacon: dict[str, Any]) -> dict[str, Any]:
        """Validate and record an opt-in live breadcrumb beacon."""
        if not isinstance(beacon, dict):
            raise ValueError("Beacon must be a JSON object.")
        if "lat" not in beacon or "lon" not in beacon:
            raise ValueError("Beacon requires 'lat' and 'lon'.")
        lat = float(beacon["lat"])
        lon = float(beacon["lon"])
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError(f"Beacon coordinates out of WGS84 range: ({lon}, {lat})")

        rec = {
            "callsign": str(beacon.get("callsign") or "TERRA-1")[:32],
            "lat": lat,
            "lon": lon,
            "alt_m": float(beacon.get("alt_m", 0.0)),
            "speed_mps": float(beacon.get("speed_mps", 0.0)),
            "heading_deg": float(beacon.get("heading_deg", 0.0)),
            "battery_pct": int(beacon.get("battery_pct", 100)),
            "timestamp_ms": beacon.get("timestamp_ms"),
            "sender_short_id": beacon.get("sender_short_id"),
            "archived_at": datetime.now(timezone.utc).isoformat(),
        }
        with self.lock:
            self._beacons.append(rec)
            self._beacons = self._beacons[-200:]
            self._save_index()
        return rec

    def summary(self) -> dict[str, Any]:
        with self.lock:
            return {
                "schema": "terrazim.private-tracks-archive.v1",
                "archive_root": str(self.archive_root),
                "segment_count": len(self._segments),
                "beacon_count": len(self._beacons),
                "segments": list(self._segments.values()),
                "beacons": list(self._beacons),
            }
