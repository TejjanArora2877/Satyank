"""
Regression tests for the storage-consistency and persistence fixes:
  - deleted documents never come back on restart (SQLite is the source of truth)
  - failed or interrupted uploads leave no chunks that retrieval could use
  - deleting an assessment keeps its grading history (including the legacy-schema migration)
  - a grade that cannot be saved is reported as an error
  - the batched assessment list matches the per-assessment fetch
"""
import io
import os
import sqlite3
import uuid

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.config import settings
from backend.app.database import get_db, init_db
from backend.app.models import GradingResponse, CriterionGradingResult
from backend.app.routers import grading as grading_router
from backend.app.services.bm25_index import BM25Service
from backend.app.services.retriever import HybridRetriever
from backend.app.services.grading_records import GradingRecordSaveError
from backend.app.services.lru_cache import LRUCache
from backend.app.services.storage_reconciler import StorageReconciler
from backend.app.services.vector_store import VectorStore

client = TestClient(app)

DOC_TEXT = (
    "Memory-Based Learning stores labeled exemplar feature vectors in memory. "
    "When classifying new cases, it computes similarity distances against stored cases."
)


def _upload(title="Consistency Notes", text=DOC_TEXT):
    res = client.post(
        "/documents/upload",
        files={"file": ("notes.txt", io.BytesIO(text.encode("utf-8")), "text/plain")},
        data={"title": title, "doc_type": "lecture_notes"},
    )
    return res


def _simulate_restart():
    VectorStore.reset()
    BM25Service.reset()
    init_db()
    StorageReconciler.reconcile()


def _chunk_count(doc_id):
    with get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM document_chunks WHERE document_id = ?", (doc_id,)).fetchone()[0]


def _create_assessment(title="Retention Assessment"):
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


def _mock_response(aid, title):
    return GradingResponse(
        id=str(uuid.uuid4()),
        assessment_id=aid,
        assessment_title=title,
        total_score=4.0,
        max_score=5.0,
        percentage=80.0,
        requires_teacher_review=False,
        review_reasons=[],
        overall_feedback="Good",
        criterion_breakdown=[CriterionGradingResult(
            criterion_name="Mapping", max_marks=5.0, awarded_marks=4.0,
            awarded_percentage=80.0, reason="Mostly accurate", feedback="Good."
        )],
        citations=[],
        provenance={"test": True},
    )


def test_failed_index_delete_keeps_document_and_retry_succeeds(monkeypatch):
    res = _upload()
    assert res.status_code == 201, res.text
    doc_id = res.json()["id"]

    def failing_delete(document_id):
        raise RuntimeError("chroma unavailable")

    monkeypatch.setattr(VectorStore, "delete_document", failing_delete)
    res = client.delete(f"/documents/{doc_id}")
    assert res.status_code == 500
    # SQLite row is kept so the delete can be retried
    assert any(d["id"] == doc_id for d in client.get("/documents").json()["documents"])

    monkeypatch.undo()
    assert client.delete(f"/documents/{doc_id}").status_code == 200
    _simulate_restart()
    assert all(d["id"] != doc_id for d in client.get("/documents").json()["documents"])


def test_orphaned_chroma_chunks_are_removed_not_resurrected():
    keep = _upload(title="Kept Notes")
    assert keep.status_code == 201, keep.text
    kept_id = keep.json()["id"]

    # Chunks left in Chroma for a document that SQLite no longer has (e.g. crash mid-delete)
    orphan_id = str(uuid.uuid4())
    VectorStore.add_chunks(
        document_id=orphan_id,
        document_title="Deleted Textbook",
        chunks=[{"chunk_index": 0, "page_number": 1, "text": "Orphaned chunk text about hashing."}],
        embeddings=[[0.1] * 384],
    )
    assert orphan_id in VectorStore.get_document_ids()

    _simulate_restart()

    doc_ids = {d["id"] for d in client.get("/documents").json()["documents"]}
    assert orphan_id not in doc_ids, "Deleted document was resurrected from ChromaDB"
    assert kept_id in doc_ids
    assert orphan_id not in VectorStore.get_document_ids()
    assert kept_id in BM25Service.get_document_ids()


def test_failed_upload_leaves_no_chunks_or_file(monkeypatch):
    def failing_add(**kwargs):
        raise RuntimeError("vector store write failed")

    monkeypatch.setattr(VectorStore, "add_chunks", failing_add)
    HybridRetriever._cache["stale query"] = ["evidence cached while the upload was indexing"]
    res = _upload(title="Broken Upload")
    assert res.status_code == 500
    assert "stale query" not in HybridRetriever._cache

    with get_db() as conn:
        row = conn.execute("SELECT id, status, file_path FROM documents WHERE title = 'Broken Upload'").fetchone()
    assert row["status"] == "failed"
    assert _chunk_count(row["id"]) == 0
    assert not os.path.exists(row["file_path"])

    BM25Service.rebuild_from_db()
    assert row["id"] not in BM25Service.get_document_ids()


