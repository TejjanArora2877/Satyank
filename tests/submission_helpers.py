"""Helpers for tests of student submissions, grading, batches and publication."""
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from backend.app.auth import get_current_user, require_csrf
from backend.app.database import get_db
from backend.app.main import app
from backend.app.models import CriterionGradingResult, GradingResponse, QuestionGradingResult
from backend.app.services.batch_manager import BatchManager

TEACHER = {"user_id": "test-teacher", "full_name": "Test Teacher", "email": "teacher@test.local", "role": "teacher"}


def make_user(user_id: str, role: str, full_name: str):
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO users (id, full_name, email, password_hash, role, is_active, created_at, updated_at)
            VALUES (?, ?, ?, 'x', ?, 1, ?, ?)
        """, (user_id, full_name, f"{user_id}@test.local", role, now, now))
    return {"user_id": user_id, "full_name": full_name, "email": f"{user_id}@test.local", "role": role}


@contextmanager
def acting_as(user: dict):
    """Requests in the block are made as `user` (the conftest default is the test teacher)."""
    previous = (app.dependency_overrides.get(get_current_user), app.dependency_overrides.get(require_csrf))
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_csrf] = lambda: user
    try:
        yield
    finally:
        app.dependency_overrides[get_current_user], app.dependency_overrides[require_csrf] = previous


def single_question_assessment(client, title="Hashing", marks=10.0):
    res = client.post("/assessments", json={
        "title": title,
        "question": "Explain hash functions and collisions.",
        "model_answer": "A hash function maps data of any size to a fixed-size value. Collisions occur when two inputs map to the same value.",
        "total_marks": marks,
        "doc_scope": "ALL",
        "criteria": [
            {"name": "Mapping", "description": "Maps data of any size to a fixed-size value.", "max_marks": marks / 2},
            {"name": "Collisions", "description": "Two different inputs produce the same hash value.", "max_marks": marks / 2},
        ],
    })
    assert res.status_code == 201, res.text
    return res.json()


def submit_text(client, student: dict, assessment_id: str, text: str) -> str:
    with acting_as(student):
        res = client.post("/grading/submissions/text", json={"assessment_id": assessment_id, "student_text": text})
    assert res.status_code == 200, res.text
    return res.json()["id"]


def submit_file(client, student: dict, assessment_id: str, filename: str, data: bytes, mime="application/pdf") -> str:
    with acting_as(student):
        res = client.post("/grading/submissions/file", data={"assessment_id": assessment_id},
                          files={"file": (filename, data, mime)})
    assert res.status_code == 200, res.text
    return res.json()["id"]


def submission_row(submission_id: str):
    with get_db() as conn:
        return conn.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()


def records_for(submission_id: str):
    with get_db() as conn:
        return conn.execute("SELECT * FROM grading_records WHERE submission_id = ?", (submission_id,)).fetchall()


def fake_grader(fraction: float = 0.5, missing=(), overshoot: bool = False):
    """
    Stands in for GradingEngine.grade_submission: each criterion gets `fraction` of its marks
    (0 for questions in `missing`, whose answer slice is empty). `overshoot` returns an
    invalid result (a criterion above its maximum). Shapes match the real engine:
    question_results only for multi-question assessments.
    """
    def grade(assessment, student_text, submission_type="text", submission_filename=None, feedback_mode=None, **_):
        qrs, crits = [], []
        for q in assessment.questions or []:
            cbs = []
            for c in q.criteria:
                awarded = 0.0 if q.question_order in missing else round(c.max_marks * fraction, 2)
                if overshoot:
                    awarded = c.max_marks + 5
                cbs.append(CriterionGradingResult(
                    criterion_name=c.name, max_marks=c.max_marks, awarded_marks=awarded,
                    awarded_percentage=round(awarded / c.max_marks * 100, 1), reason="test", feedback="test feedback",
                ))
            awarded_q = round(sum(c.awarded_marks for c in cbs), 2)
            qrs.append(QuestionGradingResult(
                question_id=q.id, question_order=q.question_order, question_text=q.question_text,
                student_answer_slice="" if q.question_order in missing else student_text[:80],
                awarded_marks=awarded_q, max_marks=q.max_marks,
                percentage=round(awarded_q / q.max_marks * 100, 1), criterion_breakdown=cbs,
            ))
            crits.extend(cbs)
        total = round(sum(q.awarded_marks for q in qrs), 2)
        return GradingResponse(
            assessment_id=assessment.id, assessment_title=assessment.title,
            total_score=total, max_score=assessment.total_marks,
            percentage=round(total / assessment.total_marks * 100, 1),
            criterion_breakdown=crits, overall_feedback="Overall test feedback.",
            requires_teacher_review=False, review_reasons=[], citations=[],
            provenance={"feedback_mode": feedback_mode or "none"},
            question_results=qrs if len(qrs) > 1 else None,
        )
    return staticmethod(grade)


def wait_for_batch(batch_id: str, timeout: float = 300.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = BatchManager.get_batch(batch_id)
        if job and job.status != "processing":
            return job
        time.sleep(0.25)
    raise AssertionError(f"batch {batch_id} did not finish within {timeout}s")


def new_id() -> str:
    return str(uuid.uuid4())
