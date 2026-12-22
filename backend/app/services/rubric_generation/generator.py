"""
Generate one question's model answer and rubric from the selected textbooks, one part at a time.

Four cases, by what the paper already gave:
- neither: an answer paragraph per covered part (LLM), then criteria built from those answers;
- model answer only: the teacher's sentences are assigned to parts and each part's criterion is
  built from them; the answer is returned unchanged and unbacked sentences only warn;
- criteria only: the model answer is generated, the criteria are returned unchanged, each with a
  warning if the generated answer does not cover it;
- both: returned unchanged, nothing is called.

The grader marks a criterion fact by fact. A generated criterion's facts are those the LLM lists for its
part's answer that pass the checks in facts.py. A table in the question that the textbook backs is marked
row by row instead, one criterion each: the grader takes half a criterion away for a contradiction, so
with all rows in one criterion a single misread cell would cost half the table.
A teacher's sentences are all kept, with warnings.
GenerationTimeout and GenerationUnavailable propagate: a question is generated whole or not at all.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

import numpy as np

from backend.app.config import settings
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation import checks, facts, llm, tables
from backend.app.services.rubric_generation import marks as marks_mod
from backend.app.services.rubric_generation import parts as parts_mod
from backend.app.services.rubric_generation import passages as passages_mod
from backend.app.services.rubric_generation.passages import Passage
from backend.app.services.rubric_generation.tables import QuestionTable
from backend.app.services.rubric_generation.windows import premise_units, sentences

MAX_NAME_WORDS = 8

NOT_BACKED = "Not backed by the selected textbooks: {}"
ITEM_COUNTING = "Uses 'such as'-style wording, which is marked by counting items"
OVERLAPS = "Overlaps with criterion {}"
NO_SENTENCE = "No sentence of the model answer addresses this part"
NOT_COVERED_BY_ANSWER = "The generated model answer may not cover this criterion"
NO_FACTS = "No factual point was left after the checks; write this criterion by hand"
PART_NOT_COVERED = "The selected textbooks don't cover this part; write this criterion by hand"
ONE_FACT = "Rests on one fact: a student gets all of its marks or none. Consider adding more."
TABLE_ROWS = ("These {} criteria come from the table in the question. "
              "A student who copies the table can earn their {}.")
TABLE_IN_ONE = ("This criterion comes from the table in the question. "
                "A student who copies the table can earn its {}.")
TABLE_NOT_MARKED = "The table in the question is not marked: the textbook doesn't back most of its rows."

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
class _Question:
    context: str  # what it says before its parts
    parts: List[str]
    rows: List[str]  # its sentences in table-row form
    marks: Optional[List[float]]  # each part's marks, when every part states its own


@dataclass
class _Part:
    text: str
    passages: List[Passage]  # what its answer is written from; empty when the textbooks do not cover it
    paragraph: Optional[str]  # its answer; None when there is none


# --- text helpers ------------------------------------------------------------------------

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


def _marks_text(marks: float) -> str:
    return f"{marks:g} mark{'' if marks == 1 else 's'}"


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


def _read_question(question_text: str, max_marks: Optional[float]) -> _Question:
    text, tokens = marks_mod.read_marks(question_text)
    qp = _split(text)
    context, parts = qp.context, qp.parts
    if context and marks_mod.stated_before(text, tokens, parts[0], max_marks or 0):
        # "Define X. (4 marks) Explain Y. (8 marks) ...": an opening sentence with marks of its own is a part
        context, parts = "", parts_mod._merge_to_limit([context] + parts)
    stated = marks_mod.part_marks(text, tokens, parts, max_marks) if max_marks else None
    return _Question(context, parts, qp.table_sentences, stated)


def _find_passages(question: _Question, i: int, doc_ids: List[str]) -> List[Passage]:
    """
    Passages for part `i`, or [] when the textbooks do not cover it. The part's own words come first: the
    question's opening often names chapters or authors, which pulls in the wrong pages. The previous part
    or the opening is put in front only if that finds nothing ("State the manual work it still requires").
    """
    part = question.parts[i]
    queries = [part, f"{question.parts[i - 1]} {part}" if i else part, f"{question.context} {part}".strip()]
    for query in dict.fromkeys(queries):
        found = passages_mod.passages_for(query, doc_ids)
        if passages_mod.is_covered(found):
            return found
    return []


def _answer_parts(question: _Question, table: Optional[QuestionTable], doc_ids: List[str]) -> List[_Part]:
    """An answer paragraph per covered part. The part the table belongs to is also given its rows, and the
    best passage on each row."""
    out: List[_Part] = []
    for i, part in enumerate(question.parts):
        found = _find_passages(question, i, doc_ids)
        rows: List[str] = []
        if table and table.owner == i:
            rows = table.rows
            if found:
                found = _with_new(found, [on_row[0] for on_row in table.passages if on_row])
        paragraph = llm.write_part_answer(part, question.context, found, rows) if found else None
        out.append(_Part(part, found, paragraph))
    return out


def _with_new(passages: List[Passage], more: List[Passage]) -> List[Passage]:
    """`passages`, then those of `more` whose text is not there yet."""
    out = list(passages)
    for p in more:
        if p.text not in {q.text for q in out}:
            out.append(p)
    return out


def _check_marks_fit(max_marks: float, n: int) -> None:
    try:
        checks.split_marks(max_marks, [1] * n)
    except ValueError:
        noun = "part" if n == 1 else "parts"
        raise GenerationInputError(
            f"The question's marks are too few to split across its {n} {noun}.") from None


def _fact_criterion(question: _Question, table: Optional[QuestionTable], part: _Part,
                    marks: float) -> GeneratedCriterion:
    """The criterion of a part marked on the facts of its answer."""
    # Rows of a table are data the question gives; a lone sentence in row form is something it says.
    said = [question.context, *question.parts, *(question.rows if table and not table.is_table else [])]
    kept, backed = facts.choose_facts(part.text, question.context, " ".join(filter(None, said)),
                                      part.paragraph, part.passages)
    warnings = [NO_FACTS] if not kept else [] if backed else [NOT_BACKED.format(f) for f in kept]
    if len(kept) == 1:
        warnings.append(ONE_FACT)
    return GeneratedCriterion(_short_name(part.text), "; ".join(kept), marks, _sources(part.passages), warnings)


def _table_criteria(table: QuestionTable, backed: List[bool], part: _Part, marks: float) -> List[GeneratedCriterion]:
    """One criterion per row, sharing the part's marks; a single one when there are too few marks for that."""
    not_backed = [[] if ok else [NOT_BACKED.format(row)] for row, ok in zip(table.rows, backed)]
    on_unbacked = [on_row[0].text for on_row, ok in zip(table.passages, backed) if on_row and not ok]
    on_backed = [on_row[0] for on_row, ok in zip(table.passages, backed) if on_row and ok]
    own = [p for p in part.passages if p.text not in on_unbacked]
    sources = _sources(_with_new(own, on_backed))
    try:
        shares = checks.split_marks(marks, [1] * len(table.rows))
    except ValueError:
        warnings = [TABLE_IN_ONE.format(_marks_text(marks))] + [w for ws in not_backed for w in ws]
        description = "; ".join(row.rstrip(".") for row in table.rows)
        return [GeneratedCriterion(_short_name(part.text), description, marks, sources, warnings)]
    criteria = [GeneratedCriterion(tables.row_name(row), row, share, sources if ok else [], warnings)
                for row, share, ok, warnings in zip(table.rows, shares, backed, not_backed)]
    criteria[0].warnings.insert(0, TABLE_ROWS.format(len(criteria), _marks_text(marks)))
    return criteria


