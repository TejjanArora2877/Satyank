"""
The table inside a question. The app writes a table's rows as sentences ("For Scale Nominal, Meaningful
comparison is equality only, and Common measure is accuracy."; see TableLinearizer).

The table belongs to one part of the question. When the textbook backs most of its rows it is subject
knowledge, and each row can be marked. When it does not (measurements to interpret, blanks to fill in,
planted mistakes), the rows are not an answer and are not marked.
"""
import re
from dataclasses import dataclass
from typing import List, Optional

from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation import checks
from backend.app.services.rubric_generation import passages as passages_mod
from backend.app.services.rubric_generation.passages import Passage
from backend.app.services.rubric_generation.windows import long_windows, premise_units

# The commas between cells: what follows is another "<Header> is <Value>", not more of this value.
_NEXT_CELL = re.compile(r", (?:and )?(?=[A-Z][^,]*? (?:is|are) )")
_HEADER_END = re.compile(r" (?:is|are) ")


@dataclass
class QuestionTable:
    rows: List[str]
    owner: int  # index of the part the table belongs to
    is_table: bool  # False: sentences that only look like rows; they are part of the question's text
    passages: List[List[Passage]]  # what the textbook has on each row, best first; [] when not a table


def _cells(row: str) -> List[str]:
    """'For Scale Nominal, A is x, and B is y.' -> ['A is x', 'B is y']"""
    return _NEXT_CELL.split(row.rstrip(".").partition(", ")[2])


def row_name(row: str) -> str:
    return row.partition(", ")[0].removeprefix("For ")


def _share_a_header(rows: List[str]) -> bool:
    return bool(set.intersection(*({_HEADER_END.split(c, maxsplit=1)[0] for c in _cells(r)} for r in rows)))


def _owner(parts: List[str], rows: List[str]) -> int:
    """The part closest in meaning to the rows; the first one on a tie."""
    if len(parts) == 1:
        return 0
    table = " ".join(rows)
    closeness = [ModelsLoader.rerank_passages(part, [table])[0] for part in parts]
    return closeness.index(max(closeness))


def read_table(parts: List[str], rows: List[str], doc_ids: List[str]) -> Optional[QuestionTable]:
    """The question's table, or None when it has no row sentences."""
    if not rows:
        return None
    is_table = len(rows) > 1 and _share_a_header(rows)
    found = [passages_mod.passages_for(row, doc_ids) for row in rows] if is_table else []
    return QuestionTable(rows, _owner(parts, rows), is_table, found)


def is_backed(row: str, passages: List[Passage]) -> bool:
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
    name, cells = row.partition(", ")[0], _cells(row)
    backed = 0
    for left, cell in zip(range(len(cells) - 1, -1, -1), cells):
        backed += stated(f"{name}, {cell}.")
        if 2 * backed > len(cells) or 2 * (backed + left) <= len(cells):
            break
    return 2 * backed > len(cells)


def backed_rows(table: QuestionTable) -> List[bool]:
    return [is_backed(row, found) for row, found in zip(table.rows, table.passages)]


def is_marked(backed: List[bool]) -> bool:
    """A table is marked when more than half of its rows are backed."""
    return 2 * sum(backed) > len(backed)
