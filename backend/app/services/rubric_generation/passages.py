"""
Textbook passages for one question part.

The retriever returns 300-character snippets; generation and checking need the whole chunk, so
each citation is mapped back to its stored chunk in document_chunks. Front matter (contents,
lists of figures, contributors, an introduction that summarises the chapters) is skipped. A part
is "covered" when its best passage scores at least MIN_PART_SCORE.
"""
import re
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

# Candidates asked of the retriever per passage wanted, so skipped front matter can be replaced.
CANDIDATES_PER_PASSAGE = 3

# A page that opens with one of these headings (a roman page number may come first, as a running
# head) is front matter. Title case only: a chapter's closing "ACKNOWLEDGMENT" section is not.
_FRONT_HEADING = re.compile(
    r"^\s*(?:[ivxlc]+\s+)?(?:Contents|List of (?:Figures|Tables|Abbreviations)|Notes on Contributors"
    r"|Preface|Foreword|Acknowledge?ments)\b"
)
# "In Chapter 3 Ciprian Chelba offers ...": a passage that narrates what a chapter covers. Citations
# of a chapter are not narration: "see Chapter 4", "(1994, Chapter 2)", "Chapter 4, Section 7",
# "Chapter 5 of this book", "Chapter 10 in this volume".
_CHAPTER_NARRATION = re.compile(
    r"(?<![Ss]ee )(?<!\()(?<!, )\bChapter \d+\b(?![,)\d])(?! of this book)(?! in this volume)"
)


def is_front_matter(page_start: str, text: str) -> bool:
    """
    True for passages about the book rather than its subject. `page_start` is the text of the first
    chunk on the passage's page, `text` the passage itself. Such passages name every topic, so the
    retriever ranks them high, and an answer written from them is a list of chapter summaries.
    """
    return bool(_FRONT_HEADING.match(page_start or "")) or bool(_CHAPTER_NARRATION.search(text or ""))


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


def _page_start(conn, document_id: str, page_number: Optional[int]) -> str:
    row = conn.execute(
        "SELECT text FROM document_chunks WHERE document_id = ? AND page_number IS ? "
        "ORDER BY chunk_index LIMIT 1",
        (document_id, page_number),
    ).fetchone()
    return row["text"] if row else ""


def passages_for(query: str, doc_ids: List[str], top_k: int = 5) -> List[Passage]:
    """
    Top passages for the query within doc_ids, with full chunk text, front matter skipped.
    No documents means no passages.
    """
    if not doc_ids:
        return []
    citations = HybridRetriever.retrieve_evidence(
        query, top_k=top_k * CANDIDATES_PER_PASSAGE, doc_scope=list(doc_ids))
    out: List[Passage] = []
    with get_db() as conn:
        for c in citations:
            text = _full_text(conn, c.document_id, c.page_number, c.snippet)
            if is_front_matter(_page_start(conn, c.document_id, c.page_number), text):
                continue
            out.append(Passage(
                document_id=c.document_id,
                document_title=c.document_title,
                page_number=c.page_number,
                text=text,
                score=c.similarity_score,
            ))
            if len(out) == top_k:
                break
    return out


def is_covered(passages: List[Passage]) -> bool:
    return bool(passages) and max(p.score for p in passages) >= MIN_PART_SCORE
