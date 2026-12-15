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
