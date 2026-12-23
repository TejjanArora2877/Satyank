"""The table inside a question: which part it belongs to, and whether the textbook backs its rows.
Uses the real cross-encoder and NLI models."""
import pytest

from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation import passages, tables, windows
from backend.app.services.rubric_generation.checks import earned_by
from backend.app.services.rubric_generation.passages import Passage
from backend.app.services.rubric_generation.rows import shared_headers
from backend.app.services.rubric_generation.tables import QuestionTable, backed_rows, is_backed, read_table, row_descriptions
from backend.app.services.table_linearizer import TableLinearizer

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


def _backed(row, passages, others=(NOMINAL, ORDINAL)):
    return is_backed(row, shared_headers([row, *others]), passages)


def test_no_rows_is_no_table(searched):
    assert read_table(["Explain X."], [], ["d"]) is None
    assert searched == []


def test_owner_is_the_closest_part_whatever_its_words(searched):
    parts = ["Compare supervised and unsupervised learning.", "Set out what each measurement scale allows.",
             "Compare the table of contents with the index."]
    table = read_table(parts, [NOMINAL, ORDINAL], ["d"])
    assert table.owner == 1
    assert searched == [NOMINAL, ORDINAL]
    assert [ps[0].page_number for ps in table.passages] == [1, 2]


def test_row_backed_cell_by_cell():
    assert _backed(NOMINAL, [_passage(BOOK)]) is True
    assert _backed(ORDINAL, [_passage(BOOK)]) is True


def test_row_with_wrong_values_is_not_backed():
    wrong = "For Scale Nominal, Meaningful comparison is products and ratios, and Common measure is perplexity."
    assert _backed(wrong, [_passage(BOOK)]) is False
    assert _backed(NOMINAL, []) is False


def test_half_the_cells_are_not_enough():
    half = "For Scale Nominal, Meaningful comparison is equality only, and Common measure is perplexity."
    assert _backed(half, [_passage(BOOK)]) is False


def test_a_fact_only_the_second_passage_states_counts():
    assert _backed(NOMINAL, [_passage("Trees have roots and leaves."), _passage(BOOK)]) is True


def test_longer_windows_are_tried_only_when_the_short_ones_fail(monkeypatch):
    asked = []

    def fake(cls, pairs, **kwargs):
        asked.append(sorted({p for p, _ in pairs}))
        return [{"entailment": 0.9 if len(p.split(". ")) > 2 else 0.1, "neutral": 0, "contradiction": 0} for p, _ in pairs]

    monkeypatch.setattr(ModelsLoader, "predict_nli_batch", classmethod(fake))
    assert _backed(NOMINAL, [_passage(BOOK)]) is True
    assert asked == [sorted(windows.premise_units([BOOK])), sorted(windows.long_windows([BOOK]))]


def test_checking_stops_when_the_count_is_decided(monkeypatch):
    asked = []

    def fake(cls, pairs, **kwargs):
        asked.append(pairs[0][1])
        return [{"entailment": 0.0, "neutral": 0, "contradiction": 0} for _ in pairs]

    monkeypatch.setattr(ModelsLoader, "predict_nli_batch", classmethod(fake))
    row = "For Scale Nominal, A is x, B is y, C is z, and D is w."
    assert is_backed(row, {"A", "B", "C", "D"}, [_passage("One sentence.")]) is False
    # the row, then two of four cells: more than half can no longer be reached
    assert asked == [row, "For Scale Nominal, A is x.", "For Scale Nominal, B is y."]


@pytest.mark.parametrize("stated, backed", [
    ([True, False], None), ([True, True, False], [True, True, False]), ([False], None), ([True], [True]),
])
def test_marked_only_when_more_than_half_of_the_rows_are_backed(monkeypatch, stated, backed):
    monkeypatch.setattr(tables, "is_backed", lambda row, headers, found: found)
    assert backed_rows(QuestionTable([f"row {i}" for i in range(len(stated))], 0, stated)) == backed


def test_rows_are_not_checked_once_the_table_cannot_be_marked(monkeypatch):
    checked = []
    monkeypatch.setattr(tables, "is_backed", lambda row, headers, found: bool(checked.append(row)))
    assert backed_rows(QuestionTable([f"row {i}" for i in range(15)], 0, [[]] * 15)) is None
    assert len(checked) == 8


def test_backed_rows_checks_each_row_against_its_own_passages():
    table = QuestionTable([NOMINAL, ORDINAL, RATIO], 0, [[_passage(BOOK)], [_passage(BOOK)], []])
    assert backed_rows(table) == [True, True, False]


def _earned_by_copying(headers, cells):
    rows = TableLinearizer.linearize_table(headers, cells, key_value=False).split("\n")
    descriptions = row_descriptions(rows)
    copied = "\n".join(rows)
    return descriptions, sum(earned_by(copied, d, "Compare them.", " ".join(descriptions)) for d in descriptions)


@pytest.mark.parametrize("headers, cells, names", [
    (["", "Best case", "Worst case"],
     [["Merge sort", "O(n log n)", "O(n log n)"], ["Quick sort", "O(n log n)", "O(n^2)"], ["Insertion sort", "O(n)", "O(n^2)"]],
     ["For Item Merge sort", "For Item Quick sort", "For Item Insertion sort"]),
    (["", "Number of firms", "Entry"],
     [["Perfect competition", "very many", "free"], ["Monopolistic competition", "many", "easy"], ["Monopoly", "one", "blocked"]],
     ["For Item Perfect competition", "For Item Monopolistic competition", "For Item Monopoly"]),
    (["Enzyme", "Substrate", "Product"],
     [["Amylase", "starch", "maltose"], ["Amylase", "glycogen", "glucose"], ["Lipase", "fat", "fatty acids"]],
     ["Enzyme Amylase", "Enzyme Amylase", "For Enzyme Lipase"]),
])
def test_rows_the_grader_would_mix_up_are_worded_apart(headers, cells, names):
    # It takes "For Merge sort, ..." and "For Quick sort, ..." for the same "sort", so one contradicts the other.
    descriptions, earned = _earned_by_copying(headers, cells)
    assert earned == 3
    assert [d.split(",")[0] for d in descriptions] == names


def test_rows_the_grader_tells_apart_keep_their_wording():
    rows = [NOMINAL, ORDINAL.replace("order", "order; no distances"), RATIO]
    assert row_descriptions(rows) == [NOMINAL, ORDINAL.replace("order", "order, no distances"), RATIO]
