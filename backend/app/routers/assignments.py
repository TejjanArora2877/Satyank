"""
Assignments (teachers and admins): work set for a class, and its gradebook.

    GET    /assignments?class_id=            the assignments of classes you teach
    POST   /assignments                      a new assignment (a draft) for a class
    GET    /assignments/{id}                 one assignment
    PATCH  /assignments/{id}                 its settings
    DELETE /assignments/{id}                 it and the work handed in for it
    POST   /assignments/{id}/status          publish, archive or back to draft
    POST   /assignments/{id}/release         release (or hold back) grades set to release by hand
    GET    /assignments/{id}/gradebook       students x problems, with late penalties and adjustments
    GET    /assignments/{id}/gradebook.csv   the same as a spreadsheet
    POST   /assignments/{id}/adjustments     add or take away points, with a reason
    GET    /assignments/{id}/students/{uid}  everything one student handed in
    GET    /assignments/{id}/attempts        timed tests: each student's clock, progress and activity counts
    GET    /assignments/{id}/attempts/{uid}/events      one student's activity timeline
    POST   /assignments/{id}/attempts/{uid}/extra-time  more minutes (reopens an attempt whose time ran out)
    POST   /assignments/{id}/attempts/{uid}/end         end a student's attempt now
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from backend.app.errors import UserFacingError, public_error_message
from backend.app.services import assignments as A, attempts as T
from backend.app.services.auth.accounts import User
from backend.app.services.auth.deps import require_staff
from backend.app.services.coding import store as code_store

router = APIRouter(prefix="/assignments", tags=["Assignments"], dependencies=[Depends(require_staff)])


@contextmanager
def handled(summary: str):
    try:
        yield
    except (A.NotFound, T.NotFound, code_store.NotFound):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, public_error_message(e, summary))


class AssignmentFields(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    instructions: Optional[str] = Field(None, max_length=20_000)
    mode: Optional[str] = None
    code_assessment_id: Optional[str] = None
    written_assessment_id: Optional[str] = None
    opens_at: Optional[str] = None
    due_at: Optional[str] = None
    closes_at: Optional[str] = None
    late_penalty_pct: Optional[float] = None
    late_penalty_cap_pct: Optional[float] = None
    max_submissions: Optional[int] = None
    score_rule: Optional[str] = None
    feedback_policy: Optional[str] = None
    release_policy: Optional[str] = None
    languages: Optional[List[str]] = None
    duration_minutes: Optional[int] = None
    block_paste: Optional[bool] = None
    require_fullscreen: Optional[bool] = None
    log_activity: Optional[bool] = None


class NewAssignment(AssignmentFields):
    class_id: str
    kind: str


@router.get("")
def list_assignments(class_id: Optional[str] = Query(None), user: User = Depends(require_staff)):
    with handled("Loading the assignments failed"):
        return A.list_assignments(user, class_id)


@router.post("", status_code=201)
def create_assignment(body: NewAssignment, user: User = Depends(require_staff)):
    with handled("Creating the assignment failed"):
        data = body.model_dump(exclude_unset=True)
        class_id = data.pop("class_id")
        return A.create_assignment(user, class_id, data)


@router.get("/{assignment_id}")
def get_assignment(assignment_id: str, user: User = Depends(require_staff)):
    with handled("Loading the assignment failed"):
        return A.get_assignment(assignment_id, user)


@router.patch("/{assignment_id}")
def update_assignment(assignment_id: str, body: AssignmentFields, user: User = Depends(require_staff)):
    with handled("Saving the assignment failed"):
        return A.update_assignment(assignment_id, user, body.model_dump(exclude_unset=True))


@router.delete("/{assignment_id}", status_code=204)
def delete_assignment(assignment_id: str, user: User = Depends(require_staff)):
    with handled("Deleting the assignment failed"):
        A.delete_assignment(assignment_id, user)
    return Response(status_code=204)


class StatusRequest(BaseModel):
    status: str


@router.post("/{assignment_id}/status")
def set_status(assignment_id: str, body: StatusRequest, user: User = Depends(require_staff)):
    with handled("Changing the assignment failed"):
        return A.set_status(assignment_id, user, body.status)


class ReleaseRequest(BaseModel):
    released: bool = True


@router.post("/{assignment_id}/release")
def release(assignment_id: str, body: ReleaseRequest, user: User = Depends(require_staff)):
    with handled("Releasing the grades failed"):
        return A.set_released(assignment_id, user, body.released)


@router.get("/{assignment_id}/gradebook")
def gradebook(assignment_id: str, user: User = Depends(require_staff)):
    with handled("Loading the gradebook failed"):
        return A.gradebook(assignment_id, user)


@router.get("/{assignment_id}/gradebook.csv")
def gradebook_csv(assignment_id: str, user: User = Depends(require_staff)):
    with handled("Exporting the grades failed"):
        name, text = A.gradebook_csv(assignment_id, user)
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


class AdjustRequest(BaseModel):
    user_id: str
    problem_id: str = ""
    delta: float
    reason: str = Field(max_length=500)


@router.post("/{assignment_id}/adjustments")
def adjust(assignment_id: str, body: AdjustRequest, user: User = Depends(require_staff)):
    with handled("Saving the adjustment failed"):
        return A.adjust(assignment_id, user, body.user_id, body.problem_id, body.delta, body.reason)


@router.get("/{assignment_id}/students/{student_id}")
def student_work(assignment_id: str, student_id: str, user: User = Depends(require_staff)):
    with handled("Loading the student's work failed"):
        return A.student_work(assignment_id, user, student_id)


@router.get("/{assignment_id}/attempts")
def monitor(assignment_id: str, user: User = Depends(require_staff)):
    with handled("Loading the test's progress failed"):
        return T.monitor(assignment_id, user)


@router.get("/{assignment_id}/attempts/{student_id}/events")
def attempt_events(assignment_id: str, student_id: str, user: User = Depends(require_staff)):
    with handled("Loading the activity failed"):
        return T.events(assignment_id, user, student_id)


class ExtraTime(BaseModel):
    minutes: int


@router.post("/{assignment_id}/attempts/{student_id}/extra-time")
def extra_time(assignment_id: str, student_id: str, body: ExtraTime, user: User = Depends(require_staff)):
    with handled("Giving extra time failed"):
        return T.give_extra_time(assignment_id, user, student_id, body.minutes)


@router.post("/{assignment_id}/attempts/{student_id}/end")
def end_attempt(assignment_id: str, student_id: str, user: User = Depends(require_staff)):
    with handled("Ending the attempt failed"):
        return T.end_attempt(assignment_id, user, student_id)
