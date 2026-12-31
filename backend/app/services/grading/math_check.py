"""
Mathematical answers: which rubric propositions are graded by symbolic equivalence
instead of NLI, and the credit each one earns.

Part of GradingEngine (see engine.py); methods are called through cls. The equivalence
logic itself lives in math_equivalence.py, which has no models or database access.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from backend.app.config import settings
from backend.app.models import EvidenceCitation, MathCheckResult
from backend.app.services.grading.math_equivalence import (
    STATUS_MULTIPLIER,
    MathCheck,
    MathItem,
    best_match,
    build_math_context,
    describe,
    extract_math,
    has_substantive_math,
    is_stray_number,
    sentences,
    substantive_items,
    symbol_roles,
)

# A criterion that asks for a result, so the model answer's final math is what it grades.
# Kept narrow: "evaluates the evidence" or "the result of the policy" are prose criteria.
_RESULT_CUE = re.compile(
    r"(?i)\b(?:final|correct)\s+(?:answer|value|result|expression|equation|formula)\b|"
    r"\bvalue\s+of\b|\bcalculates?\b|\bnumerical\s+(?:answer|value|result)\b"
)

ANSWER_TYPES = ("auto", "prose", "math")

# Auto mode: a statement with more content words than this beside its math is an
# explanation, not an answer, and is left to NLI
MAX_PROSE_TOKENS_FOR_MATH = 5
_CUE_TOKENS = {
    "state", "gives", "give", "write", "writes", "correct", "final", "value", "result", "answer",
    "equation", "expression", "formula", "general", "form", "calculat", "calculates", "shows",
    "show", "find", "finds", "obtain", "obtains", "get", "gets", "simplif", "simplifies",
}

# Words that say nothing about which part of a model answer a criterion grades
_OVERLAP_STOP = {
    "with", "that", "this", "from", "using", "then", "into", "which", "their", "there", "where",
    "when", "have", "will", "must", "should", "student", "correct", "final", "answer", "answers",
    "value", "values", "gives", "states", "shows", "working", "method", "step", "steps", "part",
}

# Verbs and adverbs a rubric uses to say what the student does, not what a number measures
_RUBRIC_VERBS = {
    "note", "notes", "noted", "mention", "mentions", "recognise", "recognises", "recognize",
    "recognizes", "identify", "identifies", "state", "states", "stated", "report", "reports",
    "quote", "quotes", "cite", "cites", "record", "records", "give", "given", "write", "written",
    "calculate", "calculates", "calculated", "compute", "computes", "determine", "determines",
    "work", "works", "out", "correctly", "accurately", "clearly", "approximately", "about",
    "around", "roughly", "nearly", "equal", "equals", "equivalent",
}

# A criterion of the question: (name, description, answer type)
CriterionSpec = Tuple[str, str, str]


@dataclass
class MathOutcome:
    """The criterion's propositions after math routing, and the ones math has decided."""
    target_propositions: List[str]
    decided: Dict[str, MathCheck] = field(default_factory=dict)
    replaced_by_model_answer: bool = False


