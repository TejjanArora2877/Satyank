import os
import time
import uuid
import json
import shutil
import logging
from typing import List, Optional
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Query, Request, status, Response, Depends
from datetime import datetime, timezone

logger = logging.getLogger(__name__)
from backend.app.config import settings
from backend.app.errors import UserFacingError, public_error_message
from backend.app.uploads import save_upload_limited, mb_to_bytes
from backend.app.database import get_db
from backend.app.models import (
    BatchGradeSubmissionsRequest,
    GradeSubmissionRequest,
    GradeTextRequest,
    GradingResponse,
    GradingRecordSummary,
    GradingRecordPage,
    BatchJobResponse,
    BatchJobListResponse,
    CriterionGradingResult,
    EvidenceCitation,
    MarksUpdateRequest,
    QuestionGradingResult,
    DeleteRecordsBatchRequest
)
from backend.app.routers.assessments import _fetch_assessment_by_id
from backend.app.services.text_extractor import TextExtractor
from backend.app.services.grading import GradingEngine
from backend.app.services.batch_manager import BatchManager
from backend.app.services.grading_records import GradingRecordSaveError
from backend.app.services.grading_records import save_grading_record as _save_grading_record  # re-exported for tests
from backend.app.services.submission_grading import (
    SubmissionGradingError,
    grade_submission_by_id,
)
from backend.app.auth import UserRole, audit_event, require_role, require_csrf, get_current_user

router = APIRouter(prefix="/grading", tags=["Grading Engine"])

ALLOWED_FEEDBACK_MODES = (None, "hybrid", "llm", "none")


def _client_ip(request: Optional[Request]) -> Optional[str]:
    return request.client.host if request is not None and request.client else None


def _check_feedback_mode(mode: Optional[str]) -> Optional[str]:
    if mode not in ALLOWED_FEEDBACK_MODES:
        raise HTTPException(status_code=400, detail="feedback_mode must be 'hybrid', 'llm' or 'none'.")
    return mode


def _owned_assessment_row(assessment_id: str, teacher_id: str):
    """The assessment row if this teacher owns it; 404 otherwise (no existence leak)."""
    with get_db() as conn:
        row = conn.execute("SELECT id, owner_id, status FROM assessments WHERE id = ?", (assessment_id,)).fetchone()
    if not row or row["owner_id"] != teacher_id:
        raise HTTPException(status_code=404, detail="Assessment not found")
    return row


def _save_or_raise(res: GradingResponse, student_text: str, sub_type: str, sub_filename: Optional[str] = None, owner_id: Optional[str] = None, student_id: Optional[str] = None, teacher_id: Optional[str] = None):
    """Saves the record; a grade that cannot be saved is reported as an error instead of being returned unsaved."""
    try:
        _save_grading_record(res, student_text, sub_type, sub_filename, owner_id=owner_id, student_id=student_id, teacher_id=teacher_id)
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
    g.submission_id, g.evaluation_status, g.published_at,
    COALESCE(a.title, g.assessment_title) as assessment_title
"""

_SUMMARY_COLUMNS = """
    g.id, g.assessment_id, g.submission_type, g.submission_filename,
    g.total_score, g.max_score, g.percentage, g.requires_teacher_review, g.created_at,
    g.submission_id, g.evaluation_status, g.published_at,
    COALESCE(a.title, g.assessment_title) as assessment_title
