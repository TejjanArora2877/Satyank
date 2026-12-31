import os
import time
import uuid
import json
import shutil
import logging
from typing import List, Optional
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException, Query, status, Response

logger = logging.getLogger(__name__)
from backend.app.config import settings
from backend.app.errors import public_error_message
from backend.app.uploads import save_upload_limited, mb_to_bytes
from backend.app.database import get_db
from backend.app.models import (
    GradeTextRequest,
    GradingResponse,
    GradingRecordSummary,
    GradingRecordPage,
    BatchJobResponse,
    BatchJobListResponse,
    CriterionGradingResult,
    EvidenceCitation,
    QuestionGradingResult,
    DeleteRecordsBatchRequest
)
from backend.app.routers.assessments import _fetch_assessment_by_id, _fetch_visible_assessment
from backend.app.services.auth.accounts import User
from backend.app.services.auth.deps import may_change, owner_filter, require_staff
from backend.app.services.text_extractor import TextExtractor
from backend.app.services.grading import GradingEngine
from backend.app.services.batch_manager import BatchManager
from backend.app.services.grading_records import GradingRecordSaveError
from backend.app.services.grading_records import save_grading_record as _save_grading_record  # re-exported for tests

router = APIRouter(prefix="/grading", tags=["Grading Engine"], dependencies=[Depends(require_staff)])

def _save_or_raise(res: GradingResponse, student_text: str, sub_type: str, sub_filename: Optional[str] = None,
                   owner_id: Optional[str] = None):
    """Saves the record; a grade that cannot be saved is reported as an error instead of being returned unsaved."""
    try:
        _save_grading_record(res, student_text, sub_type, sub_filename, owner_id=owner_id)
    except GradingRecordSaveError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Grading finished but the result could not be saved. Please try again."
        )

_FULL_RECORD_COLUMNS = """
    g.id, g.assessment_id, g.submission_type, g.submission_filename,
    g.student_text, g.total_score, g.max_score, g.percentage,
    g.requires_teacher_review, g.review_reasons,
    g.criterion_results, g.evidence_citations, g.provenance,
    g.question_results, g.overall_feedback, g.created_at,
    COALESCE(a.title, g.assessment_title) as assessment_title
"""

_SUMMARY_COLUMNS = """
    g.id, g.assessment_id, g.submission_type, g.submission_filename,
    g.total_score, g.max_score, g.percentage, g.requires_teacher_review, g.created_at,
    COALESCE(a.title, g.assessment_title) as assessment_title
"""

_NEWEST_FIRST = " ORDER BY g.created_at DESC, g.rowid DESC"


def _records_filter(assessment_id: Optional[str], user: Optional[User] = None):
    """WHERE clause for the records `user` may see (all of them without a user)."""
    conditions, params = [], []
    if user is not None:
        where, owner_params = owner_filter(user, "g.owner_id")
        conditions.append(where)
        params += owner_params
    if assessment_id:
        conditions.append("g.assessment_id = ?")
        params.append(assessment_id)
    return (" WHERE " + " AND ".join(conditions) if conditions else ""), params


def _visible_batch(batch_id: str, user: User):
    job = BatchManager.get_batch(batch_id)
    if job is not None:
        with get_db() as conn:
            row = conn.execute("SELECT owner_id FROM batch_jobs WHERE batch_id = ?", (batch_id,)).fetchone()
        if row is None or not may_change(user, row["owner_id"]):
            job = None
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Batch job '{batch_id}' not found.")
    return job


