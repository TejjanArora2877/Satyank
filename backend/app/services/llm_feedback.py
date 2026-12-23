import time
import logging
import re
import json
import httpx
from typing import Optional, List, Dict, Any
from backend.app.config import settings
from backend.app.models import EvidenceCitation
from backend.app.services.preprocessor import Preprocessor

logger = logging.getLogger(__name__)

class LLMFeedbackService:
    _client: Optional[httpx.Client] = None

    @classmethod
    def get_client(cls) -> httpx.Client:
        if cls._client is None or cls._client.is_closed:
            cls._client = httpx.Client(
                timeout=settings.OLLAMA_TIMEOUT_SECONDS,
                limits=httpx.Limits(max_keepalive_connections=5, max_connections=10, keepalive_expiry=60.0)
            )
        return cls._client

    @classmethod
    def close_client(cls):
        if cls._client is not None and not cls._client.is_closed:
            cls._client.close()
            cls._client = None
    @staticmethod
    def _get_criterion_tokens(text: str, context_stopwords: Optional[set] = None) -> set:
        """Extracts substantive tokens (len >= 4, lowercase) excluding grammatical stop words."""
        if not text:
            return set()
        words = set(re.findall(r'[a-zA-Z]{4,}', text.lower()))
        stop = {
            "this", "that", "with", "from", "have", "more", "also", "some", "such",
            "than", "they", "them", "their", "should", "could", "would", "must",
            "about", "which", "where", "when", "what", "learning", "student",
            "answer", "criterion", "award", "marks", "explain", "describes",
            "identifies", "approach", "using", "uses", "used", "help", "helps",
            "describe", "valid", "system", "into", "these", "other", "well", "response",
            "including", "includes", "addressed", "requires", "requirement", "points"
        }
        if context_stopwords:
            stop = stop | {w.lower() for w in context_stopwords if len(w) >= 4}
        return words - stop

    @classmethod
    def _is_feedback_consistent(
        cls,
        feedback: str,
        awarded_marks: float,
        max_marks: float,
        criterion_name: Optional[str] = None,
        all_criteria_descriptions: Optional[Dict[str, str]] = None,
        clean_missing: Optional[List[str]] = None,
        clean_present: Optional[List[str]] = None,
        clean_contradictions: Optional[List[str]] = None,
        student_text: Optional[str] = None,
        context_stopwords: Optional[set] = None
    ) -> bool:
        """
        Validates whether LLM feedback is logically consistent with structured grading scores.
        """
        if not feedback or not feedback.strip():
            return False

        # 0. Completeness and truncation check: must not end abruptly or mid-sentence
        s_fb = feedback.strip()
        if not re.search(r'[.!?]["\'\)\]]*$', s_fb):
            logger.warning(f"Feedback rejected for '{criterion_name}': text lacks terminal punctuation (truncated).")
            return False
        if re.search(r'[,:;—–-]\s*$', s_fb):
            logger.warning(f"Feedback rejected for '{criterion_name}': text ends with trailing delimiter.")
            return False
        bare_fb = re.sub(r'[\s.!?\"\'\)\]]+$', '', s_fb).strip()
        if re.search(r'(?i)\b(?:and|or|but|such as|including|for example|e\.g\.|i\.e\.|with|without|that|which|to|of|in|at|by|from|as|like|the|a|an|named)\b$', bare_fb):
            logger.warning(f"Feedback rejected for '{criterion_name}': text ends with dangling connector or incomplete phrase.")
            return False
        if s_fb.count('"') % 2 != 0:
            logger.warning(f"Feedback rejected for '{criterion_name}': text contains unbalanced quotes (truncated quote).")
            return False

        fb_lower = feedback.lower()

        # 1. Full marks: must not suggest omissions, partial explanation, or needed additions
        if awarded_marks >= max_marks:
            forbidden_full = [
                "to receive full marks", "to earn full marks", "to receive", "to earn", "to get",
                "partially explained", "only partially", "partially", "only", "however",
                "missing", "omitted", "omits", "omit", "omission", "omissions", "omitting",
                "should have", "needed", "needs", "needing",
                "fails to", "failed to", "fails", "failed", "lacks", "lacked", "lacking", "incomplete",
                "consider adding", "consider incorporating", "could benefit", "could have",
                "could include", "could also", "would improve", "further improve", "additional",
                "did not", "does not include", "did not include", "did not mention", "does not mention",
                "not included", "not mentioned", "unmentioned", "unaddressed", "left out", "leaves out", "leaving out",
                "suggest expanding", "could expand", "expanding on", "you could add", "you could also",
                "you could mention", "consider expanding", "could further", "can expand", "can further",
                "suggest adding", "expand on", "expand upon", "is noted", "was noted", "are noted", "were noted",
                "noted as", "noting that", "gap", "gaps", "deficiency", "deficiencies", "deficit",
                "absent", "absence", "excluded", "excluding", "exclusion", "neglected", "neglecting"
            ]
            if any(f in fb_lower for f in forbidden_full):
                logger.warning(f"Feedback rejected for '{criterion_name}': full marks awarded but contains restrictive/omission phrasing.")
                return False

            if re.search(r'(?i)\b(?:omiss(?:ion|ions)|omit(?:ted|s|ting)?|miss(?:ing|ed)?|lack(?:s|ed|ing)?|absent|absence|unmentioned|unaddressed|incomplete|deficien(?:cy|t|cies)|gap(?:s)?|neglect(?:ed|ing)?)\b', feedback):
                logger.warning(f"Feedback rejected for '{criterion_name}': full marks awarded but regex matched omission terminology.")
                return False

            if re.search(r'(?i)\b(?:not|did not|does not|without|neither|nor)\s+(?:mention|include|provide|state|contain|address|identify|explain|describe)\b', feedback):
                logger.warning(f"Feedback rejected for '{criterion_name}': full marks awarded but regex matched negative statement.")
                return False

            if re.search(r'(?i)\b(?:is|was|are|were)\s+noted\b', feedback):
                logger.warning(f"Feedback rejected for '{criterion_name}': full marks awarded but regex matched 'is/was noted'.")
                return False

            # Invalidation of unmentioned illustrative examples in full marks feedback:
            if student_text and all_criteria_descriptions and criterion_name in all_criteria_descriptions:
                target_desc = all_criteria_descriptions[criterion_name]
                enum_match = re.search(r'(?i)\b(?:such as|for example|e\.g\.|including)\s+([^.]+)', target_desc)
                if enum_match:
                    example_items = [it.strip().lower() for it in re.split(r'[,;]|\band\b|\bor\b', enum_match.group(1)) if len(it.strip()) >= 3]
                    st_lower = student_text.lower()
                    for ex in example_items:
                        ex_tokens = [w for w in re.findall(r'[a-zA-Z]{4,}', ex) if w not in {"such", "with", "from", "that", "this", "some", "other", "valid", "tasks", "applications"}]
                        if ex_tokens and not any(t in st_lower for t in ex_tokens):
                            # The illustrative example was NOT in the student's text
                            if any(t in fb_lower for t in ex_tokens):
                                logger.warning(f"Feedback rejected for '{criterion_name}': full marks awarded but mentions unmentioned illustrative example token from '{ex}'.")
                                return False

        # 2. Zero marks / irrelevant response: must not claim student explained concepts
        elif awarded_marks == 0.0:
            forbidden_zero = [
                "you explained", "you partially explained", "you correctly",
                "you described how", "you have described", "partially addressed",
                "good foundational", "you noted", "you identified", "you mentioned"
            ]
            if any(f in fb_lower for f in forbidden_zero):
                return False

        # 3. If there are no missing concepts and no contradictions identified by the grading engine,
        # candidate feedback must NEVER assert or imply omissions or deficiencies.
        if not clean_missing and not clean_contradictions:
            forbidden_no_missing = [
                "missing", "omitted", "omits", "omit", "omission", "omissions", "omitting",
                "failed to", "did not", "does not", "not included", "not mentioned", "unmentioned", "unaddressed",
                "needed", "needs to", "needs", "needing", "lacks", "lacked", "lacking", "incomplete", "should have",
                "consider adding", "however", "only", "partially", "to receive full marks",
                "suggest expanding", "could expand", "expanding on", "you could add", "you could also",
                "you could mention", "consider expanding", "could further", "can expand", "can further",
                "suggest adding", "expand on", "expand upon", "is noted", "was noted", "are noted", "were noted",
                "noted as", "noting that", "gap", "gaps", "deficiency", "deficiencies", "deficit",
                "absent", "absence", "excluded", "excluding", "exclusion", "neglected", "neglecting"
            ]
            if any(f in fb_lower for f in forbidden_no_missing):
                logger.warning(
                    f"Feedback rejected for '{criterion_name}': "
                    f"missing_concepts is empty but feedback claims omissions or deficiencies."
                )
                return False

            if re.search(r'(?i)\b(?:omiss(?:ion|ions)|omit(?:ted|s|ting)?|miss(?:ing|ed)?|lack(?:s|ed|ing)?|absent|absence|unmentioned|unaddressed|incomplete|deficien(?:cy|t|cies)|gap(?:s)?|neglect(?:ed|ing)?)\b', feedback):
                logger.warning(f"Feedback rejected for '{criterion_name}': missing_concepts is empty but regex matched omission terminology.")
                return False

            if re.search(r'(?i)\b(?:not|did not|does not|without|neither|nor)\s+(?:mention|include|provide|state|contain|address|identify|explain|describe)\b', feedback):
                logger.warning(f"Feedback rejected for '{criterion_name}': missing_concepts is empty but regex matched negative statement.")
                return False

            if re.search(r'(?i)\b(?:is|was|are|were)\s+noted\b', feedback):
                logger.warning(f"Feedback rejected for '{criterion_name}': missing_concepts is empty but regex matched 'is/was noted'.")
                return False

        # 4. Invalidation of false omission claims for terms present in student text:
        if student_text:
            st_lower = student_text.lower()
            omission_matches = re.finditer(
                r'(?i)\b(?:did not|does not|failed to|fails to|omitted|omits|omission of|omissions of|missing|missed|lacks?|needs?(?:\s+to)?|needed(?:\s+to)?)\s+'
                r'(?:mention|include|state|describe|provide)?\s*([a-zA-Z\s-]+?)(?:[.,;]|\band\b|\bor\b|$)',
                feedback
            )
            for match in omission_matches:
                phrase = match.group(1).strip().lower()
                phrase_tokens = [w for w in re.findall(r'[a-zA-Z]{4,}', phrase) if w not in {"that", "this", "with", "from", "have", "more", "also", "some", "such"}]
                if phrase and len(phrase) >= 4 and phrase in st_lower:
                    logger.warning(
                        f"Feedback rejected for '{criterion_name}': "
                        f"claimed '{phrase}' was missing, but it is present in student text."
                    )
                    return False
                if len(phrase_tokens) >= 2 and all(tok in st_lower for tok in phrase_tokens):
                    logger.warning(
                        f"Feedback rejected for '{criterion_name}': "
                        f"claimed tokens '{phrase_tokens}' were missing, but all are present in student text."
                    )
                    return False

        # 5. Prevent false attribution of missing concepts:
        # If candidate feedback claims the student explained/described/mentioned concepts
        # that are actually missing and absent from the student's submission, reject it.
        if clean_missing and (student_text is not None or clean_present is not None):
            student_tokens = cls._get_criterion_tokens(student_text or "")
            present_tokens = cls._get_criterion_tokens(" ".join(clean_present or []))
            allowed_tokens = student_tokens | present_tokens

            for miss in clean_missing:
                miss_tokens = cls._get_criterion_tokens(miss, context_stopwords)
                unaddressed_tokens = miss_tokens - allowed_tokens
                if not unaddressed_tokens:
                    continue

                for tok in unaddressed_tokens:
                    clauses = re.split(r'[,;.!?]|\b(?:but|however|although|though|while|whereas|yet)\b', feedback, flags=re.IGNORECASE)
                    for clause in clauses:
                        has_negation = bool(re.search(
                            r'(?i)\b(?:failed|fails|omitted|omits|missing|missed|lacks|lacked|without|neither|nor|did not|does not|not|needs?|should have)\b',
                            clause
                        ))
                        if has_negation:
                            continue

                        tok_pattern = (
                            rf'(?i)\b(?:you|student|answer|submission|response)\b[^.?!]*\b'
                            rf'(?:correctly|accurately|well|clearly)?\s*'
                            rf'(?:explained|explains|described|describes|stated|states|identified|identifies|'
                            rf'noted|notes|mentioned|mentions|provided|provides|included|includes|discussed|discusses)\b'
                            rf'[^.?!]*\b{re.escape(tok)}\b'
                        )
                        if re.search(tok_pattern, clause):
                            logger.warning(
                                f"False attribution rejected for '{criterion_name}': "
                                f"feedback claimed student explained unaddressed concept token '{tok}'."
                            )
                            return False

        # 6. Dynamic cross-criterion drift validation
        if criterion_name and all_criteria_descriptions and len(all_criteria_descriptions) > 1:
            target_desc = all_criteria_descriptions.get(criterion_name, "")
            target_tokens = cls._get_criterion_tokens(f"{criterion_name} {target_desc}", context_stopwords)
            # Strip out quoted strings to avoid false drift flags from student quotes or rubric references
            unquoted_feedback = re.sub(r"['\"].*?['\"]", "", feedback)
            fb_tokens = cls._get_criterion_tokens(unquoted_feedback, context_stopwords)

            # Check if feedback contains distinctive tokens of another criterion while having 0 overlap with target
            for other_name, other_desc in all_criteria_descriptions.items():
                if other_name == criterion_name:
                    continue
                other_tokens = cls._get_criterion_tokens(f"{other_name} {other_desc}", context_stopwords)
                distinctive_other = other_tokens - target_tokens
                overlap_other = fb_tokens & distinctive_other

                # If feedback has >= 2 distinctive tokens of another criterion, reject cross-criterion drift
                if len(overlap_other) >= 2:
                    logger.warning(
                        f"Cross-criterion drift detected for '{criterion_name}': "
                        f"feedback mentions distinctive tokens {overlap_other} from '{other_name}'."
                    )
                    return False

        return True

    @classmethod
    def _is_submission_irrelevant(
        cls,
        student_text: str,
        question: str,
        all_criteria_descriptions: Optional[Dict[str, str]] = None
    ) -> bool:
        """Determines whether the student's submission is completely off-topic or irrelevant to the assessment."""
        if not student_text or not student_text.strip():
            return True
        st_tokens = cls._get_criterion_tokens(student_text)
        if not st_tokens:
            return True

        assessment_tokens = cls._get_criterion_tokens(question) if question else set()
        if all_criteria_descriptions:
            for name, desc in all_criteria_descriptions.items():
                assessment_tokens |= cls._get_criterion_tokens(f"{name} {desc}")

        overlap = st_tokens & assessment_tokens
        # If there are fewer than 2 substantive domain tokens overlapping with the assessment
        return len(overlap) < 2

    _LINEARIZED_HEADER_NOUNS = {
        'type', 'name', 'mode', 'platform', 'method', 'tool', 'system',
        'format', 'class', 'category', 'level', 'phase', 'stage', 'layer',
        'protocol', 'artifact', 'technique', 'algorithm', 'metric',
        'component', 'property', 'attribute', 'item', 'field', 'form',
        'model', 'parser', 'grammar', 'approach', 'structure'
    }

    @classmethod
    def _humanize_concept_text(cls, text: str, strip_examples: bool = True) -> str:
        """
        Strips machine-linearization boilerplate ('For <Header> <Entity>, ...') and cleans
        punctuation artifacts so concept descriptions read naturally in feedback and prompts.
        """
        if not text:
            return ""
        s = text.strip()
        if strip_examples:
            s = re.sub(r'(?i)\s*,?\s*(?:such as|for example|e\.g\.).*', '', s).strip(' ,;-')

        m_for = re.match(r'(?i)^For\s+([^,]{3,55}),\s*(.+)$', s)
        if m_for:
            h0_v0 = m_for.group(1).strip()
            rest = m_for.group(2).strip()
            words = h0_v0.split()
            entity = h0_v0
            for idx in range(min(3, len(words) - 1)):
                if words[idx].lower() in cls._LINEARIZED_HEADER_NOUNS:
                    candidate_ent = ' '.join(words[idx + 1:]).strip()
                    if candidate_ent:
                        entity = candidate_ent
                    break
            s = f"{entity}: {rest}" if entity and rest else (rest or s)

        s = s.rstrip('.')
        s = re.sub(r'[;,]\s*([;,])', r'\1', s)
        s = re.sub(r'\.\s*;', ';', s)
        s = re.sub(r'\.{2,}', '.', s)
        return re.sub(r'\s+', ' ', s).strip(' ,;-')

    @classmethod
    def _clean_concept_list(cls, items: Optional[List[str]], strip_examples: bool = True) -> List[str]:
        """Deduplicates and humanizes a list of concept strings."""
        cleaned: List[str] = []
        for item in (items or []):
            c = cls._humanize_concept_text(item, strip_examples=strip_examples)
            if c and c not in cleaned:
                cleaned.append(c)
        return cleaned

    @classmethod
    def _get_deterministic_fallback(
        cls,
        awarded_marks: float,
        max_marks: float,
        clean_contradictions: List[str],
        clean_missing: List[str],
        clean_present: Optional[List[str]] = None,
        criterion_name: str = "this criterion",
        is_submission_irrelevant: bool = False
    ) -> str:
        """Truthful deterministic fallback matching the exact computed evaluation."""
        c_label = f"'{criterion_name}'" if criterion_name and criterion_name != "this criterion" else "this criterion"
        if clean_contradictions:
            contra_str = clean_contradictions[0]
            match = re.search(r"contradicts expected concept ['\"](.+?)['\"]", contra_str)
            if match:
                concept_name = cls._humanize_concept_text(match.group(1), strip_examples=True)
                return f"Review recommended: Statement directly contradicts the expected rubric concept '{concept_name}' for {c_label}."
            return f"Review recommended: Statement conflicts with the expected rubric concepts for {c_label}."
        elif awarded_marks >= max_marks:
            return f"All expected concepts for {c_label} were accurately and comprehensively addressed."
        elif is_submission_irrelevant:
            return f"The submitted response does not address the expected concepts for {c_label}."
        elif awarded_marks == 0.0:
            filtered_missing = cls._clean_concept_list(clean_missing, strip_examples=True)
            if filtered_missing:
                return f"The response does not address {c_label}. Expected concepts to address: {'; '.join(filtered_missing[:2])}."
            return f"The response does not address the expected concepts for {c_label}."
        elif not clean_missing:
            return f"All expected concepts for {c_label} were accurately addressed in the student's submission."
        elif clean_missing:
            filtered_present = cls._clean_concept_list(clean_present, strip_examples=True)
            filtered_missing = cls._clean_concept_list(clean_missing, strip_examples=True)

            addressed_part = ""
            if filtered_present:
                addressed_part = f"Accurately addressed: {'; '.join(filtered_present[:2])}. "
            return f"{addressed_part}To improve for {c_label}, address the following expected concepts: {'; '.join(filtered_missing[:2])}."
        else:
            return f"Partially addressed for {c_label} based on the rubric criteria."

    @classmethod
    def _clean_feedback_text(cls, text: str) -> str:
        """
        Sanitizes feedback text by stripping conversational preambles and echoed prompt text.
        """
        if not text:
            return ""
        s = text.strip()

        # If the model echoed the rubric description or criterion prompt prior to the word "Feedback:" or "Evaluation:",
        # split on (?:feedback|evaluation):\s* and keep only the post-label evaluative feedback.
        match_marker = re.search(r'(?i)\b(?:feedback|evaluation):\s*', s)
        if match_marker:
            post_text = s[match_marker.end():].strip()
            if post_text:
                s = post_text

        # Strip leading phrases matching conversational preambles (case-insensitive)
        s = re.sub(
            r'(?i)^(?:here\s+(?:is|are)\b[^:\n]*:?|feedback:?|evaluation:?|constructive\s+feedback:?)\s*',
            '',
            s
        ).strip()

        # Strip enclosing quotes if generated with them
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
            s = s[1:-1].strip()

        return s

    @classmethod
    def _format_missing_concepts(
        cls,
        missing_items: List[str],
        criterion_name: str = "",
        criterion_description: str = "",
        default_label: str = "Missing elements:"
    ) -> str:
        """
        Formats missing enumeration items with a context-appropriate label.
        Uses 'Additional applications:' if the criterion name or description contains 'application',
        otherwise uses 'Missing elements:' or 'Expected concepts:'.
        Cleans consecutive punctuation artifacts and joins cleanly with '; '.
        """
        if not missing_items:
            return ""
        crit_text = f"{criterion_name} {criterion_description}".lower()
        if "application" in crit_text:
            label = "Additional applications:"
        else:
            label = default_label

        clean_items = []
        for it in missing_items:
            c_it = re.sub(r'[;,]\s*([;,])', r'\1', it.strip())
            c_it = re.sub(r'\.\s*;', ';', c_it)
            c_it = re.sub(r'\.{2,}', '.', c_it)
            c_it = c_it.strip(' ;,').rstrip('.')
            if c_it and c_it not in clean_items:
                clean_items.append(c_it)

        if not clean_items:
            return ""

        joined = "; ".join(clean_items)
        joined = re.sub(r'[;,]\s*([;,])', r'\1', joined)
        joined = re.sub(r'\.\s*;', ';', joined)
        joined = re.sub(r'\.{2,}', '.', joined)
        joined = joined.rstrip(' ;,').rstrip('.')
        return f"{label} {joined}"

    @classmethod
    def _build_criterion_directive(
        cls,
        criterion_name: str,
        awarded_marks: float,
        max_marks: float,
        clean_contradictions: List[str],
        clean_missing: List[str]
    ) -> str:
        """Constructs score-anchored, criterion-specific directive for LLM feedback generation."""
        is_full = awarded_marks >= max_marks - 1e-4
        is_zero = awarded_marks <= 1e-4

        if is_full:
            return (
                f"STATUS: FULL MARKS AWARDED ({awarded_marks:.2f} / {max_marks:.2f}). "
                f"The student's answer completely satisfied the requirements for '{criterion_name}'. "
                f"Acknowledge specifically how the student addressed '{criterion_name}'. "
                f"CRITICAL: Focus EXCLUSIVELY on '{criterion_name}'. Do NOT mention, summarize, or evaluate concepts belonging to other criteria. "
                f"CRITICAL: Illustrative examples (e.g. introduced by 'such as') are NOT mandatory requirements. Do NOT note or mention omissions of any unmentioned examples. "
                f"CRITICAL: You MUST NOT state, imply, or note that anything was omitted, missing, unmentioned, or needed to receive full marks. "
                f"CRITICAL: You MUST NOT suggest adding unmentioned examples, optional topics, or expanding further. Confirm that the student fully satisfied the criterion."
            )
        elif clean_contradictions:
            return (
                f"STATUS: CONTRADICTION DETECTED ({awarded_marks:.2f} / {max_marks:.2f}). "
                f"Explain the specific factual misconception identified in 'Contradictions detected' for '{criterion_name}' without reciting long lists of examples. "
                f"Focus EXCLUSIVELY on '{criterion_name}'."
            )
        elif is_zero:
            return (
                f"STATUS: ZERO MARKS AWARDED (0.00 / {max_marks:.2f}). "
                f"The submitted answer does not address '{criterion_name}'. "
                f"State clearly that the response does not address the required topic for '{criterion_name}'. "
                f"CRITICAL: Focus EXCLUSIVELY on '{criterion_name}'. "
                f"CRITICAL: You MUST NOT claim the student explained or partially explained any concepts, "
                f"and you MUST NOT confuse the student's text with the reference evidence."
            )
        elif not clean_missing:
            return (
                f"STATUS: CONCEPTS VERIFIED ({awarded_marks:.2f} / {max_marks:.2f}). "
                f"The student accurately addressed the expected concepts for '{criterion_name}'. "
                f"Acknowledge the student's explanation of '{criterion_name}'. "
                f"CRITICAL: Focus EXCLUSIVELY on '{criterion_name}'. "
                f"CRITICAL: There are NO missing concepts. You MUST NOT state or imply that anything was missing, omitted, incomplete, or needed."
            )
        else:
            return (
                f"STATUS: PARTIAL MARKS AWARDED ({awarded_marks:.2f} / {max_marks:.2f}). "
                f"State what was accurately addressed for '{criterion_name}' based ONLY on 'Verified concepts present'. "
                f"Identify the missing concepts listed in 'Missing concepts'. "
                f"CRITICAL: Focus EXCLUSIVELY on '{criterion_name}'. "
                f"CRITICAL: Do NOT claim the student described, explained, or mentioned any concept listed in 'Missing concepts' or absent from their text. "
                f"CRITICAL: Do NOT invent missing requirements not listed under 'Missing concepts'."
            )

    @classmethod
    def generate_criterion_feedback(
        cls,
        question: str,
        criterion_name: str,
        criterion_description: str,
        awarded_marks: float,
        max_marks: float,
        student_text: str,
        contradictions: List[str],
        missing_concepts: List[str],
        citations: List[EvidenceCitation],
        present_concepts: Optional[List[str]] = None,
        target_propositions: Optional[List[str]] = None,
        relevant_excerpt: Optional[str] = None,
        all_criteria_descriptions: Optional[Dict[str, str]] = None,
        feedback_mode: Optional[str] = None,
        feedback_stats: Optional[Dict[str, Any]] = None
    ) -> str:
        """
        Calls local Ollama or deterministic fallback to generate 1-2 constructive, grounded feedback sentences.
        Supports configurable 'hybrid' (deterministic for full marks and irrelevant answers without contradictions;
        LLM for partial marks and contradictions) or 'llm' (full LLM evaluation for all criteria).
        Guarantees score consistency, validates output against numerical marks,
        prevents cross-criterion drift, allows at most one bounded regeneration attempt,
        and uses a truthful deterministic fallback WITHOUT affecting numerical scores.
        """
        if feedback_stats is not None:
            feedback_stats["ollama_called"] = False
            feedback_stats["duration_ms"] = 0.0

        if not student_text or not student_text.strip():
            if feedback_stats is not None:
                feedback_stats["deterministic_reason"] = "empty_student_text"
            return f"No response provided for '{criterion_name}'. Expected concepts were not addressed."

        clean_missing = [m for m in missing_concepts if m.strip()]
        clean_present = [p for p in (present_concepts or []) if p.strip()]
        clean_contradictions = [c for c in contradictions if c.strip()]

        is_full = awarded_marks >= max_marks
        is_zero = awarded_marks == 0.0

        effective_mode = (feedback_mode or settings.FEEDBACK_MODE).lower()
        if effective_mode not in ("hybrid", "llm", "none"):
            effective_mode = "hybrid"

        if effective_mode == "none":
            if feedback_stats is not None:
                feedback_stats["ollama_called"] = False
                feedback_stats["duration_ms"] = 0.0
                feedback_stats["deterministic_reason"] = "feedback_mode_none"
            return ""

        # Context stopwords from the assessment question to prevent domain-level drift false positives
        q_tokens = cls._get_criterion_tokens(question) if question else set()

        # Scope student excerpt to criterion-relevant text to prevent cross-criterion bleed
        if relevant_excerpt is not None:
            eval_student_text = relevant_excerpt.strip() if relevant_excerpt.strip() else "[No statements addressing this criterion were identified in the student's submission]"
        else:
            eval_student_text = student_text

        # Enforce input context pruning ceiling (~200 words max)
        eval_words = eval_student_text.split()
        if len(eval_words) > 200:
            eval_student_text = " ".join(eval_words[:200]) + "..."

        has_no_statements = (
            not eval_student_text
            or eval_student_text == "[No statements addressing this criterion were identified in the student's submission]"
        )

        sub_irrelevant = cls._is_submission_irrelevant(
            student_text=student_text,
            question=question,
            all_criteria_descriptions=all_criteria_descriptions
        )

        # Strict deterministic routing for zero-mark criteria:
        # If a criterion earns 0 marks and has no detected contradictions or relevant text,
        # bypass Ollama and return the deterministic template instantly.
        if effective_mode == "hybrid" and is_zero and not clean_contradictions and (has_no_statements or sub_irrelevant or not clean_present):
            if sub_irrelevant:
                zero_fb = f"The submitted response does not address the expected concepts for '{criterion_name}'."
            else:
                clean_m = cls._clean_concept_list(clean_missing, strip_examples=True)
                if not clean_m and target_propositions:
                    clean_m = cls._clean_concept_list(target_propositions, strip_examples=True)
                if not clean_m:
                    clean_m = [cls._humanize_concept_text(criterion_description, strip_examples=True)]
                missing_concepts_str = "; ".join(clean_m[:2])
                zero_fb = f"The response does not address '{criterion_name}'. Expected concepts to address: {missing_concepts_str}."
            if feedback_stats is not None:
                feedback_stats["ollama_called"] = False
                feedback_stats["deterministic_reason"] = "zero_marks_unaddressed"
                feedback_stats["duration_ms"] = 0.0
            logger.info(
                f"[LLM Feedback] criterion='{criterion_name}' marks={awarded_marks:.2f}/{max_marks:.2f} "
                f"duration_ms=0.0 mode={effective_mode} (strict deterministic zero-mark routing applied)"
            )
            return zero_fb

        # Safe hybrid feedback strategy:
        # Avoid expensive LLM generation when the evaluation result is deterministic and unambiguous
        if effective_mode == "hybrid":
            # 1. Contradictions: always retain the LLM path to evaluate misconceptions & flag teacher review
            if clean_contradictions:
                pass

            # 2. Full marks, no missing concepts, no contradictions:
            # Generate concise, criterion-specific positive feedback deterministically.
            elif is_full and not clean_missing and not clean_contradictions:
                fallback = cls._get_deterministic_fallback(
                    awarded_marks=awarded_marks,
                    max_marks=max_marks,
                    clean_contradictions=clean_contradictions,
                    clean_missing=clean_missing,
                    clean_present=clean_present,
                    criterion_name=criterion_name,
                    is_submission_irrelevant=False
                )
                if not cls._is_feedback_consistent(
                    fallback, awarded_marks, max_marks, clean_contradictions,
                    clean_missing, clean_present, student_text, criterion_name
                ):
                    return f"Feedback is currently unavailable for '{criterion_name}'. Please refer to the assigned score ({awarded_marks:.2f}/{max_marks:.2f}) and rubric requirements."
                if feedback_stats is not None:
                    feedback_stats["ollama_called"] = False
                    feedback_stats["deterministic_reason"] = "full_marks"
                    feedback_stats["duration_ms"] = 0.0
                logger.info(
                    f"[LLM Feedback] criterion='{criterion_name}' marks={awarded_marks:.2f}/{max_marks:.2f} "
                    f"duration_ms=0.0 mode=hybrid (deterministic full marks applied)"
                )
                return fallback

            # 3. Clearly irrelevant submission (entire answer is off-topic with no contradictions, e.g. Student E):
            elif sub_irrelevant and not clean_contradictions:
                fallback = cls._get_deterministic_fallback(
                    awarded_marks=0.0,
                    max_marks=max_marks,
                    clean_contradictions=clean_contradictions,
                    clean_missing=clean_missing,
                    clean_present=clean_present,
                    criterion_name=criterion_name,
                    is_submission_irrelevant=True
                )
                if not cls._is_feedback_consistent(
                    fallback, 0.0, max_marks, clean_contradictions,
                    clean_missing, clean_present, student_text, criterion_name
                ):
                    return f"Feedback is currently unavailable for '{criterion_name}'. Please refer to the assigned score (0.00/{max_marks:.2f}) and rubric requirements."
                if feedback_stats is not None:
                    feedback_stats["ollama_called"] = False
                    feedback_stats["deterministic_reason"] = "irrelevant_submission"
                    feedback_stats["duration_ms"] = 0.0
                logger.info(
                    f"[LLM Feedback] criterion='{criterion_name}' marks={awarded_marks:.2f}/{max_marks:.2f} "
                    f"duration_ms=0.0 mode=hybrid (deterministic irrelevant submission applied)"
                )
                return fallback

            # 4. Relevant submission with an unaddressed criterion (zero marks, no statements identified):
            elif is_zero and has_no_statements and not clean_contradictions:
                fallback = cls._get_deterministic_fallback(
                    awarded_marks=0.0,
                    max_marks=max_marks,
                    clean_contradictions=clean_contradictions,
                    clean_missing=clean_missing,
                    clean_present=clean_present,
                    criterion_name=criterion_name,
                    is_submission_irrelevant=False
                )
                if not cls._is_feedback_consistent(
                    fallback, 0.0, max_marks, clean_contradictions,
                    clean_missing, clean_present, student_text, criterion_name
                ):
                    return f"Feedback is currently unavailable for '{criterion_name}'. Please refer to the assigned score (0.00/{max_marks:.2f}) and rubric requirements."
                if feedback_stats is not None:
                    feedback_stats["ollama_called"] = False
                    feedback_stats["deterministic_reason"] = "unaddressed_criterion"
                    feedback_stats["duration_ms"] = 0.0
                logger.info(
                    f"[LLM Feedback] criterion='{criterion_name}' marks={awarded_marks:.2f}/{max_marks:.2f} "
                    f"duration_ms=0.0 mode=hybrid (deterministic unaddressed criterion applied)"
                )
                return fallback

            # 5. Partial marks, mixed coverage, or ambiguous evidence:
            # (e.g. candidate statements were found for this criterion, or 0.0 < awarded_marks < max_marks)
            # Retain the LLM feedback path below.

        # Format evaluated concepts naturally without leaking unrequired illustrative examples
        if target_propositions:
            clean_props = []
            for p in target_propositions:
                if is_full or not clean_missing:
                    p_clean = cls._humanize_concept_text(p, strip_examples=True) + " (satisfied by valid examples provided)" if re.search(r'(?i)\b(?:such as|for example|e\.g\.)', p) else cls._humanize_concept_text(p, strip_examples=False)
                    clean_props.append(p_clean)
                else:
                    clean_props.append(cls._humanize_concept_text(p, strip_examples=False))
            expected_concepts_str = "\n".join([f"- {p}" for p in clean_props])
        else:
            if is_full or not clean_missing:
                desc_clean = re.sub(r'(?i)\b(?:such as|for example|e\.g\.).*', '(satisfied by valid examples provided)', criterion_description).strip(' ,;-')
                expected_concepts_str = f"- {cls._humanize_concept_text(desc_clean, strip_examples=False)}"
            else:
                expected_concepts_str = f"- {cls._humanize_concept_text(criterion_description, strip_examples=False)}"

        # Grounded institutional evidence context (only provide when appropriate for remediation)
        evidence_context = ""
        if citations and not is_zero and not is_full:
            evidence_context = "Institutional Reference Context (for teacher grounding; not student claims):\n" + "\n".join(
                [f"- {c.document_title} (p. {c.page_number or 'N/A'}): {c.snippet}" for c in citations[:2]]
            )

        # Score-anchored, criterion-specific directives
        directive = cls._build_criterion_directive(
            criterion_name=criterion_name,
            awarded_marks=awarded_marks,
            max_marks=max_marks,
            clean_contradictions=clean_contradictions,
            clean_missing=clean_missing
        )

        prompt_contra = [
            re.sub(
                r"For\s+[^,'\"]{3,55},\s*",
                lambda m: cls._humanize_concept_text(m.group(0) + "x", strip_examples=False).rsplit("x", 1)[0],
                re.sub(r'(?i)\s*,?\s*(?:such as|for example|e\.g\.).*?([\'"])', r'\1', c)
            )
            for c in clean_contradictions
        ]
        prompt_present = cls._clean_concept_list(clean_present, strip_examples=False)
        prompt_missing = cls._clean_concept_list(clean_missing, strip_examples=False)
        # Personal details in the student's words are not sent to the LLM; the consistency
        # checks below still compare against the original text
        prompt_student_text = Preprocessor.redact_student_pii(eval_student_text)
        prompt_contra = [Preprocessor.redact_student_pii(c) for c in prompt_contra]

        base_prompt = f"""<|begin_of_text|><|start_header_id|>system<|end_header_id|>
You are an expert academic evaluator. Provide direct, objective, constructive feedback in 2-3 sentences.
RULES:
- Do NOT write conversational preambles (NEVER say 'Here is the feedback', 'Feedback:', or 'The student should know').
- Do NOT repeat or summarize the rubric definition or criterion instructions.
- Begin directly with what the student demonstrated and what is missing or incorrect.
- Focus EXCLUSIVELY on evaluating '{criterion_name}' and its expected concepts. Do NOT discuss or evaluate concepts belonging to other criteria.
- Adhere strictly to the instruction in the DIRECTIVE block.
- Do NOT invent missing concepts or contradictions not present in the Evaluation Findings.
- Do NOT enumerate or repeat long lists of examples, applications, or tasks. Missing concepts and contradictions are displayed in separate UI sections; keep feedback concise and complete.
- Do NOT output greetings, headings, or conversational filler.
<|eot_id|><|start_header_id|>user<|end_header_id|>
Question: {question}
Assessed Criterion: {criterion_name}
Target Rubric Requirement: {cls._humanize_concept_text(criterion_description, strip_examples=False)}
Marks: {awarded_marks:.2f} / {max_marks:.2f}

DIRECTIVE:
{directive}

Expected Concepts for '{criterion_name}':
{expected_concepts_str}

Student's Submitted Answer Relevant to '{criterion_name}':
\"\"\"{prompt_student_text}\"\"\"

Evaluation Findings for '{criterion_name}':
- Verified concepts present in student answer: {'; '.join(prompt_present) if prompt_present else 'None'}
- Contradictions detected: {'; '.join(prompt_contra) if prompt_contra else 'None'}
- Missing concepts: {'; '.join(prompt_missing) if prompt_missing else 'None'}
{evidence_context}

Provide 2-3 concise, constructive feedback sentences for the student adhering to the DIRECTIVE:
<|eot_id|><|start_header_id|>assistant<|end_header_id|>
"""

        # Attempt bounded generation with local LLM (num_predict=120 for complete, concise feedback)
        t_start = time.perf_counter()
        gen_duration_ms = 0.0
        ollama_status = None
        prompt_tokens = 0
        eval_tokens = 0
        fallback_used = False

        if feedback_stats is not None:
            feedback_stats["ollama_called"] = True

        try:
            client = cls.get_client()
            response = client.post(
                f"{settings.OLLAMA_BASE_URL}/api/generate",
                json={
                    "model": settings.OLLAMA_MODEL,
                    "prompt": base_prompt,
                    "stream": False,
                    "keep_alive": "15m",
                    "options": {
                        "num_ctx": settings.OLLAMA_FEEDBACK_NUM_CTX,
                        "num_predict": 80,
                        "temperature": 0.2,
                        "top_p": 0.9
                    }
                }
            )
            ollama_status = response.status_code
            gen_duration_ms = (time.perf_counter() - t_start) * 1000
            if response.status_code == 200:
                resp_data = response.json()
                candidate_feedback = resp_data.get("response", "").strip()
                candidate_feedback = cls._clean_feedback_text(candidate_feedback)
                prompt_tokens = resp_data.get("prompt_eval_count", 0)
                eval_tokens = resp_data.get("eval_count", 0)
                if cls._is_feedback_consistent(
                    candidate_feedback,
                    awarded_marks,
                    max_marks,
                    criterion_name=criterion_name,
                    all_criteria_descriptions=all_criteria_descriptions,
                    clean_missing=clean_missing,
                    clean_present=clean_present,
                    clean_contradictions=clean_contradictions,
                    student_text=eval_student_text,
                    context_stopwords=q_tokens
                ):
                    if feedback_stats is not None:
                        feedback_stats["duration_ms"] = gen_duration_ms
                        feedback_stats["fallback_used"] = False
                    logger.info(
                        f"[LLM Feedback] criterion='{criterion_name}' marks={awarded_marks:.2f}/{max_marks:.2f} "
                        f"status={ollama_status} prompt_tokens={prompt_tokens} eval_tokens={eval_tokens} "
                        f"duration_ms={gen_duration_ms:.1f} fallback_used=False"
                    )
                    return candidate_feedback
                logger.warning(f"Ollama feedback failed consistency check: {candidate_feedback}. Falling back to deterministic feedback.")
                fallback_used = True
            else:
                logger.warning(f"Ollama returned HTTP status {response.status_code}")
                fallback_used = True
        except Exception as e:
            gen_duration_ms = (time.perf_counter() - t_start) * 1000
            logger.warning(f"Ollama feedback generation failed: {str(e)}")
            fallback_used = True

        if feedback_stats is not None:
            feedback_stats["duration_ms"] = gen_duration_ms
            feedback_stats["fallback_used"] = True

        # Fallback if Ollama fails, times out, or violates consistency
        fallback = cls._get_deterministic_fallback(
            awarded_marks,
            max_marks,
            clean_contradictions,
            clean_missing,
            clean_present=clean_present,
            criterion_name=criterion_name,
            is_submission_irrelevant=sub_irrelevant
        )
        if cls._is_feedback_consistent(
            feedback=fallback,
            awarded_marks=awarded_marks,
            max_marks=max_marks,
            criterion_name=criterion_name,
            all_criteria_descriptions=all_criteria_descriptions,
            clean_missing=clean_missing,
            clean_present=clean_present,
            clean_contradictions=clean_contradictions,
            student_text=eval_student_text,
            context_stopwords=q_tokens
        ):
            logger.info(
                f"[LLM Feedback] criterion='{criterion_name}' marks={awarded_marks:.2f}/{max_marks:.2f} "
                f"duration_ms={gen_duration_ms:.1f} fallback_used=True (deterministic fallback applied)"
            )
            return fallback

        logger.warning(f"Deterministic fallback violated consistency for '{criterion_name}'. Returning explicit unavailable state.")
        logger.info(
            f"[LLM Feedback] criterion='{criterion_name}' marks={awarded_marks:.2f}/{max_marks:.2f} "
            f"duration_ms={gen_duration_ms:.1f} fallback_used=True (unavailable state applied)"
        )
        return f"Feedback is currently unavailable for '{criterion_name}'. Please refer to the assigned score ({awarded_marks:.2f}/{max_marks:.2f}) and rubric requirements."

    BATCH_FEEDBACK_MAX_ITEMS = 4
    BATCH_FEEDBACK_TOKENS_PER_ITEM = 70
    CHARS_PER_TOKEN = 4  # rough average for English prompts

    @classmethod
    def _build_batch_feedback_requests(cls, llm_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Splits batched criteria into LLM requests of at most BATCH_FEEDBACK_MAX_ITEMS that fit, with their
        reply, in OLLAMA_FEEDBACK_NUM_CTX (Ollama silently cuts a longer prompt). Each request names its
        criteria C1, C2, ... (key_map maps them back to the real criterion ids, which can be long
        "<uuid>:<name>" strings) and gets an output budget scaled to its size."""
        requests: List[Dict[str, Any]] = []
        group: List[Dict[str, Any]] = []
        for item in llm_items:
            candidate = cls._batch_feedback_request(group + [item])
            tokens = len(candidate["prompt"]) / cls.CHARS_PER_TOKEN + candidate["options"]["num_predict"]
            if group and (len(group) == cls.BATCH_FEEDBACK_MAX_ITEMS or tokens > settings.OLLAMA_FEEDBACK_NUM_CTX):
                requests.append(cls._batch_feedback_request(group))
                group = []
            group.append(item)
        if group:
            requests.append(cls._batch_feedback_request(group))
        return requests

    @classmethod
    def _batch_feedback_request(cls, group: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The prompt, id map and options of one batch feedback request."""
        key_map: Dict[str, str] = {}
        crit_blocks = []
        for pos, item in enumerate(group, 1):
            short_key = f"C{pos}"
            key_map[short_key] = item["criterion_id"]
            clean_m = cls._clean_concept_list(
                [m for m in item.get("missing_concepts", []) if m.strip()],
                strip_examples=False
            )
            clean_p = cls._clean_concept_list(
                [p for p in item.get("present_concepts", []) if p.strip()],
                strip_examples=False
            )
            crit_blocks.append(
                f'[Criterion ID: "{short_key}"]\n'
                f'Criterion Name: {item["criterion_name"]}\n'
                f'Marks: {item.get("awarded_marks", 0.0):.2f} / {item.get("max_marks", 0.0):.2f}\n'
                f'Demonstrated Concepts: {len(clean_p)}\n'
                f'Missing Concepts: {"; ".join(clean_m[:3]) if clean_m else "None"}'
            )
        criteria_joined = "\n\n".join(crit_blocks)
        prompt = f"""<|begin_of_text|><|start_header_id|>system<|end_header_id|>
You are an expert academic evaluator. For each criterion, provide 1 direct, constructive sentence of feedback.
CRITICAL FORMAT REQUIREMENT:
Respond with ONLY a valid JSON object mapping each criterion ID to its 1-sentence feedback string.
Example format:
{{
  "C1": "Feedback for first criterion..."
}}
RULES:
- Do NOT output markdown code fences (do not wrap in ```json).
- Do NOT output conversational preambles, greetings, or filler.
- Keep feedback for each criterion strictly focused on that criterion.
<|eot_id|><|start_header_id|>user<|end_header_id|>
Criteria to evaluate:

{criteria_joined}

Respond with ONLY the JSON object mapping each criterion ID to its feedback string:
<|eot_id|><|start_header_id|>assistant<|end_header_id|>
"""
        return {
            "prompt": prompt,
            "key_map": key_map,
            "options": {
                "temperature": 0.0,
                "num_predict": 30 + cls.BATCH_FEEDBACK_TOKENS_PER_ITEM * len(group),
                "num_ctx": settings.OLLAMA_FEEDBACK_NUM_CTX,
            },
        }

    @classmethod
    def generate_batch_criteria_feedback(
        cls,
        items: List[Dict[str, Any]],
        feedback_mode: Optional[str] = None
    ) -> Dict[str, str]:
        """
        Consolidates feedback generation for multiple criteria into a single batched Ollama call.
        Returns a mapping from criterion_id -> feedback string.
        Falls back cleanly to deterministic feedback per criterion on error, timeout, or inconsistency.
        """
        if not items:
            return {}

        effective_mode = (feedback_mode or settings.FEEDBACK_MODE).lower()
        if effective_mode not in ("hybrid", "llm", "none"):
            effective_mode = "hybrid"

        if effective_mode == "none":
            return {item["criterion_id"]: "" for item in items}

        result_map: Dict[str, str] = {}
        llm_items: List[Dict[str, Any]] = []

        for item in items:
            cid = item["criterion_id"]
            cname = item["criterion_name"]
            awarded = item.get("awarded_marks", 0.0)
            max_m = item.get("max_marks", 0.0)
            clean_c = [c for c in item.get("contradictions", []) if c.strip()]
            clean_m = [m for m in item.get("missing_concepts", []) if m.strip()]
            clean_p = [p for p in item.get("present_concepts", []) if p.strip()]

            # 1. Contradictions detected: skip LLM and use deterministic grounded template directly
            if clean_c:
                fallback = cls._get_deterministic_fallback(
                    awarded_marks=awarded,
                    max_marks=max_m,
                    clean_contradictions=clean_c,
                    clean_missing=clean_m,
                    clean_present=clean_p,
                    criterion_name=cname,
                    is_submission_irrelevant=item.get("is_submission_irrelevant", False)
                )
                result_map[cid] = fallback
                result_map[cname] = fallback
                continue

            # 2. In hybrid mode, full marks or irrelevant submission use deterministic templates
            if effective_mode == "hybrid":
                if awarded >= max_m:
                    fallback = cls._get_deterministic_fallback(
                        awarded_marks=awarded,
                        max_marks=max_m,
                        clean_contradictions=clean_c,
                        clean_missing=clean_m,
                        clean_present=clean_p,
                        criterion_name=cname,
                        is_submission_irrelevant=False
                    )
                    result_map[cid] = fallback
                    result_map[cname] = fallback
                    continue
                if item.get("is_submission_irrelevant", False):
                    fallback = cls._get_deterministic_fallback(
                        awarded_marks=awarded,
                        max_marks=max_m,
                        clean_contradictions=clean_c,
                        clean_missing=clean_m,
                        clean_present=clean_p,
                        criterion_name=cname,
                        is_submission_irrelevant=True
                    )
                    result_map[cid] = fallback
                    result_map[cname] = fallback
                    continue

            llm_items.append(item)

        if not llm_items:
            return result_map

        # Small requests (see _build_batch_feedback_requests) with short keys (C1, C2, ...) and an output
        # budget scaled to the request, so the JSON reply is never cut off and dropped for every criterion.
        parsed_feedback: Dict[str, Any] = {}
        for request in cls._build_batch_feedback_requests(llm_items):
            t0 = time.perf_counter()
            try:
                client = cls.get_client()
                response = client.post(
                    f"{settings.OLLAMA_BASE_URL}/api/generate",
                    json={
                        "model": settings.OLLAMA_MODEL,
                        "prompt": request["prompt"],
                        "format": "json",
                        "stream": False,
                        "keep_alive": "10m",
                        "options": request["options"]
                    },
                    timeout=settings.OLLAMA_BATCH_FEEDBACK_TIMEOUT_SECONDS
                )
                duration_ms = (time.perf_counter() - t0) * 1000
                if response.status_code == 200:
                    resp_data = response.json()
                    raw_text = resp_data.get("response", "").strip()
                    clean_raw = re.sub(r'^```(?:json)?\s*', '', raw_text, flags=re.MULTILINE)
                    clean_raw = re.sub(r'\s*```$', '', clean_raw, flags=re.MULTILINE).strip()
                    data = json.loads(clean_raw)
                    if isinstance(data, dict):
                        for short_key, cid in request["key_map"].items():
                            if isinstance(data.get(short_key), str):
                                parsed_feedback[cid] = data[short_key]
                    logger.info(f"[Batch LLM Feedback] Generated feedback for {len(request['key_map'])} criteria in {duration_ms:.1f}ms")
                else:
                    logger.warning(f"[Batch LLM Feedback] Ollama returned HTTP status {response.status_code}")
            except httpx.TransportError as e:
                # Ollama is stalled or down: the remaining requests would each wait for the same timeout
                duration_ms = (time.perf_counter() - t0) * 1000
                logger.warning(f"[Batch LLM Feedback] Ollama did not answer in {duration_ms:.1f}ms, using templates: {e!r}")
                break
            except Exception as e:
                duration_ms = (time.perf_counter() - t0) * 1000
                logger.warning(f"[Batch LLM Feedback] Ollama call failed in {duration_ms:.1f}ms: {e}")

        for item in llm_items:
            cid = item["criterion_id"]
            cname = item["criterion_name"]
            cand_fb = parsed_feedback.get(cid) or ""
            q_tokens = cls._get_criterion_tokens(item.get("question", ""))
            clean_c = [c for c in item.get("contradictions", []) if c.strip()]
            clean_m = [m for m in item.get("missing_concepts", []) if m.strip()]
            clean_p = [p for p in item.get("present_concepts", []) if p.strip()]

            if isinstance(cand_fb, str) and cand_fb.strip():
                clean_cand = cls._clean_feedback_text(cand_fb)
                clean_cand = re.sub(r'(?i)^here\s+(?:is|are)\b[^:\n]*:\s*', '', clean_cand).strip()
                if cls._is_feedback_consistent(
                    clean_cand,
                    awarded_marks=item["awarded_marks"],
                    max_marks=item["max_marks"],
                    criterion_name=cname,
                    all_criteria_descriptions=item.get("all_criteria_descriptions"),
                    clean_missing=clean_m,
                    clean_present=clean_p,
                    clean_contradictions=clean_c,
                    student_text=item.get("student_excerpt"),
                    context_stopwords=q_tokens
                ):
                    result_map[cid] = clean_cand
                    result_map[cname] = clean_cand
                    continue

            # Graceful deterministic fallback
            fallback = cls._get_deterministic_fallback(
                awarded_marks=item["awarded_marks"],
                max_marks=item["max_marks"],
                clean_contradictions=clean_c,
                clean_missing=clean_m,
                clean_present=clean_p,
                criterion_name=cname,
                is_submission_irrelevant=item.get("is_submission_irrelevant", False)
            )
            if cls._is_feedback_consistent(
                feedback=fallback,
                awarded_marks=item["awarded_marks"],
                max_marks=item["max_marks"],
                criterion_name=cname,
                all_criteria_descriptions=item.get("all_criteria_descriptions"),
                clean_missing=clean_m,
                clean_present=clean_p,
                clean_contradictions=clean_c,
                student_text=item.get("student_excerpt"),
                context_stopwords=q_tokens
            ):
                result_map[cid] = fallback
                result_map[cname] = fallback
            else:
                unavailable_msg = f"Feedback is currently unavailable for '{cname}'. Please refer to the assigned score ({item['awarded_marks']:.2f}/{item['max_marks']:.2f}) and rubric requirements."
                result_map[cid] = unavailable_msg
                result_map[cname] = unavailable_msg

        return result_map

    @classmethod
    def generate_overall_feedback(
        cls,
        question: str,
        total_score: float,
        max_score: float,
        review_reasons: List[str],
        feedback_mode: Optional[str] = None,
        criterion_breakdowns: Optional[List[Any]] = None,
        student_text: Optional[str] = None,
        use_llm: bool = True
    ) -> str:
        """
        Generates a concise overall summary of student performance.
        For scores >= 95% without teacher review flags, returns an immediate deterministic commendation.
        For partial/contradictory submissions, constructs a prompt purely from structured criterion results
        (bullet points of strengths vs missing/contradictory items) rather than raw student text,
        using bounded generation (num_predict=90, temperature=0.2) or deterministic fallback.
        """
        if feedback_mode and feedback_mode.lower() == "none":
            return ""

        # Instant deterministic commendation template for >= 95% scores
        if total_score >= max_score * 0.95 - 1e-4 and not review_reasons:
            return "Comprehensive and accurate response. All core concepts across all criteria were thoroughly demonstrated."

        percentage = (total_score / max_score * 100) if max_score > 0 else 0
        if total_score == 0.0 or percentage == 0.0:
            summary = "The submission does not address the assessed topic or meet any rubric criteria."
        elif percentage >= 85:
            summary = "The submission demonstrates a strong, accurate comprehension of the topic with precise terminology and sound reasoning."
        elif percentage >= 60:
            summary = "The submission demonstrates good foundational understanding, but omits some key mechanisms or application areas."
        elif percentage >= 30:
            summary = "The submission provides only partial concepts and requires substantial elaboration on mechanisms and core definitions."
        else:
            summary = "The submission does not meet the rubric criteria. Fundamental concepts are either missing or contradicted."

        if review_reasons:
            summary += f" Note: Teacher review recommended ({'; '.join(review_reasons)})."

        if not use_llm:
            return summary

        effective_mode = (feedback_mode or settings.FEEDBACK_MODE).lower()
        if effective_mode not in ("hybrid", "llm"):
            return summary

        # If hybrid mode and total_score == 0.0 without contradictions, return deterministic summary
        if effective_mode == "hybrid" and (total_score == 0.0 or percentage == 0.0) and not review_reasons:
            return summary

        # Construct prompt purely from structured results
        crit_lines = []
        if criterion_breakdowns:
            for cb in criterion_breakdowns:
                c_name = getattr(cb, "criterion_name", "Criterion")
                c_score = getattr(cb, "awarded_marks", 0.0)
                c_max = getattr(cb, "max_marks", 0.0)
                pres = getattr(cb, "present_concepts", []) or []
                miss = getattr(cb, "missing_concepts", []) or []
                contra = getattr(cb, "contradictions_detected", []) or []

                parts = [f"- {c_name} ({c_score:.1f}/{c_max:.1f} marks):"]
                if pres:
                    parts.append(f"  Strengths: {', '.join(pres[:2])}")
                if miss:
                    parts.append(f"  Missing: {', '.join(miss[:2])}")
                if contra:
                    parts.append(f"  Contradictions: {len(contra)} identified")
                crit_lines.append("\n".join(parts))

        criteria_summary_str = "\n".join(crit_lines) if crit_lines else "None provided."

        prompt = f"""<|begin_of_text|><|start_header_id|>system<|end_header_id|>
You are an expert academic evaluator. Provide a direct, objective overall evaluation summary of the student's exam performance in 2 concise sentences.
RULES:
- Do NOT output conversational filler or preambles (e.g., 'Here is the feedback', 'Overall:').
- Focus on overall demonstrated strengths and key areas for conceptual improvement.
- Adhere strictly to the marks ({total_score:.1f}/{max_score:.1f}).
<|eot_id|><|start_header_id|>user<|end_header_id|>
Question: {question}
Total Score: {total_score:.1f} / {max_score:.1f} ({percentage:.1f}%)

Criterion-Level Structured Findings:
{criteria_summary_str}

Provide a 2-sentence constructive overall evaluation summary:
<|eot_id|><|start_header_id|>assistant<|end_header_id|>
"""
        try:
            client = cls.get_client()
            response = client.post(
                f"{settings.OLLAMA_BASE_URL}/api/generate",
                json={
                    "model": settings.OLLAMA_MODEL,
                    "prompt": prompt,
                    "stream": False,
                    "keep_alive": "15m",
                    "options": {
                        "num_ctx": settings.OLLAMA_FEEDBACK_NUM_CTX,
                        "num_predict": 80,
                        "temperature": 0.2,
                        "top_p": 0.9
                    }
                }
            )
            if response.status_code == 200:
                resp_data = response.json()
                cand = resp_data.get("response", "").strip()
                cand = cls._clean_feedback_text(cand)
                if cand and len(cand) >= 20 and cand.endswith(('.', '!', '?')):
                    if review_reasons and not any(r.lower() in cand.lower() for r in ["review", "contradict", "conflict", "misconception"]):
                        cand += f" Note: Teacher review recommended ({'; '.join(review_reasons)})."
                    return cand
        except Exception as e:
            logger.warning(f"Overall LLM feedback generation failed or timed out: {e}")

        return summary
