import os
import uuid
import logging
from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException, status
from backend.app.config import settings
from backend.app.errors import UserFacingError, public_error_message
from backend.app.uploads import save_upload_limited, mb_to_bytes
from backend.app.database import get_db
from backend.app.models import DocumentResponse, DocumentListResponse
from backend.app.services.document_indexer import INDEX_LOCK, build_index, write_new_document
from backend.app.services.vector_store import VectorStore
from backend.app.services.bm25_index import BM25Service
from backend.app.services.retriever import HybridRetriever
from backend.app.services.auth.accounts import User
from backend.app.services.auth.deps import may_change, require_staff

logger = logging.getLogger(__name__)

# A shared library: every teacher reads every document; only its owner or an admin deletes it
router = APIRouter(prefix="/documents", tags=["Reference Materials"], dependencies=[Depends(require_staff)])


def _remove_file(file_path: Optional[str]):
    if file_path and os.path.exists(file_path):
        try:
            os.remove(file_path)
        except OSError as e:
            logger.warning(f"Could not remove file {file_path}: {e}")

# Plain `def`: FastAPI runs it in a worker thread, so extraction and embedding
# no longer block every other request while a large textbook is indexed.
@router.post("/upload", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)
def upload_document(
    file: UploadFile = File(...),
    title: str = Form(...),
    doc_type: str = Form(...),
    user: User = Depends(require_staff),
):
    if not title or not title.strip():
        raise HTTPException(status_code=400, detail="Document title cannot be empty.")
    if not doc_type or not doc_type.strip():
        raise HTTPException(status_code=400, detail="Document type cannot be empty.")

    clean_filename = os.path.basename(file.filename or "uploaded_doc")
    ext = os.path.splitext(clean_filename)[1].lower()
    if ext not in [".pdf", ".docx", ".txt", ".md"]:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format '{ext}'. Only PDF, DOCX, and TXT/MD files are supported."
        )

    doc_id = str(uuid.uuid4())
    save_filename = f"{doc_id}_{clean_filename}"
    file_path = str(settings.UPLOADS_DIR / save_filename)
    now_iso = datetime.now(timezone.utc).isoformat()

    settings.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    # Save to disk, refusing files over the size limit while they stream in
    try:
        file_size = save_upload_limited(
            file, file_path, mb_to_bytes(settings.MAX_DOCUMENT_UPLOAD_MB), "The document"
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=public_error_message(e, "Failed to save the uploaded file"))
    if file_size == 0:
        _remove_file(file_path)
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")

    # Initial SQLite insert with 'processing' status
    with get_db() as conn:
        conn.execute("""
            INSERT INTO documents (
                id, title, doc_type, filename, file_path, file_size,
                total_pages, total_chunks, status, created_at, owner_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (doc_id, title.strip(), doc_type.strip(), clean_filename, file_path, file_size, None, 0, "processing",
              now_iso, user.id))

    # Process and index document
    try:
        # 1-3. Extraction, chunking and embeddings (shared with re-indexing)
        built = build_index(file_path)
        total_pages, chunks = built.total_pages, built.chunks

        # 4-6. SQLite chunks, ChromaDB, BM25, then status 'ready' with the extraction version
        indexed_iso = write_new_document(doc_id, title.strip(), built)

        return DocumentResponse(
            id=doc_id,
            title=title.strip(),
            doc_type=doc_type.strip(),
            filename=clean_filename,
            file_size=file_size,
            total_pages=total_pages,
            total_chunks=len(chunks),
            status="ready",
            error_message=None,
            created_at=now_iso,
            indexed_at=indexed_iso
        )

    except Exception as e:
        # Shown in the document list and the API response: no raw exception text
        error_msg = public_error_message(e, "Document indexing failed")
        logger.error(f"[Indexing] Document '{clean_filename}' ({doc_id}) failed: {e!r}", exc_info=True)

        # Roll back everything that was partially added, so no chunk of a failed
        # document can reach retrieval (e.g. through a later BM25 rebuild from SQLite).
        for rollback in (VectorStore.delete_document, BM25Service.delete_document):
            try:
                rollback(doc_id)
            except Exception as rb_err:
                logger.error(f"[Indexing] Rollback step failed for {doc_id}: {rb_err}", exc_info=True)
        # Evidence retrieved while the chunks were briefly searchable must not outlive them
        HybridRetriever.clear_cache()

        with get_db() as conn:
            conn.execute("DELETE FROM document_chunks WHERE document_id = ?", (doc_id,))
            conn.execute("""
                UPDATE documents
                SET status = 'failed',
                    error_message = ?
                WHERE id = ?
            """, (error_msg, doc_id))

        _remove_file(file_path)

        raise HTTPException(
            status_code=400 if isinstance(e, UserFacingError) else 500,
            detail=error_msg if isinstance(e, UserFacingError) else f"Document indexing failed. {error_msg}"
        )

@router.get("", response_model=DocumentListResponse)
def list_documents():
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM documents ORDER BY created_at DESC")
        rows = cursor.fetchall()
        docs = [
            DocumentResponse(
                id=r["id"],
                title=r["title"],
                doc_type=r["doc_type"],
                filename=r["filename"],
                file_size=r["file_size"],
                total_pages=r["total_pages"],
                total_chunks=r["total_chunks"],
                status=r["status"],
                error_message=r["error_message"],
                created_at=r["created_at"],
                indexed_at=r["indexed_at"]
            )
            for r in rows
        ]
        return DocumentListResponse(documents=docs, total=len(docs))

@router.get("/{doc_id}/status", response_model=DocumentResponse)
def get_document_status(doc_id: str):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))
        r = cursor.fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="Document not found.")
        return DocumentResponse(
            id=r["id"],
            title=r["title"],
            doc_type=r["doc_type"],
            filename=r["filename"],
            file_size=r["file_size"],
            total_pages=r["total_pages"],
            total_chunks=r["total_chunks"],
            status=r["status"],
            error_message=r["error_message"],
            created_at=r["created_at"],
            indexed_at=r["indexed_at"]
        )

@router.delete("/{doc_id}", status_code=status.HTTP_200_OK)
def delete_document(doc_id: str, user: User = Depends(require_staff)):
    # Held so a re-index of this document cannot write its chunks back after the delete
    with INDEX_LOCK:
        return _delete_document(doc_id, user)


def _delete_document(doc_id: str, user: Optional[User] = None):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))
        doc = cursor.fetchone()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    if user is not None and not may_change(user, doc["owner_id"]):
        raise HTTPException(status_code=403, detail="Only the teacher who added this document, or an admin, can delete it.")

    file_path = doc["file_path"]

    # SQLite is the source of truth, so its row is removed last: if removing the
    # derived indexes fails, the document stays listed and the delete can be retried,
    # instead of leaving orphaned chunks that keep appearing as grading evidence.
    try:
        VectorStore.delete_document(doc_id)
        BM25Service.delete_document(doc_id)
    except Exception as e:
        logger.error(f"[Delete] Removing indexes for document {doc_id} failed: {e}", exc_info=True)
        HybridRetriever.clear_cache()
        raise HTTPException(
            status_code=500,
            detail="Could not remove the document from the search indexes. Please try again."
        )

    with get_db() as conn:
        # Cascades to document_chunks
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))

    HybridRetriever.clear_cache()
    _remove_file(file_path)

    return {"status": "success", "message": f"Document '{doc['title']}' and all its indexed chunks have been deleted."}
