"""
Grading a student's stored submission from the teacher's Grade button
(POST /grading/submissions/{id}/grade), review, mark corrections and publication.

The first test runs the real RAG grading engine on the real Student A answer sheet PDF
against the real imported NLP assessment (3 questions, 60 marks). The others replace the
engine with a fast stand-in to test the workflow around it.
"""
from pathlib import Path

import fitz
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app
from backend.app.services.grading import GradingEngine
from submission_helpers import (
    TEACHER, acting_as, fake_grader, make_user, records_for, single_question_assessment,
    submission_row, submit_file, submit_text,
)

client = TestClient(app)
DOCS = Path(__file__).resolve().parent.parent / "Documents" / "test"


def _import_nlp_assessment():
    """Imports the assessment PDF through the existing parse + create endpoints."""
    pdf = (DOCS / "NLP_Comprehensive_Assessment.pdf").read_bytes()
    parsed = client.post("/assessments/parse-document",
                         files={"file": ("NLP_Comprehensive_Assessment.pdf", pdf, "application/pdf")})
    assert parsed.status_code == 200, parsed.text
    draft = parsed.json()
    assert len(draft["questions"]) == 3 and draft["total_marks"] == 60.0
    res = client.post("/assessments", json={
        "title": draft["title"], "total_marks": draft["total_marks"], "doc_scope": "ALL",
        "questions": draft["questions"],
    })
    assert res.status_code == 201, res.text
    return res.json()


def _blank_pdf() -> bytes:
    """A PDF with a drawing and no text layer, like a scanned page."""
    doc = fitz.open()
    page = doc.new_page()
    page.draw_rect(fitz.Rect(50, 50, 300, 300), color=(0, 0, 0), fill=(0.6, 0.6, 0.6))
    return doc.tobytes()


def test_teacher_grades_student_pdf_end_to_end():
    assessment = _import_nlp_assessment()
    student = make_user("student-a", "student", "Student A")
    pdf = (DOCS / "NLP_StudentBatch" / "Student_A_Complete_Marked.pdf").read_bytes()
    sid = submit_file(client, student, assessment["id"], "Student_A_Complete_Marked.pdf", pdf)
    assert submission_row(sid)["submission_status"] == "submitted"

    # The teacher sees the submission (no stored file path) and grades it with one request
    listed = client.get("/grading/submissions", params={"assessment_id": assessment["id"]}).json()["submissions"]
    assert [s["id"] for s in listed] == [sid]
    assert "file_reference" not in listed[0] and listed[0]["file_type"] == "PDF"
    assert listed[0]["student_name"] == "Student A"

    res = client.post(f"/grading/submissions/{sid}/grade", json={})
    assert res.status_code == 200, res.text
    result = res.json()

    # Question-wise, bounded, and adding up
    assert result["max_score"] == 60.0
    qrs = result["question_results"]
    assert [q["question_order"] for q in qrs] == [1, 2, 3]
    for q in qrs:
        assert q["max_marks"] == 20.0
        assert 0.0 <= q["awarded_marks"] <= 20.0
        assert len(q["criterion_breakdown"]) == 3
        assert q["student_answer_slice"].strip(), "each question's answer was found in the PDF"
        for c in q["criterion_breakdown"]:
            assert 0.0 <= c["awarded_marks"] <= c["max_marks"]
        assert abs(sum(c["awarded_marks"] for c in q["criterion_breakdown"]) - q["awarded_marks"]) <= 0.05
    assert abs(sum(q["awarded_marks"] for q in qrs) - result["total_score"]) <= 0.05
    assert result["total_score"] > 0, "a complete, on-topic answer sheet earns marks"
    assert result["submission_id"] == sid and result["evaluation_status"] == "draft"

    # Saved, linked to the submission, and the submission is graded (not yet published)
    rows = records_for(sid)
    assert len(rows) == 1 and rows[0]["id"] == result["id"] and rows[0]["student_id"] == "student-a"
    assert submission_row(sid)["submission_status"] == "graded"
    stored = client.get(f"/grading/records/{result['id']}").json()
    assert stored["total_score"] == result["total_score"]

    # The student sees no marks before publication
    with acting_as(student):
        mine = client.get("/grading/submissions").json()["submissions"][0]
        assert mine["submission_status"] == "under_review"
        assert mine["total_score"] is None and mine["percentage"] is None and mine["grading_record_id"] is None
        assert client.get(f"/grading/records/{result['id']}").status_code == 404
        assert client.get("/grading/records/summary").json()["total"] == 0

    # Publish: the student now sees the result and feedback
    assert client.post(f"/grading/records/{result['id']}/publish").status_code == 200
    assert submission_row(sid)["submission_status"] == "published"
    with acting_as(student):
        mine = client.get("/grading/submissions").json()["submissions"][0]
        assert mine["submission_status"] == "published" and mine["total_score"] == result["total_score"]
        seen = client.get(f"/grading/records/{result['id']}")
        assert seen.status_code == 200 and len(seen.json()["question_results"]) == 3

    # A published result is locked until unpublished
    again = client.post(f"/grading/submissions/{sid}/grade", json={})
    assert again.status_code == 409 and "unpublish" in again.json()["detail"].lower()
    assert client.post(f"/grading/records/{result['id']}/unpublish").status_code == 200
    with acting_as(student):
        assert client.get(f"/grading/records/{result['id']}").status_code == 404
    assert submission_row(sid)["submission_status"] == "graded"


