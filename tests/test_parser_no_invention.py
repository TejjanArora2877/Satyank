import httpx
import pytest

from backend.app.services.assessment_parser import AssessmentDocumentParser

NO_RUBRIC_TXT = (
    b"Question 1: Explain hashing. (10 marks)\n"
    b"Question 2: Describe encryption."
)


def test_questions_without_rubric_come_back_empty_and_flagged():
    result = AssessmentDocumentParser.parse_document("paper.txt", NO_RUBRIC_TXT)
    q1, q2 = result["questions"]
    assert q1["question_order"] == 1
    assert "hashing" in q1["question_text"].lower()
    assert q1["model_answer"] == ""
    assert q1["criteria"] == []
    assert q1["needs_model_answer"] is True
    assert q1["needs_rubric"] is True
    assert q1["max_marks"] == 10.0
    assert q2["max_marks"] is None
    assert result["total_marks"] == 10.0
    assert "has_real_criteria" not in q1


def test_parser_never_calls_ollama(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("parser must not call Ollama")

    monkeypatch.setattr(httpx.Client, "post", boom)
    result = AssessmentDocumentParser.parse_document("paper.txt", NO_RUBRIC_TXT)
    assert len(result["questions"]) == 2
    assert not hasattr(AssessmentDocumentParser, "_call_ollama_parser")


def test_question_with_model_answer_but_no_rubric():
    txt = (
        b"Question 1: Explain hashing.\n"
        b"Model Answer: Hashing maps data to fixed-size digests.\n"
    )
    q = AssessmentDocumentParser.parse_document("paper.txt", txt)["questions"][0]
    assert q["needs_model_answer"] is False
    assert q["needs_rubric"] is True
    assert q["model_answer"] == "Hashing maps data to fixed-size digests."
    assert q["criteria"] == []


def test_stated_marks_disagreeing_with_rubric_uses_rubric_sum():
    txt = (
        b"Question 1: Explain hashing. (20 marks)\n"
        b"Model Answer: Hashing maps data to digests.\n"
        b"Rubric:\n"
        b"- Definition (10 marks): States what hashing is\n"
        b"- Properties (8 marks): Lists determinism and collision resistance\n"
    )
    q = AssessmentDocumentParser.parse_document("paper.txt", txt)["questions"][0]
    assert q["needs_rubric"] is False
    assert q["max_marks"] == 18.0
    assert q["stated_marks"] == 20.0


def test_empty_document_has_no_questions():
    result = AssessmentDocumentParser.parse_document("Empty_Paper.txt", b"")
    assert result == {
        "title": "Empty Paper",
        "total_marks": 0.0,
        "doc_scope": "ALL",
        "questions": [],
    }


@pytest.mark.parametrize("text,expected", [
    ("Explain X (20 marks)", 20.0),
    ("Explain X [20 marks]", 20.0),
    ("Explain X 20 marks", 20.0),
    ("Explain X (20 pts)", 20.0),
    ("Explain X (7.5 POINTS)", 7.5),
    ("Part a (5 marks) and part b (15 marks)", None),
    ("Explain X", None),
    # Numbers in the prose are not marks; only a bracketed or final "N marks" is.
    ("List 3 points about hashing.", None),
    ("Describe the 4 points of failure in RAID 5.", None),
    ("(a) Define X. (5 marks) (b) Explain Y. (15 marks)", None),
    ("Explain X. (20 marks)", 20.0),
    ("Explain X [12 marks]", 12.0),
    ("Explain X 10 marks", 10.0),
    ("Explain X 10 marks.", 10.0),
    ("Explain the 2 marks scheme in detail.", None),
    # Several matches with the same value give that value.
    ("(a) Define X. (5 marks) (b) Explain Y. (5 marks)", 5.0),
    ("Explain X (20 Marks)", 20.0),
])
def test_stated_question_marks(text, expected):
    assert AssessmentDocumentParser.stated_question_marks(text) == expected
