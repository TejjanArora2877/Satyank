"""
Students' own pages: their classes, assignments, coding and written work, and grades.

    GET  /student/classes
    GET  /student/assignments
    GET  /student/grades
    GET  /student/assignments/{id}
    GET  /student/assignments/{id}/problems/{pid}               statement, samples, languages, drafts
    GET  /student/assignments/{id}/problems/{pid}/starter?language=
    PUT  /student/assignments/{id}/problems/{pid}/draft         autosave
    POST /student/assignments/{id}/problems/{pid}/run           samples or your own input
    POST /student/assignments/{id}/problems/{pid}/submit        every test; counts for the grade
    GET  /student/assignments/{id}/problems/{pid}/submissions   your runs and submissions
    GET  /student/submissions/{sid}/source                      your code from one of them
    GET  /student/judgments/{jid}                               a result, as your teacher's feedback setting allows
    POST /student/assignments/{id}/written                      hand in a file or pasted text
    GET  /student/assignments/{id}/written/{wid}                its marks and feedback, once released
    POST /student/assignments/{id}/attempt                      start a timed test (your clock starts)
    POST /student/assignments/{id}/attempt/finish               hand it in early
    POST /student/assignments/{id}/attempt/events               the page's activity log, in batches
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field

from backend.app.errors import UserFacingError, public_error_message
from backend.app.services import student_portal as S
from backend.app.services.auth.accounts import User
from backend.app.services.auth.deps import require_student
from backend.app.services.coding import store as code_store, submissions

router = APIRouter(prefix="/student", tags=["Students"], dependencies=[Depends(require_student)])


@contextmanager
def handled(summary: str):
    try:
        yield
    except (S.NotFound, code_store.NotFound):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    except submissions.RateLimited as e:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(e), headers={"Retry-After": str(e.retry_after)})
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, public_error_message(e, summary))


@router.get("/classes")
def my_classes(user: User = Depends(require_student)):
    with handled("Loading your classes failed"):
        return S.my_classes(user)


@router.get("/assignments")
def my_assignments(user: User = Depends(require_student)):
    with handled("Loading your assignments failed"):
        return S.my_assignments(user)


@router.get("/grades")
def my_grades(user: User = Depends(require_student)):
    with handled("Loading your grades failed"):
        return S.my_grades(user)


@router.get("/assignments/{assignment_id}")
def assignment(assignment_id: str, user: User = Depends(require_student)):
    with handled("Loading the assignment failed"):
        return S.assignment(assignment_id, user)


@router.get("/assignments/{assignment_id}/problems/{problem_id}")
def problem(assignment_id: str, problem_id: str, user: User = Depends(require_student)):
    with handled("Loading the problem failed"):
        return S.problem(assignment_id, problem_id, user)


@router.get("/assignments/{assignment_id}/problems/{problem_id}/starter")
def starter(assignment_id: str, problem_id: str, language: str = Query(...), user: User = Depends(require_student)):
    with handled("Loading the starter code failed"):
        return {"source": S.starter(assignment_id, problem_id, user, language)}


class CodeBody(BaseModel):
    language: str
    source: str = Field(max_length=1_000_000)
    stdin: Optional[str] = Field(default=None, max_length=1_100_000)


@router.put("/assignments/{assignment_id}/problems/{problem_id}/draft")
def save_draft(assignment_id: str, problem_id: str, body: CodeBody, user: User = Depends(require_student)):
    with handled("Saving your code failed"):
        return S.save_draft(assignment_id, problem_id, user, body.language, body.source)


@router.post("/assignments/{assignment_id}/problems/{problem_id}/run", status_code=202)
def run(assignment_id: str, problem_id: str, body: CodeBody, user: User = Depends(require_student)):
    with handled("Running your code failed"):
        return S.run(assignment_id, problem_id, user, body.language, body.source, body.stdin)


@router.post("/assignments/{assignment_id}/problems/{problem_id}/submit", status_code=202)
def submit(assignment_id: str, problem_id: str, body: CodeBody, user: User = Depends(require_student)):
    with handled("Submitting your code failed"):
        return S.submit(assignment_id, problem_id, user, body.language, body.source)


@router.get("/assignments/{assignment_id}/problems/{problem_id}/submissions")
def history(assignment_id: str, problem_id: str, user: User = Depends(require_student)):
    with handled("Loading your submissions failed"):
        return S.history(assignment_id, problem_id, user)


@router.get("/submissions/{submission_id}/source")
def source(submission_id: str, user: User = Depends(require_student)):
    with handled("Loading your code failed"):
        return S.source_of(submission_id, user)


@router.get("/judgments/{judgment_id}")
def judgment(judgment_id: str, user: User = Depends(require_student)):
    with handled("Loading the result failed"):
        return S.judgment(judgment_id, user)


@router.post("/assignments/{assignment_id}/written", status_code=202)
def hand_in(assignment_id: str, file: Optional[UploadFile] = File(None), text: Optional[str] = Form(None),
            user: User = Depends(require_student)):
    with handled("Handing in your work failed"):
        return S.submit_written(assignment_id, user, upload=file, text=text)


@router.get("/assignments/{assignment_id}/written/{submission_id}")
def written_result(assignment_id: str, submission_id: str, user: User = Depends(require_student)):
    with handled("Loading your result failed"):
        return S.written_result(assignment_id, submission_id, user)


@router.post("/assignments/{assignment_id}/attempt")
def start_attempt(assignment_id: str, user: User = Depends(require_student)):
    with handled("Starting the test failed"):
        return S.start_attempt(assignment_id, user)


@router.post("/assignments/{assignment_id}/attempt/finish")
def finish_attempt(assignment_id: str, user: User = Depends(require_student)):
    with handled("Handing in the test failed"):
        return S.finish_attempt(assignment_id, user)


class EventsBody(BaseModel):
    events: List[Dict[str, Any]] = Field(default_factory=list, max_length=200)
    now: Optional[float] = None


@router.post("/assignments/{assignment_id}/attempt/events")
def activity(assignment_id: str, body: EventsBody, user: User = Depends(require_student)):
    with handled("Saving the activity log failed"):
        return S.activity(assignment_id, user, body.events, body.now)
