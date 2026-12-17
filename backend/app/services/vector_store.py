import chromadb
from typing import List, Dict, Any, Optional
from backend.app.config import settings

class VectorStore:
    _client = None
    _collection = None

    @classmethod
    def reset(cls):
        """Resets cached client and collection (used for test isolation and clean shutdown)."""
        cls._client = None
        cls._collection = None

    @classmethod
    def get_collection(cls):
        if cls._collection is None:
            cls._client = chromadb.PersistentClient(path=str(settings.CHROMA_PERSIST_DIR))
            cls._collection = cls._client.get_or_create_collection(
                name="eios_institutional_knowledge",
                metadata={"hnsw:space": "cosine"}
            )
        return cls._collection

    @classmethod
    def add_chunks(
        cls,
        document_id: str,
        document_title: str,
        chunks: List[Dict[str, Any]],
        embeddings: List[List[float]],
        owner_id: Optional[str] = None,
        assessment_id: Optional[str] = None
    ):
        """Adds embedded chunks with metadata to the persistent ChromaDB collection."""
        if not chunks:
            return

        collection = cls.get_collection()
        ids = [f"{document_id}_{c['chunk_index']}" for c in chunks]
        texts = [c["text"] for c in chunks]
        metadatas = [
            {
                "document_id": document_id,
                "document_title": document_title,
                "page_number": c.get("page_number") if c.get("page_number") is not None else -1,
                "chunk_index": c["chunk_index"],
                "owner_id": owner_id or "",
                "assessment_id": assessment_id or ""
            }
            for c in chunks
        ]

        # Chroma batch upsert in safe chunks of 500
        batch_size = 500
        for i in range(0, len(ids), batch_size):
            collection.upsert(
                ids=ids[i : i + batch_size],
                embeddings=embeddings[i : i + batch_size],
                documents=texts[i : i + batch_size],
                metadatas=metadatas[i : i + batch_size]
            )

    @classmethod
    def search(
        cls,
        query_embedding: List[float],
        top_k: int = 15,
        doc_scope: Optional[List[str]] = None,
        owner_id: Optional[str] = None,
        assessment_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Dense semantic search across institutional documents."""
        collection = cls.get_collection()
        count = collection.count()
        if count == 0:
            return []

        filters = []
        if doc_scope and len(doc_scope) > 0 and "ALL" not in doc_scope:
            if len(doc_scope) == 1:
                filters.append({"document_id": doc_scope[0]})
            else:
                filters.append({"document_id": {"$in": doc_scope}})
        if owner_id:
            filters.append({"owner_id": owner_id})
        if assessment_id:
            filters.append({"assessment_id": assessment_id})
        if len(filters) == 1:
            where_filter = filters[0]
        elif len(filters) > 1:
            where_filter = {"$and": filters}
        else:
            where_filter = None

        actual_k = min(top_k, count)
        query_args = {
            "query_embeddings": [query_embedding],
            "n_results": actual_k,
        }
        if where_filter:
            query_args["where"] = where_filter

        results = collection.query(**query_args)

        matches = []
        if results and results["ids"] and len(results["ids"][0]) > 0:
            for i in range(len(results["ids"][0])):
                meta = results["metadatas"][0][i]
                page = meta.get("page_number")
                matches.append({
                    "id": results["ids"][0][i],
                    "document_id": meta.get("document_id"),
                    "document_title": meta.get("document_title"),
                    "page_number": page if page != -1 else None,
                    "chunk_index": meta.get("chunk_index"),
                    "text": results["documents"][0][i],
                    "distance": results["distances"][0][i] if "distances" in results and results["distances"] else 0.0
                })
        return matches

    @classmethod
    def delete_document(cls, document_id: str):
        """
        Removes all indexed chunks associated with a deleted document.
        Errors propagate: a silently failed delete would leave orphaned chunks in retrieval.
        """
        collection = cls.get_collection()
        collection.delete(where={"document_id": document_id})

    @classmethod
    def get_document_ids(cls) -> set:
        """Returns the set of document_ids present in the collection (metadata only, no text or vectors)."""
        collection = cls.get_collection()
        total = collection.count()
        doc_ids = set()
        # Read in pages so memory stays flat however large the collection grows
        page_size = 5000
        for offset in range(0, total, page_size):
            data = collection.get(include=["metadatas"], limit=page_size, offset=offset)
            doc_ids.update(m.get("document_id") for m in (data.get("metadatas") or []) if m and m.get("document_id"))
        return doc_ids
