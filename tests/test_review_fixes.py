"""
Regression tests for the review of the accounts / student-submission change:
pre-account data keeps working, retrieval filters by owner before ranking, sessions
refresh, students never see answers, edits keep status and deadline, read-only routes
need no CSRF token, and failed logins are limited per (email, IP).
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app import auth as auth_module
from backend.app.auth import create_access_token, get_current_user, require_csrf
from backend.app.database import get_db
from backend.app.main import app
from backend.app.models import CriterionGradingResult, EvidenceCitation, GradingResponse, QuestionGradingResult
from backend.app.routers.grading import _student_record_view
from backend.app.services.bm25_index import BM25Service
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.ownership import claim_and_sync
from backend.app.services.vector_store import VectorStore
from submission_helpers import acting_as, make_user, single_question_assessment, submit_text

client = TestClient(app)
PASSWORD = "SecurePass!123"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _add_document(doc_id, texts, owner_id=None, chroma_owner=None):
    """A ready document with chunks in SQLite, BM25 and Chroma (Chroma owner as given)."""
    chunks = [{"chunk_index": i, "text": t, "page_number": 1} for i, t in enumerate(texts)]
    with get_db() as conn:
        conn.execute(
            "INSERT INTO documents (id, title, doc_type, filename, file_path, file_size, status, created_at, owner_id) "
            "VALUES (?, ?, 'textbook', 'f.txt', '', 0, 'ready', ?, ?)",
            (doc_id, f"Title {doc_id}", _now(), owner_id),
        )
        conn.executemany(
            "INSERT INTO document_chunks (id, document_id, chunk_index, page_number, text, char_count) VALUES (?, ?, ?, ?, ?, ?)",
            [(f"{doc_id}_{c['chunk_index']}", doc_id, c["chunk_index"], 1, c["text"], len(c["text"])) for c in chunks],
        )
    BM25Service.add_document(doc_id, f"Title {doc_id}", chunks)
    embeddings = ModelsLoader.encode_texts(texts).tolist()
    VectorStore.add_chunks(doc_id, f"Title {doc_id}", chunks, embeddings, owner_id=chroma_owner)
    if chroma_owner is None:
        # Chunks indexed before accounts existed have no owner_id key at all
        collection = VectorStore.get_collection()
        res = collection.get(where={"document_id": doc_id}, include=["metadatas"])
        metas = [{k: v for k, v in m.items() if k != "owner_id"} for m in res["metadatas"]]
        collection.upsert(ids=res["ids"], embeddings=embeddings, documents=texts, metadatas=metas)


@pytest.fixture
def real_auth():
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(require_csrf, None)
    client.cookies.clear()
    yield
    client.cookies.clear()


def _register(email, role="teacher"):
    res = client.post("/api/auth/register", json={
        "full_name": "Review Test", "email": email, "password": PASSWORD, "confirm_password": PASSWORD, "role": role,
    })
    assert res.status_code == 201, res.text
    return res.json()["id"]


# --- 1. Data from before accounts -------------------------------------------------------

def test_first_teacher_takes_data_from_before_accounts(real_auth):
    _add_document("legacy-doc", ["Photosynthesis converts light energy into chemical energy in chloroplasts."])
    # Unrelated chunks of someone else's, so BM25 idf is positive (a one-chunk corpus scores 0)
    _add_document("filler", [f"Sorting algorithms compare keys, example {i}." for i in range(5)],
                  owner_id="someone-else", chroma_owner="someone-else")
    with get_db() as conn:
        conn.execute(
            "INSERT INTO assessments (id, title, question, model_answer, total_marks, doc_scope, created_at, updated_at) "
            "VALUES ('legacy-a', 'Legacy', 'Q', 'A', 10, 'ALL', ?, ?)", (_now(), _now()))
        assert conn.execute("SELECT owner_id FROM documents WHERE id = 'legacy-doc'").fetchone()[0] is None

    _register("student-first@test.local", role="student")  # a student claims nothing
    with get_db() as conn:
        assert conn.execute("SELECT owner_id FROM documents WHERE id = 'legacy-doc'").fetchone()[0] is None

    teacher_id = _register("first-teacher@test.local")
    _register("second-teacher@test.local")
    with get_db() as conn:
        assert conn.execute("SELECT owner_id FROM documents WHERE id = 'legacy-doc'").fetchone()[0] == teacher_id
        assert conn.execute("SELECT owner_id FROM assessments WHERE id = 'legacy-a'").fetchone()[0] == teacher_id

    # The teacher sees it, and both retrievers return it for that owner
    assert client.post("/api/auth/login", json={"email": "first-teacher@test.local", "password": PASSWORD}).status_code == 200
    assert [d["id"] for d in client.get("/api/documents").json()["documents"]] == ["legacy-doc"]
    assert [a["id"] for a in client.get("/api/assessments").json()["assessments"]] == ["legacy-a"]
    query = "light energy chloroplasts"
    q_emb = ModelsLoader.encode_texts([query])[0].tolist()
    assert {m["document_id"] for m in VectorStore.search(q_emb, owner_id=teacher_id)} == {"legacy-doc"}
    assert {m["document_id"] for m in BM25Service.search(query, owner_id=teacher_id)} == {"legacy-doc"}


def test_startup_repairs_chroma_owner_left_behind():
    make_user("t-owner", "teacher", "Owner")
    _add_document("doc-x", ["Mitochondria are the site of cellular respiration."], owner_id="t-owner", chroma_owner=None)
    claim_and_sync()
    metas = VectorStore.get_collection().get(where={"document_id": "doc-x"}, include=["metadatas"])["metadatas"]
    assert metas and all(m["owner_id"] == "t-owner" for m in metas)


# --- 2. BM25 filters by owner before the top_k cut ----------------------------------------

def test_bm25_owner_filter_runs_before_truncation():
    other = [f"Binary search trees store keys in sorted order, variant {i}." for i in range(20)]
    _add_document("doc-other", other, owner_id="teacher-b", chroma_owner="teacher-b")
    _add_document("doc-mine", ["Binary search trees keep keys sorted for fast lookup."], owner_id="teacher-a", chroma_owner="teacher-a")
    assert len(BM25Service.search("binary search trees sorted keys", top_k=15)) == 15
    mine = BM25Service.search("binary search trees sorted keys", top_k=15, owner_id="teacher-a")
    assert [m["document_id"] for m in mine] == ["doc-mine"]


# --- 3. Expired access token, then refresh ------------------------------------------------

def _cookie(name):
    return next((c.value for c in client.cookies.jar if c.name == name), None)


def _set_cookie(name, value, path):
    """Replaces the cookie the server set (same domain and path), so only one is sent."""
    domain = next(c.domain for c in client.cookies.jar if c.name == name)
    client.cookies.delete(name)
    client.cookies.set(name, value, domain=domain, path=path)


def test_expired_access_token_is_refreshed(real_auth, monkeypatch):
    user_id = _register("refresh-teacher@test.local")
    assert client.post("/api/auth/login", json={"email": "refresh-teacher@test.local", "password": PASSWORD}).status_code == 200
    old_refresh = _cookie("refresh_token")

    real_now = auth_module.utcnow
    monkeypatch.setattr(auth_module, "utcnow", lambda: real_now() - timedelta(hours=1))
    expired = create_access_token(user_id, "teacher")
    monkeypatch.setattr(auth_module, "utcnow", real_now)
    _set_cookie("access_token", expired, "/")
    assert client.get("/api/assessments").status_code == 401

    refreshed = client.post("/api/auth/refresh")
    assert refreshed.status_code == 200, refreshed.text
    assert _cookie("access_token") not in (None, expired)
    assert client.get("/api/assessments").status_code == 200

    # The refresh token rotates: the old one no longer works
    _set_cookie("refresh_token", old_refresh, "/api/auth")
    assert client.post("/api/auth/refresh").status_code == 401


# --- 6. Students: no answers, and the deadline holds ---------------------------------------

def _graded_response():
    cite = EvidenceCitation(document_id="d", document_title="Book", page_number=3, snippet="The answer is X.", similarity_score=0.9)
    crit = CriterionGradingResult(
        criterion_name="Mapping", max_marks=5, awarded_marks=3, awarded_percentage=60, reason="Partly right.",
        feedback="Say more about X.", missing_concepts=["fixed-size output"], present_concepts=["maps data"],
        contradictions_detected=["says Y"], supporting_citations=[cite],
    )
    q = QuestionGradingResult(
        question_id="q1", question_order=1, question_text="Explain.", model_answer="The model answer.",
        student_answer_slice="My answer.", awarded_marks=3, max_marks=5, criterion_breakdown=[crit], citations=[cite],
        review_reasons=["thin evidence"], requires_teacher_review=True, feedback="Fine.",
    )
    return GradingResponse(
        assessment_id="a", assessment_title="A", total_score=3, max_score=5, percentage=60,
        criterion_breakdown=[crit], overall_feedback="Good effort.", requires_teacher_review=True,
        review_reasons=["thin evidence"], citations=[cite], provenance={"nli_model": "x"}, question_results=[q],
    )


def test_student_view_hides_answers_but_keeps_marks_and_feedback():
    view = _student_record_view(_graded_response()).model_dump()
    text = repr(view)
    for secret in ("The model answer.", "The answer is X.", "fixed-size output", "maps data", "says Y", "nli_model", "thin evidence"):
        assert secret not in text, secret
    assert view["total_score"] == 3 and view["overall_feedback"] == "Good effort."
    c = view["question_results"][0]["criterion_breakdown"][0]
    assert c["awarded_marks"] == 3 and c["reason"] == "Partly right." and c["feedback"] == "Say more about X."


def test_student_cannot_submit_after_the_deadline():
    a = single_question_assessment(client)
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    assert client.put(f"/assessments/{a['id']}", json={**_update_body(a), "deadline": past}).status_code == 200
    student = make_user("late-student", "student", "Late")
    with acting_as(student):
        res = client.post("/grading/submissions/text", json={"assessment_id": a["id"], "student_text": "An answer."})
    assert res.status_code == 409 and "deadline" in res.json()["detail"]

    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    assert client.put(f"/assessments/{a['id']}", json={**_update_body(a), "deadline": future}).status_code == 200
    submit_text(client, student, a["id"], "An answer on time.")


# --- 7. An edit keeps status and deadline ---------------------------------------------------

def _update_body(a):
    return {
        "title": a["title"], "question": a["question"], "model_answer": a["model_answer"],
        "total_marks": a["total_marks"], "doc_scope": "ALL",
        "criteria": [{"name": c["name"], "description": c["description"], "max_marks": c["max_marks"]} for c in a["criteria"]],
    }


def test_edit_without_status_or_deadline_keeps_them():
    a = single_question_assessment(client)
    deadline = "2030-01-01T09:00:00+00:00"
    res = client.put(f"/assessments/{a['id']}", json={**_update_body(a), "status": "draft", "deadline": deadline})
    assert res.status_code == 200 and res.json()["status"] == "draft"

    res = client.put(f"/assessments/{a['id']}", json={**_update_body(a), "title": "Renamed"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["title"] == "Renamed" and body["status"] == "draft" and body["deadline"] == deadline

    cleared = client.put(f"/assessments/{a['id']}", json={**_update_body(a), "deadline": None}).json()
    assert cleared["deadline"] is None and cleared["status"] == "draft"
    assert client.put(f"/assessments/{a['id']}", json={**_update_body(a), "status": "bogus"}).status_code == 400


# --- 8. Read-only routes need no CSRF token -----------------------------------------------

def test_document_reads_work_from_any_origin(real_auth):
    _register("lan-teacher@test.local")
    assert client.post("/api/auth/login", json={"email": "lan-teacher@test.local", "password": PASSWORD}).status_code == 200
    headers = {"Origin": "http://192.168.1.20:5173"}
    assert client.get("/api/documents", headers=headers).status_code == 200
    assert client.get("/api/documents/missing/status", headers=headers).status_code == 404


# --- 10. Failed logins are limited per (email, IP) ------------------------------------------

def test_failed_logins_from_one_ip_do_not_lock_out_another(real_auth):
    _register("victim@test.local")
    attacker = TestClient(app, client=("10.0.0.66", 50000))
    for _ in range(10):
        assert attacker.post("/api/auth/login", json={"email": "victim@test.local", "password": "wrong"}).status_code == 401
    assert attacker.post("/api/auth/login", json={"email": "victim@test.local", "password": PASSWORD}).status_code == 429
    owner = TestClient(app, client=("10.0.0.7", 50000))
    assert owner.post("/api/auth/login", json={"email": "victim@test.local", "password": PASSWORD}).status_code == 200
