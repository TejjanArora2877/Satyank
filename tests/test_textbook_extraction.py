"""
Reference-document text extraction: text printed above or below the page is not read, pages
whose words run together are re-read with a tighter word gap, (cid:N) font codes are dropped,
and PDFs without these problems are read exactly as before.
"""
import io

import fitz
import pdfplumber
import pytest

from backend.app.services.assessment_parser import AssessmentDocumentParser
from backend.app.services.table_linearizer import TableLinearizer


def _normal_pdf() -> bytes:
    """Two pages of normally spaced prose, one ruled table on page 2."""
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((50, 60), "Question 1. Explain hashing and collisions.", fontsize=11)
    p1.insert_text((50, 80), "Hashing maps data to fixed-size values.", fontsize=11)
    p1.insert_text((50, 100), "Collisions occur when two inputs share a digest.", fontsize=11)
    p2 = doc.new_page()
    p2.insert_text((50, 60), "The table compares two algorithms.", fontsize=11)
    x0, y0, cw, rh = 50, 120, 150, 24
    cells = [["Algorithm", "Digest", "Secure"], ["MD5", "128", "No"], ["SHA-256", "256", "Yes"]]
    for r in range(4):
        p2.draw_line((x0, y0 + r * rh), (x0 + 3 * cw, y0 + r * rh))
    for c in range(4):
        p2.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + 3 * rh))
    for r, row in enumerate(cells):
        for c, text in enumerate(row):
            p2.insert_text((x0 + c * cw + 6, y0 + r * rh + 16), text, fontsize=10)
    p2.insert_text((50, 230), "Both are widely used in practice.", fontsize=11)
    return doc.tobytes()


def _pdf_with_text_above_page() -> bytes:
    """A printer's slug drawn above the MediaBox, as in the NLP textbook."""
    doc = fitz.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((50, 30), "PRINTERSLUG 9781405155816 page 31", fontsize=9)
    p.insert_text((50, 120), "Hashing maps data to fixed-size values.", fontsize=11)
    p.set_mediabox(fitz.Rect(0, 0, 595, 780))
    return doc.tobytes()


TIGHT_LINES = [
    "the quick brown fox jumps over the lazy",
    "dog while seven wizards quietly judge every",
    "boxing match that happens near their castle",
]


def _tightly_spaced_pdf() -> bytes:
    """Words 2 pt apart: merged at pdfplumber's default x_tolerance (3), split at 1.5."""
    doc = fitz.open()
    p = doc.new_page()
    for li, line in enumerate(TIGHT_LINES):
        x = 50
        for w in line.split():
            p.insert_text((x, 100 + 16 * li), w, fontsize=10)
            x += fitz.get_text_length(w, fontsize=10) + 2.0
    return doc.tobytes()


def _strip_page_lines(blocks):
    return [{k: v for k, v in b.items() if k not in ("head_line", "foot_line")} for b in blocks]


# Recorded from upstream main 52c0f97 (before this change)
EXPECTED_NORMAL_BLOCKS = [
    {"type": "text",
     "text": "Question 1. Explain hashing and collisions.\n"
             "Hashing maps data to fixed-size values. Collisions occur when two inputs share a digest.",
     "page": 1},
    {"type": "text", "text": "The table compares two algorithms.", "page": 2},
    {"type": "table",
     "headers": ["Algorithm", "Digest", "Secure"],
     "rows": [["MD5", "128", "No"], ["SHA-256", "256", "Yes"]],
     "page": 2},
    {"type": "text", "text": "Both are widely used in practice.", "page": 2},
]


def test_text_outside_visible_page_is_dropped():
    text = TableLinearizer.extract_from_file(_pdf_with_text_above_page(), filename="book.pdf")["full_text"]
    assert "Hashing maps data" in text
    assert "PRINTERSLUG" not in text


def test_tightly_spaced_page_is_re_extracted_with_spaces():
    text = TableLinearizer.extract_from_file(_tightly_spaced_pdf(), filename="book.pdf")["full_text"]
    assert "the quick brown fox jumps over the lazy" in text
    assert TableLinearizer._count_run_together(text) == 0


def test_normally_spaced_pdf_extracts_exactly_as_before():
    blocks = TableLinearizer.extract_document_blocks("notes.pdf", _normal_pdf())
    assert _strip_page_lines(blocks) == EXPECTED_NORMAL_BLOCKS


def test_cid_codes_are_removed():
    assert TableLinearizer.normalize_pdf_text("Let G = (cid:2)V,Σ(cid:3) be") == "Let G = V,Σ be"
    assert TableLinearizer.clean_cell_text("(cid:12)x") == "x"


