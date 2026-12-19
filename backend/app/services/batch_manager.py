import os
import io
import re
import csv
import time
import uuid
import shutil
import hashlib
import zipfile
import logging
import queue
import threading
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from backend.app.config import settings
from backend.app.errors import UserFacingError, public_error_message
from backend.app.uploads import copy_limited, mb_to_bytes
from backend.app.database import get_db
from backend.app.models import (
    AssessmentResponse,
    BatchItemResult,
    BatchJobResponse
)
from backend.app.services.text_extractor import TextExtractor
from backend.app.services.grading import GradingEngine
from backend.app.services.grading_records import save_grading_record

logger = logging.getLogger(__name__)

# Safety limits for ZIP batches (configurable in Settings / .env)
MAX_ZIP_FILES = settings.BATCH_MAX_FILES
MAX_UNCOMPRESSED_BYTES = mb_to_bytes(settings.BATCH_MAX_UNCOMPRESSED_MB)
ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt"}

# A ZIP entry is mapped to a submission by its file name: "<submission id>.pdf". A second
# entry with the same name is extracted as "<id>_1.pdf", and is then reported as a duplicate.
SUBMISSION_FILENAME_RE = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:_\d+)?$", re.IGNORECASE
)
# Submission statuses a ZIP or batch may (re)grade. Explicitly chosen graded submissions are
# re-graded; "all eligible" never re-grades one that already has a result.
ZIP_GRADABLE = ("submitted", "graded", "grading_failed", "extraction_failed")
ALL_ELIGIBLE = ("submitted", "grading_failed", "extraction_failed")


