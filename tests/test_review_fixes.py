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


def test_batch_csv_keeps_same_named_criteria_of_each_question_apart():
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
    BatchManager._batches["csv-test"] = BatchJobResponse(
        batch_id="csv-test", assessment_id="a", assessment_title="t", total_files=1, completed=1,
        status="completed", created_at="2026-12-04T00:00:00Z", results=[item])
    try:
        import csv as _csv, io as _io
        rows = list(_csv.reader(_io.StringIO(BatchManager.generate_csv_report("csv-test", assessment))))
    finally:
        BatchManager._batches.pop("csv-test", None)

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
