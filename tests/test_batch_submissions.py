"""
Batch grading of student submissions: selected / all eligible submissions graded from
their stored files, and ZIP uploads whose files are named after submission IDs.
The grading engine is replaced by a fast stand-in; extraction of the files is real.
"""
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app
from backend.app.services.batch_manager import BatchManager
from backend.app.services.grading import GradingEngine
from submission_helpers import (
    fake_grader, make_user, new_id, records_for, single_question_assessment,
    submission_row, submit_file, submit_text, wait_for_batch,
)

client = TestClient(app)
GOOD = "A hash function maps data of any size to a fixed-size value; collisions happen when two inputs share a value."
CORRUPT_PDF = b"%PDF-1.4\nthis is not really a pdf at all"


@pytest.fixture
def fast_engine(monkeypatch):
    monkeypatch.setattr(GradingEngine, "grade_submission", fake_grader(0.5))


def _three_students(assessment_id):
    s1 = submit_text(client, make_user("stu-1", "student", "Asha"), assessment_id, GOOD)
    s2 = submit_text(client, make_user("stu-2", "student", "Bilal"), assessment_id, GOOD + " Extra.")
    s3 = submit_file(client, make_user("stu-3", "student", "Chen"), assessment_id, "c.pdf", CORRUPT_PDF)
    return s1, s2, s3


def test_all_eligible_batch_isolates_a_corrupt_pdf_and_retries_it(fast_engine):
    a = single_question_assessment(client)
    s1, s2, s3 = _three_students(a["id"])

    res = client.post("/grading/submissions/batch-grade", json={"assessment_id": a["id"], "all_eligible": True})
    assert res.status_code == 202, res.text
    job = wait_for_batch(res.json()["batch_id"])
    assert (job.status, job.total_files, job.completed, job.failed, job.pending) == ("completed", 3, 2, 1, 0)

    by_sub = {r.submission_id: r for r in job.results}
    assert by_sub[s1].status == "completed" and by_sub[s1].student_name == "Asha"
    assert by_sub[s3].status == "failed" and "extraction failed" in by_sub[s3].error_message.lower()
    # One record per student, each linked to its own submission and student
    for sid, student in ((s1, "stu-1"), (s2, "stu-2")):
        rows = records_for(sid)
        assert len(rows) == 1 and rows[0]["student_id"] == student and rows[0]["id"] == by_sub[sid].grading_record_id
        assert submission_row(sid)["submission_status"] == "graded"
    assert submission_row(s3)["submission_status"] == "extraction_failed" and records_for(s3) == []

    # Nothing left to grade except the failed one
    again = client.post("/grading/submissions/batch-grade", json={"assessment_id": a["id"], "all_eligible": True}).json()
    assert again["total_files"] == 1
    wait_for_batch(again["batch_id"])

    # The student's file is fixed on the server; retrying the batch's failures grades it
    with get_db() as conn:
        path = conn.execute("SELECT file_reference FROM submissions WHERE id = ?", (s3,)).fetchone()[0]
    import fitz
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), GOOD)
    doc.save(path)
    retried = client.post(f"/grading/batch/{job.batch_id}/retry-failed")
    assert retried.status_code == 200, retried.text
    job = wait_for_batch(job.batch_id)
    assert (job.completed, job.failed) == (3, 0)
    assert len(records_for(s3)) == 1
    assert client.post(f"/grading/batch/{job.batch_id}/retry-failed").status_code == 409

    csv = client.get(f"/grading/batch/{job.batch_id}/csv").text
    assert "Asha" in csv and s1 in csv


def test_queued_submissions_are_not_graded_twice(fast_engine, monkeypatch):
    queued = []
    monkeypatch.setattr(BatchManager, "_enqueue", classmethod(lambda cls, batch_id: queued.append(batch_id)))
    a = single_question_assessment(client)
    s1, s2, _ = _three_students(a["id"])

    first = client.post("/grading/submissions/batch-grade", json={"assessment_id": a["id"], "submission_ids": [s1, s2]}).json()
    assert first["pending"] == 2 and submission_row(s1)["submission_status"] == "queued"
    second = client.post("/grading/submissions/batch-grade", json={"assessment_id": a["id"], "submission_ids": [s1]}).json()
    assert second["pending"] == 0 and second["skipped"] == 1
    assert "already being graded" in second["results"][0]["error_message"]
    # The individual Grade button refuses a queued submission too
    assert client.post(f"/grading/submissions/{s1}/grade", json={}).status_code == 409

    # Ids from another assessment are refused outright
    other = single_question_assessment(client, title="Other")
    foreign = submit_text(client, make_user("stu-9", "student", "Zed"), other["id"], GOOD)
    bad = client.post("/grading/submissions/batch-grade", json={"assessment_id": a["id"], "submission_ids": [foreign]})
    assert bad.status_code == 400

    # When the batch ends, its submissions are no longer queued
    BatchManager._finish_job(first["batch_id"], "failed", "stopped")
    assert submission_row(s1)["submission_status"] == "submitted"


