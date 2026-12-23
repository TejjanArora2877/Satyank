"""Regression tests for problems found in the December 2026 code review.

Each test reproduces one reported problem with the input from the review and fails on b09c10c.
"""
import pytest

from backend.app.models import AssessmentResponse, RubricCriterionResponse
from backend.app.services.answer_segmenter import AnswerSegmenter
from backend.app.services.grading_engine import GradingEngine
from backend.app.services.llm_feedback import LLMFeedbackService
from backend.app.services.retriever import HybridRetriever
from backend.app.services.table_linearizer import TableLinearizer


DB_QUESTIONS = [
    {
        "id": "q_norm",
        "question_order": 1,
        "question_text": "Explain database normalization and its normal forms.",
        "model_answer": "Normalization organizes relational tables to reduce redundancy. First normal form requires atomic "
                        "values; second normal form removes partial dependencies on a composite key.",
        "criteria": [{"name": "Normalization", "description": "Explains normal forms.", "max_marks": 5.0}],
    },
    {
        "id": "q_acid",
        "question_order": 2,
        "question_text": "Explain the ACID properties of database transactions.",
        "model_answer": "ACID stands for atomicity, consistency, isolation and durability, which guarantee reliable "
                        "transaction processing.",
        "criteria": [{"name": "ACID", "description": "Explains the ACID properties.", "max_marks": 5.0}],
    },
]

NET_CRYPTO_QUESTIONS = [
    {
        "id": "q_tcp",
        "question_order": 1,
        "question_text": "Explain how TCP provides reliable delivery.",
        "model_answer": "TCP uses sequence numbers, acknowledgements and retransmission to deliver data reliably and in order.",
        "criteria": [{"name": "TCP", "description": "Explains TCP reliability.", "max_marks": 5.0}],
    },
    {
        "id": "q_crypto",
        "question_order": 2,
        "question_text": "Explain symmetric encryption.",
        "model_answer": "Symmetric encryption uses a single shared secret key for both encryption and decryption, such as AES.",
        "criteria": [{"name": "Symmetric", "description": "Explains symmetric encryption.", "max_marks": 5.0}],
    },
]

OS_QUESTIONS = [
    {
        "id": "q_proc",
        "question_order": 1,
        "question_text": "What is a process?",
        "model_answer": "A process is a program in execution with its own address space.",
        "criteria": [{"name": "Process", "description": "Defines a process.", "max_marks": 5.0}],
    },
    {
        "id": "q_dead",
        "question_order": 2,
        "question_text": "What is a deadlock?",
        "model_answer": "A deadlock is a state where processes wait forever for resources held by each other.",
        "criteria": [{"name": "Deadlock", "description": "Defines a deadlock.", "max_marks": 5.0}],
    },
]


# 1. PDF text: "Q2." / "Q3)" / "Answer 2:" labels must stay on their own line

def test_pdf_normalization_keeps_numbered_question_labels_on_their_own_line():
    raw = ("Q1. Normalization reduces redundancy in relational tables.\n"
           "Q2. ACID stands for atomicity, consistency,\n"
           "isolation and durability.\n"
           "Q3) A deadlock occurs when processes wait on each other.\n"
           "Answer 4: Paging splits memory into fixed-size frames.")

    lines = TableLinearizer.normalize_pdf_text(raw).splitlines()

    assert lines == [
        "Q1. Normalization reduces redundancy in relational tables.",
        "Q2. ACID stands for atomicity, consistency, isolation and durability.",
        "Q3) A deadlock occurs when processes wait on each other.",
        "Answer 4: Paging splits memory into fixed-size frames.",
    ]


def test_pdf_answer_sheet_with_q_dot_labels_segments_every_question():
    pdf_text = TableLinearizer.normalize_pdf_text(
        "Q1. Normalization organizes tables to reduce redundancy; first normal form needs atomic values.\n"
        "Q2. ACID stands for atomicity, consistency, isolation and durability of transactions."
    )

    slices = AnswerSegmenter.segment_submission(pdf_text, DB_QUESTIONS)

    assert "Normalization organizes" in slices["q_norm"]
    assert "ACID" not in slices["q_norm"]
    assert "ACID stands for" in slices["q_acid"]


# 2. Unlabelled answers separated by single line breaks must reach each question

def test_unlabelled_answers_on_separate_lines_are_routed_to_each_question():
    text = ("TCP guarantees reliable delivery using sequence numbers, acknowledgements and retransmission of lost segments.\n"
            "Symmetric encryption uses one shared secret key to encrypt and decrypt data, for example AES.")

    slices = AnswerSegmenter.segment_submission(text, NET_CRYPTO_QUESTIONS)

    assert "TCP guarantees reliable delivery" in slices["q_tcp"]
    assert "Symmetric encryption" not in slices["q_tcp"]
    assert "Symmetric encryption uses one shared secret key" in slices["q_crypto"]


# 3. "Ans: A ..." is an answer that starts with the article "A", not a "Question A" label

def test_ans_prefix_followed_by_article_a_is_not_a_question_label():
    text = ("Q1. What is a process?\n"
            "Ans: A process is a program in execution.\n"
            "Q2. What is a deadlock?\n"
            "Ans: A deadlock is a state where processes wait forever for each other's resources.")

    slices = AnswerSegmenter.segment_submission(text, OS_QUESTIONS)

    assert "A process is a program in execution" in slices["q_proc"]
    assert "deadlock is a state" not in slices["q_proc"]
    assert "A deadlock is a state where processes wait forever" in slices["q_dead"]


def test_part_letter_labels_still_mark_questions():
    text = "Part A: A process is a program in execution.\nPart B: A deadlock is a circular wait on resources."

    slices = AnswerSegmenter.segment_submission(text, OS_QUESTIONS)

    assert slices["q_proc"] == "A process is a program in execution."
    assert slices["q_dead"] == "A deadlock is a circular wait on resources."


# 4. A numbered list inside an unlabelled answer must not be read as question numbers

def test_numbered_list_inside_unlabelled_answer_is_not_a_question_anchor():
    text = ("Normalization is the process of organizing relational tables to reduce redundancy.\n"
            "1. First normal form requires atomic attribute values.\n"
            "2. Second normal form removes partial dependencies on a composite key.\n"
            "\n"
            "ACID properties guarantee atomicity, consistency, isolation and durability for every transaction.")

    slices = AnswerSegmenter.segment_submission(text, DB_QUESTIONS)

    assert "Normalization is the process" in slices["q_norm"]
    assert "Second normal form removes partial dependencies" in slices["q_norm"]
    assert "Second normal form" not in slices["q_acid"]
    assert "ACID properties guarantee" in slices["q_acid"]


# Grading helpers: real models, no knowledge base, no LLM

@pytest.fixture
def offline_grading(monkeypatch):
    monkeypatch.setattr(HybridRetriever, "retrieve_evidence", lambda **kwargs: [])
    monkeypatch.setattr(LLMFeedbackService, "generate_criterion_feedback", lambda **kwargs: "Feedback.")
    monkeypatch.setattr(LLMFeedbackService, "generate_overall_feedback", lambda **kwargs: "Overall.")


def _grade_single_criterion(question: str, model_answer: str, description: str, student_text: str):
    assessment = AssessmentResponse(
        id="review-fix", title="Review fix", question=question, model_answer=model_answer, total_marks=4.0,
        doc_scope="ALL", created_at="2026-12-04T00:00:00Z", updated_at="2026-12-04T00:00:00Z",
        criteria=[RubricCriterionResponse(id="c1", order_index=1, name="Criterion", description=description, max_marks=4.0)],
    )
    result = GradingEngine.grade_submission(assessment=assessment, student_text=student_text, feedback_mode="hybrid")
    return result.criterion_breakdown[0]


# 5. Listing a criterion's example terms must not earn full marks for an explanation criterion

def test_listing_example_terms_does_not_earn_full_marks_for_an_explanation(offline_grading):
    crit = _grade_single_criterion(
        question="Explain how virtual memory works.",
        model_answer="Virtual memory maps virtual addresses to physical frames using page tables, loading pages on demand "
                     "and swapping them to disk, which lets programs use more memory than physically installed.",
        description="Explains how virtual memory works, including paging, segmentation and swapping.",
        student_text="Paging, segmentation, swapping.",
    )

    assert crit.awarded_marks < crit.max_marks


def test_naming_two_of_four_deadlock_conditions_is_not_full_marks(offline_grading):
    crit = _grade_single_criterion(
        question="List the necessary conditions for deadlock.",
        model_answer="The four conditions are mutual exclusion, hold and wait, no preemption and circular wait.",
        description="Lists the necessary conditions for deadlock, such as mutual exclusion, hold and wait, "
                    "no preemption and circular wait.",
        student_text="Mutual exclusion and circular wait.",
    )

    assert crit.awarded_marks < crit.max_marks


def test_naming_all_four_deadlock_conditions_earns_full_marks(offline_grading):
    crit = _grade_single_criterion(
        question="List the necessary conditions for deadlock.",
        model_answer="The four conditions are mutual exclusion, hold and wait, no preemption and circular wait.",
        description="Lists the necessary conditions for deadlock, such as mutual exclusion, hold and wait, "
                    "no preemption and circular wait.",
        student_text="Mutual exclusion, hold and wait, no preemption and circular wait.",
    )

    assert crit.awarded_marks == crit.max_marks


# 6. Equivalent notation in a table cell is not a contradiction; a wrong value still is

SEARCH_TABLE_RUBRIC = (
    "| Algorithm | Time | Space |\n"
    "| --- | --- | --- |\n"
    "| Binary Search | Logarithmic | Constant |\n"
    "| Linear Search | Linear | Constant |"
)


