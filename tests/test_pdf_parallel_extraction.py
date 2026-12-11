"""
Parallel PDF extraction must return exactly what sequential extraction returns.
"""
from concurrent.futures.process import BrokenProcessPool

import fitz
import pytest

from backend.app.config import settings
from backend.app.services import table_linearizer as tl
from backend.app.services.table_linearizer import TableLinearizer

N_PAGES = 45
TABLE_PAGES = {3, 17, 30}


def _make_pdf() -> bytes:
    doc = fitz.open()
    for i in range(N_PAGES):
        page = doc.new_page()
        page.insert_text((50, 60), f"Chapter {i}. Hashing maps data to fixed-size values.", fontsize=11)
        page.insert_text((50, 80), "Collisions occur when two inputs share a digest.", fontsize=11)
        if i in TABLE_PAGES:
            # A 3x3 ruled table: pdfplumber's line strategies detect it from the drawn lines
            x0, y0, cw, rh = 50, 120, 150, 24
            cells = [["Algorithm", "Digest", "Secure"], ["MD5", "128", "No"], [f"SHA-{i}", "256", "Yes"]]
            for r in range(4):
                page.draw_line((x0, y0 + r * rh), (x0 + 3 * cw, y0 + r * rh))
            for c in range(4):
                page.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + 3 * rh))
            for r, row in enumerate(cells):
                for c, text in enumerate(row):
                    page.insert_text((x0 + c * cw + 6, y0 + r * rh + 16), text, fontsize=10)
    return doc.tobytes()


@pytest.fixture(scope="module")
def pdf_bytes():
    return _make_pdf()


def test_parallel_extraction_matches_sequential(pdf_bytes, monkeypatch):
    sequential = tl._extract_pdf_page_range(pdf_bytes, 0, N_PAGES)
    assert {b["page"] for b in sequential if b["type"] == "table"} == {p + 1 for p in TABLE_PAGES}

    monkeypatch.setattr(settings, "PDF_EXTRACTION_WORKERS", 2)
    assert N_PAGES >= TableLinearizer.PARALLEL_MIN_PAGES
    parallel = TableLinearizer._extract_pdf_blocks_pdfplumber(pdf_bytes)
    assert parallel == sequential


def test_full_extraction_identical_with_and_without_workers(pdf_bytes, monkeypatch):
    monkeypatch.setattr(settings, "PDF_EXTRACTION_WORKERS", 1)
    single = TableLinearizer.extract_from_file(pdf_bytes, filename="book.pdf")
    monkeypatch.setattr(settings, "PDF_EXTRACTION_WORKERS", 3)
    multi = TableLinearizer.extract_from_file(pdf_bytes, filename="book.pdf")
    assert multi == single
    assert multi["total_pages"] == N_PAGES


def test_broken_worker_pool_falls_back_to_sequential(pdf_bytes, monkeypatch):
    def broken(*args, **kwargs):
        raise BrokenProcessPool("worker died")

    monkeypatch.setattr(settings, "PDF_EXTRACTION_WORKERS", 2)
    monkeypatch.setattr(tl, "_extract_pdf_pages_parallel", broken)
    blocks = TableLinearizer._extract_pdf_blocks_pdfplumber(pdf_bytes)
    assert blocks == tl._extract_pdf_page_range(pdf_bytes, 0, N_PAGES)
