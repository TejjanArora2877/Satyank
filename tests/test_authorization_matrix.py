"""
Server-side authentication and authorization, with real tokens (the conftest identity
override is removed): token validation, role checks on every sensitive endpoint, and
object-level checks between two teachers and two students.
"""
import base64
import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from backend.app import auth as auth_module
from backend.app.auth import get_current_user, require_csrf
from backend.app.config import DEFAULT_JWT_SECRET, settings
from backend.app.main import app
from backend.app.services.grading import GradingEngine
from submission_helpers import fake_grader

PASSWORD = "Str0ng!Passw0rd"


@pytest.fixture(autouse=True)
def real_auth():
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(require_csrf, None)
    yield


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _sign(header: dict, payload: dict, secret: str) -> str:
    encoded = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(payload).encode())}"
    sig = hmac.new(secret.encode(), encoded.encode(), hashlib.sha256).digest()
    return f"{encoded}.{_b64(sig)}"


class User:
    def __init__(self, name: str, role: str):
        self.client = TestClient(app)
        email = f"{name}@authz.test"
        res = self.client.post("/api/auth/register", json={
            "full_name": name, "email": email, "password": PASSWORD, "confirm_password": PASSWORD, "role": role})
        assert res.status_code == 201, res.text
        self.id = res.json()["id"]
        login = self.client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
        assert login.status_code == 200, login.text
        self.token = self.client.cookies.get("access_token")
        self.client.cookies.clear()  # bearer only: no ambient cookies
        self.client.headers["Authorization"] = f"Bearer {self.token}"

    def get(self, url, **kw):
        return self.client.get(url, **kw)

    def post(self, url, **kw):
        return self.client.post(url, **kw)


@pytest.fixture
def world(monkeypatch):
    """Teacher A owns an assessment; students A and B each submitted; A's answer is graded."""
    monkeypatch.setattr(GradingEngine, "grade_submission", fake_grader(0.5))
    t_a, t_b = User("TeacherA", "teacher"), User("TeacherB", "teacher")
    s_a, s_b = User("StudentA", "student"), User("StudentB", "student")
    assessment = t_a.post("/api/assessments", json={
        "title": "Hashing", "question": "Explain hashing.", "model_answer": "SECRET MODEL ANSWER",
        "total_marks": 10.0, "doc_scope": "ALL",
        "criteria": [{"name": "Mapping", "description": "SECRET RUBRIC DETAIL", "max_marks": 10.0}],
    }).json()
    aid = assessment["id"]
    sub_a = s_a.post("/api/grading/submissions/text", json={"assessment_id": aid, "student_text": "Hashing maps keys."}).json()["id"]
    sub_b = s_b.post("/api/grading/submissions/text", json={"assessment_id": aid, "student_text": "Hashing is fast."}).json()["id"]
    graded = t_a.post(f"/api/grading/submissions/{sub_a}/grade", json={})
    assert graded.status_code == 200, graded.text
    batch = t_a.post("/api/grading/submissions/batch-grade", json={"assessment_id": aid, "submission_ids": [sub_b]}).json()
    return {"t_a": t_a, "t_b": t_b, "s_a": s_a, "s_b": s_b, "aid": aid, "sub_a": sub_a, "sub_b": sub_b,
            "rec_a": graded.json()["id"], "batch": batch["batch_id"]}


def test_token_validation():
    anon = TestClient(app)
    for url in ("/api/auth/me", "/api/grading/submissions", "/api/assessments", "/api/grading/records"):
        assert anon.get(url).status_code == 401
    assert anon.delete("/api/grading/records").status_code == 401, "delete-all used to need no login at all"
    assert anon.post("/api/grading/records/delete-batch", json={"record_ids": ["x"]}).status_code == 401

    def me(token):
        return TestClient(app).get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code

    now = int(time.time())
    claims = {"sub": "nobody", "role": "teacher", "iat": now, "exp": now + 600, "jti": "x"}
    assert me("garbage") == 401
    assert me(_sign({"alg": "HS256", "typ": "JWT"}, claims, "wrong-secret")) == 401
    # The public default secret no longer signs valid tokens
    assert settings.JWT_SECRET != DEFAULT_JWT_SECRET
    assert me(_sign({"alg": "HS256", "typ": "JWT"}, claims, DEFAULT_JWT_SECRET)) == 401
    assert me(_sign({"alg": "none", "typ": "JWT"}, claims, settings.JWT_SECRET)) == 401
    expired = dict(claims, exp=now - 5)
    assert me(_sign({"alg": "HS256", "typ": "JWT"}, expired, settings.JWT_SECRET)) == 401


