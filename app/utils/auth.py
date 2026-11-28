import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from typing import Dict, Optional, Tuple

from fastapi import HTTPException, Request

from app.utils.log import get_logger

logger = get_logger("auth")

CONFIG_DIR = os.path.expanduser("~/.config/music-dashboard")
ADMIN_AUTH_FILE = os.path.join(CONFIG_DIR, "admin_auth.json")
DEFAULT_ADMIN_PASSWORD = "0000"
PBKDF2_ITERATIONS = 200_000

MAX_AUTH_FAILURES = 5
LOCKOUT_SECONDS = 300.0
AUTH_FAILURE_DELAY_SECONDS = 1.0
ADMIN_SESSION_TTL_SECONDS = 1800.0

# (scope, client_ip) -> {"count": int, "locked_until": float}
_rate_limit_state: Dict[Tuple[str, str], Dict[str, float]] = {}

# token -> last_active_monotonic
_admin_sessions: Dict[str, float] = {}

# mtime cache for admin_auth.json
_admin_cfg_cache: Optional[Tuple[Optional[float], dict]] = None


def get_client_ip(request: Optional[Request]) -> str:
    if request is not None and request.client and request.client.host:
        return str(request.client.host)
    return "unknown"


def check_rate_limit(scope: str, client_ip: str) -> None:
    """Raise HTTP 429 if client_ip is locked out for scope."""
    key = (scope, client_ip)
    entry = _rate_limit_state.get(key)
    if not entry:
        return
    now = time.monotonic()
    locked_until = entry.get("locked_until", 0.0)
    if locked_until > now:
        remaining = int(locked_until - now) + 1
        raise HTTPException(
            status_code=429,
            detail=f"인증 시도가 너무 많습니다. {remaining}초 후 다시 시도하세요.",
        )
    if locked_until > 0.0 and locked_until <= now:
        _rate_limit_state.pop(key, None)


async def record_auth_failure(scope: str, client_ip: str) -> None:
    """Increment failure count, lock on 5th consecutive failure, and add constant delay."""
    key = (scope, client_ip)
    entry = _rate_limit_state.setdefault(key, {"count": 0.0, "locked_until": 0.0})
    entry["count"] = entry.get("count", 0.0) + 1.0
    if entry["count"] >= MAX_AUTH_FAILURES:
        entry["locked_until"] = time.monotonic() + LOCKOUT_SECONDS
        logger.warning("Auth lockout triggered scope=%s ip=%s", scope, client_ip)
    else:
        logger.warning("Auth failure scope=%s ip=%s count=%d", scope, client_ip, int(entry["count"]))
    await asyncio.sleep(AUTH_FAILURE_DELAY_SECONDS)


def clear_auth_failures(scope: str, client_ip: str) -> None:
    _rate_limit_state.pop((scope, client_ip), None)


def _hash_password(password: str, salt: bytes) -> str:
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return dk.hex()


def _load_admin_auth() -> dict:
    global _admin_cfg_cache
    if not os.path.exists(ADMIN_AUTH_FILE):
        _admin_cfg_cache = None
        return {}
    try:
        mtime = os.stat(ADMIN_AUTH_FILE).st_mtime
        if _admin_cfg_cache is not None and _admin_cfg_cache[0] == mtime:
            return _admin_cfg_cache[1]
        with open(ADMIN_AUTH_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict) and data.get("salt") and data.get("hash"):
                _admin_cfg_cache = (mtime, data)
                return data
    except Exception as e:
        logger.warning("Failed to load admin_auth.json: %s", e)
    return {}


def is_default_admin_password() -> bool:
    return not bool(_load_admin_auth())


def verify_admin_password(password: str) -> bool:
    if not isinstance(password, str) or not password:
        return False
    data = _load_admin_auth()
    if not data:
        return hmac.compare_digest(password.encode("utf-8"), DEFAULT_ADMIN_PASSWORD.encode("utf-8"))
    try:
        salt = bytes.fromhex(data["salt"])
        expected_hash = str(data["hash"])
        actual_hash = _hash_password(password, salt)
        return hmac.compare_digest(actual_hash, expected_hash)
    except Exception as e:
        logger.warning("Error verifying admin password: %s", e)
        return False


def set_admin_password(new_password: str) -> None:
    global _admin_cfg_cache
    if not isinstance(new_password, str) or len(new_password) < 4 or len(new_password) > 128:
        raise ValueError("관리자 암호는 4~128자 사이여야 합니다.")

    os.makedirs(CONFIG_DIR, exist_ok=True)
    salt = os.urandom(16)
    payload = {
        "kdf": "pbkdf2_hmac_sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": salt.hex(),
        "hash": _hash_password(new_password, salt),
    }
    tmp_path = f"{ADMIN_AUTH_FILE}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, ADMIN_AUTH_FILE)
        _admin_cfg_cache = None
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def _purge_expired_sessions() -> None:
    now = time.monotonic()
    expired = [t for t, ts in _admin_sessions.items() if now - ts > ADMIN_SESSION_TTL_SECONDS]
    for t in expired:
        _admin_sessions.pop(t, None)


def create_admin_session() -> str:
    _purge_expired_sessions()
    token = secrets.token_urlsafe(32)
    _admin_sessions[token] = time.monotonic()
    return token


def validate_admin_token(token: Optional[str]) -> bool:
    if not token or not isinstance(token, str):
        return False
    _purge_expired_sessions()
    ts = _admin_sessions.get(token)
    if ts is None:
        return False
    now = time.monotonic()
    if now - ts > ADMIN_SESSION_TTL_SECONDS:
        _admin_sessions.pop(token, None)
        return False
    # Sliding expiration
    _admin_sessions[token] = now
    return True


def revoke_admin_token(token: Optional[str]) -> None:
    if token:
        _admin_sessions.pop(token, None)


def revoke_all_admin_sessions() -> None:
    _admin_sessions.clear()


async def require_admin_session(request: Request) -> str:
    token = request.headers.get("x-admin-token")
    if not validate_admin_token(token):
        raise HTTPException(status_code=401, detail="관리자 인증이 필요합니다.")
    return token  # type: ignore[return-value]
