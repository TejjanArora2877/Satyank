import math
import re
import time
import logging
import hashlib
from collections import Counter
from typing import List, Dict, Any, NamedTuple, Tuple, Optional, Set
import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

logger = logging.getLogger(__name__)

from backend.app.config import settings
from backend.app.models import (
    AssessmentResponse,
    CriterionGradingResult,
    EvidenceCitation,
    GradingResponse,
    QuestionGradingResult,
    UCEScores
)
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.vector_store import VectorStore
from backend.app.services.retriever import HybridRetriever
from backend.app.services.llm_feedback import LLMFeedbackService
from backend.app.services.answer_segmenter import AnswerSegmenter
from backend.app.services.table_linearizer import TableLinearizer

class GradingEngine:
    @staticmethod
    def _split_sentences(text: str) -> List[str]:
        """Splits text into meaningful sentences on sentence boundaries (. ! ?) and semicolons (;)."""
        if not text:
            return []
        primary_sents = re.split(r'(?:(?<=[.!?])\s+|\n+)', text.strip())
        cleaned: List[str] = []
        for s in primary_sents:
            s_clean = s.strip()
            if not s_clean:
                continue
            if not re.match(r'(?i)^(?:[\s\W_]*For\s+)', s_clean):
                entity_cand = re.sub(r'^(?:(?:\d+[\.\)]|[-*•])\s*)+', '', s_clean)
                m_entity = re.match(r'^([A-Za-z0-9][^:;]{1,70}):\s*([^;]+;.+)$', entity_cand)
                if m_entity and ':' in m_entity.group(2):
                    if len(s_clean) > 5:
                        cleaned.append(s_clean)
                    continue
            parts = re.split(r';\s+', s_clean)
            for p in parts:
                p_clean = p.strip()
                if len(p_clean) > 5:
                    cleaned.append(p_clean)
        return cleaned if cleaned else [text.strip()]

    @staticmethod
    def _calculate_shannon_entropy(text: str) -> float:
        """
        Calculates information density via Shannon entropy:
        H(X) = - sum(p(w) * log2(p(w)))
        """
        words = re.findall(r'\b[a-zA-Z0-9_-]+\b', text.lower())
        if not words:
            return 0.0
        counts = Counter(words)
        total = len(words)
        entropy = -sum((cnt / total) * math.log2(cnt / total) for cnt in counts.values())
        return entropy

    @classmethod
    def _evaluate_uce(
        cls,
        student_text: str,
        criterion_description: str,
        semantic_coverage: float,
        contradiction_count: int
    ) -> UCEScores:
        """
        UCE Cognitive Evaluation (Understanding, Clarity, Expression):
        - Understanding: concept alignment, grasp of core mechanisms, lack of contradictions [0.0 - 1.0]
        - Clarity: syntactic coherence, structural readability, appropriate sentence length [0.0 - 1.0]
        - Expression: lexical diversity, domain vocabulary usage, absence of noise [0.0 - 1.0]
        """
        if not student_text or not student_text.strip():
            return UCEScores(understanding=0.0, clarity=0.0, expression=0.0)

        # 1. Understanding
        understanding = max(0.0, min(1.0, semantic_coverage - (0.4 * contradiction_count)))

        # 2. Clarity
        sentences = cls._split_sentences(student_text)
        avg_len = sum(len(s.split()) for s in sentences) / max(1, len(sentences))
        # Ideal sentence length between 10 and 30 words
        if 8 <= avg_len <= 35:
            clarity = 0.9
        elif 5 <= avg_len < 8 or 35 < avg_len <= 50:
            clarity = 0.7
        else:
            clarity = 0.4

        # 3. Expression
        entropy = cls._calculate_shannon_entropy(student_text)
        # Shannon entropy > 3.0 indicates rich technical vocabulary
        if entropy >= 3.5:
            expression = 0.95
        elif entropy >= 2.5:
            expression = 0.80
        elif entropy >= 1.5:
            expression = 0.60
        else:
            expression = 0.30

        return UCEScores(
            understanding=round(understanding, 2),
            clarity=round(clarity, 2),
            expression=round(expression, 2)
        )

    @staticmethod
    def _is_administrative_sentence(text: str) -> bool:
        """
        Detects teacher grading meta-instructions rather than factual subject propositions.
        E.g.: 'Award partial marks...', 'Marks are awarded proportionately...', 'Deduct 1 mark if...'
        """
        patterns = [
            r'(?i)\b(award|deduct|allocate|give|assign)\s+(partial\s+|full\s+)?(marks?|points?|credit)\b',
            r'(?i)\bmarks?\s+(are|will be|should be|to be)\s+(awarded|deducted|allocated|given)\b',
            r'(?i)\b(award|deduct)\s+proportionately\b',
            r'(?i)\b(penalty|penalize)\b',
            r'(?i)\bpartial\s+marks?\b',
            r'(?i)\b(full\s+marks?|zero\s+marks?)\b',
            r'(?i)\b(maximum|max)\s+marks?\b',
            r'(?i)\bmarks?\s+distribution\b',
            r'(?i)\bgrading\s+(criteria|rubric|guidelines?)\b',
            r'(?i)\bthe\s+answer\s+must\s+(include|contain|mention)\b',
        ]
        return any(re.search(p, text) for p in patterns)

    @staticmethod
    def _clean_proposition(text: str, prev_text: str = "") -> str:
        """
        Strips teacher meta-prefixes and instructional commands from rubric criterion sentences
        to extract clean, authoritative declarative propositions suitable for semantic embedding
        and NLI validation.
        """
        s = text.strip()
        # Linearized table propositions ("For X Y, Z is W.") and colon-semicolon entity rows are already declarative
        entity_cand = re.sub(r'^(?:(?:\d+[\.\)]|[-*•])\s*)+', '', s)
        m_entity_clean = re.match(r'^([A-Za-z0-9][^:;]{1,70}):\s*([^;]+;.+)$', entity_cand)
        if re.match(r'(?i)^For\s+[A-Za-z0-9_ /&()-]+,\s+', s) or (m_entity_clean and ':' in m_entity_clean.group(2)):
            clean_s = s.rstrip(' ;,')
            return clean_s if clean_s.endswith('.') else clean_s + '.'

        # 1. Strip inline administrative / marking instructions
        s = re.sub(r'(?i)[;,]\s*(?:award|deduct)\s+(?:partial\s+|full\s+)?(?:marks?|points?|credit).*$', '', s)
        s = re.sub(r'(?i)\s*\((?:award|deduct|partial\s+marks?|marks?\s+are).*?\)', '', s)

        # 2. Strip teacher meta-framing prefixes
        s = re.sub(
            r'(?i)^(?:the\s+)?(?:answer|student|response|submission)\s+(?:should|must|needs to|ought to|has to)\s+'
            r'(?:explain|describe|state|identify|demonstrate|show|mention|discuss|include|distinguish|differentiate|provide|cover)\s+(?:that|how|between)?\s*',
            '',
            s
        )
        s = re.sub(r'(?i)^(?:the\s+)?criterion\s+(?:evaluates|assesses|requires|checks)\s+(?:that|whether|how)?\s*', '', s)
        s = re.sub(r'(?i)^(?:must\s+include|should\s+cover|requires\s+mention\s+of|must\s+contain)\s+', '', s)

        # 3. Strip trailing meta-instructions (e.g. 'using relevant examples', 'with examples')
        s = re.sub(r'(?i)[,;]?\s*(?:providing|giving|using)\s+(?:relevant\s+|appropriate\s+)?examples?(?:\s+of\s+each)?\.?$', '', s)
        s = re.sub(r'(?i)[,;]?\s*with\s+examples?\.?$', '', s)
        s = re.sub(r'(?i)[,;]?\s*and\s+(?:discuss|explain)\s+(?:important\s+|their\s+)?limitations\.?$', '', s)

        # 4. Transform imperative constructions into declarative propositions
        # 'Distinguish A from B' -> 'A are distinguished from B'
        m_from = re.match(r'(?i)^distinguish\s+(.*?)\s+from\s+(.*)', s)
        if m_from:
            s = f"{m_from.group(1).strip()} are distinguished from {m_from.group(2).strip()}"
        # 'Distinguish between A and B' -> 'A and B are distinguished'
        m_between = re.match(r'(?i)^distinguish\s+between\s+(.*?)\s+and\s+(.*)', s)
        if m_between:
            s = f"{m_between.group(1).strip()} and {m_between.group(2).strip()} are distinguished"
        # 'Distinguish A, B, and C' -> 'A, B, and C are distinguished'
        m_dist = re.match(r'(?i)^distinguish\s+(.*)', s)
        if m_dist:
            s = f"{m_dist.group(1).strip()} are distinguished"

        # 'Compare and contrast A and B' -> 'A and B are compared and contrasted'
        m_comp = re.match(r'(?i)^compare\s+and\s+contrast\s+(.*)', s)
        if m_comp:
            s = f"{m_comp.group(1).strip()} are compared and contrasted"

        # 'Explain why <clause>' -> '<clause>'
        s = re.sub(r'(?i)^(?:explain|describe|discuss|detail)\s+why\s+', '', s)
        # 'Explain how <clause>' -> '<clause>'
        s = re.sub(r'(?i)^(?:explain|describe|discuss|detail)\s+how\s+', '', s)
        # 'Explain that <clause>' -> '<clause>'
        s = re.sub(r'(?i)^(?:explain|describe|discuss|detail)\s+that\s+', '', s)
        # 'Explain the relationship between A and B' -> 'A and B are related concepts'
        m_rel = re.match(r'(?i)^(?:explain|describe|discuss)?\s*(?:the\s+)?relationship\s+between\s+(.*?)(?:\.|$)', s)
        if m_rel:
            s = f"{m_rel.group(1).strip()} are related concepts"

        # 'Explain the difference between A and B' -> 'A and B differ in scope and function'
        m_diff = re.match(r'(?i)^(?:explain|describe|discuss)?\s*(?:the\s+)?difference\s+between\s+(.*?)(?:\.|$)', s)
        if m_diff:
            s = f"{m_diff.group(1).strip()} differ in scope and function"

        # General imperative prefix strip
        s = re.sub(r'(?i)^(?:explain|describe|discuss|detail|state|outline|clarify|elaborate\s+on)\s+', '', s)
        s = re.sub(r'(?i)^(?:explains?|describes?|states?|discusses?)\s+(?:how|that)\s+', '', s)
        s = re.sub(r'(?i)^(?:defines?|definition\s+of)\s+', '', s)
        s = re.sub(r'(?i)^(?:identifies|identify|list|lists|name|names|provide|provides)\s+valid\s+', 'Valid ', s)
        s = re.sub(r'(?i)^(?:identifies|identify|list|lists|name|names|provide|provides)\s+(?:the\s+)?', 'The ', s)
        s = re.sub(r'(?i)^(?:apply|applies)\s+these\s+concepts\s+to\s+', 'Applied to ', s)
        s = re.sub(r'(?i)^(?:propose|proposes)\s+a\s+', 'A ', s)

        s = s.strip()

        # Transform noun-phrase definition prefix "X as a Y" -> "X is a Y"
        s = re.sub(r'(?i)^([A-Za-z0-9_() -]+?)\s+as\s+(an?|the)\s+', r'\1 is \2 ', s)

        # Resolve anaphoric demonstrative "these <noun>" if preceding sentence provides context
        if re.search(r'(?i)^these\s+(\w+)\b', s) and prev_text:
            m = re.search(r'(?i)\b\w+\b.*?\busing\s+(?:an?\s+)?([\w\s]+?)\s+(?:measures?|metrics?|functions?|methods?|techniques?|tools?|algorithms?)', prev_text)
            if m:
                mod = m.group(1).strip()
                s = re.sub(r'(?i)^these\s+(\w+)\b', f'{mod.capitalize()} \\1', s)
            else:
                s = re.sub(r'(?i)^these\s+', 'The ', s)

        # Clean consecutive punctuation artifacts: replace [;,]\s*([;,]) with \1,
        # strip trailing periods before semicolons (.\s*; -> ;), and collapse multiple periods \.{2,}
        s = re.sub(r'[;,]\s*([;,])', r'\1', s)
        s = re.sub(r'\.\s*;', ';', s)
        s = re.sub(r'\.{2,}', '.', s)
        s = s.strip()

        if s:
            s = s[0].upper() + s[1:]
            s = s.rstrip(' ;,')
            s = re.sub(r'[;,]\s*([;,])', r'\1', s)
            s = re.sub(r'\.\s*;', ';', s)
            s = re.sub(r'\.{2,}', '.', s)
            if not s.endswith('.'):
                s += '.'
        return s

    @classmethod
    def _format_missing_concepts(
        cls,
        missing_items: List[str],
        criterion_name: str = "",
        criterion_description: str = "",
        default_label: str = "Missing elements:"
    ) -> str:
        return LLMFeedbackService._format_missing_concepts(
            missing_items=missing_items,
            criterion_name=criterion_name,
            criterion_description=criterion_description,
            default_label=default_label
        )

    @classmethod
    def _split_atomic_prose_sentence(cls, sentence: str) -> List[str]:
        """
        Recursively splits long prose sentences (> 90 chars) into atomic clauses on
        contrastive and conjunctive finite-clause boundaries, keeping entity-bound
        linearized table propositions intact.
        """
        if not sentence or len(sentence) <= 90:
            return [sentence] if sentence else []
        if cls._extract_linearized_subject(sentence) is not None:
            return [sentence]

        finite_verb_pattern = re.compile(
            r'\b(?:is|are|was|were|has|have|had|do|does|did|can|could|will|would|may|might|must|should|'
            r'yield|result|require|preserve|allow|cause|operate|use|provide|parse|reduce|characterize|'
            r'define|generalize|denote|coincide|decide|simplify|overcome|restrict|combine|establish|'
            r'rely|model|estimate|smooth|predict|store|eliminate|represent|solve|annotate|restore|'
            r'forbid|impose|[a-z]{3,}(?:ed|es|s))\b',
            re.IGNORECASE
        )
        atomic_split_pattern = re.compile(
            r',\s+(?:whereas|while|but)\s+|,\s+which\s+|'
            r',\s+and\s+(?=[A-Za-z0-9\(\)\+\-]+\s+(?:'
            r'is|are|was|were|has|have|can|could|will|would|do|does|did|'
            r'yields?|results?|requires?|preserves?|allows?|causes?|operates?|'
            r'uses?|provides?|parses?|reduces?|characterizes?|defines?|generalizes?|'
            r'denotes?|coincides?|decides?|simplifies?|overcomes?|restricts?|combines?|'
            r'establishes?|relies?|models?|estimates?|smooths?|predicts?|stores?|'
            r'eliminates?|represents?|solves?|annotates?)\b)',
            re.IGNORECASE
        )

        for m in atomic_split_pattern.finditer(sentence):
            c1 = sentence[:m.start()].strip().rstrip('.,;')
            c2 = sentence[m.end():].strip().rstrip('.,;')
            if len(c1) >= 25 and len(c2) >= 25:
                if finite_verb_pattern.search(c1) and finite_verb_pattern.search(c2):
                    return cls._split_atomic_prose_sentence(c1) + cls._split_atomic_prose_sentence(c2)
        return [sentence]

    @classmethod
    def _extract_propositions(
        cls,
        criterion_description: str,
        model_answer: str = ""
    ) -> List[str]:
        """
        Extracts substantive, factual target propositions from the rubric criterion description.
        Filters administrative grading instructions and normalizes instructional language.
        Splits compound clauses on coordinating predicate verbs into atomic propositions.
        """
        criterion_description = TableLinearizer.linearize_markdown_tables(criterion_description or "")
        raw_sents = cls._split_sentences(criterion_description)

        # Atomic Clause Splitting for long prose sentences (> 90 chars)
        split_contrast_sents = []
        for s in raw_sents:
            split_contrast_sents.extend(cls._split_atomic_prose_sentence(s))

        substantive = [s for s in split_contrast_sents if not cls._is_administrative_sentence(s)]

        # Split compound clauses on coordinating predicate verbs or phrases (e.g. "...and recognizes it as...", "...and alternative to...")
        expanded_sents = []
        for s in substantive:
            m = re.search(
                r'(?i)\s+and\s+((?:(?:\ban?\s+)?alternative\s+to|as\s+an?\s+alternative|serves?\s+as|functions?\s+as|provides?|recognizes?|identifies?|explains?|describes?|states?|considers?)\b(?:\s+(?:it\s+as\s+|that\s+))?)',
                s
            )
            if m:
                connector = m.group(1).strip().lower()
                p1 = s[:m.start()].strip()
                p2 = s[m.end():].strip()
                if len(p1) > 5 and len(p2) > 5:
                    expanded_sents.append(p1)
                    if "alternative" in connector:
                        expanded_sents.append(f"It is an alternative to {p2}")
                    elif connector.startswith("serves"):
                        expanded_sents.append(f"It serves as {p2}")
                    elif connector.startswith("functions"):
                        expanded_sents.append(f"It functions as {p2}")
                    elif connector.startswith("provides"):
                        expanded_sents.append(f"It provides {p2}")
                    elif re.match(r'(?i)^(an?|the)\s+', p2):
                        expanded_sents.append(f"It is {p2}")
                    else:
                        expanded_sents.append(f"It {connector} {p2}")
                    continue
            expanded_sents.append(s)

        cleaned = []
        for i, s in enumerate(expanded_sents):
            prev = expanded_sents[i-1] if i > 0 else ""
            c = cls._clean_proposition(s, prev)
            if c and not cls._is_administrative_sentence(c) and len(c.strip()) > 6 and len(cls._extract_content_tokens(c)) > 0:
                cleaned.append(c)

        # If all sentences were filtered or empty, fall back to cleaned whole description
        if not cleaned:
            clean_whole = cls._clean_proposition(criterion_description)
            cleaned = [clean_whole] if clean_whole else [criterion_description]

        return cleaned

    @staticmethod
    def _extract_content_tokens(text: str) -> Set[str]:
        """
        Extracts substantive content tokens and root stems excluding grammatical stop words.
        Provides vocabulary-level grounding to prevent superficial topical embeddings from
        falsely awarding positive marks for absent requirements.
        """
        stop = {
            "this", "that", "with", "from", "have", "more", "also", "some", "such",
            "than", "they", "them", "their", "should", "could", "would", "must",
            "about", "which", "where", "when", "what", "into", "these", "other",
            "uses", "used", "using", "help", "helps", "well", "step", "steps",
            "answer", "student", "explain", "explains", "describe", "describes",
            "states", "identifies", "defined", "defines", "including", "includes",
            # Grammatical conjunctions, prepositions, copula, auxiliaries
            "and", "the", "are", "is", "was", "were", "been", "being", "not",
            "while", "why", "how", "can", "will", "may", "might", "shall",
            "leave", "leaves", "leaving", "left", "without", "between", "through",
            # Broad technical and generic domain stop words
            "system", "systems", "data", "information", "service", "services",
            "process", "processes", "approach", "approaches", "table", "tables",
            "record", "records", "application", "applications", "consequence",
            "consequences", "example", "examples", "portal", "key", "keys"
        }
        words = re.findall(r'[a-zA-Z]{3,}', text.lower())
        roots = set()
        for w in words:
            if w not in stop:
                roots.add(w)
                if w.endswith("ing") and len(w) > 5:
                    roots.add(w[:-3])
                elif w.endswith("ed") and len(w) > 4:
                    roots.add(w[:-2])
                elif w.endswith("es") and len(w) > 4:
                    roots.add(w[:-2])
                elif w.endswith("s") and len(w) > 4:
                    roots.add(w[:-1])
        return roots

    @classmethod
    def _extract_enumeration_items(cls, criterion_description: str) -> Tuple[List[str], bool]:
        """
        Extracts illustrative list items (e.g. from 'such as X, Y, Z' or 'applications in X, Y, Z') and checks if proportional grading applies.
        """
        m = re.search(r'(?i)\b(such as|including|e\.g\.?,?|for example|applications in|tasks such as|tasks in|examples in)\s+([^.]*)', criterion_description)
        if not m:
            return [], False

        raw_list = m.group(2)
        raw_items = re.split(r',|\bor\b|\band\b', raw_list)
        items = [re.sub(r'^\s*(such as|including|e\.g\.?|applications in)\s*', '', it).strip() for it in raw_items]
        items = [it for it in items if len(it) > 3]

        is_proportional = bool(items) and (len(items) >= 3 or bool(re.search(r'(?i)\b(proportionately|partial marks|number and relevance|list some|applications|examples|tasks)\b', criterion_description)))
        return items, is_proportional

    @classmethod
    def _evaluate_enumeration_coverage(cls, items: List[str], student_text: str) -> Tuple[float, List[str], List[str]]:
        """
        Evaluates how many enumerated items are mentioned in the student answer.
        Returns (coverage_ratio, matched_items, missing_items).
        """
        if not items:
            return 1.0, [], []

        chunks = [s.strip() for s in re.split(r'[,.]|\band\b', student_text) if len(s.strip()) > 3]
        if not chunks:
            return 0.0, [], items

        item_embs = ModelsLoader.encode_texts(items)
        chunk_embs = ModelsLoader.encode_texts(chunks)
        sim_matrix = cosine_similarity(item_embs, chunk_embs)

        matched = []
        missing = []

        for i, it in enumerate(items):
            best_sim = float(sim_matrix[i].max())
            it_lower = it.lower()
            text_lower = student_text.lower()

            # Exact or token match or high semantic embedding match
            if it_lower in text_lower or best_sim >= 0.65:
                matched.append(it)
            else:
                missing.append(it)

        # Benchmark: 3 items (or all items if total < 3) yields 100% full marks
        target_benchmark = min(3, len(items))
        ratio = min(1.0, len(matched) / target_benchmark) if target_benchmark > 0 else 1.0
        return ratio, matched, missing

    @classmethod
    def _fuzzy_similarity_multiplier(cls, sim: float, lower_bound: float = 0.35, upper_bound: float = 0.65) -> float:
        """Continuous fuzzy mapping of cosine similarity."""
        if sim >= upper_bound:
            return 1.0
        elif sim <= lower_bound:
            return 0.0
        else:
            return (sim - lower_bound) / (upper_bound - lower_bound)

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

    HEADER_NOUNS = {
        'type', 'name', 'mode', 'model', 'platform', 'method', 'tool', 'system',
        'format', 'formalism', 'framework', 'fragment', 'class', 'category', 'level',
        'phase', 'stage', 'layer', 'protocol', 'artifact', 'technique', 'algorithm',
        'metric', 'component', 'property', 'attribute', 'item', 'field', 'strategy',
        'pattern', 'concept', 'feature', 'element'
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

    @classmethod
    def _attribute_values_conflict(cls, prop_val: str, cand_val: str) -> bool:
        """
        Compares two normalized attribute values for a shared table column/attribute.
        Returns True if they exhibit polarity/antonym inversion, conflicting math/Big-O bounds,
        or < 0.35 lexical token similarity (without acronym/subset equivalence).
        """
        v1 = re.sub(r'\s+', ' ', cls._normalize_math_notation(prop_val or "").strip().lower()).rstrip('.;,')
        v2 = re.sub(r'\s+', ' ', cls._normalize_math_notation(cand_val or "").strip().lower()).rstrip('.;,')
        if not v1 or not v2 or v1 == v2:
            return False
        compact_prop = re.sub(r'[\s\*·×\{\}]+', '', v1)
        compact_cand = re.sub(r'[\s\*·×\{\}]+', '', v2)
        if compact_prop == compact_cand:
            return False

        # 1. Explicit boolean / negation polarity mismatch (e.g. "closed" vs "not closed", "yes" vs "no")
        neg1 = bool(cls.NEG_MARKER_PATTERN.search(v1))
        neg2 = bool(cls.NEG_MARKER_PATTERN.search(v2))
        if neg1 != neg2:
            return True
        if ({v1, v2} == {"yes", "no"}) or ({v1, v2} == {"true", "false"}):
            return True

        # 2. Mutually exclusive technical antonyms (e.g., "decidable" vs "undecidable")
        if cls._has_exclusive_antonym_conflict(v1, v2):
            return True

        # 3. Conflicting math / Big-O / complexity expressions (e.g., O(n) vs O(n^3))
        if cls._has_conflicting_math_expressions(v1, v2):
            return True

        # 4. Acronym / subset equivalence exclusion (e.g. "CNF" vs "Chomsky Normal Form", "O(n)" vs "Linear Time O(n)")
        words1 = [w for w in re.findall(r'[a-z0-9]+', v1) if w not in {"the", "a", "an", "of", "for", "and", "or"}]
        words2 = [w for w in re.findall(r'[a-z0-9]+', v2) if w not in {"the", "a", "an", "of", "for", "and", "or"}]
        if words1 and words2:
            short_w, long_w = (words1, words2) if len(words1) <= len(words2) else (words2, words1)
            if len(short_w) == 1 and len(long_w) >= 2:
                initials = "".join(w[0] for w in long_w)
                if short_w[0] == initials:
                    return False
            set1, set2 = set(words1), set(words2)
            # Only treat subset as equivalent if neither side has a negated/non- prefix mismatch
            non_neg_mismatch = (bool(re.search(r'(?i)\bnon-', v1)) == bool(re.search(r'(?i)\bnon-', v2)))
            if non_neg_mismatch and (set1 <= set2 or set2 <= set1):
                return False

        # 5. Token/character similarity check (< 0.35 -> conflict)
        t1 = set(re.findall(r'[a-z0-9\^\+\-\(\)]+', v1))
        t2 = set(re.findall(r'[a-z0-9\^\+\-\(\)]+', v2))
        if t1 and t2:
            tok_jaccard = len(t1 & t2) / len(t1 | t2)
            if tok_jaccard >= 0.35:
                return False
            # Also check stem-split tokens on hyphenated words for longer descriptive cells
            sub1 = {re.sub(r'(?:ing|ed|es|s)$', '', w) for w in words1 if len(w) >= 2}
            sub2 = {re.sub(r'(?:ing|ed|es|s)$', '', w) for w in words2 if len(w) >= 2}
            if sub1 and sub2:
                sub_jaccard = len(sub1 & sub2) / len(sub1 | sub2)
                if sub_jaccard >= 0.35:
                    return False
                # If both values are long descriptive phrases (>= 4 words), guard against NLI paraphrase
                if len(words1) >= 4 and len(words2) >= 4:
                    nli_val = cls._predict_nli_batch([(prop_val, cand_val)])[0]
                    if nli_val["entailment"] >= 0.45 and nli_val["contradiction"] < 0.35:
                        return False
            return True

        return False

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
                matched_count += 1
                v2 = cand_attrs[matched_k2]
                if cls._attribute_values_conflict(v1, v2):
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
    def _extract_criterion_excerpts(
        cls,
        student_text: str,
        criteria: List[Any]
    ) -> Dict[str, str]:
        """
        Dynamically segments student submission into criterion-specific excerpts based on
        proposition semantic affinity. Avoids cross-criterion bleed in feedback generation.
        """
        sentences = cls._split_sentences(student_text)
        if not sentences:
            return {c.name: "" for c in criteria}

        cand_embs = ModelsLoader.encode_texts(sentences)
        crit_sims = {}
        for crit in criteria:
            props = cls._extract_propositions(crit.description, None)
            if not props:
                props = [crit.description]
            prop_embs = ModelsLoader.encode_texts(props)
            sim_matrix = cosine_similarity(prop_embs, cand_embs)
            crit_sims[crit.name] = sim_matrix.max(axis=0)

        crit_names = [c.name for c in criteria]
        all_sims = np.array([crit_sims[name] for name in crit_names])
        best_crit_idx = all_sims.argmax(axis=0)

        criterion_sentences: Dict[str, List[str]] = {name: [] for name in crit_names}
        for s_idx, s in enumerate(sentences):
            b_idx = int(best_crit_idx[s_idx])
            assigned_name = crit_names[b_idx]
            best_sim = float(all_sims[b_idx, s_idx])
            if best_sim >= 0.30:
                criterion_sentences[assigned_name].append(s)
            for c_idx, c_name in enumerate(crit_names):
                if c_idx != b_idx:
                    c_sim = float(all_sims[c_idx, s_idx])
                    if c_sim >= 0.50 and c_sim >= best_sim - 0.08:
                        criterion_sentences[c_name].append(s)

        excerpts = {}
        for name in crit_names:
            sents = criterion_sentences[name]
            excerpts[name] = " ".join(sents) if sents else ""
        return excerpts

    @classmethod
    def _predict_nli_batch(
        cls,
        pairs: List[Tuple[str, str]],
        known_table_headers: Optional[Set[str]] = None,
        batch_size: int = 32
    ) -> List[Dict[str, float]]:
        """
        Batched and memoized NLI inference with pre-NLI structural and zero-overlap filtering:
        1. Checks in-memory NLI cache.
        2. Applies structural table-vs-prose isolation (mismatched c_subj/prop_subj).
        3. Applies zero content-token overlap + cosine similarity < 0.12 guard.
        4. Runs bounded batch DeBERTa NLI inference (batch_size=32) for remaining uncached pairs
           under torch.inference_mode().
        """
        if not pairs:
            return []

        # Collected locally so a bounded-cache eviction can never drop a result mid-call
        results: Dict[Tuple[str, str], Dict[str, float]] = {}
        no_overlap: List[Tuple[str, str]] = []
        for p, h in dict.fromkeys(pairs):
            cached = ModelsLoader._nli_cache.get((p, h))
            if cached is not None:
                results[(p, h)] = cached
                continue
            if not (cls._extract_content_tokens(p) & cls._extract_content_tokens(h)):
                no_overlap.append((p, h))

        # Zero content-token overlap + cosine similarity < 0.12 guard. All the texts are
        # embedded in one call instead of two single-text calls per pair.
        if no_overlap:
            texts = list(dict.fromkeys(t for pair in no_overlap for t in pair))
            emb_by_text = dict(zip(texts, ModelsLoader.encode_texts(texts)))
            for p, h in no_overlap:
                sim = float(cosine_similarity([emb_by_text[p]], [emb_by_text[h]])[0][0])
                if sim < 0.12:
                    neutral = {
                        "contradiction": 0.0,
                        "entailment": 0.0,
                        "neutral": 1.0
                    }
                    ModelsLoader._nli_cache[(p, h)] = neutral
                    results[(p, h)] = neutral

        uncached = [p for p in dict.fromkeys(pairs) if p not in results]
        if uncached:
            for pair, res in zip(uncached, ModelsLoader.predict_nli_batch(uncached, batch_size=batch_size)):
                results[pair] = res

        return [results[p] for p in pairs]

    # ------------------------------------------------------------------
    # Stages of evaluate_criterion (split out with unchanged logic)
    # ------------------------------------------------------------------

    @staticmethod
    def _empty_answer_result(
        criterion_name: str, criterion_description: str, max_marks: float, citations: List[EvidenceCitation]
    ) -> CriterionGradingResult:
        """Result for a blank answer: no marks, the criterion itself listed as missing."""
        res = CriterionGradingResult(
            criterion_name=criterion_name,
            max_marks=max_marks,
            awarded_marks=0.0,
            awarded_percentage=0.0,
            reason="No response provided by student.",
            feedback="No answer submitted. Expected concepts were not addressed.",
            contradictions_detected=[],
            missing_concepts=[criterion_description],
            present_concepts=[],
            uce_signals=None,
            supporting_citations=citations
        )
        return res

    @staticmethod
    def _build_candidate_windows(student_text: str, student_sentences: List[str]) -> List[str]:
        """
        Spans of the answer matched against expected propositions: each sentence, each
        pair of adjacent sentences, the first sentence paired with each of the next six,
        and (for answers up to 400 words) the whole answer.
        """
        candidate_windows = list(student_sentences)
        for i in range(len(student_sentences) - 1):
            candidate_windows.append(f"{student_sentences[i]} {student_sentences[i+1]}")
        if len(student_sentences) > 2:
            max_skip = min(len(student_sentences), 8)
            for i in range(2, max_skip):
                candidate_windows.append(f"{student_sentences[0]} {student_sentences[i]}")
        if len(student_text.split()) <= 400:
            candidate_windows.append(student_text)
        return candidate_windows

    @classmethod
    def _extract_model_answer_propositions(cls, model_answer: str) -> List[str]:
        """Substantive model-answer clauses (split on contrast words), used as auxiliary evidence."""
        model_propositions = []
        if model_answer and model_answer.strip():
            raw_model_sents = cls._split_sentences(model_answer)
            expanded_model_sents = []
            for ms in raw_model_sents:
                sub_parts = re.split(r'(?i)[;,]\s*(?:but|however|whereas|while|yet)\s+', ms)
                for sp in sub_parts:
                    if len(sp.strip()) > 8:
                        expanded_model_sents.append(sp.strip())
            for ms in expanded_model_sents:
                if not cls._is_administrative_sentence(ms) and len(ms.strip()) > 8:
                    clean_m = cls._clean_proposition(ms)
                    if clean_m:
                        model_propositions.append(clean_m)

        return model_propositions

    @staticmethod
    def _isolation_texts(
        criterion_name: str,
        target_propositions: List[str],
        all_criteria_descriptions: Optional[Dict[str, str]],
        all_assessment_props: Optional[List[str]],
    ) -> List[str]:
        """Other criteria and other assessment propositions, so evidence for them is not credited here."""
        isolation_texts = []
        if all_criteria_descriptions:
            for cname, cdesc in all_criteria_descriptions.items():
                if cname != criterion_name and cdesc and cdesc.strip():
                    isolation_texts.append(cdesc)
        target_prop_set = set(target_propositions) if target_propositions else set()
        if all_assessment_props:
            for other_p in all_assessment_props:
                if other_p and len(other_p.strip()) > 5 and other_p not in target_prop_set and other_p not in isolation_texts:
                    isolation_texts.append(other_p)

        return isolation_texts

    @staticmethod
    def _revoke_contradicted_model_aligned_props(
        *,
        model_aligned_only_props: Set[str],
        prop_max_rev_contra: Dict[str, Tuple[float, str]],
        demonstrated_props: Set[str],
        prop_mult_map: Dict[str, float],
        present_concepts: List[str],
        missing_concepts: List[str],
        contradictions_found: List[str],
    ) -> None:
        """
        Post-contradiction verification for auxiliary model-aligned propositions: a
        proposition demonstrated only through the model answer, but contradicted (named
        in contradictions_found, or reverse-NLI contradiction >= 0.70 with a student
        candidate), loses its credit, so swapped or contradicted rows never keep leaked
        credit. Updates the given collections in place.
        """
        for prop in list(model_aligned_only_props):
            is_in_contra = any(prop in msg for msg in contradictions_found)
            max_rev_c, rev_cand = prop_max_rev_contra.get(prop, (0.0, ""))
            has_high_rev_contra = (max_rev_c >= 0.70)
            if is_in_contra or has_high_rev_contra:
                demonstrated_props.discard(prop)
                prop_mult_map[prop] = 0.0
                if prop in present_concepts:
                    present_concepts.remove(prop)
                if prop not in missing_concepts:
                    missing_concepts.append(prop)
                if not is_in_contra and rev_cand:
                    contra_msg = f"Student stated '{rev_cand[:80]}...' which contradicts expected concept '{prop}'"
                    if contra_msg not in contradictions_found:
                        contradictions_found.append(contra_msg)


    class _CriterionScore(NamedTuple):
        semantic_coverage: float
        awarded_marks: float
        awarded_percentage: float
        reason: str
        present_concepts: List[str]
        missing_concepts: List[str]
        contradictions_found: List[str]
        feedback_target_props: List[str]

    @classmethod
    def _score_criterion(
        cls,
        *,
        criterion_name: str,
        criterion_description: str,
        max_marks: float,
        student_text: str,
        student_sentences: List[str],
        target_propositions: List[str],
        proposition_multipliers: List[float],
        prop_mult_map: Dict[str, float],
        enum_items: List[str],
        is_proportional: bool,
        present_concepts: List[str],
        missing_concepts: List[str],
        contradictions_found: List[str],
        matched_excerpt_windows: List[str],
    ) -> "GradingEngine._CriterionScore":
        """
        Turns per-proposition credit into marks: coverage (or enumeration coverage), the
        contradiction deduction, the full-mark rule and the reason text. Returns the final
        concept lists; matched_excerpt_windows is extended in place.
        """
        if target_propositions:
            proposition_multipliers = [prop_mult_map.get(p, 0.0) for p in target_propositions]

        # Base semantic coverage
        prop_coverage = sum(proposition_multipliers) / len(proposition_multipliers) if proposition_multipliers else 0.0

        # If criterion is an enumeration (e.g. applications), evaluate item coverage proportionately
        if enum_items and is_proportional:
            enum_ratio, matched_items, missing_items = cls._evaluate_enumeration_coverage(enum_items, student_text)
            semantic_coverage = enum_ratio
            # Strip full enumeration proposition from present and missing concepts to avoid leaking unrequired examples into LLM prompts
            present_concepts = [p for p in present_concepts if not any(it.lower() in p.lower() for it in enum_items[:2])]
            missing_concepts = [m for m in missing_concepts if not any(it.lower() in m.lower() for it in enum_items[:2])]
            if matched_items:
                present_concepts.append(f"Valid items identified: {', '.join(matched_items)}")
                for item in matched_items:
                    for s in student_sentences:
                        if item.lower() in s.lower():
                            matched_excerpt_windows.append(s)
            if missing_items and len(matched_items) < 4:
                missing_str = LLMFeedbackService._format_missing_concepts(
                    missing_items=missing_items[:3],
                    criterion_name=criterion_name,
                    criterion_description=criterion_description
                )
                missing_concepts.append(missing_str)
            feedback_target_props = [f"Identifies valid {criterion_name} tasks or applications (such as {', '.join(matched_items[:3] if matched_items else enum_items[:3])})"]
        else:
            semantic_coverage = prop_coverage
            feedback_target_props = target_propositions

        # Contradiction deduction if genuine conflicts occurred
        contra_penalty = 0.50 * len(contradictions_found)
        adjusted_coverage = max(0.0, semantic_coverage - contra_penalty)

        # Deterministic scoring bounded by criterion max
        if semantic_coverage >= 0.85 and not missing_concepts and not contradictions_found:
            awarded_marks = max_marks
        else:
            awarded_marks = round(max_marks * adjusted_coverage, 2)
        awarded_marks = max(0.0, min(max_marks, awarded_marks))
        awarded_percentage = round((awarded_marks / max_marks) * 100, 1) if max_marks > 0 else 0.0

        # Full-mark concept purging: if student earned full marks, clear all missing and contradiction lists
        if awarded_marks >= max_marks - 1e-4:
            awarded_marks = max_marks
            missing_concepts = []
            contradictions_found = []

        # Reason synthesis
        if contradictions_found:
            reason = f"Marks deducted due to contradictory statements against expected concepts."
        elif semantic_coverage >= 0.85:
            reason = f"Full or strong conceptual alignment with the rubric criteria."
        elif semantic_coverage >= 0.50:
            reason = f"Partial conceptual coverage; some expected details were omitted."
        else:
            reason = f"Insufficient conceptual coverage; missing primary expected details."

        return cls._CriterionScore(
            semantic_coverage=semantic_coverage,
            awarded_marks=awarded_marks,
            awarded_percentage=awarded_percentage,
            reason=reason,
            present_concepts=present_concepts,
            missing_concepts=missing_concepts,
            contradictions_found=contradictions_found,
            feedback_target_props=feedback_target_props,
        )

    @classmethod
    def _build_relevant_excerpt(
        cls,
        *,
        student_text: str,
        student_sentences: List[str],
        target_propositions: List[str],
        matched_excerpt_windows: List[str],
        cand_embs: np.ndarray,
    ) -> str:
        """The part of the answer that addressed this criterion (at most 200 words), for feedback."""
        relevant_excerpt = None
        if relevant_excerpt is None:
            if matched_excerpt_windows:
                seen_excerpts = set()
                unique_excerpts = []
                for ex in matched_excerpt_windows:
                    ex_clean = ex.strip()
                    if ex_clean and ex_clean not in seen_excerpts:
                        seen_excerpts.add(ex_clean)
                        unique_excerpts.append(ex_clean)
                combined = " ".join(unique_excerpts)
                combined_words = combined.split()
                if len(combined_words) > 200:
                    relevant_excerpt = " ".join(combined_words[:200])
                else:
                    relevant_excerpt = combined
            elif len(student_sentences) > 2 and target_propositions:
                matched_s_indices = set()
                sent_embs = cand_embs[:len(student_sentences)]
                for prop in target_propositions:
                    prop_emb = ModelsLoader.encode_texts([prop])[0]
                    sims = cosine_similarity([prop_emb], sent_embs)[0]
                    best_s_idx = int(sims.argmax())
                    if sims[best_s_idx] >= 0.30:
                        matched_s_indices.add(best_s_idx)
                if matched_s_indices:
                    matched_s = [student_sentences[i] for i in sorted(matched_s_indices)]
                    combined = " ".join(matched_s)
                    combined_words = combined.split()
                    if len(combined_words) > 200:
                        relevant_excerpt = " ".join(combined_words[:200])
                    else:
                        relevant_excerpt = combined
                else:
                    relevant_excerpt = ""
            else:
                student_words = student_text.split()
                if len(student_words) > 200:
                    relevant_excerpt = " ".join(student_words[:200])
                else:
                    relevant_excerpt = student_text

        return relevant_excerpt

    @classmethod
    def _criterion_feedback(
        cls,
        *,
        question: str,
        criterion_name: str,
        criterion_description: str,
        max_marks: float,
        awarded_marks: float,
        student_text: str,
        contradictions_found: List[str],
        missing_concepts: List[str],
        present_concepts: List[str],
        target_propositions: List[str],
        feedback_target_props: List[str],
        relevant_excerpt: Optional[str],
        citations: List[EvidenceCitation],
        all_criteria_descriptions: Optional[Dict[str, str]],
        feedback_mode: Optional[str],
        defer_llm_feedback: bool,
    ) -> Tuple[str, Dict[str, Any]]:
        """
        Feedback text and its statistics: deterministic for no-feedback mode, full marks
        and unaddressed criteria; a deterministic placeholder when LLM feedback is
        deferred to the batch call; otherwise the LLM, called now.
        """
        crit_fb_stats = {}
        is_hybrid_or_default = feedback_mode is None or feedback_mode.lower() == "hybrid"
        if feedback_mode == "none":
            feedback = ""
            crit_fb_stats = {
                "ollama_called": False,
                "duration_ms": 0.0,
                "mode": "none"
            }
        elif is_hybrid_or_default and awarded_marks >= max_marks - 1e-4:
            feedback = f"All expected concepts for '{criterion_name}' were accurately and comprehensively addressed."
            crit_fb_stats = {
                "ollama_called": False,
                "duration_ms": 0.0,
                "deterministic_reason": "full_marks"
            }
        elif is_hybrid_or_default and awarded_marks == 0.0 and not contradictions_found and (not relevant_excerpt or not present_concepts):
            is_sub_irrelevant = LLMFeedbackService._is_submission_irrelevant(
                student_text=student_text,
                question=question,
                all_criteria_descriptions=all_criteria_descriptions
            )
            if is_sub_irrelevant:
                feedback = f"The submitted response does not address the expected concepts for '{criterion_name}'."
            else:
                clean_m = LLMFeedbackService._clean_concept_list(missing_concepts, strip_examples=True)
                if not clean_m and target_propositions:
                    clean_m = LLMFeedbackService._clean_concept_list(target_propositions, strip_examples=True)
                if not clean_m:
                    clean_m = [LLMFeedbackService._humanize_concept_text(criterion_description, strip_examples=True)]
                missing_concepts_str = "; ".join(clean_m[:2])
                feedback = f"The response does not address '{criterion_name}'. Expected concepts to address: {missing_concepts_str}."
            crit_fb_stats = {
                "ollama_called": False,
                "duration_ms": 0.0,
                "deterministic_reason": "zero_marks_unaddressed"
            }
        elif defer_llm_feedback:
            # Generate deterministic fallback while deferred batch feedback is collected
            is_sub_irrelevant = LLMFeedbackService._is_submission_irrelevant(
                student_text=student_text,
                question=question,
                all_criteria_descriptions=all_criteria_descriptions
            )
            feedback = LLMFeedbackService._get_deterministic_fallback(
                awarded_marks=awarded_marks,
                max_marks=max_marks,
                clean_contradictions=contradictions_found,
                clean_missing=missing_concepts,
                clean_present=present_concepts,
                criterion_name=criterion_name,
                is_submission_irrelevant=is_sub_irrelevant
            )
            crit_fb_stats = {
                "ollama_called": False,
                "duration_ms": 0.0,
                "needs_llm_feedback": True
            }
        else:
            feedback = LLMFeedbackService.generate_criterion_feedback(
                question=question,
                criterion_name=criterion_name,
                criterion_description=criterion_description,
                awarded_marks=awarded_marks,
                max_marks=max_marks,
                student_text=student_text,
                contradictions=contradictions_found,
                missing_concepts=missing_concepts,
                present_concepts=present_concepts,
                citations=citations,
                target_propositions=feedback_target_props,
                relevant_excerpt=relevant_excerpt,
                all_criteria_descriptions=all_criteria_descriptions,
                feedback_mode=feedback_mode,
                feedback_stats=crit_fb_stats
            )
        return feedback, crit_fb_stats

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

    @classmethod
    def _collect_forward_nli_pairs(
        cls,
        *,
        target_propositions: List[str],
        target_prop_embs: Optional[np.ndarray],
        model_propositions: List[str],
        model_prop_emb_map: Dict[str, np.ndarray],
        candidate_windows: List[str],
        cand_embs: np.ndarray,
        student_sentences: List[str],
        num_sentences: int,
        student_tokens: Set[str],
        q_tokens: Set[str],
        isolation_texts: List[str],
        isolation_embs: Optional[np.ndarray],
        known_table_headers: Set[str],
        criterion_name: str,
        criterion_description: str,
        all_criteria_descriptions: Optional[Dict[str, str]],
    ) -> Tuple[List[Dict[str, Any]], List[Tuple[str, str]]]:
        """
        For each target proposition: its best-matching answer spans, aligned model-answer
        propositions, the sentences worth checking for contradiction, and so on (one
        "meta" dict per proposition, in order). Also returns every forward
        (answer span, proposition) pair to score with NLI, so that is one batch call.
        """
        fwd_pairs_to_batch: List[Tuple[str, str]] = []
        prop_precomputed: List[Dict[str, Any]] = []

        for prop_idx, prop in enumerate(target_propositions):
            prop_subj = cls._extract_linearized_subject(prop, known_table_headers)
            prop_emb = target_prop_embs[prop_idx] if target_prop_embs is not None else ModelsLoader.encode_texts([prop])[0]
            sims = cosine_similarity([prop_emb], cand_embs)[0]
            best_idx = int(sims.argmax())
            best_sim = float(sims[best_idx])
            best_cand = candidate_windows[best_idx]

            # Intra-Criterion sibling propositions
            sibling_prop_indices = [j for j in range(len(target_propositions)) if j != prop_idx]
            sibling_prop_embs = target_prop_embs[sibling_prop_indices] if (target_prop_embs is not None and sibling_prop_indices) else None
            sibling_props = [target_propositions[j] for j in sibling_prop_indices]

            if isolation_embs is not None and len(isolation_texts) > 0:
                active_indices = [idx for idx, t in enumerate(isolation_texts) if t != prop]
                prop_other_embs = isolation_embs[active_indices] if active_indices else None
            else:
                prop_other_embs = None

            prop_tokens = cls._extract_content_tokens(prop)
            distinctive_prop_tokens = prop_tokens - q_tokens

            # Grounding against teacher's model answer
            aligned_model_props = []
            dist_prop_toks = prop_tokens - q_tokens
            for mp in model_propositions:
                # Structural table-vs-prose isolation check between prop and model proposition
                mp_subj = cls._extract_linearized_subject(mp, known_table_headers)
                if prop_subj is not None and mp_subj is not None:
                    if prop_subj[1].lower() != mp_subj[1].lower():
                        continue
                elif prop_subj is not None and mp_subj is None:
                    if prop_subj[1].lower() not in mp.lower():
                        continue
                elif prop_subj is None and mp_subj is not None:
                    if mp_subj[1].lower() not in prop.lower():
                        continue

                mp_emb = model_prop_emb_map.get(mp) if mp in model_prop_emb_map else ModelsLoader.encode_texts([mp])[0]
                mp_sim = float(cosine_similarity([prop_emb], [mp_emb])[0][0])
                mp_tokens = cls._extract_content_tokens(mp)
                if mp_sim >= 0.50 or (mp_sim >= 0.35 and bool(dist_prop_toks & mp_tokens)):
                    aligned_model_props.append((mp, mp_sim, mp_tokens))

            if aligned_model_props:
                aligned_model_props = sorted(aligned_model_props, key=lambda x: x[1], reverse=True)[:10]

            if aligned_model_props:
                aux_model_tokens = set().union(*(tokens for _, _, tokens in aligned_model_props)) - q_tokens
                augmented_distinctive_tokens = distinctive_prop_tokens | aux_model_tokens
            else:
                augmented_distinctive_tokens = distinctive_prop_tokens

            distinctive_overlap = augmented_distinctive_tokens & student_tokens
            distinctive_ratio = len(distinctive_overlap) / len(augmented_distinctive_tokens) if augmented_distinctive_tokens else 1.0

            # Candidate indices for prop: include top matching windows plus adjacent 2-sentence sliding windows
            candidate_indices = []
            for i, cand_w in enumerate(candidate_windows):
                if i == best_idx or sims[i] >= 0.25 or cls._is_conceptually_related(cand_w, prop, float(sims[i]), augmented_distinctive_tokens, prop_tokens):
                    candidate_indices.append(i)
            candidate_indices = sorted(candidate_indices, key=lambda idx: sims[idx], reverse=True)[:14]
            if best_idx not in candidate_indices and best_idx < len(candidate_windows):
                candidate_indices.insert(0, best_idx)

            # Ensure adjacent 2-sentence sliding windows (sent[i] + sent[i+1]) always run during forward entailment
            adj_start = num_sentences
            adj_end = min(len(candidate_windows), num_sentences + max(0, num_sentences - 1))
            adj_indices = sorted(range(adj_start, adj_end), key=lambda idx: sims[idx], reverse=True)[:5]
            for adj_i in adj_indices:
                if adj_i not in candidate_indices:
                    candidate_indices.append(adj_i)

            for i in candidate_indices:
                fwd_pairs_to_batch.append((candidate_windows[i], prop))

            # Non-adjacent Top-2 Sentence Synthesis for multi-paragraph prose/entity coverage
            synth_cand: Optional[str] = None
            synth_sim: float = 0.0
            if num_sentences >= 3:
                eligible_s_indices = []
                for s_i in range(num_sentences):
                    s_sim_val = float(sims[s_i])
                    if s_sim_val < 0.30:
                        continue
                    if prop_subj is not None:
                        s_subj_i = cls._extract_linearized_subject(student_sentences[s_i], known_table_headers)
                        if s_subj_i is not None and s_subj_i[1].strip().lower() != prop_subj[1].strip().lower():
                            continue
                    eligible_s_indices.append((s_i, s_sim_val))
                eligible_s_indices.sort(key=lambda x: x[1], reverse=True)
                if len(eligible_s_indices) >= 2:
                    idx1 = eligible_s_indices[0][0]
                    idx2 = next((idx for idx, _ in eligible_s_indices[1:] if abs(idx - idx1) > 1), None)
                    if idx2 is not None:
                        lo, hi = min(idx1, idx2), max(idx1, idx2)
                        synth_cand = f"{student_sentences[lo]} {student_sentences[hi]}"
                        synth_emb = ModelsLoader.encode_texts([synth_cand])[0]
                        synth_sim = float(cosine_similarity([prop_emb], [synth_emb])[0][0])
                        fwd_pairs_to_batch.append((synth_cand, prop))

            # Model props candidate indices
            mp_indices_dict = {}
            if aligned_model_props:
                for mp, _, _ in aligned_model_props:
                    mp_emb = model_prop_emb_map.get(mp) if mp in model_prop_emb_map else ModelsLoader.encode_texts([mp])[0]
                    mp_sims = cosine_similarity([mp_emb], cand_embs)[0]
                    mp_best_idx = int(mp_sims.argmax())
                    mp_indices = [
                        i for i in range(len(candidate_windows))
                        if i == mp_best_idx or mp_sims[i] >= 0.25
                    ]
                    mp_indices = sorted(mp_indices, key=lambda idx: mp_sims[idx], reverse=True)[:10]
                    if mp_best_idx not in mp_indices and mp_best_idx < len(candidate_windows):
                        mp_indices.insert(0, mp_best_idx)
                    mp_indices_dict[mp] = mp_indices
                    for i in mp_indices:
                        fwd_pairs_to_batch.append((candidate_windows[i], mp))
                        fwd_pairs_to_batch.append((candidate_windows[i], prop))
                    if synth_cand is not None:
                        fwd_pairs_to_batch.append((synth_cand, mp))

            neg_regex = r'(?i)\b(never|not|no|neither|nor|cannot|can\'t|won\'t|doesn\'t|don\'t|discards?|avoids?|rejects?|fails?|false|incorrect|incompatible|inefficient|unnecessary|unneeded|pointless|interchangeable|same\s+thing)\b'
            # Contradiction candidates (evaluated only on atomic individual sentences)
            contra_candidates: List[Tuple[int, str]] = []
            for s_idx in range(num_sentences):
                s_text = student_sentences[s_idx]
                s_sim = float(sims[s_idx]) if s_idx < len(sims) else None
                if s_sim is None:
                    continue
                s_tokens = cls._extract_content_tokens(s_text)
                has_prop_overlap = bool(s_tokens & (prop_tokens | distinctive_prop_tokens))
                if not ((s_sim >= 0.45) or (s_sim >= 0.28 and has_prop_overlap)):
                    continue
                if not has_prop_overlap and s_sim < 0.55:
                    continue

                # Rule 2A: Never evaluate contradiction if candidate is not conceptually grounded in proposition
                if not cls._is_conceptually_related(s_text, prop, s_sim, distinctive_prop_tokens, prop_tokens):
                    continue

                # Symmetric Table-vs-Prose Contradiction Isolation Guard
                s_subj = cls._extract_linearized_subject(s_text, known_table_headers)
                if prop_subj is not None:
                    # Case B: Rubric proposition is a linearized table row or entity specification
                    if s_subj is not None:
                        if s_subj[1].lower() != prop_subj[1].lower():
                            continue
                    else:
                        if prop_subj[1].lower() not in s_text.lower():
                            continue
                else:
                    # Case A: Rubric proposition is prose (prop_subj is None)
                    if s_subj is not None:
                        # Candidate is a linearized table row or entity specification.
                        # Skip contradiction unless prop explicitly mentions the table row's subject entity
                        if s_subj[1].lower() not in prop.lower():
                            continue

                s_emb = cand_embs[s_idx] if s_idx < len(cand_embs) else ModelsLoader.encode_texts([s_text])[0]

                # Intra-Criterion Cross-Proposition Affinity Guard (Rule 2B):
                # If candidate is more similar to a sibling proposition within the same criterion,
                # skip if candidate has no exclusive lexical overlap with this proposition and is more similar to the sibling
                if sibling_prop_embs is not None and len(sibling_prop_embs) > 0:
                    other_prop_sims = cosine_similarity([s_emb], sibling_prop_embs)[0]
                    if len(other_prop_sims) > 0:
                        max_sib_sim = float(other_prop_sims.max())
                        sib_tokens = set().union(*(cls._extract_content_tokens(sib) for sib in sibling_props)) if sibling_props else set()
                        exclusive_dist_prop_toks = (distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens) - sib_tokens
                        has_exclusive_dist_overlap = bool(s_tokens & exclusive_dist_prop_toks) if exclusive_dist_prop_toks else has_prop_overlap
                        sib_dist_tokens = sib_tokens - q_tokens - prop_tokens
                        has_sib_exclusive_overlap = bool(s_tokens & sib_dist_tokens) if sib_dist_tokens else False
                        if not has_exclusive_dist_overlap and (max_sib_sim > s_sim or has_sib_exclusive_overlap):
                            continue
                        if not has_prop_overlap and max_sib_sim > s_sim + 0.08:
                            continue

                # Cross-criterion isolation
                if not bool(re.search(neg_regex, s_text)) and all_criteria_descriptions:
                    has_other_crit_exclusive = False
                    current_crit_toks = cls._extract_content_tokens(criterion_description)
                    for other_cname, other_cdesc in all_criteria_descriptions.items():
                        if other_cname != criterion_name and other_cdesc and other_cdesc.strip():
                            other_crit_toks = cls._extract_content_tokens(other_cdesc)
                            exclusive_toks = other_crit_toks - current_crit_toks
                            if len(s_tokens & exclusive_toks) >= 1:
                                dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
                                overlap = s_tokens & dist_prop_toks
                                base_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in overlap}
                                if len(base_overlap) < 2:
                                    has_other_crit_exclusive = True
                                    break
                    if has_other_crit_exclusive:
                        continue

                if prop_other_embs is not None and len(prop_other_embs) > 0:
                    other_sims = cosine_similarity([s_emb], prop_other_embs)[0]
                    if len(other_sims) > 0 and not has_prop_overlap and float(other_sims.max()) >= s_sim:
                        continue

                contra_candidates.append((s_idx, s_text))

            seen_cands = set()
            unique_contra_candidates = []
            for c_idx, c_text in contra_candidates:
                if c_text not in seen_cands:
                    seen_cands.add(c_text)
                    unique_contra_candidates.append((c_idx, c_text))
            unique_contra_candidates = unique_contra_candidates[:10]

            contrast_clauses = [cl.strip() for cl in re.split(r'(?i)\b(?:whereas|while|unlike|but)\b', prop) if len(cl.strip()) > 8]
            for _, c_text in unique_contra_candidates:
                fwd_pairs_to_batch.append((c_text, prop))
                if len(contrast_clauses) >= 2:
                    for cl in contrast_clauses:
                        fwd_pairs_to_batch.append((c_text, cl))

            prop_precomputed.append({
                "prop": prop,
                "prop_emb": prop_emb,
                "sims": sims,
                "best_idx": best_idx,
                "best_sim": best_sim,
                "best_cand": best_cand,
                "synth_cand": synth_cand,
                "synth_sim": synth_sim,
                "prop_tokens": prop_tokens,
                "distinctive_prop_tokens": distinctive_prop_tokens,
                "aligned_model_props": aligned_model_props,
                "augmented_distinctive_tokens": augmented_distinctive_tokens,
                "distinctive_overlap": distinctive_overlap,
                "distinctive_ratio": distinctive_ratio,
                "candidate_indices": candidate_indices,
                "mp_indices_dict": mp_indices_dict,
                "unique_contra_candidates": unique_contra_candidates,
                "prop_other_embs": prop_other_embs,
                "sibling_prop_embs": sibling_prop_embs,
                "sibling_props": sibling_props,
                "prop_subj": prop_subj
            })

        return prop_precomputed, fwd_pairs_to_batch

    @classmethod
    def _collect_reverse_nli_pairs(
        cls,
        *,
        prop_precomputed: List[Dict[str, Any]],
        candidate_windows: List[str],
        student_sentences: List[str],
        num_sentences: int,
        q_tokens: Set[str],
        known_table_headers: Set[str],
        is_proportional: bool,
    ) -> List[Tuple[str, str]]:
        """
        After the forward NLI batch: every reverse (proposition, answer span) pair to
        score with NLI, as one batch. Reads forward results from the NLI cache and
        records "has_table_attr_conflict" in each proposition's meta dict.
        """
        rev_pairs_to_batch: List[Tuple[str, str]] = []
        for meta in prop_precomputed:
            prop = meta["prop"]
            prop_subj = meta.get("prop_subj")
            candidate_indices = meta["candidate_indices"]
            sims = meta["sims"]
            best_cand = meta["best_cand"]
            best_sim = meta["best_sim"]
            synth_cand = meta.get("synth_cand")
            synth_sim = meta.get("synth_sim", 0.0)
            augmented_distinctive_tokens = meta["augmented_distinctive_tokens"]
            distinctive_prop_tokens = meta["distinctive_prop_tokens"]
            prop_tokens = meta["prop_tokens"]
            aligned_model_props = meta["aligned_model_props"]
            mp_indices_dict = meta["mp_indices_dict"]
            sibling_props = meta.get("sibling_props", [])

            best_ent_cand = best_cand
            best_ent_sim = best_sim
            best_fwd_ent = 0.0
            cand_prop_nli = {}
            for cand_i in candidate_indices:
                cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
                if prop_subj is not None and cand_subj is not None and prop_subj[1].lower() != cand_subj[1].lower():
                    if prop_subj[1].lower() not in candidate_windows[cand_i].lower():
                        continue
                r = ModelsLoader._nli_cache.get((candidate_windows[cand_i], prop))
                if r:
                    cand_prop_nli[cand_i] = r
                    c_contra = r["contradiction"]
                    c_ent = r["entailment"]
                    is_invalid_ent = (c_ent < 0.40) and ((c_contra >= 0.70 and c_contra > c_ent) or (c_contra >= 0.60 and c_contra > c_ent and c_ent < 0.30))
                    if not is_invalid_ent:
                        if c_ent > best_fwd_ent:
                            best_fwd_ent = c_ent
                            best_ent_cand = candidate_windows[cand_i]
                            best_ent_sim = float(sims[cand_i])

            if synth_cand is not None:
                r_synth = ModelsLoader._nli_cache.get((synth_cand, prop))
                if r_synth:
                    sc_contra = r_synth["contradiction"]
                    sc_ent = r_synth["entailment"]
                    sc_invalid = (sc_ent < 0.40) and ((sc_contra >= 0.70 and sc_contra > sc_ent) or (sc_contra >= 0.60 and sc_contra > sc_ent and sc_ent < 0.30))
                    if not sc_invalid and sc_ent > best_fwd_ent:
                        best_fwd_ent = sc_ent
                        best_ent_cand = synth_cand
                        best_ent_sim = synth_sim

            # Precompute structured table attribute conflict flag for aligned_model_props gating
            # Evaluated strictly on single atomic sentences with exact entity equality
            has_table_attr_conflict = False
            if prop_subj is not None:
                entity_lower = prop_subj[1].strip().lower()
                for s_text in student_sentences:
                    s_subj_chk = cls._extract_linearized_subject(s_text, known_table_headers)
                    if s_subj_chk is not None and s_subj_chk[1].strip().lower() == entity_lower:
                        if cls._find_table_attr_conflicts(prop, s_text, known_table_headers):
                            has_table_attr_conflict = True
                            break
            meta["has_table_attr_conflict"] = has_table_attr_conflict

            if aligned_model_props:
                has_prop_contra = has_table_attr_conflict
                if not has_prop_contra:
                    for cand_i in candidate_indices:
                        cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
                        is_match = False
                        if prop_subj is not None:
                            p_ent_norm = prop_subj[1].strip().lower()
                            if cand_i < num_sentences:
                                is_match = (cand_subj is not None and cand_subj[1].strip().lower() == p_ent_norm)
                            else:
                                is_match = any(
                                    (seg_s is not None and seg_s[1].strip().lower() == p_ent_norm)
                                    for seg_s in (
                                        cls._extract_linearized_subject(seg, known_table_headers)
                                        for seg in cls._split_sentences(candidate_windows[cand_i])
                                    )
                                )
                        else:
                            cand_tokens = cls._extract_content_tokens(candidate_windows[cand_i])
                            if len(cand_tokens & (prop_tokens - q_tokens)) >= 2:
                                is_match = True
                        if is_match:
                            r = cand_prop_nli.get(cand_i) or ModelsLoader._nli_cache.get((candidate_windows[cand_i], prop))
                            if r and r["contradiction"] >= 0.45:
                                is_paraphrase_ok = (
                                    prop_subj is None
                                    and cand_subj is None
                                    and cls._is_same_polarity_paraphrase(
                                        candidate_windows[cand_i], prop, float(sims[cand_i]),
                                        cls._extract_content_tokens(candidate_windows[cand_i]),
                                        prop_tokens, distinctive_prop_tokens
                                    )
                                )
                                if not is_paraphrase_ok:
                                    has_prop_contra = True
                                    break
                if not has_prop_contra:
                    for c_idx_u, c_text in meta["unique_contra_candidates"]:
                        c_subj = cls._extract_linearized_subject(c_text, known_table_headers)
                        is_match = False
                        if prop_subj is not None:
                            is_match = (c_subj is not None and c_subj[1].strip().lower() == prop_subj[1].strip().lower())
                        else:
                            c_tokens = cls._extract_content_tokens(c_text)
                            if len(c_tokens & (prop_tokens - q_tokens)) >= 2:
                                is_match = True
                        if is_match:
                            r = ModelsLoader._nli_cache.get((c_text, prop))
                            if r and r["contradiction"] >= 0.45:
                                c_sim_u = float(sims[c_idx_u]) if c_idx_u < len(sims) else None
                                is_paraphrase_ok = (
                                    prop_subj is None
                                    and c_subj is None
                                    and cls._is_same_polarity_paraphrase(
                                        c_text, prop, c_sim_u,
                                        cls._extract_content_tokens(c_text),
                                        prop_tokens, distinctive_prop_tokens
                                    )
                                )
                                if not is_paraphrase_ok:
                                    has_prop_contra = True
                                    break

                if not has_prop_contra:
                    for mp, _, _ in aligned_model_props:
                        mp_indices = mp_indices_dict.get(mp, [])
                        for cand_i in mp_indices:
                            cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
                            if prop_subj is not None and cand_subj is not None and prop_subj[1].lower() != cand_subj[1].lower():
                                if prop_subj[1].lower() not in candidate_windows[cand_i].lower():
                                    continue
                            r = ModelsLoader._nli_cache.get((candidate_windows[cand_i], mp))
                            if r:
                                c_contra = r["contradiction"]
                                c_ent = r["entailment"]
                                is_invalid_ent = (c_ent < 0.40) and ((c_contra >= 0.70 and c_contra > c_ent) or (c_contra >= 0.60 and c_contra > c_ent and c_ent < 0.30))
                                direct_r = cand_prop_nli.get(cand_i) or ModelsLoader._nli_cache.get((candidate_windows[cand_i], prop))
                                is_direct_prop_contra = bool(
                                    direct_r and (
                                        (direct_r["contradiction"] >= 0.35 and direct_r["contradiction"] > direct_r["entailment"])
                                        or (direct_r["contradiction"] > direct_r["entailment"] and direct_r["entailment"] < 0.20)
                                    )
                                )
                                if not is_invalid_ent and not is_direct_prop_contra:
                                    cand_to_prop_sim = float(sims[cand_i])
                                    if cand_to_prop_sim >= 0.35 or cls._is_conceptually_related(candidate_windows[cand_i], prop, cand_to_prop_sim, augmented_distinctive_tokens, prop_tokens):
                                        if c_ent > best_fwd_ent:
                                            best_fwd_ent = c_ent
                                            best_ent_cand = candidate_windows[cand_i]
                                            best_ent_sim = cand_to_prop_sim
                        if synth_cand is not None:
                            r_sm = ModelsLoader._nli_cache.get((synth_cand, mp))
                            if r_sm:
                                sc_contra = r_sm["contradiction"]
                                sc_ent = r_sm["entailment"]
                                is_invalid_ent = (sc_ent < 0.40) and ((sc_contra >= 0.70 and sc_contra > sc_ent) or (sc_contra >= 0.60 and sc_contra > sc_ent and sc_ent < 0.30))
                                direct_sr = ModelsLoader._nli_cache.get((synth_cand, prop))
                                is_direct_prop_contra = bool(
                                    direct_sr and (
                                        (direct_sr["contradiction"] >= 0.35 and direct_sr["contradiction"] > direct_sr["entailment"])
                                        or (direct_sr["contradiction"] > direct_sr["entailment"] and direct_sr["entailment"] < 0.20)
                                    )
                                )
                                if not is_invalid_ent and not is_direct_prop_contra:
                                    if synth_sim >= 0.35 or cls._is_conceptually_related(synth_cand, prop, synth_sim, augmented_distinctive_tokens, prop_tokens):
                                        if sc_ent > best_fwd_ent:
                                            best_fwd_ent = sc_ent
                                            best_ent_cand = synth_cand
                                            best_ent_sim = synth_sim

            ent_score = best_fwd_ent

            if not is_proportional and ent_score < 0.65:
                rev_indices = [i for i, cand_w in enumerate(candidate_windows) if sims[i] >= 0.50]
                rev_indices = sorted(rev_indices, key=lambda idx: sims[idx], reverse=True)[:5]
                for i in rev_indices:
                    rev_pairs_to_batch.append((prop, candidate_windows[i]))
                if synth_cand is not None and synth_sim >= 0.50:
                    rev_pairs_to_batch.append((prop, synth_cand))

            is_concept_grounded = bool(
                (best_ent_cand and cls._is_conceptually_related(best_ent_cand, prop, best_ent_sim, augmented_distinctive_tokens, prop_tokens))
                or (best_cand and cls._is_conceptually_related(best_cand, prop, best_sim, augmented_distinctive_tokens, prop_tokens))
                or (best_sim >= 0.68)
                or (best_sim >= 0.45 and meta["distinctive_ratio"] >= 0.40 and bool(meta["distinctive_overlap"]))
            )

            if is_concept_grounded and (ent_score >= 0.55 or best_fwd_ent >= 0.65):
                verify_cand = best_ent_cand or best_cand
                if verify_cand:
                    rev_pairs_to_batch.append((prop, verify_cand))

            for _, c_text in meta["unique_contra_candidates"]:
                rev_pairs_to_batch.append((prop, c_text))

            if sibling_props:
                for _, c_text in meta["unique_contra_candidates"]:
                    c_tokens = cls._extract_content_tokens(c_text)
                    for sp in sibling_props:
                        sp_toks = cls._extract_content_tokens(sp)
                        if c_tokens & sp_toks:
                            rev_pairs_to_batch.append((sp, c_text))

        return rev_pairs_to_batch

    @classmethod
    def _evaluate_proposition(
        cls,
        *,
        meta,
        all_criteria_descriptions,
        cand_embs,
        candidate_windows,
        cite_snippets,
        cite_tokens,
        contradictions_found,
        criterion_description,
        criterion_name,
        demonstrated_props,
        enum_items,
        is_proportional,
        known_table_headers,
        matched_excerpt_windows,
        missing_concepts,
        model_aligned_only_props,
        num_sentences,
        precomputed_cite_embs,
        present_concepts,
        prop_max_rev_contra,
        prop_mult_map,
        proposition_multipliers,
        q_tokens,
        student_sentences,
        student_text,
    ) -> None:
        """
        Checks one expected proposition against the answer: candidate entailment, the
        auxiliary model-answer and reverse entailment checks, contradiction checks,
        deterministic scoring and citation evidence. Records the outcome in the given
        collections (demonstrated, present, missing and contradicted concepts, credit
        multipliers, matched excerpt windows), which are updated in place.
        """
        prop = meta["prop"]
        prop_subj = meta.get("prop_subj")
        prop_emb = meta["prop_emb"]
        sims = meta["sims"]
        best_idx = meta["best_idx"]
        best_sim = meta["best_sim"]
        best_cand = meta["best_cand"]
        synth_cand = meta.get("synth_cand")
        synth_sim = meta.get("synth_sim", 0.0)
        has_table_attr_conflict = meta.get("has_table_attr_conflict", False)
        prop_other_embs = meta["prop_other_embs"]
        sibling_prop_embs = meta.get("sibling_prop_embs")
        sibling_props = meta.get("sibling_props", [])
        prop_tokens = meta["prop_tokens"]
        distinctive_prop_tokens = meta["distinctive_prop_tokens"]
        aligned_model_props = meta["aligned_model_props"]
        augmented_distinctive_tokens = meta["augmented_distinctive_tokens"]
        distinctive_overlap = meta["distinctive_overlap"]
        distinctive_ratio = meta["distinctive_ratio"]
        candidate_indices = meta["candidate_indices"]
        mp_indices_dict = meta["mp_indices_dict"]
        unique_contra_candidates = meta["unique_contra_candidates"]

        (
            best_direct_fwd_ent,
            best_ent_cand,
            best_ent_cand_idx,
            best_ent_sim,
            best_fwd_ent,
            cand_prop_nli,
        ) = cls._forward_entailment(
            best_cand=best_cand,
            best_idx=best_idx,
            best_sim=best_sim,
            candidate_indices=candidate_indices,
            candidate_windows=candidate_windows,
            known_table_headers=known_table_headers,
            prop=prop,
            prop_subj=prop_subj,
            sims=sims,
            synth_cand=synth_cand,
            synth_sim=synth_sim,
        )

        (
            best_ent_cand,
            best_ent_cand_idx,
            best_ent_sim,
            best_fwd_ent,
        ) = cls._model_answer_entailment(
            aligned_model_props=aligned_model_props,
            augmented_distinctive_tokens=augmented_distinctive_tokens,
            best_direct_fwd_ent=best_direct_fwd_ent,
            best_ent_cand=best_ent_cand,
            best_ent_cand_idx=best_ent_cand_idx,
            best_ent_sim=best_ent_sim,
            best_fwd_ent=best_fwd_ent,
            cand_prop_nli=cand_prop_nli,
            candidate_indices=candidate_indices,
            candidate_windows=candidate_windows,
            contradictions_found=contradictions_found,
            distinctive_prop_tokens=distinctive_prop_tokens,
            has_table_attr_conflict=has_table_attr_conflict,
            known_table_headers=known_table_headers,
            model_aligned_only_props=model_aligned_only_props,
            mp_indices_dict=mp_indices_dict,
            num_sentences=num_sentences,
            prop=prop,
            prop_subj=prop_subj,
            prop_tokens=prop_tokens,
            q_tokens=q_tokens,
            sims=sims,
            synth_cand=synth_cand,
            synth_sim=synth_sim,
            unique_contra_candidates=unique_contra_candidates,
        )

        ent_score = best_fwd_ent

        (
            best_ent_cand,
            best_ent_sim,
            ent_score,
        ) = cls._reverse_entailment(
            best_ent_cand=best_ent_cand,
            best_ent_sim=best_ent_sim,
            cand_prop_nli=cand_prop_nli,
            candidate_windows=candidate_windows,
            ent_score=ent_score,
            is_proportional=is_proportional,
            known_table_headers=known_table_headers,
            prop=prop,
            sims=sims,
            synth_cand=synth_cand,
            synth_sim=synth_sim,
        )

        # 3. Deterministic proposition scoring: concepts require genuine semantic entailment
        # High-entailment credit is ONLY awarded if conceptually grounded
        is_concept_grounded = bool(
            (best_ent_cand and cls._is_conceptually_related(best_ent_cand, prop, best_ent_sim, augmented_distinctive_tokens, prop_tokens))
            or (best_cand and cls._is_conceptually_related(best_cand, prop, best_sim, augmented_distinctive_tokens, prop_tokens))
            or (best_sim >= 0.68)
            or (best_sim >= 0.45 and distinctive_ratio >= 0.40 and bool(distinctive_overlap))
        )

        # 2. Contradiction check: unmask contradictions across candidate windows (both negated and affirmative misconceptions)
        is_contradiction = False
        is_prop_demonstrated = False
        cand = ""

        (
            best_ent_cand,
            cand,
            ent_score,
            is_concept_grounded,
            is_contradiction,
            is_prop_demonstrated,
        ) = cls._table_attribute_conflict(
            best_ent_cand=best_ent_cand,
            cand=cand,
            contradictions_found=contradictions_found,
            ent_score=ent_score,
            is_concept_grounded=is_concept_grounded,
            is_contradiction=is_contradiction,
            is_prop_demonstrated=is_prop_demonstrated,
            known_table_headers=known_table_headers,
            model_aligned_only_props=model_aligned_only_props,
            prop=prop,
            prop_subj=prop_subj,
            student_sentences=student_sentences,
        )

        (
            cand,
            is_contradiction,
            is_prop_demonstrated,
        ) = cls._affirmative_inversion_check(
            best_cand=best_cand,
            best_ent_cand=best_ent_cand,
            best_ent_cand_idx=best_ent_cand_idx,
            best_ent_sim=best_ent_sim,
            best_fwd_ent=best_fwd_ent,
            cand=cand,
            cand_prop_nli=cand_prop_nli,
            contradictions_found=contradictions_found,
            distinctive_prop_tokens=distinctive_prop_tokens,
            ent_score=ent_score,
            is_concept_grounded=is_concept_grounded,
            is_contradiction=is_contradiction,
            is_prop_demonstrated=is_prop_demonstrated,
            known_table_headers=known_table_headers,
            num_sentences=num_sentences,
            prop=prop,
            prop_max_rev_contra=prop_max_rev_contra,
            prop_subj=prop_subj,
            prop_tokens=prop_tokens,
            q_tokens=q_tokens,
            sibling_props=sibling_props,
        )
        (
            cand,
            is_contradiction,
        ) = cls._negated_candidate_contradiction(
            all_criteria_descriptions=all_criteria_descriptions,
            best_ent_cand=best_ent_cand,
            best_fwd_ent=best_fwd_ent,
            cand=cand,
            cand_embs=cand_embs,
            contradictions_found=contradictions_found,
            criterion_description=criterion_description,
            criterion_name=criterion_name,
            distinctive_prop_tokens=distinctive_prop_tokens,
            ent_score=ent_score,
            enum_items=enum_items,
            is_contradiction=is_contradiction,
            is_prop_demonstrated=is_prop_demonstrated,
            is_proportional=is_proportional,
            known_table_headers=known_table_headers,
            model_aligned_only_props=model_aligned_only_props,
            num_sentences=num_sentences,
            prop=prop,
            prop_emb=prop_emb,
            prop_max_rev_contra=prop_max_rev_contra,
            prop_subj=prop_subj,
            prop_tokens=prop_tokens,
            q_tokens=q_tokens,
            sibling_prop_embs=sibling_prop_embs,
            sibling_props=sibling_props,
            sims=sims,
            unique_contra_candidates=unique_contra_candidates,
        )


        has_citation_verification = cls._citation_support(
            augmented_distinctive_tokens=augmented_distinctive_tokens,
            best_cand=best_cand,
            best_ent_cand=best_ent_cand,
            cite_snippets=cite_snippets,
            cite_tokens=cite_tokens,
            ent_score=ent_score,
            is_concept_grounded=is_concept_grounded,
            is_contradiction=is_contradiction,
            precomputed_cite_embs=precomputed_cite_embs,
            prop_tokens=prop_tokens,
            student_text=student_text,
        )

        if is_contradiction:
            p_mult = 0.0
        elif ent_score >= 0.55 and is_concept_grounded:
            if ent_score >= 0.65 or has_citation_verification:
                p_mult = 1.0
            else:
                p_mult = ent_score
        elif ent_score >= 0.20 and is_concept_grounded:
            if best_sim >= 0.80 or (best_sim >= 0.50 and distinctive_ratio >= 0.45):
                fuzzy = cls._fuzzy_similarity_multiplier(best_sim, 0.50, 0.85)
                base_mult = min(1.0, 0.50 + 0.50 * max(ent_score, fuzzy, distinctive_ratio))
                p_mult = 1.0 if has_citation_verification else base_mult
            else:
                p_mult = 0.0
        else:
            best_cand_subj = cls._extract_linearized_subject(best_cand, known_table_headers) if best_cand else None
            if (
                is_concept_grounded
                and prop_subj is None
                and best_cand_subj is None
                and best_sim >= 0.70
                and distinctive_ratio >= 0.55
                and best_cand
                and cls._is_same_polarity_paraphrase(
                    best_cand, prop, best_sim,
                    cls._extract_content_tokens(best_cand),
                    prop_tokens, distinctive_prop_tokens
                )
            ):
                p_mult = max(0.65, cls._fuzzy_similarity_multiplier(best_sim, 0.45, 0.80))
            elif is_concept_grounded and best_sim >= 0.85 and distinctive_ratio >= 0.75:
                p_mult = 0.50 if has_citation_verification else 0.25
            else:
                p_mult = 0.0

        if is_contradiction:
            missing_concepts.append(prop)
            if cand:
                matched_excerpt_windows.append(cand)
        elif p_mult >= 0.50:
            present_concepts.append(prop)
            cand_to_save = best_ent_cand or best_cand
            if cand_to_save:
                matched_excerpt_windows.append(cand_to_save)
        else:
            missing_concepts.append(prop)

        prop_mult_map[prop] = p_mult
        if p_mult >= 0.50:
            demonstrated_props.add(prop)
        proposition_multipliers.append(p_mult)

    @classmethod
    def _forward_entailment(
        cls,
        *,
        best_cand,
        best_idx,
        best_sim,
        candidate_indices,
        candidate_windows,
        known_table_headers,
        prop,
        prop_subj,
        sims,
        synth_cand,
        synth_sim,
    ):
        """
        Forward entailment of the proposition by each candidate window (batched) and by the
        synthesised candidate: the best entailing candidate and the strongest entailment.

        Returns best_direct_fwd_ent, best_ent_cand, best_ent_cand_idx, best_ent_sim, best_fwd_ent, cand_prop_nli.
        """
        # 1. Candidate entailment check for technical paraphrases (batched across candidate windows)
        fwd_pairs = [(candidate_windows[i], prop) for i in candidate_indices]
        fwd_results = cls._predict_nli_batch(fwd_pairs, known_table_headers) if fwd_pairs else []
        cand_prop_nli = {idx: res for idx, res in zip(candidate_indices, fwd_results)}
        best_ent_cand = best_cand
        best_ent_sim = best_sim
        best_ent_cand_idx = best_idx
        valid_fwd_ents = []
        best_fwd_ent = 0.0
        for cand_i, r in zip(candidate_indices, fwd_results):
            cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
            if prop_subj is not None and cand_subj is not None and prop_subj[1].lower() != cand_subj[1].lower():
                if prop_subj[1].lower() not in candidate_windows[cand_i].lower():
                    continue
            c_contra = r["contradiction"]
            c_ent = r["entailment"]
            is_invalid_ent = (c_ent < 0.40) and ((c_contra >= 0.70 and c_contra > c_ent) or (c_contra >= 0.60 and c_contra > c_ent and c_ent < 0.30))
            if not is_invalid_ent:
                valid_fwd_ents.append(c_ent)
                if c_ent > best_fwd_ent:
                    best_fwd_ent = c_ent
                    best_ent_cand = candidate_windows[cand_i]
                    best_ent_sim = float(sims[cand_i])
                    best_ent_cand_idx = cand_i

        if synth_cand is not None:
            r_synth = ModelsLoader._nli_cache.get((synth_cand, prop))
            if r_synth is None:
                r_synth = cls._predict_nli_batch([(synth_cand, prop)], known_table_headers)[0]
            sc_contra = r_synth["contradiction"]
            sc_ent = r_synth["entailment"]
            sc_invalid = (sc_ent < 0.40) and ((sc_contra >= 0.70 and sc_contra > sc_ent) or (sc_contra >= 0.60 and sc_contra > sc_ent and sc_ent < 0.30))
            if not sc_invalid:
                valid_fwd_ents.append(sc_ent)
                if sc_ent > best_fwd_ent:
                    best_fwd_ent = sc_ent
                    best_ent_cand = synth_cand
                    best_ent_sim = synth_sim
                    best_ent_cand_idx = None

        best_direct_fwd_ent = best_fwd_ent
        return (
            best_direct_fwd_ent,
            best_ent_cand,
            best_ent_cand_idx,
            best_ent_sim,
            best_fwd_ent,
            cand_prop_nli,
        )

    @classmethod
    def _model_answer_entailment(
        cls,
        *,
        aligned_model_props,
        augmented_distinctive_tokens,
        best_direct_fwd_ent,
        best_ent_cand,
        best_ent_cand_idx,
        best_ent_sim,
        best_fwd_ent,
        cand_prop_nli,
        candidate_indices,
        candidate_windows,
        contradictions_found,
        distinctive_prop_tokens,
        has_table_attr_conflict,
        known_table_headers,
        model_aligned_only_props,
        mp_indices_dict,
        num_sentences,
        prop,
        prop_subj,
        prop_tokens,
        q_tokens,
        sims,
        synth_cand,
        synth_sim,
        unique_contra_candidates,
    ):
        """
        Auxiliary entailment through the model answer's own explanations of this proposition
        (skipped on a table-attribute conflict; a candidate that contradicts the proposition
        directly does not count). A proposition reaching 0.55 only this way is recorded in
        model_aligned_only_props.

        Returns best_ent_cand, best_ent_cand_idx, best_ent_sim, best_fwd_ent.
        """
        # Auxiliary model answer proposition entailment check:
        # Rewards student answers using teacher's model-answer specific explanations
        if aligned_model_props:
            has_prop_contra = has_table_attr_conflict
            if not has_prop_contra:
                for cand_i in candidate_indices:
                    cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
                    is_match = False
                    if prop_subj is not None:
                        p_ent_norm = prop_subj[1].strip().lower()
                        if cand_i < num_sentences:
                            is_match = (cand_subj is not None and cand_subj[1].strip().lower() == p_ent_norm)
                        else:
                            is_match = any(
                                (seg_s is not None and seg_s[1].strip().lower() == p_ent_norm)
                                for seg_s in (
                                    cls._extract_linearized_subject(seg, known_table_headers)
                                    for seg in cls._split_sentences(candidate_windows[cand_i])
                                )
                            )
                    else:
                        cand_tokens = cls._extract_content_tokens(candidate_windows[cand_i])
                        if len(cand_tokens & (prop_tokens - q_tokens)) >= 2:
                            is_match = True
                    if is_match:
                        r = cand_prop_nli.get(cand_i) or ModelsLoader._nli_cache.get((candidate_windows[cand_i], prop))
                        if r and r["contradiction"] >= 0.45:
                            is_paraphrase_ok = (
                                prop_subj is None
                                and cand_subj is None
                                and cls._is_same_polarity_paraphrase(
                                    candidate_windows[cand_i], prop, float(sims[cand_i]),
                                    cls._extract_content_tokens(candidate_windows[cand_i]),
                                    prop_tokens, distinctive_prop_tokens
                                )
                            )
                            is_table_ok = cls._same_entity_table_attrs_consistent(
                                prop, prop_subj, candidate_windows[cand_i], known_table_headers
                            )
                            if not is_paraphrase_ok and not is_table_ok:
                                has_prop_contra = True
                                break
            if not has_prop_contra:
                for c_idx_u, c_text in unique_contra_candidates:
                    c_subj = cls._extract_linearized_subject(c_text, known_table_headers)
                    is_match = False
                    if prop_subj is not None:
                        is_match = (c_subj is not None and c_subj[1].strip().lower() == prop_subj[1].strip().lower())
                    else:
                        c_tokens = cls._extract_content_tokens(c_text)
                        if len(c_tokens & (prop_tokens - q_tokens)) >= 2:
                            is_match = True
                    if is_match:
                        r = ModelsLoader._nli_cache.get((c_text, prop))
                        if r and r["contradiction"] >= 0.45:
                            c_sim_u = float(sims[c_idx_u]) if c_idx_u < len(sims) else None
                            is_paraphrase_ok = (
                                prop_subj is None
                                and c_subj is None
                                and cls._is_same_polarity_paraphrase(
                                    c_text, prop, c_sim_u,
                                    cls._extract_content_tokens(c_text),
                                    prop_tokens, distinctive_prop_tokens
                                )
                            )
                            is_table_ok = cls._same_entity_table_attrs_consistent(
                                prop, prop_subj, c_text, known_table_headers
                            )
                            if not is_paraphrase_ok and not is_table_ok:
                                has_prop_contra = True
                                break

            if not has_prop_contra and not any(prop in msg for msg in contradictions_found):
                for mp, _, _ in aligned_model_props:
                    mp_indices = mp_indices_dict.get(mp, [])
                    mp_pairs = [(candidate_windows[i], mp) for i in mp_indices]
                    mp_results = cls._predict_nli_batch(mp_pairs, known_table_headers) if mp_pairs else []
                    for cand_i, r in zip(mp_indices, mp_results):
                        cand_subj = cls._extract_linearized_subject(candidate_windows[cand_i], known_table_headers)
                        if prop_subj is not None and cand_subj is not None and prop_subj[1].lower() != cand_subj[1].lower():
                            if prop_subj[1].lower() not in candidate_windows[cand_i].lower():
                                continue
                        c_contra = r["contradiction"]
                        c_ent = r["entailment"]
                        is_invalid_ent = (c_ent < 0.40) and ((c_contra >= 0.70 and c_contra > c_ent) or (c_contra >= 0.60 and c_contra > c_ent and c_ent < 0.30))

                        # Verify against main proposition: candidate must not explicitly contradict the main proposition
                        direct_r = cand_prop_nli.get(cand_i)
                        if direct_r is None:
                            direct_r = cls._predict_nli_batch([(candidate_windows[cand_i], prop)], known_table_headers)[0]
                            cand_prop_nli[cand_i] = direct_r
                        is_direct_prop_contra = bool(
                            direct_r and (
                                (direct_r["contradiction"] >= 0.35 and direct_r["contradiction"] > direct_r["entailment"])
                                or (direct_r["contradiction"] > direct_r["entailment"] and direct_r["entailment"] < 0.20)
                            )
                        ) and not cls._same_entity_table_attrs_consistent(
                            prop, prop_subj, candidate_windows[cand_i], known_table_headers
                        )

                        if not is_invalid_ent and not is_direct_prop_contra:
                            cand_to_prop_sim = float(sims[cand_i])
                            if cand_to_prop_sim >= 0.35 or cls._is_conceptually_related(candidate_windows[cand_i], prop, cand_to_prop_sim, augmented_distinctive_tokens, prop_tokens):
                                if c_ent > best_fwd_ent:
                                    best_fwd_ent = c_ent
                                    best_ent_cand = candidate_windows[cand_i]
                                    best_ent_sim = cand_to_prop_sim
                                    best_ent_cand_idx = cand_i

                    if synth_cand is not None:
                        r_sm = ModelsLoader._nli_cache.get((synth_cand, mp))
                        if r_sm is None:
                            r_sm = cls._predict_nli_batch([(synth_cand, mp)], known_table_headers)[0]
                        sc_contra = r_sm["contradiction"]
                        sc_ent = r_sm["entailment"]
                        is_invalid_ent = (sc_ent < 0.40) and ((sc_contra >= 0.70 and sc_contra > sc_ent) or (sc_contra >= 0.60 and sc_contra > sc_ent and sc_ent < 0.30))
                        direct_sr = ModelsLoader._nli_cache.get((synth_cand, prop))
                        if direct_sr is None:
                            direct_sr = cls._predict_nli_batch([(synth_cand, prop)], known_table_headers)[0]
                        is_direct_prop_contra = bool(
                            direct_sr and (
                                (direct_sr["contradiction"] >= 0.35 and direct_sr["contradiction"] > direct_sr["entailment"])
                                or (direct_sr["contradiction"] > direct_sr["entailment"] and direct_sr["entailment"] < 0.20)
                            )
                        )
                        if not is_invalid_ent and not is_direct_prop_contra:
                            if synth_sim >= 0.35 or cls._is_conceptually_related(synth_cand, prop, synth_sim, augmented_distinctive_tokens, prop_tokens):
                                if sc_ent > best_fwd_ent:
                                    best_fwd_ent = sc_ent
                                    best_ent_cand = synth_cand
                                    best_ent_sim = synth_sim
                                    best_ent_cand_idx = None

        if best_fwd_ent > best_direct_fwd_ent and best_fwd_ent >= 0.55 and best_direct_fwd_ent < 0.55:
            model_aligned_only_props.add(prop)
        return (
            best_ent_cand,
            best_ent_cand_idx,
            best_ent_sim,
            best_fwd_ent,
        )

    @classmethod
    def _reverse_entailment(
        cls,
        *,
        best_ent_cand,
        best_ent_sim,
        cand_prop_nli,
        candidate_windows,
        ent_score,
        is_proportional,
        known_table_headers,
        prop,
        sims,
        synth_cand,
        synth_sim,
    ):
        """
        Reverse entailment for complex paraphrases, used when forward entailment is below 0.65.

        Returns best_ent_cand, best_ent_sim, ent_score.
        """
        # Reverse entailment check for complex paraphrases (skipped if forward entailment already >= 0.65)
        if not is_proportional and ent_score < 0.65:
            rev_indices = [i for i, cand in enumerate(candidate_windows) if sims[i] >= 0.50]
            rev_indices = sorted(rev_indices, key=lambda idx: sims[idx], reverse=True)[:5]
            if rev_indices:
                rev_pairs = [(prop, candidate_windows[i]) for i in rev_indices]
                rev_results = cls._predict_nli_batch(rev_pairs, known_table_headers)
                for r_idx, r in zip(rev_indices, rev_results):
                    if r["entailment"] >= 0.70 and r["contradiction"] < 0.30:
                        cand_fwd = cand_prop_nli.get(r_idx)
                        if cand_fwd and (cand_fwd["contradiction"] >= 0.15 and cand_fwd["contradiction"] > cand_fwd["entailment"]):
                            continue
                        rev_ent = r["entailment"] * 0.90
                        if rev_ent > ent_score:
                            ent_score = rev_ent
                            best_ent_cand = candidate_windows[r_idx]
                            best_ent_sim = float(sims[r_idx])
            if synth_cand is not None and synth_sim >= 0.50:
                r_sr = ModelsLoader._nli_cache.get((prop, synth_cand))
                if r_sr is None:
                    r_sr = cls._predict_nli_batch([(prop, synth_cand)], known_table_headers)[0]
                if r_sr["entailment"] >= 0.70 and r_sr["contradiction"] < 0.30:
                    cand_fwd = ModelsLoader._nli_cache.get((synth_cand, prop))
                    if not (cand_fwd and cand_fwd["contradiction"] >= 0.15 and cand_fwd["contradiction"] > cand_fwd["entailment"]):
                        rev_ent = r_sr["entailment"] * 0.90
                        if rev_ent > ent_score:
                            ent_score = rev_ent
                            best_ent_cand = synth_cand
                            best_ent_sim = synth_sim
        return (
            best_ent_cand,
            best_ent_sim,
            ent_score,
        )

    @classmethod
    def _table_attribute_conflict(
        cls,
        *,
        best_ent_cand,
        cand,
        contradictions_found,
        ent_score,
        is_concept_grounded,
        is_contradiction,
        is_prop_demonstrated,
        known_table_headers,
        model_aligned_only_props,
        prop,
        prop_subj,
        student_sentences,
    ):
        """
        Attribute-value check for linearised table rows, on single sentences naming the same
        entity: a conflicting attribute value is a contradiction; a sentence matching every
        attribute (and no conflict) demonstrates the proposition.

        Returns best_ent_cand, cand, ent_score, is_concept_grounded, is_contradiction, is_prop_demonstrated.
        """
        # Structured Attribute-Value Verification & Conflict Check for Linearized Table Rows
        # Evaluated strictly on single atomic sentences with exact entity equality
        if prop_subj is not None:
            entity_lower = prop_subj[1].strip().lower()
            prop_attrs_for_ent = cls._extract_linearized_attr_values(prop, known_table_headers)
            m_unlabeled_seg0 = re.match(r'^(?:(?:\d+[\.\)]|[-*•])\s*)*[^:;]+:\s*([^:;]+);', prop.strip())
            unlabeled_seg0_val = m_unlabeled_seg0.group(1).strip() if m_unlabeled_seg0 else ""
            struct_full_cand: Optional[str] = None
            for s_text in student_sentences:
                s_subj_chk = cls._extract_linearized_subject(s_text, known_table_headers)
                if s_subj_chk is not None and s_subj_chk[1].strip().lower() == entity_lower:
                    matched_cnt, attr_conflicts = cls._pair_table_attrs(prop, s_text, known_table_headers)
                    if attr_conflicts:
                        is_contradiction = True
                        cand = s_text
                        contra_msg = f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                        if contra_msg not in contradictions_found:
                            contradictions_found.append(contra_msg)
                        model_aligned_only_props.discard(prop)
                        break
                    if prop_attrs_for_ent and matched_cnt >= len(prop_attrs_for_ent) and struct_full_cand is None:
                        u0_ok = True
                        if unlabeled_seg0_val:
                            u0_toks = cls._extract_content_tokens(unlabeled_seg0_val)
                            s_toks = cls._extract_content_tokens(s_text)
                            cand_vals = list(cls._extract_linearized_attr_values(s_text, known_table_headers).values())
                            u0_ok = (
                                not u0_toks
                                or bool(u0_toks & s_toks)
                                or any(not cls._attribute_values_conflict(unlabeled_seg0_val, cv) for cv in cand_vals)
                            )
                        if u0_ok:
                            struct_full_cand = s_text
            if not is_contradiction and struct_full_cand is not None:
                ent_score = max(ent_score, 1.0)
                best_ent_cand = struct_full_cand
                is_concept_grounded = True
                is_prop_demonstrated = True
        return (
            best_ent_cand,
            cand,
            ent_score,
            is_concept_grounded,
            is_contradiction,
            is_prop_demonstrated,
        )

    @classmethod
    def _affirmative_inversion_check(
        cls,
        *,
        best_cand,
        best_ent_cand,
        best_ent_cand_idx,
        best_ent_sim,
        best_fwd_ent,
        cand,
        cand_prop_nli,
        contradictions_found,
        distinctive_prop_tokens,
        ent_score,
        is_concept_grounded,
        is_contradiction,
        is_prop_demonstrated,
        known_table_headers,
        num_sentences,
        prop,
        prop_max_rev_contra,
        prop_subj,
        prop_tokens,
        q_tokens,
        sibling_props,
    ):
        """
        Whether an apparently entailing candidate is an affirmative misconception or an
        inversion of the proposition rather than a statement of it.

        Returns cand, is_contradiction, is_prop_demonstrated.
        """
        # Verify if apparent high forward entailment is an affirmative misconception / inversion
        if not is_contradiction and is_concept_grounded and (ent_score >= 0.55 or best_fwd_ent >= 0.65):
            verify_cand = best_ent_cand or best_cand
            if verify_cand:
                # Symmetric Table-vs-Prose Contradiction Isolation Guard
                is_sibling_table_cand = False
                v_subj = cls._extract_linearized_subject(verify_cand, known_table_headers)
                if prop_subj is not None:
                    if v_subj is not None:
                        if v_subj[1].lower() != prop_subj[1].lower():
                            is_sibling_table_cand = True
                    elif prop_subj[1].lower() not in verify_cand.lower():
                        is_sibling_table_cand = True
                else:
                    if v_subj is not None and v_subj[1].lower() not in prop.lower():
                        is_sibling_table_cand = True

                if is_sibling_table_cand or cls._same_entity_table_attrs_consistent(prop, prop_subj, verify_cand, known_table_headers):
                    is_prop_demonstrated = (best_fwd_ent >= 0.50 or ent_score >= 0.50)
                elif prop_subj is None and v_subj is None and (
                    cls._is_scope_boundary_or_motivational(verify_cand)
                    or (best_ent_cand_idx is not None and best_ent_cand_idx >= num_sentences)
                    or len(cls._split_sentences(verify_cand)) > 1
                ):
                    is_prop_demonstrated = True
                else:
                    v_tokens = cls._extract_content_tokens(verify_cand)
                    sib_tokens = set().union(*(cls._extract_content_tokens(sib) for sib in sibling_props)) if sibling_props else set()
                    p_exclusive = (distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens) - sib_tokens
                    sib_exclusive = sib_tokens - q_tokens - prop_tokens
                    is_swapped_entity = bool(v_tokens & sib_exclusive) and not bool(v_tokens & p_exclusive) if (sib_exclusive and p_exclusive) else False

                    cand_fwd_r = cand_prop_nli.get(best_ent_cand_idx) if best_ent_cand_idx is not None else None
                    if cand_fwd_r is None:
                        cand_fwd_r = cls._predict_nli_batch([(verify_cand, prop)], known_table_headers)[0]
                    cand_fwd_ent = cand_fwd_r["entailment"]
                    cand_fwd_contra = cand_fwd_r["contradiction"]

                    rev_check = cls._predict_nli_batch([(prop, verify_cand)], known_table_headers)[0]
                    rev_check_c = rev_check.get("contradiction", 0.0)
                    if rev_check_c > prop_max_rev_contra.get(prop, (0.0, ""))[0]:
                        prop_max_rev_contra[prop] = (rev_check_c, verify_cand)
                    if (rev_check["contradiction"] >= 0.60 or (is_swapped_entity and rev_check["contradiction"] >= 0.40)) and rev_check["contradiction"] > rev_check["entailment"]:
                        # Guard A: Conditional / Contrapositive Framing Guard
                        has_conditional = bool(re.search(r'(?i)\b(without|unless|absent|if\s+not)\b', verify_cand))
                        dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
                        base_dist_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in (v_tokens & dist_prop_toks)}
                        is_contrapositive = has_conditional and len(base_dist_overlap) >= 3 and cand_fwd_contra < 0.35

                        # Guard B: Multi-Clause Contrastive Proposition Guard
                        contrast_clauses = [cl.strip() for cl in re.split(r'(?i)\b(?:whereas|while|unlike|but)\b', prop) if len(cl.strip()) > 8]
                        is_contrast_subclause_entailed = False
                        if len(contrast_clauses) >= 2:
                            for cl in contrast_clauses:
                                cl_r = ModelsLoader._nli_cache.get((verify_cand, cl))
                                if cl_r is None:
                                    cl_r = cls._predict_nli_batch([(verify_cand, cl)], known_table_headers)[0]
                                if cl_r["entailment"] >= 0.60 and cl_r["entailment"] > cl_r["contradiction"]:
                                    is_contrast_subclause_entailed = True
                                    break

                        # Reverse NLI Elaboration Guard (Rule 2C):
                        # If forward NLI is already strongly entailed (best_fwd_ent >= 0.62)
                        # and candidate does not contain explicit polarity-inverting qualifiers or swapped sibling entities,
                        # treat as a valid detailed elaboration (do NOT override with contradiction).
                        has_polarity_inversion = bool(re.search(
                            r'(?i)\b(only|never|cannot|can\'t|without|always|exclusively|ignore|reject|pull[\s-]+power|unplug)\b',
                            verify_cand
                        )) or is_swapped_entity
                        if is_contrapositive:
                            has_polarity_inversion = False

                        # Same-Polarity Paraphrase Guard in verify_cand:
                        # Uses unified _is_same_polarity_paraphrase check (>= 0.52 cosine_sim + >= 2 distinctive tokens,
                        # zero explicit negation markers, no polarity/antonym/math conflicts) or legacy >= 0.70 alignment.
                        v_neg_count = len(cls.NEG_MARKER_PATTERN.findall(verify_cand))
                        prop_neg_count = len(cls.NEG_MARKER_PATTERN.findall(prop))
                        v_same_polarity = (v_neg_count == prop_neg_count)
                        v_high_alignment = (best_fwd_ent >= 0.55 or cand_fwd_ent >= 0.55 or ent_score >= 0.55 or (best_ent_sim is not None and best_ent_sim >= 0.70))
                        is_same_polarity_paraphrase = (
                            (
                                prop_subj is None
                                and v_subj is None
                                and cls._is_same_polarity_paraphrase(
                                    verify_cand, prop, best_ent_sim, v_tokens, prop_tokens,
                                    distinctive_prop_tokens, has_polarity_inversion=has_polarity_inversion
                                )
                            )
                            or (
                                v_same_polarity
                                and v_high_alignment
                                and not has_polarity_inversion
                                and cand_fwd_contra < 0.35
                            )
                        )

                        # Guard D: Motivational / Scope-Boundary Clause Guard in verify_cand
                        is_v_motivational_guard = (
                            prop_subj is None
                            and v_subj is None
                            and cls._is_scope_boundary_or_motivational(verify_cand)
                        )

                        if is_contrapositive or is_contrast_subclause_entailed or is_same_polarity_paraphrase or is_v_motivational_guard or ((best_fwd_ent >= 0.62 or cand_fwd_ent >= 0.62 or ent_score >= 0.62) and cand_fwd_contra < 0.25 and not has_polarity_inversion):
                            is_prop_demonstrated = True
                        else:
                            is_contradiction = True
                            cand = verify_cand
                            contradictions_found.append(
                                f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                            )
                    else:
                        is_prop_demonstrated = True
            else:
                is_prop_demonstrated = True
        return (
            cand,
            is_contradiction,
            is_prop_demonstrated,
        )

    @classmethod
    def _negated_candidate_contradiction(
        cls,
        *,
        all_criteria_descriptions,
        best_ent_cand,
        best_fwd_ent,
        cand,
        cand_embs,
        contradictions_found,
        criterion_description,
        criterion_name,
        distinctive_prop_tokens,
        ent_score,
        enum_items,
        is_contradiction,
        is_prop_demonstrated,
        is_proportional,
        known_table_headers,
        model_aligned_only_props,
        num_sentences,
        prop,
        prop_emb,
        prop_max_rev_contra,
        prop_subj,
        prop_tokens,
        q_tokens,
        sibling_prop_embs,
        sibling_props,
        sims,
        unique_contra_candidates,
    ):
        """
        Contradiction check across the candidate windows that may contradict the proposition
        (negated and affirmative), unless a contradiction was already found.

        Returns cand, is_contradiction.
        """
        neg_regex = r'(?i)\b(never|not|no|neither|nor|cannot|can\'t|won\'t|doesn\'t|don\'t|discards?|avoids?|rejects?|fails?|false|incorrect|incompatible|inefficient|unnecessary|unneeded|pointless|interchangeable|same\s+thing)\b'

        if unique_contra_candidates and not is_contradiction:
            contra_pairs = [(c_text, prop) for _, c_text in unique_contra_candidates]
            contra_results = cls._predict_nli_batch(contra_pairs, known_table_headers) if contra_pairs else []
            for (c_idx, c_text), r in zip(unique_contra_candidates, contra_results):
                if cls._candidate_contradicts(
                    all_criteria_descriptions=all_criteria_descriptions,
                    best_ent_cand=best_ent_cand,
                    best_fwd_ent=best_fwd_ent,
                    c_idx=c_idx,
                    c_text=c_text,
                    cand_embs=cand_embs,
                    contradictions_found=contradictions_found,
                    criterion_description=criterion_description,
                    criterion_name=criterion_name,
                    distinctive_prop_tokens=distinctive_prop_tokens,
                    ent_score=ent_score,
                    enum_items=enum_items,
                    is_prop_demonstrated=is_prop_demonstrated,
                    is_proportional=is_proportional,
                    known_table_headers=known_table_headers,
                    model_aligned_only_props=model_aligned_only_props,
                    neg_regex=neg_regex,
                    num_sentences=num_sentences,
                    prop=prop,
                    prop_emb=prop_emb,
                    prop_max_rev_contra=prop_max_rev_contra,
                    prop_subj=prop_subj,
                    prop_tokens=prop_tokens,
                    q_tokens=q_tokens,
                    r=r,
                    sibling_prop_embs=sibling_prop_embs,
                    sibling_props=sibling_props,
                    sims=sims,
                ):
                    is_contradiction = True
                    cand = c_text
                    break
        return (
            cand,
            is_contradiction,
        )

    @classmethod
    def _candidate_contradicts(
        cls,
        *,
        all_criteria_descriptions,
        best_ent_cand,
        best_fwd_ent,
        c_idx,
        c_text,
        cand_embs,
        contradictions_found,
        criterion_description,
        criterion_name,
        distinctive_prop_tokens,
        ent_score,
        enum_items,
        is_prop_demonstrated,
        is_proportional,
        known_table_headers,
        model_aligned_only_props,
        neg_regex,
        num_sentences,
        prop,
        prop_emb,
        prop_max_rev_contra,
        prop_subj,
        prop_tokens,
        q_tokens,
        r,
        sibling_prop_embs,
        sibling_props,
        sims,
    ) -> bool:
        """
        Whether this candidate window contradicts the proposition: guard rules first, then
        the reverse-NLI check for model-aligned propositions, then the decision for a
        demonstrated or an undemonstrated proposition. A contradiction is recorded in
        contradictions_found; prop_max_rev_contra keeps the strongest reverse contradiction.
        """
        c_contra = r["contradiction"]
        c_ent = r["entailment"]
        c_tokens = cls._extract_content_tokens(c_text)
        is_explicit_neg = bool(re.search(neg_regex, c_text))
        if cls._contradiction_ruled_out(
            all_criteria_descriptions=all_criteria_descriptions,
            best_ent_cand=best_ent_cand,
            best_fwd_ent=best_fwd_ent,
            c_contra=c_contra,
            c_ent=c_ent,
            c_idx=c_idx,
            c_text=c_text,
            c_tokens=c_tokens,
            cand_embs=cand_embs,
            criterion_description=criterion_description,
            criterion_name=criterion_name,
            distinctive_prop_tokens=distinctive_prop_tokens,
            ent_score=ent_score,
            enum_items=enum_items,
            is_explicit_neg=is_explicit_neg,
            is_proportional=is_proportional,
            known_table_headers=known_table_headers,
            neg_regex=neg_regex,
            num_sentences=num_sentences,
            prop=prop,
            prop_emb=prop_emb,
            prop_subj=prop_subj,
            prop_tokens=prop_tokens,
            q_tokens=q_tokens,
            sibling_prop_embs=sibling_prop_embs,
            sibling_props=sibling_props,
            sims=sims,
        ):
            return False

        rev_nli = ModelsLoader._nli_cache.get((prop, c_text))
        if rev_nli is None:
            rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
        rev_contra_score = rev_nli.get("contradiction", 0.0)
        if rev_contra_score > prop_max_rev_contra.get(prop, (0.0, ""))[0]:
            prop_max_rev_contra[prop] = (rev_contra_score, c_text)

        # If proposition was demonstrated solely via auxiliary model answer alignment,
        # and the student's candidate sentence exhibits high Reverse NLI contradiction (>= 0.70),
        # unmask the contradiction immediately:
        if prop in model_aligned_only_props and rev_contra_score >= 0.70 and rev_contra_score > rev_nli.get("entailment", 0.0):
            cand = c_text
            contra_msg = f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
            if contra_msg not in contradictions_found:
                contradictions_found.append(contra_msg)
            return True

        # Entailment Protection: If student successfully and unambiguously entails prop
        # in their submission (ent_score >= 0.55 with conceptual grounding),
        # that proposition is DEMONSTRATED. An affirmative sentence elsewhere in a multi-sentence
        # essay must NEVER wipe out a demonstrated concept! Only an explicit negation
        # with high contradiction can flag a demonstrated concept.
        if is_prop_demonstrated:
            return cls._demonstrated_prop_contradicted(
                c_contra=c_contra,
                c_ent=c_ent,
                c_text=c_text,
                c_tokens=c_tokens,
                contradictions_found=contradictions_found,
                distinctive_prop_tokens=distinctive_prop_tokens,
                is_explicit_neg=is_explicit_neg,
                known_table_headers=known_table_headers,
                prop=prop,
                prop_tokens=prop_tokens,
            )
        return cls._undemonstrated_prop_contradicted(
            c_contra=c_contra,
            c_ent=c_ent,
            c_text=c_text,
            c_tokens=c_tokens,
            contradictions_found=contradictions_found,
            distinctive_prop_tokens=distinctive_prop_tokens,
            is_explicit_neg=is_explicit_neg,
            known_table_headers=known_table_headers,
            prop=prop,
            prop_tokens=prop_tokens,
        )

    @classmethod
    def _contradiction_ruled_out(
        cls,
        *,
        all_criteria_descriptions,
        best_ent_cand,
        best_fwd_ent,
        c_contra,
        c_ent,
        c_idx,
        c_text,
        c_tokens,
        cand_embs,
        criterion_description,
        criterion_name,
        distinctive_prop_tokens,
        ent_score,
        enum_items,
        is_explicit_neg,
        is_proportional,
        known_table_headers,
        neg_regex,
        num_sentences,
        prop,
        prop_emb,
        prop_subj,
        prop_tokens,
        q_tokens,
        sibling_prop_embs,
        sibling_props,
        sims,
    ) -> bool:
        """
        Guard rules: True when the candidate cannot contradict the proposition (not
        related to it, about another entity, criterion or sibling proposition, a
        same-polarity paraphrase, or the proposition is already entailed elsewhere).
        """
        # Rule 2A: Never evaluate contradiction if candidate is not conceptually grounded in proposition
        c_sim = float(sims[c_idx]) if c_idx < len(sims) else None
        if not cls._is_conceptually_related(c_text, prop, c_sim, distinctive_prop_tokens, prop_tokens):
            return True

        # Symmetric Table-vs-Prose & Authoritative Same-Entity Isolation Guard
        c_subj = cls._extract_linearized_subject(c_text, known_table_headers)
        if prop_subj is not None:
            # Case B: Rubric proposition is a linearized table row or entity specification
            if c_subj is not None:
                if c_subj[1].strip().lower() != prop_subj[1].strip().lower():
                    return True
                # Authoritative table attribute-value verification: when matching-entity
                # rows share parseable attributes and exhibit zero value conflicts,
                # skip DeBERTa forward/Reverse NLI contradiction checks on formatting diffs.
                if cls._same_entity_table_attrs_consistent(prop, prop_subj, c_text, known_table_headers):
                    return True
            else:
                if prop_subj[1].lower() not in c_text.lower():
                    return True
        else:
            # Case A: Rubric proposition is prose (prop_subj is None)
            if c_subj is not None:
                # Candidate is a linearized table row or entity specification.
                # Skip contradiction unless prop explicitly mentions the table row's subject entity
                if c_subj[1].lower() not in prop.lower():
                    return True
            else:
                # Single-Sentence Evaluation for Prose-vs-Prose Reverse NLI:
                # Skip 2-sentence composite windows / multi-sentence candidates so negated
                # clauses in one sentence cannot borrow content tokens from an adjacent sentence.
                if c_idx >= num_sentences or len(cls._split_sentences(c_text)) > 1:
                    return True

        # Intra-Criterion Cross-Proposition Affinity Guard (Rule 2B)
        c_has_overlap = bool(c_tokens & (prop_tokens | distinctive_prop_tokens))

        # Lexical Grounding Guard on Prose Propositions:
        # When both prop and candidate are prose (prop_subj is None and c_subj is None),
        # require at least 1 shared non-question content token between c_text and prop
        # even when c_text contains explicit negation cues (prevents unrelated negative
        # claims from contradicting atomic rubric clauses sharing 0 content tokens).
        # Additionally, when best_entailment < 0.35 and neither sentence has an explicit
        # negation cue, require >= 2 shared content tokens (unless c_contra >= 0.90).
        best_entailment = max(best_fwd_ent, ent_score)
        if prop_subj is None and c_subj is None:
            target_prop_toks = (distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens) - q_tokens
            if not target_prop_toks:
                target_prop_toks = prop_tokens - q_tokens
            shared_tokens = c_tokens & target_prop_toks
            if target_prop_toks and not shared_tokens:
                return True
            if best_entailment < 0.35:
                neg_cue_pattern = r'(?i)\b(?:not|never|no|none|neither|nor|cannot|can\'t|won\'t|don\'t|doesn\'t|didn\'t|isn\'t|aren\'t|wasn\'t|weren\'t|without|impossible|false|incorrect|wrong|invalid|undecidable|uncomputable|intractable)\b'
                has_neg_cue = bool(re.search(neg_cue_pattern, c_text) or re.search(neg_cue_pattern, prop))
                if not has_neg_cue and len(target_prop_toks) >= 2 and len(shared_tokens) < 2 and c_contra < 0.90:
                    return True
        if sibling_prop_embs is not None and len(sibling_prop_embs) > 0:
            c_emb = cand_embs[c_idx] if c_idx < len(cand_embs) else ModelsLoader.encode_texts([c_text])[0]
            if c_sim is None:
                c_sim = float(cosine_similarity([c_emb], [prop_emb])[0][0])
            other_prop_sims = cosine_similarity([c_emb], sibling_prop_embs)[0]
            if len(other_prop_sims) > 0:
                max_sib_sim = float(other_prop_sims.max())
                sib_tokens = set().union(*(cls._extract_content_tokens(sib) for sib in sibling_props)) if sibling_props else set()
                exclusive_dist_prop_toks = (distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens) - sib_tokens
                has_exclusive_dist_overlap = bool(c_tokens & exclusive_dist_prop_toks) if exclusive_dist_prop_toks else c_has_overlap
                sib_dist_tokens = sib_tokens - q_tokens - prop_tokens
                has_sib_exclusive_overlap = bool(c_tokens & sib_dist_tokens) if sib_dist_tokens else False
                if not has_exclusive_dist_overlap and (max_sib_sim > c_sim or has_sib_exclusive_overlap):
                    return True
                if not c_has_overlap and max_sib_sim > c_sim + 0.08:
                    return True


        # Cross-Criterion Conceptual Isolation Guard:
        # If candidate has no explicit negation and shares distinctive vocabulary belonging
        # exclusively to another rubric criterion (absent from this criterion),
        # it expresses that other criterion's concept, not a contradiction of this proposition!
        if not is_explicit_neg and all_criteria_descriptions:
            has_other_crit_exclusive = False
            current_crit_toks = cls._extract_content_tokens(criterion_description)
            for other_cname, other_cdesc in all_criteria_descriptions.items():
                if other_cname != criterion_name and other_cdesc and other_cdesc.strip():
                    other_crit_toks = cls._extract_content_tokens(other_cdesc)
                    exclusive_toks = other_crit_toks - current_crit_toks
                    if len(c_tokens & exclusive_toks) >= 1:
                        dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
                        overlap = c_tokens & dist_prop_toks
                        base_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in overlap}
                        if len(base_overlap) < 2:
                            has_other_crit_exclusive = True
                            break
            if has_other_crit_exclusive:
                return True

        # If candidate demonstrates or entails a sibling proposition within the same criterion,
        # it expresses that sibling rubric concept, not a contradiction of this proposition!
        if sibling_props and not is_explicit_neg:
            is_sibling_entailed = False
            for sp in sibling_props:
                sp_toks = cls._extract_content_tokens(sp)
                # Sibling proposition must share content tokens with candidate
                if not (c_tokens & sp_toks):
                    continue
                sp_r = ModelsLoader._nli_cache.get((c_text, sp))
                if sp_r is None:
                    sp_r = cls._predict_nli_batch([(c_text, sp)], known_table_headers)[0]
                if sp_r["entailment"] >= 0.50 and sp_r["entailment"] > sp_r["contradiction"]:
                    is_sibling_entailed = True
                    break
                rev_sp = ModelsLoader._nli_cache.get((sp, c_text))
                if rev_sp is None:
                    rev_sp = cls._predict_nli_batch([(sp, c_text)], known_table_headers)[0]
                if rev_sp["entailment"] >= 0.50 and rev_sp["contradiction"] < 0.25:
                    is_sibling_entailed = True
                    break
            if is_sibling_entailed:
                return True

        # If candidate has moderate forward entailment to prop, it expresses the concept, not contradicts it!
        if c_ent >= 0.35:
            return True

        # For enumerations/proportional criteria or list of examples:
        # An affirmative sentence providing examples or applications must NEVER be treated as a contradiction!
        # Only explicit negations can contradict an enumeration list.
        if (is_proportional or bool(enum_items)) and not is_explicit_neg:
            return True

        # Bidirectional Scope-Boundary & Motivational Clause Protection:
        # Explanatory sentences starting with 'beyond ', 'unlike ', 'in contrast to '
        # (affirmative main clause before relative clauses) or motivational purpose clauses
        # ('to prevent/avoid/...') never trigger forward or Reverse NLI contradictions.
        if prop_subj is None and c_subj is None and cls._is_scope_boundary_or_motivational(c_text):
            return True

        # Same-Polarity Paraphrase Protection:
        # When prop_subj is None and c_subj is None, if both c_text and prop have zero explicit
        # negation markers, share >= 2 distinctive tokens with cosine_sim >= 0.52, and exhibit
        # no antonym/polarity or conflicting mathematical/asymptotic expressions, treat as paraphrase.
        if prop_subj is None and c_subj is None and cls._is_same_polarity_paraphrase(
            c_text, prop, c_sim, c_tokens, prop_tokens, distinctive_prop_tokens
        ):
            return True

        # Legacy Same-Polarity Guard (handles shared explicit negations with high alignment)
        c_neg_count = len(cls.NEG_MARKER_PATTERN.findall(c_text))
        prop_neg_count = len(cls.NEG_MARKER_PATTERN.findall(prop))
        same_negation_polarity = (c_neg_count == prop_neg_count)
        has_high_alignment = (c_sim is not None and c_sim >= 0.70) or (c_ent >= 0.55)
        has_c_polarity_inversion = bool(cls.POLARITY_INVERSION_PATTERN.search(c_text))
        if same_negation_polarity and has_high_alignment and not has_c_polarity_inversion and c_contra < 0.35:
            return True

        # Entailment Preemption Guard:
        # When a proposition is already strongly entailed by a student statement,
        # do not allow a different sentence in the slice to flag a false contradiction.
        # Lower preemption threshold from 0.68 to 0.56 when entailing sentence has
        # same negation polarity as prop.
        best_entailment = max(best_fwd_ent, ent_score)
        ent_neg_count = len(cls.NEG_MARKER_PATTERN.findall(best_ent_cand)) if best_ent_cand else -1
        ent_same_polarity = (ent_neg_count == prop_neg_count)
        preemption_thresh = 0.56 if ent_same_polarity else 0.68

        if best_entailment >= preemption_thresh and best_ent_cand and (c_text.strip() not in best_ent_cand and best_ent_cand.strip() not in c_text):
            if prop_subj is not None:
                if c_subj is None or c_subj[1].lower() != prop_subj[1].lower() or not is_explicit_neg:
                    return True
            else:
                if not (is_explicit_neg and c_contra >= 0.75 and c_contra > c_ent and c_ent < 0.15):
                    return True

        # Require >= 2 distinctive content-token overlap for affirmative-vs-affirmative prose
        # before evaluating Reverse NLI or flagging contradictions
        is_prop_explicit_neg = bool(re.search(neg_regex, prop))
        target_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
        if (
            prop_subj is None
            and c_subj is None
            and not is_explicit_neg
            and not is_prop_explicit_neg
            and len(target_prop_toks) >= 2
            and len(c_tokens & target_prop_toks) < 2
        ):
            return True

        # Strengthen Affirmative-vs-Affirmative Contradiction Guard on Prose Propositions:
        incompat_cue_pattern = r'(?i)\b(?:not|never|no|none|neither|nor|cannot|can\'t|won\'t|don\'t|doesn\'t|didn\'t|isn\'t|aren\'t|wasn\'t|weren\'t|without|impossible|false|incorrect|wrong|invalid|undecidable|uncomputable|intractable|non-regular|non-context-free)\b'
        has_incompat_cue = bool(re.search(incompat_cue_pattern, c_text) or re.search(incompat_cue_pattern, prop))
        if prop_subj is None and c_subj is None and not has_incompat_cue:
            base_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in (c_tokens & target_prop_toks)}
            has_sig_overlap = len(base_overlap) >= 2 or (len(base_overlap) >= 1 and len(target_prop_toks) <= 2)
            if not (c_contra >= 0.88 and c_ent < 0.08 and has_sig_overlap):
                return True
        return False

    @classmethod
    def _demonstrated_prop_contradicted(
        cls,
        *,
        c_contra,
        c_ent,
        c_text,
        c_tokens,
        contradictions_found,
        distinctive_prop_tokens,
        is_explicit_neg,
        known_table_headers,
        prop,
        prop_tokens,
    ) -> bool:
        """
        For a proposition the answer demonstrates: only an explicit negation with a strong
        contradiction, or a verified affirmative misconception, counts as a contradiction.
        """
        if is_explicit_neg and c_contra >= 0.75 and c_contra > c_ent and c_ent < 0.15:
            rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
            if rev_nli["contradiction"] >= 0.35:
                cand = c_text
                contradictions_found.append(
                    f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                )
                return True
        # Affirmative misconception check even when is_prop_demonstrated is True:
        rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
        if (
            (c_contra >= 0.03 and c_contra > c_ent and rev_nli["contradiction"] >= 0.85 and rev_nli["contradiction"] > rev_nli["entailment"] and rev_nli["entailment"] < 0.15)
            or (c_contra >= 0.48 and c_contra > c_ent and rev_nli["contradiction"] >= 0.45)
        ):
            # Guard A: Conditional / Contrapositive Framing Guard
            has_conditional = bool(re.search(r'(?i)\b(without|unless|absent|if\s+not)\b', c_text))
            dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
            base_dist_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in (c_tokens & dist_prop_toks)}
            is_contrapositive = has_conditional and len(base_dist_overlap) >= 3 and c_contra < 0.35

            # Guard B: Multi-Clause Contrastive Proposition Guard
            contrast_clauses = [cl.strip() for cl in re.split(r'(?i)\b(?:whereas|while|unlike|but)\b', prop) if len(cl.strip()) > 8]
            is_contrast_subclause_entailed = False
            if len(contrast_clauses) >= 2:
                for cl in contrast_clauses:
                    cl_r = ModelsLoader._nli_cache.get((c_text, cl))
                    if cl_r is None:
                        cl_r = cls._predict_nli_batch([(c_text, cl)], known_table_headers)[0]
                    if cl_r["entailment"] >= 0.60 and cl_r["entailment"] > cl_r["contradiction"]:
                        is_contrast_subclause_entailed = True
                        break

            if is_contrapositive or is_contrast_subclause_entailed:
                return False

            has_polarity_inversion = bool(re.search(
                r'(?i)\b(only|never|cannot|can\'t|without|always|exclusively|same\s+key|ignore|reject|pull[\s-]+power|unplug)\b',
                c_text
            ))
            if (has_polarity_inversion or rev_nli["contradiction"] >= 0.85) and not (c_ent >= 0.72):
                cand = c_text
                contradictions_found.append(
                    f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                )
                return True
        return False

    @classmethod
    def _undemonstrated_prop_contradicted(
        cls,
        *,
        c_contra,
        c_ent,
        c_text,
        c_tokens,
        contradictions_found,
        distinctive_prop_tokens,
        is_explicit_neg,
        known_table_headers,
        prop,
        prop_tokens,
    ) -> bool:
        """
        For a proposition the answer does not demonstrate: conditional and contrastive
        framings are not contradictions; explicit negations and affirmative misconceptions
        need forward and reverse NLI agreement.
        """
        # Otherwise, proposition was not strongly demonstrated:
        # Guard A: Conditional / Contrapositive Framing Guard
        has_conditional = bool(re.search(r'(?i)\b(without|unless|absent|if\s+not)\b', c_text))
        dist_prop_toks = distinctive_prop_tokens if distinctive_prop_tokens else prop_tokens
        base_dist_overlap = {re.sub(r'(?:ing|ed|es|s)$', '', t) for t in (c_tokens & dist_prop_toks)}
        is_contrapositive = has_conditional and len(base_dist_overlap) >= 3 and c_contra < 0.35

        # Guard B: Multi-Clause Contrastive Proposition Guard
        contrast_clauses = [cl.strip() for cl in re.split(r'(?i)\b(?:whereas|while|unlike|but)\b', prop) if len(cl.strip()) > 8]
        is_contrast_subclause_entailed = False
        if len(contrast_clauses) >= 2:
            for cl in contrast_clauses:
                cl_r = ModelsLoader._nli_cache.get((c_text, cl))
                if cl_r is None:
                    cl_r = cls._predict_nli_batch([(c_text, cl)], known_table_headers)[0]
                if cl_r["entailment"] >= 0.60 and cl_r["entailment"] > cl_r["contradiction"]:
                    is_contrast_subclause_entailed = True
                    break

        if is_contrapositive or is_contrast_subclause_entailed:
            return False
        if is_explicit_neg:
            rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
            if (c_contra >= 0.48 and c_contra > c_ent and rev_nli["contradiction"] >= 0.35) or (
                c_contra >= 0.03
                and c_contra > c_ent
                and rev_nli["contradiction"] >= 0.85
                and rev_nli["contradiction"] > rev_nli["entailment"]
                and rev_nli["entailment"] < 0.15
            ):
                cand = c_text
                contradictions_found.append(
                    f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                )
                return True
        else:
            # Affirmative misconception:
            # Verified by Reverse NLI so partial elaborations (e.g. Student A on MBL with rev_nli < 0.30)
            # are not falsely penalized as contradictions
            rev_nli = cls._predict_nli_batch([(prop, c_text)], known_table_headers)[0]
            has_polarity_inversion = bool(re.search(
                r'(?i)\b(only|never|cannot|can\'t|without|always|exclusively|ignore|reject|pull[\s-]+power|unplug)\b',
                c_text
            ))
            is_rev_contra = (
                c_contra >= 0.10
                and c_contra > c_ent
                and rev_nli["contradiction"] >= 0.85
                and rev_nli["contradiction"] > rev_nli["entailment"]
                and rev_nli["entailment"] < 0.15
            )
            is_fwd_contra = (
                c_contra >= 0.85
                and c_contra > c_ent
                and c_ent < 0.15
                and (rev_nli["contradiction"] >= 0.35 or has_polarity_inversion)
            )

            if is_rev_contra or is_fwd_contra:
                # Rule 2C: If forward NLI is strongly entailed without polarity inversion,
                # do not flag as contradiction
                if c_ent >= 0.62 and not has_polarity_inversion and c_contra < 0.25:
                    return False
                if c_ent >= 0.72 and not has_polarity_inversion:
                    return False
                cand = c_text
                contradictions_found.append(
                    f"Student stated '{cand[:80]}...' which contradicts expected concept '{prop}'"
                )
                return True
        return False

    @classmethod
    def _citation_support(
        cls,
        *,
        augmented_distinctive_tokens,
        best_cand,
        best_ent_cand,
        cite_snippets,
        cite_tokens,
        ent_score,
        is_concept_grounded,
        is_contradiction,
        precomputed_cite_embs,
        prop_tokens,
        student_text,
    ):
        """
        Whether retrieved textbook citations support the proposition, lexically and semantically.

        Returns has_citation_verification.
        """
        # 4. Citation evidence verification: check lexical and semantic support from retrieved textbook citations
        has_citation_verification = False
        if (
            precomputed_cite_embs is not None
            and len(cite_snippets) > 0
            and is_concept_grounded
            and not is_contradiction
            and ent_score >= 0.35
        ):
            eval_cand_text = best_ent_cand or best_cand or student_text
            cand_tokens = cls._extract_content_tokens(eval_cand_text)
            cite_distinctive_tokens = cite_tokens & (augmented_distinctive_tokens if augmented_distinctive_tokens else prop_tokens)
            cite_token_overlap = cand_tokens & cite_distinctive_tokens

            cand_emb_single = ModelsLoader.encode_texts([eval_cand_text])[0]
            cite_sims = cosine_similarity([cand_emb_single], precomputed_cite_embs)[0]
            max_cite_sim = float(cite_sims.max()) if len(cite_sims) > 0 else 0.0

            if max_cite_sim >= 0.55 and len(cite_token_overlap) >= 2:
                has_citation_verification = True
        return has_citation_verification

    @classmethod
    def evaluate_criterion(
        cls,
        question: str,
        criterion_name: str,
        criterion_description: str,
        max_marks: float,
        model_answer: str,
        student_text: str,
        doc_scope: Optional[List[str]] = None,
        all_assessment_props: Optional[List[str]] = None,
        all_criteria_descriptions: Optional[Dict[str, str]] = None,
        relevant_excerpt: Optional[str] = None,
        precomputed_windows: Optional[List[str]] = None,
        precomputed_cand_embs: Optional[np.ndarray] = None,
        stage_timings: Optional[Dict[str, float]] = None,
        feedback_mode: Optional[str] = None,
        feedback_stats: Optional[Dict[str, Any]] = None,
        citations: Optional[List[EvidenceCitation]] = None,
        defer_llm_feedback: bool = False
    ) -> Tuple[CriterionGradingResult, List[EvidenceCitation]]:
        """
        Evaluates a single rubric criterion deterministically.
        """
        # Retrieve relevant institutional evidence if not provided
        t_ret0 = time.perf_counter()
        if citations is None:
            evidence_query = f"{question} {criterion_name} {criterion_description}"
            citations = HybridRetriever.retrieve_evidence(
                query=evidence_query,
                top_k=2,
                doc_scope=doc_scope
            )
        t_ret_ms = (time.perf_counter() - t_ret0) * 1000

        # Handle empty student answer contract
        if not student_text or not student_text.strip():
            if stage_timings is not None:
                stage_timings["retrieval_ms"] = t_ret_ms
                stage_timings["scoring_ms"] = 0.0
                stage_timings["feedback_ms"] = 0.0
            return cls._empty_answer_result(criterion_name, criterion_description, max_marks, citations), citations

        t_score0 = time.perf_counter()
        student_sentences = cls._split_sentences(student_text)
        if precomputed_windows is not None and precomputed_cand_embs is not None:
            candidate_windows = precomputed_windows
            cand_embs = precomputed_cand_embs
        else:
            candidate_windows = cls._build_candidate_windows(student_text, student_sentences)
            cand_embs = ModelsLoader.encode_texts(candidate_windows)

        # Extract authoritative substantive propositions (administrative instructions filtered)
        target_propositions = cls._extract_propositions(criterion_description, model_answer)

        # Extract model answer auxiliary propositions and key terminology
        model_propositions = cls._extract_model_answer_propositions(model_answer)
        # Check for enumeration list (e.g. applications, examples)
        enum_items, is_proportional = cls._extract_enumeration_items(criterion_description)

        proposition_multipliers = []
        contradictions_found = []
        missing_concepts = []
        present_concepts = []
        matched_excerpt_windows: List[str] = []
        model_aligned_only_props: Set[str] = set()
        model_aligned_props = model_aligned_only_props
        demonstrated_props: Set[str] = set()
        prop_mult_map: Dict[str, float] = {}
        prop_max_rev_contra: Dict[str, Tuple[float, str]] = {}

        q_tokens = cls._extract_content_tokens(question)
        student_tokens = cls._extract_content_tokens(student_text)

        # Precompute citation embeddings once per criterion to avoid redundant encodings
        cite_snippets = [c.snippet for c in citations if c.snippet and c.snippet.strip()] if citations else []
        cite_tokens = set().union(*(cls._extract_content_tokens(cs) for cs in cite_snippets)) - q_tokens if cite_snippets else set()
        precomputed_cite_embs = ModelsLoader.encode_texts(cite_snippets) if cite_snippets else None

        # Precompute embeddings of other criteria and all assessment propositions for isolation
        isolation_texts = cls._isolation_texts(
            criterion_name, target_propositions, all_criteria_descriptions, all_assessment_props
        )
        isolation_embs = ModelsLoader.encode_texts(isolation_texts) if isolation_texts else None

        # Precompute embeddings for all target propositions of this criterion
        target_prop_embs = ModelsLoader.encode_texts(target_propositions) if target_propositions else None

        # Precompute embeddings for all model answer auxiliary propositions in a single batch
        model_prop_embs = ModelsLoader.encode_texts(model_propositions) if model_propositions else None
        model_prop_emb_map = {mp: model_prop_embs[i] for i, mp in enumerate(model_propositions)} if model_prop_embs is not None else {}

        # Vectorized Batch NLI Optimization:
        # Pre-collect all forward pairs (cand, prop) and (cand, aligned_model_prop) across all target propositions
        num_sentences = len(student_sentences)
        known_table_headers = cls._known_table_headers(target_propositions, all_assessment_props, student_sentences)

        prop_precomputed, fwd_pairs_to_batch = cls._collect_forward_nli_pairs(
            target_propositions=target_propositions,
            target_prop_embs=target_prop_embs,
            model_propositions=model_propositions,
            model_prop_emb_map=model_prop_emb_map,
            candidate_windows=candidate_windows,
            cand_embs=cand_embs,
            student_sentences=student_sentences,
            num_sentences=num_sentences,
            student_tokens=student_tokens,
            q_tokens=q_tokens,
            isolation_texts=isolation_texts,
            isolation_embs=isolation_embs,
            known_table_headers=known_table_headers,
            criterion_name=criterion_name,
            criterion_description=criterion_description,
            all_criteria_descriptions=all_criteria_descriptions,
        )

        # ONE batch call for all forward pairs across the entire criterion
        if fwd_pairs_to_batch:
            cls._predict_nli_batch(fwd_pairs_to_batch, known_table_headers)

        # Vectorized Batch NLI: Pre-collect Reverse NLI pairs across all target propositions
        rev_pairs_to_batch = cls._collect_reverse_nli_pairs(
            prop_precomputed=prop_precomputed,
            candidate_windows=candidate_windows,
            student_sentences=student_sentences,
            num_sentences=num_sentences,
            q_tokens=q_tokens,
            known_table_headers=known_table_headers,
            is_proportional=is_proportional,
        )

        # ONE batch call for all Reverse NLI pairs across the entire criterion
        if rev_pairs_to_batch:
            cls._predict_nli_batch(rev_pairs_to_batch, known_table_headers)

        for meta in prop_precomputed:
            cls._evaluate_proposition(
                meta=meta,
                all_criteria_descriptions=all_criteria_descriptions,
                cand_embs=cand_embs,
                candidate_windows=candidate_windows,
                cite_snippets=cite_snippets,
                cite_tokens=cite_tokens,
                contradictions_found=contradictions_found,
                criterion_description=criterion_description,
                criterion_name=criterion_name,
                demonstrated_props=demonstrated_props,
                enum_items=enum_items,
                is_proportional=is_proportional,
                known_table_headers=known_table_headers,
                matched_excerpt_windows=matched_excerpt_windows,
                missing_concepts=missing_concepts,
                model_aligned_only_props=model_aligned_only_props,
                num_sentences=num_sentences,
                precomputed_cite_embs=precomputed_cite_embs,
                present_concepts=present_concepts,
                prop_max_rev_contra=prop_max_rev_contra,
                prop_mult_map=prop_mult_map,
                proposition_multipliers=proposition_multipliers,
                q_tokens=q_tokens,
                student_sentences=student_sentences,
                student_text=student_text,
            )

        # Post-Contradiction Verification for Auxiliary Model-Aligned Propositions:
        # If any proposition was demonstrated solely via aligned_model_props, but was flagged
        # in contradictions_found or matched a student candidate with Reverse NLI contradiction >= 0.70,
        # revoke its demonstrated status so swapped/contradicted rows never retain leaked credit.
        cls._revoke_contradicted_model_aligned_props(
            model_aligned_only_props=model_aligned_only_props,
            prop_max_rev_contra=prop_max_rev_contra,
            demonstrated_props=demonstrated_props,
            prop_mult_map=prop_mult_map,
            present_concepts=present_concepts,
            missing_concepts=missing_concepts,
            contradictions_found=contradictions_found,
        )
        score = cls._score_criterion(
            criterion_name=criterion_name,
            criterion_description=criterion_description,
            max_marks=max_marks,
            student_text=student_text,
            student_sentences=student_sentences,
            target_propositions=target_propositions,
            proposition_multipliers=proposition_multipliers,
            prop_mult_map=prop_mult_map,
            enum_items=enum_items,
            is_proportional=is_proportional,
            present_concepts=present_concepts,
            missing_concepts=missing_concepts,
            contradictions_found=contradictions_found,
            matched_excerpt_windows=matched_excerpt_windows,
        )
        semantic_coverage = score.semantic_coverage
        awarded_marks = score.awarded_marks
        awarded_percentage = score.awarded_percentage
        reason = score.reason
        present_concepts = score.present_concepts
        missing_concepts = score.missing_concepts
        contradictions_found = score.contradictions_found
        feedback_target_props = score.feedback_target_props

        # UCE cognitive metrics
        uce = cls._evaluate_uce(
            student_text=student_text,
            criterion_description=criterion_description,
            semantic_coverage=semantic_coverage,
            contradiction_count=len(contradictions_found)
        )

        # Ensure relevant_excerpt is established if not provided
        if relevant_excerpt is None:
            relevant_excerpt = cls._build_relevant_excerpt(
                student_text=student_text,
                student_sentences=student_sentences,
                target_propositions=target_propositions,
                matched_excerpt_windows=matched_excerpt_windows,
                cand_embs=cand_embs,
            )

        t_score_ms = (time.perf_counter() - t_score0) * 1000

        # LLM Feedback generation
        t_fb0 = time.perf_counter()
        feedback, crit_fb_stats = cls._criterion_feedback(
            question=question,
            criterion_name=criterion_name,
            criterion_description=criterion_description,
            max_marks=max_marks,
            awarded_marks=awarded_marks,
            student_text=student_text,
            contradictions_found=contradictions_found,
            missing_concepts=missing_concepts,
            present_concepts=present_concepts,
            target_propositions=target_propositions,
            feedback_target_props=feedback_target_props,
            relevant_excerpt=relevant_excerpt,
            citations=citations,
            all_criteria_descriptions=all_criteria_descriptions,
            feedback_mode=feedback_mode,
            defer_llm_feedback=defer_llm_feedback,
        )
        t_fb_ms = (time.perf_counter() - t_fb0) * 1000 if feedback_mode != "none" else 0.0

        if feedback_stats is not None:
            feedback_stats.update(crit_fb_stats)

        if stage_timings is not None:
            stage_timings["retrieval_ms"] = t_ret_ms
            stage_timings["scoring_ms"] = t_score_ms
            stage_timings["feedback_ms"] = t_fb_ms
            stage_timings["ollama_called"] = crit_fb_stats.get("ollama_called", False)
            if crit_fb_stats.get("needs_llm_feedback", False):
                stage_timings["needs_llm_feedback"] = True

        result = CriterionGradingResult(
            criterion_name=criterion_name,
            max_marks=max_marks,
            awarded_marks=awarded_marks,
            awarded_percentage=awarded_percentage,
            reason=reason,
            feedback=feedback,
            contradictions_detected=contradictions_found,
            missing_concepts=missing_concepts[:3],
            present_concepts=present_concepts[:3],
            uce_signals=uce,
            supporting_citations=citations
        )
        if crit_fb_stats.get("needs_llm_feedback", False):
            setattr(result, "_needs_llm_feedback", True)
        return result, citations

    _evaluate_criterion = evaluate_criterion

    @classmethod
    def grade_submission(
        cls,
        assessment: AssessmentResponse,
        student_text: str,
        submission_type: str = "text",
        submission_filename: Optional[str] = None,
        feedback_mode: Optional[str] = None,
        defer_llm_feedback: bool = False
    ) -> GradingResponse:
        """
        Main grading pipeline for both pasted text and file uploads.
        """
        student_text = TableLinearizer.linearize_markdown_tables(student_text or "")

        # Multi-question assessment check: auto-delegate if multiple questions exist
        if hasattr(assessment, "questions") and assessment.questions and len(assessment.questions) > 1:
            return cls.grade_multi_question_submission(
                assessment=assessment,
                student_text=student_text,
                submission_type=submission_type,
                submission_filename=submission_filename,
                feedback_mode=feedback_mode
            )

        t_overall_start = time.perf_counter()

        effective_feedback_mode = (feedback_mode or settings.FEEDBACK_MODE).lower()
        if effective_feedback_mode not in ("hybrid", "llm", "none"):
            effective_feedback_mode = "hybrid"

        # Determine doc scope
        doc_scope = None
        if assessment.doc_scope and assessment.doc_scope != "ALL":
            doc_scope = [d.strip() for d in assessment.doc_scope.split(",") if d.strip()]

        criterion_breakdowns: List[CriterionGradingResult] = []
        all_citations: List[EvidenceCitation] = []
        review_reasons: List[str] = []

        total_awarded = 0.0

        t_prep0 = time.perf_counter()
        all_assessment_props = [
            p for c in assessment.criteria
            for p in cls._extract_propositions(c.description, assessment.model_answer)
        ]
        all_criteria_descriptions = {c.name: c.description for c in assessment.criteria}
        criterion_excerpts = cls._extract_criterion_excerpts(student_text, assessment.criteria)

        candidate_windows = []
        cand_embs = None
        if student_text and student_text.strip():
            student_sentences = cls._split_sentences(student_text)
            candidate_windows = cls._build_candidate_windows(student_text, student_sentences)
            cand_embs = ModelsLoader.encode_texts(candidate_windows)
        t_prep_ms = (time.perf_counter() - t_prep0) * 1000

        total_retrieval_ms = 0.0
        total_scoring_ms = 0.0
        total_feedback_ms = 0.0
        total_ollama_calls = 0
        criteria_to_batch: List[Dict[str, Any]] = []

        for crit in assessment.criteria:
            crit_timings = {}
            crit_res, citations = cls.evaluate_criterion(
                question=assessment.question,
                criterion_name=crit.name,
                criterion_description=crit.description,
                max_marks=crit.max_marks,
                model_answer=assessment.model_answer,
                student_text=student_text,
                doc_scope=doc_scope,
                all_assessment_props=all_assessment_props,
                all_criteria_descriptions=all_criteria_descriptions,
                relevant_excerpt=criterion_excerpts.get(crit.name, student_text),
                precomputed_windows=candidate_windows if candidate_windows else None,
                precomputed_cand_embs=cand_embs,
                stage_timings=crit_timings,
                feedback_mode=effective_feedback_mode,
                defer_llm_feedback=True
            )
            total_retrieval_ms += crit_timings.get("retrieval_ms", 0.0)
            total_scoring_ms += crit_timings.get("scoring_ms", 0.0)
            total_feedback_ms += crit_timings.get("feedback_ms", 0.0)
            if crit_timings.get("ollama_called", False):
                total_ollama_calls += 1

            criterion_breakdowns.append(crit_res)
            total_awarded += crit_res.awarded_marks
            all_citations.extend(citations)

            if crit_res.contradictions_detected:
                review_reasons.append(f"Contradiction detected in {crit.name}")

            if getattr(crit_res, "_needs_llm_feedback", False):
                criteria_to_batch.append({
                    "criterion_id": crit.name,
                    "criterion_name": crit.name,
                    "question": assessment.question,
                    "criterion_description": crit.description,
                    "awarded_marks": crit_res.awarded_marks,
                    "max_marks": crit_res.max_marks,
                    "student_excerpt": criterion_excerpts.get(crit.name, student_text),
                    "contradictions": crit_res.contradictions_detected,
                    "missing_concepts": crit_res.missing_concepts,
                    "present_concepts": crit_res.present_concepts,
                    "citations": citations,
                    "all_criteria_descriptions": all_criteria_descriptions,
                    "is_submission_irrelevant": LLMFeedbackService._is_submission_irrelevant(
                        student_text=student_text,
                        question=assessment.question,
                        all_criteria_descriptions=all_criteria_descriptions
                    )
                })

        # Run single consolidated batch feedback for criteria needing LLM feedback (if not deferred to parent)
        batch_feedback_ran = False
        if criteria_to_batch and not defer_llm_feedback and effective_feedback_mode != "none":
            t_batch0 = time.perf_counter()
            batch_fb_map = LLMFeedbackService.generate_batch_criteria_feedback(
                criteria_to_batch,
                feedback_mode=effective_feedback_mode
            )
            t_batch_ms = (time.perf_counter() - t_batch0) * 1000
            total_feedback_ms += t_batch_ms
            total_ollama_calls += 1
            batch_feedback_ran = True
            for cb in criterion_breakdowns:
                if cb.criterion_name in batch_fb_map:
                    cb.feedback = batch_fb_map[cb.criterion_name]

        # Deduplicate citations by document_id + snippet
        unique_citations = []
        seen_snippets = set()
        for c in all_citations:
            key = (c.document_id, c.snippet[:50])
            if key not in seen_snippets:
                seen_snippets.add(key)
                unique_citations.append(c)

        total_score = round(min(assessment.total_marks, max(0.0, total_awarded)), 2)
        has_contra = any(len(c.contradictions_detected) > 0 for c in criterion_breakdowns)
        all_present_empty = all(len(c.present_concepts) == 0 for c in criterion_breakdowns)
        max_cand_sim = float(cosine_similarity(ModelsLoader.encode_texts(all_assessment_props), cand_embs).max()) if (cand_embs is not None and len(cand_embs) > 0 and all_assessment_props) else 0.0

        # Flag for teacher review if citations are insufficient or contradictions occurred
        requires_teacher_review = False
        has_kb_docs = False
        try:
            has_kb_docs = VectorStore.get_collection().count() > 0
        except Exception:
            has_kb_docs = False

        if has_kb_docs and doc_scope is not None and not unique_citations and len(student_text.strip()) > 20 and total_score > 0.0:
            requires_teacher_review = True
            review_reasons.append("No supporting institutional evidence was retrieved from the knowledge base.")
        if has_contra:
            requires_teacher_review = True

        # Guard C: Zero-Grounding Off-Topic Submission Guard
        if total_score == 0.0 and (not has_contra or (all_present_empty and max_cand_sim < 0.45)):
            requires_teacher_review = False
            review_reasons = []
        percentage = round((total_score / assessment.total_marks) * 100, 1) if assessment.total_marks > 0 else 0.0

        if effective_feedback_mode == "none":
            overall_feedback = ""
        elif not student_text or not student_text.strip():
            overall_feedback = "No answer was submitted for this question."
        elif total_score >= assessment.total_marks * 0.95 - 1e-4 and len(review_reasons) == 0:
            overall_feedback = "Comprehensive and accurate response. All core concepts across all criteria were thoroughly demonstrated."
        else:
            use_llm_for_overall = not defer_llm_feedback and not bool(criteria_to_batch) and not batch_feedback_ran
            overall_feedback = LLMFeedbackService.generate_overall_feedback(
                question=assessment.question,
                total_score=total_score,
                max_score=assessment.total_marks,
                review_reasons=review_reasons,
                feedback_mode="deterministic" if not use_llm_for_overall else effective_feedback_mode,
                criterion_breakdowns=criterion_breakdowns,
                use_llm=use_llm_for_overall
            )

        # Five-Lens Cognitive Evaluation & Shannon Entropy
        overall_entropy = round(cls._calculate_shannon_entropy(student_text), 2)
        if criterion_breakdowns:
            avg_understanding = sum(c.uce_signals.understanding for c in criterion_breakdowns if c.uce_signals) / len(criterion_breakdowns)
            avg_coherence = sum(c.uce_signals.clarity for c in criterion_breakdowns if c.uce_signals) / len(criterion_breakdowns)
            avg_expression = sum(c.uce_signals.expression for c in criterion_breakdowns if c.uce_signals) / len(criterion_breakdowns)
        else:
            avg_understanding = 0.0
            avg_coherence = 0.0
            avg_expression = 0.0

        concept_coverage = round(percentage / 100.0, 2)
        evidence_use = round(min(1.0, len(unique_citations) / max(1, len(assessment.criteria))), 2)

        five_lenses = {
            "understanding": round(avg_understanding, 2),
            "concept_coverage": concept_coverage,
            "evidence_use": evidence_use,
            "coherence": round(avg_coherence, 2),
            "expression": round(avg_expression, 2)
        }

        # Provenance audit block
        text_hash = hashlib.sha256(student_text.encode("utf-8")).hexdigest()
        provenance = {
            "text_sha256": text_hash,
            "submission_type": submission_type,
            "submission_filename": submission_filename,
            "feedback_mode": effective_feedback_mode,
            "ollama_calls": total_ollama_calls,
            "embedding_model": settings.EMBEDDING_MODEL_NAME,
            "reranker_model": settings.RERANKER_MODEL_NAME,
            "nli_model": settings.NLI_MODEL_NAME,
            "total_citations_analyzed": len(unique_citations),
            "shannon_entropy": overall_entropy,
            "five_lens_cognitive_evaluation": five_lenses
        }

        raw_response = GradingResponse(
            assessment_id=assessment.id,
            assessment_title=assessment.title,
            total_score=total_score,
            max_score=assessment.total_marks,
            percentage=percentage,
            criterion_breakdown=criterion_breakdowns,
            overall_feedback=overall_feedback,
            requires_teacher_review=requires_teacher_review,
            review_reasons=review_reasons,
            citations=unique_citations[:5],
            provenance=provenance
        )

        t_sanit0 = time.perf_counter()
        sanitized_response = cls.validate_and_sanitize_response(raw_response, assessment, student_text)
        t_sanit_ms = (time.perf_counter() - t_sanit0) * 1000
        t_total_ms = (time.perf_counter() - t_overall_start) * 1000

        stage_durations = {
            "text_preparation_ms": round(t_prep_ms, 2),
            "retrieval_ms": round(total_retrieval_ms, 2),
            "numerical_scoring_ms": round(total_scoring_ms, 2),
            "feedback_generation_ms": round(total_feedback_ms, 2),
            "sanitization_ms": round(t_sanit_ms, 2),
            "total_grading_ms": round(t_total_ms, 2),
            "ollama_calls": total_ollama_calls
        }
        sanitized_response.provenance["stage_durations"] = stage_durations

        logger.info(
            f"[Grading Pipeline] Graded submission '{submission_filename or submission_type}' "
            f"score={total_score:.2f}/{assessment.total_marks:.2f} ({percentage:.1f}%) "
            f"total_ms={t_total_ms:.1f} stages={stage_durations}"
        )

        return sanitized_response

    @classmethod
    def validate_and_sanitize_response(
        cls,
        response: GradingResponse,
        assessment: AssessmentResponse,
        student_text: str
    ) -> GradingResponse:
        """
        Validates the entire final response object before returning to API caller or saving to DB.
        Ensures NO criterion contains inconsistent or rejected feedback.
        Numerical scores and marks are NEVER altered.
        """
        if response.provenance and response.provenance.get("feedback_mode") == "none":
            return response
        all_criteria_descriptions = {c.name: c.description for c in assessment.criteria}
        q_tokens = LLMFeedbackService._get_criterion_tokens(assessment.question)
        sub_irrelevant = LLMFeedbackService._is_submission_irrelevant(
            student_text=student_text,
            question=assessment.question,
            all_criteria_descriptions=all_criteria_descriptions
        )

        for crit in response.criterion_breakdown:
            is_valid = LLMFeedbackService._is_feedback_consistent(
                feedback=crit.feedback,
                awarded_marks=crit.awarded_marks,
                max_marks=crit.max_marks,
                criterion_name=crit.criterion_name,
                all_criteria_descriptions=all_criteria_descriptions,
                clean_missing=crit.missing_concepts,
                clean_present=crit.present_concepts,
                student_text=student_text,
                context_stopwords=q_tokens
            )
            if not is_valid:
                fallback = LLMFeedbackService._get_deterministic_fallback(
                    awarded_marks=crit.awarded_marks,
                    max_marks=crit.max_marks,
                    clean_contradictions=crit.contradictions_detected,
                    clean_missing=crit.missing_concepts,
                    clean_present=crit.present_concepts,
                    criterion_name=crit.criterion_name,
                    is_submission_irrelevant=sub_irrelevant
                )
                if LLMFeedbackService._is_feedback_consistent(
                    feedback=fallback,
                    awarded_marks=crit.awarded_marks,
                    max_marks=crit.max_marks,
                    criterion_name=crit.criterion_name,
                    all_criteria_descriptions=all_criteria_descriptions,
                    clean_missing=crit.missing_concepts,
                    clean_present=crit.present_concepts,
                    student_text=student_text,
                    context_stopwords=q_tokens
                ):
                    crit.feedback = fallback
                else:
                    crit.feedback = f"Feedback is currently unavailable for '{crit.criterion_name}'. Please refer to the assigned score ({crit.awarded_marks:.2f}/{crit.max_marks:.2f}) and rubric requirements."

        return response

    @classmethod
    def grade_multi_question_submission(
        cls,
        assessment: AssessmentResponse,
        student_text: str,
        submission_type: str = "text",
        submission_filename: Optional[str] = None,
        feedback_mode: Optional[str] = None
    ) -> GradingResponse:
        """
        Multi-question grading orchestrator.
        Segments submission text into per-question answer blocks and evaluates each question
        in complete isolation, eliminating cross-question contradiction interference and
        scoping evidence retrieval.
        """
        student_text = TableLinearizer.linearize_markdown_tables(student_text or "")
        t_overall_start = time.perf_counter()

        effective_feedback_mode = (feedback_mode or settings.FEEDBACK_MODE).lower()
        if effective_feedback_mode not in ("hybrid", "llm", "none"):
            effective_feedback_mode = "hybrid"

        questions = assessment.questions or []
        slices = AnswerSegmenter.segment_submission(student_text, questions)

        question_grading_results: List[QuestionGradingResult] = []
        sub_responses: List[GradingResponse] = []

        for idx, q in enumerate(questions):
            qid = getattr(q, "id", None) or str(getattr(q, "question_order", idx + 1))
            q_order = getattr(q, "question_order", idx + 1)
            q_text = getattr(q, "question_text", "")
            q_model_ans = getattr(q, "model_answer", None) or ""
            q_criteria = getattr(q, "criteria", []) or []

            # If criteria not embedded on q, look up from assessment.criteria
            if not q_criteria and assessment.criteria:
                q_criteria = [c for c in assessment.criteria if getattr(c, "question_id", None) == str(qid)]

            q_marks = float(getattr(q, "max_marks", 0.0) or 0.0)
            if q_marks <= 0.0 and q_criteria:
                q_marks = sum(c.max_marks for c in q_criteria)

            q_slice = slices.get(str(qid), "")

            sub_assessment = AssessmentResponse(
                id=assessment.id,
                title=f"{assessment.title} - Question {q_order}",
                question=q_text,
                model_answer=q_model_ans,
                total_marks=q_marks,
                doc_scope=assessment.doc_scope,
                created_at=assessment.created_at,
                updated_at=assessment.updated_at,
                criteria=q_criteria,
                questions=None
            )

            sub_res = cls.grade_submission(
                assessment=sub_assessment,
                student_text=q_slice,
                submission_type=submission_type,
                submission_filename=submission_filename,
                feedback_mode=effective_feedback_mode,
                defer_llm_feedback=True
            )
            sub_responses.append(sub_res)

            q_pct = round((sub_res.total_score / sub_res.max_score) * 100, 1) if sub_res.max_score > 0 else 0.0
            q_result = QuestionGradingResult(
                question_id=str(qid),
                question_order=q_order,
                question_text=q_text,
                model_answer=q_model_ans,
                student_answer_slice=q_slice,
                awarded_marks=sub_res.total_score,
                max_marks=sub_res.max_score,
                percentage=q_pct,
                criterion_breakdown=sub_res.criterion_breakdown,
                feedback=sub_res.overall_feedback,
                question_feedback=sub_res.overall_feedback,
                citations=sub_res.citations,
                requires_teacher_review=sub_res.requires_teacher_review,
                review_reasons=sub_res.review_reasons
            )
            question_grading_results.append(q_result)

        # Consolidated single batch feedback generation across all questions
        all_criteria_to_batch: List[Dict[str, Any]] = []
        for qr in question_grading_results:
            for cb in qr.criterion_breakdown:
                if getattr(cb, "_needs_llm_feedback", False):
                    desc = ""
                    for q in questions:
                        if getattr(q, "id", None) == qr.question_id or str(getattr(q, "question_order", None)) == qr.question_id:
                            for c in (getattr(q, "criteria", []) or []):
                                if c.name == cb.criterion_name:
                                    desc = c.description
                                    break
                    if not desc and assessment.criteria:
                        for c in assessment.criteria:
                            if c.name == cb.criterion_name:
                                desc = c.description
                                break
                    all_criteria_to_batch.append({
                        "criterion_id": f"{qr.question_id}:{cb.criterion_name}",
                        "criterion_name": cb.criterion_name,
                        "question": qr.question_text,
                        "criterion_description": desc,
                        "awarded_marks": cb.awarded_marks,
                        "max_marks": cb.max_marks,
                        "student_excerpt": qr.student_answer_slice,
                        "contradictions": cb.contradictions_detected,
                        "missing_concepts": cb.missing_concepts,
                        "present_concepts": cb.present_concepts,
                        "citations": cb.supporting_citations or []
                    })

        batch_fb_duration_ms = 0.0
        batch_ollama_call_count = 0
        if all_criteria_to_batch and effective_feedback_mode != "none":
            t_batch0 = time.perf_counter()
            batch_fb_map = LLMFeedbackService.generate_batch_criteria_feedback(
                all_criteria_to_batch,
                feedback_mode=effective_feedback_mode
            )
            batch_fb_duration_ms = (time.perf_counter() - t_batch0) * 1000
            batch_ollama_call_count = 1
            for qr in question_grading_results:
                for cb in qr.criterion_breakdown:
                    cid = f"{qr.question_id}:{cb.criterion_name}"
                    if cid in batch_fb_map:
                        cb.feedback = batch_fb_map[cid]
                    elif cb.criterion_name in batch_fb_map:
                        cb.feedback = batch_fb_map[cb.criterion_name]

        # Aggregate scores across questions
        total_awarded = sum(qr.awarded_marks for qr in question_grading_results)
        total_max = sum(qr.max_marks for qr in question_grading_results)
        if total_max <= 0.0:
            total_max = assessment.total_marks

        total_score = round(min(total_max, max(0.0, total_awarded)), 2)
        percentage = round((total_score / total_max) * 100, 1) if total_max > 0 else 0.0

        all_criteria: List[CriterionGradingResult] = []
        all_citations: List[EvidenceCitation] = []
        all_review_reasons: List[str] = []

        agg_stage_durations = {
            "text_preparation_ms": 0.0,
            "retrieval_ms": 0.0,
            "numerical_scoring_ms": 0.0,
            "feedback_generation_ms": round(batch_fb_duration_ms, 2),
            "sanitization_ms": 0.0,
            "total_grading_ms": 0.0,
            "ollama_calls": batch_ollama_call_count
        }

        for qr, sub_r in zip(question_grading_results, sub_responses):
            all_criteria.extend(qr.criterion_breakdown)
            all_citations.extend(qr.citations)
            all_review_reasons.extend(qr.review_reasons)

            sub_stages = sub_r.provenance.get("stage_durations", {}) if isinstance(sub_r.provenance, dict) else {}
            for k in agg_stage_durations:
                if k in sub_stages:
                    agg_stage_durations[k] += sub_stages[k]

        unique_citations: List[EvidenceCitation] = []
        seen_snippets = set()
        for c in all_citations:
            key = (c.document_id, c.snippet[:50])
            if key not in seen_snippets:
                seen_snippets.add(key)
                unique_citations.append(c)

        has_multi_contra = any(any(len(c.contradictions_detected) > 0 for c in qr.criterion_breakdown) for qr in question_grading_results)
        all_multi_present_empty = all(len(c.present_concepts) == 0 for c in all_criteria)
        has_positive_answer = any(qr.student_answer_slice.strip() and qr.awarded_marks > 0 for qr in question_grading_results)

        # Guard C: Zero-Grounding Off-Topic Multi-Question Guard
        if total_score == 0.0 and (not has_multi_contra or (all_multi_present_empty and not has_positive_answer)):
            requires_teacher_review = False
            all_review_reasons = []
        else:
            requires_teacher_review = any(qr.requires_teacher_review for qr in question_grading_results)

        if effective_feedback_mode == "none":
            overall_feedback = ""
        else:
            fb_parts = []
            for qr in question_grading_results:
                if not qr.student_answer_slice.strip():
                    fb_parts.append(f"Question {qr.question_order}: No answer was submitted (0.00/{qr.max_marks:.2f}).")
                elif qr.awarded_marks >= qr.max_marks * 0.95 - 1e-4:
                    fb_parts.append(f"Question {qr.question_order}: Fully addressed ({qr.awarded_marks:.2f}/{qr.max_marks:.2f}).")
                else:
                    fb_parts.append(f"Question {qr.question_order}: Partially addressed ({qr.awarded_marks:.2f}/{qr.max_marks:.2f}). {qr.question_feedback}")
            overall_feedback = " ".join(fb_parts)

        # Shannon entropy & Five lenses across submission
        overall_entropy = round(cls._calculate_shannon_entropy(student_text), 2)
        if all_criteria:
            avg_understanding = sum(c.uce_signals.understanding for c in all_criteria if c.uce_signals) / len(all_criteria)
            avg_coherence = sum(c.uce_signals.clarity for c in all_criteria if c.uce_signals) / len(all_criteria)
            avg_expression = sum(c.uce_signals.expression for c in all_criteria if c.uce_signals) / len(all_criteria)
        else:
            avg_understanding = 0.0
            avg_coherence = 0.0
            avg_expression = 0.0

        concept_coverage = round(percentage / 100.0, 2)
        evidence_use = round(min(1.0, len(unique_citations) / max(1, len(all_criteria))), 2)

        five_lenses = {
            "understanding": round(avg_understanding, 2),
            "concept_coverage": concept_coverage,
            "evidence_use": evidence_use,
            "coherence": round(avg_coherence, 2),
            "expression": round(avg_expression, 2)
        }

        t_total_ms = (time.perf_counter() - t_overall_start) * 1000
        agg_stage_durations["total_grading_ms"] = round(t_total_ms, 2)
        for k in ["text_preparation_ms", "retrieval_ms", "numerical_scoring_ms", "feedback_generation_ms", "sanitization_ms"]:
            agg_stage_durations[k] = round(agg_stage_durations[k], 2)

        text_hash = hashlib.sha256(student_text.encode("utf-8")).hexdigest()
        provenance = {
            "text_sha256": text_hash,
            "submission_type": submission_type,
            "submission_filename": submission_filename,
            "feedback_mode": effective_feedback_mode,
            "ollama_calls": agg_stage_durations["ollama_calls"],
            "embedding_model": settings.EMBEDDING_MODEL_NAME,
            "reranker_model": settings.RERANKER_MODEL_NAME,
            "nli_model": settings.NLI_MODEL_NAME,
            "total_citations_analyzed": len(unique_citations),
            "shannon_entropy": overall_entropy,
            "five_lens_cognitive_evaluation": five_lenses,
            "stage_durations": agg_stage_durations,
            "question_results": [qr.model_dump() for qr in question_grading_results]
        }

        response = GradingResponse(
            assessment_id=assessment.id,
            assessment_title=assessment.title,
            total_score=total_score,
            max_score=total_max,
            percentage=percentage,
            criterion_breakdown=all_criteria,
            overall_feedback=overall_feedback,
            requires_teacher_review=requires_teacher_review,
            review_reasons=list(dict.fromkeys(all_review_reasons)),
            citations=unique_citations[:5],
            provenance=provenance,
            question_results=question_grading_results
        )

        logger.info(
            f"[Multi-Question Pipeline] Graded {len(questions)} questions for '{submission_filename or submission_type}' "
            f"score={total_score:.2f}/{total_max:.2f} ({percentage:.1f}%) "
            f"total_ms={t_total_ms:.1f} stages={agg_stage_durations}"
        )

        return response
