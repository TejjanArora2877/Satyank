"""
Builds a reference document's search index (extract -> chunk -> embed) for upload and
for re-indexing, and re-indexes documents that an older extraction indexed.

documents.extraction_version records which extraction produced a document's chunks.
Raise EXTRACTION_VERSION whenever extraction or chunking changes what reference documents
are indexed as; on the next start every ready document below it is re-indexed from its
saved upload file, one at a time, in a background thread.

A re-index replaces the chunks in Chroma, SQLite and BM25, then records the new version.
If it fails part way, the version is unchanged and the whole re-index is redone at the
next start. INDEX_LOCK is held while chunks are written and while a document is deleted,
so a document deleted during its re-index never comes back. INDEX_GATE keeps grading out
while the chunks are replaced.
"""
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.services.bm25_index import BM25Service
from backend.app.services.index_gate import INDEX_GATE
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.preprocessor import Preprocessor
from backend.app.services.retriever import HybridRetriever
from backend.app.services.text_extractor import TextExtractor
from backend.app.services.vector_store import VectorStore

logger = logging.getLogger(__name__)

# 1: before visible-area extraction, adaptive word spacing and running-head removal
# 2: first version of these; it dropped some teaching text (slide titles, result lines)
EXTRACTION_VERSION = 3

INDEX_LOCK = threading.Lock()

_background_thread: Optional[threading.Thread] = None

BATCH_POLL_SECONDS = 5

# The swap is idempotent (it rewrites everything from the built index), so a failure part
# way through (e.g. "database is locked") is retried rather than left half old, half new.
SWAP_ATTEMPTS = 3
SWAP_RETRY_DELAY_S = 1.0


@dataclass
class BuiltIndex:
    total_pages: Optional[int]
    chunks: List[Dict[str, Any]]
    embeddings: List[List[float]]


def build_index(file_path: str) -> BuiltIndex:
    """Extracts, chunks and embeds one reference document. Writes nothing."""
    extraction = TextExtractor.extract_from_file(file_path)
    chunks = Preprocessor.elc_chunk_document(extraction.get("pages", []))
    if not chunks:
        raise UserFacingError("No readable text could be extracted or chunked from the uploaded document.")
    # Bulk indexing bypasses the in-memory embedding cache used for grading
    embeddings = ModelsLoader.encode_texts([c["text"] for c in chunks], use_cache=False).tolist()
    return BuiltIndex(extraction.get("total_pages"), chunks, embeddings)


def _insert_chunks(conn, doc_id: str, chunks: List[Dict[str, Any]]):
    conn.executemany("""
        INSERT INTO document_chunks (
            id, document_id, chunk_index, page_number, text, char_count
        ) VALUES (?, ?, ?, ?, ?, ?)
    """, [
        (f"{doc_id}_{c['chunk_index']}", doc_id, c["chunk_index"], c.get("page_number"), c["text"], c["char_count"])
        for c in chunks
    ])


def write_new_document(doc_id: str, title: str, built: BuiltIndex) -> str:
    """Stores a just-uploaded document's chunks in SQLite, Chroma and BM25 and marks it ready. Returns indexed_at."""
    with INDEX_LOCK:
        with get_db() as conn:
            _insert_chunks(conn, doc_id, built.chunks)
        VectorStore.add_chunks(document_id=doc_id, document_title=title, chunks=built.chunks, embeddings=built.embeddings)
        BM25Service.add_document(document_id=doc_id, document_title=title, chunks=built.chunks)
        indexed_iso = datetime.now(timezone.utc).isoformat()
        HybridRetriever.clear_cache()
        with get_db() as conn:
            conn.execute("""
                UPDATE documents
                SET status = 'ready', total_pages = ?, total_chunks = ?, indexed_at = ?, extraction_version = ?
                WHERE id = ?
            """, (built.total_pages, len(built.chunks), indexed_iso, EXTRACTION_VERSION, doc_id))
    return indexed_iso


