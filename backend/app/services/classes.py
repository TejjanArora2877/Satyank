"""
Classes: a teacher's group of students, with their roll numbers.

Who sees what: admins every class; a teacher the classes they own or teach in; students
(M5) the classes they belong to. A class's owner and admins change its teachers and
delete it; any of its teachers manages its students. Removing a student from a class
never deletes their account (they may be in other classes, and their work stays).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.services.auth import accounts
from backend.app.services.auth.accounts import User

MAX_NAME = 120


class NotFound(LookupError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _visible(user: User) -> tuple[str, list]:
    if user.manages_all:
        return "1=1", []
    return ("(c.owner_id = ? OR EXISTS (SELECT 1 FROM class_members m WHERE m.class_id = c.id "
            "AND m.user_id = ? AND m.role = 'teacher'))"), [user.id, user.id]


def _load(conn, class_id: str, user: User):
    where, params = _visible(user)
    row = conn.execute(f"SELECT c.* FROM classes c WHERE c.id = ? AND {where}", [class_id, *params]).fetchone()
    if row is None:
        raise NotFound(class_id)
    return row


def _may_manage_class(user: User, row) -> bool:
    return user.manages_all or row["owner_id"] == user.id


def _clean_text(value: Optional[str], label: str, limit: int, required: bool = False) -> str:
    text = (value or "").strip()
    if required and not text:
        raise UserFacingError(f"Give the class a {label}.")
    if len(text) > limit:
        raise UserFacingError(f"The {label} is too long (at most {limit} characters).")
    return text


# ─── Classes ─────────────────────────────────────────────────────────────────

def create_class(user: User, name: str, section: str = "", description: str = "") -> Dict[str, Any]:
    cid = str(uuid.uuid4())
    now = _now()
    with get_db() as conn:
        conn.execute("INSERT INTO classes (id, owner_id, name, section, description, created_at, updated_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (cid, user.id, _clean_text(name, "name", MAX_NAME, True), _clean_text(section, "section", 60),
                      _clean_text(description, "description", 2000), now, now))
        conn.execute("INSERT INTO class_members (class_id, user_id, role, added_by, added_at) VALUES (?, ?, 'teacher', ?, ?)",
                     (cid, user.id, user.id, now))
    return get_class(cid, user)


def list_classes(user: User, include_archived: bool = False) -> List[Dict[str, Any]]:
    where, params = _visible(user)
    sql = f"""SELECT c.*, (SELECT COUNT(*) FROM class_members m WHERE m.class_id = c.id AND m.role = 'student') AS students,
                     (SELECT COUNT(*) FROM class_join_requests r WHERE r.class_id = c.id AND r.status = 'pending') AS requests,
                     u.display_name AS owner_name
              FROM classes c LEFT JOIN users u ON u.id = c.owner_id WHERE {where}"""
    if not include_archived:
        sql += " AND c.archived = 0"
    sql += " ORDER BY c.archived, c.name COLLATE NOCASE"
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{**dict(r), "archived": bool(r["archived"]), "accepts_requests": bool(r["accepts_requests"])} for r in rows]


def get_class(class_id: str, user: User) -> Dict[str, Any]:
    with get_db() as conn:
        row = _load(conn, class_id, user)
        members = conn.execute("""
            SELECT m.user_id, m.role AS class_role, m.roll_no, m.external_id, m.added_at,
                   u.username, u.display_name, u.email, u.role, u.disabled, u.last_login_at,
                   u.password_hash IS NOT NULL AS has_password,
                   EXISTS (SELECT 1 FROM user_identities i WHERE i.user_id = u.id) AS has_identity
            FROM class_members m JOIN users u ON u.id = m.user_id
            WHERE m.class_id = ?
            ORDER BY m.role DESC, CASE WHEN m.roll_no = '' THEN 1 ELSE 0 END, LENGTH(m.roll_no), m.roll_no,
                     u.display_name COLLATE NOCASE
        """, (class_id,)).fetchall()
    out = {**dict(row), "archived": bool(row["archived"]),
           "accepts_requests": bool(row["accepts_requests"]), "can_manage": _may_manage_class(user, row)}
    out["members"] = [{**dict(m), "disabled": bool(m["disabled"]), "has_password": bool(m["has_password"]),
                       "has_identity": bool(m["has_identity"]),
                       # Can sign in: a password, or an organization account linked to them
                       "signed_up": bool(m["has_password"] or m["has_identity"])} for m in members]
    out["students"] = sum(1 for m in members if m["class_role"] == "student")
    return out


def update_class(class_id: str, user: User, *, name: Optional[str] = None, section: Optional[str] = None,
                 description: Optional[str] = None, archived: Optional[bool] = None,
                 accepts_requests: Optional[bool] = None) -> Dict[str, Any]:
    changes: Dict[str, Any] = {}
    if name is not None:
        changes["name"] = _clean_text(name, "name", MAX_NAME, True)
    if section is not None:
        changes["section"] = _clean_text(section, "section", 60)
    if description is not None:
        changes["description"] = _clean_text(description, "description", 2000)
    if archived is not None:
        changes["archived"] = 1 if archived else 0
    if accepts_requests is not None:
        changes["accepts_requests"] = 1 if accepts_requests else 0
    with get_db() as conn:
        _load(conn, class_id, user)
        if changes:
            changes["updated_at"] = _now()
            conn.execute(f"UPDATE classes SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                         [*changes.values(), class_id])
    return get_class(class_id, user)


def delete_class(class_id: str, user: User) -> None:
    with get_db() as conn:
        row = _load(conn, class_id, user)
        if not _may_manage_class(user, row):
            raise UserFacingError("Only the class's owner or an admin can delete it.")
        conn.execute("DELETE FROM classes WHERE id = ?", (class_id,))


def link_school_class(class_id: str, user: User, provider: str, external_id: str, external_name: str) -> None:
    with get_db() as conn:
        _load(conn, class_id, user)
        conn.execute("UPDATE classes SET provider = ?, external_id = ?, external_name = ?, updated_at = ? WHERE id = ?",
                     (provider, external_id, external_name[:200], _now(), class_id))


# ─── Members ─────────────────────────────────────────────────────────────────

def add_teacher(class_id: str, user: User, username: str) -> Dict[str, Any]:
    with get_db() as conn:
        row = _load(conn, class_id, user)
        if not _may_manage_class(user, row):
            raise UserFacingError("Only the class's owner or an admin can add teachers.")
    target = accounts.find_user((username or "").strip())
    if target is None or target.disabled:
        raise UserFacingError(f"There is no account called {username}.")
    if not target.is_staff:
        raise UserFacingError(f"{target.display_name} has a student account; only teachers can teach a class.")
    with get_db() as conn:
        conn.execute("""INSERT INTO class_members (class_id, user_id, role, added_by, added_at) VALUES (?, ?, 'teacher', ?, ?)
                        ON CONFLICT (class_id, user_id) DO UPDATE SET role = 'teacher'""",
                     (class_id, target.id, user.id, _now()))
    return get_class(class_id, user)


def add_student(conn, class_id: str, student_id: str, actor: User, roll_no: str = "",
                external_id: Optional[str] = None) -> bool:
    """Adds (or updates) a student's membership; True if they were not in the class."""
    existing = conn.execute("SELECT role FROM class_members WHERE class_id = ? AND user_id = ?",
                            (class_id, student_id)).fetchone()
    if existing:
        conn.execute("UPDATE class_members SET roll_no = CASE WHEN ? != '' THEN ? ELSE roll_no END, "
                     "external_id = COALESCE(?, external_id) WHERE class_id = ? AND user_id = ?",
                     (roll_no, roll_no, external_id, class_id, student_id))
        return False
    conn.execute("INSERT INTO class_members (class_id, user_id, role, roll_no, external_id, added_by, added_at) "
                 "VALUES (?, ?, 'student', ?, ?, ?, ?)", (class_id, student_id, roll_no, external_id, actor.id, _now()))
    return True


