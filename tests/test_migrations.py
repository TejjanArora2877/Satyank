"""
Numbered schema migrations (backend/app/migrations.py): fresh databases, unversioned
databases from before migrations existed, re-runs, failures and newer schemas.
Each test points the app at its own database file.
"""
import sqlite3

import pytest

from backend.app import migrations
from backend.app.config import settings
from backend.app.database import init_db

EXPECTED_TABLES = {
    "documents", "document_chunks", "assessments", "rubric_criteria", "assessment_questions",
    "grading_records", "batch_jobs", "batch_items", "schema_migrations",
}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "eios.db"
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", path)
    return path


def _query(path, sql, params=()):
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _tables(path):
    return {r["name"] for r in _query(path, "SELECT name FROM sqlite_master WHERE type = 'table'")}


def _backups(path):
    return list(path.parent.glob("*.bak"))


def test_fresh_database_gets_full_schema_and_no_backup(db_path):
    applied = migrations.migrate()

    assert applied == [m.version for m in migrations.MIGRATIONS]
    assert EXPECTED_TABLES <= _tables(db_path)
    rows = _query(db_path, "SELECT version, name FROM schema_migrations ORDER BY version")
    assert [r["version"] for r in rows] == [m.version for m in migrations.MIGRATIONS]
    assert _backups(db_path) == [], "An empty new database needs no backup"


def test_second_run_is_a_no_op(db_path):
    migrations.migrate()
    assert migrations.migrate() == []
    init_db()
    assert len(_query(db_path, "SELECT * FROM schema_migrations")) == len(migrations.MIGRATIONS)


def test_unversioned_legacy_database_is_upgraded_once_with_backup(db_path):
    # Shape of a database from before multi-question support and later record columns
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE assessments (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, question TEXT NOT NULL, model_answer TEXT NOT NULL,
            total_marks REAL NOT NULL, doc_scope TEXT NOT NULL DEFAULT 'ALL', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE rubric_criteria (
            id TEXT PRIMARY KEY, assessment_id TEXT NOT NULL, order_index INTEGER NOT NULL,
            name TEXT NOT NULL, description TEXT NOT NULL, max_marks REAL NOT NULL,
            FOREIGN KEY (assessment_id) REFERENCES assessments (id) ON DELETE CASCADE
        );
        CREATE TABLE grading_records (
            id TEXT PRIMARY KEY, assessment_id TEXT, submission_type TEXT NOT NULL, submission_filename TEXT,
            student_text TEXT NOT NULL, total_score REAL NOT NULL, max_score REAL NOT NULL, percentage REAL NOT NULL,
            requires_teacher_review INTEGER NOT NULL DEFAULT 0, review_reasons TEXT, criterion_results TEXT NOT NULL,
            evidence_citations TEXT NOT NULL, provenance TEXT NOT NULL, created_at TEXT NOT NULL,
            FOREIGN KEY (assessment_id) REFERENCES assessments (id) ON DELETE SET NULL
        );
        INSERT INTO assessments VALUES ('a1', 'Old Quiz', 'What is a hash?', 'A digest.', 4, 'ALL', '2026-01-01', '2026-01-01');
        INSERT INTO rubric_criteria VALUES ('c1', 'a1', 0, 'Definition', 'Defines a hash.', 4);
        INSERT INTO grading_records VALUES ('r1', 'a1', 'text', NULL, 'answer', 3, 4, 75, 0, '[]', '[]', '[]', '{}', '2026-01-02');
    """)
    conn.close()

    assert migrations.migrate() == [m.version for m in migrations.MIGRATIONS]

    assert EXPECTED_TABLES <= _tables(db_path)
    question = _query(db_path, "SELECT * FROM assessment_questions WHERE assessment_id = 'a1'")
    assert len(question) == 1 and question[0]["question_text"] == "What is a hash?"
    crit = _query(db_path, "SELECT question_id FROM rubric_criteria WHERE id = 'c1'")[0]
    assert crit["question_id"] == question[0]["id"]
    rec = _query(db_path, "SELECT assessment_title, overall_feedback FROM grading_records WHERE id = 'r1'")[0]
    assert rec["assessment_title"] == "Old Quiz"

    backups = _backups(db_path)
    assert len(backups) == 1 and backups[0].name.startswith("eios.pre-migration-v0.")
    # The backup is the database as it was before the upgrade
    assert "assessment_questions" not in _tables(backups[0])

    # Later starts do nothing: no second backup, no duplicate Question 1
    assert migrations.migrate() == []
    assert len(_backups(db_path)) == 1
    assert len(_query(db_path, "SELECT * FROM assessment_questions")) == 1


def test_failed_migration_is_rolled_back_and_not_recorded(db_path, monkeypatch):
    migrations.migrate()
    before = migrations.latest_version()

    def broken(conn):
        conn.execute("CREATE TABLE half_done (id INTEGER);")
        conn.execute("INSERT INTO assessments (id) VALUES ('missing required columns');")

    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS + [
        migrations.Migration(before + 1, "broken on purpose", broken),
    ])
    with pytest.raises(sqlite3.IntegrityError):
        migrations.migrate()

    assert "half_done" not in _tables(db_path), "A failed migration must leave no partial change"
    versions = [r["version"] for r in _query(db_path, "SELECT version FROM schema_migrations")]
    assert max(versions) == before


def test_new_migration_runs_once_on_existing_database(db_path, monkeypatch):
    migrations.migrate()
    nxt = migrations.latest_version() + 1

    def add_column(conn):
        conn.execute("ALTER TABLE documents ADD COLUMN language TEXT;")

    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS + [
        migrations.Migration(nxt, "documents.language", add_column),
    ])
    assert migrations.migrate() == [nxt]
    assert migrations.migrate() == []
    assert "language" in {r["name"] for r in _query(db_path, "PRAGMA table_info(documents)")}
    assert any(b.name.startswith(f"eios.pre-migration-v{nxt - 1}.") for b in _backups(db_path))


def test_database_from_newer_app_is_refused(db_path):
    migrations.migrate()
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, 'from the future', '2027-01-01')",
        (migrations.latest_version() + 5,),
    )
    conn.commit()
    conn.close()

    with pytest.raises(migrations.SchemaTooNewError):
        migrations.migrate()


def test_answer_type_migration_defaults_existing_criteria_to_auto(db_path, monkeypatch):
    # A database at version 2, with a criterion written before answer_type existed
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in migrations.MIGRATIONS if m.version <= 2])
    migrations.migrate()
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        INSERT INTO assessments (id, title, question, model_answer, total_marks, doc_scope, created_at, updated_at)
        VALUES ('a1', 'Lines', 'Equation of a line?', 'y = mx + c', 2, 'ALL', '2026-01-01', '2026-01-01');
        INSERT INTO rubric_criteria (id, assessment_id, order_index, name, description, max_marks)
        VALUES ('c1', 'a1', 1, 'Equation', 'States y = mx + c.', 2);
    """)
    conn.commit()
    conn.close()
    monkeypatch.undo()
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", db_path)

    assert migrations.migrate() == [m.version for m in migrations.MIGRATIONS if m.version > 2]
    assert _query(db_path, "SELECT answer_type FROM rubric_criteria WHERE id = 'c1'")[0]["answer_type"] == "auto"
    conn = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE rubric_criteria SET answer_type = 'algebra' WHERE id = 'c1'")
    finally:
        conn.close()


