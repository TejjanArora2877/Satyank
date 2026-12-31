"""
The grading engine: grades a submission against an assessment's rubric, one criterion
at a time, with hybrid retrieval, NLI checks in both directions and deterministic
scoring. The LLM only writes feedback text.

GradingEngine's helpers are grouped by concern into the mixins it inherits; they call
each other through cls, so all of them behave as methods of GradingEngine:

    propositions.py       sentences, propositions, content tokens, candidate windows
    polarity.py           relatedness, negation and polarity, antonyms, paraphrases
    table_attrs.py        linearised table rows and their attribute values
    nli_batch.py          batched, cached NLI and the pairs scored per criterion
    proposition_check.py  checking one expected proposition: entailment, citations
    contradictions.py     whether the answer contradicts a proposition
    scoring.py            marks, reason, cognitive (UCE) metrics, excerpt, feedback
    math_check.py         propositions graded by mathematical equivalence instead of NLI
                          (the sympy logic itself is in math_equivalence.py)
"""
import logging
import time
import hashlib
from typing import List, Dict, Any, Tuple, Optional, Set

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

from backend.app.config import settings
from backend.app.models import (
    AssessmentResponse,
    CriterionGradingResult,
    EvidenceCitation,
    GradingResponse,
    QuestionGradingResult,
)
from backend.app.services.index_gate import INDEX_GATE
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.vector_store import VectorStore
from backend.app.services.retriever import HybridRetriever
from backend.app.services.llm_feedback import LLMFeedbackService
from backend.app.services.answer_segmenter import AnswerSegmenter
from backend.app.services.table_linearizer import TableLinearizer
from backend.app.services.grading.propositions import PropositionsMixin
from backend.app.services.grading.polarity import PolarityMixin
from backend.app.services.grading.table_attrs import TableAttributesMixin
from backend.app.services.grading.nli_batch import NLIBatchMixin
from backend.app.services.grading.proposition_check import PropositionCheckMixin
from backend.app.services.grading.contradictions import ContradictionsMixin
from backend.app.services.grading.scoring import ScoringMixin
from backend.app.services.grading.math_check import MathCheckMixin
from backend.app.services.grading.math_equivalence import sympy_version

logger = logging.getLogger(__name__)


