"""
Generate one question's model answer and rubric from the selected textbooks, one part at a time.

Four cases, by what the paper already gave:
- neither: an answer paragraph per covered part (LLM), then one criterion per part (LLM);
- model answer only: the teacher's sentences are assigned to parts and each part's criterion is
  built from them; the answer is returned unchanged and unsupported points only warn;
- criteria only: the model answer is generated, the criteria are returned unchanged, each with a
  warning if the generated answer does not cover it;
- both: returned unchanged, nothing is called.

Every point is checked by the NLI model against the part's passages and paragraph. A failed check
gets one retry of the criterion call, then a warning (or, for an unbacked point or an instruction,
removal).
GenerationTimeout and GenerationUnavailable propagate: a question is generated whole or not at all.
"""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from backend.app.config import settings
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation import checks, llm
from backend.app.services.rubric_generation import parts as parts_mod
from backend.app.services.rubric_generation import passages as passages_mod
from backend.app.services.rubric_generation.passages import Passage

MAX_NAME_WORDS = 8

NOT_BACKED = "Not backed by the selected textbooks: {}"
NOT_STATED = "The model answer does not state: {}"
ITEM_COUNTING = "Uses 'such as'-style wording, which is marked by counting items"
OVERLAPS = "Overlaps with criterion {}"
NO_SENTENCE = "No sentence of the model answer addresses this part"
NOT_COVERED_BY_ANSWER = "The generated model answer may not cover this criterion"
NO_CRITERION = "The model did not return a usable criterion for this part; write it by hand"
NO_FACTS = "No factual point was left after the checks; write this criterion by hand"

MARKS_MISSING = "Enter the question's total marks first."
NO_TEXTBOOK = "Upload a textbook first."


class NothingCovered(Exception):
    """The selected textbooks cover none of the question's parts."""


class GenerationInputError(Exception):
    """The request cannot be generated as given (marks, documents)."""


@dataclass
class GeneratedCriterion:
    name: str
    description: str
    max_marks: float
    sources: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


@dataclass
class GenerationResult:
    model_answer: str
    model_answer_generated: bool
    criteria: List[GeneratedCriterion]
    uncovered_parts: List[str]
    sources: List[Dict[str, Any]]
    model: str


@dataclass
class _Part:
    text: str
    passages: List[Passage]  # empty when retrieval did not cover the part
    paragraph: Optional[str]  # None: nothing to build a criterion from


# --- text helpers ------------------------------------------------------------------------

_SENTENCE_END = re.compile(r"(?<=[.?!])\s+(?=[A-Z0-9(\[\"'])")


# "(20 marks)", "[20 marks]", "20 marks" (optionally with a trailing ".") ending the question. It is the
# question's total, not its wording, so it is kept out of the parts, the search queries and the prompts.
_TRAILING_MARKS = re.compile(
    r"(?i)\s*(?:[(\[]\s*\d+(?:\.\d+)?\s*(?:marks?|pts?|points?)\s*[)\]]"
    r"|(?<![\w.])\d+(?:\.\d+)?\s*marks?)\s*\.?\s*$"
)


def _without_trailing_marks(question_text: str) -> str:
    return _TRAILING_MARKS.sub("", question_text or "")


def _sentences(text: str) -> List[str]:
    out: List[str] = []
    for line in (text or "").splitlines():
        out.extend(s.strip() for s in _SENTENCE_END.split(line.strip()) if s.strip())
    return out


def _premise_units(texts: List[str]) -> List[str]:
    """
    Each sentence and each pair of adjacent sentences of the texts. The NLI model reads at most 256
    tokens and often calls a sentence buried in a long passage "neutral", so whole textbook chunks
    are poor premises; sentence windows keep the check strict but stop it missing stated facts.
    """
    units: List[str] = []
    for text in texts:
        sents = _sentences(text)
        units.extend(sents)
        units.extend(f"{a} {b}" for a, b in zip(sents, sents[1:]))
    return list(dict.fromkeys(units))