def test_equivalent_big_o_table_cells_are_not_contradictions(offline_grading):
    crit = _grade_single_criterion(
        question="Compare binary search and linear search.",
        model_answer=SEARCH_TABLE_RUBRIC,
        description=SEARCH_TABLE_RUBRIC,
        student_text=("| Algorithm | Time | Space |\n"
                      "| --- | --- | --- |\n"
                      "| Binary Search | O(log n) | O(1) |\n"
                      "| Linear Search | O(n) | O(1) |"),
    )

    assert crit.contradictions_detected == []
    assert crit.awarded_marks > 0


def test_wrong_big_o_table_cell_is_still_a_contradiction(offline_grading):
    crit = _grade_single_criterion(
        question="Compare binary search and linear search.",
        model_answer=SEARCH_TABLE_RUBRIC,
        description=SEARCH_TABLE_RUBRIC,
        student_text=("| Algorithm | Time | Space |\n"
                      "| --- | --- | --- |\n"
                      "| Binary Search | O(n) | O(1) |\n"
                      "| Linear Search | O(n) | O(1) |"),
    )

    assert any("Binary Search" in c for c in crit.contradictions_detected)


# 7. "The answer must include ..." states required content; it is not a marking instruction

def test_answer_must_include_sentence_becomes_a_graded_proposition():
    props = GradingEngine._extract_propositions(
        "Photosynthesis converts light energy into chemical energy stored in glucose. "
        "The answer must include the role of chlorophyll in absorbing light."
    )

    assert any("chlorophyll" in p.lower() for p in props)
    assert not any(p.lower().startswith("the answer must") for p in props)


def test_answer_must_include_a_count_is_still_a_marking_instruction():
    props = GradingEngine._extract_propositions(
        "Photosynthesis converts light energy into chemical energy stored in glucose. "
        "The answer must include at least two examples."
    )

    assert not any("two examples" in p.lower() for p in props)


# 8. Proposition credit never decreases as entailment increases

@pytest.mark.parametrize("best_sim", [0.70, 0.75, 0.80, 0.85, 0.95])
@pytest.mark.parametrize("distinctive_ratio", [0.55, 0.80, 1.0])
def test_proposition_credit_is_monotonic_in_entailment(best_sim, distinctive_ratio):
    credits = [
        GradingEngine._proposition_credit(
            ent_score=ent / 100, best_sim=best_sim, distinctive_ratio=distinctive_ratio,
            has_citation_verification=False, paraphrase_eligible=True,
        )
        for ent in range(0, 101, 5)
    ]

    assert credits == sorted(credits), list(zip(range(0, 101, 5), credits))


def test_proposition_credit_values_from_the_review():
    def credit(ent):
        return GradingEngine._proposition_credit(
            ent_score=ent, best_sim=0.75, distinctive_ratio=0.80,
            has_citation_verification=False, paraphrase_eligible=True,
        )

    assert credit(0.60) >= credit(0.30) >= credit(0.10)
    assert credit(0.65) == 1.0


# 9. Prose starting "For this reason, ..." is not a linearized table row

@pytest.mark.parametrize("sentence", [
    "For this reason, TCP is an unreliable protocol.",
    "For most applications, UDP never guarantees delivery.",
    "For large inputs, merge sort is slower than insertion sort.",
])
def test_prose_for_clause_is_not_a_table_row(sentence):
    assert GradingEngine._extract_linearized_subject(sentence) is None


def test_linearized_table_row_still_has_a_subject():
    assert GradingEngine._extract_linearized_subject(
        "For Algorithm Binary Search, Time is O(log n), and Space is O(1)."
    ) == ("algorithm", "binary search")


# 12. Criteria with the same name in different questions keep their own feedback and CSV marks

from backend.app.models import (BatchItemResult, BatchJobResponse, CriterionGradingResult,
                                QuestionGradingResult)
from backend.app.services.batch_manager import BatchManager


def _crit(name, awarded, max_marks=5.0, feedback="template"):
    return CriterionGradingResult(criterion_name=name, max_marks=max_marks, awarded_marks=awarded,
                                  awarded_percentage=awarded / max_marks * 100, reason="r", feedback=feedback)


def _question(qid, order, crit):
    return QuestionGradingResult(question_id=qid, question_order=order, question_text=f"Q{order}",
                                 awarded_marks=crit.awarded_marks, max_marks=crit.max_marks,
                                 criterion_breakdown=[crit])


def test_batch_feedback_does_not_leak_to_same_named_criterion_in_another_question():
    q1 = _question("qid-1", 1, _crit("Core Concept Alignment", 5.0, feedback="Full marks for Q1."))
    q2 = _question("qid-2", 2, _crit("Core Concept Alignment", 2.0))
    batch_map = {"qid-2:Core Concept Alignment": "Q2 feedback about pushdown automata.",
                 "Core Concept Alignment": "Q2 feedback about pushdown automata."}

    GradingEngine._apply_batch_feedback([q1, q2], batch_map)

    assert q1.criterion_breakdown[0].feedback == "Full marks for Q1."
    assert q2.criterion_breakdown[0].feedback == "Q2 feedback about pushdown automata."


def test_batch_csv_keeps_same_named_criteria_of_each_question_apart(monkeypatch):
    assessment = AssessmentResponse(
        id="a", title="t", question="Q1", model_answer="", total_marks=10.0, doc_scope="ALL",
        created_at="", updated_at="",
        criteria=[RubricCriterionResponse(id="c1", order_index=1, name="Core Concept Alignment", description="d",
                                          max_marks=5.0, question_id="qid-1"),
                  RubricCriterionResponse(id="c2", order_index=2, name="Core Concept Alignment", description="d",
                                          max_marks=5.0, question_id="qid-2")],
    )
    q1 = _question("qid-1", 1, _crit("Core Concept Alignment", 5.0))
    q2 = _question("qid-2", 2, _crit("Core Concept Alignment", 1.0))
    item = BatchItemResult(filename="s.txt", status="completed", total_score=6.0, max_score=10.0, percentage=60.0,
                           requires_teacher_review=False,
                           criterion_breakdown=q1.criterion_breakdown + q2.criterion_breakdown,
                           question_results=[q1, q2])
    job = BatchJobResponse(
        batch_id="csv-test", assessment_id="a", assessment_title="t", total_files=1, completed=1,
        status="completed", created_at="2026-12-04T00:00:00Z", results=[item])
    monkeypatch.setattr(BatchManager, "get_batch", classmethod(lambda cls, batch_id: job))
    import csv as _csv, io as _io
    rows = list(_csv.reader(_io.StringIO(BatchManager.generate_csv_report("csv-test", assessment))))

    header, row = rows[0], rows[1]
    cells = dict(zip(header, row))
    assert cells["Q1 Core Concept Alignment (Awarded)"] == "5.00"
    assert cells["Q2 Core Concept Alignment (Awarded)"] == "1.00"


# 13-15. Rubric auto-fill

from backend.app.services.assessment_parser import AssessmentDocumentParser


def test_unnumbered_question_headings_start_new_questions():
    doc = ("Networking Quiz\n"
           "Question: Define TCP and explain how it delivers data reliably.\n"
           "Model Answer: TCP is a connection-oriented protocol that uses acknowledgements and retransmission.\n"
           "Rubric:\n"
           "- Definition (2 marks): Defines TCP as connection-oriented.\n"
           "- Reliability (3 marks): Explains acknowledgements and retransmission.\n"
           "Question: Explain what a subnet mask is used for.\n"
           "Model Answer: A subnet mask separates the network part of an IP address from the host part.\n"
           "Rubric:\n"
           "- Purpose (5 marks): Explains network and host separation.\n")

    parsed = AssessmentDocumentParser.parse_document("quiz.txt", doc.encode())

    assert [len(q["criteria"]) for q in parsed["questions"]] == [2, 1]
    assert "subnet mask" in parsed["questions"][1]["question_text"]
    assert "Question:" not in parsed["questions"][0]["criteria"][1]["description"]


def test_bare_numbered_question_headings_start_new_questions():
    doc = ("Networking Quiz\n"
           "1. Define TCP.\n"
           "Model Answer: TCP is a connection-oriented transport protocol.\n"
           "Rubric:\n"
           "- Definition (2 marks): Defines TCP.\n"
           "2. Explain what a subnet mask is used for.\n"
           "Model Answer: A subnet mask separates network and host bits.\n"
           "Rubric:\n"
           "- Purpose (3 marks): Explains network and host separation.\n")

    parsed = AssessmentDocumentParser.parse_document("quiz.txt", doc.encode())

    assert len(parsed["questions"]) == 2
    assert parsed["questions"][1]["criteria"][0]["name"] == "Purpose"


@pytest.mark.parametrize("headers,rows,expected", [
    (["Criteria", "Marks"], [["Accuracy", "2"], ["Clarity", "3"]],
     [("Accuracy", 2.0), ("Clarity", 3.0)]),
    (["Criterion", "Description", "Points Possible", "Points Earned"],
     [["Thesis", "Clear arguable thesis", "4", ""], ["Evidence", "Uses 3+ sources", "6", ""],
      ["Mechanics", "Grammar and spelling", "2", ""]],
     [("Thesis", 4.0), ("Evidence", 6.0), ("Mechanics", 2.0)]),
    (["Criterion", "Description", "Max"],
     [["Thesis", "Clear arguable thesis", "4"], ["Evidence", "Uses 3+ sources", "6"]],
     [("Thesis", 4.0), ("Evidence", 6.0)]),
])
def test_rubric_table_columns_are_mapped_to_the_right_roles(headers, rows, expected):
    criteria = AssessmentDocumentParser._parse_rubric_table(headers, rows)

    assert [(c["name"], c["max_marks"]) for c in criteria] == expected
    assert all(not c["description"].replace(".", "").isdigit() for c in criteria)