def _zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def test_zip_files_are_mapped_to_submissions_by_id(fast_engine):
    a = single_question_assessment(client)
    s1, s2, s3 = _three_students(a["id"])
    other = single_question_assessment(client, title="Other")
    foreign = submit_text(client, make_user("stu-9", "student", "Zed"), other["id"], GOOD)
    unknown = new_id()

    archive = _zip([
        (f"{s1}.txt", "Scanned copy of Asha: " + GOOD),         # mapped
        (f"{s2}.pdf", CORRUPT_PDF),                              # mapped, corrupted
        (f"copies/{s1}.txt", "A second copy for Asha"),          # same submission again
        (f"{s3.upper()}.txt", "Scanned copy of Asha: " + GOOD),  # identical content to the first
        ("Asha_answers.txt", GOOD),                              # name is not a submission id: unlinked
        (f"{unknown}.txt", GOOD),                                # unknown id: unlinked
        (f"{foreign}.txt", GOOD),                                # another assessment's submission: unlinked
        ("photo.png", b"\x89PNG not an answer"),                 # unsupported
        ("__MACOSX/._x.txt", "junk"),                            # ignored system file
    ])
    res = client.post("/grading/batch-zip", data={"assessment_id": a["id"]},
                      files={"file": ("answers.zip", archive, "application/zip")})
    assert res.status_code == 202, res.text
    job = wait_for_batch(res.json()["batch_id"])
    by_name = {r.filename: r for r in job.results}
    assert job.total_files == 8

    assert by_name[f"{s1}.txt"].status == "completed" and by_name[f"{s1}.txt"].submission_id == s1
    assert by_name[f"{s2}.pdf"].status == "failed"
    assert "Duplicate:" in by_name[f"{s1}_1.txt"].error_message
    assert "Duplicate content" in by_name[f"{s3.upper()}.txt"].error_message
    # Files that are not this assessment's submissions are graded unlinked, as before
    for unlinked in ("Asha_answers.txt", f"{unknown}.txt", f"{foreign}.txt"):
        assert by_name[unlinked].status == "completed", by_name[unlinked]
        assert by_name[unlinked].submission_id is None
    assert "Unsupported" in by_name["photo.png"].error_message

    # The graded file's text was the teacher's upload; it is linked to Asha's submission
    rows = records_for(s1)
    assert len(rows) == 1 and rows[0]["student_id"] == "stu-1" and "Scanned copy" in rows[0]["student_text"]
    assert records_for(foreign) == [] and submission_row(foreign)["submission_status"] == "submitted"
    assert submission_row(s2)["submission_status"] == "extraction_failed"
    # Duplicates never touched the other submission
    assert records_for(s3) == [] and submission_row(s3)["submission_status"] == "submitted"


def test_zip_with_path_traversal_is_rejected(fast_engine):
    a = single_question_assessment(client)
    res = client.post("/grading/batch-zip", data={"assessment_id": a["id"]},
                      files={"file": ("evil.zip", _zip([("../../evil.txt", "x")]), "application/zip")})
    assert res.status_code == 400 and "traversal" in res.json()["detail"].lower()


def test_teacher_cannot_batch_another_teachers_assessment(fast_engine):
    from submission_helpers import acting_as
    a = single_question_assessment(client)
    intruder = make_user("teacher-2", "teacher", "Other Teacher")
    with acting_as(intruder):
        res = client.post("/grading/submissions/batch-grade", json={"assessment_id": a["id"], "all_eligible": True})
        assert res.status_code == 404
        res = client.post("/grading/batch-zip", data={"assessment_id": a["id"]},
                          files={"file": ("a.zip", _zip([("x.txt", "y")]), "application/zip")})
        assert res.status_code == 404
