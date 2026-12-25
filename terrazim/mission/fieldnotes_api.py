"""FieldNotes v2.0 Mission Server API & Lazy-Loaded Desktop UI Extension.

Zero bytes added to `viewer/dist/` — Desktop UI JS/CSS assets are served same-origin
from `/api/catalog/fieldnotes-ui.{js,css}` matching `/api/catalog/store-ui.{js,css}`.

Server dispatch contract (2-line wiring in `terrazim/mission/server.py`):
    - In `do_GET`:
        if handle_fieldnotes_get(self, path): return
    - In `do_POST`:
        if handle_fieldnotes_post(self, path, None): return
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from terrazim.fieldnotes.schema import (
    DOMAINS,
    FieldNoteRecord,
    NON_SOLAS_NOTICE,
    SCHEMA_V1,
    SCHEMA_V2,
    encode_geohash,
)
from terrazim.fieldnotes.security import (
    MAX_EVENT_PAYLOAD_BYTES,
    canonical_json,
    check_event_payload_size,
    clamp_observed_at,
    ed25519_verify,
    reject_personal_tracks,
    validate_safe_markdown,
    verify_event,
)

_MISSION_STATIC_DIR = Path(__file__).resolve().parent / "static"
_FIELDNOTES_UI_DIR = (_MISSION_STATIC_DIR / "fieldnotes-ui").resolve()

BUNDLE_SCHEMA_V2 = "nosignal.fieldnotes.bundle.v2"
VALID_UI_CATEGORIES = frozenset({"hazard", "water", "camp", "repeater", "trail", "marine", "note"})
SEVERITY_TO_HAZARD_LABEL = {
    1: "info",
    2: "caution",
    3: "warning",
    4: "danger",
    5: "critical",
}
_STRICT_ASSET_CSP = (
    "default-src 'self'; connect-src 'self'; script-src 'self'; "
    "style-src 'self'; img-src 'self' data: blob:; object-src 'none'"
)

_STORE_LOCK = threading.RLock()


def _resolve_store_path(handler: Any, explicit_path: Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path)
    handler_override = getattr(handler, "fieldnotes_store_path", None)
    if handler_override is not None:
        return Path(handler_override)
    server_override = getattr(getattr(handler, "server", None), "fieldnotes_store_path", None)
    if server_override is not None:
        return Path(server_override)
    env_path = os.environ.get("TERRAZIM_FIELDNOTES_STORE", "").strip()
    if env_path:
        return Path(env_path)
    return Path.home() / ".terrazim" / "fieldnotes" / "notes.json"


def _send_json_response(handler: Any, status: int, payload: dict[str, Any]) -> None:
    if hasattr(handler, "_send_json"):
        handler._send_json(status, payload)
        return
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    if hasattr(handler, "_send_cors_headers"):
        handler._send_cors_headers()
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def _send_asset_response(handler: Any, ctype: str, data: bytes) -> None:
    handler.send_response(200)
    if hasattr(handler, "_send_cors_headers"):
        handler._send_cors_headers()
    handler.send_header("Content-Type", ctype)
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Content-Security-Policy", _STRICT_ASSET_CSP)
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def _read_request_body(handler: Any, body: Any) -> Any:
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            return json.loads(body.decode("utf-8"))
        if isinstance(body, str):
            return json.loads(body)
        return body
    if hasattr(handler, "_read_json_body"):
        return handler._read_json_body()
    raw_len = handler.headers.get("Content-Length", "0") if hasattr(handler, "headers") else "0"
    length = int(raw_len)
    if length <= 0:
        raise ValueError("Empty request body; expected JSON payload.")
    if length > 5 * 1024 * 1024:
        raise ValueError("Request body exceeds 5 MiB limit.")
    raw = handler.rfile.read(length)
    return json.loads(raw.decode("utf-8"))


class FieldNotesApiStore:
    """Thread-safe local JSON persistence for verified FieldNotes v2.0 events."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load_all(self) -> list[dict[str, Any]]:
        with _STORE_LOCK:
            if not self.path.is_file():
                return []
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return []
            if isinstance(raw, dict) and isinstance(raw.get("notes"), list):
                return [n for n in raw["notes"] if isinstance(n, dict)]
            if isinstance(raw, list):
                return [n for n in raw if isinstance(n, dict)]
            return []

    def _save_all(self, notes: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
        payload = {
            "schema": SCHEMA_V2,
            "updated_at": time.time(),
            "notes": notes,
        }
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def upsert_verified_events(self, events: list[dict[str, Any]]) -> tuple[int, int, list[str]]:
        with _STORE_LOCK:
            existing = self.load_all()
            by_event_id: dict[str, dict[str, Any]] = {
                str(ev.get("event_id", "")): ev
                for ev in existing
                if isinstance(ev.get("event_id"), str) and ev.get("event_id")
            }
            accepted = 0
            duplicates = 0
            accepted_ids: list[str] = []
            for ev in events:
                eid = str(ev["event_id"])
                if eid in by_event_id:
                    duplicates += 1
                    continue
                by_event_id[eid] = ev
                accepted += 1
                accepted_ids.append(eid)
            if accepted > 0:
                ordered = sorted(
                    by_event_id.values(),
                    key=lambda n: float(n.get("observed_at", n.get("created_at", 0.0))),
                    reverse=True,
                )
                self._save_all(ordered)
            return accepted, duplicates, accepted_ids


def _verify_bundle_envelope(bundle: dict[str, Any]) -> tuple[bool, str]:
    """Verify optional Ed25519 bundle-level signature over canonical JSON."""
    has_sig = "signature" in bundle or bundle.get("schema") == BUNDLE_SCHEMA_V2
    if not has_sig:
        return True, "unsigned_list_wrapper"
    if bundle.get("signature_alg") != "ed25519":
        return False, "bundle_unsupported_signature_alg"
    pub_hex = str(bundle.get("author_pubkey", ""))
    sig_hex = str(bundle.get("signature", ""))
    if len(pub_hex) != 64 or len(sig_hex) != 128:
        return False, "bundle_invalid_crypto_field"
    try:
        pub = bytes.fromhex(pub_hex)
        sig = bytes.fromhex(sig_hex)
    except ValueError:
        return False, "bundle_non_hex_crypto_field"
    unsigned = {k: v for k, v in bundle.items() if k != "signature"}
    if not ed25519_verify(pub, canonical_json(unsigned), sig):
        return False, "bundle_invalid_signature"
    return True, "ok"


def validate_and_prepare_event(
    raw_event: Any,
    *,
    now_ts: float | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Validate one FieldNotes v2.0 event against `schema.py` & `security.py`."""
    if not isinstance(raw_event, dict):
        return False, "event_not_object", None

    # 1. Personal track exclusion & 8 KiB payload cap
    try:
        reject_personal_tracks(raw_event)
        check_event_payload_size(raw_event, max_bytes=MAX_EVENT_PAYLOAD_BYTES)
    except ValueError as exc:
        return False, str(exc), None

    # 2. Cryptographic BLAKE3 event_id + Ed25519 signature verification (before coercion!)
    ok_sig, sig_reason = verify_event(raw_event)
    if not ok_sig:
        return False, sig_reason, None

    # 3. Safe Markdown / HTML XSS rejection
    title = raw_event.get("title")
    body_md = raw_event.get("body_md", "")
    if not isinstance(title, str) or not title.strip():
        return False, "missing_title", None
    if not isinstance(body_md, str):
        return False, "invalid_body_md", None
    ok_t, t_findings = validate_safe_markdown(title)
    if not ok_t:
        return False, f"unsafe_title:{','.join(t_findings)}", None
    ok_b, b_findings = validate_safe_markdown(body_md)
    if not ok_b:
        return False, f"unsafe_body_md:{','.join(b_findings)}", None

    # 4. Schema validation via `terrazim.fieldnotes.schema.FieldNoteRecord`
    schema = raw_event.get("schema", SCHEMA_V2)
    if schema not in (SCHEMA_V1, SCHEMA_V2):
        return False, f"unsupported_schema:{schema}", None

    category = str(raw_event.get("category", "note")).strip().lower()
    if not category:
        return False, "missing_category", None

    rec_type = str(raw_event.get("record_type", "hazard" if category == "hazard" else "poi"))
    domain = str(raw_event.get("domain", "general"))
    if domain not in DOMAINS:
        return False, f"invalid_domain:{domain}", None

    try:
        lat = float(raw_event["lat"])
        lon = float(raw_event["lon"])
        observed_at = float(raw_event.get("observed_at", raw_event.get("created_at", 0.0)))
    except (KeyError, TypeError, ValueError):
        return False, "invalid_coordinates_or_timestamp", None

    attrs = dict(raw_event.get("attributes", {})) if isinstance(raw_event.get("attributes"), dict) else {}
    if rec_type == "hazard" and "severity" not in attrs and "severity" in raw_event:
        try:
            sev_int = int(raw_event["severity"])
            if sev_int in SEVERITY_TO_HAZARD_LABEL:
                attrs["severity"] = SEVERITY_TO_HAZARD_LABEL[sev_int]
        except (TypeError, ValueError):
            pass

    schema_dict: dict[str, Any] = {
        "schema": schema,
        "id": str(raw_event.get("id") or raw_event["event_id"][:16]),
        "poi_id": str(raw_event.get("poi_id") or raw_event.get("id") or raw_event["event_id"][:16]),
        "record_type": rec_type,
        "domain": domain,
        "category": category,
        "lat": lat,
        "lon": lon,
        "geohash": str(raw_event.get("geohash") or encode_geohash(lat, lon, precision=7)),
        "title": title,
        "body_md": body_md,
        "observed_at": observed_at,
        "attributes": attrs,
        "ttl_seconds": raw_event.get("ttl_seconds"),
        "license": str(raw_event.get("license", "CC0-1.0")),
        "source_feed_id": str(raw_event.get("source_feed_id", "local")),
        "trust_tier": str(raw_event.get("trust_tier", "community")),
        "author_pubkey": str(raw_event["author_pubkey"]),
        "signature_alg": str(raw_event.get("signature_alg", "ed25519")),
        "signature": str(raw_event["signature"]),
        "parent_ids": list(raw_event.get("parent_ids", [])) if isinstance(raw_event.get("parent_ids"), list) else [],
        "media": list(raw_event.get("media", [])) if isinstance(raw_event.get("media"), list) else [],
        "notice": raw_event.get("notice") or (NON_SOLAS_NOTICE if rec_type == "hazard" else None),
    }

    try:
        FieldNoteRecord.from_dict(schema_dict)
    except ValueError as exc:
        return False, f"schema_validation_failed:{exc}", None

    # 5. Clock-skew clamp (metadata fields ignored by signature verification)
    ts_now = time.time() if now_ts is None else float(now_ts)
    _, clock_skewed = clamp_observed_at(observed_at, ts_now)
    stored = dict(raw_event)
    stored["clock_skewed"] = clock_skewed
    stored["ingested_at"] = round(ts_now, 3)
    return True, "ok", stored


def handle_fieldnotes_get(
    handler: Any,
    path: str,
    *,
    store_path: Path | None = None,
) -> bool:
    """Handle FieldNotes v2.0 GET endpoints. Returns True if handled, False otherwise."""
    parsed_arg = urlparse(path)
    clean_path = parsed_arg.path

    if clean_path in ("/api/catalog/fieldnotes-ui.js", "/api/catalog/fieldnotes-ui.css"):
        fname = "fieldnotes-ui.js" if clean_path.endswith(".js") else "fieldnotes-ui.css"
        ctype = (
            "application/javascript; charset=utf-8"
            if fname.endswith(".js")
            else "text/css; charset=utf-8"
        )
        asset_path = (_FIELDNOTES_UI_DIR / fname).resolve()
        if asset_path.parent != _FIELDNOTES_UI_DIR or not asset_path.is_file():
            _send_json_response(handler, 404, {"error": f"FieldNotes UI asset not found: {fname}"})
            return True
        _send_asset_response(handler, ctype, asset_path.read_bytes())
        return True

    if clean_path == "/api/fieldnotes":
        raw_req_path = getattr(handler, "path", path) or path
        query_str = urlparse(raw_req_path).query or parsed_arg.query
        params = parse_qs(query_str)
        cat_filter = (params.get("category", [""])[0] or "").strip().lower()
        domain_filter = (params.get("domain", [""])[0] or "").strip().lower()
        q_filter = (params.get("q", [""])[0] or "").strip().lower()
        min_sev_raw = params.get("min_severity", [""])[0]
        min_sev: int | None = None
        if min_sev_raw:
            try:
                min_sev = int(min_sev_raw)
            except ValueError:
                _send_json_response(handler, 400, {"error": "min_severity must be an integer 1..5"})
                return True

        store = FieldNotesApiStore(_resolve_store_path(handler, store_path))
        notes = store.load_all()
        filtered: list[dict[str, Any]] = []
        for note in notes:
            if cat_filter and cat_filter != "all" and str(note.get("category", "")).lower() != cat_filter:
                continue
            if domain_filter and str(note.get("domain", "")).lower() != domain_filter:
                continue
            if min_sev is not None:
                try:
                    sev = int(note.get("severity", 1))
                except (TypeError, ValueError):
                    sev = 1
                if sev < min_sev:
                    continue
            if q_filter:
                hay = " ".join(
                    str(note.get(k, "")) for k in ("title", "body_md", "category", "geohash")
                ).lower()
                if q_filter not in hay:
                    continue
            filtered.append(note)

        _send_json_response(
            handler,
            200,
            {
                "schema": SCHEMA_V2,
                "count": len(filtered),
                "notes": filtered,
            },
        )
        return True

    return False


def handle_fieldnotes_post(
    handler: Any,
    path: str,
    body: Any = None,
    *,
    store_path: Path | None = None,
) -> bool:
    """Handle FieldNotes v2.0 POST endpoints. Returns True if handled, False otherwise."""
    clean_path = urlparse(path).path
    if clean_path != "/api/fieldnotes":
        return False

    try:
        payload = _read_request_body(handler, body)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _send_json_response(handler, 400, {"status": "error", "error": f"Invalid JSON body: {exc}"})
        return True

    is_single = False
    raw_events: list[Any]
    if isinstance(payload, list):
        raw_events = payload
    elif isinstance(payload, dict) and isinstance(payload.get("events"), list):
        ok_bundle, bundle_reason = _verify_bundle_envelope(payload)
        if not ok_bundle:
            _send_json_response(
                handler,
                400,
                {"status": "error", "error": bundle_reason, "rejected": [bundle_reason]},
            )
            return True
        raw_events = payload["events"]
    elif isinstance(payload, dict):
        is_single = True
        raw_events = [payload]
    else:
        _send_json_response(
            handler,
            400,
            {"status": "error", "error": "Expected a signed FieldNote event or bundle."},
        )
        return True

    if len(raw_events) > 500:
        _send_json_response(
            handler,
            400,
            {"status": "error", "error": "Too many events in a single request (max 500)."},
        )
        return True

    valid_events: list[dict[str, Any]] = []
    rejected: list[str] = []
    now_ts = time.time()
    for idx, ev in enumerate(raw_events):
        ok, reason, prepared = validate_and_prepare_event(ev, now_ts=now_ts)
        if ok and prepared is not None:
            valid_events.append(prepared)
        else:
            rejected.append(reason if is_single else f"events[{idx}]:{reason}")

    if is_single and not valid_events:
        _send_json_response(
            handler,
            400,
            {"status": "error", "error": rejected[0], "rejected": rejected},
        )
        return True

    if not valid_events and rejected:
        _send_json_response(
            handler,
            400,
            {"status": "error", "error": "All events rejected.", "rejected": rejected},
        )
        return True

    store = FieldNotesApiStore(_resolve_store_path(handler, store_path))
    accepted, duplicates, event_ids = store.upsert_verified_events(valid_events)
    status_code = 201 if accepted > 0 else 200
    _send_json_response(
        handler,
        status_code,
        {
            "status": "ok",
            "accepted": accepted,
            "duplicates": duplicates,
            "rejected": rejected,
            "event_ids": event_ids,
        },
    )
    return True
