import logging
import sqlite3
from typing import Generator
from contextlib import contextmanager
from backend.app.config import settings
from backend.app.migrations import migrate

logger = logging.getLogger(__name__)

def get_db_connection() -> sqlite3.Connection:
    """Creates a connection to the SQLite database with WAL mode and foreign keys enabled."""
    # Writers wait up to SQLITE_BUSY_TIMEOUT_S for each other instead of failing at once
    conn = sqlite3.connect(str(settings.SQLITE_DB_PATH), check_same_thread=False,
                           timeout=settings.SQLITE_BUSY_TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn

@contextmanager
def get_db() -> Generator[sqlite3.Connection, None, None]:
    """Context manager for handling database transactions."""
    conn = get_db_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    """
    Brings the database schema up to date by applying any pending numbered migrations
    (see backend/app/migrations.py). Safe to call repeatedly: with nothing pending it is
    a single query.
    """
    migrate()