@router.get("/records", response_model=List[GradingResponse])
def get_grading_records(
    response: Response,
    assessment_id: Optional[str] = None,
    limit: Optional[int] = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(require_staff),
):
    """
    Returns full historical grading records stored in SQLite, optionally filtered by
    assessment_id, most recent first. Without `limit` every record is returned; with it,
    one page, and the X-Total-Count header gives the number of matching records.
    For a lightweight list, use GET /grading/records/summary.
    """
    where, params = _records_filter(assessment_id, user)
    query = f"SELECT {_FULL_RECORD_COLUMNS} FROM grading_records g LEFT JOIN assessments a ON g.assessment_id = a.id{where}{_NEWEST_FIRST}"
    page_params = list(params)
    if limit is not None:
        query += " LIMIT ? OFFSET ?"
        page_params += [limit, offset]

    with get_db() as conn:
        rows = conn.execute(query, tuple(page_params)).fetchall()
        if limit is not None:
            total = conn.execute(f"SELECT COUNT(*) FROM grading_records g{where}", tuple(params)).fetchone()[0]
            response.headers["X-Total-Count"] = str(total)
    return [_row_to_grading_response(row) for row in rows]


@router.get("/records/summary", response_model=GradingRecordPage)
def get_grading_record_summaries(
    assessment_id: Optional[str] = None,
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(require_staff),
):
    """
    One page of the grading history for list views: scores and metadata only, most
    recent first, with the total number of matching records.
    """
    where, params = _records_filter(assessment_id, user)
    with get_db() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM grading_records g{where}", tuple(params)).fetchone()[0]
        rows = conn.execute(
            f"SELECT {_SUMMARY_COLUMNS} FROM grading_records g LEFT JOIN assessments a ON g.assessment_id = a.id"
            f"{where}{_NEWEST_FIRST} LIMIT ? OFFSET ?",
            tuple(params + [limit, offset]),
        ).fetchall()
    items = [
        GradingRecordSummary(
            id=row["id"],
            assessment_id=row["assessment_id"] or "",
            assessment_title=row["assessment_title"] or "Assessment",
            submission_type=row["submission_type"],
            submission_filename=row["submission_filename"],
            total_score=float(row["total_score"]),
            max_score=float(row["max_score"]),
            percentage=float(row["percentage"]),
            requires_teacher_review=bool(row["requires_teacher_review"]),
            created_at=row["created_at"],
        )
        for row in rows
    ]
    return GradingRecordPage(items=items, total=total, limit=limit, offset=offset)


@router.get("/records/{record_id}", response_model=GradingResponse)
def get_grading_record(record_id: str, user: User = Depends(require_staff)):
    """One full grading record: breakdown, citations, provenance and student text."""
    where, params = owner_filter(user, "g.owner_id")
    with get_db() as conn:
        row = conn.execute(
            f"SELECT {_FULL_RECORD_COLUMNS} FROM grading_records g "
            f"LEFT JOIN assessments a ON g.assessment_id = a.id WHERE g.id = ? AND {where}",
            (record_id, *params),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Grading record not found.")
    return _row_to_grading_response(row)


def _row_to_grading_response(row) -> GradingResponse:
    """Builds the API response from a grading_records row (selected with _FULL_RECORD_COLUMNS)."""
    try:
        review_reasons = json.loads(row["review_reasons"]) if row["review_reasons"] else []
    except Exception:
        review_reasons = []
    try:
        raw_crits = json.loads(row["criterion_results"]) if row["criterion_results"] else []
        criterion_breakdown = [CriterionGradingResult(**c) for c in raw_crits]
    except Exception:
        criterion_breakdown = []
    try:
        raw_cits = json.loads(row["evidence_citations"]) if row["evidence_citations"] else []
        citations = [EvidenceCitation(**cit) for cit in raw_cits]
    except Exception:
        citations = []
    try:
        provenance = json.loads(row["provenance"]) if row["provenance"] else {}
    except Exception:
        provenance = {}
    question_results = None
    if "question_results" in row.keys() and row["question_results"]:
        try:
            raw_q = json.loads(row["question_results"])
            question_results = [QuestionGradingResult(**q) for q in raw_q]
        except Exception:
            question_results = None
    overall_feedback = ""
    if "overall_feedback" in row.keys() and row["overall_feedback"]:
        overall_feedback = row["overall_feedback"]
    return GradingResponse(
        id=row["id"],
        assessment_id=row["assessment_id"] or "",
        assessment_title=row["assessment_title"] or "Assessment",
        submission_type=row["submission_type"],
        submission_filename=row["submission_filename"],
        student_text=row["student_text"],
        total_score=float(row["total_score"]),
        max_score=float(row["max_score"]),
        percentage=float(row["percentage"]),
        requires_teacher_review=bool(row["requires_teacher_review"]),
        review_reasons=review_reasons,
        criterion_breakdown=criterion_breakdown,
        citations=citations,
        provenance=provenance,
        question_results=question_results,
        overall_feedback=overall_feedback,
        created_at=row["created_at"]
    )


@router.delete("/records/{record_id}")
def delete_grading_record(record_id: str, user: User = Depends(require_staff)):
    """
    Deletes an individual grading record from SQLite by record_id.
    """
    where, params = owner_filter(user)
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(f"SELECT id FROM grading_records WHERE id = ? AND {where}", (record_id, *params))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Grading record '{record_id}' not found."
            )
        cursor.execute("DELETE FROM grading_records WHERE id = ?", (record_id,))
    return {"status": "deleted", "id": record_id}

