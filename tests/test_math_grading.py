"""
Grading mathematical answers end to end: the engine routes rubric statements holding
equations, expressions or numbers to the equivalence checker instead of NLI, grounds
symbol roles in the retrieved passage, and records how each answer was matched.

Embeddings, NLI and retrieval are mocked (as in test_grading_engine.py), so these tests
exercise the routing and scoring rather than the models.
"""
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.models import AssessmentResponse, EvidenceCitation, RubricCriterionResponse
from backend.app.services.grading.engine import GradingEngine
from backend.app.services.llm_feedback import LLMFeedbackService
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.retriever import HybridRetriever

GRADIENT_CITATION = EvidenceCitation(
    document_id="doc-maths-1",
    document_title="Coordinate Geometry",
    page_number=12,
    snippet="The equation of a straight line is y = mx + c, where m is the gradient and c is the y-intercept.",
    similarity_score=0.93,
)


@pytest.fixture
def nli_pairs(monkeypatch):
    """Mocks the models; returns the list of (premise, hypothesis) pairs NLI was asked about."""
    seen = []

    def encode(texts, **kwargs):
        out = []
        for t in texts:
            v = np.zeros(8, dtype=np.float32)
            v[hash(t.lower()) % 8] = 1.0
            v[0] += 0.5
            out.append(v / np.linalg.norm(v))
        return np.array(out)

    def nli(pairs, **kwargs):
        seen.extend(pairs)
        return [{"entailment": 0.05, "contradiction": 0.05, "neutral": 0.90} for _ in pairs]

    monkeypatch.setattr(ModelsLoader, "encode_texts", encode)
    monkeypatch.setattr(ModelsLoader, "predict_nli_batch", nli)
    monkeypatch.setattr(HybridRetriever, "retrieve_evidence", lambda **kwargs: [GRADIENT_CITATION])
    monkeypatch.setattr(LLMFeedbackService, "generate_criterion_feedback", lambda **kwargs: "Feedback.")
    monkeypatch.setattr(LLMFeedbackService, "generate_overall_feedback", lambda **kwargs: "Overall feedback.")
    return seen


def _assessment(description, model_answer="y = mx + c", answer_type="auto", name="Equation of the line",
                question="Write down the general equation of a straight line."):
    return AssessmentResponse(
        id="math-assess",
        title="Coordinate geometry",
        question=question,
        model_answer=model_answer,
        total_marks=4.0,
        doc_scope="ALL",
        criteria=[RubricCriterionResponse(
            id="crit-1", order_index=1, name=name, description=description, max_marks=4.0,
            answer_type=answer_type,
        )],
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )


def _grade(assessment, student_text):
    return GradingEngine.grade_submission(assessment=assessment, student_text=student_text, feedback_mode="hybrid")


def test_other_symbols_for_the_constants_earn_full_marks(nli_pairs):
    res = _grade(
        _assessment("States the equation of a straight line, y = mx + c."),
        "A straight line has equation y = ax + b, where a is the gradient and b is the intercept.",
    )
    crit = res.criterion_breakdown[0]
    assert crit.awarded_marks == 4.0
    assert crit.contradictions_detected == []
    assert len(crit.math_checks) == 1
    check = crit.math_checks[0]
    assert check.status == "equivalent"
    assert check.mapping == {"a": "m", "b": "c"}
    assert any("y = ax + b" in p for p in crit.present_concepts)
    # The statement was settled by the checker, so NLI never saw it
    assert not any("y = mx + c" in hyp for _, hyp in nli_pairs)
    assert res.provenance["math_engine"].startswith("sympy ")


def test_a_different_curve_earns_nothing_without_a_contradiction_penalty(nli_pairs):
    crit = _grade(
        _assessment("States the equation of a straight line, y = mx + c."),
        "The line is y = ax^2 + b.",
    ).criterion_breakdown[0]
    assert crit.awarded_marks == 0.0
    assert crit.math_checks[0].status == "not_equivalent"
    assert crit.contradictions_detected == []
    assert any("equivalent to y = mx + c" in m for m in crit.missing_concepts)


