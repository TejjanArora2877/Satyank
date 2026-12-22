"""Split a question into parts (code only; the LLM fallback lives elsewhere).

Each part is the question's own wording (a substring of the whitespace-
normalised question), because it is later used as a search query and as an
LLM prompt.
"""
import re
from dataclasses import dataclass, field
from typing import List, Optional

from backend.app.services.rubric_generation.rows import table_rows

INSTRUCTION_VERBS = (
    "explain", "describe", "compare", "contrast", "distinguish", "discuss",
    "analyse", "analyze", "examine", "evaluate", "define", "outline",
    "justify", "show", "derive", "prove", "list", "state", "identify",
    "illustrate", "synthesize", "synthesise", "summarise", "summarize",
    "assess",
)
QUESTION_WORDS = ("how", "why", "what", "which")

MAX_PARTS = 5
LLM_SPLIT_MIN_WORDS = 40

_VERB_ALT = "|".join(INSTRUCTION_VERBS)
_INSTRUCTION = rf"(?:{_VERB_ALT}|{'|'.join(QUESTION_WORDS)})\b"
_STARTS_INSTRUCTION = re.compile(rf"^{_INSTRUCTION}", re.IGNORECASE)
_STARTS_VERB = re.compile(rf"^(?:{_VERB_ALT})\b", re.IGNORECASE)
# What a part is lettered with: "(a)", "a)", "a.", "(iv)", "iv.", "(1)", "1)", "1." (not "A.": that is an initial)
_LETTER = r"(?:\(?(?:\d{1,2}|[a-hA-H]|i{1,3}|iv|vi{0,3}|ix|x)\)|(?:\d{1,2}|[a-h]|i{1,3}|iv|vi{0,3}|ix|x)\.)"
_LETTERED = re.compile(rf"^(?:{_LETTER}\s+)+")
_LETTER_ONLY = re.compile(rf"^{_LETTER}$")
# Sentences end at a full stop. Before a lettered part they also end at a line break, and at a colon when
# an instruction follows.
_SENTENCE_SPLIT = re.compile(
    rf"(?<=[.?!])\s+(?=[A-Z(]|{_LETTER}\s)|\s*\n\s*(?={_LETTER}\s)|(?<=:)\s+(?={_LETTER}\s+(?i:{_INSTRUCTION}))"
)
# A coordinated instruction verb must be followed by a clause opener, so that
# verbs used as nouns ("the array, list and tree") do not split a list.
_OPENERS = (
    "the|a|an|between|how|why|what|whether|which|its|their|each|all|any|both"
    "|these|those|this|that"
)
_COORDINATED = re.compile(
    rf"[,;]\s*(?:and\s+)?(?=(?i:(?:{_VERB_ALT})\s+(?:(?:{_OPENERS})\b|\d))"
    rf"|(?i:(?:{_VERB_ALT}))\s+[A-Z])"
)


@dataclass
class QuestionParts:
    context: str = ""
    parts: List[str] = field(default_factory=list)
    table_sentences: List[str] = field(default_factory=list)
    # The question's own parts behind each of `parts`: several where short ones were merged (MAX_PARTS)
    pieces: List[List[str]] = field(default_factory=list)
    # For each piece, which lettered part it is from (without letters: which sentence)
    asked_in: List[int] = field(default_factory=list)
    openings: List[str] = field(default_factory=list)  # what stands before the first part: a heading, an introduction

    @classmethod
    def of(cls, pieces: List[str], asked_in: Optional[List[int]] = None, **fields) -> "QuestionParts":
        """From the question's own parts, merged down to MAX_PARTS."""
        merged = _merge_to_limit(pieces)
        return cls(parts=[" ".join(group) for group in merged], pieces=merged,
                   asked_in=asked_in or list(range(len(pieces))), **fields)


@dataclass
class _Asked:
    """A sentence that asks something, with the text after it."""
    letters: List[str]  # what it is lettered with: ["a", "i"] for "(a) (i) Explain ..."
    pieces: List[str]


def is_instruction(s: str) -> bool:
    return bool(_STARTS_INSTRUCTION.match(s) or s.endswith("?"))


def without_letter(s: str) -> str:
    """The text without the letter or number of its part in front: "(a) Explain X." -> "Explain X."."""
    return _LETTERED.sub("", s.lstrip(), count=1)


def ends_with_letter(s: str) -> bool:
    """True if the text ends with the letter of a part whose wording is still to come: "... (b)"."""
    return bool(_LETTER_ONLY.match((s.split() or [""])[-1]))


def _opens_inner_list(letters: List[str], after: List[str]) -> bool:
    """True for "(i)", "(1)" or "(a)" after a letter of another kind; "(i)" after "(h)" is the next letter."""
    return bool(letters and after) and letters[0] in ("a", "i", "1") and after[-1] not in (letters[0], "h")