def test_words_around_a_cid_code_stay_apart():
    """In many fonts without a mapping for the space, (cid:3) is the space."""
    assert TableLinearizer.normalize_pdf_text("two(cid:3)different(cid:3)keys") == "two different keys"
    assert TableLinearizer.clean_cell_text("two(cid:3)different\nkeys") == "two different keys"
    # a line holding only codes is not a paragraph break
    assert TableLinearizer.normalize_pdf_text("a wrapped\n(cid:3)\nline") == "a wrapped line"


def _pdf(draw, width=595, height=842) -> bytes:
    """One page; `draw(page, write)` fills it, `write(x, y, text)` uses a font embedded with a Unicode map."""
    doc = fitz.open()
    page = doc.new_page(width=width, height=height)
    writer, font = fitz.TextWriter(page.rect), fitz.Font("helv")
    draw(page, lambda x, y, text, size=11: writer.append((x, y), text, font=font, fontsize=size))
    writer.write_text(page)
    return doc.tobytes()


def _without_unicode_for(data: bytes, unmapped: str) -> bytes:
    """The same PDF, its font's Unicode map lacking some characters: pdfplumber reads them as (cid:N)."""
    font = fitz.Font("helv")
    mapped = [c for c in map(chr, range(32, 127)) if c not in unmapped]
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def /CMapType 2 def\n"
            "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
            + "".join(f"1 beginbfchar <{font.has_glyph(ord(c)):04X}> <{ord(c):04X}> endbfchar\n" for c in mapped)
            + "endcmap end end")
    doc = fitz.open(stream=data, filetype="pdf")
    for xref in range(1, doc.xref_length()):
        kind, value = doc.xref_get_key(xref, "ToUnicode")
        if kind == "xref":
            doc.update_stream(int(value.split()[0]), cmap.encode())
    return doc.tobytes()


def _grid(page, write, x0, y0, widths, rows, row_height=24):
    """A ruled table, its text written with `write`."""
    xs = [x0 + sum(widths[:c]) for c in range(len(widths) + 1)]
    for r in range(len(rows) + 1):
        page.draw_line((xs[0], y0 + r * row_height), (xs[-1], y0 + r * row_height))
    for x in xs:
        page.draw_line((x, y0), (x, y0 + len(rows) * row_height))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            if text:
                write(xs[c] + 5, y0 + r * row_height + 16, text)


def _text(data: bytes) -> str:
    return TableLinearizer.extract_from_file(data, filename="answer.pdf")["full_text"]


def _chars(data: bytes):
    """The characters that the first page's lines are read from."""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [c for c in TableLinearizer._without_text_beside_page(pdf.pages[0]).chars if c["text"].strip()]


def _marks(data: bytes):
    """(name, marks) of every criterion read from a question paper."""
    parsed = AssessmentDocumentParser.parse_document("paper.pdf", data)
    return [(c["name"], c["max_marks"]) for q in parsed["questions"] for c in q["criteria"]]


RUBRIC = [["Criterion", "What is expected", "Marks"],
          ["Collision", "Defines a collision between two keys", "6"],
          ["Chaining", "Explains separate chaining", "4"]]


def _paper(widths=(120, 220, 80), x0=60) -> bytes:
    def draw(page, write):
        write(60, 80, "Question 1: Explain how a hash table handles collisions.")
        write(60, 98, "Model Answer: A collision occurs when two keys give the same bucket.")
        _grid(page, write, x0, 150, widths, RUBRIC)
        write(60, 300, "Closing sentence below the table.")
    return _pdf(draw)


def test_pdf_whose_space_has_no_unicode_mapping_keeps_its_words():
    data = _without_unicode_for(_paper(), " ")
    assert _text(data) == _text(_paper())
    assert "A collision occurs when two keys give the same bucket." in _text(data)


@pytest.mark.parametrize("box", ["[0 842 595 0]", "[595 0 0 842]", "[595 842 0 0]"])
def test_page_box_corners_may_come_in_any_order(box):
    doc = fitz.open(stream=_paper(), filetype="pdf")
    doc.xref_set_key(doc[0].xref, "MediaBox", box)
    assert _text(doc.tobytes()) == _text(_paper())


@pytest.mark.parametrize("widths, x0", [((120, 320, 108), 72), ((180, 250, 80), -10)])
def test_table_wider_than_the_page_keeps_its_outer_columns(widths, x0):
    """The outer border is off the page, the column's text is on it."""
    data = _paper(widths, x0)
    assert _text(data) == _text(_paper())
    assert _marks(data) == [("Collision", 6.0), ("Chaining", 4.0)]


def test_colour_bar_off_the_page_does_not_hide_the_page_text():
    """A printer's row of boxes below the page looks like a table, but not one of this page."""
    def draw(page, write):
        write(60, 100, "Hashing maps data to fixed-size values.")
        for i in range(8):
            page.draw_rect((60 + 14 * i, 800, 74 + 14 * i, 814))
    doc = fitz.open(stream=_pdf(draw), filetype="pdf")
    doc[0].set_mediabox(fitz.Rect(0, 62, 595, 842))  # PDF coordinates: the page ends above the bar
    assert _text(doc.tobytes()) == "Hashing maps data to fixed-size values."