class GradingEngine(
    PropositionsMixin,
    PolarityMixin,
    TableAttributesMixin,
    NLIBatchMixin,
    PropositionCheckMixin,
    ContradictionsMixin,
    ScoringMixin,
    MathCheckMixin,
):
    """Grades answers against rubric criteria; see the module docstring for the layout."""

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
        defer_llm_feedback: bool = False,
        answer_type: str = "auto",
        criteria: Optional[List[Tuple[str, str, str]]] = None,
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
        target_propositions = cls._extract_propositions(
            criterion_description, model_answer, keep_math_only=answer_type != "prose"
        )
        # This criterion's own statements, before math routing: isolation must not treat
        # them as another criterion's, whichever grader ends up deciding them
        own_propositions = list(target_propositions)

        # Propositions holding equations, expressions or numbers are graded by mathematical
        # equivalence, grounded in the question, rubric and retrieved passages; NLI grades the rest
        math_outcome = cls._route_math_propositions(
            question=question,
            criterion_name=criterion_name,
            criterion_description=criterion_description,
            model_answer=model_answer,
            student_text=student_text,
            target_propositions=target_propositions,
            citations=citations,
            answer_type=answer_type,
            all_criteria_descriptions=all_criteria_descriptions,
            criteria=criteria,
        )
        if math_outcome is not None:
            target_propositions = math_outcome.target_propositions
        math_decided = math_outcome.decided if math_outcome is not None else {}
        # A statement that is only math ("States y = mx + c") was kept for the math checker.
        # If math decided nothing for this criterion, NLI has no words to match: drop it, as
        # the grader did before math checking, so a formula written in words is not marked
        # down. When math decided some statements, the rest stay for NLI: "States x = 2.
        # States y = 3." answered with only x = 2 must not count as complete.
        math_only_left = [] if math_decided else [
            p for p in target_propositions if not cls._extract_content_tokens(p)
        ]
        if math_only_left:
            target_propositions = [p for p in target_propositions if p not in math_only_left] or [
                p for p in cls._extract_propositions(criterion_description, model_answer, keep_math_only=False)
            ]
        nli_propositions = [p for p in target_propositions if p not in math_decided]

        # Extract model answer auxiliary propositions and key terminology
        model_propositions = cls._extract_model_answer_propositions(model_answer)
        # Check for enumeration list (e.g. applications, examples)
        enum_items, is_proportional = cls._extract_enumeration_items(criterion_description)
        if math_decided:
            # Proportional enumeration scoring would replace coverage outright and drop the
            # math credit; the listed items are still graded as propositions
            enum_items, is_proportional = [], False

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
            criterion_name, own_propositions + [p for p in target_propositions if p not in own_propositions],
            all_criteria_descriptions, all_assessment_props
        )
        isolation_embs = ModelsLoader.encode_texts(isolation_texts) if isolation_texts else None

        # Precompute embeddings for all target propositions of this criterion
        target_prop_embs = ModelsLoader.encode_texts(nli_propositions) if nli_propositions else None

        # Precompute embeddings for all model answer auxiliary propositions in a single batch
        model_prop_embs = ModelsLoader.encode_texts(model_propositions) if model_propositions else None
        model_prop_emb_map = {mp: model_prop_embs[i] for i, mp in enumerate(model_propositions)} if model_prop_embs is not None else {}

        # Vectorized Batch NLI Optimization:
        # Pre-collect all forward pairs (cand, prop) and (cand, aligned_model_prop) across all target propositions
        num_sentences = len(student_sentences)
        known_table_headers = cls._known_table_headers(nli_propositions, all_assessment_props, student_sentences)

        prop_precomputed, fwd_pairs_to_batch = cls._collect_forward_nli_pairs(
            target_propositions=nli_propositions,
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
        math_trace = []
        if math_outcome is not None:
            math_trace = cls._apply_math_outcome(
                outcome=math_outcome,
                prop_mult_map=prop_mult_map,
                proposition_multipliers=proposition_multipliers,
                present_concepts=present_concepts,
                missing_concepts=missing_concepts,
                matched_excerpt_windows=matched_excerpt_windows,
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
            supporting_citations=citations,
            math_checks=math_trace,
        )
        if crit_fb_stats.get("needs_llm_feedback", False):
            setattr(result, "_needs_llm_feedback", True)
        return result, citations

    _evaluate_criterion = evaluate_criterion

    @classmethod
    @INDEX_GATE.grading()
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
            for p in cls._extract_propositions(
                c.description, assessment.model_answer,
                keep_math_only=(getattr(c, "answer_type", "auto") or "auto") != "prose",
            )
        ]
        all_criteria_descriptions = {c.name: c.description for c in assessment.criteria}
        criteria_specs = [
            (c.name, c.description, getattr(c, "answer_type", "auto") or "auto") for c in assessment.criteria
        ]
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
                defer_llm_feedback=True,
                answer_type=getattr(crit, "answer_type", "auto") or "auto",
                criteria=criteria_specs,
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
            conflicting = [t for mc in crit_res.math_checks for t in mc.conflicting_answers]
            if conflicting:
                review_reasons.append(
                    f"Several different answers given in {crit.name}: {', '.join(dict.fromkeys(conflicting))}"
                )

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
        if any(mc.conflicting_answers for c in criterion_breakdowns for mc in c.math_checks):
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
            "math_engine": f"sympy {sympy_version()}" if settings.MATH_EQUIVALENCE_ENABLED else "disabled",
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
            "math_engine": f"sympy {sympy_version()}" if settings.MATH_EQUIVALENCE_ENABLED else "disabled",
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