"""

_NEWEST_FIRST = " ORDER BY g.created_at DESC, g.rowid DESC"


def _records_scope(current: dict, assessment_id: Optional[str]):
    """WHERE clause limiting records to what the user may read: a teacher's own, a student's published ones."""
    if current["role"] == UserRole.TEACHER.value:
        where, params = " WHERE g.owner_id = ?", [current["user_id"]]
    else:
        where, params = " WHERE g.student_id = ? AND g.evaluation_status = 'published'", [current["user_id"]]
    if assessment_id:
        where += " AND g.assessment_id = ?"
        params.append(assessment_id)
    return where, params


@router.get("/records", response_model=List[GradingResponse])
def get_grading_records(
    response: Response,
    assessment_id: Optional[str] = None,
    limit: Optional[int] = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current=Depends(get_current_user),
):
    """
    Full grading records, most recent first: a teacher's own records, or a student's
    published results. Without `limit` every record is returned; with it, one page, and
    the X-Total-Count header gives the number of matching records.
    """
    role_where, role_params = _records_scope(current, assessment_id)
    query = f"SELECT {_FULL_RECORD_COLUMNS} FROM grading_records g LEFT JOIN assessments a ON g.assessment_id = a.id{role_where}{_NEWEST_FIRST}"
    page_params = list(role_params)
    if limit is not None:
        query += " LIMIT ? OFFSET ?"
        page_params += [limit, offset]

    with get_db() as conn:
        rows = conn.execute(query, tuple(page_params)).fetchall()
        if limit is not None:
            total = conn.execute(f"SELECT COUNT(*) FROM grading_records g{role_where}", tuple(role_params)).fetchone()[0]
            response.headers["X-Total-Count"] = str(total)
    results = [_row_to_grading_response(row) for row in rows]
    if current["role"] == UserRole.STUDENT.value:
        results = [_student_record_view(r) for r in results]
    return results


@router.get("/records/summary", response_model=GradingRecordPage)
def get_grading_record_summaries(
    assessment_id: Optional[str] = None,
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current=Depends(get_current_user),
):
    """
    One page of the grading history for list views: scores and metadata only, most
    recent first, with the total number of matching records.
    """
    role_where, params = _records_scope(current, assessment_id)
    with get_db() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM grading_records g{role_where}", tuple(params)).fetchone()[0]
        rows = conn.execute(
            f"SELECT {_SUMMARY_COLUMNS} FROM grading_records g LEFT JOIN assessments a ON g.assessment_id = a.id"
            f"{role_where}{_NEWEST_FIRST} LIMIT ? OFFSET ?",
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
            submission_id=row["submission_id"],
            evaluation_status=row["evaluation_status"],
            published_at=row["published_at"],
        )
        for row in rows
    ]
    return GradingRecordPage(items=items, total=total, limit=limit, offset=offset)


def _fetch_record_row(conn, record_id: str, current: dict):
    where, params = _records_scope(current, None)
    return conn.execute(
        f"SELECT {_FULL_RECORD_COLUMNS} FROM grading_records g LEFT JOIN assessments a ON g.assessment_id = a.id"
        f"{where} AND g.id = ?",
        tuple(params + [record_id]),
    ).fetchone()


@router.get("/records/{record_id}", response_model=GradingResponse)
def get_grading_record(record_id: str, current=Depends(get_current_user)):
    """One full grading record: breakdown, citations, provenance and student text."""
    with get_db() as conn:
        row = _fetch_record_row(conn, record_id, current)
    if not row:
        raise HTTPException(status_code=404, detail="Grading record not found.")
    res = _row_to_grading_response(row)
    return _student_record_view(res) if current["role"] == UserRole.STUDENT.value else res


def _student_record_view(res: GradingResponse) -> GradingResponse:
    """
    What a student may see of their published result: marks, the reason for each mark and
    the written feedback. Never the model answers, the rubric's expected concepts, the cited
    reference passages or the grading internals: classmates may still be answering.
    """
    def crit(c: CriterionGradingResult) -> CriterionGradingResult:
        return c.model_copy(update={
            "missing_concepts": [],
            "present_concepts": [],
            "contradictions_detected": [],
            "supporting_citations": [],
            "uce_signals": None,
        })
    return res.model_copy(update={
        "criterion_breakdown": [crit(c) for c in res.criterion_breakdown],
        "citations": [],
        "provenance": {},
        "review_reasons": [],
        "requires_teacher_review": False,
        "question_results": [
            q.model_copy(update={
                "model_answer": None,
                "citations": [],
                "review_reasons": [],
                "requires_teacher_review": False,
                "criterion_breakdown": [crit(c) for c in q.criterion_breakdown],
            })
            for q in res.question_results
        ] if res.question_results is not None else None,
    })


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
    keys = row.keys()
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
        created_at=row["created_at"],
        submission_id=row["submission_id"] if "submission_id" in keys else None,
        evaluation_status=row["evaluation_status"] if "evaluation_status" in keys else None,
        published_at=row["published_at"] if "published_at" in keys else None,
    )


def _release_submissions_of_records(conn, record_ids: List[str]):
    """A deleted record's submission becomes gradable again and loses its (draft or published) result."""
    if not record_ids:
        return
    placeholders = ",".join("?" for _ in record_ids)
    sub_ids = [r[0] for r in conn.execute(
        f"SELECT submission_id FROM grading_records WHERE id IN ({placeholders}) AND submission_id IS NOT NULL",
        tuple(record_ids),
    ).fetchall()]
    for sid in sub_ids:
        conn.execute("DELETE FROM evaluation_results WHERE submission_id = ?", (sid,))
        conn.execute(
            "UPDATE submissions SET submission_status = 'submitted', graded_at = NULL "
            "WHERE id = ? AND submission_status IN ('graded', 'published')",
            (sid,),
        )


