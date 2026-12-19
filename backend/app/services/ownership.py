"""
Ownership of data created before accounts existed.

Migration 3 added owner_id to documents, assessments, grading_records and batch_jobs, but
rows from before it have no owner, and every list, get, delete and retrieval filters on the
owner. Those rows are given, once, to the first teacher account: at startup if one exists,
otherwise when the first teacher registers. Chroma chunk metadata carries its own owner_id
for the dense-retrieval filter, so it is brought in line with SQLite afterwards.
"""
import logging
import sqlite3
from typing import Dict, List, Optional, Tuple

from backend.app.database import get_db
from backend.app.services.vector_store import VectorStore

logger = logging.getLogger(__name__)

OWNED_TABLES = ("documents", "assessments", "grading_records", "batch_jobs")
_CHROMA_PAGE = 5000


def claim_orphaned_data(conn: sqlite3.Connection) -> Tuple[Optional[str], List[str]]:
    """
    Gives every row with no owner to the earliest teacher, on the caller's connection.
    Returns (that teacher's id, the ids of the documents claimed); (None, []) when there is
    no teacher yet. Safe to call repeatedly: once claimed, no row is left without an owner.
    """
    teacher = conn.execute(
        "SELECT id FROM users WHERE role = 'teacher' ORDER BY created_at, id LIMIT 1"
    ).fetchone()
    if not teacher:
        return None, []
    owner_id = teacher[0]
    doc_ids = [r[0] for r in conn.execute("SELECT id FROM documents WHERE owner_id IS NULL")]
    conn.execute(
        "UPDATE grading_records SET teacher_id = ? WHERE owner_id IS NULL AND teacher_id IS NULL",
        (owner_id,),
    )
    claimed = 0
    for table in OWNED_TABLES:
        claimed += conn.execute(f"UPDATE {table} SET owner_id = ? WHERE owner_id IS NULL", (owner_id,)).rowcount
    if claimed:
        logger.info("Gave %d rows created before accounts existed to teacher %s", claimed, owner_id)
    return owner_id, doc_ids


def _chunk_updates(ids, metadatas, owners: Dict[str, Optional[str]]):
    """Chunk ids and metadata whose owner_id differs from their document's owner in SQLite."""
    upd_ids, upd_metas = [], []
    for chunk_id, meta in zip(ids, metadatas):
        meta = dict(meta or {})
        owner = owners.get(meta.get("document_id"))
        if owner and meta.get("owner_id") != owner:
            meta["owner_id"] = owner
            upd_ids.append(chunk_id)
            upd_metas.append(meta)
    return upd_ids, upd_metas


def sync_chroma_owners(document_ids: Optional[List[str]] = None) -> int:
    """
    Sets owner_id on Chroma chunks to their document's owner in SQLite. With document_ids,
    only those documents' chunks; without, every chunk (startup repair, which also covers a
    claim whose Chroma update failed). Returns the number of chunks updated.
    """
    if document_ids is not None and not document_ids:
        return 0
    with get_db() as conn:
        owners = {r["id"]: r["owner_id"] for r in conn.execute("SELECT id, owner_id FROM documents")}
    collection = VectorStore.get_collection()
    updated = 0
    if document_ids is not None:
        res = collection.get(where={"document_id": {"$in": list(document_ids)}}, include=["metadatas"])
        upd_ids, upd_metas = _chunk_updates(res["ids"], res["metadatas"], owners)
        if upd_ids:
            collection.update(ids=upd_ids, metadatas=upd_metas)
        return len(upd_ids)

    offset = 0
    while True:
        res = collection.get(include=["metadatas"], limit=_CHROMA_PAGE, offset=offset)
        if not res["ids"]:
            break
        upd_ids, upd_metas = _chunk_updates(res["ids"], res["metadatas"], owners)
        if upd_ids:
            collection.update(ids=upd_ids, metadatas=upd_metas)
            updated += len(upd_ids)
        offset += len(res["ids"])
    if updated:
        logger.info("Set the owner on %d reference chunks in the vector store", updated)
    return updated


def claim_and_sync() -> Optional[str]:
    """Startup: claim orphaned rows if a teacher exists, then repair Chroma owners."""
    with get_db() as conn:
        owner_id, _ = claim_orphaned_data(conn)
    try:
        sync_chroma_owners()
    except Exception:
        logger.exception("Could not update owners in the vector store; will retry at next startup")
    return owner_id
