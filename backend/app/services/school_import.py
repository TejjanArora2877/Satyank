"""
Imports turned-in answers from a connected Google Classroom or Microsoft Teams assignment
into an ordinary batch, and sends a finished batch's grades back.

An import downloads each student's attachments into a temporary folder and starts a
batch on it (BatchManager), so grading, progress, results and CSV export work exactly as
for a ZIP upload. Each batch item remembers its submission (batch_items.external_ref):
- a later import skips submissions already graded, or still waiting, unchanged since;
- send-grades knows where each grade goes.
"""
import json
import logging
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set, Tuple

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.models import (
    AssessmentResponse,
    BatchItemResult,
    ImportNote,
    ImportSubmissionsRequest,
    ImportSubmissionsResponse,
    SendGradesResponse,
)
from backend.app.services.batch_manager import MAX_UNCOMPRESSED_BYTES, MAX_ZIP_FILES, BatchManager
from backend.app.services.connectors import get_connector
from backend.app.services.connectors.base import (
    BaseConnector,
    ConnectorAPIError,
    ExternalSubmission,
    SignInRequired,
    SkipFile,
)
from backend.app.services.text_extractor import TextExtractor

logger = logging.getLogger(__name__)

_UNSAFE_NAME = re.compile(r"[^\w .,'()-]+", re.UNICODE)


def _safe_filename(student_name: str, used: Set[str], ext: str) -> str:
    base = " ".join(_UNSAFE_NAME.sub(" ", student_name).split())[:80].strip(" .") or "Student"
    name, n = f"{base}{ext}", 2
    while name.lower() in used:
        name, n = f"{base} ({n}){ext}", n + 1
    used.add(name.lower())
    return name


def _nothing_imported(notes: List[ImportNote], shown: int = 3) -> str:
    """The error when no answer could be imported, with the reasons (they would be lost otherwise)."""
    message = "None of the turned-in answers could be imported."
    if notes:
        reasons = " ".join(f"{n.student}: {n.reason}" for n in notes[:shown])
        more = f" (and {len(notes) - shown} more)" if len(notes) > shown else ""
        message += f" {reasons}{more}"
    return message


def _sentence(text: str) -> str:
    text = text.strip() or "no file could be downloaded"
    return text[0].upper() + text[1:] + ("" if text.endswith(".") else ".")


def _already_imported(provider: str, class_id: str, assignment_id: str) -> Set[Tuple[str, str]]:
    """
    (submission id, turned-in marker) of submissions graded, or still waiting to be, from
    earlier imports. An item of a failed batch stays 'pending' for good, so it counts only
    while its batch is still running.
    """
    with get_db() as conn:
        rows = conn.execute("""
            SELECT bi.external_ref FROM batch_items bi
            JOIN batch_jobs bj ON bj.batch_id = bi.batch_id
            WHERE bj.source = ? AND bi.external_ref IS NOT NULL
              AND (bi.status = 'completed' OR (bi.status = 'pending' AND bj.status = 'processing'))
              AND json_extract(bj.external_assignment, '$.class_id') = ?
              AND json_extract(bj.external_assignment, '$.assignment_id') = ?
        """, (provider, class_id, assignment_id)).fetchall()
    seen = set()
    for r in rows:
        ref = json.loads(r["external_ref"])
        seen.add((ref.get("submission_id"), ref.get("updated_at")))
    return seen


def _combine_as_text(files: List[Tuple[str, str]], dest_path: str) -> Tuple[int, List[str]]:
    """
    One student's several attachments, graded as one answer: their text in order.
    Returns (files whose text was used, reasons others were left out). A file that can't
    be read is left out rather than stopping the import.
    """
    parts, reasons = [], []
    for path, name in files:
        try:
            text = TextExtractor.extract_from_file(path).get("full_text", "")
        except Exception as e:
            logger.warning(f"Could not read an imported attachment: {e!r}")
            reasons.append(f"“{name}” couldn't be read")
            continue
        if text and text.strip():
            parts.append(text.strip())
    with open(dest_path, "w", encoding="utf-8") as out:
        out.write("\n\n".join(parts))
    return len(parts), reasons


def _download_submission(
    connector: BaseConnector, sub: ExternalSubmission, work_dir: str, budget: int
) -> Tuple[List[Tuple[str, str]], List[str], int]:
    """
    ((path, attachment name) downloaded, reasons files were left out, bytes used).
    One attachment the provider refuses (deleted, no access) is left out with its reason;
    an expired sign-in or a lost connection still stops the import.
    """
    downloaded, reasons, used = [], [], 0
    for i, f in enumerate(sub.files):
        try:
            path = connector.download_file(f, os.path.join(work_dir, f"file{i}"), budget - used)
        except SkipFile as e:
            reasons.append(str(e))
            continue
        except ConnectorAPIError as e:
            logger.warning(f"{connector.provider}: attachment of submission {sub.submission_id} not downloaded: {e}")
            reasons.append(f"“{f.name}” couldn't be downloaded: {e}")
            continue
        used += os.path.getsize(path)
        downloaded.append((path, f.name))
    return downloaded, reasons, used