@router.delete("/records/{record_id}")
def delete_grading_record(record_id: str, request: Request, current=Depends(require_csrf), teacher=Depends(require_role(UserRole.TEACHER))):
    """Deletes one of the teacher's grading records."""
    with get_db() as conn:
        row = conn.execute("SELECT id FROM grading_records WHERE id = ? AND owner_id = ?", (record_id, teacher["user_id"])).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grading record not found.")
        _release_submissions_of_records(conn, [record_id])
        conn.execute("DELETE FROM grading_records WHERE id = ?", (record_id,))
        audit_event(conn, teacher["user_id"], "grading.record_deleted", "grading_record", record_id, _client_ip(request))
    return {"status": "deleted", "id": record_id}


@router.delete("/records")
def delete_grading_records(request: Request, assessment_id: Optional[str] = None, current=Depends(require_csrf), teacher=Depends(require_role(UserRole.TEACHER))):
    """Deletes the teacher's grading records, optionally only those of one assessment."""
    where, params = " WHERE owner_id = ?", [teacher["user_id"]]
    if assessment_id:
        where += " AND assessment_id = ?"
        params.append(assessment_id)
    with get_db() as conn:
        ids = [r[0] for r in conn.execute(f"SELECT id FROM grading_records{where}", tuple(params)).fetchall()]
        _release_submissions_of_records(conn, ids)
        deleted_count = conn.execute(f"DELETE FROM grading_records{where}", tuple(params)).rowcount
        audit_event(conn, teacher["user_id"], "grading.records_deleted", "assessment", assessment_id or "*", _client_ip(request))
    return {"status": "deleted", "deleted_count": deleted_count}


@router.post("/records/delete-batch")
def delete_grading_records_batch(payload: DeleteRecordsBatchRequest, request: Request, current=Depends(require_csrf), teacher=Depends(require_role(UserRole.TEACHER))):
    """Deletes a list of the teacher's grading records by id (others' ids are ignored)."""
    if not payload.record_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="record_ids list cannot be empty.")
    placeholders = ",".join("?" for _ in payload.record_ids)
    params = tuple(payload.record_ids) + (teacher["user_id"],)
    with get_db() as conn:
        ids = [r[0] for r in conn.execute(
            f"SELECT id FROM grading_records WHERE id IN ({placeholders}) AND owner_id = ?", params
        ).fetchall()]
        _release_submissions_of_records(conn, ids)
        deleted_count = conn.execute(
            f"DELETE FROM grading_records WHERE id IN ({placeholders}) AND owner_id = ?", params
        ).rowcount
        audit_event(conn, teacher["user_id"], "grading.records_deleted", "grading_record", ",".join(ids)[:500], _client_ip(request))
    return {"status": "deleted", "deleted_count": deleted_count}


# ---------------------------------------------------------------------------
# Ad-hoc grading by the teacher (pasted text or an uploaded file, not linked to a student)
# ---------------------------------------------------------------------------

@router.post("/grade-text", response_model=GradingResponse)
def grade_text(payload: GradeTextRequest, current=Depends(require_csrf), teacher=Depends(require_role(UserRole.TEACHER))):
    if not payload.assessment_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="assessment_id is required.")
    _check_feedback_mode(payload.feedback_mode)

    # Reject empty or whitespace-only answers
    if not payload.student_text or not payload.student_text.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Student answer text cannot be empty or whitespace only."
        )

    assessment_row = _owned_assessment_row(payload.assessment_id, teacher["user_id"])
    assessment = _fetch_assessment_by_id(payload.assessment_id)
    student_text = payload.student_text.strip()

    grading_response = GradingEngine.grade_submission(
        assessment=assessment,
        student_text=student_text,
        submission_type="text",
        feedback_mode=payload.feedback_mode
    )

    _save_or_raise(
        grading_response,
        student_text,
        sub_type="text",
        owner_id=assessment_row["owner_id"],
        teacher_id=teacher["user_id"],
    )
    return grading_response