@pytest.mark.parametrize("llm_questions", [
    [{"question_text": "Define TCP.", "model_answer": "TCP is reliable.", "criteria": ["Accuracy", "Clarity"]}],
    [{"question_text": 1, "criteria": [{"name": 2, "max_marks": "two"}]}],
    [None, {"question_text": "Define TCP.", "criteria": []}],
    ["Define TCP."],
])
def test_off_schema_llm_reply_does_not_crash_auto_fill(monkeypatch, llm_questions):
    monkeypatch.setattr(AssessmentDocumentParser, "_call_ollama_parser",
                        classmethod(lambda cls, text: {"title": "Quiz", "questions": llm_questions}))

    parsed = AssessmentDocumentParser.parse_document("quiz.txt", b"Question 1: Define TCP.\nQuestion 2: Define UDP.\n")

    assert parsed["questions"]
    for q in parsed["questions"]:
        assert isinstance(q["question_text"], str) and q["question_text"]
        assert all(isinstance(c["name"], str) and c["max_marks"] > 0 for c in q["criteria"])


def test_llm_reply_from_truncated_text_does_not_drop_later_questions(monkeypatch):
    doc = "".join(f"Question {i}: Explain topic number {i} in detail. {'Background text. ' * 50}\n" for i in range(1, 11))
    assert len(doc) > 8000
    monkeypatch.setattr(AssessmentDocumentParser, "_call_ollama_parser", classmethod(
        lambda cls, text: {"questions": [{"question_text": f"Explain topic number {i}.", "criteria": []} for i in range(1, 9)]}))

    parsed = AssessmentDocumentParser.parse_document("long.txt", doc.encode())

    assert len(parsed["questions"]) == 10


# ---------------------------------------------------------------------------------------------
# Moderate items
# ---------------------------------------------------------------------------------------------

# 17. A zero-score multi-question submission keeps a question's contradiction review flag

def test_zero_total_keeps_question_contradiction_review_flag():
    flagged = _question("qid-1", 1, _crit("Volatility", 0.0))
    flagged.requires_teacher_review = True
    flagged.review_reasons = ["Contradiction detected in Volatility"]
    empty = _question("qid-2", 2, _crit("Acquisition", 0.0))

    requires_review, reasons = GradingEngine._aggregate_review(0.0, [flagged, empty])

    assert requires_review is True
    assert reasons == ["Contradiction detected in Volatility"]


def test_zero_total_without_flagged_questions_needs_no_review():
    requires_review, reasons = GradingEngine._aggregate_review(
        0.0, [_question("qid-1", 1, _crit("A", 0.0)), _question("qid-2", 2, _crit("B", 0.0))])

    assert (requires_review, reasons) == (False, [])


# 18. Words like "space (...)" or "time (...)" are not complexity expressions

@pytest.mark.parametrize("a,b", [
    ("extra space (an auxiliary array)", "extra space (a temporary buffer)"),
    ("O(n log n) time (worst case)", "O(n log n) time (in the worst case)"),
    ("runtime (the JVM)", "runtime (the CLR)"),
])
def test_parenthetical_words_are_not_conflicting_math(a, b):
    assert GradingEngine._has_conflicting_math_expressions(a, b) is False


@pytest.mark.parametrize("a,b", [("O(n)", "O(n^2)"), ("SPACE((log n)^2)", "SPACE(n)"), ("PSPACE(n)", "PSPACE(n^2)")])
def test_different_complexity_expressions_still_conflict(a, b):
    assert GradingEngine._has_conflicting_math_expressions(a, b) is True


# 19. Rubric statements are not rewritten as if they were instructions

def test_statement_starting_with_lists_is_not_rewritten():
    props = GradingEngine._extract_propositions("Lists are mutable in Python, whereas tuples are immutable.")

    assert any(p.startswith("Lists are mutable") for p in props)
    assert not any(p.startswith("The are") for p in props)


def test_relationship_statement_is_not_rewritten():
    props = GradingEngine._extract_propositions(
        "The relationship between voltage and current in a resistor is linear (Ohm's law).")

    assert any("is linear" in p for p in props)
    assert not any("related concepts" in p for p in props)


def test_identifies_clause_is_not_rewritten_as_it_is():
    props = GradingEngine._extract_propositions(
        "The scheduler selects a ready process from the queue and identifies the next process to run.")

    assert not any(p.startswith("It is the next process") for p in props)


def test_explain_relationship_instruction_is_still_rewritten():
    props = GradingEngine._extract_propositions("Explain the relationship between voltage and current.")

    assert any("related concepts" in p for p in props)


# 20. Batched LLM feedback fits its output budget and keeps every criterion's text

def _batch_item(qid, name):
    return {"criterion_id": f"{qid}:{name}", "criterion_name": name, "question": "Explain transport protocols.",
            "criterion_description": f"Explains {name.lower()}.", "awarded_marks": 2.0, "max_marks": 5.0,
            "student_excerpt": "TCP is reliable.", "contradictions": [], "missing_concepts": [f"{name} detail"],
            "present_concepts": [f"{name} basics"], "citations": []}


def test_batch_feedback_requests_use_short_keys_and_scaled_budgets():
    items = [_batch_item("3f9c2a1e-7b4d-4e8a-9c1f-2d6b8a0e5f71", f"Criterion {i}") for i in range(7)]

    requests = LLMFeedbackService._build_batch_feedback_requests(items)

    assert sum(len(r["key_map"]) for r in requests) == 7
    for r in requests:
        assert len(r["key_map"]) <= 4
        assert all(k.startswith("C") and len(k) <= 3 for k in r["key_map"])
        assert "3f9c2a1e" not in r["prompt"]
        assert r["options"]["num_predict"] >= 60 * len(r["key_map"])


def test_batch_feedback_maps_short_keys_back_to_each_criterion(monkeypatch):
    import json as _json, re as _re
    items = [_batch_item(f"qid-{i}", "Core Concept Alignment") for i in range(5)]

    class FakeResponse:
        status_code = 200
        def __init__(self, prompt):
            keys = _re.findall(r'\[Criterion ID: "(C\d+)"\]', prompt)
            self._body = {"response": _json.dumps({k: f"Clear point for {k}." for k in keys})}
        def json(self):
            return self._body

    class FakeClient:
        def post(self, url, json=None, timeout=None):
            return FakeResponse(json["prompt"])

    monkeypatch.setattr(LLMFeedbackService, "get_client", classmethod(lambda cls: FakeClient()))
    monkeypatch.setattr(LLMFeedbackService, "_is_feedback_consistent", classmethod(lambda cls, *a, **k: True))

    result = LLMFeedbackService.generate_batch_criteria_feedback(items, feedback_mode="llm")

    texts = [result[f"qid-{i}:Core Concept Alignment"] for i in range(5)]
    assert all(t.startswith("Clear point for C") for t in texts)
    assert len(set(texts)) >= 4  # items in different requests can share a short key, but not all five


# 21. Multi-question batch feedback gets the same checks as single-question feedback

def test_multi_question_batch_items_carry_descriptions_and_feedback_is_sanitized(monkeypatch, offline_grading):
    from backend.app.models import AssessmentQuestionResponse
    captured, sanitized = [], []

    def fake_batch(items, feedback_mode=None):
        captured.extend(items)
        return {it["criterion_id"]: "Feedback." for it in items}

    original_sanitize = GradingEngine.validate_and_sanitize_response.__func__

    def spy_sanitize(cls, response, assessment, student_text):
        sanitized.append([c.criterion_name for c in response.criterion_breakdown])
        return original_sanitize(cls, response, assessment, student_text)

    monkeypatch.setattr(LLMFeedbackService, "generate_batch_criteria_feedback", staticmethod(fake_batch))
    monkeypatch.setattr(GradingEngine, "validate_and_sanitize_response", classmethod(spy_sanitize))

    def crit(cid, qid, name, desc):
        return RubricCriterionResponse(id=cid, order_index=1, name=name, description=desc, max_marks=5.0, question_id=qid)

    c1 = crit("c1", "q1", "TCP reliability", "TCP uses acknowledgements and retransmission to deliver data reliably.")
    c2 = crit("c2", "q2", "Symmetric keys", "Symmetric encryption uses one shared secret key for encryption and decryption.")
    assessment = AssessmentResponse(
        id="mq", title="MQ", question="Explain TCP reliability.", model_answer="", total_marks=10.0, doc_scope="ALL",
        created_at="", updated_at="", criteria=[c1, c2],
        questions=[
            AssessmentQuestionResponse(id="q1", assessment_id="mq", question_order=1, question_text="Explain TCP reliability.",
                                       model_answer="TCP uses acknowledgements.", max_marks=5.0, criteria=[c1]),
            AssessmentQuestionResponse(id="q2", assessment_id="mq", question_order=2, question_text="Explain symmetric encryption.",
                                       model_answer="One shared key.", max_marks=5.0, criteria=[c2]),
        ],
    )

    GradingEngine.grade_submission(
        assessment=assessment,
        student_text="Q1. TCP retransmits lost segments.\nQ2. Symmetric encryption uses a key.",
        feedback_mode="llm")

    assert captured, "expected at least one criterion to be batched"
    for item in captured:
        assert set(item["all_criteria_descriptions"]) == {item["criterion_name"]}
        assert "is_submission_irrelevant" in item
    assert ["TCP reliability"] in sanitized and ["Symmetric keys"] in sanitized


# 22. Two separate tables with the same column count are not merged

def _table(headers, rows, page=None):
    block = {"type": "table", "headers": headers, "rows": rows}
    if page is not None:
        block["page"] = page
    return block


def test_adjacent_tables_with_different_headers_stay_separate():
    blocks = [_table(["Feature", "TCP", "UDP"], [["Reliable", "Yes", "No"]]),
              _table(["Criterion", "Description", "Marks"], [["Comparison", "Compares TCP and UDP", "4"]])]

    assert len(TableLinearizer._stitch_continuation_tables(blocks)) == 2


