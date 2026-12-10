import re
from typing import List, Dict, Any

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
    def elc_chunk_document(cls, pages: List[Dict[str, Any]], target_chunk_words: int = 150) -> List[Dict[str, Any]]:
        """
        ELC (Epistemic Logical Chunking):
        Extracts rule-based epistemic units that represent complete propositions.
        Preserves page boundaries and sentence integrity.
        """
        chunks = []
        chunk_idx = 0

        for page_data in pages:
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
