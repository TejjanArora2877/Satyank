"""
Code assessments: a set of problems with points, graded from students' code that the
teacher uploads or imports from Google Classroom / Microsoft Teams.

Matching uploaded files to students and problems (each problem has a short key, A, B, ...):
    asha/A.cpp, asha/B.py        a folder per student, files named by problem key
    asha_A.cpp                   student, underscore, problem key
    asha.cpp                     one-problem assessments: any file is that student's answer
Files that don't match are kept as "unmatched" for the teacher to assign.

A student's score on a problem comes from their best (or last, by the assessment's rule)
submission's current judgment, scaled to the problem's points, plus any adjustments a
teacher made (each with a reason, kept as history), never below 0 or above the points.
Judge errors are never counted: such a submission waits for a rejudge.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError

from . import judge as J, store, submissions, ziputil
from .languages import registry
from .languages.registry import SourceProblem

logger = logging.getLogger(__name__)

MAX_FILES = 2000
MAX_ZIP_BYTES = 200 * 1024 * 1024
KEY = re.compile(r"^[A-Za-z0-9]{1,8}$")


class NotFound(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def student_key(name: str) -> str:
    return "name:" + " ".join(name.casefold().split())


def _visible(user) -> Tuple[str, list]:
    if user is None or user.manages_all:
        return "1=1", []
    return "(owner_id = ? OR owner_id IS NULL)", [user.id]


# ─── Assessments ─────────────────────────────────────────────────────────────

def _load(conn, assessment_id: str, user) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM code_assessments WHERE id = ?", (assessment_id,)).fetchone()
    if row is None or (user is not None and not user.manages_all and row["owner_id"] not in (None, user.id)):
        raise NotFound(assessment_id)
    a = dict(row)
    a["problems"] = [dict(r) for r in conn.execute(
        """SELECT ap.problem_id, ap.key, ap.position, ap.points, p.title, p.kind, p.version, p.status
           FROM code_assessment_problems ap JOIN code_problems p ON p.id = ap.problem_id
           WHERE ap.assessment_id = ? ORDER BY ap.position""", (assessment_id,))]
    a["total_points"] = sum(p["points"] for p in a["problems"])
    return a


def get_assessment(assessment_id: str, user=None) -> Dict[str, Any]:
    with get_db() as conn:
        return _load(conn, assessment_id, user)


def list_assessments(user) -> List[Dict[str, Any]]:
    where, params = _visible(user)
    with get_db() as conn:
        ids = [r["id"] for r in conn.execute(f"SELECT id FROM code_assessments WHERE {where} ORDER BY updated_at DESC",
                                             params)]
        out = []
        for aid in ids:
            a = _load(conn, aid, None)
            a["students"] = conn.execute("SELECT COUNT(DISTINCT student_key) FROM code_submissions "
                                         "WHERE assessment_id = ? AND kind = 'graded'", (aid,)).fetchone()[0]
            out.append(a)
    return out


def _clean_problems(conn, items: List[Dict[str, Any]], user) -> List[Tuple[str, str, float]]:
    seen_p, seen_k, out = set(), set(), []
    for i, item in enumerate(items):
        pid = item.get("problem_id")
        key = str(item.get("key") or (chr(ord("A") + i) if i < 26 else str(i + 1))).strip().upper()
        points = item.get("points", 100)
        row = conn.execute("SELECT * FROM code_problems WHERE id = ?", (pid,)).fetchone()
        if row is None or (user is not None and not user.manages_all and row["owner_id"] not in (None, user.id)):
            raise UserFacingError("One of the problems doesn't exist.")
        if row["status"] != "ready" or row["validated_version"] != row["version"]:
            raise UserFacingError(f"“{row['title']}” isn't ready: validate it first.")
        if not KEY.match(key):
            raise UserFacingError(f"Problem keys are 1–8 letters or digits (“{key}” isn't).")
        if not isinstance(points, (int, float)) or not 0 < points <= 10_000:
            raise UserFacingError("Each problem needs more than 0 points.")
        if pid in seen_p or key in seen_k:
            raise UserFacingError("Each problem and each key can appear once.")
        seen_p.add(pid)
        seen_k.add(key)
        out.append((pid, key, float(points)))
    return out


def save_assessment(data: Dict[str, Any], user, assessment_id: Optional[str] = None) -> Dict[str, Any]:
    title = (data.get("title") or "").strip()
    if "title" in data or assessment_id is None:
        if not title:
            raise UserFacingError("Give the assessment a title.")
    rule = data.get("score_rule", "best")
    if rule not in ("best", "last"):
        raise UserFacingError("The score rule is best or last.")
    with get_db() as conn:
        problems = _clean_problems(conn, data["problems"], user) if "problems" in data else None
        ts = _now()
        if assessment_id is None:
            assessment_id = str(uuid.uuid4())
            conn.execute("INSERT INTO code_assessments (id, owner_id, title, description, score_rule, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", (assessment_id, user.id if user else None, title[:200],
                                                         (data.get("description") or "")[:5000], rule, ts, ts))
        else:
            a = _load(conn, assessment_id, user)
            conn.execute("UPDATE code_assessments SET title = ?, description = ?, score_rule = ?, updated_at = ? WHERE id = ?",
                         (title[:200] or a["title"], data.get("description", a["description"])[:5000],
                          data.get("score_rule", a["score_rule"]), ts, assessment_id))
            if problems is not None:
                graded = {r["problem_id"] for r in conn.execute(
                    "SELECT DISTINCT problem_id FROM code_submissions WHERE assessment_id = ?", (assessment_id,))}
                removed = graded - {pid for pid, _, _ in problems}
                if removed:
                    raise UserFacingError("A problem that already has graded code can't be removed.")
        if problems is not None:
            conn.execute("DELETE FROM code_assessment_problems WHERE assessment_id = ?", (assessment_id,))
            for pos, (pid, key, points) in enumerate(problems):
                conn.execute("INSERT INTO code_assessment_problems (assessment_id, problem_id, key, position, points) "
                             "VALUES (?, ?, ?, ?, ?)", (assessment_id, pid, key, pos, points))
        return _load(conn, assessment_id, None)


def delete_assessment(assessment_id: str, user) -> None:
    with get_db() as conn:
        _load(conn, assessment_id, user)
        used = conn.execute("SELECT title FROM assignments WHERE code_assessment_id = ? LIMIT 1",
                            (assessment_id,)).fetchone()
        if used:
            raise UserFacingError(f"The assignment “{used['title']}” uses this assessment. Delete the assignment first.")
        jobs = [r["id"] for r in conn.execute(
            "SELECT j.id FROM code_judgments j JOIN code_submissions s ON s.id = j.submission_id WHERE s.assessment_id = ?",
            (assessment_id,))]
        for jid in jobs:
            conn.execute("DELETE FROM code_jobs WHERE ref_id = ? AND status = 'queued'", (jid,))
        conn.execute("DELETE FROM code_assessments WHERE id = ?", (assessment_id,))


# ─── Grading uploads ─────────────────────────────────────────────────────────

def _match(path: str, keys: Dict[str, str], single: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """(student name, problem id) for a file path inside an upload; None where unknown."""
    parts = PurePosixPath(path).parts
    stem = os.path.splitext(parts[-1])[0]
    folder = parts[-2] if len(parts) >= 2 else None
    if folder:
        pid = keys.get(stem.upper())
        if pid:
            return folder, pid
        if single:
            return folder, single
    if "_" in stem:
        name, _, key = stem.rpartition("_")
        if key.upper() in keys and name.strip():
            return name.strip(), keys[key.upper()]
    if single:
        return stem.strip() or None, single
    return (folder or None), None


def _new_batch(conn, assessment: Dict[str, Any], user, source: str, external: Optional[dict] = None) -> str:
    bid = str(uuid.uuid4())
    conn.execute("INSERT INTO code_batches (id, owner_id, assessment_id, source, external_assignment, created_at) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (bid, user.id if user else None, assessment["id"], source,
                                               json.dumps(external) if external else None, _now()))
    return bid


def _add_item(conn, assessment, user, bid: str, position: int, filename: str, data: bytes,
              student: Optional[str], pid: Optional[str], external_ref: Optional[dict] = None) -> None:
    lang = registry.for_extension(filename)
    problem = next((p for p in assessment["problems"] if p["problem_id"] == pid), None)
    ext_json = json.dumps(external_ref) if external_ref else None
    key = _key_for(student, external_ref) if student else None
    status, message, text, submission_id = "unmatched", None, None, None
    try:
        text = J.decode_source(data)
    except SourceProblem as exc:
        status, message = "failed", str(exc)
    if text is not None:
        if lang is None:
            message = "The file's extension doesn't name a language Satyank judges."
        elif not student or problem is None:
            message = "Choose the student and problem for this file."
        else:
            full = store.get_problem(pid)
            if lang.id not in store.allowed_languages(full):
                status, message = "failed", f"{lang.name} isn't allowed for this problem."
            else:
                try:
                    submission_id = submissions.create(
                        "graded", user, lang.id, text.encode("utf-8"), problem=full, assessment_id=assessment["id"],
                        batch_id=bid, student_key=key, student_name=student, filename=filename,
                        owner_id=assessment["owner_id"], conn=conn)["submission_id"]
                    status = "judging"
                except UserFacingError as exc:
                    status, message = "failed", str(exc)
    conn.execute("INSERT INTO code_batch_items (id, batch_id, position, filename, student_key, student_name, problem_id, "
                 "language, submission_id, status, message, source, external_ref) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (str(uuid.uuid4()), bid, position, filename, key, student, pid, lang.id if lang else None,
                  submission_id, status, message, text if status == "unmatched" else None, ext_json))


def _key_for(student: str, external_ref: Optional[dict]) -> str:
    if external_ref and external_ref.get("provider") and external_ref.get("student_id"):
        return f"{external_ref['provider']}:{external_ref['student_id']}"
    return student_key(student)


def grade_uploads(assessment_id: str, user, uploads: List[Tuple[str, Path]]) -> Dict[str, Any]:
    """uploads: (original filename, saved path). ZIP files are opened; other files are code."""
    assessment = get_assessment(assessment_id, user)
    if not assessment["problems"]:
        raise UserFacingError("Add problems to the assessment first.")
    keys = {p["key"].upper(): p["problem_id"] for p in assessment["problems"]}
    single = assessment["problems"][0]["problem_id"] if len(assessment["problems"]) == 1 else None
    files: List[Tuple[str, bytes]] = []
    work = settings.UPLOADS_DIR / f"code_{uuid.uuid4().hex}"
    try:
        for name, path in uploads:
            if name.lower().endswith(".zip"):
                for e in ziputil.extract(path, work / uuid.uuid4().hex, MAX_FILES, MAX_ZIP_BYTES,
                                         settings.CODE_MAX_SOURCE_KB * 1024 * 4):
                    files.append((e.path, e.file.read_bytes()))
            else:
                files.append((PurePosixPath(name.replace("\\", "/")).name, path.read_bytes()))
        files = [(n, d) for n, d in files if registry.for_extension(n) is not None or not n.lower().endswith(
            (".txt", ".md", ".pdf", ".docx", ".png", ".jpg", ".class", ".o", ".exe", ".pyc"))]
        if not files:
            raise UserFacingError("No code files found.")
        if len(files) > MAX_FILES:
            raise UserFacingError(f"Upload at most {MAX_FILES} files at a time.")
        with get_db() as conn:
            bid = _new_batch(conn, assessment, user, "upload")
            for pos, (name, data) in enumerate(sorted(files, key=lambda f: ziputil.natural_key(f[0]))):
                student, pid = _match(name, keys, single)
                _add_item(conn, assessment, user, bid, pos, name, data, student, pid)
    finally:
        ziputil.remove_tree(work)
    submissions.queue.service.start()
    submissions.queue.service.wake()
    return get_batch(bid, user)


def assign_item(item_id: str, user, student: str, problem_id: str) -> Dict[str, Any]:
    student = (student or "").strip()
    if not student:
        raise UserFacingError("Type the student's name.")
    with get_db() as conn:
        item = conn.execute("SELECT i.*, b.assessment_id FROM code_batch_items i JOIN code_batches b ON b.id = i.batch_id "
                            "WHERE i.id = ?", (item_id,)).fetchone()
        if item is None:
            raise NotFound(item_id)
        assessment = _load(conn, item["assessment_id"], user)
        if item["status"] != "unmatched" or item["source"] is None:
            raise UserFacingError("This file is already being graded.")
        if problem_id not in {p["problem_id"] for p in assessment["problems"]}:
            raise UserFacingError("Choose one of the assessment's problems.")
        lang = registry.for_extension(item["filename"])
        if lang is None:
            raise UserFacingError("The file's extension doesn't name a language Satyank judges.")
        full = store.get_problem(problem_id)
        if lang.id not in store.allowed_languages(full):
            raise UserFacingError(f"{lang.name} isn't allowed for this problem.")
        ext = json.loads(item["external_ref"]) if item["external_ref"] else None
        key = _key_for(student, ext)
        ids = submissions.create("graded", user, lang.id, item["source"].encode("utf-8"), problem=full,
                                 assessment_id=assessment["id"], batch_id=item["batch_id"], student_key=key,
                                 student_name=student, filename=item["filename"], owner_id=assessment["owner_id"],
                                 conn=conn)
        conn.execute("UPDATE code_batch_items SET status = 'judging', student_key = ?, student_name = ?, problem_id = ?, "
                     "language = ?, submission_id = ?, message = NULL, source = NULL WHERE id = ?",
                     (key, student, problem_id, lang.id, ids["submission_id"], item_id))
        bid = item["batch_id"]
    submissions.queue.service.start()
    submissions.queue.service.wake()
    return get_batch(bid, user)


def get_batch(batch_id: str, user=None) -> Dict[str, Any]:
    with get_db() as conn:
        b = conn.execute("SELECT * FROM code_batches WHERE id = ?", (batch_id,)).fetchone()
        if b is None:
            raise NotFound(batch_id)
        _load(conn, b["assessment_id"], user)
        items = conn.execute("""SELECT i.id, i.position, i.filename, i.student_key, i.student_name, i.problem_id,
                                       i.language, i.submission_id, i.status, i.message,
                                       j.id AS judgment_id, j.status AS judgment_status, j.verdict, j.score, j.max_score
                                FROM code_batch_items i
                                LEFT JOIN code_judgments j ON j.submission_id = i.submission_id AND j.is_current = 1
                                WHERE i.batch_id = ? ORDER BY i.position""", (batch_id,)).fetchall()
    out = dict(b)
    out["external_assignment"] = json.loads(out["external_assignment"]) if out["external_assignment"] else None
    out["items"] = []
    for i in items:
        item = dict(i)
        if item["status"] == "judging" and item["judgment_status"] in ("done", "failed"):
            item["status"] = "judged"
        out["items"].append(item)
    counts: Dict[str, int] = {}
    for i in out["items"]:
        counts[i["status"]] = counts.get(i["status"], 0) + 1
    out["counts"] = counts
    out["finished"] = counts.get("judging", 0) == 0
    return out


def list_batches(assessment_id: str, user) -> List[Dict[str, Any]]:
    with get_db() as conn:
        _load(conn, assessment_id, user)
        ids = [r["id"] for r in conn.execute("SELECT id FROM code_batches WHERE assessment_id = ? ORDER BY created_at DESC",
                                             (assessment_id,))]
    return [get_batch(bid) for bid in ids]


# ─── Results ─────────────────────────────────────────────────────────────────

def results(assessment_id: str, user) -> Dict[str, Any]:
    with get_db() as conn:
        a = _load(conn, assessment_id, user)
        rows = conn.execute("""SELECT s.id, s.student_key, s.student_name, s.problem_id, s.language, s.filename,
                                      s.created_at, j.id AS judgment_id, j.status, j.verdict, j.score, j.max_score,
                                      j.problem_version
                               FROM code_submissions s
                               LEFT JOIN code_judgments j ON j.submission_id = s.id AND j.is_current = 1
                               WHERE s.assessment_id = ? AND s.kind = 'graded'
                               ORDER BY s.created_at""", (assessment_id,)).fetchall()
        adjustments = conn.execute("SELECT * FROM code_adjustments WHERE assessment_id = ? ORDER BY created_at",
                                   (assessment_id,)).fetchall()
    points = {p["problem_id"]: p["points"] for p in a["problems"]}
    versions = {p["problem_id"]: p["version"] for p in a["problems"]}
    students: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        st = students.setdefault(r["student_key"], {"student_key": r["student_key"], "student_name": r["student_name"],
                                                    "cells": {}})
        st["student_name"] = r["student_name"] or st["student_name"]
        cell = st["cells"].setdefault(r["problem_id"], {"submissions": 0, "pending": 0, "chosen": None,
                                                        "adjustments": [], "_cands": []})
        cell["submissions"] += 1
        if r["status"] in ("queued", "running"):
            cell["pending"] += 1
            continue
        if r["verdict"] == "IE" or r["score"] is None or not r["max_score"]:
            cell["judge_errors"] = cell.get("judge_errors", 0) + 1
            continue
        earned = round(r["score"] / r["max_score"] * points.get(r["problem_id"], 0), 4)
        cell["_cands"].append({"submission_id": r["id"], "judgment_id": r["judgment_id"], "verdict": r["verdict"],
                               "points": earned, "language": r["language"], "filename": r["filename"],
                               "created_at": r["created_at"],
                               "stale": r["problem_version"] != versions.get(r["problem_id"])})
    for adj in adjustments:
        st = students.get(adj["student_key"])
        if st is None:
            continue
        cell = st["cells"].setdefault(adj["problem_id"], {"submissions": 0, "pending": 0, "chosen": None,
                                                          "adjustments": [], "_cands": []})
        cell["adjustments"].append({k: adj[k] for k in ("id", "delta", "reason", "actor_id", "created_at")})
    for st in students.values():
        total = 0.0
        for pid, cell in st["cells"].items():
            cands = cell.pop("_cands")
            if cands:
                cell["chosen"] = cands[-1] if a["score_rule"] == "last" else max(cands, key=lambda c: (c["points"], c["created_at"]))
            base = cell["chosen"]["points"] if cell["chosen"] else 0.0
            delta = sum(x["delta"] for x in cell["adjustments"])
            cell["points"] = round(max(0.0, min(points.get(pid, 0), base + delta)), 2) if (cell["chosen"] or delta) else None
            total += cell["points"] or 0.0
        st["total"] = round(total, 2)
    ordered = sorted(students.values(), key=lambda s: (s["student_name"] or "").casefold())
    return {"assessment": a, "students": ordered}


def adjust(assessment_id: str, user, student_key_value: str, problem_id: str, delta: float, reason: str) -> Dict[str, Any]:
    reason = (reason or "").strip()
    if not reason:
        raise UserFacingError("Give a reason for the adjustment: it is kept with the grade.")
    if not isinstance(delta, (int, float)) or delta == 0 or abs(delta) > 10_000:
        raise UserFacingError("The adjustment must be a non-zero number of points.")
    with get_db() as conn:
        a = _load(conn, assessment_id, user)
        if problem_id not in {p["problem_id"] for p in a["problems"]}:
            raise UserFacingError("That problem isn't in this assessment.")
        if not conn.execute("SELECT 1 FROM code_submissions WHERE assessment_id = ? AND student_key = ? LIMIT 1",
                            (assessment_id, student_key_value)).fetchone():
            raise UserFacingError("No code from this student in this assessment.")
        conn.execute("INSERT INTO code_adjustments (id, assessment_id, student_key, problem_id, delta, reason, actor_id, "
                     "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (str(uuid.uuid4()), assessment_id, student_key_value, problem_id, float(delta), reason[:500],
                      user.id if user else None, _now()))
    return results(assessment_id, user)


def rejudge_assessment(assessment_id: str, user, problem_id: Optional[str] = None) -> int:
    with get_db() as conn:
        _load(conn, assessment_id, user)
        sql = "SELECT id FROM code_submissions WHERE assessment_id = ? AND kind = 'graded'"
        params = [assessment_id]
        if problem_id:
            sql += " AND problem_id = ?"
            params.append(problem_id)
        ids = [r["id"] for r in conn.execute(sql, params)]
    return submissions.rejudge(ids, user)


def results_csv(assessment_id: str, user) -> str:
    data = results(assessment_id, user)
    a = data["assessment"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Student"] + [f"{p['key']}: {p['title']} ({p['points']:g})" for p in a["problems"]]
               + [f"Total ({a['total_points']:g})", "Notes"])
    for st in data["students"]:
        row = [_csv_safe(st["student_name"] or "")]
        notes = []
        for p in a["problems"]:
            cell = st["cells"].get(p["problem_id"])
            if not cell:
                row.append("")
                continue
            row.append("" if cell["points"] is None else f"{cell['points']:g}")
            if cell["pending"]:
                notes.append(f"{p['key']}: still being judged")
            if cell.get("judge_errors") and not cell["chosen"]:
                notes.append(f"{p['key']}: judge error, rejudge")
            for adj in cell["adjustments"]:
                notes.append(f"{p['key']}: {adj['delta']:+g} ({adj['reason']})")
        row += [f"{st['total']:g}", _csv_safe("; ".join(notes))]
        w.writerow(row)
    return buf.getvalue()


def _csv_safe(text: str) -> str:
    # Spreadsheets run cells that start with = + - @ as formulas
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


# ─── Google Classroom / Microsoft Teams ───────────────────────────────────────

def import_from_school(provider: str, assessment_id: str, user, class_id: str, class_name: Optional[str],
                       assignment_id: str) -> Dict[str, Any]:
    from backend.app.services.connectors import get_connector
    from backend.app.services.connectors.base import ConnectorAPIError, SkipFile

    assessment = get_assessment(assessment_id, user)
    if not assessment["problems"]:
        raise UserFacingError("Add problems to the assessment first.")
    keys = {p["key"].upper(): p["problem_id"] for p in assessment["problems"]}
    single = assessment["problems"][0]["problem_id"] if len(assessment["problems"]) == 1 else None
    connector = get_connector(provider)
    assignment = connector.get_assignment(class_id, assignment_id)
    subs = connector.list_submissions(class_id, assignment_id)
    if not subs:
        raise UserFacingError("No student has turned in this assignment yet.")
    work = settings.UPLOADS_DIR / f"code_import_{uuid.uuid4().hex}"
    work.mkdir(parents=True, exist_ok=True)
    pending: List[Tuple[str, bytes, str, Optional[str], dict]] = []
    skipped: List[Dict[str, str]] = []
    budget = MAX_ZIP_BYTES
    try:
        for sub in subs:
            ref = {"provider": provider, "submission_id": sub.submission_id, "student_id": sub.student_id,
                   "student_name": sub.student_name, "updated_at": sub.updated_at}
            code_files = [f for f in sub.files if registry.for_extension(f.name) is not None
                          or f.name.lower().endswith(".zip")]
            if not code_files:
                skipped.append({"student": sub.student_name, "reason": "No code file attached."})
                continue
            for i, f in enumerate(code_files):
                try:
                    path = connector.download_file(f, str(work / f"{uuid.uuid4().hex}"), budget)
                except SkipFile as exc:
                    skipped.append({"student": sub.student_name, "reason": str(exc)})
                    continue
                except ConnectorAPIError as exc:
                    skipped.append({"student": sub.student_name, "reason": f"“{f.name}” couldn't be downloaded: {exc}"})
                    continue
                budget -= os.path.getsize(path)
                if f.name.lower().endswith(".zip"):
                    for e in ziputil.extract(Path(path), work / uuid.uuid4().hex, 200, MAX_ZIP_BYTES,
                                             settings.CODE_MAX_SOURCE_KB * 1024 * 4):
                        if registry.for_extension(e.path):
                            _, pid = _match(f"{sub.student_name}/{PurePosixPath(e.path).name}", keys, single)
                            pending.append((PurePosixPath(e.path).name, e.file.read_bytes(), sub.student_name, pid, ref))
                else:
                    _, pid = _match(f"{sub.student_name}/{f.name}", keys, single)
                    pending.append((f.name, Path(path).read_bytes(), sub.student_name, pid, ref))
        if not pending:
            raise UserFacingError("No code to grade: " + "; ".join(f"{s['student']}: {s['reason']}" for s in skipped[:3]))
        external = {"class_id": class_id, "class_name": class_name, "assignment_id": assignment_id,
                    "title": assignment.title, "max_points": assignment.max_points}
        with get_db() as conn:
            bid = _new_batch(conn, assessment, user, provider, external)
            for pos, (name, data, student, pid, ref) in enumerate(pending):
                _add_item(conn, assessment, user, bid, pos, name, data, student, pid, external_ref=ref)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    submissions.queue.service.start()
    submissions.queue.service.wake()
    batch = get_batch(bid, user)
    batch["not_imported"] = skipped
    return batch


def send_grades(batch_id: str, user) -> Dict[str, Any]:
    from backend.app.services.connectors import get_connector
    from backend.app.services.connectors.base import SignInRequired

    batch = get_batch(batch_id, user)
    if batch["source"] not in ("classroom", "teams") or not batch["external_assignment"]:
        raise UserFacingError("This batch wasn't imported from Google Classroom or Microsoft Teams.")
    if not batch["finished"]:
        raise UserFacingError("Wait until every file has been judged.")
    ext = batch["external_assignment"]
    connector = get_connector(batch["source"])
    assignment = connector.get_assignment(ext["class_id"], ext["assignment_id"])
    if not assignment.can_send_grades:
        raise UserFacingError(assignment.send_grades_note or "Grades can't be sent for this assignment.")
    data = results(batch["assessment_id"], user)
    total_points = data["assessment"]["total_points"] or 1
    by_key = {s["student_key"]: s for s in data["students"]}
    with get_db() as conn:
        refs = {}
        for r in conn.execute("SELECT student_key, external_ref FROM code_batch_items WHERE batch_id = ? "
                              "AND external_ref IS NOT NULL", (batch_id,)):
            refs[r["student_key"]] = json.loads(r["external_ref"])
    sent, not_sent = 0, []
    for key, ref in refs.items():
        st = by_key.get(key)
        name = ref.get("student_name") or "A student"
        if st is None:
            not_sent.append({"student": name, "reason": "Not graded."})
            continue
        if any(c["pending"] for c in st["cells"].values()):
            not_sent.append({"student": name, "reason": "Still being judged."})
            continue
        grade = round(st["total"] / total_points * float(assignment.max_points), 2)
        try:
            connector.send_grade(ext["class_id"], ext["assignment_id"], ref["submission_id"], grade)
            sent += 1
        except SignInRequired:
            raise
        except UserFacingError as exc:
            not_sent.append({"student": name, "reason": str(exc)})
    sent_at = None
    if sent:
        sent_at = _now()
        with get_db() as conn:
            conn.execute("UPDATE code_batches SET grades_sent_at = ? WHERE id = ?", (sent_at, batch_id))
    return {"sent": sent, "not_sent": not_sent, "grades_sent_at": sent_at}