def test_final_answer_comes_from_the_model_answer(nli_pairs):
    assessment = _assessment(
        "Gives the correct final answer for the speed.",
        model_answer="Using v = u + at with u = 0 and a = 2 m/s^2 for 5 s.\nSo v = 10 m/s.",
        name="Final answer",
        question="A car starts from rest and accelerates at 2 m/s^2 for 5 s. Find its speed.",
    )
    full = _grade(assessment, "v = u + at = 0 + 2(5). The speed is v = 1000 cm/s.").criterion_breakdown[0]
    assert full.awarded_marks == 4.0
    assert full.math_checks[0].status == "equivalent"
    assert "converted" in full.math_checks[0].note

    no_unit = _grade(assessment, "So the speed is v = 10").criterion_breakdown[0]
    assert no_unit.math_checks[0].status == "equivalent_value_unit_issue"
    assert 0.0 < no_unit.awarded_marks < 4.0

    wrong = _grade(assessment, "So the speed is v = 12 m/s").criterion_breakdown[0]
    assert wrong.awarded_marks == 0.0


def test_prose_answer_type_keeps_the_nli_path(nli_pairs):
    crit = _grade(
        _assessment("States the equation of a straight line, y = mx + c.", answer_type="prose"),
        "y = ax + b",
    ).criterion_breakdown[0]
    assert crit.math_checks == []
    assert any("y = mx + c" in hyp for _, hyp in nli_pairs)


def test_unparsable_student_math_falls_back_to_nli(nli_pairs):
    crit = _grade(
        _assessment("States the equation of a straight line, y = mx + c."),
        "y equals m times x plus c",
    ).criterion_breakdown[0]
    assert crit.math_checks == []
    assert any("y = mx + c" in hyp for _, hyp in nli_pairs)


def test_mixed_criterion_sends_only_the_prose_statement_to_nli(nli_pairs, monkeypatch):
    sent_to_nli = []
    original = GradingEngine._collect_forward_nli_pairs.__func__

    def spy(cls, **kwargs):
        sent_to_nli.extend(kwargs["target_propositions"])
        return original(cls, **kwargs)

    monkeypatch.setattr(GradingEngine, "_collect_forward_nli_pairs", classmethod(spy))
    crit = _grade(
        _assessment("States that y = mx + c. Explains that the gradient measures how steep the line is."),
        "y = ax + b. The gradient a tells you how steep the line is.",
    ).criterion_breakdown[0]
    assert [c.status for c in crit.math_checks] == ["equivalent"]
    assert len(sent_to_nli) == 1 and "steep" in sent_to_nli[0]
    # The math half is credited whatever NLI makes of the prose half
    assert crit.awarded_marks >= 2.0


def test_prose_criteria_are_untouched(nli_pairs):
    crit = _grade(
        _assessment("Explains that normalisation reduces redundancy in 3 steps.", model_answer="Normalisation."),
        "Normalisation removes redundancy.",
    ).criterion_breakdown[0]
    assert crit.math_checks == []


def test_kill_switch(nli_pairs, monkeypatch):
    monkeypatch.setattr(settings, "MATH_EQUIVALENCE_ENABLED", False)
    res = _grade(_assessment("States the equation of a straight line, y = mx + c."), "y = ax + b")
    assert res.criterion_breakdown[0].math_checks == []
    assert res.provenance["math_engine"] == "disabled"


# ---------------------------------------------------------------------------
# API: answer_type round-trips and the trace is stored with the grading record
# ---------------------------------------------------------------------------

def test_api_round_trip(nli_pairs):
    client = TestClient(app)
    payload = {
        "title": "Straight lines",
        "question": "Write down the general equation of a straight line.",
        "model_answer": "y = mx + c",
        "total_marks": 4.0,
        "doc_scope": "ALL",
        "criteria": [
            {"name": "Equation", "description": "States the equation y = mx + c.", "max_marks": 3.0,
             "answer_type": "math"},
            {"name": "Meaning", "description": "Explains what the gradient means.", "max_marks": 1.0},
        ],
    }
    created = client.post("/assessments/", json=payload)
    assert created.status_code in (200, 201), created.text
    body = created.json()
    assert [c["answer_type"] for c in body["criteria"]] == ["math", "auto"]

    fetched = client.get(f"/assessments/{body['id']}").json()
    assert fetched["criteria"][0]["answer_type"] == "math"

    graded = client.post("/grading/grade-text", json={
        "assessment_id": body["id"], "student_text": "y = ax + b, where a is the gradient.",
    })
    assert graded.status_code == 200, graded.text
    g = graded.json()
    eq = g["criterion_breakdown"][0]
    assert eq["awarded_marks"] == 3.0
    assert eq["math_checks"][0]["mapping"] == {"a": "m", "b": "c"}

    record = client.get(f"/grading/records/{g['id']}").json()
    assert record["criterion_breakdown"][0]["math_checks"][0]["status"] == "equivalent"


