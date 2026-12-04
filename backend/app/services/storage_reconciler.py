import logging
from datetime import datetime, timezone
from typing import Dict, Any

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.services.vector_store import VectorStore
from backend.app.services.bm25_index import BM25Service

logger = logging.getLogger(__name__)

class StorageReconciler:
    @classmethod
    def reconcile(cls):
        """
        Durable persistence contract reconciler executed on application startup.
        SQLite (eios.db) is the source of truth; ChromaDB (chroma/) and the BM25
        corpus (bm25/) are derived indexes that are repaired to match it:
          1. Documents left in 'processing'/'queued' by an interrupted upload are marked failed.
          2. Chroma chunks whose document is not 'ready' in SQLite are removed
             (so a deleted document can never come back).
          3. Only if SQLite has lost data (no documents, or fewer chunks than Chroma)
             are documents and chunks recovered from Chroma.
          4. The BM25 index (SQLite tables) is rebuilt if its documents or chunk count
             differ from the ready documents.
        Steps 2-3 are skipped when Chroma and SQLite hold the same number of chunks
        (the normal case), so a routine start doesn't scan the whole collection.
        """
        logger.info("Running storage reconciler...")
        cls._fail_interrupted_uploads()

        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM documents")
            total_docs = cursor.fetchone()[0]
            ready_ids = cls._ready_document_ids(cursor)
            sqlite_chunks = cls._ready_chunk_count(cursor)

        collection, chroma_doc_ids = None, set()
        try:
            collection = VectorStore.get_collection()
            chroma_chunks = collection.count()
            if chroma_chunks == sqlite_chunks and (total_docs > 0 or chroma_chunks == 0):
                logger.info(f"ChromaDB and SQLite both hold {chroma_chunks} chunks; skipping the full scan.")
            else:
                chroma_doc_ids = VectorStore.get_document_ids()
        except Exception as e:
            logger.warning(f"Could not connect to ChromaDB collection on startup: {e}")
            collection, chroma_doc_ids = None, set()

        if collection is not None and chroma_doc_ids:
            try:
                if total_docs == 0:
                    # SQLite was reset or lost while the vector store survived: recover from Chroma
                    logger.warning("SQLite has no documents but ChromaDB does; recovering documents from ChromaDB.")
                    cls._recover_from_chroma(collection)
                else:
                    orphans = chroma_doc_ids - ready_ids
                    for doc_id in orphans:
                        logger.warning(f"Removing orphaned ChromaDB chunks for document {doc_id} (not ready in SQLite).")
                        VectorStore.delete_document(doc_id)
                    if cls._sqlite_missing_chunks(collection):
                        logger.warning("SQLite has fewer chunks than ChromaDB; recovering missing chunks.")
                        cls._recover_from_chroma(collection)
            except Exception as e:
                logger.error(f"Error during ChromaDB/SQLite reconciliation: {e}", exc_info=True)

        # Reconcile the BM25 index with the ready documents in SQLite
        try:
            BM25Service.initialize()
            with get_db() as conn:
                cursor = conn.cursor()
                ready_ids = cls._ready_document_ids(cursor)
                ready_chunks = cls._ready_chunk_count(cursor)
            if BM25Service.get_document_ids() != ready_ids or BM25Service.chunk_count() != ready_chunks:
                logger.info("BM25 index differs from SQLite; rebuilding it from SQLite chunks.")
                BM25Service.rebuild_from_db()
        except Exception as e:
            logger.error(f"Error initializing BM25 during startup reconciliation: {e}", exc_info=True)

        logger.info("Storage reconciliation completed successfully.")

    @staticmethod
    def _ready_document_ids(cursor) -> set:
        cursor.execute("SELECT id FROM documents WHERE status = 'ready'")
        return {r[0] for r in cursor.fetchall()}

    @staticmethod
    def _ready_chunk_count(cursor) -> int:
        cursor.execute("""
            SELECT COUNT(*) FROM document_chunks c
            JOIN documents d ON c.document_id = d.id
            WHERE d.status = 'ready'
        """)
        return cursor.fetchone()[0]

    @classmethod
    def _sqlite_missing_chunks(cls, collection) -> bool:
        with get_db() as conn:
            sqlite_chunks = cls._ready_chunk_count(conn.cursor())
        return sqlite_chunks < collection.count()

    @staticmethod
    def _fail_interrupted_uploads():
        """An upload that was still processing when the server stopped will never finish."""
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM documents WHERE status IN ('processing', 'queued')")
            stuck = [r[0] for r in cursor.fetchall()]
            for doc_id in stuck:
                logger.warning(f"Marking interrupted upload {doc_id} as failed.")
                cursor.execute("DELETE FROM document_chunks WHERE document_id = ?", (doc_id,))
                cursor.execute(
                    "UPDATE documents SET status = 'failed', error_message = ? WHERE id = ?",
                    ("Indexing was interrupted (server stopped). Please upload the document again.", doc_id)
                )

    @classmethod
    def _recover_from_chroma(cls, collection):
        """Recreates missing SQLite document and chunk rows from ChromaDB metadata and text."""
        # Fetch all metadata from Chroma collection
        chroma_data = collection.get(include=["metadatas", "documents"])
        metadatas = chroma_data.get("metadatas", [])
        documents_text = chroma_data.get("documents", [])
        ids = chroma_data.get("ids", [])

        # Group by document_id
        doc_groups: Dict[str, Dict[str, Any]] = {}
        for idx, meta in enumerate(metadatas):
            if not meta:
                continue
            doc_id = meta.get("document_id")
            if not doc_id:
                continue
            if doc_id not in doc_groups:
                doc_groups[doc_id] = {
                    "document_id": doc_id,
                    "title": meta.get("document_title", "Untitled Document"),
                    "chunks": [],
                    "max_page": -1
                }

            page = meta.get("page_number", -1)
            if page is not None and page > doc_groups[doc_id]["max_page"]:
                doc_groups[doc_id]["max_page"] = page

            doc_groups[doc_id]["chunks"].append({
                "id": ids[idx],
                "chunk_index": meta.get("chunk_index", 0),
                "page_number": page if page != -1 else None,
                "text": documents_text[idx] if idx < len(documents_text) else ""
            })

        upload_files = sorted(settings.UPLOADS_DIR.iterdir()) if settings.UPLOADS_DIR.exists() else []

        with get_db() as conn:
            cursor = conn.cursor()
            for doc_id, doc_info in doc_groups.items():
                cursor.execute("SELECT id FROM documents WHERE id = ?", (doc_id,))
                row = cursor.fetchone()

                # Find physical upload file if present
                matched_file = None
                matched_filename = f"{doc_info['title']}.pdf"
                file_size = 0
                for f in upload_files:
                    if f.name.startswith(doc_id):
                        matched_file = str(f.resolve())
                        # Strip doc_id prefix for human-readable original filename
                        matched_filename = f.name[len(doc_id):].lstrip("_")
                        file_size = f.stat().st_size
                        break

                now_iso = datetime.now(timezone.utc).isoformat()
                total_pages = doc_info["max_page"] if doc_info["max_page"] > 0 else None
                total_chunks = len(doc_info["chunks"])

                if not row:
                    logger.info(f"Reconciling document '{doc_info['title']}' ({doc_id}) into SQLite documents table...")
                    cursor.execute("""
                        INSERT INTO documents (
                            id, title, doc_type, filename, file_path, file_size,
                            total_pages, total_chunks, status, created_at, indexed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)
                    """, (
                        doc_id,
                        doc_info["title"],
                        "textbook",
                        matched_filename,
                        matched_file or "",
                        file_size,
                        total_pages,
                        total_chunks,
                        now_iso,
                        now_iso
                    ))

                # Check if document_chunks has records
                cursor.execute("SELECT count(*) FROM document_chunks WHERE document_id = ?", (doc_id,))
                chunk_count_in_db = cursor.fetchone()[0]
                if chunk_count_in_db < total_chunks:
                    logger.info(f"Reconciling {total_chunks} chunks into SQLite document_chunks table for doc {doc_id}...")
                    cursor.execute("DELETE FROM document_chunks WHERE document_id = ?", (doc_id,))
                    for c in doc_info["chunks"]:
                        cursor.execute("""
                            INSERT INTO document_chunks (
                                id, document_id, chunk_index, page_number, text, char_count
                            ) VALUES (?, ?, ?, ?, ?, ?)
                        """, (
                            c["id"],
                            doc_id,
                            c["chunk_index"],
                            c["page_number"],
                            c["text"],
                            len(c["text"])
                        ))
