"""Generate a question's model answer and rubric (the four cases).

The LLM calls (write_part_answer, list_facts, name_criterion, split_with_llm) and retrieval
(passages_for, ready_documents_in_scope) are patched; the checks use the real NLI and MiniLM models,
so the passages and sentences are short and unambiguous.

A generated criterion's facts are those listed for its part's answer that pass the checks
(test_rubric_facts.py), or the rows of the question's table. A teacher's criterion's facts are the
teacher's sentences assigned to the part.
"""
from typing import Dict, List, Optional

import pytest

from backend.app.config import settings
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation import checks, generator, llm, passages
from backend.app.services.rubric_generation.generator import (
    GeneratedCriterion, GenerationInputError, GenerationResult, NothingCovered, generate_for_question,
)
from backend.app.services.rubric_generation.llm import GenerationTimeout, GenerationUnavailable
from backend.app.services.rubric_generation.facts import ChosenFacts
from backend.app.services.rubric_generation.passages import Passage
from backend.app.services.rubric_generation.windows import sentences

HASH_Q = "What is a hash table?"
BIN_Q = "Describe how binary search works."
STACK_Q = "Explain what a stack is."
THREE_PARTS = f"{HASH_Q} {BIN_Q} {STACK_Q}"
TWO_PARTS = f"{HASH_Q} {BIN_Q}"

HASH_SENTENCES = ["A hash table stores keys in an array of buckets.",
                  "A hash function maps each key to a bucket index.",
                  "Two keys that map to the same bucket cause a collision."]
BIN_SENTENCES = ["Binary search works on a sorted array.",
                 "Binary search halves the search interval at each step.",
                 "Binary search runs in logarithmic time."]
STACK_SENTENCES = ["A stack is a last in first out data structure.",
                   "Items are pushed onto and popped from the top of a stack."]
HASH_TEXT = " ".join(HASH_SENTENCES)
BIN_TEXT = " ".join(BIN_SENTENCES)
STACK_TEXT = " ".join(STACK_SENTENCES)
UNSUPPORTED = "Hash tables keep their keys sorted in alphabetical order."
INVENTED = "Hash tables were invented by IBM engineers in 1953."

# Checked in this order: a query with context may mention hashing before its binary-search part.
KEYS = ("scale", "binary", "stack", "hash")

NOMINAL = "For Scale Nominal, Comparison is equality only, and Measure is accuracy."
ORDINAL = "For Scale Ordinal, Comparison is relative order, and Measure is rank correlation."
RATIO = "For Scale Ratio, Comparison is products and ratios, and Measure is perplexity."
NOMINAL_TEXT = "The comparison on a nominal scale is equality only. The measure for a nominal scale is accuracy."
ORDINAL_TEXT = "The comparison on an ordinal scale is relative order. The measure for an ordinal scale is rank correlation."
SCALE_Q = "Describe what each measurement scale allows."
SCALE_SENTENCES = ["A measurement scale fixes which operations on its values make sense.",
                   "A thermometer is an instrument with an interval scale."]
SCALE_TEXT = " ".join(SCALE_SENTENCES)


def _key(part: str) -> str:
    low = part.lower()
    for k in KEYS:
        if k in low:
            return k
    raise AssertionError(f"unexpected part {part!r}")


BELOW_MIN = passages.MIN_PART_SCORE - 1.0  # a best passage score the coverage rule rejects


def _passage(text, page=10, title="Data Structures", score=2.0):
    return Passage("doc1", title, page, text, score)


DEFAULT_PASSAGES = {
    "hash": [_passage(HASH_TEXT, 12)],
    "binary": [_passage(BIN_TEXT, 40)],
    "stack": [_passage(STACK_TEXT, 55)],
    "scale": [_passage(SCALE_TEXT, 70)],
}
DEFAULT_PARAGRAPHS = {"hash": HASH_TEXT, "binary": BIN_TEXT, "stack": STACK_TEXT, "scale": SCALE_TEXT}
DEFAULT_NAMES = {"hash": "Hash table storage", "binary": "Binary search method", "stack": "Stack order"}


class FakeWorld:
    """Scripted retrieval and LLM replies, keyed by part topic; records every call."""

    def __init__(self, monkeypatch, *, passages_by_key=None, paragraphs=None, names=None, facts=None,
                 by_query=None, llm_split: Optional[List[str]] = None, ready=("doc1",)):
        self.passages_by_key = dict(DEFAULT_PASSAGES, **(passages_by_key or {}))
        self.paragraphs = dict(DEFAULT_PARAGRAPHS, **(paragraphs or {}))
        self.names: Dict[str, Optional[str]] = dict(DEFAULT_NAMES, **(names or {}))
        self.facts: Dict[str, List[str]] = facts or {}  # by topic; default: the answer's sentences
        self.by_query: Dict[str, List[Passage]] = by_query or {}  # exact query -> passages
        self.llm_split = llm_split or []
        self.ready = list(ready)
        self.calls: Dict[str, list] = {"passages_for": [], "write_part_answer": [],
                                       "prompt_rows": [], "prompt_context": [], "list_facts": [], "name_criterion": [],
                                       "split_with_llm": [], "ready": []}
        self.answer_side_effects: Dict[int, Exception] = {}
        monkeypatch.setattr(passages, "ready_documents_in_scope", self._ready)
        monkeypatch.setattr(passages, "passages_for", self._passages_for)
        monkeypatch.setattr(llm, "write_part_answer", self._write_part_answer)
        monkeypatch.setattr(llm, "list_facts", self._list_facts)
        monkeypatch.setattr(llm, "name_criterion", self._name_criterion)
        monkeypatch.setattr(llm, "split_with_llm", self._split_with_llm)
        # Short questions like these earn many of their own facts from the real grader (test_rubric_facts.py).
        monkeypatch.setattr(checks, "earned_by", lambda *a, **k: False)

    def _ready(self, doc_scope):
        self.calls["ready"].append(doc_scope)
        return self.ready

    def _passages_for(self, query, doc_ids, top_k=5):
        self.calls["passages_for"].append((query, list(doc_ids)))
        if query in self.by_query:
            return list(self.by_query[query])
        return list(self.passages_by_key[_key(query)])

    def _write_part_answer(self, part, context, passages_, table_sentences):
        self.calls["write_part_answer"].append(part)
        self.calls["prompt_rows"].append(list(table_sentences))
        self.calls["prompt_context"].append(context)
        n = len(self.calls["write_part_answer"])
        if n in self.answer_side_effects:
            raise self.answer_side_effects[n]
        return self.paragraphs[_key(part)]

    def _list_facts(self, part, answer):
        self.calls["list_facts"].append(part)
        return list(self.facts.get(_key(part), [x.rstrip(".") for x in sentences(answer)]))

    def _name_criterion(self, part, facts):
        self.calls["name_criterion"].append({"part": part, "facts": list(facts)})
        return self.names[_key(part)]

    def _split_with_llm(self, question_text):
        self.calls["split_with_llm"].append(question_text)
        return list(self.llm_split)

    def llm_calls(self):
        return (len(self.calls["write_part_answer"]) + len(self.calls["name_criterion"]) + len(self.calls["list_facts"])
                + len(self.calls["split_with_llm"]))


