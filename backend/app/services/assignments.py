"""
Assignments: work a teacher sets for one class.

    coding    the problems of a code assessment, solved in Satyank's editor
    written   a written assessment; each student uploads a file (or pastes text) and the
              written grading engine grades it, exactly as it grades a teacher's upload

Dates (all optional, stored in UTC):
    opens_at   students see the work from then on
    due_at     submissions after it are late; each started day late costs
               late_penalty_pct percent of the points, up to late_penalty_cap_pct
    closes_at  the last moment to submit (it defaults to due_at, so without it nothing
               is accepted late)

Scores: each problem's (or the written work's) score is the best or the last submission,
by score_rule, after its late penalty, plus the teacher's adjustments, kept between 0 and
the points. Judge errors and failed gradings never count and are never charged against
max_submissions. Students see their points once grades are released (release_policy),
and see the tests of what they submitted as feedback_policy allows (student_work.py).
"""
from __future__ import annotations

import csv
import io
import json
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.services.auth.accounts import User
from backend.app.services.coding import assessments as code_assessments, store as code_store
from backend.app.services.coding.languages import registry

KINDS = ("coding", "written")
SCORE_RULES = ("best", "last")
FEEDBACK_POLICIES = ("samples", "counts", "verdicts", "first_failing")
RELEASE_POLICIES = ("immediate", "after_close", "manual")
STATUSES = ("draft", "published", "archived")
MAX_TITLE = 200
MAX_INSTRUCTIONS = 20_000


class NotFound(LookupError):
    pass


def now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ─── Access ──────────────────────────────────────────────────────────────────

def _teaches(user: User) -> Tuple[str, list]:
    """A condition on classes c: the user teaches the class (admins: every class)."""
    if user.manages_all:
        return "1=1", []
    return ("(c.owner_id = ? OR EXISTS (SELECT 1 FROM class_members m WHERE m.class_id = c.id "
            "AND m.user_id = ? AND m.role = 'teacher'))"), [user.id, user.id]


def _load(conn, assignment_id: str, user: User):
    where, params = _teaches(user)
    row = conn.execute(f"""SELECT a.*, c.name AS class_name, c.owner_id AS class_owner_id FROM assignments a
                           JOIN classes c ON c.id = a.class_id WHERE a.id = ? AND {where}""",
                       [assignment_id, *params]).fetchone()
    if row is None:
        raise NotFound(assignment_id)
    return row


def _may_manage(user: User, row) -> bool:
    return user.manages_all or user.id in (row["owner_id"], row["class_owner_id"])


def _require_manage(user: User, row) -> None:
    if not _may_manage(user, row):
        raise UserFacingError("Only the teacher who set this assignment, the class's owner or an admin can change it.")


# ─── Reading ─────────────────────────────────────────────────────────────────

def to_dict(row) -> Dict[str, Any]:
    a = dict(row)
    a["languages"] = json.loads(a["languages"]) if a.get("languages") else []
    for flag in ("block_paste", "require_fullscreen", "log_activity"):
        a[flag] = bool(a.get(flag))
    return a


def close_time(a: Dict[str, Any]) -> Optional[datetime]:
    return parse_time(a.get("closes_at")) or parse_time(a.get("due_at"))


def window(a: Dict[str, Any], at: Optional[datetime] = None) -> str:
    """upcoming, open or closed (for a published assignment)."""
    at = at or now()
    opens = parse_time(a.get("opens_at"))
    if opens and at < opens:
        return "upcoming"
    closes = close_time(a)
    if closes and at > closes:
        return "closed"
    return "open"


def grades_released(a: Dict[str, Any], at: Optional[datetime] = None) -> bool:
    if a["release_policy"] == "immediate":
        return True
    if a["release_policy"] == "after_close":
        closes = close_time(a)
        return closes is not None and (at or now()) > closes
    return a.get("released_at") is not None


