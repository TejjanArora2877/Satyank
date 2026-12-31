"""
Handing an organization sign-in from the system browser to the desktop app.

Google and Microsoft refuse sign-in inside embedded web views, so the desktop app (a client
of an Enterprise server) signs in through the system browser, as RFC 8252 describes for
native apps:

1. The app makes a secret S, listens on 127.0.0.1:<port>, and opens the browser at
   /auth/oidc/<provider>/start?handoff=SHA-256(S)&port=<port>.
2. After the provider's callback the server makes a single-use code C for the user and
   sends the browser to http://127.0.0.1:<port>/satyank-signin?code=C. The browser gets
   no session.
3. The app's window opens /auth/desktop/claim?code=C&secret=S, which starts its session.

C only ever reaches the computer the browser runs on, and only the app that knows S can
use it: a link with someone else's handoff, sent to a victim, gives the sender nothing.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from backend.app.database import get_db
from backend.app.services.auth import accounts
from backend.app.services.auth.accounts import User

CODE_SECONDS = 120


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def create(user: User, handoff_hash: str) -> str:
    code = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    with get_db() as conn:
        conn.execute("DELETE FROM desktop_handoffs WHERE created_at < ?",
                     ((now - timedelta(seconds=CODE_SECONDS)).isoformat(),))
        conn.execute("INSERT INTO desktop_handoffs (code_hash, handoff_hash, user_id, created_at) VALUES (?, ?, ?, ?)",
                     (_sha256(code), handoff_hash, user.id, now.isoformat()))
    return code


def claim(code: str, secret: str) -> Optional[User]:
    """The user the code was made for, once, if the secret is the app's; otherwise None."""
    if not code or not secret or len(code) > 200 or len(secret) > 200:
        return None
    with get_db() as conn:
        row = conn.execute("DELETE FROM desktop_handoffs WHERE code_hash = ? RETURNING *", (_sha256(code),)).fetchone()
    if row is None or not secrets.compare_digest(row["handoff_hash"], _sha256(secret)):
        return None
    if datetime.fromisoformat(row["created_at"]) < datetime.now(timezone.utc) - timedelta(seconds=CODE_SECONDS):
        return None
    user = accounts.get_user(row["user_id"])
    return user if user is not None and not user.disabled else None
