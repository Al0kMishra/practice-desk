"""Password hashing, opaque session tokens and CSRF.

* Passwords: scrypt (stdlib hashlib) with a per-user random salt.
* Sessions: 256-bit random token in an HttpOnly, SameSite=Lax cookie; only its
  SHA-256 is stored, so a database leak does not yield usable sessions.
* CSRF: every state-changing request must echo the per-session CSRF token in the
  X-CSRF-Token header (double submit bound to the server-side session).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from . import db
from .config import get_settings

SESSION_COOKIE = "pd_session"
_SCRYPT = dict(n=2**14, r=8, p=1, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), **_SCRYPT)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: str) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    t = db.now()
    db.conn().execute(
        "INSERT INTO sessions(token_hash,user_id,csrf_token,created_at,expires_at) VALUES (?,?,?,?,?)",
        (token_hash(token), user_id, csrf, t, t + get_settings().session_ttl_s),
    )
    return token, csrf


def lookup_session(token: str | None):
    if not token:
        return None
    r = db.q1(
        "SELECT s.user_id, s.csrf_token, s.expires_at, u.email, u.name FROM sessions s "
        "JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
        (token_hash(token),),
    )
    if r is None or r["expires_at"] < db.now():
        return None
    return r


def delete_session(token: str | None) -> None:
    if token:
        db.conn().execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))
