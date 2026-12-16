import os
import re
import logging
from typing import List, Dict, Any, Optional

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
        r'(?i)\b(description|expected|requirement|details?|explanation|definition|concept|descriptors?|guidelines?)\b'
    )
    CRITERION_MARKS_PATTERN = re.compile(
        r'(?i)\b(marks?|points?|score|weight|weightage|max\s*marks?)\b'
    )

    QUESTION_HEADER_PATTERN = re.compile(
        r'(?i)^\s*(?:question|ques|q|problem|part)\s*[\.\:\-\)]*\s*(\d+|[a-zA-Z])\b(?:\s*[:.\-\)]\s*(.*))?$'
    )
    MODEL_ANSWER_PATTERN = re.compile(
        r'(?i)^\s*(?:model\s+answer|authoritative\s+answer|expected\s+answer|sample\s+answer|answer\s+key|solution|answer)\s*[:\-]?\s*(.*)$'
    )
    RUBRIC_HEADER_PATTERN = re.compile(
        r'(?i)^\s*(?:rubric|grading\s+criteria|marking\s+criteria|evaluation\s+criteria|marking\s+scheme|criteria)\s*[:\-]?\s*(.*)$'
    )
    BULLET_CRITERION_PATTERN = re.compile(
        r'(?i)^\s*(?:[-*•]|\d+[\.)])\s*(.+?)(?:\s*[\(\[]\s*(\d+(?:\.\d+)?)\s*(?:marks?|pts?|points?)\s*[\)\]])?\s*[:\-]\s*(.*)$'
    )
    TITLE_PREFIX_PATTERN = re.compile(
        r'^(?:assessment\s+title|exam\s+title|course\s+title|title|subject|paper)\s*[:\-]\s*(.*)$',
        re.IGNORECASE
    )

    @classmethod
    def _parse_rubric_table(cls, headers: List[str], rows: List[List[str]]) -> List[Dict[str, Any]]:
        """
        Extracts structured criteria from a rubric table:
        [{"name": ..., "description": ..., "max_marks": ...}]
        """
        extracted_criteria: List[Dict[str, Any]] = []
        if not headers or not rows:
            return extracted_criteria

        name_idx: Optional[int] = None
        desc_idx: Optional[int] = None
        marks_idx: Optional[int] = None

        for idx, h in enumerate(headers):
            h_clean = (h or "").strip()
            if cls.CRITERION_MARKS_PATTERN.search(h_clean):
                marks_idx = idx
            elif cls.CRITERION_DESC_PATTERN.search(h_clean):
                desc_idx = idx
            elif cls.CRITERION_NAME_PATTERN.search(h_clean):
                name_idx = idx

        if name_idx is None:
            name_idx = 0
        if desc_idx is None:
            desc_idx = 1 if len(headers) > 1 else 0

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

        return extracted_criteria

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

    # "(20 marks)", "[20 marks]", "(7.5 points)", "(20 pts)": bracketed, anywhere in the text.
    STATED_MARKS_PATTERN = re.compile(
        r'(?i)[(\[]\s*(\d+(?:\.\d+)?)\s*(?:marks?|pts?|points?)\.?\s*[)\]]'
    )
    # "20 marks" as the very last token, optionally followed by "." or ")".
    TRAILING_MARKS_PATTERN = re.compile(
        r'(?i)(?<![\w.])(\d+(?:\.\d+)?)\s*marks?\s*[.)]?\s*$'
    )

    @classmethod
    def stated_question_marks(cls, question_text: str) -> Optional[float]:
        """
        Total marks stated in the question text: a bracketed "(20 marks)" / "[20 marks]", or "20 marks"
        ending the text. Numbers in the prose ("List 3 points") are not marks. When the matches disagree
        (sub-part marks such as "(a) ... (5 marks) (b) ... (15 marks)") the total is unknown: None.
        """
        text = question_text or ""
        values = {float(m) for m in cls.STATED_MARKS_PATTERN.findall(text)}
        trailing = cls.TRAILING_MARKS_PATTERN.search(text)
        if trailing:
            values.add(float(trailing.group(1)))
        return values.pop() if len(values) == 1 else None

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
        has_explicit_questions = False
        for b in blocks:
            if b.get("type") == "text":
                for l in b.get("text", "").splitlines():
                    if cls.QUESTION_HEADER_PATTERN.match(l.strip()):
                        has_explicit_questions = True
                        break
            if has_explicit_questions:
                break

        questions: List[Dict[str, Any]] = []
        curr_q: Optional[Dict[str, Any]] = None
        unassigned_rubric_tables: List[List[Dict[str, Any]]] = []
        title_found = False

        for block in blocks:
            b_type = block.get("type")

            if b_type == "table":
                headers = block.get("headers", [])
                rows = block.get("rows", [])

                if TableLinearizer.is_rubric_table(headers):
                    tbl_criteria = cls._parse_rubric_table(headers, rows)
                    all_empty = all(not q.get("has_real_criteria", False) for q in questions)
                    if all_empty and len(questions) > 1 and len(tbl_criteria) >= len(questions):
                        # Consolidated master rubric table at document end when no prior question had criteria
                        if len(tbl_criteria) == len(questions):
                            for target_q, crit in zip(questions, tbl_criteria):
                                target_q["criteria"].append(crit)
                                target_q["has_real_criteria"] = True
                        else:
                            for idx, crit in enumerate(tbl_criteria):
                                target_q = questions[idx % len(questions)]
                                target_q["criteria"].append(crit)
                                target_q["has_real_criteria"] = True
                        if curr_q:
                            curr_q["active_section"] = "rubric"
                    elif curr_q:
                        curr_q["criteria"].extend(tbl_criteria)
                        curr_q["has_real_criteria"] = True
                        curr_q["active_section"] = "rubric"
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
                for line in lines:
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
                    is_continuation = bool(re.search(r'\b(?:continued|cont\.?)\b', stripped, re.IGNORECASE))
                    if is_continuation:
                        if curr_q:
                            if re.search(r'\b(?:model\s+answer|answer)\b', stripped, re.IGNORECASE):
                                curr_q["active_section"] = "model_answer"
                        clean_trailing = re.sub(
                            r'(?i)^\s*(?:question|ques|q|problem|part)?\s*[\.\:\-\)]*\s*\d*\s*[\.\:\-\)]*\s*(?:\(?\s*(?:continued|cont\.?)\s*\)?)\s*[:.\-\)]*\s*',
                            '',
                            stripped
                        ).strip()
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
                    m_q = cls.QUESTION_HEADER_PATTERN.match(stripped)
                    if m_q:
                        raw_ident = m_q.group(1).strip()
                        trailing = m_q.group(2).strip() if m_q.group(2) else ""

                        kw_match = re.match(r'(?i)^\s*(question|ques|q|problem|part)\b', stripped)
                        cand_kw = kw_match.group(1).lower() if kw_match else ""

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

                            # Check if Model Answer appears on the same line as Question Header
                            ma_match = re.search(
                                r'(?i)\b(?:Model\s+Answer|Authoritative\s+Answer|Expected\s+Answer|Sample\s+Answer|Answer\s+Key)\s*[:\-]\s*(.*)$',
                                trailing
                            )
                            if ma_match:
                                q_part = trailing[:ma_match.start()].strip()
                                ans_part = ma_match.group(1).strip()
                                if q_part:
                                    curr_q["question_text_parts"].append(q_part)
                                curr_q["active_section"] = "model_answer"
                                if ans_part:
                                    curr_q["model_answer_parts"].append(ans_part)
                            elif trailing:
                                curr_q["question_text_parts"].append(trailing)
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
                        if curr_q:
                            curr_q["active_section"] = "model_answer"
                            trailing = m_ma.group(1).strip() if m_ma.group(1) else ""
                            if trailing:
                                curr_q["model_answer_parts"].append(trailing)
                        continue

                    # Check for Rubric Header
                    m_rub = cls.RUBRIC_HEADER_PATTERN.match(stripped)
                    if m_rub:
                        if not curr_q and not has_explicit_questions:
                            curr_q = cls._start_new_question(questions)
                        if curr_q:
                            curr_q["active_section"] = "rubric"
                            trailing = m_rub.group(1).strip() if m_rub.group(1) else ""
                            if trailing:
                                b_m = cls.BULLET_CRITERION_PATTERN.match(trailing)
                                if b_m:
                                    c_name = b_m.group(1).strip()
                                    c_marks = float(b_m.group(2)) if b_m.group(2) else 5.0
                                    c_desc = b_m.group(3).strip() if b_m.group(3) else c_name
                                    curr_q["criteria"].append({
                                        "name": c_name,
                                        "description": c_desc,
                                        "max_marks": c_marks
                                    })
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
                        b_m = cls.BULLET_CRITERION_PATTERN.match(stripped)
                        if b_m:
                            c_name = b_m.group(1).strip()
                            c_marks = float(b_m.group(2)) if b_m.group(2) else 5.0
                            c_desc = b_m.group(3).strip() if b_m.group(3) else c_name
                            curr_q["criteria"].append({
                                "name": c_name,
                                "description": c_desc,
                                "max_marks": c_marks
                            })
                            curr_q["has_real_criteria"] = True
                        elif curr_q["criteria"]:
                            curr_q["criteria"][-1]["description"] += " " + stripped
                    elif curr_q["active_section"] == "model_answer":
                        curr_q["model_answer_parts"].append(stripped)
                    else:
                        curr_q["question_text_parts"].append(stripped)

        # 3. Post-process unassigned rubric tables
        if unassigned_rubric_tables and questions:
            for tbl_criteria in unassigned_rubric_tables:
                empty_questions = [q for q in questions if not q["has_real_criteria"]]
                if empty_questions:
                    for idx, crit in enumerate(tbl_criteria):
                        target_q = empty_questions[idx % len(empty_questions)]
                        target_q["criteria"].append(crit)
                        target_q["has_real_criteria"] = True
                else:
                    for idx, crit in enumerate(tbl_criteria):
                        target_q = questions[idx % len(questions)]
                        target_q["criteria"].append(crit)

        # 4. Finalize question fields and criteria fallbacks
        final_questions: List[Dict[str, Any]] = []
        for q in questions:
            q_text = "\n\n".join(q["question_text_parts"]).strip()
            m_ans = "\n\n".join(q["model_answer_parts"]).strip()

            crits = q["criteria"]
            stated = cls.stated_question_marks(q_text)
            if crits:
                q_max: Optional[float] = float(sum(c["max_marks"] for c in crits))
            else:
                q_max = stated

            question: Dict[str, Any] = {
                "question_order": q["question_order"],
                "question_text": q_text,
                "model_answer": m_ans,
                "max_marks": q_max,
                "criteria": crits,
                "needs_model_answer": not m_ans,
                "needs_rubric": not crits,
                "has_real_criteria": q["has_real_criteria"]
            }
            if stated is not None:
                question["stated_marks"] = stated
            final_questions.append(question)

        total_marks = float(sum(q["max_marks"] for q in final_questions if q["max_marks"] is not None))

        return {
            "title": title,
            "total_marks": total_marks,
            "doc_scope": "ALL",
            "questions": final_questions
        }

    @classmethod
    def parse_document(cls, filename: str, file_bytes: bytes) -> Dict[str, Any]:
        """
        Main entry point for parsing an assessment document (.pdf, .docx, .txt, .md).
        Extracts ordered document blocks, groups them into questions deterministically
        and returns them as found. Missing model answers or rubrics are returned
        empty and flagged (needs_model_answer / needs_rubric); nothing is invented.
        """
        blocks = TableLinearizer.extract_document_blocks(filename, file_bytes)
        if not blocks:
            base_name = os.path.splitext(os.path.basename(filename or ""))[0]
            title = re.sub(r'[_ -]+', ' ', base_name).strip() or "Assessment"
            return {
                "title": title,
                "total_marks": 0.0,
                "doc_scope": "ALL",
                "questions": []
            }

        result = cls._parse_blocks_deterministically(blocks, filename)
        for q in result.get("questions", []):
            q.pop("has_real_criteria", None)
        return result
