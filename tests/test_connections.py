"""
"Connect your school": sign-in (PKCE, state), token refresh, Google Classroom and
Microsoft Teams import into a batch, dedup, and sending grades back.

Google and Microsoft are fakes behind an httpx.MockTransport, the credential store is
in memory (tests/conftest.py), and the grading worker never starts: these tests check
the connectors, not grading.
"""
import base64
import hashlib
import json
import os
import threading
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.main import app
from backend.app.models import BatchItemResult
from backend.app.services import school_import
from backend.app.services.batch_manager import BatchManager
from backend.app.services.connectors import base as connector_base, http as connector_http, oauth, token_store

client = TestClient(app)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

def _json(data, status=200):
    return httpx.Response(status, json=data)


def _turned_in(ts):
    return [{"stateHistory": {"state": "CREATED", "stateTimestamp": "2026-11-30T09:00:00Z"}},
            {"stateHistory": {"state": "TURNED_IN", "stateTimestamp": ts}}]


class FakeProvider:
    """Token endpoint shared by both fakes: checks PKCE and hands out tokens."""

    def __init__(self):
        self.challenges = {}       # state -> code_challenge from the authorization URL
        self.code_states = {}      # code -> state
        self.token_requests = []
        self.refresh_error = None  # e.g. "invalid_grant"
        self.access_n = 0
        self.patches = []
        self.revoked = []
        self.requests = []
        self.refresh_delay = 0.0
        self.rotate = False        # hand out a new (long) refresh token on every refresh
        self.account_error = False  # the account lookup after sign-in fails

    def remember_auth_url(self, url):
        q = parse_qs(urlparse(url).query)
        self.challenges[q["state"][0]] = q["code_challenge"][0]
        return q

    def token(self, request):
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.token_requests.append(form)
        if form["grant_type"] == "authorization_code":
            state = self.code_states[form["code"]]
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != self.challenges[state]:
                return _json({"error": "invalid_grant", "error_description": "PKCE mismatch"}, 400)
            refresh = "r" * 2600  # longer than one Windows credential holds
        else:
            if self.refresh_error:
                return _json({"error": self.refresh_error}, 400)
            time.sleep(self.refresh_delay)
            refresh = f"rot{self.access_n + 1}-" * 400 if self.rotate else None
        self.access_n += 1
        body = {"access_token": f"at-{self.access_n}", "expires_in": 3600, "scope": "s"}
        if refresh:
            body["refresh_token"] = refresh
        return _json(body)

    def authorized(self, request):
        return request.headers.get("authorization", "").startswith("Bearer at-")


