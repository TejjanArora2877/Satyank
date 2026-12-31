"""
Parallel PDF extraction must return exactly what sequential extraction returns, and leave
nothing behind when the app is stopped in the middle of it.
"""
import os
import signal
import subprocess
import sys
import time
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


# Prints its workers' process ids once both have started, then waits to be killed
_APP = """
import multiprocessing, sys, threading, time
from backend.app.services.table_linearizer import _extract_pdf_pages_parallel
if __name__ == "__main__":
    data = open(sys.argv[1], "rb").read()
    reading = threading.Thread(target=_extract_pdf_pages_parallel, args=(data, int(sys.argv[2]), 2), daemon=True)
    reading.start()
    while reading.is_alive() and len(multiprocessing.active_children()) < 2:
        time.sleep(0.01)
    print(*[p.pid for p in multiprocessing.active_children()], flush=True)
    time.sleep(60)
"""


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX signals")
# By name: signal.SIGKILL does not exist on Windows, and the list is built even when skipped
@pytest.mark.parametrize("stop_name", ["SIGTERM", "SIGKILL"])
def test_workers_and_temporary_file_go_when_the_app_is_stopped(pdf_bytes, tmp_path, stop_name):
    stop = getattr(signal, stop_name)
    (tmp_path / "book.pdf").write_bytes(pdf_bytes)
    (tmp_path / "app.py").write_text(_APP)
    temp = tmp_path / "temp"
    temp.mkdir()
    env = {**os.environ, "TMPDIR": str(temp), "PYTHONPATH": os.getcwd()}
    app = subprocess.Popen([sys.executable, str(tmp_path / "app.py"), str(tmp_path / "book.pdf"), str(N_PAGES)],
                           env=env, stdout=subprocess.PIPE, text=True)
    workers = []
    try:
        workers = [int(pid) for pid in app.stdout.readline().split()]
        assert len(workers) == 2
        app.send_signal(stop)
        app.wait(timeout=10)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and (any(map(_is_running, workers)) or list(temp.glob("*.pdf"))):
            time.sleep(0.05)
        assert not any(map(_is_running, workers))
        assert not list(temp.glob("*.pdf"))
    finally:
        app.kill()
        for pid in filter(_is_running, workers):
            os.kill(pid, signal.SIGKILL)
