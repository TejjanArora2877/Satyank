from pathlib import Path
from pydantic import field_validator
from pydantic_settings import BaseSettings

BASE_DIR = Path(__file__).resolve().parent.parent.parent

class Settings(BaseSettings):
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"

    # Storage paths
    DATA_DIR: Path = BASE_DIR / "backend" / "data"
    SQLITE_DB_PATH: Path = BASE_DIR / "backend" / "data" / "eios.db"
    CHROMA_PERSIST_DIR: Path = BASE_DIR / "backend" / "data" / "chroma"
    BM25_PERSIST_DIR: Path = BASE_DIR / "backend" / "data" / "bm25"
    UPLOADS_DIR: Path = BASE_DIR / "backend" / "data" / "uploads"

    # AI Models
    EMBEDDING_MODEL_NAME: str = "all-MiniLM-L6-v2"
    RERANKER_MODEL_NAME: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    NLI_MODEL_NAME: str = "cross-encoder/nli-deberta-v3-small"

    # In-memory cache bounds (entries) for long-running servers
    EMBEDDING_CACHE_SIZE: int = 20000
    NLI_CACHE_SIZE: int = 50000
    RETRIEVAL_CACHE_SIZE: int = 1024

    # Upload limits (MB). Reference documents can be whole textbooks; student files are small.
    MAX_DOCUMENT_UPLOAD_MB: float = 200
    MAX_SUBMISSION_UPLOAD_MB: float = 25
    MAX_BATCH_ZIP_MB: float = 100
    BATCH_MAX_FILES: int = 50
    BATCH_MAX_UNCOMPRESSED_MB: float = 50

    # Worker processes for extracting long PDFs (0 = automatic: CPU count - 1, at most 8; 1 = no parallelism)
    PDF_EXTRACTION_WORKERS: int = 0

    # Ollama Settings
    OLLAMA_BASE_URL: str = "http://127.0.0.1:11434"
    OLLAMA_MODEL: str = "llama3.2:latest"
    OLLAMA_TIMEOUT_SECONDS: float = 60.0
    # One call that writes part of a generated model answer or rubric. There is nothing to fall back
    # to: at the limit the whole question fails, so a slow machine gets longer than for feedback.
    OLLAMA_GENERATION_TIMEOUT_SECONDS: float = 120.0
    # One call that writes feedback for several criteria at once (falls back to templates on timeout)
    OLLAMA_BATCH_FEEDBACK_TIMEOUT_SECONDS: float = 35.0
    # Context window (tokens) for feedback prompts and for parsing a question paper.
    # Larger windows use more GPU memory.
    OLLAMA_FEEDBACK_NUM_CTX: int = 1024
    OLLAMA_PARSER_NUM_CTX: int = 4096

    # Feedback Generation Strategy: "hybrid" (deterministic for full/zero marks, LLM for partial/contradictions) or "llm" (all LLM)
    FEEDBACK_MODE: str = "hybrid"

    # Mathematical answers: rubric statements holding equations, expressions or numbers are
    # graded by symbolic equivalence (sympy) instead of NLI. The relative tolerance applies
    # to numbers when neither the reference's precision nor the question sets one.
    MATH_EQUIVALENCE_ENABLED: bool = True
    MATH_REL_TOLERANCE: float = 1e-3

    # "Connect your school": import answers from Google Classroom and Microsoft Teams.
    # Optional; nothing happens until a teacher signs in. These are Satyank's own app IDs;
    # a school can enter its own on the connector page instead. A Google "Desktop app"
    # client secret is not confidential (Google documents this for installed apps).
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    MICROSOFT_CLIENT_ID: str = ""
    # Seconds to wait for Google / Microsoft before giving up on a request
    CONNECTOR_TIMEOUT_SECONDS: float = 60.0

    @field_validator("DATA_DIR", "SQLITE_DB_PATH", "CHROMA_PERSIST_DIR", "BM25_PERSIST_DIR", "UPLOADS_DIR", mode="after")
    @classmethod
    def enforce_project_rooted_paths(cls, v: Path) -> Path:
        """Ensures storage paths are always absolute and rooted at the project directory."""
        if not v.is_absolute():
            return (BASE_DIR / v).resolve()
        return v.resolve()

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore"
    }

settings = Settings()

# Ensure directories exist
for path in [settings.DATA_DIR, settings.CHROMA_PERSIST_DIR, settings.BM25_PERSIST_DIR, settings.UPLOADS_DIR]:
    path.mkdir(parents=True, exist_ok=True)
