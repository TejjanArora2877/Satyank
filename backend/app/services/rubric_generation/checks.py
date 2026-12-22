"""
Checks on generated facts and the marks split. Pure functions over the project's existing models and
grader; no model is loaded here.
"""
import math
import re
from typing import List, Tuple

import numpy as np

from backend.app.services.grading.engine import GradingEngine
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation.parts import _STARTS_INSTRUCTION

# Calibrated once on the NLP paper (Task 10): 4 of the 7 generated criteria kept only 1 point at 0.5,
# but every dropped point's best entailment against the passages was 0.007-0.138, so no value down
# to the 0.35 floor would keep a second point. Kept at 0.5; the cause is ungrounded points, not this.
ENTAIL_MIN = 0.5
OVERLAP_MAX = 0.85

_UNIT = 0.5


def entailments(pairs: List[Tuple[str, str]]) -> List[float]:
    """
    How likely each premise entails its hypothesis, in the order given. The pairs are sent sorted by
    length: the model pads every pair of a batch to the longest one, so mixing lengths wastes most of
    the work. The scores do not depend on the order.
    """
    order = sorted(range(len(pairs)), key=lambda i: len(pairs[i][0]) + len(pairs[i][1]))
    out = [0.0] * len(pairs)
    if pairs:
        for i, score in zip(order, ModelsLoader.predict_nli_batch([pairs[i] for i in order])):
            out[i] = score["entailment"]
    return out


def unsupported_points(points: List[str], premises: List[str]) -> List[str]:
    """Points that no premise entails with probability >= ENTAIL_MIN."""
    if not points:
        return []
    if not premises:
        return list(points)
    scores = entailments([(premise, point) for point in points for premise in premises])
    n = len(premises)
    return [point for i, point in enumerate(points) if max(scores[i * n:(i + 1) * n]) < ENTAIL_MIN]


def earned_by(answer: str, fact: str, question: str, name: str, model_answer: str) -> bool:
    """True if the grader would give `answer` at least half the marks of a criterion with this one fact."""
    result, _ = GradingEngine.evaluate_criterion(
        question=question, criterion_name=name, criterion_description=fact, max_marks=1.0,
        model_answer=model_answer, student_text=answer, citations=[], feedback_mode="none")
    return result.awarded_marks >= 0.5


# Points that describe the marking rather than the subject ("... are correctly identified").
_SELF_REFERENTIAL = re.compile(r"(?i)\b(?:correctly identified|correctly described|accurately described"
                               r"|correctly explained)\b")


def not_facts(points: List[str]) -> List[str]:
    """
    Points that are not a fact a student can state: those opening with an instruction verb or question
    word ("Describe ...", "How ...") and those about the marking ("... is correctly identified").
    """
    return [p for p in points
            if _STARTS_INSTRUCTION.match(p.strip()) or _SELF_REFERENTIAL.search(p)]


def has_item_counting_wording(description: str) -> bool:
    """True if the grader would treat the description as an item-counting enumeration."""
    return bool(GradingEngine._extract_enumeration_items(description)[0])


def overlapping(descriptions: List[str]) -> List[int]:
    """Indexes of later descriptions whose cosine with an earlier one is >= OVERLAP_MAX."""
    if len(descriptions) < 2:
        return []
    embs = np.asarray(ModelsLoader.encode_texts(descriptions))
    sims = embs @ embs.T
    return [j for j in range(1, len(descriptions))
            if any(float(sims[i, j]) >= OVERLAP_MAX for i in range(j))]


def split_marks(total: float, weights: List[int]) -> List[float]:
    """
    Split `total` across criteria in proportion to `weights`, in units of 0.5, by largest
    remainder. Each criterion first gets the 0.5 minimum; a sub-0.5 leftover of `total` goes
    to the first criterion with the largest weight so the sum equals `total`.
    """
    n = len(weights)
    if total <= 0 or n == 0 or any(w <= 0 for w in weights) or total < _UNIT * n:
        raise ValueError("cannot split marks: need total > 0, positive weights, and at least 0.5 per criterion")

    units = math.floor(total / _UNIT + 1e-9)
    spare = units - n
    weight_sum = sum(weights)
    ideal = [spare * w / weight_sum for w in weights]
    alloc = [math.floor(x + 1e-9) for x in ideal]
    leftover = spare - sum(alloc)
    order = sorted(range(n), key=lambda i: (-(ideal[i] - alloc[i]), i))
    for i in order[:leftover]:
        alloc[i] += 1

    marks = [(a + 1) * _UNIT for a in alloc]
    marks[weights.index(max(weights))] += total - units * _UNIT
    return [round(m, 4) for m in marks]