def _warn_overlaps(criteria: List[GeneratedCriterion], rows: Set[int] = frozenset()) -> None:
    """Warn on criteria that say much the same as an earlier one. Table rows (`rows`: their places) are alike by nature."""
    idx = [i for i, c in enumerate(criteria) if c.description and i not in rows]
    descriptions = [criteria[i].description for i in idx]
    for j in checks.overlapping(descriptions):
        for i in range(j):
            if checks.overlapping([descriptions[i], descriptions[j]]):
                criteria[idx[j]].warnings.append(OVERLAPS.format(idx[i] + 1))
                break


def _make_names_unique(criteria: List[GeneratedCriterion]) -> None:
    """The grader and the saved warnings look a criterion up by its name within the question."""
    used: Set[str] = set()
    for c in criteria:
        name, n = c.name, 1
        while c.name in used:
            n += 1
            c.name = f"{name} ({n})"
        used.add(c.name)


def _assign_sentences(answer: List[str], part_texts: List[str]) -> List[List[str]]:
    """Each sentence goes to the part it is most similar to (MiniLM cosine), in answer order."""
    assigned: List[List[str]] = [[] for _ in part_texts]
    if len(part_texts) == 1:
        assigned[0] = list(answer)
        return assigned
    part_embs = np.asarray(ModelsLoader.encode_texts(part_texts))
    sent_embs = np.asarray(ModelsLoader.encode_texts(answer))
    best = (sent_embs @ part_embs.T).argmax(axis=1)
    for sentence, k in zip(answer, best):
        assigned[int(k)].append(sentence)
    return assigned


def _teacher_rubric(parts: List[_Part], max_marks: float) -> List[GeneratedCriterion]:
    """One criterion per part of a teacher's answer: all of its sentences, each one fact, backed or not.
    Marks are shared by the number of sentences."""
    criteria, weights = [], []
    for part in parts:
        said = sentences(part.paragraph)
        warnings = [NOT_BACKED.format(f) for f in
                    checks.unsupported_points(said, premise_units([p.text for p in part.passages]))]
        description = " ".join(said)
        if checks.has_item_counting_wording(description):
            warnings.append(ITEM_COUNTING)
        name = llm.name_criterion(part.text, said)
        criteria.append(GeneratedCriterion(_short_name(name or part.text), description, 0.0,
                                           _sources(part.passages), warnings))
        weights.append(len(said))
    _warn_overlaps(criteria)
    _make_names_unique(criteria)
    for c, m in zip(criteria, checks.split_marks(max_marks, weights)):
        c.max_marks = m
    return criteria


