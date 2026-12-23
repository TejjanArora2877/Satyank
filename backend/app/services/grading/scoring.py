"""
From per-proposition credit to the criterion result: cognitive (UCE) metrics, marks,
reason, the relevant excerpt and feedback.

Part of GradingEngine (see engine.py); methods are called through cls.
"""
import math
import re
from collections import Counter
from typing import List, Dict, Any, NamedTuple, Tuple, Optional

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

from backend.app.models import CriterionGradingResult, EvidenceCitation, UCEScores
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.llm_feedback import LLMFeedbackService


class ScoringMixin:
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
    ) -> "ScoringMixin._CriterionScore":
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
            if cls._asks_for_explanation(criterion_description):
                if cls._only_names_items(matched_items, student_sentences, criterion_description):
                    # Naming the listed terms is only half of what an explanation criterion asks for
                    semantic_coverage = min(enum_ratio, cls.BARE_LIST_COVERAGE)
                elif cls._requires_every_item(criterion_description):
                    semantic_coverage = len(matched_items) / len(enum_items)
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
