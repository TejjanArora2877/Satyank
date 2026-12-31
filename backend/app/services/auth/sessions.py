"""
Sign-in sessions: a random 256-bit token in an HttpOnly cookie; the database keeps only its
SHA-256, so a copy of the database can't be used to sign in.

A session ends after SESSION_IDLE_HOURS without use or SESSION_MAX_DAYS after sign-in,
whichever comes first. Signing in always starts a new session (no fixation); changing a
password ends the account's other sessions.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from backend.app.config import settings
from backend.app.database import get_db

from .accounts import User, _row_to_user

COOKIE_NAME = "satyank_session"
# last_seen_at is written at most this often, so reads don't turn into writes
TOUCH_INTERVAL = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user: User, *, kind: str = "browser", ip: str = "", user_agent: str = "") -> str:
    """Starts a session and returns its token (for the cookie only)."""
    token = secrets.token_urlsafe(32)
    now = _now()
    expires = now + timedelta(days=settings.SESSION_MAX_DAYS)
    with get_db() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(),))
        conn.execute("""
            INSERT INTO sessions (id, user_id, kind, created_at, last_seen_at, expires_at, ip, user_agent)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (_hash(token), user.id, kind, now.isoformat(), now.isoformat(), expires.isoformat(),
              (ip or "")[:64], (user_agent or "")[:300]))
    return token


def session_user(token: Optional[str]) -> Optional[Tuple[User, str]]:
    """The signed-in user and session id for a cookie token, or None."""
    if not token or len(token) > 200:
        return None
    sid = _hash(token)
    now = _now()
    with get_db() as conn:
        row = conn.execute("""
            SELECT s.last_seen_at AS s_last_seen, s.expires_at AS s_expires, u.*
            FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.id = ?
        """, (sid,)).fetchone()
        if row is None:
            return None
        last_seen = datetime.fromisoformat(row["s_last_seen"])
        idle_limit = timedelta(hours=settings.SESSION_IDLE_HOURS)
        if row["disabled"] or datetime.fromisoformat(row["s_expires"]) <= now or now - last_seen > idle_limit:
            conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
            return None
        if now - last_seen > TOUCH_INTERVAL:
            conn.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (now.isoformat(), sid))
        return _row_to_user(row), sid


def end_session(token: Optional[str]) -> None:
    if token:
        with get_db() as conn:
            conn.execute("DELETE FROM sessions WHERE id = ?", (_hash(token),))


def end_user_sessions(user_id: str, keep_session: Optional[str] = None) -> int:
    with get_db() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE user_id = ? AND id != ?", (user_id, keep_session or ""))
        return cur.rowcount


def list_user_sessions(user_id: str) -> List[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT id, kind, created_at, last_seen_at, expires_at, ip, user_agent FROM sessions "
                            "WHERE user_id = ? ORDER BY last_seen_at DESC", (user_id,)).fetchall()
    return [dict(r) for r in rows]
