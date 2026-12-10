"""
The SQLite BM25 index must rank and score exactly like rank_bm25's BM25Okapi (which it
replaced), including after incremental adds and deletes, and its rows must follow the
chunks they index.
"""
import random
from datetime import datetime, timezone

import pytest
from rank_bm25 import BM25Okapi

from backend.app.database import get_db
from backend.app.services.bm25_index import BM25Service

VOCAB = (
    "the a of and to in is it that for encryption hash key cipher block stream packet "
    "router kernel process thread memory cache page table index query join tuple relation "
    "entropy signal noise filter gradient loss model layer neuron photon energy mass force"
).split()


def _make_text(rng, length):
    # Frequent function words make some terms appear in most chunks (negative idf path)
    return " ".join(rng.choice(VOCAB[:8] * 3 + VOCAB) for _ in range(length))


def _add_document(doc_id, texts, status="ready", index=True):
    now = datetime.now(timezone.utc).isoformat()
    chunks = [{"chunk_index": i, "text": t, "page_number": i // 3 + 1} for i, t in enumerate(texts)]
    with get_db() as conn:
        conn.execute(
            "INSERT INTO documents (id, title, doc_type, filename, file_path, file_size, status, created_at) "
            "VALUES (?, ?, 'textbook', 'f.txt', '', 0, ?, ?)",
            (doc_id, f"Title {doc_id}", status, now),
        )
        conn.executemany(
            "INSERT INTO document_chunks (id, document_id, chunk_index, page_number, text, char_count) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(f"{doc_id}_{c['chunk_index']}", doc_id, c["chunk_index"], c["page_number"], c["text"], len(c["text"]))
             for c in chunks],
        )
    if index:
        BM25Service.add_document(doc_id, f"Title {doc_id}", chunks)
    return [(f"{doc_id}_{c['chunk_index']}", c["text"]) for c in chunks]


def _reference_search(corpus, query, top_k=15, scope_ids=None):
    """What the previous in-memory implementation returned: (chunk id, score) pairs."""
    model = BM25Okapi([BM25Service.tokenize(text) for _, text in corpus])
    scores = model.get_scores(BM25Service.tokenize(query))
    hits = [
        (cid, float(s)) for (cid, _), s in zip(corpus, scores)
        if s > 0 and (scope_ids is None or cid.rsplit("_", 1)[0] in scope_ids)
    ]
    hits.sort(key=lambda h: h[1], reverse=True)
    return hits[:top_k]


def _search(query, top_k=15, doc_scope=None):
    return [(r["id"], r["bm25_score"]) for r in BM25Service.search(query, top_k=top_k, doc_scope=doc_scope)]


def _queries(rng, n=40):
    return [" ".join(rng.choice(VOCAB) for _ in range(rng.randint(1, 12))) for _ in range(n)] + [
        "the the the of",          # only very common terms
        "encryption encryption",   # repeated query term
        "unknownword another",     # nothing in the corpus
    ]


def test_scores_match_rank_bm25_exactly():
    rng = random.Random(7)
    corpus = []
    corpus += _add_document("docA", [_make_text(rng, rng.randint(5, 60)) for _ in range(25)])
    corpus += _add_document("docB", [_make_text(rng, rng.randint(5, 60)) for _ in range(18)] + ["", "x"])

    for q in _queries(rng):
        assert _search(q) == _reference_search(corpus, q), q


def test_matches_after_incremental_add_reindex_and_delete():
    rng = random.Random(11)
    a = _add_document("docA", [_make_text(rng, 30) for _ in range(10)])
    b = _add_document("docB", [_make_text(rng, 30) for _ in range(10)])
    c = _add_document("docC", [_make_text(rng, 30) for _ in range(10)])
    queries = _queries(rng, 15)

    BM25Service.delete_document("docB")
    for q in queries:
        assert _search(q) == _reference_search(a + c, q), q

    # Re-indexing a document moves it to the end, as the old in-memory list did
    BM25Service.add_document("docA", "Title docA", [{"chunk_index": i, "text": t} for i, (_, t) in enumerate(a)])
    for q in queries:
        assert _search(q) == _reference_search(c + a, q), q

    assert BM25Service.get_document_ids() == {"docA", "docC"}
    assert BM25Service.chunk_count() == 20
    del b


def test_doc_scope_filters_after_scoring_over_whole_corpus():
    rng = random.Random(3)
    corpus = _add_document("docA", [_make_text(rng, 25) for _ in range(12)])
    corpus += _add_document("docB", [_make_text(rng, 25) for _ in range(12)])
    for q in _queries(rng, 10):
        assert _search(q, doc_scope=["docB"]) == _reference_search(corpus, q, scope_ids={"docB"}), q
        assert _search(q, doc_scope=["ALL"]) == _reference_search(corpus, q), q


def test_results_carry_chunk_metadata_and_text():
    _add_document("docA", ["encryption protects data", "routers forward packets", "hash functions"])
    hit = BM25Service.search("encryption data")[0]
    assert hit["id"] == "docA_0"
    assert hit["document_id"] == "docA"
    assert hit["document_title"] == "Title docA"
    assert hit["chunk_index"] == 0 and hit["page_number"] == 1
    assert hit["text"] == "encryption protects data"


def test_index_rows_disappear_with_their_chunks():
    # (With only two chunks a term in one of them has idf 0 and scores 0, as in rank_bm25)
    _add_document("docA", ["encryption protects data", "routers forward packets", "hash functions"])
    assert BM25Service.search("encryption")
    with get_db() as conn:
        conn.execute("DELETE FROM documents WHERE id = 'docA'")  # cascades to chunks, then index rows
        leftover = conn.execute("SELECT COUNT(*) FROM bm25_postings").fetchone()[0]
    assert leftover == 0
    assert BM25Service.search("encryption") == []
    assert BM25Service.get_document_ids() == set()


def test_rebuild_indexes_only_ready_documents_and_matches_reference():
    rng = random.Random(5)
    ready = _add_document("docA", [_make_text(rng, 20) for _ in range(8)], index=False)
    _add_document("docFailed", [_make_text(rng, 20) for _ in range(8)], status="failed", index=False)
    BM25Service.rebuild_from_db()

    assert BM25Service.get_document_ids() == {"docA"}
    for q in _queries(rng, 10):
        assert _search(q) == _reference_search(ready, q), q


def test_empty_index_and_empty_query():
    assert BM25Service.search("anything") == []
    _add_document("docA", ["some words here"])
    assert BM25Service.search("") == []
    assert BM25Service.search("a ! ?") == []  # no token of 2+ characters


@pytest.mark.parametrize("top_k", [1, 3, 50])
def test_top_k_is_respected(top_k):
    rng = random.Random(9)
    corpus = _add_document("docA", [_make_text(rng, 20) for _ in range(20)])
    assert _search("encryption key cipher", top_k=top_k) == _reference_search(corpus, "encryption key cipher", top_k)


def test_search_is_consistent_while_a_document_is_indexed(monkeypatch):
    """A document indexed by another thread between the stats read and the postings read
    must not break the search (it used to raise KeyError) nor show up half-indexed."""
    import threading

    # Enough chunks that a term in one of them has a positive idf
    _add_document("snap-a", ["encryption key cipher block", "router packet stream",
                             "kernel process thread", "memory cache page", "query join tuple"])
    BM25Service.search("encryption")  # caches the stats
    original = BM25Service._current_stats.__func__
    added = []

    def stats_then_concurrent_add(cls, conn):
        stats = original(cls, conn)
        if not added:
            added.append(True)
            t = threading.Thread(target=_add_document, args=("snap-b", ["encryption cipher cipher key"]))
            t.start()
            t.join()
        return stats

    monkeypatch.setattr(BM25Service, "_current_stats", classmethod(stats_then_concurrent_add))
    first = [r["id"] for r in BM25Service.search("encryption cipher")]
    assert first == ["snap-a_0"]
    monkeypatch.undo()
    assert "snap-b_0" in [r["id"] for r in BM25Service.search("encryption cipher")]
