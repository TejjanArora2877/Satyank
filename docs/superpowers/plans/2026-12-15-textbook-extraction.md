# Textbook Extraction Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reference documents are indexed as clean text: words spaced, no printer's header, no `(cid:N)` codes, no running heads, no bibliography or index pages. Documents indexed before the fix are re-indexed automatically.

**Architecture:**
- The shared PDF extractor reads only the visible page area. It re-reads a page with a tighter word gap only when that page shows run-together words, so normal PDFs are read exactly as before. It removes `(cid:N)` codes, and it passes each page's raw first and last lines along with the page.
- Reference-document-only cleanup in `Preprocessor` uses those lines to strip running heads and feet and to drop back-matter pages. It also maps ligatures.
- A new `document_indexer` module does extract → chunk → embed for both upload and re-index, and runs a one-time background re-index of documents whose `extraction_version` is out of date.

**Tech Stack:** Python 3.12, FastAPI, pdfplumber 0.11, PyMuPDF (test PDFs only), SQLite migrations, ChromaDB, pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-textbook-extraction-design.md`

## Global Constraints

- Normal PDFs (no text outside the page, fewer than 3 run-together tokens per page) must produce byte-identical extraction output to `main` 52c0f97.
- Thresholds:
  - "Run-together token": an alphabetic run of 20 or more letters, regex `[A-Za-z]{20,}`.
  - Re-extract when a page has 3 or more such tokens.
  - Keep the tight version only if its count is at most half the default count.
  - Tight setting: `x_tolerance=1.5`.
- Running heads:
  - Only for documents of 10 or more pages.
  - Line key: digits replaced by a space, whitespace collapsed, lower case.
  - Key of 80 characters or fewer.
  - Appears as a first (head) or last (foot) line on 3 or more pages.
- Back-matter heads: `references`, `bibliography`, `index`, `author index`, `subject index`.
- `EXTRACTION_VERSION = 2`. The migration default for existing rows is `1`.
- Re-index swap order:
  1. Chroma upsert, then delete stale ids.
  2. SQLite chunk replace (one transaction).
  3. BM25 `add_document`.
  4. Version bump.
  5. Clear the retrieval cache.
  - A crash before step 4 means the whole swap is redone at the next start.
- Re-index waits until no batch is queued or running.
- Re-index never re-adds a deleted document. Delete and swap share `INDEX_LOCK`.
- Grading code, chunk size, retrieval and re-ranking are untouched.
- Git: commit as hitvenger on `fix/textbook-extraction`. Never push to the `fork` remote.

## Review Focus

1. **A PDF whose text all sits inside the page and spaces normally** (student answers, question papers) must extract identically to before. Pinned by Task 1's byte-identity test on a generated normal PDF, and by Task 6's comparison on the real test PDFs.
2. **A document deleted while its re-index is building** must not come back in search. Pinned by Task 4 `test_reindex_skips_document_deleted_during_build`.
3. **A re-index that fails** (missing file, extraction error) must leave the old chunks searchable and the old version, so it is retried next start. Pinned by Task 4 `test_reindex_failure_keeps_old_chunks`.
4. **A short document** (fewer than 10 pages, e.g. lecture notes) whose pages share a first line must keep that line. Pinned by Task 3 `test_short_document_keeps_repeated_first_lines`.
5. **A page whose first block is a table** (no text above it) must not lose the table's first row as a "head". Head detection reads the raw first text line, not block text, and stripping only removes an exact prefix match. Pinned by Task 3 `test_head_not_stripped_when_text_does_not_start_with_it`.

---

### Task 1: Extractor reads the visible page only, with adaptive word spacing and no font codes

**Files:**
- Modify: `backend/app/services/table_linearizer.py` (`clean_cell_text`, `normalize_pdf_text`, `_extract_pdf_page_blocks`)
- Test: `tests/test_textbook_extraction.py` (create)

**Interfaces:**
- Produces:
  - `TableLinearizer.TIGHT_X_TOLERANCE: float = 1.5`
  - `TableLinearizer._count_run_together(text: str) -> int`
  - `TableLinearizer._page_text_settings(page) -> Tuple[Dict[str, float], str]`: returns `({}, default_text)` or `({"x_tolerance": 1.5}, tight_text)`.
  - `_extract_pdf_page_blocks(page, page_idx)`:
    - extracts from `page.crop(page.bbox)`;
    - passes the chosen settings to every `extract_text` call on the page and its crops, and to `t.extract(...)`.

Test PDFs are built with `fitz`, as in `tests/test_pdf_parallel_extraction.py`. To get tight spacing, insert each word separately with `page.insert_text`, placing the next word `fitz.get_text_length(word, fontsize=10) + 2.0` points after the previous one. A 2 pt gap is merged at the default tolerance of 3 and split at 1.5.

- [ ] **Step 1: Write the failing tests**

```python
def test_text_outside_visible_page_is_dropped():
    # page.set_cropbox(fitz.Rect(0, 60, 595, 842)); body text at y=120; "PRINTERSLUG 9781405155816" at y=30 (outside cropbox)
    text = TableLinearizer.extract_from_file(pdf, filename="book.pdf")["full_text"]
    assert "Hashing maps data" in text and "PRINTERSLUG" not in text

