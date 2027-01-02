"""Code assessments: problems with points, graded from students' code that teachers upload
or import from Google Classroom / Microsoft Teams; results, adjustments, CSV and grades."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from backend.app.config import settings
from backend.app.routers.coding import _save_upload, errors
from backend.app.services.auth.accounts import User
from backend.app.services.auth.deps import require_staff
from backend.app.services.coding import assessments as A

router = APIRouter(prefix="/coding", tags=["Code"], dependencies=[Depends(require_staff)])

MAX_UPLOAD_FILES = 50


@contextmanager
def handled(summary: str):
    try:
        with errors(summary):
            yield
    except A.NotFound:
        raise HTTPException(status_code=404, detail="Not found.")


class AssessmentProblem(BaseModel):
    problem_id: str
    key: Optional[str] = None
    points: float = 100


class AssessmentRequest(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    score_rule: Optional[str] = None
    problems: Optional[List[AssessmentProblem]] = None


def _body(body: AssessmentRequest) -> Dict[str, Any]:
    data = {k: getattr(body, k) for k in body.model_fields_set}
    if "problems" in data:
        data["problems"] = [p.model_dump() for p in body.problems or []]
    return {k: v for k, v in data.items() if v is not None or k == "problems"}


@router.get("/assessments")
def list_assessments(user: User = Depends(require_staff)):
    return A.list_assessments(user)


@router.post("/assessments", status_code=201)
def create_assessment(body: AssessmentRequest, user: User = Depends(require_staff)):
    with handled("Creating the assessment failed"):
        data = _body(body)
        data.setdefault("problems", [])
        return A.save_assessment(data, user)


@router.get("/assessments/{assessment_id}")
def get_assessment(assessment_id: str, user: User = Depends(require_staff)):
    with handled("Loading the assessment failed"):
        return A.get_assessment(assessment_id, user)


@router.patch("/assessments/{assessment_id}")
def update_assessment(assessment_id: str, body: AssessmentRequest, user: User = Depends(require_staff)):
    with handled("Saving the assessment failed"):
        return A.save_assessment(_body(body), user, assessment_id)


@router.delete("/assessments/{assessment_id}", status_code=204)
def delete_assessment(assessment_id: str, user: User = Depends(require_staff)):
    with handled("Deleting the assessment failed"):
        A.delete_assessment(assessment_id, user)
    return Response(status_code=204)


@router.post("/assessments/{assessment_id}/grade", status_code=202)
def grade_uploads(assessment_id: str, files: List[UploadFile] = File(...), user: User = Depends(require_staff)):
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(status_code=400, detail=f"Upload at most {MAX_UPLOAD_FILES} files at once (or one ZIP).")
    saved = []
    try:
        for f in files:
            saved.append((f.filename or "code", _save_upload(f, settings.MAX_BATCH_ZIP_MB, f"“{f.filename}”")))
        with handled("Grading the code failed"):
            return A.grade_uploads(assessment_id, user, saved)
    finally:
        for _, path in saved:
            path.unlink(missing_ok=True)


class SchoolImportRequest(BaseModel):
    class_id: str
    class_name: Optional[str] = None
    assignment_id: str


@router.post("/assessments/{assessment_id}/import/{provider}", status_code=202)
def import_from_school(assessment_id: str, provider: str, body: SchoolImportRequest, user: User = Depends(require_staff)):
    if provider not in ("classroom", "teams"):
        raise HTTPException(status_code=404, detail="Not found.")
    if not user.manages_all:
        # One school connection per installation, made by an admin (see the connections page)
        raise HTTPException(status_code=403, detail="Only an admin can import from Google Classroom or Microsoft Teams.")
    with handled("Importing the code failed"):
        return A.import_from_school(provider, assessment_id, user, body.class_id, body.class_name, body.assignment_id)


@router.get("/assessments/{assessment_id}/batches")
def list_batches(assessment_id: str, user: User = Depends(require_staff)):
    with handled("Loading the batches failed"):
        return A.list_batches(assessment_id, user)


@router.get("/batches/{batch_id}")
def get_batch(batch_id: str, user: User = Depends(require_staff)):
    with handled("Loading the batch failed"):
        return A.get_batch(batch_id, user)


class AssignRequest(BaseModel):
    student: str
    problem_id: str


@router.post("/batch-items/{item_id}/assign")
def assign_item(item_id: str, body: AssignRequest, user: User = Depends(require_staff)):
    with handled("Assigning the file failed"):
        return A.assign_item(item_id, user, body.student, body.problem_id)


@router.post("/batches/{batch_id}/send-grades")
def send_grades(batch_id: str, user: User = Depends(require_staff)):
    if not user.manages_all:
        raise HTTPException(status_code=403, detail="Only an admin can send grades to Google Classroom or Microsoft Teams.")
    with handled("Sending the grades failed"):
        return A.send_grades(batch_id, user)


@router.get("/assessments/{assessment_id}/results")
def results(assessment_id: str, user: User = Depends(require_staff)):
    with handled("Loading the results failed"):
        return A.results(assessment_id, user)


@router.get("/assessments/{assessment_id}/results.csv")
def results_csv(assessment_id: str, user: User = Depends(require_staff)):
    with handled("Exporting the results failed"):
        a = A.get_assessment(assessment_id, user)
        text = A.results_csv(assessment_id, user)
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in a["title"])[:60].strip("-") or "results"
    return Response("\ufeff" + text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{safe}.csv"'})


class AdjustRequest(BaseModel):
    student_key: str
    problem_id: str
    delta: float
    reason: str


@router.post("/assessments/{assessment_id}/adjustments")
def adjust(assessment_id: str, body: AdjustRequest, user: User = Depends(require_staff)):
    with handled("Saving the adjustment failed"):
        return A.adjust(assessment_id, user, body.student_key, body.problem_id, body.delta, body.reason)


class RejudgeRequest(BaseModel):
    problem_id: Optional[str] = None


@router.post("/assessments/{assessment_id}/rejudge")
def rejudge(assessment_id: str, body: RejudgeRequest, user: User = Depends(require_staff)):
    with handled("Rejudging failed"):
        return {"queued": A.rejudge_assessment(assessment_id, user, body.problem_id)}
