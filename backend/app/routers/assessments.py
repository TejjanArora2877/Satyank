import os
import dataclasses
import json
import uuid
import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import List
from fastapi import APIRouter, HTTPException, UploadFile, File, status
from backend.app.database import get_db
from backend.app.models import (
    AssessmentCreate,
    AssessmentUpdate,
    AssessmentResponse,
    AssessmentListResponse,
    RubricCriterionResponse,
    AssessmentQuestionResponse,
    QuestionGeneration,
    GenerateRequest,
    GenerateResponse
)
from backend.app.services.rubric_generation import generator, llm
from backend.app.services.assessment_parser import AssessmentDocumentParser
from backend.app.config import settings
from backend.app.errors import public_error_message
from backend.app.uploads import read_upload_limited, mb_to_bytes

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/assessments", tags=["Assessments & Rubrics"])

def _parse_generation(raw):
    if not raw:
        return None
    try:
        return QuestionGeneration(**json.loads(raw))
    except (ValueError, TypeError):
        logger.warning("Ignoring unreadable generation provenance")
        return None

def _build_assessment(a_row, c_rows, q_rows) -> AssessmentResponse:
    """Builds an AssessmentResponse from an assessment row and its (ordered) criteria and question rows."""
    assessment_id = a_row["id"]
    criteria = [
        RubricCriterionResponse(
            id=c["id"],
            order_index=c["order_index"],
            name=c["name"],
            description=c["description"],
            max_marks=float(c["max_marks"]),
            question_id=c["question_id"] if "question_id" in c.keys() else None,
            answer_type=c["answer_type"] if "answer_type" in c.keys() and c["answer_type"] else "auto",
        )
        for c in c_rows
    ]

    questions: List[AssessmentQuestionResponse] = []
    if q_rows:
        for qr in q_rows:
            q_id = qr["id"]
            q_criteria = [c for c in criteria if c.question_id == q_id]
            questions.append(
                AssessmentQuestionResponse(
                    id=q_id,
                    assessment_id=assessment_id,
                    question_order=qr["question_order"],
                    question_text=qr["question_text"],
                    model_answer=qr["model_answer"],
                    max_marks=float(qr["max_marks"]),
                    criteria=q_criteria,
                    generation=_parse_generation(qr["generation"] if "generation" in qr.keys() else None)
                )
            )
    else:
        questions = [
            AssessmentQuestionResponse(
                id=str(uuid.uuid4()),
                assessment_id=assessment_id,
                question_order=1,
                question_text=a_row["question"],
                model_answer=a_row["model_answer"],
                max_marks=float(a_row["total_marks"]),
                criteria=criteria
            )
        ]

    primary_question = questions[0].question_text if questions else a_row["question"]
    primary_model_answer = (questions[0].model_answer or "") if questions else a_row["model_answer"]

    return AssessmentResponse(
        id=a_row["id"],
        title=a_row["title"],
        question=primary_question,
        model_answer=primary_model_answer,
        total_marks=float(a_row["total_marks"]),
        doc_scope=a_row["doc_scope"],
        criteria=criteria,
        questions=questions,
        created_at=a_row["created_at"],
        updated_at=a_row["updated_at"]
    )


def _fetch_assessment_by_id(assessment_id: str) -> AssessmentResponse:
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM assessments WHERE id = ?", (assessment_id,))
        a_row = cursor.fetchone()
        if not a_row:
            raise HTTPException(status_code=404, detail=f"Assessment with ID '{assessment_id}' not found.")

        cursor.execute(
            "SELECT * FROM rubric_criteria WHERE assessment_id = ? ORDER BY order_index ASC",
            (assessment_id,)
        )
        c_rows = cursor.fetchall()
        cursor.execute(
            "SELECT * FROM assessment_questions WHERE assessment_id = ? ORDER BY question_order ASC",
            (assessment_id,)
        )
        q_rows = cursor.fetchall()
    return _build_assessment(a_row, c_rows, q_rows)