def _split_coordinated(s: str) -> List[str]:
    # Split only at depth 0: never inside parentheses.
    depth_at = []
    depth = 0
    for ch in s:
        depth_at.append(depth)
        depth += (ch == "(") - (ch == ")" and depth > 0)
    pieces, start = [], 0
    for m in _COORDINATED.finditer(s):
        if depth_at[m.start()] == 0:
            pieces.append(s[start:m.start()])
            start = m.end()
    pieces.append(s[start:])
    return [p.strip() for p in pieces if p.strip()]


def _merge_to_limit(pieces: List[str]) -> List[List[str]]:
    """The pieces in at most MAX_PARTS groups: the two shortest neighbours are put together until it fits."""
    groups = [[p] for p in pieces]
    length = [len(p) for p in pieces]
    while len(groups) > MAX_PARTS:
        i = min(range(len(groups) - 1), key=lambda k: length[k] + length[k + 1])
        groups[i:i + 2] = [groups[i] + groups[i + 1]]
        length[i:i + 2] = [length[i] + 1 + length[i + 1]]
    return groups


def _sentences(text: str) -> List[str]:
    sentences: List[str] = []
    pending = ""
    for s in (" ".join(x.split()) for x in _SENTENCE_SPLIT.split(text)):
        if not s:
            continue
        if _LETTER_ONLY.match(s):  # "1." isolated by the split: join to what follows
            pending = (pending + " " + s).strip()
            continue
        sentences.append((pending + " " + s).strip())
        pending = ""
    if pending:
        sentences.append(pending)
    return sentences


def _heading(lines: List[str]) -> str:
    """The first line, when it is a title without a full stop above the first instruction; else ""."""
    if (len(lines) > 1 and not lines[0].endswith((".", "?", "!", ",", ";")) and re.match(_INSTRUCTION, lines[1].lower())
            and lines[1][0].isupper() and not _LETTER_ONLY.match(lines[0]) and not _LETTERED.match(lines[0])
            and not is_instruction(lines[0])):
        return lines[0]
    return ""


def split_question(question_text: str) -> QuestionParts:
    lines = [" ".join(line.split()) for line in (question_text or "").splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return QuestionParts()

    # Table rows are recognised first, so that nothing inside them is split. The app writes each on a line of
    # its own, which keeps a cell with a full stop in it whole ("Roe v. Wade"); pasted text may have lost that.
    table = table_rows(lines)
    text = [line for line in lines if line not in table]
    heading = _heading(text)
    sentences = _sentences("\n".join(text[1:] if heading else text))
    if not table:
        table = table_rows(sentences)
        sentences = [s for s in sentences if s not in table]

    leading: List[str] = []
    asked: List[_Asked] = []
    for s in sentences:
        lettered = _LETTERED.match(s)
        wording = s[lettered.end():] if lettered else s
        if lettered or is_instruction(s):
            letters = re.findall(r"\w+", lettered.group().lower()) if lettered else []
            asked.append(_Asked(letters, _split_coordinated(wording) or [wording]))
        elif asked:
            asked[-1].pieces[-1] += " " + s  # continuation of the previous part
        else:
            leading.append(s)

    if not asked:
        return QuestionParts.of([" ".join(sentences or lines)], table_sentences=table)

    # An opening instruction (a single piece) followed by 2+ parts introduces them, unless it is the first of the
    # lettered parts. A number that is the question's own is no part letter.
    opening = " ".join(leading)
    first, others = asked[0], asked[1:]
    if (
        not leading
        and not (first.letters and any(a.letters for a in others) and not _opens_inner_list(others[0].letters, first.letters))
        and len(first.pieces) == 1
        and _STARTS_VERB.match(first.pieces[0])
        and sum(len(a.pieces) for a in others) >= 2
    ):
        opening = first.pieces[0]
        asked = others

    # "(b) Consider a stack. (i) ... (ii) ...": the text above an inner list is not a part either.
    above: List[str] = []
    parts: List[_Asked] = []
    for a, following in zip(asked, asked[1:] + [_Asked([], [])]):
        stem = " ".join(a.pieces)
        if _opens_inner_list(following.letters, a.letters) and (stem.endswith(":") or not is_instruction(stem)):
            above.append(stem)
        else:
            parts.append(a)

    asked_in: List[int] = []
    for i, a in enumerate(parts):
        same = i > 0 and not a.letters and any(b.letters for b in parts[:i])  # still under the last letter
        asked_in += [asked_in[-1] if same else i] * len(a.pieces)
    openings = [x for x in (heading, opening) if x]
    return QuestionParts.of([p for a in parts for p in a.pieces], asked_in, context=" ".join(openings + above),
                            table_sentences=table, openings=openings)


def needs_llm_split(qp: QuestionParts, question_text: str) -> bool:
    return len(qp.parts) == 1 and len((question_text or "").split()) > LLM_SPLIT_MIN_WORDS
