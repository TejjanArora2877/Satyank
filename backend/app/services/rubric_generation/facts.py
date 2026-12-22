"""
The facts one question part is marked on. llama3.2 lists every separate fact of the answer it wrote; code
decides which of them count. A fact must be the answer's, the textbook's, and something the student has
to know: not what the question already says, and not what the grader would credit for repeating it.
"""
from typing import List, Tuple

from backend.app.services.rubric_generation import checks, llm
from backend.app.services.rubric_generation.passages import Passage
from backend.app.services.rubric_generation.windows import premise_units


def _entails(premises: List[str], hypothesis: str) -> bool:
    return max(checks.entailments([(p, hypothesis) for p in premises]), default=0.0) >= checks.ENTAIL_MIN


def choose_facts(part: str, context: str, asked: str, paragraph: str,
                 passages: List[Passage]) -> Tuple[List[str], bool]:
    """
    The facts to mark for `part`, whose answer is `paragraph`, and whether the textbook backs them.
    `context` is what the question says before its parts, `asked` all of its own text. When no fact is backed, the answer's other new facts are returned
    with False; ([], False) when nothing is usable.
    """
    said = premise_units([asked])

    def is_new(fact: str) -> bool:
        return not (checks.has_item_counting_wording(fact)
                    or _entails(said, fact)
                    or checks.earned_by(asked, fact, question=f"{context} {part}".strip(), model_answer=paragraph))

    def usable(facts: List[str]) -> List[str]:
        kept: List[str] = []
        for fact in facts:
            repeats = any(_entails([k], fact) and _entails([fact], k) for k in kept)
            if not repeats and is_new(fact):
                kept.append(fact)
        return kept

    listed = llm.list_facts(part, paragraph)
    not_in_answer = checks.unsupported_points(listed, premise_units([paragraph]))
    stated = [f for f in listed if f not in not_in_answer]
    unbacked = checks.unsupported_points(stated, premise_units([p.text for p in passages]))
    facts = usable([f for f in stated if f not in unbacked])
    if facts:
        return facts, True
    return usable(unbacked), False
