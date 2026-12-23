"""
Linearised table rows ("Entity: attribute value; ..."): subjects, attribute values
and conflicts between rows about the same entity.

Part of GradingEngine (see engine.py); methods are called through cls.
"""
import re
from typing import List, Dict, Tuple, Optional, Set

from sklearn.metrics.pairwise import cosine_similarity

from backend.app.services.models_loader import ModelsLoader


class TableAttributesMixin:
    HEADER_NOUNS = {
        'type', 'name', 'mode', 'model', 'platform', 'method', 'tool', 'system',
        'format', 'formalism', 'framework', 'fragment', 'class', 'category', 'level',
        'phase', 'stage', 'layer', 'protocol', 'artifact', 'technique', 'algorithm',
        'metric', 'component', 'property', 'attribute', 'item', 'field', 'strategy',
        'pattern', 'concept', 'feature', 'element'
    }

    PROSE_FOR_LEADS = {
        "this", "that", "these", "those", "the", "a", "an", "most", "many", "some", "all", "each", "every",
        "any", "both", "such", "large", "small", "larger", "smaller", "long", "short", "our", "my", "your",
        "their", "its", "his", "her", "one", "two", "several", "certain", "other", "various", "more", "less",
        "example", "instance", "now", "simplicity", "convenience", "comparison",
    }

    @classmethod
    def _extract_linearized_subject(
        cls,
        text: str,
        known_headers: Optional[Set[str]] = None
    ) -> Optional[Tuple[str, str]]:
        """
        Matches linearized table sentences following:
        ^For <Header> <Entity>, <Col2> is <Val2>...
        or colon-semicolon entity attribute specifications:
        ^EntityName: Attr1: Val1; Attr2: Val2...
        Returns (normalized_header, normalized_entity) if matched, else None.
        """
        if not text:
            return None

        clean_text = re.sub(r'^[\s\W_]+', '', text or '').strip()
        m = re.match(r'(?i)^For\s+([^,]+),\s*(.+)$', clean_text)
        if not m:
            # Check entity-scoped colon-semicolon table row syntax:
            # e.g. "EntityA: Attr1: Val1; Attr2: Val2" or "1. EntityA: Attr1: Val1; Attr2: Val2"
            entity_cand = re.sub(r'^(?:(?:\d+[\.\)]|[-*•])\s*)+', '', text.strip())
            m_entity = re.match(r'^([A-Za-z0-9][^:;]{1,70}):\s*([^;]+;.+)$', entity_cand)
            if m_entity and ':' in m_entity.group(2):
                entity_name = m_entity.group(1).strip()
                if entity_name:
                    return ("Entity", entity_name)
            return None

        h0_v0 = m.group(1).strip()
        words = h0_v0.split()
        if len(words) < 2:
            return None
        # "For this reason, ...", "For most applications, ...", "For large inputs, ..." are prose, not rows.
        # The linearizer always writes "For <column header> <entity>, ...".
        if words[0].lower() in cls.PROSE_FOR_LEADS:
            return None

        # 1. Check known headers first if available
        if known_headers:
            for kh in sorted(known_headers, key=len, reverse=True):
                kh_norm = kh.strip().lower()
                if h0_v0.lower().startswith(kh_norm + ' '):
                    ent = h0_v0[len(kh_norm):].strip().lower()
                    if ent:
                        return (kh_norm, ent)

        # 2. Check if any word in the first 1-3 words is a known header noun
        for idx in range(min(3, len(words) - 1)):
            if words[idx].lower() in cls.HEADER_NOUNS:
                end_idx = idx
                while end_idx + 1 < len(words) - 1:
                    nxt = words[end_idx + 1].lower()
                    if nxt in cls.HEADER_NOUNS:
                        end_idx += 1
                    elif nxt in {'or', '/', '&'} and end_idx + 2 < len(words) - 1:
                        end_idx += 2
                    elif nxt == 'and' and end_idx + 2 < len(words) - 1 and words[end_idx + 2].lower() in cls.HEADER_NOUNS:
                        end_idx += 2
                    else:
                        break
                header = ' '.join(words[:end_idx + 1]).lower()
                entity = ' '.join(words[end_idx + 1:]).lower()
                if header and entity:
                    return (header, entity)

        # 3. Structural regex match fallback
        rx = re.match(
            r'(?i)^For\s+([A-Za-z0-9_ -]+?)\s+([A-Za-z0-9_./()-]+(?:\s+[A-Za-z0-9_./()-]+){0,4}),\s+',
            clean_text
        )
        if rx:
            h = rx.group(1).strip().lower()
            e = rx.group(2).strip().lower()
            if h and e:
                return (h, e)

        return None

    @staticmethod
    def _clean_attr_key(raw_key: str) -> str:
        """
        Canonicalizes an extracted table column header by collapsing whitespace,
        stripping leading coordinating conjunctions ('and ', 'or '), and removing
        spaces around slashes ('universal / satisfiability' -> 'universal/satisfiability').
        """
        k = re.sub(r'\s+', ' ', raw_key.strip().lower())
        k = re.sub(r'^(?:and|or)\s+', '', k).strip()
        k = re.sub(r'\s*/\s*', '/', k)
        return k

    @classmethod
    def _extract_linearized_attr_values(
        cls,
        text: str,
        known_headers: Optional[Set[str]] = None
    ) -> Dict[str, str]:
        """
        Extracts normalized {attribute_name: value} pairs from linearized table rows
        ('For <Header> <Entity>, <Attr1> is <Val1>, ..., and <AttrN> is <ValN>.')
        or colon-semicolon entity entries ('Entity: Attr1: Val1; Attr2: Val2.').
        """
        if not text:
            return {}
        clean = re.sub(r'^[\s\W_]+', '', text.strip()).rstrip('.').strip()
        attrs: Dict[str, str] = {}

        # Colon-semicolon entity format: "Entity: Attr1: Val1; Attr2: Val2"
        if ';' in clean and ':' in clean:
            segs = [s.strip() for s in clean.split(';') if s.strip()]
            for idx, seg in enumerate(segs):
                work = seg
                if idx == 0:
                    # Strip leading Entity: prefix if followed by another Attr: Val
                    m_double = re.match(r'^[^:]{2,70}:\s*([^:]{2,70}:\s*.+)$', work)
                    if m_double:
                        work = m_double.group(1).strip()
                    elif ':' in work and cls._extract_linearized_subject(clean, known_headers) is not None:
                        continue
                work = re.sub(r'^(?:and|or)\s+', '', work.strip(), flags=re.IGNORECASE).strip()
                m_kv = re.match(r'^([A-Za-z0-9/\(\)\-\'& ]{2,60}?)\s*(?::|\b(?:is|are)\b)\s*(.+)$', work, re.IGNORECASE)
                if m_kv:
                    k = cls._clean_attr_key(m_kv.group(1))
                    v = m_kv.group(2).strip()
                    if k and v:
                        attrs[k] = v
            if attrs:
                return attrs

        # Linearized table format: "For <Header> <Entity>, Attr1 is Val1, ..., and AttrN is ValN"
        m_for = re.match(r'(?i)^For\s+[^,]+,\s*(.+)$', clean)
        if m_for:
            body = m_for.group(1).strip()
        else:
            # Handle entity prefix with colon/comma if any
            subj = cls._extract_linearized_subject(text, known_headers)
            if subj is None:
                return {}
            ent_escaped = re.escape(subj[1])
            body = re.sub(rf'(?i)^.*?{ent_escaped}\s*[:,]\s*', '', clean, count=1).strip()

        parts = re.split(
            r'(?:,\s+(?:and|or)\s+|,\s+|;\s+)(?=[A-Za-z0-9/\(\)\-\'& ]{2,55}?(?::\s*|\s+(?:is|are)\s+))',
            body
        )
        for part in parts:
            p_clean = re.sub(r'^(?:and|or)\s+', '', part.strip(), flags=re.IGNORECASE).strip()
            m_av = re.match(r'^([A-Za-z0-9/\(\)\-\'& ]{2,60}?)(?::\s*|\s+(?:is|are)\s+)(.+)$', p_clean, re.IGNORECASE)
            if m_av:
                k = cls._clean_attr_key(m_av.group(1))
                v = m_av.group(2).strip().rstrip('.,;')
                if k and v:
                    attrs[k] = v
        return attrs

    # Complexity words written in place of Big-O notation in a table cell.
    COMPLEXITY_WORD_TO_BIG_O = (
        (r'\bconstant(?:\s+time)?\b', 'o(1)'),
        (r'\blogarithmic(?:\s+time)?\b', 'o(log n)'),
        (r'\blinearithmic(?:\s+time)?\b', 'o(n log n)'),
        (r'\blinear(?:\s+time)?\b', 'o(n)'),
        (r'\bquadratic(?:\s+time)?\b', 'o(n^2)'),
        (r'\bcubic(?:\s+time)?\b', 'o(n^3)'),
        (r'\bexponential(?:\s+time)?\b', 'o(2^n)'),
    )
    PRIVATIVE_WORD_PATTERN = re.compile(r'\b\w{3,}less\b|\bnon-?\w+|\bun\w{3,}')

    OPPOSITE_MIN_SIMILARITY = 0.45

    @classmethod
    def _negation_inverts(cls, negated: str, plain: str) -> bool:
        """Whether a cell with a negation contradicts a cell without one. "No connection setup" agrees with
        "connectionless"; "not stateless" contradicts "stateless", as the word itself is negated."""
        privatives = cls.PRIVATIVE_WORD_PATTERN.findall(plain)
        if not privatives:
            return True
        return any(
            cls.NEG_MARKER_PATTERN.search(clause) and any(re.search(rf'\b{re.escape(w)}\b', clause) for w in privatives)
            for clause in re.split(r'[,;(]|\b(?:and|but|with|so)\b', negated)
        )

    @classmethod
    def _are_opposite_values(cls, prop_val: str, cand_val: str) -> bool:
        """True for short cells that exclude each other ("Fastest" / "Slowest"). NLI must be sure in both
        directions, but it is also sure about a term and its description ("Queue" / "First in first out") or a
        synonym it does not know ("Cold-blooded" / "Ectothermic"). Opposites are the same kind of phrase: about
        as long, and close in embedding space."""
        a, b = (v.strip().rstrip('.').lower() for v in (prop_val, cand_val))
        if abs(len(a.split()) - len(b.split())) > 1:
            return False
        s1, s2 = f"The value is {a}.", f"The value is {b}."
        if any(r["contradiction"] < 0.90 for r in cls._predict_nli_batch([(s1, s2), (s2, s1)])):
            return False
        embs = ModelsLoader.encode_texts([a, b])
        return float(cosine_similarity(embs[:1], embs[1:])[0][0]) >= cls.OPPOSITE_MIN_SIMILARITY

    @classmethod
    def _complexity_words_as_big_o(cls, value: str, other: str) -> str:
        """Rewrites a short cell such as "logarithmic" as "o(log n)" when the other cell uses Big-O notation."""
        if not re.search(r'\bo\s*\(', other) or re.search(r'\bo\s*\(', value) or len(value.split()) > 3:
            return value
        for pattern, big_o in cls.COMPLEXITY_WORD_TO_BIG_O:
            value = re.sub(pattern, big_o, value)
        return value

    TECHNICAL_TERM_PATTERN = re.compile(
        r'(?i)\b(?:complete|hard|decidable|undecidable|semi-decidable|recursive|enumerable|polynomial|time|space)\b'
    )

    @classmethod
    def _is_technical_cell(cls, value: str) -> bool:
        """True for cells holding a class/identifier rather than plain words: acronyms, math, complexity terms."""
        value = value or ""
        return bool(
            re.search(r'[A-Z]{2,}', value)
            or cls.MATH_EXPR_PATTERN.search(value)
            or cls.TECHNICAL_TERM_PATTERN.search(value)
        )

    @classmethod
    def _attribute_values_conflict(cls, prop_val: str, cand_val: str) -> bool:
        return cls._attribute_value_relation(prop_val, cand_val) == "conflict"

    @classmethod
    def _attribute_value_relation(cls, prop_val: str, cand_val: str) -> str:
        """
        Compares two normalized attribute values for a shared table column/attribute and returns
        "consistent", "conflict" or "unknown".
        "conflict" means polarity/antonym inversion, conflicting math/Big-O bounds, short cells that NLI
        finds mutually exclusive, or low lexical similarity between long descriptive cells that NLI does
        not reconcile. Other short cells with low lexical similarity ("Reliable" vs "Guaranteed
        delivery") are "unknown": they get neither structural credit nor a contradiction penalty, and
        ordinary NLI scoring decides.
        """
        v1 = re.sub(r'\s+', ' ', cls._normalize_math_notation(prop_val or "").strip().lower()).rstrip('.;,')
        v2 = re.sub(r'\s+', ' ', cls._normalize_math_notation(cand_val or "").strip().lower()).rstrip('.;,')
        if not v1 or not v2:
            return "unknown"
        v1, v2 = cls._complexity_words_as_big_o(v1, v2), cls._complexity_words_as_big_o(v2, v1)
        if v1 == v2:
            return "consistent"
        compact_prop = re.sub(r'[\s\*·×\{\}]+', '', v1)
        compact_cand = re.sub(r'[\s\*·×\{\}]+', '', v2)
        if compact_prop == compact_cand:
            return "consistent"

        # 1. Explicit boolean / negation polarity mismatch (e.g. "closed" vs "not closed", "yes" vs "no").
        neg1 = bool(cls.NEG_MARKER_PATTERN.search(v1))
        neg2 = bool(cls.NEG_MARKER_PATTERN.search(v2))
        if neg1 != neg2 and cls._negation_inverts(*((v1, v2) if neg1 else (v2, v1))):
            return "conflict"
        if ({v1, v2} == {"yes", "no"}) or ({v1, v2} == {"true", "false"}):
            return "conflict"

        # 2. Mutually exclusive technical antonyms (e.g., "decidable" vs "undecidable")
        if cls._has_exclusive_antonym_conflict(v1, v2):
            return "conflict"

        # 3. Conflicting math / Big-O / complexity expressions (e.g., O(n) vs O(n^3))
        if cls._has_conflicting_math_expressions(v1, v2):
            return "conflict"

        # 4. Acronym / subset equivalence exclusion (e.g. "CNF" vs "Chomsky Normal Form", "O(n)" vs "Linear Time O(n)")
        words1 = [w for w in re.findall(r'[a-z0-9]+', v1) if w not in {"the", "a", "an", "of", "for", "and", "or"}]
        words2 = [w for w in re.findall(r'[a-z0-9]+', v2) if w not in {"the", "a", "an", "of", "for", "and", "or"}]
        if words1 and words2:
            short_w, long_w = (words1, words2) if len(words1) <= len(words2) else (words2, words1)
            if len(short_w) == 1 and len(long_w) >= 2:
                initials = "".join(w[0] for w in long_w)
                if short_w[0] == initials:
                    return "consistent"
            set1, set2 = set(words1), set(words2)
            # Only treat subset as equivalent if neither side has a negated/non- prefix mismatch
            non_neg_mismatch = (bool(re.search(r'(?i)\bnon-', v1)) == bool(re.search(r'(?i)\bnon-', v2)))
            if non_neg_mismatch and (set1 <= set2 or set2 <= set1):
                return "consistent"

        # 5. Token/character similarity check (< 0.35 -> conflict for long cells, unknown for short ones)
        t1 = set(re.findall(r'[a-z0-9\^\+\-\(\)]+', v1))
        t2 = set(re.findall(r'[a-z0-9\^\+\-\(\)]+', v2))
        if t1 and t2:
            tok_jaccard = len(t1 & t2) / len(t1 | t2)
            if tok_jaccard >= 0.35:
                return "consistent"
            # Also check stem-split tokens on hyphenated words for longer descriptive cells
            sub1 = {re.sub(r'(?:ing|ed|es|s)$', '', w) for w in words1 if len(w) >= 2}
            sub2 = {re.sub(r'(?:ing|ed|es|s)$', '', w) for w in words2 if len(w) >= 2}
            if sub1 and sub2:
                sub_jaccard = len(sub1 & sub2) / len(sub1 | sub2)
                if sub_jaccard >= 0.35:
                    return "consistent"
                # If both values are long descriptive phrases (>= 4 words), guard against NLI paraphrase
                if len(words1) >= 4 and len(words2) >= 4:
                    nli_val = cls._predict_nli_batch([(prop_val, cand_val)])[0]
                    if nli_val["entailment"] >= 0.45 and nli_val["contradiction"] < 0.35:
                        return "consistent"
                    return "conflict"
            # Short technical values (complexity classes, acronyms, math, decidability) that differ are a
            # genuine conflict; short plain-word cells with different wording only are when they are opposites.
            if (cls._is_technical_cell(prop_val) or cls._is_technical_cell(cand_val)
                    or cls._are_opposite_values(prop_val, cand_val)):
                return "conflict"
            return "unknown"

        return "unknown"

    @classmethod
    def _pair_table_attrs(
        cls,
        prop: str,
        cand_text: str,
        known_headers: Optional[Set[str]] = None
    ) -> Tuple[int, List[Tuple[str, str, str]]]:
        """
        Aligns normalized attribute-value pairs between a linearized rubric row and a
        matching-entity student row, returning (matched_key_count, [(attr, prop_val, cand_val)]).
        """
        prop_subj = cls._extract_linearized_subject(prop, known_headers)
        c_subj = cls._extract_linearized_subject(cand_text, known_headers)
        if prop_subj is None or c_subj is None:
            return 0, []
        if c_subj[1].strip().lower() != prop_subj[1].strip().lower():
            return 0, []

        prop_attrs = cls._extract_linearized_attr_values(prop, known_headers)
        cand_attrs = cls._extract_linearized_attr_values(cand_text, known_headers)
        if not prop_attrs or not cand_attrs:
            return 0, []

        def _norm_attr_key(k: str) -> str:
            base = cls._clean_attr_key(k)
            norm = re.sub(
                r'(?:\s+(?:complexity|requirements?|constraints?|models?|formalisms?))+$',
                '',
                base
            ).strip()
            return norm or base

        cand_norm_map: Dict[str, str] = {}
        for k2 in cand_attrs:
            cand_norm_map.setdefault(_norm_attr_key(k2), k2)

        attr_stop = {"under", "of", "the", "for", "and", "in", "on", "to"}
        matched_count = 0
        conflicts: List[Tuple[str, str, str]] = []
        for k1, v1 in prop_attrs.items():
            k1_norm = _norm_attr_key(k1)
            matched_k2 = None
            if k1 in cand_attrs:
                matched_k2 = k1
            elif k1_norm in cand_norm_map:
                matched_k2 = cand_norm_map[k1_norm]
            else:
                t1 = set(re.findall(r'[a-z0-9]+', k1_norm)) - attr_stop
                if not t1:
                    t1 = set(re.findall(r'[a-z0-9]+', cls._clean_attr_key(k1))) - attr_stop
                best_j = 0.0
                for k2 in cand_attrs:
                    k2_norm = _norm_attr_key(k2)
                    t2 = set(re.findall(r'[a-z0-9]+', k2_norm)) - attr_stop
                    if not t2:
                        t2 = set(re.findall(r'[a-z0-9]+', cls._clean_attr_key(k2))) - attr_stop
                    if t1 and t2 and (t1 <= t2 or t2 <= t1):
                        j = len(t1 & t2) / len(t1 | t2)
                        if j >= 0.50 and j > best_j:
                            best_j = j
                            matched_k2 = k2
            if matched_k2 is not None:
                v2 = cand_attrs[matched_k2]
                relation = cls._attribute_value_relation(v1, v2)
                # An "unknown" value pair is neither a match nor a conflict.
                if relation != "unknown":
                    matched_count += 1
                if relation == "conflict":
                    conflicts.append((k1, v1, v2))
        return matched_count, conflicts

    @classmethod
    def _find_table_attr_conflicts(
        cls,
        prop: str,
        cand_text: str,
        known_headers: Optional[Set[str]] = None
    ) -> List[Tuple[str, str, str]]:
        """
        Parses Attribute-Value pairs from both a linearized rubric proposition and a
        matching-entity single student row, returning [(attr, prop_val, cand_val)] for conflicts.
        Requires both prop and cand_text to have a linearized subject with exact entity equality.
        """
        return cls._pair_table_attrs(prop, cand_text, known_headers)[1]

    @classmethod
    def _same_entity_table_attrs_consistent(
        cls,
        prop: str,
        prop_subj: Optional[Tuple[str, str]],
        cand_text: str,
        known_headers: Optional[Set[str]] = None
    ) -> bool:
        """
        Returns True when prop and cand_text share the same normalized entity, align on at least
        one normalized attribute key, and have zero attribute-value conflicts. Used to skip
        DeBERTa Reverse NLI formatting-noise contradictions on valid matching table rows.
        """
        if prop_subj is None or not cand_text:
            return False
        prop_attrs = cls._extract_linearized_attr_values(prop, known_headers)
        if not prop_attrs:
            return False
        p_ent_norm = prop_subj[1].strip().lower()
        segments = cls._split_sentences(cand_text) or [cand_text]
        matched_any = False
        for seg in segments:
            seg_subj = cls._extract_linearized_subject(seg, known_headers)
            if seg_subj is not None and seg_subj[1].strip().lower() == p_ent_norm:
                matched_count, conflicts = cls._pair_table_attrs(prop, seg, known_headers)
                if matched_count < 1 or conflicts:
                    return False
                matched_any = True
        return matched_any

    @classmethod
    def _is_sibling_table_entity_candidate(
        cls,
        cand_text: str,
        prop_entity: str,
        all_table_entities: Set[str]
    ) -> bool:
        """
        Returns True if cand_text explicitly describes a different table row's entity
        and does NOT mention prop_entity.
        """
        cand_lower = cand_text.lower()
        prop_ent_lower = prop_entity.lower()

        # Check if prop_entity (or singular/plural) appears in cand_text
        prop_stems = {prop_ent_lower, prop_ent_lower.rstrip('s'), prop_ent_lower + 's'}
        if any(stem in cand_lower for stem in prop_stems if len(stem) > 2):
            return False

        # Check if at least one sibling entity from all_table_entities - {prop_entity} appears in cand_text
        sibling_entities = {e.lower() for e in all_table_entities} - {prop_ent_lower}
        for sib in sibling_entities:
            sib_stems = {sib, sib.rstrip('s'), sib + 's'}
            if any(stem in cand_lower for stem in sib_stems if len(stem) > 2):
                return True

        return False

    @classmethod
    def _known_table_headers(
        cls,
        target_propositions: List[str],
        all_assessment_props: Optional[List[str]],
        student_sentences: List[str],
    ) -> Set[str]:
        """Headers of linearized table rows found in this criterion's or the assessment's propositions, or in the answer."""
        candidate_table_props = list(target_propositions)
        if all_assessment_props:
            candidate_table_props.extend(all_assessment_props)

        known_table_headers: Set[str] = set()
        for p_str in candidate_table_props:
            extracted_subj = cls._extract_linearized_subject(p_str)
            if extracted_subj:
                known_table_headers.add(extracted_subj[0])

        for s in student_sentences:
            s_subj = cls._extract_linearized_subject(s)
            if s_subj:
                known_table_headers.add(s_subj[0])
        return known_table_headers
