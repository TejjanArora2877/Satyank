import re
from collections import Counter
from typing import List, Dict, Any, Optional, Set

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

    # Running heads and feet (book title, chapter title, author, page number) are lines that
    # repeat at the top or bottom of many pages. Only looked for in documents this long.
    RUNNING_HEAD_MIN_PAGES = 10
    RUNNING_HEAD_MIN_REPEATS = 3
    RUNNING_HEAD_MAX_CHARS = 80
    # Pages under these running heads are bibliography or index, not teaching text. Compared
    # with spaces removed: tightly set heads read as "AuthorIndex".
    BACK_MATTER_HEADS = {"references", "bibliography", "index", "author index", "subject index"}
    _BACK_MATTER_SQUASHED = {h.replace(" ", "") for h in BACK_MATTER_HEADS}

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

    @staticmethod
    def _line_key(line: str) -> Optional[str]:
        """A page's edge line with page numbers ignored, or None if it is too long to be a running head."""
        line = (line or "").strip()
        if not line or len(line) > Preprocessor.RUNNING_HEAD_MAX_CHARS:
            return None
        return re.sub(r'\s+', ' ', re.sub(r'\d+', ' ', line)).strip().lower()

    @staticmethod
    def _repeated_keys(lines: List[str]) -> Set[str]:
        counts = Counter(k for k in map(Preprocessor._line_key, lines) if k is not None)
        return {k for k, n in counts.items() if n >= Preprocessor.RUNNING_HEAD_MIN_REPEATS}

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
        heads = cls._repeated_keys([p.get("head_line", "") for p in pages])
        feet = cls._repeated_keys([p.get("foot_line", "") for p in pages])
        # Back matter is recognised with spaces removed: "Author Index" and "AuthorIndex 745"
        # are the same running head printed differently
        squashed_heads = {h.replace(" ", "") for h in
                          cls._repeated_keys([(p.get("head_line") or "").replace(" ", "") for p in pages])}

        out = []
        for page in pages:
            head_key = cls._line_key(page.get("head_line", ""))
            # Only a repeated running head marks back matter: a single slide titled
            # "References" (reference variables) or "Index" (database indexes) is content
            squashed = head_key.replace(" ", "") if head_key is not None else None
            if squashed in squashed_heads and squashed in cls._BACK_MATTER_SQUASHED:
                continue
            text = page.get("text", "") or ""
            if head_key is not None and head_key in heads:
                text = re.sub(r'^\s*' + cls._words_pattern(page["head_line"]) + r'(?=\s|$)', '', text, count=1)
            foot_key = cls._line_key(page.get("foot_line", ""))
            if foot_key is not None and foot_key in feet:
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
