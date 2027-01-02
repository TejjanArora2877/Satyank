from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.app.database import get_db, init_db
from backend.app.main import app
from backend.app.services.rubric_generation import generator, llm
from backend.app.services.rubric_generation.generator import (
    GeneratedCriterion, GenerationInputError, GenerationResult, NothingCovered)

client = TestClient(app)

NOT_RUNNING = "Generation needs Ollama, which isn't running."


@pytest.fixture(autouse=True)
def setup_database():
    init_db()


def _body(**kw):
    body = {"question_text": "Explain hashing.", "max_marks": 6, "doc_scope": "ALL"}
    body.update(kw)
    return body


def _insert_doc(doc_id: str, status: str):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO documents (id, title, doc_type, filename, file_path, file_size, status, created_at) "
            "VALUES (?, ?, 'textbook', 'x.txt', 'x.txt', 1, ?, '2026-01-01T00:00:00')",
            (doc_id, f"Doc {doc_id}", status),
        )


def test_ollama_not_ready_is_503():
    with patch.object(llm, "ollama_ready", return_value=False), \
            patch.object(generator, "generate_for_question") as gen:
        r = client.post("/assessments/generate", json=_body())
    assert r.status_code == 503
    assert r.json()["detail"] == NOT_RUNNING
    gen.assert_not_called()


def test_missing_marks_is_400():
    with patch.object(llm, "ollama_ready", return_value=True):
        r = client.post("/assessments/generate", json=_body(max_marks=None))
    assert r.status_code == 400
    assert r.json()["detail"] == "Enter the question's total marks first."


def test_scope_without_ready_document_is_400():
    _insert_doc("gen-proc-doc", "processing")
    with patch.object(llm, "ollama_ready", return_value=True), \
            patch.object(llm, "write_part_answer") as a, \
            patch.object(llm, "name_criterion") as c, \
            patch.object(llm, "split_with_llm") as s:
        r = client.post("/assessments/generate", json=_body(doc_scope="gen-proc-doc"))
    assert r.status_code == 400
    assert r.json()["detail"] == "Upload a textbook first."
    a.assert_not_called()
    c.assert_not_called()
    s.assert_not_called()


def test_nothing_covered_is_422():
    with patch.object(llm, "ollama_ready", return_value=True), \
            patch.object(generator, "generate_for_question", side_effect=NothingCovered()):
        r = client.post("/assessments/generate", json=_body())
    assert r.status_code == 422
    assert r.json()["detail"] == "The selected textbooks don't cover this question."


def test_timeout_is_504():
    with patch.object(llm, "ollama_ready", return_value=True), \
            patch.object(generator, "generate_for_question", side_effect=llm.GenerationTimeout()):
        r = client.post("/assessments/generate", json=_body())
    assert r.status_code == 504
    assert r.json()["detail"] == "Ollama took too long to answer. Try again."


def test_unavailable_mid_generation_is_503():
    with patch.object(llm, "ollama_ready", return_value=True), \
            patch.object(generator, "generate_for_question", side_effect=llm.GenerationUnavailable()):
        r = client.post("/assessments/generate", json=_body())
    assert r.status_code == 503
    assert r.json()["detail"] == NOT_RUNNING


def test_input_error_message_is_passed_through():
    msg = "The question's marks are too few to split across its 3 parts."
    with patch.object(llm, "ollama_ready", return_value=True), \
            patch.object(generator, "generate_for_question", side_effect=GenerationInputError(msg)):
        r = client.post("/assessments/generate", json=_body())
    assert r.status_code == 400
    assert r.json()["detail"] == msg


def _result():
    src = {"document_title": "Algorithms", "page_number": 12}
    return GenerationResult(
        model_answer="Hashing maps keys to buckets.", model_answer_generated=True,
        criteria=[GeneratedCriterion("Hash function", "maps keys; spreads evenly", 6.0, [src], ["w"])],
        uncovered_parts=[], sources=[src], model="llama-test")


def test_success_returns_criteria_sources_and_model():
    with patch.object(llm, "ollama_ready", return_value=True), \
            patch.object(generator, "generate_for_question", return_value=_result()) as gen:
        r = client.post("/api/assessments/generate", json=_body(
            criteria=[{"name": "n", "description": "d", "max_marks": 2}]))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["model"] == "llama-test"
    assert data["model_answer_generated"] is True
    assert data["criteria"][0] == {
        "name": "Hash function", "description": "maps keys; spreads evenly", "max_marks": 6.0,
        "sources": [{"document_title": "Algorithms", "page_number": 12}], "warnings": ["w"], "answer_type": "prose"}
    assert data["sources"] == [{"document_title": "Algorithms", "page_number": 12}]
    assert data["uncovered_parts"] == []
    assert gen.call_args.kwargs["criteria"] == [
        {"name": "n", "description": "d", "max_marks": 2.0, "answer_type": "auto"}]


def test_generate_route_not_shadowed_by_assessment_id():
    r = client.post("/assessments/generate", json={})
    assert r.status_code == 422  # request validation, not 405 from /{assessment_id}


def test_given_criteria_keep_how_they_are_marked():
    given = [{"name": "Law", "description": "F = ma", "max_marks": 6, "answer_type": "math"}]
    with patch.object(llm, "ollama_ready", return_value=True):
        r = client.post("/api/assessments/generate", json=_body(model_answer="F = ma", criteria=given))
    assert r.status_code == 200, r.text
    assert r.json()["criteria"][0]["answer_type"] == "math"
