"""
Textbook passages for one question part.

The retriever returns 300-character snippets; generation and checking need the whole chunk, so
each citation is mapped back to its stored chunk in document_chunks. A part is "covered" when
its best passage scores at least MIN_PART_SCORE.
"""
from dataclasses import dataclass
from typing import List, Optional

from backend.app.database import get_db
from backend.app.services.retriever import HybridRetriever

# Cross-encoder score scale (raw output, can be negative). Calibrated once on the NLP paper
# (Documents/test/NLP_Questions_Only.txt) against the Clark/Wiley textbook indexed with PR #6:
# best passage score of the 7 real question parts 2.261 to 4.213 (lowest: Q3 "compare the tabular
# parsing algorithms"); off-topic "Explain page replacement in operating systems." -9.296.
# Midpoint -3.517, rounded to -3.5.
MIN_PART_SCORE: float = -3.5


@dataclass
class Passage:
    document_id: str
    document_title: str
    page_number: Optional[int]
    text: str
    score: float


def ready_documents_in_scope(doc_scope: str) -> List[str]:
    """Ids of ready documents: every one for "ALL", else the listed ids that are ready."""
    with get_db() as conn:
        ready = [r["id"] for r in conn.execute(
            "SELECT id FROM documents WHERE status = 'ready' ORDER BY created_at, id")]
    scope = (doc_scope or "ALL").strip()
    if scope.upper() == "ALL":
        return ready
    wanted = {s.strip() for s in scope.split(",") if s.strip()}
    return [d for d in ready if d in wanted]


def _full_text(conn, document_id: str, page_number: Optional[int], snippet: str) -> str:
    """The stored chunk whose text starts with the snippet (minus the retriever's "..."), else the snippet."""
    prefix = snippet[:-3] if snippet.endswith("...") else snippet
    if not prefix:
        return snippet
    # substr comparison rather than LIKE: textbook text may contain % and _
    row = conn.execute(
        "SELECT text FROM document_chunks "
        "WHERE document_id = ? AND page_number IS ? AND substr(text, 1, length(?)) = ? "
        "ORDER BY chunk_index LIMIT 1",
        (document_id, page_number, prefix, prefix),
    ).fetchone()
    return row["text"] if row else snippet


def passages_for(query: str, doc_ids: List[str], top_k: int = 5) -> List[Passage]:
    """Top passages for the query within doc_ids, with full chunk text. No documents means no passages."""
    if not doc_ids:
        return []
    citations = HybridRetriever.retrieve_evidence(query, top_k=top_k, doc_scope=list(doc_ids))
    out: List[Passage] = []
    with get_db() as conn:
        for c in citations:
            out.append(Passage(
                document_id=c.document_id,
                document_title=c.document_title,
                page_number=c.page_number,
                text=_full_text(conn, c.document_id, c.page_number, c.snippet),
                score=c.similarity_score,
            ))
    return out


def is_covered(passages: List[Passage]) -> bool:
    return bool(passages) and max(p.score for p in passages) >= MIN_PART_SCORE
