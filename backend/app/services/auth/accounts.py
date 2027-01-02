"""
Accounts: admins, teachers and students, their passwords, one-time codes and the audit log.

Roles:
    admin    everything a teacher can do, plus people, server and judge settings
    teacher  materials, assessments, grading, classes (sees their own work plus legacy work)
    student  only their own classes, assignments and grades

Individual mode has one owner account (an admin) that the desktop app signs in
automatically; it needs no password until its owner sets one to sign in from a browser.

One-time codes let an admin hand out accounts: a code (shown once, stored as SHA-256)
lets its user set a password. Sign-in links are short-lived single-use secrets that sign a
user in from this computer only (the desktop app, `manage signin-link`).
"""
from __future__ import annotations

import contextlib
import getpass
import hashlib
import logging
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError

from . import passwords

logger = logging.getLogger(__name__)

ROLES = ("admin", "teacher", "student")
STAFF_ROLES = ("admin", "teacher")
USERNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{1,63}$")
# No 0/O, 1/I/L: codes are read off paper
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
SET_PASSWORD_CODE_DAYS = 14
SIGNIN_LINK_SECONDS = 120


class AccountError(UserFacingError):
    """A problem with an account request, worded for the person making it."""


class SignInRefused(UserFacingError):
    """Wrong username or password, a locked or disabled account (one message for all)."""

    def __init__(self, message: str = "The username or password is wrong.", retry_after: int = 0):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class User:
    id: str
    username: str
    display_name: str
    email: Optional[str]
    role: str
    is_owner: bool
    disabled: bool
    has_password: bool
    created_at: str
    last_login_at: Optional[str]

    @property
    def is_staff(self) -> bool:
        return self.role in STAFF_ROLES

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def manages_all(self) -> bool:
        """Whether this person looks after the whole installation: a School admin, or the
        teacher whose computer it is in Individual mode (which has no admins)."""
        return self.is_admin or (self.is_owner and self.role == "teacher" and settings.SATYANK_MODE == "individual")

    def public(self) -> dict:
        return {
            "id": self.id, "username": self.username, "display_name": self.display_name,
            "email": self.email, "role": self.role, "is_owner": self.is_owner, "manages_all": self.manages_all,
            "disabled": self.disabled, "has_password": self.has_password,
            "created_at": self.created_at, "last_login_at": self.last_login_at,
        }


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _row_to_user(row) -> User:
    return User(
        id=row["id"], username=row["username"], display_name=row["display_name"], email=row["email"],
        role=row["role"], is_owner=bool(row["is_owner"]), disabled=bool(row["disabled"]),
        has_password=bool(row["password_hash"]), created_at=row["created_at"],
        last_login_at=row["last_login_at"],
    )


# ─── Audit ────────────────────────────────────────────────────────────────────

def audit(event: str, user: Optional[User] = None, *, username: Optional[str] = None,
          actor: Optional[User] = None, ip: Optional[str] = None, detail: str = "", conn=None) -> None:
    row = (_iso(_now()), event, user.id if user else None, username or (user.username if user else None),
           actor.id if actor else None, ip, detail[:500])
    sql = ("INSERT INTO auth_audit (at, event, user_id, username, actor_id, ip, detail) "
           "VALUES (?, ?, ?, ?, ?, ?, ?)")
    if conn is not None:
        conn.execute(sql, row)
    else:
        with get_db() as db:
            db.execute(sql, row)


