"""Built-in Operator Console authentication (Option 1: random one-time first-boot
`admin` password + mandatory password change on first login) using stdlib PBKDF2-HMAC-SHA256.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Mapping

from terrazim.mesh.policy import atomic_write_json

AUTH_CONFIG_FILENAME = "admin_auth.json"
SESSION_COOKIE_NAME = "nosignalmesh_session"
DEFAULT_PBKDF2_ITERATIONS = 600_000
SESSION_TTL_SECS = 12 * 3600
MIN_PASSWORD_LEN = 12
MAX_LOGIN_FAILURES = 5
LOCKOUT_SECS = 60
CHALLENGE_TTL_SECS = 60
MAX_KEY_LABEL_LEN = 64
MAX_PENDING_CHALLENGES = 1024
CHALLENGE_DOMAIN_PREFIX = "nosignalmesh-auth-v1"

_BOOTSTRAP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"

# ---------------------------------------------------------------------------
# Pure-stdlib RFC 8032 Ed25519 verification (strict, zero third-party deps)
# ---------------------------------------------------------------------------
_ED25519_P = (1 << 255) - 19
_ED25519_L = (1 << 252) + 27742317777372353535851937790883648493
_ED25519_D = (-121665 * pow(121666, _ED25519_P - 2, _ED25519_P)) % _ED25519_P
_ED25519_I = pow(2, (_ED25519_P - 1) // 4, _ED25519_P)
_ED25519_ID = (0, 1, 1, 0)


def _ed25519_recover_x(y: int, sign: int) -> int | None:
    p = _ED25519_P
    if y >= p:
        return None
    y2 = (y * y) % p
    x2 = ((y2 - 1) * pow((_ED25519_D * y2 + 1) % p, p - 2, p)) % p
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (p + 3) // 8, p)
    if (x * x - x2) % p != 0:
        x = (x * _ED25519_I) % p
    if (x * x - x2) % p != 0:
        return None
    if (x & 1) != sign:
        x = p - x
    return x


_ED25519_BY = (4 * pow(5, _ED25519_P - 2, _ED25519_P)) % _ED25519_P
_ED25519_BX = _ed25519_recover_x(_ED25519_BY, 0)
assert _ED25519_BX is not None
_ED25519_B = (_ED25519_BX, _ED25519_BY, 1, (_ED25519_BX * _ED25519_BY) % _ED25519_P)


def _ed25519_point_add(
    p1: tuple[int, int, int, int],
    p2: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    p = _ED25519_P
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % p
    b = ((y1 + x1) * (y2 + x2)) % p
    c = (2 * _ED25519_D * t1 * t2) % p
    d = (2 * z1 * z2) % p
    e = (b - a) % p
    f = (d - c) % p
    g = (d + c) % p
    h = (b + a) % p
    return ((e * f) % p, (g * h) % p, (f * g) % p, (e * h) % p)


def _ed25519_scalar_mul(
    pt: tuple[int, int, int, int],
    scalar: int,
) -> tuple[int, int, int, int]:
    res = _ED25519_ID
    addend = pt
    k = scalar
    while k > 0:
        if k & 1:
            res = _ed25519_point_add(res, addend)
        addend = _ed25519_point_add(addend, addend)
        k >>= 1
    return res


def _ed25519_point_equal(
    p1: tuple[int, int, int, int],
    p2: tuple[int, int, int, int],
) -> bool:
    p = _ED25519_P
    x1, y1, z1, _ = p1
    x2, y2, z2, _ = p2
    return (x1 * z2 - x2 * z1) % p == 0 and (y1 * z2 - y2 * z1) % p == 0


def _ed25519_is_small_order(pt: tuple[int, int, int, int]) -> bool:
    q = _ed25519_point_add(pt, pt)
    q = _ed25519_point_add(q, q)
    q = _ed25519_point_add(q, q)
    return _ed25519_point_equal(q, _ED25519_ID)


def _ed25519_point_decompress(encoded: bytes) -> tuple[int, int, int, int] | None:
    if len(encoded) != 32:
        return None
    y = int.from_bytes(encoded, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    if y >= _ED25519_P:
        return None
    x = _ed25519_recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, (x * y) % _ED25519_P)


def verify_ed25519(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Strictly verify an RFC 8032 Ed25519 signature using pure Python stdlib."""
    if not isinstance(public_key, (bytes, bytearray)) or not isinstance(signature, (bytes, bytearray)):
        return False
    if len(public_key) != 32 or len(signature) != 64:
        return False
    r_bytes = bytes(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if s >= _ED25519_L:
        return False
    a_pt = _ed25519_point_decompress(bytes(public_key))
    if a_pt is None or _ed25519_is_small_order(a_pt):
        return False
    r_pt = _ed25519_point_decompress(r_bytes)
    if r_pt is None or _ed25519_is_small_order(r_pt):
        return False
    h = int.from_bytes(hashlib.sha512(r_bytes + bytes(public_key) + bytes(message)).digest(), "little") % _ED25519_L
    lhs = _ed25519_scalar_mul(_ED25519_B, s)
    rhs = _ed25519_point_add(r_pt, _ed25519_scalar_mul(a_pt, h))
    return _ed25519_point_equal(lhs, rhs)


def _derive_key_id(public_key_bytes: bytes) -> str:
    return hashlib.sha256(public_key_bytes).hexdigest()[:16]


def _parse_ed25519_pubkey_hex(raw: Any) -> tuple[bytes, str] | None:
    if not isinstance(raw, str):
        return None
    clean = raw.strip().lower()
    if len(clean) != 64:
        return None
    try:
        pk_bytes = bytes.fromhex(clean)
    except ValueError:
        return None
    if len(pk_bytes) != 32 or _ed25519_point_decompress(pk_bytes) is None:
        return None
    return pk_bytes, clean


def _generate_bootstrap_password() -> str:
    return "".join(secrets.choice(_BOOTSTRAP_ALPHABET) for _ in range(18))


def _pbkdf2_hash(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, max(1, int(iterations)))


_MANIFEST_READ_RE = re.compile(r"^/api/mesh/manifests/[0-9a-fA-F]{64}$")


def _is_public_download_path(path: str) -> bool:
    if path in ("/downloads", "/downloads/"):
        return True
    if not path.startswith("/downloads/"):
        return False
    name = path[len("/downloads/"):]
    if not name or "/" in name or "\\" in name or ".." in name:
        return False
    low = name.lower()
    if low.startswith("personal_tracks"):
        return False
    return low.endswith(".zim") or low.endswith(".zim.idx")


def _is_exempt_path(path: str, method: str = "GET") -> bool:
    verb = (method or "GET").upper()
    if verb in ("GET", "HEAD"):
        if path == "/drop" or path.startswith("/drop/"):
            return True
        if _MANIFEST_READ_RE.match(path):
            return True
        if path == "/api/catalog.json" or _is_public_download_path(path):
            return True
    if path in (
        "/api/mesh/health",
        "/sidecar/health",
        "/metrics",
        "/api/mesh/addr",
        "/sidecar/addr",
        "/sidecar/bootstrap",
        "/api/seed-gate/lease",
        "/api/mesh/auth/status",
        "/api/mesh/auth/login",
        "/api/mesh/auth/logout",
        "/api/mesh/auth/challenge",
        "/api/mesh/auth/verify-key",
    ):
        return True
    return path.startswith("/api/mesh/blobs/") and path.endswith("/range")


class AuthManager:
    """Thread-safe operator authentication and session manager."""

    def __init__(
        self,
        state_dir: Path,
        *,
        enabled: bool = False,
        init_password_override: str | None = None,
        iterations: int = DEFAULT_PBKDF2_ITERATIONS,
    ) -> None:
        self.enabled = bool(enabled)
        self.state_dir = Path(state_dir)
        self._auth_path = self.state_dir / AUTH_CONFIG_FILENAME
        self._lock = threading.RLock()
        self._record: dict[str, Any] | None = None
        self._revoked_tokens: set[str] = set()
        self._failures: dict[str, tuple[int, float]] = {}
        self._challenges: dict[str, tuple[str, str, float]] = {}
        self.bootstrap_password: str | None = None

        if self.enabled:
            self._load_or_init(init_password_override, iterations)

    def _sync_iroh_auth_file(self, rec: dict[str, Any]) -> None:
        iroh_dir = self.state_dir / "iroh"
        if not iroh_dir.is_dir():
            return
        iroh_auth = iroh_dir / AUTH_CONFIG_FILENAME
        payload = json.dumps(rec, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        try:
            if iroh_auth.is_file() and iroh_auth.read_bytes() == payload:
                return
        except OSError:
            pass
        tmp_path = iroh_dir / f".{AUTH_CONFIG_FILENAME}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
        try:
            with open(tmp_path, "wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, iroh_auth)
            os.chmod(iroh_auth, 0o600)
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _write_record(self, rec: dict[str, Any]) -> None:
        atomic_write_json(self._auth_path, rec)
        try:
            os.chmod(self._auth_path, 0o600)
        except OSError:
            pass
        self._sync_iroh_auth_file(rec)

    def _load_or_init(self, init_password_override: str | None, iterations: int) -> None:
        if self._auth_path.is_file():
            data = json.loads(self._auth_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("password_hash_hex"):
                if not isinstance(data.get("operator_keys"), list):
                    data["operator_keys"] = []
                self._record = data
                self._sync_iroh_auth_file(data)
                return

        override = (init_password_override or "").strip()
        boot_pw = override if len(override) >= 8 else _generate_bootstrap_password()
        salt = secrets.token_bytes(16)
        digest = _pbkdf2_hash(boot_pw, salt, iterations)
        rec = {
            "schema": "nosignalmesh.auth.v1",
            "username": "admin",
            "password_salt_hex": salt.hex(),
            "password_hash_hex": digest.hex(),
            "pbkdf2_iterations": int(iterations),
            "must_change_password": True,
            "session_secret_hex": secrets.token_hex(32),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "operator_keys": [],
        }
        self._write_record(rec)
        self._record = rec
        self.bootstrap_password = boot_pw

    def must_change_password(self) -> bool:
        with self._lock:
            return bool(self._record and self._record.get("must_change_password"))

    def username(self) -> str:
        with self._lock:
            return str((self._record or {}).get("username") or "admin")

    def extract_token(self, headers: Mapping[str, str] | None) -> str | None:
        if not headers:
            return None
        lower = {str(k).lower(): str(v) for k, v in headers.items()}
        auth_val = lower.get("authorization", "").strip()
        if auth_val.lower().startswith("bearer "):
            tok = auth_val[7:].strip()
            if tok:
                return tok
        cookie_hdr = lower.get("cookie", "")
        for part in cookie_hdr.split(";"):
            item = part.strip()
            if item.startswith(f"{SESSION_COOKIE_NAME}="):
                tok = item[len(SESSION_COOKIE_NAME) + 1 :].strip()
                if tok:
                    return tok
        return None

    def _sign(self, secret_hex: str, payload: str) -> str:
        return hmac.new(bytes.fromhex(secret_hex), payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def _issue_token(self, rec: dict[str, Any]) -> str:
        exp = int(time.time()) + SESSION_TTL_SECS
        nonce = secrets.token_hex(12)
        payload = f"v1.{exp}.{nonce}"
        sig = self._sign(str(rec["session_secret_hex"]), payload)
        return f"{payload}.{sig}"

    def mint_service_token(self) -> str | None:
        """Mint a signed Bearer token for internal Node -> Sidecar calls."""
        if not self.enabled:
            return None
        with self._lock:
            if self._record is None:
                return None
            return self._issue_token(self._record)

    def _build_cookie(self, token: str, max_age_s: int) -> str:
        return f"{SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age_s}"

    def verify_token(self, token: str | None) -> bool:
        if not self.enabled:
            return True
        if not token:
            return False
        t = token.strip()
        with self._lock:
            if not t or t in self._revoked_tokens or self._record is None:
                return False
            parts = t.split(".")
            if len(parts) != 4 or parts[0] != "v1":
                return False
            try:
                exp = int(parts[1])
            except ValueError:
                return False
            if int(time.time()) >= exp:
                return False
            payload = f"{parts[0]}.{parts[1]}.{parts[2]}"
            expected = self._sign(str(self._record["session_secret_hex"]), payload)
            return hmac.compare_digest(parts[3], expected)

    def _verify_password(self, rec: dict[str, Any], password: str) -> bool:
        salt = bytes.fromhex(str(rec["password_salt_hex"]))
        expected = bytes.fromhex(str(rec["password_hash_hex"]))
        actual = _pbkdf2_hash(password, salt, int(rec["pbkdf2_iterations"]))
        return hmac.compare_digest(actual, expected)

    def check_access(
        self,
        path: str,
        headers: Mapping[str, str] | None,
        method: str = "GET",
    ) -> tuple[int, dict[str, Any]] | None:
        if not self.enabled or _is_exempt_path(path, method=method):
            return None
        tok = self.extract_token(headers)
        if not self.verify_token(tok):
            return 401, {"error": "Authentication required.", "code": "AUTH_REQUIRED"}
        if path != "/api/mesh/auth/change-password" and self.must_change_password():
            return 403, {
                "error": "Default bootstrap password must be changed before accessing operator controls.",
                "code": "PASSWORD_CHANGE_REQUIRED",
            }
        return None

    def get_status(self, headers: Mapping[str, str] | None) -> dict[str, Any]:
        if not self.enabled:
            return {
                "auth_enabled": False,
                "authenticated": True,
                "username": "admin",
                "must_change_password": False,
            }
        tok = self.extract_token(headers)
        authed = self.verify_token(tok)
        return {
            "auth_enabled": True,
            "authenticated": authed,
            "username": self.username() if authed else "",
            "must_change_password": authed and self.must_change_password(),
        }

    def login(self, payload: Any, client_key: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        if not self.enabled:
            return 200, {"status": "ok", "auth_enabled": False, "username": "admin", "must_change_password": False}, {}
        now = time.monotonic()
        with self._lock:
            fails, locked_until = self._failures.get(client_key, (0, 0.0))
            if locked_until > now:
                retry_s = max(1, int(locked_until - now))
                return 429, {"error": f"Too many failed login attempts. Retry in {retry_s}s.", "code": "AUTH_LOCKED", "retry_after_s": retry_s}, {}
            if not isinstance(payload, dict):
                return 400, {"error": "Expected JSON object.", "code": "MALFORMED_JSON"}, {}
            username = str(payload.get("username") or "").strip()
            password = str(payload.get("password") or "")
            rec = self._record
            if rec is None:
                return 500, {"error": "Auth state missing.", "code": "AUTH_UNAVAILABLE"}, {}
            if username != str(rec["username"]) or not self._verify_password(rec, password):
                fails += 1
                if fails >= MAX_LOGIN_FAILURES:
                    self._failures[client_key] = (0, now + LOCKOUT_SECS)
                else:
                    self._failures[client_key] = (fails, 0.0)
                return 401, {"error": "Invalid username or password.", "code": "INVALID_CREDENTIALS"}, {}
            self._failures.pop(client_key, None)
            tok = self._issue_token(rec)
            return (
                200,
                {
                    "status": "ok",
                    "username": rec["username"],
                    "must_change_password": bool(rec["must_change_password"]),
                    "token": tok,
                },
                {"Set-Cookie": self._build_cookie(tok, SESSION_TTL_SECS)},
            )

    def change_password(self, payload: Any) -> tuple[int, dict[str, Any], dict[str, str]]:
        if not self.enabled:
            return 400, {"error": "Authentication is disabled.", "code": "AUTH_DISABLED"}, {}
        if not isinstance(payload, dict):
            return 400, {"error": "Expected JSON object.", "code": "MALFORMED_JSON"}, {}
        cur_pw = str(payload.get("current_password") or "")
        new_pw = str(payload.get("new_password") or "")
        if len(new_pw) < MIN_PASSWORD_LEN:
            return 422, {"error": f"New password must be at least {MIN_PASSWORD_LEN} characters.", "code": "PASSWORD_TOO_SHORT"}, {}
        if new_pw == cur_pw:
            return 422, {"error": "New password must differ from current password.", "code": "PASSWORD_UNCHANGED"}, {}
        with self._lock:
            rec = self._record
            if rec is None:
                return 500, {"error": "Auth state missing.", "code": "AUTH_UNAVAILABLE"}, {}
            if not self._verify_password(rec, cur_pw):
                return 401, {"error": "Current password is incorrect.", "code": "INVALID_CREDENTIALS"}, {}
            salt = secrets.token_bytes(16)
            digest = _pbkdf2_hash(new_pw, salt, int(rec["pbkdf2_iterations"]))
            updated = {
                "schema": "nosignalmesh.auth.v1",
                "username": rec["username"],
                "password_salt_hex": salt.hex(),
                "password_hash_hex": digest.hex(),
                "pbkdf2_iterations": int(rec["pbkdf2_iterations"]),
                "must_change_password": False,
                "session_secret_hex": secrets.token_hex(32),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "operator_keys": list(rec.get("operator_keys") or []),
            }
            self._write_record(updated)
            self._record = updated
            self._revoked_tokens.clear()
            tok = self._issue_token(updated)
            return (
                200,
                {
                    "status": "password_updated",
                    "username": updated["username"],
                    "must_change_password": False,
                    "token": tok,
                },
                {"Set-Cookie": self._build_cookie(tok, SESSION_TTL_SECS)},
            )

    def logout(self, headers: Mapping[str, str] | None) -> tuple[int, dict[str, Any], dict[str, str]]:
        tok = self.extract_token(headers)
        if tok:
            with self._lock:
                if len(self._revoked_tokens) > 2048:
                    self._revoked_tokens.clear()
                self._revoked_tokens.add(tok)
        return 200, {"status": "logged_out"}, {"Set-Cookie": self._build_cookie("", 0)}

    def _record_failure_locked(self, client_key: str, now: float) -> None:
        fails, _locked = self._failures.get(client_key, (0, 0.0))
        fails += 1
        if fails >= MAX_LOGIN_FAILURES:
            self._failures[client_key] = (0, now + LOCKOUT_SECS)
        else:
            self._failures[client_key] = (fails, 0.0)

    def _check_lockout_locked(self, client_key: str, now: float) -> int | None:
        _fails, locked_until = self._failures.get(client_key, (0, 0.0))
        if locked_until > now:
            return max(1, int(locked_until - now))
        return None

    def list_operator_keys(self) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        with self._lock:
            rec = self._record
            if rec is None:
                return []
            return [dict(k) for k in (rec.get("operator_keys") or [])]

    def register_operator_key(self, payload: Any) -> tuple[int, dict[str, Any]]:
        if not self.enabled:
            return 400, {"error": "Authentication is disabled.", "code": "AUTH_DISABLED"}
        if not isinstance(payload, dict):
            return 400, {"error": "Expected JSON object.", "code": "MALFORMED_JSON"}
        label = str(payload.get("label") or "").strip()
        if not label or len(label) > MAX_KEY_LABEL_LEN:
            return 422, {
                "error": f"label must be 1-{MAX_KEY_LABEL_LEN} characters.",
                "code": "INVALID_LABEL",
            }
        parsed = _parse_ed25519_pubkey_hex(payload.get("public_key_hex"))
        if parsed is None:
            return 422, {
                "error": "public_key_hex must be a valid 64-hex Ed25519 public key.",
                "code": "INVALID_PUBLIC_KEY",
            }
        pk_bytes, pk_hex = parsed
        key_id = _derive_key_id(pk_bytes)
        entry = {
            "key_id": key_id,
            "label": label,
            "public_key_hex": pk_hex,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            rec = self._record
            if rec is None:
                return 500, {"error": "Auth state missing.", "code": "AUTH_UNAVAILABLE"}
            keys = list(rec.get("operator_keys") or [])
            if any(str(k.get("key_id") or "").lower() == key_id for k in keys):
                return 409, {
                    "error": f"Operator key {key_id} is already registered.",
                    "code": "KEY_ALREADY_EXISTS",
                }
            keys.append(entry)
            updated = dict(rec)
            updated["operator_keys"] = keys
            updated["updated_at"] = datetime.now(timezone.utc).isoformat()
            self._write_record(updated)
            self._record = updated
        return 201, entry

    def delete_operator_key(self, raw_key_id: str) -> tuple[int, dict[str, Any]]:
        if not self.enabled:
            return 400, {"error": "Authentication is disabled.", "code": "AUTH_DISABLED"}
        key_id = str(raw_key_id or "").strip().lower()
        with self._lock:
            rec = self._record
            if rec is None:
                return 500, {"error": "Auth state missing.", "code": "AUTH_UNAVAILABLE"}
            keys = list(rec.get("operator_keys") or [])
            kept = [k for k in keys if str(k.get("key_id") or "").lower() != key_id]
            if len(kept) == len(keys):
                return 404, {"error": f"Operator key not found: {key_id}", "code": "KEY_NOT_FOUND"}
            updated = dict(rec)
            updated["operator_keys"] = kept
            updated["updated_at"] = datetime.now(timezone.utc).isoformat()
            self._write_record(updated)
            self._record = updated
            self._challenges = {
                nonce: val
                for nonce, val in self._challenges.items()
                if val[0] != key_id
            }
        return 200, {"status": "deleted", "key_id": key_id}

    def create_challenge(self, payload: Any) -> tuple[int, dict[str, Any]]:
        if not self.enabled:
            return 400, {"error": "Authentication is disabled.", "code": "AUTH_DISABLED"}
        if not isinstance(payload, dict):
            return 400, {"error": "Expected JSON object.", "code": "MALFORMED_JSON"}
        key_id = str(payload.get("key_id") or "").strip().lower()
        now = time.monotonic()
        with self._lock:
            rec = self._record
            if rec is None:
                return 500, {"error": "Auth state missing.", "code": "AUTH_UNAVAILABLE"}
            exists = any(
                str(k.get("key_id") or "").lower() == key_id
                for k in (rec.get("operator_keys") or [])
            )
            if not exists:
                return 404, {"error": f"Unknown operator key: {key_id}", "code": "KEY_NOT_FOUND"}
            self._challenges = {
                n: v for n, v in self._challenges.items() if v[2] > now
            }
            if len(self._challenges) >= MAX_PENDING_CHALLENGES:
                oldest = min(self._challenges, key=lambda n: self._challenges[n][2])
                self._challenges.pop(oldest, None)
            nonce = secrets.token_hex(32)
            message = f"{CHALLENGE_DOMAIN_PREFIX}:{nonce}:{key_id}"
            self._challenges[nonce] = (key_id, message, now + CHALLENGE_TTL_SECS)
        return 200, {
            "key_id": key_id,
            "nonce": nonce,
            "expires_in_s": CHALLENGE_TTL_SECS,
            "message": message,
        }

    def verify_key_challenge(
        self,
        payload: Any,
        client_key: str,
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        if not self.enabled:
            return 400, {"error": "Authentication is disabled.", "code": "AUTH_DISABLED"}, {}
        now = time.monotonic()
        with self._lock:
            retry_s = self._check_lockout_locked(client_key, now)
            if retry_s is not None:
                return (
                    429,
                    {
                        "error": f"Too many failed login attempts. Retry in {retry_s}s.",
                        "code": "AUTH_LOCKED",
                        "retry_after_s": retry_s,
                    },
                    {},
                )
            if not isinstance(payload, dict):
                return 400, {"error": "Expected JSON object.", "code": "MALFORMED_JSON"}, {}
            key_id = str(payload.get("key_id") or "").strip().lower()
            nonce = str(payload.get("nonce") or "").strip().lower()
            sig_hex = str(payload.get("signature_hex") or "").strip().lower()

            self._challenges = {
                n: v for n, v in self._challenges.items() if v[2] > now
            }
            ch = self._challenges.pop(nonce, None)
            if ch is None or ch[0] != key_id or ch[2] <= now:
                self._record_failure_locked(client_key, now)
                return (
                    401,
                    {
                        "error": "Invalid, expired, or already-used challenge nonce.",
                        "code": "INVALID_CHALLENGE",
                    },
                    {},
                )
            rec = self._record
            if rec is None:
                return 500, {"error": "Auth state missing.", "code": "AUTH_UNAVAILABLE"}, {}
            entry = next(
                (
                    k
                    for k in (rec.get("operator_keys") or [])
                    if str(k.get("key_id") or "").lower() == key_id
                ),
                None,
            )
            if entry is None:
                self._record_failure_locked(client_key, now)
                return (
                    401,
                    {
                        "error": "Operator key is unknown or has been revoked.",
                        "code": "UNKNOWN_KEY",
                    },
                    {},
                )
            parsed_pk = _parse_ed25519_pubkey_hex(entry.get("public_key_hex"))
            sig_valid = False
            if parsed_pk is not None and len(sig_hex) == 128:
                try:
                    sig_bytes = bytes.fromhex(sig_hex)
                except ValueError:
                    sig_bytes = b""
                if len(sig_bytes) == 64:
                    sig_valid = verify_ed25519(
                        parsed_pk[0],
                        ch[1].encode("utf-8"),
                        sig_bytes,
                    )
            if not sig_valid:
                self._record_failure_locked(client_key, now)
                return (
                    401,
                    {"error": "Invalid Ed25519 signature.", "code": "INVALID_SIGNATURE"},
                    {},
                )
            self._failures.pop(client_key, None)
            tok = self._issue_token(rec)
            return (
                200,
                {
                    "status": "ok",
                    "username": rec["username"],
                    "key_id": key_id,
                    "must_change_password": bool(rec["must_change_password"]),
                    "token": tok,
                },
                {"Set-Cookie": self._build_cookie(tok, SESSION_TTL_SECS)},
            )
