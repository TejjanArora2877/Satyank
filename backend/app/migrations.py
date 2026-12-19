"""
Numbered SQLite schema migrations.

Each migration runs once per database, inside its own transaction, and is recorded in
the `schema_migrations` table only if it commits. On start, `migrate()` applies the
ones the database has not had yet, after writing one backup of an existing database.
A routine start with nothing pending is a single query.

Adding a schema change:
  1. Write `_m000N_short_name(conn)` below. It may assume every earlier migration ran.
  2. Append `Migration(N, "what it does", _m000N_short_name)` to MIGRATIONS.
  3. Never edit or renumber a migration that has been released: databases already
     recorded it as applied and will not run it again.
SQLite runs DDL inside transactions, so a failing migration leaves no partial change.

Migration 1 is the baseline: everything `init_db` did before migrations existed. Older
databases have no record of which of those steps they already had, so it checks before
each change and works on any of them.
"""
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Callable, List, NamedTuple

from backend.app.config import settings

logger = logging.getLogger(__name__)


class Migration(NamedTuple):
    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]


class SchemaTooNewError(RuntimeError):
    """The database was migrated by a newer version of the app."""


# ---------------------------------------------------------------------------
# Migration 1: baseline schema
# ---------------------------------------------------------------------------

GRADING_RECORDS_COLUMNS_SQL = """
    id TEXT PRIMARY KEY,
    assessment_id TEXT,
    assessment_title TEXT,
    submission_type TEXT NOT NULL,
    submission_filename TEXT,
    student_text TEXT NOT NULL,
    total_score REAL NOT NULL,
    max_score REAL NOT NULL,
    percentage REAL NOT NULL,
    requires_teacher_review INTEGER NOT NULL DEFAULT 0,
    review_reasons TEXT,
    criterion_results TEXT NOT NULL,
    evidence_citations TEXT NOT NULL,
    provenance TEXT NOT NULL,
    question_results TEXT,
    overall_feedback TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (assessment_id) REFERENCES assessments (id) ON DELETE SET NULL
"""

GRADING_RECORDS_COLUMN_NAMES = (
    "id, assessment_id, assessment_title, submission_type, submission_filename, "
    "student_text, total_score, max_score, percentage, requires_teacher_review, "
    "review_reasons, criterion_results, evidence_citations, provenance, "
    "question_results, overall_feedback, created_at"
)


def _columns(conn: sqlite3.Connection, table: str) -> set:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table});")}


