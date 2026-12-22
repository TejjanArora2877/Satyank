"""
The marks a question states: "Explain X. (8 marks) Discuss Y. (12 marks) (20 marks)". They are not part of
the question's wording, so they are taken out before it is split, searched or put in a prompt; and when
every part states its own, they decide how the question's marks are shared.
"""
import re
from typing import Iterator, List, Optional, Tuple

from backend.app.services.rubric_generation import checks
from backend.app.services.rubric_generation.parts import QuestionParts

Token = Tuple[int, float]  # the marks token's place in the text it was taken out of, and its value
Reading = Tuple[List[Tuple[int, float]], List[float]]

# The brackets AssessmentDocumentParser.STATED_MARKS_PATTERN reads a question's total from
_BRACKETED = re.compile(r"(?i)[(\[]\s*(\d+(?:\.\d+)?)\s*(?:marks?|pts?|points?)\.?\s*[)\]]")
# "... 20 marks" without brackets counts only at the very end, where it is the question's total
_TRAILING = re.compile(r"(?i)\s*(?<![\w.])\d+(?:\.\d+)?\s*marks?\s*\.?\s*$")


def _join(before: str, after: str) -> str:
    """Two stretches of the question with a marks token taken out between them. The token's end is a line's end."""
    after = after.strip()
    if after.startswith(".") and before.endswith((".", "?", "!")):
        after = after[1:].strip()  # "Explain X. (20 marks)."
    if not before or not after:
        return before + after
    return before + ("" if after[0] in ".,;:?!" else "\n") + after


def read_marks(question_text: str) -> Tuple[str, List[Token]]:
    """The question without its marks tokens, and each bracketed token's place in it and value."""
    raw = "\n".join(filter(None, (" ".join(line.split()) for line in (question_text or "").splitlines())))
    text, tokens, done = "", [], 0
    for m in _BRACKETED.finditer(raw):
        text = _join(text, raw[done:m.start()])
        tokens.append((len(text), float(m.group(1))))
        done = m.end()
    return _TRAILING.sub("", _join(text, raw[done:])), tokens


def _starts(text: str, pieces: List[str]) -> List[int]:
    """Where each piece begins in the question; [] when one is not there, or not in this order."""
    text = text.lower().replace("\n", " ")
    starts, done = [], 0
    for piece in pieces:
        words = piece.lower().split()
        # The whole piece, else its opening words: a table that stood inside it is no longer in the piece.
        for n in range(len(words), min(2, len(words)) - 1, -1):
            opening = " ".join(words[:n])
            at = text.find(opening, done) if n else -1
            if at >= 0:
                starts.append(at)
                done = at + len(opening)
                break
        else:
            return []
    return starts


def _readings(starts: List[int], tokens: List[Token]) -> Iterator[Reading]:
    """
    The ways to read the tokens as the pieces' marks: written after the pieces they are for, or before them.
    A reading is [(number of pieces, their marks)], covering every piece, and the tokens that are for none:
    the question's total, or a subtotal.
    """
    if not starts or not tokens:
        return
    after, spare, done = [], [], 0
    for place, value in tokens:
        n = sum(start < place for start in starts) - done
        done += n
        after.append((n, value)) if n else spare.append(value)
    if done == len(starts):
        yield after, spare
    before, spare = [], []
    for (place, value), following in zip(tokens, [p for p, _ in tokens[1:]] + [float("inf")]):
        n = sum(place <= start < following for start in starts)
        before.append((n, value)) if n else spare.append(value)
    if tokens[0][0] <= starts[0]:
        yield before, spare


def _trust(reading: Reading, max_marks: float) -> int:
    """How far the numbers bear a reading out, best first; 0 when it can't be used."""
    groups, spare = reading
    total = sum(value for _, value in groups)
    if len(groups) < 2 or not all(value > 0 for _, value in groups):
        return 0
    if abs(total - max_marks) < 1e-6:
        return 3  # they add up to the question's marks
    if any(abs(total - value) < 1e-6 for value in spare):
        return 2  # they add up to the total the paper states
    return int(all(n == 1 for n, _ in groups))  # at least every piece has a number of its own


def _shares(reading: Reading, max_marks: float) -> List[float]:
    """Each piece's marks. ValueError when there are too few to split."""
    groups = reading[0]
    if _trust(reading, max_marks) == 3:
        return [share for n, value in groups for share in ([value] if n == 1 else checks.split_marks(value, [1] * n))]
    return checks.split_marks(max_marks, [value / n for n, value in groups for _ in range(n)])


def part_marks(text: str, tokens: List[Token], qp: QuestionParts,
               max_marks: float) -> Tuple[QuestionParts, Optional[List[float]]]:
    """
    The question's parts, and the marks of each when the question states them for all of its two or more
    parts (else None). `text` and `tokens` come from read_marks, `qp` from splitting that text.

    Marks that add up to `max_marks` are used exactly, otherwise as weights. "(a) Define X and explain Y.
    (8 marks)" gives two parts 4 each. An opening instruction with marks of its own ("Define X. (4 marks)
    Explain Y. (8 marks) ...") is a part, not an introduction.
    """
    pieces = [piece for group in qp.pieces for piece in group]
    found: List[Tuple[QuestionParts, Reading]] = []
    if qp.framing:
        as_part = QuestionParts.of([qp.framing] + pieces, table_sentences=qp.table_sentences)
        found += [(as_part, r) for r in _readings(_starts(text, [qp.framing] + pieces), tokens) if r[0][0][0] == 1]
    found += [(qp, r) for r in _readings(_starts(text, pieces), tokens)]
    if not found:
        return qp, None
    parts, reading = max(found, key=lambda f: _trust(f[1], max_marks))  # the first of equals
    if not _trust(reading, max_marks):
        return qp, None
    try:
        shares = iter(_shares(reading, max_marks))
    except ValueError:
        return qp, None
    return parts, [sum(next(shares) for _ in group) for group in parts.pieces]