def test_bm25_rebuild_only_uses_ready_documents():
    with get_db() as conn:
        conn.execute("""
            INSERT INTO documents (id, title, doc_type, filename, file_path, file_size, status, created_at)
            VALUES ('failed-doc', 'Failed', 'textbook', 'f.txt', '', 0, 'failed', '2026-01-01T00:00:00+00:00')
        """)
        conn.execute("""
            INSERT INTO document_chunks (id, document_id, chunk_index, page_number, text, char_count)
            VALUES ('failed-doc_0', 'failed-doc', 0, 1, 'stale text from a failed upload', 31)
        """)
    BM25Service.rebuild_from_db()
    assert "failed-doc" not in BM25Service.get_document_ids()


def test_interrupted_upload_marked_failed_on_startup():
    with get_db() as conn:
        conn.execute("""
            INSERT INTO documents (id, title, doc_type, filename, file_path, file_size, status, created_at)
            VALUES ('stuck-doc', 'Stuck', 'textbook', 's.txt', '', 0, 'processing', '2026-01-01T00:00:00+00:00')
        """)
        conn.execute("""
            INSERT INTO document_chunks (id, document_id, chunk_index, page_number, text, char_count)
            VALUES ('stuck-doc_0', 'stuck-doc', 0, 1, 'partial text', 12)
        """)
    _simulate_restart()
    with get_db() as conn:
        row = conn.execute("SELECT status, error_message FROM documents WHERE id = 'stuck-doc'").fetchone()
    assert row["status"] == "failed"
    assert "interrupted" in row["error_message"].lower()
    assert _chunk_count("stuck-doc") == 0


def test_deleting_assessment_keeps_grading_records():
    aid = _create_assessment("Retention Assessment")
    rec = _mock_response(aid, "Retention Assessment")
    grading_router._save_grading_record(rec, "Student answer", "text", owner_id="test-teacher")

    assert client.delete(f"/assessments/{aid}").status_code == 200

    records = client.get("/grading/records").json()
    kept = next((r for r in records if r["id"] == rec.id), None)
    assert kept is not None, "Grading record was deleted together with its assessment"
    assert kept["assessment_title"] == "Retention Assessment"
    assert kept["total_score"] == 4.0


def test_legacy_cascade_schema_is_migrated_with_backup(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        PRAGMA foreign_keys = ON;
        CREATE TABLE assessments (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, question TEXT NOT NULL, model_answer TEXT NOT NULL,
            total_marks REAL NOT NULL, doc_scope TEXT NOT NULL DEFAULT 'ALL', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE grading_records (
            id TEXT PRIMARY KEY, assessment_id TEXT NOT NULL, submission_type TEXT NOT NULL, submission_filename TEXT,
            student_text TEXT NOT NULL, total_score REAL NOT NULL, max_score REAL NOT NULL, percentage REAL NOT NULL,
            requires_teacher_review INTEGER NOT NULL DEFAULT 0, review_reasons TEXT, criterion_results TEXT NOT NULL,
            evidence_citations TEXT NOT NULL, provenance TEXT NOT NULL, question_results TEXT, overall_feedback TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (assessment_id) REFERENCES assessments (id) ON DELETE CASCADE
        );
        INSERT INTO assessments VALUES ('a1', 'Legacy Quiz', 'Q?', 'A.', 5, 'ALL', '2026-01-01', '2026-01-01');
        INSERT INTO grading_records VALUES ('r1', 'a1', 'text', NULL, 'answer', 4, 5, 80, 0, '[]', '[]', '[]', '{}', NULL, '', '2026-01-01');
    """)
    conn.commit()
    conn.close()

    monkeypatch.setattr(settings, "SQLITE_DB_PATH", db_path)
    init_db()

    assert list(tmp_path.glob("legacy.pre-migration-v0.*.bak")), "No backup written before migration"
    with get_db() as conn:
        fks = conn.execute("PRAGMA foreign_key_list(grading_records)").fetchall()
        assert all(fk["on_delete"].upper() == "SET NULL" for fk in fks if fk["table"] == "assessments")
        conn.execute("DELETE FROM assessments WHERE id = 'a1'")
    with get_db() as conn:
        row = conn.execute("SELECT assessment_id, assessment_title, total_score FROM grading_records WHERE id = 'r1'").fetchone()
    assert row is not None
    assert row["assessment_id"] is None
    assert row["assessment_title"] == "Legacy Quiz"
    assert row["total_score"] == 4

    # Running init_db again is a no-op (no second migration or backup)
    init_db()
    assert len(list(tmp_path.glob("*.bak"))) == 1


def test_unsaved_grade_is_reported_as_error(monkeypatch):
    def failing_save(*args, **kwargs):
        raise GradingRecordSaveError("disk full")

    monkeypatch.setattr(grading_router, "_save_grading_record", failing_save)
    with pytest.raises(HTTPException) as exc:
        grading_router._save_or_raise(_mock_response("x", "X"), "answer", "text")
    assert exc.value.status_code == 500


def test_assessment_list_matches_individual_fetch():
    ids = [_create_assessment(f"List Check {i}") for i in range(3)]
    listed = {a["id"]: a for a in client.get("/assessments").json()["assessments"]}
    for aid in ids:
        assert listed[aid] == client.get(f"/assessments/{aid}").json()


def test_lru_cache_evicts_least_recently_used():
    cache = LRUCache(2)
    cache["a"] = 1
    cache["b"] = 2
    assert cache["a"] == 1  # "a" becomes most recently used
    cache["c"] = 3
    assert "b" not in cache and cache.get("b") is None
    assert list(cache) == ["a", "c"]
    cache.clear()
    assert len(cache) == 0