def test_table_continued_on_next_page_is_still_stitched():
    blocks = [_table(["Feature", "TCP", "UDP"], [["Reliable", "Yes", "No"]], page=1),
              _table(["Ordered", "Yes", "No"], [["Connection", "Yes", "No"]], page=2)]

    stitched = TableLinearizer._stitch_continuation_tables(blocks)

    assert len(stitched) == 1 and len(stitched[0]["rows"]) == 3


# 23. A table without a header row keeps its first row as data

def test_headerless_docx_table_keeps_first_row_as_data():
    import io as _io
    from docx import Document as _Docx
    doc = _Docx()
    table = doc.add_table(rows=3, cols=2)
    for r, (k, v) in enumerate([("Volatile memory", "RAM and CPU cache; contents are lost on power-off."),
                                ("Non-volatile memory", "SSD and hard disk; contents survive power-off."),
                                ("Acquisition order", "Collect volatile memory first, then non-volatile.")]):
        table.cell(r, 0).text, table.cell(r, 1).text = k, v
    buf = _io.BytesIO()
    doc.save(buf)

    text = TableLinearizer.extract_linearized_text("answer.docx", buf.getvalue())

    assert "Volatile memory: RAM and CPU cache" in text
    assert "is SSD" not in text


# 24. Compact markdown tables keep their cells; |G| inside math still survives

def test_compact_markdown_table_cells_are_split():
    blocks = TableLinearizer._parse_text_blocks("|Algorithm|Time|Space|\n|---|---|---|\n|Merge sort|nlogn|n|")

    table = next(b for b in blocks if b["type"] == "table")
    assert table["headers"] == ["Algorithm", "Time", "Space"]
    assert table["rows"] == [["Merge sort", "nlogn", "n"]]


def test_cardinality_bars_inside_math_are_kept():
    blocks = TableLinearizer._parse_text_blocks("| Parser | Time |\n| --- | --- |\n| Earley | O(|G|+|N|log|N|) |")

    table = next(b for b in blocks if b["type"] == "table")
    assert table["rows"] == [["Earley", "O(|G|+|N|log|N|)"]]


# 25-27. Auto-fill: bullets, table placement, ordinary wording

def _parse(doc):
    return AssessmentDocumentParser.parse_document("paper.txt", doc.encode())


def test_bullet_criteria_keep_hyphenated_names_and_marks_after_colon():
    parsed = _parse("Question 1: Explain model evaluation.\n"
                    "Model Answer: Cross-validation estimates generalisation.\n"
                    "Rubric:\n"
                    "- Cross-validation (3 marks): explains k-fold\n"
                    "- Accuracy: Correctly defines accuracy (2 marks)\n"
                    "- Well-structured (1 mark)\n")

    crits = [(c["name"], c["max_marks"]) for c in parsed["questions"][0]["criteria"]]
    assert crits == [("Cross-validation", 3.0), ("Accuracy", 2.0), ("Well-structured", 1.0)]
    assert parsed["questions"][0]["criteria"][1]["description"] == "Correctly defines accuracy"


def test_rubric_table_under_one_question_is_not_spread_across_questions():
    parsed = _parse("Question 1: Define stability in sorting.\n"
                    "Model Answer: A stable sort keeps equal keys in order.\n"
                    "Question 2: Explain merge sort.\n"
                    "Model Answer: Merge sort splits and merges.\n"
                    "| Criterion | Description | Marks |\n| --- | --- | --- |\n"
                    "| Definition | Defines merge sort | 2 |\n| Example | Gives an example | 2 |\n"
                    "| Complexity | States O(n log n) | 1 |\n"
                    "Question 3: Explain quicksort.\n"
                    "Model Answer: Quicksort partitions around a pivot.\n")

    names = [[c["name"] for c in q["criteria"]] for q in parsed["questions"]]
    assert names[1] == ["Definition", "Example", "Complexity"]
    assert "Definition" not in names[0]


def test_answer_the_following_instruction_stays_in_the_question():
    parsed = _parse("Question 1:\n"
                    "Answer the following in about 100 words: What is photosynthesis?\n"
                    "Model Answer: Plants convert light energy into chemical energy.\n")

    q = parsed["questions"][0]
    assert "What is photosynthesis?" in q["question_text"]
    assert "about 100 words" not in q["model_answer"]


def test_question_containing_the_word_continued_is_not_merged():
    parsed = _parse("Question 1: Define GDP.\nModel Answer: Market value of final goods.\n"
                    "Question 2: Define inflation.\nModel Answer: A general rise in prices.\n"
                    "Question 3: Why has inflation continued to rise since 2020?\n"
                    "Model Answer: Supply shocks and demand.\n")

    assert len(parsed["questions"]) == 3
    assert "continued to rise" in parsed["questions"][2]["question_text"]


# ---------------------------------------------------------------------------------------------
# Minor items
# ---------------------------------------------------------------------------------------------

# 35. Regexes on submitted text run in linear time

def test_segmenter_handles_long_blank_line_runs_quickly():
    import time as _time
    text = "Q1. Normalization reduces redundancy." + "\n" * 20000 + "ACID properties guarantee reliable transactions."

    t0 = _time.perf_counter()
    AnswerSegmenter.segment_submission(text, DB_QUESTIONS)

    assert _time.perf_counter() - t0 < 1.5


def test_parser_handles_long_space_runs_before_continued_quickly():
    import time as _time
    doc = "Question 1: Define TCP.\nModel Answer: TCP is reliable.\n" + "Q" + " " * 150 + "x see (continued)\n"

    t0 = _time.perf_counter()
    AssessmentDocumentParser.parse_document("paper.txt", doc.encode())

    assert _time.perf_counter() - t0 < 1.5


def test_continued_header_is_still_stripped():
    parsed = _parse("Question 1: Define TCP.\nModel Answer: TCP is a reliable protocol.\n"
                    "Model Answer (continued): It retransmits lost segments.\n")

    assert "It retransmits lost segments." in parsed["questions"][0]["model_answer"]
    assert "continued" not in parsed["questions"][0]["model_answer"].lower()


# ---------------------------------------------------------------------------------------------
# Found in the review of PR #4
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("header", [["S.No.", "Criterion", "Marks"],
                                    ["Q. No.", "Criteria", "Max. Marks"],
                                    ["Criterion", "Description", "Marks Avail."]])
def test_header_row_with_abbreviations_is_kept(header):
    headers, rows = TableLinearizer._split_header_row([header, ["1", "Definition", "2"]])

    assert headers == header
    assert rows == [["1", "Definition", "2"]]


def test_sentence_first_row_is_still_data():
    first = ["TCP is a reliable protocol.", "It uses acknowledgements."]
    headers, rows = TableLinearizer._split_header_row([first, ["UDP is unreliable.", "No acknowledgements."]])

    assert headers == []
    assert rows[0] == first


@pytest.mark.parametrize("line, answer", [
    ("Model Answer (5 marks): TCP is a connection-oriented protocol.", "TCP is a connection-oriented protocol."),
    ("Model Answer – TCP is a connection-oriented protocol.", "TCP is a connection-oriented protocol."),
])
def test_model_answer_header_with_marks_note_or_en_dash(line, answer):
    parsed = _parse("Question 1: Define TCP.\n" + line + "\n"
                    "Rubric (5 marks):\n- Definition (5 marks): Defines TCP.\n")

    q = parsed["questions"][0]
    assert q["question_text"] == "Define TCP."
    assert q["model_answer"] == answer
    assert [c["name"] for c in q["criteria"]] == ["Definition"]


def test_long_numbered_list_is_split_quickly():
    import time as _time
    text = "Q1. Normalization steps:\n" + "".join(f"{i % 9 + 1}. step number {i}\n" for i in range(5000))

    t0 = _time.perf_counter()
    AnswerSegmenter._stage1_structural_anchors(
        text, DB_QUESTIONS, {q["question_order"]: q["id"] for q in DB_QUESTIONS})

    assert _time.perf_counter() - t0 < 1.0


def test_question_ending_in_continued_starts_a_new_question():
    parsed = _parse("Question 1: Explain the causes of the First World War.\nModel Answer: Alliances and militarism.\n"
                    "Question 2: Explain why the war continued.\nModel Answer: Stalemate on the western front.\n")

    assert len(parsed["questions"]) == 2
    assert parsed["questions"][1]["question_text"] == "Explain why the war continued."


def test_rubric_bullet_ending_in_continued_is_its_own_criterion():
    parsed = _parse("Question 1: Explain inflation.\nModel Answer: Prices rise.\nRubric:\n"
                    "- Definition (2 marks): Defines inflation.\n"
                    "- Persistence (3 marks): Explains why inflation continued.\n")

    assert [c["name"] for c in parsed["questions"][0]["criteria"]] == ["Definition", "Persistence"]


# ---------------------------------------------------------------------------------------------
# Found by grading the NLP test batch on main vs PR #4
# ---------------------------------------------------------------------------------------------

def test_headerless_continuation_on_next_page_is_stitched():
    # A rubric table split by a page break: the part on the next page starts with a data row,
    # which _split_header_row correctly leaves as data, so that part has no header row.
    blocks = [_table(["Criterion", "Description", "Marks"],
                     [["Regular languages", "Regular expressions denote regular languages.", "7"]], page=1),
              _table([], [["Grammar classes", "Compares grammar classes and automata.", "7"],
                          ["Chomsky hierarchy", "Regular languages are properly contained in CFLs.", "6"]], page=2)]

    stitched = TableLinearizer._stitch_continuation_tables(blocks)

    assert len(stitched) == 1
    assert [r[0] for r in stitched[0]["rows"]] == ["Regular languages", "Grammar classes", "Chomsky hierarchy"]


def test_headerless_table_on_same_page_stays_separate():
    blocks = [_table(["Criterion", "Description", "Marks"], [["Definition", "Defines TCP.", "2"]], page=1),
              _table([], [["TCP is reliable.", "It uses acknowledgements.", "Yes"]], page=1)]

    assert len(TableLinearizer._stitch_continuation_tables(blocks)) == 2