def test_regrade_replaces_draft_and_teacher_corrects_marks(monkeypatch):
    monkeypatch.setattr(GradingEngine, "grade_submission", fake_grader(0.5))
    a = single_question_assessment(client, marks=10.0)
    student = make_user("student-b", "student", "Student B")
    sid = submit_text(client, student, a["id"], "A hash function maps input to a fixed-size value.")

    first = client.post(f"/grading/submissions/{sid}/grade", json={"feedback_mode": "none"}).json()
    second = client.post(f"/grading/submissions/{sid}/grade", json={"feedback_mode": "none"}).json()
    assert first["id"] != second["id"]
    rows = records_for(sid)
    assert [r["id"] for r in rows] == [second["id"]], "a re-grade replaces the draft instead of adding one"
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM evaluation_results WHERE submission_id = ?", (sid,)).fetchone()[0] == 1

    # A single-question result is stored question-wise as well
    qr = second["question_results"]
    assert len(qr) == 1 and qr[0]["max_marks"] == 10.0 and qr[0]["awarded_marks"] == 5.0

    # Mark corrections: bounded, recomputed, audited
    rid, qid = second["id"], qr[0]["question_id"]
    too_high = client.patch(f"/grading/records/{rid}/marks", json={"changes": [{"question_id": qid, "criterion_index": 0, "awarded_marks": 5.5}]})
    assert too_high.status_code == 400
    negative = client.patch(f"/grading/records/{rid}/marks", json={"changes": [{"question_id": qid, "criterion_index": 1, "awarded_marks": -1}]})
    assert negative.status_code == 400
    unknown = client.patch(f"/grading/records/{rid}/marks", json={"changes": [{"question_id": "nope", "criterion_index": 0, "awarded_marks": 1}]})
    assert unknown.status_code == 400

    ok = client.patch(f"/grading/records/{rid}/marks", json={
        "changes": [{"question_id": qid, "criterion_index": 0, "awarded_marks": 4.0}], "reason": "Clear definition"})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["total_score"] == 6.5 and body["percentage"] == 65.0
    assert body["question_results"][0]["awarded_marks"] == 6.5
    override = body["provenance"]["teacher_overrides"][0]
    assert override["old"] == 2.5 and override["new"] == 4.0 and override["by"] == TEACHER["user_id"]
    assert client.get(f"/grading/records/{rid}").json()["total_score"] == 6.5
    with get_db() as conn:
        assert conn.execute("SELECT total_marks FROM evaluation_results WHERE submission_id = ?", (sid,)).fetchone()[0] == 6.5
        assert conn.execute("SELECT COUNT(*) FROM security_audit_log WHERE event = 'grading.marks_changed'").fetchone()[0] == 1

    # Published marks are locked
    assert client.post(f"/grading/records/{rid}/publish").status_code == 200
    locked = client.patch(f"/grading/records/{rid}/marks", json={"changes": [{"question_id": qid, "criterion_index": 0, "awarded_marks": 1}]})
    assert locked.status_code == 409
    assert client.post(f"/grading/records/{rid}/publish").status_code == 409


def test_submission_being_graded_cannot_be_graded_again(monkeypatch):
    monkeypatch.setattr(GradingEngine, "grade_submission", fake_grader())
    a = single_question_assessment(client)
    sid = submit_text(client, make_user("student-c", "student", "Student C"), a["id"], "Hashing maps keys to values.")
    with get_db() as conn:
        conn.execute("UPDATE submissions SET submission_status = 'grading' WHERE id = ?", (sid,))
    res = client.post(f"/grading/submissions/{sid}/grade", json={})
    assert res.status_code == 409 and "already being evaluated" in res.json()["detail"]
    assert records_for(sid) == []


