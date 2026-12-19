"""
Lexical (BM25) retrieval over reference-document chunks, stored in SQLite.

The index lives in three tables (created by migration 2): bm25_docs (one row per chunk,
with its token count), bm25_terms (vocabulary) and bm25_postings (term frequency per
chunk). Rows cascade away when their chunk is deleted, so the index cannot outlive its
document, and an upload or delete only writes that document's rows.

Scores are exactly those of rank_bm25's BM25Okapi (k1=1.5, b=0.75, epsilon=0.25, with
its floor for very common terms), which this module used before, so retrieval results
and therefore grades are unchanged. Corpus-wide statistics (chunk count, average
length, idf per term) are cached and recomputed after any change to the index.
"""
import math
import re
import threading
from collections import Counter
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

import numpy as np

from backend.app.database import get_db

# BM25Okapi defaults in rank_bm25
K1 = 1.5
B = 0.75
EPSILON = 0.25

_SQL_IN_CHUNK = 500  # values per "IN (...)" list, well below SQLite's variable limit


class _CorpusStats(NamedTuple):
    fingerprint: Tuple[int, int]
    corpus_size: int
    avgdl: float
    idf: Dict[int, float]            # term_id -> idf
    doc_len: Dict[int, int]          # doc_key -> token count
    doc_document: Dict[int, str]     # doc_key -> document_id


def _chunked(values: List[Any], size: int = _SQL_IN_CHUNK) -> Iterable[List[Any]]:
    for i in range(0, len(values), size):
        yield values[i:i + size]


def _placeholders(n: int) -> str:
    return ",".join("?" * n)