LONG_LINE = ("A hash collision occurs when two different keys give the same index, and it is resolved by chaining, "
             "where each slot holds a linked list, or by open addressing, where another free slot is probed.")


@pytest.mark.parametrize("x", [50, -40])
def test_line_running_past_the_page_edge_is_read_whole(x):
    text = _text(_pdf(lambda page, write: page.insert_text((x, 100), LONG_LINE, fontsize=11)))
    assert text == LONG_LINE


def test_line_with_a_larger_word_past_the_page_edge_is_read_whole():
    parts = [("It is resolved by chaining, where each slot holds a linked list, or by ", 11), ("PROBING", 17), (" for a free slot.", 11)]

    def draw(page, write):
        x = 250
        for text, size in parts:
            page.insert_text((x, 100), text, fontsize=size)
            x += fitz.get_text_length(text, fontsize=size)
    text = _text(_pdf(draw))
    assert "PROBING" in text and "for a free slot." in text


def test_sideways_line_without_space_characters_past_the_page_edge_is_read_whole():
    def draw(page, write):
        x = 250
        for word in LONG_LINE.split():
            page.insert_text((x, 100), word, fontsize=12)
            x += fitz.get_text_length(word, fontsize=12) + 3.4
    doc = fitz.open(stream=_pdf(draw), filetype="pdf")
    doc[0].set_rotation(90)
    letters = [c["text"] for c in _chars(doc.tobytes())]
    assert "".join(letters) == LONG_LINE.replace(" ", "")


def test_sideways_words_with_positions_far_off_the_page_are_read():
    """macOS stores such positions for many words when it recognises the text of a page scanned sideways."""
    lines = [["A", "collision", "occurs", "when"], ["two", "different", "keys", "give"], ["the", "same", "table", "index"]]

    def draw(page, write):
        for i, words in enumerate(lines):
            for k, word in enumerate(words):
                away = {1: 9_000_000, 2: -9_000_000}.get(k, 0)
                page.insert_text((500 - 20 * i + (300 if k == 3 else 0), 60 + 80 * k + away), word, fontsize=12, rotate=270)
    text = _text(_pdf(draw))
    assert sorted(text.split()) == sorted(w for words in lines for w in words)


def test_text_below_the_page_is_dropped():
    def draw(page, write):
        page.insert_text((150, 200), "Hashing maps data to fixed-size values.", fontsize=11)
        page.insert_text((150, 820), "PRINTERSLUG below", fontsize=9)
    doc = fitz.open(stream=_pdf(draw), filetype="pdf")
    doc[0].set_mediabox(fitz.Rect(100, 62, 595, 842))
    assert _text(doc.tobytes()) == "Hashing maps data to fixed-size values."


@pytest.mark.parametrize("box", [("[0 0 595 842]", 0), ("[595 0 1190 842]", 1)])
def test_page_cut_from_a_two_page_spread_is_read_without_the_other_half(box):
    """Both halves are still drawn on each page; the page box shows one of them."""
    halves = [["A collision occurs when two different keys", "give the same bucket."],
              ["A binary search tree keeps smaller keys", "on the left and larger keys on the right."]]

    def draw(page, write):
        for half, lines in enumerate(halves):
            for i, line in enumerate(lines):
                write(60 + 595 * half, 80 + 17 * i, line)
    doc = fitz.open(stream=_pdf(draw, width=1190), filetype="pdf")
    doc.xref_set_key(doc[0].xref, "MediaBox", box[0])
    page = TableLinearizer.extract_from_file(doc.tobytes(), filename="book.pdf")["pages"][0]
    assert page["text"] == " ".join(halves[box[1]])
    assert (page["head_line"], page["foot_line"]) == tuple(halves[box[1]])


def test_table_column_wholly_off_the_page_is_still_read():
    """The text of a ruled table is read by its cells, on the page or not (as on main)."""
    assert _marks(_paper((180, 360, 80))) == [("Collision", 6.0), ("Chaining", 4.0)]


EXCEPTIONS = ("An ArrayIndexOutOfBoundsException is thrown when a loop reads past the end of an array. "
              "A StringIndexOutOfBoundsException is thrown for a position that is not in the string. "
              "An UnsupportedOperationException is thrown when the list cannot be changed.")


def _spaced(text, letter_gap, before="") -> bytes:
    """A page set with extra space between the letters, as Word's 'Expanded' character spacing gives."""
    font = fitz.Font("helv")

    def draw(page, write):
        if before:
            write(50, 60, before)
        x, y = 50, 100
        for word in text.split():
            width = sum(font.text_length(c, 12) + letter_gap for c in word)
            if x + width > 545:
                x, y = 50, y + 18
            for c in word + " ":
                write(x, y, c, 12)
                x += font.text_length(c, 12) + letter_gap
    return _pdf(draw)


