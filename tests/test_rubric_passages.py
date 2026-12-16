"""
Full textbook passages per question part: the retriever's 300-character snippets are replaced
by the full stored chunk, and a part is "covered" only when some passage scores high enough.
"""
import io

from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app
from backend.app.services.rubric_generation import passages as P
import pytest

from backend.app.services.rubric_generation.passages import (
    Passage, is_covered, is_front_matter, passages_for, ready_documents_in_scope,
)

client = TestClient(app)

# One paragraph of roughly 150 words (well over the retriever's 300-character snippet).
LONG_PARAGRAPH = (
    "A hash table stores key value pairs in an array of buckets. A hash function converts each key "
    "into an integer index so that lookup, insertion and deletion take constant time on average. "
    "When two different keys map to the same bucket a collision occurs, and every practical hash table "
    "needs a strategy for resolving it. Chaining keeps a linked list of entries inside each bucket, so "
    "colliding keys simply share a list. Open addressing instead stores every entry in the array itself "
    "and probes a sequence of other buckets, such as the next slot for linear probing, until an empty "
    "slot is found. The load factor, which is the number of stored entries divided by the number of "
    "buckets, controls performance: as it grows, chains lengthen and probe sequences become longer, so "
    "implementations resize the array and rehash all keys when the load factor passes a threshold such "
    "as 0.75, which keeps the average cost of each operation low."
)