def test_scanned_pdf_is_reported_and_can_be_retried(monkeypatch):
    monkeypatch.setattr(GradingEngine, "grade_submission", fake_grader())
    a = single_question_assessment(client)
    sid = submit_file(client, make_user("student-d", "student", "Student D"), a["id"], "scan.pdf", _blank_pdf())

    res = client.post(f"/grading/submissions/{sid}/grade", json={})
    assert res.status_code == 422
    assert "ocr" in res.json()["detail"].lower()
    row = submission_row(sid)
    assert row["submission_status"] == "extraction_failed" and "OCR" in row["grading_error"]
    assert records_for(sid) == [], "no fake result is saved for an unreadable file"

    # A failed submission may be graded again (here: still unreadable, still no record)
    assert client.post(f"/grading/submissions/{sid}/grade", json={}).status_code == 422
    listed = client.get("/grading/submissions").json()["submissions"][0]
    assert listed["submission_status"] == "extraction_failed" and listed["grading_error"]


def test_corrupted_pdf_is_rejected_at_submission():
    a = single_question_assessment(client)
    student = make_user("student-e", "student", "Student E")
    with acting_as(student):
        res = client.post("/grading/submissions/file", data={"assessment_id": a["id"]},
                          files={"file": ("answer.pdf", b"not a pdf at all", "application/pdf")})
    assert res.status_code == 400 and "not a valid pdf" in res.json()["detail"].lower()


def test_invalid_engine_output_is_not_saved(monkeypatch):
    monkeypatch.setattr(GradingEngine, "grade_submission", fake_grader(overshoot=True))
    a = single_question_assessment(client)
    sid = submit_text(client, make_user("student-f", "student", "Student F"), a["id"], "Hashing maps keys to values.")
    res = client.post(f"/grading/submissions/{sid}/grade", json={})
    assert res.status_code == 500 and "failed validation" in res.json()["detail"]
    assert records_for(sid) == []
    assert submission_row(sid)["submission_status"] == "grading_failed"


def test_missing_answer_gets_zero_and_is_flagged(monkeypatch):
    monkeypatch.setattr(GradingEngine, "grade_submission", fake_grader(0.5, missing=(3,)))
    res = client.post("/assessments", json={
        "title": "Two-part", "total_marks": 30.0, "doc_scope": "ALL",
        "questions": [
            {"question_text": f"Question {n}", "model_answer": f"Answer {n}", "max_marks": 10.0,
             "criteria": [{"name": f"C{n}", "description": f"Concept {n}", "max_marks": 10.0}]}
            for n in (1, 2, 3)
        ],
    })
    a = res.json()
    sid = submit_text(client, make_user("student-g", "student", "Student G"), a["id"], "Question 1: x. Question 2: y.")
    result = client.post(f"/grading/submissions/{sid}/grade", json={}).json()
    q3 = result["question_results"][2]
    assert q3["awarded_marks"] == 0.0 and q3["requires_teacher_review"]
    assert any("Question 3: no answer" in r for r in result["review_reasons"])
    assert result["requires_teacher_review"] is True
    assert result["total_score"] == 10.0


def test_deleting_a_record_makes_the_submission_gradable_again(monkeypatch):
    monkeypatch.setattr(GradingEngine, "grade_submission", fake_grader())
    a = single_question_assessment(client)
    sid = submit_text(client, make_user("student-h", "student", "Student H"), a["id"], "Hashing maps keys.")
    rid = client.post(f"/grading/submissions/{sid}/grade", json={}).json()["id"]
    assert client.delete(f"/grading/records/{rid}").status_code == 200
    assert submission_row(sid)["submission_status"] == "submitted"
    assert client.post(f"/grading/submissions/{sid}/grade", json={}).status_code == 200


def test_student_cannot_use_ad_hoc_grading():
    a = single_question_assessment(client)
    student = make_user("student-i", "student", "Student I")
    with acting_as(student):
        assert client.post("/grading/grade-text", json={"assessment_id": a["id"], "student_text": "x"}).status_code == 403
        assert client.post("/grading/grade-file", data={"assessment_id": a["id"]},
                           files={"file": ("a.txt", b"x", "text/plain")}).status_code == 403