@pytest.mark.parametrize("before", ["", "The program can fail with three unchecked exceptions, all subclasses of one class."])
def test_letter_spaced_page_is_not_split_into_letters(before):
    """Three long names on the page look like words read without spaces; the tighter gap would cut up every word."""
    assert _text(_spaced(EXCEPTIONS, 1.6, before)).split() == (before + " " + EXCEPTIONS).split()


def test_page_with_letter_gaps_close_to_the_tighter_word_gap_is_not_re_read():
    """Some gaps are just over 1.5 pt and some just under, so words would be cut into pieces of several letters."""
    font = fitz.Font("helv")

    def draw(page, write):
        x, y = 50, 100
        for i, c in enumerate(EXCEPTIONS):
            if c == " " and x > 450:
                x, y = 50, y + 18
                continue
            write(x, y, c, 12)
            x += font.text_length(c, 12) + (1.6 if i % 5 < 3 else 1.4)
    assert _text(_pdf(draw)).split() == EXCEPTIONS.split()


def test_run_together_page_with_many_one_letter_words_is_still_fixed():
    lines = ["let x be a node of a tree and let y be a child of x", "then a path from x to y has a length of one step",
             "and a tree with n nodes has a height of at most n"]

    def draw(page, write):
        for i, line in enumerate(lines):
            x = 50
            for word in line.split():
                write(x, 100 + 16 * i, word, 10)
                x += fitz.Font("helv").text_length(word, 10) + 2.0
    assert _text(_pdf(draw)).split() == " ".join(lines).split()


def _write_spaced(write, x, y, text, letter_gap, word_gap, size=10):
    """Writes text without space characters, as LaTeX does."""
    font = fitz.Font("helv")
    for word in text.split():
        for c in word:
            write(x, y, c, size)
            x += font.text_length(c, size) + letter_gap
        x += word_gap - letter_gap


CODE_LINES = ["def selection(items):", "for i in range ( 10 ) :", "result = [] ;", "return items"]


def test_letter_spaced_code_below_run_together_prose_keeps_its_words():
    """LaTeX's listings package sets code letter by letter; the prose around it needs the tighter gap."""
    def draw(page, write):
        for i, line in enumerate(TIGHT_LINES * 3):
            _write_spaced(write, 50, 100 + 16 * i, line, 0, 2.0)
        for i, line in enumerate(CODE_LINES):
            _write_spaced(write, 50, 260 + 16 * i, line, 2.0, 8.0)
    assert _text(_pdf(draw)).split() == " ".join(TIGHT_LINES * 3 + CODE_LINES).split()


@pytest.mark.parametrize("formula", ["L = { a | n > 0 } and p ( x , 10 )", "S > S S , A > B C", "7 0 1 2 0 3 0 4", "Q 2. Queues (4 M)"])
def test_single_characters_on_a_run_together_page_keep_their_spaces(formula):
    """Variables, digits and marks stand alone in these lines; no word was cut up."""
    def draw(page, write):
        for i, line in enumerate(TIGHT_LINES + [formula]):
            _write_spaced(write, 50, 100 + 16 * i, line, 0, 2.0)
    assert _text(_pdf(draw)).split() == " ".join(TIGHT_LINES + [formula]).split()


def test_lines_that_differ_only_in_their_spaces_keep_them():
    rows = "0 0 1 0\n00 1 0\nno where\nnowhere"
    assert TableLinearizer._rejoin_cut_words(rows, rows) == rows


@pytest.mark.parametrize("marks, letter_gap", [(("6", "4"), 0), (("3.5", "10"), 2.0)])
def test_letter_spaced_mark_table_is_read_on_a_run_together_page(marks, letter_gap):
    def draw(page, write):
        write(60, 60, "Question 1: Explain how a hash table handles collisions.")
        for i, line in enumerate(TIGHT_LINES * 3):
            _write_spaced(write, 60, 80 + 16 * i, line, 0, 2.0)
        _grid(page, write, 60, 250, (120, 220, 80), [[""] * 3] + [row[:2] + [""] for row in RUBRIC[1:]])
        for x, title in zip((65, 185, 405), RUBRIC[0]):
            _write_spaced(write, x, 266, title, 2.0, 8.0)
        for i, mark in enumerate(marks):
            _write_spaced(write, 405, 290 + 24 * i, mark, letter_gap, 8.0)
    assert _marks(_pdf(draw)) == [("Collision", float(marks[0])), ("Chaining", float(marks[1]))]


