"""
Grades a student's stored submission: the one path used by the teacher's Grade button,
by batch grading of selected submissions and by ZIP uploads mapped to submissions.

Lifecycle of submissions.submission_status:
    submitted -> queued (in a batch) -> grading -> graded -> published
    failures:  extraction_failed, grading_failed   (reason in grading_error)

A submission is claimed with one conditional UPDATE before any work starts, so the same
submission can never be graded twice at once. The grading record, the evaluation_results
row and the 'graded' status are written in one transaction; a re-grade replaces the
previous (unpublished) record instead of adding a second one. Nothing is saved as a
successful result unless the marks pass validate_grading_response().
"""
import logging
import math
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence

from backend.app.auth import audit_event
from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError, public_error_message
from backend.app.models import AssessmentResponse, GradingResponse, QuestionGradingResult
from backend.app.services.grading import GradingEngine
from backend.app.services.grading_records import save_grading_record
from backend.app.services.text_extractor import TextExtractor

logger = logging.getLogger(__name__)

# Statuses from which each kind of caller may start grading
INDIVIDUAL_GRADABLE = ("submitted", "graded", "grading_failed", "extraction_failed")
BATCH_GRADABLE = ("submitted", "queued", "grading_failed", "extraction_failed")
FAILED_STATUSES = ("grading_failed", "extraction_failed")

MARK_TOLERANCE = 0.05  # engine rounds each mark to 2 decimals


