"""Admin authentication: scrypt password hash, signed session cookie, CSRF tokens,
login throttling and signed, expiring review links."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .config import get_settings

_N, _R, _P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), n=int(n), r=int(r), p=int(p),
                            dklen=len(base64.b64decode(dk_b64)))
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


def check_login(username: str, password: str) -> bool:
    s = get_settings()
    ok_user = hmac.compare_digest(username.encode(), s.admin_username.encode())
    ok_pw = verify_password(password, s.admin_password_hash) if s.admin_password_hash else False
    return ok_user and ok_pw


# --- login throttling (per IP, in memory; put a reverse-proxy limit in front for multi-instance setups)
_attempts: dict[str, list[float]] = defaultdict(list)
MAX_ATTEMPTS, WINDOW = 5, 15 * 60


def throttled(ip: str) -> bool:
    now = time.time()
    _attempts[ip] = [t for t in _attempts[ip] if now - t < WINDOW]
    return len(_attempts[ip]) >= MAX_ATTEMPTS


def record_failure(ip: str) -> None:
    _attempts[ip].append(time.time())


def clear_failures(ip: str) -> None:
    _attempts.pop(ip, None)


# --- review links in emails: signed + expiring; they identify the circular but never approve anything
def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key, salt="review-link")


def make_review_token(circular_id: int) -> str:
    return _serializer().dumps({"c": circular_id})


def check_review_token(token: str, circular_id: int) -> bool:
    try:
        data = _serializer().loads(token, max_age=get_settings().review_link_ttl_hours * 3600)
    except (BadSignature, SignatureExpired):
        return False
    return data.get("c") == circular_id


def new_csrf() -> str:
    return secrets.token_urlsafe(32)