class FakeGoogle(FakeProvider):
    def __init__(self):
        super().__init__()
        self.associated = True
        self.submissions = [
            {"id": "s1", "userId": "u1", "updateTime": "2026-12-01T10:00:00Z", "submissionHistory": _turned_in("2026-12-01T10:00:00Z"),
             "assignmentSubmission": {"attachments": [{"driveFile": {"id": "f-pdf", "title": "answer.pdf"}}]}},
            {"id": "s2", "userId": "u2", "updateTime": "2026-12-01T11:00:00Z", "submissionHistory": _turned_in("2026-12-01T11:00:00Z"),
             "assignmentSubmission": {"attachments": [{"driveFile": {"id": "f-doc", "title": "My answer"}}]}},
            {"id": "s3", "userId": "u3", "updateTime": "2026-12-01T12:00:00Z", "submissionHistory": _turned_in("2026-12-01T12:00:00Z"),
             "assignmentSubmission": {"attachments": [{"link": {"url": "https://example.com/essay"}}]}},
            {"id": "s4", "userId": "u4", "updateTime": "2026-12-01T13:00:00Z", "submissionHistory": _turned_in("2026-12-01T13:00:00Z"),
             "assignmentSubmission": {"attachments": [{"driveFile": {"id": "f-png", "title": "photo.png"}}]}},
        ]
        self.drive = {
            "f-pdf": ({"name": "answer.pdf", "mimeType": "application/pdf", "size": "9"}, b"%PDF-fake"),
            "f-doc": ({"name": "My answer", "mimeType": "application/vnd.google-apps.document"}, b"DOCX-EXPORT"),
            "f-png": ({"name": "photo.png", "mimeType": "image/png", "size": "4"}, b"\x89PNG"),
            "f-t1": ({"name": "part1.txt", "mimeType": "text/plain", "size": "20"}, b"First part of the answer."),
            "f-t2": ({"name": "part2.txt", "mimeType": "text/plain", "size": "20"}, b"Second part of the answer."),
        }

    def coursework(self):
        return {"id": "w1", "title": "Newton's laws", "maxPoints": 20, "workType": "ASSIGNMENT",
                "associatedWithDeveloper": self.associated, "dueDate": {"year": 2026, "month": 12, "day": 20}}

    def __call__(self, request: httpx.Request):
        self.requests.append(request)
        host, path = request.url.host, request.url.path
        if host == "oauth2.googleapis.com" and path == "/token":
            return self.token(request)
        if host == "oauth2.googleapis.com" and path == "/revoke":
            self.revoked.append(request.content.decode())
            return _json({})
        if not self.authorized(request):
            return _json({"error": {"code": 401, "message": "no token"}}, 401)
        params = request.url.params
        if path == "/v1/userinfo":
            if self.account_error:
                return _json({"error": {"message": "backend error"}}, 503)
            return _json({"email": f"teacher{self.access_n}@school.edu"})
        if path == "/v1/courses":
            assert params["teacherId"] == "me"
            if params.get("pageToken") == "p2":
                return _json({"courses": [{"id": "c2", "name": "Chemistry"}]})
            return _json({"courses": [{"id": "c1", "name": "Physics 10", "section": "A"}], "nextPageToken": "p2"})
        if path == "/v1/courses/c1/courseWork":
            return _json({"courseWork": [self.coursework(), {"id": "w2", "title": "Quiz", "workType": "MULTIPLE_CHOICE_QUESTION"}]})
        if path == "/v1/courses/c1/courseWork/w1":
            return _json(self.coursework())
        if path == "/v1/courses/c1/students":
            return _json({"students": [
                {"userId": uid, "profile": {"name": {"fullName": name}}}
                for uid, name in [("u1", "Asha Rao"), ("u2", "Ben Lee"), ("u3", "Chen Wu"), ("u4", "Dev Patel"), ("u5", "Eve Stone")]
            ]})
        if path == "/v1/courses/c1/courseWork/w1/studentSubmissions":
            assert params["states"] == "TURNED_IN"
            return _json({"studentSubmissions": self.submissions})
        if request.method == "PATCH" and path.startswith("/v1/courses/c1/courseWork/w1/studentSubmissions/"):
            self.patches.append((path.rsplit("/", 1)[1], dict(params), json.loads(request.content)))
            return _json({})
        if path.startswith("/drive/v3/files/"):
            parts = path.split("/")
            if parts[4] not in self.drive:
                return _json({"error": {"code": 404, "message": f"File not found: {parts[4]}."}}, 404)
            meta, content = self.drive[parts[4]]
            if path.endswith("/export"):
                assert "wordprocessingml" in params["mimeType"]
                return httpx.Response(200, content=content)
            if params.get("alt") == "media":
                return httpx.Response(200, content=content)
            return _json({"id": parts[4], **meta})
        return _json({"error": {"message": f"unexpected {request.method} {path}"}}, 404)


