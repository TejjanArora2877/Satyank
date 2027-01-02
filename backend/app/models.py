from typing import List, Literal, Optional, Dict, Any
from pydantic import BaseModel, Field

# -------------------------------------------------------------
# Document schemas
# -------------------------------------------------------------
class DocumentResponse(BaseModel):
    id: str
    title: str
    doc_type: str
    filename: str
    file_size: int
    total_pages: Optional[int] = None
    total_chunks: int = 0
    status: str  # queued, processing, ready, failed
    error_message: Optional[str] = None
    created_at: str
    indexed_at: Optional[str] = None

class DocumentListResponse(BaseModel):
    documents: List[DocumentResponse]
    total: int

# -------------------------------------------------------------
# Rubric and Assessment schemas
# -------------------------------------------------------------
class RubricCriterionCreate(BaseModel):
    name: str = Field(..., min_length=1, description="Criterion name")
    description: str = Field(..., min_length=1, description="Detailed concept explanation")
    max_marks: float = Field(..., gt=0, description="Max marks for this criterion")
    answer_type: Literal["auto", "prose", "math"] = Field(
        "auto",
        description="'math' grades by mathematical equivalence, 'prose' by meaning, 'auto' decides from the rubric",
    )

class GenerateRequest(BaseModel):
    question_text: str = Field(..., min_length=1)
    max_marks: Optional[float] = None
    doc_scope: str = "ALL"
    model_answer: Optional[str] = None
    criteria: Optional[List[RubricCriterionCreate]] = None

class GenerationSource(BaseModel):
    document_title: str
    page_number: Optional[int] = None

class GeneratedCriterionResponse(BaseModel):
    name: str
    description: str
    max_marks: Optional[float] = None
    sources: List[GenerationSource] = []
    warnings: List[str] = []
    answer_type: Literal["auto", "prose", "math"] = "auto"

class GenerateResponse(BaseModel):
    model_answer: str
    model_answer_generated: bool
    criteria: List[GeneratedCriterionResponse]
    uncovered_parts: List[str]
    sources: List[GenerationSource]
    model: str

class RubricCriterionResponse(BaseModel):
    id: str
    order_index: int
    name: str
    description: str
    max_marks: float
    question_id: Optional[str] = None
    answer_type: Literal["auto", "prose", "math"] = "auto"

class QuestionGeneration(BaseModel):
    model_answer: Literal["generated", "teacher"]
    rubric: Literal["generated", "teacher"]
    edited: bool = False
    model: str
    generated_at: str
    sources: List[Dict[str, Any]] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    uncovered_parts: List[str] = Field(default_factory=list)
    # Warnings per criterion, by criterion name, so they are still shown after the assessment is saved
    criterion_warnings: Dict[str, List[str]] = Field(default_factory=dict)

class AssessmentQuestionCreate(BaseModel):
    question_order: Optional[int] = Field(None, description="1-indexed question order")
    question_text: str = Field(..., min_length=1, description="Question or assignment prompt")
    model_answer: Optional[str] = Field(None, description="Authoritative model answer")
    max_marks: Optional[float] = Field(None, description="Max marks for this question (summed from criteria if omitted)")
    criteria: List[RubricCriterionCreate] = Field(..., min_length=1, description="Rubric criteria for this question")
    generation: Optional[QuestionGeneration] = None

class AssessmentQuestionResponse(BaseModel):
    id: str
    assessment_id: str
    question_order: int
    question_text: str
    model_answer: Optional[str] = None
    max_marks: float
    criteria: List[RubricCriterionResponse] = Field(default_factory=list)
    generation: Optional[QuestionGeneration] = None

class AssessmentCreate(BaseModel):
    title: str = Field(..., min_length=1, description="Assessment title")
    question: Optional[str] = Field(None, description="Question or assignment prompt")
    model_answer: Optional[str] = Field(None, description="Authoritative model answer")
    total_marks: Optional[float] = Field(None, description="Total maximum marks")
    doc_scope: str = Field("ALL", description="'ALL' or comma-separated document IDs")
    criteria: Optional[List[RubricCriterionCreate]] = Field(None, description="Rubric criteria")
    questions: Optional[List[AssessmentQuestionCreate]] = Field(None, description="Multi-question assessment questions")

