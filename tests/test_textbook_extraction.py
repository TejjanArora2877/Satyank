"""
Reference-document text extraction: only the visible page is read, pages whose words
run together are re-read with a tighter word gap, (cid:N) font codes are dropped, and
PDFs without these problems are read exactly as before.
"""
import fitz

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
    pages = _book_pages(12, head=lambda i: f"References {i + 30}" if i >= 9 else f"Parsing {i + 30}")
    chunks = Preprocessor.elc_chunk_document(pages)
    assert sorted({c["page_number"] for c in chunks}) == list(range(1, 10))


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
    pages = _book_pages(12, head=lambda i: f"AuthorIndex {i + 30}" if i >= 9 else f"Parsing {i + 30}")
    chunks = Preprocessor.elc_chunk_document(pages)
    assert sorted({c["page_number"] for c in chunks}) == list(range(1, 10))


def test_single_content_page_titled_references_is_kept():
    """A lecture deck's slide titled 'References' (C++ reference variables) is teaching text, not back matter."""
    pages = _book_pages(12, head=lambda i: "References" if i == 5 else f"Slide {i}")
    chunks = Preprocessor.elc_chunk_document(pages)
    assert 6 in {c["page_number"] for c in chunks}


def test_first_bibliography_page_is_skipped_when_later_pages_carry_the_head():
    pages = _book_pages(12, head=lambda i: f"References {i + 30}" if i >= 8 else f"Parsing {i + 30}")
    pages[8] = {**pages[8], "head_line": "References", "text": "References\nAho, A. (1972). Theory of parsing.\n38"}
    chunks = Preprocessor.elc_chunk_document(pages)
    assert sorted({c["page_number"] for c in chunks}) == list(range(1, 9))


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
    heads = {8: "Author Index"} | {i: f"AuthorIndex {i + 30}" for i in (9, 10, 11)}
    pages = _book_pages(12, head=lambda i: heads.get(i, f"Parsing {i + 30}"))
    chunks = Preprocessor.elc_chunk_document(pages)
    assert sorted({c["page_number"] for c in chunks}) == list(range(1, 9))