@router.delete("/records")
def delete_grading_records(assessment_id: Optional[str] = None, user: User = Depends(require_staff)):
    """
    Deletes grading records from SQLite, optionally filtered by assessment_id.
    If assessment_id is omitted, deletes all grading records (a teacher's: those they may see).
    """
    where, params = owner_filter(user)
    with get_db() as conn:
        cursor = conn.cursor()
        if assessment_id:
            cursor.execute(f"DELETE FROM grading_records WHERE assessment_id = ? AND {where}", (assessment_id, *params))
        else:
            cursor.execute(f"DELETE FROM grading_records WHERE {where}", params)
        deleted_count = cursor.rowcount
    return {"status": "deleted", "deleted_count": deleted_count}

@router.post("/records/delete-batch")
def delete_grading_records_batch(payload: DeleteRecordsBatchRequest, user: User = Depends(require_staff)):
    """
    Deletes a list of grading records from SQLite by their IDs.
    """
    if not payload.record_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="record_ids list cannot be empty."
        )

    placeholders = ",".join("?" for _ in payload.record_ids)
    where, params = owner_filter(user)
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(f"DELETE FROM grading_records WHERE id IN ({placeholders}) AND {where}",
                       (*payload.record_ids, *params))
        deleted_count = cursor.rowcount
    return {"status": "deleted", "deleted_count": deleted_count}

@router.post("/grade-text", response_model=GradingResponse)
def grade_text(payload: GradeTextRequest, user: User = Depends(require_staff)):
    if not payload.assessment_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="assessment_id is required.")

    # Reject empty or whitespace-only answers
    if not payload.student_text or not payload.student_text.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Student answer text cannot be empty or whitespace only."
        )

    assessment = _fetch_visible_assessment(payload.assessment_id, user)
    student_text = payload.student_text.strip()

    grading_response = GradingEngine.grade_submission(
        assessment=assessment,
        student_text=student_text,
        submission_type="text",
        feedback_mode=payload.feedback_mode
    )

    _save_or_raise(grading_response, student_text, sub_type="text", owner_id=user.id)
    return grading_response