# --- the four cases ------------------------------------------------------------------------

def _neither(question_text: str, max_marks: float, doc_ids: List[str]) -> GenerationResult:
    question = _read_question(question_text, max_marks)
    table = tables.read_table(question.parts, question.rows, doc_ids)
    parts = _answer_parts(question, table, doc_ids)
    backed = tables.backed_rows(table) if table and table.is_table else []
    marked = table.owner if tables.is_marked(backed) else None  # the part marked on the table's rows

    answers = [p.paragraph for p in parts]
    if marked is not None and not answers[marked]:
        answers[marked] = " ".join(table.rows)
    covered = [i for i, a in enumerate(answers) if a]
    if not covered:
        raise NothingCovered()

    # A part with marks of its own keeps them even if the textbooks do not cover it; otherwise the covered
    # parts share the question's marks equally.
    if question.marks:
        shares = dict(enumerate(question.marks))
    else:
        _check_marks_fit(max_marks, len(covered))
        shares = dict(zip(covered, checks.split_marks(max_marks, [1] * len(covered))))

    criteria: List[GeneratedCriterion] = []
    rows: Set[int] = set()
    for i, marks in shares.items():
        if i == marked:
            made = _table_criteria(table, backed, parts[i], marks)
            rows.update(range(len(criteria), len(criteria) + len(made)))
        else:
            made = [_fact_criterion(question, table, parts[i], marks) if answers[i]
                    else GeneratedCriterion(_short_name(parts[i].text), "", marks, [], [PART_NOT_COVERED])]
            if table and table.is_table and table.owner == i:
                made[0].warnings.append(TABLE_NOT_MARKED)
        criteria.extend(made)
    _warn_overlaps(criteria, rows)
    _make_names_unique(criteria)
    return GenerationResult(
        model_answer="\n\n".join(answers[i] for i in covered),
        model_answer_generated=True,
        criteria=criteria,
        uncovered_parts=[p.text for p, a in zip(parts, answers) if not a],
        sources=_union_sources([c.sources for c in criteria]),
        model=settings.OLLAMA_MODEL,
    )


def _teacher_answer(question_text: str, max_marks: float, doc_ids: List[str],
                    model_answer: str) -> GenerationResult:
    question = _read_question(question_text, max_marks)
    assigned = _assign_sentences(sentences(model_answer), question.parts)
    parts: List[_Part] = []
    unaddressed: List[int] = []  # part indexes with no sentence
    owner: List[int] = []  # part index of each built part
    for k, (part, sents) in enumerate(zip(question.parts, assigned)):
        # Spec B.5: the teacher's answer is the authority, so a part the textbook does not cover still
        # gets a criterion from the teacher's sentences (with "Not backed" warnings), is not listed as
        # uncovered, and NothingCovered is never raised here.
        if not sents:
            unaddressed.append(k)
            continue
        parts.append(_Part(part, _find_passages(question, k, doc_ids), " ".join(sents)))
        owner.append(k)
    _check_marks_fit(max_marks, len(parts))
    criteria = _teacher_rubric(parts, max_marks)
    for k in unaddressed:
        preceding = [i for i, o in enumerate(owner) if o < k]
        target = criteria[preceding[-1]] if preceding else criteria[0]
        target.warnings.append(f"{NO_SENTENCE}: {question.parts[k]}")
    return GenerationResult(
        model_answer=model_answer,
        model_answer_generated=False,
        criteria=criteria,
        uncovered_parts=[question.parts[k] for k in unaddressed],
        sources=_union_sources([c.sources for c in criteria]),
        model=settings.OLLAMA_MODEL,
    )


def _given_criteria(c: Dict[str, Any]) -> GeneratedCriterion:
    return GeneratedCriterion(c.get("name", ""), c.get("description", ""), c.get("max_marks"), [], [])


def _criteria_only(question_text: str, doc_ids: List[str],
                   criteria: List[Dict[str, Any]]) -> GenerationResult:
    question = _read_question(question_text, None)
    table = tables.read_table(question.parts, question.rows, doc_ids)
    generated = _answer_parts(question, table, doc_ids)
    covered = [p for p in generated if p.paragraph]
    if not covered:
        raise NothingCovered()
    model_answer = "\n\n".join(p.paragraph for p in covered)
    premises = premise_units([p.paragraph for p in covered])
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
    if has_answer:
        return _teacher_answer(question_text, max_marks, doc_ids, model_answer)
    if has_criteria:
        return _criteria_only(question_text, doc_ids, criteria)
    return _neither(question_text, max_marks, doc_ids)
