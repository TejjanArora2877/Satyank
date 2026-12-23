# Textbook text extraction fix: design

Date: 2026-12-11. Branch `fix/textbook-extraction`, from upstream `main` 52c0f97.

## Why

Reference documents (textbooks, notes) are what Satyank's search reads. It uses them for:
- grading citations;
- the "textbook support" credit in `proposition_check._citation_support`;
- the planned generation of model answers and rubrics, which is the next project. Generation can only be as good as the passages it is given.

Measured on `main`, using its own `TextExtractor` and `Preprocessor`, with the NLP textbook (801 pages, 1,590 chunks):

| Problem | Chunks affected | Example |
|---|---|---|
| Words run together | 1,448 (91%) | `Thisoutstandingmulti-volumeseriescoversall…` |
| Printer's header in the text | 779 (49%) | `"9781405155816_4_001" — 2010/5/14 — 17:13 — page 31 — #21` |

Other problems:
- 1,351 font codes such as `(cid:2)`.
- A running head ("Computational Models of Dialogue 412") at the start of each page, so it ends up in that page's first chunk.
- 87 pages of bibliography and 21 pages of author index, indexed like body text.
- A run-together word is one BM25 token that no query matches, and MiniLM embeddings of such text are poor.
- A ligature that survives extraction (`ﬁ`) removes the word from BM25: `tokenize("ﬁnite-state")` gives `['state']`.

## Causes (verified)

1. **Run-together words.** pdfplumber's `extract_text()` is called with its default word-gap setting (`x_tolerance=3`) at `table_linearizer.py:660, 674, 708`.
   - That setting is too wide for this PDF's tight spacing.
   - On textbook pages 20–120: 1,839 run-together tokens by default, 2 with `x_tolerance=1.5`.
   - Words are not over-split: compared with PyMuPDF's vocabulary, the only extra tokens are `fi`/`fl` words, which PyMuPDF leaves as ligatures.
2. **Printer's header.** It is drawn *above* the visible page (top = −87 pt).
   - pdfplumber reads characters outside the page box. PyMuPDF does not.
3. **Font codes** are glyphs with no Unicode mapping, which pdfplumber prints as `(cid:N)`.
4. **No step** removes repeated page heads or back matter.

## Goals

- Textbook chunks read as clean text: words spaced, no printer's header, no `(cid:N)`, no running heads.
- Bibliography and index pages are not indexed.
- Documents uploaded before this fix are re-indexed automatically, with no action from the teacher.
- **Grading of student answers and parsing of question papers do not change** on PDFs that don't have these problems.
  - Check: the 8-student NLP batch gets identical extracted text, apart from what the fix is meant to change.
- **Marks may still move because the textbook is cleaner** (citations and textbook-support credit read new chunks). *Decided by the user (option a): accept and report.*
  - The batch is re-run, deterministically with no LLM, on the re-indexed textbook.
  - The PR shows before and after marks per student and per criterion, next to the hand grading and the two blind graders (`~/satyank-compare/MY_GRADING.md`).
  - Any mark that moves away from the hand grading is explained in the PR.

## Non-goals

- Changing chunk size, search, re-ranking or grading logic.
- OCR, scanned PDFs, and maths layout beyond removing `(cid:N)`.
- Removing front matter (title page, contents). It is small and rarely matches queries.
- A screen for choosing which documents an assessment uses (`doc_scope`).

## Anti-goals (a failure even if it works)

- Changing any student's marks on the existing test batch because their PDF is now read differently.
- Re-indexing that leaves a document missing from search, or half old and half new, after it finishes or after a restart.
- A deleted document reappearing in search because a re-index wrote its chunks after the delete.

## Approaches considered

1. **Chosen: fix pdfplumber per page, only where needed, plus cleanup for reference documents only.**
   - Keeps pdfplumber, which the table detection needs.
   - Normal PDFs are read exactly as before.
2. **Switch body text to PyMuPDF.**
   - PyMuPDF spaces words well, but its coordinates differ from pdfplumber's (the crop box is offset by 55 pt and 72 pt here).
   - That makes "text between tables" crops error-prone, and it would change the text of every student PDF.
3. **Always use `x_tolerance=1.5`.**
   - Simplest, but it changes table cells in normal PDFs: 1 cell in the question paper and 2 in Student A, e.g. `Push-Polynomial` → `Push- Polynomial`.
   - So it would change grading.

## Design

### A. Shared PDF extractor (`services/table_linearizer.py`). Applies to every PDF, but only takes effect where a problem is found.