class AssessmentUpdate(BaseModel):
    title: str
    question: Optional[str] = None
    model_answer: Optional[str] = None
    total_marks: Optional[float] = None
    doc_scope: str = "ALL"
    criteria: Optional[List[RubricCriterionCreate]] = None
    questions: Optional[List[AssessmentQuestionCreate]] = None

class AssessmentResponse(BaseModel):
    id: str
    title: str
    question: str
    model_answer: str
    total_marks: float
    doc_scope: str
    criteria: List[RubricCriterionResponse]
    questions: Optional[List[AssessmentQuestionResponse]] = None
    created_at: str
    updated_at: str

class AssessmentListResponse(BaseModel):
    assessments: List[AssessmentResponse]
    total: int

# -------------------------------------------------------------
# Grading schemas
# -------------------------------------------------------------
class GradeTextRequest(BaseModel):
    assessment_id: str
    student_text: str = Field(..., description="Student's answer text")
    feedback_mode: Optional[str] = Field(None, description="'hybrid', 'llm', or 'none'. If omitted, uses server setting.")

class EvidenceCitation(BaseModel):
    document_id: str
    document_title: str
    page_number: Optional[int] = None
    snippet: str
    similarity_score: float

class UCEScores(BaseModel):
    understanding: float = Field(..., description="Grasp of essential concepts [0.0 - 1.0]")
    clarity: float = Field(..., description="Coherence, structural lucidity [0.0 - 1.0]")
    expression: float = Field(..., description="Technical vocabulary precision, absence of noise [0.0 - 1.0]")

class MathCheckResult(BaseModel):
    """How one expected mathematical answer was matched against the student's work."""
    status: str = Field(..., description="equivalent, equivalent_value_unit_issue or not_equivalent")
    method: str = ""
    reference_text: str = ""
    student_text: str = ""
    mapping: Dict[str, str] = Field(default_factory=dict, description="Student symbol -> reference symbol")
    note: str = ""
    conflicting_answers: List[str] = Field(
        default_factory=list, description="Other answers given to the same unknown elsewhere in the work",
    )

class CriterionGradingResult(BaseModel):
    criterion_name: str
    max_marks: float
    awarded_marks: float
    awarded_percentage: float
    reason: str
    feedback: str
    contradictions_detected: List[str] = Field(default_factory=list)
    missing_concepts: List[str] = Field(default_factory=list)
    present_concepts: List[str] = Field(default_factory=list)
    uce_signals: Optional[UCEScores] = None
    supporting_citations: List[EvidenceCitation] = Field(default_factory=list)
    math_checks: List[MathCheckResult] = Field(default_factory=list)

class QuestionGradingResult(BaseModel):
    question_id: str
    question_order: int
    question_text: str
    model_answer: Optional[str] = None
    student_answer_slice: str = ""
    awarded_marks: float
    max_marks: float
    percentage: float = 0.0
    criterion_breakdown: List[CriterionGradingResult] = Field(default_factory=list)
    requires_teacher_review: bool = False
    review_reasons: List[str] = Field(default_factory=list)
    feedback: str = ""
    question_feedback: str = ""
    citations: List[EvidenceCitation] = Field(default_factory=list)

class GradingResponse(BaseModel):
    id: Optional[str] = None
    created_at: Optional[str] = None
    submission_type: Optional[str] = None
    submission_filename: Optional[str] = None
    student_text: Optional[str] = None
    assessment_id: str
    assessment_title: str
    total_score: float
    max_score: float
    percentage: float
    criterion_breakdown: List[CriterionGradingResult]
    overall_feedback: str
    requires_teacher_review: bool
    review_reasons: List[str]
    citations: List[EvidenceCitation]
    provenance: Dict[str, Any]
    question_results: Optional[List[QuestionGradingResult]] = None

class GradingRecordSummary(BaseModel):
    """One row of the grading history list: no student text, breakdown or citations."""
    id: str
    created_at: Optional[str] = None
    submission_type: Optional[str] = None
    submission_filename: Optional[str] = None
    assessment_id: str
    assessment_title: str
    total_score: float
    max_score: float
    percentage: float
    requires_teacher_review: bool