@router.post("/grade-file", response_model=GradingResponse)
def grade_file(
    assessment_id: str = Form(...),
    file: UploadFile = File(...),
    feedback_mode: Optional[str] = Form(None),
    user: User = Depends(require_staff),
):
    if not assessment_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="assessment_id is required.")

    assessment = _fetch_visible_assessment(assessment_id, user)

    filename = os.path.basename(file.filename or "student_submission")
    temp_path = str(settings.UPLOADS_DIR / f"temp_sub_{uuid.uuid4()}_{filename}")

    try:
        save_upload_limited(file, temp_path, mb_to_bytes(settings.MAX_SUBMISSION_UPLOAD_MB), "The submission file")

        t_ext0 = time.perf_counter()
        extracted = TextExtractor.extract_from_file(temp_path)
        student_text = extracted.get("full_text", "")
        ext_ms = (time.perf_counter() - t_ext0) * 1000
        logger.info(f"[TextExtractor] Extracted {len(student_text)} chars from '{filename}' in {ext_ms:.2f}ms")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=public_error_message(e, "Could not read text from this file")
        )
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass

    # Reject empty or unreadable uploaded documents
    if not student_text or not student_text.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty or contains no readable text."
        )

    grading_response = GradingEngine.grade_submission(
        assessment=assessment,
        student_text=student_text,
        submission_type="file",
        submission_filename=filename,
        feedback_mode=feedback_mode
    )

    _save_or_raise(grading_response, student_text, sub_type="file", sub_filename=filename, owner_id=user.id)
    return grading_response

@router.post("/batch-zip", response_model=BatchJobResponse, status_code=status.HTTP_202_ACCEPTED)
def grade_batch_zip(
    assessment_id: str = Form(...),
    file: UploadFile = File(...),
    feedback_mode: Optional[str] = Form(None),
    user: User = Depends(require_staff),
):
    """
    Accepts a ZIP archive containing student answer files (.pdf, .docx, .txt),
    validates archive safety, extracts supported documents, and triggers background batch grading.
    """
    if not assessment_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="assessment_id is required.")

    assessment = _fetch_visible_assessment(assessment_id, user)

    filename = file.filename or ""
    if not filename.lower().endswith(".zip"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file must be a .zip archive.")

    temp_zip_id = str(uuid.uuid4())
    temp_zip_path = str(settings.UPLOADS_DIR / f"batch_{temp_zip_id}.zip")
    temp_extract_dir = str(settings.UPLOADS_DIR / f"batch_{temp_zip_id}_extracted")

    try:
        save_upload_limited(file, temp_zip_path, mb_to_bytes(settings.MAX_BATCH_ZIP_MB), "The ZIP archive")
        extracted_files = BatchManager.validate_and_extract_zip(temp_zip_path, temp_extract_dir)
    except HTTPException:
        raise
    except Exception as e:
        if os.path.exists(temp_extract_dir):
            shutil.rmtree(temp_extract_dir, ignore_errors=True)
        # Validation messages (UserFacingError) are shown as-is; anything else is summarized
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=public_error_message(e, "Failed to process archive")
        )
    finally:
        if os.path.exists(temp_zip_path):
            try:
                os.remove(temp_zip_path)
            except Exception:
                pass

    batch_job = BatchManager.start_batch_job(
        assessment=assessment,
        extracted_files=extracted_files,
        temp_dir=temp_extract_dir,
        feedback_mode=feedback_mode,
        owner_id=user.id
    )
    return batch_job

@router.get("/batches", response_model=BatchJobListResponse)
def list_batches(limit: int = 20, user: User = Depends(require_staff)):
    """Most recent batch jobs first (without per-file results), so the UI can find an unfinished batch again."""
    return BatchJobListResponse(batches=BatchManager.list_batches(limit=max(1, min(limit, 100)),
                                                                  owner_filter=owner_filter(user)))

@router.get("/batch/{batch_id}", response_model=BatchJobResponse)
def get_batch_status(batch_id: str, user: User = Depends(require_staff)):
    """Returns live status, progress counters, and per-file results for a batch grading job."""
    return _visible_batch(batch_id, user)

@router.get("/batch/{batch_id}/csv")
def export_batch_csv(batch_id: str, user: User = Depends(require_staff)):
    """Generates and downloads a CSV summary report of batch grading results."""
    job = _visible_batch(batch_id, user)

    assessment = _fetch_assessment_by_id(job.assessment_id)
    csv_content = BatchManager.generate_csv_report(batch_id, assessment)
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename=satyank_batch_{batch_id}_results.csv"
        }
    )