@router.post("", response_model=AssessmentResponse, status_code=status.HTTP_201_CREATED)
def create_assessment(data: AssessmentCreate):
    if not data.title.strip():
        raise HTTPException(status_code=400, detail="Assessment title is required.")

    assessment_id = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat()

    if data.questions and len(data.questions) > 0:
        total_marks = 0.0
        parsed_questions = []

        for q_idx, q in enumerate(data.questions):
            if not q.question_text.strip():
                raise HTTPException(status_code=400, detail=f"Question #{q_idx + 1} text is required.")
            if not q.criteria or len(q.criteria) == 0:
                raise HTTPException(status_code=400, detail=f"Question #{q_idx + 1} requires at least one rubric criterion.")
            q_crit_sum = sum(c.max_marks for c in q.criteria)
            q_max_marks = q.max_marks if (q.max_marks is not None and q.max_marks > 0) else q_crit_sum
            if abs(q_crit_sum - q_max_marks) > 0.01:
                raise HTTPException(
                    status_code=400,
                    detail=f"Question #{q_idx + 1} criteria marks sum ({q_crit_sum:.2f}) does not equal question max marks ({q_max_marks:.2f})."
                )
            total_marks += q_max_marks
            parsed_questions.append((q, q_max_marks))

        if data.total_marks is not None and abs(total_marks - data.total_marks) > 0.01:
            raise HTTPException(
                status_code=400,
                detail=f"Sum of question marks ({total_marks:.2f}) does not equal assessment total marks ({data.total_marks:.2f})."
            )

        primary_question = parsed_questions[0][0].question_text.strip()
        primary_model_answer = parsed_questions[0][0].model_answer.strip() if parsed_questions[0][0].model_answer else ""

        with get_db() as conn:
            conn.execute("""
                INSERT INTO assessments (
                    id, title, question, model_answer, total_marks, doc_scope, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                assessment_id,
                data.title.strip(),
                primary_question,
                primary_model_answer,
                total_marks,
                data.doc_scope.strip() if data.doc_scope else "ALL",
                now_iso,
                now_iso
            ))

            global_order = 1
            for q_idx, (q, q_max) in enumerate(parsed_questions):
                qid = str(uuid.uuid4())
                conn.execute("""
                    INSERT INTO assessment_questions (
                        id, assessment_id, question_order, question_text, model_answer, max_marks, generation
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    qid,
                    assessment_id,
                    q_idx + 1,
                    q.question_text.strip(),
                    q.model_answer.strip() if q.model_answer else None,
                    q_max,
                    q.generation.model_dump_json() if q.generation else None
                ))
                for crit in q.criteria:
                    crit_id = str(uuid.uuid4())
                    conn.execute("""
                        INSERT INTO rubric_criteria (
                            id, assessment_id, question_id, order_index, name, description, max_marks, answer_type
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        crit_id,
                        assessment_id,
                        qid,
                        global_order,
                        crit.name.strip(),
                        crit.description.strip(),
                        crit.max_marks,
                        crit.answer_type
                    ))
                    global_order += 1
    else:
        # Legacy single-question assessment creation
        if not data.question or not data.question.strip():
            raise HTTPException(status_code=400, detail="Question is required.")
        if not data.model_answer or not data.model_answer.strip():
            raise HTTPException(status_code=400, detail="Model answer is required.")
        if not data.criteria or len(data.criteria) == 0:
            raise HTTPException(status_code=400, detail="At least one rubric criterion is required.")

        criteria_sum = sum(c.max_marks for c in data.criteria)
        total_marks = data.total_marks if data.total_marks is not None else criteria_sum
        if abs(criteria_sum - total_marks) > 0.01:
            raise HTTPException(
                status_code=400,
                detail=f"Criterion marks sum ({criteria_sum:.2f}) does not equal assessment total marks ({total_marks:.2f})."
            )

        with get_db() as conn:
            conn.execute("""
                INSERT INTO assessments (
                    id, title, question, model_answer, total_marks, doc_scope, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                assessment_id,
                data.title.strip(),
                data.question.strip(),
                data.model_answer.strip(),
                total_marks,
                data.doc_scope.strip() if data.doc_scope else "ALL",
                now_iso,
                now_iso
            ))

            qid = str(uuid.uuid4())
            conn.execute("""
                INSERT INTO assessment_questions (
                    id, assessment_id, question_order, question_text, model_answer, max_marks, generation
                ) VALUES (?, ?, 1, ?, ?, ?, NULL)
            """, (
                qid,
                assessment_id,
                data.question.strip(),
                data.model_answer.strip(),
                total_marks
            ))

            for idx, crit in enumerate(data.criteria):
                crit_id = str(uuid.uuid4())
                conn.execute("""
                    INSERT INTO rubric_criteria (
                        id, assessment_id, question_id, order_index, name, description, max_marks, answer_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    crit_id,
                    assessment_id,
                    qid,
                    idx + 1,
                    crit.name.strip(),
                    crit.description.strip(),
                    crit.max_marks,
                    crit.answer_type
                ))

    return _fetch_assessment_by_id(assessment_id)

@router.get("", response_model=AssessmentListResponse)
def list_assessments():
    # Three queries in total, instead of three per assessment
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM assessments ORDER BY created_at DESC")
        a_rows = cursor.fetchall()
        cursor.execute("SELECT * FROM rubric_criteria ORDER BY assessment_id, order_index ASC")
        c_rows = cursor.fetchall()
        cursor.execute("SELECT * FROM assessment_questions ORDER BY assessment_id, question_order ASC")
        q_rows = cursor.fetchall()

    crits_by_assessment = defaultdict(list)
    for c in c_rows:
        crits_by_assessment[c["assessment_id"]].append(c)
    questions_by_assessment = defaultdict(list)
    for q in q_rows:
        questions_by_assessment[q["assessment_id"]].append(q)

    assessments = [
        _build_assessment(a, crits_by_assessment[a["id"]], questions_by_assessment[a["id"]])
        for a in a_rows
    ]
    return AssessmentListResponse(assessments=assessments, total=len(assessments))

OLLAMA_DOWN = "Generation needs Ollama, which isn't running."

@router.post("/generate", response_model=GenerateResponse)
def generate_rubric(data: GenerateRequest):
    """Generate a question's model answer and/or rubric from the selected textbooks."""
    if not llm.ollama_ready():
        raise HTTPException(status_code=503, detail=OLLAMA_DOWN)
    try:
        result = generator.generate_for_question(
            data.question_text,
            data.max_marks,
            data.doc_scope,
            model_answer=data.model_answer,
            criteria=[c.model_dump() for c in data.criteria] if data.criteria else None,
        )
    except generator.GenerationInputError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except generator.NothingCovered:
        raise HTTPException(status_code=422, detail="The selected textbooks don't cover this question.")
    except llm.GenerationTimeout:
        raise HTTPException(status_code=504, detail="Ollama took too long to answer. Try again.")
    except llm.GenerationUnavailable:
        raise HTTPException(status_code=503, detail=OLLAMA_DOWN)
    return GenerateResponse(**dataclasses.asdict(result))

@router.get("/{assessment_id}", response_model=AssessmentResponse)
def get_assessment(assessment_id: str):
    return _fetch_assessment_by_id(assessment_id)

@router.put("/{assessment_id}", response_model=AssessmentResponse)
def update_assessment(assessment_id: str, data: AssessmentUpdate):
    # Check exists
    _fetch_assessment_by_id(assessment_id)

    if not data.title.strip():
        raise HTTPException(status_code=400, detail="Assessment title is required.")

    now_iso = datetime.now(timezone.utc).isoformat()

    with get_db() as conn:
        if data.questions and len(data.questions) > 0:
            total_marks = 0.0
            parsed_questions = []

            for q_idx, q in enumerate(data.questions):
                if not q.question_text.strip():
                    raise HTTPException(status_code=400, detail=f"Question #{q_idx + 1} text is required.")
                if not q.criteria or len(q.criteria) == 0:
                    raise HTTPException(status_code=400, detail=f"Question #{q_idx + 1} requires at least one rubric criterion.")
                q_crit_sum = sum(c.max_marks for c in q.criteria)
                q_max_marks = q.max_marks if (q.max_marks is not None and q.max_marks > 0) else q_crit_sum
                if abs(q_crit_sum - q_max_marks) > 0.01:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Question #{q_idx + 1} criteria marks sum ({q_crit_sum:.2f}) does not equal question max marks ({q_max_marks:.2f})."
                    )
                total_marks += q_max_marks
                parsed_questions.append((q, q_max_marks))

            if data.total_marks is not None and abs(total_marks - data.total_marks) > 0.01:
                raise HTTPException(
                    status_code=400,
                    detail=f"Sum of question marks ({total_marks:.2f}) does not equal assessment total marks ({data.total_marks:.2f})."
                )

            primary_question = parsed_questions[0][0].question_text.strip()
            primary_model_answer = parsed_questions[0][0].model_answer.strip() if parsed_questions[0][0].model_answer else ""

            conn.execute("""
                UPDATE assessments
                SET title = ?,
                    question = ?,
                    model_answer = ?,
                    total_marks = ?,
                    doc_scope = ?,
                    updated_at = ?
                WHERE id = ?
            """, (
                data.title.strip(),
                primary_question,
                primary_model_answer,
                total_marks,
                data.doc_scope.strip() if data.doc_scope else "ALL",
                now_iso,
                assessment_id
            ))

            # Cascade delete old criteria and questions
            conn.execute("DELETE FROM rubric_criteria WHERE assessment_id = ?", (assessment_id,))
            conn.execute("DELETE FROM assessment_questions WHERE assessment_id = ?", (assessment_id,))

            global_order = 1
            for q_idx, (q, q_max) in enumerate(parsed_questions):
                qid = str(uuid.uuid4())
                conn.execute("""
                    INSERT INTO assessment_questions (
                        id, assessment_id, question_order, question_text, model_answer, max_marks, generation
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    qid,
                    assessment_id,
                    q_idx + 1,
                    q.question_text.strip(),
                    q.model_answer.strip() if q.model_answer else None,
                    q_max,
                    q.generation.model_dump_json() if q.generation else None
                ))
                for crit in q.criteria:
                    crit_id = str(uuid.uuid4())
                    conn.execute("""
                        INSERT INTO rubric_criteria (
                            id, assessment_id, question_id, order_index, name, description, max_marks, answer_type
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        crit_id,
                        assessment_id,
                        qid,
                        global_order,
                        crit.name.strip(),
                        crit.description.strip(),
                        crit.max_marks,
                        crit.answer_type
                    ))
                    global_order += 1
        else:
            if not data.question or not data.question.strip():
                raise HTTPException(status_code=400, detail="Question is required.")
            if not data.model_answer or not data.model_answer.strip():
                raise HTTPException(status_code=400, detail="Model answer is required.")
            if not data.criteria or len(data.criteria) == 0:
                raise HTTPException(status_code=400, detail="At least one rubric criterion is required.")

            criteria_sum = sum(c.max_marks for c in data.criteria)
            total_marks = data.total_marks if data.total_marks is not None else criteria_sum
            if abs(criteria_sum - total_marks) > 0.01:
                raise HTTPException(
                    status_code=400,
                    detail=f"Criterion marks sum ({criteria_sum:.2f}) does not equal total marks ({total_marks:.2f})."
                )

            conn.execute("""
                UPDATE assessments
                SET title = ?,
                    question = ?,
                    model_answer = ?,
                    total_marks = ?,
                    doc_scope = ?,
                    updated_at = ?
                WHERE id = ?
            """, (
                data.title.strip(),
                data.question.strip(),
                data.model_answer.strip(),
                total_marks,
                data.doc_scope.strip() if data.doc_scope else "ALL",
                now_iso,
                assessment_id
            ))

            conn.execute("DELETE FROM rubric_criteria WHERE assessment_id = ?", (assessment_id,))
            conn.execute("DELETE FROM assessment_questions WHERE assessment_id = ?", (assessment_id,))

            qid = str(uuid.uuid4())
            conn.execute("""
                INSERT INTO assessment_questions (
                    id, assessment_id, question_order, question_text, model_answer, max_marks, generation
                ) VALUES (?, ?, 1, ?, ?, ?, NULL)
            """, (
                qid,
                assessment_id,
                data.question.strip(),
                data.model_answer.strip(),
                total_marks
            ))

            for idx, crit in enumerate(data.criteria):
                crit_id = str(uuid.uuid4())
                conn.execute("""
                    INSERT INTO rubric_criteria (
                        id, assessment_id, question_id, order_index, name, description, max_marks, answer_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    crit_id,
                    assessment_id,
                    qid,
                    idx + 1,
                    crit.name.strip(),
                    crit.description.strip(),
                    crit.max_marks,
                    crit.answer_type
                ))

    return _fetch_assessment_by_id(assessment_id)

@router.delete("/{assessment_id}", status_code=status.HTTP_200_OK)
def delete_assessment(assessment_id: str):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT title FROM assessments WHERE id = ?", (assessment_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Assessment not found.")

        # Cascades to rubric_criteria and assessment_questions; grading_records are kept
        # (their assessment_id becomes NULL and they keep the stored assessment_title)
        cursor.execute("DELETE FROM assessments WHERE id = ?", (assessment_id,))

    return {"status": "success", "message": f"Assessment '{row['title']}' deleted successfully."}


@router.post("/parse-document", status_code=status.HTTP_200_OK)
def parse_assessment_document(file: UploadFile = File(...)):
    """
    Parses an uploaded question paper or rubric document (.pdf, .docx, .txt, .md),
    linearizing tables and extracting assessment title, questions, model answers,
    and rubric criteria for teacher review before saving.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="Uploaded file must have a valid filename.")

    _, ext = os.path.splitext(file.filename)
    if ext.lower() not in [".pdf", ".docx", ".txt", ".md"]:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Only PDF, DOCX, TXT, and MD files are supported."
        )

    file_bytes = read_upload_limited(file, mb_to_bytes(settings.MAX_SUBMISSION_UPLOAD_MB), "The assessment document")
    try:
        parsed_data = AssessmentDocumentParser.parse_document(file.filename, file_bytes)
        return parsed_data
    except Exception as e:
        # public_error_message logs the full exception under the reference id it returns
        raise HTTPException(
            status_code=500,
            detail=public_error_message(e, f"Failed to parse assessment document '{os.path.basename(file.filename)}'")
        )
