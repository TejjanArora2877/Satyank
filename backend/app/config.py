from pathlib import Path
from typing import List, Literal
from pydantic import field_validator
from pydantic_settings import BaseSettings

BASE_DIR = Path(__file__).resolve().parent.parent.parent

class Settings(BaseSettings):
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    DEBUG: bool = False
    # The desktop app turns this on so the built frontend (frontend/dist) is served at /
    SERVE_FRONTEND: bool = False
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

    # Seconds a database write waits for another to finish (many students at once)
    SQLITE_BUSY_TIMEOUT_S: float = 10

    # ─── Deployment ──────────────────────────────────────────────────────────────
    # "individual": the teacher's laptop does all the processing (the desktop app; it can
    # host its own class on the lab network). "enterprise": a school, college or company
    # server does all the processing, and browsers and desktop apps are only its clients.
    SATYANK_MODE: Literal["individual", "enterprise"] = "individual"
    # Enterprise: the address people use to reach the server (sign-in redirects, links)
    PUBLIC_BASE_URL: str = ""
    # Host names the server answers to (blocks DNS rebinding); empty = loopback names only
    ALLOWED_HOSTS: List[str] = []
    TLS_CERT_FILE: str = ""
    TLS_KEY_FILE: str = ""
    BEHIND_PROXY: bool = False
    # Behind a proxy: the addresses whose X-Forwarded-For / -Proto headers are believed
    FORWARDED_ALLOW_IPS: str = "127.0.0.1"
    ALLOW_INSECURE_HTTP: bool = False
    # Threads for the written-grading models (0 = the cores the code judge doesn't use)
    GRADING_THREADS: int = 0
    # Individual: the lab-network listener that "Host a classroom" opens for students
    CLASSROOM_PORT: int = 8443
    CLASSROOM_TLS: bool = True

    # ─── Accounts ────────────────────────────────────────────────────────────────
    SESSION_IDLE_HOURS: float = 12
    SESSION_MAX_DAYS: float = 14
    LOGIN_MAX_FAILURES: int = 8
    LOGIN_LOCKOUT_MINUTES: float = 15
    # Organization sign-in (Enterprise only): an OAuth "Web application" client each
    GOOGLE_SIGNIN_CLIENT_ID: str = ""
    GOOGLE_SIGNIN_CLIENT_SECRET: str = ""
    GOOGLE_SIGNIN_DOMAIN: str = ""      # accounts must belong to this Google Workspace domain
    MICROSOFT_SIGNIN_CLIENT_ID: str = ""
    MICROSOFT_SIGNIN_CLIENT_SECRET: str = ""
    MICROSOFT_SIGNIN_TENANT: str = ""   # the organization's tenant ID or domain
    # Organization sign-in makes a student account for an unknown address in this domain
    # (e.g. students.example.edu). Empty: only people already on a roster or staff list.
    SIGNIN_AUTO_STUDENT_DOMAIN: str = ""

    # ─── Code module (judging student programs) ─────────────────────────────────
    CODING_ENABLED: bool = True
    # Pinned compilers and runtimes that Satyank manages (python -m backend.manage runtimes)
    CODE_RUNTIMES_DIR: Path = BASE_DIR / "backend" / "data" / "runtimes"
    # Problems and their tests, run folders and the compile cache
    CODE_WORK_DIR: Path = BASE_DIR / "backend" / "data" / "coding"
    # Judge workers running programs at the same time (0 = about half the CPU cores)
    CODE_JUDGE_WORKERS: int = 0
    CODE_PIN_WORKERS_TO_CORES: bool = True
    CODE_DEFAULT_TIME_LIMIT_MS: int = 2000
    CODE_DEFAULT_MEMORY_MB: int = 256
    CODE_MAX_SOURCE_KB: int = 256
    CODE_MAX_OUTPUT_MB: float = 16
    CODE_COMPILE_TIMEOUT_S: float = 30
    CODE_RUNS_PER_MINUTE: int = 12
    # Web problems (HTML/CSS/JS, React) are graded in headless Chromium (Playwright). Its own
    # sandbox stays on; set this only where the OS can't give it one (it then isn't isolated)
    CODE_WEB_ALLOW_UNSANDBOXED_CHROMIUM: bool = False
    CODE_WEB_TEST_TIMEOUT_MS: int = 10_000

    @field_validator("DATA_DIR", "SQLITE_DB_PATH", "CHROMA_PERSIST_DIR", "BM25_PERSIST_DIR", "UPLOADS_DIR",
                     "CODE_RUNTIMES_DIR", "CODE_WORK_DIR", mode="after")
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
for path in [settings.DATA_DIR, settings.CHROMA_PERSIST_DIR, settings.BM25_PERSIST_DIR, settings.UPLOADS_DIR,
             settings.CODE_RUNTIMES_DIR, settings.CODE_WORK_DIR]:
    path.mkdir(parents=True, exist_ok=True)