def test_role_claim_tampering_and_db_role(world):
    s_a = world["s_a"]
    header, payload, sig = s_a.token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["role"] = "teacher"
    forged = f"{header}.{_b64(json.dumps(claims).encode())}.{sig}"
    assert TestClient(app).get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    # A validly signed token's role is taken from the database, not the token
    real_role_token = auth_module.create_access_token(s_a.id, "teacher")
    me = TestClient(app).get("/api/auth/me", headers={"Authorization": f"Bearer {real_role_token}"}).json()
    assert me["role"] == "student"
    assert TestClient(app).post("/api/grading/submissions/batch-grade", headers={"Authorization": f"Bearer {real_role_token}"},
                                json={"assessment_id": world["aid"], "all_eligible": True}).status_code == 403


def test_student_is_denied_every_teacher_operation(world):
    s = world["s_a"]
    aid, sub, rec, batch = world["aid"], world["sub_a"], world["rec_a"], world["batch"]
    checks = [
        s.post(f"/api/grading/submissions/{sub}/grade", json={}),
        s.post("/api/grading/submissions/batch-grade", json={"assessment_id": aid, "all_eligible": True}),
        s.post("/api/grading/batch-zip", data={"assessment_id": aid}, files={"file": ("a.zip", b"PK", "application/zip")}),
        s.post(f"/api/grading/records/{rec}/publish"),
        s.post(f"/api/grading/records/{rec}/unpublish"),
        s.client.patch(f"/api/grading/records/{rec}/marks", json={"changes": [{"question_id": "q", "criterion_index": 0, "awarded_marks": 10}]}),
        s.client.delete(f"/api/grading/records/{rec}"),
        s.client.delete("/api/grading/records"),
        s.post("/api/grading/records/delete-batch", json={"record_ids": [rec]}),
        s.post("/api/grading/grade-text", json={"assessment_id": aid, "student_text": "x"}),
        s.get("/api/grading/batches"),
        s.get(f"/api/grading/batch/{batch}"),
        s.get(f"/api/grading/batch/{batch}/csv"),
        s.post(f"/api/grading/batch/{batch}/retry-failed"),
        s.post("/api/documents/upload", data={"title": "t", "doc_type": "textbook"}, files={"file": ("h.txt", b"handbook", "text/plain")}),
        s.get("/api/documents"),
        s.post("/api/assessments", json={"title": "x", "question": "q", "model_answer": "m", "criteria": [{"name": "n", "description": "d", "max_marks": 1}]}),
        s.client.put(f"/api/assessments/{aid}", json={"title": "x", "question": "q", "model_answer": "m", "criteria": [{"name": "n", "description": "d", "max_marks": 1}]}),
        s.client.delete(f"/api/assessments/{aid}"),
        s.post("/api/assessments/parse-document", files={"file": ("a.txt", b"Q1", "text/plain")}),
    ]
    assert [r.status_code for r in checks] == [403] * len(checks)
    assert world["t_a"].get(f"/api/grading/records/{rec}").json()["evaluation_status"] == "draft", "nothing changed"


