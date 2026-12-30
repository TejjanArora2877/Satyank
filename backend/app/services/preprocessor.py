import re
from collections import Counter
from typing import List, Dict, Any, Optional, Set, Tuple

class Preprocessor:
    # Patterns for PII detection
    EMAIL_PATTERN = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,7}\b')
    PHONE_PATTERN = re.compile(r'\b(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b')
    SSN_PATTERN = re.compile(r'\b\d{3}-\d{2}-\d{4}\b')
    STUDENT_ID_PATTERN = re.compile(r'\b(?:ID|Roll\s*(?:No|Number)|Student\s*ID)[:\s]+[A-Za-z0-9_-]{5,15}\b', re.IGNORECASE)
    # For student answers the ID itself must contain a digit, so subject prose such as
    # "the id uniquely identifies a row" is not taken for a student ID
    ANSWER_STUDENT_ID_PATTERN = re.compile(
        r'\b(?:ID|Roll\s*(?:No|Number)|Student\s*ID)[:\s]+(?=[A-Za-z_-]{0,14}\d)[A-Za-z0-9_-]{5,15}\b',
        re.IGNORECASE,
    )
    # Phone numbers in student answers. PHONE_PATTERN (still used for reference documents)
    # takes any 10-digit run, which in an answer is as likely a value being discussed
    # ("2^32 = 4294967296"). Here a digit run counts as a phone number only when written
    # with a + country code, in the (555) 123-4567 / 555-123-4567 / 555.123.4567 format,
    # or right after a word such as "phone" or "mobile".
    _ANSWER_DIGIT_RUN = re.compile(r'(?<![\w.+])\+?\(?\d[\d\s().-]{6,22}\d(?!\w)')
    _US_PHONE_FORMAT = re.compile(r'\(?\d{3}\)?[-.]\d{3}[-.]\d{4}|\(\d{3}\)\s?\d{3}[-.\s]\d{4}')
    _PHONE_CUE = re.compile(
        r'(?i)\b(?:phone|ph|mobile|mob|cell|tel|telephone|contact|whatsapp)\b[^\d\n]{0,15}$'
    )

    # Typographic ligatures some PDFs keep as single characters; BM25 and embeddings need letters
    LIGATURES = str.maketrans({"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi",
                               "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"})

    # Running heads and feet (book title, chapter title, author, page number): first or last lines
    # that repeat together with the page's own printed number, or word for word on most pages. A
    # line that only repeats on some pages may be a slide's title or a result ("Total = 12") and
    # stays: a leftover running head does less harm than lost teaching text. Only looked for in
    # documents this long.
    RUNNING_HEAD_MIN_PAGES = 10
    RUNNING_HEAD_MIN_REPEATS = 3
    RUNNING_HEAD_MAX_CHARS = 80
    PAGE_NUMBER_MIN_SHARE = 0.5
    UNNUMBERED_LINE_MIN_SHARE = 0.75
    _NUMBER = re.compile(r'(?<!\d)\d{1,5}(?!\d)')

    # Pages under these running heads are bibliography or index, not teaching text, if they also
    # read like it: a year for every few words, or a term followed by page numbers. Teaching pages
    # can carry the same names (C++ references, database indexes). Compared with spaces removed:
    # tightly set heads read as "AuthorIndex".
    BACK_MATTER_HEADS = {"references", "bibliography", "index", "author index", "subject index"}
    _BACK_MATTER_SQUASHED = {h.replace(" ", "") for h in BACK_MATTER_HEADS}
    BACK_MATTER_MIN_ENTRIES = 5
    BIBLIOGRAPHY_MAX_WORDS_PER_ENTRY = 60
    INDEX_MAX_WORDS_PER_ENTRY = 15
    INDEX_MAX_SHARE_AFTER = 0.05  # adverts or a back cover may follow the index
    REFERENCES_MIN_WORDS_ABOVE = 30
    _YEAR = re.compile(r'\b(?:1[5-9]|20)\d\d[a-z]?\b')
    _INDEX_ENTRY = re.compile(r'[^\W\d_][.)\]]{0,2},\s?\d+')

    @classmethod
    def redact_pii(cls, text: str) -> str:
        """Removes or pseudonymizes sensitive personal information (reference documents)."""
        text = cls.EMAIL_PATTERN.sub("[REDACTED_EMAIL]", text)
        text = cls.PHONE_PATTERN.sub("[REDACTED_PHONE]", text)
        text = cls.SSN_PATTERN.sub("[REDACTED_SSN]", text)
        text = cls.STUDENT_ID_PATTERN.sub("[REDACTED_STUDENT_ID]", text)
        return text

    @classmethod
    def redact_student_pii(cls, text: str) -> str:
        """
        Redacts emails, phone numbers, SSNs and student IDs / roll numbers in student-written
        text before it is stored or sent to the LLM. Grading itself reads the original text.
        Applying it twice gives the same result.
        """
        if not text:
            return text
        text = cls.EMAIL_PATTERN.sub("[REDACTED_EMAIL]", text)
        text = cls._redact_answer_phones(text)
        text = cls.SSN_PATTERN.sub("[REDACTED_SSN]", text)
        text = cls.ANSWER_STUDENT_ID_PATTERN.sub("[REDACTED_STUDENT_ID]", text)
        return text

    @classmethod
    def _redact_answer_phones(cls, text: str) -> str:
        def replace(m: "re.Match[str]") -> str:
            span = m.group(0)
            digits = sum(ch.isdigit() for ch in span)
            if span.startswith("+") and 8 <= digits <= 15:
                return "[REDACTED_PHONE]"
            if digits == 10 and cls._US_PHONE_FORMAT.fullmatch(span):
                return "[REDACTED_PHONE]"
            if 10 <= digits <= 13 and cls._PHONE_CUE.search(text[max(0, m.start() - 30):m.start()]):
                return "[REDACTED_PHONE]"
            return span
        return cls._ANSWER_DIGIT_RUN.sub(replace, text)

    @classmethod
    def normalize_text(cls, text: str) -> str:
        """Cleans, normalizes, and de-noises text extracted from documents."""
        if not text:
            return ""

        # Replace non-breaking spaces and other special spaces
        text = text.replace('\xa0', ' ').replace('\u200b', '')
        text = text.translate(cls.LIGATURES)

        # Fix hyphenation across line breaks: e.g. "clas- \nsification" -> "classification"
        text = re.sub(r'(\w+)-\s*\n\s*(\w+)', r'\1\2', text)

        # Replace solitary linebreaks inside paragraphs with a single space
        # but preserve genuine paragraph breaks (2 or more newlines)
        paragraphs = text.split('\n\n')
        cleaned_paragraphs = []
        for p in paragraphs:
            cleaned_p = re.sub(r'\s+', ' ', p).strip()
            if cleaned_p:
                cleaned_paragraphs.append(cleaned_p)

        return "\n\n".join(cleaned_paragraphs)

    @classmethod
    def _page_number_offset(cls, pages: List[Dict[str, Any]], edge: str) -> Optional[int]:
        """Printed page number minus PDF page number, if at least half of the pages print theirs in this edge line."""
        counts: Counter = Counter()
        for p in pages:
            numbers = cls._NUMBER.findall(f"{p.get('head_line') or ''} {p.get('foot_line') or ''}")
            counts.update({int(n) - p["page_number"] for n in numbers})
        if not counts:
            return None
        # One offset for the document, but it must show in this line: page numbers at the foot do
        # not make a page number of the title "Chapter 3" at the top of page 3
        offset = counts.most_common(1)[0][0]
        n = sum(p["page_number"] + offset in map(int, cls._NUMBER.findall(p.get(edge) or "")) for p in pages)
        return offset if n >= cls.PAGE_NUMBER_MIN_SHARE * len(pages) else None

    @classmethod
    def _edge_line_keys(cls, line: Optional[str], printed_number: Optional[int]) -> Set[Tuple[bool, str]]:
        """
        What a page's first or last line is compared by, ignoring spaces and case: (False, line)
        and, if it contains the page's printed number, (True, line without that number). Empty if
        the line is too long to be a running head.
        """
        line = (line or "").strip().lower()
        if not line or len(line) > cls.RUNNING_HEAD_MAX_CHARS:
            return set()
        keys = {(False, line)} | {(True, line[:m.start()] + line[m.end():])
                                  for m in cls._NUMBER.finditer(line) if int(m.group()) == printed_number}
        return {(numbered, re.sub(r'\s+', '', text)) for numbered, text in keys}

    @classmethod
    def _running_lines(cls, pages: List[Dict[str, Any]], edge: str) -> List[bool]:
        """For each page, whether its first (edge="head_line") or last ("foot_line") line is a running one."""
        offset = cls._page_number_offset(pages, edge)
        printed = [None if offset is None else p["page_number"] + offset for p in pages]
        page_keys = [cls._edge_line_keys(p.get(edge), n) for p, n in zip(pages, printed)]
        counts = Counter(k for keys in page_keys for k in keys)
        most_pages = cls.UNNUMBERED_LINE_MIN_SHARE * len(pages)
        running = {k for k, n in counts.items() if n >= (cls.RUNNING_HEAD_MIN_REPEATS if k[0] else most_pages)}

        result, seen = [], set()
        for number, keys in zip(printed, page_keys):
            # A line without a page number stays on its first page: it may be the document's title.
            # So does the first line of page 1: "1 Sorting" is the title of chapter 1
            is_title = edge == "head_line" and number == 1
            result.append(not is_title and any(k in running and (k[0] or k in seen) for k in keys))
            seen |= keys
        return result

    @classmethod
    def _reads_as_back_matter(cls, name: str, text: str) -> bool:
        if name.endswith("index"):
            entry, max_words = cls._INDEX_ENTRY, cls.INDEX_MAX_WORDS_PER_ENTRY
        else:
            entry, max_words = cls._YEAR, cls.BIBLIOGRAPHY_MAX_WORDS_PER_ENTRY
        entries = len(entry.findall(text))
        return entries >= cls.BACK_MATTER_MIN_ENTRIES and len(text.split()) <= max_words * entries

    @classmethod
    def _holds_teaching_text(cls, names: List[str], i: int, text: str) -> bool:
        """
        For a page that reads as back matter: an "index" with more than a few other pages after it
        (sample records read like index entries), or the page where a list of references starts
        below other text.
        """
        name = names[i]
        if name.endswith("index"):
            return sum(n not in cls._BACK_MATTER_SQUASHED for n in names[i + 1:]) > cls.INDEX_MAX_SHARE_AFTER * len(names)
        if i > 0 and names[i - 1] == name:
            return False
        above = [text[:m.start()] for m in re.finditer(rf'\b(?:{name.capitalize()}|{name.upper()})\b', text)]
        return any(len(t.split()) > cls.REFERENCES_MIN_WORDS_ABOVE and not cls._reads_as_back_matter(name, t) for t in above)

    @staticmethod
    def _words_pattern(line: str) -> str:
        return r'\s+'.join(re.escape(w) for w in line.split())

    @classmethod
    def strip_running_heads(cls, pages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        For PDF documents of RUNNING_HEAD_MIN_PAGES or more pages (pages carrying head_line /
        foot_line from extraction): removes running heads and feet from each page's text and
        drops back-matter pages (references, bibliography, index). A head is removed only where
        the page text starts with that page's own first line, a foot only where it ends with its
        last line. Returns new page dicts; the input is not changed.
        """
        if len(pages) < cls.RUNNING_HEAD_MIN_PAGES or not any("head_line" in p for p in pages):
            return pages
        # Without digits and spaces: "Author Index" and "AuthorIndex 745" are the same running head
        names = [re.sub(r'[\d\s]+', '', p.get("head_line") or "").lower() for p in pages]
        name_counts = Counter(names)

        out = []
        for i, (page, name, head_runs, foot_runs) in enumerate(zip(
            pages, names, cls._running_lines(pages, "head_line"), cls._running_lines(pages, "foot_line")
        )):
            text = page.get("text") or ""
            # One slide titled "Index" is content, so the name must repeat like a running head
            if (name in cls._BACK_MATTER_SQUASHED and name_counts[name] >= cls.RUNNING_HEAD_MIN_REPEATS
                    and cls._reads_as_back_matter(name, text) and not cls._holds_teaching_text(names, i, text)):
                continue
            if head_runs:
                text = re.sub(r'^\s*' + cls._words_pattern(page["head_line"]) + r'(?=\s|$)', '', text, count=1)
            if foot_runs:
                text = re.sub(r'(?:(?<=\s)|^)' + cls._words_pattern(page["foot_line"]) + r'\s*$', '', text, count=1)
            out.append({**page, "text": text.strip()})
        return out

    @classmethod
    def elc_chunk_document(cls, pages: List[Dict[str, Any]], target_chunk_words: int = 150) -> List[Dict[str, Any]]:
        """
        ELC (Epistemic Logical Chunking):
        Extracts rule-based epistemic units that represent complete propositions.
        Preserves page boundaries and sentence integrity.
        """
        chunks = []
        chunk_idx = 0

        for page_data in cls.strip_running_heads(pages):
            page_num = page_data.get("page_number")
            raw_text = page_data.get("text", "")

            clean_text = cls.normalize_text(cls.redact_pii(raw_text))
            if not clean_text:
                continue

            # Split into sentences using punctuation boundaries
            # Handles abbreviations and decimal numbers reasonably
            sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z0-9])', clean_text)
            sentences = [s.strip() for s in sentences if len(s.strip()) > 5]

            if not sentences:
                continue

            current_chunk_sentences = []
            current_word_count = 0

            for sent in sentences:
                sent_words = len(sent.split())

                # If adding this sentence exceeds target size and we already have content, yield chunk
                if current_word_count + sent_words > target_chunk_words and current_chunk_sentences:
                    chunk_text = " ".join(current_chunk_sentences)
                    chunks.append({
                        "chunk_index": chunk_idx,
                        "page_number": page_num,
                        "text": chunk_text,
                        "char_count": len(chunk_text),
                        "word_count": current_word_count
                    })
                    chunk_idx += 1
                    current_chunk_sentences = [sent]
                    current_word_count = sent_words
                else:
                    current_chunk_sentences.append(sent)
                    current_word_count += sent_words

            # Add any trailing sentences as final chunk for this page
            if current_chunk_sentences:
                chunk_text = " ".join(current_chunk_sentences)
                chunks.append({
                    "chunk_index": chunk_idx,
                    "page_number": page_num,
                    "text": chunk_text,
                    "char_count": len(chunk_text),
                    "word_count": current_word_count
                })
                chunk_idx += 1

        return chunks