def _joined(listed: List[str]) -> str:
    return "; ".join(x.rstrip(".") for x in listed)


# --- neither case -------------------------------------------------------------------------


def test_neither_case_builds_one_criterion_per_part_from_its_facts(monkeypatch):
    w = FakeWorld(monkeypatch)
    result = generate_for_question(TWO_PARTS, 10, "ALL")
    assert isinstance(result, GenerationResult)
    assert result.model_answer == HASH_TEXT + "\n\n" + BIN_TEXT
    assert result.model_answer_generated is True
    assert all(isinstance(c, GeneratedCriterion) for c in result.criteria)
    assert {c.answer_type for c in result.criteria} == {"prose"}  # as the facts were checked
    # the grader marks a criterion fact by fact, and cuts it at "; "
    assert [c.description for c in result.criteria] == [_joined(HASH_SENTENCES), _joined(BIN_SENTENCES)]
    assert [c.warnings for c in result.criteria] == [[], []]
    assert result.uncovered_parts == []
    assert result.model == settings.OLLAMA_MODEL
    assert w.calls["split_with_llm"] == []


def test_criterion_is_named_after_the_part_without_a_naming_call(monkeypatch):
    w = FakeWorld(monkeypatch)
    long_part = "Explain how a hash table stores keys and handles collisions between keys in buckets."
    result = generate_for_question(f"{long_part} {BIN_Q}", 10, "ALL")
    assert [c.name for c in result.criteria] == ["Explain how a hash table stores keys and",
                                                 "Describe how binary search works"]
    assert w.calls["name_criterion"] == []


def test_every_usable_fact_is_marked_however_many_there_are(monkeypatch):
    more = HASH_SENTENCES + ["Chaining keeps a list of keys in each bucket.",
                             "Open addressing stores colliding keys in other buckets.",
                             "A good hash function spreads keys evenly over the buckets.",
                             "The load factor is the number of keys divided by the number of buckets."]
    text = " ".join(more)
    FakeWorld(monkeypatch, passages_by_key={"hash": [_passage(text, 12)]}, paragraphs={"hash": text})
    (crit,) = generate_for_question(HASH_Q, 7, "ALL").criteria
    assert crit.description == _joined(more)
    assert crit.warnings == []


def test_unbacked_fact_is_left_out_of_the_criterion_but_not_of_the_answer(monkeypatch):
    paragraph = f"{HASH_SENTENCES[0]} {UNSUPPORTED} {HASH_SENTENCES[1]}"
    FakeWorld(monkeypatch, paragraphs={"hash": paragraph})
    result = generate_for_question(HASH_Q, 6, "ALL")
    (crit,) = result.criteria
    assert result.model_answer == paragraph
    assert crit.description == _joined(HASH_SENTENCES[:2])
    assert crit.warnings == []


def test_unbacked_facts_warn_when_there_is_nothing_else(monkeypatch):
    FakeWorld(monkeypatch, paragraphs={"hash": f"{UNSUPPORTED} {INVENTED}"})
    (crit,) = generate_for_question(HASH_Q, 4, "ALL").criteria
    assert crit.description == _joined([UNSUPPORTED, INVENTED])
    assert crit.warnings == [f"Not backed by the selected textbooks: {UNSUPPORTED[:-1]}",
                             f"Not backed by the selected textbooks: {INVENTED[:-1]}"]
    assert crit.max_marks == 4


ONE_FACT = "Rests on one fact: a student gets all of its marks or none. Consider adding more."
BY_HAND = "No factual point was left after the checks; write this criterion by hand"


def test_one_unbacked_fact_gets_both_warnings(monkeypatch):
    FakeWorld(monkeypatch, paragraphs={"hash": INVENTED})
    (crit,) = generate_for_question(HASH_Q, 4, "ALL").criteria
    assert crit.warnings == [f"Not backed by the selected textbooks: {INVENTED[:-1]}", ONE_FACT]


def test_one_fact_warns(monkeypatch):
    FakeWorld(monkeypatch, facts={"hash": [HASH_SENTENCES[0][:-1]]})
    (crit,) = generate_for_question(HASH_Q, 6, "ALL").criteria
    assert crit.description == HASH_SENTENCES[0][:-1]
    assert crit.warnings == [ONE_FACT]


