"""
Personal details in student answers (emails, phone numbers, SSNs, student IDs) are
redacted in what is stored, returned and sent to the LLM, while grading reads the
original text so marks do not change.
"""
from unittest.mock import MagicMock, patch

import pytest

from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app
from backend.app.models import (
    AssessmentResponse,
    CriterionGradingResult,
    EvidenceCitation,
    GradingResponse,
    QuestionGradingResult,
)
from backend.app.services.grading import GradingEngine
from backend.app.services.grading_records import redact_grading_response
from backend.app.services.llm_feedback import LLMFeedbackService
from backend.app.services.preprocessor import Preprocessor

client = TestClient(app)

PII = "Contact me at jane.doe@uni.edu or +1 555-123-4567, Roll No: 21BCE1234, SSN 123-45-6789."


def test_student_pii_patterns_and_ordinary_prose():
    redacted = Preprocessor.redact_student_pii(PII)
    for secret in ("jane.doe@uni.edu", "555-123-4567", "21BCE1234", "123-45-6789"):
        assert secret not in redacted
    for tag in ("[REDACTED_EMAIL]", "[REDACTED_PHONE]", "[REDACTED_STUDENT_ID]", "[REDACTED_SSN]"):
        assert tag in redacted
    assert Preprocessor.redact_student_pii("Student ID: S2023001 answered") == "[REDACTED_STUDENT_ID] answered"
    # Subject prose about ids is not a student ID: an ID must contain a digit
    for prose in (
        "The id uniquely identifies each row in the table.",
        "Use the primary key id column, and an ID: surrogate value when needed.",
    ):
        assert Preprocessor.redact_student_pii(prose) == prose
    assert Preprocessor.redact_student_pii(redacted) == redacted, "redacting twice changes nothing"
    assert Preprocessor.redact_student_pii("") == ""


def _criterion(text):
    return CriterionGradingResult(
        criterion_name="Definition", max_marks=5, awarded_marks=2, awarded_percentage=40,
        reason=f"Partial: {text}", feedback=f"You wrote {text}",
        contradictions_detected=[f"Student stated '{text}' which contradicts expected concept 'x'"],
        missing_concepts=["Contact address jane.doe@uni.edu is in the rubric"],
        present_concepts=["rubric concept"],
        supporting_citations=[EvidenceCitation(
            document_id="d", document_title="Book", snippet="textbook jane.doe@uni.edu", similarity_score=0.9)],
    )


def test_redact_grading_response_covers_every_student_text_field():
    crit = _criterion(PII)
    res = GradingResponse(
        student_text=PII, assessment_id="a", assessment_title="T", total_score=2, max_score=5, percentage=40,
        criterion_breakdown=[crit], overall_feedback=f"Overall: {PII}", requires_teacher_review=True,
        review_reasons=[f"Check {PII}"], citations=[], provenance={},
        question_results=[QuestionGradingResult(
            question_id="q1", question_order=1, question_text="Q", student_answer_slice=PII,
            awarded_marks=2, max_marks=5, criterion_breakdown=[_criterion(PII)],
            review_reasons=[PII], feedback=PII, question_feedback=PII,
        )],
    )
    redact_grading_response(res)

    qr = res.question_results[0]
    student_fields = [
        res.student_text, res.overall_feedback, *res.review_reasons,
        qr.student_answer_slice, qr.feedback, qr.question_feedback, *qr.review_reasons,
    ]
    for c in (res.criterion_breakdown[0], qr.criterion_breakdown[0]):
        student_fields += [c.reason, c.feedback, *c.contradictions_detected]
        # Rubric concepts and textbook citations are not the student's words
        assert c.missing_concepts == ["Contact address jane.doe@uni.edu is in the rubric"]
        assert c.supporting_citations[0].snippet == "textbook jane.doe@uni.edu"
    for value in student_fields:
        assert "jane.doe@uni.edu" not in value and "21BCE1234" not in value, value
        assert "[REDACTED_EMAIL]" in value


