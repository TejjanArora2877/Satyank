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
    # One call that writes feedback for several criteria at once (falls back to templates on timeout)
    OLLAMA_BATCH_FEEDBACK_TIMEOUT_SECONDS: float = 35.0
    # Context window (tokens) for feedback prompts and for parsing a question paper.
    # Larger windows use more GPU memory.
    OLLAMA_FEEDBACK_NUM_CTX: int = 1024
    OLLAMA_PARSER_NUM_CTX: int = 4096

    # Feedback Generation Strategy: "hybrid" (deterministic for full/zero marks, LLM for partial/contradictions) or "llm" (all LLM)
    FEEDBACK_MODE: str = "hybrid"

    # Authentication
    JWT_SECRET: str = "change-this-secret-in-production"
    ACCESS_TOKEN_MINUTES: int = 15
    REFRESH_TOKEN_DAYS: int = 14
    AUTH_COOKIE_SECURE: bool = False
    AUTH_COOKIE_SAMESITE: str = "lax"
    AUTH_LOGIN_MAX_ATTEMPTS: int = 10
    AUTH_LOGIN_WINDOW_MINUTES: int = 15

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

DEFAULT_JWT_SECRET = "change-this-secret-in-production"

settings = Settings()

# Ensure directories exist
for path in [settings.DATA_DIR, settings.CHROMA_PERSIST_DIR, settings.BM25_PERSIST_DIR, settings.UPLOADS_DIR]:
    path.mkdir(parents=True, exist_ok=True)


def _load_or_create_jwt_secret() -> str:
    """
    The built-in default secret is public (it is in the source), so anyone could sign a
    teacher token with it. Without JWT_SECRET in the environment, a random secret is
    generated once and kept in DATA_DIR/.jwt_secret, so sessions survive restarts.
    """
    import logging
    import os
    import secrets as _secrets

    secret_file = settings.DATA_DIR / ".jwt_secret"
    try:
        existing = secret_file.read_text(encoding="utf-8").strip()
        if len(existing) >= 32:
            return existing
    except FileNotFoundError:
        pass
    value = _secrets.token_urlsafe(64)
    fd = os.open(str(secret_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(value)
    logging.getLogger(__name__).warning(
        "JWT_SECRET is not set; generated a random signing secret in %s. "
        "Set JWT_SECRET in .env to manage it yourself.", secret_file
    )
    return value


if not settings.JWT_SECRET or settings.JWT_SECRET == DEFAULT_JWT_SECRET or len(settings.JWT_SECRET) < 32:
    settings.JWT_SECRET = _load_or_create_jwt_secret()