@pytest.mark.parametrize("listed", [[], ["Paris is the capital of France"]])
def test_no_usable_facts_leaves_a_blank_criterion(monkeypatch, listed):
    FakeWorld(monkeypatch, facts={"hash": listed})
    result = generate_for_question(HASH_Q, 6, "ALL")
    (crit,) = result.criteria
    assert (crit.name, crit.description, crit.max_marks) == ("What is a hash table", "", 6)
    assert crit.warnings == [BY_HAND]
    assert result.model_answer == HASH_TEXT


def test_overlapping_criteria_warn_on_the_later_one(monkeypatch):
    question = "What is a hash table? Explain how a hash table stores keys."
    FakeWorld(monkeypatch)
    result = generate_for_question(question, 10, "ALL")
    assert result.criteria[0].warnings == []
    assert result.criteria[1].warnings == ["Overlaps with criterion 1"]


def test_criterion_names_are_unique(monkeypatch):
    # The grader and the saved warnings both look a criterion up by its name.
    FakeWorld(monkeypatch)
    opening = "How, in your own words, does a hash"
    result = generate_for_question(f"{opening} table store keys? {opening} table find keys? {opening} table lose keys?",
                                   9, "ALL")
    assert [c.name for c in result.criteria] == [opening, f"{opening} (2)", f"{opening} (3)"]


# --- searching the textbook ----------------------------------------------------------------


def test_part_is_searched_with_its_own_words(monkeypatch):
    w = FakeWorld(monkeypatch)
    generate_for_question("Hashing and searching are covered in unit 3. " + TWO_PARTS, 10, "ALL")
    assert w.calls["passages_for"] == [(HASH_Q, ["doc1"]), (BIN_Q, ["doc1"])]


FOUND_WITH_CONTEXT = ("The textbooks were found to cover this part only when it was searched together with the text "
                      "before it. Check that these facts answer it.")


def test_search_falls_back_to_previous_part_then_context(monkeypatch):
    context, vague = "Hash tables store keys.", "State the cost of using one."
    miss = [_passage("Trees have roots.", score=BELOW_MIN)]
    w = FakeWorld(monkeypatch, by_query={vague: miss, f"{HASH_Q} {vague}": []},
                  paragraphs={"hash": HASH_TEXT})
    monkeypatch.setattr(llm, "write_part_answer", lambda part, *a: HASH_TEXT)
    monkeypatch.setattr(llm, "list_facts", lambda *a: [HASH_SENTENCES[1][:-1]])
    result = generate_for_question(f"{context} {HASH_Q} {vague}", 10, "ALL")
    assert [q for q, _ in w.calls["passages_for"]] == [
        HASH_Q, vague, f"{HASH_Q} {vague}", f"{context} {vague}"]
    assert result.uncovered_parts == []
    # The text put in front may have found the pages on its own, so the teacher is asked to look.
    assert FOUND_WITH_CONTEXT not in result.criteria[0].warnings
    assert FOUND_WITH_CONTEXT in result.criteria[1].warnings


def test_no_search_is_repeated(monkeypatch):
    w = FakeWorld(monkeypatch, passages_by_key={"hash": []})
    with pytest.raises(NothingCovered):
        generate_for_question(HASH_Q, 10, "ALL")  # no previous part and no context: one search, not three
    assert [q for q, _ in w.calls["passages_for"]] == [HASH_Q]


# --- parts the textbook does not cover -------------------------------------------------------


def test_uncovered_part_without_stated_marks_gives_them_up(monkeypatch):
    miss = [_passage(STACK_TEXT, 55, score=BELOW_MIN)]
    w = FakeWorld(
        monkeypatch,
        by_query={STACK_Q: miss, f"{BIN_Q} {STACK_Q}": miss},
        paragraphs={"binary": None},  # the model said NOT_COVERED
    )
    result = generate_for_question(THREE_PARTS, 10, "ALL")
    assert result.uncovered_parts == [BIN_Q, STACK_Q]
    assert [c.name for c in result.criteria] == ["What is a hash table"]
    assert result.criteria[0].max_marks == 10
    assert result.model_answer == HASH_TEXT
    assert w.calls["write_part_answer"] == [HASH_Q, BIN_Q]  # never for the retrieval-uncovered part
    assert w.calls["list_facts"] == [HASH_Q]


def test_uncovered_part_with_stated_marks_keeps_them_blank(monkeypatch):
    FakeWorld(monkeypatch, paragraphs={"binary": None})
    result = generate_for_question(f"{HASH_Q} (8 marks) {BIN_Q} (12 marks)", 20, "ALL")
    assert [(c.name, bool(c.description), c.max_marks) for c in result.criteria] == [
        ("What is a hash table", True, 8), ("Describe how binary search works", False, 12)]
    assert result.criteria[1].warnings == [
        "The selected textbooks don't cover this part; write this criterion by hand"]
    assert result.criteria[1].sources == []
    assert result.uncovered_parts == [BIN_Q]


@pytest.mark.parametrize("question", [TWO_PARTS, f"{HASH_Q} (8 marks) {BIN_Q} (12 marks)"])
def test_all_parts_uncovered_raises_nothing_covered(monkeypatch, question):
    w = FakeWorld(monkeypatch, passages_by_key={"hash": [], "binary": [_passage(BIN_TEXT, score=BELOW_MIN)]})
    with pytest.raises(NothingCovered):
        generate_for_question(question, 20, "ALL")
    assert w.llm_calls() == 0


# --- the question's table --------------------------------------------------------------------