def _swap(doc_id: str, title: str, built: BuiltIndex):
    """Replaces an indexed document's chunks. Caller holds INDEX_LOCK."""
    # 1. Chroma: same ids are overwritten, ids past the new last chunk removed
    VectorStore.add_chunks(document_id=doc_id, document_title=title, chunks=built.chunks, embeddings=built.embeddings)
    VectorStore.delete_chunks_from(doc_id, len(built.chunks))
    # 2. SQLite chunks and counts, in one transaction (deleting chunks cascades to their BM25 rows)
    with get_db() as conn:
        conn.execute("DELETE FROM document_chunks WHERE document_id = ?", (doc_id,))
        _insert_chunks(conn, doc_id, built.chunks)
        conn.execute(
            "UPDATE documents SET total_pages = ?, total_chunks = ?, indexed_at = ? WHERE id = ?",
            (built.total_pages, len(built.chunks), datetime.now(timezone.utc).isoformat(), doc_id),
        )
    # 3. BM25
    BM25Service.add_document(document_id=doc_id, document_title=title, chunks=built.chunks)
    # 4. Only now is the re-index recorded as done
    with get_db() as conn:
        conn.execute("UPDATE documents SET extraction_version = ? WHERE id = ?", (EXTRACTION_VERSION, doc_id))


def _swap_with_retries(doc_id: str, title: str, built: BuiltIndex):
    for attempt in range(1, SWAP_ATTEMPTS + 1):
        try:
            _swap(doc_id, title, built)
            return
        except Exception as e:
            if attempt == SWAP_ATTEMPTS:
                logger.error(f"[Reindex] Swap for document {doc_id} failed {attempt} times; its search index may "
                             f"mix old and new chunks until the re-index succeeds at a later start.")
                raise
            logger.warning(f"[Reindex] Swap for document {doc_id} failed (attempt {attempt}): {e!r}; retrying.")
            time.sleep(SWAP_RETRY_DELAY_S * attempt)


def _wait_for_batches():
    """Blocks while a grading batch is queued or running, so batches resumed after a restart finish first."""
    from backend.app.services.batch_manager import BatchManager
    while not BatchManager.is_idle():
        time.sleep(BATCH_POLL_SECONDS)


def _ready_row(doc_id: str):
    with get_db() as conn:
        return conn.execute(
            "SELECT id, title, file_path, status FROM documents WHERE id = ? AND status = 'ready'", (doc_id,)
        ).fetchone()


def reindex_document(doc_id: str, wait_for_idle: Callable[[], None] = _wait_for_batches) -> bool:
    """
    Re-indexes one ready document from its saved upload file. Returns True if its chunks
    were replaced; False if it was skipped (gone, not ready, file missing) or failed, in
    which case its old chunks stay searchable. Never raises.
    """
    try:
        row = _ready_row(doc_id)
        if row is None:
            return False
        if not row["file_path"] or not os.path.exists(row["file_path"]):
            logger.warning(f"[Reindex] Upload file of document {doc_id} is missing ({row['file_path']}); keeping its old chunks.")
            return False
        built = build_index(row["file_path"])
        wait_for_idle()
        # The gate first: waiting for it with INDEX_LOCK held would block uploads and deletes
        with INDEX_GATE.swapping(), INDEX_LOCK:
            row = _ready_row(doc_id)
            if row is None:
                logger.info(f"[Reindex] Document {doc_id} was deleted while it was being re-indexed; skipped.")
                return False
            try:
                _swap_with_retries(doc_id, row["title"], built)
            finally:
                HybridRetriever.clear_cache()
        return True
    except Exception as e:
        logger.error(f"[Reindex] Document {doc_id} failed; it keeps its old chunks and is retried next start: {e!r}",
                     exc_info=True)
        return False


def outdated_document_ids() -> List[str]:
    """Ready documents indexed by an older extraction, oldest first."""
    with get_db() as conn:
        return [r["id"] for r in conn.execute(
            "SELECT id FROM documents WHERE status = 'ready' AND extraction_version < ? ORDER BY created_at",
            (EXTRACTION_VERSION,),
        )]


def reindex_outdated_documents(wait_for_idle: Callable[[], None] = _wait_for_batches) -> int:
    """Re-indexes every outdated document, one at a time. Returns how many were re-indexed."""
    ids = outdated_document_ids()
    done = 0
    for i, doc_id in enumerate(ids, 1):
        logger.info(f"[Reindex] {i}/{len(ids)}: document {doc_id}")
        if reindex_document(doc_id, wait_for_idle):
            done += 1
    logger.info(f"[Reindex] Finished: {done} of {len(ids)} documents re-indexed.")
    return done


def start_background_reindex() -> Optional[threading.Thread]:
    """Starts re-indexing outdated documents in a background thread. Returns None if there are none."""
    global _background_thread
    if not outdated_document_ids():
        return None
    logger.info("[Reindex] Re-indexing documents from an older extraction in the background.")
    _background_thread = threading.Thread(target=reindex_outdated_documents, name="document-reindex", daemon=True)
    _background_thread.start()
    return _background_thread