@router.post("/grade-file", response_model=GradingResponse)
def grade_file(
    assessment_id: str = Form(...),
    file: UploadFile = File(...),
    feedback_mode: Optional[str] = Form(None),
    current=Depends(require_csrf),
    teacher=Depends(require_role(UserRole.TEACHER))
):
    if not assessment_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="assessment_id is required.")
    _check_feedback_mode(feedback_mode)

    # Previously this handler used `assessment_row` without defining it, so every call
    # failed with NameError -> HTTP 500 after grading had run.
    assessment_row = _owned_assessment_row(assessment_id, teacher["user_id"])
    assessment = _fetch_assessment_by_id(assessment_id)

    filename = os.path.basename(file.filename or "student_submission")
    temp_path = str(settings.UPLOADS_DIR / f"temp_sub_{uuid.uuid4()}_{filename}")

    try:
        save_upload_limited(file, temp_path, mb_to_bytes(settings.MAX_SUBMISSION_UPLOAD_MB), "The submission file")

        t_ext0 = time.perf_counter()
        extracted = TextExtractor.extract_from_file(temp_path)
        student_text = extracted.get("full_text", "")
        ext_ms = (time.perf_counter() - t_ext0) * 1000
        logger.info(f"[TextExtractor] Extracted {len(student_text)} chars from an uploaded file in {ext_ms:.2f}ms")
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

    _save_or_raise(
        grading_response,
        student_text,
        sub_type="file",
        sub_filename=filename,
        owner_id=assessment_row["owner_id"],
        teacher_id=teacher["user_id"],
    )
    return grading_response


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------