BACKED_ROWS = {NOMINAL: [_passage(NOMINAL_TEXT, 71)], ORDINAL: [_passage(ORDINAL_TEXT, 72)],
               RATIO: [_passage(HASH_TEXT, 99)]}
UNBACKED_ROWS = {r: [_passage(HASH_TEXT, 99)] for r in (NOMINAL, ORDINAL, RATIO)}
TABLE_PART = 'They mark the part "Describe what each measurement scale allows". '
TABLE_CHECK = "Check the table's values: most of them were found in the textbook, maybe not all."
TABLE_Q = f"{HASH_Q} {SCALE_Q} {NOMINAL} {ORDINAL} {RATIO}"


def test_marked_table_gives_one_criterion_per_row(monkeypatch):
    w = FakeWorld(monkeypatch, by_query=BACKED_ROWS)
    result = generate_for_question(TABLE_Q, 12, "ALL")
    assert [(c.name, c.max_marks) for c in result.criteria] == [
        ("What is a hash table", 6), ("Scale Nominal", 2), ("Scale Ordinal", 2), ("Scale Ratio", 2)]
    assert [c.description for c in result.criteria[1:]] == [NOMINAL, ORDINAL, RATIO]
    assert result.criteria[0].warnings == []
    assert result.criteria[1].warnings == [
        "These 3 criteria come from the table in the question. A student who copies the table can earn their 6 marks. "
        + TABLE_PART + TABLE_CHECK]
    assert result.criteria[2].warnings == []
    assert w.calls["list_facts"] == [HASH_Q]  # the table's part is marked on its rows
    assert result.model_answer == HASH_TEXT + "\n\n" + SCALE_TEXT


def test_unbacked_row_is_kept_with_a_warning_and_no_pages(monkeypatch):
    FakeWorld(monkeypatch, by_query=BACKED_ROWS)
    result = generate_for_question(TABLE_Q, 12, "ALL")
    _, nominal, ordinal, ratio = result.criteria
    assert ratio.warnings == [f"Not backed by the selected textbooks: {RATIO}"]
    assert ratio.sources == []
    assert [s["page_number"] for s in nominal.sources] == [70, 71, 72]
    assert nominal.sources == ordinal.sources
    assert [s["page_number"] for s in result.sources] == [12, 70, 71, 72]


def test_unmarked_table_gives_an_ordinary_criterion_and_a_warning(monkeypatch):
    FakeWorld(monkeypatch, by_query=UNBACKED_ROWS)
    result = generate_for_question(TABLE_Q, 12, "ALL")
    assert [(c.name, c.max_marks) for c in result.criteria] == [
        ("What is a hash table", 6), ("Describe what each measurement scale allows", 6)]
    assert result.criteria[1].description == _joined(SCALE_SENTENCES)
    assert result.criteria[0].warnings == []
    assert result.criteria[1].warnings == [
        "The table in the question is not marked: the textbook doesn't back most of its rows."]


def test_too_few_marks_make_the_rows_one_criterion(monkeypatch):
    FakeWorld(monkeypatch, by_query=BACKED_ROWS)
    result = generate_for_question(TABLE_Q, 2, "ALL")
    table = result.criteria[1]
    assert (len(result.criteria), table.name, table.max_marks) == (2, "Describe what each measurement scale allows", 1)
    assert table.description == _joined([NOMINAL, ORDINAL, RATIO])
    assert table.warnings == [
        "This criterion comes from the table in the question. A student who copies the table can earn its 1 mark. "
        + TABLE_CHECK,
        f"Not backed by the selected textbooks: {RATIO}"]


def test_only_the_owning_parts_prompt_shows_the_table(monkeypatch):
    w = FakeWorld(monkeypatch, by_query=BACKED_ROWS)
    question = f"Compare a hash table with a list. {SCALE_Q} {NOMINAL} {ORDINAL} {RATIO}"
    generate_for_question(question, 12, "ALL")
    assert w.calls["prompt_rows"] == [[], [NOMINAL, ORDINAL, RATIO]]


def test_table_part_is_also_given_the_best_passage_on_each_row(monkeypatch):
    shared = _passage(SCALE_TEXT, 70)
    w = FakeWorld(monkeypatch, by_query={NOMINAL: [_passage(NOMINAL_TEXT, 71), _passage("Not the best.", 90)],
                                         ORDINAL: [shared], RATIO: []})
    given = []
    monkeypatch.setattr(llm, "write_part_answer",
                        lambda part, context, found, rows: given.append([p.page_number for p in found]) or SCALE_TEXT)
    generate_for_question(f"{HASH_Q} {SCALE_Q} {NOMINAL} {ORDINAL} {RATIO}", 12, "ALL")
    assert given == [[12], [70, 71]]


def test_marked_table_stands_in_for_a_part_without_an_answer(monkeypatch):
    FakeWorld(monkeypatch, by_query=BACKED_ROWS, paragraphs={"scale": None})
    result = generate_for_question(TABLE_Q, 12, "ALL")
    assert [c.name for c in result.criteria] == ["What is a hash table", "Scale Nominal", "Scale Ordinal", "Scale Ratio"]
    assert result.model_answer == f"{HASH_TEXT}\n\n{NOMINAL} {ORDINAL} {RATIO}"
    assert result.uncovered_parts == []


def test_marked_table_alone_is_enough_to_generate(monkeypatch):
    FakeWorld(monkeypatch, by_query=BACKED_ROWS, passages_by_key={"scale": []})
    result = generate_for_question(f"{SCALE_Q} {NOMINAL} {ORDINAL} {RATIO}", 6, "ALL")
    assert [c.max_marks for c in result.criteria] == [2, 2, 2]
    assert [s["page_number"] for s in result.sources] == [71, 72]


