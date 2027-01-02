"""
Asking to join a class: a student asks, one of the class's teachers decides.

Two kinds of student ask:
    a newcomer      no account yet. They show the join code, choose a class, a username and a
                    password. The account is made only when a teacher approves; until then
                    signing in says that the request is waiting.
    a signed-in student, for another class of the same teacher's computer or school.

The join code keeps strangers from reading class names or sending requests. In Individual
mode it is the classroom code (the student's app passes it along, see desktop_classroom.py);
in a School an admin turns on a code of its own, which can be changed or turned off.
"""
from __future__ import annotations

import hmac
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from backend import classroom_code
from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.services import classes, classroom
from backend.app.services.auth import accounts, passwords
from backend.app.services.auth.accounts import User

MAX_WAITING_PER_CLASS = 300
MAX_PER_ADDRESS_PER_HOUR = 60        # a lab's computers can share one address
KEEP_DECLINED_DAYS = 30
JOIN_CODE_KEY = "school_join_code"

NotFound = classes.NotFound
code_throttle = accounts._IpThrottle()


class WrongCode(UserFacingError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ─── The join code ───────────────────────────────────────────────────────────

def school_code() -> Optional[str]:
    """The School's join code; None while an admin hasn't turned it on."""
    with get_db() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (JOIN_CODE_KEY,)).fetchone()
    return row["value"] if row else None


def new_school_code(actor: User) -> str:
    """Turns the code on, or replaces it: the earlier one stops working."""
    if settings.SATYANK_MODE != "enterprise":
        raise UserFacingError("Only a school has its own join code: here the classroom code is used.")
    chars = "".join(secrets.choice(classroom_code.ALPHABET) for _ in range(classroom_code.LENGTH))
    code = f"{chars[:4]}-{chars[4:]}"
    with get_db() as conn:
        conn.execute("INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                     "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                     (JOIN_CODE_KEY, code, _now().isoformat()))
        accounts.audit("join_code_changed", actor=actor, conn=conn)
    return code


def remove_school_code(actor: User) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (JOIN_CODE_KEY,))
        accounts.audit("join_code_removed", actor=actor, conn=conn)


def _expected_code() -> Optional[str]:
    if settings.SATYANK_MODE == "enterprise":
        return school_code()
    return classroom.host.status().get("code")


def newcomers_can_ask() -> bool:
    return _expected_code() is not None


def check_code(given: Optional[str], ip: str = "") -> None:
    wait = code_throttle.blocked_for(ip) if ip else 0
    if wait:
        raise WrongCode(f"Too many wrong codes from this device. Try again in {wait // 60 + 1} minutes.")
    expected = _expected_code()
    if expected is None:
        raise WrongCode("Asking to join isn't turned on here. Ask your teacher to add you.")
    try:
        ok = hmac.compare_digest(classroom_code.normalize(given or ""), expected)
    except ValueError as e:
        raise WrongCode(str(e).replace("classroom code", "code")) from None
    if not ok:
        if ip:
            code_throttle.failed(ip)
        raise WrongCode("That code isn't right. Check it with your teacher.")


# ─── Asking ──────────────────────────────────────────────────────────────────

_OPEN = """SELECT c.id, c.name, c.section,
                  (SELECT GROUP_CONCAT(u.display_name, ', ') FROM class_members t JOIN users u ON u.id = t.user_id
                   WHERE t.class_id = c.id AND t.role = 'teacher') AS teachers
           FROM classes c WHERE c.archived = 0 AND c.accepts_requests = 1"""


def open_classes() -> List[Dict[str, Any]]:
    """For a newcomer who has shown the code."""
    with get_db() as conn:
        return [dict(r) for r in conn.execute(_OPEN + " ORDER BY c.name COLLATE NOCASE, c.section")]


def open_to(user: User) -> List[Dict[str, Any]]:
    """Classes a signed-in student isn't in: those that take requests, and those already asked."""
    with get_db() as conn:
        asked = {r["class_id"]: r["status"] for r in conn.execute(
            "SELECT class_id, status FROM class_join_requests WHERE user_id = ? AND status != 'approved' "
            "ORDER BY created_at", (user.id,))}
        rows = conn.execute(_OPEN + """ AND NOT EXISTS (SELECT 1 FROM class_members m WHERE m.class_id = c.id
                                        AND m.user_id = ?) ORDER BY c.name COLLATE NOCASE, c.section""",
                            (user.id,)).fetchall()
    return [{**dict(r), "request": asked.get(r["id"])} for r in rows]


def _prune(conn) -> None:
    cutoff = (_now() - timedelta(days=KEEP_DECLINED_DAYS)).isoformat()
    conn.execute("DELETE FROM class_join_requests WHERE status = 'declined' AND decided_at < ?", (cutoff,))


