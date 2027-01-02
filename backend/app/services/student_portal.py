"""
What students see and do: their classes and assignments, a problem's statement and
samples, drafts, Run and Submit, the feedback their teacher allows, written uploads and
their grades.

Hidden tests stay hidden. A student's view of a judgment never carries a hidden test's
input, expected answer, the program's output or error output on it, its exit code or
the checker's message, because a program can copy its input into any of those. Only the
"first failing case" setting shows one hidden test in full, and the teacher is warned
that it gives tests away. Samples are public: the statement shows them anyway.
"""
from __future__ import annotations

import json
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.services import assignments as A, attempts as T
from backend.app.services.auth.accounts import User
from backend.app.services.coding import starters, store, submissions
from backend.app.services.coding.languages import registry
from backend.app.uploads import mb_to_bytes, save_upload_limited

TEXT_PREVIEW = 64 * 1024
MAX_DRAFT_BYTES = 256 * 1024
MAX_PASTED_TEXT = 200_000
MAX_PLAYGROUND_DRAFT = 1024 * 1024
# Behind Run and Submit, so trying things out never slows someone's assignment or test
PLAYGROUND_PRIORITY = 2
# A hand-in still 'starting' after this long was interrupted: it no longer counts or blocks
STARTING_STALE_MINUTES = 10
WRITTEN_EXTENSIONS = (".pdf", ".docx", ".txt")


class NotFound(LookupError):
    pass


# ─── Access ──────────────────────────────────────────────────────────────────

def _load(conn, assignment_id: str, user: User) -> Dict[str, Any]:
    """A published (or archived) assignment of one of the student's classes."""
    row = conn.execute("""SELECT a.*, c.name AS class_name FROM assignments a JOIN classes c ON c.id = a.class_id
                          JOIN class_members m ON m.class_id = a.class_id AND m.user_id = ? AND m.role = 'student'
                          WHERE a.id = ? AND a.status IN ('published', 'archived')""",
                       (user.id, assignment_id)).fetchone()
    if row is None:
        raise NotFound(assignment_id)
    return A.to_dict(row)


def _require_started(a: Dict[str, Any]) -> None:
    if A.window(a) == "upcoming":
        raise UserFacingError("This assignment hasn't opened yet.")


def _require_working(conn, a: Dict[str, Any], user: User) -> None:
    """Drafts, Run and Submit: a timed test needs the student's attempt to be running."""
    if a["status"] != "published":
        raise UserFacingError("This assignment is closed.")
    if a["mode"] == "timed":
        T.require_active(conn, a, user)
    else:
        _require_started(a)


def _require_visible(conn, a: Dict[str, Any], user: User) -> None:
    if a["mode"] == "timed":
        if not T.may_see_problems(conn, a, user):
            raise UserFacingError("Start the test to see its problems.")
    else:
        _require_started(a)


def _require_open(a: Dict[str, Any]) -> None:
    if a["status"] != "published":
        raise UserFacingError("This assignment is closed.")
    state = A.window(a)
    if state == "upcoming":
        raise UserFacingError("This assignment hasn't opened yet.")
    if state == "closed":
        raise UserFacingError("This assignment has closed: work can't be handed in any more.")


def _problem(conn, a: Dict[str, Any], problem_id: str) -> Dict[str, Any]:
    if a["kind"] != "coding":
        raise NotFound(problem_id)
    col = next((c for c in A._columns(conn, a) if c["problem_id"] == problem_id), None)
    if col is None:
        raise NotFound(problem_id)
    p = store.get_problem(problem_id, None, with_sources=False)
    p["_col"] = col
    return p


def _languages(a: Dict[str, Any], p: Dict[str, Any]) -> List[str]:
    allowed = store.allowed_languages(p)
    return [lid for lid in allowed if lid in a["languages"]] if a["languages"] else allowed


def _public(a: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "class_id", "class_name", "title", "instructions", "kind", "opens_at", "due_at", "closes_at",
            "late_penalty_pct", "late_penalty_cap_pct", "max_submissions", "score_rule", "feedback_policy",
            "release_policy", "status", "mode", "duration_minutes", "block_paste", "require_fullscreen", "log_activity")
    out = {k: a.get(k) for k in keys}
    out["window"] = A.window(a)
    out["grades_released"] = A.grades_released(a)
    out["accepts_work"] = a["status"] == "published" and out["window"] == "open"
    return out


