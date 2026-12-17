"""
Paged grading history: GET /grading/records/summary, GET /grading/records/{id}, and
the optional limit/offset on GET /grading/records.
"""
import json

from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app

client = TestClient(app)


def _create_assessment(title):
    res = client.post("/assessments", json={
        "title": title,
        "question": "Define hash function.",
        "model_answer": "A hash function maps data to a fixed-size string.",
        "total_marks": 5.0,
        "doc_scope": "ALL",
        "criteria": [{"name": "Mapping", "description": "Maps data to fixed-size string.", "max_marks": 5.0}],
    })
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _insert_records(assessment_id, title, count, start=0):
    """Inserts records whose created_at increases with their number (n = start .. start+count-1)."""
    with get_db() as conn:
        for n in range(start, start + count):
            conn.execute(
                """INSERT INTO grading_records (
                    id, assessment_id, assessment_title, submission_type, submission_filename,
                    student_text, total_score, max_score, percentage, requires_teacher_review,
                    review_reasons, criterion_results, evidence_citations, provenance, created_at, owner_id
                ) VALUES (?, ?, ?, 'file', ?, ?, ?, 5.0, ?, ?, '[]', '[]', '[]', ?, ?, 'test-teacher')""",
                (
                    f"rec-{n:03d}", assessment_id, title, f"student_{n:03d}.txt",
                    f"answer {n}", n % 6, (n % 6) * 20.0, n % 2,
                    json.dumps({"n": n}), f"2026-12-01T10:{n // 60:02d}:{n % 60:02d}",
                ),
            )


def test_summary_pages_newest_first_without_heavy_fields():
    aid = _create_assessment("Paging A")
    _insert_records(aid, "Paging A", 30)

    first = client.get("/grading/records/summary", params={"limit": 10, "offset": 0})
    assert first.status_code == 200, first.text
    page = first.json()
    assert page["total"] == 30
    assert (page["limit"], page["offset"]) == (10, 0)
    assert [r["id"] for r in page["items"]] == [f"rec-{n:03d}" for n in range(29, 19, -1)]
    # The list view gets scores and metadata only
    assert "student_text" not in page["items"][0]
    assert "criterion_breakdown" not in page["items"][0]
    assert page["items"][0]["assessment_title"] == "Paging A"

    last = client.get("/grading/records/summary", params={"limit": 10, "offset": 25}).json()
    assert [r["id"] for r in last["items"]] == [f"rec-{n:03d}" for n in range(4, -1, -1)]

    past_end = client.get("/grading/records/summary", params={"limit": 10, "offset": 40}).json()
    assert past_end["items"] == [] and past_end["total"] == 30


def test_summary_filters_by_assessment():
    a = _create_assessment("Filter A")
    b = _create_assessment("Filter B")
    _insert_records(a, "Filter A", 3, start=0)
    _insert_records(b, "Filter B", 4, start=3)

    page = client.get("/grading/records/summary", params={"assessment_id": b}).json()
    assert page["total"] == 4
    assert {r["assessment_id"] for r in page["items"]} == {b}
    assert client.get("/grading/records/summary").json()["total"] == 7


def test_summary_rejects_out_of_range_paging():
    assert client.get("/grading/records/summary", params={"limit": 0}).status_code == 422
    assert client.get("/grading/records/summary", params={"limit": 201}).status_code == 422
    assert client.get("/grading/records/summary", params={"offset": -1}).status_code == 422


def test_single_record_returns_full_detail():
    aid = _create_assessment("Detail")
    _insert_records(aid, "Detail", 2)

    res = client.get("/grading/records/rec-001")
    assert res.status_code == 200, res.text
    rec = res.json()
    assert rec["id"] == "rec-001"
    assert rec["student_text"] == "answer 1"
    assert rec["provenance"] == {"n": 1}
    assert rec["assessment_title"] == "Detail"

    assert client.get("/grading/records/does-not-exist").status_code == 404


def test_full_list_unchanged_without_limit_and_paged_with_it():
    aid = _create_assessment("Full list")
    _insert_records(aid, "Full list", 12)

    everything = client.get("/grading/records")
    assert everything.status_code == 200
    assert len(everything.json()) == 12
    assert "X-Total-Count" not in everything.headers

    paged = client.get("/grading/records", params={"limit": 5, "offset": 5})
    assert [r["id"] for r in paged.json()] == [f"rec-{n:03d}" for n in range(6, 1, -1)]
    assert paged.headers["X-Total-Count"] == "12"


def test_record_of_deleted_assessment_still_listed_with_its_title():
    aid = _create_assessment("Soon deleted")
    _insert_records(aid, "Soon deleted", 1)
    assert client.delete(f"/assessments/{aid}").status_code in (200, 204)

    page = client.get("/grading/records/summary").json()
    assert page["total"] == 1
    assert page["items"][0]["assessment_title"] == "Soon deleted"
    assert page["items"][0]["assessment_id"] == ""
