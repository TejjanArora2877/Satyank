"""Generate a question's model answer and rubric (the four cases).

The LLM calls (write_part_answer, name_criterion, split_with_llm) and retrieval (passages_for,
ready_documents_in_scope) are patched; the checks use the real NLI and MiniLM models, so the
passages and sentences are short and unambiguous.

A criterion's facts are the sentences of its part's answer paragraph (the generated one, or the
teacher's sentences assigned to the part); the model only names the criterion.
"""
from typing import Dict, List, Optional

import pytest

from backend.app.config import settings
from backend.app.services.rubric_generation import checks, llm, passages
from backend.app.services.rubric_generation.generator import (
    GeneratedCriterion, GenerationInputError, GenerationResult, NothingCovered, generate_for_question,
)
from backend.app.services.rubric_generation.llm import GenerationTimeout, GenerationUnavailable
from backend.app.services.rubric_generation.passages import Passage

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
KEYS = ("binary", "stack", "hash")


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
}
DEFAULT_PARAGRAPHS = {"hash": HASH_TEXT, "binary": BIN_TEXT, "stack": STACK_TEXT}
DEFAULT_NAMES = {"hash": "Hash table storage", "binary": "Binary search method", "stack": "Stack order"}


class FakeWorld:
    """Scripted retrieval and LLM replies, keyed by part topic; records every call."""

    def __init__(self, monkeypatch, *, passages_by_key=None, paragraphs=None, names=None,
                 llm_split: Optional[List[str]] = None, ready=("doc1",)):
        self.passages_by_key = dict(DEFAULT_PASSAGES, **(passages_by_key or {}))
        self.paragraphs = dict(DEFAULT_PARAGRAPHS, **(paragraphs or {}))
        self.names: Dict[str, Optional[str]] = dict(DEFAULT_NAMES, **(names or {}))
        self.llm_split = llm_split or []
        self.ready = list(ready)
        self.calls: Dict[str, list] = {"passages_for": [], "write_part_answer": [],
                                       "name_criterion": [], "split_with_llm": [], "ready": []}
        self.answer_side_effects: Dict[int, Exception] = {}
        monkeypatch.setattr(passages, "ready_documents_in_scope", self._ready)
        monkeypatch.setattr(passages, "passages_for", self._passages_for)
        monkeypatch.setattr(llm, "write_part_answer", self._write_part_answer)
        monkeypatch.setattr(llm, "name_criterion", self._name_criterion)
        monkeypatch.setattr(llm, "split_with_llm", self._split_with_llm)

    def _ready(self, doc_scope):
        self.calls["ready"].append(doc_scope)
        return self.ready

    def _passages_for(self, query, doc_ids, top_k=5):
        self.calls["passages_for"].append((query, list(doc_ids)))
        return list(self.passages_by_key[_key(query)])

    def _write_part_answer(self, part, context, passages_, table_sentences):
        self.calls["write_part_answer"].append(part)
        n = len(self.calls["write_part_answer"])
        if n in self.answer_side_effects:
            raise self.answer_side_effects[n]
        return self.paragraphs[_key(part)]

    def _name_criterion(self, part, facts):
        self.calls["name_criterion"].append({"part": part, "facts": list(facts)})
        return self.names[_key(part)]

    def _split_with_llm(self, question_text):
        self.calls["split_with_llm"].append(question_text)
        return list(self.llm_split)

    def llm_calls(self):
        return (len(self.calls["write_part_answer"]) + len(self.calls["name_criterion"])
                + len(self.calls["split_with_llm"]))


# --- neither case -------------------------------------------------------------------------