def update_member(class_id: str, user: User, member_id: str, roll_no: str) -> Dict[str, Any]:
    roll_no = _clean_text(roll_no, "roll number", 40)
    with get_db() as conn:
        _load(conn, class_id, user)
        if not conn.execute("UPDATE class_members SET roll_no = ? WHERE class_id = ? AND user_id = ? AND role = 'student'",
                            (roll_no, class_id, member_id)).rowcount:
            raise NotFound(member_id)
    return get_class(class_id, user)


def remove_member(class_id: str, user: User, member_id: str) -> Dict[str, Any]:
    with get_db() as conn:
        row = _load(conn, class_id, user)
        m = conn.execute("SELECT role FROM class_members WHERE class_id = ? AND user_id = ?",
                         (class_id, member_id)).fetchone()
        if m is None:
            raise NotFound(member_id)
        if m["role"] == "teacher":
            if member_id == row["owner_id"]:
                raise UserFacingError("The class's owner can't be removed from it.")
            if not _may_manage_class(user, row):
                raise UserFacingError("Only the class's owner or an admin can remove teachers.")
        conn.execute("DELETE FROM class_members WHERE class_id = ? AND user_id = ?", (class_id, member_id))
    return get_class(class_id, user)


def issue_codes(class_id: str, user: User, member_ids: List[str]) -> List[Dict[str, Any]]:
    """New one-time codes for students of this class (each replaces the student's earlier code)."""
    with get_db() as conn:
        _load(conn, class_id, user)
        rows = conn.execute(f"""SELECT m.user_id, m.roll_no FROM class_members m
                                WHERE m.class_id = ? AND m.role = 'student'
                                AND m.user_id IN ({','.join('?' * len(member_ids))})""",
                            [class_id, *member_ids]).fetchall() if member_ids else []
        if not user.manages_all:
            # A new code lets whoever holds it set the password: a teacher may make one only for
            # students they teach in every class, or a teacher could enrol another teacher's
            # student in a class of their own and take over the account.
            shared = [r["user_id"] for r in rows if conn.execute(
                """SELECT 1 FROM class_members s WHERE s.user_id = ? AND s.role = 'student'
                   AND NOT EXISTS (SELECT 1 FROM class_members t WHERE t.class_id = s.class_id
                                   AND t.user_id = ? AND t.role = 'teacher')
                   AND NOT EXISTS (SELECT 1 FROM classes c WHERE c.id = s.class_id AND c.owner_id = ?)
                   LIMIT 1""", (r["user_id"], user.id, user.id)).fetchone()]
            if shared:
                names = [u.username for u in (accounts.get_user(i) for i in shared) if u]
                raise UserFacingError(
                    f"{', '.join(names[:5])}{' and others' if len(names) > 5 else ''} also "
                    f"{'is' if len(names) == 1 else 'are'} in another teacher's class. Ask an admin "
                    "to make a new code for them.")
    out = []
    for r in rows:
        student = accounts.get_user(r["user_id"])
        if student is None or student.disabled or student.is_staff:
            continue
        out.append({"user": student.public(), "roll_no": r["roll_no"],
                    "code": accounts.issue_password_code(student, actor=user)})
    return out


def student_class_ids(user: User) -> List[str]:
    with get_db() as conn:
        return [r["class_id"] for r in conn.execute(
            "SELECT class_id FROM class_members WHERE user_id = ? AND role = 'student'", (user.id,))]