def test_school_connections_migration_keeps_existing_batches(db_path, monkeypatch):
    # A database at version 4 with a ZIP batch
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in migrations.MIGRATIONS if m.version <= 4])
    migrations.migrate()
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        INSERT INTO batch_jobs (batch_id, assessment_title, status, created_at)
        VALUES ('b1', 'Quiz', 'completed', '2026-01-01');
        INSERT INTO batch_items (batch_id, seq, filename, file_path, status) VALUES ('b1', 0, 'a.txt', 'a.txt', 'completed');
    """)
    conn.commit()
    conn.close()
    monkeypatch.undo()
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", db_path)

    assert 5 in migrations.migrate()
    job = _query(db_path, "SELECT source, external_assignment, grades_sent_at FROM batch_jobs WHERE batch_id = 'b1'")[0]
    assert (job["source"], job["external_assignment"], job["grades_sent_at"]) == (None, None, None)
    assert _query(db_path, "SELECT external_ref FROM batch_items")[0]["external_ref"] is None
    assert _query(db_path, "SELECT COUNT(*) AS n FROM connector_accounts")[0]["n"] == 0


def test_database_with_another_change_under_the_same_number_is_refused(db_path):
    """A branch that also numbered its migration 3 ran on this database: ours must not be skipped silently."""
    migrations.migrate()
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE schema_migrations SET name = 'documents.language' WHERE version = 3")
    conn.commit()
    conn.close()

    with pytest.raises(migrations.SchemaMismatchError, match="documents.language.*document extraction version"):
        migrations.migrate()


def test_migrations_are_numbered_without_gaps_or_duplicates():
    """Two branches merged with the same number would leave one of the two never applied."""
    assert [m.version for m in migrations.MIGRATIONS] == list(range(1, len(migrations.MIGRATIONS) + 1))


def test_migration_3_adds_extraction_version_defaulting_to_1(db_path):
    conn = sqlite3.connect(str(db_path))
    conn.close()
    migrations.migrate()
    assert migrations.latest_version() >= 3
    cols = {r["name"]: r for r in _query(db_path, "PRAGMA table_info(documents)")}
    assert "extraction_version" in cols
    assert cols["extraction_version"]["notnull"] == 1
    assert cols["extraction_version"]["dflt_value"] == "1"

def _old_gitlab_numbering(db_path):
    """A database migrated by GitLab's main before the merge: 3 = answer_type, 4 = school connections."""
    migrations.migrate()
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        ALTER TABLE documents DROP COLUMN extraction_version;
        ALTER TABLE assessment_questions DROP COLUMN generation;
        DELETE FROM schema_migrations WHERE version IN (3, 6);
        UPDATE schema_migrations SET version = 3 WHERE name = 'criterion answer_type';
        UPDATE schema_migrations SET version = 4 WHERE name = 'school connections';
    """)
    conn.commit()
    conn.close()


def test_database_with_the_old_gitlab_numbering_is_renumbered_and_gets_the_missing_ones(db_path):
    _old_gitlab_numbering(db_path)
    assert "extraction_version" not in {r["name"] for r in _query(db_path, "PRAGMA table_info(documents)")}

    assert migrations.migrate() == [3, 6]

    recorded = {r["version"]: r["name"] for r in _query(db_path, "SELECT version, name FROM schema_migrations")}
    assert recorded == {m.version: m.name for m in migrations.MIGRATIONS}
    assert "extraction_version" in {r["name"] for r in _query(db_path, "PRAGMA table_info(documents)")}
    assert "answer_type" in {r["name"] for r in _query(db_path, "PRAGMA table_info(rubric_criteria)")}
    # The backup taken before renumbering still has the old numbers
    renumbering = [b for b in _backups(db_path) if ".pre-renumbering." in b.name]
    assert len(renumbering) == 1
    old = {r["version"]: r["name"] for r in _query(renumbering[0], "SELECT version, name FROM schema_migrations")}
    assert old[3] == "criterion answer_type" and old[4] == "school connections"
    # Nothing left to do on the next start
    assert migrations.migrate() == []


def test_database_from_before_school_connections_with_old_numbering_gets_all_missing(db_path):
    """GitLab's main before school connections: only 3 = answer_type."""
    _old_gitlab_numbering(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        DROP INDEX idx_batch_jobs_source;
        DROP TABLE connector_accounts;
        DROP TABLE connector_apps;
        ALTER TABLE batch_jobs DROP COLUMN source;
        ALTER TABLE batch_jobs DROP COLUMN external_assignment;
        ALTER TABLE batch_jobs DROP COLUMN grades_sent_at;
        ALTER TABLE batch_items DROP COLUMN external_ref;
        DELETE FROM schema_migrations WHERE name = 'school connections';
    """)
    conn.commit()
    conn.close()

    assert migrations.migrate() == [3, 5, 6]
    recorded = {r["version"]: r["name"] for r in _query(db_path, "SELECT version, name FROM schema_migrations")}
    assert recorded == {m.version: m.name for m in migrations.MIGRATIONS}
    assert "connector_accounts" in _tables(db_path)


def test_migration_6_adds_question_generation_column(db_path):
    migrations.migrate()
    assert migrations.latest_version() >= 6
    cols = {r["name"]: r for r in _query(db_path, "PRAGMA table_info(assessment_questions)")}
    assert "generation" in cols
    assert cols["generation"]["notnull"] == 0


def test_database_from_the_rubric_generation_branch_is_renumbered_and_gets_the_missing_ones(db_path, monkeypatch):
    """The branch had 4 = question generation, before main's 4 (answer_type) and 5 (school connections)."""
    everything = migrations.MIGRATIONS
    generation = next(m for m in everything if m.name == "question generation provenance")
    monkeypatch.setattr(migrations, "MIGRATIONS", everything[:3] + [
        migrations.Migration(4, generation.name, generation.apply)])
    migrations.migrate()
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        INSERT INTO assessments (id, title, question, model_answer, total_marks, doc_scope, created_at, updated_at)
        VALUES ('a1', 'Hashes', 'What is a hash?', 'A digest.', 4, 'ALL', '2026-01-01', '2026-01-01');
        INSERT INTO assessment_questions (id, assessment_id, question_order, question_text, model_answer, max_marks, generation)
        VALUES ('q1', 'a1', 1, 'What is a hash?', 'A digest.', 4, '{"model": "llama3.2"}');
    """)
    conn.commit()
    conn.close()
    monkeypatch.setattr(migrations, "MIGRATIONS", everything)

    assert migrations.migrate() == [4, 5]

    recorded = {r["version"]: r["name"] for r in _query(db_path, "SELECT version, name FROM schema_migrations")}
    assert recorded == {m.version: m.name for m in everything}
    assert _query(db_path, "SELECT generation FROM assessment_questions")[0]["generation"] == '{"model": "llama3.2"}'
    assert "answer_type" in {r["name"] for r in _query(db_path, "PRAGMA table_info(rubric_criteria)")}
    assert "connector_accounts" in _tables(db_path)
    # The backup taken before renumbering can still be opened by the branch
    (backup,) = [b for b in _backups(db_path) if ".pre-renumbering." in b.name]
    old = {r["version"]: r["name"] for r in _query(backup, "SELECT version, name FROM schema_migrations")}
    assert old[4] == "question generation provenance" and max(old) == 4
    assert migrations.migrate() == []
