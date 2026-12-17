"""
Batch jobs are stored in SQLite: status, results and CSV export survive a restart,
unfinished batches resume, and batches run one at a time (queue_position).
These tests never run the grading models: the worker is either kept from starting
or given files that no longer exist.
"""
import pytest
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.database import get_db
from backend.app.models import BatchItemResult
from backend.app.routers.assessments import _fetch_assessment_by_id
from backend.app.services.batch_manager import BatchManager

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_batches():
    with get_db() as conn:
        conn.execute("DELETE FROM batch_items")
        conn.execute("DELETE FROM batch_jobs")
    yield
    with get_db() as conn:
        conn.execute("DELETE FROM batch_items")
        conn.execute("DELETE FROM batch_jobs")


@pytest.fixture
def no_worker(monkeypatch):
    queued = []
    monkeypatch.setattr(BatchManager, "_enqueue", classmethod(lambda cls, batch_id: queued.append(batch_id)))
    return queued


def _assessment():
    res = client.post("/assessments", json={
        "title": "Batch Persistence Assessment",
        "question": "Define hash function.",
        "model_answer": "A hash function maps data to a fixed-size string.",
        "total_marks": 5.0,
        "doc_scope": "ALL",
        "criteria": [{"name": "Mapping", "description": "Maps data to fixed-size string.", "max_marks": 5.0}],
    })
    assert res.status_code == 201, res.text
    return _fetch_assessment_by_id(res.json()["id"])


def _files(tmp_path, names):
    return [(n, str(tmp_path / n)) for n in names]


def test_job_is_stored_and_queued_jobs_report_position(tmp_path, no_worker):
    a = _assessment()
    first = BatchManager.start_batch_job(a, _files(tmp_path, ["a.txt", "b.txt"]), str(tmp_path), "none", owner_id="test-teacher")
    second = BatchManager.start_batch_job(a, _files(tmp_path, ["c.txt"]), str(tmp_path), "none", owner_id="test-teacher")

    assert first.status == "processing" and first.total_files == 2 and first.results == []
    assert first.queue_position == 0
    assert second.queue_position == 1
    assert no_worker == [first.batch_id, second.batch_id]

    res = client.get(f"/grading/batch/{second.batch_id}")
    assert res.status_code == 200
    assert res.json()["queue_position"] == 1


def test_results_survive_restart_and_unfinished_batches_resume(tmp_path, no_worker):
    a = _assessment()
    job = BatchManager.start_batch_job(a, _files(tmp_path, ["a.txt", "b.txt"]), str(tmp_path), "none", owner_id="test-teacher")
    BatchManager._finish_item(job.batch_id, 0, BatchItemResult(
        filename="a.txt", status="completed", total_score=4.0, max_score=5.0, percentage=80.0
    ))

    # Nothing about the job is held in memory: a fresh lookup reads it back from SQLite
    restored = client.get(f"/grading/batch/{job.batch_id}").json()
    assert restored["completed"] == 1 and restored["total_files"] == 2
    assert restored["results"][0]["filename"] == "a.txt"
    assert restored["results"][0]["total_score"] == 4.0

    no_worker.clear()
    assert BatchManager.resume_unfinished_batches() == 1
    assert no_worker == [job.batch_id]


def test_worker_marks_missing_files_failed_and_csv_still_exports(tmp_path, no_worker):
    a = _assessment()
    job = BatchManager.start_batch_job(a, _files(tmp_path, ["gone1.txt", "gone2.txt"]), str(tmp_path / "x"), "none", owner_id="test-teacher")

    BatchManager.process_batch_worker(job.batch_id)

    done = client.get(f"/grading/batch/{job.batch_id}").json()
    assert done["status"] == "completed"
    assert done["failed"] == 2
    assert all("no longer available" in r["error_message"] for r in done["results"])
    assert done["total_duration_s"] is not None

    csv_res = client.get(f"/grading/batch/{job.batch_id}/csv")
    assert csv_res.status_code == 200
    assert "gone1.txt" in csv_res.text and "gone2.txt" in csv_res.text