def test_lone_row_sentence_is_part_of_the_question_not_a_table(monkeypatch):
    # "For X, Y is Z." once is an ordinary sentence: something the question says, and not marked.
    given = "For a hash table, the average lookup time is constant."
    paragraph = f"{HASH_TEXT} The average lookup time of a hash table is constant."
    w = FakeWorld(monkeypatch, paragraphs={"hash": paragraph},
                  passages_by_key={"hash": [_passage(paragraph, 12)]})
    (crit,) = generate_for_question(f"{given} {HASH_Q}", 6, "ALL").criteria
    assert crit.description == _joined(HASH_SENTENCES)  # not what the question itself says
    assert crit.warnings == []
    assert (w.calls["prompt_context"], w.calls["prompt_rows"]) == ([given], [[]])


def test_page_the_answer_was_written_from_stays_in_the_page_list(monkeypatch):
    # The best passage on the unbacked row is the part's own.
    FakeWorld(monkeypatch, by_query={**BACKED_ROWS, RATIO: [_passage(SCALE_TEXT, 70)]})
    result = generate_for_question(TABLE_Q, 12, "ALL")
    assert result.criteria[3].warnings == [f"Not backed by the selected textbooks: {RATIO}"]
    assert [x["page_number"] for x in result.sources] == [12, 70, 71, 72]


@pytest.mark.parametrize("marks, place", [(6, 1), (0.5, 0)])
def test_row_is_one_fact_for_the_grader_and_listing_wording_warns(monkeypatch, marks, place):
    rows = [NOMINAL, "For Scale Ordinal, Comparison is relative order; no distances, and Measure is a count such as rank, median, mode."]
    FakeWorld(monkeypatch, by_query={rows[0]: BACKED_ROWS[NOMINAL], rows[1]: [_passage(rows[1], 72)]})
    crit = generate_for_question(f"{SCALE_Q} {' '.join(rows)}", marks, "ALL").criteria[place]
    assert "relative order, no distances" in crit.description
    assert "Uses 'such as'-style wording, which is marked by counting items" in crit.warnings


def test_overlap_warning_skips_table_rows(monkeypatch):
    monkeypatch.setattr(checks, "OVERLAP_MAX", 0.0)  # everything overlaps
    FakeWorld(monkeypatch, by_query=BACKED_ROWS)
    question = f"{HASH_Q} {SCALE_Q} {STACK_Q} {NOMINAL} {ORDINAL} {RATIO}"
    result = generate_for_question(question, 18, "ALL")
    overlaps = {c.name: [w for w in c.warnings if w.startswith("Overlaps")] for c in result.criteria}
    assert overlaps.pop("Explain what a stack is") == ["Overlaps with criterion 1"]
    assert not any(overlaps.values())


def test_overlap_warning_counts_the_table_rows_before_it(monkeypatch):
    FakeWorld(monkeypatch, by_query=BACKED_ROWS)
    question = f"What does each measurement scale allow? {HASH_Q} Explain how a hash table stores keys. {NOMINAL} {ORDINAL} {RATIO}"
    result = generate_for_question(question, 18, "ALL")
    assert result.criteria[4].warnings == ["Overlaps with criterion 4"]


# --- what the question already says ------------------------------------------------------------


def _record_facts(monkeypatch):
    asked = []
    monkeypatch.setattr(generator.facts, "choose_facts",
                        lambda part, context, asked_text, paragraph, passages:
                        asked.append((part, context, asked_text)) or ChosenFacts(["A fact"], True, []))
    return asked


def test_the_question_is_its_context_and_parts_without_the_table(monkeypatch):
    w = FakeWorld(monkeypatch, by_query=UNBACKED_ROWS)
    asked, intro = _record_facts(monkeypatch), "Data can be stored and measured."
    generate_for_question(f"{intro} {HASH_Q} {SCALE_Q} {NOMINAL} {ORDINAL} {RATIO}", 12, "ALL")
    whole = f"{intro} {HASH_Q} {SCALE_Q}"
    assert asked == [(HASH_Q, intro, whole), (SCALE_Q, intro, whole)]
    assert w.calls["prompt_context"] == [intro, intro]


def test_facts_left_out_as_given_away_are_named(monkeypatch):
    FakeWorld(monkeypatch)
    monkeypatch.setattr(generator.facts, "choose_facts",
                        lambda *a: ChosenFacts([x[:-1] for x in HASH_SENTENCES[:2]], True, ["Keys are hashed", "Hashing is fast"]))
    (crit,) = generate_for_question(HASH_Q, 6, "ALL").criteria
    assert crit.warnings == ["Left out, because the grader would give a student who only repeats the question the marks "
                             "for it: Keys are hashed; Hashing is fast. Add it back if you want it marked."]


# --- marks ---------------------------------------------------------------------------------


def test_parts_are_worth_the_same(monkeypatch):
    FakeWorld(monkeypatch)
    result = generate_for_question(THREE_PARTS, 20, "ALL")
    assert [c.max_marks for c in result.criteria] == [7.0, 6.5, 6.5]  # not by how many facts each has: 3, 3, 2
    assert sum(c.max_marks for c in result.criteria) == pytest.approx(20)


@pytest.mark.parametrize("question", [
    f"{HASH_Q} (5 marks) {BIN_Q} (15 marks)",
    f"(a) {HASH_Q} (5 marks) (b) {BIN_Q} (15 marks) (20 marks)",
])
def test_stated_part_marks_are_used_exactly(monkeypatch, question):
    w = FakeWorld(monkeypatch)
    result = generate_for_question(question, 20, "ALL")
    assert [c.max_marks for c in result.criteria] == [5, 15]
    assert w.calls["write_part_answer"] == [HASH_Q, BIN_Q]


