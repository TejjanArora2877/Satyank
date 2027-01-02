"""
People: admins manage accounts (teachers and students added here get a one-time code to set
their password), and read the sign-in audit log.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from backend.app.errors import UserFacingError
from backend.app.services import classroom, join_requests
from backend.app.services.auth import accounts, oidc, sessions
from backend.app.services.auth.accounts import SET_PASSWORD_CODE_DAYS, User
from backend.app.services.auth.deps import require_admin, require_manager

router = APIRouter(prefix="/admin", tags=["People"], dependencies=[Depends(require_admin)])

# Hosting a classroom is for the teacher whose computer it is (Individual mode has no admins)
classroom_router = APIRouter(prefix="/admin/classroom", tags=["Host a classroom"],
                             dependencies=[Depends(require_manager)])

Role = Literal["admin", "teacher", "student"]


class NewUser(BaseModel):
    username: str = Field(..., max_length=64)
    display_name: str = Field("", max_length=120)
    role: Role
    email: Optional[str] = Field(None, max_length=254)


class UserChange(BaseModel):
    display_name: Optional[str] = Field(None, max_length=120)
    email: Optional[str] = Field(None, max_length=254)
    role: Optional[Role] = None
    disabled: Optional[bool] = None


def _code_reply(user: User, code: str) -> dict:
    expires = datetime.now(timezone.utc) + timedelta(days=SET_PASSWORD_CODE_DAYS)
    return {"user": user.public(), "code": code, "code_expires_at": expires.isoformat()}


def _target(user_id: str) -> User:
    user = accounts.get_user(user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such account.")
    return user


@router.get("/users")
def list_users(role: Optional[Role] = None, q: str = Query("", max_length=100),
               limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)):
    users, total = accounts.list_users(role=role, query=q, limit=limit, offset=offset)
    return {"users": [u.public() for u in users], "total": total}


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(body: NewUser, actor: User = Depends(require_admin)):
    try:
        user = accounts.create_user(body.username, body.display_name, body.role, email=body.email, actor=actor)
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    return _code_reply(user, accounts.issue_password_code(user, actor=actor))


@router.patch("/users/{user_id}")
def update_user(user_id: str, body: UserChange, actor: User = Depends(require_admin)):
    _target(user_id)
    fields = body.model_fields_set
    try:
        user = accounts.update_user(
            user_id, actor=actor,
            display_name=body.display_name if "display_name" in fields else None,
            email=body.email if "email" in fields else ...,
            role=body.role if "role" in fields else None,
            disabled=body.disabled if "disabled" in fields else None,
        )
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    return {"user": user.public()}


@router.post("/users/{user_id}/code")
def issue_code(user_id: str, actor: User = Depends(require_admin)):
    user = _target(user_id)
    if user.disabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Turn the account back on first.")
    return _code_reply(user, accounts.issue_password_code(user, actor=actor))


@router.post("/users/{user_id}/sign-out")
def sign_out_everywhere(user_id: str, actor: User = Depends(require_admin)):
    user = _target(user_id)
    ended = sessions.end_user_sessions(user.id)
    accounts.audit("signed_out_by_admin", user, actor=actor, detail=f"sessions={ended}")
    return {"ended": ended}


@router.get("/audit")
def audit_log(limit: int = Query(100, ge=1, le=1000)):
    return {"events": accounts.recent_audit(limit)}


@router.get("/join-code")
def join_code():
    return {"code": join_requests.school_code()}


@router.post("/join-code")
def new_join_code(actor: User = Depends(require_admin)):
    """Turns on asking to join for people without an account, or replaces the code."""
    try:
        return {"code": join_requests.new_school_code(actor)}
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))


@router.delete("/join-code")
def remove_join_code(actor: User = Depends(require_admin)):
    join_requests.remove_school_code(actor)
    return {"code": None}


@router.get("/sign-in")
def sign_in_setup():
    """Which organization sign-ins are set up, and the redirect URIs to register (no secrets)."""
    return oidc.describe()


# ─── Host a classroom (Individual mode) ──────────────────────────────────────

class HostRequest(BaseModel):
    port: Optional[int] = Field(None, ge=1024, le=65535)


@classroom_router.get("")
def classroom_status():
    return classroom.host.status()


@classroom_router.post("/start")
def classroom_start(body: HostRequest):
    try:
        return classroom.host.start(body.port)
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))


@classroom_router.post("/stop")
def classroom_stop():
    return classroom.host.stop()
