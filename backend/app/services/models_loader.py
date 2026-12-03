import time
import logging
import hashlib
from collections import OrderedDict
from typing import List, Tuple, Optional, Dict, Any, Union
import numpy as np
import torch
from sentence_transformers import SentenceTransformer, CrossEncoder
from backend.app.config import settings
from backend.app.services.lru_cache import LRUCache

logger = logging.getLogger(__name__)

class ModelsLoader:
    _embedding_model: Optional[SentenceTransformer] = None
    _reranker_model: Optional[CrossEncoder] = None
    _nli_model: Optional[CrossEncoder] = None
    _nli_tokenizer: Optional[Any] = None

    # Bounded LRU caches: a long-running server grades many distinct submissions,
    # and unbounded dicts here grew without limit.
    _embedding_cache: Dict[str, np.ndarray] = LRUCache(settings.EMBEDDING_CACHE_SIZE)
    _rubric_emb_cache: Dict[str, np.ndarray] = LRUCache(256)
    _nli_cache: Dict[Tuple[str, str], Dict[str, float]] = LRUCache(settings.NLI_CACHE_SIZE)

    @classmethod
    def clear_caches(cls):
        """Clears in-memory embedding, rubric LRU, and NLI inference caches."""
        cls._embedding_cache.clear()
        cls._rubric_emb_cache.clear()
        cls._nli_cache.clear()

    @classmethod
    def get_embedding_model(cls) -> SentenceTransformer:
        if cls._embedding_model is None:
            t0 = time.perf_counter()
            logger.info(f"[Model Init] Loading SentenceTransformer: {settings.EMBEDDING_MODEL_NAME}")
            cls._embedding_model = SentenceTransformer(settings.EMBEDDING_MODEL_NAME)
            load_ms = (time.perf_counter() - t0) * 1000
            logger.info(f"[Model Init] SentenceTransformer '{settings.EMBEDDING_MODEL_NAME}' loaded in {load_ms:.1f}ms")
        return cls._embedding_model

    @classmethod
    def get_reranker_model(cls) -> CrossEncoder:
        if cls._reranker_model is None:
            t0 = time.perf_counter()
            logger.info(f"[Model Init] Loading CrossEncoder Reranker: {settings.RERANKER_MODEL_NAME}")
            cls._reranker_model = CrossEncoder(settings.RERANKER_MODEL_NAME)
            load_ms = (time.perf_counter() - t0) * 1000
            logger.info(f"[Model Init] CrossEncoder Reranker '{settings.RERANKER_MODEL_NAME}' loaded in {load_ms:.1f}ms")
        return cls._reranker_model

    @classmethod
    def get_nli_model(cls) -> CrossEncoder:
        if cls._nli_model is None:
            t0 = time.perf_counter()
            logger.info(f"[Model Init] Loading CrossEncoder NLI: {settings.NLI_MODEL_NAME}")
            cls._nli_model = CrossEncoder(settings.NLI_MODEL_NAME)
            cls._nli_tokenizer = cls._nli_model.tokenizer
            load_ms = (time.perf_counter() - t0) * 1000
            logger.info(f"[Model Init] CrossEncoder NLI '{settings.NLI_MODEL_NAME}' loaded in {load_ms:.1f}ms")
        return cls._nli_model

    @classmethod
    def get_nli_tokenizer(cls):
        if cls._nli_tokenizer is None:
            cls.get_nli_model()
        return cls._nli_tokenizer

    @classmethod
    def encode_texts(cls, texts: List[str], batch_size: int = 64, use_cache: bool = True) -> np.ndarray:
        """
        Returns normalized embeddings for `texts`, in order.
        use_cache=False is for bulk indexing: it skips the caches, which are meant for
        grading-time texts and would otherwise be flushed by thousands of textbook chunks.
        """
        if not texts:
            return np.empty((0, 384), dtype=np.float32)

        if not use_cache:
            model = cls.get_embedding_model()
            with torch.inference_mode():
                return np.asarray(model.encode(
                    list(texts),
                    batch_size=batch_size,
                    show_progress_bar=False,
                    normalize_embeddings=True
                ))

        # Look up the in-memory embedding cache, then the rubric LRU cache (keyed by sha256).
        # Results are collected locally so a concurrent eviction can never drop one mid-call.
        found: Dict[str, np.ndarray] = {}
        for t in dict.fromkeys(texts):
            emb = cls._embedding_cache.get(t)
            if emb is None:
                emb = cls._rubric_emb_cache.get(hashlib.sha256(t.encode("utf-8")).hexdigest())
                if emb is not None:
                    cls._embedding_cache[t] = emb
            if emb is not None:
                found[t] = emb

        unique_uncached = [t for t in dict.fromkeys(texts) if t not in found]
        if unique_uncached:
            model = cls.get_embedding_model()
            with torch.inference_mode():
                new_embs = model.encode(
                    unique_uncached,
                    batch_size=batch_size,
                    show_progress_bar=False,
                    normalize_embeddings=True
                )
            for t, emb in zip(unique_uncached, new_embs):
                found[t] = emb
                cls._embedding_cache[t] = emb
                cls._rubric_emb_cache[hashlib.sha256(t.encode("utf-8")).hexdigest()] = emb

        return np.array([found[t] for t in texts])

    @classmethod
    def rerank_passages(cls, query: str, passages: List[str]) -> List[float]:
        """
        Computes relevance scores for (query, passage) pairs.
        Higher score = higher relevance.
        """
        if not passages:
            return []
        reranker = cls.get_reranker_model()
        pairs = [(query, p) for p in passages]
        scores = reranker.predict(pairs)
        if isinstance(scores, (float, int)):
            return [float(scores)]
        return [float(s) for s in scores]

    @classmethod
    def predict_nli_batch(
        cls,
        pairs: List[Tuple[str, str]],
        batch_size: int = 32
    ) -> List[Dict[str, float]]:
        """
        Vectorized batch evaluation of NLI for (premise, hypothesis) pairs with verified softmax.
        Label mapping from model config:
          0: contradiction
          1: entailment
          2: neutral
        """
        if not pairs:
            return []

        # If predict_nli has been patched (e.g., monkeypatch in unit tests), delegate to it
        if getattr(cls.predict_nli, "__func__", cls.predict_nli) is not _ORIGINAL_PREDICT_NLI_FUNC:
            return cls.predict_nli(pairs)

        results: Dict[Tuple[str, str], Dict[str, float]] = {}
        for p in dict.fromkeys(pairs):
            cached = cls._nli_cache.get(p)
            if cached is not None:
                results[p] = cached
        unique_uncached = [p for p in dict.fromkeys(pairs) if p not in results]
        if unique_uncached:
            nli = cls.get_nli_model()
            tokenizer = cls.get_nli_tokenizer()
            model = nli.model
            device = model.device

            with torch.inference_mode():
                for i in range(0, len(unique_uncached), batch_size):
                    chunk = unique_uncached[i:i + batch_size]
                    premises = [p[0] for p in chunk]
                    hypotheses = [p[1] for p in chunk]
                    inputs = tokenizer(
                        premises,
                        hypotheses,
                        padding=True,
                        truncation=True,
                        max_length=256,
                        return_tensors="pt"
                    ).to(device)
                    logits = model(**inputs).logits
                    probs = torch.softmax(logits, dim=-1).cpu().tolist()
                    for p, prob in zip(chunk, probs):
                        res = {
                            "contradiction": float(prob[0]),
                            "entailment": float(prob[1]),
                            "neutral": float(prob[2])
                        }
                        results[p] = res
                        cls._nli_cache[p] = res

        return [results[p] for p in pairs]

    @classmethod
    def predict_nli(
        cls,
        premise_or_pairs: Any,
        hypothesis: Optional[str] = None
    ) -> Any:
        """
        Evaluates NLI for (premise, hypothesis) or a list of pairs.
        Delegates directly to predict_nli_batch.
        If called as predict_nli(premise, hypothesis), returns Dict[str, float].
        If called as predict_nli([(p, h), ...]), returns List[Dict[str, float]].
        """
        if hypothesis is not None:
            return cls.predict_nli_batch([(str(premise_or_pairs), str(hypothesis))])[0]
        elif isinstance(premise_or_pairs, tuple) and len(premise_or_pairs) == 2:
            return cls.predict_nli_batch([premise_or_pairs])[0]
        elif isinstance(premise_or_pairs, list):
            return cls.predict_nli_batch(premise_or_pairs)
        else:
            raise ValueError(f"Invalid arguments to predict_nli: {premise_or_pairs}, {hypothesis}")


_ORIGINAL_PREDICT_NLI_FUNC = ModelsLoader.predict_nli.__func__
