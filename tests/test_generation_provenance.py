"""Generation provenance (migration 4): stored per question, round-trips on create and update."""
import pytest
from fastapi.testclient import TestClient

from backend.app.database import init_db
from backend.app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_database():
    init_db()


GENERATION = {
    "model_answer": "generated",
    "rubric": "generated",
    "edited": False,
    "model": "llama3",
    "generated_at": "2026-12-15T10:00:00+00:00",
    "sources": [{"doc_id": "d1", "pages": [3, 4]}],
    "warnings": ["part 2: weak support"],
    "uncovered_parts": ["Describe X"],
    "criterion_warnings": {"Hashing": ["Overlaps with criterion 1"]},
}


def _payload(generation=None):
    q = {
        "question_order": 1,
        "question_text": "Explain hashing.",
        "model_answer": "Hashing maps keys to buckets.",
        "max_marks": 4.0,
        "criteria": [{"name": "Hashing", "description": "Maps keys to buckets", "max_marks": 4.0}],
    }
    if generation is not None:
        q["generation"] = generation
    return {"title": "Provenance", "doc_scope": "ALL", "questions": [q]}


def test_generation_round_trips_on_create_and_update():
    res = client.post("/assessments", json=_payload(GENERATION))
    assert res.status_code == 201
    created = res.json()
    assert created["questions"][0]["generation"] == GENERATION

    got = client.get(f"/assessments/{created['id']}").json()
    assert got["questions"][0]["generation"] == GENERATION

    edited = dict(GENERATION, edited=True)
    put = client.put(f"/assessments/{created['id']}", json=_payload(edited))
    assert put.status_code == 200
    assert put.json()["questions"][0]["generation"]["edited"] is True
    got = client.get(f"/assessments/{created['id']}").json()
    assert got["questions"][0]["generation"] == edited


def test_question_without_generation_reads_back_none():
    created = client.post("/assessments", json=_payload()).json()
    assert created["questions"][0]["generation"] is None
    got = client.get(f"/assessments/{created['id']}").json()
    assert got["questions"][0]["generation"] is None


def test_generation_saved_before_criterion_warnings_reads_back_with_none():
    old = {k: v for k, v in GENERATION.items() if k != "criterion_warnings"}
    created = client.post("/assessments", json=_payload(old)).json()
    got = client.get(f"/assessments/{created['id']}").json()
    assert got["questions"][0]["generation"]["criterion_warnings"] == {}