def test_graded_text_is_stored_and_returned_redacted_with_unchanged_marks():
    created = client.post("/assessments", json={
        "title": "PII quiz",
        "question": "What is a hash function?",
        "model_answer": "A hash function maps data of any size to a fixed-size digest.",
        "total_marks": 5.0,
        "doc_scope": "ALL",
        "criteria": [{"name": "Mapping", "description": "Maps data of any size to a fixed-size digest.", "max_marks": 5.0}],
    })
    assert created.status_code == 201, created.text
    assessment = AssessmentResponse.model_validate(created.json())
    answer = "A hash function maps data of any size to a fixed-size digest. " + PII

    res = client.post("/grading/grade-text", json={
        "assessment_id": assessment.id, "student_text": answer, "feedback_mode": "none",
    })
    assert res.status_code == 200, res.text
    body = res.json()
    assert "jane.doe@uni.edu" not in body["student_text"] and "[REDACTED_EMAIL]" in body["student_text"]
    assert body["student_text"].startswith("A hash function maps data of any size")

    with get_db() as conn:
        stored = conn.execute("SELECT student_text, criterion_results FROM grading_records WHERE id = ?",
                              (body["id"],)).fetchone()
    for column in stored:
        assert "jane.doe@uni.edu" not in column and "21BCE1234" not in column
    assert client.get(f"/grading/records/{body['id']}").json()["student_text"] == body["student_text"]

    # Grading saw the original text: same marks as grading it directly
    direct = GradingEngine.grade_submission(assessment=assessment, student_text=answer, feedback_mode="none")
    assert body["total_score"] == direct.total_score
    assert [c["awarded_marks"] for c in body["criterion_breakdown"]] == [c.awarded_marks for c in direct.criterion_breakdown]


def test_llm_prompt_has_no_personal_details():
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "response": "Explain how the digest has a fixed size regardless of input.",
        "prompt_eval_count": 100, "eval_count": 12,
    }
    mock_client = MagicMock()
    mock_client.post.return_value = mock_resp
    answer = "A hash function maps data to a digest. " + PII

    with patch.object(LLMFeedbackService, "get_client", return_value=mock_client):
        LLMFeedbackService.generate_criterion_feedback(
            question="What is a hash function?",
            criterion_name="Mapping",
            criterion_description="Maps data of any size to a fixed-size digest.",
            awarded_marks=2.0,
            max_marks=5.0,
            student_text=answer,
            contradictions=[f"Student stated '{answer[:80]}...' which contradicts expected concept 'fixed size'"],
            missing_concepts=["Maps data of any size to a fixed-size digest."],
            citations=[],
            present_concepts=[],
            feedback_mode="llm",
        )

    assert mock_client.post.called, "the LLM should have been asked for feedback"
    prompt = mock_client.post.call_args.kwargs["json"]["prompt"]
    assert "A hash function maps data to a digest." in prompt
    for secret in ("jane.doe@uni.edu", "555-123-4567", "21BCE1234", "123-45-6789"):
        assert secret not in prompt
    assert "[REDACTED_EMAIL]" in prompt


@pytest.mark.parametrize("text", [
    "2^32 = 4294967296 addresses",
    "The checksum was 123 456 7890.",
    "ISBN 0306406152 is cited in the bibliography.",
    "The number 4294967296 is 2^32.",
    "Timestamp 2023-01-15 10:30:45 in the log.",
    "IP 192.168.100.200 is in the subnet.",
])
def test_values_in_answers_are_not_taken_for_phone_numbers(text):
    assert Preprocessor.redact_student_pii(text) == text


@pytest.mark.parametrize("text,secret", [
    ("Reach me on +91 98765 43210.", "98765 43210"),
    ("Office: +44 20 7946 0958", "7946 0958"),
    ("Call (555) 123-4567 today", "123-4567"),
    ("Desk 555-123-4567", "555-123-4567"),
    ("Desk 555.123.4567", "555.123.4567"),
    ("Mobile: 98765 43210", "98765 43210"),
    ("Phone 9876543210.", "9876543210"),
])
def test_phone_numbers_in_answers_are_redacted(text, secret):
    out = Preprocessor.redact_student_pii(text)
    assert secret not in out and "[REDACTED_PHONE]" in out
    assert Preprocessor.redact_student_pii(out) == out
