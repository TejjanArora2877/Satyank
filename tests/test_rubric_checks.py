"""Checks on generated points (NLI support, wording, overlap) and the marks split.
Uses the real NLI and MiniLM models, as the grading tests do."""
import pytest

from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation.checks import (
    ENTAIL_MIN, OVERLAP_MAX, earned_by, entailments, has_item_counting_wording, not_facts, overlapping, split_marks,
    unsupported_points,
)

PREMISE = "Regular languages are closed under intersection."
SUPPORTED = "Regular languages are closed under intersection"
UNSUPPORTED = "Context-free languages are closed under intersection"


def test_thresholds():
    assert ENTAIL_MIN == 0.5
    assert OVERLAP_MAX == 0.85


def test_split_marks_sums_exactly():
    assert split_marks(20, [3, 3, 2]) == [7.5, 7.5, 5.0]
    assert split_marks(7, [1, 1, 1]) == [2.5, 2.5, 2.0]
    with pytest.raises(ValueError):
        split_marks(1, [1, 1, 1, 1])
    for total, weights in [(20, [3, 3, 2]), (7, [1, 1, 1]), (7.3, [2, 1]), (5, [1, 4, 4, 1]), (2, [1, 1, 1, 1])]:
        marks = split_marks(total, weights)
        assert sum(marks) == pytest.approx(total, abs=1e-9)
        assert all(m >= 0.5 for m in marks)


def test_split_marks_sub_half_remainder_goes_to_heaviest_first():
    marks = split_marks(7.3, [1, 3, 3])
    assert sum(marks) == pytest.approx(7.3, abs=1e-9)
    extra = [round(m % 0.5, 4) for m in marks]
    assert extra == [0.0, 0.3, 0.0]


@pytest.mark.parametrize("total,weights", [(0, [1]), (-1, [1]), (5, []), (5, [1, 0]), (5, [1, -1])])
def test_split_marks_invalid(total, weights):
    with pytest.raises(ValueError):
        split_marks(total, weights)


def test_unsupported_points_flags_point_absent_from_passages():
    scores = ModelsLoader.predict_nli_batch([(PREMISE, SUPPORTED), (PREMISE, UNSUPPORTED)])
    print("NLI entailment scores:", scores[0]["entailment"], scores[1]["entailment"])
    assert unsupported_points([SUPPORTED, UNSUPPORTED], [PREMISE]) == [UNSUPPORTED]


def test_unsupported_points_any_premise_supports():
    other = "Stacks follow last in first out order."
    assert unsupported_points([SUPPORTED], [other, PREMISE]) == []


def test_unsupported_points_empty_inputs():
    assert unsupported_points([], [PREMISE]) == []
    assert unsupported_points(["a point", "another"], []) == ["a point", "another"]


def test_entailments_are_sent_by_length_and_returned_in_order(monkeypatch):
    # Pairs of similar length are padded together, which makes a long list several times faster.
    sent = []

    def fake(cls, pairs, **kwargs):
        sent.extend(pairs)
        return [{"entailment": len(p) / 100, "neutral": 0.0, "contradiction": 0.0} for p, _ in pairs]

    monkeypatch.setattr(ModelsLoader, "predict_nli_batch", classmethod(fake))
    pairs = [("c" * 30, "h"), ("a" * 10, "h"), ("b" * 20, "h"), ("a" * 10, "h")]
    assert entailments(pairs) == [0.3, 0.1, 0.2, 0.1]
    assert [len(p) for p, _ in sent] == [10, 10, 20, 30]
    assert entailments([]) == []


def test_earned_by_asks_the_real_grader():
    ask = dict(question="What is a hash table?", name="What is a hash table",
               model_answer="A hash table stores keys in an array of buckets. A hash function picks the bucket.")
    fact = "A hash table stores keys in an array of buckets"
    assert earned_by("A hash table stores keys in an array of buckets.", fact, **ask) is True
    assert earned_by("What is a hash table?", fact, **ask) is False
    assert earned_by("Paris is the capital of France.", fact, **ask) is False


def test_earned_by_finds_a_fact_the_question_gives_away():
    # The grader accepts a restated question for some facts the question does not state.
    ask = dict(question="Explain what a stack is.", name="Explain what a stack is",
               model_answer="A stack is a last in first out data structure. Items are pushed onto the top.")
    assert earned_by("Explain what a stack is.", "A stack is a last in first out data structure", **ask) is True


def test_item_counting_wording_detected():
    assert has_item_counting_wording("Identifies uses such as caching, indexing") is True
    assert has_item_counting_wording("Hash tables give O(1) average lookup") is False


def test_overlapping_detects_near_duplicates():
    descriptions = [
        "Hash tables give constant time average lookup",
        "Binary search runs in logarithmic time on sorted arrays",
        "Hash tables give constant time average lookup.",
    ]
    assert overlapping(descriptions) == [2]
    assert overlapping(descriptions[:2]) == []
    assert overlapping([]) == []


@pytest.mark.parametrize("point", [
    "Describe n-gram Markov equivalence classes",
    "explain how a stack works",
    "  Compare the two sorting algorithms",
    "How does binary search halve the interval",
    "Why hash tables need a hash function",
    "The complexity classes P and NP are correctly identified.",
    "The algorithm is Correctly Described",
    "Each step is accurately described",
    "The proof is correctly explained",
])
def test_not_facts_flags_instructions_and_self_referential_points(point):
    assert not_facts([point]) == [point]


@pytest.mark.parametrize("point", [
    "A stack is a last in first out data structure",
    "Teachers explain the theorem before the proof",  # "explain" not at the start
    "Lists are ordered collections",  # "Lists" is not the verb "list"
    "However, binary search needs a sorted array",  # "However" is not "how"
    "The key is identified by its hash",
])
def test_not_facts_leaves_factual_points_alone(point):
    assert not_facts([point]) == []


def test_not_facts_keeps_order_and_handles_empty():
    pts = ["A stack is a list", "Define a stack", "Explain a queue"]
    assert not_facts(pts) == ["Define a stack", "Explain a queue"]
    assert not_facts([]) == []