def _short_name(text: str) -> str:
    return " ".join(text.split()[:MAX_NAME_WORDS]).rstrip(".?!:;,")


def _sources(passages: List[Passage]) -> List[Dict[str, Any]]:
    seen, out = set(), []
    for p in passages:
        key = (p.document_title, p.page_number)
        if key not in seen:
            seen.add(key)
            out.append({"document_title": p.document_title, "page_number": p.page_number})
    return out


def _union_sources(groups: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    seen, out = set(), []
    for group in groups:
        for s in group:
            key = (s["document_title"], s["page_number"])
            if key not in seen:
                seen.add(key)
                out.append(s)
    return out


# --- steps ---------------------------------------------------------------------------------

def _validate(max_marks: Optional[float], doc_scope: str) -> List[str]:
    if max_marks is None or max_marks <= 0:
        raise GenerationInputError(MARKS_MISSING)
    doc_ids = passages_mod.ready_documents_in_scope(doc_scope)
    if not doc_ids:
        raise GenerationInputError(NO_TEXTBOOK)
    return doc_ids


def _split(question_text: str) -> parts_mod.QuestionParts:
    qp = parts_mod.split_question(question_text)
    if parts_mod.needs_llm_split(qp, question_text):
        lines = llm.split_with_llm(question_text)
        if len(lines) >= 2:
            qp = parts_mod.QuestionParts(context=qp.context, parts=parts_mod._merge_to_limit(lines),
                                         table_sentences=qp.table_sentences)
    return qp


def _retrieve(part: str, context: str, doc_ids: List[str]) -> List[Passage]:
    """The part's passages, or [] when the textbooks do not cover it."""
    found = passages_mod.passages_for((context + " " + part).strip(), doc_ids)
    return found if passages_mod.is_covered(found) else []


def _generate_paragraphs(qp: parts_mod.QuestionParts, doc_ids: List[str]) -> List[_Part]:
    out: List[_Part] = []
    for part in qp.parts:
        found = _retrieve(part, qp.context, doc_ids)
        paragraph = (llm.write_part_answer(part, qp.context, found, qp.table_sentences)
                     if found else None)
        out.append(_Part(part, found, paragraph))
    return out


def _check_marks_fit(max_marks: float, n: int) -> None:
    try:
        checks.split_marks(max_marks, [1] * n)
    except ValueError:
        noun = "part" if n == 1 else "parts"
        raise GenerationInputError(
            f"The question's marks are too few to split across its {n} {noun}.") from None


def _problems(points: List[str], grounding: List[str],
              stated: List[str]) -> Tuple[List[str], List[str], bool, List[str]]:
    return (checks.unsupported_points(points, grounding),
            checks.unsupported_points(points, stated),
            checks.has_item_counting_wording("; ".join(points)),
            checks.not_facts(points))


def _feedback(ungrounded: List[str], unstated: List[str], wording: bool, not_facts: List[str]) -> str:
    notes = []
    if not_facts:
        notes.append("State facts, not instructions: "
                     + "; ".join(f'"{p}"' for p in not_facts)
                     + ". Rewrite each as a short factual statement a student can make.")
    if ungrounded:
        notes.append("These points are not supported by the textbook passages; remove or restate them: "
                     + "; ".join(f'"{p}"' for p in ungrounded) + ".")
    if unstated:
        notes.append("These points are not stated in the model answer; use only what it says: "
                     + "; ".join(f'"{p}"' for p in unstated) + ".")
    if wording:
        notes.append('Do not use "such as", "including", "e.g." or "for example"; state each point directly.')
    return " ".join(notes)


def _build_criterion(part: _Part, teacher_answer: bool) -> Tuple[GeneratedCriterion, int]:
    """One checked criterion for a part, and its weight (number of points it is marked on) for the marks split."""
    sources = _sources(part.passages)
    reply = llm.write_criterion(part.text, part.paragraph)
    if reply is None:
        return GeneratedCriterion(_short_name(part.text), "", 0.0, sources, [NO_CRITERION]), 1

    grounding = _premise_units([p.text for p in part.passages])
    stated = _premise_units([part.paragraph])
    points = reply["points"]
    ungrounded, unstated, wording, not_facts = _problems(points, grounding, stated)
    # With a teacher answer, unbacked points only warn (spec B.5), so they neither trigger the retry
    # nor appear in its feedback: a retry asked to remove them could silently drop the teacher's points.
    retry_ungrounded = [] if teacher_answer else ungrounded
    if retry_ungrounded or unstated or wording or not_facts:
        retry = llm.write_criterion(part.text, part.paragraph,
                                    _feedback(retry_ungrounded, unstated, wording, not_facts))
        if retry is not None:
            reply, points = retry, retry["points"]
            ungrounded, unstated, wording, not_facts = _problems(points, grounding, stated)

    # An instruction ("Describe ...") left after the retry is not something a student can state, and the
    # grader would mark it as if it were: it is dropped, in both cases (the wording is the model's, not
    # the teacher's). With nothing factual left the criterion comes back blank for the teacher to write.
    points = [p for p in points if p not in not_facts]
    if not points:
        return GeneratedCriterion(_short_name(reply["name"]), "", 0.0, sources, [NO_FACTS]), 1
    ungrounded = [p for p in ungrounded if p in points]

    warnings: List[str] = []
    if ungrounded:
        if teacher_answer or len(ungrounded) == len(points):
            warnings += [NOT_BACKED.format(p) for p in ungrounded]
        else:
            points = [p for p in points if p not in ungrounded]
    warnings += [NOT_STATED.format(p) for p in unstated if p in points]
    description = "; ".join(points)
    if checks.has_item_counting_wording(description):
        warnings.append(ITEM_COUNTING)
    criterion = GeneratedCriterion(_short_name(reply["name"]), description, 0.0, sources, warnings)
    # A teacher's points are the teacher's, backed or not, so each one counts. A generated criterion is
    # weighted by its backed points only (at least 1): one whose points are all unbacked is kept, with
    # warnings, but must not outweigh the criteria the textbook supports.
    if teacher_answer:
        weight = len(points)
    else:
        weight = max(1, len([p for p in points if p not in ungrounded]))
    return criterion, weight


def _warn_overlaps(criteria: List[GeneratedCriterion]) -> None:
    idx = [i for i, c in enumerate(criteria) if c.description]
    descriptions = [criteria[i].description for i in idx]
    for j in checks.overlapping(descriptions):
        for i in range(j):
            if checks.overlapping([descriptions[i], descriptions[j]]):
                criteria[idx[j]].warnings.append(OVERLAPS.format(idx[i] + 1))
                break


def _assign_sentences(sentences: List[str], part_texts: List[str]) -> List[List[str]]:
    """Each sentence goes to the part it is most similar to (MiniLM cosine), in answer order."""
    assigned: List[List[str]] = [[] for _ in part_texts]
    if len(part_texts) == 1:
        assigned[0] = list(sentences)
        return assigned
    part_embs = np.asarray(ModelsLoader.encode_texts(part_texts))
    sent_embs = np.asarray(ModelsLoader.encode_texts(sentences))
    best = (sent_embs @ part_embs.T).argmax(axis=1)
    for sentence, k in zip(sentences, best):
        assigned[int(k)].append(sentence)
    return assigned


def _rubric_from_parts(parts: List[_Part], max_marks: float, teacher_answer: bool) -> List[GeneratedCriterion]:
    built = [_build_criterion(p, teacher_answer) for p in parts]
    criteria = [c for c, _ in built]
    _warn_overlaps(criteria)
    marks = checks.split_marks(max_marks, [w or 1 for _, w in built])
    for c, m in zip(criteria, marks):
        c.max_marks = m
    return criteria


# --- the four cases ------------------------------------------------------------------------

def _neither(question_text: str, max_marks: float, doc_ids: List[str]) -> GenerationResult:
    qp = _split(question_text)
    generated = _generate_paragraphs(qp, doc_ids)
    covered = [p for p in generated if p.paragraph]
    if not covered:
        raise NothingCovered()
    _check_marks_fit(max_marks, len(covered))
    criteria = _rubric_from_parts(covered, max_marks, teacher_answer=False)
    return GenerationResult(
        model_answer="\n\n".join(p.paragraph for p in covered),
        model_answer_generated=True,
        criteria=criteria,
        uncovered_parts=[p.text for p in generated if not p.paragraph],
        sources=_union_sources([c.sources for c in criteria]),
        model=settings.OLLAMA_MODEL,
    )


def _teacher_answer(question_text: str, max_marks: float, doc_ids: List[str],
                    model_answer: str) -> GenerationResult:
    qp = _split(question_text)
    assigned = _assign_sentences(_sentences(model_answer), qp.parts)
    parts: List[_Part] = []
    unaddressed: List[int] = []  # part indexes with no sentence
    owner: List[int] = []  # part index of each built part
    for k, (part, sents) in enumerate(zip(qp.parts, assigned)):
        # Spec B.5: the teacher's answer is the authority, so a part the textbook does not cover still
        # gets a criterion from the teacher's sentences (with "Not backed" warnings), is not listed as
        # uncovered, and NothingCovered is never raised here.
        if not sents:
            unaddressed.append(k)
            continue
        parts.append(_Part(part, _retrieve(part, qp.context, doc_ids), " ".join(sents)))
        owner.append(k)
    _check_marks_fit(max_marks, len(parts))
    criteria = _rubric_from_parts(parts, max_marks, teacher_answer=True)
    for k in unaddressed:
        preceding = [i for i, o in enumerate(owner) if o < k]
        target = criteria[preceding[-1]] if preceding else criteria[0]
        target.warnings.append(f"{NO_SENTENCE}: {qp.parts[k]}")
    return GenerationResult(
        model_answer=model_answer,
        model_answer_generated=False,
        criteria=criteria,
        uncovered_parts=[qp.parts[k] for k in unaddressed],
        sources=_union_sources([c.sources for c in criteria]),
        model=settings.OLLAMA_MODEL,
    )


def _given_criteria(c: Dict[str, Any]) -> GeneratedCriterion:
    return GeneratedCriterion(c.get("name", ""), c.get("description", ""), c.get("max_marks"), [], [])


def _criteria_only(question_text: str, doc_ids: List[str],
                   criteria: List[Dict[str, Any]]) -> GenerationResult:
    qp = _split(question_text)
    generated = _generate_paragraphs(qp, doc_ids)
    covered = [p for p in generated if p.paragraph]
    if not covered:
        raise NothingCovered()
    model_answer = "\n\n".join(p.paragraph for p in covered)
    premises = _premise_units([p.paragraph for p in covered])
    out = [_given_criteria(c) for c in criteria]
    for c in out:
        # A description is covered when every one of its "; "-separated points is entailed.
        points = [s.strip() for s in (c.description or "").split(";") if s.strip()]
        if points and checks.unsupported_points(points, premises):
            c.warnings.append(NOT_COVERED_BY_ANSWER)
    return GenerationResult(
        model_answer=model_answer,
        model_answer_generated=True,
        criteria=out,
        uncovered_parts=[p.text for p in generated if not p.paragraph],
        sources=_union_sources([_sources(p.passages) for p in covered]),
        model=settings.OLLAMA_MODEL,
    )


def generate_for_question(question_text: str, max_marks: float, doc_scope: str,
                          model_answer: Optional[str] = None,
                          criteria: Optional[List[Dict[str, Any]]] = None) -> GenerationResult:
    has_answer = bool(model_answer and model_answer.strip())
    has_criteria = bool(criteria)
    if has_answer and has_criteria:
        return GenerationResult(model_answer, False, [_given_criteria(c) for c in criteria], [], [], "")

    doc_ids = _validate(max_marks, doc_scope)
    question_text = _without_trailing_marks(question_text)
    if has_answer:
        return _teacher_answer(question_text, max_marks, doc_ids, model_answer)
    if has_criteria:
        return _criteria_only(question_text, doc_ids, criteria)
    return _neither(question_text, max_marks, doc_ids)
