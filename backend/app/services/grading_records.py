import json
import time
import uuid
import logging
from datetime import datetime, timezone
from typing import Optional

from backend.app.database import get_db
from backend.app.models import GradingResponse

logger = logging.getLogger(__name__)


class GradingRecordSaveError(RuntimeError):
    """Raised when a computed grade could not be written to grading_records."""


def save_grading_record(
    res: GradingResponse,
    student_text: str,
    sub_type: str,
    sub_filename: Optional[str] = None
) -> None:
    """
    Persists a graded submission for auditing and history, filling in the record
    metadata on `res`. Raises GradingRecordSaveError if the write fails, so callers
    never report a grade that was silently lost.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    record_id = res.id or str(uuid.uuid4())
    res.id = record_id
    res.created_at = now_iso
    res.submission_type = sub_type
    res.submission_filename = sub_filename
    res.student_text = student_text
    t0 = time.perf_counter()
    try:
        with get_db() as conn:
            conn.execute("""
                INSERT INTO grading_records (
                    id, assessment_id, assessment_title, submission_type, submission_filename,
                    student_text, total_score, max_score, percentage,
                    requires_teacher_review, review_reasons,
                    criterion_results, evidence_citations, provenance,
                    question_results, overall_feedback, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                now_iso
            ))
    except Exception as e:
        logger.error(f"[Persistence] Failed to save grading record for '{sub_filename or sub_type}': {e}", exc_info=True)
        raise GradingRecordSaveError(str(e)) from e
    save_ms = (time.perf_counter() - t0) * 1000
    logger.info(f"[Persistence] Recorded submission '{sub_filename or sub_type}' to DB in {save_ms:.2f}ms")
