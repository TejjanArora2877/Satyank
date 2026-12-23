import io
import os
import re
import time
import pickle
import tempfile
import threading
import multiprocessing
import logging
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import List, Dict, Any, Optional, Tuple

from backend.app.errors import UserFacingError

logger = logging.getLogger(__name__)

try:
    import pdfplumber
    HAS_PDFPLUMBER = True
except ImportError:
    pdfplumber = None
    HAS_PDFPLUMBER = False

try:
    import fitz  # PyMuPDF
    HAS_FITZ = True
except ImportError:
    fitz = None
    HAS_FITZ = False

try:
    from docx import Document as DocxDocument
    from docx.oxml.text.paragraph import CT_P
    from docx.oxml.table import CT_Tbl
    from docx.text.paragraph import Paragraph
    from docx.table import Table
    HAS_DOCX = True
except ImportError:
    DocxDocument = None
    HAS_DOCX = False


class TableLinearizer:
    """
    Unified structured table extraction and propositional linearization service.
    Transforms 2D table grids and Markdown pipe tables into self-contained declarative
    propositions binding column headers to cell values.
    """

    KEY_HEADERS_PATTERN = re.compile(
        r'(?i)^(?:key|property|field|item|parameter|attribute|name|setting|criterion|component|question|metric|term)$'
    )
    VALUE_HEADERS_PATTERN = re.compile(
        r'(?i)^(?:value|val|description|details|definition|explanation|content|marks|score|points|meaning|expected)$'
    )
    CRITERION_HEADER_PATTERN = re.compile(
        r'(?i)\b(criterion|criteria|component|rubric|aspect|dimension|topic)\b'
    )
    MARKS_HEADER_PATTERN = re.compile(
        r'(?i)\b(mark|marks|point|points|score|weight|weightage|max)\b'
    )

    # pdfplumber prints glyphs that have no Unicode mapping as "(cid:N)". They become a space: the
    # glyph may be the font's space. A line of codes only goes with its line break, so that it
    # does not read as a paragraph break.
    _CID_PATTERN = re.compile(r'^[ \t]*(?:\(cid:\d+\)[ \t]*)+\n|[ \t]*(?:\(cid:\d+\)[ \t]*)+', re.MULTILINE)
    # Stands for a table cell that holds nothing but such glyphs (a tick, a cross)
    UNMAPPED_SYMBOL = "\u2022"
    _WORD_PATTERN = re.compile(r'[A-Za-z]+')
    _WORD_OR_NUMBER_PATTERN = re.compile(r'[^\W_]+')
    _NUMBER_PATTERN = re.compile(r'\d+(?:[.,]\d+)?')
    # An alphabetic run this long is almost always several words read without the spaces
    _RUN_TOGETHER_PATTERN = re.compile(r'[A-Za-z]{20,}')
    RUN_TOGETHER_MIN = 3
    # Word gap for pages whose words run together at pdfplumber's default (x_tolerance=3)
    TIGHT_X_TOLERANCE = 1.5

    PDF_TABLE_SETTINGS = {
        "vertical_strategy": "lines",
        "horizontal_strategy": "lines",
        "snap_tolerance": 4,
        "join_tolerance": 4,
    }

    @classmethod
    def clean_cell_text(cls, cell: Optional[str]) -> str:
        """
        Normalizes table cell text by joining line-wrap hyphens and replacing
        internal newlines with spaces.
        """
        if not cell:
            return ""
        c = cls._CID_PATTERN.sub(' ', str(cell))
        if not c.strip() and str(cell).strip():
            return cls.UNMAPPED_SYMBOL  # not an empty cell: _merge_wrapped_rows would join its row to the one above
        c = re.sub(r'([A-Za-z]{3,})-\s*\n\s*([a-z]{2,})', r'\1-\2', c)
        c = re.sub(r'-\s*\n\s*', '-', c)
        c = re.sub(r'\s*\n\s*', ' ', c)
        return re.sub(r'\s+', ' ', c).strip()

    @classmethod
    def normalize_pdf_text(cls, raw_text: str) -> str:
        """
        Normalizes extracted PDF text by:
        1. Cleaning mid-word hyphenated line breaks (e.g. 'subword-\nsegmentation' -> 'subword-segmentation').
        2. Rejoining soft line wraps within visual paragraphs into single spaces while
           preserving genuine paragraph breaks (\n\n) and structural line boundaries
           (headers, list bullets, table pipes).
        """
        if not raw_text:
            return ""
        raw_text = cls._CID_PATTERN.sub(' ', raw_text)

        # 1. Clean mid-word hyphenated line breaks
        text = re.sub(r'([A-Za-z]{3,})-\s*\n\s*([a-z]{2,})', r'\1-\2', raw_text)
        text = re.sub(r'-\s*\n\s*', '-', text)

        # 2. Split by genuine paragraph breaks (2 or more newlines)
        paragraphs = re.split(r'\n\s*\n+', text)
        normalized_paragraphs: List[str] = []

        question_label_pattern = re.compile(
            r'(?i)^\s*(?:question|ques|q|problem|part)\s*[\.\:\-\)]*\s*(?:\d+|[a-zA-Z])\s*[:\.\-\)]?\s*$'
        )
        header_re = re.compile(
            r'(?i)^\s*(?:question|ques|q|problem|part|model\s+answer|authoritative\s+answer|expected\s+answer|sample\s+answer|rubric|grading\s+criteria|marking\s+criteria|marking\s+scheme|criteria|title|assessment\s+title)\b'
        )
        bullet_re = re.compile(r'^\s*(?:[-*•]|\d+[\.)]|\([0-9a-zA-Z]+\))\s+')

        for p in paragraphs:
            p_clean = p.strip()
            if not p_clean:
                continue

            lines = [l.strip() for l in p_clean.splitlines() if l.strip()]
            if not lines:
                continue

            joined_lines: List[str] = []
            for line in lines:
                is_boundary = (
                    bool(question_label_pattern.match(line))
                    or bool(header_re.match(line))
                    or bool(bullet_re.match(line))
                    or line.startswith("|")
                    or bool(re.match(r'^(?:page\s*\d+(?:\s*(?:of|/)\s*\d+)?|\d+|-+\s*\d+\s*-+|page\s*[-–—]\s*\d+)$', line, re.IGNORECASE))
                )

                if is_boundary or not joined_lines:
                    joined_lines.append(line)
                else:
                    prev = joined_lines[-1]
                    if (
                        prev.startswith("|")
                        or bool(question_label_pattern.match(prev))
                        or bool(header_re.match(prev))
                        or bool(re.search(r'\b(?:continued|cont\.?)\b', prev, re.IGNORECASE))
                    ):
                        joined_lines.append(line)
                    else:
                        joined_lines[-1] = prev + " " + line

            normalized_paragraphs.append("\n".join(joined_lines))

        return "\n\n".join(normalized_paragraphs)

    @classmethod
    def _merge_wrapped_rows(
        cls,
        headers: List[str],
        rows: List[List[str]]
    ) -> List[List[str]]:
        """
        Merges wrapped partial rows inside extracted tables. If a row has an empty
        first column (and empty last column for 3+ column tables), merge its non-empty
        cell strings into the preceding row.
        """
        if not rows:
            return []
        merged: List[List[str]] = []
        for row in rows:
            if not row:
                continue
            row_clean = [cls.clean_cell_text(c) for c in row]
            is_continuation = False
            if merged:
                first_empty = not row_clean[0]
                if len(row_clean) >= 3:
                    last_empty = not row_clean[-1]
                    if first_empty and last_empty:
                        is_continuation = True
                elif len(row_clean) == 2:
                    if first_empty:
                        is_continuation = True

            if is_continuation:
                prev = merged[-1]
                for c in range(min(len(prev), len(row_clean))):
                    val = row_clean[c]
                    if val:
                        prev[c] = (prev[c] + " " + val).strip()
            else:
                merged.append(row_clean)
        return merged

    @classmethod
    def _stitch_continuation_tables(cls, blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Stitches tables that span across page breaks or are separated at most by
        page number/noise text.
        """
        if not blocks or len(blocks) < 2:
            return blocks

        def _is_ignorable_page_noise(b: Dict[str, Any]) -> bool:
            if b.get("type") != "text":
                return False
            t = (b.get("text") or "").strip()
            if not t:
                return True
            return bool(re.match(
                r'^(?:page\s*\d+(?:\s*(?:of|/)\s*\d+)?|\d+|-+\s*\d+\s*-+|page\s*[-–—]\s*\d+)$',
                t,
                re.IGNORECASE
            ))

        i = 0
        while i < len(blocks):
            b1 = blocks[i]
            if b1.get("type") == "table":
                H1 = b1.get("headers", [])
                R1 = b1.get("rows", [])

                # Look ahead for next non-noise block
                j = i + 1
                noise_indices = []
                while j < len(blocks) and _is_ignorable_page_noise(blocks[j]):
                    noise_indices.append(j)
                    j += 1

                if j < len(blocks) and blocks[j].get("type") == "table":
                    b2 = blocks[j]
                    H2 = b2.get("headers", [])
                    R2 = b2.get("rows", [])

                    if len(H1) == len(H2) and len(H1) > 0:
                        H1_clean = [cls.clean_cell_text(c) for c in H1]
                        H2_clean = [cls.clean_cell_text(c) for c in H2]

                        H1_norm = [c.strip().lower() for c in H1_clean]
                        H2_norm = [c.strip().lower() for c in H2_clean]

                        if H1_norm == H2_norm:
                            # Repeated header row on the new page
                            R1.extend(R2)
                        else:
                            # Continuation data row of the split table
                            # (applicable to both rubric tables and comparison/data tables)
                            R1.append(H2_clean)
                            R1.extend(R2)

                        b1["rows"] = cls._merge_wrapped_rows(H1_clean, R1)
                        indices_to_remove = set([j] + noise_indices)
                        blocks = [b for idx, b in enumerate(blocks) if idx not in indices_to_remove]
                        continue
            i += 1
        return blocks

    @classmethod
    def is_rubric_table(cls, headers: List[str]) -> bool:
        """
        Returns True when normalized headers contain at least one criterion-label header
        (criterion, criteria, component, rubric, aspect, dimension, topic)
        AND at least one marks/weight header (mark, marks, point, points, score, weight, max).
        """
        if not headers:
            return False
        has_crit = any(bool(cls.CRITERION_HEADER_PATTERN.search(h or "")) for h in headers)
        has_marks = any(bool(cls.MARKS_HEADER_PATTERN.search(h or "")) for h in headers)
        return has_crit and has_marks

    @classmethod
    def linearize_table(
        cls,
        headers: List[str],
        rows: List[List[str]],
        key_value: Optional[bool] = None
    ) -> str:
        """
        Converts a 2D table grid (headers + rows) into self-contained declarative propositions.

        - 2-column key-value tables: "<Key>: <Value>."
        - Standard data/comparison tables:
          "For <H0> <V0>, <H1> is <V1>, ..., and <Hn> is <Vn>."
        """
        if not rows:
            return ""

        clean_headers = [re.sub(r'\s+', ' ', (h or "")).strip() for h in headers]

        # Determine key-value vs comparison table
        is_kv = key_value
        if is_kv is None:
            if len(clean_headers) == 2:
                h0_match = bool(cls.KEY_HEADERS_PATTERN.match(clean_headers[0]))
                h1_match = bool(cls.VALUE_HEADERS_PATTERN.match(clean_headers[1]))
                is_kv = h0_match or h1_match or (not clean_headers[0] and not clean_headers[1])
            elif not clean_headers and all(len(r) == 2 for r in rows):
                is_kv = True
            else:
                is_kv = False

        row_sentences = []

        if is_kv:
            for row in rows:
                if not row:
                    continue
                k = re.sub(r'\s+', ' ', (row[0] or "")).strip()
                v = re.sub(r'\s+', ' ', (row[1] or "")).strip() if len(row) > 1 else ""
                if not k and not v:
                    continue
                if k and v:
                    clean_v = v.rstrip('.')
                    row_sentences.append(f"{k}: {clean_v}.")
                elif k:
                    row_sentences.append(f"{k.rstrip('.')}.")
                else:
                    row_sentences.append(f"{v.rstrip('.')}.")
        else:
            # Comparison / Data table
            for row in rows:
                if not row:
                    continue

                pairs: List[Tuple[str, str]] = []
                for idx, cell in enumerate(row):
                    cell_val = re.sub(r'\s+', ' ', (cell or "")).strip().rstrip('.')
                    if not cell_val:
                        continue
                    header_name = clean_headers[idx] if idx < len(clean_headers) else f"Column {idx + 1}"
                    pairs.append((header_name, cell_val))

                if not pairs:
                    continue

                if len(pairs) == 1:
                    h0, v0 = pairs[0]
                    sentence = f"For {h0} {v0}." if h0 else f"{v0}."
                elif len(pairs) == 2:
                    h0, v0 = pairs[0]
                    h1, v1 = pairs[1]
                    first_part = f"For {h0} {v0}" if h0 else f"For {v0}"
                    second_part = f"{h1} is {v1}" if h1 else f"is {v1}"
                    sentence = f"{first_part}, {second_part}."
                else:
                    h0, v0 = pairs[0]
                    first_part = f"For {h0} {v0}" if h0 else f"For {v0}"
                    rest_clauses = [f"{h} is {v}" if h else f"is {v}" for h, v in pairs[1:]]
                    sentence = f"{first_part}, " + ", ".join(rest_clauses[:-1]) + f", and {rest_clauses[-1]}."

                row_sentences.append(sentence)

        return "\n".join(row_sentences)

    @classmethod
    def linearize_markdown_tables(cls, text: str) -> str:
        """
        Scans text for contiguous Markdown pipe tables (| Col1 | Col2 | ... with separator |---|---|),
        linearizes their rows into declarative sentences, and replaces table blocks inline.
        """
        if not text or "|" not in text:
            return text

        lines = text.split("\n")
        output_lines: List[str] = []
        i = 0
        separator_pattern = re.compile(r'^\s*\|?\s*[-:]+[-| :]*\|?\s*$')

        def parse_pipe_row(line_str: str) -> List[str]:
            stripped = line_str.strip()
            if stripped.startswith("|"):
                stripped = stripped[1:]
            if stripped.endswith("|"):
                stripped = stripped[:-1]

            # Mask mathematical cardinality/norm expressions e.g. |G|, |N|, |V_D|, |w|
            math_pipes: List[str] = []
            def mask_math(m):
                idx = len(math_pipes)
                math_pipes.append(m.group(0))
                return f"__MATH_CARD_{idx}__"

            masked = re.sub(r'\|([A-Za-z0-9_\\^]+)\|', mask_math, stripped)

            cells = []
            for c in masked.split("|"):
                cleaned_c = re.sub(r'\s+', ' ', c).strip()
                for idx, orig in enumerate(math_pipes):
                    cleaned_c = cleaned_c.replace(f"__MATH_CARD_{idx}__", orig)
                cells.append(cleaned_c)
            return cells

        while i < len(lines):
            line = lines[i].strip()
            # Check if current line contains pipes and next line is a markdown separator row
            if "|" in line and i + 1 < len(lines) and separator_pattern.match(lines[i + 1].strip()):
                raw_headers = parse_pipe_row(line)
                i += 2  # Skip header and separator rows

                table_rows: List[List[str]] = []
                while i < len(lines) and "|" in lines[i] and not separator_pattern.match(lines[i].strip()):
                    r = parse_pipe_row(lines[i])
                    # Pad or trim row to match header length
                    if len(r) < len(raw_headers):
                        r.extend([""] * (len(raw_headers) - len(r)))
                    table_rows.append(r)
                    i += 1

                linearized = cls.linearize_table(raw_headers, table_rows)
                if linearized:
                    output_lines.append(linearized)
            else:
                output_lines.append(lines[i])
                i += 1

        return "\n".join(output_lines)

    @classmethod
    def render_blocks_to_text(cls, blocks: List[Dict[str, Any]]) -> str:
        """
        Renders ordered document blocks into unified linearized text:
        - For 'text' blocks: emits block['text'].
        - For 'table' blocks: emits cls.linearize_table(block['headers'], block['rows']).
        """
        elements: List[str] = []
        for b in blocks:
            b_type = b.get("type")
            if b_type == "text":
                txt = (b.get("text") or "").strip()
                if txt:
                    elements.append(txt)
            elif b_type == "table":
                headers = b.get("headers", [])
                rows = b.get("rows", [])
                linearized = cls.linearize_table(headers, rows)
                if linearized:
                    elements.append(linearized)
        return "\n\n".join(elements)

    @classmethod
    def extract_linearized_text(cls, filename: str, file_bytes: bytes) -> str:
        """
        Extracts ordered document blocks with multi-page table stitching and wrapped row
        merging, and renders them into declarative linearized text.
        """
        blocks = cls.extract_document_blocks(filename, file_bytes)
        return cls.render_blocks_to_text(blocks)

    @classmethod
    def extract_docx_with_tables(cls, file_input: Any) -> Dict[str, Any]:
        """
        Extracts paragraphs and tables from a DOCX file in exact document reading order.
        Linearizes tables into declarative sentences inline.
        """
        if not HAS_DOCX:
            raise RuntimeError("python-docx is not installed in the environment.")
        return cls.extract_from_file(file_input, filename="document.docx")

    @classmethod
    def extract_pdf_with_tables(cls, file_input: Any) -> Dict[str, Any]:
        """
        Extracts text and tables from a PDF document in exact vertical reading order.
        Linearizes tables into declarative sentences inline with multi-page table stitching.
        """
        return cls.extract_from_file(file_input, filename="document.pdf")


    @classmethod
    def _parse_text_blocks(cls, raw_text: str) -> List[Dict[str, Any]]:
        """
        Splits text containing Markdown pipe tables into ordered blocks of:
          - {"type": "text", "text": "..."}
          - {"type": "table", "headers": [...], "rows": [[...], ...]}
        """
        if not raw_text or not raw_text.strip():
            return []

        lines = raw_text.splitlines()
        blocks: List[Dict[str, Any]] = []
        current_text_lines: List[str] = []
        separator_pattern = re.compile(r'^\s*\|?\s*[-:]+[-| :]*\|?\s*$')

        def parse_pipe_row(line_str: str) -> List[str]:
            stripped = line_str.strip()
            if stripped.startswith("|"):
                stripped = stripped[1:]
            if stripped.endswith("|"):
                stripped = stripped[:-1]

            # Mask mathematical cardinality/norm expressions e.g. |G|, |N|, |V_D|, |w|
            math_pipes: List[str] = []
            def mask_math(m):
                idx = len(math_pipes)
                math_pipes.append(m.group(0))
                return f"__MATH_CARD_{idx}__"

            masked = re.sub(r'\|([A-Za-z0-9_\\^]+)\|', mask_math, stripped)

            cells = []
            for c in masked.split("|"):
                cleaned_c = re.sub(r'\s+', ' ', c).strip()
                for idx, orig in enumerate(math_pipes):
                    cleaned_c = cleaned_c.replace(f"__MATH_CARD_{idx}__", orig)
                cells.append(cleaned_c)
            return cells

        i = 0
        while i < len(lines):
            line = lines[i]
            stripped_line = line.strip()
            has_sep = (i + 1 < len(lines) and bool(separator_pattern.match(lines[i + 1].strip())))
            is_pipe_row = (stripped_line.startswith("|") and stripped_line.endswith("|") and stripped_line.count("|") >= 2)
            has_next_pipe_row = (i + 1 < len(lines) and lines[i+1].strip().startswith("|") and lines[i+1].strip().endswith("|") and lines[i+1].strip().count("|") >= 2)

            if "|" in stripped_line and (has_sep or (is_pipe_row and has_next_pipe_row)):
                # Flush accumulated text
                if current_text_lines:
                    text_content = "\n".join(current_text_lines).strip()
                    if text_content:
                        blocks.append({"type": "text", "text": text_content})
                    current_text_lines = []

                raw_headers = parse_pipe_row(stripped_line)
                i += 2 if has_sep else 1

                table_rows: List[List[str]] = []
                while i < len(lines):
                    s_curr = lines[i].strip()
                    if separator_pattern.match(s_curr):
                        i += 1
                        continue
                    if not (s_curr.startswith("|") and s_curr.endswith("|") and s_curr.count("|") >= 2):
                        if not ("|" in s_curr and len(parse_pipe_row(s_curr)) >= 2):
                            break
                    r = parse_pipe_row(s_curr)
                    if len(r) < len(raw_headers):
                        r.extend([""] * (len(raw_headers) - len(r)))
                    table_rows.append(r)
                    i += 1

                blocks.append({
                    "type": "table",
                    "headers": raw_headers,
                    "rows": table_rows
                })
            else:
                current_text_lines.append(line)
                i += 1

        if current_text_lines:
            text_content = "\n".join(current_text_lines).strip()
            if text_content:
                blocks.append({"type": "text", "text": text_content})

        return blocks

    @classmethod
    def extract_document_blocks(
        cls,
        filename: str,
        file_bytes: bytes
    ) -> List[Dict[str, Any]]:
        """
        Extracts ordered document blocks (paragraphs and raw tables) in exact reading order.
        Returns a list of dicts:
          - {"type": "text", "text": "..."}
          - {"type": "table", "headers": [...], "rows": [[...], ...]}
        """
        _, ext = os.path.splitext(filename or "")
        ext = ext.lower()

        if ext == ".docx":
            if not HAS_DOCX:
                raise RuntimeError("python-docx is not installed in the environment.")
            doc = DocxDocument(io.BytesIO(file_bytes))
            blocks: List[Dict[str, Any]] = []
            separator_pattern = re.compile(r'^\s*\|?\s*[-:]+[-| :]*\|?\s*$')

            for child in doc.element.body:
                if isinstance(child, CT_P):
                    p = Paragraph(child, doc)
                    p_text = p.text.strip()
                    if p_text:
                        if "|" in p_text and separator_pattern.search(p_text):
                            blocks.extend(cls._parse_text_blocks(p_text))
                        else:
                            blocks.append({"type": "text", "text": p_text})
                elif isinstance(child, CT_Tbl):
                    tbl = Table(child, doc)
                    raw_rows: List[List[str]] = []
                    for row in tbl.rows:
                        row_cells = [cls.clean_cell_text(cell.text) for cell in row.cells]
                        raw_rows.append(row_cells)
                    if raw_rows:
                        headers = raw_rows[0]
                        data_rows = cls._merge_wrapped_rows(headers, raw_rows[1:])
                        blocks.append({
                            "type": "table",
                            "headers": headers,
                            "rows": data_rows
                        })
            return cls._stitch_continuation_tables(blocks)

        elif ext == ".pdf":
            blocks: List[Dict[str, Any]] = []
            if HAS_PDFPLUMBER:
                try:
                    return cls._stitch_continuation_tables(cls._extract_pdf_blocks_pdfplumber(file_bytes))
                except Exception as e:
                    logger.warning(f"[TableLinearizer] pdfplumber block extraction failed, falling back to PyMuPDF: {e}")

            if HAS_FITZ:
                doc = fitz.open(stream=file_bytes, filetype="pdf")
                for page_idx, page in enumerate(doc):
                    txt = page.get_text("text").strip()
                    txt = cls.normalize_pdf_text(txt)
                    if txt:
                        blocks.extend([{**b, "page": page_idx + 1} for b in cls._parse_text_blocks(txt)])
                return cls._stitch_continuation_tables(blocks)

            raise RuntimeError("No PDF extraction library available.")

        else:
            raw_text = file_bytes.decode("utf-8", errors="replace")
            return cls._stitch_continuation_tables(cls._parse_text_blocks(raw_text))

    # PDFs with at least this many pages are split across worker processes. Table
    # detection (pdfplumber find_tables) is pure Python and CPU-bound, and each page is
    # processed independently by the same code, so the result is identical to a sequential run.
    PARALLEL_MIN_PAGES = 40

    @classmethod
    def _extract_pdf_blocks_pdfplumber(cls, file_bytes: bytes) -> List[Dict[str, Any]]:
        """Ordered text/table blocks for every page of a PDF, using worker processes for long documents."""
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            n_pages = len(pdf.pages)

        workers = _pdf_worker_count()
        if n_pages >= cls.PARALLEL_MIN_PAGES and workers > 1:
            try:
                return _extract_pdf_pages_parallel(file_bytes, n_pages, workers)
            except (BrokenProcessPool, OSError, pickle.PicklingError) as e:
                # Infrastructure problem (not a PDF problem): retry in this process
                logger.warning(f"[TableLinearizer] Parallel PDF extraction unavailable ({e}); extracting sequentially.")
        return _extract_pdf_page_range(file_bytes, 0, n_pages)

    @classmethod
    def _count_run_together(cls, text: str) -> int:
        """Alphabetic runs of 20+ letters: words that were read without the spaces between them."""
        return len(cls._RUN_TOGETHER_PATTERN.findall(text or ""))

    @classmethod
    def _splits_words_into_letters(cls, default_text: str, tight_text: str) -> bool:
        """
        True if at least half of the words that the tighter gap adds are single letters: the page
        is letter-spaced and the gap cuts its words up. Separating words that ran together adds
        some too ("a", variables), but always more longer words.
        """
        before, after = cls._WORD_PATTERN.findall(default_text), cls._WORD_PATTERN.findall(tight_text)
        added_letters = sum(len(w) == 1 for w in after) - sum(len(w) == 1 for w in before)
        return added_letters > 0 and added_letters * 2 >= len(after) - len(before)

    @classmethod
    def _letters_cut_off(cls, word: str, pieces: str) -> int:
        """
        How many more letters of a word's split parts stand alone than in longer pieces: above 0
        for "stack" read as "s t a c k", below 0 for "ofthe" read as "of the". One or two letters
        alone, or digits, may be symbols that belong apart ("S S", "5 M", "7 0 1").
        """
        runs = iter(cls._WORD_OR_NUMBER_PATTERN.findall(pieces))
        cut_off = 0
        for run in cls._WORD_OR_NUMBER_PATTERN.findall(word):
            parts = [next(runs)]
            while sum(map(len, parts)) < len(run):
                parts.append(next(runs))
            if len(parts) > 1:
                balance = sum(1 if len(p) == 1 else -len(p) for p in parts)
                letters_alone = sum(len(p) == 1 and p.isalpha() for p in parts)
                cut_off += balance if letters_alone >= 3 else min(balance, 0)
        return cut_off

    @classmethod
    def _rejoin_cut_words(cls, default_text: str, tight_text: str) -> str:
        """
        The text read with the tighter word gap, but with the default reading where that gap
        mostly cuts words into single letters, by line and then by word: letter-spaced headings
        or program code can share a page with words that run together.
        """
        def squashed(line: str) -> str:
            return "".join(line.split())

        default_lines: Dict[str, List[str]] = {}
        for line in default_text.split("\n"):
            default_lines.setdefault(squashed(line), []).append(line)
        lines = []
        for line in tight_text.split("\n"):
            same_line = default_lines.get(squashed(line))
            default_line = same_line.pop(0) if same_line else line
            words, start = [], 0  # (default reading, tight reading, letters cut off) of each word
            for word in default_line.split():
                # The same characters in the tight reading
                end, n = start, 0
                while n < len(word):
                    n += not line[end].isspace()
                    end += 1
                pieces = line[start:end].strip()
                words.append((word, pieces, cls._letters_cut_off(word, pieces)))
                start = end
            if sum(cut_off for _, _, cut_off in words) > 0:
                lines.append(default_line)
            else:
                lines.append(" ".join(word if cut_off > 0 else pieces for word, pieces, cut_off in words))
        return "\n".join(lines)

    @classmethod
    def _read_text(cls, region, text_kw: Dict[str, float]) -> str:
        """Text of a page or a part of it, read with the settings chosen for the page."""
        text = region.extract_text(**text_kw) or ""
        return cls._rejoin_cut_words(region.extract_text() or "", text) if text_kw else text

    @classmethod
    def _read_cells(cls, table, table_settings: Optional[Dict[str, Any]], text_kw: Dict[str, float]) -> List[List[Optional[str]]]:
        """Cells of a table, read with the text settings chosen for its page."""
        def read(kw):
            if table_settings:
                try:
                    cells = table.extract(table_settings=table_settings, **kw)
                    if cells:
                        return cells
                except Exception:
                    pass
            return table.extract(**kw)

        def choose(default: Optional[str], tight: Optional[str]) -> Optional[str]:
            if not default or not tight or cls._NUMBER_PATTERN.fullmatch(default):
                return default  # marks: "3.5" must not become "3 . 5"
            return cls._rejoin_cut_words(default, tight)

        cells = read(text_kw)
        if not text_kw:
            return cells
        return [[choose(*pair) for pair in zip(*rows)] for rows in zip(read({}), cells)]

    @classmethod
    def _page_text_settings(cls, page) -> Tuple[Dict[str, float], str]:
        """
        Text settings for one page and the page's text read with them. Pages read normally
        keep pdfplumber's defaults; a page whose words run together is read again with a
        tighter word gap, which is kept only if it clearly fixes the page.
        """
        default_text = page.extract_text() or ""
        default_count = cls._count_run_together(default_text)
        if default_count >= cls.RUN_TOGETHER_MIN:
            tight = {"x_tolerance": cls.TIGHT_X_TOLERANCE}
            tight_text = page.extract_text(**tight) or ""
            if (cls._count_run_together(tight_text) <= default_count // 2
                    and not cls._splits_words_into_letters(default_text, tight_text)):
                return tight, cls._rejoin_cut_words(default_text, tight_text)
        return {}, default_text

    @classmethod
    def _page_edge_lines(cls, page_text: str) -> Tuple[str, str]:
        """The page's raw first and last non-empty lines (where running heads and feet sit)."""
        lines = [ln.strip() for ln in cls._CID_PATTERN.sub(' ', page_text or "").splitlines() if ln.strip()]
        return (lines[0], lines[-1]) if lines else ("", "")

    @staticmethod
    def _touches_page(page, x0: float, top: float, x1: float, bottom: float) -> bool:
        """False for a box wholly off the page. A malformed (zero-area) page box excludes nothing."""
        page_x0, page_top, page_x1, page_bottom = page.bbox
        if page_x1 <= page_x0 or page_bottom <= page_top:
            return True
        return x1 > page_x0 and x0 < page_x1 and bottom > page_top and top < page_bottom

    @staticmethod
    def _is_sideways(char: Dict[str, Any]) -> bool:
        """
        Text set at a right angle to the page's lines. Where it seems to lie says little: macOS
        stores positions far off the page for many words of a page that was scanned sideways.
        """
        a, b = char["matrix"][:2]
        return abs(b) > abs(a)

    @classmethod
    def _without_text_off_page(cls, page):
        """
        The page without lines of text printed wholly above or below it, such as a printer's slug.
        A line that runs past the end of the page is kept whole, and so are ruled lines (a table
        wider than the page needs its outer border to keep its last column) and sideways text.
        """
        x0, _, x1, _ = page.bbox

        def is_kept(obj) -> bool:
            return (obj["object_type"] != "char" or cls._is_sideways(obj)
                    or cls._touches_page(page, x0, obj["top"], x1, obj["bottom"]))

        return page if all(map(is_kept, page.chars)) else page.filter(is_kept)

    @classmethod
    def _without_text_beside_page(cls, page):
        """
        For reading a page's lines: the page without the text left or right of it, if an empty
        strip lies between that text and the page, like the gutter of a two-page spread. A line
        that runs past the edge fills the strip, and then all text on that side stays, as does
        sideways text. Tables are read from the whole page, as their cells keep the columns apart.
        """
        x0, top, x1, bottom = page.bbox
        if x1 <= x0 or bottom <= top:  # malformed page box
            return page

        def side_and_gap(char) -> Tuple[Optional[str], float]:
            """The side of the page on which the character lies wholly, and how far away."""
            if not cls._is_sideways(char):
                if char["x1"] <= x0:
                    return "left", x0 - char["x1"]
                if char["x0"] >= x1:
                    return "right", char["x0"] - x1
            return None, 0

        beside, reached = set(), set()
        for char in page.chars:
            side, gap = side_and_gap(char)
            if side:
                beside.add(side)
                if gap <= 2 * char["size"]:  # wider than any space between two words
                    reached.add(side)
        dropped = beside - reached
        if not dropped:
            return page
        return page.filter(lambda obj: obj["object_type"] != "char" or side_and_gap(obj)[0] not in dropped)

    @classmethod
    def _extract_pdf_page_blocks(cls, page, page_idx: int) -> List[Dict[str, Any]]:
        """
        Ordered text and table blocks for one pdfplumber page. Every block carries the
        page's raw first and last lines (head_line, foot_line), so they survive table
        stitching removing some of the page's blocks.
        """
        # A page box may name any two opposite corners. pdfplumber puts them in order, but pdfminer
        # places the text by them as written: off the page, if they are reversed.
        x0, y0, x1, y1 = page.page_obj.mediabox
        page.page_obj.mediabox = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        page = cls._without_text_off_page(page)
        text_kw, full_text = cls._page_text_settings(cls._without_text_beside_page(page))
        head_line, foot_line = cls._page_edge_lines(full_text)
        blocks = cls._pdf_page_content_blocks(page, page_idx, text_kw, full_text)
        for b in blocks:
            b["head_line"], b["foot_line"] = head_line, foot_line
        return blocks

    @classmethod
    def _pdf_page_content_blocks(
        cls, page, page_idx: int, text_kw: Dict[str, float], full_text: str
    ) -> List[Dict[str, Any]]:
        """Text and table blocks of one page (tables found with two line-detection settings)."""
        blocks: List[Dict[str, Any]] = []
        try:
            settings_tables = page.find_tables(table_settings=cls.PDF_TABLE_SETTINGS)
        except Exception:
            settings_tables = []
        try:
            default_tables = page.find_tables()
        except Exception:
            default_tables = []
        # Boxes drawn off the page (a printer's colour bar) are not a table of this page
        settings_tables = [t for t in settings_tables if cls._touches_page(page, *t.bbox)]
        default_tables = [t for t in default_tables if cls._touches_page(page, *t.bbox)]

        if len(settings_tables) >= len(default_tables) and len(settings_tables) > 0:
            tables = settings_tables
            active_settings = cls.PDF_TABLE_SETTINGS
        else:
            tables = default_tables
            active_settings = None

        if not tables:
            page_text = cls.normalize_pdf_text(full_text)
            if page_text.strip():
                blocks.extend([{**b, "page": page_idx + 1} for b in cls._parse_text_blocks(page_text.strip())])
            return blocks

        sorted_tables = sorted(tables, key=lambda t: t.bbox[1])
        # Crops use the page's own box: it need not start at (0, 0) (the NLP textbook's starts at y=-72)
        box_x0, box_top, box_x1, box_bottom = page.bbox
        last_bottom = box_top

        for t in sorted_tables:
            t_top, t_bottom = t.bbox[1], t.bbox[3]
            if t_top > last_bottom:
                try:
                    crop = page.crop((box_x0, last_bottom, box_x1, t_top))
                    txt = cls.normalize_pdf_text(cls._read_text(crop, text_kw))
                    if txt.strip():
                        blocks.extend([{**b, "page": page_idx + 1} for b in cls._parse_text_blocks(txt.strip())])
                except Exception:
                    pass

            t_data = cls._read_cells(t, active_settings, text_kw)
            if t_data and len(t_data) >= 1:
                headers = [cls.clean_cell_text(c) for c in t_data[0]]
                data_rows = [
                    [cls.clean_cell_text(c) for c in row]
                    for row in t_data[1:]
                ]
                data_rows = cls._merge_wrapped_rows(headers, data_rows)
                blocks.append({
                    "type": "table",
                    "headers": headers,
                    "rows": data_rows,
                    "page": page_idx + 1
                })
            last_bottom = max(last_bottom, t_bottom)

        if last_bottom < box_bottom:
            try:
                crop = page.crop((box_x0, last_bottom, box_x1, box_bottom))
                txt = cls.normalize_pdf_text(cls._read_text(crop, text_kw))
                if txt.strip():
                    blocks.extend([{**b, "page": page_idx + 1} for b in cls._parse_text_blocks(txt.strip())])
            except Exception:
                pass
        return blocks

    @classmethod
    def extract_from_file(
        cls,
        file_input: Any,
        filename: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Unified document extractor for .docx, .pdf, .txt, .md, and .csv files.
        Routes all formats through extract_document_blocks with multi-page table stitching,
        wrapped row merging, and propositional table linearization.
        """
        name = "document"
        if filename:
            name = filename
        elif isinstance(file_input, str):
            name = file_input

        _, ext = os.path.splitext(name)
        ext = ext.lower()

        if isinstance(file_input, (bytes, bytearray)):
            file_bytes = bytes(file_input)
        elif isinstance(file_input, str):
            with open(file_input, "rb") as f:
                file_bytes = f.read()
        elif hasattr(file_input, "read"):
            file_bytes = file_input.read()
        else:
            raise ValueError(f"Unsupported file_input type: {type(file_input)}")

        if ext in [".pdf", ".docx", ".txt", ".md", ".csv", ""]:
            blocks = cls.extract_document_blocks(name, file_bytes)
            full_text = cls.render_blocks_to_text(blocks)

            raw_tables = [
                {"headers": b["headers"], "rows": b["rows"]}
                for b in blocks if b.get("type") == "table"
            ]

            if ext == ".pdf":
                # Build per-page text list
                page_map: Dict[int, List[Dict[str, Any]]] = {}
                for b in blocks:
                    p_num = b.get("page", 1)
                    page_map.setdefault(p_num, []).append(b)

                total_pages = max(page_map.keys()) if page_map else 1
                pages = [
                    {
                        "page_number": p,
                        "text": cls.render_blocks_to_text(p_blocks),
                        "head_line": p_blocks[0].get("head_line", ""),
                        "foot_line": p_blocks[0].get("foot_line", ""),
                    }
                    for p, p_blocks in sorted(page_map.items())
                ]
            else:
                total_pages = None
                pages = [{"page_number": None, "text": full_text}]

            return {
                "total_pages": total_pages,
                "pages": pages,
                "full_text": full_text,
                "tables": raw_tables
            }
        else:
            raise UserFacingError(f"Unsupported file format: '{ext}'. Only PDF, DOCX, TXT, and MD are supported.")


def _pdf_worker_count() -> int:
    """Worker processes for PDF extraction: PDF_EXTRACTION_WORKERS, or (CPUs - 1) capped at 8 when 0."""
    from backend.app.config import settings  # imported lazily: worker processes never need it
    configured = int(getattr(settings, "PDF_EXTRACTION_WORKERS", 0) or 0)
    if configured > 0:
        return configured
    return max(1, min(8, (os.cpu_count() or 2) - 1))


def _extract_pdf_page_range(source, start: int, end: int) -> List[Dict[str, Any]]:
    """
    Extracts blocks for pages [start, end) of a PDF given as bytes or as a file path.
    Top-level so worker processes can run it; they get a path, so the file is not
    pickled once per page range.
    """
    blocks: List[Dict[str, Any]] = []
    with pdfplumber.open(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source) as pdf:
        for page_idx in range(start, end):
            page = pdf.pages[page_idx]
            try:
                blocks.extend(TableLinearizer._extract_pdf_page_blocks(page, page_idx))
            finally:
                # Release the page's parsed layout; otherwise memory grows with page count
                page.close()
    return blocks


def _exit_with_app(temp_path: str):
    """
    Run in every worker process at its start. If the app is killed while it reads a PDF, nobody
    is left to stop its workers or to remove their copy of the PDF, so they do both themselves.
    """
    def wait_for_app():
        multiprocessing.parent_process().join()
        try:
            os.remove(temp_path)
        except OSError:
            pass
        os._exit(1)

    threading.Thread(target=wait_for_app, name="exit-with-app", daemon=True).start()


def _extract_pdf_pages_parallel(file_bytes: bytes, n_pages: int, workers: int) -> List[Dict[str, Any]]:
    # Several small ranges per worker balance pages of uneven cost (e.g. table-heavy chapters)
    batch = max(5, -(-n_pages // (workers * 4)))
    ranges = [(s, min(s + batch, n_pages)) for s in range(0, n_pages, batch)]
    t0 = time.perf_counter()
    # Workers read the PDF from one temporary file instead of receiving its bytes with
    # every page range
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(file_bytes)
    try:
        # "spawn", not Linux's default "fork": this runs in a request thread of a server
        # with torch and other threads running, and a forked child can deadlock on locks
        # it inherits from them. (Windows and macOS already spawn.)
        with ProcessPoolExecutor(
            max_workers=min(workers, len(ranges)), mp_context=multiprocessing.get_context("spawn"),
            initializer=_exit_with_app, initargs=(tmp.name,)
        ) as pool:
            futures = [pool.submit(_extract_pdf_page_range, tmp.name, s, e) for s, e in ranges]
            blocks: List[Dict[str, Any]] = []
            for f in futures:  # in page order
                blocks.extend(f.result())
    finally:
        try:
            os.remove(tmp.name)
        except OSError:
            pass
    logger.info(
        f"[TableLinearizer] Extracted {n_pages} PDF pages with {min(workers, len(ranges))} worker processes "
        f"in {time.perf_counter() - t0:.1f}s"
    )
    return blocks