def _check_room(conn, class_id: str, ip: str) -> None:
    if conn.execute(_OPEN + " AND c.id = ?", (class_id,)).fetchone() is None:
        raise NotFound(class_id)
    waiting = conn.execute("SELECT COUNT(*) FROM class_join_requests WHERE class_id = ? AND status = 'pending'",
                           (class_id,)).fetchone()[0]
    if waiting >= MAX_WAITING_PER_CLASS:
        raise UserFacingError("This class has too many requests waiting. Ask your teacher to go through them first.")
    if ip:
        since = (_now() - timedelta(hours=1)).isoformat()
        if conn.execute("SELECT COUNT(*) FROM class_join_requests WHERE ip = ? AND created_at > ?",
                        (ip, since)).fetchone()[0] >= MAX_PER_ADDRESS_PER_HOUR:
            raise UserFacingError("Too many requests from this network in the last hour. Try again later.")


def _clean_roll(roll_no: str) -> str:
    return (roll_no or "").strip()[:40]


def ask_as_newcomer(class_id: str, name: str, roll_no: str, username: str, password: str, ip: str = "") -> Dict[str, Any]:
    """Call check_code first."""
    name = (name or "").strip()
    if not name or len(name) > 120:
        raise UserFacingError("Type your name (at most 120 characters).")
    username = accounts._check_username(username)
    passwords.check_new_password(password, username)
    hashed = passwords.hash_password(password)      # slow on purpose: before the write lock
    taken = UserFacingError(f"The username {username} is taken. Choose another, or sign in if it is yours.")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _prune(conn)
        _check_room(conn, class_id, ip)
        if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            raise taken
        try:
            conn.execute("""INSERT INTO class_join_requests (id, class_id, display_name, roll_no, username, password_hash,
                                                             ip, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                         (str(uuid.uuid4()), class_id, name, _clean_roll(roll_no), username, hashed, ip,
                          _now().isoformat()))
        except sqlite3.IntegrityError:
            raise taken from None
        accounts.audit("join_requested", username=username, ip=ip, conn=conn)
    return {"status": "pending", "username": username}


def ask(class_id: str, user: User, roll_no: str = "") -> Dict[str, Any]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _check_room(conn, class_id, "")
        if conn.execute("SELECT 1 FROM class_members WHERE class_id = ? AND user_id = ?", (class_id, user.id)).fetchone():
            raise UserFacingError("You're already in this class.")
        conn.execute("DELETE FROM class_join_requests WHERE class_id = ? AND user_id = ? AND status = 'declined'",
                     (class_id, user.id))
        # Asking twice is the same as asking once
        conn.execute("""INSERT OR IGNORE INTO class_join_requests (id, class_id, user_id, display_name, roll_no, username,
                                                                   created_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                     (str(uuid.uuid4()), class_id, user.id, user.display_name, _clean_roll(roll_no), user.username,
                      _now().isoformat()))
    return {"status": "pending"}


def withdraw(class_id: str, user: User) -> Dict[str, Any]:
    with get_db() as conn:
        if not conn.execute("DELETE FROM class_join_requests WHERE class_id = ? AND user_id = ? AND status = 'pending'",
                            (class_id, user.id)).rowcount:
            raise NotFound(class_id)
    return {"status": None}


# ─── Deciding ────────────────────────────────────────────────────────────────

def waiting_count(user: User) -> int:
    where, params = classes._visible(user)
    with get_db() as conn:
        return conn.execute(f"""SELECT COUNT(*) FROM class_join_requests r JOIN classes c ON c.id = r.class_id
                                WHERE r.status = 'pending' AND c.archived = 0 AND {where}""", params).fetchone()[0]


def list_waiting(class_id: str, user: User) -> List[Dict[str, Any]]:
    with get_db() as conn:
        classes._load(conn, class_id, user)
        rows = conn.execute("""SELECT id, user_id, display_name, roll_no, username, created_at FROM class_join_requests
                               WHERE class_id = ? AND status = 'pending' ORDER BY created_at""", (class_id,)).fetchall()
    return [{**{k: r[k] for k in ("id", "display_name", "roll_no", "username", "created_at")},
             "has_account": r["user_id"] is not None} for r in rows]


def decide(class_id: str, request_id: str, user: User, approve: bool) -> Dict[str, Any]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")          # two teachers deciding at once: the second finds it gone
        classes._load(conn, class_id, user)
        r = conn.execute("SELECT * FROM class_join_requests WHERE id = ? AND class_id = ? AND status = 'pending'",
                         (request_id, class_id)).fetchone()
        if r is None:
            raise NotFound(request_id)
        student_id = r["user_id"]
        if approve:
            if student_id is None:
                student_id = accounts.create_user(r["username"], r["display_name"], "student", actor=user,
                                                  password_hash=r["password_hash"], conn=conn).id
            classes.add_student(conn, class_id, student_id, user, r["roll_no"])
        # A declined newcomer's hash stays a while, so signing in can tell them (see outcome_for)
        conn.execute("UPDATE class_join_requests SET status = ?, decided_at = ?, decided_by = ?, user_id = ?, "
                     "password_hash = CASE WHEN ? THEN NULL ELSE password_hash END WHERE id = ?",
                     ("approved" if approve else "declined", _now().isoformat(), user.id, student_id, approve, request_id))
        accounts.audit("join_approved" if approve else "join_declined", username=r["username"], actor=user, conn=conn)
    return {"status": "approved" if approve else "declined"}
