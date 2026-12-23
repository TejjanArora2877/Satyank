"""
Answer and rubric text: sentences, propositions, content tokens, enumerations,
candidate windows and criterion excerpts.

Part of GradingEngine (see engine.py); methods are called through cls.
"""
import re
from typing import List, Dict, Any, Tuple, Optional, Set

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

from backend.app.services.models_loader import ModelsLoader
from backend.app.services.llm_feedback import LLMFeedbackService
from backend.app.services.table_linearizer import TableLinearizer


class PropositionsMixin:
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

    # "The answer must include relevant examples [and a neat diagram] [where appropriate]." asks for a kind of
    # content without naming any, unlike "... a definition of entropy" or "... examples of lossy compression".
    _GENERIC_CONTENT = (
        r'(?:(?:an?|the|some|any|all|its|proper|properly|relevant|suitable|appropriate|clear|clearly|neat|neatly|well|labell?ed|'
        r'correct|valid|real|real-life|real-world|practical|simple|specific|concrete|supporting|necessary|required|brief|'
        r'short|detailed|good|illustrative|basic|formal|numerical|worked|drawn)\s+)*'
        r'(?:examples?|illustrations?|diagrams?|figures?|sketch(?:es)?|graphs?|charts?|definitions?|formulae?|formulas|'
        r'equations?|headings?|steps|units|calculations?|workings?|introduction|conclusion|references|citations)'
    )
    _GENERIC_REQUIREMENT_PATTERN = re.compile(
        rf'(?i)\bthe\s+answer\s+must\s+(?:include|contain|mention)\s+{_GENERIC_CONTENT}'
        rf'(?:\s*(?:,\s*(?:and\s+|or\s+)?|\band\s+|\bor\s+){_GENERIC_CONTENT})*'
        r'(?:\s+(?:(?:where(?:ver)?|when(?:ever)?|if|as)\s+(?:appropriate|applicable|needed|necessary|possible|relevant|required)'
        r'|to\s+(?:support|illustrate|justify|clarify)\b[^.]*))?[\s.]*$'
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
            # Only count/format requirements are marking instructions; "The answer must include the role of X"
            # states required content and is kept (its prefix is stripped by _clean_proposition).
            r'(?i)\bthe\s+answer\s+must\s+(include|contain|mention)\s+(?:at\s+least|a\s+minimum\s+of|no\s+more\s+than|\d+|one|two|three|four|five)\b',
        ]
        return any(re.search(p, text) for p in patterns) or bool(PropositionsMixin._GENERIC_REQUIREMENT_PATTERN.search(text))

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
            r'(?:explain|describe|state|identify|demonstrate|show|mention|discuss|include|contain|distinguish|differentiate|provide|cover)\s+(?:that|how|between)?\s*',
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
        # Without an instruction verb, only a bare noun phrase is rewritten: "The relationship between V and I
        # is linear." is a statement and is kept as it is.
        m_rel = re.match(r'(?i)^(?:explain|describe|discuss)?\s*(?:the\s+)?relationship\s+between\s+(.*?)(?:\.|$)', s)
        if m_rel and not re.match(r'(?i)^(?:explain|describe|discuss)\b', s) and re.search(r'(?i)\b(?:is|are|was|were)\b', m_rel.group(1)):
            m_rel = None
        if m_rel:
            s = f"{m_rel.group(1).strip()} are related concepts"

        # 'Explain the difference between A and B' -> 'A and B differ in scope and function'
        m_diff = re.match(r'(?i)^(?:explain|describe|discuss)?\s*(?:the\s+)?difference\s+between\s+(.*?)(?:\.|$)', s)
        if m_diff and not re.match(r'(?i)^(?:explain|describe|discuss)\b', s) and re.search(r'(?i)\b(?:is|are|was|were)\b', m_diff.group(1)):
            m_diff = None
        if m_diff:
            s = f"{m_diff.group(1).strip()} differ in scope and function"

        # General imperative prefix strip
        s = re.sub(r'(?i)^(?:explain|describe|discuss|detail|state|outline|clarify|elaborate\s+on)\s+', '', s)
        s = re.sub(r'(?i)^(?:explains?|describes?|states?|discusses?)\s+(?:how|that)\s+', '', s)
        s = re.sub(r'(?i)^(?:defines?|definition\s+of)\s+', '', s)
        # Only instructions ("List the ...", "Names valid ..."); "Lists are mutable ..." is a statement about lists
        s = re.sub(r'(?i)^(?:identifies|identify|list|lists|name|names|provide|provides)\s+(?!(?:are|is|was|were|can|could|have|has|had|must|should|may|might|will|would|do|does|did|of|in|on)\b)valid\s+', 'Valid ', s)
        s = re.sub(r'(?i)^(?:identifies|identify|list|lists|name|names|provide|provides)\s+(?!(?:are|is|was|were|can|could|have|has|had|must|should|may|might|will|would|do|does|did|of|in|on)\b)(?:the\s+)?', 'The ', s)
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
                    elif re.match(r'(?i)^(an?|the)\s+', p2) and connector.startswith(("recognize", "consider")):
                        # "... and recognizes it as a X" -> "It is a X"; "... and identifies the next
                        # process" keeps its verb ("It identifies the next process")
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
        # Split on commas and "or"; split "and" only once, in the final segment ("A, B and C"),
        # so items such as "hold and wait" stay whole.
        raw_items = [it for it in re.split(r'[,;]|\bor\b', raw_list) if it.strip()]
        if raw_items:
            last = re.sub(r'^\s*and\s+', '', raw_items[-1].strip(), flags=re.IGNORECASE)
            head, sep, tail = last.rpartition(' and ')
            raw_items[-1:] = [head, tail] if sep and head.strip() else [last]
        items = [re.sub(r'^\s*(such as|including|e\.g\.?|applications in|and)\s+', '', it.strip(), flags=re.IGNORECASE).strip()
                 for it in raw_items]
        items = [it for it in items if len(it) > 3]

        is_proportional = bool(items) and (len(items) >= 3 or bool(re.search(r'(?i)\b(proportionately|partial marks|number and relevance|list some|applications|examples|tasks)\b', criterion_description)))
        return items, is_proportional

    @classmethod
    def _asks_for_explanation(cls, criterion_description: str) -> bool:
        """True when the criterion asks for an explanation ("Explains how X works, including A, B and C")
        rather than a list. For such criteria the listed items are only part of what is required, so naming
        them is not enough; list requests ("Lists...", "Name...") and plain lists of examples are measured
        by item count."""
        asks_for_list = re.search(
            r'(?i)\b(?:proportionately|partial marks|number and relevance|list some|lists?|listing|names?|naming|enumerates?)\b',
            criterion_description)
        asks_to_explain = re.search(
            r'(?i)\b(?:explain|explains|explaining|describe|describes|describing|discuss|discusses|justify|justifies)\b',
            criterion_description)
        return bool(asks_to_explain) and not asks_for_list

    # Share of the marks for naming the listed items of an explanation criterion without explaining them
    BARE_LIST_COVERAGE = 0.5
    # Words that pad a list without explaining it ("There are many attacks today. All are very important.")
    LIST_PADDING_WORDS = frozenset(
        "there these those they them this that and for with are all any each both many most some several various "
        "different other such very also today main major common important dangerous useful known called named "
        "include includes included including use used uses example examples type types kind kinds following two "
        "three four five six seven eight nine ten first second third".split())

    @classmethod
    def _only_names_items(cls, matched_items: List[str], student_sentences: List[str], criterion_description: str) -> bool:
        """True when the answer names the listed items but says nothing about them: in and next to the sentences
        that mention them there is at most one word per item besides the criterion's own words."""
        named_in = [i for i, s in enumerate(student_sentences)
                    if any(cls._mentions_item(it, s) for it in matched_items)]
        nearby = {j for i in named_in for j in (i - 1, i, i + 1)} if named_in else range(len(student_sentences))
        text = " ".join(s for j, s in enumerate(student_sentences) if j in nearby).lower()
        said = set(re.findall(r'[a-z]{3,}', text)) & cls._extract_content_tokens(text)
        said -= cls._extract_content_tokens(" ".join([criterion_description, *matched_items])) | cls.LIST_PADDING_WORDS
        return len(said) <= len(matched_items)

    @staticmethod
    def _requires_every_item(criterion_description: str) -> bool:
        """True for "..., including A, B and C", which names what must be covered. "Such as A, B and C" and
        "including any two of A, B and C" only give a choice, of which three are enough."""
        intro = re.search(r'(?i)\b(such as|including|e\.g|for example|applications in|tasks in|examples in)\b\s*(\w*)',
                          criterion_description)
        return (bool(intro) and intro.group(1).lower() == "including" and not re.fullmatch(
            r'(?i)any|some|at|either|examples?|\d+|one|two|three|four|five', intro.group(2)))

    @staticmethod
    def _mentions_item(item: str, text: str) -> bool:
        """Whole-phrase match, so "wait" is not found inside "circular waiting"; a simple plural counts. The
        lookarounds (rather than \\b) also work for items that end in a bracket, such as "O(n log n)"."""
        item = item.lower().strip()
        if item.endswith("y"):
            phrase = re.escape(item[:-1]) + r'(?:y|ys|ies)'
        else:
            phrase = re.escape(item) + (r'(?:s|es)?' if item[-1:].isalpha() else '')
        return bool(re.search(rf'(?<!\w){phrase}(?!\w)', text.lower()))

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

            # Whole-phrase match or high semantic embedding match
            if cls._mentions_item(it, student_text) or best_sim >= 0.65:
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
