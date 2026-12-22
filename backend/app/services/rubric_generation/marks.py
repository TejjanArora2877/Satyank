"""
The marks a question states: "Explain X. (8 marks) Discuss Y. (12 marks) (20 marks)". They are not part of
the question's wording, so they are taken out before it is split, searched or put in a prompt; and when
every part states its own, they decide how the question's marks are shared.
"""
import re
from typing import List, Optional, Tuple

from backend.app.services.rubric_generation import checks

_BRACKETED = re.compile(r"(?i)[(\[]\s*(\d+(?:\.\d+)?)\s*(?:marks?|pts?|points?)\s*[)\]]")
# "... 20 marks" without brackets counts only at the very end, where it is the question's total
_TRAILING = re.compile(r"(?i)\s*(?<![\w.])\d+(?:\.\d+)?\s*marks?\s*\.?\s*$")

# How many opening words of a part are looked for in the question
_OPENING_WORDS = 10


def _join(before: str, after: str) -> str:
    """Two stretches of the question with a marks token taken out between them."""
    after = after.strip()
    if after.startswith(".") and before.endswith((".", "?", "!")):
        after = after[1:].strip()  # "Explain X. (20 marks)."
    if not before or not after:
        return before + after
    return before + ("" if after[0] in ".,;:?!" else " ") + after


def read_marks(question_text: str) -> Tuple[str, List[Tuple[int, float]]]:
    """The question on one line without its marks tokens, and each bracketed token's place in it and value."""
    raw = " ".join((question_text or "").split())
    text, tokens, done = "", [], 0
    for m in _BRACKETED.finditer(raw):
        text = _join(text, raw[done:m.start()])
        tokens.append((len(text), float(m.group(1))))
        done = m.end()
    return _TRAILING.sub("", _join(text, raw[done:])), tokens


def _place(text: str, part: str, start: int = 0) -> int:
    """
    Where the part begins in the question, from `start` on; -1 when it is not there. Parts merged into one
    are not an exact stretch of the question (a "(b)" stood between them), so fewer words are tried too.
    """
    words = part.lower().split()[:_OPENING_WORDS]
    for n in range(len(words), min(2, len(words)) - 1, -1):
        at = text.lower().find(" ".join(words[:n]), start) if n else -1
        if at >= 0:
            return at
    return -1


def stated_before(text: str, tokens: List[Tuple[int, float]], part: str, max_marks: float) -> bool:
    """True if what the question says before the part has marks of its own (not the question's total)."""
    at = _place(text, part)
    return any(0 < place <= at and value < max_marks for place, value in tokens)


def part_marks(text: str, tokens: List[Tuple[int, float]], parts: List[str],
               max_marks: float) -> Optional[List[float]]:
    """
    Each part's marks when every one of two or more parts states its own, else None. `text` and `tokens`
    come from read_marks. Marks that add up to `max_marks` are used exactly; otherwise they are weights
    (None when `max_marks` is too small to split).
    """
    if len(parts) < 2:
        return None
    starts: List[int] = []
    for part in parts:
        at = _place(text, part, starts[-1] + 1 if starts else 0)
        if at < 0:
            return None
        starts.append(at)
    stated = [[v for place, v in tokens if start < place <= end]
              for start, end in zip(starts, starts[1:] + [len(text) + 1])]
    if not all(values and all(v > 0 for v in values) for values in stated):
        return None
    # A part merged from several (parts.MAX_PARTS) has several tokens; a last extra one is the question's total.
    candidates = [stated]
    if len(stated[-1]) > 1:
        candidates.append(stated[:-1] + [stated[-1][:-1]])
    for candidate in candidates:
        marks = [sum(values) for values in candidate]
        if abs(sum(marks) - max_marks) < 1e-6:
            return marks
    try:
        return checks.split_marks(max_marks, [values[0] for values in stated])
    except ValueError:
        return None
