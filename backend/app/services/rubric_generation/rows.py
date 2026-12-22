"""
The sentence form of a table's rows, which the app writes when it reads a paper (TableLinearizer):
"For Scale Nominal, Comparison is equality only, and Measure is accuracy."

Ordinary text can look like this too ("For regular languages, membership is decidable."). What makes a
sentence a table row is that another row has the same column header.
"""
import re
from collections import Counter
from typing import List, Set, Tuple

_ROW = re.compile(r"^For [^,]+, .+ (?:is|are) .+\.$")
_ROW_START = re.compile(r"(?:^|(?<=[.?!])\s+)For [^,]+, ")
# "<header> is" at the start of a cell. Also finds text inside a value ("..., which is fast"): see shared_headers
_HEADER = re.compile(r", (?:and )?([^,]+?) (?:is|are) ")


def shared_headers(sentences: List[str]) -> Set[str]:
    """The column headers: the text that starts a cell in at least two of the rows."""
    seen = Counter(h for s in sentences for h in set(_HEADER.findall(s)))
    return {h for h, n in seen.items() if n > 1}


def table_rows(sentences: List[str]) -> List[str]:
    """Those of the sentences that are rows of a table. A blank cell is left out of its row."""
    rows = [s for s in sentences if _ROW.match(s) and len(_ROW_START.findall(s)) == 1]
    headers = shared_headers(rows)
    return [r for r in rows if headers.intersection(_HEADER.findall(r))]


def read_row(row: str, headers: Set[str]) -> Tuple[str, List[str]]:
    """'For Scale Nominal, A is x, and B is y.' -> ('Scale Nominal', ['A is x', 'B is y'])"""
    # The name ends at the first cell, also when no other row has a value in that column.
    names = "|".join(re.escape(h) for h in sorted({*headers, *_HEADER.findall(row)[:1]}, key=len, reverse=True))
    name, *cells = re.split(rf", (?:and )?(?=(?:{names}) (?:is|are) )", row.rstrip("."))
    return name.removeprefix("For "), cells