def test_opening_sentence_with_marks_of_its_own_is_a_part(monkeypatch):
    # Without marks, an opening instruction before two or more parts is an introduction to them.
    question = f"Define a stack. (4 marks) {HASH_Q} (8 marks) {BIN_Q} (8 marks)"
    w = FakeWorld(monkeypatch)
    result = generate_for_question(question, 20, "ALL")
    assert w.calls["write_part_answer"] == ["Define a stack.", HASH_Q, BIN_Q]
    assert [c.max_marks for c in result.criteria] == [4, 8, 8]


def test_opening_part_with_marks_is_answered_when_the_criteria_are_given(monkeypatch):
    question = f"Define a stack. (4 marks) {HASH_Q} (8 marks) {BIN_Q} (8 marks)"
    w = FakeWorld(monkeypatch)
    result = generate_for_question(question, 20, "ALL", criteria=[{"name": "All", "description": "", "max_marks": 20}])
    assert w.calls["write_part_answer"] == ["Define a stack.", HASH_Q, BIN_Q]
    assert result.uncovered_parts == []


def test_marks_of_a_part_with_two_instructions_are_shared_inside_it(monkeypatch):
    FakeWorld(monkeypatch)
    question = f"(a) {HASH_Q} {STACK_Q} (8 marks) (b) {BIN_Q} (12 marks)"
    assert [c.max_marks for c in generate_for_question(question, 20, "ALL").criteria] == [4, 4, 12]


def test_only_covered_parts_need_marks(monkeypatch):
    FakeWorld(monkeypatch, paragraphs={"stack": None, "binary": None})
    assert [c.max_marks for c in generate_for_question(THREE_PARTS, 1, "ALL").criteria] == [1]


@pytest.mark.parametrize("given", [{}, {"model_answer": "An answer."},
                                   {"criteria": [{"name": "All", "description": "", "max_marks": 20}]}])
@pytest.mark.parametrize("question", ["", " ", "(20 marks)", "20 marks", "(5 marks) (15 marks)"])
def test_question_without_text_is_refused(monkeypatch, question, given):
    w = FakeWorld(monkeypatch)
    with pytest.raises(generator.GenerationInputError, match="Enter the question's text first."):
        generate_for_question(question, 20, "ALL", **given)
    assert w.llm_calls() == 0


def test_table_reaches_its_parts_prompt_when_the_criteria_are_given(monkeypatch):
    w = FakeWorld(monkeypatch, by_query=BACKED_ROWS)
    generate_for_question(TABLE_Q, 12, "ALL", criteria=[{"name": "All", "description": "", "max_marks": 12}])
    assert w.calls["prompt_rows"] == [[], [NOMINAL, ORDINAL, RATIO]]


def test_total_before_the_question_is_not_a_parts_marks(monkeypatch):
    w = FakeWorld(monkeypatch)
    generate_for_question(f"Question 1 (20 marks) Examine how a stack is used. {HASH_Q} {BIN_Q}", 20, "ALL")
    assert w.calls["write_part_answer"] == [HASH_Q, BIN_Q]


def test_total_too_small_for_parts_raises_input_error(monkeypatch):
    w = FakeWorld(monkeypatch)
    with pytest.raises(GenerationInputError) as e:
        generate_for_question(THREE_PARTS, 1, "ALL")
    assert str(e.value) == "The question's marks are too few to split across its 3 parts."
    assert w.calls["name_criterion"] == []


@pytest.mark.parametrize("marks", [None, 0, -2])
def test_missing_marks_is_input_error_before_any_call(monkeypatch, marks):
    w = FakeWorld(monkeypatch)
    with pytest.raises(GenerationInputError) as e:
        generate_for_question(TWO_PARTS, marks, "ALL")
    assert str(e.value) == "Enter the question's total marks first."
    assert w.llm_calls() == 0 and w.calls["passages_for"] == []


def test_no_ready_document_is_input_error_before_any_call(monkeypatch):
    w = FakeWorld(monkeypatch, ready=())
    with pytest.raises(GenerationInputError) as e:
        generate_for_question(TWO_PARTS, 10, "doc-processing")
    assert str(e.value) == "Upload a textbook first."
    assert w.calls["ready"] == ["doc-processing"]
    assert w.llm_calls() == 0 and w.calls["passages_for"] == []


# --- errors --------------------------------------------------------------------------------


@pytest.mark.parametrize("error", [GenerationTimeout("timed out"), GenerationUnavailable("down")])
def test_timeout_mid_question_returns_504_and_nothing_partial(monkeypatch, error):
    w = FakeWorld(monkeypatch)
    w.answer_side_effects[3] = error
    with pytest.raises(type(error)):
        generate_for_question(THREE_PARTS, 20, "ALL")
    assert w.calls["write_part_answer"] == [HASH_Q, BIN_Q, STACK_Q]
    assert w.calls["name_criterion"] == []


# --- sources -------------------------------------------------------------------------------


def test_sources_list_pages_per_criterion(monkeypatch):
    FakeWorld(monkeypatch, passages_by_key={
        "hash": [_passage(HASH_TEXT, 12, "Data Structures"), _passage(HASH_TEXT, 13, "Data Structures", 1.5),
                 _passage(HASH_TEXT, 12, "Data Structures", 1.0)],
        "binary": [_passage(BIN_TEXT, 40, "Algorithms"), _passage(HASH_TEXT, 12, "Data Structures", 0.5)],
    })
    result = generate_for_question(TWO_PARTS, 10, "ALL")
    assert result.criteria[0].sources == [
        {"document_title": "Data Structures", "page_number": 12},
        {"document_title": "Data Structures", "page_number": 13},
    ]
    assert result.criteria[1].sources == [
        {"document_title": "Algorithms", "page_number": 40},
        {"document_title": "Data Structures", "page_number": 12},
    ]
    assert result.sources == [
        {"document_title": "Data Structures", "page_number": 12},
        {"document_title": "Data Structures", "page_number": 13},
        {"document_title": "Algorithms", "page_number": 40},
    ]


