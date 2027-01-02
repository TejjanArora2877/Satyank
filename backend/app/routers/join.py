"""
Asking to join a class without an account yet (services/join_requests.py).

    POST /join/classes    the classes that take requests, for someone who knows the join code
    POST /join            ask: a class, a name, and the username and password to have

Open to anyone who can reach Satyank, so both need the code. In a classroom (Individual) the
student's app sends it as a header; in a School the student types it.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from backend.app.errors import UserFacingError, public_error_message
from backend.app.services import join_requests as J
from backend.app.services.auth.deps import check_csrf, client_ip
from backend.classroom_code import HEADER

router = APIRouter(prefix="/join", tags=["Joining a class"])


class Code(BaseModel):
    code: Optional[str] = Field(None, max_length=32)


class NewcomerRequest(Code):
    class_id: str = Field(..., max_length=64)
    name: str = Field(..., max_length=200)
    roll_no: str = Field("", max_length=60)
    username: str = Field(..., max_length=64)
    password: str = Field(..., max_length=256)


@contextmanager
def _with_code(body: Code, request: Request, summary: str):
    check_csrf(request)
    try:
        J.check_code(body.code or request.headers.get(HEADER), client_ip(request))
        yield
    except J.WrongCode as e:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(e))
    except J.NotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That class doesn't take requests any more.")
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, public_error_message(e, summary))


@router.post("/classes")
def classes_to_join(body: Code, request: Request):
    with _with_code(body, request, "Loading the classes failed"):
        return {"classes": J.open_classes()}


@router.post("", status_code=status.HTTP_201_CREATED)
def ask_to_join(body: NewcomerRequest, request: Request):
    with _with_code(body, request, "Sending the request failed"):
        return J.ask_as_newcomer(body.class_id, body.name, body.roll_no, body.username, body.password, client_ip(request))