1. **No text from above or below the page.** Lines of text printed wholly above or below the page box are dropped.
   - Sideways text always stays, here and in the next points, as on `main`. Its stored position says little: when macOS recognises the text of a page that was scanned sideways, it stores positions far off the page for many words. *(Changed after review.)*
   - On normal PDFs nothing lies outside, so the output is identical.
   - A line that starts on the page and runs past its edge is kept whole, as on `main`. Ruled lines are kept too: a table wider than the page needs its outer border to keep its last column. *(Changed after review: the first version cropped the page to its box, which cut both.)*
   - Text past the left or right edge (the other half of a two-page spread) is dropped if an empty strip, two characters wide, separates it from the page. A line that runs past the edge fills that strip, and then all text on that side is kept. Ruled tables are read from the whole page, as their cells keep the columns apart. So a column without ruled lines that lies wholly past the page edge may not be read.
   - A table found wholly off the page (a printer's colour bar) is ignored.
   - A page box may name its corners in any order. It is put in order before the page is read; otherwise pdfminer places all text off the page.
2. **Word spacing per page.**
   - Extract with the default setting first.
   - If the text has 3 or more alphabetic tokens of 20+ letters, extract the page again with `x_tolerance=1.5`.
   - Keep the second version only if it has at most half as many such tokens.
   - Discard it if at least half of the words it adds are single letters: the page is letter-spaced and the tighter gap cuts its words up. On the textbook's 762 re-read pages the share is at most 0.23; on letter-spaced pages it is 0.44 or more. At a letter gap of exactly 1.5 pt only some letters split, the share can be lower and the page can still be cut up.
   - If kept, that page's table cells also use `x_tolerance=1.5` (`t.extract(x_tolerance=1.5, …)`).
   - In a kept page or cell, a line whose split words are mostly cut into single letters ("stack" read as "s t a c k") keeps its default reading, and so does such a word in any other line. At least three letters of the word must stand alone, as fewer may be symbols ("S S", "5 M"). A table cell that holds only a number always keeps it ("3.5"). A row of three or more single letters less than 3 pt apart ("D B E A F C") can't be told from a cut word and is joined, as on `main`. Letter-spaced table headings or program code (LaTeX's `listings`) can share a page with prose that needs the tighter gap. *(Added after review.)*
   - Pages that pass the first check are untouched.
   - Worker processes that read a long PDF end themselves, and remove their temporary copy of it, if the app is killed. Re-indexing at startup made this likely: Ctrl-C under `uvicorn --reload` kills the app. *(Added after review.)*
3. **Font codes.** Replace `(cid:N)` with a space in `normalize_pdf_text` and `clean_cell_text`.
   - This affects only text that contains them. The code often stands for the font's space, so removing it would join the words around it.
   - A table cell that holds only such codes (a tick, a cross) becomes "•". Left empty, its row would be taken for a wrapped line and joined to the row above. A tick and a cross can't be told apart, as the codes differ from font to font.

### B. Reference-document cleanup (`services/preprocessor.py`, called from `elc_chunk_document`). Applies to uploaded reference documents only, never to student answers or question papers.

