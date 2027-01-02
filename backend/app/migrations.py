"""
Numbered SQLite schema migrations.

Each migration runs once per database, inside its own transaction, and is recorded in
the `schema_migrations` table only if it commits. On start, `migrate()` applies the
ones the database has not had yet, after writing one backup of an existing database.
A routine start with nothing pending only reads `schema_migrations`.

Adding a schema change:
  1. Write `_m000N_short_name(conn)` below. It may assume every earlier migration ran
     (except that 3 can run after 4 and 5 on a database from before the renumbering in
     _RENUMBERED, so those three must stay independent of each other).
  2. Append `Migration(N, "what it does", _m000N_short_name)` to MIGRATIONS.
  3. Never edit, rename or renumber a migration that has been released: databases already
     recorded its number and name as applied and will not run it again.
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


class SchemaMismatchError(RuntimeError):
    """The database had a different migration under a number that this version of the app uses."""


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
# Migration 3: which text extraction produced a document's chunks
# ---------------------------------------------------------------------------

def _m0003_extraction_version(conn: sqlite3.Connection):
    # Which text extraction produced a document's chunks (see services/document_indexer.py).
    # Documents indexed before this column existed are version 1 and are re-indexed on start.
    conn.execute("ALTER TABLE documents ADD COLUMN extraction_version INTEGER NOT NULL DEFAULT 1;")


# ---------------------------------------------------------------------------
# Migration 4: how each criterion is graded (auto, prose or math)
# ---------------------------------------------------------------------------

def _m0004_criterion_answer_type(conn: sqlite3.Connection):
    conn.execute(
        "ALTER TABLE rubric_criteria ADD COLUMN answer_type TEXT NOT NULL DEFAULT 'auto' "
        "CHECK (answer_type IN ('auto', 'prose', 'math'));"
    )


# ---------------------------------------------------------------------------
# Migration 5: school connections (Google Classroom, Microsoft Teams)
# ---------------------------------------------------------------------------

def _m0005_school_connections(conn: sqlite3.Connection):
    # The signed-in account per provider. Tokens are never stored here: they are kept
    # in the operating system's credential store (connectors/token_store.py).
    conn.execute("""
        CREATE TABLE connector_accounts (
            provider TEXT PRIMARY KEY,
            account_label TEXT NOT NULL,
            connected_at TEXT NOT NULL,
            scopes TEXT
        );
    """)
    # A school's own app ID, used instead of Satyank's (its secret, if any, is in the
    # credential store too)
    conn.execute("""
        CREATE TABLE connector_apps (
            provider TEXT PRIMARY KEY,
            client_id TEXT NOT NULL,
            tenant TEXT,
            updated_at TEXT NOT NULL
        );
    """)
    # Where an imported batch came from, so its grades can be sent back
    conn.execute("ALTER TABLE batch_jobs ADD COLUMN source TEXT;")
    conn.execute("ALTER TABLE batch_jobs ADD COLUMN external_assignment TEXT;")
    conn.execute("ALTER TABLE batch_jobs ADD COLUMN grades_sent_at TEXT;")
    conn.execute("ALTER TABLE batch_items ADD COLUMN external_ref TEXT;")
    conn.execute("CREATE INDEX idx_batch_jobs_source ON batch_jobs(source);")


# ---------------------------------------------------------------------------
# Migration 6: accounts (teachers, admins and students), sessions, one-time codes
# ---------------------------------------------------------------------------

def _m0006_accounts(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE users (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            display_name TEXT NOT NULL,
            email TEXT COLLATE NOCASE,
            role TEXT NOT NULL CHECK (role IN ('admin', 'teacher', 'student')),
            password_hash TEXT,
            is_owner INTEGER NOT NULL DEFAULT 0,
            disabled INTEGER NOT NULL DEFAULT 0,
            failed_logins INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT,
            password_changed_at TEXT,
            last_login_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE UNIQUE INDEX idx_users_email ON users(email) WHERE email IS NOT NULL;")
    conn.execute("CREATE INDEX idx_users_role ON users(role);")
    # Google / Microsoft accounts linked to a user (organization sign-in)
    conn.execute("""
        CREATE TABLE user_identities (
            provider TEXT NOT NULL,
            subject TEXT NOT NULL,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            email TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (provider, subject)
        );
    """)
    # id is the SHA-256 of the session token: the token itself is only in the cookie
    conn.execute("""
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL DEFAULT 'browser',
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            ip TEXT,
            user_agent TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_sessions_user ON sessions(user_id);")
    # Single-use secrets, stored as SHA-256: set-password codes for roster accounts and
    # sign-in links for the desktop app and `manage signin-link`
    conn.execute("""
        CREATE TABLE account_codes (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            purpose TEXT NOT NULL CHECK (purpose IN ('set_password', 'signin_link')),
            code_hash TEXT NOT NULL UNIQUE,
            created_by TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_account_codes_user ON account_codes(user_id);")
    conn.execute("""
        CREATE TABLE auth_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL,
            event TEXT NOT NULL,
            user_id TEXT,
            username TEXT,
            actor_id TEXT,
            ip TEXT,
            detail TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_auth_audit_at ON auth_audit(at);")


# ---------------------------------------------------------------------------
# Migration 7: who owns each document, assessment, grading record and batch
# ---------------------------------------------------------------------------

def _m0007_ownership(conn: sqlite3.Connection):
    # NULL: made before accounts existed, visible to every teacher. Not a foreign key, so
    # records keep their owner's id even if that account is ever removed.
    for table in ("documents", "assessments", "grading_records", "batch_jobs"):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN owner_id TEXT;")
        conn.execute(f"CREATE INDEX idx_{table}_owner ON {table}(owner_id);")


# ---------------------------------------------------------------------------
# Migration 8: the Code module (problems, tests, judging, code assessments)
# ---------------------------------------------------------------------------

def _m0008_coding(conn: sqlite3.Connection):
    # Problem statements, settings and the list of tests. The test files themselves live
    # under CODE_WORK_DIR/problems/<problem id>/tests/, named by the test's id.
    conn.execute("""
        CREATE TABLE code_problems (
            id TEXT PRIMARY KEY,
            owner_id TEXT,
            title TEXT NOT NULL,
            statement TEXT NOT NULL DEFAULT '',
            difficulty TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '[]',
            kind TEXT NOT NULL DEFAULT 'stdio',
            time_limit_ms INTEGER NOT NULL,
            memory_mb INTEGER NOT NULL,
            output_limit_mb REAL NOT NULL,
            input_file TEXT,
            output_file TEXT,
            checker TEXT NOT NULL,
            validator TEXT,
            languages TEXT NOT NULL DEFAULT '[]',
            time_factors TEXT NOT NULL DEFAULT '{}',
            starter TEXT NOT NULL DEFAULT '{}',
            signature TEXT,
            version INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'draft',
            validation TEXT,
            validated_version INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX idx_code_problems_owner ON code_problems(owner_id);")
    conn.execute("""
        CREATE TABLE code_test_groups (
            id TEXT PRIMARY KEY,
            problem_id TEXT NOT NULL REFERENCES code_problems(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            position INTEGER NOT NULL,
            points REAL NOT NULL,
            scoring TEXT NOT NULL DEFAULT 'proportional',
            is_sample INTEGER NOT NULL DEFAULT 0,
            UNIQUE (problem_id, name)
        );
    """)
    conn.execute("""
        CREATE TABLE code_tests (
            id TEXT PRIMARY KEY,
            problem_id TEXT NOT NULL REFERENCES code_problems(id) ON DELETE CASCADE,
            group_id TEXT NOT NULL REFERENCES code_test_groups(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            name TEXT NOT NULL,
            input_size INTEGER NOT NULL,
            input_sha256 TEXT NOT NULL,
            answer_size INTEGER,
            answer_sha256 TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (problem_id, name)
        );
    """)
    conn.execute("CREATE INDEX idx_code_tests_problem ON code_tests(problem_id, position);")
    conn.execute("""
        CREATE TABLE code_solutions (
            id TEXT PRIMARY KEY,
            problem_id TEXT NOT NULL REFERENCES code_problems(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            language TEXT NOT NULL,
            source TEXT NOT NULL,
            expected TEXT NOT NULL,
            is_main INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
    """)
    conn.execute("""
        CREATE TABLE code_assessments (
            id TEXT PRIMARY KEY,
            owner_id TEXT,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            score_rule TEXT NOT NULL DEFAULT 'best',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX idx_code_assessments_owner ON code_assessments(owner_id);")
    conn.execute("""
        CREATE TABLE code_assessment_problems (
            assessment_id TEXT NOT NULL REFERENCES code_assessments(id) ON DELETE CASCADE,
            problem_id TEXT NOT NULL REFERENCES code_problems(id),
            key TEXT NOT NULL,
            position INTEGER NOT NULL,
            points REAL NOT NULL,
            PRIMARY KEY (assessment_id, problem_id),
            UNIQUE (assessment_id, key)
        );
    """)
    conn.execute("""
        CREATE TABLE code_batches (
            id TEXT PRIMARY KEY,
            owner_id TEXT,
            assessment_id TEXT NOT NULL REFERENCES code_assessments(id) ON DELETE CASCADE,
            source TEXT NOT NULL DEFAULT 'upload',
            external_assignment TEXT,
            grades_sent_at TEXT,
            created_at TEXT NOT NULL
        );
    """)
    conn.execute("""
        CREATE TABLE code_submissions (
            id TEXT PRIMARY KEY,
            owner_id TEXT,
            user_id TEXT,
            kind TEXT NOT NULL,
            problem_id TEXT REFERENCES code_problems(id) ON DELETE CASCADE,
            assessment_id TEXT REFERENCES code_assessments(id) ON DELETE CASCADE,
            batch_id TEXT REFERENCES code_batches(id) ON DELETE SET NULL,
            student_key TEXT,
            student_name TEXT,
            language TEXT NOT NULL,
            source TEXT NOT NULL,
            source_sha256 TEXT NOT NULL,
            filename TEXT,
            stdin TEXT,
            created_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX idx_code_submissions_assessment ON code_submissions(assessment_id, student_key);")
    conn.execute("CREATE INDEX idx_code_submissions_problem ON code_submissions(problem_id, kind);")
    conn.execute("CREATE INDEX idx_code_submissions_batch ON code_submissions(batch_id);")
    conn.execute("CREATE INDEX idx_code_submissions_owner ON code_submissions(owner_id, kind, created_at);")
    conn.execute("""
        CREATE TABLE code_judgments (
            id TEXT PRIMARY KEY,
            submission_id TEXT NOT NULL REFERENCES code_submissions(id) ON DELETE CASCADE,
            is_current INTEGER NOT NULL DEFAULT 0,
            reason TEXT NOT NULL DEFAULT 'submit',
            status TEXT NOT NULL DEFAULT 'queued',
            verdict TEXT,
            score REAL,
            max_score REAL,
            compile_output TEXT,
            message TEXT,
            problem_version INTEGER,
            tests_sha256 TEXT,
            provenance TEXT,
            created_at TEXT NOT NULL,
            finished_at TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_code_judgments_submission ON code_judgments(submission_id, is_current);")
    conn.execute("""
        CREATE TABLE code_test_results (
            judgment_id TEXT NOT NULL REFERENCES code_judgments(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            test_id TEXT,
            name TEXT NOT NULL,
            group_name TEXT NOT NULL,
            is_sample INTEGER NOT NULL DEFAULT 0,
            verdict TEXT NOT NULL,
            score REAL NOT NULL DEFAULT 0,
            cpu_ms INTEGER, wall_ms INTEGER, memory_kb INTEGER, exit_code INTEGER,
            message TEXT, stdout TEXT, stderr TEXT, runs INTEGER,
            PRIMARY KEY (judgment_id, position)
        );
    """)
    # The judge's work queue: judging, validating a problem, generating its answers
    conn.execute("""
        CREATE TABLE code_jobs (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            ref_id TEXT NOT NULL,
            priority INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            attempts INTEGER NOT NULL DEFAULT 0,
            owner_id TEXT,
            worker INTEGER,
            error TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_code_jobs_queue ON code_jobs(status, priority, created_at);")
    conn.execute("CREATE INDEX idx_code_jobs_ref ON code_jobs(ref_id);")
    conn.execute("""
        CREATE TABLE code_batch_items (
            id TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL REFERENCES code_batches(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            filename TEXT NOT NULL,
            student_key TEXT,
            student_name TEXT,
            problem_id TEXT,
            language TEXT,
            submission_id TEXT REFERENCES code_submissions(id) ON DELETE SET NULL,
            status TEXT NOT NULL,
            message TEXT,
            source TEXT,
            external_ref TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_code_batch_items_batch ON code_batch_items(batch_id, position);")
    conn.execute("""
        CREATE TABLE code_adjustments (
            id TEXT PRIMARY KEY,
            assessment_id TEXT NOT NULL REFERENCES code_assessments(id) ON DELETE CASCADE,
            student_key TEXT NOT NULL,
            problem_id TEXT NOT NULL,
            delta REAL NOT NULL,
            reason TEXT NOT NULL,
            actor_id TEXT,
            created_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX idx_code_adjustments_cell ON code_adjustments(assessment_id, student_key, problem_id);")
    # Start-up CPU time of an empty program per language, toolchain and computer
    conn.execute("""
        CREATE TABLE code_calibrations (
            key TEXT PRIMARY KEY,
            startup_cpu_ms INTEGER NOT NULL,
            startup_memory_kb INTEGER NOT NULL,
            samples TEXT NOT NULL,
            measured_at TEXT NOT NULL
        );
    """)


def _m0009_classes(conn: sqlite3.Connection) -> None:
    """Classes and their members (M4), and pending organization sign-ins."""
    conn.execute("""
        CREATE TABLE classes (
            id TEXT PRIMARY KEY,
            owner_id TEXT REFERENCES users(id) ON DELETE SET NULL,
            name TEXT NOT NULL,
            section TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            provider TEXT,
            external_id TEXT,
            external_name TEXT,
            archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX idx_classes_owner ON classes(owner_id);")
    conn.execute("""
        CREATE TABLE class_members (
            class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('teacher', 'student')),
            roll_no TEXT NOT NULL DEFAULT '',
            external_id TEXT,
            added_by TEXT,
            added_at TEXT NOT NULL,
            PRIMARY KEY (class_id, user_id)
        );
    """)
    conn.execute("CREATE INDEX idx_class_members_user ON class_members(user_id);")
    conn.execute("""
        CREATE TABLE oidc_states (
            state_hash TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            verifier TEXT NOT NULL,
            nonce TEXT NOT NULL,
            next TEXT NOT NULL DEFAULT '/',
            created_at TEXT NOT NULL
        );
    """)


def _m0010_assignments(conn: sqlite3.Connection) -> None:
    """Assignments for a class (M5): coding work in Satyank's editor, or written work
    uploaded by students and graded by the written engine; drafts, written submissions
    and grade adjustments."""
    conn.execute("""
        CREATE TABLE assignments (
            id TEXT PRIMARY KEY,
            class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
            owner_id TEXT REFERENCES users(id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            instructions TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL CHECK (kind IN ('coding', 'written')),
            mode TEXT NOT NULL DEFAULT 'homework',
            code_assessment_id TEXT REFERENCES code_assessments(id) ON DELETE SET NULL,
            written_assessment_id TEXT REFERENCES assessments(id) ON DELETE SET NULL,
            opens_at TEXT,
            due_at TEXT,
            closes_at TEXT,
            late_penalty_pct REAL NOT NULL DEFAULT 0,
            late_penalty_cap_pct REAL NOT NULL DEFAULT 100,
            max_submissions INTEGER NOT NULL DEFAULT 0,
            score_rule TEXT NOT NULL DEFAULT 'best',
            feedback_policy TEXT NOT NULL DEFAULT 'counts',
            release_policy TEXT NOT NULL DEFAULT 'immediate',
            released_at TEXT,
            languages TEXT,
            status TEXT NOT NULL DEFAULT 'draft',
            published_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX idx_assignments_class ON assignments(class_id, status);")
    conn.execute("ALTER TABLE code_submissions ADD COLUMN assignment_id TEXT "
                 "REFERENCES assignments(id) ON DELETE CASCADE;")
    conn.execute("CREATE INDEX idx_code_submissions_assignment ON code_submissions(assignment_id, user_id, problem_id);")
    conn.execute("""
        CREATE TABLE code_drafts (
            assignment_id TEXT NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            problem_id TEXT NOT NULL,
            language TEXT NOT NULL,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (assignment_id, user_id, problem_id, language)
        );
    """)
    conn.execute("""
        CREATE TABLE written_submissions (
            id TEXT PRIMARY KEY,
            assignment_id TEXT NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            filename TEXT NOT NULL,
            batch_id TEXT,
            status TEXT NOT NULL,
            record_id TEXT,
            total_score REAL,
            max_score REAL,
            message TEXT,
            submitted_at TEXT NOT NULL,
            graded_at TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_written_submissions_student ON written_submissions(assignment_id, user_id);")
    conn.execute("""
        CREATE TABLE assignment_adjustments (
            id TEXT PRIMARY KEY,
            assignment_id TEXT NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            problem_id TEXT NOT NULL DEFAULT '',
            delta REAL NOT NULL,
            reason TEXT NOT NULL,
            actor_id TEXT,
            created_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX idx_assignment_adjustments ON assignment_adjustments(assignment_id, user_id);")


def _m0011_timed_tests(conn: sqlite3.Connection) -> None:
    """Timed tests (M6): each student's attempt with its own clock, the activity it logged,
    and submissions made for a student when the time ran out."""
    for column in ("duration_minutes INTEGER", "block_paste INTEGER NOT NULL DEFAULT 0",
                   "require_fullscreen INTEGER NOT NULL DEFAULT 0", "log_activity INTEGER NOT NULL DEFAULT 1"):
        conn.execute(f"ALTER TABLE assignments ADD COLUMN {column};")
    conn.execute("ALTER TABLE code_submissions ADD COLUMN auto_submitted INTEGER NOT NULL DEFAULT 0;")
    conn.execute("""
        CREATE TABLE assignment_attempts (
            id TEXT PRIMARY KEY,
            assignment_id TEXT NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            started_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            extra_minutes INTEGER NOT NULL DEFAULT 0,
            finished_at TEXT,
            finish_reason TEXT,
            last_seen_at TEXT,
            UNIQUE (assignment_id, user_id)
        );
    """)
    conn.execute("CREATE INDEX idx_attempts_open ON assignment_attempts(finished_at, ends_at);")
    conn.execute("""
        CREATE TABLE attempt_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempt_id TEXT NOT NULL REFERENCES assignment_attempts(id) ON DELETE CASCADE,
            at TEXT NOT NULL,
            kind TEXT NOT NULL,
            problem_id TEXT,
            detail TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_attempt_events ON attempt_events(attempt_id, at);")


def _m0012_desktop_signin(conn: sqlite3.Connection) -> None:
    """Organization sign-in for the desktop app (M7): the system browser signs in, then hands
    the session back to the app through its loopback address (RFC 8252)."""
    conn.execute("ALTER TABLE oidc_states ADD COLUMN handoff_hash TEXT;")
    conn.execute("ALTER TABLE oidc_states ADD COLUMN handoff_port INTEGER;")
    conn.execute("""
        CREATE TABLE desktop_handoffs (
            code_hash TEXT PRIMARY KEY,
            handoff_hash TEXT NOT NULL,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL
        );
    """)



# ---------------------------------------------------------------------------
# Migration 13: similarity reports (M8)
# ---------------------------------------------------------------------------

def _m0013_similarity(conn: sqlite3.Connection) -> None:
    """Similarity checks of code handed in for one problem of an assignment or of a code
    assessment: the report, with its settings so it can be explained and repeated, and the
    pairs it flags for a teacher to review. Flags never change marks."""
    conn.execute("""
        CREATE TABLE code_similarity_reports (
            id TEXT PRIMARY KEY,
            assignment_id TEXT REFERENCES assignments(id) ON DELETE CASCADE,
            assessment_id TEXT REFERENCES code_assessments(id) ON DELETE CASCADE,
            problem_id TEXT NOT NULL,
            created_by TEXT,
            created_at TEXT NOT NULL,
            settings TEXT NOT NULL,
            summary TEXT NOT NULL,
            excluded TEXT NOT NULL DEFAULT '[]',
            CHECK ((assignment_id IS NULL) <> (assessment_id IS NULL))
        );
    """)
    conn.execute("CREATE INDEX idx_similarity_reports_assignment ON code_similarity_reports(assignment_id, problem_id, created_at);")
    conn.execute("CREATE INDEX idx_similarity_reports_assessment ON code_similarity_reports(assessment_id, problem_id, created_at);")
    conn.execute("""
        CREATE TABLE code_similarity_pairs (
            id TEXT PRIMARY KEY,
            report_id TEXT NOT NULL REFERENCES code_similarity_reports(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            a_submission TEXT NOT NULL REFERENCES code_submissions(id) ON DELETE CASCADE,
            b_submission TEXT NOT NULL REFERENCES code_submissions(id) ON DELETE CASCADE,
            score REAL NOT NULL,
            jaccard REAL NOT NULL,
            containment_a REAL NOT NULL,
            containment_b REAL NOT NULL,
            shared INTEGER NOT NULL,
            review TEXT NOT NULL DEFAULT 'open' CHECK (review IN ('open', 'cleared', 'concern')),
            note TEXT NOT NULL DEFAULT '',
            reviewed_by TEXT,
            reviewed_at TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_similarity_pairs_report ON code_similarity_pairs(report_id, position);")


# ---------------------------------------------------------------------------
# Migration 14: asking to join a class, and students' playground
# ---------------------------------------------------------------------------

def _m0014_join_requests(conn: sqlite3.Connection) -> None:
    """Students ask to join a class and a teacher decides (services/join_requests.py). A
    newcomer's account is made only when they are approved: until then the request holds
    the username and the password's hash. Also the School's join code, and the code each
    student left in the playground."""
    conn.execute("ALTER TABLE classes ADD COLUMN accepts_requests INTEGER NOT NULL DEFAULT 1;")
    conn.execute("""
        CREATE TABLE class_join_requests (
            id TEXT PRIMARY KEY,
            class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
            user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
            display_name TEXT NOT NULL,
            roll_no TEXT NOT NULL DEFAULT '',
            username TEXT NOT NULL COLLATE NOCASE,
            password_hash TEXT,
            ip TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'declined')),
            created_at TEXT NOT NULL,
            decided_at TEXT,
            decided_by TEXT
        );
    """)
    conn.execute("CREATE INDEX idx_join_requests_class ON class_join_requests(class_id, status);")
    conn.execute("CREATE INDEX idx_join_requests_username ON class_join_requests(username, created_at);")
    # One waiting request per student and class, and one newcomer per username
    conn.execute("CREATE UNIQUE INDEX idx_join_requests_member ON class_join_requests(class_id, user_id) "
                 "WHERE status = 'pending' AND user_id IS NOT NULL;")
    conn.execute("CREATE UNIQUE INDEX idx_join_requests_newcomer ON class_join_requests(username) "
                 "WHERE status = 'pending' AND user_id IS NULL;")
    conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);")
    conn.execute("""
        CREATE TABLE playground_drafts (
            user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            draft TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)


MIGRATIONS: List[Migration] = [
    Migration(1, "baseline schema", _m0001_baseline),
    Migration(2, "BM25 index tables", _m0002_bm25_tables),
    Migration(3, "document extraction version", _m0003_extraction_version),
    Migration(4, "criterion answer_type", _m0004_criterion_answer_type),
    Migration(5, "school connections", _m0005_school_connections),
    Migration(6, "accounts", _m0006_accounts),
    Migration(7, "ownership", _m0007_ownership),
    Migration(8, "code module", _m0008_coding),
    Migration(9, "classes and organization sign-in", _m0009_classes),
    Migration(10, "assignments", _m0010_assignments),
    Migration(11, "timed tests", _m0011_timed_tests),
    Migration(12, "desktop sign-in", _m0012_desktop_signin),
    Migration(13, "similarity", _m0013_similarity),
    Migration(14, "join requests and playground drafts", _m0014_join_requests),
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


# Migrations that were released under another number, as (name, old number, new number).
# GitLab's main numbered "criterion answer_type" 3 and "school connections" 4 while GitHub's
# main used 3 for "document extraction version"; the merged history keeps GitHub's 3.
# A database still holding the old numbers is moved to the new ones (largest first, so the
# numbers never collide), and the migration it never had (3) then runs as a missing one.
_RENUMBERED = (
    ("school connections", 4, 5),
    ("criterion answer_type", 3, 4),
)


def _renumber_moved_migrations(conn: sqlite3.Connection):
    recorded = dict(conn.execute("SELECT version, name FROM schema_migrations").fetchall())
    moves = [(name, old, new) for name, old, new in _RENUMBERED if recorded.get(old) == name]
    if not moves:
        return
    # The copy keeps the old numbers, so the branch that wrote them can still open it
    backup_database("pre-renumbering")
    conn.execute("BEGIN IMMEDIATE;")
    try:
        for name, old, new in moves:
            conn.execute("UPDATE schema_migrations SET version = ? WHERE version = ? AND name = ?", (new, old, name))
        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise
    for name, old, new in moves:
        logger.warning(f"Schema migration '{name}' was recorded as version {old}; it is version {new} now.")


def _applied_versions(conn: sqlite3.Connection) -> set:
    return {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}


def _check_recorded_names(conn: sqlite3.Connection):
    """
    Refuses a database on which another change ran under one of our numbers (it was opened by a
    branch that numbered its migration the same). Going by the number alone, ours would be
    skipped silently and its columns would be missing.
    """
    known = {m.version: m.name for m in MIGRATIONS}
    for version, name in conn.execute("SELECT version, name FROM schema_migrations ORDER BY version"):
        if known.get(version, name) != name:
            raise SchemaMismatchError(
                f"Schema version {version} of this database is '{name}', but in this version of the app it is "
                f"'{known[version]}': the database was used with a different branch of the app. Start that branch, "
                f"or restore the backup made before its migration "
                f"({settings.SQLITE_DB_PATH.stem}.pre-migration-v*.bak in {settings.SQLITE_DB_PATH.parent})."
            )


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
        _renumber_moved_migrations(conn)
        _check_recorded_names(conn)
        version = _current_version(conn)
        if version > latest_version():
            raise SchemaTooNewError(
                f"The database is at schema version {version}, but this version of the app only "
                f"knows up to {latest_version()}. Update the app, or restore an older database backup."
            )
        # Every migration not recorded, not only those above the highest: a renumbered
        # database can be missing one below it (see _RENUMBERED)
        applied_before = _applied_versions(conn)
        pending = [m for m in MIGRATIONS if m.version not in applied_before]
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
                if m.version in _applied_versions(conn):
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
