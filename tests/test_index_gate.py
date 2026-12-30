"""Grading and the swap of a re-indexed document never overlap (services/index_gate.py)."""
import io
import threading
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app
from backend.app.services import document_indexer
from backend.app.services.batch_manager import BatchManager
from backend.app.services.bm25_index import BM25Service
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.retriever import HybridRetriever
from backend.app.services.vector_store import VectorStore

client = TestClient(app)

NEW = "A collision occurs when two different keys give the same bucket."
OLD = "OLDTEXT acollisionoccurs when two different keys give the same bucket."
CRIT = "Defines a hash collision as two different keys giving the same bucket."


def _upload(text, title):
    r = client.post("/documents/upload", files={"file": (f"{title}.txt", io.BytesIO(text.encode()), "text/plain")},
                    data={"title": title, "doc_type": "textbook"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.fixture
def outdated():
    """An outdated document next to another one, and a one-criterion assessment about it."""
    _upload("Paging divides memory into fixed frames.", "other")
    doc_id = _upload(NEW, "hashing")
    with get_db() as conn:
        conn.execute("UPDATE documents SET extraction_version = 1 WHERE id = ?", (doc_id,))
        conn.execute("UPDATE document_chunks SET text = ? WHERE document_id = ?", (OLD, doc_id))
    VectorStore.get_collection().update(ids=[f"{doc_id}_0"], documents=[OLD])
    BM25Service.rebuild_from_db()
    HybridRetriever.clear_cache()
    assessment = client.post("/assessments", json={
        "title": "q", "question": "What is a hash collision?", "model_answer": CRIT, "total_marks": 2, "doc_scope": "ALL",
        "criteria": [{"name": "Definition", "description": CRIT, "max_marks": 2}]})
    return doc_id, assessment.json()["id"]


def _grade(aid):
    """Grades one answer and returns the evidence it cites."""
    r = client.post("/grading/grade-text", json={
        "assessment_id": aid, "student_text": "Two different keys give the same bucket.", "feedback_mode": "none"})
    assert r.status_code == 200, r.text
    return " | ".join(c["snippet"] for c in r.json()["citations"])


def _batch(aid):
    """Sends a ZIP with one answer and returns the batch id."""
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as z:
        z.writestr("s1.txt", "Two different keys give the same bucket.")
    r = client.post("/grading/batch-zip", data={"assessment_id": aid, "feedback_mode": "none"},
                    files={"file": ("a.zip", zipped.getvalue(), "application/zip")})
    return r.json()["batch_id"]


def _finished(batch_id):
    deadline = time.time() + 30
    while not BatchManager.is_idle() and time.time() < deadline:
        time.sleep(0.05)
    return client.get(f"/grading/batch/{batch_id}").json()


def _thread(fn, *args):
    out = []
    t = threading.Thread(target=lambda: out.append(fn(*args)), daemon=True)
    t.start()
    return t, out


def _pause(monkeypatch, owner, name):
    """Makes owner.name stop on entry; returns (entered, release) events. Only the first call stops."""
    entered, release, real = threading.Event(), threading.Event(), getattr(owner, name)

    def paused(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, paused)
    return entered, release


def test_grading_started_during_a_swap_waits_and_uses_the_new_chunks(outdated, monkeypatch):
    doc_id, aid = outdated
    _grade(aid)  # loads the models, so only the swap can keep an answer waiting below
    HybridRetriever.clear_cache()
    reads, search = [], VectorStore.search
    monkeypatch.setattr(VectorStore, "search", lambda *a, **k: reads.append(1) or search(*a, **k))
    entered, release = _pause(monkeypatch, BM25Service, "add_document")  # Chroma and SQLite are already new
    swap, swapped = _thread(document_indexer.reindex_document, doc_id)
    assert entered.wait(30)
    single, result = _thread(_grade, aid)
    batch_id = _batch(aid)
    time.sleep(1)  # long enough for both to search, if nothing stopped them
    assert reads == [], "grading must not search a half-swapped index"
    assert single.is_alive() and client.get(f"/grading/batch/{batch_id}").json()["completed"] == 0
    release.set()
    swap.join(30)
    single.join(30)
    assert swapped == [True] and "OLDTEXT" not in result[0] and "A collision occurs" in result[0]
    done = _finished(batch_id)
    assert done["completed"] == 1 and "OLDTEXT" not in str(done)


def test_swap_waits_for_an_answer_without_holding_up_others(outdated, monkeypatch):
    doc_id, aid = outdated
    entered, release = _pause(monkeypatch, ModelsLoader, "rerank_passages")  # an answer stops in its retrieval
    first, first_result = _thread(_grade, aid)
    assert entered.wait(30)
    swap, swapped = _thread(document_indexer.reindex_document, doc_id)
    time.sleep(0.5)
    assert swap.is_alive(), "the swap must wait for the answer being graded"
    assert "OLDTEXT" in _grade(aid), "a waiting swap must not hold back other grading"
    other = _upload("Segmentation divides memory by meaning.", "third")
    assert client.delete(f"/documents/{other}").status_code == 200, "nor uploads and deletes"
    release.set()
    first.join(30)
    swap.join(30)
    assert "OLDTEXT" in first_result[0] and swapped == [True]
    assert "OLDTEXT" not in _grade(aid), "old evidence must not come back from the cache"


def test_swap_waits_for_a_whole_batch_not_only_for_one_answer(outdated, monkeypatch):
    doc_id, aid = outdated
    entered, release = _pause(monkeypatch, BatchManager, "_grade_file")  # the batch runs, but no answer is being graded
    batch_id = _batch(aid)
    assert entered.wait(30)
    swap, swapped = _thread(document_indexer.reindex_document, doc_id, lambda: None)  # its wait for batches is over
    swap.join(1)
    waited = swap.is_alive()
    release.set()
    swap.join(30)
    assert waited, "the swap must wait for the batch, or its next answers would read other chunks"
    assert swapped == [True] and "OLDTEXT" in str(_finished(batch_id)["results"])
