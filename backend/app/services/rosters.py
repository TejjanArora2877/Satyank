"""
Roster import: students from a CSV file or a Google Classroom / Microsoft Teams class.

Each row becomes a student in the class. A row is matched to an existing account by email
(then by username, if the file has one); otherwise a student account is made, with a
username taken from the email, the roll number or the name, and a one-time code to set a
password (shown once, for the printable sign-in sheet). A staff account is never turned
into a student, and nothing is changed for a row that has an error.

Imports are previewed first (dry run): the same planning code runs, so what the preview
says is what the import does.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.services import classes
from backend.app.services.auth import accounts
from backend.app.services.auth.accounts import USERNAME, AccountError, User

MAX_ROWS = 2000
MAX_CSV_BYTES = 2 * 1024 * 1024

HEADERS = {
    "roll_no": ("roll", "roll no", "roll number", "roll_no", "rollno", "roll no.", "id", "student id", "student_id",
                "enrollment", "enrollment no", "enrolment no", "enrollment number", "admission no", "prn", "usn",
                "register no", "registration no", "reg no", "sr no"),
    "name": ("name", "full name", "student name", "student", "display name", "full_name", "student_name"),
    "first": ("first name", "first", "given name", "firstname", "first_name"),
    "last": ("last name", "last", "surname", "family name", "lastname", "last_name"),
    "email": ("email", "e-mail", "mail", "email address", "e-mail address", "email id", "email_id", "emailaddress"),
    "username": ("username", "user name", "login", "user", "user_name"),
}
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class RosterRow:
    line: int
    name: str
    roll_no: str = ""
    email: Optional[str] = None
    username: Optional[str] = None
    external_id: Optional[str] = None
    # Planned outcome
    action: str = ""            # new | existing | in_class | error
    message: str = ""
    user_id: Optional[str] = None
    planned_username: Optional[str] = None
    code: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    def public(self) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("extra")
        return d


def _norm_header(h: str) -> str:
    return re.sub(r"\s+", " ", (h or "").strip().strip("\ufeff").lower().replace("_", " ")).strip(" .:#")


def _decode(data: bytes) -> str:
    if len(data) > MAX_CSV_BYTES:
        raise UserFacingError("The roster file is too large (at most 2 MB).")
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            text = data.decode(enc)
            if enc == "utf-16" and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
            return text
        except UnicodeDecodeError:
            continue
    raise UserFacingError("The roster file isn't text. Save it from your spreadsheet as CSV.")


def parse_csv(data: bytes) -> List[RosterRow]:
    """Rows of a roster CSV (comma, semicolon or tab separated; with or without a header)."""
    text = _decode(data)
    if b"\x00" in data and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise UserFacingError("The roster file isn't text. Save it from your spreadsheet as CSV.")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    if not rows:
        raise UserFacingError("The roster file is empty.")
    lookup = {alias: key for key, aliases in HEADERS.items() for alias in aliases}
    header = [lookup.get(_norm_header(h)) for h in rows[0]]
    start = 1
    if not any(header):
        # No header: roll number, name, email (an email anywhere is found by its shape)
        header = ["roll_no", "name", "email"][:len(rows[0])]
        if len(rows[0]) == 1:
            header = ["name"]
        start = 0
    elif "name" not in header and not ("first" in header or "last" in header):
        raise UserFacingError("The roster needs a name column (for example a header called Name).")
    if len(rows) - start > MAX_ROWS:
        raise UserFacingError(f"A roster can have at most {MAX_ROWS} students.")
    out = []
    for index, r in enumerate(rows[start:], start=start + 1):
        cells: Dict[str, str] = {}
        for key, value in zip(header, r):
            if key and value.strip() and key not in cells:
                cells[key] = value.strip()
        name = cells.get("name") or " ".join(x for x in (cells.get("first"), cells.get("last")) if x)
        email = cells.get("email")
        if not email:
            email = next((c.strip() for c in r if EMAIL.match(c.strip())), None)
        out.append(RosterRow(line=index, name=name, roll_no=cells.get("roll_no", "")[:40],
                             email=email, username=cells.get("username")))
    return out


def _slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9._-]+", ".", ascii_text.strip().lower()).strip("._-")
    return re.sub(r"\.{2,}", ".", slug)[:40]


def _username_for(row: RosterRow, taken: set) -> str:
    candidates = []
    if row.username:
        candidates.append(row.username.strip())
    if row.email:
        candidates.append(_slug(row.email.split("@")[0]))
    if row.roll_no:
        candidates.append(_slug(row.roll_no))
    candidates.append(_slug(row.name))
    base = next((c for c in candidates if c and USERNAME.match(c)), None) or "student"
    if len(base) < 2:
        base = f"student-{base}"
    name, n = base, 2
    while name.casefold() in taken or accounts.find_user(name):
        name = f"{base[:58]}-{n}"
        n += 1
    taken.add(name.casefold())
    return name


def plan(class_id: str, user: User, rows: List[RosterRow]) -> List[RosterRow]:
    """Fills in each row's action without changing anything."""
    with get_db() as conn:
        classes._load(conn, class_id, user)
        in_class = {r["user_id"] for r in conn.execute("SELECT user_id FROM class_members WHERE class_id = ?", (class_id,))}
        by_email = {r["email"].casefold(): r for r in conn.execute("SELECT * FROM users WHERE email IS NOT NULL")}
        by_external = {r["external_id"]: r["user_id"] for r in conn.execute(
            "SELECT external_id, user_id FROM class_members WHERE class_id = ? AND external_id IS NOT NULL", (class_id,))}
    taken: set = set()
    seen_emails: set = set()
    for row in rows:
        row.name = (row.name or "").strip()[:120]
        if not row.name:
            row.action, row.message = "error", "No name."
            continue
        if row.email:
            row.email = row.email.strip()
            if not EMAIL.match(row.email) or len(row.email) > 254:
                row.action, row.message = "error", f"“{row.email}” isn't an email address."
                continue
            if row.email.casefold() in seen_emails:
                row.action, row.message = "error", "The same email is on an earlier row."
                continue
            seen_emails.add(row.email.casefold())
        match = None
        if row.external_id and row.external_id in by_external:
            match = accounts.get_user(by_external[row.external_id])
        if match is None and row.email and row.email.casefold() in by_email:
            match = accounts.get_user(by_email[row.email.casefold()]["id"])
        if match is None and row.username:
            found = accounts.find_user(row.username.strip())
            # A username alone only matches an account without an email, or with the same one
            if found and (not found.email or (row.email and found.email.casefold() == row.email.casefold())):
                match = found
        if match is not None:
            if match.is_staff:
                row.action, row.message = "error", f"{match.username} is a teacher or admin account."
                continue
            if match.disabled:
                row.action, row.message = "error", f"{match.username} is turned off. An admin can turn it back on."
                continue
            row.user_id, row.planned_username = match.id, match.username
            row.action = "in_class" if match.id in in_class else "existing"
            row.message = "Already in this class." if row.action == "in_class" else "Has an account: added to the class."
            continue
        row.action = "new"
        row.planned_username = _username_for(row, taken)
        row.message = "A new student account, with a one-time code."
    return rows