class BatchManager:
    """
    ZIP batch grading jobs with live status, strict submission isolation and CSV export.

    Jobs and per-file results are stored in SQLite (batch_jobs / batch_items), so progress,
    results and CSV export survive a restart. A single worker thread grades one batch at a
    time (models and Ollama are shared, so parallel batches only compete for the GPU);
    unfinished batches are resumed on startup.
    """
    _queue: "queue.Queue[str]" = queue.Queue()
    _worker: Optional[threading.Thread] = None
    _worker_lock = threading.Lock()

    @classmethod
    def validate_and_extract_zip(cls, zip_path: str, extract_dir: str,
                                 unsupported: Optional[List[str]] = None) -> List[Tuple[str, str]]:
        """
        Validates and extracts a ZIP archive; a damaged archive gets a clear message for the teacher.
        With `unsupported`, the names of skipped files of unsupported types are appended to it.
        """
        try:
            return cls._validate_and_extract_zip_entries(zip_path, extract_dir, unsupported)
        except zipfile.BadZipFile as e:
            logger.warning(f"Damaged ZIP archive rejected: {e}")
            raise UserFacingError("The ZIP archive is damaged or could not be read. Please create it again.")

    @classmethod
    def _validate_and_extract_zip_entries(cls, zip_path: str, extract_dir: str,
                                          unsupported: Optional[List[str]] = None) -> List[Tuple[str, str]]:
        """
        Validates the safety of a ZIP archive and extracts supported documents.
        Enforces file count limits, uncompressed size bounds, directory traversal prevention,
        and filters system/hidden files.
        """
        if not zipfile.is_zipfile(zip_path):
            raise UserFacingError("The uploaded file is not a valid ZIP archive.")

        os.makedirs(extract_dir, exist_ok=True)
        abs_extract_dir = os.path.abspath(extract_dir)

        extracted_files: List[Tuple[str, str]] = []
        total_uncompressed_size = 0
        actual_uncompressed_size = 0
        file_count = 0

        with zipfile.ZipFile(zip_path, 'r') as archive:
            entries = archive.infolist()
            for info in entries:
                # Security: check path traversal on raw entry before any processing
                raw_parts = info.filename.replace('\\', '/').split('/')
                if '..' in raw_parts or os.path.isabs(info.filename):
                    raise UserFacingError(f"Security violation: path traversal detected for file '{info.filename}'.")

                # Skip directory entries
                if info.is_dir() or info.filename.endswith('/'):
                    continue

                filename = os.path.basename(info.filename)

                # Skip hidden/system files and macOS metadata
                if (
                    filename.startswith('.')
                    or info.filename.startswith('__MACOSX')
                    or '/__MACOSX' in info.filename
                    or filename.lower() in {'thumbs.db', 'desktop.ini', '.ds_store'}
                ):
                    continue

                # Check extension
                ext = os.path.splitext(filename)[1].lower()
                if ext not in ALLOWED_EXTENSIONS:
                    if unsupported is not None and len(unsupported) < MAX_ZIP_FILES:
                        unsupported.append(filename)
                    continue

                file_count += 1
                if file_count > MAX_ZIP_FILES:
                    raise UserFacingError(f"Archive exceeds maximum allowable limit of {MAX_ZIP_FILES} documents.")

                total_uncompressed_size += info.file_size
                if total_uncompressed_size > MAX_UNCOMPRESSED_BYTES:
                    raise UserFacingError(f"Archive uncompressed size exceeds maximum allowable limit of {MAX_UNCOMPRESSED_BYTES // (1024*1024)}MB.")

                # Traversal check
                destination_path = os.path.abspath(os.path.join(abs_extract_dir, filename))
                if not destination_path.startswith(abs_extract_dir):
                    raise UserFacingError(f"Security violation: path traversal detected for file '{info.filename}'.")

                # Handle duplicate filenames in subdirectories
                base, ext_part = os.path.splitext(filename)
                counter = 1
                while os.path.exists(destination_path):
                    destination_path = os.path.abspath(os.path.join(abs_extract_dir, f"{base}_{counter}{ext_part}"))
                    counter += 1

                # The declared size (info.file_size) can be forged, so also cap the bytes actually written
                with archive.open(info) as src, open(destination_path, "wb") as dst:
                    copied = copy_limited(src, dst, MAX_UNCOMPRESSED_BYTES - actual_uncompressed_size)
                if copied < 0:
                    os.remove(destination_path)
                    raise UserFacingError(
                        f"Archive uncompressed size exceeds maximum allowable limit of {MAX_UNCOMPRESSED_BYTES // (1024*1024)}MB."
                    )
                actual_uncompressed_size += copied

                extracted_files.append((os.path.basename(destination_path), destination_path))

        if not extracted_files:
            raise UserFacingError("No supported answer documents (.pdf, .docx, .txt) found in the ZIP archive.")

        return extracted_files

    # ---- Job lifecycle -------------------------------------------------------------

    @classmethod
    def start_batch_job(
        cls,
        assessment: AssessmentResponse,
        extracted_files: List[Tuple[str, str]],
        temp_dir: str,
        feedback_mode: Optional[str] = None,
        owner_id: Optional[str] = None
    ) -> BatchJobResponse:
        """Stores the job with one pending item per (unlinked) file and queues it for the worker."""
        items = [{"filename": name, "file_path": path} for name, path in extracted_files]
        return cls._create_job(assessment, items, temp_dir, feedback_mode, owner_id)

    @classmethod
    def _create_job(
        cls,
        assessment: AssessmentResponse,
        items: List[dict],
        temp_dir: Optional[str],
        feedback_mode: Optional[str],
        owner_id: Optional[str],
        queue_from: Sequence[str] = (),
    ) -> BatchJobResponse:
        """
        Creates a job in one transaction. Each item is a dict with filename, file_path and
        optionally submission_id, student_name and `preset` (a BatchItemResult recorded at once,
        e.g. an unmapped ZIP file). A submission item is queued only if its submission can be
        moved from one of `queue_from` to 'queued' in this transaction; otherwise it is recorded
        as skipped, so two batches can never grade the same submission.
        """
        batch_id = str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        with get_db() as conn:
            conn.execute("""
                INSERT INTO batch_jobs (
                    batch_id, assessment_id, assessment_title, feedback_mode, temp_dir, status, owner_id, created_at
                ) VALUES (?, ?, ?, ?, ?, 'processing', ?, ?)
            """, (batch_id, assessment.id, assessment.title, feedback_mode, temp_dir, owner_id, now_iso))
            for seq, item in enumerate(items):
                preset: Optional[BatchItemResult] = item.get("preset")
                sid = item.get("submission_id")
                if preset is None and sid:
                    placeholders = ",".join("?" for _ in queue_from)
                    cur = conn.execute(
                        f"UPDATE submissions SET submission_status = 'queued', grading_error = NULL "
                        f"WHERE id = ? AND submission_status IN ({placeholders})",
                        (sid, *queue_from),
                    ) if queue_from else None
                    if cur is None or cur.rowcount == 0:
                        preset = BatchItemResult(
                            filename=item["filename"], status="skipped", submission_id=sid,
                            student_name=item.get("student_name"),
                            error_message="Skipped: this submission is already being graded, or is published.",
                        )
                status = preset.status if preset else "pending"
                conn.execute("""
                    INSERT INTO batch_items (batch_id, seq, filename, file_path, status, result_json, submission_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (batch_id, seq, item["filename"], item.get("file_path") or "", status,
                      preset.model_dump_json() if preset else None, sid))
            if owner_id:
                from backend.app.auth import audit_event
                audit_event(conn, owner_id, "grading.batch_started", "batch", batch_id)
        cls._enqueue(batch_id)
        return cls.get_batch(batch_id)

    @classmethod
    def start_submission_batch(
        cls,
        assessment: AssessmentResponse,
        submission_ids: Optional[List[str]],
        feedback_mode: Optional[str],
        owner_id: str,
    ) -> BatchJobResponse:
        """
        Grades existing submissions of an assessment from their stored files. Without
        `submission_ids`, every submission not yet graded (or whose grading failed) is taken.
        """
        with get_db() as conn:
            rows = conn.execute("""
                SELECT s.id, s.submission_status, u.full_name
                FROM submissions s LEFT JOIN users u ON u.id = s.student_id
                WHERE s.assessment_id = ? ORDER BY s.submitted_at
            """, (assessment.id,)).fetchall()
        by_id = {r["id"]: r for r in rows}
        if submission_ids is None:
            chosen = [r["id"] for r in rows if r["submission_status"] in ALL_ELIGIBLE]
            queue_from = ALL_ELIGIBLE
        else:
            unknown = [sid for sid in submission_ids if sid not in by_id]
            if unknown:
                raise UserFacingError("Some selected submissions do not belong to this assessment.")
            chosen = list(dict.fromkeys(submission_ids))  # drop repeats, keep order
            queue_from = ZIP_GRADABLE
        if not chosen:
            raise UserFacingError("There are no submissions waiting to be graded for this assessment.")
        items = [{
            "filename": f"{by_id[sid]['full_name'] or 'Student'}",
            "file_path": "",  # graded from the stored submission file
            "submission_id": sid,
            "student_name": by_id[sid]["full_name"],
        } for sid in chosen]
        return cls._create_job(assessment, items, None, feedback_mode, owner_id, queue_from=queue_from)

    @classmethod
    def start_zip_submission_batch(
        cls,
        assessment: AssessmentResponse,
        extracted_files: List[Tuple[str, str]],
        unsupported: List[str],
        temp_dir: str,
        feedback_mode: Optional[str],
        owner_id: str,
    ) -> BatchJobResponse:
        """
        Grades the files of a ZIP. A file named after one of this assessment's submissions
        (<submission id>.pdf) grades that submission; any other file (student_1.pdf, or an
        answer from a student without an account) is graded unlinked, as before submissions
        existed. Duplicate submissions and unsupported files are recorded as failed items.
        """
        with get_db() as conn:
            subs = {r["id"].lower(): r for r in conn.execute("""
                SELECT s.id, s.submission_status, u.full_name
                FROM submissions s LEFT JOIN users u ON u.id = s.student_id
                WHERE s.assessment_id = ?
            """, (assessment.id,)).fetchall()}

        def failed(name, message, sid=None, student=None):
            return {"filename": name, "file_path": "", "submission_id": sid, "student_name": student,
                    "preset": BatchItemResult(filename=name, status="failed", submission_id=sid,
                                              student_name=student, error_message=message)}

        items: List[dict] = []
        seen_submissions: Dict[str, str] = {}
        seen_hashes: Dict[str, str] = {}
        for name, path in extracted_files:
            stem = os.path.splitext(name)[0]
            match = SUBMISSION_FILENAME_RE.match(stem)
            sub = subs.get(match.group(1).lower()) if match else None
            if not sub:
                # Not a submission of this assessment: graded unlinked, as ZIPs were before
                # submissions existed (no student result is linked or published)
                items.append({"filename": name, "file_path": path})
                continue
            sid, student = sub["id"], sub["full_name"]
            if sid in seen_submissions:
                items.append(failed(name, f"Duplicate: '{seen_submissions[sid]}' in this ZIP is already for this submission.", sid, student))
                continue
            with open(path, "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
            if digest in seen_hashes:
                items.append(failed(name, f"Duplicate content: identical to '{seen_hashes[digest]}'.", sid, student))
                continue
            seen_submissions[sid] = name
            seen_hashes[digest] = name
            items.append({"filename": name, "file_path": path, "submission_id": sid, "student_name": student})
        for name in unsupported:
            items.append(failed(name, "Unsupported file type: only PDF, DOCX and TXT answers are graded."))
        return cls._create_job(assessment, items, temp_dir, feedback_mode, owner_id, queue_from=ZIP_GRADABLE)

    @classmethod
    def retry_failed(cls, batch_id: str) -> Optional[BatchJobResponse]:
        """Re-queues a finished batch's failed submission items. Returns None if there are none."""
        with get_db() as conn:
            job = conn.execute("SELECT status, temp_dir FROM batch_jobs WHERE batch_id = ?", (batch_id,)).fetchone()
            if not job:
                return None
            if job["status"] == "processing":
                raise UserFacingError("This batch is still running.")
            rows = conn.execute("""
                SELECT i.seq, i.submission_id, i.file_path FROM batch_items i
                JOIN submissions s ON s.id = i.submission_id
                WHERE i.batch_id = ? AND i.status = 'failed'
                  AND s.submission_status IN ('grading_failed', 'extraction_failed')
            """, (batch_id,)).fetchall()
            # A ZIP file is deleted when its batch finishes; such items retry from the stored submission
            retry = []
            for r in rows:
                retry.append(r["seq"])
                if r["file_path"] and not os.path.exists(r["file_path"]):
                    conn.execute("UPDATE batch_items SET file_path = '' WHERE batch_id = ? AND seq = ?", (batch_id, r["seq"]))
                conn.execute(
                    "UPDATE submissions SET submission_status = 'queued' WHERE id = ? AND submission_status IN ('grading_failed', 'extraction_failed')",
                    (r["submission_id"],),
                )
            if not retry:
                raise UserFacingError("There are no failed submissions to retry in this batch.")
            conn.executemany(
                "UPDATE batch_items SET status = 'pending', result_json = NULL WHERE batch_id = ? AND seq = ?",
                [(batch_id, seq) for seq in retry],
            )
            conn.execute("""
                UPDATE batch_jobs SET status = 'processing', started_at = NULL, completed_at = NULL,
                    error_message = NULL, created_at = ?
                WHERE batch_id = ?
            """, (datetime.now(timezone.utc).isoformat(), batch_id))
        cls._enqueue(batch_id)
        return cls.get_batch(batch_id)

    @staticmethod
    def release_queued_submissions(conn, batch_id: Optional[str] = None):
        """
        Submissions left 'queued' by a batch that ended (or, at startup, by none still running)
        go back to 'submitted'; a submission left 'grading' by a crash is marked failed.
        """
        if batch_id:
            conn.execute("""
                UPDATE submissions SET submission_status = 'submitted'
                WHERE submission_status = 'queued'
                  AND id IN (SELECT submission_id FROM batch_items WHERE batch_id = ? AND submission_id IS NOT NULL)
            """, (batch_id,))
            return
        conn.execute("""
            UPDATE submissions SET submission_status = 'submitted'
            WHERE submission_status = 'queued' AND id NOT IN (
                SELECT i.submission_id FROM batch_items i JOIN batch_jobs j ON j.batch_id = i.batch_id
                WHERE j.status = 'processing' AND i.status = 'pending' AND i.submission_id IS NOT NULL
            )
        """)
        conn.execute("""
            UPDATE submissions SET submission_status = 'grading_failed',
                grading_error = 'Grading was interrupted by a server restart. Please grade it again.'
            WHERE submission_status = 'grading' AND id NOT IN (
                SELECT i.submission_id FROM batch_items i JOIN batch_jobs j ON j.batch_id = i.batch_id
                WHERE j.status = 'processing' AND i.status = 'pending' AND i.submission_id IS NOT NULL
            )
        """)
        # A pending batch item whose submission was mid-grade when the server stopped is retried on resume
        conn.execute("""
            UPDATE submissions SET submission_status = 'queued'
            WHERE submission_status = 'grading' AND id IN (
                SELECT i.submission_id FROM batch_items i JOIN batch_jobs j ON j.batch_id = i.batch_id
                WHERE j.status = 'processing' AND i.status = 'pending' AND i.submission_id IS NOT NULL
            )
        """)

    @classmethod
    def resume_unfinished_batches(cls) -> int:
        """Re-queues batches a restart interrupted, oldest first. Returns how many were queued."""
        with get_db() as conn:
            cls.release_queued_submissions(conn)
            rows = conn.execute(
                "SELECT batch_id FROM batch_jobs WHERE status = 'processing' ORDER BY created_at"
            ).fetchall()
        for r in rows:
            logger.info(f"Resuming batch {r['batch_id']} after restart.")
            cls._enqueue(r["batch_id"])
        return len(rows)

    @classmethod
    def _enqueue(cls, batch_id: str):
        cls._queue.put(batch_id)
        with cls._worker_lock:
            if cls._worker is None or not cls._worker.is_alive():
                cls._worker = threading.Thread(target=cls._worker_loop, name="batch-grading-worker", daemon=True)
                cls._worker.start()

    @classmethod
    def _worker_loop(cls):
        while True:
            batch_id = cls._queue.get()
            try:
                cls.process_batch_worker(batch_id)
            except Exception as e:
                logger.error(f"Batch worker error for {batch_id}: {e}", exc_info=True)
            finally:
                cls._queue.task_done()

    # ---- Status ---------------------------------------------------------------------

    @staticmethod
    def _elapsed_since(iso_ts: str) -> float:
        return round((datetime.now(timezone.utc) - datetime.fromisoformat(iso_ts)).total_seconds(), 3)

    @classmethod
    def _job_from_row(cls, conn, job, include_results: bool = True) -> BatchJobResponse:
        counts = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) AS n FROM batch_items WHERE batch_id = ? GROUP BY status",
            (job["batch_id"],)
        ).fetchall()}
        results: List[BatchItemResult] = []
        if include_results:
            for r in conn.execute(
                "SELECT result_json FROM batch_items WHERE batch_id = ? AND status != 'pending' ORDER BY seq",
                (job["batch_id"],)
            ).fetchall():
                results.append(BatchItemResult.model_validate_json(r["result_json"]))

        queue_position = 0
        total_duration_s = job["total_duration_s"]
        if job["status"] == "processing":
            total_duration_s = cls._elapsed_since(job["created_at"])
            if job["started_at"] is None:
                queue_position = conn.execute(
                    "SELECT COUNT(*) FROM batch_jobs WHERE status = 'processing' AND created_at < ?",
                    (job["created_at"],)
                ).fetchone()[0]

        return BatchJobResponse(
            batch_id=job["batch_id"],
            assessment_id=job["assessment_id"] or "",
            assessment_title=job["assessment_title"],
            total_files=sum(counts.values()),
            completed=counts.get("completed", 0),
            failed=counts.get("failed", 0),
            skipped=counts.get("skipped", 0),
            pending=counts.get("pending", 0),
            status=job["status"],
            created_at=job["created_at"],
            completed_at=job["completed_at"],
            total_duration_s=total_duration_s,
            queue_position=queue_position,
            results=results
        )

    @classmethod
    def get_batch(cls, batch_id: str) -> Optional[BatchJobResponse]:
        """Current status, progress counters and finished per-file results of a batch."""
        with get_db() as conn:
            job = conn.execute("SELECT * FROM batch_jobs WHERE batch_id = ?", (batch_id,)).fetchone()
            if not job:
                return None
            return cls._job_from_row(conn, job)

    @classmethod
    def list_batches(cls, limit: int = 20, owner_id: Optional[str] = None) -> List[BatchJobResponse]:
        """Most recent batches first (of one owner, if given), without per-file results."""
        with get_db() as conn:
            if owner_id is not None:
                jobs = conn.execute(
                    "SELECT * FROM batch_jobs WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?", (owner_id, limit)
                ).fetchall()
            else:
                jobs = conn.execute(
                    "SELECT * FROM batch_jobs ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [cls._job_from_row(conn, j, include_results=False) for j in jobs]

    # ---- Grading ---------------------------------------------------------------------

    @classmethod
    def _finish_item(cls, batch_id: str, seq: int, item: BatchItemResult, conn=None):
        """Records an item's outcome; with `conn`, as part of the caller's transaction."""
        with (nullcontext(conn) if conn is not None else get_db()) as db:
            db.execute(
                "UPDATE batch_items SET status = ?, result_json = ? WHERE batch_id = ? AND seq = ?",
                (item.status, item.model_dump_json(), batch_id, seq)
            )

    @classmethod
    def _finish_job(cls, batch_id: str, status: str, error_message: Optional[str] = None):
        with get_db() as conn:
            job = conn.execute("SELECT created_at FROM batch_jobs WHERE batch_id = ?", (batch_id,)).fetchone()
            if not job:
                return
            conn.execute("""
                UPDATE batch_jobs
                SET status = ?, error_message = ?, completed_at = ?, total_duration_s = ?
                WHERE batch_id = ?
            """, (status, error_message, datetime.now(timezone.utc).isoformat(),
                  cls._elapsed_since(job["created_at"]), batch_id))
            # Submissions the batch never reached are no longer queued
            cls.release_queued_submissions(conn, batch_id)

    @classmethod
    def process_batch_worker(cls, batch_id: str):
        """
        Grades the pending files of one batch sequentially, recording each result as it finishes.
        Ensures complete submission isolation, robust error recovery, and proper cleanup.
        """
        from backend.app.routers.assessments import _fetch_assessment_by_id  # avoids an import cycle

        with get_db() as conn:
            job = conn.execute("SELECT * FROM batch_jobs WHERE batch_id = ?", (batch_id,)).fetchone()
            if not job or job["status"] != "processing":
                return
            if job["started_at"] is None:
                conn.execute(
                    "UPDATE batch_jobs SET started_at = ? WHERE batch_id = ?",
                    (datetime.now(timezone.utc).isoformat(), batch_id)
                )
            pending = conn.execute(
                "SELECT seq, filename, file_path, submission_id FROM batch_items WHERE batch_id = ? AND status = 'pending' ORDER BY seq",
                (batch_id,)
            ).fetchall()
        temp_dir = job["temp_dir"]
        feedback_mode = job["feedback_mode"]
        logger.info(f"Starting batch {batch_id} processing with {len(pending)} pending files.")

        try:
            try:
                assessment = _fetch_assessment_by_id(job["assessment_id"])
            except Exception:
                cls._finish_job(batch_id, "failed", "The assessment for this batch no longer exists.")
                return

            for item in pending:
                if item["submission_id"]:
                    cls._grade_submission_item(
                        batch_id, item["seq"], item["filename"], item["submission_id"],
                        item["file_path"] or None, feedback_mode, job["owner_id"],
                    )
                else:
                    cls._grade_file(batch_id, item["seq"], assessment, item["filename"], item["file_path"], feedback_mode)

            cls._finish_job(batch_id, "completed")
            logger.info(f"Batch {batch_id} completed.")
        except Exception as e:
            logger.error(f"Fatal batch processing error in batch {batch_id}: {e}", exc_info=True)
            cls._finish_job(batch_id, "failed", public_error_message(e, "Batch processing failed"))
        finally:
            if temp_dir and os.path.exists(temp_dir):
                shutil.rmtree(temp_dir, ignore_errors=True)

    @classmethod
    def _grade_submission_item(
        cls,
        batch_id: str,
        seq: int,
        filename: str,
        submission_id: str,
        source_path: Optional[str],
        feedback_mode: Optional[str],
        owner_id: Optional[str],
    ) -> BatchItemResult:
        """Grades one submission through the same service as the Grade button; one failure never stops the batch."""
        from backend.app.services.submission_grading import (
            BATCH_GRADABLE, SubmissionGradingError, grade_submission_by_id,
        )
        t0 = time.perf_counter()
        with get_db() as conn:
            row = conn.execute(
                "SELECT u.full_name FROM submissions s LEFT JOIN users u ON u.id = s.student_id WHERE s.id = ?",
                (submission_id,),
            ).fetchone()
        student_name = row["full_name"] if row else None
        try:
            response = grade_submission_by_id(
                submission_id, owner_id or "", feedback_mode=feedback_mode, source_path=source_path,
                batch_id=batch_id, allowed_statuses=BATCH_GRADABLE,
            )
            result = cls._completed_result(response, filename, t0, 0.0, 0.0)
            result.grading_record_id = response.id
        except SubmissionGradingError as e:
            result = BatchItemResult(
                filename=filename,
                status="skipped" if e.category in ("empty", "busy", "state", "published") else "failed",
                error_message=e.detail,
                duration_s=round(time.perf_counter() - t0, 3),
                ollama_calls=0,
            )
        except Exception as e:  # never let one submission end the batch
            result = BatchItemResult(
                filename=filename, status="failed",
                error_message=public_error_message(e, "Grading failed"),
                duration_s=round(time.perf_counter() - t0, 3),
            )
        result.submission_id = submission_id
        result.student_name = student_name
        cls._finish_item(batch_id, seq, result)
        return result

    @classmethod
    def _grade_file(
        cls,
        batch_id: str,
        seq: int,
        assessment: AssessmentResponse,
        filename: str,
        file_path: str,
        feedback_mode: Optional[str]
    ) -> BatchItemResult:
        """
        Grades one batch file and records its outcome on the batch item. A graded file's
        record and the item's 'completed' status are written in one transaction: a restart
        can never leave a saved record behind a still-pending item that would be graded
        (and saved) again on resume.
        """
        result = cls._grade_and_record(batch_id, seq, assessment, filename, file_path, feedback_mode)
        if result.status != "completed":
            cls._finish_item(batch_id, seq, result)
        return result

    @classmethod
    def _grade_and_record(
        cls,
        batch_id: str,
        seq: int,
        assessment: AssessmentResponse,
        filename: str,
        file_path: str,
        feedback_mode: Optional[str]
    ) -> BatchItemResult:
        """The file's result; a 'completed' one has already been recorded with its grading record."""
        t_file_start = time.perf_counter()
        ext_ms = 0.0

        if not os.path.exists(file_path):
            return BatchItemResult(
                filename=filename,
                status="failed",
                error_message="The extracted file is no longer available (the server restarted). Please upload it again.",
                duration_s=0.0
            )

        try:
            t_ext0 = time.perf_counter()
            extracted = TextExtractor.extract_from_file(file_path)
            student_text = extracted.get("full_text", "")
            ext_ms = (time.perf_counter() - t_ext0) * 1000
            logger.info(f"[TextExtractor] Batch {batch_id} extracted {len(student_text)} chars from '{filename}' in {ext_ms:.2f}ms")
        except Exception as extract_err:
            logger.warning(f"Batch {batch_id} failed to extract text from {filename}: {extract_err}")
            return BatchItemResult(
                filename=filename,
                status="failed",
                error_message=public_error_message(extract_err, "Text extraction failed"),
                duration_s=round(time.perf_counter() - t_file_start, 3),
                extraction_ms=round(ext_ms, 2)
            )

        # Empty submission check: mark as skipped
        if not student_text or not student_text.strip():
            file_dur = round(time.perf_counter() - t_file_start, 3)
            logger.info(f"Batch {batch_id} skipped empty file {filename} in {file_dur*1000:.2f}ms")
            return BatchItemResult(
                filename=filename,
                status="skipped",
                error_message="Uploaded file is empty or contains no readable text.",
                duration_s=file_dur,
                ollama_calls=0,
                extraction_ms=round(ext_ms, 2)
            )

        # Grade single submission in clean, isolated context
        try:
            grading_response = GradingEngine.grade_submission(
                assessment=assessment,
                student_text=student_text,
                submission_type="file",
                submission_filename=filename,
                feedback_mode=feedback_mode
            )

            # Persist record for auditability; a failed save marks this file as failed below
            t_persist0 = time.perf_counter()
            with get_db() as conn:
                save_grading_record(
                    grading_response,
                    student_text,
                    sub_type="file",
                    sub_filename=filename,
                    conn=conn,
                    owner_id=assessment.owner_id,
                    teacher_id=assessment.owner_id,
                )
                persist_ms = (time.perf_counter() - t_persist0) * 1000
                result = cls._completed_result(grading_response, filename, t_file_start, ext_ms, persist_ms)
                cls._finish_item(batch_id, seq, result, conn=conn)
            return result
        except Exception as grade_err:
            logger.error(f"Batch {batch_id} grading error for {filename}: {grade_err}", exc_info=True)
            return BatchItemResult(
                filename=filename,
                status="failed",
                error_message=public_error_message(grade_err, "Grading failed"),
                duration_s=round(time.perf_counter() - t_file_start, 3),
                ollama_calls=0,
                extraction_ms=round(ext_ms, 2)
            )

    @staticmethod
    def _completed_result(grading_response, filename, t_file_start, ext_ms, persist_ms) -> BatchItemResult:
        """The BatchItemResult of a graded, saved file."""
        calls_count = grading_response.provenance.get("ollama_calls", 0) if isinstance(grading_response.provenance, dict) else 0
        stage_durations = {}
        if isinstance(grading_response.provenance, dict) and "stage_durations" in grading_response.provenance:
            stage_durations = dict(grading_response.provenance["stage_durations"])
        stage_durations["extraction_ms"] = round(ext_ms, 2)
        stage_durations["persistence_ms"] = round(persist_ms, 2)

        return BatchItemResult(
            filename=filename,
            status="completed",
            total_score=grading_response.total_score,
            max_score=grading_response.max_score,
            percentage=grading_response.percentage,
            requires_teacher_review=grading_response.requires_teacher_review,
            criterion_breakdown=grading_response.criterion_breakdown,
            student_text_preview=(grading_response.student_text or "")[:120].strip(),  # redacted on save
            duration_s=round(time.perf_counter() - t_file_start, 3),
            ollama_calls=calls_count,
            stage_durations=stage_durations,
            extraction_ms=round(ext_ms, 2),
            persistence_ms=round(persist_ms, 2),
            question_results=getattr(grading_response, "question_results", None)
        )

    @classmethod
    def generate_csv_report(cls, batch_id: str, assessment: AssessmentResponse) -> str:
        """Generates downloadable CSV content summarizing batch evaluation results."""
        batch = cls.get_batch(batch_id)
        if not batch:
            raise ValueError(f"Batch job {batch_id} not found.")

        criteria_names = [c.name for c in assessment.criteria]
        output = io.StringIO()
        writer = csv.writer(output)

        # Header row
        def cell(value) -> str:
            # Names come from users: a leading =, +, - or @ would run as a spreadsheet formula
            text = "" if value is None else str(value)
            return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text

        headers = [
            "Filename",
            "Student",
            "Submission ID",
            "Status",
            "Total Score",
            "Max Score",
            "Percentage (%)",
            "Requires Teacher Review"
        ]
        for name in criteria_names:
            headers.append(f"{name} (Awarded)")
            headers.append(f"{name} (Max)")
        headers.append("Duration (s)")
        headers.append("Error Details")

        writer.writerow(headers)

        # Data rows
        for item in batch.results:
            row = [
                cell(item.filename),
                cell(item.student_name),
                item.submission_id or "",
                item.status,
                f"{item.total_score:.2f}" if item.total_score is not None else "",
                f"{item.max_score:.2f}" if item.max_score is not None else "",
                f"{item.percentage:.1f}" if item.percentage is not None else "",
                "Yes" if item.requires_teacher_review else ("No" if item.status == "completed" else "")
            ]

            crit_map = {}
            if item.criterion_breakdown:
                for cb in item.criterion_breakdown:
                    crit_map[cb.criterion_name] = cb

            for name in criteria_names:
                cb = crit_map.get(name)
                if cb:
                    row.append(f"{cb.awarded_marks:.2f}")
                    row.append(f"{cb.max_marks:.2f}")
                else:
                    row.append("")
                    row.append("")

            row.append(f"{item.duration_s:.2f}" if item.duration_s is not None else "")
            row.append(cell(item.error_message))
            writer.writerow(row)

        return output.getvalue()
