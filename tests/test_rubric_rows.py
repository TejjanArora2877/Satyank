"""The sentence form of a table's rows (see TableLinearizer.linearize_table)."""
from backend.app.services.rubric_generation.rows import read_row, shared_headers, table_rows
from backend.app.services.table_linearizer import TableLinearizer


def _rows(headers, cells):
    return TableLinearizer.linearize_table(headers, cells, key_value=False).split("\n")


def test_cells_are_found_by_the_headers_rows_share_whatever_their_case():
    for headers in (["Scale", "Comparison", "Common measure"], ["scale", "comparison", "1st measure"]):
        rows = _rows(headers, [["Nominal", "equality only", "accuracy"], ["Ordinal", "relative order", "rank"]])
        assert read_row(rows[0], shared_headers(rows)) == (
            f"{headers[0]} Nominal", [f"{headers[1]} is equality only", f"{headers[2]} is accuracy"])


def test_values_keep_their_commas():
    rows = _rows(["Algorithm", "Time", "Parts"], [["Earley", "O(n), usually", "Predictor, Scanner, and Completer, which is last"],
                                                  ["CKY, binary", "O(n)", "Chart"]])
    headers = shared_headers(rows)
    assert headers == {"Time", "Parts"}
    assert read_row(rows[0], headers) == (
        "Algorithm Earley", ["Time is O(n), usually", "Parts is Predictor, Scanner, and Completer, which is last"])
    assert read_row(rows[1], headers) == ("Algorithm CKY, binary", ["Time is O(n)", "Parts is Chart"])


def test_name_ends_at_the_first_cell_even_if_only_this_row_has_it():
    rows = _rows(["Protocol", "Connection", "Delivery"], [["TCP", "required", "guaranteed"], ["UDP", "", "none"]])
    headers = shared_headers(rows)
    assert read_row(rows[0], headers) == ("Protocol TCP", ["Connection is required", "Delivery is guaranteed"])
    assert read_row(rows[1], headers) == ("Protocol UDP", ["Delivery is none"])


def test_table_rows_share_a_header_with_another_row():
    rows = _rows(["M", "Speed", "Cost"], [["A", "1", ""], ["B", "3", "2"], ["C", "", "4"]])
    other = "For regular languages, membership is decidable."
    assert table_rows([rows[0], other, *rows[1:], "Explain X."]) == rows
    assert table_rows([other]) == table_rows([rows[0]]) == table_rows([]) == []


def test_a_line_holding_two_rows_is_not_one_row():
    rows = _rows(["M", "Speed"], [["A", "1"], ["B", "2"], ["C", "3"]])
    assert table_rows([f"{rows[0]} {rows[1]}", rows[2]]) == []