def test_neither_case_builds_one_criterion_per_covered_part_from_its_answer_sentences(monkeypatch):
    w = FakeWorld(monkeypatch)
    result = generate_for_question(TWO_PARTS, 10, "ALL")
    assert isinstance(result, GenerationResult)
    assert result.model_answer == HASH_TEXT + "\n\n" + BIN_TEXT
    assert result.model_answer_generated is True
    assert [c.name for c in result.criteria] == ["Hash table storage", "Binary search method"]
    assert all(isinstance(c, GeneratedCriterion) for c in result.criteria)
    # every sentence of the part's answer is one fact the criterion is marked on
    assert result.criteria[0].description == HASH_TEXT
    assert result.criteria[1].description == BIN_TEXT
    assert [c.warnings for c in result.criteria] == [[], []]
    assert result.uncovered_parts == []
    assert result.model == settings.OLLAMA_MODEL
    # the model only names each criterion, from its part and its facts
    assert w.calls["name_criterion"] == [{"part": HASH_Q, "facts": HASH_SENTENCES},
                                         {"part": BIN_Q, "facts": BIN_SENTENCES}]
    assert w.calls["passages_for"] == [(HASH_Q, ["doc1"]), (BIN_Q, ["doc1"])]
    assert w.calls["split_with_llm"] == []


def test_every_backed_sentence_is_a_fact_however_many_there_are(monkeypatch):
    sentences = HASH_SENTENCES + ["Chaining keeps a list of keys in each bucket.",
                                  "Open addressing stores colliding keys in other buckets.",
                                  "A good hash function spreads keys evenly over the buckets.",
                                  "The load factor is the number of keys divided by the number of buckets."]
    text = " ".join(sentences)
    FakeWorld(monkeypatch, passages_by_key={"hash": [_passage(text, 12)]}, paragraphs={"hash": text})
    (crit,) = generate_for_question(HASH_Q, 7, "ALL").criteria
    assert crit.description == text
    assert crit.warnings == []


def test_context_is_prepended_to_each_part_query(monkeypatch):
    w = FakeWorld(monkeypatch)
    question = "Hashing and searching are covered in unit 3. " + TWO_PARTS
    generate_for_question(question, 10, "ALL")
    queries = [q for q, _ in w.calls["passages_for"]]
    assert queries == ["Hashing and searching are covered in unit 3. " + HASH_Q,
                       "Hashing and searching are covered in unit 3. " + BIN_Q]


def test_uncovered_part_is_listed_and_gets_no_criterion(monkeypatch):
    w = FakeWorld(
        monkeypatch,
        passages_by_key={"stack": [_passage(STACK_TEXT, 55, score=BELOW_MIN)]},
        paragraphs={"binary": None},  # the model said NOT_COVERED
    )
    result = generate_for_question(THREE_PARTS, 10, "ALL")
    assert result.uncovered_parts == [BIN_Q, STACK_Q]
    assert [c.name for c in result.criteria] == ["Hash table storage"]
    assert result.criteria[0].max_marks == 10
    assert result.model_answer == HASH_TEXT
    assert w.calls["write_part_answer"] == [HASH_Q, BIN_Q]  # never for the retrieval-uncovered part
    assert [c["part"] for c in w.calls["name_criterion"]] == [HASH_Q]


def test_all_parts_uncovered_raises_nothing_covered(monkeypatch):
    w = FakeWorld(monkeypatch, passages_by_key={"hash": [], "binary": [_passage(BIN_TEXT, score=BELOW_MIN)]})
    with pytest.raises(NothingCovered):
        generate_for_question(TWO_PARTS, 10, "ALL")
    assert w.calls["write_part_answer"] == []
    assert w.calls["name_criterion"] == []


def test_unbacked_sentence_is_left_out_of_the_criterion(monkeypatch):
    # The model answer keeps it (it is the model's paragraph); the criterion does not mark it.
    paragraph = f"{HASH_SENTENCES[0]} {UNSUPPORTED} {HASH_SENTENCES[1]}"
    w = FakeWorld(monkeypatch, paragraphs={"hash": paragraph})
    result = generate_for_question(HASH_Q, 6, "ALL")
    (crit,) = result.criteria
    assert result.model_answer == paragraph
    assert crit.description == f"{HASH_SENTENCES[0]} {HASH_SENTENCES[1]}"
    assert crit.warnings == []
    assert w.calls["name_criterion"][0]["facts"] == HASH_SENTENCES[:2]