class SubmissionGradingError(Exception):
    """A grading attempt that did not produce a saved result. `detail` is safe to show."""

    def __init__(self, status_code: int, detail: str, category: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.category = category


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(stage: str, submission_id: str, assessment_id: Optional[str], batch_id: Optional[str],
         outcome: str, t0: float, category: Optional[str] = None):
    logger.info(
        "[SubmissionGrading] stage=%s outcome=%s submission=%s assessment=%s batch=%s category=%s duration_ms=%.1f",
        stage, outcome, submission_id, assessment_id, batch_id or "-", category or "-",
        (time.perf_counter() - t0) * 1000,
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _bad_number(x) -> bool:
    return x is None or not isinstance(x, (int, float)) or math.isnan(x) or math.isinf(x)


def validate_grading_response(res: GradingResponse, assessment: AssessmentResponse) -> List[str]:
    """
    Problems that make a result unsafe to save as graded (empty list = valid):
    marks outside [0, max], totals that don't add up, or questions missing from the result.
    """
    errors: List[str] = []
    tol = MARK_TOLERANCE

    def check_mark(awarded, maximum, where):
        if _bad_number(awarded) or _bad_number(maximum):
            errors.append(f"{where}: marks are not a number")
            return
        if maximum < 0:
            errors.append(f"{where}: maximum marks are negative")
        if awarded < -1e-9:
            errors.append(f"{where}: awarded marks are negative ({awarded})")
        if awarded > maximum + tol:
            errors.append(f"{where}: awarded {awarded} exceeds maximum {maximum}")

    check_mark(res.total_score, res.max_score, "Total")
    if not _bad_number(res.max_score) and abs(res.max_score - assessment.total_marks) > tol:
        errors.append(f"Total maximum {res.max_score} does not match the assessment's {assessment.total_marks}")

    questions = res.question_results or []
    expected = len(assessment.questions or []) or 1
    if len(questions) != expected:
        errors.append(f"Expected results for {expected} question(s), got {len(questions)}")

    q_sum = 0.0
    for qr in questions:
        where = f"Question {qr.question_order}"
        check_mark(qr.awarded_marks, qr.max_marks, where)
        crit_sum = 0.0
        for i, cb in enumerate(qr.criterion_breakdown):
            check_mark(cb.awarded_marks, cb.max_marks, f"{where}, criterion {i + 1} ({cb.criterion_name})")
            crit_sum += cb.awarded_marks if not _bad_number(cb.awarded_marks) else 0.0
        if qr.criterion_breakdown and not _bad_number(qr.awarded_marks):
            # The engine caps a question at its maximum, so only a sum below it must match exactly
            if abs(min(crit_sum, qr.max_marks) - qr.awarded_marks) > tol:
                errors.append(f"{where}: awarded {qr.awarded_marks} is not the sum of its criteria ({crit_sum:.2f})")
        q_sum += qr.awarded_marks if not _bad_number(qr.awarded_marks) else 0.0

    if questions and not _bad_number(res.total_score):
        if abs(min(q_sum, res.max_score) - res.total_score) > tol:
            errors.append(f"Total {res.total_score} is not the sum of the question marks ({q_sum:.2f})")
    if not _bad_number(res.total_score) and not _bad_number(res.max_score) and res.max_score > 0:
        if abs(res.total_score / res.max_score * 100 - res.percentage) > 0.2:
            errors.append(f"Percentage {res.percentage} does not match {res.total_score}/{res.max_score}")
    return errors


def ensure_question_results(res: GradingResponse, assessment: AssessmentResponse, student_text: str) -> None:
    """Single-question results come back without question_results; store them question-wise too."""
    if res.question_results:
        return
    q = (assessment.questions or [None])[0]
    res.question_results = [QuestionGradingResult(
        question_id=str(q.id) if q else "1",
        question_order=q.question_order if q else 1,
        question_text=q.question_text if q else assessment.question,
        model_answer=(q.model_answer if q else assessment.model_answer) or None,
        student_answer_slice=student_text,
        awarded_marks=res.total_score,
        max_marks=res.max_score,
        percentage=res.percentage,
        criterion_breakdown=[c.model_copy(deep=True) for c in res.criterion_breakdown],
        requires_teacher_review=res.requires_teacher_review,
        review_reasons=list(res.review_reasons),
        feedback=res.overall_feedback,
        question_feedback=res.overall_feedback,
        citations=list(res.citations),
    )]


def flag_missing_answers(res: GradingResponse) -> None:
    """A question with no answer found gets 0 (the engine's rule) and is flagged for the teacher."""
    for qr in res.question_results or []:
        if not (qr.student_answer_slice or "").strip():
            reason = f"Question {qr.question_order}: no answer was found in the submission."
            if reason not in qr.review_reasons:
                qr.review_reasons.append(reason)
            qr.requires_teacher_review = True
            if reason not in res.review_reasons:
                res.review_reasons.append(reason)
            res.requires_teacher_review = True


# ---------------------------------------------------------------------------
# State changes
# ---------------------------------------------------------------------------

def _load_submission(conn, submission_id: str):
    return conn.execute("""
        SELECT s.id, s.assessment_id, s.student_id, s.file_reference, s.submission_status,
               a.owner_id, u.full_name AS student_name
        FROM submissions s
        JOIN assessments a ON a.id = s.assessment_id
        LEFT JOIN users u ON u.id = s.student_id
        WHERE s.id = ?
    """, (submission_id,)).fetchone()


def _busy_error(status: str) -> SubmissionGradingError:
    if status == "grading":
        return SubmissionGradingError(409, "This submission is already being evaluated.", "busy")
    if status == "queued":
        return SubmissionGradingError(409, "This submission is queued in a batch and will be graded shortly.", "busy")
    if status == "published":
        return SubmissionGradingError(409, "This result is published. Unpublish it before grading again.", "published")
    return SubmissionGradingError(409, f"This submission cannot be graded while it is '{status}'.", "state")


def claim_submission(submission_id: str, teacher_id: str, allowed: Sequence[str]):
    """Moves the submission to 'grading' if the teacher owns it and its status allows it."""
    with get_db() as conn:
        row = _load_submission(conn, submission_id)
        if not row or row["owner_id"] != teacher_id:
            raise SubmissionGradingError(404, "Submission not found.", "not_found")
        placeholders = ",".join("?" for _ in allowed)
        cur = conn.execute(
            f"UPDATE submissions SET submission_status = 'grading', grading_started_at = ?, grading_error = NULL "
            f"WHERE id = ? AND submission_status IN ({placeholders})",
            (_now(), submission_id, *allowed),
        )
        if cur.rowcount == 0:
            raise _busy_error(row["submission_status"])
    return row


def _mark_failed(submission_id: str, status: str, message: str):
    with get_db() as conn:
        conn.execute(
            "UPDATE submissions SET submission_status = ?, grading_error = ? WHERE id = ? AND submission_status = 'grading'",
            (status, message, submission_id),
        )


def _resolve_file(path: Optional[str]) -> Path:
    """The file to read, which must lie inside the uploads directory."""
    if not path:
        raise UserFacingError("This submission has no stored answer file.")
    resolved = Path(path).resolve()
    root = settings.UPLOADS_DIR.resolve()
    if resolved != root and root not in resolved.parents:
        logger.error("[SubmissionGrading] refused file outside the uploads directory")
        raise UserFacingError("The submitted file is not available on the server.")
    if not resolved.is_file():
        raise UserFacingError("The submitted file is missing on the server. Ask the student to resubmit.")
    return resolved


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

def grade_submission_by_id(
    submission_id: str,
    teacher_id: str,
    feedback_mode: Optional[str] = None,
    source_path: Optional[str] = None,
    batch_id: Optional[str] = None,
    allowed_statuses: Sequence[str] = INDIVIDUAL_GRADABLE,
) -> GradingResponse:
    """
    Grades one submission and saves the result as an unpublished draft.
    `source_path` grades that file (a teacher's ZIP upload) instead of the student's stored file.
    Raises SubmissionGradingError when no result was saved; the submission then shows the reason.
    """
    from backend.app.routers.assessments import _fetch_assessment_by_id  # avoids an import cycle

    t_start = time.perf_counter()
    row = claim_submission(submission_id, teacher_id, allowed_statuses)
    assessment_id = row["assessment_id"]

    # 1. Read the answer file
    t0 = time.perf_counter()
    try:
        file_path = _resolve_file(source_path or row["file_reference"])
        extracted = TextExtractor.extract_from_file(str(file_path))
        student_text = (extracted.get("full_text") or "").strip()
    except Exception as e:
        message = public_error_message(e, "PDF extraction failed. Please check the uploaded document")
        _mark_failed(submission_id, "extraction_failed", message)
        _log("extract", submission_id, assessment_id, batch_id, "failed", t0, "extraction")
        raise SubmissionGradingError(422, message, "extraction")
    if not student_text:
        message = ("The file is empty or contains no readable text. If it is a scanned PDF, it needs OCR, "
                   "which is not available; ask the student for a typed or text-based PDF.")
        _mark_failed(submission_id, "extraction_failed", message)
        _log("extract", submission_id, assessment_id, batch_id, "empty", t0, "empty")
        raise SubmissionGradingError(422, message, "empty")
    _log("extract", submission_id, assessment_id, batch_id, "ok", t0)

    # 2. Grade with the RAG pipeline, then validate
    t0 = time.perf_counter()
    ext = os.path.splitext(str(file_path))[1].lower() or ".txt"
    label = f"{row['student_name'] or 'Student'} ({ext.lstrip('.').upper()})"
    try:
        assessment = _fetch_assessment_by_id(assessment_id)
        result = GradingEngine.grade_submission(
            assessment=assessment,
            student_text=student_text,
            submission_type="submission",
            submission_filename=label,
            feedback_mode=feedback_mode,
        )
        ensure_question_results(result, assessment, student_text)
        flag_missing_answers(result)
    except Exception as e:
        message = public_error_message(e, "The grading engine failed on this submission")
        _mark_failed(submission_id, "grading_failed", message)
        _log("grade", submission_id, assessment_id, batch_id, "failed", t0, "engine")
        raise SubmissionGradingError(500, message, "engine")

    problems = validate_grading_response(result, assessment)
    if problems:
        ref = uuid.uuid4().hex[:8]
        logger.error("[SubmissionGrading] [error-ref %s] invalid result for submission %s: %s", ref, submission_id, problems)
        message = f"The grading result failed validation and was not saved (reference {ref})."
        _mark_failed(submission_id, "grading_failed", message)
        _log("validate", submission_id, assessment_id, batch_id, "failed", t0, "validation")
        raise SubmissionGradingError(500, message, "validation")
    _log("grade", submission_id, assessment_id, batch_id, "ok", t0)

    # 3. Save: replace any earlier draft, link it to the submission, mark graded
    t0 = time.perf_counter()
    result.id = None
    try:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM grading_records WHERE submission_id = ? AND evaluation_status != 'published'",
                (submission_id,),
            )
            save_grading_record(
                result, student_text, sub_type="submission", sub_filename=label, conn=conn,
                owner_id=row["owner_id"], student_id=row["student_id"], teacher_id=teacher_id,
            )
            conn.execute("UPDATE grading_records SET submission_id = ? WHERE id = ?", (submission_id, result.id))
            now = _now()
            conn.execute("""
                INSERT INTO evaluation_results (
                    id, submission_id, grading_record_id, total_marks, feedback,
                    evaluation_status, published_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'draft', NULL, ?, ?)
                ON CONFLICT(submission_id) DO UPDATE SET
                    grading_record_id = excluded.grading_record_id,
                    total_marks = excluded.total_marks,
                    feedback = excluded.feedback,
                    evaluation_status = 'draft',
                    published_at = NULL,
                    updated_at = excluded.updated_at
            """, (str(uuid.uuid4()), submission_id, result.id, result.total_score,
                  result.overall_feedback or "", now, now))
            cur = conn.execute(
                "UPDATE submissions SET submission_status = 'graded', graded_at = ?, grading_error = NULL "
                "WHERE id = ? AND submission_status = 'grading'",
                (now, submission_id),
            )
            if cur.rowcount == 0:
                raise RuntimeError("submission left the 'grading' state while it was graded")
            audit_event(conn, teacher_id, "grading.graded", "submission", submission_id)
    except Exception as e:
        message = public_error_message(e, "Grading finished but the result could not be saved. Please try again")
        _mark_failed(submission_id, "grading_failed", message)
        _log("save", submission_id, assessment_id, batch_id, "failed", t0, "persistence")
        raise SubmissionGradingError(500, message, "persistence")

    result.submission_id = submission_id
    result.evaluation_status = "draft"
    _log("done", submission_id, assessment_id, batch_id, "ok", t_start)
    return result
