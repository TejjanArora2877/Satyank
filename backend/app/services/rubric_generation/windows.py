"""
The stretches of text a fact is checked against. The NLI model reads at most 256 tokens and often calls
a sentence buried in a long passage "neutral", so whole textbook chunks are poor premises; windows of a
few sentences keep the check strict but stop it missing stated facts.
"""
import re
from typing import List

from backend.app.services.models_loader import ModelsLoader

# Longest window: the model's 256 tokens less room for the fact it is checked against.
WINDOW_TOKENS = 190

_SENTENCE_END = re.compile(r"(?<=[.?!])\s+(?=[A-Z0-9(\[\"'])")


def sentences(text: str) -> List[str]:
    out: List[str] = []
    for line in (text or "").splitlines():
        out.extend(s.strip() for s in _SENTENCE_END.split(line.strip()) if s.strip())
    return out


def one_sentence(text: str) -> str:
    """The text without the places inside it where the grader cuts a criterion in two: "; ", and a full stop,
    question mark or exclamation mark before a space ("et al.", a column called "Stable?")."""
    return re.sub(r"[.?!]+(?=\s)", "", re.sub(r";\s+", ", ", text))


def premise_units(texts: List[str]) -> List[str]:
    """Each sentence and each pair of adjacent sentences of the texts."""
    units: List[str] = []
    for text in texts:
        sents = sentences(text)
        units.extend(sents)
        units.extend(f"{a} {b}" for a, b in zip(sents, sents[1:]))
    return list(dict.fromkeys(units))


def long_windows(texts: List[str]) -> List[str]:
    """From every sentence on, as many as fit in WINDOW_TOKENS; only windows longer than premise_units has."""
    out: List[str] = []
    for text in texts:
        sents = sentences(text)
        if len(sents) < 3:
            continue
        # Padding and truncation are settings on the tokenizer, which the grader shares, maybe in another thread
        # right now. So they are asked for as predict_nli_batch does, and the padding is not counted.
        tokens = ModelsLoader.get_nli_tokenizer()(sents, add_special_tokens=False, padding=True, truncation=True, max_length=256)
        sizes = [sum(mask) for mask in tokens["attention_mask"]]
        for start in range(len(sents)):
            end, used = start, 0
            while end < len(sents) and used + sizes[end] <= WINDOW_TOKENS:
                used += sizes[end]
                end += 1
            if end - start > 2:
                out.append(" ".join(sents[start:end]))
    return list(dict.fromkeys(out))
