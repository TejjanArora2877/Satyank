"""
The table inside a question. It belongs to one part of the question. When the textbook backs most of its
rows it is subject knowledge, and each row can be marked. When it does not (measurements to interpret,
blanks to fill in), the rows are not an answer and are not marked.
"""
from dataclasses import dataclass
from typing import List, Optional, Set

from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation import checks
from backend.app.services.rubric_generation import passages as passages_mod
from backend.app.services.rubric_generation.passages import Passage
from backend.app.services.rubric_generation.rows import read_row, shared_headers
from backend.app.services.rubric_generation.windows import long_windows, premise_units


@dataclass
class QuestionTable:
    rows: List[str]
    owner: int  # index of the part the table belongs to
    passages: List[List[Passage]]  # what the textbook has on each row, best first


def _owner(parts: List[str], rows: List[str]) -> int:
    """The part closest in meaning to the rows; the first one on a tie."""
    if len(parts) == 1:
        return 0
    table = " ".join(rows)
    closeness = [ModelsLoader.rerank_passages(part, [table])[0] for part in parts]
    return closeness.index(max(closeness))


def read_table(parts: List[str], rows: List[str], doc_ids: List[str]) -> Optional[QuestionTable]:
    """The question's table, or None when it has none."""
    if not rows:
        return None
    return QuestionTable(rows, _owner(parts, rows), [passages_mod.passages_for(row, doc_ids) for row in rows])


def is_backed(row: str, headers: Set[str], passages: List[Passage]) -> bool:
    """
    True if the textbook states the row as a whole, or more than half of its cells. A row's facts are
    often spread over a paragraph, so windows longer than two sentences are tried as well, but only for
    what the short ones leave open, and only until the count is decided.
    """
    texts = [p.text for p in passages]
    short = premise_units(texts)
    longer = [w for w in long_windows(texts) if w not in set(short)]

    def stated(sentence: str) -> bool:
        return any(max(checks.entailments([(w, sentence) for w in windows]), default=0.0) >= checks.ENTAIL_MIN
                   for windows in (short, longer))

    if stated(row):
        return True
    name, cells = read_row(row, headers)
    backed = 0
    for left, cell in zip(range(len(cells) - 1, -1, -1), cells):
        backed += stated(f"For {name}, {cell}.")
        if 2 * backed > len(cells) or 2 * (backed + left) <= len(cells):
            break
    return 2 * backed > len(cells)


def backed_rows(table: QuestionTable) -> List[bool]:
    headers = shared_headers(table.rows)
    return [is_backed(row, headers, found) for row, found in zip(table.rows, table.passages)]


def is_marked(backed: List[bool]) -> bool:
    """A table is marked when more than half of its rows are backed."""
    return 2 * sum(backed) > len(backed)
