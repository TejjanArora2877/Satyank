"""The table inside a question: which part it belongs to, and whether the textbook backs its rows.
Uses the real cross-encoder and NLI models."""
import pytest

from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation import passages, tables, windows
from backend.app.services.rubric_generation.passages import Passage
from backend.app.services.rubric_generation.tables import (
    QuestionTable, backed_rows, is_backed, is_marked, read_table, row_name,
)

NOMINAL = "For Scale Nominal, Meaningful comparison is equality only, and Common measure is accuracy."
ORDINAL = "For Scale Ordinal, Meaningful comparison is relative order, and Common measure is rank correlation."
RATIO = "For Scale Ratio, Meaningful comparison is products and ratios, and Common measure is perplexity."
BOOK = ("Values on a nominal scale can only be compared for equality. The common measure for a nominal scale is accuracy. "
        "Values on an ordinal scale can be compared by their relative order. "
        "The common measure for an ordinal scale is rank correlation.")


def _passage(text, page=1):
    return Passage("d", "Book", page, text, 3.0)


@pytest.fixture
def searched(monkeypatch):
    calls = []

    def fake(query, doc_ids, top_k=5):
        calls.append(query)
        return [_passage(BOOK, len(calls))]

    monkeypatch.setattr(passages, "passages_for", fake)
    return calls


def test_row_name():
    assert row_name(NOMINAL) == "Scale Nominal"
    assert row_name("For Formalism or Fragment Cop+Rel, Complexity is NEXPTIME.") == "Formalism or Fragment Cop+Rel"


def test_no_rows_is_no_table(searched):
    assert read_table(["Explain X."], [], ["d"]) is None
    assert searched == []


def test_owner_is_the_closest_part_whatever_its_words(searched):
    parts = ["Compare supervised and unsupervised learning.", "Set out what each measurement scale allows.",
             "Compare the table of contents with the index."]
    table = read_table(parts, [NOMINAL, ORDINAL], ["d"])
    assert (table.owner, table.is_table) == (1, True)
    assert searched == [NOMINAL, ORDINAL]
    assert [ps[0].page_number for ps in table.passages] == [1, 2]


def test_one_sentence_in_row_form_is_not_a_table(searched):
    sentence = "For regular languages, membership is decidable."
    table = read_table(["Explain closure of regular languages.", "Discuss parsing."], [sentence], ["d"])
    assert (table.is_table, table.owner) == (False, 0)
    assert table.passages == [] and searched == []


def test_rows_without_a_shared_header_are_not_a_table(searched):
    rows = ["For regular languages, membership is decidable.", "For a sorted array, the best search is binary search."]
    assert read_table(["Explain X."], rows, ["d"]).is_table is False


def test_rows_with_a_missing_cell_are_still_a_table(searched):
    rows = [NOMINAL, "For Scale Ordinal, Meaningful comparison is relative order."]
    assert read_table(["Explain X."], rows, ["d"]).is_table is True


def test_row_backed_cell_by_cell():
    assert is_backed(NOMINAL, [_passage(BOOK)]) is True
    assert is_backed(ORDINAL, [_passage(BOOK)]) is True


def test_row_with_wrong_values_is_not_backed():
    wrong = "For Scale Nominal, Meaningful comparison is products and ratios, and Common measure is perplexity."
    assert is_backed(wrong, [_passage(BOOK)]) is False
    assert is_backed(NOMINAL, []) is False


def test_half_the_cells_are_not_enough():
    half = "For Scale Nominal, Meaningful comparison is equality only, and Common measure is perplexity."
    assert is_backed(half, [_passage(BOOK)]) is False


def test_value_with_commas_is_one_cell():
    row = ("For Parsing Algorithm Earley, Grammar is Arbitrary Context-Free Grammar, Time Complexity is O(n), "
           "Space Complexity is O(n), and Extraction is Dotted rules with Initializer, Predictor, Scanner, Completer.")
    assert tables._cells(row) == [
        "Grammar is Arbitrary Context-Free Grammar", "Time Complexity is O(n)", "Space Complexity is O(n)",
        "Extraction is Dotted rules with Initializer, Predictor, Scanner, Completer"]


def test_longer_windows_are_tried_only_when_the_short_ones_fail(monkeypatch):
    asked = []

    def fake(cls, pairs, **kwargs):
        asked.append(sorted({p for p, _ in pairs}))
        return [{"entailment": 0.9 if len(p.split(". ")) > 2 else 0.1, "neutral": 0, "contradiction": 0} for p, _ in pairs]

    monkeypatch.setattr(ModelsLoader, "predict_nli_batch", classmethod(fake))
    assert is_backed(NOMINAL, [_passage(BOOK)]) is True
    assert asked == [sorted(windows.premise_units([BOOK])), sorted(windows.long_windows([BOOK]))]


def test_checking_stops_when_the_count_is_decided(monkeypatch):
    asked = []

    def fake(cls, pairs, **kwargs):
        asked.append(pairs[0][1])
        return [{"entailment": 0.0, "neutral": 0, "contradiction": 0} for _ in pairs]

    monkeypatch.setattr(ModelsLoader, "predict_nli_batch", classmethod(fake))
    row = "For Scale Nominal, A is x, B is y, C is z, and D is w."
    assert is_backed(row, [_passage("One sentence.")]) is False
    # the row, then two of four cells: more than half can no longer be reached
    assert asked == [row, "For Scale Nominal, A is x.", "For Scale Nominal, B is y."]


def test_marked_only_when_more_than_half_is_backed():
    assert is_marked([True, False]) is False
    assert is_marked([True, True, False]) is True
    assert is_marked([False]) is False
    assert is_marked([]) is False


def test_backed_rows_checks_each_row_against_its_own_passages():
    table = QuestionTable([NOMINAL, ORDINAL, RATIO], 0, True, [[_passage(BOOK)], [], [_passage(BOOK)]])
    assert backed_rows(table) == [True, False, False]