def test_students_never_see_model_answers_or_unpublished_marks(world):
    s_a = world["s_a"]
    for body in (s_a.get("/api/assessments").json()["assessments"][0], s_a.get(f"/api/assessments/{world['aid']}").json()):
        text = json.dumps(body)
        assert "SECRET MODEL ANSWER" not in text and "SECRET RUBRIC DETAIL" not in text and body["owner_id"] is None
    mine = s_a.get("/api/grading/submissions").json()["submissions"]
    assert len(mine) == 1 and mine[0]["total_score"] is None and mine[0]["grading_record_id"] is None
    assert s_a.get(f"/api/grading/records/{world['rec_a']}").status_code == 404
    assert s_a.get("/api/grading/records").json() == []


def test_students_see_only_their_own_published_results(world):
    t_a, s_a, s_b = world["t_a"], world["s_a"], world["s_b"]
    assert t_a.post(f"/api/grading/records/{world['rec_a']}/publish").status_code == 200
    assert s_a.get(f"/api/grading/records/{world['rec_a']}").status_code == 200
    assert s_b.get(f"/api/grading/records/{world['rec_a']}").status_code == 404, "IDOR: another student's result"
    assert s_b.get("/api/grading/records/summary").json()["total"] == 0
    assert [x["id"] for x in s_b.get("/api/grading/submissions").json()["submissions"]] == [world["sub_b"]]
    # A student cannot submit twice or submit for another student
    again = s_a.post("/api/grading/submissions/text", json={"assessment_id": world["aid"], "student_text": "again"})
    assert again.status_code == 409


def test_teacher_cannot_reach_another_teachers_resources(world):
    t_b = world["t_b"]
    aid, sub, rec, batch = world["aid"], world["sub_a"], world["rec_a"], world["batch"]
    checks = [
        t_b.get(f"/api/assessments/{aid}"),
        t_b.post(f"/api/grading/submissions/{sub}/grade", json={}),
        t_b.post("/api/grading/submissions/batch-grade", json={"assessment_id": aid, "all_eligible": True}),
        t_b.get(f"/api/grading/records/{rec}"),
        t_b.post(f"/api/grading/records/{rec}/publish"),
        t_b.client.patch(f"/api/grading/records/{rec}/marks", json={"changes": [{"question_id": "q", "criterion_index": 0, "awarded_marks": 1}]}),
        t_b.client.delete(f"/api/grading/records/{rec}"),
        t_b.get(f"/api/grading/batch/{batch}"),
        t_b.get(f"/api/grading/batch/{batch}/csv"),
        t_b.post(f"/api/grading/batch/{batch}/retry-failed"),
        t_b.post("/api/grading/grade-text", json={"assessment_id": aid, "student_text": "x"}),
    ]
    assert [r.status_code for r in checks] == [404] * len(checks)
    assert t_b.get("/api/grading/submissions").json()["submissions"] == []
    assert t_b.get("/api/grading/records").json() == []
    assert t_b.get("/api/grading/batches").json()["batches"] == []
    # Bulk deletes only ever touch the caller's own records
    assert t_b.client.delete("/api/grading/records").json()["deleted_count"] == 0
    assert t_b.post("/api/grading/records/delete-batch", json={"record_ids": [rec]}).json()["deleted_count"] == 0
    assert world["t_a"].get(f"/api/grading/records/{rec}").status_code == 200


def test_cookie_session_needs_csrf_for_writes(world):
    """Browser sessions (cookies) must send the CSRF header unless the request comes from the app's origin."""
    client = TestClient(app)
    client.post("/api/auth/login", json={"email": "TeacherA@authz.test".lower(), "password": PASSWORD})
    res = client.post(f"/api/grading/records/{world['rec_a']}/publish", headers={"Origin": "https://evil.example"})
    assert res.status_code == 403
    ok = client.post(f"/api/grading/records/{world['rec_a']}/publish", headers={"X-CSRF-Token": client.cookies.get("csrf_token")})
    assert ok.status_code == 200


def test_passwords_are_bcrypt_hashed(world):
    from backend.app.database import get_db
    with get_db() as conn:
        h = conn.execute("SELECT password_hash FROM users WHERE id = ?", (world["s_a"].id,)).fetchone()[0]
    assert h.startswith("$2") and PASSWORD not in h