@router.post("/batch-zip", response_model=BatchJobResponse, status_code=status.HTTP_202_ACCEPTED)
def grade_batch_zip(
    assessment_id: str = Form(...),
    file: UploadFile = File(...),
    feedback_mode: Optional[str] = Form(None),
    current=Depends(require_csrf),
    teacher=Depends(require_role(UserRole.TEACHER)),
):
    """
    Accepts a ZIP of answer files (.pdf, .docx, .txt). The archive is validated and
    extracted safely, and each file is graded in the background: a file named after a
    student submission ("<submission id>.pdf") as that submission, any other file as an
    unlinked record. Duplicate and unsupported files are reported per file.
    """
    if not assessment_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="assessment_id is required.")
    _check_feedback_mode(feedback_mode)

    _owned_assessment_row(assessment_id, teacher["user_id"])
    assessment = _fetch_assessment_by_id(assessment_id)

    filename = file.filename or ""
    if not filename.lower().endswith(".zip"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file must be a .zip archive.")

    temp_zip_id = str(uuid.uuid4())
    temp_zip_path = str(settings.UPLOADS_DIR / f"batch_{temp_zip_id}.zip")
    temp_extract_dir = str(settings.UPLOADS_DIR / f"batch_{temp_zip_id}_extracted")
    unsupported: List[str] = []

    try:
        save_upload_limited(file, temp_zip_path, mb_to_bytes(settings.MAX_BATCH_ZIP_MB), "The ZIP archive")
        extracted_files = BatchManager.validate_and_extract_zip(temp_zip_path, temp_extract_dir, unsupported)
    except HTTPException:
        if os.path.exists(temp_extract_dir):
            shutil.rmtree(temp_extract_dir, ignore_errors=True)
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

    return BatchManager.start_zip_submission_batch(
        assessment=assessment,
        extracted_files=extracted_files,
        unsupported=unsupported,
        temp_dir=temp_extract_dir,
        feedback_mode=feedback_mode,
        owner_id=teacher["user_id"],
    )


@router.post("/submissions/batch-grade", response_model=BatchJobResponse, status_code=status.HTTP_202_ACCEPTED)
def batch_grade_submissions(
    payload: BatchGradeSubmissionsRequest,
    current=Depends(require_csrf),
    teacher=Depends(require_role(UserRole.TEACHER)),
):
    """
    Grades several submissions of one assessment in the background, each from its stored
    file: the chosen `submission_ids`, or with `all_eligible` every submission not graded yet
    (or whose grading failed). Submissions already queued, being graded or published are
    recorded as skipped, so the same submission is never graded twice at once.
    """
    _check_feedback_mode(payload.feedback_mode)
    if not payload.all_eligible and not payload.submission_ids:
        raise HTTPException(status_code=400, detail="Choose at least one submission, or all eligible submissions.")
    _owned_assessment_row(payload.assessment_id, teacher["user_id"])
    assessment = _fetch_assessment_by_id(payload.assessment_id)
    try:
        return BatchManager.start_submission_batch(
            assessment,
            None if payload.all_eligible else payload.submission_ids,
            payload.feedback_mode,
            teacher["user_id"],
        )
    except UserFacingError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _owned_batch(batch_id: str, teacher_id: str):
    with get_db() as conn:
        owner = conn.execute("SELECT owner_id FROM batch_jobs WHERE batch_id = ?", (batch_id,)).fetchone()
    if not owner or owner["owner_id"] != teacher_id:
        raise HTTPException(status_code=404, detail="Batch job not found")


@router.get("/batches", response_model=BatchJobListResponse)
def list_batches(limit: int = 20, teacher=Depends(require_role(UserRole.TEACHER))):
    """The teacher's most recent batch jobs first (without per-file results), so the UI can find an unfinished batch again."""
    return BatchJobListResponse(batches=BatchManager.list_batches(limit=max(1, min(limit, 100)), owner_id=teacher["user_id"]))

@router.get("/batch/{batch_id}", response_model=BatchJobResponse)
def get_batch_status(batch_id: str, teacher=Depends(require_role(UserRole.TEACHER))):
    """Returns live status, progress counters, and per-file results for a batch grading job."""
    _owned_batch(batch_id, teacher["user_id"])
    job = BatchManager.get_batch(batch_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch job not found.")
    return job

@router.post("/batch/{batch_id}/retry-failed", response_model=BatchJobResponse)
def retry_batch_failures(batch_id: str, current=Depends(require_csrf), teacher=Depends(require_role(UserRole.TEACHER))):
    """Grades a finished batch's failed submissions again; the other results are kept."""
    _owned_batch(batch_id, teacher["user_id"])
    try:
        job = BatchManager.retry_failed(batch_id)
    except UserFacingError as e:
        raise HTTPException(status_code=409, detail=str(e))
    if not job:
        raise HTTPException(status_code=404, detail="Batch job not found")
    return job

@router.get("/batch/{batch_id}/csv")
def export_batch_csv(batch_id: str, teacher=Depends(require_role(UserRole.TEACHER))):
    """Generates and downloads a CSV summary report of batch grading results."""
    _owned_batch(batch_id, teacher["user_id"])
    job = BatchManager.get_batch(batch_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch job not found.")

    assessment = _fetch_assessment_by_id(job.assessment_id)
    csv_content = BatchManager.generate_csv_report(batch_id, assessment)
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename=satyank_batch_{batch_id}_results.csv"
        }
    )


# ---------------------------------------------------------------------------
# Student submissions: grading, review, marks, publication
# ---------------------------------------------------------------------------

@router.post("/submissions/{submission_id}/grade", response_model=GradingResponse)
def grade_student_submission(
    submission_id: str,
    payload: Optional[GradeSubmissionRequest] = None,
    current=Depends(require_csrf),
    teacher=Depends(require_role(UserRole.TEACHER)),
):
    """
    Grades a student's submitted answer directly from its stored file (no download or
    re-upload) and saves the result as an unpublished draft for the teacher to review.
    Grading again replaces the draft. A published result must be unpublished first.
    """
    feedback_mode = _check_feedback_mode(payload.feedback_mode if payload else None)
    try:
        return grade_submission_by_id(submission_id, teacher["user_id"], feedback_mode=feedback_mode)
    except SubmissionGradingError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


def _owned_record(conn, record_id: str, teacher_id: str):
    row = conn.execute(f"""
        SELECT {_FULL_RECORD_COLUMNS}, g.owner_id, g.student_id
        FROM grading_records g LEFT JOIN assessments a ON g.assessment_id = a.id
        WHERE g.id = ?
    """, (record_id,)).fetchone()
    if not row or row["owner_id"] != teacher_id:
        raise HTTPException(status_code=404, detail="Grading record not found")
    return row


@router.patch("/records/{record_id}/marks", response_model=GradingResponse)
def update_record_marks(
    record_id: str,
    payload: MarksUpdateRequest,
    request: Request,
    current=Depends(require_csrf),
    teacher=Depends(require_role(UserRole.TEACHER)),
):
    """
    The teacher corrects criterion marks of an unpublished result. Each mark must lie
    within 0 and the criterion's maximum; question totals, the total and the percentage
    are recomputed, and every change is kept in provenance.teacher_overrides.
    """
    with get_db() as conn:
        row = _owned_record(conn, record_id, teacher["user_id"])
        if row["evaluation_status"] == "published":
            raise HTTPException(status_code=409, detail="This result is published. Unpublish it before changing marks.")
        res = _row_to_grading_response(row)
        if not res.question_results:
            raise HTTPException(status_code=409, detail="This record has no question-wise marks to edit.")

        questions = {q.question_id: q for q in res.question_results}
        overrides = []
        for change in payload.changes:
            q = questions.get(change.question_id)
            if not q or change.criterion_index >= len(q.criterion_breakdown):
                raise HTTPException(status_code=400, detail="A mark change refers to an unknown question or criterion.")
            crit = q.criterion_breakdown[change.criterion_index]
            if change.awarded_marks != change.awarded_marks or change.awarded_marks < 0 or change.awarded_marks > crit.max_marks + 1e-9:
                raise HTTPException(
                    status_code=400,
                    detail=f"Marks for '{crit.criterion_name}' must be between 0 and {crit.max_marks:g}.",
                )
            new = round(float(change.awarded_marks), 2)
            if abs(new - crit.awarded_marks) < 1e-9:
                continue
            overrides.append({
                "question_id": q.question_id, "question_order": q.question_order,
                "criterion": crit.criterion_name, "old": crit.awarded_marks, "new": new,
                "by": teacher["user_id"], "at": datetime.now(timezone.utc).isoformat(),
                "reason": (payload.reason or "").strip() or None,
            })
            crit.awarded_marks = new
            crit.awarded_percentage = round(new / crit.max_marks * 100, 1) if crit.max_marks > 0 else 0.0
        if not overrides:
            return res

        for q in res.question_results:
            q.awarded_marks = round(min(q.max_marks, sum(c.awarded_marks for c in q.criterion_breakdown)), 2)
            q.percentage = round(q.awarded_marks / q.max_marks * 100, 1) if q.max_marks > 0 else 0.0
        res.criterion_breakdown = [c for q in res.question_results for c in q.criterion_breakdown]
        res.total_score = round(min(res.max_score, sum(q.awarded_marks for q in res.question_results)), 2)
        res.percentage = round(res.total_score / res.max_score * 100, 1) if res.max_score > 0 else 0.0
        res.provenance.setdefault("teacher_overrides", []).extend(overrides)

        conn.execute("""
            UPDATE grading_records
            SET total_score = ?, percentage = ?, criterion_results = ?, question_results = ?, provenance = ?
            WHERE id = ?
        """, (
            res.total_score, res.percentage,
            json.dumps([c.model_dump() for c in res.criterion_breakdown]),
            json.dumps([q.model_dump() for q in res.question_results]),
            json.dumps(res.provenance),
            record_id,
        ))
        conn.execute(
            "UPDATE evaluation_results SET total_marks = ?, updated_at = ? WHERE grading_record_id = ?",
            (res.total_score, datetime.now(timezone.utc).isoformat(), record_id),
        )
        audit_event(conn, teacher["user_id"], "grading.marks_changed", "grading_record", record_id, _client_ip(request))
    return res


@router.post("/records/{record_id}/publish")
def publish_grading_record(record_id: str, request: Request, current=Depends(require_csrf), teacher=Depends(require_role(UserRole.TEACHER))):
    """Releases a graded submission's result to its student."""
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        row = _owned_record(conn, record_id, teacher["user_id"])
        if not row["student_id"] or not row["submission_id"]:
            raise HTTPException(status_code=400, detail="This record is not linked to a student submission, so it cannot be published.")
        if row["evaluation_status"] == "published":
            raise HTTPException(status_code=409, detail="This result is already published.")
        cur = conn.execute(
            "UPDATE submissions SET submission_status = 'published' WHERE id = ? AND submission_status = 'graded'",
            (row["submission_id"],),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=409, detail="Only a graded submission can be published. Grade it first.")
        conn.execute("""
            UPDATE grading_records
            SET evaluation_status = 'published', published_at = ?
            WHERE id = ?
        """, (now, record_id))
        conn.execute("""
            UPDATE evaluation_results
            SET evaluation_status = 'published', published_at = ?, updated_at = ?
            WHERE grading_record_id = ?
        """, (now, now, record_id))
        audit_event(conn, teacher["user_id"], "grading.published", "grading_record", record_id, _client_ip(request))
    return {"status": "published", "id": record_id, "published_at": now}


@router.post("/records/{record_id}/unpublish")
def unpublish_grading_record(record_id: str, request: Request, current=Depends(require_csrf), teacher=Depends(require_role(UserRole.TEACHER))):
    """Withdraws a published result: the student no longer sees it, and it can be edited or graded again."""
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        row = _owned_record(conn, record_id, teacher["user_id"])
        if row["evaluation_status"] != "published":
            raise HTTPException(status_code=409, detail="This result is not published.")
        conn.execute("UPDATE grading_records SET evaluation_status = 'draft', published_at = NULL WHERE id = ?", (record_id,))
        conn.execute("""
            UPDATE evaluation_results SET evaluation_status = 'draft', published_at = NULL, updated_at = ?
            WHERE grading_record_id = ?
        """, (now, record_id))
        if row["submission_id"]:
            conn.execute(
                "UPDATE submissions SET submission_status = 'graded' WHERE id = ? AND submission_status = 'published'",
                (row["submission_id"],),
            )
        audit_event(conn, teacher["user_id"], "grading.unpublished", "grading_record", record_id, _client_ip(request))
    return {"status": "draft", "id": record_id}


@router.get("/submissions")
def list_submissions(current=Depends(get_current_user), assessment_id: Optional[str] = None):
    """
    Teachers: submissions to their own assessments, with student, status and draft result.
    Students: their own submissions; marks appear only once the result is published.
    Stored file locations are never returned.
    """
    with get_db() as conn:
        if current["role"] == UserRole.TEACHER.value:
            query = """
                SELECT s.id, s.assessment_id, s.student_id, s.submission_status, s.submitted_at,
                       s.graded_at, s.grading_error,
                       s.file_reference AS _file_reference,
                       u.full_name AS student_name, u.email AS student_email,
                       a.title AS assessment_title, g.id AS grading_record_id,
                       g.total_score, g.max_score, g.percentage, g.requires_teacher_review,
                       g.evaluation_status, g.published_at
                FROM submissions s
                JOIN assessments a ON a.id = s.assessment_id
                LEFT JOIN users u ON u.id = s.student_id
                LEFT JOIN grading_records g ON g.submission_id = s.id
                WHERE a.owner_id = ?
            """
        else:
            query = """
                SELECT s.id, s.assessment_id, s.submitted_at,
                       CASE WHEN g.evaluation_status = 'published' THEN 'published'
                            WHEN s.submission_status IN ('queued', 'grading', 'graded', 'grading_failed', 'extraction_failed') THEN 'under_review'
                            ELSE 'submitted' END AS submission_status,
                       a.title AS assessment_title,
                       CASE WHEN g.evaluation_status = 'published' THEN g.id END AS grading_record_id,
                       CASE WHEN g.evaluation_status = 'published' THEN g.total_score END AS total_score,
                       CASE WHEN g.evaluation_status = 'published' THEN g.max_score END AS max_score,
                       CASE WHEN g.evaluation_status = 'published' THEN g.percentage END AS percentage,
                       CASE WHEN g.evaluation_status = 'published' THEN 'published' ELSE 'submitted' END AS evaluation_status,
                       CASE WHEN g.evaluation_status = 'published' THEN g.published_at END AS published_at
                FROM submissions s
                JOIN assessments a ON a.id = s.assessment_id
                LEFT JOIN grading_records g ON g.submission_id = s.id
                WHERE s.student_id = ?
            """
        params = [current["user_id"]]
        if assessment_id:
            query += " AND s.assessment_id = ?"
            params.append(assessment_id)
        query += " ORDER BY s.submitted_at DESC"
        rows = conn.execute(query, tuple(params)).fetchall()
    submissions = []
    for row in rows:
        item = dict(row)
        if "requires_teacher_review" in item and item["requires_teacher_review"] is not None:
            item["requires_teacher_review"] = bool(item["requires_teacher_review"])
        if "_file_reference" in item:
            # The stored path stays on the server; only the file type is shown
            ext = os.path.splitext(item.pop("_file_reference") or "")[1].lower().lstrip(".")
            item["file_type"] = ext.upper() if ext in ("pdf", "docx", "txt") else None
        submissions.append(item)
    return {"submissions": submissions, "total": len(submissions)}


def _deadline_passed(deadline: Optional[str]) -> bool:
    """True once an ISO-8601 deadline is in the past; a deadline without a timezone is UTC."""
    if not deadline:
        return False
    try:
        when = datetime.fromisoformat(deadline.strip().replace("Z", "+00:00"))
    except ValueError:
        logger.warning("Ignoring an assessment deadline that is not ISO-8601: %r", deadline)
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) > when