class MathCheckMixin:
    @classmethod
    def _reference_items(cls, text: str, answer_type: str) -> List[MathItem]:
        """
        The math a rubric statement expects; a bare count beside real math is ignored.
        In auto mode the math must be the point of the statement: "States the equation of
        a straight line, y = mx + c" is graded as math, but "acceleration is directly
        proportional to net force and inversely proportional to mass, expressed as F = ma"
        stays with NLI, which also checks the explanation.
        """
        if answer_type != "math" and not has_substantive_math(text):
            return []
        items = extract_math(text)
        if not items:
            return []
        if answer_type == "math":
            # "Shows the 2 steps and the final answer": the 2 is a count, not the answer.
            # With nothing else here the model answer supplies the expected answer.
            return [it for it in items if not is_stray_number(it)]
        if answer_type != "math":
            math_tokens = set().union(*(cls._extract_content_tokens(it.text) for it in items)) if items else set()
            prose_tokens = cls._extract_content_tokens(text) - math_tokens - _CUE_TOKENS
            if len(prose_tokens) > MAX_PROSE_TOKENS_FOR_MATH:
                return []
        return substantive_items(items)

    @staticmethod
    def _model_answer_sentences(model_answer: str) -> List[str]:
        return [p for p in re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z])", model_answer or "") if p.strip()]

    @classmethod
    def _asks_for_result(cls, name: str, description: str, answer_type: str = "auto") -> bool:
        """
        A criterion that asks for a result and explains nothing itself ("Calculates the
        gradient"), so its expected answer is taken from the model answer.
        """
        if answer_type == "math":
            return True
        if not _RESULT_CUE.search(f"{name} {description}"):
            return False
        props = cls._extract_propositions(description, "") or [description]
        return all(
            len(cls._extract_content_tokens(p) - _CUE_TOKENS) <= MAX_PROSE_TOKENS_FOR_MATH for p in props
        )

    @classmethod
    def _model_answer_items_for(
        cls,
        *,
        question: str,
        criterion_name: str,
        criterion_description: str,
        model_answer: str,
        all_criteria_descriptions: Optional[Dict[str, str]],
        citations: Optional[Sequence[EvidenceCitation]],
        answer_type: str = "auto",
        criteria: Optional[Sequence[CriterionSpec]] = None,
    ) -> List[MathItem]:
        """
        The part of the model answer this criterion grades. 'Calculates the gradient' and
        'Calculates the intercept' must not both be checked against the last line. Tried in
        order: a symbol the criterion names ('the value of x'); a symbol whose declared role
        it names ('m is the gradient'); the sentence sharing most words with it; and the
        last line, only when no other criterion of the question would also take it.
        """
        def answers(items: List[MathItem]) -> List[MathItem]:
            # "2x = 7, so x = 3.5": the labelled result is the answer, 2x = 7 is working
            labelled_items = [it for it in items if it.label]
            return labelled_items or items

        sentences = cls._model_answer_sentences(model_answer)
        by_sentence = [(sent, answers(substantive_items(extract_math(sent)))) for sent in sentences]
        by_sentence = [(sent, items) for sent, items in by_sentence if items and has_substantive_math(sent)]
        if not by_sentence:
            return []
        all_items = [it for _, items in by_sentence for it in items]
        crit_text = f"{criterion_name} {criterion_description}"

        def labelled(symbols: Set[str]) -> List[MathItem]:
            return [it for it in all_items if it.label in symbols]

        # 1. The criterion names the unknown: "value of x", "find v", "solves for t"
        named = set(re.findall(r"(?i)\b(?:of|for|find|finds|calculates?|gives?)\s+([A-Za-z])\b(?![\w'])", crit_text))
        named -= {"a", "A", "I"}
        if named and labelled(named):
            return labelled(named)

        # 2. The criterion names a role a symbol was declared with: "m is the gradient"
        roles = symbol_roles([question, model_answer, *[c.snippet for c in (citations or []) if c.snippet]])
        crit_words = {w.lower() for w in re.findall(r"[A-Za-z][\w-]*", crit_text)}
        role_hits = {sym for sym, words in roles.items() if words & crit_words}
        if role_hits and labelled(role_hits):
            return labelled(role_hits)

        # 3. The model-answer sentence that shares most words with the criterion. Whole
        # words of 4+ letters only: "for" or a stem such as "giv" is no evidence.
        def words(text: str) -> Set[str]:
            return {w.lower() for w in re.findall(r"[A-Za-z]{4,}", text)} - _CUE_TOKENS - _OVERLAP_STOP

        crit_tokens = words(crit_text)
        scores = [len(words(sent) & crit_tokens) for sent, _ in by_sentence]
        top = max(scores)
        if top > 0 and scores.count(top) == 1:
            return by_sentence[scores.index(top)][1]

        # 4. The last line, unless another criterion of this question would claim it too,
        # judged by that criterion's own answer type
        if any(
            cls._asks_for_result(name, desc, kind)
            for name, desc, kind in cls._other_criteria(
                criterion_name, criterion_description, answer_type, criteria, all_criteria_descriptions
            )
        ):
            return []
        return by_sentence[-1][1]

    @staticmethod
    def _other_criteria(
        name: str,
        description: str,
        answer_type: str,
        criteria: Optional[Sequence[CriterionSpec]],
        all_criteria_descriptions: Optional[Dict[str, str]],
    ) -> List[CriterionSpec]:
        """
        The question's other criteria. From the full list when given, removing this
        criterion once, so a second criterion with the same name still counts; otherwise
        from the name-to-description map, whose answer types are unknown and taken as auto.
        """
        if criteria is None:
            return [
                (n, d, "auto") for n, d in (all_criteria_descriptions or {}).items() if n != name
            ]
        others = [tuple(c) for c in criteria]
        mine = (name, description, answer_type)
        if mine in others:
            others.remove(mine)
        else:
            others = [c for c in others if c[0] != name]
        return others

    @classmethod
    def _number_context(cls, statement: str, items: List[MathItem]) -> List[str]:
        """
        The words saying what an unlabelled number in a rubric statement measures:
        'Notes that GDP grew by 3.2% in 2010' -> ['gdp', 'grew']. Words that only say what
        the student does ('notes', 'calculates') and the math itself are left out.
        """
        math_words = {w.lower() for it in items for w in re.findall(r"[A-Za-z]+", it.text)}
        out: List[str] = []
        for w in re.findall(r"[A-Za-z]{3,}", statement):
            lw = w.lower()
            if lw in math_words or lw in _CUE_TOKENS or lw in _OVERLAP_STOP or lw in _RUBRIC_VERBS:
                continue
            if cls._extract_content_tokens(lw) and lw not in out:
                out.append(lw)
        return out

    @classmethod
    def _mentions_all(cls, sentence: str, words: List[str]) -> bool:
        tokens = cls._extract_content_tokens(sentence)
        return all(cls._extract_content_tokens(w) & tokens for w in words)

    @classmethod
    def _route_math_propositions(
        cls,
        *,
        question: str,
        criterion_name: str,
        criterion_description: str,
        model_answer: str,
        student_text: str,
        target_propositions: List[str],
        citations: Optional[Sequence[EvidenceCitation]],
        answer_type: str = "auto",
        all_criteria_descriptions: Optional[Dict[str, str]] = None,
        criteria: Optional[Sequence[CriterionSpec]] = None,
    ) -> Optional[MathOutcome]:
        """
        Decides which propositions are graded by mathematical equivalence, and grades them.
        Returns None when the criterion is graded as prose. A proposition whose math the
        student did not write in a parsable form is left to NLI.
        """
        answer_type = answer_type if answer_type in ANSWER_TYPES else "auto"
        if not settings.MATH_EQUIVALENCE_ENABLED or answer_type == "prose":
            return None

        props = list(target_propositions)
        ref_items: Dict[str, List[MathItem]] = {}
        for p in props:
            items = cls._reference_items(p, answer_type)
            if items:
                ref_items[p] = items

        replaced = False
        if not ref_items:
            # The rubric asks for a result ("Calculates the gradient") and the model answer
            # holds it; in auto mode only when the rubric explains nothing itself
            wants_result = cls._asks_for_result(criterion_name, criterion_description, answer_type)
            final_items = cls._model_answer_items_for(
                question=question,
                criterion_name=criterion_name,
                criterion_description=criterion_description,
                model_answer=model_answer,
                all_criteria_descriptions=all_criteria_descriptions,
                citations=citations,
                answer_type=answer_type,
                criteria=criteria,
            ) if wants_result else []
            if not final_items:
                return None
            synthetic = "Final answer equivalent to " + "; ".join(it.text for it in final_items)
            props = [synthetic]
            ref_items[synthetic] = final_items
            replaced = True

        student_items = extract_math(student_text)
        ctx = build_math_context(
            question=question or "",
            criterion_description=criterion_description or "",
            model_answer=model_answer or "",
            citation_snippets=[c.snippet for c in (citations or []) if c.snippet],
            rel_tolerance=settings.MATH_REL_TOLERANCE,
        )
        student_sentences = sentences(student_text)
        decided: Dict[str, MathCheck] = {}
        for p, items in ref_items.items():
            candidates = student_items
            if answer_type == "auto" and not replaced and all(it.quantity is not None and not it.label for it in items):
                # 'Notes that GDP grew by 3.2%': the number means nothing without its words,
                # so only numbers in a sentence that also says what they measure are
                # compared. 'Unemployment fell to 3.2%' is left to NLI.
                context = cls._number_context(p, items)
                if context:
                    candidates = [
                        it for it in student_items
                        if it.sentence < len(student_sentences)
                        and cls._mentions_all(student_sentences[it.sentence], context)
                    ]
            check = best_match(items, candidates, ctx)
            if check.status in STATUS_MULTIPLIER:
                decided[p] = check
        if not decided:
            # Nothing settled (the student wrote no math we can read): the criterion's own
            # propositions go to NLI unchanged, never a made-up "Final answer ..." one
            return None
        return MathOutcome(target_propositions=props, decided=decided, replaced_by_model_answer=replaced)

    @staticmethod
    def _apply_math_outcome(
        *,
        outcome: MathOutcome,
        prop_mult_map: Dict[str, float],
        proposition_multipliers: List[float],
        present_concepts: List[str],
        missing_concepts: List[str],
        matched_excerpt_windows: List[str],
    ) -> List[MathCheckResult]:
        """Writes each decided proposition's credit and concept line; returns the trace."""
        trace: List[MathCheckResult] = []
        for prop, check in outcome.decided.items():
            mult = STATUS_MULTIPLIER[check.status]
            prop_mult_map[prop] = mult
            proposition_multipliers.append(mult)
            line = describe(check)
            if mult >= 1.0:
                present_concepts.append(line)
                if check.student_text:
                    matched_excerpt_windows.append(check.student_text)
            else:
                missing_concepts.append(line)
            trace.append(MathCheckResult(**check.as_dict()))
        return trace