def late_penalty(a: Dict[str, Any], submitted_at: str) -> Tuple[int, float]:
    """(started days late, penalty percent) for a submission made at submitted_at. A timed
    test has no late work: its clock ends each attempt."""
    if a.get("mode") == "timed":
        return 0, 0.0
    due = parse_time(a.get("due_at"))
    at = parse_time(submitted_at)
    if due is None or at is None or at <= due:
        return 0, 0.0
    days = math.ceil((at - due).total_seconds() / 86400)
    return days, min(float(a["late_penalty_cap_pct"]), float(a["late_penalty_pct"]) * days)


def _columns(conn, a: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What the assignment is scored on: its problems, or the written work as one column."""
    if a["kind"] == "coding":
        if not a["code_assessment_id"]:
            return []
        rows = conn.execute("""SELECT ap.problem_id, ap.key, ap.points, p.title FROM code_assessment_problems ap
                               JOIN code_problems p ON p.id = ap.problem_id
                               WHERE ap.assessment_id = ? ORDER BY ap.position""",
                            (a["code_assessment_id"],)).fetchall()
        return [{"problem_id": r["problem_id"], "key": r["key"], "title": r["title"], "points": r["points"]} for r in rows]
    if not a["written_assessment_id"]:
        return []
    row = conn.execute("SELECT title, total_marks FROM assessments WHERE id = ?", (a["written_assessment_id"],)).fetchone()
    return [{"problem_id": "", "key": "", "title": row["title"], "points": row["total_marks"]}] if row else []


def _assessment_title(conn, a: Dict[str, Any]) -> Optional[str]:
    if a["kind"] == "coding" and a["code_assessment_id"]:
        r = conn.execute("SELECT title FROM code_assessments WHERE id = ?", (a["code_assessment_id"],)).fetchone()
    elif a["kind"] == "written" and a["written_assessment_id"]:
        r = conn.execute("SELECT title FROM assessments WHERE id = ?", (a["written_assessment_id"],)).fetchone()
    else:
        r = None
    return r["title"] if r else None


def _summary(conn, row) -> Dict[str, Any]:
    a = to_dict(row)
    a["assessment_title"] = _assessment_title(conn, a)
    a["window"] = window(a)
    a["grades_released"] = grades_released(a)
    a["students"] = conn.execute("SELECT COUNT(*) FROM class_members WHERE class_id = ? AND role = 'student'",
                                 (a["class_id"],)).fetchone()[0]
    if a["kind"] == "coding":
        a["submitted"] = conn.execute("SELECT COUNT(DISTINCT user_id) FROM code_submissions WHERE assignment_id = ? "
                                      "AND kind = 'submit'", (a["id"],)).fetchone()[0]
    else:
        a["submitted"] = conn.execute("SELECT COUNT(DISTINCT user_id) FROM written_submissions WHERE assignment_id = ?",
                                      (a["id"],)).fetchone()[0]
    return a


def list_assignments(user: User, class_id: Optional[str] = None) -> List[Dict[str, Any]]:
    where, params = _teaches(user)
    sql = f"""SELECT a.*, c.name AS class_name, c.owner_id AS class_owner_id FROM assignments a
              JOIN classes c ON c.id = a.class_id WHERE {where}"""
    if class_id:
        sql += " AND a.class_id = ?"
        params = [*params, class_id]
    sql += " ORDER BY a.status = 'archived', COALESCE(a.due_at, a.created_at) DESC"
    with get_db() as conn:
        return [_summary(conn, r) for r in conn.execute(sql, params).fetchall()]


def get_assignment(assignment_id: str, user: User) -> Dict[str, Any]:
    with get_db() as conn:
        row = _load(conn, assignment_id, user)
        a = _summary(conn, row)
        a["columns"] = _columns(conn, a)
        a["can_manage"] = _may_manage(user, row)
    return a


# ─── Changing ────────────────────────────────────────────────────────────────

def _clean(conn, data: Dict[str, Any], user: User, current: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    kind = current["kind"] if current else data.get("kind")
    if kind not in KINDS:
        raise UserFacingError("Choose coding or written work.")
    merged = {**(current or {}), **{k: v for k, v in data.items() if k != "kind"}}

    if "title" in data or current is None:
        title = (data.get("title") or "").strip()
        if not title:
            raise UserFacingError("Give the assignment a title.")
        out["title"] = title[:MAX_TITLE]
    if "instructions" in data:
        out["instructions"] = (data["instructions"] or "").strip()[:MAX_INSTRUCTIONS]
    if "mode" in data:
        if data["mode"] not in ("homework", "timed"):
            raise UserFacingError("Choose homework or a timed test.")
        if data["mode"] == "timed" and kind != "coding":
            raise UserFacingError("Timed tests are for coding work.")
        if current and data["mode"] != current.get("mode") and _has_work(conn, current):
            raise UserFacingError("Students have already handed in work, so it can't change between homework and a timed test.")
        out["mode"] = data["mode"]
    if "duration_minutes" in data:
        v = data["duration_minutes"]
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 600):
            raise UserFacingError("A timed test lasts between 1 and 600 minutes.")
        out["duration_minutes"] = v
    for flag in ("block_paste", "require_fullscreen", "log_activity"):
        if flag in data:
            if not isinstance(data[flag], bool):
                raise UserFacingError("Unknown setting.")
            out[flag] = int(data[flag])

    if kind == "coding" and "code_assessment_id" in data:
        aid = data["code_assessment_id"]
        if aid:
            try:
                code_assessments._load(conn, aid, user)
            except code_assessments.NotFound:
                raise UserFacingError("Choose one of your code assessments.") from None
        out["code_assessment_id"] = aid or None
    if kind == "written" and "written_assessment_id" in data:
        wid = data["written_assessment_id"]
        if wid:
            ok = conn.execute("SELECT 1 FROM assessments WHERE id = ?" + ("" if user.manages_all else
                              " AND (owner_id = ? OR owner_id IS NULL)"),
                              (wid,) if user.manages_all else (wid, user.id)).fetchone()
            if not ok:
                raise UserFacingError("Choose one of your written assessments.")
        out["written_assessment_id"] = wid or None
    if current and any(k in out and out[k] != current.get(k) for k in ("code_assessment_id", "written_assessment_id")):
        if _has_work(conn, current):
            raise UserFacingError("Students have already handed in work, so the assessment can't change.")

    for field in ("opens_at", "due_at", "closes_at"):
        if field in data:
            try:
                dt = parse_time(data[field])
            except (TypeError, ValueError):
                raise UserFacingError("A date isn't valid.") from None
            out[field] = _iso(dt) if dt else None
    times = {f: parse_time(out.get(f, merged.get(f))) for f in ("opens_at", "due_at", "closes_at")}
    if times["opens_at"] and times["due_at"] and times["due_at"] <= times["opens_at"]:
        raise UserFacingError("The due date must be after the assignment opens.")
    if times["closes_at"] and times["due_at"] and times["closes_at"] < times["due_at"]:
        raise UserFacingError("Late work can't close before the due date.")
    if times["closes_at"] and times["opens_at"] and times["closes_at"] <= times["opens_at"]:
        raise UserFacingError("The assignment must close after it opens.")

    for field, label in (("late_penalty_pct", "The late penalty"), ("late_penalty_cap_pct", "The late penalty's cap")):
        if field in data:
            v = data[field]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 100:
                raise UserFacingError(f"{label} must be between 0 and 100 percent.")
            out[field] = float(v)
    if "max_submissions" in data:
        v = data["max_submissions"]
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 1000:
            raise UserFacingError("The number of submissions must be between 0 (no limit) and 1000.")
        out["max_submissions"] = v
    for field, allowed, label in (("score_rule", SCORE_RULES, "score rule"),
                                  ("feedback_policy", FEEDBACK_POLICIES, "feedback setting"),
                                  ("release_policy", RELEASE_POLICIES, "release setting")):
        if field in data:
            if data[field] not in allowed:
                raise UserFacingError(f"Unknown {label}.")
            out[field] = data[field]
    if "languages" in data:
        langs = data["languages"] or []
        known = registry.all_languages()
        if not isinstance(langs, list) or any(lid not in known for lid in langs):
            raise UserFacingError("Unknown language.")
        out["languages"] = json.dumps(sorted(set(langs))) if langs else None
    if current is None:
        out["kind"] = kind
    return out


def _has_work(conn, a) -> bool:
    if a["kind"] == "coding":
        return conn.execute("SELECT 1 FROM code_submissions WHERE assignment_id = ? AND kind = 'submit' LIMIT 1",
                            (a["id"],)).fetchone() is not None
    return conn.execute("SELECT 1 FROM written_submissions WHERE assignment_id = ? LIMIT 1", (a["id"],)).fetchone() is not None


def create_assignment(user: User, class_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
    where, params = _teaches(user)
    with get_db() as conn:
        if not conn.execute(f"SELECT 1 FROM classes c WHERE c.id = ? AND {where}", [class_id, *params]).fetchone():
            raise NotFound(class_id)
        fields = _clean(conn, data, user, None)
        aid = str(uuid.uuid4())
        ts = _iso(now())
        fields.update({"id": aid, "class_id": class_id, "owner_id": user.id, "created_at": ts, "updated_at": ts})
        cols = ", ".join(fields)
        conn.execute(f"INSERT INTO assignments ({cols}) VALUES ({', '.join('?' * len(fields))})", list(fields.values()))
    return get_assignment(aid, user)


def update_assignment(assignment_id: str, user: User, data: Dict[str, Any]) -> Dict[str, Any]:
    with get_db() as conn:
        row = _load(conn, assignment_id, user)
        _require_manage(user, row)
        fields = _clean(conn, data, user, to_dict(row))
        if fields:
            fields["updated_at"] = _iso(now())
            sets = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE assignments SET {sets} WHERE id = ?", [*fields.values(), assignment_id])
    return get_assignment(assignment_id, user)


def _publish_problems(conn, a: Dict[str, Any]) -> None:
    if a.get("mode") == "timed" and not a.get("duration_minutes"):
        raise UserFacingError("Set how long the timed test lasts first.")
    if a["kind"] == "coding":
        cols = _columns(conn, a)
        if not cols:
            raise UserFacingError("Choose a code assessment with at least one problem first.")
        for c in cols:
            if not code_store.is_ready(code_store.get_problem(c["problem_id"], None, with_sources=False)):
                raise UserFacingError(f"Problem {c['key']} ({c['title']}) isn't ready: validate it first.")
    elif not _columns(conn, a):
        raise UserFacingError("Choose a written assessment first.")


def set_status(assignment_id: str, user: User, status: str) -> Dict[str, Any]:
    if status not in STATUSES:
        raise UserFacingError("Unknown status.")
    with get_db() as conn:
        row = _load(conn, assignment_id, user)
        _require_manage(user, row)
        a = to_dict(row)
        if status == "published" and a["status"] != "published":
            _publish_problems(conn, a)
        if status == "draft" and a["status"] != "draft" and _has_work(conn, a):
            raise UserFacingError("Students have already handed in work: archive the assignment instead.")
        published_at = a["published_at"] or (_iso(now()) if status == "published" else None)
        conn.execute("UPDATE assignments SET status = ?, published_at = ?, updated_at = ? WHERE id = ?",
                     (status, published_at, _iso(now()), assignment_id))
    return get_assignment(assignment_id, user)


def set_released(assignment_id: str, user: User, released: bool) -> Dict[str, Any]:
    with get_db() as conn:
        row = _load(conn, assignment_id, user)
        _require_manage(user, row)
        if row["release_policy"] != "manual":
            raise UserFacingError("This assignment releases grades by itself: set grades to release by hand first.")
        conn.execute("UPDATE assignments SET released_at = ?, updated_at = ? WHERE id = ?",
                     (_iso(now()) if released else None, _iso(now()), assignment_id))
    return get_assignment(assignment_id, user)


def delete_assignment(assignment_id: str, user: User) -> None:
    """Deletes the assignment and the work handed in for it (grading records are kept)."""
    with get_db() as conn:
        row = _load(conn, assignment_id, user)
        _require_manage(user, row)
        jobs = [r["id"] for r in conn.execute("""SELECT j.id FROM code_judgments j JOIN code_submissions s
                                                 ON s.id = j.submission_id WHERE s.assignment_id = ?""", (assignment_id,))]
        for jid in jobs:
            conn.execute("DELETE FROM code_jobs WHERE ref_id = ? AND status = 'queued'", (jid,))
        conn.execute("DELETE FROM code_submissions WHERE assignment_id = ?", (assignment_id,))
        conn.execute("DELETE FROM assignments WHERE id = ?", (assignment_id,))


# ─── Written work: following its grading ─────────────────────────────────────

def sync_written(conn, assignment_id: str, user_id: Optional[str] = None) -> None:
    """Copies the outcome of finished gradings onto their written submissions."""
    sql = "SELECT id, batch_id FROM written_submissions WHERE assignment_id = ? AND status = 'grading'"
    params: list = [assignment_id]
    if user_id:
        sql += " AND user_id = ?"
        params.append(user_id)
    for ws in conn.execute(sql, params).fetchall():
        item = conn.execute("SELECT i.status, i.result_json, j.status AS job_status, j.error_message FROM batch_items i "
                            "JOIN batch_jobs j ON j.batch_id = i.batch_id WHERE i.batch_id = ? AND i.seq = 0",
                            (ws["batch_id"],)).fetchone()
        if item is None:
            conn.execute("UPDATE written_submissions SET status = 'failed', message = ? WHERE id = ?",
                         ("The grading was lost. Hand the work in again.", ws["id"]))
            continue
        result = json.loads(item["result_json"]) if item["result_json"] else {}
        if item["status"] == "completed" and result.get("record_id"):
            conn.execute("""UPDATE written_submissions SET status = 'graded', record_id = ?, total_score = ?,
                                max_score = ?, graded_at = ? WHERE id = ?""",
                         (result["record_id"], result.get("total_score"), result.get("max_score"), _iso(now()), ws["id"]))
        elif item["status"] in ("failed", "skipped") or (item["status"] == "pending" and item["job_status"] == "failed"):
            conn.execute("UPDATE written_submissions SET status = 'failed', message = ? WHERE id = ?",
                         ((result.get("error_message") or item["error_message"] or "Grading failed.")[:500], ws["id"]))


# ─── Scores ──────────────────────────────────────────────────────────────────

def _empty_cell() -> Dict[str, Any]:
    return {"submissions": 0, "pending": 0, "failed": 0, "chosen": None, "adjustments": [], "points": None, "_cands": []}


def scores(conn, a: Dict[str, Any], user_ids: Optional[List[str]] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """(columns, {user_id: {cells: {problem_id: cell}, total}}) for the given students."""
    cols = _columns(conn, a)
    points = {c["problem_id"]: c["points"] for c in cols}
    filt, fparams = "", []
    if user_ids is not None:
        if not user_ids:
            return cols, {}
        filt = f" AND s.user_id IN ({','.join('?' * len(user_ids))})"
        fparams = list(user_ids)
    out: Dict[str, Dict[str, Any]] = {}

    def cell(uid, pid):
        return out.setdefault(uid, {"cells": {}, "total": 0.0})["cells"].setdefault(pid, _empty_cell())

    if a["kind"] == "coding":
        rows = conn.execute(f"""SELECT s.id, s.user_id, s.problem_id, s.language, s.created_at, j.id AS judgment_id,
                                       j.status, j.verdict, j.score, j.max_score
                                FROM code_submissions s
                                LEFT JOIN code_judgments j ON j.submission_id = s.id AND j.is_current = 1
                                WHERE s.assignment_id = ? AND s.kind = 'submit'{filt}
                                ORDER BY s.created_at""", [a["id"], *fparams]).fetchall()
        for r in rows:
            c = cell(r["user_id"], r["problem_id"])
            c["submissions"] += 1
            if r["status"] in ("queued", "running"):
                c["pending"] += 1
            elif r["verdict"] == "IE" or r["score"] is None or not r["max_score"]:
                c["failed"] += 1
            else:
                raw = r["score"] / r["max_score"] * points.get(r["problem_id"], 0)
                c["_cands"].append({"submission_id": r["id"], "judgment_id": r["judgment_id"], "verdict": r["verdict"],
                                    "language": r["language"], "created_at": r["created_at"], "raw": raw})
    else:
        sync_written(conn, a["id"])
        rows = conn.execute(f"""SELECT s.* FROM written_submissions s WHERE s.assignment_id = ?{filt}
                                ORDER BY s.submitted_at""", [a["id"], *fparams]).fetchall()
        for r in rows:
            c = cell(r["user_id"], "")
            c["submissions"] += 1
            if r["status"] == "grading":
                c["pending"] += 1
            elif r["status"] != "graded" or not r["max_score"]:
                c["failed"] += 1
            else:
                raw = r["total_score"] / r["max_score"] * points.get("", 0)
                c["_cands"].append({"submission_id": r["id"], "record_id": r["record_id"], "filename": r["filename"],
                                    "created_at": r["submitted_at"], "raw": raw})
    adj = conn.execute(f"SELECT * FROM assignment_adjustments s WHERE s.assignment_id = ?{filt} ORDER BY created_at",
                       [a["id"], *fparams]).fetchall()
    for r in adj:
        cell(r["user_id"], r["problem_id"])["adjustments"].append(
            {k: r[k] for k in ("id", "delta", "reason", "actor_id", "created_at")})

    for st in out.values():
        total = 0.0
        for pid, c in st["cells"].items():
            cands = c.pop("_cands")
            for x in cands:
                days, pct = late_penalty(a, x["created_at"])
                x.update({"days_late": days, "penalty_pct": pct, "points": round(x.pop("raw") * (1 - pct / 100), 4)})
            if cands:
                c["chosen"] = cands[-1] if a["score_rule"] == "last" else max(cands, key=lambda x: (x["points"], x["created_at"]))
            delta = sum(x["delta"] for x in c["adjustments"])
            if c["chosen"] or c["adjustments"]:
                base = c["chosen"]["points"] if c["chosen"] else 0.0
                c["points"] = round(max(0.0, min(points.get(pid, 0), base + delta)), 2)
            total += c["points"] or 0.0
        st["total"] = round(total, 2)
    return cols, out


def gradebook(assignment_id: str, user: User) -> Dict[str, Any]:
    with get_db() as conn:
        row = _load(conn, assignment_id, user)
        a = to_dict(row)
        members = conn.execute("""SELECT u.id, u.username, u.display_name, m.roll_no FROM class_members m
                                  JOIN users u ON u.id = m.user_id WHERE m.class_id = ? AND m.role = 'student'""",
                               (a["class_id"],)).fetchall()
        cols, by_user = scores(conn, a)
        summary = _summary(conn, row)
    summary["columns"] = cols
    summary["can_manage"] = _may_manage(user, row)
    students = []
    for m in members:
        st = by_user.get(m["id"], {"cells": {}, "total": 0.0})
        students.append({"user_id": m["id"], "username": m["username"], "name": m["display_name"],
                         "roll_no": m["roll_no"], "cells": st["cells"], "total": st["total"],
                         "submitted": any(c["submissions"] for c in st["cells"].values())})
    # Work from students who have since left the class is still listed
    known = {m["id"] for m in members}
    for uid in set(by_user) - known:
        with get_db() as conn:
            u = conn.execute("SELECT username, display_name FROM users WHERE id = ?", (uid,)).fetchone()
        st = by_user[uid]
        students.append({"user_id": uid, "username": u["username"] if u else "", "name": (u["display_name"] if u else "Removed"),
                         "roll_no": "", "cells": st["cells"], "total": st["total"], "submitted": True, "left": True})
    students.sort(key=lambda s: (_roll_key(s["roll_no"]), (s["name"] or "").casefold()))
    return {"assignment": summary, "students": students,
            "total_points": round(sum(c["points"] for c in cols), 2)}


def _roll_key(roll: str):
    # Numbered rolls in number order, then the rest, then no roll
    if not roll:
        return (2, 0, "")
    return (0, int(roll), "") if roll.isdigit() else (1, 0, roll.casefold())


def adjust(assignment_id: str, user: User, student_id: str, problem_id: str, delta: float, reason: str) -> Dict[str, Any]:
    reason = (reason or "").strip()
    if not reason:
        raise UserFacingError("Give a reason for the adjustment: it is kept with the grade.")
    if not isinstance(delta, (int, float)) or isinstance(delta, bool) or delta == 0 or abs(delta) > 10_000:
        raise UserFacingError("The adjustment must be a non-zero number of points.")
    with get_db() as conn:
        row = _load(conn, assignment_id, user)
        _require_manage(user, row)
        a = to_dict(row)
        if problem_id not in {c["problem_id"] for c in _columns(conn, a)}:
            raise UserFacingError("That problem isn't in this assignment.")
        member = conn.execute("SELECT 1 FROM class_members WHERE class_id = ? AND user_id = ? AND role = 'student'",
                              (a["class_id"], student_id)).fetchone()
        if not member:
            raise UserFacingError("That student isn't in this class.")
        conn.execute("""INSERT INTO assignment_adjustments (id, assignment_id, user_id, problem_id, delta, reason,
                            actor_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                     (str(uuid.uuid4()), assignment_id, student_id, problem_id, float(delta), reason[:500], user.id,
                      _iso(now())))
    return gradebook(assignment_id, user)


def gradebook_csv(assignment_id: str, user: User) -> Tuple[str, str]:
    """(file name, CSV text)."""
    data = gradebook(assignment_id, user)
    a = data["assignment"]
    cols = a["columns"]
    buf = io.StringIO()
    w = csv.writer(buf)
    heads = [f"{c['key']}: {c['title']} ({c['points']:g})" if c["key"] else f"Score ({c['points']:g})" for c in cols]
    w.writerow(["Roll no", "Name", "Username"] + heads + [f"Total ({data['total_points']:g})", "Notes"])
    safe = code_assessments._csv_safe
    for st in data["students"]:
        row = [safe(st["roll_no"] or ""), safe(st["name"] or ""), safe(st["username"] or "")]
        notes = []
        for c in cols:
            cell = st["cells"].get(c["problem_id"])
            label = f"{c['key']}: " if c["key"] else ""
            if not cell:
                row.append("")
                continue
            row.append("" if cell["points"] is None else f"{cell['points']:g}")
            if cell["pending"]:
                notes.append(f"{label}still being graded")
            if cell["chosen"] and cell["chosen"]["days_late"]:
                notes.append(f"{label}{cell['chosen']['days_late']} day(s) late, -{cell['chosen']['penalty_pct']:g}%")
            for adj in cell["adjustments"]:
                notes.append(f"{label}{adj['delta']:+g} ({adj['reason']})")
        if st.get("left"):
            notes.append("no longer in the class")
        row += [f"{st['total']:g}", safe("; ".join(notes))]
        w.writerow(row)
    name = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in a["title"])[:60].strip("-") or "assignment"
    return f"{name}-grades.csv", buf.getvalue()


