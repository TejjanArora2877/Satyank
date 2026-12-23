import os
import re
import json
import logging
from typing import List, Dict, Any, Iterable, Iterator, Optional, Tuple
import httpx

from backend.app.config import settings
from backend.app.services.table_linearizer import TableLinearizer

logger = logging.getLogger(__name__)


class AssessmentDocumentParser:
    """
    Parses instructor question papers, marking schemes, and rubric documents
    (.pdf, .docx, .txt, .md) to extract structured assessment questions,
    model answers, and rubric criteria for UI auto-fill.
    """

    CRITERION_NAME_PATTERN = re.compile(
        r'(?i)\b(criterion|criteria|component|area|aspect|topic|title|name)\b'
    )
    CRITERION_DESC_PATTERN = re.compile(
        r'(?i)\b(description|expected|requirement|details?|explanation|definition|concept|descriptors?|guidelines?|key\s+points|to\s+cover|indicators?)\b'
    )
    CRITERION_MARKS_PATTERN = re.compile(
        r'(?i)\b(marks?|points?|pts|score|weight|weightage|max(?:imum)?(?:\s*marks?)?|total)\b'
    )

    QUESTION_HEADER_PATTERN = re.compile(
        r'(?i)^\s*(?:question|ques|q|problem|part)\s*[\.\:\-\)]*\s*(\d+|[a-zA-Z])\b(?:\s*[:.\-\)]\s*(.*))?$'
    )
    # "Question: Define TCP." / "Q - Define TCP." (no number or letter label). A dash needs a space after it,
    # so a term such as "Q-learning" does not start a question.
    UNNUMBERED_QUESTION_PATTERN = re.compile(
        r'(?i)^\s*(?:question|ques|q)\s*(?:[:.)]\s*|[-–—]\s+)(?!\d+\b)(?![a-zA-Z]\s*[:.\-)])(\S.*)$'
    )
    MARKS_NOTE_PATTERN = re.compile(r'(?i)[\(\[]?\s*\b\d+(?:\.\d+)?\s*(?:marks?|pts?|points?)\b\s*[\)\]]?')
    # "1. Define TCP." / "2) Explain ..." - a bare number followed by a question word
    NUMBERED_QUESTION_PATTERN = re.compile(
        r'(?i)^\s*(\d+)\s*[.)]\s+((?:what|why|how|when|where|which|who|explain|define|describe|compare|contrast|'
        r'list|discuss|state|distinguish|differentiate|write|give|name|outline|evaluate|analy[sz]e|justify|'
        r'illustrate|identify|calculate|derive|prove|show|summari[sz]e)\b.*)$'
    )
    # After a section name: the question it belongs to ("Model Answer 1:", "Rubric for Question 1:"), a bracketed
    # note ("(5 marks)"), then a colon, a dash or the end of the line
    # ("Answer 2-3 of the following" is no header, so a dash right after the number takes no digit after it)
    _SECTION_HEADER_END = (
        r'(?:\s*(?:\b(?:for|to|of)\s+)?(?:\b(?:question|ques|q)\s*(?:no\b\.?\s*)?)?(?P<num>\d+)(?!\d|[-–—]\d))?'
        r'\s*(?:\([^)]*\)\s*)?(?:[:\-–—]\s*(?P<rest>.*)|$)'
    )
    MODEL_ANSWER_PATTERN = re.compile(
        # The separator or line end is required, so "Answer the following ..." or "Answers will vary." are
        # not section headers.
        r'(?i)^\s*(?:model\s+answer|authoritative\s+answer|expected\s+answer|sample\s+answer|answer\s+key|solution|answer)'
        + _SECTION_HEADER_END
    )
    RUBRIC_HEADER_PATTERN = re.compile(
        r'(?i)^\s*(?:rubric|grading\s+criteria|marking\s+criteria|evaluation\s+criteria|marking\s+scheme|criteria)'
        + _SECTION_HEADER_END
    )
    # "- Name (2 marks): description". The separator is a colon or dash after the marks, a colon, or a dash with
    # a space after it, so a hyphenated name ("Cross-validation", "Pre- and post-conditions") stays whole; a
    # marks-only bullet ("- Accuracy (2 marks)") needs none.
    BULLET_CRITERION_PATTERN = re.compile(
        r'(?i)^\s*(?:[-*•]|\d+[\.)])\s*(.+?)'
        r'(?:\s*[\(\[]\s*(\d+(?:\.\d+)?)\s*(?:marks?|pts?|points?)\s*[\)\]]\s*[:\-–—]\s*'
        r'|\s*:\s*|\s+[-–—]\s+|(?<=\w)[-–—]\s+(?!(?:and|or|to)\b))(.*)$'
    )
    BULLET_MARKS_ONLY_PATTERN = re.compile(
        r'(?i)^\s*(?:[-*•]|\d+[\.)])\s*(.+?)\s*[\(\[]\s*(\d+(?:\.\d+)?)\s*(?:marks?|pts?|points?)\s*[\)\]]\s*$'
    )
    TRAILING_MARKS_PATTERN = re.compile(
        r'(?i)\s*[\(\[]\s*(\d+(?:\.\d+)?)\s*(?:marks?|pts?|points?)\s*[\)\]]\s*\.?\s*$'
    )
    TITLE_PREFIX_PATTERN = re.compile(
        r'^(?:assessment\s+title|exam\s+title|course\s+title|title|subject|paper)\s*[:\-]\s*(.*)$',
        re.IGNORECASE
    )

    @staticmethod
    def _strip_continuation_header(line: str) -> str:
        """Removes a leading "Question 2 (continued):" / "Model Answer (cont.)" header from a line and returns
        the rest; a line where the marker does not follow such a header is returned unchanged. Written
        without nested optional whitespace so long runs of spaces cannot cause regex backtracking."""
        m = re.search(r'(?i)\(?\s*\b(?:continued|cont\.?|contd\.?)(?:\s*\))?', line)
        if not m:
            return line.strip()
        prefix = line[:m.start()].strip()
        header_like = AssessmentDocumentParser.CONTINUATION_HEADER_PATTERN.fullmatch(prefix)
        if not header_like:
            return line.strip()
        return line[m.end():].lstrip(" \t:.-)").strip()

    CONTINUATION_HEADER_PATTERN = re.compile(
        r'(?i)(?:(?:question|ques|q|problem|part|model\s+answer|answer|rubric)\b)?[\d.:\-) ]*'
    )

    @classmethod
    def _is_continuation_line(cls, line: str) -> bool:
        """True for "(continued)" / "(cont.)" markers, a header followed by the marker ("Question 2 continued:"),
        or a marker that ends a line holding only a header ("Question 2 - continued", "Continued."). A sentence
        that ends in the word ("Explain why the war continued.") or uses it ("Why has inflation continued to
        rise?") is ordinary text."""
        if re.search(r'(?i)\(\s*(?:continued|cont\.?|contd\.?)\s*\)', line):
            return True
        if re.match(r'(?i)^\s*(?:question|ques|q|problem|part|model\s+answer|answer|rubric)\b[\s\d.:\-)]*(?:continued|cont\.?|contd\.?)\b', line):
            return True
        m_tail = re.search(r'(?i)\b(?:continued|cont\.|contd\.?)\s*[:.\-)]*\s*$', line)
        return bool(m_tail) and bool(cls.CONTINUATION_HEADER_PATTERN.fullmatch(line[:m_tail.start()].strip()))

    @classmethod
    def _parse_bullet_criterion(cls, line: str) -> Optional[Dict[str, Any]]:
        """A criterion from a rubric bullet line, or None. Marks can be given after the name or at the end
        of the description; without any, the criterion is worth 5 marks."""
        m = cls.BULLET_CRITERION_PATTERN.match(line)
        if m:
            name, marks, desc = m.group(1).strip(), m.group(2), (m.group(3) or "").strip()
        else:
            m = cls.BULLET_MARKS_ONLY_PATTERN.match(line)
            if not m:
                return None
            name, marks, desc = m.group(1).strip(), m.group(2), ""
        if marks is None:
            m_tail = cls.TRAILING_MARKS_PATTERN.search(desc)
            if m_tail:
                marks = m_tail.group(1)
                desc = desc[:m_tail.start()].strip()
        return {"name": name, "description": desc or name, "max_marks": float(marks) if marks else 5.0}

    @classmethod
    def _match_question_header(
        cls,
        line: str,
        questions: List[Dict[str, Any]],
        curr_q: Optional[Dict[str, Any]],
        allow_bare_numbers: bool = True,
        following: Iterable[str] = (),
    ) -> Optional[Tuple[str, str, str]]:
        """Returns (identifier, trailing text, keyword) when the line starts a question, else None.
        Besides "Question 2:"/"Q2." it accepts unnumbered "Question:"/"Q:" headings and, in a paper without
        any of those (allow_bare_numbers), "N." headings that begin with a question word, carry the next
        number and are neither rubric bullets nor the next step of a numbered list in a model answer.
        following gives the lines after this one, up to the next rubric table."""
        m_q = cls.QUESTION_HEADER_PATTERN.match(line)
        if m_q:
            kw_match = re.match(r'(?i)^\s*(question|ques|q|problem|part)\b', line)
            return (m_q.group(1).strip(), (m_q.group(2) or "").strip(), kw_match.group(1).lower() if kw_match else "")

        next_num = (questions[-1].get("doc_num") or len(questions)) + 1 if questions else 1
        m_uq = cls.UNNUMBERED_QUESTION_PATTERN.match(line)
        if m_uq:
            return (str(next_num), m_uq.group(1).strip(), "question")

        m_nq = cls.NUMBERED_QUESTION_PATTERN.match(line) if allow_bare_numbers else None
        if m_nq and int(m_nq.group(1)) == next_num:
            section = curr_q.get("active_section") if curr_q else None
            if section == "rubric" and cls._parse_bullet_criterion(line):
                return None
            if (section == "model_answer" and curr_q.get("last_step") == next_num - 1
                    and not cls._gets_own_answer(next_num, following)):
                return None
            return (m_nq.group(1), m_nq.group(2).strip(), "question")
        return None

    @classmethod
    def _gets_own_answer(cls, number: int, following: Iterable[str]) -> bool:
        """True when a model answer comes next, so that the line numbered `number` is the question it answers. A
        rubric, or a question with the same or a lower number, comes first when the line is a step of a list."""
        for line in following:
            m = re.match(r'\s*(\d{1,3})\s*[.)]\s', line)
            if (m and int(m.group(1)) <= number) or cls.RUBRIC_HEADER_PATTERN.match(line):
                return False
            if cls.MODEL_ANSWER_PATTERN.match(line):
                return True
        return False

    @staticmethod
    def _lines_after(blocks: List[Dict[str, Any]], block_no: int, line_no: int) -> Iterator[str]:
        """The text lines after line line_no of a block, through the next blocks and up to the next rubric table."""
        for i in range(block_no, len(blocks)):
            if blocks[i].get("type") == "table":
                if TableLinearizer.is_rubric_table(blocks[i].get("headers", [])):
                    return
            else:
                yield from (blocks[i].get("text") or "").splitlines()[line_no if i == block_no else 0:]

    @classmethod
    def _add_question_text(cls, question: Dict[str, Any], text: str) -> None:
        """Adds text from a question's header line, which can go on to its model answer ("... Model Answer: ...")."""
        ma_match = re.search(
            r'(?i)\b(?:Model\s+Answer|Authoritative\s+Answer|Expected\s+Answer|Sample\s+Answer|Answer\s+Key)\s*[:\-]\s*(.*)$',
            text
        )
        q_part = text[:ma_match.start()].strip() if ma_match else text
        if q_part:
            question["question_text_parts"].append(q_part)
        if ma_match:
            question["active_section"] = "model_answer"
            if ma_match.group(1).strip():
                question["model_answer_parts"].append(ma_match.group(1).strip())

    @classmethod
    def _awaits_question_text(cls, question: Optional[Dict[str, Any]]) -> bool:
        """True right after a header such as "Question 1" or "Question 1: (5 marks)", before any question text."""
        return (question is not None and question["active_section"] == "question" and not question["criteria"]
                and not cls.MARKS_NOTE_PATTERN.sub("", " ".join(question["question_text_parts"])).strip())

    @staticmethod
    def _section_owner(
        header: "re.Match[str]", section_key: str, questions: List[Dict[str, Any]], curr_q: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """The question a "Model Answer 2:" / "Rubric for Question 2:" header names, when it has no such section
        yet; otherwise the current question."""
        if header.group("num"):
            for q in questions:
                if q.get("doc_num") == int(header.group("num")) and not q[section_key]:
                    return q
        return curr_q

    QUESTION_COLUMN_PATTERN = re.compile(r'(?i)^(?:question|ques|q)s?\b\.?\s*(?:no\b\.?|number|num\b\.?|#)?$')
    # "Q1", "Question 2:", "Q1a - " at the start of a rubric row's name
    ROW_QUESTION_PATTERN = re.compile(r'(?i)^\s*(?:question|ques|q)\s*[.\-]?\s*(\d{1,3})(?:\([a-z]\)|[a-z])?(?:\s*[:.)\-–—]+\s*|\s+|$)')
    # "8", "5 marks", "40%", "0-5", "/10": a cell with marks and nothing else
    NUMERIC_CELL_PATTERN = re.compile(r'(?i)^[\W\d]*\d[\W\d]*(?:(?:marks?|points?|pts?|max|each|total)\b[\W\d]*)*$')
    LEVEL_HEADER_PATTERN = re.compile(r'(?i)(\d+(?:\.\d+)?)\s*(?:marks?|points?|pts?)\b')

    @classmethod
    def _rubric_level_columns(cls, headers: List[str], rows: List[List[str]]) -> Dict[int, float]:
        """Columns of a level-based rubric ("Excellent (4 points)" | "Good (2 points)") -> points. Their cells
        describe the level; a column that holds numbers is a marks column whatever its title."""
        levels: Dict[int, float] = {}
        for idx, header in enumerate(headers):
            m = cls.LEVEL_HEADER_PATTERN.search(header)
            if not m:
                continue
            label = re.sub(r'[\W\d_]+', ' ', header[:m.start()] + " " + header[m.end():]).strip()
            if any(p.search(label) for p in (cls.CRITERION_NAME_PATTERN, cls.CRITERION_DESC_PATTERN, cls.CRITERION_MARKS_PATTERN)):
                continue
            cells = [r[idx] for r in rows if idx < len(r) and (r[idx] or "").strip()]
            if cells and not any(cls.NUMERIC_CELL_PATTERN.match(c) for c in cells):
                levels[idx] = float(m.group(1))
        return levels

    @classmethod
    def _parse_rubric_table(cls, headers: List[str], rows: List[List[str]]) -> List[Dict[str, Any]]:
        """
        Extracts structured criteria from a rubric table:
        [{"name": ..., "description": ..., "max_marks": ...}]
        A row that says which question it is for ("Q1 Accuracy", or a "Question" column) also gets "question_ref".
        """
        extracted_criteria: List[Dict[str, Any]] = []
        if not headers or not rows:
            return extracted_criteria

        headers = [(h or "").strip() for h in headers]
        # What stands outside the brackets says what a column is: "Criteria (20 marks)" holds criteria
        titles = [re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', h).strip() or h for h in headers]
        columns = range(len(headers))

        question_refs = cls._question_column_refs(headers, rows)
        levels = cls._rubric_level_columns(headers, rows)
        top_level = max(levels, key=lambda i: (levels[i], -i)) if levels else None

        def is_marks_column(i: int) -> bool:
            if i in levels or cls.CRITERION_DESC_PATTERN.search(titles[i]):
                return False
            return bool(cls.CRITERION_MARKS_PATTERN.search(titles[i])) or (
                bool(cls.CRITERION_MARKS_PATTERN.search(headers[i])) and not cls.CRITERION_NAME_PATTERN.search(titles[i]))

        # Several marks-like columns ("Weight (%) | Marks", "Points Possible | Points Earned"): use one that holds
        # numbers, preferring marks/points over a weight or percentage, and maximum/possible over earned/obtained.
        def _marks_rank(idx: int) -> Tuple[bool, int, int, int, int]:
            header = headers[idx].lower()
            numeric_rows = sum(1 for r in rows if idx < len(r) and re.search(r'\d', r[idx] or ""))
            if re.search(r'weight|%|percent', header):
                kind = 0
            else:
                kind = 2 if re.search(r'\b(?:marks?|points?|pts|score)\b', titles[idx].lower()) else 1
            preference = (1 if re.search(r'possible|max|available|allocated|out\s+of|total', header) else 0) \
                - (1 if re.search(r'earned|obtained|awarded|scored|achieved|actual|student', header) else 0)
            return (numeric_rows > 0, kind, preference, numeric_rows, -idx)

        marks_candidates = [i for i in columns if is_marks_column(i)]
        marks_idx: Optional[int] = max(marks_candidates, key=_marks_rank) if marks_candidates else None

        # Columns that can hold a name or a description: not marks, question numbers or row numbers
        def holds_numbers(i: int) -> bool:
            cells = [r[i] for r in rows if i < len(r) and (r[i] or "").strip()]
            return bool(cells) and all(cls.NUMERIC_CELL_PATTERN.match(c) for c in cells)

        text_columns = [i for i in columns if i not in marks_candidates and i not in levels
                        and not (question_refs and cls.QUESTION_COLUMN_PATTERN.match(headers[i])) and not holds_numbers(i)]
        named = [i for i in text_columns if cls.CRITERION_NAME_PATTERN.search(titles[i])]
        # "Topic/Concept" is a name column although "concept" can also title a description
        described = [i for i in text_columns if i not in named and cls.CRITERION_DESC_PATTERN.search(titles[i])]
        desc_idx: Optional[int] = min(described, key=lambda i: ("descri" not in titles[i].lower(), i)) if described else None
        name_idx = next((i for i in named + text_columns if i != desc_idx), desc_idx if desc_idx is not None else 0)
        if desc_idx is None:
            # Never default the description to a marks column; fall back to the name when no other column exists.
            desc_idx = top_level if top_level is not None else next((i for i in text_columns if i != name_idx), name_idx)

        for r_idx, row in enumerate(rows):
            if not row:
                continue
            name_val = row[name_idx].strip() if name_idx < len(row) else ""
            desc_val = row[desc_idx].strip() if desc_idx < len(row) else ""

            # Check if row has a parseable numeric marks value (> 0)
            parsed_marks: Optional[float] = None
            if marks_idx is not None and marks_idx < len(row):
                m = re.search(r'(\d+(?:\.\d+)?)', row[marks_idx])
                if m:
                    try:
                        val = float(m.group(1))
                        if val > 0:
                            parsed_marks = val
                    except ValueError:
                        parsed_marks = None
            elif marks_idx is None and top_level is not None and name_val:
                parsed_marks = levels[top_level]

            if parsed_marks is not None:
                if not name_val and not desc_val:
                    continue
                if not name_val:
                    name_val = f"Criterion {len(extracted_criteria) + 1}"
                if not desc_val:
                    desc_val = name_val

                extracted_criteria.append({
                    "name": name_val,
                    "description": desc_val,
                    "max_marks": parsed_marks
                })
            else:
                # Row lacks valid numeric marks
                # If a previous criterion exists in this table, append non-empty text to its description
                non_empty_parts = [
                    row[c].strip() for c in range(len(row))
                    if c != marks_idx and row[c].strip()
                ]
                row_text = " ".join(non_empty_parts).strip()
                if extracted_criteria and row_text:
                    extracted_criteria[-1]["description"] = (
                        extracted_criteria[-1]["description"] + " " + row_text
                    ).strip()
                elif not extracted_criteria and (name_val or desc_val):
                    name = name_val or "Criterion 1"
                    desc = desc_val or name
                    extracted_criteria.append({
                        "name": name,
                        "description": desc,
                        "max_marks": 5.0
                    })
                else:
                    continue
            if extracted_criteria and "question_ref" not in extracted_criteria[-1]:
                m_ref = cls.ROW_QUESTION_PATTERN.match(extracted_criteria[-1]["name"])
                ref = question_refs.get(r_idx) or (int(m_ref.group(1)) if m_ref else None)
                if ref is not None:
                    extracted_criteria[-1]["question_ref"] = ref

        return extracted_criteria

    @classmethod
    def _question_column_refs(cls, headers: List[str], rows: List[List[str]]) -> Dict[int, int]:
        """Row index -> question number from a "Question" / "Q. No." column. An empty cell repeats the one above."""
        idx = next((i for i, h in enumerate(headers) if cls.QUESTION_COLUMN_PATTERN.match(h)), None)
        refs: Dict[int, int] = {}
        current: Optional[int] = None
        for r_idx, row in enumerate(rows if idx is not None else []):
            cell = (row[idx] or "").strip() if idx < len(row) else ""
            if cell:
                m = re.match(r'(?i)^(?:question|ques|q)?\s*[.\-]?\s*(\d{1,3})\b', cell)
                current = int(m.group(1)) if m else None
            if current is not None:
                refs[r_idx] = current
        return refs

    @staticmethod
    def _questions_named_by_rows(
        criteria: List[Dict[str, Any]], questions: List[Dict[str, Any]]
    ) -> Optional[List[Dict[str, Any]]]:
        """The question each rubric row names, or None unless every row names one of the paper's questions."""
        by_number = {q["doc_num"]: q for q in questions if q.get("doc_num") is not None}
        targets = [by_number.get(c.get("question_ref")) for c in criteria]
        return targets if targets and all(t is not None for t in targets) else None

    # Words that rubric rows share whatever their subject
    _RUBRIC_STOPWORDS = frozenset(
        "the and for with that this from are was one two its how why what when which not any all use uses used using "
        "define defines explain explains describe describes state states mention mentions give gives list lists say says "
        "show shows identify identifies compare compares discuss discusses include includes example examples answer "
        "question correct correctly clear clearly mark marks point points".split())

    @classmethod
    def _questions_matching_rows(
        cls, owner: Dict[str, Any], criteria: List[Dict[str, Any]], questions: List[Dict[str, Any]]
    ) -> Optional[List[Dict[str, Any]]]:
        """
        Splits a rubric at the end of a paper whose rows do not name their questions, by the words each row shares
        with only one question or its model answer. Returns None, which leaves the table with the last question,
        unless every question gets a row of its own and the rows follow the order of the questions.
        """
        if len(questions) < 2 or owner is not questions[-1] or len(criteria) <= len(questions):
            return None
        if any(q["criteria"] for q in questions[:-1]):
            return None

        def words(text: str) -> set:
            return {re.sub(r'(?:es|s)$', '', w) for w in re.findall(r'[a-z]{3,}', text.lower())
                    if w not in cls._RUBRIC_STOPWORDS}

        question_words = [words(" ".join(q["question_text_parts"] + q["model_answer_parts"])) for q in questions]
        own_words = [w - set().union(*(o for o in question_words if o is not w)) for w in question_words]
        order: List[int] = []
        evidence = set()
        for c in criteria:
            row_words = words(f'{c["name"]} {c["description"]}')
            hits = [len(row_words & own) for own in own_words]
            best = max(range(len(hits)), key=hits.__getitem__)
            if hits[best] and hits.count(hits[best]) == 1:
                evidence.add(best)
                order.append(best)
            elif order:
                order.append(order[-1])
            else:
                return None
        if len(evidence) < len(questions) or order != sorted(order):
            return None
        return [questions[i] for i in order]

    @classmethod
    def _move_rubric_rows(cls, criteria: List[Dict[str, Any]], targets: List[Dict[str, Any]]) -> None:
        """Gives each rubric row to its question, without the "Q1" prefix that named it."""
        for crit, target in zip(criteria, targets):
            crit["name"] = cls.ROW_QUESTION_PATTERN.sub("", crit["name"]).strip() or crit["name"]
            target["criteria"].append(crit)
            target["has_real_criteria"] = True

    @classmethod
    def detect_rubric_tables(cls, tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Detects tables whose headers qualify as a rubric table and returns their criteria.
        """
        all_criteria: List[Dict[str, Any]] = []
        for tbl in tables:
            headers = tbl.get("headers", [])
            rows = tbl.get("rows", [])
            if TableLinearizer.is_rubric_table(headers):
                all_criteria.extend(cls._parse_rubric_table(headers, rows))
        return all_criteria

    @classmethod
    def _start_new_question(cls, questions: List[Dict[str, Any]]) -> Dict[str, Any]:
        q_obj = {
            "question_order": len(questions) + 1,
            "question_text_parts": [],
            "model_answer_parts": [],
            "criteria": [],
            "has_real_criteria": False,
            "active_section": "question"
        }
        questions.append(q_obj)
        return q_obj

    @classmethod
    def _parse_blocks_deterministically(
        cls,
        blocks: List[Dict[str, Any]],
        filename: str
    ) -> Dict[str, Any]:
        """
        Deterministically groups ordered blocks into questions Q1..Qn, routes
        non-rubric tables (linearized) to model_answer or question_text, and parses
        rubric tables directly into criteria.
        """
        base_name = os.path.splitext(os.path.basename(filename or ""))[0]
        default_title = re.sub(r'[_ -]+', ' ', base_name).strip() or "Assessment"
        title = default_title

        # Check if the document contains any explicit question headers (Q1, Question 1, etc.)
        header_lines = [
            l.strip() for b in blocks if b.get("type") == "text" for l in b.get("text", "").splitlines()
            if cls.QUESTION_HEADER_PATTERN.match(l.strip()) or cls.UNNUMBERED_QUESTION_PATTERN.match(l.strip())
        ]
        has_explicit_questions = bool(header_lines)
        # "1. ..." lines are questions only when nothing else marks them ("Part A" headers group questions);
        # otherwise they are instructions, steps or sub-parts
        allow_bare_numbers = all(re.match(r'(?i)part\b', l) for l in header_lines)

        questions: List[Dict[str, Any]] = []
        curr_q: Optional[Dict[str, Any]] = None
        unassigned_rubric_tables: List[List[Dict[str, Any]]] = []
        owned_rubric_tables: List[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = []
        master_candidate: Optional[Dict[str, Any]] = None
        title_found = False

        for block_no, block in enumerate(blocks):
            b_type = block.get("type")

            if b_type == "table":
                headers = block.get("headers", [])
                rows = block.get("rows", [])

                if TableLinearizer.is_rubric_table(headers):
                    tbl_criteria = cls._parse_rubric_table(headers, rows)
                    all_empty = all(not q.get("has_real_criteria", False) for q in questions)
                    if curr_q:
                        # The table belongs to the question it appears under. If it has exactly one row per
                        # question and no earlier question has criteria, it may be a master rubric for the
                        # whole paper: that is decided at the end, once it is known no question follows it.
                        if all_empty and len(questions) > 1 and len(tbl_criteria) == len(questions):
                            master_candidate = {"criteria": tbl_criteria, "owner": curr_q, "n_questions": len(questions)}
                        curr_q["criteria"].extend(tbl_criteria)
                        curr_q["has_real_criteria"] = True
                        curr_q["active_section"] = "rubric"
                        owned_rubric_tables.append((curr_q, tbl_criteria))
                    else:
                        unassigned_rubric_tables.append(tbl_criteria)
                else:
                    # Non-rubric comparison or data table: linearize and append to active subsection
                    linearized = TableLinearizer.linearize_table(headers, rows)
                    if not curr_q and not has_explicit_questions:
                        curr_q = cls._start_new_question(questions)
                    if curr_q:
                        if curr_q["active_section"] == "model_answer":
                            curr_q["model_answer_parts"].append(linearized)
                        else:
                            curr_q["question_text_parts"].append(linearized)

            elif b_type == "text":
                text_content = block.get("text", "")
                if not text_content:
                    continue

                lines = text_content.splitlines()
                for line_no, line in enumerate(lines, 1):
                    stripped = line.strip()
                    if not stripped:
                        continue

                    # Ignore standalone page numbers: "Page 2", "Page 2 of 5", "2", "- 2 -"
                    if re.match(r'^(?:page\s*\d+(?:\s*(?:of|/)\s*\d+)?|\d+|-+\s*\d+\s*-+|page\s*[-–—]\s*\d+)$', stripped, re.IGNORECASE):
                        continue

                    # Check for explicit Title prefix
                    m_title = cls.TITLE_PREFIX_PATTERN.match(stripped)
                    if m_title:
                        title = re.sub(
                            r'^(?:assessment\s+title|exam\s+title|course\s+title|title|subject|paper)\s*[:\-]\s*',
                            '',
                            stripped,
                            flags=re.IGNORECASE
                        ).strip()
                        title_found = True
                        continue

                    # Check for explicit continuation markers (e.g. "Question 2 (Continued)", "Model Answer (cont.)")
                    is_continuation = cls._is_continuation_line(stripped)
                    if is_continuation:
                        if curr_q:
                            if re.search(r'\b(?:model\s+answer|answer)\b', stripped, re.IGNORECASE):
                                curr_q["active_section"] = "model_answer"
                        clean_trailing = cls._strip_continuation_header(stripped)
                        if clean_trailing and curr_q:
                            if curr_q["active_section"] == "model_answer":
                                curr_q["model_answer_parts"].append(clean_trailing)
                            elif curr_q["active_section"] == "rubric":
                                if curr_q["criteria"]:
                                    curr_q["criteria"][-1]["description"] += " " + clean_trailing
                            else:
                                curr_q["question_text_parts"].append(clean_trailing)
                        continue

                    # Check for Question Header
                    m_label = cls.UNNUMBERED_QUESTION_PATTERN.match(stripped)
                    if m_label and cls._awaits_question_text(curr_q):
                        # "Question 1" on one line, "Question: Define TCP." on the next
                        cls._add_question_text(curr_q, m_label.group(1).strip())
                        continue

                    header = cls._match_question_header(stripped, questions, curr_q, allow_bare_numbers,
                                                        cls._lines_after(blocks, block_no, line_no))
                    if header:
                        raw_ident, trailing, cand_kw = header

                        should_start_new_q = False
                        if not questions:
                            should_start_new_q = True
                        else:
                            last_q = questions[-1]
                            last_num = last_q.get("doc_num")
                            last_kw = last_q.get("doc_kw", "question")

                            if raw_ident.isdigit():
                                cand_num = int(raw_ident)
                                if last_num is not None:
                                    if cand_num == last_num:
                                        # Repeated header for current question across page breaks
                                        if trailing:
                                            if curr_q and curr_q["active_section"] == "model_answer":
                                                curr_q["model_answer_parts"].append(trailing)
                                            elif curr_q:
                                                curr_q["question_text_parts"].append(trailing)
                                        continue
                                    elif cand_num < last_num:
                                        # Number went backwards (e.g. "Part 1" or step 1 inside model answer)
                                        if curr_q and curr_q["active_section"] == "model_answer":
                                            curr_q["model_answer_parts"].append(stripped)
                                        elif curr_q and curr_q["active_section"] == "rubric":
                                            if curr_q["criteria"]:
                                                curr_q["criteria"][-1]["description"] += " " + stripped
                                        elif curr_q:
                                            curr_q["question_text_parts"].append(stripped)
                                        continue
                                    else:
                                        # cand_num > last_num (e.g. Question 3 after Question 2)
                                        if cand_kw == "part" and last_kw in ["question", "ques", "q"] and curr_q and curr_q["active_section"] == "model_answer":
                                            curr_q["model_answer_parts"].append(stripped)
                                            continue
                                        should_start_new_q = True
                                else:
                                    should_start_new_q = True
                            else:
                                # Alphabetic identifier (A, B, C...)
                                cand_alpha = raw_ident.upper()
                                last_alpha = last_q.get("doc_ident", "").upper() if not str(last_q.get("doc_ident", "")).isdigit() else ""
                                if last_alpha:
                                    if cand_alpha == last_alpha or ord(cand_alpha) <= ord(last_alpha):
                                        if curr_q and curr_q["active_section"] == "model_answer":
                                            curr_q["model_answer_parts"].append(stripped)
                                        elif curr_q:
                                            curr_q["question_text_parts"].append(stripped)
                                        continue
                                    else:
                                        should_start_new_q = True
                                else:
                                    # Document was numeric (Question 1, Question 2), so 'Part A' is internal prose
                                    if curr_q and curr_q["active_section"] == "model_answer":
                                        curr_q["model_answer_parts"].append(stripped)
                                    elif curr_q:
                                        curr_q["question_text_parts"].append(stripped)
                                    continue

                        if should_start_new_q:
                            curr_q = cls._start_new_question(questions)
                            curr_q["active_section"] = "question"
                            curr_q["doc_ident"] = raw_ident
                            curr_q["doc_kw"] = cand_kw
                            if raw_ident.isdigit():
                                curr_q["doc_num"] = int(raw_ident)

                            cls._add_question_text(curr_q, trailing)
                            continue

                    # If no question has started yet and the document has explicit questions,
                    # this text is preamble or document title
                    if not curr_q and has_explicit_questions:
                        if not title_found and len(stripped) < 120 and "|" not in stripped:
                            title = stripped
                            title_found = True
                        continue

                    # Check for Model Answer Header
                    m_ma = cls.MODEL_ANSWER_PATTERN.match(stripped)
                    if m_ma:
                        if not curr_q and not has_explicit_questions:
                            curr_q = cls._start_new_question(questions)
                        curr_q = cls._section_owner(m_ma, "model_answer_parts", questions, curr_q)
                        if curr_q:
                            curr_q["active_section"] = "model_answer"
                            curr_q["last_step"] = None
                            trailing = (m_ma.group("rest") or "").strip()
                            if trailing:
                                curr_q["model_answer_parts"].append(trailing)
                        continue

                    # Check for Rubric Header
                    m_rub = cls.RUBRIC_HEADER_PATTERN.match(stripped)
                    if m_rub:
                        if not curr_q and not has_explicit_questions:
                            curr_q = cls._start_new_question(questions)
                        curr_q = cls._section_owner(m_rub, "criteria", questions, curr_q)
                        if curr_q:
                            curr_q["active_section"] = "rubric"
                            trailing = (m_rub.group("rest") or "").strip()
                            if trailing:
                                criterion = cls._parse_bullet_criterion(trailing)
                                if criterion:
                                    curr_q["criteria"].append(criterion)
                                    curr_q["has_real_criteria"] = True
                        continue

                    # Normal text line inside active section
                    if not curr_q:
                        if not title_found and len(stripped) < 120 and "|" not in stripped:
                            title = stripped
                            title_found = True
                            continue
                        if has_explicit_questions:
                            continue
                        curr_q = cls._start_new_question(questions)

                    if curr_q["active_section"] == "rubric":
                        criterion = cls._parse_bullet_criterion(stripped)
                        if criterion:
                            curr_q["criteria"].append(criterion)
                            curr_q["has_real_criteria"] = True
                        elif curr_q["criteria"]:
                            curr_q["criteria"][-1]["description"] += " " + stripped
                    elif curr_q["active_section"] == "model_answer":
                        curr_q["model_answer_parts"].append(stripped)
                        m_step = re.match(r'(\d{1,3})\s*[.)]\s', stripped)
                        if m_step:
                            curr_q["last_step"] = int(m_step.group(1))
                    else:
                        curr_q["question_text_parts"].append(stripped)

        # 3. Rubric rows that say which question they are for, wherever their table stands
        for owner, tbl_criteria in owned_rubric_tables:
            targets = (cls._questions_named_by_rows(tbl_criteria, questions)
                       or cls._questions_matching_rows(owner, tbl_criteria, questions))
            if targets:
                owner["criteria"] = [c for c in owner["criteria"] if not any(c is row for row in tbl_criteria)]
                cls._move_rubric_rows(tbl_criteria, targets)
                owner["has_real_criteria"] = bool(owner["criteria"])
        for tbl_criteria in list(unassigned_rubric_tables):
            targets = cls._questions_named_by_rows(tbl_criteria, questions)
            if targets:
                unassigned_rubric_tables.remove(tbl_criteria)
                cls._move_rubric_rows(tbl_criteria, targets)

        # Master rubric at the end of the paper: one row per question, after the last question, and no other
        # question has criteria of its own -> one criterion per question, in order
        if master_candidate and len(questions) == master_candidate["n_questions"]:
            owner = master_candidate["owner"]
            others_empty = all(not q["has_real_criteria"] for q in questions if q is not owner)
            if others_empty and owner["criteria"] == master_candidate["criteria"]:
                owner["criteria"] = []
                for target_q, crit in zip(questions, master_candidate["criteria"]):
                    target_q["criteria"].append(crit)
                    target_q["has_real_criteria"] = True

        # Rubric tables before the first question: one row per question without criteria is shared out in
        # order; any other table goes to the first such question rather than being spread round-robin
        if unassigned_rubric_tables and questions:
            for tbl_criteria in unassigned_rubric_tables:
                empty_questions = [q for q in questions if not q["has_real_criteria"]] or questions[:1]
                if len(tbl_criteria) == len(empty_questions):
                    for target_q, crit in zip(empty_questions, tbl_criteria):
                        target_q["criteria"].append(crit)
                        target_q["has_real_criteria"] = True
                else:
                    empty_questions[0]["criteria"].extend(tbl_criteria)
                    empty_questions[0]["has_real_criteria"] = True

        # 4. Finalize question fields and criteria fallbacks
        final_questions: List[Dict[str, Any]] = []
        for q in questions:
            q_text = "\n\n".join(q["question_text_parts"]).strip()
            m_ans = "\n\n".join(q["model_answer_parts"]).strip()
            if not m_ans:
                m_ans = q_text

            crits = [{k: v for k, v in c.items() if k != "question_ref"} for c in q["criteria"]]
            if not crits:
                crits = [{
                    "name": "Core Concept Alignment",
                    "description": f"Accurately explains and addresses the core requirements of: {q_text[:80]}...",
                    "max_marks": 5.0
                }]

            q_max = sum(c["max_marks"] for c in crits)
            final_questions.append({
                "question_order": q["question_order"],
                "question_text": q_text,
                "model_answer": m_ans,
                "max_marks": q_max,
                "criteria": crits,
                "has_real_criteria": q["has_real_criteria"]
            })

        total_marks = sum(q["max_marks"] for q in final_questions)

        return {
            "title": title,
            "total_marks": total_marks,
            "doc_scope": "ALL",
            "questions": final_questions
        }

    LLM_TEXT_LIMIT = 8000

    @staticmethod
    def _llm_text(value: Any) -> str:
        """Text from an LLM JSON field: strings are kept, numbers converted, anything else is empty."""
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        return ""

    @classmethod
    def _normalize_llm_questions(cls, raw_questions: List[Any]) -> List[Dict[str, Any]]:
        """Validates the LLM's questions list element by element: non-dict questions are skipped,
        criteria given as plain strings become names, and missing or non-numeric marks default to 5."""
        normalized: List[Dict[str, Any]] = []
        for q in raw_questions:
            if not isinstance(q, dict):
                continue
            q_text = cls._llm_text(q.get("question_text"))
            m_ans = cls._llm_text(q.get("model_answer")) or q_text
            raw_crits = q.get("criteria")

            norm_crits: List[Dict[str, Any]] = []
            for c in raw_crits if isinstance(raw_crits, list) else []:
                if isinstance(c, str):
                    c = {"name": c}
                if not isinstance(c, dict):
                    continue
                c_name = cls._llm_text(c.get("name")) or f"Criterion {len(norm_crits) + 1}"
                c_desc = cls._llm_text(c.get("description")) or c_name
                try:
                    c_marks = float(c.get("max_marks", 5.0))
                except (ValueError, TypeError):
                    c_marks = 5.0
                if not c_marks > 0:
                    c_marks = 5.0
                norm_crits.append({"name": c_name, "description": c_desc, "max_marks": c_marks})

            order = len(normalized) + 1
            if not norm_crits:
                norm_crits = [{
                    "name": "Core Concept Alignment",
                    "description": f"Accurately addresses the core concepts: {q_text[:80]}...",
                    "max_marks": 5.0
                }]
            normalized.append({
                "question_order": order,
                "question_text": q_text or f"Question {order}",
                "model_answer": m_ans,
                "max_marks": sum(c["max_marks"] for c in norm_crits),
                "criteria": norm_crits
            })
        return normalized

    @classmethod
    def _call_ollama_parser(cls, text: str) -> Optional[Dict[str, Any]]:
        """
        Invokes Ollama (llama3.2) with a strict JSON format prompt to extract
        assessment structure. Returns parsed dict or None if unavailable.
        """
        bounded_text = text[:cls.LLM_TEXT_LIMIT] if len(text) > cls.LLM_TEXT_LIMIT else text

        prompt = f"""You are an educational assessment parser. Extract the structured assessment questions and grading rubric criteria from the text below into JSON.

Return ONLY a single valid JSON object matching this exact schema:
{{
  "title": "Assessment Title",
  "questions": [
    {{
      "question_text": "The question prompt or problem statement",
      "model_answer": "Authoritative model answer or expected key solution points",
      "criteria": [
        {{
          "name": "Short criterion name",
          "description": "Factual grading criteria description of expected concepts",
          "max_marks": 5.0
        }}
      ]
    }}
  ]
}}

Guidelines:
- Each question must have at least one rubric criterion with max_marks > 0.
- If multiple questions exist, extract each as a separate item in the questions list.
- Return ONLY valid JSON, with no preamble or code fences.

Document text:
{bounded_text}
"""

        try:
            with httpx.Client(timeout=settings.OLLAMA_TIMEOUT_SECONDS) as client:
                res = client.post(
                    f"{settings.OLLAMA_BASE_URL}/api/generate",
                    json={
                        "model": settings.OLLAMA_MODEL,
                        "prompt": prompt,
                        "format": "json",
                        "stream": False,
                        "keep_alive": "15m",
                        "options": {
                            "num_ctx": settings.OLLAMA_PARSER_NUM_CTX,
                            "num_predict": 1024,
                            "temperature": 0.1,
                            "top_p": 0.9
                        }
                    }
                )
                if res.status_code == 200:
                    data = res.json()
                    response_text = data.get("response", "").strip()
                    parsed = json.loads(response_text)
                    if isinstance(parsed, dict) and "questions" in parsed:
                        return parsed
        except Exception as e:
            logger.info(f"[AssessmentParser] Ollama LLM extraction skipped or failed ({e}); falling back to deterministic parser.")

        return None

    @classmethod
    def parse_document(cls, filename: str, file_bytes: bytes) -> Dict[str, Any]:
        """
        Main entry point for parsing an assessment document (.pdf, .docx, .txt, .md).
        Extracts ordered document blocks (paragraphs and raw tables), applies deterministic
        question-scoped block grouping, and returns immediately if valid criteria are found.
        Otherwise falls back to Ollama LLM extraction.
        """
        # 1. Extract ordered document blocks in exact reading order
        blocks = TableLinearizer.extract_document_blocks(filename, file_bytes)
        if not blocks:
            base_name = os.path.splitext(os.path.basename(filename or ""))[0]
            title = re.sub(r'[_ -]+', ' ', base_name).strip() or "Assessment"
            return {
                "title": title,
                "total_marks": 5.0,
                "doc_scope": "ALL",
                "questions": [
                    {
                        "question_order": 1,
                        "question_text": "Assessment Question",
                        "model_answer": "Model Answer",
                        "max_marks": 5.0,
                        "criteria": [
                            {
                                "name": "Criterion 1 - Core Accuracy",
                                "description": "Accurately addresses the question requirements.",
                                "max_marks": 5.0
                            }
                        ]
                    }
                ]
            }

        # 2. Deterministic block-level parsing
        det_result = cls._parse_blocks_deterministically(blocks, filename)
        questions = det_result.get("questions", [])

        # Check if deterministic parsing succeeded with real criteria
        has_real_crit = any(q.get("has_real_criteria", False) for q in questions)
        has_valid_q_text = all(bool(q.get("question_text", "").strip()) for q in questions)

        if questions and has_real_crit and has_valid_q_text:
            # Clean up internal tracking flag
            for q in questions:
                q.pop("has_real_criteria", None)
            return det_result

        # 3. If no real rubric criteria were found, try Ollama LLM extraction
        full_text_blocks = []
        for b in blocks:
            if b.get("type") == "text":
                txt = b.get("text", "").strip()
                if txt:
                    full_text_blocks.append(txt)
            elif b.get("type") == "table":
                full_text_blocks.append(
                    TableLinearizer.linearize_table(b.get("headers", []), b.get("rows", []))
                )
        full_text = "\n\n".join(full_text_blocks)

        llm_result = None
        if full_text:
            llm_result = cls._call_ollama_parser(full_text)

        normalized_questions: List[Dict[str, Any]] = []
        if llm_result and isinstance(llm_result.get("questions"), list):
            try:
                normalized_questions = cls._normalize_llm_questions(llm_result["questions"])
            except Exception as e:  # an unexpected reply shape must not turn a usable parse into HTTP 500
                logger.warning(f"[Assessment Parser] Ignoring malformed LLM reply: {e}")
                normalized_questions = []

        # The LLM saw at most LLM_TEXT_LIMIT characters; do not let a reply about that prefix replace a
        # deterministic parse that found more questions in the full document.
        if normalized_questions and len(full_text) > cls.LLM_TEXT_LIMIT and len(normalized_questions) < len(questions):
            normalized_questions = []

        if normalized_questions:
            parsed_title = llm_result.get("title") if isinstance(llm_result.get("title"), str) else None
            total_marks = sum(q["max_marks"] for q in normalized_questions)
            return {
                "title": parsed_title or det_result.get("title"),
                "total_marks": total_marks,
                "doc_scope": "ALL",
                "questions": normalized_questions
            }

        # 4. Fallback: return deterministic result
        for q in questions:
            q.pop("has_real_criteria", None)
        return det_result