def test_api_rejects_unknown_answer_type():
    client = TestClient(app)
    res = client.post("/assessments/", json={
        "title": "Bad", "question": "Q", "model_answer": "A", "total_marks": 1.0,
        "criteria": [{"name": "C", "description": "D", "max_marks": 1.0, "answer_type": "algebra"}],
    })
    assert res.status_code == 422


def test_explanation_with_a_formula_stays_with_nli(nli_pairs):
    # The proportionality explanation is the point; F = ma alone must not earn it
    statement = ("States Newton's Second Law: acceleration is directly proportional to net force "
                 "and inversely proportional to mass, expressed as F = ma.")
    crit = _grade(_assessment(statement, model_answer="F = ma"), "F = ma").criterion_breakdown[0]
    assert crit.math_checks == []
    # Forced to math, the teacher's choice wins
    crit = _grade(_assessment(statement, model_answer="F = ma", answer_type="math"), "F = m a").criterion_breakdown[0]
    assert [c.status for c in crit.math_checks] == ["equivalent"]


# ---------------------------------------------------------------------------
# Review fixes
# ---------------------------------------------------------------------------

def test_prose_criterion_with_a_result_word_is_not_turned_into_a_number(nli_pairs):
    # "evaluates" and a figure in the model answer used to replace the rubric with
    # "Final answer equivalent to 2.5%", and the student's "1990" then scored 0
    crit = _grade(
        _assessment("Critically evaluates the evidence for the recession.",
                    model_answer="The evidence is mixed. GDP fell 2.5% that year.", name="Evaluation"),
        "In 1990 the evidence pointed both ways, as unemployment and output diverged.",
    ).criterion_breakdown[0]
    assert crit.math_checks == []


def test_context_numbers_in_the_model_answer_are_not_part_of_the_answer(nli_pairs):
    assessment = _assessment(
        "Gives the correct final answer for the speed.",
        model_answer="The ball falls from rest.\nAfter 3 seconds, v = 29.4 m/s.",
        name="Final answer", question="A ball falls from rest. Find its speed after 3 seconds.",
    )
    crit = _grade(assessment, "v = 29.4 m/s").criterion_breakdown[0]
    assert crit.awarded_marks == 4.0
    assert [c.reference_text for c in crit.math_checks] == ["v = 29.4 m/s"]


def test_unreadable_student_math_keeps_the_rubric_propositions(nli_pairs, monkeypatch):
    sent_to_nli = []
    original = GradingEngine._collect_forward_nli_pairs.__func__

    def spy(cls, **kwargs):
        sent_to_nli.extend(kwargs["target_propositions"])
        return original(cls, **kwargs)

    monkeypatch.setattr(GradingEngine, "_collect_forward_nli_pairs", classmethod(spy))
    crit = _grade(
        _assessment("Derives the correct formula for the line.", model_answer="So y = 3x + 2.",
                    answer_type="math", name="Formula"),
        "y is three times x plus two",
    ).criterion_breakdown[0]
    assert crit.math_checks == []
    assert sent_to_nli and not any(p.startswith("Final answer") for p in sent_to_nli)


def test_isolation_counts_the_math_statement_as_this_criterions_own(nli_pairs, monkeypatch):
    seen = {}
    original = GradingEngine._isolation_texts

    def spy(criterion_name, target_propositions, *rest):
        seen["own"] = list(target_propositions)
        return original(criterion_name, target_propositions, *rest)

    monkeypatch.setattr(GradingEngine, "_isolation_texts", staticmethod(spy))
    _grade(
        _assessment("States that y = mx + c. Explains that the gradient measures how steep the line is."),
        "y = ax + b. The gradient a tells you how steep the line is.",
    )
    assert any("y = mx + c" in p for p in seen["own"])
    assert any("steep" in p for p in seen["own"])


def test_math_credit_counts_in_an_enumeration_criterion(nli_pairs):
    crit = _grade(
        _assessment("Lists two applications such as heating, lighting or motors. States that P = IV.",
                    model_answer="Heating and lighting. P = IV.", name="Electrical power"),
        "Heating is one application. P = VI.",
    ).criterion_breakdown[0]
    assert [c.status for c in crit.math_checks] == ["equivalent"]
    # Proportional enumeration used to replace coverage outright and drop this credit
    assert crit.awarded_marks >= 2.0


