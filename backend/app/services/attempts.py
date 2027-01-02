"""
Timed tests: one attempt per student, with the server as the clock.

A student starts the test while it is open; the attempt then ends at
min(start + duration, closes_at) plus any extra time a teacher gives. Work is accepted
until ends_at and GRACE_SECONDS more for the network. When the attempt finishes (the
student finishes it, the time runs out, or a teacher ends it), each problem's latest
saved draft is submitted for the student if it differs from what they last submitted,
so work typed but never submitted still counts. Drafts save every 15 s while typing and
on Run and Submit; the page also saves when the time runs out.

Activity (tab hidden, window left, pastes, leaving full screen, large insertions) is
sent in batches and shown to teachers as a timeline. It is information for a teacher,
never a penalty Satyank applies.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.services import assignments as A
from backend.app.services.auth.accounts import User

logger = logging.getLogger(__name__)

GRACE_SECONDS = 30
MIN_START_SECONDS = 60          # starting later than this before the close is refused
MAX_EVENTS = 2000               # per attempt
MAX_BATCH = 100
MAX_EXTRA_MINUTES = 600
EVENT_KINDS = {
    "started", "finished", "auto_submitted", "extra_time", "ended_by_teacher", "reopened",
    "tab_hidden", "tab_visible", "window_blur", "window_focus", "paste", "paste_blocked", "drop_blocked",
    "large_insert", "fullscreen_exit", "fullscreen_enter", "copy", "online", "offline",
}
CLIENT_KINDS = EVENT_KINDS - {"started", "finished", "auto_submitted", "extra_time", "ended_by_teacher", "reopened"}
# Kinds a teacher is shown as worth a look
FLAGGED = {"tab_hidden", "window_blur", "paste", "paste_blocked", "drop_blocked", "large_insert", "fullscreen_exit"}


class NotFound(LookupError):
    pass


def _iso(dt: datetime) -> str:
    return A._iso(dt)


def _attempt(conn, assignment_id: str, user_id: str):
    return conn.execute("SELECT * FROM assignment_attempts WHERE assignment_id = ? AND user_id = ?",
                        (assignment_id, user_id)).fetchone()


def is_active(att, at: Optional[datetime] = None) -> bool:
    if att is None or att["finished_at"]:
        return False
    return (at or A.now()) <= A.parse_time(att["ends_at"]) + timedelta(seconds=GRACE_SECONDS)


def any_active(conn, user: User) -> bool:
    """Whether the student is taking a timed test now."""
    return any(is_active(att) for att in conn.execute(
        "SELECT * FROM assignment_attempts WHERE user_id = ? AND finished_at IS NULL", (user.id,)))


def describe(att, at: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """What the student's page needs: times, and the server's clock to correct its own."""
    if att is None:
        return None
    at = at or A.now()
    ends = A.parse_time(att["ends_at"])
    return {"started_at": att["started_at"], "ends_at": att["ends_at"], "finished_at": att["finished_at"],
            "finish_reason": att["finish_reason"], "extra_minutes": att["extra_minutes"],
            "server_now": _iso(at), "remaining_seconds": max(0, int((ends - at).total_seconds())),
            "active": is_active(att, at)}


def _log(conn, attempt_id: str, kind: str, detail: Optional[Dict[str, Any]] = None, problem_id: Optional[str] = None,
         at: Optional[datetime] = None) -> None:
    conn.execute("INSERT INTO attempt_events (attempt_id, at, kind, problem_id, detail) VALUES (?, ?, ?, ?, ?)",
                 (attempt_id, _iso(at or A.now()), kind, problem_id, json.dumps(detail) if detail else None))


def _ends_at(a: Dict[str, Any], started: datetime, extra_minutes: int) -> datetime:
    base = started + timedelta(minutes=a["duration_minutes"])
    closes = A.close_time(a)
    if closes and closes < base:
        base = closes
    return base + timedelta(minutes=extra_minutes)


# ─── Students ────────────────────────────────────────────────────────────────

def start(conn, a: Dict[str, Any], user: User) -> Dict[str, Any]:
    """Starts (or returns) the student's attempt. `a` comes from student_portal._load."""
    if a["mode"] != "timed":
        raise UserFacingError("This assignment isn't a timed test.")
    att = _attempt(conn, a["id"], user.id)
    if att is not None:
        return describe(att)
    if a["status"] != "published":
        raise UserFacingError("This test is closed.")
    state = A.window(a)
    if state == "upcoming":
        raise UserFacingError("This test hasn't opened yet.")
    now = A.now()
    closes = A.close_time(a)
    if state == "closed" or (closes and (closes - now).total_seconds() < MIN_START_SECONDS):
        raise UserFacingError("This test has closed: it can't be started any more.")
    ends = _ends_at(a, now, 0)
    aid = str(uuid.uuid4())
    conn.execute("""INSERT INTO assignment_attempts (id, assignment_id, user_id, started_at, ends_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?)""", (aid, a["id"], user.id, _iso(now), _iso(ends), _iso(now)))
    _log(conn, aid, "started", {"minutes": int((ends - now).total_seconds() // 60)}, at=now)
    return describe(_attempt(conn, a["id"], user.id), now)


def current(conn, a: Dict[str, Any], user: User) -> Optional[Dict[str, Any]]:
    return describe(_attempt(conn, a["id"], user.id))


def require_active(conn, a: Dict[str, Any], user: User):
    att = _attempt(conn, a["id"], user.id)
    if att is None:
        raise UserFacingError("Start the test first.")
    if not is_active(att):
        raise UserFacingError("Your time for this test is up.")
    return att


def may_see_problems(conn, a: Dict[str, Any], user: User) -> bool:
    """During the student's attempt, or once the test has closed for everyone."""
    if a["status"] == "archived" or A.window(a) == "closed":
        return True
    return is_active(_attempt(conn, a["id"], user.id))


def finish_mine(assignment_id: str, a: Dict[str, Any], user: User) -> Dict[str, Any]:
    with get_db() as conn:
        att = _attempt(conn, assignment_id, user.id)
        if att is None:
            raise UserFacingError("You haven't started this test.")
    finalize(att["id"], "submitted")
    with get_db() as conn:
        return describe(_attempt(conn, assignment_id, user.id))


def record_events(conn, a: Dict[str, Any], user: User, events: List[Dict[str, Any]], client_now: Optional[float]) -> int:
    """Stores a batch of the page's activity events; returns how many were kept."""
    att = _attempt(conn, a["id"], user.id)
    if att is None:
        return 0
    now = A.now()
    conn.execute("UPDATE assignment_attempts SET last_seen_at = ? WHERE id = ?", (_iso(now), att["id"]))
    if not a.get("log_activity") or att["finished_at"]:
        return 0
    stored = conn.execute("SELECT COUNT(*) FROM attempt_events WHERE attempt_id = ?", (att["id"],)).fetchone()[0]
    room = max(0, MAX_EVENTS - stored)
    started = A.parse_time(att["started_at"])
    problems = {c["problem_id"] for c in A._columns(conn, a)}
    kept = 0
    for e in events[:MAX_BATCH]:
        if kept >= room:
            break
        kind = e.get("kind")
        if kind not in CLIENT_KINDS:
            continue
        # The page's clock may be wrong: place the event by how long ago it happened
        at = now
        t = e.get("t")
        if isinstance(t, (int, float)) and isinstance(client_now, (int, float)):
            ago = max(0.0, min(300.0, (client_now - t) / 1000))
            at = max(started, now - timedelta(seconds=ago))
        detail = {}
        for key in ("chars", "lines", "seconds"):
            v = e.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                detail[key] = int(min(max(v, 0), 10_000_000))
        pid = e.get("problem_id") if e.get("problem_id") in problems else None
        _log(conn, att["id"], kind, detail or None, pid, at)
        kept += 1
    return kept


# ─── Finishing ───────────────────────────────────────────────────────────────

def finalize(attempt_id: str, reason: str) -> int:
    """Finishes the attempt (once) and submits changed drafts; returns how many were submitted.

    Finishing and the automatic submissions are one transaction: if anything stops it (a
    locked database, a restart), the attempt stays unfinished and the next sweep tries again,
    so a student's last code is never left unsubmitted behind a finished attempt."""
    from backend.app.services.auth.accounts import _row_to_user
    from backend.app.services.coding import queue, store, submissions

    now = A.now()
    done = 0
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("UPDATE assignment_attempts SET finished_at = ?, finish_reason = ? "
                           "WHERE id = ? AND finished_at IS NULL RETURNING *", (_iso(now), reason, attempt_id)).fetchone()
        if row is None:
            return 0
        _log(conn, attempt_id, "finished", {"reason": reason} if reason else None, at=now)
        a = A.to_dict(conn.execute("SELECT * FROM assignments WHERE id = ?", (row["assignment_id"],)).fetchone())
        user_row = conn.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()
        if user_row is None or a["kind"] != "coding":
            return 0
        user = _row_to_user(user_row)
        for c in A._columns(conn, a):
            draft = conn.execute("SELECT language, source, updated_at FROM code_drafts WHERE assignment_id = ? "
                                 "AND user_id = ? AND problem_id = ? ORDER BY updated_at DESC LIMIT 1",
                                 (a["id"], row["user_id"], c["problem_id"])).fetchone()
            if draft is None or not draft["source"].strip():
                continue
            last = conn.execute("SELECT language, source FROM code_submissions WHERE assignment_id = ? AND user_id = ? "
                                "AND problem_id = ? AND kind = 'submit' ORDER BY created_at DESC LIMIT 1",
                                (a["id"], row["user_id"], c["problem_id"])).fetchone()
            if last is not None and last["language"] == draft["language"] and last["source"] == draft["source"]:
                continue
            if a["max_submissions"]:
                used = conn.execute("""SELECT COUNT(*) FROM code_submissions s
                                       LEFT JOIN code_judgments j ON j.submission_id = s.id AND j.is_current = 1
                                       WHERE s.assignment_id = ? AND s.user_id = ? AND s.problem_id = ?
                                         AND s.kind = 'submit' AND COALESCE(j.verdict, '') != 'IE'""",
                                    (a["id"], row["user_id"], c["problem_id"])).fetchone()[0]
                if used >= a["max_submissions"]:
                    continue
            # A draft that can never be accepted (a language no longer allowed, too large ...) is
            # skipped, not retried for ever; anything else (a locked database) undoes it all
            conn.execute("SAVEPOINT auto_submit")
            try:
                p = store.get_problem(c["problem_id"], None)
                submissions.create("submit", user, draft["language"], draft["source"].encode("utf-8"), problem=p,
                                   assessment_id=a["code_assessment_id"], student_key=user.id,
                                   student_name=user.display_name, owner_id=a["owner_id"], assignment_id=a["id"],
                                   auto_submitted=True, conn=conn)
            except (UserFacingError, store.NotFound) as exc:
                conn.execute("ROLLBACK TO auto_submit")
                conn.execute("RELEASE auto_submit")
                logger.warning(f"Auto-submit for attempt {attempt_id}, problem {c['problem_id']} skipped: {exc}")
                continue
            conn.execute("RELEASE auto_submit")
            _log(conn, attempt_id, "auto_submitted", None, c["problem_id"])
            done += 1
    if done:
        queue.service.start()
        queue.service.wake()
    return done


def sweep() -> int:
    """Finishes every attempt whose time (and grace) ran out."""
    limit = _iso(A.now() - timedelta(seconds=GRACE_SECONDS))
    with get_db() as conn:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM assignment_attempts WHERE finished_at IS NULL AND ends_at < ?", (limit,))]
    n = 0
    for aid in ids:
        try:
            finalize(aid, "time_up")
            n += 1
        except Exception as exc:  # noqa: BLE001
            logger.error(f"Finishing attempt {aid} failed: {exc}", exc_info=True)
    return n


class _Sweeper:
    """Checks for attempts whose time ran out every few seconds, while the server runs."""

    def __init__(self, interval: float = 5.0):
        self.interval = interval
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="attempt-sweeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                sweep()
            except Exception as exc:  # noqa: BLE001
                logger.error(f"Attempt sweep failed: {exc}", exc_info=True)


sweeper = _Sweeper()


# ─── Teachers ────────────────────────────────────────────────────────────────

def monitor(assignment_id: str, user: User) -> Dict[str, Any]:
    """Every student of the class with their attempt, progress and activity counts."""
    sweep()
    with get_db() as conn:
        row = A._load(conn, assignment_id, user)
        a = A.to_dict(row)
        members = conn.execute("""SELECT u.id, u.username, u.display_name, m.roll_no FROM class_members m
                                  JOIN users u ON u.id = m.user_id WHERE m.class_id = ? AND m.role = 'student'""",
                               (a["class_id"],)).fetchall()
        attempts = {r["user_id"]: r for r in conn.execute(
            "SELECT * FROM assignment_attempts WHERE assignment_id = ?", (assignment_id,))}
        counts: Dict[str, Dict[str, int]] = {}
        for r in conn.execute("""SELECT t.user_id, e.kind, COUNT(*) AS n FROM attempt_events e
                                 JOIN assignment_attempts t ON t.id = e.attempt_id
                                 WHERE t.assignment_id = ? GROUP BY t.user_id, e.kind""", (assignment_id,)):
            counts.setdefault(r["user_id"], {})[r["kind"]] = r["n"]
        cols, by_user = A.scores(conn, a)
    now = A.now()
    students = []
    for m in members:
        att = attempts.get(m["id"])
        st = by_user.get(m["id"], {"cells": {}, "total": 0.0})
        c = counts.get(m["id"], {})
        state = "not_started" if att is None else "active" if is_active(att, now) else "finished"
        students.append({
            "user_id": m["id"], "name": m["display_name"], "username": m["username"], "roll_no": m["roll_no"],
            "state": state, "attempt": describe(att, now),
            "last_seen_at": att["last_seen_at"] if att else None,
            "handed_in": sum(1 for x in st["cells"].values() if x["submissions"]), "total": st["total"],
            "flags": {k: c[k] for k in FLAGGED if c.get(k)},
        })
    students.sort(key=lambda s: (A._roll_key(s["roll_no"]), (s["name"] or "").casefold()))
    return {"assignment": {"id": a["id"], "title": a["title"], "duration_minutes": a["duration_minutes"],
                           "mode": a["mode"], "parts": len(cols)},
            "server_now": _iso(now), "students": students}


def events(assignment_id: str, user: User, student_id: str) -> List[Dict[str, Any]]:
    with get_db() as conn:
        A._load(conn, assignment_id, user)
        att = _attempt(conn, assignment_id, student_id)
        if att is None:
            return []
        rows = conn.execute("SELECT at, kind, problem_id, detail FROM attempt_events WHERE attempt_id = ? ORDER BY at, id",
                            (att["id"],)).fetchall()
    return [{"at": r["at"], "kind": r["kind"], "problem_id": r["problem_id"],
             "detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows]


def give_extra_time(assignment_id: str, user: User, student_id: str, minutes: int) -> Dict[str, Any]:
    """More minutes for one student; an attempt whose time had run out opens again."""
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= MAX_EXTRA_MINUTES:
        raise UserFacingError(f"Give between 1 and {MAX_EXTRA_MINUTES} minutes.")
    with get_db() as conn:
        row = A._load(conn, assignment_id, user)
        A._require_manage(user, row)
        a = A.to_dict(row)
        att = _attempt(conn, assignment_id, student_id)
        if att is None:
            raise UserFacingError("This student hasn't started the test.")
        extra = att["extra_minutes"] + minutes
        if extra > MAX_EXTRA_MINUTES:
            raise UserFacingError(f"A student can have at most {MAX_EXTRA_MINUTES} extra minutes.")
        now = A.now()
        ends = _ends_at(a, A.parse_time(att["started_at"]), extra)
        reopen = att["finished_at"] is not None and ends > now
        conn.execute("UPDATE assignment_attempts SET extra_minutes = ?, ends_at = ?, finished_at = ?, finish_reason = ? "
                     "WHERE id = ?", (extra, _iso(ends), None if reopen else att["finished_at"],
                                      None if reopen else att["finish_reason"], att["id"]))
        _log(conn, att["id"], "extra_time", {"minutes": minutes}, at=now)
        if reopen:
            _log(conn, att["id"], "reopened", None, at=now)
    return monitor(assignment_id, user)


def end_attempt(assignment_id: str, user: User, student_id: str) -> Dict[str, Any]:
    with get_db() as conn:
        row = A._load(conn, assignment_id, user)
        A._require_manage(user, row)
        att = _attempt(conn, assignment_id, student_id)
        if att is None or att["finished_at"]:
            raise UserFacingError("This student has no test in progress.")
        _log(conn, att["id"], "ended_by_teacher", None)
        conn.execute("UPDATE assignment_attempts SET ends_at = ? WHERE id = ?", (_iso(A.now()), att["id"]))
    finalize(att["id"], "teacher")
    return monitor(assignment_id, user)
