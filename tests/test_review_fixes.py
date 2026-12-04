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