class FakeGraph(FakeProvider):
    BASE = "/v1.0/education/classes/k1/assignments/a1/submissions"

    def __call__(self, request: httpx.Request):
        self.requests.append(request)
        host, path = request.url.host, request.url.path
        if host == "login.microsoftonline.com" and path.endswith("/oauth2/v2.0/token"):
            assert "client_secret" not in request.content.decode()
            return self.token(request)
        if not self.authorized(request):
            return _json({"error": {"code": "InvalidAuthenticationToken", "message": "no token"}}, 401)
        if path == "/v1.0/me":
            return _json({"displayName": "T. Teacher", "mail": "teacher@school.onmicrosoft.com"})
        if path == "/v1.0/education/me/taughtClasses":
            return _json({"value": [{"id": "k1", "displayName": "Biology 9", "classCode": "BIO9"}]})
        if path == "/v1.0/education/classes/k1/assignments":
            return _json({"value": [
                {"id": "a1", "displayName": "Cells", "status": "assigned", "grading": {"maxPoints": 50}},
                {"id": "a2", "displayName": "Draft", "status": "draft"},
            ]})
        if path == "/v1.0/education/classes/k1/assignments/a1":
            return _json({"id": "a1", "displayName": "Cells", "status": "assigned", "grading": {"maxPoints": 50}})
        if path == "/v1.0/education/classes/k1/members":
            return _json({"value": [{"id": "m1", "displayName": "Fay Green"}, {"id": "m2", "displayName": "Gus Hill"}]})
        if path == self.BASE:
            return _json({"value": [
                {"id": "sub1", "status": "submitted", "submittedDateTime": "2026-12-02T09:00:00Z", "recipient": {"userId": "m1"}},
                {"id": "sub2", "status": "working", "recipient": {"userId": "m2"}},
            ]})
        if path == f"{self.BASE}/sub1/submittedResources":
            return _json({"value": [
                {"id": "r1", "resource": {"@odata.type": "#microsoft.graph.educationWordResource", "displayName": "Cells essay",
                                          "fileUrl": "https://graph.microsoft.com/v1.0/drives/d1/items/i1"}},
                {"id": "r2", "resource": {"@odata.type": "#microsoft.graph.educationFileResource", "displayName": "notes.pdf",
                                          "fileUrl": "https://evil.example.com/steal"}},
            ]})
        if path == "/v1.0/drives/d1/items/i1/content":
            return httpx.Response(200, content=b"WORD-BYTES")
        if path == f"{self.BASE}/sub1/outcomes":
            return _json({"value": [
                {"@odata.type": "#microsoft.graph.educationFeedbackOutcome", "id": "o-fb"},
                {"@odata.type": "#microsoft.graph.educationPointsOutcome", "id": "o-pts"},
            ]})
        if request.method == "PATCH" and path == f"{self.BASE}/sub1/outcomes/o-pts":
            self.patches.append(("sub1", {}, json.loads(request.content)))
            return _json({})
        return _json({"error": {"message": f"unexpected {request.method} {path}"}}, 404)