def _m0001_baseline(conn: sqlite3.Connection):
    # Institutional reference documents
    conn.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            doc_type TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            total_pages INTEGER,
            total_chunks INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'queued',
            error_message TEXT,
            created_at TEXT NOT NULL,
            indexed_at TEXT
        );
    """)

    # Chunk text and page mapping, for lexical retrieval and provenance
    conn.execute("""
        CREATE TABLE IF NOT EXISTS document_chunks (
            id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            page_number INTEGER,
            text TEXT NOT NULL,
            char_count INTEGER NOT NULL,
            FOREIGN KEY (document_id) REFERENCES documents (id) ON DELETE CASCADE
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_doc ON document_chunks(document_id);")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS assessments (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            question TEXT NOT NULL,
            model_answer TEXT NOT NULL,
            total_marks REAL NOT NULL,
            doc_scope TEXT NOT NULL DEFAULT 'ALL',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS rubric_criteria (
            id TEXT PRIMARY KEY,
            assessment_id TEXT NOT NULL,
            question_id TEXT,
            order_index INTEGER NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            max_marks REAL NOT NULL,
            FOREIGN KEY (assessment_id) REFERENCES assessments (id) ON DELETE CASCADE,
            FOREIGN KEY (question_id) REFERENCES assessment_questions (id) ON DELETE CASCADE
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rubric_assessment ON rubric_criteria(assessment_id);")

    # Questions of multi-question assessments
    conn.execute("""
        CREATE TABLE IF NOT EXISTS assessment_questions (
            id TEXT PRIMARY KEY,
            assessment_id TEXT NOT NULL,
            question_order INTEGER NOT NULL,
            question_text TEXT NOT NULL,
            model_answer TEXT,
            max_marks REAL NOT NULL,
            FOREIGN KEY (assessment_id) REFERENCES assessments (id) ON DELETE CASCADE
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_questions_assessment ON assessment_questions(assessment_id);")

    if "question_id" not in _columns(conn, "rubric_criteria"):
        conn.execute(
            "ALTER TABLE rubric_criteria ADD COLUMN question_id TEXT "
            "REFERENCES assessment_questions(id) ON DELETE CASCADE;"
        )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rubric_question ON rubric_criteria(question_id);")

    # Single-question assessments from before multi-question support: give each a
    # Question 1 built from assessment.question / model_answer and link its criteria to it.
    for a in conn.execute("SELECT id, question, model_answer, total_marks FROM assessments;").fetchall():
        has_questions = conn.execute(
            "SELECT 1 FROM assessment_questions WHERE assessment_id = ? LIMIT 1", (a["id"],)
        ).fetchone()
        if has_questions:
            continue
        qid = str(uuid.uuid4())
        conn.execute("""
            INSERT INTO assessment_questions (id, assessment_id, question_order, question_text, model_answer, max_marks)
            VALUES (?, ?, 1, ?, ?, ?)
        """, (qid, a["id"], a["question"] or "", a["model_answer"] or "", float(a["total_marks"] or 0.0)))
        conn.execute(
            "UPDATE rubric_criteria SET question_id = ? WHERE assessment_id = ? AND question_id IS NULL",
            (qid, a["id"]),
        )

    # Audit and provenance records for grading. Records outlive their assessment:
    # deleting an assessment sets assessment_id to NULL, and the stored
    # assessment_title keeps the record readable.
    conn.execute(f"CREATE TABLE IF NOT EXISTS grading_records ({GRADING_RECORDS_COLUMNS_SQL});")
    rec_cols = _columns(conn, "grading_records")
    for column in ("question_results", "overall_feedback", "assessment_title"):
        if column not in rec_cols:
            conn.execute(f"ALTER TABLE grading_records ADD COLUMN {column} TEXT;")
    conn.execute("""
        UPDATE grading_records
        SET assessment_title = (SELECT a.title FROM assessments a WHERE a.id = grading_records.assessment_id)
        WHERE assessment_title IS NULL
    """)

    # Databases created with ON DELETE CASCADE lost grading history whenever an
    # assessment was deleted. SQLite cannot change a foreign key in place, so the table
    # is rebuilt with the new definition.
    fks = conn.execute("PRAGMA foreign_key_list(grading_records);").fetchall()
    if any(fk["table"] == "assessments" and fk["on_delete"].upper() == "CASCADE" for fk in fks):
        logger.warning("Migrating grading_records: assessment deletes will no longer delete grading history.")
        conn.execute("DROP TABLE IF EXISTS grading_records_new;")
        conn.execute(f"CREATE TABLE grading_records_new ({GRADING_RECORDS_COLUMNS_SQL});")
        conn.execute(f"""
            INSERT INTO grading_records_new ({GRADING_RECORDS_COLUMN_NAMES})
            SELECT {GRADING_RECORDS_COLUMN_NAMES} FROM grading_records
        """)
        conn.execute("DROP TABLE grading_records;")
        conn.execute("ALTER TABLE grading_records_new RENAME TO grading_records;")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_records_assessment_created "
        "ON grading_records(assessment_id, created_at);"
    )
    # Newest-first paging of all records (the unfiltered Results list)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_records_created ON grading_records(created_at);")

    # ZIP batch grading jobs, persisted so progress, results and CSV export survive a
    # restart and unfinished batches resume. status: processing (waiting or running),
    # completed, failed. A job is waiting until started_at is set.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS batch_jobs (
            batch_id TEXT PRIMARY KEY,
            assessment_id TEXT,
            assessment_title TEXT NOT NULL,
            feedback_mode TEXT,
            temp_dir TEXT,
            status TEXT NOT NULL,
            error_message TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT,
            total_duration_s REAL
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_batch_jobs_status ON batch_jobs(status, created_at);")
    # One row per extracted file. status: pending, completed, failed, skipped.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS batch_items (
            batch_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            filename TEXT NOT NULL,
            file_path TEXT NOT NULL,
            status TEXT NOT NULL,
            result_json TEXT,
            PRIMARY KEY (batch_id, seq),
            FOREIGN KEY (batch_id) REFERENCES batch_jobs (batch_id) ON DELETE CASCADE
        );
    """)


# ---------------------------------------------------------------------------
# Migration 2: BM25 lexical index stored in SQLite
# ---------------------------------------------------------------------------

def _m0002_bm25_tables(conn: sqlite3.Connection):
    # Replaces bm25_corpus.json. One row per indexed chunk; deleting the chunk (or its
    # document) removes its index rows too. doc_key is AUTOINCREMENT so keys are never
    # reused, which lets the search cache detect any change from (count, max key).
    conn.execute("""
        CREATE TABLE bm25_docs (
            doc_key INTEGER PRIMARY KEY AUTOINCREMENT,
            chunk_id TEXT NOT NULL UNIQUE,
            document_id TEXT NOT NULL,
            token_count INTEGER NOT NULL,
            FOREIGN KEY (chunk_id) REFERENCES document_chunks (id) ON DELETE CASCADE
        );
    """)
    conn.execute("CREATE INDEX idx_bm25_docs_document ON bm25_docs(document_id);")
    conn.execute("""
        CREATE TABLE bm25_terms (
            term_id INTEGER PRIMARY KEY,
            term TEXT NOT NULL UNIQUE
        );
    """)
    # How often each term occurs in each chunk. first_pos is the order in which the term
    # first appears in the chunk (0, 1, 2, ...): with doc_key it reproduces the order in
    # which rank_bm25 summed idf values, so scores match it to the last bit.
    conn.execute("""
        CREATE TABLE bm25_postings (
            term_id INTEGER NOT NULL,
            doc_key INTEGER NOT NULL,
            tf INTEGER NOT NULL,
            first_pos INTEGER NOT NULL,
            PRIMARY KEY (term_id, doc_key),
            FOREIGN KEY (doc_key) REFERENCES bm25_docs (doc_key) ON DELETE CASCADE
        ) WITHOUT ROWID;
    """)
    # For the cascade from bm25_docs (which looks postings up by doc_key)
    conn.execute("CREATE INDEX idx_bm25_postings_doc ON bm25_postings(doc_key);")


# ---------------------------------------------------------------------------
# Migration 3: users, refresh sessions, ownership and audit records
# ---------------------------------------------------------------------------

def _m0003_auth_and_resource_ownership(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('teacher', 'student')),
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_role ON users(role);")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS teacher_profiles (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL UNIQUE,
            department TEXT,
            additional_profile TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS student_profiles (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL UNIQUE,
            enrollment_number TEXT,
            department TEXT,
            additional_profile TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS refresh_sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            hashed_refresh_token TEXT NOT NULL UNIQUE,
            expires_at TEXT NOT NULL,
            revoked_at TEXT,
            replaced_by TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_refresh_user ON refresh_sessions(user_id, revoked_at);")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS auth_attempts (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL,
            ip_address TEXT,
            succeeded INTEGER NOT NULL DEFAULT 0,
            attempted_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_auth_attempt_email ON auth_attempts(email, attempted_at);")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS security_audit_log (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            event TEXT NOT NULL,
            resource_type TEXT,
            resource_id TEXT,
            ip_address TEXT,
            created_at TEXT NOT NULL
        );
    """)

    for table in ("documents", "assessments", "grading_records", "batch_jobs"):
        cols = _columns(conn, table)
        if "owner_id" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN owner_id TEXT")
    if "assessment_id" not in _columns(conn, "documents"):
        conn.execute("ALTER TABLE documents ADD COLUMN assessment_id TEXT")
    if "status" not in _columns(conn, "assessments"):
        conn.execute("ALTER TABLE assessments ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
    if "deadline" not in _columns(conn, "assessments"):
        conn.execute("ALTER TABLE assessments ADD COLUMN deadline TEXT")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_owner ON documents(owner_id);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_assessments_owner ON assessments(owner_id);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_records_owner ON grading_records(owner_id);")


# ---------------------------------------------------------------------------
# Migration 4: submissions and evaluation publication workflow
# ---------------------------------------------------------------------------

def _m0004_submissions_and_results(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS submissions (
            id TEXT PRIMARY KEY,
            assessment_id TEXT NOT NULL,
            student_id TEXT NOT NULL,
            file_reference TEXT,
            submission_status TEXT NOT NULL DEFAULT 'submitted',
            submitted_at TEXT NOT NULL,
            FOREIGN KEY (assessment_id) REFERENCES assessments(id) ON DELETE CASCADE,
            FOREIGN KEY (student_id) REFERENCES users(id) ON DELETE CASCADE
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_submissions_assessment ON submissions(assessment_id);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_submissions_student ON submissions(student_id);")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS evaluation_results (
            id TEXT PRIMARY KEY,
            submission_id TEXT NOT NULL UNIQUE,
            grading_record_id TEXT,
            total_marks REAL,
            feedback TEXT,
            evaluation_status TEXT NOT NULL DEFAULT 'draft',
            published_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (submission_id) REFERENCES submissions(id) ON DELETE CASCADE,
            FOREIGN KEY (grading_record_id) REFERENCES grading_records(id) ON DELETE SET NULL
        );
    """)

    cols = _columns(conn, "grading_records")
    for column, definition in (
        ("student_id", "TEXT"),
        ("submission_id", "TEXT"),
        ("teacher_id", "TEXT"),
        ("evaluation_status", "TEXT NOT NULL DEFAULT 'draft'"),
        ("published_at", "TEXT"),
    ):
        if column not in cols:
            conn.execute(f"ALTER TABLE grading_records ADD COLUMN {column} {definition}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_records_student ON grading_records(student_id);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_records_teacher ON grading_records(teacher_id);")


# ---------------------------------------------------------------------------
# Migration 5: one answer per student per assessment
# ---------------------------------------------------------------------------

def _m0005_single_submission_per_assignment(conn: sqlite3.Connection):
    conn.execute("""
        DELETE FROM submissions
        WHERE id IN (
            SELECT id
            FROM (
                SELECT id,
                       ROW_NUMBER() OVER (
                           PARTITION BY assessment_id, student_id
                           ORDER BY submitted_at DESC, rowid DESC
                       ) AS submission_rank
                FROM submissions
            )
            WHERE submission_rank > 1
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_submissions_student_assessment
        ON submissions(student_id, assessment_id)
    """)


# ---------------------------------------------------------------------------
# Migration 6: grading lifecycle of submissions
# ---------------------------------------------------------------------------

def _m0006_submission_grading_lifecycle(conn: sqlite3.Connection):
    # submissions.submission_status now follows the grading lifecycle:
    #   submitted -> queued -> grading -> graded -> published
    #   failures: extraction_failed, grading_failed (reason in grading_error)
    cols = _columns(conn, "submissions")
    for column in ("grading_error", "grading_started_at", "graded_at"):
        if column not in cols:
            conn.execute(f"ALTER TABLE submissions ADD COLUMN {column} TEXT")
    # Batch items that grade an existing student submission point at it
    if "submission_id" not in _columns(conn, "batch_items"):
        conn.execute("ALTER TABLE batch_items ADD COLUMN submission_id TEXT")
    # Submissions graded by the old code path got a 'draft' evaluation_results row; keep
    # the newest grading record per submission linked so the unique index below holds.
    conn.execute("""
        UPDATE grading_records SET submission_id = NULL
        WHERE submission_id IS NOT NULL AND rowid NOT IN (
            SELECT MAX(rowid) FROM grading_records WHERE submission_id IS NOT NULL GROUP BY submission_id
        )
    """)
    # One grading record per student submission: a re-grade replaces it
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_records_submission
        ON grading_records(submission_id) WHERE submission_id IS NOT NULL
    """)


# ---------------------------------------------------------------------------
# Migration 7: login rate limit per (email, client IP)
# ---------------------------------------------------------------------------

def _m0007_login_attempts_by_ip(conn: sqlite3.Connection):
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_auth_attempt_email_ip ON auth_attempts(email, ip_address, attempted_at);"
    )


MIGRATIONS: List[Migration] = [
    Migration(1, "baseline schema", _m0001_baseline),
    Migration(2, "BM25 index tables", _m0002_bm25_tables),
    Migration(3, "authentication and resource ownership", _m0003_auth_and_resource_ownership),
    Migration(4, "submissions and evaluation publication", _m0004_submissions_and_results),
    Migration(5, "one answer per student per assessment", _m0005_single_submission_per_assignment),
    Migration(6, "submission grading lifecycle", _m0006_submission_grading_lifecycle),
    Migration(7, "login attempts counted per email and IP", _m0007_login_attempts_by_ip),
]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def _connect() -> sqlite3.Connection:
    # isolation_level=None: transactions are opened and closed explicitly below
    conn = sqlite3.connect(str(settings.SQLITE_DB_PATH), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def _current_version(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]


def _has_existing_data(conn: sqlite3.Connection) -> bool:
    return conn.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name != 'schema_migrations'
        LIMIT 1
    """).fetchone() is not None


