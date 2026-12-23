"""The marks a question states for its parts."""
import pytest

from backend.app.services.rubric_generation.marks import part_marks, read_marks
from backend.app.services.rubric_generation.parts import QuestionParts, split_question


def _read(question, max_marks):
    text, tokens = read_marks(question)
    return part_marks(text, tokens, split_question(text), max_marks)


def _marks(question, max_marks):
    return _read(question, max_marks)[1]


@pytest.mark.parametrize("question, text, values", [
    ("Explain X fully (8 marks). Discuss Y(12 marks).", "Explain X fully. Discuss Y.", [8, 12]),
    ("(a) Explain X. (8 marks) (b) Discuss Y. [12 Marks]", "(a) Explain X.\n(b) Discuss Y.", [8, 12]),
    ("Explain X (8 pts.). Discuss  Y. (12 marks.)", "Explain X. Discuss Y.", [8, 12]),
    ("Read this.\n\n(a) Explain X.\n For Y, Z is W.", "Read this.\n(a) Explain X.\nFor Y, Z is W.", []),
    ("Explain X. (20 marks).", "Explain X.", [20]),
    ("Explain X.\n  (2.5 pts)", "Explain X.", [2.5]),
    ("Explain X. 20 marks", "Explain X.", []),
    ("Explain X. (Total: 20 marks)", "Explain X.", [20]),
    ("Explain X. [Total for question 1: 20 marks]", "Explain X.", [20]),
    ("Explain X. Total: 20 marks", "Explain X.", []),
    # A token where the full stop would be ends the sentence.
    ("Explain X (8 marks)\nDiscuss Y (12 marks)", "Explain X.\nDiscuss Y", [8, 12]),
    ("Explain X (8 marks) and discuss Y (12 marks)", "Explain X\nand discuss Y", [8, 12]),
    ("(a) [8 marks] Explain X", "(a)\nExplain X", [8]),
    ("(a) [8 marks] Explain X (b) [12 marks] Discuss Y", "(a)\nExplain X\n(b)\nDiscuss Y", [8, 12]),
    ("Explain your answer to (a) (8 marks)\n(b) Discuss Y", "Explain your answer to (a)\n(b) Discuss Y", [8]),
    ("Lists are used. Explain X (8 marks)\nDiscuss Y", "Lists are used. Explain X.\nDiscuss Y", [8]),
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


def test_the_papers_own_total_is_never_a_parts_marks():
    # 40 entered for a paper that says 20: all of its numbers add up to 40, but one of them is the total
    assert _marks("Explain a stack. (10 marks) Discuss a queue. (10 marks) (20 marks)", 40) == [20, 20]


@pytest.mark.parametrize("heading", ["Question 1: Data structures (20 marks)\n", "Answer both parts (20 marks): ",
                                     "(20 marks) ", "Question 1 (20 marks) "])
def test_a_total_in_the_heading_is_not_the_first_parts_marks(heading):
    assert _marks(heading + "(a) Explain stacks. (8 marks) (b) Discuss queues. (12 marks)", 20) == [8, 12]


@pytest.mark.parametrize("question", [
    "(a) Explain what a stack is, and describe the push operation. (8 marks) (b) Discuss queues. (12 marks)",
    "(a) What is a stack? Explain its main use. (8 marks) (b) Discuss queues. (12 marks)",
])
def test_marks_after_two_instructions_cover_both(question):
    assert _marks(question, 20) == [4, 4, 12]


def test_marks_that_leave_out_a_part_are_not_guessed():
    # 12 + 4 is not 20: nothing says what the first part is worth
    assert _marks("(a) Explain stacks. (b) Discuss queues (12 marks). (c) Assess heaps (4 marks).", 20) is None


@pytest.mark.parametrize("total", ["", " [20 marks]"])
def test_marks_written_before_the_parts(total):
    question = "(a) [5 marks] Explain stacks. (b) [5 marks] Discuss queues. (c) [10 marks] Define heaps." + total
    assert _marks(question, 20) == [5, 5, 10]


def test_a_subtotal_is_not_a_parts_marks():
    question = "(a) Explain stacks. (4 marks) (b) Discuss queues. (4 marks) [8 marks] (c) Define heaps. (12 marks)"
    assert _marks(question, 20) == [4, 4, 12]


@pytest.mark.parametrize("question", [
    "Explain stacks (5 marks). Discuss queues.",
    "Explain stacks. Discuss queues. (20 marks)",
    "Explain stacks. (20 marks)",
    "Explain stacks (0 marks). Discuss queues (20 marks).",
    "Explain stacks. Discuss queues.",
])
def test_no_part_marks_unless_every_part_states_its_own(question):
    assert _marks(question, 20) is None


SIX = " ".join(f"({c}) Explain {t}. (5 marks)" for c, t in
               zip("abcdef", ("arrays", "linked lists", "stacks", "queues", "binary trees", "graphs")))


@pytest.mark.parametrize("question", [SIX, SIX + " (30 marks)"])
def test_merged_parts_add_their_marks(question):
    assert sorted(_marks(question, 30)) == [5, 5, 5, 5, 10]
    assert sorted(_marks(question, 60)) == [10, 10, 10, 10, 20]


def test_one_word_parts_keep_their_marks():
    question = ("Define the following terms. (a) Stack. (2 marks) (b) Queue. (2 marks) (c) Heap. (2 marks) "
                "(d) Stack frame. (2 marks) (e) Queue head. (2 marks) (f) Heap sort. (10 marks)")
    assert _marks(question, 20) == [2, 4, 2, 2, 10]
    assert _read(question, 20)[0].parts[1] == "Queue. Heap."


def test_parts_that_are_not_in_the_question_have_no_marks():
    text, tokens = read_marks("Explain stacks (5 marks). Discuss queues (15 marks).")
    for pieces in (["Explain heaps", "Discuss queues"], ["Discuss queues", "Explain stacks"]):
        assert part_marks(text, tokens, QuestionParts(parts=pieces, pieces=[[p] for p in pieces]), 20)[1] is None


def test_parts_with_the_same_opening_are_told_apart():
    question = "(a) Explain sorting. (5 marks) (b) Explain sorting. (15 marks)"
    assert _marks(question, 20) == [5.0, 15.0]


@pytest.mark.parametrize("max_marks, marks", [(20, [4, 8, 8]), (8, [2, 3, 3])])
def test_opening_instruction_with_marks_of_its_own_is_a_part(max_marks, marks):
    # The marks box is filled in with 8, the last number, when the paper gives no total.
    question = "Define a stack. (4 marks) Explain queues. (8 marks) Discuss heaps. (8 marks)"
    assert _read(question, max_marks)[0].parts == ["Define a stack.", "Explain queues.", "Discuss heaps."]
    assert _marks(question, max_marks) == marks


@pytest.mark.parametrize("question, max_marks", [
    ("Read the notes. (a) [8 marks] Explain stacks. (b) [12 marks] Discuss queues.", 20),
    ("Define the terms. (a) [8 marks] Explain stacks. (b) [12 marks] Discuss queues.", 20),
    ("Examine data structures. (20 marks) (a) Explain stacks. (8 marks) (b) Discuss queues. (12 marks)", 20),
    ("Examine data structures. (20 marks) (a) Explain stacks. (8 marks) (b) Discuss queues. (12 marks)", 12),
    ("Severe means 3 to 8 (8 points). Explain stacks. (8 marks) Discuss queues. (12 marks)", 20),
])
def test_an_introduction_stays_one(question, max_marks):
    assert _read(question, max_marks)[0].parts == ["Explain stacks.", "Discuss queues."]
    assert sum(_marks(question, max_marks)) == max_marks


@pytest.mark.parametrize("question", [
    "Answer all parts. (20 marks) (a) Explain stacks. (b) Discuss queues.",
    "Examine data structures. (20 marks) (a) Explain stacks. (b) Discuss queues.",
])
def test_a_total_on_the_introduction_says_nothing_about_the_parts(question):
    assert _marks(question, 25) is None


def test_too_few_marks_for_the_parts_are_left_to_the_caller():
    assert _marks("Explain stacks (8 marks). Discuss queues (12 marks).", 0.5) is None
    assert _marks("(a) What is a stack? Explain its use. (0.5 marks) (b) Discuss queues. (12 marks)", 12.5) is None


@pytest.mark.parametrize("question, parts, marks", [
    # A sentence with marks but no known verb belongs to the part it follows.
    ("(a) Explain stacks. (2 marks) Give an example. (8 marks) (b) Discuss heaps. (10 marks)", 2, [10, 10]),
    ("(a) [2 marks] Explain stacks. [8 marks] Give an example. (b) [10 marks] Discuss heaps.", 2, [10, 10]),
    ("(a) Explain stacks (5 marks) (b) Discuss queues (5 marks) (c) Calculate the load (10 marks)", 3, [5, 5, 10]),
    ("(a) Give two uses of a stack (4 marks)\n(b) Name one queue (16 marks)", 2, [4, 16]),
    ("Explain the following:\n(a) Stacks (8 marks)\n(b) Queues (12 marks)", 2, [8, 12]),
    ("a) Explain stacks. (8 marks)\nb) Discuss queues. (12 marks)", 2, [8, 12]),
    ("Explain stacks (8 marks)\nDiscuss queues (12 marks)", 2, [8, 12]),
    ("(i) [8 marks] Explain stacks (ii) [12 marks] Discuss queues (20 marks)", 2, [8, 12]),
    ("Question 1: Data Structures (20 marks)\nExplain stacks. (8 marks)\nDiscuss queues. (12 marks)", 2, [8, 12]),
    ("Data Structures [20 marks]\nWhat is a stack? (8 marks)\nDiscuss queues. (12 marks)", 2, [8, 12]),
    ("(a) Explain stacks. (8 marks) (b) Discuss queues. (12 marks) Total for this question: [20 marks]", 2, [8, 12]),
    ("(a) Consider a stack. (i) Explain push. (4 marks) (ii) Explain pop. (4 marks) (b) Discuss heaps. (12 marks)",
     3, [4, 4, 12]),
    ("(a) Stacks (8 marks) (i) Explain push. (4 marks) (ii) Explain pop. (4 marks) (b) Discuss heaps. (12 marks)",
     3, [4, 4, 12]),
])
def test_marks_in_the_ways_papers_write_them(question, parts, marks):
    qp, got = _read(question, 20)
    assert (len(qp.parts), got) == (parts, marks)


@pytest.mark.parametrize("max_marks, marks", [(20, [4, 16]), (16, [3.5, 12.5])])
def test_opening_sentence_with_marks_is_a_part_whatever_its_verb(max_marks, marks):
    qp, got = _read("Give two uses of a stack. (4 marks) Discuss queues. (16 marks)", max_marks)
    assert (qp.context, qp.parts) == ("", ["Give two uses of a stack.", "Discuss queues."])
    assert got == marks


def test_opening_sentences_without_full_stops_or_known_verbs_are_parts():
    question = "Give two uses of a stack (4 marks)\nDefine a heap (4 marks)\nExplain queues (4 marks)\nDiscuss trees (8 marks)"
    qp, marks = _read(question, 20)
    assert (len(qp.parts), qp.context, marks) == (4, "", [4, 4, 4, 8])


def test_a_title_with_the_total_leaves_the_introduction_one():
    qp, marks = _read("Question 1 (20 marks) Examine data structures. Explain stacks. (8 marks) Discuss queues. (12 marks)", 20)
    assert (qp.context, marks) == ("Question 1 Examine data structures.", [8, 12])


@pytest.mark.parametrize("question", [
    "Question 1 (20 marks) Explain stacks. (20 marks)",
    "Read the notes. (20 marks) Explain stacks. (20 marks)",
    "Read the notes. (20 marks) Explain stacks. Discuss queues. (20 marks)",
])
def test_the_total_stated_twice_does_not_make_the_opening_a_part(question):
    qp, marks = _read(question, 20)
    assert marks is None
    assert qp.context and qp.parts[0] == "Explain stacks."


@pytest.mark.parametrize("question, marks", [
    ("(a) What is a stack? Explain its main use. (10 marks) (b) Discuss queues. (10 marks)", [2.5, 2.5, 5]),
    ("Define a stack. (4 marks) Explain a queue, and compare the heap. (8 marks)", [3.5, 3.5, 3]),
])
def test_marks_for_two_instructions_of_one_part_are_weights_too(question, marks):
    # 10 is what the marks box is filled in with, or what the teacher entered instead of the paper's total.
    assert _marks(question, 10) == marks
