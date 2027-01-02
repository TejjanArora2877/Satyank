"""
The judge's work queue and its workers.

Jobs live in the code_jobs table, so a restart loses nothing: jobs that were running when
Satyank stopped are queued again at start-up, and a job that fails 3 times is given up
(its handler records a judge error, never charged to the student). Workers claim the most
urgent job with one UPDATE ... RETURNING, so two workers never take the same job.

Priorities (lower runs first): 0 Run and the playground (someone is waiting), 1 Submit,
2 grading uploads and rejudging, 3 validating a problem and generating its answers.

Each worker is a thread pinned to its own CPU core (the sandbox sets the program's
affinity), so timings don't depend on what else is running. Progress (tests done/total)
is kept in memory for polling; results are written once, when a job ends.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Optional, Tuple

from backend.app.config import settings
from backend.app.database import get_db

logger = logging.getLogger(__name__)

PRIORITY = {"playground": 0, "run": 0, "submit": 1, "graded": 2, "rejudge": 2, "solution": 3,
            "validate": 3, "generate": 3}
MAX_ATTEMPTS = 3
PRUNE_EVERY_S = 3600
KEEP_RUNS_DAYS = 7

Handler = Callable[[dict, int, Optional[int]], None]
_handlers: Dict[str, Handler] = {}
_failure_handlers: Dict[str, Callable[[dict, str], None]] = {}
_progress: Dict[str, Tuple[int, int]] = {}
_progress_lock = threading.Lock()


def register(kind: str, handler: Handler, on_failure: Callable[[dict, str], None]) -> None:
    _handlers[kind] = handler
    _failure_handlers[kind] = on_failure


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def enqueue(conn, kind: str, ref_id: str, priority: int, owner_id: Optional[str] = None) -> str:
    """Adds a job inside the caller's transaction; call wake() after it commits."""
    job_id = str(uuid.uuid4())
    conn.execute("INSERT INTO code_jobs (id, kind, ref_id, priority, status, owner_id, created_at) "
                 "VALUES (?, ?, ?, ?, 'queued', ?, ?)", (job_id, kind, ref_id, priority, owner_id, _now()))
    return job_id


def active_job(kind: str, ref_id: str) -> Optional[dict]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM code_jobs WHERE kind = ? AND ref_id = ? AND status IN ('queued', 'running') "
                           "ORDER BY created_at DESC LIMIT 1", (kind, ref_id)).fetchone()
    return dict(row) if row else None


def latest_job(kind: str, ref_id: str) -> Optional[dict]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM code_jobs WHERE kind = ? AND ref_id = ? ORDER BY created_at DESC LIMIT 1",
                           (kind, ref_id)).fetchone()
    return dict(row) if row else None