class GradingRecordPage(BaseModel):
    items: List[GradingRecordSummary]
    total: int
    limit: int
    offset: int

class DeleteRecordsBatchRequest(BaseModel):
    record_ids: List[str]

# -------------------------------------------------------------
# Health and System Status
# -------------------------------------------------------------
class HealthResponse(BaseModel):
    status: str
    ollama_ready: bool
    ollama_model: str
    models_status: Dict[str, bool]
    storage_status: Dict[str, Any]


# -------------------------------------------------------------
# Batch Grading Schemas
# -------------------------------------------------------------
class BatchItemResult(BaseModel):
    filename: str
    status: str  # "completed", "failed", "skipped"
    total_score: Optional[float] = None
    max_score: Optional[float] = None
    percentage: Optional[float] = None
    requires_teacher_review: Optional[bool] = None
    criterion_breakdown: Optional[List[CriterionGradingResult]] = None
    error_message: Optional[str] = None
    student_text_preview: Optional[str] = None
    duration_s: Optional[float] = None
    ollama_calls: Optional[int] = None
    stage_durations: Optional[Dict[str, float]] = None
    extraction_ms: Optional[float] = None
    persistence_ms: Optional[float] = None
    question_results: Optional[List[QuestionGradingResult]] = None

class BatchJobResponse(BaseModel):
    batch_id: str
    assessment_id: str
    assessment_title: str
    total_files: int
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    status: str = "processing"  # "processing", "completed", "failed"
    created_at: str
    completed_at: Optional[str] = None
    total_duration_s: Optional[float] = None
    # Batches run one at a time: 0 = running (or finished), n = n batches ahead in the queue
    queue_position: int = 0
    results: List[BatchItemResult] = []
    # Set for a batch imported from Google Classroom or Microsoft Teams
    source: Optional[str] = None  # "classroom" | "teams"
    external_assignment: Optional[Dict[str, Any]] = None
    grades_sent_at: Optional[str] = None

class BatchJobListResponse(BaseModel):
    batches: List[BatchJobResponse]

# ─── Connect your school (Google Classroom, Microsoft Teams) ─────────────────────

class ConnectorStatus(BaseModel):
    provider: str                     # "classroom" | "teams"
    name: str                         # "Google Classroom"
    configured: bool                  # an app ID is available (Satyank's or the school's)
    connected: bool
    account_label: Optional[str] = None
    connected_at: Optional[str] = None
    client_id: Optional[str] = None   # the app ID in use (not secret: admins allow-list it)
    uses_school_app: bool = False
    school_client_id: Optional[str] = None
    school_tenant: Optional[str] = None
    redirect_uri: str
    admin_consent_url: Optional[str] = None

class ConnectorStatusList(BaseModel):
    connectors: List[ConnectorStatus]

class StartSignInResponse(BaseModel):
    auth_url: str

class SchoolAppRequest(BaseModel):
    client_id: str = Field(..., min_length=1, max_length=200)
    client_secret: Optional[str] = Field(None, max_length=500)  # Google only
    tenant: Optional[str] = Field(None, max_length=100)         # Microsoft only

class ExternalClass(BaseModel):
    id: str
    name: str
    section: Optional[str] = None

class ExternalClassList(BaseModel):
    classes: List[ExternalClass]

class ExternalAssignment(BaseModel):
    id: str
    title: str
    max_points: Optional[float] = None
    due: Optional[str] = None
    can_send_grades: bool = True
    send_grades_note: Optional[str] = None

class ExternalAssignmentList(BaseModel):
    assignments: List[ExternalAssignment]

class ImportSubmissionsRequest(BaseModel):
    assessment_id: str
    class_id: str
    class_name: Optional[str] = None
    assignment_id: str
    feedback_mode: Optional[str] = None
    regrade_all: bool = False

class ImportNote(BaseModel):
    student: str
    reason: str

class ImportSubmissionsResponse(BaseModel):
    batch: BatchJobResponse
    imported: int
    already_graded: int = 0
    not_imported: List[ImportNote] = []

class SendGradesRequest(BaseModel):
    include_needs_review: bool = False

class SendGradesResponse(BaseModel):
    sent: int
    not_sent: List[ImportNote] = []
    grades_sent_at: Optional[str] = None
