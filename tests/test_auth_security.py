from fastapi.testclient import TestClient
import pytest

from backend.app.main import app
from backend.app.auth import get_current_user, require_csrf


client = TestClient(app)


@pytest.fixture(autouse=True)
def real_auth_dependencies():
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(require_csrf, None)
    yield


def _register(email="student-auth@test.local", role="student"):
    return client.post("/api/auth/register", json={
        "full_name": "Auth Test User",
        "email": email,
        "password": "SecurePass!123",
        "confirm_password": "SecurePass!123",
        "role": role,
    })


def test_registration_duplicate_email_and_role():
    first = _register()
    assert first.status_code == 201
    duplicate = _register()
    assert duplicate.status_code == 409


def test_login_and_me_with_http_only_cookie():
    _register("login-auth@test.local")
    login = client.post("/api/auth/login", json={"email": "login-auth@test.local", "password": "SecurePass!123"})
    assert login.status_code == 200
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["role"] == "student"


def test_unauthenticated_protected_endpoint_is_denied():
    response = client.get("/api/assessments")
    assert response.status_code == 401


def test_student_cannot_create_assessment():
    _register("teacher-denial@test.local", role="student")
    login = client.post("/api/auth/login", json={"email": "teacher-denial@test.local", "password": "SecurePass!123"})
    assert login.status_code == 200
    response = client.post("/api/assessments", json={
        "title": "Forbidden",
        "question": "Question",
        "model_answer": "Answer",
        "total_marks": 1,
        "doc_scope": "ALL",
        "criteria": [{"name": "Criterion", "description": "Description", "max_marks": 1}],
    })
    assert response.status_code == 403


def test_student_can_submit_only_one_answer_per_assignment():
    _register("submission-teacher@test.local", role="teacher")
    teacher_login = client.post("/api/auth/login", json={
        "email": "submission-teacher@test.local",
        "password": "SecurePass!123",
    })
    assert teacher_login.status_code == 200
    assessment = client.post("/api/assessments", json={
        "title": "One Answer Assignment",
        "question": "Explain the topic.",
        "model_answer": "A complete explanation.",
        "total_marks": 10,
        "doc_scope": "ALL",
        "status": "active",
        "criteria": [{"name": "Explanation", "description": "Explains the topic clearly.", "max_marks": 10}],
    }, headers={"Origin": "http://localhost:5173"})
    assert assessment.status_code == 201
    assessment_id = assessment.json()["id"]

    _register("one-answer-student@test.local", role="student")
    student_login = client.post("/api/auth/login", json={
        "email": "one-answer-student@test.local",
        "password": "SecurePass!123",
    })
    assert student_login.status_code == 200

    first = client.post("/api/grading/submissions/text", json={
        "assessment_id": assessment_id,
        "student_text": "This is my first answer.",
    }, headers={"Origin": "http://localhost:5173"})
    assert first.status_code == 200

    second = client.post("/api/grading/submissions/text", json={
        "assessment_id": assessment_id,
        "student_text": "This is a replacement answer.",
    }, headers={"Origin": "http://localhost:5173"})
    assert second.status_code == 409
    assert "cannot be replaced" in second.json()["detail"]
