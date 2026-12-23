"""Which of the facts llama lists for an answer are marked. Real NLI, embedding and grading code; only
the LLM's list is patched."""
import pytest

from backend.app.services.rubric_generation import facts, llm
from backend.app.services.rubric_generation.facts import choose_facts
from backend.app.services.rubric_generation.passages import Passage

PART = "What is a hash table?"
ARRAY = "A hash table stores keys in an array of buckets"
MAPS = "A hash function maps each key to a bucket index"
COLLIDE = "Two keys that map to the same bucket cause a collision"
SAME_AS_ARRAY = "A hash table keeps its keys in an array of buckets"
IBM = "Hash tables were invented by IBM engineers in 1953"
SORTED = "Hash tables keep their keys sorted in alphabetical order"
LISTY = "A hash table stores keys such as names, numbers and dates"
BOOK = f"{ARRAY}. {MAPS}. {COLLIDE}. {LISTY}."


def _choose(monkeypatch, listed, **kw):
    chosen = _chosen(monkeypatch, listed, **kw)
    return chosen.kept, chosen.backed


def _chosen(monkeypatch, listed, paragraph=None, book=BOOK, part=PART, context=""):
    monkeypatch.setattr(llm, "list_facts", lambda p, answer: list(listed))
    passages = [Passage("d", "Book", 1, book, 3.0)] if book else []
    return choose_facts(part, context, f"{context} {part}".strip(), paragraph or ". ".join(listed) + ".", passages)


def test_new_backed_facts_are_kept_in_order(monkeypatch):
    assert _choose(monkeypatch, [MAPS, ARRAY, COLLIDE]) == ([MAPS, ARRAY, COLLIDE], True)


def test_the_answers_own_part_and_text_are_listed(monkeypatch):
    seen = []
    monkeypatch.setattr(llm, "list_facts", lambda p, answer: seen.append((p, answer)) or [])
    assert choose_facts(PART, "", PART, "The answer.", []).kept == []
    assert seen == [(PART, "The answer.")]


def test_fact_the_answer_does_not_state_is_dropped(monkeypatch):
    assert _choose(monkeypatch, [ARRAY, COLLIDE], paragraph=f"{ARRAY}.") == ([ARRAY], True)


def test_fact_the_textbook_does_not_state_is_dropped(monkeypatch):
    assert _choose(monkeypatch, [ARRAY, IBM]) == ([ARRAY], True)


def test_fact_marked_by_counting_items_is_dropped(monkeypatch):
    assert _choose(monkeypatch, [LISTY, MAPS]) == ([MAPS], True)


def test_fact_the_question_already_says_is_dropped(monkeypatch):
    context = "A hash table stores its keys in an array of buckets."
    assert _choose(monkeypatch, [ARRAY, MAPS], context=context) == ([MAPS], True)


def test_fact_the_questions_wording_would_earn_is_dropped(monkeypatch):
    # The question does not state it, but the grader gives a restated question full marks for it.
    lifo, pushed = "A stack is a last in first out data structure", "Items are pushed onto the top of a stack"
    part = "Explain what a stack is."
    chosen = _chosen(monkeypatch, [lifo, pushed], book=f"{lifo}. {pushed}.", part=part)
    assert (chosen.kept, chosen.earned) == ([pushed], [lifo])  # and the teacher is told which one


def test_only_facts_the_textbook_states_are_reported_as_left_out(monkeypatch):
    lifo = "A stack is a last in first out data structure"
    part = "Explain what a stack is."
    chosen = _chosen(monkeypatch, [lifo], book="Trees have roots.", part=part)
    assert (chosen.kept, chosen.earned) == ([], [])
    chosen = _chosen(monkeypatch, [lifo, IBM], book=f"{lifo}.", part=part)
    assert (chosen.kept, chosen.backed, chosen.earned) == ([IBM], False, [lifo])


def test_fact_that_repeats_an_earlier_one_is_dropped(monkeypatch):
    assert _choose(monkeypatch, [ARRAY, SAME_AS_ARRAY, MAPS]) == ([ARRAY, MAPS], True)


def test_more_specific_fact_after_a_general_one_is_kept(monkeypatch):
    general, specific = "Two keys can map to the same bucket", COLLIDE + ", which chaining resolves with a list per bucket"
    assert _choose(monkeypatch, [general, specific], book=f"{general}. {specific}.") == ([general, specific], True)


def test_a_fact_only_the_second_passage_states_is_backed(monkeypatch):
    monkeypatch.setattr(llm, "list_facts", lambda p, answer: [ARRAY])
    passages = [Passage("d", "Book", n, text, 3.0) for n, text in ((1, "Trees have roots."), (2, f"{ARRAY}."))]
    assert choose_facts(PART, "", PART, f"{ARRAY}.", passages).backed is True


def test_unbacked_facts_are_used_only_when_nothing_is_backed(monkeypatch):
    assert _choose(monkeypatch, [IBM, SORTED]) == ([IBM, SORTED], False)
    assert _choose(monkeypatch, [IBM, SORTED], book="") == ([IBM, SORTED], False)


def test_fallback_still_drops_what_the_question_says(monkeypatch):
    context = "Hash tables were invented by IBM engineers in 1953."
    assert _choose(monkeypatch, [IBM, SORTED], context=context, book="Trees have roots.") == ([SORTED], False)


@pytest.mark.parametrize("listed", [[], [LISTY]])
def test_nothing_usable_gives_no_facts(monkeypatch, listed):
    assert _choose(monkeypatch, listed) == ([], False)


def test_unbacked_facts_cost_nothing_when_they_are_not_needed(monkeypatch):
    asked = []
    monkeypatch.setattr(facts.checks, "earned_by", lambda answer, fact, **kw: asked.append(fact) or False)
    _choose(monkeypatch, [ARRAY, IBM])
    assert asked == [ARRAY]