def _upload(text: str, title: str = "Hashing Notes", name: str = "hashing_notes.txt") -> str:
    r = client.post(
        "/documents/upload",
        files={"file": (name, io.BytesIO(text.encode("utf-8")), "text/plain")},
        data={"title": title, "doc_type": "textbook"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _insert_doc(doc_id: str, status: str):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO documents (id, title, doc_type, filename, file_path, file_size, status, created_at) "
            "VALUES (?, ?, 'textbook', 'x.txt', 'x.txt', 1, ?, '2026-01-01T00:00:00')",
            (doc_id, f"Doc {doc_id}", status),
        )


def test_passages_have_full_chunk_text():
    doc_id = _upload(LONG_PARAGRAPH)
    with get_db() as conn:
        chunks = [r["text"] for r in conn.execute(
            "SELECT text FROM document_chunks WHERE document_id = ?", (doc_id,))]
    assert any(len(c) > 300 for c in chunks)  # the chunker may split the paragraph; some chunk is long

    got = passages_for("How are collisions resolved in a hash table?", [doc_id])
    assert got
    for p in got:
        assert p.text in chunks  # the full stored chunk, never a truncated snippet
    top = got[0]
    assert len(top.text) > 300 and not top.text.endswith("...")
    assert got[0].document_id == doc_id
    assert got[0].document_title == "Hashing Notes"


def test_snippet_is_kept_when_no_chunk_matches(monkeypatch):
    from backend.app.models import EvidenceCitation
    cit = EvidenceCitation(document_id="nope", document_title="T", page_number=None,
                           snippet="orphan snippet...", similarity_score=1.0)
    monkeypatch.setattr(P.HybridRetriever, "retrieve_evidence", classmethod(lambda cls, *a, **k: [cit]))
    got = passages_for("q", ["nope"])
    assert [p.text for p in got] == ["orphan snippet..."]


def test_snippet_with_like_wildcards_matches_exactly():
    text = ("Growth is 100% of base_rate when x_1 holds. " * 12).strip()
    doc_id = _upload(text, name="wild.txt")
    got = passages_for("growth of base_rate", [doc_id])
    assert got and got[0].text == text


def test_ready_documents_in_scope_excludes_processing_and_failed():
    _insert_doc("d-ready", "ready")
    _insert_doc("d-proc", "processing")
    _insert_doc("d-fail", "failed")
    assert ready_documents_in_scope("d-ready,d-proc,d-fail,missing") == ["d-ready"]
    assert ready_documents_in_scope("d-proc") == []
    assert ready_documents_in_scope(" d-ready , d-proc ") == ["d-ready"]


def test_all_scope_lists_every_ready_document():
    _insert_doc("d-a", "ready")
    _insert_doc("d-b", "ready")
    _insert_doc("d-c", "processing")
    assert sorted(ready_documents_in_scope("ALL")) == ["d-a", "d-b"]


def test_no_documents_gives_no_passages():
    assert passages_for("anything", []) == []


def test_uncovered_when_no_passages():
    assert is_covered([]) is False


def test_covered_by_best_score(monkeypatch):
    monkeypatch.setattr(P, "MIN_PART_SCORE", 0.0)
    low = Passage("d", "T", 1, "a", -2.0)
    high = Passage("d", "T", 2, "b", 0.5)
    assert is_covered([low]) is False
    assert is_covered([low, high]) is True


# --- front matter ----------------------------------------------------------------------------
# A table of contents, list of figures or an introduction that summarises each chapter names every
# topic, so the retriever ranks it high, but it is about the book, not the subject.

@pytest.mark.parametrize("page_start, text", [
    ("Contents List of Figures ix Introduction 1 1 Formal Language Theory 11",
     "Contents List of Figures ix Introduction 1 1 Formal Language Theory 11"),
    ("viii Contents 10 Linguistic Annotation 238", "viii Contents 10 Linguistic Annotation 238"),
    ("List of Figures 1.1 Chomsky's hierarchy of languages. 39", "4.6 Table T obtained by Earley's algorithm. 112"),
    ("xviii Notes on Contributors Shuly Wintner is a professor", "He works on formal grammars."),
    ("Notes on Contributors xix multiple-choice tests", "and machine translation."),
    ("Preface We started work on this handbook", "We thank the contributors."),
    ("Statistical modeling has become a primary tool.",
     "In Chapter 3 Ciprian Chelba offers a clear and concise account of language modeling."),
    ("Part I concludes with parsing.",
     "Part I concludes with the formal foundations of parsing in Chapter 4."),
])
def test_front_matter_is_recognised(page_start, text):
    assert is_front_matter(page_start, text) is True


@pytest.mark.parametrize("text", [
    "A finite state automaton recognises a regular language.",
    "A more detailed explanation of TAGs can be found in Chapter 4, Section 7.",
    "For an accessible modern treatment, see Papadimitriou (1994, Chapter 2).",
    "In fact, the two formulations result in identical models. See Chapter 5 of this book, MAXIMUM ENTROPY.",
    "Chapter 10 in this volume, LINGUISTIC ANNOTATION, covers corpora.",
    "ACKNOWLEDGMENT The authors would like to express their gratitude.",
    "This work is described in more detail in Chapter 9 of this book, ARTIFICIAL NEURAL NETWORKS.",
])
def test_body_text_is_not_front_matter(text):
    assert is_front_matter(text, text) is False


def _insert_chunks(doc_id, pages):
    """pages: list of (page_number, [chunk texts]) in document order."""
    _insert_doc(doc_id, "ready")
    i = 0
    with get_db() as conn:
        for page, texts in pages:
            for t in texts:
                conn.execute(
                    "INSERT INTO document_chunks (id, document_id, chunk_index, page_number, text, char_count) "
                    "VALUES (?, ?, ?, ?, ?, ?)", (f"{doc_id}-{i}", doc_id, i, page, t, len(t)))
                i += 1


def test_front_matter_passages_are_skipped_and_replaced(monkeypatch):
    from backend.app.models import EvidenceCitation
    toc = "Contents 1 Formal Language Theory 11 2 Computational Complexity 43"
    figs = ["List of Figures 1.1 Chomsky's hierarchy of languages. 39", "4.6 Earley's algorithm table. 112"]
    intro = "In Chapter 1 Shuly Wintner introduces regular languages and finite state automata."
    body1 = "A finite state automaton recognises exactly the regular languages."
    body2 = "Regular languages are closed under union, intersection and complement."
    _insert_chunks("fm", [(9, [toc]), (11, figs), (28, [intro]), (40, [body1]), (41, [body2])])
    ranked = [("fm", 9, toc), ("fm", 11, figs[1]), ("fm", 28, intro), ("fm", 40, body1), ("fm", 41, body2)]
    asked = {}

    def fake(cls, query, top_k=4, doc_scope=None, candidate_pool_size=15):
        asked["top_k"] = top_k
        return [EvidenceCitation(document_id=d, document_title="NLP", page_number=p, snippet=t,
                                 similarity_score=5.0 - i) for i, (d, p, t) in enumerate(ranked)][:top_k]

    monkeypatch.setattr(P.HybridRetriever, "retrieve_evidence", classmethod(fake))
    got = passages_for("regular languages and finite state automata", ["fm"], top_k=2)
    assert [p.page_number for p in got] == [40, 41]
    assert asked["top_k"] > 2  # more candidates than needed, so skipped ones are replaced
