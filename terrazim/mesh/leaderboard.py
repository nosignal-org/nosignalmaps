"""Privacy-preserving co-signed-receipt Seeder Leaderboard primitives (`nosignalmesh.leaderboard.v1`).

Pure-Python spec-exact parity with ``rust/openmapzim-iroh/src/leaderboard.rs``:
- Isolated Ed25519 identity persisted in ``<state_dir>/leaderboard_key.json``,
  strictly distinct from ``node_key.json`` and ``private_sync_key.json``.
- ``BLAKE3("nosignal-lid-v1:" || leaderboard_pubkey_32bytes)[:12]`` LID
  (24 lowercase hex) and deterministic callsign badge.
- Fixed 140-byte ``NSR1`` downloader-signed 16 KiB BAO milestone receipt frames.
- Bounded persistent receipt queue (``<state_dir>/leaderboard_receipts.json``, max 4096 entries).
- Privacy-gated HTTPS JSON batch submitter (``POST <endpoint>/v1/receipts/batch``)
  emitting zero outbound traffic whenever inactive.
- Cryptographic handle claim signing over ``"nosignal-claim-v1:" || nonce || "\\0" || handle``.
- Explicit transparency disclosure metadata describing collected and never-collected fields.
"""

from __future__ import annotations

import base64
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import secrets
import struct
import threading
from typing import Any

import requests

from terrazim.mesh.auth import (
    _ED25519_B,
    _ED25519_L,
    _ED25519_P,
    _ed25519_scalar_mul,
    verify_ed25519,
)
from terrazim.mesh.blake3 import blake3_digest
from terrazim.mesh.policy import PolicyEngine, atomic_write_json

NOSIGNAL_RECEIPT_ALPN = b"/nosignalmesh/receipt/1"
RECEIPT_MAGIC = b"NSR1"
RECEIPT_FRAME_BYTES = 140
RECEIPT_SIGNED_PREFIX_BYTES = 76
BAO_MILESTONE_BYTES = 16_384
LID_DOMAIN_PREFIX = "nosignal-lid-v1:"
CLAIM_DOMAIN_PREFIX = "nosignal-claim-v1:"
MAX_PENDING_RECEIPTS = 4096
MAX_RECEIPTS_PER_BATCH = 256
DEFAULT_RECEIPT_FLUSH_INTERVAL_S = 900
LEADERBOARD_KEY_FILENAME = "leaderboard_key.json"
LEADERBOARD_RECEIPTS_FILENAME = "leaderboard_receipts.json"

_HANDLE_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_HEX280_RE = re.compile(r"^[0-9a-fA-F]{280}$")

CALLSIGN_ADJECTIVES: tuple[str, ...] = (
    "Ridge", "Alpine", "Granite", "Timber", "Canyon", "Summit", "Beacon", "Valley",
    "Harbor", "Sierra", "Basalt", "Glacier", "Cedar", "Prairie", "Horizon", "Meadow",
)

CALLSIGN_NOUNS: tuple[str, ...] = (
    "Relay", "Beacon", "Trail", "Signal", "Anchor", "Pass", "Cairn", "Lookout",
    "Spire", "Bridge", "Compass", "Outpost", "Channel", "Crest", "Range", "Station",
)