@pytest.mark.parametrize("header, rows", [
    (["Done", "Step"], [["~", "Keys are hashed."], ["~", "Chaining stores a list."], ["~", "Probing finds a slot."]]),
    (["Layer", "Protocol", "Reliable"], [["Transport", "TCP", "~"], ["", "SCTP", "~"], ["", "QUIC", "~"]]),
])
def test_table_rows_with_an_unmapped_symbol_stay_separate(header, rows):
    """A tick without a Unicode mapping (here '~') is not an empty cell, so its row is not a wrapped line."""
    data = _without_unicode_for(_pdf(lambda page, write: _grid(page, write, 60, 100, [120] * len(header), [header] + rows)), "~")
    table = next(b for b in TableLinearizer.extract_document_blocks("answer.pdf", data) if b["type"] == "table")
    mark = TableLinearizer.UNMAPPED_SYMBOL
    assert table["rows"] == [[mark if cell == "~" else cell for cell in row] for row in rows]


def test_table_rows_with_an_unmapped_symbol_stay_separate_across_pages():
    first = _pdf(lambda page, write: _grid(page, write, 60, 740, [120, 200], [["Done", "Step"], ["~", "Keys are hashed."]]))
    second = _pdf(lambda page, write: _grid(page, write, 60, 40, [120, 200], [["~", "Chaining stores a list."], ["~", "Probing finds a slot."]]))
    doc = fitz.open(stream=_without_unicode_for(first, "~"), filetype="pdf")
    doc.insert_pdf(fitz.open(stream=_without_unicode_for(second, "~"), filetype="pdf"))
    table = next(b for b in TableLinearizer.extract_document_blocks("answer.pdf", doc.tobytes()) if b["type"] == "table")
    assert [r[1] for r in table["rows"]] == ["Keys are hashed.", "Chaining stores a list.", "Probing finds a slot."]


def _offset_box_pdf_with_table() -> bytes:
    """Page box not at (0, 0), as in the NLP textbook (MediaBox [55 72 540 770]), with prose around a table."""
    doc = fitz.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((80, 90), "Opening sentence above the table.", fontsize=11)
    x0, y0, cw, rh = 80, 200, 140, 24
    cells = [["Parser", "Time"], ["CKY", "cubic"], ["Earley", "cubic"]]
    for r in range(4):
        p.draw_line((x0, y0 + r * rh), (x0 + 2 * cw, y0 + r * rh))
    for c in range(3):
        p.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + 3 * rh))
    for r, row in enumerate(cells):
        for c, text in enumerate(row):
            p.insert_text((x0 + c * cw + 6, y0 + r * rh + 16), text, fontsize=10)
    p.insert_text((80, 400), "Closing sentence below the table.", fontsize=11)
    p.set_mediabox(fitz.Rect(55, 72, 540, 770))
    return doc.tobytes()


def test_text_around_tables_is_kept_when_page_box_is_offset():
    text = TableLinearizer.extract_from_file(_offset_box_pdf_with_table(), filename="book.pdf")["full_text"]
    assert "Opening sentence above the table." in text
    assert "Closing sentence below the table." in text
    assert "For Parser CKY, Time is cubic." in text


def _pdf_with_running_heads(n_pages: int = 3, first: int = 31) -> bytes:
    doc = fitz.open()
    for i in range(n_pages):
        p = doc.new_page()
        p.insert_text((50, 50), f"Formal Language Theory {first + i}", fontsize=9)
        p.insert_text((50, 100), f"Body sentence number {i} about grammars.", fontsize=11)
        p.insert_text((50, 800), "Draft copy", fontsize=9)
    return doc.tobytes()


def test_pdf_pages_carry_raw_head_and_foot_lines():
    result = TableLinearizer.extract_from_file(_pdf_with_running_heads(), filename="book.pdf")
    pages = result["pages"]
    assert [p["head_line"] for p in pages] == [f"Formal Language Theory {n}" for n in (31, 32, 33)]
    assert [p["foot_line"] for p in pages] == ["Draft copy"] * 3
    # the page text itself is unchanged: the lines are extra information, not removed
    assert pages[0]["text"].startswith("Formal Language Theory 31")
    assert "Draft copy" in pages[0]["text"]


def _table(page, y0, rows):
    x0, cw, rh = 50, 150, 24
    for r in range(len(rows) + 1):
        page.draw_line((x0, y0 + r * rh), (x0 + 2 * cw, y0 + r * rh))
    for c in range(3):
        page.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + len(rows) * rh))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            page.insert_text((x0 + c * cw + 6, y0 + r * rh + 16), text, fontsize=10)