def _ensure_can_submit(assessment_id: str, student_id: str):
    with get_db() as conn:
        assessment = conn.execute("SELECT id, title, status, deadline FROM assessments WHERE id = ?", (assessment_id,)).fetchone()
        if not assessment or assessment["status"] != "active":
            raise HTTPException(status_code=404, detail="Assignment not found")
        if _deadline_passed(assessment["deadline"]):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The deadline for this assignment has passed.")
        existing = conn.execute(
            "SELECT id FROM submissions WHERE assessment_id = ? AND student_id = ?",
            (assessment_id, student_id),
        ).fetchone()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You have already submitted an answer for this assignment. A submitted answer cannot be replaced.",
        )


def _insert_submission(submission_id: str, assessment_id: str, student_id: str, file_path, now: str):
    import sqlite3
    try:
        with get_db() as conn:
            conn.execute("""
                INSERT INTO submissions (id, assessment_id, student_id, file_reference, submission_status, submitted_at)
                VALUES (?, ?, ?, ?, 'submitted', ?)
            """, (submission_id, assessment_id, student_id, str(file_path), now))
            audit_event(conn, student_id, "submission.created", "submission", submission_id)
    except sqlite3.IntegrityError:
        # Two simultaneous submits: the unique index keeps only one
        file_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You have already submitted an answer for this assignment. A submitted answer cannot be replaced.",
        )


