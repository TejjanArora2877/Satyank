"""
Classes and rosters (teachers and admins).

    GET    /classes                        the classes you teach (admins: all)
    POST   /classes                        a new class (you are its owner and teacher)
    GET    /classes/{id}                   the class with its teachers and students
    PATCH  /classes/{id}                   name, section, description, archived
    DELETE /classes/{id}                   owner or admin; accounts stay
    POST   /classes/{id}/students          add one student (new account + one-time code, or an existing one)
    POST   /classes/{id}/roster            a roster CSV: preview (dry_run) or import
    POST   /classes/{id}/roster/school     students of a Classroom / Teams class (admins): preview or import
    POST   /classes/{id}/teachers          add a teacher by username (owner or admin)
    PATCH  /classes/{id}/members/{uid}     a student's roll number
    DELETE /classes/{id}/members/{uid}     take someone out of the class
    GET    /classes/requests               how many students ask to join, and the school's join code
    GET    /classes/{id}/requests          who asks to join this class
    POST   /classes/{id}/requests/{rid}/approve|decline
    POST   /classes/{id}/codes             new one-time codes for students (for a sign-in sheet)
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field

from backend.app.errors import UserFacingError, public_error_message
from backend.app.services import classes, join_requests, rosters
from backend.app.services.auth.accounts import User
from backend.app.services.auth.deps import require_manager, require_staff

router = APIRouter(prefix="/classes", tags=["Classes"], dependencies=[Depends(require_staff)])


@contextmanager
def handled(summary: str):
    try:
        yield
    except classes.NotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, public_error_message(e, summary))


class ClassFields(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    section: Optional[str] = Field(None, max_length=100)
    description: Optional[str] = Field(None, max_length=4000)
    archived: Optional[bool] = None
    accepts_requests: Optional[bool] = None


class NewStudent(BaseModel):
    name: str = Field(..., max_length=200)
    roll_no: str = Field("", max_length=60)
    email: Optional[str] = Field(None, max_length=254)
    username: Optional[str] = Field(None, max_length=64)


class SchoolRoster(BaseModel):
    provider: str
    class_id: str = Field(..., max_length=200)
    class_name: str = Field("", max_length=200)
    dry_run: bool = True


class TeacherRequest(BaseModel):
    username: str = Field(..., max_length=64)


class MemberChange(BaseModel):
    roll_no: str = Field("", max_length=60)


class CodesRequest(BaseModel):
    user_ids: List[str] = Field(..., max_length=2000)


@router.get("")
def list_classes(archived: bool = False, user: User = Depends(require_staff)):
    return classes.list_classes(user, include_archived=archived)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_class(body: ClassFields, user: User = Depends(require_staff)):
    with handled("Creating the class failed"):
        return classes.create_class(user, body.name or "", body.section or "", body.description or "")


@router.get("/requests")
def requests_waiting(user: User = Depends(require_staff)):
    """For the sidebar, and the school's join code for teachers to hand out."""
    return {"waiting": join_requests.waiting_count(user), "school_code": join_requests.school_code()}


@router.get("/{class_id}/requests")
def class_requests(class_id: str, user: User = Depends(require_staff)):
    with handled("Loading the requests failed"):
        return {"requests": join_requests.list_waiting(class_id, user)}


@router.post("/{class_id}/requests/{request_id}/{decision}")
def decide_request(class_id: str, request_id: str, decision: Literal["approve", "decline"],
                   user: User = Depends(require_staff)):
    with handled("Saving the decision failed"):
        join_requests.decide(class_id, request_id, user, approve=decision == "approve")
        return classes.get_class(class_id, user)


@router.get("/{class_id}")
def get_class(class_id: str, user: User = Depends(require_staff)):
    with handled("Loading the class failed"):
        return classes.get_class(class_id, user)


@router.patch("/{class_id}")
def update_class(class_id: str, body: ClassFields, user: User = Depends(require_staff)):
    with handled("Saving the class failed"):
        return classes.update_class(class_id, user, name=body.name, section=body.section,
                                    description=body.description, archived=body.archived,
                                    accepts_requests=body.accepts_requests)


@router.delete("/{class_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_class(class_id: str, user: User = Depends(require_staff)):
    with handled("Deleting the class failed"):
        classes.delete_class(class_id, user)


@router.post("/{class_id}/students", status_code=status.HTTP_201_CREATED)
def add_student(class_id: str, body: NewStudent, user: User = Depends(require_staff)):
    with handled("Adding the student failed"):
        row = rosters.add_one(class_id, user, body.name, body.roll_no, body.email, body.username)
        return {"row": row, "class": classes.get_class(class_id, user)}


@router.post("/{class_id}/roster")
async def import_roster(class_id: str, file: UploadFile = File(...), dry_run: bool = Form(True),
                        user: User = Depends(require_staff)):
    data = await file.read(rosters.MAX_CSV_BYTES + 1)
    with handled("Importing the roster failed"):
        rows = rosters.parse_csv(data)
        return rosters.preview(class_id, user, rows) if dry_run else rosters.apply(class_id, user, rows)


@router.post("/{class_id}/roster/school")
def import_school_roster(class_id: str, body: SchoolRoster, user: User = Depends(require_manager)):
    if body.provider not in ("classroom", "teams"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    with handled("Importing the class list failed"):
        classes.get_class(class_id, user)
        rows = rosters.school_rows(body.provider, body.class_id)
        if body.dry_run:
            return rosters.preview(class_id, user, rows)
        result = rosters.apply(class_id, user, rows)
        classes.link_school_class(class_id, user, body.provider, body.class_id, body.class_name)
        return result


@router.post("/{class_id}/teachers")
def add_teacher(class_id: str, body: TeacherRequest, user: User = Depends(require_staff)):
    with handled("Adding the teacher failed"):
        return classes.add_teacher(class_id, user, body.username)


@router.patch("/{class_id}/members/{member_id}")
def update_member(class_id: str, member_id: str, body: MemberChange, user: User = Depends(require_staff)):
    with handled("Saving the roll number failed"):
        return classes.update_member(class_id, user, member_id, body.roll_no)


@router.delete("/{class_id}/members/{member_id}")
def remove_member(class_id: str, member_id: str, user: User = Depends(require_staff)):
    with handled("Removing the member failed"):
        return classes.remove_member(class_id, user, member_id)


@router.post("/{class_id}/codes")
def issue_codes(class_id: str, body: CodesRequest, user: User = Depends(require_staff)):
    with handled("Making the codes failed"):
        return {"codes": classes.issue_codes(class_id, user, body.user_ids)}