def test_head_and_foot_lines_survive_table_stitching():
    """Page 2 starts with a continued table that stitching merges into page 1's table."""
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((50, 40), "Parsing Algorithms 7", fontsize=9)
    _table(p1, 700, [["Parser", "Time"], ["CKY", "cubic"]])
    p2 = doc.new_page()
    _table(p2, 40, [["Earley", "cubic"], ["Shift", "linear"]])
    p2.insert_text((50, 300), "Closing text of page 2.", fontsize=11)
    blocks = TableLinearizer.extract_document_blocks("book.pdf", doc.tobytes())
    assert [b["page"] for b in blocks if b["type"] == "table"] == [1]  # stitched
    pages = TableLinearizer.extract_from_file(doc.tobytes(), filename="book.pdf")["pages"]
    assert [p["page_number"] for p in pages] == [1, 2]
    assert pages[1]["head_line"] == "Earley cubic"
    assert pages[1]["foot_line"] == "Closing text of page 2."


def test_non_pdf_pages_have_no_head_lines():
    pages = TableLinearizer.extract_from_file(b"Line one.\nLine two.", filename="notes.txt")["pages"]
    assert "head_line" not in pages[0] and "foot_line" not in pages[0]


# ---------------------------------------------------------------- reference-document cleanup

from backend.app.services.preprocessor import Preprocessor  # noqa: E402


def _book_pages(n, head=lambda i: f"Formal Language Theory {i + 30}", foot=lambda i: f"{i + 30}", body=None):
    pages = []
    for i in range(n):
        h, f = head(i), foot(i)
        text = body(i) if body else f"Sentence {i} explains how grammars generate languages."
        pages.append({"page_number": i + 1, "text": f"{h}\n{text}\n{f}", "head_line": h, "foot_line": f})
    return pages


def _bibliography(i):
    return " ".join(f"Author{n}, A. ({1970 + n + i}). A study of parsing, volume {n}. Journal of Grammars." for n in range(12))


def _index(i):
    return " ".join(f"term{chr(97 + n)}, {n + 3}, {n + 40 + i}" for n in range(20))


def _book_with_back_matter(heads, back_matter, first=9):
    """Twelve pages: teaching text, then from page index `first` on `back_matter` under `heads(i)`."""
    return _book_pages(12, head=lambda i: heads(i) if i >= first else f"Parsing {i + 30}",
                       body=lambda i: back_matter(i) if i >= first else f"Sentence {i} explains how grammars generate languages.")


def _pages_with_chunks(pages):
    return sorted({c["page_number"] for c in Preprocessor.elc_chunk_document(pages)})


def test_running_heads_and_feet_are_stripped():
    pages = _book_pages(
        12,
        head=lambda i: f"Formal Language Theory {i + 30}" if i % 2 else f"{i + 30} Shuly Wintner",
    )
    chunks = Preprocessor.elc_chunk_document(pages)
    texts = [c["text"] for c in chunks]
    assert len(texts) == 12
    assert not any("Formal Language Theory" in t or "Wintner" in t for t in texts)
    assert texts[0] == "Sentence 0 explains how grammars generate languages."


def test_back_matter_pages_are_skipped():
    assert _pages_with_chunks(_book_with_back_matter(lambda i: f"References {i + 30}", _bibliography)) == list(range(1, 10))
    assert _pages_with_chunks(_book_with_back_matter(lambda i: f"{i + 30} Subject Index", _index)) == list(range(1, 10))


def test_short_document_keeps_repeated_first_lines():
    pages = _book_pages(5, head=lambda i: "Lecture 3: Hashing")
    chunks = Preprocessor.elc_chunk_document(pages)
    assert all(c["text"].startswith("Lecture 3: Hashing") for c in chunks)


def test_head_not_stripped_when_text_does_not_start_with_it():
    pages = _book_pages(12)
    pages[4] = {**pages[4], "text": "For Parser CKY, Time is cubic.\nSentence 4 explains grammars.\n34"}
    out = Preprocessor.strip_running_heads(pages)
    assert out[4]["text"].startswith("For Parser CKY, Time is cubic.")


def test_strip_running_heads_does_not_mutate_its_input():
    pages = _book_pages(12)
    before = [dict(p) for p in pages]
    Preprocessor.strip_running_heads(pages)
    assert pages == before


def test_ligatures_are_mapped():
    assert Preprocessor.normalize_text("ﬁnite classiﬁcation ﬂow, eﬀect, oﬃce, baﬄe, ﬅ ﬆ") == \
        "finite classification flow, effect, office, baffle, st st"


def test_pages_without_head_lines_are_unchanged():
    pages = [{"page_number": None,
              "text": "Notes header\nHashing maps data to values. Collisions happen.\n\nSecond paragraph here is long enough."}]
    assert Preprocessor.elc_chunk_document(pages) == [{
        "chunk_index": 0, "page_number": None,
        "text": "Notes header Hashing maps data to values. Collisions happen. Second paragraph here is long enough.",
        "char_count": 98, "word_count": 15,
    }]


def test_back_matter_heads_match_without_spaces():
    """Index pages whose running head is printed tightly ('AuthorIndex 745') are back matter too."""
    assert _pages_with_chunks(_book_with_back_matter(lambda i: f"AuthorIndex {i + 30}", _index)) == list(range(1, 10))