def test_criterion_with_no_backed_sentence_is_kept_with_warnings(monkeypatch):
    FakeWorld(monkeypatch, paragraphs={"hash": f"{UNSUPPORTED} {INVENTED}"}, names={"hash": "Hash table history"})
    (crit,) = generate_for_question(HASH_Q, 4, "ALL").criteria
    assert crit.name == "Hash table history"
    assert crit.description == f"{UNSUPPORTED} {INVENTED}"
    assert crit.warnings == [f"Not backed by the selected textbooks: {UNSUPPORTED}",
                             f"Not backed by the selected textbooks: {INVENTED}"]
    assert crit.max_marks == 4


INSTRUCTION = "Describe how a hash function maps each key to a bucket index."  # the NLI check passes it
INSTRUCTION_2 = "Explain why two keys can map to the same bucket."


def test_instruction_sentence_is_left_out(monkeypatch):
    FakeWorld(monkeypatch, paragraphs={"hash": f"{HASH_SENTENCES[0]} {INSTRUCTION}"})
    (crit,) = generate_for_question(HASH_Q, 6, "ALL").criteria
    assert crit.description == HASH_SENTENCES[0]
    assert crit.warnings == []
    assert crit.max_marks == 6


def test_answer_of_only_instructions_leaves_the_criterion_blank_for_the_teacher(monkeypatch):
    w = FakeWorld(monkeypatch, paragraphs={"hash": f"{INSTRUCTION} {INSTRUCTION_2}"})
    (crit,) = generate_for_question(HASH_Q, 6, "ALL").criteria
    assert crit.name == "What is a hash table"
    assert crit.description == ""
    assert crit.warnings == ["No factual point was left after the checks; write this criterion by hand"]
    assert crit.max_marks == 6
    assert w.calls["name_criterion"] == []  # nothing to name


LISTY = "A hash table stores keys such as names, numbers and dates."


def test_item_counting_sentence_is_left_out_when_other_facts_remain(monkeypatch):
    # The grader would mark the whole criterion by counting the listed items.
    text = f"{LISTY} {HASH_SENTENCES[1]}"
    FakeWorld(monkeypatch, passages_by_key={"hash": [_passage(text, 12)]}, paragraphs={"hash": text})
    (crit,) = generate_for_question(HASH_Q, 6, "ALL").criteria
    assert crit.description == HASH_SENTENCES[1]
    assert crit.warnings == []


def test_item_counting_sentence_that_is_the_only_fact_is_kept_with_warning(monkeypatch):
    FakeWorld(monkeypatch, passages_by_key={"hash": [_passage(LISTY, 12)]}, paragraphs={"hash": LISTY})
    (crit,) = generate_for_question(HASH_Q, 6, "ALL").criteria
    assert crit.description == LISTY
    assert crit.warnings == ["Uses 'such as'-style wording, which is marked by counting items"]


def test_unusable_name_falls_back_to_the_part_wording(monkeypatch):
    long_part = "Explain how a hash table stores keys and handles collisions between keys in buckets."
    FakeWorld(monkeypatch, names={"hash": None})
    result = generate_for_question(long_part, 5, "ALL")
    (crit,) = result.criteria
    assert crit.name == "Explain how a hash table stores keys and"
    assert crit.description == HASH_TEXT
    assert crit.warnings == []
    assert crit.max_marks == 5


def test_long_name_is_cut_to_eight_words(monkeypatch):
    FakeWorld(monkeypatch, names={"hash": "How a hash table stores its keys in an array of buckets"})
    (crit,) = generate_for_question(HASH_Q, 5, "ALL").criteria
    assert crit.name == "How a hash table stores its keys in"


def test_overlapping_criteria_warn_on_the_later_one(monkeypatch):
    question = "What is a hash table? Explain how a hash table stores keys."
    FakeWorld(monkeypatch)
    result = generate_for_question(question, 10, "ALL")
    assert result.criteria[0].warnings == []
    assert result.criteria[1].warnings == ["Overlaps with criterion 1"]