def import_submissions(provider: str, req: ImportSubmissionsRequest, assessment: AssessmentResponse,
                       owner_id: Optional[str] = None) -> ImportSubmissionsResponse:
    connector = get_connector(provider)
    assignment = connector.get_assignment(req.class_id, req.assignment_id)
    submissions = connector.list_submissions(req.class_id, req.assignment_id)
    if not submissions:
        raise UserFacingError("No student has turned in this assignment yet.")

    seen = set() if req.regrade_all else _already_imported(provider, req.class_id, req.assignment_id)
    fresh = [s for s in submissions if (s.submission_id, s.updated_at) not in seen]
    already_graded = len(submissions) - len(fresh)
    if not fresh:
        raise UserFacingError(
            f"All {len(submissions)} turned-in answers were already imported. "
            f"Tick “Grade again” to grade them once more."
        )

    notes: List[ImportNote] = []
    if len(fresh) > MAX_ZIP_FILES:
        notes.append(ImportNote(
            student=f"{len(fresh) - MAX_ZIP_FILES} more students",
            reason=f"Satyank grades up to {MAX_ZIP_FILES} answers at a time. Import again after this batch to get the rest.",
        ))
        fresh = fresh[:MAX_ZIP_FILES]

    temp_dir = str(settings.UPLOADS_DIR / f"import_{uuid.uuid4()}")
    os.makedirs(temp_dir, exist_ok=True)
    files: List[Tuple[str, str]] = []
    refs: List[Dict] = []
    used_names: Set[str] = set()
    budget = MAX_UNCOMPRESSED_BYTES
    try:
        for i, sub in enumerate(fresh):
            if not sub.files:
                what = ", ".join(sub.other_attachments[:3])
                notes.append(ImportNote(
                    student=sub.student_name,
                    reason=f"No file to grade (attached: {what})." if what else "Nothing was attached.",
                ))
                continue
            work_dir = os.path.join(temp_dir, f"_s{i}")
            downloaded, reasons, used = _download_submission(connector, sub, work_dir, budget)
            budget -= used
            if not downloaded:
                notes.append(ImportNote(student=sub.student_name, reason=_sentence("; ".join(reasons))))
                continue

            if len(downloaded) == 1:
                ext = os.path.splitext(downloaded[0][0])[1]
                name = _safe_filename(sub.student_name, used_names, ext)
                final_path = os.path.join(temp_dir, name)
                shutil.move(downloaded[0][0], final_path)
                file_count = 1
            else:
                name = _safe_filename(sub.student_name, used_names, ".txt")
                final_path = os.path.join(temp_dir, name)
                file_count, unreadable = _combine_as_text(downloaded, final_path)
                reasons += unreadable
            shutil.rmtree(work_dir, ignore_errors=True)
            if file_count == 0:
                os.remove(final_path)
                notes.append(ImportNote(student=sub.student_name, reason=_sentence("; ".join(reasons) or "no readable text")))
                continue

            files.append((name, final_path))
            refs.append({
                "submission_id": sub.submission_id,
                "student_id": sub.student_id,
                "student_name": sub.student_name,
                "updated_at": sub.updated_at,
                "files": file_count,
            })
            if reasons:
                notes.append(ImportNote(student=sub.student_name, reason="Left out: " + "; ".join(reasons) + "."))

        if not files:
            raise UserFacingError(_nothing_imported(notes))
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    batch = BatchManager.start_batch_job(
        assessment=assessment,
        extracted_files=files,
        temp_dir=temp_dir,
        feedback_mode=req.feedback_mode,
        source=provider,
        owner_id=owner_id,
        external_assignment={
            "class_id": req.class_id,
            "class_name": req.class_name,
            "assignment_id": req.assignment_id,
            "title": assignment.title,
            "max_points": assignment.max_points,
        },
        external_refs=refs,
    )
    return ImportSubmissionsResponse(batch=batch, imported=len(files), already_graded=already_graded, not_imported=notes)


class BatchNotFound(Exception):
    """No batch with this id."""


def send_grades(batch_id: str, include_needs_review: bool) -> SendGradesResponse:
    job = BatchManager.get_batch(batch_id)
    if job is None:
        raise BatchNotFound(batch_id)
    if not job.source or not job.external_assignment:
        raise UserFacingError("This batch wasn't imported from Google Classroom or Microsoft Teams.")
    if job.status == "processing":
        raise UserFacingError("Wait until the batch has finished grading.")

    connector = get_connector(job.source)
    ext = job.external_assignment
    assignment = connector.get_assignment(ext["class_id"], ext["assignment_id"])
    if not assignment.can_send_grades:
        raise UserFacingError(assignment.send_grades_note or "Grades can't be sent for this assignment.")
    max_points = float(assignment.max_points)

    with get_db() as conn:
        items = conn.execute(
            "SELECT status, result_json, external_ref FROM batch_items WHERE batch_id = ? ORDER BY seq", (batch_id,)
        ).fetchall()

    sent, not_sent = 0, []
    for item in items:
        if not item["external_ref"]:
            continue
        ref = json.loads(item["external_ref"])
        student = ref.get("student_name") or "A student"
        result = BatchItemResult.model_validate_json(item["result_json"]) if item["result_json"] else None
        if item["status"] != "completed" or result is None:
            not_sent.append(ImportNote(student=student, reason=(result.error_message if result and result.error_message else "Not graded.")))
            continue
        if result.requires_teacher_review and not include_needs_review:
            not_sent.append(ImportNote(student=student, reason="Needs your review in Satyank first."))
            continue
        pct = result.percentage
        if pct is None:
            pct = (result.total_score / result.max_score * 100) if result.max_score else 0.0
        points = round(max(0.0, min(100.0, pct)) / 100 * max_points, 2)
        try:
            connector.send_grade(ext["class_id"], ext["assignment_id"], ref["submission_id"], points)
            sent += 1
        except SignInRequired:
            raise
        except UserFacingError as e:
            not_sent.append(ImportNote(student=student, reason=str(e)))

    sent_at = None
    if sent:
        sent_at = datetime.now(timezone.utc).isoformat()
        with get_db() as conn:
            conn.execute("UPDATE batch_jobs SET grades_sent_at = ? WHERE batch_id = ?", (sent_at, batch_id))
    return SendGradesResponse(sent=sent, not_sent=not_sent, grades_sent_at=sent_at)