def test_headerless_table_with_other_width_on_next_page_stays_separate():
    blocks = [_table(["Criterion", "Description", "Marks"], [["Definition", "Defines TCP.", "2"]], page=1),
              _table([], [["TCP is reliable.", "It uses acknowledgements."]], page=2)]

    assert len(TableLinearizer._stitch_continuation_tables(blocks)) == 2


def test_nlp_question_paper_keeps_every_rubric_criterion(monkeypatch):
    # Q1 and Q2 rubric tables and the Q3 comparison table all continue onto the next page
    from pathlib import Path
    paper = Path(__file__).resolve().parents[1] / "Documents" / "test" / "NLP_Comprehensive_Assessment.pdf"
    if not paper.exists():
        pytest.skip("NLP test paper not in this checkout")

    def no_llm(cls, text):
        raise RuntimeError("LLM not used in this test")
    monkeypatch.setattr(AssessmentDocumentParser, "_call_ollama_parser", classmethod(no_llm))

    parsed = AssessmentDocumentParser.parse_document(paper.name, paper.read_bytes())

    assert parsed["total_marks"] == 60
    assert [(q["max_marks"], len(q["criteria"])) for q in parsed["questions"]] == [(20, 3), (20, 3), (20, 3)]
    assert "Column 1" not in " ".join(q["question_text"] for q in parsed["questions"])


# Math pasted from a rendered page appears twice: the visible rendering (superscripts flattened, "∣" bars)
# followed by its TeX source. Student F's correct comparison-table rows were flagged as contradictions.

@pytest.mark.parametrize("doubled, single", [
    ("O(∣G∣+∣N∣log ∣N∣) O(|G| + |N|\\log |N|)", "O(|G| + |N|log |N|)"),
    ("O(∣VD∣2n3) O(|V_D|^2n^ 3)", "O(|V_D|^2n^ 3)"),
    ("O(n3)O(n^3)", "O(n^3)"),
    ("tree extraction in O(n)O(n) from parse forest", "tree extraction in O(n) from parse forest"),
    ("SPACE((log n)2)SPACE((\\l og n)^2)", "SPACE((log n)^2)"),
    ("SPACE((log⁡n)2)SPACE((\\log n)^2)", "SPACE((log n)^2)"),
])
def test_doubled_math_rendering_is_collapsed(doubled, single):
    assert GradingEngine._collapse_doubled_math(doubled) == single


@pytest.mark.parametrize("text", ["between O(n) O(n^2) steps", "f(x)g(x) is a product", "O(n log n)"])
def test_different_adjacent_formulas_are_kept(text):
    assert GradingEngine._collapse_doubled_math(text) == text


STUDENT_F_PARSING_ROWS = "\n".join([
    "For Parsing Algorithm CKY Algorithm, Grammar Input Requirement is Chomsky Normal Form CFG, Time Complexity is "
    "O(∣G∣n3)O(|G|n^3 ), Space Complexity is O(∣G∣n2)O(| G|n^2), and Disambiguation or Forest Extraction is "
    "Bottom-up chart; tree extraction in O(n)O(n) from parse forest.",
    "For Parsing Algorithm Earley Algorithm, Grammar Input Requirement is Arbitrary Context-Free Grammar, Time "
    "Complexity is O(∣G∣n3)O(|G|n^3 ), Space Complexity is O(∣G∣n2)O(| G|n^2), and Disambiguation or Forest "
    "Extraction is Dotted rules with Initializer, Predictor, Scanner, Completer.",
    "For Parsing Algorithm Knuth PCFG Search, Grammar Input Requirement is Weighted Parse Forest PCFG, Time "
    "Complexity is O(∣G∣+∣N∣log ∣N∣) O(|G| + |N|\\log |N|), Space Complexity is O(∣G∣)O(|G| ), and "
    "Disambiguation or Forest Extraction is Generalizes Dijkstra's shortest-path algorithm to find the most probable parse.",
    "For Parsing Algorithm Bilexical 2-LCFG Parser, Grammar Input Requirement is Lexicalized Binary CFG, Time "
    "Complexity is O(∣VD∣3n4)O(|V_ D|^3n^4), Space Complexity is O(∣VD∣2n3) O(|V_D|^2n^ 3), and Disambiguation "
    "or Forest Extraction is Hook items temporarily omit boundary index to save an O(n)O(n) factor.",
    "For Parsing Algorithm Projective Dependency PPDG, Grammar Input Requirement is Edge-Factored Dependency Model, "
    "Time Complexity is O(n3)O(n^3), Space Complexity is O(n2)O(n^2), and Disambiguation or Forest Extraction is "
    "Split-head left and right dependents; independent of grammar size.",
])

NLP_Q3_TABLE_CRITERION = (
    "CKY Algorithm: Chomsky Normal Form CFG; Time: O(|G| n³); Space: O(|G| n²); Bottom-up chart; tree extraction in "
    "O(n) from parse forest. Earley Algorithm: Arbitrary Context-Free Grammar; Time: O(|G| n³); Space: O(|G| n²); "
    "Dotted rules with Initializer, Predictor, Scanner, Completer. Knuth PCFG Search: Weighted Parse Forest PCFG; "
    "Time: O(|G| + |N| log |N|); Space: O(|G|); Generalizes Dijkstra's shortest-path algorithm to find the most "
    "probable parse. Bilexical 2-LCFG Parser: Lexicalized Binary CFG; Time: O(|V_D|³ n⁴); Space: O(|V_D|² n³); Hook "
    "items temporarily omit boundary index to save an O(n) factor. Projective Dependency PPDG: Edge-Factored "
    "Dependency Model; Time: O(n³); Space: O(n²); Split-head left and right dependents; independent of grammar size."
)


def test_correct_table_rows_with_doubled_math_are_not_contradictions(offline_grading):
    crit = _grade_single_criterion(
        question="Compare the tabular and lexicalized parsing algorithms.",
        model_answer=NLP_Q3_TABLE_CRITERION,
        description=NLP_Q3_TABLE_CRITERION,
        student_text=STUDENT_F_PARSING_ROWS,
    )

    assert crit.contradictions_detected == []
    assert crit.awarded_marks == crit.max_marks


# ---------------------------------------------------------------------------------------------
# Found in the second review of PR #4: inputs that main handled and this branch broke (items 1-25)
# ---------------------------------------------------------------------------------------------