# --- marks ---------------------------------------------------------------------------------


def test_marks_sum_to_question_total(monkeypatch):
    FakeWorld(monkeypatch)
    result = generate_for_question(THREE_PARTS, 20, "ALL")
    assert [c.max_marks for c in result.criteria] == [7.5, 7.5, 5.0]  # 3, 3, 2 sentences
    assert sum(c.max_marks for c in result.criteria) == pytest.approx(20)
    assert all(c.warnings == [] for c in result.criteria)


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


def test_teacher_sentences_are_never_dropped(monkeypatch):
    # The teacher's words are the authority: an unbacked, instruction-like or listing sentence stays.
    answer = f"{HASH_SENTENCES[0]} {INVENTED} {INSTRUCTION} {LISTY}"
    FakeWorld(monkeypatch)
    (crit,) = generate_for_question(HASH_Q, 4, "ALL", model_answer=answer).criteria
    assert crit.description == answer
    assert f"Not backed by the selected textbooks: {INVENTED}" in crit.warnings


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
    assert [c["part"] for c in w.calls["name_criterion"]] == [HASH_Q, BIN_Q]
    assert len(result.criteria) == 2


def test_split_of_question_with_trailing_marks_has_clean_last_part():
    from backend.app.services.rubric_generation import generator, parts as parts_mod
    qp = parts_mod.split_question(generator._without_trailing_marks("Explain X, and compare Y. (20 marks)"))
    assert qp.parts[-1] == "compare Y."
    assert generator._without_trailing_marks("Explain the 20 marks scheme.") == "Explain the 20 marks scheme."


def test_trailing_marks_are_stripped_before_the_llm_split(monkeypatch):
    w = FakeWorld(monkeypatch, llm_split=["say what a hash table is", "say how binary search works on its input"])
    generate_for_question(LONG_ONE_PART + " (20 marks)", 10, "ALL")
    assert w.calls["split_with_llm"] == [LONG_ONE_PART]


# --- marks weight ---------------------------------------------------------------------------


def test_all_unbacked_generated_criterion_weighs_one_fact(monkeypatch):
    FakeWorld(monkeypatch, paragraphs={"hash": f"{UNSUPPORTED} {INVENTED}",
                                       "binary": " ".join(BIN_SENTENCES[:2])})
    result = generate_for_question(THREE_PARTS, 20, "ALL")
    hash_crit, bin_crit, stack_crit = result.criteria
    assert hash_crit.description == f"{UNSUPPORTED} {INVENTED}"  # kept, with warnings
    # weights 1, 2, 2: the unbacked criterion gets the fewest marks, not the most
    assert [c.max_marks for c in result.criteria] == [4.0, 8.0, 8.0]
    assert sum(c.max_marks for c in result.criteria) == pytest.approx(20)


def test_teacher_unbacked_criterion_keeps_its_sentence_count_as_weight(monkeypatch):
    answer = f"{HASH_SENTENCES[0]}\n{BIN_SENTENCES[0]} {BIN_SENTENCES[1]}"
    FakeWorld(monkeypatch, passages_by_key={"binary": [_passage(BIN_TEXT, 40, score=BELOW_MIN)]})
    result = generate_for_question(TWO_PARTS, 9, "ALL", model_answer=answer)
    hash_crit, bin_crit = result.criteria
    assert bin_crit.warnings == [f"Not backed by the selected textbooks: {p}" for p in BIN_SENTENCES[:2]]
    assert [c.max_marks for c in result.criteria] == [3.0, 6.0]  # weights 1, 2


def test_left_out_sentences_do_not_count_toward_the_marks_split(monkeypatch):
    FakeWorld(monkeypatch, paragraphs={"hash": f"{HASH_SENTENCES[0]} {INSTRUCTION} {UNSUPPORTED}"})
    result = generate_for_question(TWO_PARTS, 8, "ALL")
    # weights 1 (one fact left) : 3 (binary search)
    assert [c.max_marks for c in result.criteria] == [2.5, 5.5]