def test_single_content_page_titled_references_is_kept():
    """A lecture deck's slide titled 'References' (C++ reference variables) is teaching text, not back matter."""
    pages = _book_pages(12, head=lambda i: "References" if i == 5 else f"Slide {i}")
    chunks = Preprocessor.elc_chunk_document(pages)
    assert 6 in {c["page_number"] for c in chunks}


def test_first_bibliography_page_is_skipped_when_later_pages_carry_the_head():
    pages = _book_with_back_matter(lambda i: "References" if i == 8 else f"References {i + 30}", _bibliography, first=8)
    assert _pages_with_chunks(pages) == list(range(1, 9))


def test_page_with_zero_area_box_does_not_switch_document_to_fallback(caplog):
    """A malformed page box must not send the whole PDF to the PyMuPDF fallback (main read it with pdfplumber)."""
    doc = fitz.open()
    for t in ("First page text here.", "Second page text here."):
        doc.new_page().insert_text((50, 100), t, fontsize=11)
    data = doc.tobytes(no_new_id=True, expand=255).replace(b"/MediaBox[0 0 595 842]", b"/MediaBox[0 0 595 000]", 1)
    with caplog.at_level("WARNING"):
        text = TableLinearizer.extract_from_file(data, filename="answers.pdf")["full_text"]
    assert "falling back to PyMuPDF" not in caplog.text
    assert "First page text here." in text and "Second page text here." in text


def test_back_matter_page_whose_head_is_spaced_differently_is_skipped():
    """The textbook's first author-index page reads 'Author Index', the following ones 'AuthorIndex 745'."""
    pages = _book_with_back_matter(lambda i: "Author Index" if i == 8 else f"AuthorIndex {i + 30}", _index, first=8)
    assert _pages_with_chunks(pages) == list(range(1, 9))


# --- teaching text that looks like a running head or like back matter

def _deck(titles, last_lines=None, footer=None):
    """Slides as extraction returns them: title, body, then the last bullet and/or a footer."""
    pages = []
    for i, title in enumerate(titles):
        lines = [title, f"Bullet {'abcdefghijklmnopqrstuvwxyz'[i]} explains one idea about this topic."]
        lines += [last_lines[i]] if last_lines else []
        lines += [footer(i)] if footer else []
        pages.append({"page_number": i + 1, "text": "\n".join(lines), "head_line": lines[0], "foot_line": lines[-1]})
    return pages


def _texts(pages):
    return [p["text"] for p in Preprocessor.strip_running_heads(pages)]


TOPICS = ["Outline", "Arrays", "Hashing", "Heaps", "Graphs", "Trees", "Queues", "Stacks", "Tries"]


@pytest.mark.parametrize("name, slide", [
    ("Index", "A clustered index keeps the rows of 2 tables in key order, so a range scan reads 10 pages, not 1000."),
    ("References", "A reference is another name for an object. C++11 added rvalue references in 2011."),
])
@pytest.mark.parametrize("at", [3, 9])  # in the middle of the deck, and as its last slides
def test_teaching_slides_titled_like_back_matter_are_kept(name, slide, at):
    pages = _deck(TOPICS[:at] + [name] * 3 + TOPICS[at:])
    for p in pages[at:at + 3]:
        p["text"] = f"{name}\n{slide}"
    texts = _texts(pages)
    assert len(texts) == 12
    assert all(slide in t for t in texts[at:at + 3])


def test_index_slides_with_sample_records_are_kept_when_teaching_follows():
    """Records such as 'Ashby, 25' read like index entries; a real index is at the end of the document."""
    pages = _deck(TOPICS[:4] + ["Index"] * 3 + TOPICS[4:])
    records = "The leaf pages hold Ashby, 25, 3000 Basu, 33, 4003 Bristow, 30, 2007 Cass, 50, 5004 Daniels, 22, 6003"
    for p in pages[4:7]:
        p["text"] = f"Index\n{records}"
    assert all(records in t for t in _texts(pages)[4:7])


def test_index_followed_by_a_few_other_pages_is_skipped():
    """Adverts or a back cover after the index do not turn it into teaching text."""
    pages = _book_pages(40, head=lambda i: f"Index {i + 30}" if 30 <= i < 38 else f"Parsing {i + 30}",
                        body=lambda i: _index(i) if 30 <= i < 38 else f"Sentence {i} explains how grammars generate languages.")
    assert _pages_with_chunks(pages) == [*range(1, 31), 39, 40]


