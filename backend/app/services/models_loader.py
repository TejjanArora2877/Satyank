import time
import logging
import hashlib
from collections import OrderedDict
from typing import List, Tuple, Optional, Dict, Any, Union
import numpy as np
import torch
from sentence_transformers import SentenceTransformer, CrossEncoder
from backend.app.config import settings

logger = logging.getLogger(__name__)

class ModelsLoader:
    _embedding_model: Optional[SentenceTransformer] = None
    _reranker_model: Optional[CrossEncoder] = None
    _nli_model: Optional[CrossEncoder] = None
    _nli_tokenizer: Optional[Any] = None

    _embedding_cache: Dict[str, np.ndarray] = {}
    _rubric_emb_cache: OrderedDict[str, np.ndarray] = OrderedDict()
    _MAX_RUBRIC_CACHE: int = 256
    _nli_cache: Dict[Tuple[str, str], Dict[str, float]] = {}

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
    def encode_texts(cls, texts: List[str], batch_size: int = 64) -> np.ndarray:
        if not texts:
            return np.empty((0, 384), dtype=np.float32)

        # Check in-memory embedding cache and rubric LRU cache (keyed by sha256 hash)
        for t in texts:
            if t not in cls._embedding_cache:
                t_hash = hashlib.sha256(t.encode("utf-8")).hexdigest()
                if t_hash in cls._rubric_emb_cache:
                    cls._rubric_emb_cache.move_to_end(t_hash)
                    cls._embedding_cache[t] = cls._rubric_emb_cache[t_hash]

        uncached = [t for t in texts if t not in cls._embedding_cache]
        if uncached:
            model = cls.get_embedding_model()
            unique_uncached = list(dict.fromkeys(uncached))
            with torch.inference_mode():
                new_embs = model.encode(
                    unique_uncached,
                    batch_size=batch_size,
                    show_progress_bar=False,
                    normalize_embeddings=True
                )
            for t, emb in zip(unique_uncached, new_embs):
                t_hash = hashlib.sha256(t.encode("utf-8")).hexdigest()
                cls._embedding_cache[t] = emb
                cls._rubric_emb_cache[t_hash] = emb
                cls._rubric_emb_cache.move_to_end(t_hash)
                if len(cls._rubric_emb_cache) > cls._MAX_RUBRIC_CACHE:
                    cls._rubric_emb_cache.popitem(last=False)

        return np.array([cls._embedding_cache[t] for t in texts])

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

        uncached = [p for p in pairs if p not in cls._nli_cache]
        if uncached:
            unique_uncached = list(dict.fromkeys(uncached))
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
                        cls._nli_cache[p] = {
                            "contradiction": float(prob[0]),
                            "entailment": float(prob[1]),
                            "neutral": float(prob[2])
                        }

        return [cls._nli_cache[p] for p in pairs]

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
