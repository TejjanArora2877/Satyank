"""Generate a question's model answer and rubric (the four cases).

The LLM calls (write_part_answer, write_criterion, split_with_llm) and retrieval (passages_for,
ready_documents_in_scope) are patched; the checks use the real NLI and MiniLM models, so the
passages and points are short, unambiguous sentences.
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

HASH_TEXT = ("A hash table stores keys in an array of buckets. A hash function maps each key to a "
             "bucket index. Two keys that map to the same bucket cause a collision.")
BIN_TEXT = ("Binary search works on a sorted array. Binary search halves the search interval at each "
            "step. Binary search runs in logarithmic time.")
STACK_TEXT = ("A stack is a last in first out data structure. Items are pushed onto and popped from "
              "the top of a stack.")

HASH_POINTS = ["A hash table stores keys in an array of buckets",
               "A hash function maps each key to a bucket index",
               "Two keys that map to the same bucket cause a collision"]
BIN_POINTS = ["Binary search works on a sorted array",
              "Binary search halves the search interval at each step",
              "Binary search runs in logarithmic time"]
STACK_POINTS = ["A stack is a last in first out data structure",
                "Items are pushed onto and popped from the top of a stack"]
UNSUPPORTED = "Hash tables keep their keys sorted in alphabetical order"
INVENTED = "Hash tables were invented by IBM engineers in 1953"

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
DEFAULT_CRITERIA = {
    "hash": {"name": "Hash table storage", "points": HASH_POINTS},
    "binary": {"name": "Binary search method", "points": BIN_POINTS},
    "stack": {"name": "Stack order", "points": STACK_POINTS},
}


class FakeWorld:
    """Scripted retrieval and LLM replies, keyed by part topic; records every call."""

    def __init__(self, monkeypatch, *, passages_by_key=None, paragraphs=None, criteria=None,
                 llm_split: Optional[List[str]] = None, ready=("doc1",)):
        self.passages_by_key = dict(DEFAULT_PASSAGES, **(passages_by_key or {}))
        self.paragraphs = dict(DEFAULT_PARAGRAPHS, **(paragraphs or {}))
        # criteria: key -> one reply (used for every call) or a list of replies (popped per call)
        self.criteria: Dict[str, object] = dict(DEFAULT_CRITERIA, **(criteria or {}))
        self.llm_split = llm_split or []
        self.ready = list(ready)
        self.calls: Dict[str, list] = {"passages_for": [], "write_part_answer": [],
                                       "write_criterion": [], "split_with_llm": [], "ready": []}
        self.answer_side_effects: Dict[int, Exception] = {}
        monkeypatch.setattr(passages, "ready_documents_in_scope", self._ready)
        monkeypatch.setattr(passages, "passages_for", self._passages_for)
        monkeypatch.setattr(llm, "write_part_answer", self._write_part_answer)
        monkeypatch.setattr(llm, "write_criterion", self._write_criterion)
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

    def _write_criterion(self, part, paragraph, feedback=None):
        self.calls["write_criterion"].append({"part": part, "paragraph": paragraph, "feedback": feedback})
        reply = self.criteria[_key(part)]
        if isinstance(reply, list):
            reply = reply.pop(0)
        return None if reply is None else {"name": reply["name"], "points": list(reply["points"])}

    def _split_with_llm(self, question_text):
        self.calls["split_with_llm"].append(question_text)
        return list(self.llm_split)

    def llm_calls(self):
        return (len(self.calls["write_part_answer"]) + len(self.calls["write_criterion"])
                + len(self.calls["split_with_llm"]))


def _crit(points, name="Criterion"):
    return {"name": name, "points": list(points)}


# --- neither case -------------------------------------------------------------------------


def test_neither_case_builds_one_criterion_per_covered_part_and_joins_answer(monkeypatch):
    w = FakeWorld(monkeypatch)
    result = generate_for_question(TWO_PARTS, 10, "ALL")
    assert isinstance(result, GenerationResult)
    assert result.model_answer == HASH_TEXT + "\n\n" + BIN_TEXT
    assert result.model_answer_generated is True
    assert [c.name for c in result.criteria] == ["Hash table storage", "Binary search method"]
    assert all(isinstance(c, GeneratedCriterion) for c in result.criteria)
    assert result.criteria[0].description == "; ".join(HASH_POINTS)
    assert result.criteria[1].description == "; ".join(BIN_POINTS)
    assert [c.warnings for c in result.criteria] == [[], []]
    assert result.uncovered_parts == []
    assert result.model == settings.OLLAMA_MODEL
    # one criterion call per part; no retry when every check passes
    assert [c["part"] for c in w.calls["write_criterion"]] == [HASH_Q, BIN_Q]
    assert [c["paragraph"] for c in w.calls["write_criterion"]] == [HASH_TEXT, BIN_TEXT]
    assert w.calls["passages_for"] == [(HASH_Q, ["doc1"]), (BIN_Q, ["doc1"])]
    assert w.calls["split_with_llm"] == []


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
    assert [c["part"] for c in w.calls["write_criterion"]] == [HASH_Q]


def test_all_parts_uncovered_raises_nothing_covered(monkeypatch):
    w = FakeWorld(monkeypatch, passages_by_key={"hash": [], "binary": [_passage(BIN_TEXT, score=BELOW_MIN)]})
    with pytest.raises(NothingCovered):
        generate_for_question(TWO_PARTS, 10, "ALL")
    assert w.calls["write_part_answer"] == []
    assert w.calls["write_criterion"] == []


def test_unsupported_point_is_retried_then_dropped(monkeypatch):
    reply = _crit(HASH_POINTS[:2] + [UNSUPPORTED], "Hash table storage")
    w = FakeWorld(monkeypatch, criteria={"hash": [reply, reply]})
    result = generate_for_question(HASH_Q, 6, "ALL")
    calls = w.calls["write_criterion"]
    assert len(calls) == 2
    assert calls[0]["feedback"] is None
    assert UNSUPPORTED in calls[1]["feedback"]
    (crit,) = result.criteria
    assert crit.description == "; ".join(HASH_POINTS[:2])
    assert crit.warnings == []
    assert crit.max_marks == 6


def test_retry_reply_is_used_when_it_fixes_the_point(monkeypatch):
    first = _crit(HASH_POINTS[:2] + [UNSUPPORTED], "Hash table storage")
    second = _crit(HASH_POINTS, "Hash table storage")
    w = FakeWorld(monkeypatch, criteria={"hash": [first, second]})
    result = generate_for_question(HASH_Q, 6, "ALL")
    assert len(w.calls["write_criterion"]) == 2
    assert result.criteria[0].description == "; ".join(HASH_POINTS)
    assert result.criteria[0].warnings == []


def test_criterion_with_no_supported_points_is_kept_with_warning(monkeypatch):
    reply = _crit([UNSUPPORTED, INVENTED], "Hash table history")
    w = FakeWorld(monkeypatch, criteria={"hash": [reply, reply]})
    result = generate_for_question(HASH_Q, 4, "ALL")
    assert len(w.calls["write_criterion"]) == 2
    (crit,) = result.criteria
    assert crit.name == "Hash table history"
    assert crit.description == f"{UNSUPPORTED}; {INVENTED}"
    assert f"Not backed by the selected textbooks: {UNSUPPORTED}" in crit.warnings
    assert f"Not backed by the selected textbooks: {INVENTED}" in crit.warnings
    # the generated paragraph does not state them either
    assert f"The model answer does not state: {UNSUPPORTED}" in crit.warnings
    assert crit.max_marks == 4


def test_point_missing_from_paragraph_is_warned(monkeypatch):
    # The textbook backs all three points, but the paragraph states only the first two.
    paragraph = "A hash table stores keys in an array of buckets. A hash function maps each key to a bucket index."
    w = FakeWorld(monkeypatch, paragraphs={"hash": paragraph})
    result = generate_for_question(HASH_Q, 6, "ALL")
    calls = w.calls["write_criterion"]
    assert len(calls) == 2 and HASH_POINTS[2] in calls[1]["feedback"]
    (crit,) = result.criteria
    assert crit.description == "; ".join(HASH_POINTS)
    assert crit.warnings == [f"The model answer does not state: {HASH_POINTS[2]}"]


def test_item_counting_wording_is_retried_then_warned(monkeypatch):
    keys = "A hash table stores keys such as names, numbers and dates"
    text = f"{keys}. {HASH_POINTS[1]}."
    listy = _crit([keys, HASH_POINTS[1]], "Hash keys")
    w = FakeWorld(monkeypatch, passages_by_key={"hash": [_passage(text, 12)]}, paragraphs={"hash": text},
                  criteria={"hash": [listy, listy]})
    result = generate_for_question(HASH_Q, 6, "ALL")
    calls = w.calls["write_criterion"]
    assert len(calls) == 2
    assert "such as" in calls[1]["feedback"]
    assert "Uses 'such as'-style wording, which is marked by counting items" in result.criteria[0].warnings


def test_bad_json_twice_gives_warning_not_error(monkeypatch):
    long_part = "Explain how a hash table stores keys and handles collisions between keys in buckets."
    w = FakeWorld(monkeypatch, criteria={"hash": None})
    result = generate_for_question(long_part, 5, "ALL")
    assert len(w.calls["write_criterion"]) == 1  # write_criterion already retried internally
    (crit,) = result.criteria
    assert crit.name == "Explain how a hash table stores keys and"
    assert len(crit.name.split()) == 8
    assert crit.description == ""
    assert crit.max_marks == 5
    assert len(crit.warnings) == 1 and crit.warnings[0]
    assert result.model_answer == HASH_TEXT


def test_overlapping_criteria_warn_on_the_later_one(monkeypatch):
    question = "What is a hash table? Explain how a hash table stores keys."
    same = _crit(HASH_POINTS[:2], "Hash table storage")
    FakeWorld(monkeypatch, criteria={"hash": same})
    result = generate_for_question(question, 10, "ALL")
    assert result.criteria[0].warnings == []
    assert result.criteria[1].warnings == ["Overlaps with criterion 1"]


# --- marks ---------------------------------------------------------------------------------


def test_marks_sum_to_question_total(monkeypatch):
    FakeWorld(monkeypatch)
    result = generate_for_question(THREE_PARTS, 20, "ALL")
    assert [c.max_marks for c in result.criteria] == [7.5, 7.5, 5.0]  # 3, 3, 2 points
    assert sum(c.max_marks for c in result.criteria) == pytest.approx(20)
    assert all(c.warnings == [] for c in result.criteria)


def test_total_too_small_for_parts_raises_input_error(monkeypatch):
    w = FakeWorld(monkeypatch)
    with pytest.raises(GenerationInputError) as e:
        generate_for_question(THREE_PARTS, 1, "ALL")
    assert str(e.value) == "The question's marks are too few to split across its 3 parts."
    assert w.calls["write_criterion"] == []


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
    assert w.calls["write_criterion"] == []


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


def test_teacher_model_answer_is_returned_unchanged(monkeypatch):
    hash_reply = _crit([HASH_POINTS[0], INVENTED], "Hash table storage")
    bin_reply = _crit(BIN_POINTS[:2], "Binary search method")
    # A retry would drop the teacher's unbacked point; it must never be asked for.
    would_be_retry = _crit([HASH_POINTS[0], HASH_POINTS[0]], "Hash table storage")
    w = FakeWorld(monkeypatch, criteria={"hash": [hash_reply, would_be_retry], "binary": bin_reply})
    result = generate_for_question(TWO_PARTS, 10, "ALL", model_answer=TEACHER_ANSWER)
    assert [c["part"] for c in w.calls["write_criterion"]] == [HASH_Q, BIN_Q]  # no retry
    assert result.model_answer == TEACHER_ANSWER
    assert result.model_answer_generated is False
    assert w.calls["write_part_answer"] == []
    # each sentence went to its most similar part
    paragraphs = {c["part"]: c["paragraph"] for c in w.calls["write_criterion"]}
    assert paragraphs[HASH_Q] == ("A hash table stores keys in an array of buckets. "
                                  "Hash tables were invented by IBM engineers in 1953.")
    assert paragraphs[BIN_Q] == ("Binary search works on a sorted array. "
                                 "Binary search halves the search interval at each step.")
    hash_crit, bin_crit = result.criteria
    # the unsupported point is kept, with a warning only
    assert hash_crit.description == f"{HASH_POINTS[0]}; {INVENTED}"
    assert hash_crit.warnings == [f"Not backed by the selected textbooks: {INVENTED}"]
    assert bin_crit.warnings == []
    assert sum(c.max_marks for c in result.criteria) == pytest.approx(10)
    assert result.uncovered_parts == []
    assert hash_crit.sources == [{"document_title": "Data Structures", "page_number": 12}]


def test_teacher_answer_part_with_no_sentence_warns_on_preceding_criterion(monkeypatch):
    answer = ("A hash table stores keys in an array of buckets. A hash function maps each key to a bucket index.\n"
              "A stack is a last in first out data structure. Items are pushed onto and popped from the top of a stack.")
    w = FakeWorld(monkeypatch, criteria={"hash": _crit(HASH_POINTS[:2], "Hash table storage"),
                                         "stack": _crit(STACK_POINTS, "Stack order")})
    result = generate_for_question(THREE_PARTS, 10, "ALL", model_answer=answer)
    assert result.model_answer == answer
    assert result.uncovered_parts == [BIN_Q]
    assert [c.name for c in result.criteria] == ["Hash table storage", "Stack order"]
    assert [c["part"] for c in w.calls["write_criterion"]] == [HASH_Q, STACK_Q]
    warning = f"No sentence of the model answer addresses this part: {BIN_Q}"
    assert warning in result.criteria[0].warnings
    assert warning not in result.criteria[1].warnings


def test_teacher_answer_first_part_with_no_sentence_warns_on_first_criterion(monkeypatch):
    answer = "Binary search works on a sorted array. Binary search halves the search interval at each step."
    FakeWorld(monkeypatch, criteria={"binary": _crit(BIN_POINTS[:2], "Binary search method")})
    result = generate_for_question(TWO_PARTS, 10, "ALL", model_answer=answer)
    assert result.uncovered_parts == [HASH_Q]
    (crit,) = result.criteria
    assert crit.warnings == [f"No sentence of the model answer addresses this part: {HASH_Q}"]
    assert crit.max_marks == 10


def test_teacher_answer_part_uncovered_by_textbook_still_gets_criterion(monkeypatch):
    answer = "Binary search works on a sorted array. Binary search halves the search interval at each step."
    w = FakeWorld(monkeypatch, passages_by_key={"binary": [_passage(BIN_TEXT, 40, score=BELOW_MIN)]},
                  criteria={"binary": [_crit(BIN_POINTS[:2], "Binary search method"),
                                       _crit(["Binary search is fast"] * 2, "Would-be retry")]})
    result = generate_for_question(BIN_Q, 4, "ALL", model_answer=answer)
    assert len(w.calls["write_criterion"]) == 1  # no grounding retry for a teacher criterion
    (crit,) = result.criteria
    assert crit.description == "; ".join(BIN_POINTS[:2])
    assert crit.sources == []
    assert crit.warnings == [f"Not backed by the selected textbooks: {p}" for p in BIN_POINTS[:2]]
    assert result.uncovered_parts == []


def test_teacher_unbacked_point_is_not_retried_or_dropped(monkeypatch):
    answer = ("A hash table stores keys in an array of buckets. "
              "Hash tables were invented by IBM engineers in 1953.")
    first = _crit([HASH_POINTS[0], INVENTED], "Hash table storage")
    retry = _crit([HASH_POINTS[0], HASH_POINTS[0]], "Hash table storage")
    w = FakeWorld(monkeypatch, criteria={"hash": [first, retry]})
    result = generate_for_question(HASH_Q, 4, "ALL", model_answer=answer)
    assert len(w.calls["write_criterion"]) == 1
    (crit,) = result.criteria
    assert crit.description == f"{HASH_POINTS[0]}; {INVENTED}"
    assert crit.warnings == [f"Not backed by the selected textbooks: {INVENTED}"]


def test_teacher_retry_is_for_unstated_points_only(monkeypatch):
    # INVENTED is unbacked (no retry for that); HASH_POINTS[1] is backed but the teacher never says it.
    answer = ("A hash table stores keys in an array of buckets. "
              "Hash tables were invented by IBM engineers in 1953.")
    first = _crit([HASH_POINTS[0], INVENTED, HASH_POINTS[1]], "Hash table storage")
    retry = _crit([HASH_POINTS[0], INVENTED], "Hash table storage")
    w = FakeWorld(monkeypatch, criteria={"hash": [first, retry]})
    result = generate_for_question(HASH_Q, 4, "ALL", model_answer=answer)
    calls = w.calls["write_criterion"]
    assert len(calls) == 2
    assert HASH_POINTS[1] in calls[1]["feedback"]
    assert INVENTED not in calls[1]["feedback"]
    assert "textbook" not in calls[1]["feedback"]
    (crit,) = result.criteria
    assert crit.description == f"{HASH_POINTS[0]}; {INVENTED}"
    assert crit.warnings == [f"Not backed by the selected textbooks: {INVENTED}"]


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
    assert w.calls["write_criterion"] == []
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
    assert [c["part"] for c in w.calls["write_criterion"]] == [HASH_Q, BIN_Q]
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


# --- marks weight of unbacked criteria -----------------------------------------------------


def test_all_unbacked_generated_criterion_weighs_one_point(monkeypatch):
    unbacked = _crit([UNSUPPORTED, INVENTED], "Hash table history")
    FakeWorld(monkeypatch, criteria={"hash": [unbacked, unbacked],
                                     "binary": _crit(BIN_POINTS[:2], "Binary search method"),
                                     "stack": _crit(STACK_POINTS, "Stack order")})
    result = generate_for_question(THREE_PARTS, 20, "ALL")
    hash_crit, bin_crit, stack_crit = result.criteria
    assert hash_crit.description == f"{UNSUPPORTED}; {INVENTED}"  # kept, with warnings
    assert f"Not backed by the selected textbooks: {UNSUPPORTED}" in hash_crit.warnings
    # weights 1, 2, 2: the unbacked criterion gets the fewest marks, not the most
    assert [c.max_marks for c in result.criteria] == [4.0, 8.0, 8.0]
    assert hash_crit.max_marks < bin_crit.max_marks
    assert sum(c.max_marks for c in result.criteria) == pytest.approx(20)


def test_teacher_unbacked_criterion_keeps_its_point_count_as_weight(monkeypatch):
    answer = ("A hash table stores keys in an array of buckets.\n"
              "Binary search works on a sorted array. Binary search halves the search interval at each step.")
    FakeWorld(monkeypatch, passages_by_key={"binary": [_passage(BIN_TEXT, 40, score=BELOW_MIN)]},
              criteria={"hash": _crit(HASH_POINTS[:1], "Hash table storage"),
                        "binary": _crit(BIN_POINTS[:2], "Binary search method")})
    result = generate_for_question(TWO_PARTS, 9, "ALL", model_answer=answer)
    hash_crit, bin_crit = result.criteria
    assert bin_crit.warnings == [f"Not backed by the selected textbooks: {p}" for p in BIN_POINTS[:2]]
    assert [c.max_marks for c in result.criteria] == [3.0, 6.0]  # weights 1, 2


# --- points that are not facts -------------------------------------------------------------

INSTRUCTION = "Describe how a hash function maps each key to a bucket index"  # the NLI check passes it


def test_instruction_point_is_retried_with_feedback(monkeypatch):
    first = _crit([HASH_POINTS[0], INSTRUCTION], "Hash table storage")
    second = _crit(HASH_POINTS[:2], "Hash table storage")
    w = FakeWorld(monkeypatch, criteria={"hash": [first, second]})
    result = generate_for_question(HASH_Q, 6, "ALL")
    calls = w.calls["write_criterion"]
    assert len(calls) == 2
    assert "State facts, not instructions" in calls[1]["feedback"]
    assert INSTRUCTION in calls[1]["feedback"]
    (crit,) = result.criteria
    assert crit.description == "; ".join(HASH_POINTS[:2])
    assert crit.warnings == []


def test_instruction_point_that_persists_is_dropped(monkeypatch):
    reply = _crit([HASH_POINTS[0], INSTRUCTION], "Hash table storage")
    w = FakeWorld(monkeypatch, criteria={"hash": [reply, reply]})
    result = generate_for_question(HASH_Q, 6, "ALL")
    assert len(w.calls["write_criterion"]) == 2
    (crit,) = result.criteria
    assert crit.description == HASH_POINTS[0]
    assert crit.warnings == []
    assert crit.max_marks == 6


def test_teacher_case_instruction_point_is_retried_then_dropped(monkeypatch):
    answer = "A hash table stores keys in an array of buckets. A hash function maps each key to a bucket index."
    reply = _crit([HASH_POINTS[0], INSTRUCTION], "Hash table storage")
    w = FakeWorld(monkeypatch, criteria={"hash": [reply, reply]})
    result = generate_for_question(HASH_Q, 6, "ALL", model_answer=answer)
    calls = w.calls["write_criterion"]
    assert len(calls) == 2
    assert "State facts, not instructions" in calls[1]["feedback"] and INSTRUCTION in calls[1]["feedback"]
    (crit,) = result.criteria
    assert crit.description == HASH_POINTS[0]
    assert crit.warnings == []


INSTRUCTION_2 = "Explain why two keys can map to the same bucket"


def test_criterion_of_only_instruction_points_is_left_blank_for_the_teacher(monkeypatch):
    reply = _crit([INSTRUCTION, INSTRUCTION_2], "Hash functions")
    w = FakeWorld(monkeypatch, criteria={"hash": [reply, reply]})
    result = generate_for_question(HASH_Q, 6, "ALL")
    assert len(w.calls["write_criterion"]) == 2
    (crit,) = result.criteria
    assert crit.name == "Hash functions"
    assert crit.description == ""
    assert crit.warnings == ["No factual point was left after the checks; write this criterion by hand"]
    assert crit.max_marks == 6


def test_dropped_instruction_points_do_not_count_toward_the_marks_split(monkeypatch):
    hash_reply = _crit([HASH_POINTS[0], INSTRUCTION], "Hash table storage")
    FakeWorld(monkeypatch, criteria={"hash": [hash_reply, hash_reply]})
    result = generate_for_question(TWO_PARTS, 8, "ALL")
    # weights 1 (one fact left) : 3 (binary search), not 2 : 3
    assert [c.max_marks for c in result.criteria] == [2.5, 5.5]


def test_factual_points_get_no_not_a_fact_feedback_or_warning(monkeypatch):
    w = FakeWorld(monkeypatch, criteria={"hash": _crit(HASH_POINTS, "Hash table storage")})
    result = generate_for_question(HASH_Q, 6, "ALL")
    assert [c["feedback"] for c in w.calls["write_criterion"]] == [None]
    assert result.criteria[0].warnings == []
