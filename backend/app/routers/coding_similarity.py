"""Similarity checks for one problem of a coding assignment or of a code assessment: run a
check, read the latest report, compare a pair side by side and record a review. Flags are
for teachers to look into; they never change marks."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.app.routers.coding import errors
from backend.app.services.auth.accounts import User
from backend.app.services.auth.deps import require_staff
from backend.app.services.coding import similarity as S

router = APIRouter(prefix="/coding/similarity", tags=["Code"], dependencies=[Depends(require_staff)])


@contextmanager
def handled(summary: str):
    with errors(summary):
        try:
            yield
        except S.NotFound:
            raise HTTPException(status_code=404, detail="Not found.")


class CheckRequest(BaseModel):
    problem_id: str = Field(min_length=1, max_length=64)
    assignment_id: Optional[str] = Field(default=None, max_length=64)
    assessment_id: Optional[str] = Field(default=None, max_length=64)


class ReviewRequest(BaseModel):
    review: str = Field(pattern="^(open|cleared|concern)$")
    note: str = Field(default="", max_length=S.MAX_NOTE)


@router.get("")
def latest(problem_id: str, assignment_id: Optional[str] = None, assessment_id: Optional[str] = None,
           user: User = Depends(require_staff)):
    with handled("Couldn't load the similarity report"):
        return {"report": S.latest_report(user, problem_id, assignment_id, assessment_id),
                "settings": S.settings_used()}


@router.post("")
def check(body: CheckRequest, user: User = Depends(require_staff)):
    with handled("Couldn't check similarity"):
        return S.run(user, body.problem_id, body.assignment_id, body.assessment_id)


@router.get("/{report_id}/pairs/{pair_id}")
def pair(report_id: str, pair_id: str, user: User = Depends(require_staff)):
    with handled("Couldn't load the pair"):
        return S.pair_detail(report_id, pair_id, user)


@router.post("/{report_id}/pairs/{pair_id}/review")
def review(report_id: str, pair_id: str, body: ReviewRequest, user: User = Depends(require_staff)):
    with handled("Couldn't save the review"):
        return S.review(report_id, pair_id, user, body.review, body.note)