def recent_audit(limit: int = 100) -> List[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM auth_audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


# ─── Users ────────────────────────────────────────────────────────────────────

def get_user(user_id: str) -> Optional[User]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _row_to_user(row) if row else None


def find_user(username: str) -> Optional[User]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
    return _row_to_user(row) if row else None


def count_users() -> int:
    with get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def list_users(role: Optional[str] = None, query: str = "", limit: int = 500, offset: int = 0) -> Tuple[List[User], int]:
    where, params = [], []
    if role:
        where.append("role = ?")
        params.append(role)
    if query.strip():
        like = f"%{query.strip()}%"
        where.append("(username LIKE ? OR display_name LIKE ? OR COALESCE(email, '') LIKE ?)")
        params += [like, like, like]
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with get_db() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM users{clause}", params).fetchone()[0]
        rows = conn.execute(f"SELECT * FROM users{clause} ORDER BY role, display_name COLLATE NOCASE LIMIT ? OFFSET ?",
                            params + [limit, offset]).fetchall()
    return [_row_to_user(r) for r in rows], total


def _check_username(username: str) -> str:
    username = username.strip()
    if not USERNAME.match(username):
        raise AccountError("A username has 2 to 64 letters, digits or . _ @ - and starts with a letter or digit.")
    return username


def _check_email(email: Optional[str]) -> Optional[str]:
    if email is None:
        return None
    email = email.strip()
    if not email:
        return None
    if len(email) > 254 or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise AccountError("That email address doesn't look right.")
    return email


def _check_role_exists_here(role: str) -> None:
    if role == "admin" and settings.SATYANK_MODE == "individual":
        raise AccountError("Individual mode has teachers and students only. Admins are for a school's server.")


def create_user(username: str, display_name: str, role: str, *, email: Optional[str] = None,
                password: Optional[str] = None, is_owner: bool = False, actor: Optional[User] = None,
                password_hash: Optional[str] = None, conn=None) -> User:
    """password_hash: of a password already checked (a join request's). conn: the caller's
    transaction, when the account is part of a larger change."""
    username = _check_username(username)
    display_name = (display_name or "").strip() or username
    if len(display_name) > 120:
        raise AccountError("The name is too long (at most 120 characters).")
    if role not in ROLES:
        raise AccountError(f"Unknown role {role!r}.")
    _check_role_exists_here(role)
    email = _check_email(email)
    if password is not None:
        passwords.check_new_password(password, username)
        password_hash = passwords.hash_password(password)
    now = _iso(_now())
    user_id = str(uuid.uuid4())
    with contextlib.nullcontext(conn) if conn is not None else get_db() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            raise AccountError(f"The username {username} is taken.")
        if email and conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise AccountError(f"Another account already uses {email}.")
        conn.execute("""
            INSERT INTO users (id, username, display_name, email, role, password_hash, is_owner,
                               password_changed_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (user_id, username, display_name, email, role, password_hash, 1 if is_owner else 0,
              now if password_hash else None, now, now))
        user = _row_to_user(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())
        audit("user_created", user, actor=actor, detail=f"role={role}", conn=conn)
    return user


def _admins_left(conn, excluding: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0 AND id != ?",
                        (excluding,)).fetchone()[0]


def update_user(user_id: str, *, actor: User, display_name: Optional[str] = None, email: Optional[str] = ...,
                role: Optional[str] = None, disabled: Optional[bool] = None) -> User:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise LookupError(user_id)
        target = _row_to_user(row)
        changes: Dict[str, object] = {}
        if display_name is not None:
            name = display_name.strip()
            if not name or len(name) > 120:
                raise AccountError("Give a name of 1 to 120 characters.")
            changes["display_name"] = name
        if email is not ...:
            new_email = _check_email(email)
            if new_email and conn.execute("SELECT 1 FROM users WHERE email = ? AND id != ?",
                                          (new_email, user_id)).fetchone():
                raise AccountError(f"Another account already uses {new_email}.")
            changes["email"] = new_email
        if role is not None and role != target.role:
            if role not in ROLES:
                raise AccountError(f"Unknown role {role!r}.")
            _check_role_exists_here(role)
            if target.is_owner:
                raise AccountError("The owner of this installation keeps their role.")
            if target.role == "admin" and _admins_left(conn, user_id) == 0:
                raise AccountError("Keep at least one admin.")
            changes["role"] = role
        if disabled is not None and disabled != target.disabled:
            if disabled and target.id == actor.id:
                raise AccountError("You can't turn off your own account.")
            if disabled and target.is_owner:
                raise AccountError("The owner's account can't be turned off.")
            if disabled and target.role == "admin" and _admins_left(conn, user_id) == 0:
                raise AccountError("Keep at least one admin.")
            changes["disabled"] = 1 if disabled else 0
        if not changes:
            return target
        changes["updated_at"] = _iso(_now())
        conn.execute(f"UPDATE users SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                     list(changes.values()) + [user_id])
        if changes.get("disabled") or "role" in changes:
            # A role change or a turned-off account takes effect at once
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        audit("user_updated", target, actor=actor,
              detail=", ".join(f"{k}={v}" for k, v in changes.items() if k != "updated_at"), conn=conn)
        return _row_to_user(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())


def set_password(user: User, new_password: str, *, current_password: Optional[str] = None,
                 require_current: bool = True, ip: Optional[str] = None, keep_session: Optional[str] = None) -> None:
    """Changes a password and signs the account out everywhere else."""
    with get_db() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user.id,)).fetchone()
        if row is None:
            raise LookupError(user.id)
        if require_current and row["password_hash"]:
            ok, _ = passwords.verify_password(row["password_hash"], current_password or "")
            if not ok:
                raise AccountError("Your current password is wrong.")
        passwords.check_new_password(new_password, user.username)
        now = _iso(_now())
        conn.execute("UPDATE users SET password_hash = ?, password_changed_at = ?, failed_logins = 0, "
                     "locked_until = NULL, updated_at = ? WHERE id = ?",
                     (passwords.hash_password(new_password), now, now, user.id))
        conn.execute("DELETE FROM sessions WHERE user_id = ? AND id != ?", (user.id, keep_session or ""))
        audit("password_set", user, ip=ip, conn=conn)


def ensure_owner() -> User:
    """Individual mode: the installation's owner account (a teacher), created on first start."""
    retire_individual_admins()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE is_owner = 1 ORDER BY created_at LIMIT 1").fetchone()
    if row:
        return _row_to_user(row)
    try:
        login = re.sub(r"[^A-Za-z0-9._-]", "", getpass.getuser()) or "owner"
    except Exception:  # noqa: BLE001 - no login name available
        login = "owner"
    username = login if USERNAME.match(login) and not find_user(login) else f"owner-{secrets.token_hex(3)}"
    return create_user(username, login if login != "owner" else "Owner", "teacher", is_owner=True)


def owner_name() -> str:
    with get_db() as conn:
        row = conn.execute("SELECT display_name FROM users WHERE is_owner = 1 ORDER BY created_at LIMIT 1").fetchone()
    return row["display_name"] if row else ""


def retire_individual_admins() -> int:
    """Individual mode has no admins: accounts made admins by earlier versions become teachers.
    The owner keeps every ability (see User.manages_all). A School database is left alone."""
    if settings.SATYANK_MODE != "individual":
        return 0
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM users WHERE role = 'admin'").fetchall()
        for row in rows:
            conn.execute("UPDATE users SET role = 'teacher', updated_at = ? WHERE id = ?", (_iso(_now()), row["id"]))
            audit("role_changed", _row_to_user(row), detail="admin to teacher: Individual mode has no admins", conn=conn)
    return len(rows)


# ─── Sign-in with a password ─────────────────────────────────────────────────

class _IpThrottle:
    """Failed sign-ins per address over a sliding window (in memory; resets on restart)."""

    WINDOW_S = 15 * 60
    MAX_FAILURES = 40

    def __init__(self):
        self._lock = threading.Lock()
        self._failures: Dict[str, List[float]] = {}

    def _recent(self, ip: str, now: float) -> List[float]:
        times = [t for t in self._failures.get(ip, []) if now - t < self.WINDOW_S]
        self._failures[ip] = times
        return times

    def blocked_for(self, ip: str) -> int:
        with self._lock:
            now = time.monotonic()
            times = self._recent(ip, now)
            if len(times) < self.MAX_FAILURES:
                return 0
            return int(self.WINDOW_S - (now - times[0])) + 1

    def failed(self, ip: str) -> None:
        with self._lock:
            self._recent(ip, time.monotonic()).append(time.monotonic())

    def clear(self) -> None:
        with self._lock:
            self._failures.clear()


ip_throttle = _IpThrottle()


def authenticate(username: str, password: str, ip: str = "") -> User:
    """The user whose password this is. Raises SignInRefused (same message for any reason,
    except a lockout, which says how long it lasts)."""
    wait = ip_throttle.blocked_for(ip) if ip else 0
    if wait:
        raise SignInRefused(f"Too many failed sign-ins from this device. Try again in {wait // 60 + 1} minutes.",
                            retry_after=wait)
    now = _now()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", ((username or "").strip(),)).fetchone()
        if row is None:
            # Same work as a real check, whether or not someone asked to join with this username
            asked = conn.execute("""SELECT r.status, r.password_hash, c.name FROM class_join_requests r
                                    JOIN classes c ON c.id = r.class_id WHERE r.username = ? AND r.user_id IS NULL
                                    ORDER BY r.created_at DESC LIMIT 1""", ((username or "").strip(),)).fetchone()
            if passwords.verify_password(asked["password_hash"] if asked else None, password)[0]:
                raise SignInRefused(
                    f"Your request to join {asked['name']} is waiting for your teacher. Sign in here once they approve it."
                    if asked["status"] == "pending" else
                    f"Your request to join {asked['name']} was declined. Talk to your teacher, or ask again.")
            ip_throttle.failed(ip)
            audit("signin_failed", username=(username or "")[:64], ip=ip, detail="unknown user", conn=conn)
            conn.commit()  # get_db rolls back on an exception; keep the audit row
            raise SignInRefused()
        user = _row_to_user(row)
        if row["locked_until"] and datetime.fromisoformat(row["locked_until"]) > now:
            wait = int((datetime.fromisoformat(row["locked_until"]) - now).total_seconds()) + 1
            raise SignInRefused(f"This account is locked after too many failed sign-ins. Try again in "
                                f"{wait // 60 + 1} minutes, or ask an admin for a new code.", retry_after=wait)
        ok, rehash = passwords.verify_password(row["password_hash"], password)
        if not ok or user.disabled:
            failures = row["failed_logins"] + (0 if ok else 1)
            locked_until = None
            if failures >= settings.LOGIN_MAX_FAILURES:
                locked_until = _iso(now + timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES))
                failures = 0
            conn.execute("UPDATE users SET failed_logins = ?, locked_until = ? WHERE id = ?",
                         (failures, locked_until, user.id))
            ip_throttle.failed(ip)
            audit("signin_failed", user, ip=ip, detail="disabled" if ok else
                  ("locked" if locked_until else "wrong password"), conn=conn)
            conn.commit()  # keep the failure count and audit row
            if locked_until:
                raise SignInRefused("This account is locked after too many failed sign-ins. Try again in "
                                    f"{int(settings.LOGIN_LOCKOUT_MINUTES)} minutes, or ask an admin for a new code.",
                                    retry_after=int(settings.LOGIN_LOCKOUT_MINUTES * 60))
            raise SignInRefused()
        updates = {"failed_logins": 0, "locked_until": None, "last_login_at": _iso(now)}
        if rehash:
            updates["password_hash"] = passwords.hash_password(password)
        conn.execute(f"UPDATE users SET {', '.join(f'{k} = ?' for k in updates)} WHERE id = ?",
                     list(updates.values()) + [user.id])
        audit("signin", user, ip=ip, detail="password", conn=conn)
    return user


def mark_signed_in(user: User, ip: str, how: str) -> None:
    with get_db() as conn:
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_iso(_now()), user.id))
        audit("signin", user, ip=ip, detail=how, conn=conn)