def queue_position(job_id: str) -> int:
    """How many jobs will run before this one (0 when it is running or next)."""
    with get_db() as conn:
        row = conn.execute("SELECT priority, created_at, status FROM code_jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None or row["status"] != "queued":
            return 0
        return conn.execute("SELECT COUNT(*) FROM code_jobs WHERE status = 'queued' AND "
                            "(priority < ? OR (priority = ? AND created_at < ?))",
                            (row["priority"], row["priority"], row["created_at"])).fetchone()[0]


def set_progress(ref_id: str, done: int, total: int) -> None:
    with _progress_lock:
        _progress[ref_id] = (done, total)


def progress(ref_id: str) -> Optional[Tuple[int, int]]:
    with _progress_lock:
        return _progress.get(ref_id)


def clear_progress(ref_id: str) -> None:
    with _progress_lock:
        _progress.pop(ref_id, None)


# ─── Workers ─────────────────────────────────────────────────────────────────

def worker_count() -> int:
    if settings.CODE_JUDGE_WORKERS > 0:
        return settings.CODE_JUDGE_WORKERS
    return max(1, (os.cpu_count() or 2) // 2)


def _cores() -> list:
    if hasattr(os, "sched_getaffinity"):
        return sorted(os.sched_getaffinity(0))
    return list(range(os.cpu_count() or 1))


def core_for(worker: int, workers: int) -> Optional[int]:
    """Every other logical core first (two hyper-threads of one core would slow each other)."""
    if not settings.CODE_PIN_WORKERS_TO_CORES:
        return None
    cores = _cores()
    if len(cores) < 2:
        return None
    spread = cores[1::2] + cores[0::2] if len(cores) >= 2 * workers else cores[1:] + cores[:1]
    return spread[worker % len(spread)]


class JudgeService:
    def __init__(self):
        self._threads: list = []
        self._wake = threading.Condition()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last_prune = 0.0

    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def recover(self) -> int:
        """Puts back jobs a stopped Satyank left running (one Satyank process per database)."""
        with get_db() as conn:
            n = conn.execute("UPDATE code_jobs SET status = 'queued', worker = NULL WHERE status = 'running'").rowcount
        if n:
            logger.warning("Re-queued %d judge job(s) interrupted by a restart", n)
        return n

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self._stop.clear()
            n = worker_count()
            self._threads = [threading.Thread(target=self._loop, args=(i, core_for(i, n)), name=f"judge-{i}",
                                              daemon=True) for i in range(n)]
            for t in self._threads:
                t.start()
            logger.info("Started %d judge worker(s)", n)

    def start_if_needed(self) -> None:
        with get_db() as conn:
            pending = conn.execute("SELECT 1 FROM code_jobs WHERE status = 'queued' LIMIT 1").fetchone()
        if pending:
            self.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self.wake()
        for t in self._threads:
            t.join(timeout)
        self._threads = []

    def wake(self) -> None:
        with self._wake:
            self._wake.notify_all()

    def _claim(self, worker: int) -> Optional[dict]:
        with get_db() as conn:
            row = conn.execute("""
                UPDATE code_jobs SET status = 'running', worker = ?, started_at = ?, attempts = attempts + 1
                WHERE id = (SELECT id FROM code_jobs WHERE status = 'queued'
                            ORDER BY priority, created_at LIMIT 1) AND status = 'queued'
                RETURNING *""", (worker, _now())).fetchone()
        return dict(row) if row else None

    def _finish(self, job: dict, status: str, error: Optional[str] = None) -> None:
        with get_db() as conn:
            conn.execute("UPDATE code_jobs SET status = ?, error = ?, finished_at = ? WHERE id = ?",
                         (status, error, _now(), job["id"]))

    def run_one(self, worker: int = 0, core: Optional[int] = None) -> bool:
        """Claims and runs one job; False when the queue is empty (used by tests too)."""
        job = self._claim(worker)
        if job is None:
            return False
        handler = _handlers.get(job["kind"])
        try:
            if handler is None:
                raise RuntimeError(f"No handler for {job['kind']} jobs")
            handler(job, worker, core)
            self._finish(job, "done")
        except Exception as exc:  # noqa: BLE001 - a failed job must never stop the worker
            logger.exception("Judge job %s (%s) failed on attempt %d", job["id"], job["kind"], job["attempts"])
            if job["attempts"] < MAX_ATTEMPTS:
                with get_db() as conn:
                    conn.execute("UPDATE code_jobs SET status = 'queued', worker = NULL, error = ? WHERE id = ?",
                                 (str(exc)[:2000], job["id"]))
            else:
                self._finish(job, "failed", str(exc)[:2000])
                try:
                    _failure_handlers[job["kind"]](job, str(exc))
                except Exception:  # noqa: BLE001
                    logger.exception("Recording the failure of job %s failed", job["id"])
        finally:
            clear_progress(job["ref_id"])
        return True

    def _loop(self, worker: int, core: Optional[int]) -> None:
        while not self._stop.is_set():
            try:
                if worker == 0 and time.monotonic() - self._last_prune > PRUNE_EVERY_S:
                    self._last_prune = time.monotonic()
                    prune_old_runs()
                if self.run_one(worker, core):
                    continue
            except Exception:  # noqa: BLE001 - e.g. the database is briefly locked
                logger.exception("Judge worker %d hit an error", worker)
                time.sleep(1)
            with self._wake:
                self._wake.wait(timeout=1.0)


def prune_old_runs() -> int:
    """Deletes Run and playground submissions older than a week (results of Submit are kept)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_RUNS_DAYS)).isoformat()
    with get_db() as conn:
        n = conn.execute("DELETE FROM code_submissions WHERE kind IN ('run', 'playground') AND created_at < ?",
                         (cutoff,)).rowcount
        conn.execute("DELETE FROM code_jobs WHERE status IN ('done', 'failed') AND finished_at < ?", (cutoff,))
    return n


service = JudgeService()