def apply(class_id: str, user: User, rows: List[RosterRow]) -> Dict[str, Any]:
    """Imports planned rows: new accounts get codes. Returns the rows and counts."""
    rows = plan(class_id, user, rows)
    for row in rows:
        if row.action == "error":
            continue
        try:
            if row.action == "new":
                student = accounts.create_user(row.planned_username, row.name, "student", email=row.email, actor=user)
                row.user_id = student.id
                row.code = accounts.issue_password_code(student, actor=user)
            with get_db() as conn:
                classes.add_student(conn, class_id, row.user_id, user, row.roll_no, row.external_id)
        except AccountError as exc:
            row.action, row.message, row.code = "error", str(exc), None
    counts: Dict[str, int] = {}
    for row in rows:
        counts[row.action] = counts.get(row.action, 0) + 1
    return {"rows": [r.public() for r in rows], "counts": counts}


def preview(class_id: str, user: User, rows: List[RosterRow]) -> Dict[str, Any]:
    rows = plan(class_id, user, rows)
    counts: Dict[str, int] = {}
    for row in rows:
        counts[row.action] = counts.get(row.action, 0) + 1
    return {"rows": [r.public() for r in rows], "counts": counts}


def add_one(class_id: str, user: User, name: str, roll_no: str = "", email: Optional[str] = None,
            username: Optional[str] = None) -> Dict[str, Any]:
    result = apply(class_id, user, [RosterRow(line=1, name=name, roll_no=(roll_no or "").strip()[:40],
                                              email=(email or "").strip() or None,
                                              username=(username or "").strip() or None)])
    row = result["rows"][0]
    if row["action"] == "error":
        raise UserFacingError(row["message"])
    return row


def school_rows(provider: str, external_class_id: str) -> List[RosterRow]:
    from backend.app.services.connectors import get_connector

    entries = get_connector(provider).list_roster(external_class_id)
    if not entries:
        raise UserFacingError("That class has no students yet.")
    return [RosterRow(line=i + 1, name=e.name, email=e.email, external_id=f"{provider}:{e.external_id}")
            for i, e in enumerate(entries[:MAX_ROWS])]
