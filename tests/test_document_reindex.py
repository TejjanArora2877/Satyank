"""
Re-indexing documents that were indexed by an older extraction (documents.extraction_version):
the new chunks replace the old ones in SQLite, Chroma and BM25 together, a failed re-index
leaves the old chunks searchable, and a document deleted meanwhile does not come back.
"""
import io
import os

from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.database import get_db
from backend.app.services import document_indexer
from backend.app.services.vector_store import VectorStore
from backend.app.services.bm25_index import BM25Service

client = TestClient(app)

DOC_TEXT = (
    "Hashing maps keys to fixed-size digests.\n\n"
    "A collision occurs when two different keys produce the same digest. "
    "Chaining stores colliding keys in a linked list at the same bucket. "
    "Open addressing probes other buckets until an empty one is found."
)


def _upload(text: str = DOC_TEXT, name: str = "hashing_notes.txt") -> str:
    r = client.post(
        "/documents/upload",
        files={"file": (name, io.BytesIO(text.encode("utf-8")), "text/plain")},
        data={"title": "Hashing Notes", "doc_type": "lecture_notes"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _doc(doc_id):
    with get_db() as conn:
        return conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()


def _chunk_texts(doc_id):
    with get_db() as conn:
        return [r["text"] for r in conn.execute(
            "SELECT text FROM document_chunks WHERE document_id = ? ORDER BY chunk_index", (doc_id,))]


def _chroma(doc_id):
    got = VectorStore.get_collection().get(where={"document_id": doc_id}, include=["documents"])
    return dict(zip(got["ids"], got["documents"]))


def _bm25_has(term: str) -> bool:
    """Whether any indexed chunk contains the term (search scores can be 0 in a one-chunk corpus)."""
    with get_db() as conn:
        return conn.execute(
            "SELECT 1 FROM bm25_terms t JOIN bm25_postings p ON p.term_id = t.term_id WHERE t.term = ?",
            (term.lower(),),
        ).fetchone() is not None


def _make_outdated(doc_id, old_text="OLDTEXT stale words from the previous extraction"):
    """Turns the document back into one indexed by extraction version 1 with different text."""
    chunk_id = f"{doc_id}_0"
    with get_db() as conn:
        conn.execute("UPDATE documents SET extraction_version = 1 WHERE id = ?", (doc_id,))
        conn.execute("UPDATE document_chunks SET text = ? WHERE id = ?", (old_text, chunk_id))
    VectorStore.get_collection().update(ids=[chunk_id], documents=[old_text])
    BM25Service.rebuild_from_db()


def _no_wait():
    pass


def test_upload_stores_current_extraction_version():
    doc_id = _upload()
    assert _doc(doc_id)["extraction_version"] == document_indexer.EXTRACTION_VERSION


def test_outdated_document_is_reindexed():
    doc_id = _upload()
    _make_outdated(doc_id)
    assert document_indexer.outdated_document_ids() == [doc_id]
    assert _bm25_has("OLDTEXT")

    assert document_indexer.reindex_document(doc_id, wait_for_idle=_no_wait) is True

    doc = _doc(doc_id)
    assert doc["extraction_version"] == document_indexer.EXTRACTION_VERSION
    texts = _chunk_texts(doc_id)
    assert not any("OLDTEXT" in t for t in texts)
    assert not any("OLDTEXT" in t for t in _chroma(doc_id).values())
    assert not _bm25_has("OLDTEXT")
    assert _bm25_has("collision")
    assert doc["total_chunks"] == len(texts)
    assert document_indexer.outdated_document_ids() == []


def test_reindex_removes_stale_chroma_ids_when_chunk_count_shrinks():
    doc_id = _upload()
    n = len(_chunk_texts(doc_id))
    VectorStore.add_chunks(
        doc_id, "Hashing Notes",
        [{"chunk_index": n + k, "text": f"extra stale chunk {k}", "page_number": None} for k in range(3)],
        [[0.0] * 384 for _ in range(3)],
    )
    _make_outdated(doc_id)

    assert document_indexer.reindex_document(doc_id, wait_for_idle=_no_wait) is True
    assert sorted(_chroma(doc_id)) == sorted(f"{doc_id}_{i}" for i in range(n))


def test_reindex_failure_keeps_old_chunks():
    doc_id = _upload()
    _make_outdated(doc_id)
    before = _chunk_texts(doc_id)
    os.remove(_doc(doc_id)["file_path"])

    assert document_indexer.reindex_document(doc_id, wait_for_idle=_no_wait) is False
    assert _doc(doc_id)["extraction_version"] == 1
    assert _chunk_texts(doc_id) == before
    assert _bm25_has("OLDTEXT")


def test_reindex_skips_document_deleted_during_build(monkeypatch):
    doc_id = _upload()
    _make_outdated(doc_id)
    real_build = document_indexer.build_index

    def build_then_delete(path):
        built = real_build(path)
        assert client.delete(f"/documents/{doc_id}").status_code == 200
        return built

    monkeypatch.setattr(document_indexer, "build_index", build_then_delete)
    assert document_indexer.reindex_document(doc_id, wait_for_idle=_no_wait) is False
    assert _doc(doc_id) is None
    assert _chunk_texts(doc_id) == []
    assert _chroma(doc_id) == {}
    assert doc_id not in BM25Service.get_document_ids()


def test_reindex_waits_for_batches_before_each_swap():
    a, b = _upload(), _upload(name="second.txt")
    _make_outdated(a)
    _make_outdated(b)
    calls = []
    assert document_indexer.reindex_outdated_documents(wait_for_idle=lambda: calls.append(1)) == 2
    assert len(calls) == 2


def test_startup_starts_reindex_for_outdated_documents():
    doc_id = _upload()
    _make_outdated(doc_id)
    document_indexer._background_thread = None
    with TestClient(app):
        thread = document_indexer._background_thread
        assert thread is not None and thread.name == "document-reindex"
        thread.join(timeout=120)
    assert _doc(doc_id)["extraction_version"] == document_indexer.EXTRACTION_VERSION
    assert not any("OLDTEXT" in t for t in _chunk_texts(doc_id))


def test_startup_starts_no_thread_when_nothing_is_outdated():
    _upload()
    document_indexer._background_thread = None
    with TestClient(app):
        assert document_indexer._background_thread is None


def test_swap_failing_once_part_way_is_retried_to_a_consistent_index(monkeypatch):
    """A failure after Chroma and SQLite were replaced must not leave the index half old, half new."""
    doc_id = _upload()
    _make_outdated(doc_id)
    real_add = BM25Service.add_document
    calls = []

    def flaky_add(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return real_add(*args, **kwargs)

    monkeypatch.setattr(BM25Service, "add_document", flaky_add)
    monkeypatch.setattr(document_indexer, "SWAP_RETRY_DELAY_S", 0)
    assert document_indexer.reindex_document(doc_id, wait_for_idle=_no_wait) is True
    assert _doc(doc_id)["extraction_version"] == document_indexer.EXTRACTION_VERSION
    assert _bm25_has("collision") and not _bm25_has("OLDTEXT")
    assert not any("OLDTEXT" in t for t in _chroma(doc_id).values())
