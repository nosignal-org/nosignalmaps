#!/usr/bin/env python3
"""Offline Release Signing CLI for NoSignalMaps dynamic seed bootstrap & spatial catalogs.

Pure Python stdlib (zero third-party dependencies). Reuses the RFC 8032 Ed25519 curve
constants and strict verifier from `terrazim.mesh.auth`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sys
from typing import Any
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from terrazim.mesh.auth import (  # noqa: E402
    _ED25519_B,
    _ED25519_L,
    _ed25519_scalar_mul,
    verify_ed25519,
)
from terrazim.mesh.outboard_verify import (  # noqa: E402
    BAO_CHUNK_GROUP_BYTES,
    OutboardVerificationError,
    default_outboard_path,
    generate_outboard_file,
    verify_archive_outboard_pair,
)

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
HEX128_RE = re.compile(r"^[0-9a-f]{128}$")
SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?$")
FORBIDDEN_MIRROR_SUFFIXES = (".r2.cloudflarestorage.com", ".r2.dev")
_TRANSFER_POLICY_INT_FIELDS = (
    "p2p_piece_size_bytes",
    "wan_max_per_peer_inflight",
    "lan_max_per_peer_inflight",
    "lan_max_rtt_ms",
    "r2_range_chunk_bytes",
    "r2_max_concurrent_streams",
    "stall_timeout_s",
)
_TRANSFER_POLICY_BOOL_FIELDS = (
    "lan_prefer_http_range",
    "hybrid_r2_webseed_enabled",
    "allow_r2_for_metered",
)
_CLIENT_VERSION_TARGETS = ("mesh_node", "map_ios", "map_android")


def _load_json_arg(raw: str, label: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("@"):
        content = Path(text[1:]).expanduser().read_text(encoding="utf-8")
    else:
        content = text
    loaded = json.loads(content)
    if not isinstance(loaded, dict):
        raise ValueError(f"{label} must be a JSON object")
    return loaded


def _validate_transfer_policy(policy: Any) -> None:
    if not isinstance(policy, dict):
        raise ValueError("transfer_policy must be an object")
    for field in _TRANSFER_POLICY_INT_FIELDS:
        if field in policy:
            val = policy[field]
            if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                raise ValueError(f"transfer_policy.{field} must be a non-negative integer: {val!r}")
    for field in _TRANSFER_POLICY_BOOL_FIELDS:
        if field in policy:
            val = policy[field]
            if not isinstance(val, bool):
                raise ValueError(f"transfer_policy.{field} must be a boolean: {val!r}")


def _validate_client_versions(versions: Any) -> None:
    if not isinstance(versions, dict):
        raise ValueError("client_versions must be an object")
    for target in _CLIENT_VERSION_TARGETS:
        if target not in versions or versions[target] is None:
            continue
        entry = versions[target]
        if not isinstance(entry, dict):
            raise ValueError(f"client_versions.{target} must be an object")
        for field in ("latest", "min_recommended", "min_seed_gate"):
            val = entry.get(field)
            if not isinstance(val, str) or not SEMVER_RE.match(val.strip()):
                raise ValueError(f"client_versions.{target}.{field} must be valid SemVer: {val!r}")
        for url_field in ("release_url", "manifest_url"):
            raw_url = entry.get(url_field)
            if raw_url is not None and str(raw_url).strip():
                _validate_non_private_r2_url(str(raw_url), f"client_versions.{target}.{url_field}")


# ---------------------------------------------------------------------------
# Pure-stdlib RFC 8032 Ed25519 signing helpers
# ---------------------------------------------------------------------------

def _ed25519_point_compress(pt: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = pt
    p = (1 << 255) - 19
    zi = pow(z, p - 2, p)
    xp = (x * zi) % p
    yp = (y * zi) % p
    val = yp | ((xp & 1) << 255)
    return val.to_bytes(32, "little")


def _ed25519_expand_seed(seed: bytes) -> tuple[int, bytes]:
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    digest = bytearray(hashlib.sha512(seed).digest())
    digest[0] &= 248
    digest[31] &= 127
    digest[31] |= 64
    scalar = int.from_bytes(digest[:32], "little")
    prefix = bytes(digest[32:])
    return scalar, prefix


def ed25519_public_from_seed(seed: bytes) -> bytes:
    scalar, _ = _ed25519_expand_seed(seed)
    return _ed25519_point_compress(_ed25519_scalar_mul(_ED25519_B, scalar))


def sign_ed25519(seed: bytes, message: bytes) -> bytes:
    scalar, prefix = _ed25519_expand_seed(seed)
    pubkey = _ed25519_point_compress(_ed25519_scalar_mul(_ED25519_B, scalar))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _ED25519_L
    r_bytes = _ed25519_point_compress(_ed25519_scalar_mul(_ED25519_B, r))
    h = int.from_bytes(hashlib.sha512(r_bytes + pubkey + message).digest(), "little") % _ED25519_L
    s = (r + h * scalar) % _ED25519_L
    return r_bytes + s.to_bytes(32, "little")


# ---------------------------------------------------------------------------
# Canonical JSON & Security Invariant Helpers
# ---------------------------------------------------------------------------

def canonical_json_bytes(obj: dict[str, Any]) -> bytes:
    body = {k: v for k, v in obj.items() if k not in ("signature_alg", "signature")}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _host_is_ip_literal(host: str | None) -> bool:
    if not host:
        return False
    stripped = host.strip("[]")
    try:
        ipaddress.ip_address(stripped)
        return True
    except ValueError:
        return False


def _validate_non_private_r2_url(raw_url: str, field_name: str) -> str:
    clean = raw_url.strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"{field_name} must be a valid https:// URL: {raw_url!r}")
    host = parsed.hostname.lower()
    if any(host == suffix.lstrip(".") or host.endswith(suffix) for suffix in FORBIDDEN_MIRROR_SUFFIXES):
        raise ValueError(f"{field_name} must not expose raw R2 endpoints ({host}); use a custom domain or Seed-Gate")
    return clean


def _validate_relay_url(raw_url: str) -> str:
    clean = raw_url.strip()
    parsed = urlparse(clean)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"relay_url must be a valid https:// URL: {raw_url!r}")
    if _host_is_ip_literal(parsed.hostname):
        raise ValueError(f"relay_url violates zero-IP invariant (IP literal host): {raw_url!r}")
    return clean


def _parse_iso_utc(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def infer_project(filename: str) -> str:
    lower = filename.lower()
    if "world_base" in lower or "basemap" in lower:
        return "basemap"
    if "viewer" in lower or "_ui_" in lower:
        return "viewer"
    if "imagery" in lower:
        return "imagery"
    if "trails" in lower:
        return "trails"
    if "marinezim" in lower or "marine" in lower:
        return "marinezim"
    if "streetzim" in lower or "streets" in lower:
        return "streetzim"
    return "terrain"


def infer_region(filename: str) -> str:
    stem = filename[:-4] if filename.lower().endswith(".zim") else filename
    for prefix in (
        "nosignal_terrain_",
        "nosignal_imagery_",
        "nosignal_trails_",
        "nosignal_basemap_",
        "nosignal_ui_",
        "openmapzim_",
        "terrazim_imagery_",
        "terrazim_trails_",
        "terrazim_",
        "streetzim_",
        "marinezim_",
    ):
        if stem.lower().startswith(prefix):
            return stem[len(prefix):]
    return stem


def infer_title(filename: str) -> str:
    if "world_base" in filename.lower():
        return "Offline World Base Map"
    region = infer_region(filename).replace("_", " ").replace("-", " ").strip()
    if not region:
        return filename
    return " ".join(p.upper() if len(p) == 2 and p.isalpha() else p[:1].upper() + p[1:] for p in region.split())


def verify_bootstrap_dict(
    payload: dict[str, Any],
    trusted_pubkeys: list[str],
    min_seq: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    if payload.get("schema") != "nosignal.bootstrap.v1":
        raise ValueError(f"Unsupported bootstrap schema: {payload.get('schema')!r}")
    if payload.get("signature_alg") != "ed25519":
        raise ValueError(f"Unsupported signature_alg: {payload.get('signature_alg')!r}")

    seq = payload.get("catalog_seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < min_seq:
        raise ValueError(f"catalog_seq ({seq!r}) must be an integer >= {min_seq}")

    expires_raw = payload.get("expires_at")
    if not isinstance(expires_raw, str):
        raise ValueError("Missing expires_at")
    current_time = now or datetime.now(timezone.utc)
    if current_time > _parse_iso_utc(expires_raw):
        raise ValueError(f"Bootstrap manifest expired at {expires_raw}")

    pubkey_hex = str(payload.get("publisher_pubkey", "")).lower()
    if not HEX64_RE.match(pubkey_hex):
        raise ValueError("publisher_pubkey must be 64 lowercase hex chars")
    normalized_trusted = [k.strip().lower() for k in trusted_pubkeys if k.strip()]
    if normalized_trusted and pubkey_hex not in normalized_trusted:
        raise ValueError("publisher_pubkey is not in trusted_pubkeys")

    sig_hex = str(payload.get("signature", "")).lower()
    if not HEX128_RE.match(sig_hex):
        raise ValueError("signature must be 128 lowercase hex chars")

    for seed in payload.get("mesh_seeds", []):
        if not isinstance(seed, dict):
            raise ValueError("mesh_seeds entries must be objects")
        eid = str(seed.get("endpoint_id", "")).lower()
        if not HEX64_RE.match(eid):
            raise ValueError(f"Invalid mesh_seeds endpoint_id: {eid!r}")
        relay = seed.get("relay_url")
        if relay is not None and str(relay).strip():
            _validate_relay_url(str(relay))

    if payload.get("catalog_url"):
        _validate_non_private_r2_url(str(payload["catalog_url"]), "catalog_url")

    seed_gate = payload.get("seed_gate")
    if seed_gate is not None:
        if not isinstance(seed_gate, dict) or not seed_gate.get("url"):
            raise ValueError("seed_gate must be an object with url")
        _validate_non_private_r2_url(str(seed_gate["url"]), "seed_gate.url")

    for mirror in payload.get("http_mirrors", []):
        if not isinstance(mirror, dict) or not mirror.get("url"):
            raise ValueError("http_mirrors entries must have url")
        _validate_non_private_r2_url(str(mirror["url"]), f"http_mirrors[{mirror.get('id')}]")

    if payload.get("transfer_policy") is not None:
        _validate_transfer_policy(payload["transfer_policy"])

    if payload.get("client_versions") is not None:
        _validate_client_versions(payload["client_versions"])

    canonical = canonical_json_bytes(payload)
    if not verify_ed25519(bytes.fromhex(pubkey_hex), canonical, bytes.fromhex(sig_hex)):
        raise ValueError("Ed25519 signature verification failed")
    return payload


# ---------------------------------------------------------------------------
# Subcommand Implementations
# ---------------------------------------------------------------------------

def cmd_keygen(args: argparse.Namespace) -> int:
    seed = secrets.token_bytes(32)
    pub = ed25519_public_from_seed(seed)
    out_path = Path(args.out).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "schema": "nosignal.release-key.v1",
        "seed_hex": seed.hex(),
        "public_key_hex": pub.hex(),
        "created_at": _format_iso_utc(datetime.now(timezone.utc)),
    }
    fd = os.open(str(out_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.chmod(out_path, 0o600)
    print(pub.hex())
    return 0


def _compute_file_blake3(path: Path) -> str | None:
    try:
        from terrazim.mesh import blake3 as tz_blake3
    except Exception:
        return None
    if hasattr(tz_blake3, "hash_file_hex"):
        return str(tz_blake3.hash_file_hex(path))
    if hasattr(tz_blake3, "blake3_file"):
        res = tz_blake3.blake3_file(path)
        return str(res[0] if isinstance(res, tuple) else res)
    return None


def cmd_build_catalog(args: argparse.Namespace) -> int:
    downloads_dir = Path(args.downloads_dir).expanduser()
    if not downloads_dir.is_dir():
        raise FileNotFoundError(f"downloads directory not found: {downloads_dir}")
    base_url = (args.base_url or "").strip().rstrip("/")
    if base_url:
        _validate_non_private_r2_url(base_url, "base_url")

    packs: list[dict[str, Any]] = []
    for zim_path in sorted(downloads_dir.glob("*.zim")):
        if not zim_path.is_file():
            continue
        filename = zim_path.name
        idx_path = downloads_dir / f"{filename}.idx"
        idx_meta: dict[str, Any] = {}
        if idx_path.is_file():
            try:
                loaded = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    idx_meta = loaded
            except json.JSONDecodeError:
                idx_meta = {}

        tiers_raw = idx_meta.get("tiers")
        tiers = sorted(tiers_raw.keys()) if isinstance(tiers_raw, dict) else (tiers_raw if isinstance(tiers_raw, list) else [])
        bounds = idx_meta.get("bounds")
        actual_disk_size = zim_path.stat().st_size
        size_bytes = idx_meta.get("size_bytes") or actual_disk_size
        rel_url = f"/downloads/{filename}"
        url = f"{base_url}/{filename}" if base_url else rel_url
        idx_url = (f"{base_url}/{filename}.idx" if base_url else f"/downloads/{filename}.idx") if idx_path.is_file() else None
        blake3_root = _compute_file_blake3(zim_path) if args.compute_blake3 else None

        ob_path = default_outboard_path(zim_path)
        require_ob = bool(getattr(args, "require_outboard", False))
        auto_gen_ob = bool(getattr(args, "auto_generate_outboard", False))
        allow_missing_ob = bool(getattr(args, "allow_missing_outboard", False))
        must_have_ob = require_ob or (actual_disk_size > BAO_CHUNK_GROUP_BYTES and not allow_missing_ob)

        if auto_gen_ob and not ob_path.is_file():
            generate_outboard_file(zim_path, ob_path)

        outboard_url: str | None = None
        outboard_size_bytes: int | None = None
        if ob_path.is_file():
            ob_report = verify_archive_outboard_pair(
                zim_path,
                ob_path,
                expected_blake3_root=blake3_root,
                require_file_for_small=True,
            )
            outboard_url = f"{base_url}/{filename}.outboard" if base_url else f"/downloads/{filename}.outboard"
            outboard_size_bytes = int(ob_report["actual_outboard_bytes"])
            if blake3_root is None and args.compute_blake3:
                blake3_root = str(ob_report["blake3_root"])
        elif must_have_ob:
            raise OutboardVerificationError(
                "missing_outboard",
                f"Catalog preflight rejected '{filename}' ({actual_disk_size} bytes): "
                f"missing required sibling '{ob_path.name}' (pass --auto-generate-outboard to generate)",
            )

        pack: dict[str, Any] = {
            "filename": filename,
            "title": str(idx_meta.get("title") or infer_title(filename)),
            "region": str(idx_meta.get("region") or infer_region(filename)),
            "project": infer_project(filename),
            "url": url,
            "size_bytes": int(size_bytes),
            "tiers": tiers,
        }
        if idx_url:
            pack["idx_url"] = idx_url
        if outboard_url is not None:
            pack["outboard_url"] = outboard_url
            pack["outboard_size_bytes"] = outboard_size_bytes
        if isinstance(bounds, list) and len(bounds) == 4:
            pack["bounds"] = [float(x) for x in bounds]
        if isinstance(idx_meta.get("tile_count"), int):
            pack["tile_count"] = idx_meta["tile_count"]
        if isinstance(idx_meta.get("sha256"), str):
            pack["sha256"] = idx_meta["sha256"]
        if blake3_root:
            pack["blake3_root"] = blake3_root
        packs.append(pack)

    catalog = {
        "schema": "nosignal.catalog.v1",
        "generated_at": _format_iso_utc(datetime.now(timezone.utc)),
        "packs": packs,
    }
    out_path = Path(args.out).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {len(packs)} packs to {out_path}")
    return 0


def _parse_mesh_seed(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if "@" in text:
        eid, relay = text.split("@", 1)
        eid = eid.strip().lower()
        relay = _validate_relay_url(relay)
    else:
        eid = text.lower()
        relay = None
    if not HEX64_RE.match(eid):
        raise ValueError(f"mesh-seed endpoint_id must be 64 lowercase hex chars: {eid!r}")
    entry: dict[str, Any] = {"endpoint_id": eid, "role": "seed"}
    if relay:
        entry["relay_url"] = relay
    return entry


def _parse_http_mirror(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if "=" not in text:
        raise ValueError(f"http-mirror must use format id=url[@priority]: {raw!r}")
    mirror_id, rest = text.split("=", 1)
    mirror_id = mirror_id.strip()
    priority = 20
    if "@" in rest:
        url_part, prio_part = rest.rsplit("@", 1)
        priority = int(prio_part.strip())
    else:
        url_part = rest
    clean_url = _validate_non_private_r2_url(url_part, f"http-mirror[{mirror_id}]")
    return {
        "id": mirror_id,
        "label": mirror_id.replace("-", " ").title(),
        "url": clean_url,
        "priority": priority,
    }


def cmd_sign_bootstrap(args: argparse.Namespace) -> int:
    key_data = json.loads(Path(args.key).expanduser().read_text(encoding="utf-8"))
    seed = bytes.fromhex(key_data["seed_hex"])
    pubkey = ed25519_public_from_seed(seed).hex()

    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=int(args.expires_days))

    mesh_seeds = [_parse_mesh_seed(s) for s in (args.mesh_seed or [])]
    http_mirrors = sorted([_parse_http_mirror(m) for m in (args.http_mirror or [])], key=lambda x: (x["priority"], x["id"]))

    payload: dict[str, Any] = {
        "schema": "nosignal.bootstrap.v1",
        "channel": args.channel,
        "catalog_seq": int(args.seq),
        "issued_at": _format_iso_utc(now),
        "expires_at": _format_iso_utc(expires),
        "mesh_seeds": mesh_seeds,
        "http_mirrors": http_mirrors,
        "publisher_pubkey": pubkey,
    }
    if args.catalog_url:
        payload["catalog_url"] = _validate_non_private_r2_url(args.catalog_url, "catalog_url")
    if args.seed_gate_url:
        payload["seed_gate"] = {
            "url": _validate_non_private_r2_url(args.seed_gate_url, "seed_gate.url"),
            "requires_token": bool(args.seed_gate_requires_token),
        }
    if args.transfer_policy_json:
        tp = _load_json_arg(args.transfer_policy_json, "transfer_policy")
        _validate_transfer_policy(tp)
        payload["transfer_policy"] = tp
    if args.client_versions_json:
        cv = _load_json_arg(args.client_versions_json, "client_versions")
        _validate_client_versions(cv)
        payload["client_versions"] = cv

    canonical = canonical_json_bytes(payload)
    sig_hex = sign_ed25519(seed, canonical).hex()
    signed = {
        **payload,
        "signature_alg": "ed25519",
        "signature": sig_hex,
    }
    verify_bootstrap_dict(signed, [pubkey], min_seq=int(args.seq), now=now)

    out_path = Path(args.out).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(signed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Signed {args.channel} bootstrap seq={args.seq} -> {out_path} (pubkey={pubkey[:16]}...)")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    data = json.loads(Path(args.bootstrap).expanduser().read_text(encoding="utf-8"))
    verified = verify_bootstrap_dict(data, [args.pubkey], min_seq=int(args.min_seq))
    print(
        f"VALID nosignal.bootstrap.v1 channel={verified['channel']} seq={verified['catalog_seq']} "
        f"seeds={len(verified.get('mesh_seeds', []))} mirrors={len(verified.get('http_mirrors', []))} "
        f"seed_gate={'on' if verified.get('seed_gate') else 'off'}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sign and verify NoSignalMaps dynamic seed bootstrap manifests.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_key = sub.add_parser("keygen", help="Generate an offline Ed25519 Release Signing keypair")
    p_key.add_argument("--out", required=True, help="Output JSON key file path (written chmod 600)")
    p_key.set_defaults(func=cmd_keygen)

    p_cat = sub.add_parser("build-catalog", help="Build spatial catalog.json from .zim + .zim.idx + .zim.outboard files")
    p_cat.add_argument("--downloads-dir", required=True)
    p_cat.add_argument("--out", required=True)
    p_cat.add_argument("--base-url", default="", help="Optional public HTTPS custom domain base URL (no raw R2 URLs)")
    p_cat.add_argument("--compute-blake3", action="store_true")
    p_cat.add_argument("--require-outboard", action="store_true", help="Require verified sibling .outboard even for <= 16 KiB packs")
    p_cat.add_argument("--auto-generate-outboard", action="store_true", help="Generate verified 16 KiB Bao .outboard when missing")
    p_cat.add_argument("--allow-missing-outboard", action="store_true", help="Bypass mandatory .outboard check on > 16 KiB packs")
    p_cat.set_defaults(func=cmd_build_catalog)

    p_sign = sub.add_parser("sign-bootstrap", help="Create an Ed25519-signed nosignal.bootstrap.v1 manifest")
    p_sign.add_argument("--key", required=True)
    p_sign.add_argument("--seq", required=True, type=int)
    p_sign.add_argument("--out", required=True)
    p_sign.add_argument("--channel", choices=("prod", "beta"), default="prod")
    p_sign.add_argument("--expires-days", type=int, default=30)
    p_sign.add_argument("--catalog-url", default="")
    p_sign.add_argument("--mesh-seed", action="append", default=[], help="endpoint_id[@https://relay.example.org]")
    p_sign.add_argument("--seed-gate-url", default="")
    p_sign.add_argument("--seed-gate-requires-token", action="store_true")
    p_sign.add_argument("--http-mirror", action="append", default=[], help="id=https://mirror.example.org[@priority]")
    p_sign.add_argument("--transfer-policy-json", default="", help="Inline JSON or @file for transfer_policy")
    p_sign.add_argument("--client-versions-json", default="", help="Inline JSON or @file for client_versions")
    p_sign.set_defaults(func=cmd_sign_bootstrap)

    p_ver = sub.add_parser("verify", help="Verify a signed bootstrap.json manifest")
    p_ver.add_argument("--bootstrap", required=True)
    p_ver.add_argument("--pubkey", required=True)
    p_ver.add_argument("--min-seq", type=int, default=0)
    p_ver.set_defaults(func=cmd_verify)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
