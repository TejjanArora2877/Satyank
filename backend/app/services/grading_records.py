import json
import time
import uuid
import logging
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Optional

from backend.app.database import get_db
from backend.app.models import CriterionGradingResult, GradingResponse
from backend.app.services.preprocessor import Preprocessor

logger = logging.getLogger(__name__)


def _redact_criterion(result: CriterionGradingResult) -> None:
    redact = Preprocessor.redact_student_pii
    result.reason = redact(result.reason)
    result.feedback = redact(result.feedback)
    result.contradictions_detected = [redact(c) for c in result.contradictions_detected]


def redact_grading_response(res: GradingResponse) -> None:
    """
    Redacts personal details (emails, phone numbers, SSNs, student IDs) in every part of
    a graded submission that can carry the student's own words: the answer, per-question
    answer slices, feedback, reasons, contradiction messages (which quote the answer) and
    review reasons. Rubric concepts and textbook citations are left as they are. Updates
    `res` in place; marks are not affected.
    """
    redact = Preprocessor.redact_student_pii
    res.student_text = redact(res.student_text)
    res.overall_feedback = redact(res.overall_feedback)
    res.review_reasons = [redact(r) for r in res.review_reasons]
    for crit in res.criterion_breakdown:
        _redact_criterion(crit)
    for qr in res.question_results or []:
        qr.student_answer_slice = redact(qr.student_answer_slice)
        qr.feedback = redact(qr.feedback)
        qr.question_feedback = redact(qr.question_feedback)
        qr.review_reasons = [redact(r) for r in qr.review_reasons]
        for crit in qr.criterion_breakdown:
            _redact_criterion(crit)


class GradingRecordSaveError(RuntimeError):
    """Raised when a computed grade could not be written to grading_records."""


def save_grading_record(
    res: GradingResponse,
    student_text: str,
    sub_type: str,
    sub_filename: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
    owner_id: Optional[str] = None,
    student_id: Optional[str] = None,
    teacher_id: Optional[str] = None,
) -> None:
    """
    Persists a graded submission for auditing and history, filling in the record
    metadata on `res`. Personal details in the student's text are redacted first, in
    the stored record and in `res` alike, so the response matches what was saved.
    Raises GradingRecordSaveError if the write fails, so callers never report a grade
    that was silently lost. With `conn`, the record is written on that connection and
    the caller commits, so it can be saved in one transaction with other writes.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    record_id = res.id or str(uuid.uuid4())
    res.id = record_id
    res.created_at = now_iso
    res.submission_type = sub_type
    res.submission_filename = sub_filename
    res.student_text = student_text
    redact_grading_response(res)
    student_text = res.student_text
    t0 = time.perf_counter()
    try:
        with (nullcontext(conn) if conn is not None else get_db()) as db:
            db.execute("""
                INSERT INTO grading_records (
                    id, assessment_id, assessment_title, submission_type, submission_filename,
                    student_text, total_score, max_score, percentage,
                    requires_teacher_review, review_reasons,
                    criterion_results, evidence_citations, provenance,
                    question_results, overall_feedback, created_at,
                    owner_id, student_id, teacher_id, evaluation_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record_id,
                res.assessment_id,
                res.assessment_title,
                sub_type,
                sub_filename,
                student_text,
                res.total_score,
                res.max_score,
                res.percentage,
                1 if res.requires_teacher_review else 0,
                json.dumps(res.review_reasons),
                json.dumps([c.model_dump() for c in res.criterion_breakdown]),
                json.dumps([cit.model_dump() for cit in res.citations]),
                json.dumps(res.provenance),
                json.dumps([q.model_dump() for q in res.question_results]) if res.question_results else None,
                res.overall_feedback or "",
                now_iso,
                owner_id,
                student_id,
                teacher_id,
                "draft"
            ))
    except Exception as e:
        logger.error(f"[Persistence] Failed to save grading record for '{sub_filename or sub_type}': {e}", exc_info=True)
        raise GradingRecordSaveError(str(e)) from e
    save_ms = (time.perf_counter() - t0) * 1000
    logger.info(f"[Persistence] Recorded submission '{sub_filename or sub_type}' to DB in {save_ms:.2f}ms")