# ─── One-time codes and sign-in links ────────────────────────────────────────

def _new_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def _normalize_code(code: str) -> str:
    raw = re.sub(r"[^A-Za-z0-9]", "", code or "").upper()
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}" if len(raw) == 12 else raw


def issue_password_code(user: User, actor: Optional[User] = None, days: float = SET_PASSWORD_CODE_DAYS) -> str:
    """A code that lets `user` set a password (earlier unused codes stop working). Shown once."""
    code = _new_code()
    now = _now()
    with get_db() as conn:
        conn.execute("DELETE FROM account_codes WHERE user_id = ? AND purpose = 'set_password'", (user.id,))
        conn.execute("""
            INSERT INTO account_codes (id, user_id, purpose, code_hash, created_by, created_at, expires_at)
            VALUES (?, ?, 'set_password', ?, ?, ?, ?)
        """, (str(uuid.uuid4()), user.id, _sha256(code), actor.id if actor else None,
              _iso(now), _iso(now + timedelta(days=days))))
        audit("code_issued", user, actor=actor, conn=conn)
    return code


def redeem_password_code(username: str, code: str, new_password: str, ip: str = "") -> User:
    wait = ip_throttle.blocked_for(ip) if ip else 0
    if wait:
        raise SignInRefused(f"Too many failed attempts from this device. Try again in {wait // 60 + 1} minutes.",
                            retry_after=wait)
    refused = AccountError("That code doesn't work for this username. Check both, or ask for a new code.")
    with get_db() as conn:
        row = conn.execute("""
            SELECT c.id AS code_id, c.expires_at, c.used_at, u.* FROM account_codes c
            JOIN users u ON u.id = c.user_id
            WHERE c.code_hash = ? AND c.purpose = 'set_password'
        """, (_sha256(_normalize_code(code)),)).fetchone()
        if (row is None or row["username"].casefold() != (username or "").strip().casefold()
                or row["used_at"] or datetime.fromisoformat(row["expires_at"]) < _now() or row["disabled"]):
            ip_throttle.failed(ip)
            audit("code_failed", username=(username or "")[:64], ip=ip, conn=conn)
            conn.commit()
            raise refused
        user = _row_to_user(row)
        passwords.check_new_password(new_password, user.username)
        # Hashed before the first write: argon2 is slow on purpose, and the write lock is held
        # from the first UPDATE to the commit, so a class setting passwords at once would queue
        new_hash = passwords.hash_password(new_password)
        now = _iso(_now())
        conn.execute("UPDATE account_codes SET used_at = ? WHERE id = ? AND used_at IS NULL", (now, row["code_id"]))
        if conn.execute("SELECT changes()").fetchone()[0] != 1:
            raise refused                   # the same code, used at the same moment elsewhere
        conn.execute("UPDATE users SET password_hash = ?, password_changed_at = ?, failed_logins = 0, "
                     "locked_until = NULL, last_login_at = ?, updated_at = ? WHERE id = ?",
                     (new_hash, now, now, now, user.id))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user.id,))
        audit("code_redeemed", user, ip=ip, conn=conn)
    return get_user(user.id)