@router.post("/submissions/text")
def submit_text(payload: GradeTextRequest, current=Depends(require_csrf), student=Depends(require_role(UserRole.STUDENT))):
    if not payload.student_text or not payload.student_text.strip():
        raise HTTPException(status_code=400, detail="Answer text cannot be empty")
    _ensure_can_submit(payload.assessment_id, student["user_id"])

    submission_dir = settings.UPLOADS_DIR / "submissions"
    submission_dir.mkdir(parents=True, exist_ok=True)
    submission_id = str(uuid.uuid4())
    file_path = submission_dir / f"{submission_id}.txt"
    file_path.write_text(payload.student_text.strip(), encoding="utf-8")
    now = datetime.now(timezone.utc).isoformat()
    _insert_submission(submission_id, payload.assessment_id, student["user_id"], file_path, now)
    return {"id": submission_id, "assessment_id": payload.assessment_id, "submission_status": "submitted", "submitted_at": now}


@router.post("/submissions/file")
def submit_file(
    assessment_id: str = Form(...),
    file: UploadFile = File(...),
    current=Depends(require_csrf),
    student=Depends(require_role(UserRole.STUDENT)),
):
    clean_filename = os.path.basename(file.filename or "answer.pdf")
    ext = os.path.splitext(clean_filename)[1].lower()
    if ext not in (".pdf", ".docx", ".txt"):
        raise HTTPException(status_code=400, detail="Only PDF, DOCX, or TXT answers are supported")
    _ensure_can_submit(assessment_id, student["user_id"])

    submission_dir = settings.UPLOADS_DIR / "submissions"
    submission_dir.mkdir(parents=True, exist_ok=True)
    submission_id = str(uuid.uuid4())
    file_path = submission_dir / f"{submission_id}{ext}"
    size = save_upload_limited(file, str(file_path), mb_to_bytes(settings.MAX_SUBMISSION_UPLOAD_MB), "The answer")
    if size == 0:
        file_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="The answer file is empty")
    if ext == ".pdf":
        with open(file_path, "rb") as fh:
            header = fh.read(1024)
        if b"%PDF-" not in header:
            file_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail="This file is not a valid PDF.")
    now = datetime.now(timezone.utc).isoformat()
    _insert_submission(submission_id, assessment_id, student["user_id"], file_path, now)
    return {"id": submission_id, "assessment_id": assessment_id, "filename": clean_filename, "submission_status": "submitted", "submitted_at": now}
