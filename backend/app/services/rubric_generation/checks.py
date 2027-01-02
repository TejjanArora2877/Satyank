"""
Checks on generated facts and the marks split. Pure functions over the project's existing models and
grader; no model is loaded here.
"""
import math
from typing import List, Tuple

import numpy as np

from backend.app.services.grading.engine import GradingEngine
from backend.app.services.models_loader import ModelsLoader

# A text "states" a fact or a table cell, or says the same as another, when the NLI model gives the
# entailment at least this probability.
ENTAIL_MIN = 0.5
OVERLAP_MAX = 0.85
# How a generated criterion is marked: by meaning, since it is made of facts in words. The grader's maths
# check reads names in them such as "3NF" or "TCP/IP" as expressions and would mark a fact on those alone.
ANSWER_TYPE = "prose"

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


def earned_by(answer: str, fact: str, question: str, model_answer: str) -> bool:
    """True if the grader would give `answer` at least half the marks of a criterion with this one fact."""
    result, _ = GradingEngine.evaluate_criterion(
        question=question, criterion_name="", criterion_description=fact, max_marks=1.0,
        model_answer=model_answer, student_text=answer, citations=[], feedback_mode="none", answer_type=ANSWER_TYPE)
    return result.awarded_marks >= 0.5


def has_item_counting_wording(description: str) -> bool:
    """True if the grader would treat the description as an item-counting enumeration."""
    return bool(GradingEngine._extract_enumeration_items(description)[0])


def mixed_up(rows: List[str]) -> List[bool]:
    """For each table row, whether the grader takes it for the same entry as another one. Such rows contradict
    each other to it, and a student who copies the table gets nothing for them."""
    entries = [GradingEngine._extract_linearized_subject(row) for row in rows]
    names = [entry[1] if entry else None for entry in entries]
    return [name is not None and names.count(name) > 1 for name in names]


def joined(facts: List[str]) -> str:
    """The facts as one criterion description, in which the grader still reads each of them as one."""
    description = "; ".join(facts)
    # Rarely the joined text reads as something else: two colons look like a list inside one fact, and
    # "such as DNA" runs on into the next fact. Full stops keep the facts apart then.
    if (has_item_counting_wording(description)
            or len(GradingEngine._extract_propositions(description, keep_math_only=False)) < len(facts)):
        return ". ".join(facts)
    return description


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
