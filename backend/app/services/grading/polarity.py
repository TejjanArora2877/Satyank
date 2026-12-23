"""
Comparing what two texts say: conceptual relatedness, negation and polarity,
antonyms, mathematical expressions, same-polarity paraphrases, scope-boundary clauses
and named variants of the same thing (INNER vs OUTER JOIN, Second vs Third Law).

Part of GradingEngine (see engine.py); methods are called through cls.
"""
import re
from typing import Dict, List, Optional, Set, Tuple

from sklearn.metrics.pairwise import cosine_similarity

from backend.app.services.models_loader import ModelsLoader


# Words that cannot be the head of a named variant ("MBL is ...", "It is ...")
_FUNCTION_WORDS = {
    "is", "are", "was", "were", "be", "been", "being", "has", "have", "had", "can", "cannot",
    "could", "will", "would", "should", "may", "might", "must", "do", "does", "did", "not",
    "and", "or", "of", "to", "in", "on", "for", "with", "by", "as", "at", "from", "that",
    "which", "it", "its", "this", "these", "those",
}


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
        # A restriction against its removal ("returns only matching records" vs "returns all
        # rows regardless of whether keys match")
        ({"only", "solely", "exclusively"}, {"regardless", "irrespective"}),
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

    # Math copied from a rendered page (KaTeX/MathJax) arrives twice: the visible rendering, with
    # superscripts flattened and "∣" bars ("O(∣G∣n3)"), then its TeX source ("O(|G|n^3)").
    _MATH_CALL = r'[A-Za-z]{1,10}\((?:[^()]|\([^()]*\))*\)'
    # The two copies stand on one line, at most one space apart
    _DOUBLED_MATH_PATTERN = re.compile(rf'(?<![A-Za-z])({_MATH_CALL})([^\S\n]?)({_MATH_CALL})')
    _ASYMPTOTIC_CALL_PATTERN = re.compile(r'(?i)(?:O|Omega|Theta|[A-Z]*SPACE|[A-Z]*TIME)\(')
    # Characters only a rendering has, and an exponent or index flattened onto its base ("n3", "∣2", ")2")
    _RENDERED_ONLY_PATTERN = re.compile(r'[\u2223\u2061-\u2064\u200b⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ⁺⁻]')
    _FLATTENED_SCRIPT_PATTERN = re.compile(r'[A-Za-z)|∣]\d')
    _INVISIBLE_MATH_CHARS = dict.fromkeys(map(ord, "⁡⁢⁣⁤​"), None)

    @classmethod
    def _math_skeleton(cls, expr: str) -> str:
        s = expr.translate(cls._INVISIBLE_MATH_CHARS).replace("∣", "|").translate(cls._SUPERSCRIPT_TRANS)
        return re.sub(r'[\s\\^_{}]', '', s).lower()

    @classmethod
    def _is_rendering_and_source(cls, shown: str, gap: str, source: str) -> bool:
        """True when two adjacent formulas are one formula written twice, and not a product ("P(A)P(A)") or two
        separate formulas ("O(2n) O(2^n)")."""
        if cls._math_skeleton(shown) != cls._math_skeleton(source):
            return False
        if re.sub(r'\s', '', shown) == re.sub(r'\s', '', source):
            # Identical copies carry no trace of rendering; a bound such as O(n)O(n) is still no real product
            return not gap and bool(cls._ASYMPTOTIC_CALL_PATTERN.match(shown))
        rendered = bool(cls._RENDERED_ONLY_PATTERN.search(shown))
        if not rendered and not re.search(r'[\\^_{}]', source):
            return False  # they differ in letter case only: P(A)P(a)
        return not gap or rendered or "\\" in source or bool(cls._FLATTENED_SCRIPT_PATTERN.search(shown))

    @classmethod
    def _collapse_doubled_math(cls, text: str) -> str:
        """Keeps only the TeX source of a formula written twice (rendering + source), which keeps the exponents."""
        if not text or "(" not in text:
            return text or ""

        def collapse(m: "re.Match[str]") -> str:
            shown, gap, source = m.groups()
            if not cls._is_rendering_and_source(shown, gap, source):
                return m.group(0)
            source = source.translate(cls._INVISIBLE_MATH_CHARS)
            # TeX commands that extraction split or left a backslash on ("\l og", "\log") take the rendering's word
            for word in set(re.findall(r'[A-Za-z]{2,}', shown)):
                source = re.sub(r'(?:\\\s*)?' + r'\s*'.join(map(re.escape, word)), word, source)
            return source

        return cls._DOUBLED_MATH_PATTERN.sub(collapse, text)

    MATH_EXPR_PATTERN = re.compile(
        # Complexity classes need math inside the parentheses (a variable, digit, log, ^ or |), so ordinary
        # words such as "space (an auxiliary array)" or "runtime (the JVM)" are not taken for math. A bound may
        # use any variables: O(VE), O(mn), O(h), O(rows * cols).
        r'(?i)(?:\b(?:O|Omega|Theta|[A-Z]*SPACE|[A-Z]*TIME)\s*\((?=[^)]*(?:\b[nmkvegx]\b|\d|log|\^|\|))[^)]+\)|'
        r'\b(?:O|Omega|Theta)\((?:\s*[a-z]{1,3}\s*|(?=[^()+*·×/]*[+*·×/])[^()]*)\)|'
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

        def canonical(expr: str) -> str:
            expr = re.sub(r'[\s\*·×\{\}]+', '', expr.lower())
            product = re.fullmatch(r'(o|omega|theta)\(([a-z]{2,3})\)', expr)  # O(mn) is O(nm)
            return f"{product.group(1)}({''.join(sorted(product.group(2)))})" if product else expr

        m1 = {canonical(x) for x in cls.MATH_EXPR_PATTERN.findall(t1)}
        m2 = {canonical(x) for x in cls.MATH_EXPR_PATTERN.findall(t2)}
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

    # ------------------------------------------------------------------
    # Named variants of the same thing ("INNER JOIN" vs "FULL OUTER JOIN",
    # "Second Law" vs "Third Law"): a sentence about one variant neither
    # contradicts nor demonstrates a proposition about another.
    # ------------------------------------------------------------------

    _VARIANT_ORDINALS = {"first", "second", "third", "fourth", "fifth", "zeroth"}

    @staticmethod
    def _lead_words(text: str) -> Tuple[List[str], bool]:
        """The first words of a text, without a leading possessive name or article."""
        words = re.findall(r"[A-Za-z][A-Za-z'\-]*", text or "")[:6]
        stripped = False
        if words and re.fullmatch(r"[A-Z][a-z]+'s", words[0]):
            words, stripped = words[1:], True
        while words and words[0].lower() in ("a", "an", "the"):
            words, stripped = words[1:], True
        return words, stripped

    @classmethod
    def _lead_variants(cls, text: str) -> Dict[str, Tuple[List[str], bool]]:
        """
        For a head word at position 2 or 3 of the text's start: head (singular) ->
        (lower-case modifiers before it, whether they name a variant). A modifier names a
        variant if it is an ordinal, or is capitalised like its head ("INNER JOIN",
        "Second Law"); a capitalised subject followed by a verb ("MBL uses") does not.
        """
        words, stripped = cls._lead_words(text)
        out: Dict[str, Tuple[List[str], bool]] = {}
        for idx in (1, 2):
            if idx >= len(words) or words[idx].lower() in _FUNCTION_WORDS:
                continue
            mods = [(i, w) for i, w in enumerate(words[:idx]) if w.lower() not in ("a", "an", "the")]
            if not mods or any(w.lower() in _FUNCTION_WORDS for _, w in mods):
                continue
            head_word = words[idx]
            named = any(
                w.lower() in cls._VARIANT_ORDINALS
                or (len(w) > 1 and w.isupper() and head_word.isupper())
                or (w[0].isupper() and (i > 0 or stripped) and head_word[0].isupper())
                for i, w in mods
            )
            out.setdefault(re.sub(r"s$", "", head_word.lower()), ([w.lower() for _, w in mods], named))
        return out

    @classmethod
    def _names_different_variant(cls, text_a: str, text_b: str) -> bool:
        """
        Whether both texts start by naming a variant of the same thing, at least one of
        them by name, and the variants differ. One variant written as the tail of the
        other ("OUTER JOIN" / "LEFT OUTER JOIN") counts as the same.
        """
        va, vb = cls._lead_variants(text_a), cls._lead_variants(text_b)
        for head in set(va) & set(vb):
            (ma, na), (mb, nb) = va[head], vb[head]
            if not (na or nb):
                continue
            short, long_ = (ma, mb) if len(ma) <= len(mb) else (mb, ma)
            if long_[len(long_) - len(short):] != short:
                return True
        return False

    @classmethod
    def _other_variant_sentence(cls, sentence: Optional[str], prop: str, criterion_name: str) -> bool:
        """A single sentence that names a different variant than the proposition or its criterion."""
        return bool(sentence) and len(cls._split_sentences(sentence)) == 1 and (
            cls._names_different_variant(sentence, prop) or cls._names_different_variant(sentence, criterion_name)
        )