def student_work(assignment_id: str, user: User, student_id: str) -> Dict[str, Any]:
    """Everything one student handed in for the assignment, newest first (for teachers)."""
    with get_db() as conn:
        row = _load(conn, assignment_id, user)
        a = to_dict(row)
        if a["kind"] == "coding":
            items = conn.execute("""SELECT s.id, s.problem_id, s.language, s.created_at, j.id AS judgment_id, j.status,
                                           j.verdict, j.score, j.max_score FROM code_submissions s
                                    LEFT JOIN code_judgments j ON j.submission_id = s.id AND j.is_current = 1
                                    WHERE s.assignment_id = ? AND s.user_id = ? AND s.kind = 'submit'
                                    ORDER BY s.created_at DESC""", (assignment_id, student_id)).fetchall()
        else:
            sync_written(conn, assignment_id, student_id)
            items = conn.execute("SELECT * FROM written_submissions WHERE assignment_id = ? AND user_id = ? "
                                 "ORDER BY submitted_at DESC", (assignment_id, student_id)).fetchall()
    out = []
    for r in items:
        d = dict(r)
        days, pct = late_penalty(a, d.get("created_at") or d.get("submitted_at"))
        d.update({"days_late": days, "penalty_pct": pct})
        out.append(d)
    return {"kind": a["kind"], "items": out}
