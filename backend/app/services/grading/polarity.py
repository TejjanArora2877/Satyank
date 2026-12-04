"""
Comparing what two texts say: conceptual relatedness, negation and polarity,
antonyms, mathematical expressions, same-polarity paraphrases and scope-boundary clauses.

Part of GradingEngine (see engine.py); methods are called through cls.
"""
import re
from typing import Optional, Set

from sklearn.metrics.pairwise import cosine_similarity

from backend.app.services.models_loader import ModelsLoader


class PolarityMixin:
    @classmethod
    def _is_conceptually_related(
        cls,
        text: str,
        prop: str,
        sim: Optional[float] = None,
        distinctive_prop_tokens: Optional[Set[str]] = None,
        prop_tokens: Optional[Set[str]] = None
    ) -> bool:
        """
        Requires evidence that the candidate statement is conceptually related to
        the expected rubric proposition before running contradiction inference.
        Combines lexical content token grounding and semantic embedding similarity.
        """
        if not text or not text.strip() or not prop or not prop.strip():
            return False

        tokens = cls._extract_content_tokens(text)
        prop_toks = prop_tokens if prop_tokens is not None else cls._extract_content_tokens(prop)
        dist_toks = distinctive_prop_tokens if distinctive_prop_tokens is not None else prop_toks

        dist_overlap = tokens & dist_toks
        base_dist_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in dist_overlap}
        has_substantive_dist = len(base_dist_overlap) >= 2 or (len(base_dist_overlap) >= 1 and len(dist_toks) <= 2)
        has_partial_dist = len(base_dist_overlap) >= 1

        prop_overlap = tokens & prop_toks
        base_prop_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in prop_overlap}
        has_substantive_prop = len(base_prop_overlap) >= 2 or (len(base_prop_overlap) >= 1 and len(prop_toks) <= 2)

        if sim is None:
            prop_emb = ModelsLoader.encode_texts([prop])[0]
            cand_emb = ModelsLoader.encode_texts([text])[0]
            sim = float(cosine_similarity([prop_emb], [cand_emb])[0][0])

        # Conceptual grounding requires either:
        # a) Substantive domain lexical grounding (>= 2 distinctive tokens) with semantic floor (sim >= 0.35)
        # b) Single distinctive token lexical match requiring moderate semantic affinity (sim >= 0.50)
        # c) Substantive proposition lexical match (>= 2 prop tokens) with semantic floor (sim >= 0.30)
        # d) High semantic similarity (sim >= 0.68) specifically to the proposition when lexical grounding is absent
        if has_substantive_dist and sim >= 0.35:
            return True
        if has_partial_dist and sim >= 0.50:
            return True
        if has_substantive_prop and sim >= 0.30:
            return True
        if sim >= 0.68:
            return True
        return False

    NEG_MARKER_PATTERN = re.compile(
        r'(?i)\b(?:not|never|no|none|neither|nor|cannot|can\'t|won\'t|don\'t|doesn\'t|didn\'t|'
        r'isn\'t|aren\'t|wasn\'t|weren\'t|without|impossible|false|incorrect|wrong|invalid|'
        r'undecidable|uncomputable|intractable)\b'
    )

    POLARITY_INVERSION_PATTERN = re.compile(
        r'(?i)\b(?:only|never|cannot|can\'t|without|always|exclusively|same\s+key|ignores?|rejects?|pull[\s-]+power|unplug)\b'
    )

    ANTONYM_PAIR_GROUPS = [
        ({"one", "single", "unique", "sole", "unary"}, {"multiple", "many", "several", "plural"}),
        ({"before", "prior", "preceding"}, {"after", "subsequent", "following"}),
        ({"always", "universal", "universally"}, {"never", "rarely", "seldom"}),
        ({"deterministic"}, {"nondeterministic", "non-deterministic"}),
        ({"decidable"}, {"undecidable"}),
        ({"closed"}, {"unclosed"}),
        ({"finite"}, {"infinite"}),
    ]

    _SUPERSCRIPT_TRANS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ⁺⁻", "0123456789n+-")

    @classmethod
    def _normalize_math_notation(cls, text: str) -> str:
        """
        Normalizes Unicode superscripts (e.g. n³ -> n^3, n² -> n^2), simple brace
        exponents (n^{3} -> n^3), and PDF-rendered vertical cardinality bars around
        single uppercase variables (e.g. IGI -> |G|, INI -> |N|).
        """
        if not text:
            return ""
        norm = re.sub(r'\bI([A-Z])I\b', r'|\1|', text)
        norm = re.sub(
            r'[⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ⁺⁻]+',
            lambda m: '^' + m.group(0).translate(cls._SUPERSCRIPT_TRANS),
            norm
        )
        norm = re.sub(r'\^\s*\{([^}]+)\}', r'^\1', norm)
        return norm

    MATH_EXPR_PATTERN = re.compile(
        r'(?i)(?:\b(?:O|Omega|Theta|[A-Z]*SPACE|[A-Z]*TIME)\s*\([^)]+\)|'
        r'\b[a-z0-9]+\s*\^\s*\{?[a-z0-9\(\)\+\-]+\}?|'
        r'\b\d+\s*[a-z]\s*[\+\-]\s*\d+\b)'
    )

    @classmethod
    def _has_conflicting_math_expressions(cls, text1: str, text2: str) -> bool:
        """
        Detects conflicting mathematical/asymptotic expressions (e.g., O(n^2) vs O(n^3),
        SPACE(n) vs SPACE(n^2), 2^n vs n^2, 3n - 1 vs 2n + 1) between two texts.
        """
        if not text1 or not text2:
            return False
        t1 = cls._normalize_math_notation(text1)
        t2 = cls._normalize_math_notation(text2)
        m1 = {re.sub(r'[\s\*·×\{\}]+', '', x.lower()) for x in cls.MATH_EXPR_PATTERN.findall(t1)}
        m2 = {re.sub(r'[\s\*·×\{\}]+', '', x.lower()) for x in cls.MATH_EXPR_PATTERN.findall(t2)}
        if m1 and m2 and m1 != m2:
            return bool(m1 - m2) and bool(m2 - m1)
        return False

    @classmethod
    def _has_exclusive_antonym_conflict(cls, text1: str, text2: str) -> bool:
        """
        Returns True when text1 and text2 contain mutually exclusive truth-inverting
        quantifiers, temporal orderings, or technical antonyms (e.g., 'one' vs 'multiple').
        """
        w1 = set(re.findall(r'[a-z]+(?:-[a-z]+)*', (text1 or "").lower()))
        w2 = set(re.findall(r'[a-z]+(?:-[a-z]+)*', (text2 or "").lower()))
        for grp_a, grp_b in cls.ANTONYM_PAIR_GROUPS:
            if (grp_a & w1) and (grp_b & w2) and not (grp_a & w2) and not (grp_b & w1):
                return True
            if (grp_b & w1) and (grp_a & w2) and not (grp_b & w2) and not (grp_a & w1):
                return True
        return False

    @classmethod
    def _is_same_polarity_paraphrase(
        cls,
        c_text: str,
        prop: str,
        c_sim: Optional[float],
        c_tokens: Set[str],
        prop_tokens: Set[str],
        distinctive_prop_tokens: Set[str],
        has_polarity_inversion: bool = False
    ) -> bool:
        """
        Protects affirmative-vs-affirmative prose paraphrases/elaborations when both
        texts have zero explicit negation markers, share >= 2 distinctive content tokens
        with cosine similarity >= 0.52, and exhibit no antonym or math/asymptotic conflicts.
        """
        if not c_text or not prop:
            return False
        if cls.NEG_MARKER_PATTERN.search(c_text) or cls.NEG_MARKER_PATTERN.search(prop):
            return False
        if has_polarity_inversion or cls.POLARITY_INVERSION_PATTERN.search(c_text):
            return False
        if cls._has_exclusive_antonym_conflict(c_text, prop):
            return False
        if cls._has_conflicting_math_expressions(c_text, prop):
            return False
        target_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
        overlap_cnt = len(c_tokens & target_toks)
        has_req_tokens = (overlap_cnt >= 2) or (overlap_cnt >= 1 and len(target_toks) <= 2)
        return bool(has_req_tokens and c_sim is not None and c_sim >= 0.52)

    @classmethod
    def _is_scope_boundary_or_motivational(cls, text: str) -> bool:
        """
        Identifies explanatory scope-boundary ('Beyond ...', 'Unlike ...', 'In contrast to ...'
        with an affirmative main clause before relative clauses) and motivational purpose clauses
        ('To prevent/avoid/overcome/...', with no direct negation), which should not trigger contradictions.
        """
        if not text:
            return False
        is_boundary = bool(re.search(
            r'(?i)^\s*(?:beyond\s+|unlike\s+|in\s+contrast\s+to\s+)',
            text
        ))
        if is_boundary:
            main_clause = re.split(r'(?i),?\s*\b(?:which|that|whose|where)\b', text, maxsplit=1)[0]
            if not re.search(r'(?i)\b(?:is\s+not|are\s+not|never)\b', main_clause):
                return True
        is_motivational = bool(re.search(
            r'(?i)^\s*(?:to\s+(?:prevent|avoid|overcome|address|handle|resolve|ensure|solve)\b)',
            text
        ))
        if is_motivational and not re.search(
            r'(?i)\b(?:is\s+not|are\s+not|cannot|can\'t|never)\b',
            text
        ):
            return True
        return False