def issue_signin_link(user: User, seconds: int = SIGNIN_LINK_SECONDS) -> str:
    """A single-use secret that signs `user` in from this computer (see routers/auth.py)."""
    token = secrets.token_urlsafe(32)
    now = _now()
    with get_db() as conn:
        conn.execute("DELETE FROM account_codes WHERE purpose = 'signin_link' AND expires_at < ?", (_iso(now),))
        conn.execute("""
            INSERT INTO account_codes (id, user_id, purpose, code_hash, created_at, expires_at)
            VALUES (?, ?, 'signin_link', ?, ?, ?)
        """, (str(uuid.uuid4()), user.id, _sha256(token), _iso(now), _iso(now + timedelta(seconds=seconds))))
    return token


def claim_signin_link(token: str) -> Optional[User]:
    """The user a sign-in link is for, once; None if it is unknown, used or expired."""
    now = _iso(_now())
    with get_db() as conn:
        row = conn.execute("""
            UPDATE account_codes SET used_at = ?
            WHERE code_hash = ? AND purpose = 'signin_link' AND used_at IS NULL AND expires_at > ?
            RETURNING user_id
        """, (now, _sha256(token or ""), now)).fetchone()
        if row is None:
            return None
        user_row = conn.execute("SELECT * FROM users WHERE id = ? AND disabled = 0", (row["user_id"],)).fetchone()
    return _row_to_user(user_row) if user_row else None