class BM25Service:
    _stats: Optional[_CorpusStats] = None
    # Serializes index writes and the statistics cache within this process
    _lock = threading.RLock()

    @classmethod
    def tokenize(cls, text: str) -> List[str]:
        """Simple, deterministic tokenization for lexical retrieval."""
        text = text.lower()
        tokens = re.findall(r'\b[a-z0-9_]{2,}\b', text)
        return tokens

    @classmethod
    def initialize(cls):
        """The index is persistent in SQLite; this only drops cached statistics."""
        cls.reset()

    @classmethod
    def reset(cls):
        """Drops cached corpus statistics (they are recomputed on the next search)."""
        with cls._lock:
            cls._stats = None

    # ------------------------------------------------------------------ writes

    @classmethod
    def _index_chunks(cls, conn, chunks: List[Tuple[str, str, str]]):
        """Indexes (chunk_id, document_id, text) rows, in order."""
        tokenized = []
        vocabulary: Dict[str, None] = {}  # first-appearance order
        for chunk_id, document_id, text in chunks:
            counts = Counter(cls.tokenize(text))
            tokenized.append((chunk_id, document_id, sum(counts.values()), counts))
            for term in counts:
                vocabulary.setdefault(term, None)

        terms = list(vocabulary)
        conn.executemany("INSERT OR IGNORE INTO bm25_terms (term) VALUES (?)", [(t,) for t in terms])
        term_ids: Dict[str, int] = {}
        for part in _chunked(terms):
            term_ids.update(conn.execute(
                f"SELECT term, term_id FROM bm25_terms WHERE term IN ({_placeholders(len(part))})", part
            ).fetchall())

        for chunk_id, document_id, token_count, counts in tokenized:
            doc_key = conn.execute(
                "INSERT INTO bm25_docs (chunk_id, document_id, token_count) VALUES (?, ?, ?)",
                (chunk_id, document_id, token_count),
            ).lastrowid
            conn.executemany(
                "INSERT INTO bm25_postings (term_id, doc_key, tf, first_pos) VALUES (?, ?, ?, ?)",
                [(term_ids[t], doc_key, tf, pos) for pos, (t, tf) in enumerate(counts.items())],
            )

    @classmethod
    def add_document(cls, document_id: str, document_title: str, chunks: List[Dict[str, Any]]):
        """
        (Re)indexes one document's chunks. The chunks must already be in document_chunks
        with ids f"{document_id}_{chunk_index}". The title is read from the documents
        table when searching.
        """
        with cls._lock:
            try:
                with get_db() as conn:
                    conn.execute("DELETE FROM bm25_docs WHERE document_id = ?", (document_id,))
                    cls._index_chunks(conn, [
                        (f"{document_id}_{c['chunk_index']}", document_id, c["text"]) for c in chunks
                    ])
            finally:
                cls._stats = None

    @classmethod
    def delete_document(cls, document_id: str):
        with cls._lock:
            try:
                with get_db() as conn:
                    conn.execute("DELETE FROM bm25_docs WHERE document_id = ?", (document_id,))
            finally:
                cls._stats = None

    @classmethod
    def rebuild_from_db(cls):
        """
        Rebuilds the whole index from the SQLite chunks of fully indexed ('ready')
        documents, without re-running embedding or extraction.
        """
        with cls._lock:
            try:
                with get_db() as conn:
                    conn.execute("DELETE FROM bm25_postings")
                    conn.execute("DELETE FROM bm25_docs")
                    conn.execute("DELETE FROM bm25_terms")
                    rows = conn.execute("""
                        SELECT c.id, c.document_id, c.text
                        FROM document_chunks c
                        JOIN documents d ON c.document_id = d.id
                        WHERE d.status = 'ready'
                        ORDER BY c.document_id, c.chunk_index
                    """).fetchall()
                    cls._index_chunks(conn, [(r["id"], r["document_id"], r["text"]) for r in rows])
            finally:
                cls._stats = None

    # ------------------------------------------------------------------ reads

    @classmethod
    def get_document_ids(cls) -> set:
        with get_db() as conn:
            return {r[0] for r in conn.execute("SELECT DISTINCT document_id FROM bm25_docs")}

    @classmethod
    def chunk_count(cls) -> int:
        with get_db() as conn:
            return conn.execute("SELECT COUNT(*) FROM bm25_docs").fetchone()[0]

    @classmethod
    def _current_stats(cls, conn) -> _CorpusStats:
        # AUTOINCREMENT keys are never reused, so (row count, highest key) changes on
        # every insert or delete, including deletes cascaded from document_chunks.
        fingerprint = tuple(conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(doc_key), 0) FROM bm25_docs"
        ).fetchone())
        with cls._lock:
            if cls._stats is not None and cls._stats.fingerprint == fingerprint:
                return cls._stats

            docs = conn.execute(
                "SELECT doc_key, token_count, document_id FROM bm25_docs ORDER BY doc_key"
            ).fetchall()
            corpus_size = len(docs)
            doc_len = {r[0]: r[1] for r in docs}
            doc_document = {r[0]: r[2] for r in docs}
            avgdl = sum(doc_len.values()) / corpus_size if corpus_size else 0.0

            # rank_bm25's _calc_idf. It sums idf values in the order terms first appear in
            # the corpus (chunk by chunk, then within the chunk); summing in the same order
            # keeps the average, and so every score, identical to the last bit.
            idf: Dict[int, float] = {}
            idf_sum = 0.0
            negative = []
            for term_id, df, _first in conn.execute("""
                SELECT term_id, COUNT(*), MIN(doc_key * 1000000 + first_pos) AS first_seen
                FROM bm25_postings GROUP BY term_id ORDER BY first_seen
            """):
                value = math.log(corpus_size - df + 0.5) - math.log(df + 0.5)
                idf[term_id] = value
                idf_sum += value
                if value < 0:
                    negative.append(term_id)
            if idf:
                eps = EPSILON * (idf_sum / len(idf))
                for term_id in negative:
                    idf[term_id] = eps

            cls._stats = _CorpusStats(fingerprint, corpus_size, avgdl, idf, doc_len, doc_document)
            return cls._stats

    @classmethod
    def search(cls, query: str, top_k: int = 15, doc_scope: Optional[List[str]] = None, owner_id: Optional[str] = None, assessment_id: Optional[str] = None) -> List[Dict[str, Any]]:
        query_tokens = cls.tokenize(query)
        if not query_tokens:
            return []

        with get_db() as conn:
            # One read transaction: the fingerprint, stats, postings and chunk details all
            # come from the same snapshot, so chunks indexed concurrently (an upload in
            # another thread) cannot appear in the postings without being in the stats.
            conn.execute("BEGIN")
            stats = cls._current_stats(conn)
            if stats.corpus_size == 0:
                return []

            unique_terms = list(dict.fromkeys(query_tokens))
            term_ids: Dict[str, int] = {}
            for part in _chunked(unique_terms):
                term_ids.update(conn.execute(
                    f"SELECT term, term_id FROM bm25_terms WHERE term IN ({_placeholders(len(part))})", part
                ).fetchall())

            # Term frequency per chunk, for the chunks that contain any query term
            tf: Dict[int, Dict[int, int]] = {tid: {} for tid in term_ids.values()}
            for part in _chunked(list(tf)):
                for term_id, doc_key, freq in conn.execute(
                    f"SELECT term_id, doc_key, tf FROM bm25_postings WHERE term_id IN ({_placeholders(len(part))})",
                    part,
                ):
                    tf[term_id][doc_key] = freq

            candidates = sorted({
                doc_key for postings in tf.values() for doc_key in postings if doc_key in stats.doc_len
            })
            if not candidates:
                return []

            # Same arithmetic, in the same order, as BM25Okapi.get_scores; a chunk without
            # any query term scores 0 there and is dropped below, so it is skipped here.
            doc_len = np.array([stats.doc_len[k] for k in candidates])
            score = np.zeros(len(candidates))
            for term in query_tokens:
                term_id = term_ids.get(term)
                if term_id is None:
                    continue  # not in the corpus: adds exactly 0
                q_freq = np.array([tf[term_id].get(k, 0) for k in candidates])
                score += (stats.idf.get(term_id) or 0) * (
                    q_freq * (K1 + 1) / (q_freq + K1 * (1 - B + B * doc_len / stats.avgdl))
                )

            scoped = bool(doc_scope) and "ALL" not in doc_scope
            # Owner and assessment filters run before the top_k cut, like doc_scope (and like
            # the Chroma where-filter): otherwise another teacher's chunks can fill all top_k
            # places and this owner gets no lexical evidence at all.
            allowed_docs: Optional[set] = None
            if owner_id or assessment_id:
                candidate_docs = list({stats.doc_document[k] for k in candidates if k in stats.doc_document})
                allowed_docs = set()
                for part in _chunked(candidate_docs):
                    for doc_id, doc_owner, doc_assessment in conn.execute(
                        f"SELECT id, owner_id, assessment_id FROM documents WHERE id IN ({_placeholders(len(part))})",
                        part,
                    ):
                        if (not owner_id or doc_owner == owner_id) and (not assessment_id or doc_assessment == assessment_id):
                            allowed_docs.add(doc_id)
            ranked = [
                (doc_key, float(s)) for doc_key, s in zip(candidates, score)
                if s > 0
                and (not scoped or stats.doc_document.get(doc_key) in doc_scope)
                and (allowed_docs is None or stats.doc_document.get(doc_key) in allowed_docs)
            ]
            # Stable sort: equal scores keep index (insertion) order, as before
            ranked.sort(key=lambda item: item[1], reverse=True)
            ranked = ranked[:top_k]
            if not ranked:
                return []

            keys = [doc_key for doc_key, _ in ranked]
            details = {
                r["doc_key"]: r for r in conn.execute(f"""
                    SELECT b.doc_key, b.chunk_id, b.document_id, d.title AS document_title,
                           d.owner_id, d.assessment_id, c.page_number, c.chunk_index, c.text
                    FROM bm25_docs b
                    JOIN document_chunks c ON c.id = b.chunk_id
                    JOIN documents d ON d.id = b.document_id
                    WHERE b.doc_key IN ({_placeholders(len(keys))})
                """, keys)
            }

        return [
            {
                "id": details[doc_key]["chunk_id"],
                "document_id": details[doc_key]["document_id"],
                "document_title": details[doc_key]["document_title"],
                "page_number": details[doc_key]["page_number"],
                "chunk_index": details[doc_key]["chunk_index"],
                "text": details[doc_key]["text"],
                "bm25_score": score_value,
            }
            for doc_key, score_value in ranked
            if doc_key in details
        ]
