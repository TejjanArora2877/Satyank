"""The marks a question states for its parts."""
import pytest

from backend.app.services.rubric_generation.marks import part_marks, read_marks, stated_before
from backend.app.services.rubric_generation.parts import split_question


def _marks(question, max_marks):
    text, tokens = read_marks(question)
    return part_marks(text, tokens, split_question(text).parts, max_marks)


@pytest.mark.parametrize("question, text, values", [
    ("Explain X fully (8 marks). Discuss Y(12 marks).", "Explain X fully. Discuss Y.", [8, 12]),
    ("(a) Explain X. (8 marks) (b) Discuss Y. [12 Marks]", "(a) Explain X. (b) Discuss Y.", [8, 12]),
    ("Explain X. (20 marks).", "Explain X.", [20]),
    ("Explain X.\n  (2.5 pts)", "Explain X.", [2.5]),
    ("Explain X. 20 marks", "Explain X.", []),
    ("Explain X 20 marks.", "Explain X", []),
    ("Explain the 20 marks scheme.", "Explain the 20 marks scheme.", []),
    ("Explain O(n) and f(8).", "Explain O(n) and f(8).", []),
    ("", "", []),
])
def test_marks_tokens_are_taken_out(question, text, values):
    got, tokens = read_marks(question)
    assert got == text
    assert [v for _, v in tokens] == values


@pytest.mark.parametrize("question", [
    "Explain stacks fully (5 marks). Discuss queues in depth (15 marks).",
    "Explain stacks fully(5 marks). Discuss queues in depth(15 marks).",
    "Explain stacks. (5 marks) Discuss queues. (15 marks) (20 marks)",
    "(a) Explain stacks. (5 marks) (b) Discuss queues. (15 marks)",
    "(a) Explain stacks. [5 marks] (b) Discuss queues. [15 marks] [20 marks]",
    "Stacks and queues are lists. Explain stacks (5 marks), and discuss the queue (15 marks).",
])
def test_each_part_gets_exactly_its_marks(question):
    assert _marks(question, 20) == [5.0, 15.0]


def test_marks_that_do_not_add_up_are_weights():
    assert _marks("Explain stacks (8 marks). Discuss queues (12 marks).", 10) == [4.0, 6.0]
    assert _marks("Explain stacks (8 marks). Discuss queues (12 marks) (25 marks).", 10) == [4.0, 6.0]


@pytest.mark.parametrize("question", [
    "Explain stacks (5 marks). Discuss queues.",
    "Explain stacks. Discuss queues. (20 marks)",
    "Explain stacks. (20 marks)",
    "Explain stacks (0 marks). Discuss queues (20 marks).",
    "Explain stacks. Discuss queues.",
])
def test_no_part_marks_unless_every_part_states_its_own(question):
    assert _marks(question, 20) is None


def test_merged_parts_add_their_marks():
    topics = ("arrays", "linked lists", "stacks", "queues", "binary trees", "graphs")
    question = " ".join(f"({c}) Explain {t}. (5 marks)" for c, t in zip("abcdef", topics))
    for text in (question, question + " (30 marks)"):
        marks = _marks(text, 30)
        assert sorted(marks) == [5, 5, 5, 5, 10]


def test_parts_that_are_not_in_the_question_have_no_marks():
    text, tokens = read_marks("Explain stacks (5 marks). Discuss queues (15 marks).")
    assert part_marks(text, tokens, ["Explain heaps", "Discuss queues"], 20) is None
    assert part_marks(text, tokens, ["Discuss queues", "Explain stacks"], 20) is None


def test_parts_with_the_same_opening_are_told_apart():
    question = "(a) Explain sorting. (5 marks) (b) Explain sorting. (15 marks)"
    assert _marks(question, 20) == [5.0, 15.0]


def test_marks_between_the_introduction_and_the_first_part():
    def before(question, part, max_marks=20):
        return stated_before(*read_marks(question), part, max_marks)

    question = "Define stacks (5 marks). Explain queues (5 marks). Discuss heaps (10 marks)."
    assert before(question, "Explain queues.") is True
    assert before(question, "Define stacks.") is False
    assert before(question, "not in the question") is False
    assert before("Examine stacks. Explain queues (5 marks). Discuss heaps (15 marks).", "Explain queues.") is False
    # the question's total, not the introduction's marks
    assert before("(20 marks) Examine stacks. Explain queues. Discuss heaps.", "Explain queues.") is False
    assert before("Question 1 (20 marks) Examine stacks. Explain queues.", "Explain queues.") is False


def test_too_few_marks_for_the_parts_are_left_to_the_caller():
    assert _marks("Explain stacks (8 marks). Discuss queues (12 marks).", 0.5) is None
