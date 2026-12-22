"""
The facts one question part is marked on. llama3.2 lists every separate fact of the answer it wrote; code
decides which of them count. A fact must be the answer's, the textbook's, and something the student has
to know: not what the question already says, and not what the grader would credit for repeating it.
"""
from dataclasses import dataclass
from typing import List, Tuple

from backend.app.services.rubric_generation import checks, llm
from backend.app.services.rubric_generation.passages import Passage
from backend.app.services.rubric_generation.windows import premise_units


@dataclass
class ChosenFacts:
    kept: List[str]
    backed: bool  # the textbook states them; when it states none of the usable facts, they are used without
    earned: List[str]  # backed facts left out only because repeating the question earns them


def _entails(premises: List[str], hypothesis: str) -> bool:
    return max(checks.entailments([(p, hypothesis) for p in premises]), default=0.0) >= checks.ENTAIL_MIN


def choose_facts(part: str, context: str, asked: str, paragraph: str, passages: List[Passage]) -> ChosenFacts:
    """
    The facts to mark for `part`, whose answer is `paragraph`. `context` is what the question says before
    its parts, `asked` all of its own text.
    """
    said = premise_units([asked])

    def usable(facts: List[str]) -> Tuple[List[str], List[str]]:
        """The facts to mark, and those left out only because repeating the question earns them."""
        kept: List[str] = []
        earned: List[str] = []
        for fact in facts:
            if checks.has_item_counting_wording(fact) or _entails(said, fact):
                continue
            if any(_entails([k], fact) and _entails([fact], k) for k in kept):
                continue  # says the same as one already kept
            given_away = checks.earned_by(asked, fact, question=f"{context} {part}".strip(), model_answer=paragraph)
            (earned if given_away else kept).append(fact)
        return kept, earned

    listed = llm.list_facts(part, paragraph)
    not_in_answer = checks.unsupported_points(listed, premise_units([paragraph]))
    stated = [f for f in listed if f not in not_in_answer]
    unbacked = checks.unsupported_points(stated, premise_units([p.text for p in passages]))
    kept, earned = usable([f for f in stated if f not in unbacked])
    if kept:
        return ChosenFacts(kept, True, earned)
    return ChosenFacts(usable(unbacked)[0], False, earned)