def _ed25519_point_compress(pt: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = pt
    inv_z = pow(z, _ED25519_P - 2, _ED25519_P)
    ax = (x * inv_z) % _ED25519_P
    ay = (y * inv_z) % _ED25519_P
    encoded = bytearray(ay.to_bytes(32, "little"))
    if ax & 1:
        encoded[31] |= 0x80
    return bytes(encoded)


def _ed25519_clamp_scalar(h_first32: bytes) -> int:
    b = bytearray(h_first32)
    b[0] &= 248
    b[31] &= 127
    b[31] |= 64
    return int.from_bytes(b, "little")


def _ed25519_pubkey_from_secret(secret_bytes: bytes) -> bytes:
    if len(secret_bytes) != 32:
        raise ValueError(f"Ed25519 secret must be 32 bytes, got {len(secret_bytes)}")
    h = hashlib.sha512(secret_bytes).digest()
    a = _ed25519_clamp_scalar(h[:32])
    return _ed25519_point_compress(_ed25519_scalar_mul(_ED25519_B, a))


def ed25519_sign(secret_bytes: bytes, message: bytes) -> bytes:
    """Pure-stdlib RFC 8032 Ed25519 signature over *message*."""
    if len(secret_bytes) != 32:
        raise ValueError(f"Ed25519 secret must be 32 bytes, got {len(secret_bytes)}")
    h = hashlib.sha512(secret_bytes).digest()
    a = _ed25519_clamp_scalar(h[:32])
    prefix = h[32:]
    pubkey = _ed25519_point_compress(_ed25519_scalar_mul(_ED25519_B, a))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _ED25519_L
    r_bytes = _ed25519_point_compress(_ed25519_scalar_mul(_ED25519_B, r))
    k = int.from_bytes(hashlib.sha512(r_bytes + pubkey + message).digest(), "little") % _ED25519_L
    s = (r + k * a) % _ED25519_L
    return r_bytes + s.to_bytes(32, "little")


def is_valid_handle(handle: str) -> bool:
    return bool(_HANDLE_RE.match(handle))


def derive_lid_bytes(pubkey_bytes: bytes) -> bytes:
    """Derive 12-byte leaderboard ID: ``BLAKE3("nosignal-lid-v1:" || pubkey_32bytes)[:12]``."""
    if len(pubkey_bytes) != 32:
        raise ValueError(f"pubkey_bytes must be 32 bytes, got {len(pubkey_bytes)}")
    digest = blake3_digest(LID_DOMAIN_PREFIX.encode("utf-8") + bytes(pubkey_bytes))
    return digest[:12]


def derive_lid_hex(pubkey_bytes: bytes) -> str:
    """Derive 24-char lowercase hex leaderboard ID from a 32-byte Ed25519 public key."""
    return derive_lid_bytes(pubkey_bytes).hex()


def derive_callsign(lid_bytes: bytes) -> str:
    """Derive deterministic human-readable callsign badge (e.g. ``Ridge-Relay-7F9A``)."""
    if len(lid_bytes) != 12:
        raise ValueError(f"lid_bytes must be 12 bytes, got {len(lid_bytes)}")
    adj = CALLSIGN_ADJECTIVES[lid_bytes[0] % len(CALLSIGN_ADJECTIVES)]
    noun = CALLSIGN_NOUNS[lid_bytes[1] % len(CALLSIGN_NOUNS)]
    suffix = lid_bytes[10:12].hex().upper()
    return f"{adj}-{noun}-{suffix}"


def build_disclosure_metadata() -> dict[str, Any]:
    """Return transparency metadata detailing collected and never-collected leaderboard fields."""
    return {
        "schema": "nosignalmesh.leaderboard.v1",
        "frame_bytes": RECEIPT_FRAME_BYTES,
        "frame_magic": RECEIPT_MAGIC.decode("ascii"),
        "milestone_bytes": BAO_MILESTONE_BYTES,
        "collected_fields": [
            {"name": "magic", "bytes": 4, "description": "Fixed ASCII header 'NSR1'."},
            {
                "name": "seeder_lid",
                "bytes": 12,
                "description": "Unlinkable BLAKE3('nosignal-lid-v1:' || leaderboard_pubkey)[:12] seeder ID.",
            },
            {
                "name": "downloader_lid",
                "bytes": 12,
                "description": "Unlinkable BLAKE3('nosignal-lid-v1:' || downloader_pubkey)[:12] downloader ID.",
            },
            {
                "name": "pack_blake3_root",
                "bytes": 32,
                "description": "BLAKE3 root hash of the verified archive.",
            },
            {
                "name": "verified_bytes",
                "bytes": 8,
                "description": "Little-endian u64 verified byte milestone (positive multiple of 16,384).",
            },
            {
                "name": "hour_epoch",
                "bytes": 8,
                "description": "Coarse hourly bucket floor(unix_timestamp_s / 3600).",
            },
            {
                "name": "sig_downloader",
                "bytes": 64,
                "description": "Ed25519 signature by the downloader's isolated leaderboard keypair over frame[0..76].",
            },
            {
                "name": "asn_hmac",
                "bytes": 32,
                "description": "Daily-rotating HMAC-SHA256(HMAC(DAILY_ASN_SALT, YYYYMMDD), ASN) computed server-side for Sybil resistance.",
            },
        ],
        "never_collected": [
            "Raw IP addresses",
            "NodeId / EndpointId from node_key.json",
            "LAN or private network addresses",
            "Private tracks, beacons, or personal sync keys",
            "Email addresses, names, or physical shipping PII",
            "Any outbound leaderboard packets when opted out or in airgapped, lan_mdns, metered, or relay_mode=disabled",
        ],
    }


def _read_foreign_identity_hints(state_dir: Path) -> tuple[set[str], set[str]]:
    pub_hexes: set[str] = set()
    sec_hexes: set[str] = set()
    for fname in ("node_key.json", "private_sync_key.json"):
        p = state_dir / fname
        if not p.is_file():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        for pub_key in ("node_id", "pubkey_hex", "public_key_hex"):
            val = raw.get(pub_key)
            if isinstance(val, str) and val.strip():
                pub_hexes.add(val.strip().lower())
        sec_val = raw.get("secret_hex")
        if isinstance(sec_val, str) and sec_val.strip():
            sec_hexes.add(sec_val.strip().lower())
    return pub_hexes, sec_hexes


def _normalize_batch_endpoint_url(raw: str) -> str:
    trimmed = str(raw or "").strip().rstrip("/")
    if not trimmed:
        raise ValueError("endpoint_url must not be empty")
    if not (trimmed.startswith("http://") or trimmed.startswith("https://")):
        raise ValueError("endpoint_url must be an http(s) URL")
    if trimmed.endswith("/v1/receipts/batch"):
        return trimmed
    return f"{trimmed}/v1/receipts/batch"


@dataclass(frozen=True)
class LeaderboardIdentity:
    """Isolated Ed25519 identity used exclusively for seeder leaderboard receipts & handle claims."""

    secret_bytes: bytes
    pubkey_bytes: bytes
    pubkey_hex: str
    lid_bytes: bytes
    lid_hex: str
    callsign: str
    created_at: str

    @classmethod
    def from_secret_bytes(cls, secret_bytes: bytes, created_at: str | None = None) -> LeaderboardIdentity:
        sec = bytes(secret_bytes)
        if len(sec) != 32:
            raise ValueError(f"Ed25519 secret must be 32 bytes, got {len(sec)}")
        pub = _ed25519_pubkey_from_secret(sec)
        lid = derive_lid_bytes(pub)
        return cls(
            secret_bytes=sec,
            pubkey_bytes=pub,
            pubkey_hex=pub.hex(),
            lid_bytes=lid,
            lid_hex=lid.hex(),
            callsign=derive_callsign(lid),
            created_at=created_at or datetime.now(timezone.utc).isoformat(),
        )

    @classmethod
    def in_memory(cls) -> LeaderboardIdentity:
        return cls.from_secret_bytes(secrets.token_bytes(32))

    @classmethod
    def load_or_create(cls, state_dir: Path) -> LeaderboardIdentity:
        sdir = Path(state_dir)
        sdir.mkdir(parents=True, exist_ok=True)
        foreign_pubs, foreign_secs = _read_foreign_identity_hints(sdir)
        path = sdir / LEADERBOARD_KEY_FILENAME

        if path.is_file():
            try:
                persisted = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(persisted, dict):
                    sec_hex = str(persisted.get("secret_hex") or "").strip().lower()
                    if _HEX64_RE.match(sec_hex):
                        sec_bytes = bytes.fromhex(sec_hex)
                        created_at = str(persisted.get("created_at") or datetime.now(timezone.utc).isoformat())
                        candidate = cls.from_secret_bytes(sec_bytes, created_at=created_at)
                        if (
                            candidate.pubkey_hex not in foreign_pubs
                            and sec_hex not in foreign_secs
                        ):
                            return candidate
            except Exception:
                pass

        while True:
            sec_bytes = secrets.token_bytes(32)
            sec_hex = sec_bytes.hex()
            candidate = cls.from_secret_bytes(sec_bytes)
            if candidate.pubkey_hex in foreign_pubs or sec_hex in foreign_secs:
                continue
            atomic_write_json(
                path,
                {
                    "leaderboard_pubkey": candidate.pubkey_hex,
                    "lid": candidate.lid_hex,
                    "callsign": candidate.callsign,
                    "secret_hex": sec_hex,
                    "created_at": candidate.created_at,
                },
            )
            return candidate

    def sign_claim(self, nonce: str, handle: str) -> dict[str, str]:
        """Sign a handle-claim challenge over ``"nosignal-claim-v1:" || nonce || "\\0" || handle``."""
        msg = f"{CLAIM_DOMAIN_PREFIX}{nonce}\0{handle}".encode("utf-8")
        sig = ed25519_sign(self.secret_bytes, msg)
        return {
            "leaderboard_pubkey": self.pubkey_hex,
            "lid": self.lid_hex,
            "callsign": self.callsign,
            "nonce": nonce,
            "handle": handle,
            "signature": sig.hex(),
            "alg": "ed25519",
        }

    def sign_receipt(
        self,
        seeder_lid: bytes,
        pack_blake3_root: bytes,
        verified_bytes: int,
        hour_epoch: int,
    ) -> bytes:
        """Build and sign a 140-byte ``NSR1`` downloader milestone receipt."""
        if len(seeder_lid) != 12:
            raise ValueError(f"seeder_lid must be 12 bytes, got {len(seeder_lid)}")
        if len(pack_blake3_root) != 32:
            raise ValueError(f"pack_blake3_root must be 32 bytes, got {len(pack_blake3_root)}")
        if bytes(seeder_lid) == self.lid_bytes:
            raise ValueError("self_seeding_forbidden: seeder_lid matches downloader_lid")
        if verified_bytes <= 0 or verified_bytes % BAO_MILESTONE_BYTES != 0:
            raise ValueError(
                f"unaligned_bao_milestone: verified_bytes={verified_bytes} must be positive multiple of {BAO_MILESTONE_BYTES}"
            )
        prefix = (
            RECEIPT_MAGIC
            + bytes(seeder_lid)
            + self.lid_bytes
            + bytes(pack_blake3_root)
            + struct.pack("<QQ", int(verified_bytes), int(hour_epoch))
        )
        assert len(prefix) == RECEIPT_SIGNED_PREFIX_BYTES
        sig = ed25519_sign(self.secret_bytes, prefix)
        frame = prefix + sig
        assert len(frame) == RECEIPT_FRAME_BYTES
        return frame


@dataclass(frozen=True)
class ParsedReceiptFrame:
    """Parsed fields of a fixed 140-byte ``NSR1`` binary receipt frame."""

    seeder_lid: bytes
    downloader_lid: bytes
    pack_blake3_root: bytes
    verified_bytes: int
    hour_epoch: int
    signature: bytes

    @classmethod
    def parse(cls, frame: bytes) -> ParsedReceiptFrame:
        if len(frame) != RECEIPT_FRAME_BYTES:
            raise ValueError(f"invalid_frame: expected {RECEIPT_FRAME_BYTES} bytes, got {len(frame)}")
        if frame[:4] != RECEIPT_MAGIC:
            raise ValueError("invalid_frame_header: bad magic")
        seeder_lid = bytes(frame[4:16])
        downloader_lid = bytes(frame[16:28])
        pack_blake3_root = bytes(frame[28:60])
        verified_bytes, hour_epoch = struct.unpack("<QQ", frame[60:76])
        signature = bytes(frame[76:140])
        return cls(
            seeder_lid=seeder_lid,
            downloader_lid=downloader_lid,
            pack_blake3_root=pack_blake3_root,
            verified_bytes=verified_bytes,
            hour_epoch=hour_epoch,
            signature=signature,
        )


def verify_receipt_frame(frame: bytes, downloader_pubkey: bytes) -> ParsedReceiptFrame:
    """Verify a 140-byte ``NSR1`` receipt frame against *downloader_pubkey*."""
    if len(downloader_pubkey) != 32:
        raise ValueError("invalid_downloader_pubkey")
    parsed = ParsedReceiptFrame.parse(frame)
    if parsed.seeder_lid == parsed.downloader_lid:
        raise ValueError("self_seeding_forbidden: seeder_lid == downloader_lid")
    if parsed.verified_bytes == 0 or parsed.verified_bytes % BAO_MILESTONE_BYTES != 0:
        raise ValueError(
            f"unaligned_bao_milestone: verified_bytes={parsed.verified_bytes} is not a positive multiple of {BAO_MILESTONE_BYTES}"
        )
    expected_dl_lid = derive_lid_bytes(downloader_pubkey)
    if expected_dl_lid != parsed.downloader_lid:
        raise ValueError("downloader_lid_mismatch: downloader_lid does not match downloader_pubkey")
    if not verify_ed25519(downloader_pubkey, frame[:RECEIPT_SIGNED_PREFIX_BYTES], parsed.signature):
        raise ValueError("invalid_signature")
    return parsed


def decode_receipt_frame_str(raw: str) -> bytes:
    """Decode a 140-byte receipt frame from base64, base64url, or 280-char hex."""
    trimmed = str(raw or "").strip()
    if _HEX280_RE.match(trimmed):
        data = bytes.fromhex(trimmed)
        if len(data) == RECEIPT_FRAME_BYTES:
            return data
    if not trimmed:
        raise ValueError("empty receipt frame")
    normalized = trimmed.replace("-", "+").replace("_", "/")
    padded_len = (4 - (len(normalized) % 4)) % 4
    padded = normalized + ("=" * padded_len)
    try:
        data = base64.b64decode(padded.encode("ascii"), validate=True)
    except Exception as exc:
        raise ValueError(f"decoding base64 receipt frame: {exc}") from exc
    if len(data) != RECEIPT_FRAME_BYTES:
        raise ValueError(
            f"invalid receipt frame length: expected {RECEIPT_FRAME_BYTES}, got {len(data)}"
        )
    return data


class LeaderboardReceiptQueue:
    """Thread-safe bounded persistent queue of co-signed 140 B milestone receipts."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = Path(path) if path is not None else None
        self._lock = threading.RLock()
        self._receipts: deque[dict[str, Any]] = deque()
        self._flushed_total = 0
        self._accepted_total = 0
        self._last_flush_at: str | None = None
        if self._path is not None:
            self._load()

    @classmethod
    def open(cls, state_dir: Path) -> LeaderboardReceiptQueue:
        sdir = Path(state_dir)
        sdir.mkdir(parents=True, exist_ok=True)
        return cls(sdir / LEADERBOARD_RECEIPTS_FILENAME)

    def _load(self) -> None:
        assert self._path is not None
        if not self._path.is_file():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        items = raw.get("receipts")
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict):
                    self._receipts.append(entry)
        while len(self._receipts) > MAX_PENDING_RECEIPTS:
            self._receipts.popleft()
        self._flushed_total = max(0, int(raw.get("flushed_total") or 0))
        self._accepted_total = max(0, int(raw.get("accepted_total") or 0))
        last_flush = raw.get("last_flush_at")
        self._last_flush_at = str(last_flush) if isinstance(last_flush, str) and last_flush else None

    def _persist_locked(self) -> None:
        if self._path is None:
            return
        atomic_write_json(
            self._path,
            {
                "receipts": list(self._receipts),
                "flushed_total": self._flushed_total,
                "accepted_total": self._accepted_total,
                "last_flush_at": self._last_flush_at,
            },
        )

    def pending_count(self) -> int:
        with self._lock:
            return len(self._receipts)

    def flushed_total(self) -> int:
        with self._lock:
            return self._flushed_total

    def accepted_total(self) -> int:
        with self._lock:
            return self._accepted_total

    def last_flush_at(self) -> str | None:
        with self._lock:
            return self._last_flush_at

    def list_pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._receipts]

    def enqueue_verified_receipt(
        self,
        downloader_pubkey: bytes,
        frame: bytes,
        *,
        pack_size_bytes: int | None = None,
        expected_seeder_lid: bytes | None = None,
    ) -> dict[str, Any]:
        parsed = verify_receipt_frame(frame, downloader_pubkey)
        if expected_seeder_lid is not None and parsed.seeder_lid != bytes(expected_seeder_lid):
            raise ValueError("seeder_lid_mismatch: receipt seeder_lid does not match local identity")
        frame_hex = bytes(frame).hex()
        entry: dict[str, Any] = {
            "downloader_pubkey": bytes(downloader_pubkey).hex(),
            "receipt_frame_b64": base64.b64encode(frame).decode("ascii"),
            "receipt_frame_hex": frame_hex,
            "seeder_lid": parsed.seeder_lid.hex(),
            "downloader_lid": parsed.downloader_lid.hex(),
            "pack_blake3_root": parsed.pack_blake3_root.hex(),
            "verified_bytes": parsed.verified_bytes,
            "hour_epoch": parsed.hour_epoch,
            "received_at": datetime.now(timezone.utc).isoformat(),
        }
        if pack_size_bytes is not None:
            entry["pack_size_bytes"] = int(pack_size_bytes)

        with self._lock:
            for existing in self._receipts:
                if existing.get("receipt_frame_hex") == frame_hex:
                    return dict(existing)
            while len(self._receipts) >= MAX_PENDING_RECEIPTS:
                self._receipts.popleft()
            self._receipts.append(entry)
            self._persist_locked()
            return dict(entry)

    def flush_to_endpoint(
        self,
        policy: PolicyEngine,
        identity: LeaderboardIdentity,
        endpoint_url: str,
        *,
        session: Any | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        if not policy.is_leaderboard_active():
            raise RuntimeError(
                "leaderboard_inactive: outbound telemetry suppressed when leaderboard is inactive"
            )
        with self._lock:
            batch = [dict(r) for r in list(self._receipts)[:MAX_RECEIPTS_PER_BATCH]]
            if not batch:
                return {
                    "status": "ok",
                    "sent": 0,
                    "accepted": 0,
                    "duplicates": 0,
                    "rejected": 0,
                    "pending_receipts": len(self._receipts),
                }

        target_url = _normalize_batch_endpoint_url(endpoint_url)
        receipts_json: list[dict[str, Any]] = []
        for r in batch:
            obj: dict[str, Any] = {
                "downloader_pubkey": r["downloader_pubkey"],
                "receipt_frame_b64": r["receipt_frame_b64"],
            }
            if r.get("pack_size_bytes") is not None:
                obj["pack_size_bytes"] = int(r["pack_size_bytes"])
            receipts_json.append(obj)

        payload = {
            "seeder_pubkey": identity.pubkey_hex,
            "receipts": receipts_json,
        }
        http_client = session or requests
        resp = http_client.post(
            target_url,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=timeout,
        )
        status_code = int(getattr(resp, "status_code", 200))
        if status_code < 200 or status_code >= 300:
            raise RuntimeError(f"receipt batch HTTP {status_code}: {getattr(resp, 'text', '')}")

        try:
            parsed = resp.json()
            if not isinstance(parsed, dict):
                parsed = {}
        except Exception:
            parsed = {}
        accepted = int(parsed.get("accepted", len(batch)) or 0)
        duplicates = int(parsed.get("duplicates", 0) or 0)
        rejected = int(parsed.get("rejected", 0) or 0)

        sent_frames = {r["receipt_frame_hex"] for r in batch}
        with self._lock:
            self._receipts = deque(
                r for r in self._receipts if r.get("receipt_frame_hex") not in sent_frames
            )
            self._flushed_total += len(batch)
            self._accepted_total += accepted
            self._last_flush_at = datetime.now(timezone.utc).isoformat()
            self._persist_locked()
            pending_after = len(self._receipts)

        return {
            "status": "ok",
            "sent": len(batch),
            "accepted": accepted,
            "duplicates": duplicates,
            "rejected": rejected,
            "pending_receipts": pending_after,
        }


class LeaderboardContext:
    """Runtime container holding isolated identity and persistent receipt queue."""

    def __init__(
        self,
        identity: LeaderboardIdentity,
        queue: LeaderboardReceiptQueue,
    ) -> None:
        self.identity = identity
        self.queue = queue

    @classmethod
    def in_memory(cls) -> LeaderboardContext:
        return cls(LeaderboardIdentity.in_memory(), LeaderboardReceiptQueue())

    @classmethod
    def open_dir(cls, state_dir: Path) -> LeaderboardContext:
        identity = LeaderboardIdentity.load_or_create(state_dir)
        queue = LeaderboardReceiptQueue.open(state_dir)
        return cls(identity, queue)

    def build_status(self, policy: PolicyEngine) -> dict[str, Any]:
        cfg = policy.get_config_payload()["policy"]
        opt_in = bool(cfg.get("leaderboard_opt_in", False))
        net_mode = str(cfg.get("network_mode", "lan_mdns"))
        relay_mode = str(cfg.get("relay_mode", "disabled"))
        active = bool(opt_in and net_mode == "internet_mesh" and relay_mode == "default")
        return {
            "status": "ok",
            "active": active,
            "leaderboard_opt_in": opt_in,
            "network_mode": net_mode,
            "relay_mode": relay_mode,
            "seeder_lid": self.identity.lid_hex if active else None,
            "leaderboard_pubkey": self.identity.pubkey_hex if active else None,
            "callsign": self.identity.callsign if active else None,
            "pending_receipts": self.queue.pending_count(),
            "max_pending_receipts": MAX_PENDING_RECEIPTS,
            "flushed_total": self.queue.flushed_total(),
            "accepted_total": self.queue.accepted_total(),
            "last_flush_at": self.queue.last_flush_at(),
            "disclosure": build_disclosure_metadata(),
        }