@pytest.mark.parametrize("heading", ["References", "REFERENCES"])
def test_page_where_the_reference_list_starts_below_teaching_text_is_kept(heading):
    """LaTeX prints the section that starts on a page in that page's head, so the head already says References."""
    pages = _book_with_back_matter(lambda i: f"REFERENCES {i + 30}", _bibliography, first=8)
    conclusion = "External sorting is bounded by disk transfers and not by comparisons. " * 5
    pages[8]["text"] = f"REFERENCES 38\n{conclusion}\n{heading}\n{_bibliography(8)}\n38"
    assert _pages_with_chunks(pages) == list(range(1, 10))
    assert "External sorting is bounded" in _texts(pages)[8]


def test_first_bibliography_page_citing_a_title_with_the_word_references_is_skipped():
    pages = _book_with_back_matter(lambda i: f"References {i + 30}", _bibliography, first=8)
    pages[8]["text"] = f"References 38\n{_bibliography(8)} Gray, B. (1991). References and Pointers.\n38"
    assert _pages_with_chunks(pages) == list(range(1, 9))


def test_book_chapter_titled_references_is_kept_and_its_bibliography_skipped():
    pages = _book_pages(15, head=lambda i: f"References {i + 30}" if 4 <= i < 8 or i >= 12 else f"Pointers {i + 30}",
                        body=lambda i: _bibliography(i) if i >= 12 else f"Sentence {i} explains how a reference binds to an object.")
    assert _pages_with_chunks(pages) == list(range(1, 13))


def test_repeated_slide_titles_stay_and_the_numbered_footer_goes():
    titles = ["Outline", "Quicksort", "Quicksort", "Quicksort", "Quicksort (cont.)", "Quicksort (cont.)", "Quicksort (cont.)",
              "Heapsort (1/3)", "Heapsort (2/3)", "Heapsort (3/3)", "Partition step 1", "Partition step 2", "Partition step 3"]
    texts = _texts(_deck(titles, footer=lambda i: f"12/11/2026 CS201 Data Structures {i + 1}/13"))
    assert [t.split("\n")[0] for t in texts] == titles
    assert not any("CS201" in t for t in texts)


def test_chapter_title_with_the_chapter_number_stays():
    """'2 Parsing' on a chapter's first page is its title; '33 Parsing' and 'Parsing 34' are running heads."""
    heads = {0: "1 Grammars", 6: "2 Parsing"}
    pages = _book_pages(12, head=lambda i: heads.get(i, f"{i + 30} Parsing" if i > 6 else f"Grammars {i + 30}"))
    texts = _texts(pages)
    assert texts[0].startswith("1 Grammars") and texts[6].startswith("2 Parsing")
    assert all(texts[i].startswith("Sentence") for i in range(12) if i not in heads)


def test_chapter_title_is_kept_when_its_number_equals_the_page_number():
    """Page numbers at the foot; 'Chapter 1' to 'Chapter 3' happen to open on pages 1 to 3."""
    heads = {i: f"Chapter {i + 1}" for i in range(3)}
    pages = _book_pages(12, head=lambda i: heads.get(i, f"Section {'abcdefghijkl'[i]}"), foot=lambda i: str(i + 1))
    texts = _texts(pages)
    assert [t.split("\n")[0] for t in texts[:3]] == ["Chapter 1", "Chapter 2", "Chapter 3"]
    assert all(t.endswith("languages.") for t in texts)  # the page numbers are gone


def test_title_of_chapter_1_on_page_1_is_kept():
    pages = _book_pages(12, head=lambda i: f"{i + 1} Sorting", foot=lambda i: "")
    texts = _texts(pages)
    assert texts[0].startswith("1 Sorting")
    assert not any("Sorting" in t for t in texts[1:])


def test_running_head_of_a_three_page_first_chapter_goes_after_page_1():
    texts = _texts(_book_pages(12, head=lambda i: f"Preface {i + 1}" if i < 3 else f"Sorting {i + 1}", foot=lambda i: ""))
    assert [t.startswith("Preface") for t in texts[:3]] == [True, False, False]


def test_line_on_most_pages_is_kept_only_once():
    """A head or foot without a page number (course name): it may be the title, so its first page keeps it."""
    texts = _texts(_deck(["CS201 Data Structures"] * 12, footer=lambda i: "Spring term"))
    assert texts[0].startswith("CS201 Data Structures") and texts[0].endswith("Spring term")
    assert not any("CS201" in t or "Spring term" in t for t in texts[1:])


def test_result_lines_at_the_foot_of_a_page_stay():
    totals = [f"Total = {n}" for n in (12, 47, 130, 9, 81, 55, 23, 68, 5, 310, 77, 41)]
    assert [t.split("\n")[-1] for t in _texts(_deck(TOPICS + ["Sets", "Maps", "Bags"], last_lines=totals))] == totals
    costs = ["Time complexity: O(n log n)" if i % 2 else f"Remark {'abcdefghijkl'[i]}" for i in range(12)]
    assert [t.split("\n")[-1] for t in _texts(_deck(TOPICS + ["Sets", "Maps", "Bags"], last_lines=costs))] == costs