def _md(headers, *rows):
    lines = [headers, ["---"] * len(headers), *rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


# 1. Explaining every listed item earns the marks; naming them still does not

ATTACKS_CRITERION = "Describes common network attacks, including phishing, malware and denial of service."
ATTACKS_MODEL_ANSWER = (
    "Phishing tricks users into revealing credentials through fake messages. Malware is malicious software that "
    "damages systems or steals data. Denial of service floods a server with traffic so that legitimate users "
    "cannot reach it.")


def test_explaining_every_listed_item_earns_full_marks(offline_grading):
    crit = _grade_single_criterion(
        question="Describe common network attacks.", model_answer=ATTACKS_MODEL_ANSWER, description=ATTACKS_CRITERION,
        student_text="Phishing uses fake emails to trick people into giving away their passwords. Malware is harmful "
                     "software such as viruses that infects computers and steals information. Denial of service "
                     "overwhelms a server with requests so real users cannot access it.")

    assert crit.awarded_marks == crit.max_marks


@pytest.mark.parametrize("student_text", [
    "Phishing, malware, denial of service.",
    "Common network attacks include phishing, malware and denial of service.",
    "The three attacks are phishing, malware, and denial of service. All of them are very common and important.",
    "There are many network attacks today. These include phishing, malware and denial of service. They are "
    "dangerous for companies.",
])
def test_only_naming_the_listed_items_is_not_full_marks(offline_grading, student_text):
    crit = _grade_single_criterion(
        question="Describe common network attacks.", model_answer=ATTACKS_MODEL_ANSWER,
        description=ATTACKS_CRITERION, student_text=student_text)

    assert crit.awarded_marks < crit.max_marks


SERVICES_ANSWER = (
    "Confidentiality keeps data readable only by authorised people. Integrity makes sure records are not changed "
    "by outsiders. Availability keeps the system running whenever users need it.")
SERVICES_MODEL_ANSWER = (
    "Authentication verifies identity. Access control limits what users may do. Confidentiality keeps data readable "
    "only by authorised people. Integrity prevents improper changes. Nonrepudiation stops a sender denying a "
    "message. Availability keeps the system usable.")


def test_explaining_half_of_a_required_list_is_not_full_marks(offline_grading):
    crit = _grade_single_criterion(
        question="Describe the security services.", model_answer=SERVICES_MODEL_ANSWER,
        description="Explains the security services, including authentication, access control, confidentiality, "
                    "integrity, nonrepudiation and availability.",
        student_text=SERVICES_ANSWER)

    assert 0.4 * crit.max_marks <= crit.awarded_marks < 0.85 * crit.max_marks


@pytest.mark.parametrize("intro", ["such as", "including any three of", "including at least three of", "including examples like"])
def test_explaining_three_of_many_examples_is_full_marks(offline_grading, intro):
    crit = _grade_single_criterion(
        question="Describe the security services.", model_answer=SERVICES_MODEL_ANSWER,
        description=f"Explains security services, {intro} authentication, access control, confidentiality, "
                    "integrity, nonrepudiation and availability.",
        student_text=SERVICES_ANSWER)

    assert crit.awarded_marks == crit.max_marks


# 2. Negating a word such as "unique" or "stateless" is a contradiction

@pytest.mark.parametrize("rubric, student", [
    ("Unique", "Not unique"), ("Stateless", "Not stateless"), ("Lossless", "It is not lossless"),
    ("Universal", "Not universal"), ("Not unique", "Unique"),
])
def test_negated_form_of_the_same_word_is_a_conflict(rubric, student):
    assert GradingEngine._attribute_value_relation(rubric, student) == "conflict"


@pytest.mark.parametrize("rubric, student", [
    ("Connectionless", "No connection setup"), ("Unreliable", "Unreliable, no retransmission"),
    ("Unordered", "Not ordered"),
])
def test_privative_word_and_its_paraphrase_are_not_a_conflict(rubric, student):
    assert GradingEngine._attribute_value_relation(rubric, student) != "conflict"


def test_not_stateless_loses_the_marks_for_stateless(offline_grading):
    rubric = _md(["Protocol", "State", "Transport"], ["HTTP", "Stateless", "TCP"])
    crit = _grade_single_criterion(
        question="Describe HTTP.", model_answer=rubric, description=rubric,
        student_text=_md(["Protocol", "State", "Transport"], ["HTTP", "Not stateless", "TCP"]))

    assert crit.contradictions_detected
    assert crit.awarded_marks == 0


# 3. Opposite short cells conflict; differently worded cells that agree do not

@pytest.mark.parametrize("rubric, student", [
    ("Fastest", "Slowest"), ("Warm-blooded", "Cold-blooded"), ("Internal", "External"),
    ("High throughput", "Low throughput"),
])
def test_opposite_short_cells_are_a_conflict(rubric, student):
    assert GradingEngine._attribute_value_relation(rubric, student) == "conflict"


@pytest.mark.parametrize("rubric, student", [
    ("Reliable", "Guaranteed delivery"), ("Fast", "Quick"), ("Hair or fur", "Body hair"),
    ("Volatile", "Loses data on power-off"), ("Low latency", "High speed"),
    # NLI alone is sure that these exclude each other
    ("Queue", "First in first out"), ("Compiler", "Translates whole program"), ("Cold-blooded", "Ectothermic"),
    ("Attribute", "Column"),
])
def test_paraphrased_short_cells_are_not_a_conflict(rubric, student):
    assert GradingEngine._attribute_value_relation(rubric, student) != "conflict"


def test_opposite_cell_in_a_wide_table_is_reported(offline_grading):
    def row(speed):
        return _md(["Memory", "Speed", "Location", "Volatile"], ["Cache", speed, "Inside the CPU", "Yes"])
    crit = _grade_single_criterion(question="Compare memory types.", model_answer=row("Fastest"),
                                   description=row("Fastest"), student_text=row("Slowest"))

    assert crit.contradictions_detected
    assert crit.awarded_marks == 0


# 4. Complexity bounds written with other variables are math too

@pytest.mark.parametrize("a, b", [("O(VE) time", "O(V) time"), ("O(mn)", "O(m)"), ("O(h)", "O(n)"),
                                  ("Theta(VE)", "Theta(V)"), ("O(rows * cols)", "O(rows + cols)")])
def test_complexity_in_any_variables_can_conflict(a, b):
    assert GradingEngine._has_conflicting_math_expressions(a, b) is True


@pytest.mark.parametrize("a, b", [("O(mn) time", "O(nm) time"), ("O(VE)", "O(V*E)"), ("O(size)", "O(n)"),
                                  ("O(constant)", "O(1)")])
def test_same_bound_written_differently_does_not_conflict(a, b):
    assert GradingEngine._has_conflicting_math_expressions(a, b) is False


def test_long_unclosed_bound_is_checked_quickly():
    import time as _time
    start = _time.perf_counter()

    GradingEngine._has_conflicting_math_expressions("O(" + "a+" * 20000, "O(n)")

    assert _time.perf_counter() - start < 1.0


# 5. Listed items that end in a bracket, and plurals

def test_complexity_items_are_found_in_the_answer():
    ratio, matched, missing = GradingEngine._evaluate_enumeration_coverage(
        ["O(n log n)", "O(n^2)", "O(log n)"],
        "Merge sort costs O(n log n) while bubble sort costs O(n^2) and a search costs O(log n) only.")

    assert ratio == 1.0 and missing == []


def test_enumeration_item_matches_its_plural_but_not_part_of_a_word(monkeypatch):
    import numpy as _np
    from backend.app.services.models_loader import ModelsLoader
    # Unrelated embeddings, so only the text match can count
    monkeypatch.setattr(ModelsLoader, "encode_texts",
                        classmethod(lambda cls, texts, *a, **k: _np.eye(2)[[0 if t in ITEMS else 1 for t in texts]]))
    ITEMS = ["router", "battery", "port"]

    _, matched, missing = GradingEngine._evaluate_enumeration_coverage(
        ITEMS, "It needs two routers with spare batteries for transport.")

    assert matched == ["router", "battery"] and missing == ["port"]


# 6. A generic requirement is a marking instruction; named content is still graded

@pytest.mark.parametrize("sentence", [
    "The answer must include relevant examples.", "The answer must contain a neat labelled diagram.",
    "The answer must include examples and diagrams where appropriate.", "The answer must include definitions.",
])
def test_generic_requirement_is_a_marking_instruction(sentence):
    assert GradingEngine._is_administrative_sentence(sentence) is True


@pytest.mark.parametrize("sentence", [
    "The answer must include the role of acknowledgements.", "The answer must include a definition of entropy.",
    "The answer must mention examples of lossy compression.",
    "The answer must include relevant examples and the role of the kernel.",
])
def test_requirement_naming_content_is_graded(sentence):
    assert GradingEngine._is_administrative_sentence(sentence) is False


# 7. Only a rendering followed by its source is one formula

@pytest.mark.parametrize("text", ["P(A)P(A)", "P(A)P(a)", "O(2n) O(2^n)", "O(n)\nO(n)", "O(n2)\nO(n^2)", "O(n) O(n)"])
def test_products_and_separate_formulas_are_not_collapsed(text):
    assert GradingEngine._collapse_doubled_math(text) == text


@pytest.mark.parametrize("doubled, single", [("O(2n)O(2^n)", "O(2^n)"), ("O(n2) O(n^2)", "O(n^2)"),
                                             ("P(A∣B)P(A|B)", "P(A|B)")])
def test_rendering_followed_by_source_is_collapsed(doubled, single):
    assert GradingEngine._collapse_doubled_math(doubled) == single


# 8-11. Splitting answers between questions

OS4_QUESTIONS = [
    {"id": f"q{i}", "question_order": i, "question_text": q, "model_answer": a,
     "criteria": [{"name": "Core", "description": q, "max_marks": 5.0}]}
    for i, (q, a) in enumerate([
        ("What is a process?", "A process is a program in execution."),
        ("What is a deadlock?", "A deadlock is a circular wait among processes."),
        ("What is paging?", "Paging divides memory into fixed-size frames."),
        ("What is a semaphore?", "A semaphore is an integer used for synchronization.")], 1)]
# Answers whose wording does not name their question, so only the labels say where they belong
OS4_ANSWERS = ["It is a running program with its own memory.",
               "This happens when each one holds something another one needs.",
               "It splits things into equal-sized blocks.",
               "It is a counter that controls access by processes."]


def _assert_each_answer_in_its_question(text, orders=(1, 2, 3, 4)):
    slices = AnswerSegmenter.segment_submission(text, OS4_QUESTIONS)
    assert slices == {f"q{i}": (OS4_ANSWERS[i - 1] if i in orders else "") for i in (1, 2, 3, 4)}


@pytest.mark.parametrize("prefix", ["", "Name: Asha Rao\nRoll No: 12\n"])
@pytest.mark.parametrize("style", ["{}. ", "{}) ", "({}) "])
def test_numbered_answers_without_blank_lines_reach_their_questions(prefix, style):
    _assert_each_answer_in_its_question(
        prefix + "\n".join(style.format(i) + a for i, a in enumerate(OS4_ANSWERS, 1)))


def test_numbered_answers_that_skip_a_question_reach_their_questions():
    _assert_each_answer_in_its_question(
        "\n".join(f"{i}. {OS4_ANSWERS[i - 1]}" for i in (1, 3, 4)), orders=(1, 3, 4))


@pytest.mark.parametrize("intro", ["Normalization is the process of organizing relational tables to reduce redundancy.",
                                   "Normalization forms:", "Normalization of relational tables"])
def test_list_after_an_introduction_is_not_question_numbers(intro):
    text = (f"{intro}\n1. First normal form requires atomic attribute values.\n"
            "2. Second normal form removes partial dependencies on a composite key.\n\n"
            "ACID properties guarantee atomicity, consistency, isolation and durability for every transaction.")

    slices = AnswerSegmenter.segment_submission(text, DB_QUESTIONS)

    assert "Second normal form" in slices["q_norm"]
    assert "Second normal form" not in slices["q_acid"]


def test_wrapped_paragraphs_stay_whole_when_a_question_is_skipped():
    process = ("A process is a program in execution. It has its own\naddress space and registers, and the scheduler\n"
               "switches between them to share the processor.")
    paging = ("Paging divides memory into fixed-size frames, so\nprocesses can be placed anywhere and the table\n"
              "keeps the mapping used on each access.")

    slices = AnswerSegmenter.segment_submission(process + "\n\n" + paging, OS4_QUESTIONS)

    assert slices == {"q1": process, "q2": "", "q3": paging, "q4": ""}


def test_wrapped_lines_in_one_block_are_not_separated_from_their_sentence():
    text = ("A process is a program in execution with its own\naddress space and registers.\n"
            "Paging divides memory into fixed-size frames, so\nprocesses can be placed anywhere in memory.")

    slices = AnswerSegmenter.segment_submission(text, OS4_QUESTIONS)

    assert "processes can be placed anywhere" in slices["q3"]
    assert "processes can be placed anywhere" not in slices["q1"]


@pytest.mark.parametrize("label", ["Answer {}: ", "Ans {}) ", "Answer {}. "])
def test_answer_letter_labels_mark_questions(label):
    _assert_each_answer_in_its_question(
        "\n".join(label.format("ABCD"[i]) + a for i, a in enumerate(OS4_ANSWERS)))


def test_labels_after_non_breaking_spaces_are_found():
    text = f"Q1. {OS4_ANSWERS[0]}\n\u00a0\u00a0Q2. {OS4_ANSWERS[1]}\n\u00a0Q3: {OS4_ANSWERS[2]}\n\u2003Question 4. {OS4_ANSWERS[3]}"

    _assert_each_answer_in_its_question(text)


# 12-23. Reading question papers and rubrics

def _questions(doc):
    return [(q["question_text"], [(c["name"], c["max_marks"]) for c in q["criteria"]]) for q in _parse(doc)["questions"]]


def test_numbered_instructions_are_not_questions_when_the_paper_has_question_headers():
    assert _questions("Final Exam\n1. Write your roll number on every sheet.\n2. Show all working.\n"
                      "Question 1: Define TCP.\nRubric:\n- Definition (4 marks): TCP is reliable\n"
                      "Question 2: Define UDP.\nRubric:\n- Definition (6 marks): UDP is fast\n") == [
        ("Define TCP.", [("Definition", 4.0)]), ("Define UDP.", [("Definition", 6.0)])]


@pytest.mark.parametrize("header", ["Question 1: How do you normalise a table?", "1. Explain how you normalise a table."])
def test_numbered_steps_in_a_model_answer_are_not_questions(header):
    parsed = _parse(f"{header}\nModel Answer:\nFollow these steps\n1. Identify the keys.\n2. List the dependencies.\n"
                    "3. Write the decomposed tables.\nRubric:\n- Steps (4 marks): Gives the steps\n")

    assert len(parsed["questions"]) == 1
    assert "3. Write the decomposed tables." in parsed["questions"][0]["model_answer"]


def test_bare_numbered_question_after_a_numbered_model_answer_is_a_question():
    parsed = _parse("1. Explain normalisation.\nModel Answer:\n1. Identify the keys.\n2. List the dependencies.\n"
                    "3. Write the tables.\nRubric:\n- Steps (4 marks): Gives the steps\n"
                    "2. Define a key.\nModel Answer: A key identifies a row.\nRubric:\n- Key (2 marks): Defines a key\n")

    assert [q["question_text"] for q in parsed["questions"]] == ["Explain normalisation.", "Define a key."]


def test_question_numbered_after_the_last_step_of_a_model_answer_is_a_question():
    qs = _parse("1. Define A.\nAnswer: a\n2. How do you do B?\nAnswer:\n1. first\n2. second\n"
                "3. Define C.\nAnswer: c\n")["questions"]

    assert [q["question_text"] for q in qs] == ["Define A.", "How do you do B?", "Define C."]
    assert qs[1]["model_answer"] == "1. first\n\n2. second"


def test_steps_are_not_questions_when_the_paper_has_no_rubric():
    qs = _parse("1. Explain normalisation.\nAnswer:\n1. Identify the keys.\n2. List the dependencies.\n"
                "3. Write the tables.\n2. Define a key.\nAnswer: A key identifies a row.\n")["questions"]

    assert [q["question_text"] for q in qs] == ["Explain normalisation.", "Define a key."]
    assert "2. List the dependencies." in qs[0]["model_answer"]


def test_question_after_the_last_step_is_found_across_a_page_break(monkeypatch):
    pages = ["1. Define A.\nAnswer: a\n2. How do you do B?\nAnswer:\n1. first\n2. second\n3. Define C.", "Answer: c"]
    monkeypatch.setattr(TableLinearizer, "extract_document_blocks",
                        classmethod(lambda cls, *a, **k: [{"type": "text", "text": t} for t in pages]))

    assert [q["question_text"] for q in _parse("x")["questions"]] == ["Define A.", "How do you do B?", "Define C."]


@pytest.mark.parametrize("line, answer", [
    ("Answer - 32 bits are used", "32 bits are used"), ("Answer: 32", "32"), ("Answer 1 - 32 bits", "32 bits"),
])
def test_model_answer_that_starts_with_a_number(line, answer):
    q = _parse(f"Question 1: How many bits?\n{line}\nRubric:\n- Bits (2 marks): 32\n")["questions"][0]

    assert (q["question_text"], q["model_answer"]) == ("How many bits?", answer)


@pytest.mark.parametrize("line", ["Answer 2-3 of the following.", "Answer 3 of these."])
def test_instruction_to_answer_some_parts_is_not_a_model_answer(line):
    q = _parse(f"Question 1: Networks.\n{line}\nRubric:\n- Core (2 marks): aa\n")["questions"][0]

    assert line in q["question_text"]


@pytest.mark.parametrize("headers, rows, expected", [
    (["Criterion", "Description", "Weight (%)", "Marks"], [["A", "aa", "40", "8"], ["B", "bb", "60", "12"]],
     [("A", "aa", 8.0), ("B", "bb", 12.0)]),
    (["Criterion", "Description", "Marks", "Weightage"], [["A", "aa", "8", "40%"], ["B", "bb", "12", "60%"]],
     [("A", "aa", 8.0), ("B", "bb", 12.0)]),
    (["Criteria (20 marks)", "Description", "Marks"], [["1. A", "aa", "8"], ["2. B", "bb", "12"]],
     [("1. A", "aa", 8.0), ("2. B", "bb", 12.0)]),
    (["Criterion", "Description", "Weight"], [["A", "aa", "4"], ["B", "bb", "6"]], [("A", "aa", 4.0), ("B", "bb", 6.0)]),
    (["Criterion", "Description", "Allocation (marks)"], [["A", "aa", "4"]], [("A", "aa", 4.0)]),
    (["Topic/Concept", "Description", "Marks"], [["TCP", "Explains the handshake", "4"]],
     [("TCP", "Explains the handshake", 4.0)]),
    (["Concept", "Description", "Marks"], [["TCP", "Explains the handshake", "4"]],
     [("TCP", "Explains the handshake", 4.0)]),
])
def test_rubric_marks_name_and_description_columns(headers, rows, expected):
    criteria = AssessmentDocumentParser._parse_rubric_table(headers, rows)

    assert [(c["name"], c["description"], c["max_marks"]) for c in criteria] == expected


@pytest.mark.parametrize("headers, rows", [
    (["Criterion", "Excellent (4 points)", "Good (2 points)"],
     [["Clarity", "Very clear writing", "Mostly clear"], ["Evidence", "Uses 3 sources", "Uses 1 source"]]),
    (["Criterion", "Good (2 points)", "Excellent (4 points)"],
     [["Clarity", "Mostly clear", "Very clear writing"], ["Evidence", "Uses 1 source", "Uses 3 sources"]]),
])
def test_level_based_rubric_uses_its_top_level(headers, rows):
    criteria = AssessmentDocumentParser._parse_rubric_table(headers, rows)

    assert [(c["name"], c["description"], c["max_marks"]) for c in criteria] == [
        ("Clarity", "Very clear writing", 4.0), ("Evidence", "Uses 3 sources", 4.0)]


@pytest.mark.parametrize("answer_header, rubric_header", [
    ("Model Answer 1:", "Rubric for Question 1:"), ("Answer 1 -", "Rubric 1:"),
    ("Model Answer for Q1 (4 marks):", "Marking Scheme for Q1 (4 marks):"),
])
def test_numbered_model_answer_and_rubric_headers(answer_header, rubric_header):
    q = _parse(f"Question 1: Define TCP.\n{answer_header} TCP is reliable.\n{rubric_header}\n"
               "- Definition (4 marks): Defines TCP\n")["questions"][0]

    assert (q["question_text"], q["model_answer"]) == ("Define TCP.", "TCP is reliable.")
    assert [(c["name"], c["max_marks"]) for c in q["criteria"]] == [("Definition", 4.0)]


def test_numbered_answers_and_rubrics_after_all_questions_go_to_their_question():
    qs = _parse("Question 1: Define TCP.\nQuestion 2: Define UDP.\n"
                "Model Answer 1: TCP is reliable.\nRubric for Question 1:\n- Reliable (4 marks): Says TCP is reliable\n"
                "Model Answer 2: UDP is fast.\nRubric for Question 2:\n- Fast (6 marks): Says UDP is fast\n")["questions"]

    assert [(q["model_answer"], q["max_marks"]) for q in qs] == [("TCP is reliable.", 4.0), ("UDP is fast.", 6.0)]


@pytest.mark.parametrize("repeat_header", [True, False])
def test_table_over_three_pages_is_stitched_whole(repeat_header):
    header = ["Criterion", "Description", "Marks"]
    blocks = [_table(header, [["A", "First part of the rubric", "5"]], page=1)]
    for page, row in ((2, ["B", "Second part of the rubric", "10"]), (3, ["C", "Third part of the rubric", "6"]),
                      (4, ["D", "Fourth part of the rubric", "4"])):
        blocks.append(_table(header, [row], page=page) if repeat_header else _table(row, [], page=page))

    stitched = TableLinearizer._stitch_continuation_tables(blocks)

    assert len(stitched) == 1
    assert [r[0] for r in stitched[0]["rows"]] == ["A", "B", "C", "D"]


@pytest.mark.parametrize("header", [
    ["Criterion", "Description of what a full answer should cover", "Marks"],
    ["Criterion", "Expected content; partial answers get half", "Marks"],
])
def test_rubric_header_with_a_long_column_title_is_kept(header):
    headers, rows = TableLinearizer._split_header_row([header, ["Definition", "Defines TCP", "8"]])

    assert headers == header
    assert rows == [["Definition", "Defines TCP", "8"]]


def test_rubric_data_row_that_mentions_criteria_and_marks_is_not_a_header():
    row = ["Evaluation criteria", "Explains how the criteria are weighed; full marks need an example of each.", "7"]

    assert TableLinearizer._split_header_row([row, ["B", "bb", "3"]]) == ([], [row, ["B", "bb", "3"]])


@pytest.mark.parametrize("first_line", ["Question 1", "Question 1 (2 marks)", "Question 1: (2 marks)"])
def test_question_label_under_a_question_number_is_the_same_question(first_line):
    assert _questions(f"{first_line}\nQuestion: Define TCP.\nRubric:\n- Definition (2 marks): Defines TCP\n"
                      "Question 2\nQuestion: Define UDP.\nRubric:\n- Definition (3 marks): Defines UDP\n")[-1] == (
        "Define UDP.", [("Definition", 3.0)])
    assert len(_questions(f"{first_line}\nQuestion: Define TCP.\nRubric:\n- Definition (2 marks): Defines TCP\n"
                          "Question 2\nQuestion: Define UDP.\nRubric:\n- Definition (3 marks): Defines UDP\n")) == 2


def test_word_starting_with_q_and_a_hyphen_is_not_a_question():
    qs = _questions("Question 1: Explain reinforcement learning.\nQ-learning is an off-policy method.\n"
                    "Rubric:\n- Definition (4 marks): Defines RL\nQuestion 2: Define SARSA.\n"
                    "Rubric:\n- Definition (6 marks): Defines SARSA\n")

    assert [text for text, _ in qs] == ["Explain reinforcement learning.\n\nQ-learning is an off-policy method.",
                                        "Define SARSA."]


def test_question_with_a_spaced_dash_is_still_a_question():
    assert [t for t, _ in _questions("Q - Define TCP.\nAnswer: TCP is reliable.\nQ - Define UDP.\nAnswer: UDP is fast.\n")] == [
        "Define TCP.", "Define UDP."]


END_OF_PAPER = ("Question 1: Define TCP reliability.\nModel Answer: TCP uses acknowledgements and retransmission.\n"
                "Question 2: Explain symmetric encryption.\nModel Answer: AES uses one shared secret key.\n\n")


@pytest.mark.parametrize("table", [
    _md(["Criterion", "Description", "Marks"], ["Q1 Acks", "States acks", "2"], ["Q1 Resend", "States resend", "2"],
        ["Q2 Key", "States key", "2"], ["Q2 Example", "Gives one", "2"]),
    _md(["Question", "Criterion", "Description", "Marks"], ["1", "Acks", "States acks", "2"],
        ["", "Resend", "States resend", "2"], ["2", "Key", "States key", "2"], ["", "Example", "Gives one", "2"]),
    _md(["Criterion", "Description", "Marks"], ["Acks", "Mentions acknowledgements", "2"],
        ["Resend", "Mentions retransmission", "2"], ["Key", "Says one shared key is used", "2"],
        ["Example", "Gives AES as an example", "2"]),
])
def test_end_of_paper_rubric_rows_go_to_their_questions(table):
    parsed = _parse(END_OF_PAPER + table)

    assert parsed["total_marks"] == 8
    assert [[c["name"] for c in q["criteria"]] for q in parsed["questions"]] == [["Acks", "Resend"], ["Key", "Example"]]


def test_rubric_table_of_the_last_question_stays_with_it():
    parsed = _parse(END_OF_PAPER + _md(["Criterion", "Description", "Marks"], ["Key", "Says one shared key is used", "2"],
                                       ["Example", "Gives AES as an example", "1"], ["Clarity", "Is well written", "1"]))

    assert [c["name"] for c in parsed["questions"][1]["criteria"]] == ["Key", "Example", "Clarity"]


@pytest.mark.parametrize("bullet, expected", [
    ("- Accuracy (2 marks)- states it is reliable", ("Accuracy", "states it is reliable", 2.0)),
    ("- Accuracy (2 marks)-states it is reliable", ("Accuracy", "states it is reliable", 2.0)),
    ("- Accuracy- states it is reliable (2 marks)", ("Accuracy", "states it is reliable", 2.0)),
    ("- Pre- and post-conditions (3 marks): lists both", ("Pre- and post-conditions", "lists both", 3.0)),
    ("- Cross-validation (3 marks): explains k-fold", ("Cross-validation", "explains k-fold", 3.0)),
])
def test_bullet_criterion_separators(bullet, expected):
    c = AssessmentDocumentParser._parse_bullet_criterion(bullet)

    assert (c["name"], c["description"], c["max_marks"]) == expected


@pytest.mark.parametrize("row, expected", [
    ("| DFA | 2^|Q| | Deterministic |", ["DFA", "2^|Q|", "Deterministic"]),
    ("| NFA | |Q| | Nondeterministic |", ["NFA", "|Q|", "Nondeterministic"]),
    ("|PDA|2^|Q||Stack|", ["PDA", "2^|Q|", "Stack"]),
])
def test_cardinality_bars_outside_brackets_do_not_add_columns(row, expected):
    doc = f"| Automaton | States | Type |\n| --- | --- | --- |\n{row}"

    table = next(b for b in TableLinearizer._parse_text_blocks(doc) if b["type"] == "table")
    assert table["rows"] == [expected]
    assert TableLinearizer.linearize_markdown_tables(doc) == (
        f"For Automaton {expected[0]}, States is {expected[1]}, and Type is {expected[2]}.")


# 24. CSV marks survive an edit of the assessment, which gives its questions new ids

def _csv_cells(monkeypatch, assessment_questions, results):
    import csv as _csv, io as _io
    from backend.app.models import AssessmentQuestionResponse
    criteria = [RubricCriterionResponse(id=f"c{i}", order_index=i, name=name, description="d", max_marks=5.0, question_id=qid)
                for i, (qid, _, name) in enumerate(assessment_questions, 1)]
    questions = [AssessmentQuestionResponse(id=qid, assessment_id="a", question_order=i, question_text=text, max_marks=5.0)
                 for i, (qid, text, _) in enumerate(assessment_questions, 1)]
    assessment = AssessmentResponse(id="a", title="t", question="Q1", model_answer="", total_marks=10.0, doc_scope="ALL",
                                    created_at="", updated_at="", criteria=criteria, questions=questions)
    item = BatchItemResult(filename="s.txt", status="completed", total_score=6.0, max_score=10.0, percentage=60.0,
                           requires_teacher_review=False, question_results=results,
                           criterion_breakdown=[c for q in results for c in q.criterion_breakdown])
    job = BatchJobResponse(batch_id="csv", assessment_id="a", assessment_title="t", total_files=1, completed=1,
                           status="completed", created_at="2026-12-04T00:00:00Z", results=[item])
    monkeypatch.setattr(BatchManager, "get_batch", classmethod(lambda cls, batch_id: job))
    rows = list(_csv.reader(_io.StringIO(BatchManager.generate_csv_report("csv", assessment))))
    return dict(zip(rows[0], rows[1]))


def test_batch_csv_keeps_marks_after_the_assessment_is_edited(monkeypatch):
    cells = _csv_cells(monkeypatch, [("new-1", "Q1", "Core"), ("new-2", "Q2 reworded", "Core")],
                       [_question("old-1", 1, _crit("Core", 5.0)), _question("old-2", 2, _crit("Core", 1.0))])

    assert (cells["Q1 Core (Awarded)"], cells["Q2 Core (Awarded)"]) == ("5.00", "1.00")


def test_batch_csv_follows_the_question_text_when_questions_are_reordered(monkeypatch):
    cells = _csv_cells(monkeypatch, [("new-1", "Q2", "Core"), ("new-2", "Q1", "Core")],
                       [_question("old-1", 1, _crit("Core", 5.0)), _question("old-2", 2, _crit("Core", 1.0))])

    assert (cells["Q1 Core (Awarded)"], cells["Q2 Core (Awarded)"]) == ("1.00", "5.00")


def test_batch_csv_position_match_does_not_replace_a_question_matched_by_text(monkeypatch):
    # "Q1" moved to second place and the old Q2 was replaced by a new first question
    cells = _csv_cells(monkeypatch, [("new-1", "Brand new", "Core"), ("new-2", "Q1", "Core")],
                       [_question("old-1", 1, _crit("Core", 5.0)), _question("old-2", 2, _crit("Core", 1.0))])

    assert cells["Q2 Core (Awarded)"] == "5.00"


# 25. A stalled Ollama costs one timeout, and the configured context size is used

@pytest.mark.parametrize("error", ["ReadTimeout", "ConnectError"])
def test_batch_feedback_stops_after_ollama_stalls(monkeypatch, error):
    import httpx as _httpx
    calls = []

    class StalledClient:
        def post(self, url, json=None, timeout=None):
            calls.append(timeout)
            raise getattr(_httpx, error)("stalled")

    monkeypatch.setattr(LLMFeedbackService, "get_client", classmethod(lambda cls: StalledClient()))

    result = LLMFeedbackService.generate_batch_criteria_feedback(
        [_batch_item(f"qid-{i}", "Core") for i in range(12)], feedback_mode="llm")

    assert len(calls) == 1
    assert all(result[f"qid-{i}:Core"] for i in range(12))


@pytest.mark.parametrize("num_ctx", [1024, 4096])
def test_batch_feedback_requests_use_and_fit_the_configured_context(monkeypatch, num_ctx):
    from backend.app.config import settings
    monkeypatch.setattr(settings, "OLLAMA_FEEDBACK_NUM_CTX", num_ctx)
    items = [_batch_item(f"qid-{i}", f"Criterion {i}") for i in range(6)]
    for item in items:
        item["missing_concepts"] = [f"Explains step {n} of the protocol, how it affects delivery, ordering and flow control, "
                                    "and why the receiver depends on it when segments are lost or reordered" for n in range(3)]

    requests = LLMFeedbackService._build_batch_feedback_requests(items)

    assert sum(len(r["key_map"]) for r in requests) == 6
    for r in requests:
        assert r["options"]["num_ctx"] == num_ctx
        assert len(r["prompt"]) / 4 + r["options"]["num_predict"] <= num_ctx