@pytest.fixture
def google(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "satyank-google-id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "desktop-secret")
    fake = FakeGoogle()
    connector_http.set_transport(httpx.MockTransport(fake))
    return fake


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.setattr(settings, "MICROSOFT_CLIENT_ID", "satyank-ms-id")
    fake = FakeGraph()
    connector_http.set_transport(httpx.MockTransport(fake))
    return fake


@pytest.fixture
def no_worker(monkeypatch):
    queued = []
    monkeypatch.setattr(BatchManager, "_enqueue", classmethod(lambda cls, batch_id: queued.append(batch_id)))
    return queued


def _sign_in(fake, provider):
    res = client.post(f"/connections/{provider}/start")
    assert res.status_code == 200, res.text
    q = fake.remember_auth_url(res.json()["auth_url"])
    fake.code_states["code-123"] = q["state"][0]
    page = client.get(f"/connections/{provider}/callback", params={"code": "code-123", "state": q["state"][0]})
    assert page.status_code == 200, page.text
    return q


def _assessment():
    res = client.post("/assessments", json={
        "title": "Newton quiz",
        "question": "State Newton's first law.",
        "model_answer": "An object stays at rest or in uniform motion unless acted on by a net force.",
        "total_marks": 10.0,
        "doc_scope": "ALL",
        "criteria": [{"name": "Law", "description": "States the first law.", "max_marks": 10.0}],
    })
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _import(provider, assessment_id, class_id, assignment_id, **extra):
    return client.post(f"/connections/{provider}/import", json={
        "assessment_id": assessment_id, "class_id": class_id, "assignment_id": assignment_id,
        "class_name": "Class", "feedback_mode": "none", **extra,
    })


def _items(batch_id):
    with get_db() as conn:
        return conn.execute(
            "SELECT seq, filename, file_path, external_ref FROM batch_items WHERE batch_id = ? ORDER BY seq", (batch_id,)
        ).fetchall()


def _finish(batch_id, outcomes):
    """Marks the batch graded without running the models: outcomes = [(percentage, needs_review)] by seq."""
    for seq, (pct, review) in enumerate(outcomes):
        item = BatchItemResult(filename=f"f{seq}", status="completed", total_score=pct / 10, max_score=10.0,
                               percentage=pct, requires_teacher_review=review)
        BatchManager._finish_item(batch_id, seq, item)
    BatchManager._finish_job(batch_id, "completed")


# ---------------------------------------------------------------------------
# Status and sign-in
# ---------------------------------------------------------------------------

def test_both_connectors_listed_and_not_connected():
    res = client.get("/api/connections")
    assert res.status_code == 200
    by = {c["provider"]: c for c in res.json()["connectors"]}
    assert set(by) == {"classroom", "teams"}
    assert not by["classroom"]["connected"] and not by["teams"]["connected"]
    assert by["classroom"]["redirect_uri"] == f"http://127.0.0.1:{settings.PORT}/connections/classroom/callback"
    assert by["teams"]["redirect_uri"].startswith("http://localhost:")


def test_sign_in_needs_an_app_id(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "")
    res = client.post("/connections/classroom/start")
    assert res.status_code == 400
    assert "app ID" in res.json()["detail"]


def test_auth_url_uses_pkce_state_and_offline_access(google):
    res = client.post("/connections/classroom/start")
    q = parse_qs(urlparse(res.json()["auth_url"]).query)
    assert q["code_challenge_method"] == ["S256"]
    assert len(q["state"][0]) >= 30 and len(q["code_challenge"][0]) == 43
    assert q["access_type"] == ["offline"] and q["client_id"] == ["satyank-google-id"]
    assert "https://www.googleapis.com/auth/drive.readonly" in q["scope"][0].split()


def test_sign_in_stores_token_in_credential_store_not_database(google):
    _sign_in(google, "classroom")
    status = client.get("/connections/classroom").json()
    assert status["connected"] and status["account_label"] == "teacher1@school.edu"
    assert token_store.load("classroom.refresh_token") == "r" * 2600
    with get_db() as conn:
        row = dict(conn.execute("SELECT * FROM connector_accounts").fetchone())
    assert "r" * 50 not in json.dumps(row)
    # The code was exchanged with the client secret and the verifier
    exchange = google.token_requests[0]
    assert exchange["client_secret"] == "desktop-secret" and exchange["code_verifier"]


def test_callback_refuses_unknown_reused_and_cross_provider_state(google):
    res = client.post("/connections/classroom/start")
    state = parse_qs(urlparse(res.json()["auth_url"]).query)["state"][0]
    google.remember_auth_url(res.json()["auth_url"])
    google.code_states["c"] = state

    assert client.get("/connections/classroom/callback", params={"code": "c", "state": "forged"}).status_code == 400
    # A Teams callback can't use a Classroom sign-in's state (and uses it up)
    assert client.get("/connections/teams/callback", params={"code": "c", "state": state}).status_code == 400
    assert client.get("/connections/classroom/callback", params={"code": "c", "state": state}).status_code == 400
    assert not client.get("/connections/classroom").json()["connected"]


def test_expired_state_is_refused(google, monkeypatch):
    res = client.post("/connections/classroom/start")
    state = parse_qs(urlparse(res.json()["auth_url"]).query)["state"][0]
    monkeypatch.setattr(oauth, "STATE_TTL_SECONDS", -1)
    page = client.get("/connections/classroom/callback", params={"code": "c", "state": state})
    assert page.status_code == 400 and "expired" in page.text


def test_admin_consent_error_explains_what_to_do():
    page = client.get("/connections/teams/callback", params={
        "error": "access_denied", "error_description": "AADSTS65001: The user or administrator has not consented",
    })
    assert page.status_code == 400
    assert "IT admin" in page.text


def test_expired_access_token_is_refreshed(google):
    _sign_in(google, "classroom")
    connector_base._access_tokens["classroom"] = ("at-old", 0.0)  # expired
    res = client.get("/connections/classroom/classes")
    assert res.status_code == 200, res.text
    assert google.token_requests[-1]["grant_type"] == "refresh_token"


def test_withdrawn_access_disconnects_and_asks_to_sign_in_again(google):
    _sign_in(google, "classroom")
    connector_base._access_tokens.clear()
    google.refresh_error = "invalid_grant"
    res = client.get("/connections/classroom/classes")
    assert res.status_code == 401
    assert "Sign in again" in res.json()["detail"]
    assert not client.get("/connections/classroom").json()["connected"]
    assert token_store.load("classroom.refresh_token") is None


def test_not_connected_gives_a_clear_message(google):
    res = client.get("/connections/classroom/classes")
    assert res.status_code == 401
    assert "isn't connected" in res.json()["detail"]


def test_disconnect_revokes_and_forgets(google):
    _sign_in(google, "classroom")
    res = client.delete("/connections/classroom")
    assert res.status_code == 200 and not res.json()["connected"]
    assert token_store.load("classroom.refresh_token") is None
    assert google.revoked


def test_school_app_replaces_satyanks_and_needs_google_secret(google):
    res = client.put("/connections/classroom/school-app", json={"client_id": "school-id"})
    assert res.status_code == 400 and "client secret" in res.json()["detail"]

    res = client.put("/connections/classroom/school-app", json={"client_id": "school-id", "client_secret": "school-secret"})
    assert res.status_code == 200 and res.json()["uses_school_app"]
    url = client.post("/connections/classroom/start").json()["auth_url"]
    assert parse_qs(urlparse(url).query)["client_id"] == ["school-id"]
    assert token_store.load("classroom.client_secret") == "school-secret"

    res = client.delete("/connections/classroom/school-app")
    assert not res.json()["uses_school_app"]
    assert token_store.load("classroom.client_secret") is None


def test_teams_uses_tenant_no_secret_and_offers_admin_consent(graph):
    client.put("/connections/teams/school-app", json={"client_id": "school-ms", "tenant": "contoso.edu"})
    status = client.get("/connections/teams").json()
    assert status["admin_consent_url"] == "https://login.microsoftonline.com/contoso.edu/adminconsent?client_id=school-ms"
    url = client.post("/connections/teams/start").json()["auth_url"]
    assert url.startswith("https://login.microsoftonline.com/contoso.edu/oauth2/v2.0/authorize?")
    assert "offline_access" in parse_qs(urlparse(url).query)["scope"][0]


def test_long_values_are_stored_in_pieces():
    token_store.save("x", "a" * 2500)
    assert token_store.load("x") == "a" * 2500
    token_store.save("x", "short")
    assert token_store.load("x") == "short"
    token_store.delete("x")
    assert token_store.load("x") is None


# ---------------------------------------------------------------------------
# Google Classroom: classes, assignments, import, send grades
# ---------------------------------------------------------------------------

def test_classes_follow_pages_and_assignments_map(google):
    _sign_in(google, "classroom")
    classes = client.get("/connections/classroom/classes").json()["classes"]
    assert [c["name"] for c in classes] == ["Physics 10", "Chemistry"]

    google.associated = False
    assignments = client.get("/connections/classroom/classes/c1/assignments").json()["assignments"]
    assert len(assignments) == 1  # the quiz question is not an assignment
    a = assignments[0]
    assert a["title"] == "Newton's laws" and a["max_points"] == 20 and a["due"] == "2026-12-20"
    assert not a["can_send_grades"] and "CSV" in a["send_grades_note"]


def test_import_creates_a_batch_with_submission_refs(google, no_worker):
    _sign_in(google, "classroom")
    res = _import("classroom", _assessment(), "c1", "w1")
    assert res.status_code == 202, res.text
    body = res.json()
    batch = body["batch"]
    assert body["imported"] == 2
    assert batch["source"] == "classroom" and batch["total_files"] == 2
    assert batch["external_assignment"]["title"] == "Newton's laws"
    assert no_worker == [batch["batch_id"]]

    items = _items(batch["batch_id"])
    assert [i["filename"] for i in items] == ["Asha Rao.pdf", "Ben Lee.docx"]
    assert open(items[1]["file_path"], "rb").read() == b"DOCX-EXPORT"  # Google Doc exported as Word
    ref = json.loads(items[0]["external_ref"])
    assert ref["submission_id"] == "s1" and ref["updated_at"] == "2026-12-01T10:00:00Z"  # turned-in time

    notes = {n["student"]: n["reason"] for n in body["not_imported"]}
    assert "No file to grade" in notes["Chen Wu"]
    assert "not a PDF, Word or text file" in notes["Dev Patel"]


def test_import_skips_unchanged_submissions(google, no_worker):
    _sign_in(google, "classroom")
    assessment_id = _assessment()
    assert _import("classroom", assessment_id, "c1", "w1").status_code == 202

    again = _import("classroom", assessment_id, "c1", "w1")
    assert again.status_code == 400  # s3 and s4 have nothing gradable, s1 and s2 are imported
    assert "None of the turned-in answers" in again.json()["detail"]

    # A draft grade changes updateTime, not the turn-in history: not a new answer
    for sub in google.submissions:
        sub["updateTime"] = "2026-12-05T08:00:00Z"
    assert _import("classroom", assessment_id, "c1", "w1").status_code == 400

    google.submissions[0]["submissionHistory"] += _turned_in("2026-12-03T08:00:00Z")[1:]  # Asha turned in again
    res = _import("classroom", assessment_id, "c1", "w1")
    assert res.status_code == 202
    assert res.json()["imported"] == 1 and res.json()["already_graded"] == 1

    regrade = _import("classroom", assessment_id, "c1", "w1", regrade_all=True)
    assert regrade.json()["imported"] == 2


def test_import_with_everything_already_imported(google, no_worker):
    _sign_in(google, "classroom")
    google.submissions = google.submissions[:2]
    assessment_id = _assessment()
    _import("classroom", assessment_id, "c1", "w1")
    res = _import("classroom", assessment_id, "c1", "w1")
    assert res.status_code == 400 and "already imported" in res.json()["detail"]


def test_several_attachments_are_graded_as_one_answer(google, no_worker):
    _sign_in(google, "classroom")
    google.submissions = [{"id": "s9", "userId": "u5", "updateTime": "t", "submissionHistory": _turned_in("t"),
                           "assignmentSubmission": {"attachments": [
                               {"driveFile": {"id": "f-t1", "title": "part1.txt"}},
                               {"driveFile": {"id": "f-t2", "title": "part2.txt"}}]}}]
    res = _import("classroom", _assessment(), "c1", "w1")
    assert res.status_code == 202, res.text
    item = _items(res.json()["batch"]["batch_id"])[0]
    assert item["filename"] == "Eve Stone.txt"
    text = open(item["file_path"], encoding="utf-8").read()
    assert "First part" in text and "Second part" in text


def test_import_size_limit_skips_large_files(google, no_worker, monkeypatch):
    _sign_in(google, "classroom")
    monkeypatch.setattr(school_import, "MAX_UNCOMPRESSED_BYTES", 5)
    google.submissions = google.submissions[:1]
    google.drive["f-pdf"] = ({"name": "answer.pdf", "mimeType": "application/pdf"}, b"%PDF-much-too-long")
    assessment_id = _assessment()
    before = set(os.listdir(settings.UPLOADS_DIR))
    res = _import("classroom", assessment_id, "c1", "w1")
    assert res.status_code == 400
    assert "None of the turned-in answers" in res.json()["detail"]
    assert set(os.listdir(settings.UPLOADS_DIR)) == before  # the partial download was cleaned up


def test_send_grades_scales_points_and_holds_back_review(google, no_worker):
    _sign_in(google, "classroom")
    batch_id = _import("classroom", _assessment(), "c1", "w1").json()["batch"]["batch_id"]

    res = client.post(f"/connections/batches/{batch_id}/send-grades", json={})
    assert res.status_code == 400 and "finished grading" in res.json()["detail"]

    _finish(batch_id, [(80.0, False), (45.0, True)])
    res = client.post(f"/api/connections/batches/{batch_id}/send-grades", json={})
    assert res.status_code == 200, res.text
    assert res.json()["sent"] == 1
    assert res.json()["not_sent"] == [{"student": "Ben Lee", "reason": "Needs your review in Satyank first."}]
    assert google.patches == [("s1", {"updateMask": "draftGrade"}, {"draftGrade": 16.0})]
    assert client.get(f"/grading/batch/{batch_id}").json()["grades_sent_at"]

    res = client.post(f"/connections/batches/{batch_id}/send-grades", json={"include_needs_review": True})
    assert res.json()["sent"] == 2 and google.patches[-1][2] == {"draftGrade": 9.0}


def test_send_grades_refused_for_assignments_satyank_did_not_create(google, no_worker):
    _sign_in(google, "classroom")
    batch_id = _import("classroom", _assessment(), "c1", "w1").json()["batch"]["batch_id"]
    _finish(batch_id, [(80.0, False), (60.0, False)])
    google.associated = False
    res = client.post(f"/connections/batches/{batch_id}/send-grades", json={})
    assert res.status_code == 400 and "CSV" in res.json()["detail"]
    assert google.patches == []


def test_send_grades_for_a_zip_batch_is_refused(no_worker, tmp_path):
    from backend.app.routers.assessments import _fetch_assessment_by_id
    a = _fetch_assessment_by_id(_assessment())
    job = BatchManager.start_batch_job(a, [("x.txt", str(tmp_path / "x.txt"))], str(tmp_path), "none")
    assert job.source is None
    res = client.post(f"/connections/batches/{job.batch_id}/send-grades", json={})
    assert res.status_code == 400 and "wasn't imported" in res.json()["detail"]
    assert client.post("/connections/batches/nope/send-grades", json={}).status_code == 404


# ---------------------------------------------------------------------------
# Microsoft Teams
# ---------------------------------------------------------------------------

def test_teams_import_and_send_grades(graph, no_worker):
    _sign_in(graph, "teams")
    assert client.get("/connections/teams").json()["account_label"] == "teacher@school.onmicrosoft.com"
    assert client.get("/connections/teams/classes").json()["classes"][0]["name"] == "Biology 9"
    assignments = client.get("/connections/teams/classes/k1/assignments").json()["assignments"]
    assert [a["title"] for a in assignments] == ["Cells"] and assignments[0]["can_send_grades"]

    res = _import("teams", _assessment(), "k1", "a1")
    assert res.status_code == 202, res.text
    body = res.json()
    assert body["imported"] == 1  # Gus is still working
    items = _items(body["batch"]["batch_id"])
    assert items[0]["filename"] == "Fay Green.docx"
    assert open(items[0]["file_path"], "rb").read() == b"WORD-BYTES"
    # The file stored outside Graph was not fetched (the token only goes to Graph)
    assert not [r for r in graph.requests if r.url.host == "evil.example.com"]
    assert "Left out" in body["not_imported"][0]["reason"]

    _finish(body["batch"]["batch_id"], [(70.0, False)])
    res = client.post(f"/connections/batches/{body['batch']['batch_id']}/send-grades", json={})
    assert res.status_code == 200 and res.json()["sent"] == 1
    assert graph.patches == [("sub1", {}, {
        "@odata.type": "#microsoft.graph.educationPointsOutcome",
        "points": {"@odata.type": "#microsoft.graph.educationAssignmentPointsGrade", "points": 35.0},
    })]


# ---------------------------------------------------------------------------
# Review fixes
# ---------------------------------------------------------------------------

def test_students_of_a_failed_batch_can_be_imported_again(google, no_worker):
    _sign_in(google, "classroom")
    assessment_id = _assessment()
    batch_id = _import("classroom", assessment_id, "c1", "w1").json()["batch"]["batch_id"]
    # While the batch runs, its students count as imported
    assert _import("classroom", assessment_id, "c1", "w1").status_code == 400
    # A failed batch leaves its items pending for good: they no longer count
    BatchManager._finish_job(batch_id, "failed", "The assessment for this batch no longer exists.")
    res = _import("classroom", assessment_id, "c1", "w1")
    assert res.status_code == 202, res.text
    assert res.json()["imported"] == 2 and res.json()["already_graded"] == 0


def test_one_refused_attachment_does_not_stop_the_import(google, no_worker):
    _sign_in(google, "classroom")
    google.submissions[1]["assignmentSubmission"]["attachments"] = [{"driveFile": {"id": "f-gone", "title": "lost.pdf"}}]
    res = _import("classroom", _assessment(), "c1", "w1")  # Drive answers 404 for f-gone
    assert res.status_code == 202, res.text
    assert res.json()["imported"] == 1
    notes = {n["student"]: n["reason"] for n in res.json()["not_imported"]}
    assert "“lost.pdf” couldn't be downloaded" in notes["Ben Lee"]


def test_an_unreadable_file_among_several_is_left_out(google, no_worker, monkeypatch):
    _sign_in(google, "classroom")
    google.submissions = [{"id": "s9", "userId": "u5", "submissionHistory": _turned_in("t"),
                           "assignmentSubmission": {"attachments": [
                               {"driveFile": {"id": "f-t1", "title": "part1.txt"}},
                               {"driveFile": {"id": "f-t2", "title": "part2.txt"}}]}}]
    real = school_import.TextExtractor.extract_from_file

    def extract(path, filename=None):
        if open(path, "rb").read().startswith(b"Second"):
            raise ValueError("corrupt")
        return real(path, filename)

    monkeypatch.setattr(school_import.TextExtractor, "extract_from_file", staticmethod(extract))
    res = _import("classroom", _assessment(), "c1", "w1")
    assert res.status_code == 202, res.text
    item = _items(res.json()["batch"]["batch_id"])[0]
    assert open(item["file_path"], encoding="utf-8").read() == "First part of the answer."
    assert json.loads(item["external_ref"])["files"] == 1
    assert "“part2.txt” couldn't be read" in res.json()["not_imported"][0]["reason"]


def test_unexpected_provider_replies_are_reported_not_mistaken_for_missing_batches(google, no_worker):
    _sign_in(google, "classroom")
    batch_id = _import("classroom", _assessment(), "c1", "w1").json()["batch"]["batch_id"]
    _finish(batch_id, [(80.0, False), (60.0, False)])
    with get_db() as conn:
        conn.execute("UPDATE batch_items SET external_ref = '{\"student_name\": \"Asha Rao\"}' WHERE batch_id = ?", (batch_id,))
    res = client.post(f"/connections/batches/{batch_id}/send-grades", json={})
    assert res.status_code == 502 and "Sending grades failed" in res.json()["detail"]

    # A class without an id is a malformed reply too
    original = google.__call__
    connector_http.set_transport(httpx.MockTransport(
        lambda r: _json({"courses": [{"name": "No id"}]}) if r.url.path == "/v1/courses" else original(r)
    ))
    res = client.get("/connections/classroom/classes")
    assert res.status_code == 502 and "Loading classes failed" in res.json()["detail"]


def test_a_failed_sign_in_leaves_the_previous_account_in_use(google):
    _sign_in(google, "classroom")  # account A, access token at-1
    google.account_error = True
    q = _sign_in_start(google, "classroom")
    page = client.get("/connections/classroom/callback", params={"code": "code-2", "state": q})
    assert page.status_code == 400
    assert client.get("/connections/classroom").json()["account_label"] == "teacher1@school.edu"

    assert client.get("/connections/classroom/classes").status_code == 200
    used = [r.headers["authorization"] for r in google.requests if r.url.path == "/v1/courses"]
    assert set(used) == {"Bearer at-1"}  # not the failed sign-in's at-2


def test_a_failed_first_sign_in_leaves_nothing_usable(google):
    google.account_error = True
    q = _sign_in_start(google, "classroom")
    assert client.get("/connections/classroom/callback", params={"code": "code-2", "state": q}).status_code == 400
    assert client.get("/connections/classroom/classes").status_code == 401
    assert token_store.load("classroom.refresh_token") is None


def test_simultaneous_requests_refresh_once_and_keep_one_whole_token(graph):
    _sign_in(graph, "teams")
    connector_base._access_tokens.clear()
    graph.rotate, graph.refresh_delay = True, 0.2
    from backend.app.services.connectors import get_connector
    teams = get_connector("teams")
    tokens, start = [], threading.Barrier(4)

    def call():
        start.wait()
        tokens.append(teams.access_token())

    threads = [threading.Thread(target=call) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    refreshes = [r for r in graph.token_requests if r["grant_type"] == "refresh_token"]
    assert len(refreshes) == 1 and len(set(tokens)) == 1
    assert token_store.load("teams.refresh_token") == "rot2-" * 400


def _sign_in_start(fake, provider):
    url = client.post(f"/connections/{provider}/start").json()["auth_url"]
    state = fake.remember_auth_url(url)["state"][0]
    fake.code_states["code-2"] = state
    return state


def test_when_nothing_can_be_imported_the_reasons_are_shown(google, no_worker):
    _sign_in(google, "classroom")
    google.submissions = google.submissions[:2]
    original = google.__call__

    def drive_disabled(request):
        if request.url.path.startswith("/drive/v3/"):
            return _json({"error": {
                "code": 403, "status": "PERMISSION_DENIED",
                "message": "Google Drive API has not been used in project 123 before or it is disabled.",
                "details": [{"reason": "SERVICE_DISABLED"}],
            }}, 403)
        return original(request)

    connector_http.set_transport(httpx.MockTransport(drive_disabled))
    res = _import("classroom", _assessment(), "c1", "w1")
    assert res.status_code == 400
    detail = res.json()["detail"]
    assert detail.startswith("None of the turned-in answers could be imported. Asha Rao:")
    assert "The Google Drive API is turned off in this app's Google Cloud project" in detail