4. **Ligatures.** Map `ﬀ ﬁ ﬂ ﬃ ﬄ ﬅ ﬆ` to plain letters in `normalize_text`.
5. **Running heads and feet.**
   - `normalize_pdf_text` joins a running head onto the page's first sentence, so detection can't work on the page text.
   - Instead, the extractor adds each page's raw first and last text lines as an extra field on the page dict (`head_line`, `foot_line`). The page `text` is unchanged, so student and question-paper output stays identical.
   - The Preprocessor detects heads and feet from those fields and strips the matching prefix or suffix from the normalised page text. *(Builder's call.)*
   - For documents of 10 or more pages, take each page's first and last non-empty line.
   - Compare lines of 80 characters or fewer, ignoring case and spaces. A line is a running head (or foot) in two cases:
     - it contains the page's own printed number, and the rest of it repeats on 3 or more pages. The printed number is the PDF page number plus one offset, which must show in that line (first or last) on at least half of the pages. The line may be just the number. "1 Sorting" at the top of page 1 stays, as the title of chapter 1;
     - it repeats word for word on at least 75% of the pages. Its first page keeps it, as it may be the document's title.
   - Any other repeated line stays: it may be a slide title used on several slides, a chapter title ("4 Theory of Parsing") or a result ("Total = 12"). Losing teaching text is worse than keeping a stray running head. *(Changed after review: the first version ignored all digits and removed every line that repeated 3 times.)*
   - So some running lines are not removed, as on `main`: a chapter's head without a page number in it, and footers whose numbers do not follow the PDF pages (Beamer overlays, hidden slides, two pages per sheet).
6. **Back matter.**
   - Skip pages whose running head is exactly "references", "bibliography", "index", "author index" or "subject index".
   - The page must also read like a bibliography (5 or more years, one per 60 words or fewer) or an index (5 or more "term, number" entries, one per 15 words or fewer). Teaching pages can have the same heading: C++ references, database indexes. *(Added after review.)*
   - An index must also be at the end: at most 5% of the document's pages may follow it. Sample records on slides about database indexes ("Ashby, 25") read like index entries.
   - An index without commas after its terms ("clustering 12") is not recognised and stays: teaching text is full of "node 12" and "page 3".
   - A chapter whose reference list begins mid-page keeps that page, also if its running head already says "References". Its later pages, which carry the "References" running head, are skipped.

### C. Re-indexing documents uploaded before the fix

7. **Migration 3** adds `documents.extraction_version INTEGER NOT NULL DEFAULT 1`.
   - New uploads store the current version, `EXTRACTION_VERSION`, a constant in `services/document_indexer.py`. It is 3: version 2 was this branch before its review.
   - `migrate()` refuses a database that recorded a different change under one of its numbers (a branch that also used number 3). By number alone, the migration would be skipped without a message.
8. **On startup,** after `StorageReconciler.reconcile()`, a background thread re-indexes each `ready` document whose version is below the current one, oldest first.
   - It reads from the document's saved upload file (`documents.file_path`, kept after indexing).
   - Failures are logged, and the document keeps its old chunks and old version, so it is retried at the next start.
   - A document whose file is missing is logged and left as it is.
   - Grading keeps working during the re-index with the old chunks.
   - The swap and grading never overlap (`services/index_gate.py`), so no answer and no batch is graded half against the old textbook and half against the new one. The swap waits until nothing is being graded; grading that arrives during the swap (about 2 s for a textbook) waits for it. A swap that is still waiting does not hold back new grading, uploads or deletes. Generating a question's model answer and rubric counts as grading here, from its first textbook search to its last, so its parts all come from one version of the textbook. Batches resumed after a restart finish first. *(My call: this only happens once, on the first start after the update.)*
9. **The swap for each document:**
   1. Build the new chunks and embeddings fully in memory.
   2. Take a new per-process document-index lock. `delete_document` (`routers/documents.py:226`) takes no lock today, so this PR adds one and makes delete hold it from its existence check to its SQLite delete.
   3. Check the document still exists.
   4. Upsert the new chunks to Chroma, then delete Chroma ids beyond the new count.
   5. In one SQLite transaction, replace the document's `document_chunks` and set `total_chunks`, `total_pages`, `indexed_at` and `extraction_version`.
   6. Re-index BM25 for that document.
   7. Clear the retrieval cache.

   - **After a crash mid-swap,** the version is still old, so the next start redoes the whole swap.
   - Until then, the existing reconciler keeps Chroma, SQLite and BM25 consistent with each other.
10. **Re-index logic is shared with upload** (extract → chunk → embed → store), so both produce identical chunks.

## Tests

- Unit tests on small generated PDFs (with reportlab or pdfplumber test fixtures, whichever the suite already uses):
  - text drawn above or below the page is dropped; lines and tables running past its edge are kept;
  - sideways words with positions off the page are kept;
  - reversed page boxes, letter-spaced pages, letter-spaced words among run-together prose, unmapped spaces and unmapped symbols in tables;
  - tightly spaced text is spaced correctly;
  - a normal PDF's text is byte-identical before and after.
- Preprocessor tests:
  - running-head detection and removal, including alternating left and right heads;
  - repeated slide titles, chapter titles and result lines stay;
  - back-matter pages are skipped, teaching pages with the same headings are not;
  - ligatures are mapped;
  - short documents are untouched.
- Migration test (version 3) and re-index tests:
  - an old-version document is re-indexed;
  - a failure keeps the old chunks;
  - a deleted document is not re-added;
  - search returns the new text afterwards;
  - grading or rubric generation that starts during a swap waits for it, and a swap waits for an answer or a batch being graded, or a question being generated.
- **Regression checks:**
  - Extracted text of the 8 test students and the question paper is identical to `main`, apart from intended changes, which are listed in the PR.
  - The full suite passes.
- **Measured result** on the NLP textbook, to report in the PR: run-together words, headers, `(cid:N)` codes, running heads and back-matter chunks, before and after.

## Based on

- Upstream `main` 52c0f97, not PR #4 (`fix/review-grading-issues`), which the user asked to leave as it is. If PR #4 merges first, this branch is rebased onto it. Both touch `table_linearizer.py`, `preprocessor.py`, `documents.py` and `storage_reconciler.py`.

## Left to the builder

- The exact thresholds above may be tuned if the textbook measurement shows a better split, but the guarantee that normal PDFs are unchanged must hold.
- Logging wording, and whether the re-index thread reports progress in `/health`. It is not required.
