"""
The marks a question states: "Explain X. (8 marks) Discuss Y. (12 marks) (20 marks)". They are not part of
the question's wording, so they are taken out before it is split, searched or put in a prompt; and when
every part states its own, they decide how the question's marks are shared.
"""
import re
from typing import Iterator, List, Optional, Tuple

from backend.app.services.rubric_generation import checks
from backend.app.services.rubric_generation.parts import QuestionParts, ends_with_letter, is_instruction, without_letter

Token = Tuple[int, float]  # the marks token's place in the text it was taken out of, and its value
Reading = Tuple[List[Tuple[int, float]], List[float]]

# The brackets AssessmentDocumentParser.STATED_MARKS_PATTERN reads a question's total from, and "(Total: 20 marks)"
_BRACKETED = re.compile(
    r"(?i)[(\[]\s*(?:total\b[^()\[\]]*?)?(\d+(?:\.\d+)?)\s*(?:marks?|pts?|points?)\.?\s*[)\]]")
# "... 20 marks" without brackets counts only at the very end, where it is the question's total
_TRAILING = re.compile(r"(?i)\s*(?:\btotal\s*:?\s*)?(?<![\w.])\d+(?:\.\d+)?\s*marks?\s*\.?\s*$")


def _join(before: str, after: str) -> str:
    """Two stretches of the question with a marks token taken out between them. The token ends a line, and the
    sentence too when a new one follows: "Explain X (8 marks) Discuss Y". A title stays one."""
    after = after.strip()
    if after.startswith(".") and before.endswith((".", "?", "!")):
        after = after[1:].strip()  # "Explain X. (20 marks)."
    if not before or not after:
        return before + after
    if after[0] in ".,;:?!":
        return before + after
    lettered = without_letter(after) != after
    if ends_with_letter(before):
        if not lettered:  # "Explain X (b) [8 marks] Discuss Y": the letter starts the next line
            before = re.sub(r" (?=\S+$)", "\n", before)
    elif (after[0].isupper() or lettered) and before[-1] not in ".,;:?!" and not _is_title(before):
        before += "."
    return before + "\n" + after


def _is_title(text: str) -> bool:
    """True for the question's first words when they are no sentence and ask nothing: "Question 1"."""
    return not (re.search(r"\n|[.?!]\s", text) or is_instruction(text) or without_letter(text) != text)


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


def _readings(text: str, starts: List[int], tokens: List[Token]) -> Iterator[Reading]:
    """
    The ways to read the tokens as the pieces' marks: written after the pieces they are for, or before them.
    A reading is [(number of pieces, their marks)], covering every piece, and the tokens that are for none:
    the question's total, or a subtotal. A token with text but no piece of its own ("(2 marks) Give an
    example. (8 marks)") is first read as more marks for the piece before it, then as for none.
    """
    places = [place for place, _ in tokens]
    after = list(zip([0] + places, places))
    before = list(zip(places, places[1:] + [len(text) + 1]))
    for stretches in (after, before):
        for text_counts in (True, False):
            groups: List[Tuple[int, float]] = []
            spare: List[float] = []
            for (begin, end), (_, value) in zip(stretches, tokens):
                n = sum(begin <= start < end for start in starts)
                if n:
                    groups.append((n, value))
                elif text_counts and groups and re.search(r"\w", without_letter(text[begin:end] + " ")):
                    groups[-1] = (groups[-1][0], groups[-1][1] + value)
                else:
                    spare.append(value)
            if starts and sum(n for n, _ in groups) == len(starts):
                yield groups, spare


def _trust(reading: Reading, asked_in: List[int], max_marks: float) -> int:
    """How far the numbers bear a reading out, best first; 0 when it can't be used."""
    groups, spare = reading
    total = sum(value for _, value in groups)
    if len(groups) < 2 or not all(value > 0 for _, value in groups):
        return 0
    if abs(total - max_marks) < 1e-6:
        return 3  # they add up to the question's marks
    if any(abs(total - value) < 1e-6 for value in spare):
        return 2  # they add up to the total the paper states
    source = iter(asked_in)
    return int(all(len({next(source) for _ in range(n)}) == 1 for n, _ in groups))  # no two parts share a number


def _shares(reading: Reading, max_marks: float) -> List[float]:
    """Each piece's marks. ValueError when there are too few to split."""
    groups = reading[0]
    if abs(sum(value for _, value in groups) - max_marks) < 1e-6:
        return [share for n, value in groups for share in ([value] if n == 1 else checks.split_marks(value, [1] * n))]
    return checks.split_marks(max_marks, [value / n for n, value in groups for _ in range(n)])


def _with_openings(qp: QuestionParts, n: int) -> QuestionParts:
    """The question with the last `n` of its openings as parts too."""
    rest = qp.openings[:-n] + [qp.context[len(" ".join(qp.openings)):].strip()]
    return QuestionParts.of(qp.openings[-n:] + [p for group in qp.pieces for p in group],
                            list(range(-n, 0)) + qp.asked_in, context=" ".join(filter(None, rest)),
                            table_sentences=qp.table_sentences, openings=qp.openings[:-n])


def part_marks(text: str, tokens: List[Token], qp: QuestionParts,
               max_marks: float) -> Tuple[QuestionParts, Optional[List[float]]]:
    """
    The question's parts, and the marks of each when the question states them for all of its two or more
    parts (else None). `text` and `tokens` come from read_marks, `qp` from splitting that text.

    Marks that add up to `max_marks` are used exactly, otherwise as weights. "(a) Define X and explain Y.
    (8 marks)" gives two parts 4 each. An opening with marks of its own ("Give two uses. (4 marks)
    Explain Y. (8 marks) ...") is a part, not an introduction.
    """
    found: List[Tuple[int, QuestionParts, Reading]] = []
    for n in range(len(qp.openings), -1, -1):
        parts = _with_openings(qp, n) if n else qp
        for groups, spare in _readings(text, _starts(text, [p for group in parts.pieces for p in group]), tokens):
            # An opening is a part only with a number of its own, which is not the question's total: that is also
            # written after a title or "Read the notes.".
            if all(pieces == 1 and (is_instruction(opening) or value != max_marks)
                   for opening, (pieces, value) in zip(qp.openings[len(qp.openings) - n:], groups)):
                found.append((_trust((groups, spare), parts.asked_in, max_marks), parts, (groups, spare)))

    trust, parts, reading = max(found, key=lambda f: f[0], default=(0, qp, None))  # the first of equals
    if not trust:
        return qp, None
    try:
        shares = iter(_shares(reading, max_marks))
    except ValueError:
        return qp, None
    return parts, [sum(next(shares) for _ in group) for group in parts.pieces]
