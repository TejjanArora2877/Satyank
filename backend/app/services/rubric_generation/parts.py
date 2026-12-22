"""Split a question into parts (code only; the LLM fallback lives elsewhere).

Each part is the question's own wording (a substring of the whitespace-
normalised question), because it is later used as a search query and as an
LLM prompt.
"""
import re
from dataclasses import dataclass, field
from typing import List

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
_SENTENCE_SPLIT = re.compile(r"(?<=[.?!])\s+(?=[A-Z(]|\d+[.)]\s)")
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
_TABLE_SENTENCE = re.compile(r"^For [^,]+, .+ (is|are) .+\.$")
_LETTER_MARKER = re.compile(r"^(?:\(\d+\)|\d+[.)]|\([a-hA-H]\)|\((?:i|ii|iii|iv|v|vi)\)|(?:i|ii|iii|iv|v|vi)\.)\s+")


@dataclass
class QuestionParts:
    context: str = ""
    parts: List[str] = field(default_factory=list)
    table_sentences: List[str] = field(default_factory=list)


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


def _merge_to_limit(parts: List[str]) -> List[str]:
    parts = list(parts)
    while len(parts) > MAX_PARTS:
        i = min(range(len(parts) - 1), key=lambda k: len(parts[k]) + len(parts[k + 1]))
        parts[i:i + 2] = [parts[i] + " " + parts[i + 1]]
    return parts


def split_question(question_text: str) -> QuestionParts:
    text = re.sub(r"\s+", " ", question_text or "").strip()
    if not text:
        return QuestionParts()

    sentences: List[str] = []
    pending = ""
    for s in (x.strip() for x in _SENTENCE_SPLIT.split(text)):
        if not s:
            continue
        if _MARKER_ONLY.match(s):  # "1." isolated by the split: join to what follows
            pending = (pending + " " + s).strip()
            continue
        sentences.append((pending + " " + s).strip())
        pending = ""
    if pending:
        sentences.append(pending)
    # Table sentences are recognised first so that nothing inside them is split.
    table = [s for s in sentences if _TABLE_SENTENCE.match(s)]
    body = [s for s in sentences if not _TABLE_SENTENCE.match(s)]

    leading: List[str] = []
    groups: List[List[str]] = []  # one list of pieces per part-sentence
    first_is_lettered = False
    for s in body:
        if _is_part_sentence(s):
            if not groups:
                first_is_lettered = bool(_LETTER_MARKER.match(s))
            s = _LETTER_MARKER.sub("", s, count=1)
            groups.append(_split_coordinated(s) or [s])
        elif groups:
            groups[-1][-1] += " " + s  # continuation of the previous part
        else:
            leading.append(s)

    if not groups:
        whole = " ".join(body) if body else text
        return QuestionParts(context="", parts=[whole], table_sentences=table)

    context_sentences = list(leading)
    # Opening instruction sentence (a single piece) followed by 2+ parts is framing, unless it is lettered.
    if (
        not leading
        and not first_is_lettered
        and len(groups[0]) == 1
        and _STARTS_VERB.match(groups[0][0])
        and sum(len(g) for g in groups[1:]) >= 2
    ):
        context_sentences.append(groups[0][0])
        groups = groups[1:]

    parts = _merge_to_limit([p for g in groups for p in g])
    return QuestionParts(
        context=" ".join(context_sentences), parts=parts, table_sentences=table
    )


def needs_llm_split(qp: QuestionParts, question_text: str) -> bool:
    return len(qp.parts) == 1 and len((question_text or "").split()) > LLM_SPLIT_MIN_WORDS