# --- LLM split fallback --------------------------------------------------------------------

LONG_ONE_PART = ("Hash tables and binary search are both used to find keys quickly in large collections, "
                 "and a student should be able to say what a hash table is and also say how binary search "
                 "works on its input, with the main idea of each one in a sentence or two.")


def test_llm_split_parts_are_used_when_code_finds_one_part(monkeypatch):
    w = FakeWorld(monkeypatch, llm_split=["say what a hash table is", "say how binary search works on its input"])
    result = generate_for_question(LONG_ONE_PART, 10, "ALL")
    assert w.calls["split_with_llm"] == [LONG_ONE_PART]
    assert w.calls["write_part_answer"] == ["say what a hash table is", "say how binary search works on its input"]
    assert len(result.criteria) == 2


def test_llm_split_with_one_line_keeps_code_split(monkeypatch):
    w = FakeWorld(monkeypatch, llm_split=["say what a hash table is"])
    result = generate_for_question(LONG_ONE_PART, 10, "ALL")
    assert w.calls["split_with_llm"] == [LONG_ONE_PART]
    assert w.calls["write_part_answer"] == [LONG_ONE_PART]
    assert len(result.criteria) == 1


# --- teacher model answer case -------------------------------------------------------------

TEACHER_ANSWER = (
    "A hash table stores keys in an array of buckets. Hash tables were invented by IBM engineers in 1953.\n"
    "Binary search works on a sorted array. Binary search halves the search interval at each step."
)


def test_teacher_model_answer_is_returned_unchanged_and_its_sentences_are_the_facts(monkeypatch):
    w = FakeWorld(monkeypatch)
    result = generate_for_question(TWO_PARTS, 10, "ALL", model_answer=TEACHER_ANSWER)
    assert result.model_answer == TEACHER_ANSWER
    assert result.model_answer_generated is False
    assert w.calls["write_part_answer"] == []
    # each sentence went to its most similar part, and is one fact of that part's criterion
    assert w.calls["name_criterion"] == [
        {"part": HASH_Q, "facts": [HASH_SENTENCES[0], INVENTED]},
        {"part": BIN_Q, "facts": BIN_SENTENCES[:2]},
    ]
    hash_crit, bin_crit = result.criteria
    # the teacher's unbacked sentence is kept, with a warning only
    assert hash_crit.description == f"{HASH_SENTENCES[0]} {INVENTED}"
    assert hash_crit.warnings == [f"Not backed by the selected textbooks: {INVENTED}"]
    assert bin_crit.description == " ".join(BIN_SENTENCES[:2])
    assert bin_crit.warnings == []
    assert sum(c.max_marks for c in result.criteria) == pytest.approx(10)
    assert result.uncovered_parts == []
    assert hash_crit.sources == [{"document_title": "Data Structures", "page_number": 12}]


def test_teacher_answer_part_with_no_sentence_warns_on_preceding_criterion(monkeypatch):
    answer = (f"{HASH_SENTENCES[0]} {HASH_SENTENCES[1]}\n{STACK_TEXT}")
    w = FakeWorld(monkeypatch)
    result = generate_for_question(THREE_PARTS, 10, "ALL", model_answer=answer)
    assert result.model_answer == answer
    assert result.uncovered_parts == [BIN_Q]
    assert [c.name for c in result.criteria] == ["Hash table storage", "Stack order"]
    assert [c["part"] for c in w.calls["name_criterion"]] == [HASH_Q, STACK_Q]
    warning = f"No sentence of the model answer addresses this part: {BIN_Q}"
    assert warning in result.criteria[0].warnings
    assert warning not in result.criteria[1].warnings


def test_teacher_answer_first_part_with_no_sentence_warns_on_first_criterion(monkeypatch):
    answer = " ".join(BIN_SENTENCES[:2])
    FakeWorld(monkeypatch)
    result = generate_for_question(TWO_PARTS, 10, "ALL", model_answer=answer)
    assert result.uncovered_parts == [HASH_Q]
    (crit,) = result.criteria
    assert crit.warnings == [f"No sentence of the model answer addresses this part: {HASH_Q}"]
    assert crit.max_marks == 10


def test_teacher_answer_part_uncovered_by_textbook_still_gets_criterion(monkeypatch):
    answer = " ".join(BIN_SENTENCES[:2])
    FakeWorld(monkeypatch, passages_by_key={"binary": [_passage(BIN_TEXT, 40, score=BELOW_MIN)]})
    result = generate_for_question(BIN_Q, 4, "ALL", model_answer=answer)
    (crit,) = result.criteria
    assert crit.description == answer
    assert crit.sources == []
    assert crit.warnings == [f"Not backed by the selected textbooks: {p}" for p in BIN_SENTENCES[:2]]
    assert result.uncovered_parts == []


INSTRUCTION = "Describe how a hash function maps each key to a bucket index."
LISTY = "A hash table stores keys such as names, numbers and dates."