# ─── Lists ───────────────────────────────────────────────────────────────────

def my_classes(user: User) -> List[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute("""SELECT c.id, c.name, c.section, m.roll_no,
                                      (SELECT GROUP_CONCAT(u.display_name, ', ') FROM class_members t
                                       JOIN users u ON u.id = t.user_id
                                       WHERE t.class_id = c.id AND t.role = 'teacher') AS teachers
                               FROM class_members m JOIN classes c ON c.id = m.class_id
                               WHERE m.user_id = ? AND m.role = 'student' AND c.archived = 0
                               ORDER BY c.name""", (user.id,)).fetchall()
    return [dict(r) for r in rows]


def _my_result(conn, a: Dict[str, Any], user: User) -> Dict[str, Any]:
    cols, by_user = A.scores(conn, a, [user.id])
    st = by_user.get(user.id, {"cells": {}, "total": 0.0})
    released = A.grades_released(a)
    total_points = round(sum(c["points"] for c in cols), 2)
    handed_in = sum(1 for c in st["cells"].values() if c["submissions"])
    return {"handed_in": handed_in, "parts": len(cols), "total_points": total_points,
            "pending": any(c["pending"] for c in st["cells"].values()),
            "score": st["total"] if released and handed_in else None}


def my_assignments(user: User) -> List[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute("""SELECT a.*, c.name AS class_name FROM assignments a JOIN classes c ON c.id = a.class_id
                               JOIN class_members m ON m.class_id = a.class_id AND m.user_id = ? AND m.role = 'student'
                               WHERE a.status IN ('published', 'archived')
                               ORDER BY COALESCE(a.due_at, a.closes_at, a.published_at) ASC""", (user.id,)).fetchall()
        out = []
        for r in rows:
            a = A.to_dict(r)
            item = _public(a)
            item.pop("instructions", None)
            if a["mode"] == "timed":
                item["attempt"] = T.current(conn, a, user)
            if item["window"] != "upcoming":
                item.update(_my_result(conn, a, user))
            out.append(item)
    return out


def my_grades(user: User) -> List[Dict[str, Any]]:
    """Released grades, per assignment."""
    return [a for a in my_assignments(user) if a.get("grades_released") and a.get("handed_in")]


# ─── An assignment ───────────────────────────────────────────────────────────

def assignment(assignment_id: str, user: User) -> Dict[str, Any]:
    T.sweep()  # submit what timed attempts left behind, if the background sweep hasn't yet
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        out = _public(a)
        if a["mode"] == "timed":
            out["attempt"] = T.current(conn, a, user)
            out["accepts_work"] = bool(out["attempt"] and out["attempt"]["active"])
            out["can_start"] = (out["attempt"] is None and a["status"] == "published" and out["window"] == "open")
        if out["window"] == "upcoming" or (a["mode"] == "timed" and not T.may_see_problems(conn, a, user)):
            out["problems"] = []
            out["problem_count"] = len(A._columns(conn, a)) if out["window"] != "upcoming" else None
            if a["mode"] == "timed" and out.get("attempt"):
                out.update(_my_result(conn, a, user))
            return out
        cols, by_user = A.scores(conn, a, [user.id])
        cells = by_user.get(user.id, {"cells": {}})["cells"]
        released = out["grades_released"]
        out["total_points"] = round(sum(c["points"] for c in cols), 2)
        out["score"] = by_user[user.id]["total"] if released and user.id in by_user else None
        if a["kind"] == "coding":
            out["problems"] = []
            for c in cols:
                cell = cells.get(c["problem_id"], A._empty_cell())
                chosen = cell["chosen"]
                out["problems"].append({
                    "problem_id": c["problem_id"], "key": c["key"], "title": c["title"], "points": c["points"],
                    "submissions": cell["submissions"] - cell["failed"], "pending": cell["pending"],
                    "verdict": chosen["verdict"] if chosen and a["feedback_policy"] != "samples" else None,
                    "score": cell["points"] if released else None})
        else:
            out["questions"] = [dict(q) for q in conn.execute(
                "SELECT question_order, question_text, max_marks FROM assessment_questions WHERE assessment_id = ? "
                "ORDER BY question_order", (a["written_assessment_id"],))]
            out["submissions"] = _written_list(conn, a, user)
            cell = cells.get("")
            out["chosen_submission_id"] = cell["chosen"]["submission_id"] if cell and cell["chosen"] else None
    return out


def _written_list(conn, a: Dict[str, Any], user: User) -> List[Dict[str, Any]]:
    released = A.grades_released(a)
    rows = conn.execute("SELECT * FROM written_submissions WHERE assignment_id = ? AND user_id = ? "
                        "ORDER BY submitted_at DESC", (a["id"], user.id)).fetchall()
    out = []
    for r in rows:
        days, pct = A.late_penalty(a, r["submitted_at"])
        out.append({"id": r["id"], "filename": r["filename"], "status": r["status"], "message": r["message"],
                    "submitted_at": r["submitted_at"], "days_late": days, "penalty_pct": pct,
                    "total_score": r["total_score"] if released else None,
                    "max_score": r["max_score"] if released else None})
    return out


# ─── Coding ──────────────────────────────────────────────────────────────────

def _text(data: Optional[bytes]) -> Optional[Dict[str, Any]]:
    if data is None:
        return None
    return {"text": data[:TEXT_PREVIEW].decode("utf-8", errors="replace"), "truncated": len(data) > TEXT_PREVIEW}


def problem(assignment_id: str, problem_id: str, user: User) -> Dict[str, Any]:
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        _require_visible(conn, a, user)
        p = _problem(conn, a, problem_id)
        drafts = conn.execute("SELECT language, source, updated_at FROM code_drafts WHERE assignment_id = ? "
                              "AND user_id = ? AND problem_id = ? ORDER BY updated_at DESC",
                              (assignment_id, user.id, problem_id)).fetchall()
        used = conn.execute("""SELECT COUNT(*) FROM code_submissions s
                               LEFT JOIN code_judgments j ON j.submission_id = s.id AND j.is_current = 1
                               WHERE s.assignment_id = ? AND s.user_id = ? AND s.problem_id = ? AND s.kind = 'submit'
                                 AND COALESCE(j.verdict, '') != 'IE'""",
                            (assignment_id, user.id, problem_id)).fetchone()[0]
    samples = []
    for g in p["groups"]:
        if not g["is_sample"]:
            continue
        for t in g["tests"]:
            samples.append({"name": t["name"], "input": _text(store.read_test(p["id"], t["id"], "input", TEXT_PREVIEW + 1)),
                            "answer": _text(store.read_test(p["id"], t["id"], "answer", TEXT_PREVIEW + 1))})
    langs = []
    for lid in _languages(a, p):
        lang = registry.get(lid)
        reason = registry.availability(lang)
        factor = (p.get("time_factors") or {}).get(lid, lang.time_factor)
        langs.append({"id": lid, "name": lang.name, "editor": lang.editor, "family": lang.family,
                      "available": reason is None, "time_limit_ms": int(round(p["time_limit_ms"] * factor))})
    with get_db() as conn:
        attempt = T.current(conn, a, user) if a["mode"] == "timed" else None
    return {
        "assignment": _public(a),
        "attempt": attempt,
        "problem": {"id": p["id"], "key": p["_col"]["key"], "title": p["title"], "points": p["_col"]["points"],
                    "statement": p["statement"], "kind": p["kind"], "time_limit_ms": p["time_limit_ms"],
                    "memory_mb": p["memory_mb"], "input_file": p.get("input_file"), "output_file": p.get("output_file"),
                    "ready": store.is_ready(p)},
        "samples": samples,
        "languages": langs,
        "drafts": [dict(d) for d in drafts],
        "submissions_used": used,
    }


def starter(assignment_id: str, problem_id: str, user: User, language: str) -> str:
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        _require_visible(conn, a, user)
        p = _problem(conn, a, problem_id)
    if language not in _languages(a, p):
        raise UserFacingError("This problem can't be solved in that language here.")
    return starters.for_problem(p, language)


def _save_draft(conn, a, user, problem_id: str, language: str, source: str) -> str:
    if len(source.encode("utf-8")) > MAX_DRAFT_BYTES:
        raise UserFacingError(f"The code is larger than {MAX_DRAFT_BYTES // 1024} KB.")
    ts = A._iso(A.now())
    conn.execute("""INSERT INTO code_drafts (assignment_id, user_id, problem_id, language, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (assignment_id, user_id, problem_id, language)
                    DO UPDATE SET source = excluded.source, updated_at = excluded.updated_at""",
                 (a["id"], user.id, problem_id, language, source, ts))
    return ts


def save_draft(assignment_id: str, problem_id: str, user: User, language: str, source: str) -> Dict[str, Any]:
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        _require_working(conn, a, user)
        p = _problem(conn, a, problem_id)
        if language not in _languages(a, p):
            raise UserFacingError("This problem can't be solved in that language here.")
        return {"saved_at": _save_draft(conn, a, user, problem_id, language, source)}


def run(assignment_id: str, problem_id: str, user: User, language: str, source: str,
        stdin: Optional[str]) -> Dict[str, str]:
    """Runs on the samples (or the student's own input). Allowed until the assignment is archived."""
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        _require_working(conn, a, user)
        p = _problem(conn, a, problem_id)
        if language not in _languages(a, p):
            raise UserFacingError("This problem can't be solved in that language here.")
        _save_draft(conn, a, user, problem_id, language, source)
    full = store.get_problem(problem_id, None)
    return submissions.create("run", user, language, source.encode("utf-8"), problem=full, stdin=stdin,
                              owner_id=a["owner_id"], assignment_id=a["id"])


def submit(assignment_id: str, problem_id: str, user: User, language: str, source: str) -> Dict[str, str]:
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        if a["mode"] == "timed":
            _require_working(conn, a, user)
        else:
            _require_open(a)
        p = _problem(conn, a, problem_id)
        if language not in _languages(a, p):
            raise UserFacingError("This problem can't be solved in that language here.")
        if not store.is_ready(p):
            raise UserFacingError("Your teacher is changing this problem. Try again in a little while.")
        _check_submission_limit(conn, a, user, problem_id)
        _save_draft(conn, a, user, problem_id, language, source)
    full = store.get_problem(problem_id, None)
    # Checked again in the insert's own transaction: two Submits at once can't both get in
    return submissions.create("submit", user, language, source.encode("utf-8"), problem=full,
                              assessment_id=a["code_assessment_id"], student_key=user.id,
                              student_name=user.display_name, owner_id=a["owner_id"], assignment_id=a["id"],
                              precheck=lambda c: _check_submission_limit(c, a, user, problem_id))


def _check_submission_limit(conn, a: Dict[str, Any], user: User, problem_id: str) -> None:
    if not a["max_submissions"]:
        return
    used = conn.execute("""SELECT COUNT(*) FROM code_submissions s
                           LEFT JOIN code_judgments j ON j.submission_id = s.id AND j.is_current = 1
                           WHERE s.assignment_id = ? AND s.user_id = ? AND s.problem_id = ? AND s.kind = 'submit'
                             AND COALESCE(j.verdict, '') != 'IE'""",
                        (a["id"], user.id, problem_id)).fetchone()[0]
    if used >= a["max_submissions"]:
        raise UserFacingError(f"You have used all {a['max_submissions']} submissions for this problem.")


def history(assignment_id: str, problem_id: str, user: User) -> List[Dict[str, Any]]:
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        _problem(conn, a, problem_id)
        cols = A._columns(conn, a)
        rows = conn.execute("""SELECT s.id, s.kind, s.language, s.created_at, j.id AS judgment_id, j.status, j.verdict,
                                      j.score, j.max_score FROM code_submissions s
                               LEFT JOIN code_judgments j ON j.submission_id = s.id AND j.is_current = 1
                               WHERE s.assignment_id = ? AND s.user_id = ? AND s.problem_id = ?
                               ORDER BY s.created_at DESC LIMIT 50""", (assignment_id, user.id, problem_id)).fetchall()
    released = A.grades_released(a)
    points = next((c["points"] for c in cols if c["problem_id"] == problem_id), 0)
    out = []
    for r in rows:
        d = dict(r)
        if d["score"] is not None and d["max_score"]:
            d["score"], d["max_score"] = round(d["score"] / d["max_score"] * points, 2), points
        if d["kind"] == "submit":
            if a["feedback_policy"] == "samples":
                d["verdict"] = None if d["verdict"] != "IE" else "IE"
            if not released:
                d["score"] = d["max_score"] = None
            d["days_late"], d["penalty_pct"] = A.late_penalty(a, d["created_at"])
        out.append(d)
    return out


def source_of(submission_id: str, user: User) -> Dict[str, Any]:
    """The student's own code from an earlier Run or Submit."""
    with get_db() as conn:
        s = conn.execute("SELECT id, language, source, created_at FROM code_submissions WHERE id = ? AND user_id = ? "
                         "AND assignment_id IS NOT NULL", (submission_id, user.id)).fetchone()
    if s is None:
        raise NotFound(submission_id)
    return dict(s)


def judgment(judgment_id: str, user: User) -> Dict[str, Any]:
    j = submissions.get_judgment(judgment_id)
    if j is None:
        raise NotFound(judgment_id)
    with get_db() as conn:
        s = conn.execute("SELECT id, user_id, kind, assignment_id, problem_id, stdin FROM code_submissions WHERE id = ?",
                         (j["submission_id"],)).fetchone()
        if s is not None and s["user_id"] == user.id and s["kind"] == "playground":
            return j                        # their own code and input: nothing in it is hidden
        if s is None or s["user_id"] != user.id or not s["assignment_id"] or s["kind"] not in ("run", "submit"):
            raise NotFound(judgment_id)
        a = _load(conn, s["assignment_id"], user)
        points = next((c["points"] for c in A._columns(conn, a) if c["problem_id"] == s["problem_id"]), None)
    return student_view(j, dict(s), a, points)


_KEEP = ("id", "submission_id", "status", "verdict", "score", "max_score", "compile_output", "message", "created_at",
         "finished_at", "progress", "queue_position")
_TEST_PUBLIC = ("position", "name", "group_name", "is_sample", "verdict", "score", "cpu_ms", "wall_ms", "memory_kb")


def student_view(j: Dict[str, Any], s: Dict[str, Any], a: Dict[str, Any], points: Optional[float] = None) -> Dict[str, Any]:
    """The judgment as the assignment's feedback setting lets the student see it, scored in
    the problem's points (before any late penalty)."""
    out = {k: j.get(k) for k in _KEEP}
    if points is not None and out["score"] is not None and out["max_score"]:
        out["score"], out["max_score"] = round(out["score"] / out["max_score"] * points, 2), points
    out["kind"] = s["kind"]
    limits = (j.get("provenance") or {}).get("limits")
    out["provenance"] = {"limits": limits} if limits else None
    tests = j.get("tests") or []
    custom = s["kind"] == "run" and s["stdin"] is not None
    visible, hidden = [], []
    for t in tests:
        (visible if custom or t["is_sample"] else hidden).append(t)

    def full(t, with_files: bool):
        d = {k: t.get(k) for k in _TEST_PUBLIC}
        d.update({"message": t.get("message"), "stdout": t.get("stdout"), "stderr": t.get("stderr"),
                  "exit_code": t.get("exit_code")})
        if with_files and t.get("test_id"):
            d["input_text"] = _text(store.read_test(s["problem_id"], t["test_id"], "input", TEXT_PREVIEW + 1))
            d["answer_text"] = _text(store.read_test(s["problem_id"], t["test_id"], "answer", TEXT_PREVIEW + 1))
        return d

    shown = [full(t, with_files=not custom) for t in visible]
    policy = a["feedback_policy"] if s["kind"] == "submit" else "verdicts"
    done = j.get("status") == "done"
    if hidden and done:
        passed = sum(1 for t in hidden if t["verdict"] == "AC")
        if policy == "samples":
            out["hidden"] = {"shown": False}
            if out["verdict"] != "IE":
                out["verdict"] = None
        else:
            out["hidden"] = {"shown": True, "passed": passed, "total": len(hidden)}
        if policy in ("verdicts", "first_failing"):
            first_fail = next((i for i, t in enumerate(hidden) if t["verdict"] not in ("AC", "SK", "OK")), None)
            for i, t in enumerate(hidden):
                if policy == "first_failing" and i == first_fail:
                    d = full(t, with_files=True)
                    d["revealed"] = True
                else:
                    d = {k: t.get(k) for k in _TEST_PUBLIC}
                d["name"] = f"Hidden test {i + 1}"
                d["group_name"] = None
                shown.append(d)
    out["tests"] = shown
    if s["kind"] == "submit" and not A.grades_released(a):
        out["score"] = out["max_score"] = None
        out["score_hidden"] = True
    return out


# ─── Playground ──────────────────────────────────────────────────────────────

def _require_no_test(user: User) -> None:
    """Closed during a timed test: saved code would work as notes, and runs as a second editor."""
    with get_db() as conn:
        if T.any_active(conn, user):
            raise UserFacingError("The playground is closed while you take a timed test. It opens again when you finish.")


def playground(user: User) -> Dict[str, Any]:
    """The code the student left there. Kept here because their app keeps nothing."""
    _require_no_test(user)
    with get_db() as conn:
        row = conn.execute("SELECT draft FROM playground_drafts WHERE user_id = ?", (user.id,)).fetchone()
    return json.loads(row["draft"]) if row else {"language": None, "sources": {}, "stdin": ""}


def save_playground(user: User, language: str, sources: Dict[str, str], stdin: str) -> Dict[str, Any]:
    _require_no_test(user)
    known = registry.all_languages()
    draft = json.dumps({"language": language if language in known else None,
                        "sources": {k: v for k, v in sources.items() if k in known}, "stdin": stdin})
    if len(draft.encode("utf-8")) > MAX_PLAYGROUND_DRAFT:
        raise UserFacingError("This is too much code to keep in the playground (at most 1 MB).")
    with get_db() as conn:
        conn.execute("INSERT INTO playground_drafts (user_id, draft, updated_at) VALUES (?, ?, ?) "
                     "ON CONFLICT (user_id) DO UPDATE SET draft = excluded.draft, updated_at = excluded.updated_at",
                     (user.id, draft, A._iso(A.now())))
    return {"saved": True}


def playground_run(user: User, language: str, source: str, stdin: Optional[str]) -> Dict[str, str]:
    _require_no_test(user)
    return submissions.create("playground", user, language, source.encode("utf-8"), stdin=stdin or "",
                              priority=PLAYGROUND_PRIORITY)


# ─── Timed tests ─────────────────────────────────────────────────────────────

def start_attempt(assignment_id: str, user: User) -> Dict[str, Any]:
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        return T.start(conn, a, user)


def finish_attempt(assignment_id: str, user: User) -> Dict[str, Any]:
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
    return T.finish_mine(assignment_id, a, user)


def activity(assignment_id: str, user: User, events: List[Dict[str, Any]], client_now: Optional[float]) -> Dict[str, Any]:
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        if a["mode"] != "timed":
            raise NotFound(assignment_id)
        kept = T.record_events(conn, a, user, events, client_now)
        return {"kept": kept, "attempt": T.current(conn, a, user)}


# ─── Written work ────────────────────────────────────────────────────────────

def _safe_name(name: str) -> str:
    base = Path(name or "answer").name
    clean = "".join(ch if ch.isalnum() or ch in "-_. " else "_" for ch in base).strip(" .") or "answer"
    return clean[:120]


def submit_written(assignment_id: str, user: User, upload=None, text: Optional[str] = None) -> Dict[str, Any]:
    """Hands in a file (PDF, Word or text) or pasted text; the written engine grades it."""
    from backend.app.routers.assessments import _fetch_assessment_by_id  # avoids an import cycle
    from backend.app.services.batch_manager import BatchManager

    sid = str(uuid.uuid4())
    with get_db() as conn:
        # One write transaction for the checks and a reserved row ('starting'): two hand-ins at
        # once can't both pass the limit. The row becomes 'grading' once its batch exists.
        conn.execute("BEGIN IMMEDIATE")
        a = _load(conn, assignment_id, user)
        if a["kind"] != "written":
            raise NotFound(assignment_id)
        _require_open(a)
        if not a["written_assessment_id"]:
            raise UserFacingError("This assignment has no questions any more. Ask your teacher.")
        stale = A._iso(A.now() - timedelta(minutes=STARTING_STALE_MINUTES))
        live = "(status = 'grading' OR (status = 'starting' AND submitted_at > ?))"
        if a["max_submissions"]:
            used = conn.execute("SELECT COUNT(*) FROM written_submissions WHERE assignment_id = ? AND user_id = ? "
                                f"AND (status NOT IN ('failed', 'starting') OR {live})",
                                (assignment_id, user.id, stale)).fetchone()[0]
            if used >= a["max_submissions"]:
                raise UserFacingError(f"You have handed this in {a['max_submissions']} times, the most allowed.")
        busy = conn.execute(f"SELECT 1 FROM written_submissions WHERE assignment_id = ? AND user_id = ? AND {live}",
                            (assignment_id, user.id, stale)).fetchone()
        if busy:
            raise UserFacingError("Your last hand-in is still being graded. Wait for it to finish.")
        conn.execute("""INSERT INTO written_submissions (id, assignment_id, user_id, filename, batch_id, status,
                            submitted_at) VALUES (?, ?, ?, '', NULL, 'starting', ?)""",
                     (sid, assignment_id, user.id, A._iso(A.now())))

    folder = settings.UPLOADS_DIR / f"student_{uuid.uuid4().hex}"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        if upload is not None:
            name = _safe_name(upload.filename or "")
            if Path(name).suffix.lower() not in WRITTEN_EXTENSIONS:
                raise UserFacingError("Hand in a PDF, a Word document (.docx) or a text file.")
            path = folder / name
            save_upload_limited(upload, str(path), mb_to_bytes(settings.MAX_SUBMISSION_UPLOAD_MB), "The file")
        else:
            body = (text or "").strip()
            if not body:
                raise UserFacingError("Write your answer or choose a file.")
            if len(body) > MAX_PASTED_TEXT:
                raise UserFacingError("The answer is too long: hand it in as a file.")
            name = "answer.txt"
            path = folder / name
            path.write_text(body, encoding="utf-8")
        assessment = _fetch_assessment_by_id(a["written_assessment_id"])
        label = f"{user.display_name} – {name}"
        job = BatchManager.start_batch_job(assessment=assessment, extracted_files=[(label, str(path))],
                                           temp_dir=str(folder), source="student", owner_id=a["owner_id"])
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        with get_db() as conn:   # the reservation doesn't count against the student
            conn.execute("DELETE FROM written_submissions WHERE id = ? AND status = 'starting'", (sid,))
        raise
    with get_db() as conn:
        conn.execute("UPDATE written_submissions SET filename = ?, batch_id = ?, status = 'grading' WHERE id = ?",
                     (name, job.batch_id, sid))
    return {"id": sid, "status": "grading"}


def written_result(assignment_id: str, submission_id: str, user: User) -> Dict[str, Any]:
    """A graded hand-in's marks and feedback, once grades are released."""
    with get_db() as conn:
        a = _load(conn, assignment_id, user)
        A.sync_written(conn, assignment_id, user.id)
        ws = conn.execute("SELECT * FROM written_submissions WHERE id = ? AND assignment_id = ? AND user_id = ?",
                          (submission_id, assignment_id, user.id)).fetchone()
        if ws is None:
            raise NotFound(submission_id)
        out = {"id": ws["id"], "filename": ws["filename"], "status": ws["status"], "message": ws["message"],
               "submitted_at": ws["submitted_at"]}
        if ws["status"] != "graded" or not A.grades_released(a):
            out["released"] = False
            return out
        rec = conn.execute("SELECT total_score, max_score, percentage, requires_teacher_review, criterion_results, "
                           "question_results, overall_feedback FROM grading_records WHERE id = ?",
                           (ws["record_id"],)).fetchone()
    out["released"] = True
    days, pct = A.late_penalty(a, ws["submitted_at"])
    out.update({"total_score": ws["total_score"], "max_score": ws["max_score"], "days_late": days, "penalty_pct": pct})
    if rec is None:
        out["feedback_missing"] = True
        return out
    crit = json.loads(rec["criterion_results"] or "[]")
    out["overall_feedback"] = rec["overall_feedback"] or ""
    out["criteria"] = [{"name": c.get("criterion_name"), "awarded": c.get("awarded_marks"), "max": c.get("max_marks"),
                        "feedback": c.get("feedback") or ""} for c in crit]
    qs = json.loads(rec["question_results"]) if rec["question_results"] else []
    out["questions"] = [{"order": q.get("question_order"), "text": q.get("question_text"),
                         "awarded": q.get("awarded_marks"), "max": q.get("max_marks"),
                         "feedback": q.get("question_feedback") or q.get("feedback") or "",
                         "criteria": [{"name": c.get("criterion_name"), "awarded": c.get("awarded_marks"),
                                       "max": c.get("max_marks"), "feedback": c.get("feedback") or ""}
                                      for c in q.get("criterion_breakdown") or []]} for q in qs]
    return out