def test_batch_fails_cleanly_if_assessment_was_deleted(tmp_path, no_worker):
    a = _assessment()
    job = BatchManager.start_batch_job(a, _files(tmp_path, ["a.txt"]), str(tmp_path), "none", owner_id="test-teacher")
    assert client.delete(f"/assessments/{a.id}").status_code == 200

    BatchManager.process_batch_worker(job.batch_id)

    with get_db() as conn:
        row = conn.execute("SELECT status, error_message FROM batch_jobs WHERE batch_id = ?", (job.batch_id,)).fetchone()
    assert row["status"] == "failed"
    assert "no longer exists" in row["error_message"]


def test_list_batches_newest_first_without_results(tmp_path, no_worker):
    a = _assessment()
    older = BatchManager.start_batch_job(a, _files(tmp_path, ["a.txt"]), str(tmp_path), "none", owner_id="test-teacher")
    newer = BatchManager.start_batch_job(a, _files(tmp_path, ["b.txt"]), str(tmp_path), "none", owner_id="test-teacher")

    batches = client.get("/grading/batches?limit=5").json()["batches"]
    assert [b["batch_id"] for b in batches] == [newer.batch_id, older.batch_id]
    assert all(b["results"] == [] for b in batches)


def test_unknown_batch_returns_404():
    assert client.get("/grading/batch/does-not-exist").status_code == 404
    assert client.get("/grading/batch/does-not-exist/csv").status_code == 404


def _fake_grading(monkeypatch):
    from backend.app.models import GradingResponse
    from backend.app.services.grading import GradingEngine

    def grade(**kw):
        a = kw["assessment"]
        return GradingResponse(
            assessment_id=a.id, assessment_title=a.title, total_score=4.0, max_score=5.0, percentage=80.0,
            criterion_breakdown=[], overall_feedback="", requires_teacher_review=False, review_reasons=[],
            citations=[], provenance={},
        )
    monkeypatch.setattr(GradingEngine, "grade_submission", staticmethod(grade))


def _records_for(assessment_id):
    with get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM grading_records WHERE assessment_id = ?", (assessment_id,)).fetchone()[0]


def test_record_and_item_status_are_saved_together(tmp_path, no_worker, monkeypatch):
    """A crash between saving the grading record and marking the item done used to leave the
    item pending, so resuming graded it again and saved a second record."""
    _fake_grading(monkeypatch)
    a = _assessment()
    (tmp_path / "a.txt").write_text("A hash function maps data to a fixed-size string.", encoding="utf-8")
    job = BatchManager.start_batch_job(a, _files(tmp_path, ["a.txt"]), str(tmp_path / "x"), "none", owner_id="test-teacher")

    original = BatchManager._finish_item.__func__

    def crash_when_completing(cls, batch_id, seq, item, conn=None):
        if item.status == "completed":
            raise KeyboardInterrupt("simulated restart before the item is marked done")
        return original(cls, batch_id, seq, item, conn)

    monkeypatch.setattr(BatchManager, "_finish_item", classmethod(crash_when_completing))
    with pytest.raises(KeyboardInterrupt):
        BatchManager.process_batch_worker(job.batch_id)
    # Neither write survived: the item is still pending and no record was saved
    assert _records_for(a.id) == 0
    with get_db() as conn:
        assert conn.execute("SELECT status FROM batch_items WHERE batch_id = ?", (job.batch_id,)).fetchone()[0] == "pending"

    monkeypatch.setattr(BatchManager, "_finish_item", classmethod(original))
    BatchManager.process_batch_worker(job.batch_id)
    assert _records_for(a.id) == 1
    assert client.get(f"/grading/batch/{job.batch_id}").json()["completed"] == 1