def test_teacher_sentences_are_never_dropped(monkeypatch):
    # The teacher's words are the authority: an unbacked, instruction-like or listing sentence stays.
    answer = f"{HASH_SENTENCES[0]} {INVENTED} {INSTRUCTION} {LISTY}"
    FakeWorld(monkeypatch)
    (crit,) = generate_for_question(HASH_Q, 4, "ALL", model_answer=answer).criteria
    assert crit.description == answer
    assert f"Not backed by the selected textbooks: {INVENTED}" in crit.warnings
    assert "Uses 'such as'-style wording, which is marked by counting items" in crit.warnings


# --- existing criteria case ----------------------------------------------------------------

GIVEN_CRITERIA = [
    {"name": "Hash table storage", "description": "A hash table stores keys in an array of buckets", "max_marks": 3},
    {"name": "Garbage collection", "description": "Garbage collection frees unused heap memory", "max_marks": 2},
]


def test_existing_criteria_are_returned_unchanged(monkeypatch):
    w = FakeWorld(monkeypatch)

    def no_split(*a, **k):
        raise AssertionError("split_marks must not be called when criteria are given")

    monkeypatch.setattr(checks, "split_marks", no_split)
    result = generate_for_question(TWO_PARTS, 5, "ALL", criteria=[dict(c) for c in GIVEN_CRITERIA])
    assert result.model_answer == HASH_TEXT + "\n\n" + BIN_TEXT
    assert result.model_answer_generated is True
    assert w.calls["name_criterion"] == []
    assert [(c.name, c.description, c.max_marks) for c in result.criteria] == [
        (g["name"], g["description"], g["max_marks"]) for g in GIVEN_CRITERIA]
    assert [c.sources for c in result.criteria] == [[], []]
    assert result.criteria[0].warnings == []
    assert result.criteria[1].warnings == ["The generated model answer may not cover this criterion"]
    assert result.sources == [{"document_title": "Data Structures", "page_number": 12},
                              {"document_title": "Data Structures", "page_number": 40}]


def test_both_given_are_returned_unchanged_with_no_calls(monkeypatch):
    w = FakeWorld(monkeypatch)
    result = generate_for_question(TWO_PARTS, 5, "ALL", model_answer=TEACHER_ANSWER,
                                   criteria=[dict(c) for c in GIVEN_CRITERIA])
    assert result.model_answer == TEACHER_ANSWER
    assert result.model_answer_generated is False
    assert [(c.name, c.description, c.max_marks, c.warnings) for c in result.criteria] == [
        (g["name"], g["description"], g["max_marks"], []) for g in GIVEN_CRITERIA]
    assert w.llm_calls() == 0 and w.calls["passages_for"] == [] and w.calls["ready"] == []


# --- trailing marks token ------------------------------------------------------------------


@pytest.mark.parametrize("suffix", [" (20 marks)", " [20 marks]", " 20 marks", " (20 marks).", " 20 marks."])
def test_trailing_marks_token_is_not_part_of_the_generation_text(monkeypatch, suffix):
    w = FakeWorld(monkeypatch)
    result = generate_for_question(TWO_PARTS + suffix, 10, "ALL")
    assert w.calls["write_part_answer"] == [HASH_Q, BIN_Q]
    assert [q for q, _ in w.calls["passages_for"]] == [HASH_Q, BIN_Q]
    assert len(result.criteria) == 2


def test_trailing_marks_are_stripped_before_the_llm_split(monkeypatch):
    w = FakeWorld(monkeypatch, llm_split=["say what a hash table is", "say how binary search works on its input"])
    generate_for_question(LONG_ONE_PART + " (20 marks)", 10, "ALL")
    assert w.calls["split_with_llm"] == [LONG_ONE_PART]


# --- marks weight of a teacher's answer --------------------------------------------------------


def test_teacher_unbacked_criterion_keeps_its_sentence_count_as_weight(monkeypatch):
    answer = f"{HASH_SENTENCES[0]}\n{BIN_SENTENCES[0]} {BIN_SENTENCES[1]}"
    FakeWorld(monkeypatch, passages_by_key={"binary": [_passage(BIN_TEXT, 40, score=BELOW_MIN)]})
    result = generate_for_question(TWO_PARTS, 9, "ALL", model_answer=answer)
    hash_crit, bin_crit = result.criteria
    assert bin_crit.warnings == [f"Not backed by the selected textbooks: {p}" for p in BIN_SENTENCES[:2]]
    assert [c.max_marks for c in result.criteria] == [3.0, 6.0]  # weights 1, 2


def test_teacher_criteria_with_the_same_name_are_told_apart(monkeypatch):
    FakeWorld(monkeypatch, names={"hash": "Core idea", "binary": "Core idea"})
    result = generate_for_question(TWO_PARTS, 10, "ALL", model_answer=TEACHER_ANSWER)
    assert [c.name for c in result.criteria] == ["Core idea", "Core idea (2)"]


def test_table_rows_are_no_reason_for_the_llm_split_and_never_parts(monkeypatch):
    table = f"{NOMINAL} {ORDINAL} {RATIO}"
    w = FakeWorld(monkeypatch, by_query=BACKED_ROWS)
    generate_for_question(f"{SCALE_Q} {table}", 12, "ALL")
    assert w.calls["split_with_llm"] == []  # few words of its own, however long the table

    # The prompt has the whole question: without its table llama3.2 listed "breaks down starch" as a part.
    asked = "Describe what each measurement scale allows " + "for the data " * 15 + "in the table"
    second = "say how binary search works"
    w = FakeWorld(monkeypatch, by_query=BACKED_ROWS, llm_split=[asked, NOMINAL, NOMINAL[4:-1], second])
    generate_for_question(f"{asked} and {second}. {table}", 12, "ALL")
    assert w.calls["split_with_llm"] == [f"{asked} and {second}. {table}"]
    assert w.calls["write_part_answer"] == [asked, second]
