"""Split a question into parts (code only; the LLM fallback lives elsewhere).

Each part is the question's own wording (a substring of the whitespace-
normalised question), because it is later used as a search query and as an
LLM prompt.
"""
import re
from dataclasses import dataclass, field
from typing import List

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
_STARTS_INSTRUCTION = re.compile(
    rf"^(?:{_VERB_ALT}|{'|'.join(QUESTION_WORDS)})\b", re.IGNORECASE
)
_STARTS_VERB = re.compile(rf"^(?:{_VERB_ALT})\b", re.IGNORECASE)
_MARKER = r"(?:\(\d+\)|\d+[.)]|\([a-hA-H]\)|\((?:i|ii|iii|iv|v|vi)\)|(?:i|ii|iii|iv|v|vi)\.)\s+"
_LETTER_MARKER = re.compile(rf"^{_MARKER}")
# A sentence also ends before a lettered part that follows a heading: a line break or a colon, no full stop.
_SENTENCE_SPLIT = re.compile(
    r"(?<=[.?!])\s+(?=[A-Z(]|\d+[.)]\s)"
    rf"|(?:(?<=:)\s+|\s*\n\s*)(?={_MARKER}(?i:{_VERB_ALT}|{'|'.join(QUESTION_WORDS)})\b)"
)
_MARKER_ONLY = re.compile(r"^\d+[.)]$")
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
    framing: str = ""  # the context, when it is an instruction taken as an introduction to the parts

    @classmethod
    def of(cls, pieces: List[str], **fields) -> "QuestionParts":
        """From the question's own parts, merged down to MAX_PARTS."""
        merged = _merge_to_limit(pieces)
        return cls(parts=[" ".join(group) for group in merged], pieces=merged, **fields)


def _is_part_sentence(s: str) -> bool:
    return bool(
        _LETTER_MARKER.match(s) or _STARTS_INSTRUCTION.match(s) or s.endswith("?")
    )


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
        if _MARKER_ONLY.match(s):  # "1." isolated by the split: join to what follows
            pending = (pending + " " + s).strip()
            continue
        sentences.append((pending + " " + s).strip())
        pending = ""
    if pending:
        sentences.append(pending)
    return sentences


def split_question(question_text: str) -> QuestionParts:
    lines = [" ".join(line.split()) for line in (question_text or "").splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return QuestionParts()

    # Table rows are recognised first, so that nothing inside them is split. The app writes each on a line of
    # its own, which keeps a cell with a full stop in it whole ("Roe v. Wade"); pasted text may have lost that.
    table = table_rows(lines)
    sentences = _sentences("\n".join(line for line in lines if line not in table))
    if not table:
        table = table_rows(sentences)
        sentences = [s for s in sentences if s not in table]

    leading: List[str] = []
    groups: List[List[str]] = []  # one list of pieces per part-sentence
    lettered: List[bool] = []
    for s in sentences:
        if _is_part_sentence(s):
            lettered.append(bool(_LETTER_MARKER.match(s)))
            s = _LETTER_MARKER.sub("", s, count=1)
            groups.append(_split_coordinated(s) or [s])
        elif groups:
            groups[-1][-1] += " " + s  # continuation of the previous part
        else:
            leading.append(s)

    if not groups:
        return QuestionParts.of([" ".join(sentences or lines)], table_sentences=table)

    # An opening instruction sentence (a single piece) followed by 2+ parts is framing, unless it is the first
    # of the lettered parts. (A single letter or number is the question's own.)
    framing = ""
    if (
        not leading
        and not (lettered[0] and any(lettered[1:]))
        and len(groups[0]) == 1
        and _STARTS_VERB.match(groups[0][0])
        and sum(len(g) for g in groups[1:]) >= 2
    ):
        framing = groups.pop(0)[0]

    return QuestionParts.of([p for g in groups for p in g], context=framing or " ".join(leading),
                            table_sentences=table, framing=framing)


def needs_llm_split(qp: QuestionParts, question_text: str) -> bool:
    return len(qp.parts) == 1 and len((question_text or "").split()) > LLM_SPLIT_MIN_WORDS