def test_switching_the_feature_off_restores_the_old_extraction(monkeypatch):
    description = "States that y = mx + c. Explains that the gradient measures how steep the line is."
    with_math = GradingEngine._extract_propositions(description, "")
    assert "y = mx + c." in with_math
    as_text = GradingEngine._extract_propositions(description, "", keep_math_only=False)
    monkeypatch.setattr(settings, "MATH_EQUIVALENCE_ENABLED", False)
    disabled = GradingEngine._extract_propositions(description, "")
    assert disabled == as_text
    assert not any("mx + c" in p for p in disabled)



# ---------------------------------------------------------------------------
# Second review
# ---------------------------------------------------------------------------

def _two_criteria(descriptions, model_answer, question="Find the line through (0, 3) and (1, 5)."):
    """descriptions: {name: description} or a list of (name, description, answer_type)."""
    specs = descriptions if isinstance(descriptions, list) else [(n, d, "auto") for n, d in descriptions.items()]
    return AssessmentResponse(
        id="math-two", title="Line", question=question, model_answer=model_answer, total_marks=4.0,
        doc_scope="ALL",
        criteria=[
            RubricCriterionResponse(
                id=f"c{i}", order_index=i, name=name, description=desc, max_marks=2.0, answer_type=kind,
            )
            for i, (name, desc, kind) in enumerate(specs, start=1)
        ],
        created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
    )


def test_a_worded_answer_beside_unrelated_math_reaches_nli(nli_pairs):
    # Bug 2
    crit = _grade(
        _assessment("States the equation of a straight line, y = mx + c."),
        "The equation is y equals m times x plus c. Separately, E = mc^2.",
    ).criterion_breakdown[0]
    assert crit.math_checks == []
    assert any("y = mx + c" in hyp for _, hyp in nli_pairs)


def test_each_result_criterion_is_graded_against_its_own_part_of_the_model_answer(nli_pairs):
    # Bug 3: both used to be checked against the last line, c = 3
    assessment = _two_criteria(
        {"Gradient": "Calculates the gradient.", "Intercept": "Calculates the intercept."},
        "The gradient is m = 2.\nThe intercept is c = 3.",
    )
    res = _grade(assessment, "The gradient is m = 5. The intercept is c = 3.")
    gradient, intercept = res.criterion_breakdown
    assert [c.reference_text for c in gradient.math_checks] == ["m = 2"]
    assert gradient.awarded_marks == 0.0
    assert [c.reference_text for c in intercept.math_checks] == ["c = 3"]
    assert intercept.awarded_marks == 2.0


def test_result_criteria_that_cannot_be_told_apart_are_left_to_nli(nli_pairs):
    assessment = _two_criteria(
        {"Answer A": "Gives the correct final answer.", "Answer B": "Gives the correct final answer."},
        "First y = 4.\nThen x = 3.5.",
        question="Solve the system.",
    )
    for crit in _grade(assessment, "x = 3.5").criterion_breakdown:
        assert crit.math_checks == []


def test_a_count_in_a_maths_rubric_is_not_the_answer(nli_pairs):
    # Bug 4: the reference used to be the number 2
    crit = _grade(
        _assessment("Shows the 2 steps and the final answer.", model_answer="2x = 7, so x = 3.5.",
                    answer_type="math", name="Working", question="Solve 2x = 7."),
        "Dividing both sides by 2 gives x = 3.5.",
    ).criterion_breakdown[0]
    assert [c.reference_text for c in crit.math_checks] == ["x = 3.5"]
    assert crit.awarded_marks == 4.0


# ---------------------------------------------------------------------------
# Third review
# ---------------------------------------------------------------------------

def _nli_spy(monkeypatch):
    sent = []
    original = GradingEngine._collect_forward_nli_pairs.__func__

    def spy(cls, **kwargs):
        sent.extend(kwargs["target_propositions"])
        return original(cls, **kwargs)

    monkeypatch.setattr(GradingEngine, "_collect_forward_nli_pairs", classmethod(spy))
    return sent