def backup_database(reason: str):
    """Writes a consistent copy of the SQLite database next to it."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = settings.SQLITE_DB_PATH.with_name(f"{settings.SQLITE_DB_PATH.stem}.{reason}.{stamp}.bak")
    src = sqlite3.connect(str(settings.SQLITE_DB_PATH))
    dst = sqlite3.connect(str(backup_path))
    try:
        src.backup(dst)
        logger.warning(f"Database backed up to {backup_path}")
    finally:
        dst.close()
        src.close()


def latest_version() -> int:
    return MIGRATIONS[-1].version


def migrate() -> List[int]:
    """Applies pending migrations in order and returns the versions applied."""
    conn = _connect()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
        """)
        version = _current_version(conn)
        if version > latest_version():
            raise SchemaTooNewError(
                f"The database is at schema version {version}, but this version of the app only "
                f"knows up to {latest_version()}. Update the app, or restore an older database backup."
            )
        pending = [m for m in MIGRATIONS if m.version > version]
        if not pending:
            return []

        if _has_existing_data(conn):
            backup_database(f"pre-migration-v{version}")

        applied = []
        for m in pending:
            # IMMEDIATE takes the write lock, so two processes starting together
            # cannot both apply the same migration
            conn.execute("BEGIN IMMEDIATE;")
            try:
                if _current_version(conn) >= m.version:
                    conn.execute("ROLLBACK;")
                    continue
                m.apply(conn)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (m.version, m.name, datetime.now(timezone.utc).isoformat()),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                logger.error(f"Schema migration {m.version} ({m.name}) failed; the database was left unchanged by it.")
                raise
            logger.info(f"Applied schema migration {m.version}: {m.name}")
            applied.append(m.version)
        return applied
    finally:
        conn.close()