def test_tightly_spaced_page_is_re_extracted_with_spaces():
    # 3 lines of 8 words each, 2 pt gaps
    text = ...full_text
    assert "the quick brown fox jumps over the lazy" in text
    assert TableLinearizer._count_run_together(text) == 0

def test_normally_spaced_pdf_extracts_exactly_as_before():
    blocks = TableLinearizer.extract_document_blocks("notes.pdf", _normal_pdf())
    assert [{k: v for k, v in b.items() if k not in ("head_line", "foot_line")} for b in blocks] == EXPECTED_NORMAL_BLOCKS

def test_cid_codes_are_removed():
    assert TableLinearizer.normalize_pdf_text("Let G = (cid:2)V,Σ(cid:3) be") == "Let G = V,Σ be"
    assert TableLinearizer.clean_cell_text("(cid:12)x") == "x"
```

For the identity test, record the baseline by running the generated normal PDF (prose, one ruled table as in `_make_pdf`, two pages) through `main`'s code once. Paste the resulting `blocks` literal into the test as `EXPECTED_NORMAL_BLOCKS`. Don't emulate.

- [ ] **Step 2: Run them and check they fail**

Run: `../satyank-venv/bin/python -m pytest tests/test_textbook_extraction.py -q`
Expected: 3 FAIL (outside text present, run-together words, `(cid:` kept). The identity test passes.

- [ ] **Step 3: Implement**

- Add `_CID_PATTERN = re.compile(r'\(cid:\d+\)')` and apply it first in `clean_cell_text` and `normalize_pdf_text`.
- `_page_text_settings`:
  - Run the default `extract_text()`.
  - If `_count_run_together(default) >= 3`, run `extract_text(x_tolerance=1.5)`.
  - Keep the tight result only if its count is `<= default_count // 2`.
- In `_extract_pdf_page_blocks`:
  - Start with `page = page.crop(page.bbox)`, then `kw, full_text = cls._page_text_settings(page)`.
  - The no-table path normalizes `full_text`; it must not call `extract_text()` again.
  - Crops use `crop.extract_text(**kw)`.
  - Tables use `t.extract(table_settings=active_settings, **kw)` and `t.extract(**kw)`.

- [ ] **Step 4: Run the new tests and the existing extraction tests**

Run: `../satyank-venv/bin/python -m pytest tests/test_textbook_extraction.py tests/test_pdf_parallel_extraction.py tests/test_tables_and_autofill.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**: `git commit -m "Read only the visible page, re-space run-together PDF pages, drop (cid:N) codes"`

### Task 2: Extractor passes each page's raw first and last lines

**Files:**
- Modify: `backend/app/services/table_linearizer.py` (`_extract_pdf_page_blocks`, `extract_from_file`)
- Test: `tests/test_textbook_extraction.py`

**Interfaces:**
- Consumes: `_page_text_settings` (Task 1). Its `full_text` is the source of the lines.
- Produces:
  - The first block of each PDF page carries `head_line: str` and `foot_line: str`: the first and last non-empty lines of `full_text`, with `(cid:N)` removed and surrounding whitespace stripped.
  - In `extract_from_file(...)["pages"]`, each PDF page dict has `head_line` and `foot_line` (empty string if the page has no text). Non-PDF pages have neither key.

- [ ] **Step 1: Failing test**: `test_pdf_pages_carry_raw_head_and_foot_lines`. Build a 3-page PDF with the first line "Formal Language Theory 31", a body line, and the last line "Draft copy". Assert that `pages[i]["head_line"] == "Formal Language Theory 31"` (with page numbers 31, 32, 33) and `pages[i]["foot_line"] == "Draft copy"`, and that `full_text` is unchanged from before the change: page text has no extra content.
- [ ] **Step 2: Run, and expect a `KeyError: 'head_line'` failure.**
- [ ] **Step 3: Implement.** Attach the two keys to `blocks[0]` when the page has blocks. In `extract_from_file`, read them from the first block of each page that has them.
- [ ] **Step 4: Run** `tests/test_textbook_extraction.py tests/test_pdf_parallel_extraction.py tests/test_tables_and_autofill.py`. Expect them to pass; the parallel-versus-sequential equality must still hold.
- [ ] **Step 5: Commit**: `"Pass each PDF page's raw first and last lines with the page"`

### Task 3: Reference-document cleanup: ligatures, running heads and feet, back matter

**Files:**
- Modify: `backend/app/services/preprocessor.py`
- Test: `tests/test_textbook_extraction.py`

**Interfaces:**
- Consumes: page dicts with an optional `head_line` and `foot_line` (Task 2).
- Produces:
  - `Preprocessor.strip_running_heads(pages: List[Dict[str, Any]]) -> List[Dict[str, Any]]`. It returns new dicts and never mutates its input. It drops back-matter pages.
  - Constants `RUNNING_HEAD_MIN_PAGES = 10`, `RUNNING_HEAD_MIN_REPEATS = 3`, `RUNNING_HEAD_MAX_CHARS = 80`, `BACK_MATTER_HEADS`.
  - `normalize_text` maps `ﬀ ﬁ ﬂ ﬃ ﬄ ﬅ ﬆ` to plain letters.
  - `elc_chunk_document` calls `strip_running_heads` first.

The head key is `re.sub(r'\s+', ' ', re.sub(r'\d+', ' ', line)).strip().lower()`. A head is stripped only when the page text starts with the head line's words separated by any whitespace: a regex built from `line.split()` joined with `\s+`. A foot is stripped the same way at the end of the text.

- [ ] **Step 1: Failing tests**:
  - `test_running_heads_and_feet_are_stripped`: 12 pages, alternating heads "Formal Language Theory {n}" / "Shuly Wintner {n}", and foot "{n}". Assert that no chunk contains "Formal Language Theory" or "Wintner", and that the body sentences are kept.
  - `test_back_matter_pages_are_skipped`: 12 pages, with pages 10–12 headed "References {n}". Assert that no chunk has `page_number` 10–12.
  - `test_short_document_keeps_repeated_first_lines`: 5 pages with the same first line. Assert it stays.
  - `test_head_not_stripped_when_text_does_not_start_with_it`: a page whose text starts with a table sentence. Assert the text is unchanged.
  - `test_ligatures_are_mapped`: assert that `Preprocessor.normalize_text("ﬁnite classiﬁcation ﬂow")` returns `"finite classification flow"`.
  - `test_pages_without_head_lines_are_unchanged`: DOCX or TXT-style pages give the same `elc_chunk_document` output as before.
- [ ] **Step 2: Run them, and expect the 4 behaviour tests to fail.**
- [ ] **Step 3: Implement as specified above.**
- [ ] **Step 4: Run** `tests/test_textbook_extraction.py tests/test_ingestion_retrieval.py tests/test_document_persistence.py` and expect them to pass.
- [ ] **Step 5: Commit**: `"Strip running heads and back matter from reference documents; map ligatures"`

### Task 4: Shared indexer, schema version and safe re-index

**Files:**
- Create: `backend/app/services/document_indexer.py`
- Modify:
  - `backend/app/migrations.py`: add `Migration(3, "document extraction version", _m0003_extraction_version)`.
  - `backend/app/services/vector_store.py`: add `delete_chunks_from`.
  - `backend/app/routers/documents.py`: upload uses `build_index` and stores the version; delete holds `INDEX_LOCK`.
  - `backend/app/services/batch_manager.py`: add `is_idle`.
- Test: `tests/test_document_reindex.py` (create) and `tests/test_migrations.py`.

**Interfaces:**
- Consumes: `TextExtractor.extract_from_file`, `Preprocessor.elc_chunk_document` (Tasks 1–3).
- Produces:
  - `EXTRACTION_VERSION: int = 2`, `INDEX_LOCK: threading.Lock`.
  - `@dataclass BuiltIndex(total_pages: Optional[int], chunks: List[Dict[str, Any]], embeddings: List[List[float]])`.
  - `build_index(file_path: str) -> BuiltIndex`. Raises `UserFacingError` when there are no chunks.
  - `reindex_document(doc_id: str) -> bool`. Returns True when swapped, False when skipped or failed. Never raises.
  - `outdated_document_ids() -> List[str]`: ready documents with `extraction_version < EXTRACTION_VERSION`, by `created_at`.
  - `reindex_outdated_documents(wait_for_idle: Callable[[], None] = _wait_for_batches) -> int`: returns the number of documents swapped.
  - `start_background_reindex() -> Optional[threading.Thread]`: returns None when nothing is outdated; daemon thread named `document-reindex`.
  - `VectorStore.delete_chunks_from(document_id: str, start_index: int)`, using `where={"$and": [{"document_id": id}, {"chunk_index": {"$gte": n}}]}`.
  - `BatchManager.is_idle() -> bool`, true when `_queue.unfinished_tasks == 0`.

- [ ] **Step 1: Failing tests**:
  - `test_migration_3_adds_extraction_version_defaulting_to_1` (in `test_migrations.py`, in the style of the existing tests).
  - `test_upload_stores_current_extraction_version`.
  - `test_outdated_document_is_reindexed`. Upload a small textbook-like PDF, set its version to 1, and overwrite one stored chunk's text with `"OLDTEXT"`. Then:
    - `reindex_document` returns True;
    - the version is now 2;
    - `OLDTEXT` is gone from SQLite, Chroma and BM25 search;
    - `total_chunks` matches the chunk rows.
  - `test_reindex_removes_stale_chroma_ids_when_chunk_count_shrinks`. Insert extra fake chunk ids beyond the new count, and assert they are gone.
  - `test_reindex_failure_keeps_old_chunks`. Delete the upload file, and assert False is returned, the version is still 1 and the chunks are unchanged.
  - `test_reindex_skips_document_deleted_during_build`. Monkeypatch `build_index` to delete the document through the API before returning. Assert False is returned, and that there are no Chroma, SQLite or BM25 rows for that id.
  - `test_reindex_waits_for_batches`. Pass a `wait_for_idle` that records calls, and assert it is called before each swap.
- [ ] **Step 2: Run them, and expect failures (ImportError for `document_indexer`, and the missing column).**
- [ ] **Step 3: Implement.**
  - Follow the swap order from the Global Constraints.
  - `reindex_document` builds the index outside the lock. It calls `wait_for_idle`, then takes `INDEX_LOCK` and re-checks that the row exists with status `ready`.
  - Delete takes `INDEX_LOCK` around its whole body.
  - `_wait_for_batches` polls `BatchManager.is_idle()` every 5 s.
- [ ] **Step 4: Run** `tests/test_document_reindex.py tests/test_migrations.py tests/test_document_persistence.py tests/test_storage_consistency.py tests/test_upload_limits_and_errors.py` and expect them to pass.
- [ ] **Step 5: Commit**: `"Share indexing between upload and re-index; add extraction_version and safe re-index"`

### Task 5: Re-index on startup

**Files:**
- Modify: `backend/app/main.py`, which calls `start_background_reindex()` after `BatchManager.resume_unfinished_batches()`.
- Test: `tests/test_document_reindex.py`

- [ ] **Step 1: Failing test**: `test_startup_starts_reindex_for_outdated_documents`. Set a document's version to 1, then enter `TestClient(app)`. Join the returned thread through a module attribute, `document_indexer._background_thread`, and assert the version is 2.
- [ ] **Step 2: Run it, and expect the version to still be 1.**
- [ ] **Step 3: Implement.** Store the thread in `_background_thread`. Log the start, each document done or failed, and the end.
- [ ] **Step 4: Run the full suite in the background**: `../satyank-venv/bin/python -m pytest -q`. Expect 0 failures, plus the existing skips and xfails.
- [ ] **Step 5: Commit**: `"Re-index documents from older extraction versions on startup"`

### Task 6: Measurements and the 8-student regression (no code changes unless they reveal a bug)

- [ ] **Step 1: Textbook before and after.** Run `main` (52c0f97) and this branch on `Documents/test/NLP_AlexanderClark_Wiley.pdf` with `TextExtractor` and `Preprocessor`. Count:
  - chunks;
  - chunks with run-together tokens;
  - chunks with `9781405155816`;
  - chunks with `(cid:`;
  - chunks starting with a detected running head;
  - chunks from back-matter pages;
  - extraction time.
- [ ] **Step 2: Student text identity.** Extract the question paper and the student files (A, C, F PDFs and the DOCX and TXT files) on both checkouts, and diff the text. Expected: identical. Any difference is either intended, and listed, or a bug to fix in Task 1 or 2.
- [ ] **Step 3: Batch re-run.**
  - Run `~/satyank-compare/run_batch.py` on a `main` 52c0f97 checkout and then on this branch, one at a time, with no LLM.
  - Tabulate total and per-criterion marks per student, before and after, next to the hand grading and the blind graders from `~/satyank-compare/MY_GRADING.md`.
  - Explain every mark that moved away from the hand grading.
- [ ] **Step 4:** Write the results to `~/satyank-compare/EXTRACTION_REPORT.md` and keep the numbers for the PR body.