def test_a_number_in_a_prose_statement_needs_its_context(nli_pairs):
    rubric = _assessment("Notes that GDP grew by 3.2% in 2010.", model_answer="GDP grew by 3.2% in 2010.",
                         name="Growth", question="Describe the economy in 2010.")
    wrong = _grade(rubric, "Unemployment fell to 3.2% while GDP shrank.").criterion_breakdown[0]
    assert wrong.math_checks == []
    assert any("GDP" in hyp for _, hyp in nli_pairs)
    right = _grade(rubric, "In 2010 GDP grew by 3.2 %.").criterion_breakdown[0]
    assert [c.status for c in right.math_checks] == ["equivalent"]


def test_a_formula_in_words_is_not_marked_down_for_its_math_only_statement(nli_pairs, monkeypatch):
    sent_to_nli = _nli_spy(monkeypatch)
    crit = _grade(
        _assessment("Defines the gradient as the rise over the run. States y = mx + c."),
        "The gradient is rise over run and y equals m times x plus c.",
    ).criterion_breakdown[0]
    assert crit.math_checks == []
    assert sent_to_nli and all(GradingEngine._extract_content_tokens(p) for p in sent_to_nli)
    assert not any("y = mx + c" in p for p in sent_to_nli)


def test_the_last_line_check_uses_each_criterions_answer_type(nli_pairs):
    assessment = _two_criteria(
        [("A", "Calculates the result.", "auto"), ("B", "Shows the working.", "math")],
        "2x = 7\nx = 3.5",
        question="Solve 2x = 7.",
    )
    for crit in _grade(assessment, "x = 3.5").criterion_breakdown:
        assert crit.math_checks == []


def test_criteria_with_the_same_name_both_count():
    specs = [("Answer", "Gives the correct final answer.", "auto")] * 2
    items = GradingEngine._model_answer_items_for(
        question="Solve the system.", criterion_name="Answer", criterion_description="Gives the correct final answer.",
        model_answer="First y = 4.\nThen x = 3.5.", all_criteria_descriptions={"Answer": "Gives the correct final answer."},
        citations=[], answer_type="auto", criteria=specs,
    )
    assert items == []


def test_prose_that_opens_with_a_letter_is_capitalised():
    assert GradingEngine._clean_proposition("a (rough) estimate is given") == "A (rough) estimate is given."
    assert GradingEngine._clean_proposition("x-axis shows time") == "X-axis shows time."
    assert GradingEngine._clean_proposition("y = mx + c") == "y = mx + c."
    assert GradingEngine._clean_proposition("f(x) = 2x") == "f(x) = 2x."


def test_excerpts_follow_the_criterions_answer_type(nli_pairs, monkeypatch):
    calls = []
    original = GradingEngine._extract_propositions.__func__

    def spy(cls, description, model_answer="", keep_math_only=True):
        calls.append((description, keep_math_only))
        return original(cls, description, model_answer, keep_math_only=keep_math_only)

    monkeypatch.setattr(GradingEngine, "_extract_propositions", classmethod(spy))
    GradingEngine._extract_criterion_excerpts(
        "The line is y = 2x + 1.", _assessment("States y = mx + c.", answer_type="prose").criteria,
    )
    assert calls == [("States y = mx + c.", False)]


# ---------------------------------------------------------------------------
# Fourth review
# ---------------------------------------------------------------------------

def test_a_partial_answer_is_not_complete(nli_pairs, monkeypatch):
    sent_to_nli = _nli_spy(monkeypatch)
    crit = _grade(
        _assessment("States x = 2. States y = 3.", model_answer="x = 2, y = 3", name="Solution",
                    question="Solve the system."),
        "x = 2",
    ).criterion_breakdown[0]
    assert [c.status for c in crit.math_checks] == ["equivalent"]
    assert any("y = 3" in p for p in sent_to_nli)
    assert crit.awarded_marks < 4.0


def test_different_answers_on_other_lines_are_flagged_for_review(nli_pairs):
    res = _grade(
        _assessment("States x = 3.5.", model_answer="x = 3.5", name="Solution", question="Solve 2x = 7."),
        "x = 2.\nx = 3.5.\nx = 7.",
    )
    crit = res.criterion_breakdown[0]
    assert crit.awarded_marks == 4.0
    assert crit.math_checks[0].conflicting_answers == ["x = 2", "x = 7"]
    assert res.requires_teacher_review
    assert any("Solution" in r and "x = 7" in r for r in res.review_reasons)

