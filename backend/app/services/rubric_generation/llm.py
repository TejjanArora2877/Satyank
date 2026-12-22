"""
Ollama calls for textbook-grounded generation. This is the only module that talks to the LLM
for generation: one answer paragraph per part, the list of separate facts in that answer, a short
name for a criterion built from a teacher's answer, and an LLM fallback for splitting a question
into parts. Which of the listed facts are marked is decided by code (facts.py). Every call is
deterministic (temperature 0, seed 42).
"""
import json
import re
from typing import Any, Dict, List, Optional

import httpx

from backend.app.config import settings
from backend.app.services.rubric_generation.passages import Passage

OPTIONS: Dict[str, Any] = {"temperature": 0, "seed": 42}
NOT_COVERED = "NOT_COVERED"

# Longest reply to the naming call. In JSON mode llama3.2 sometimes never stops writing, and the call
# then runs into the timeout and the whole question fails. A name of 8 words fits many times over.
NAME_MAX_TOKENS = 48


class GenerationUnavailable(Exception):
    """Ollama cannot be reached or answered with an error."""


class GenerationTimeout(Exception):
    """An Ollama call timed out."""


def model_available(model_names: List[str]) -> bool:
    """True when the configured model (or a llama3.2 variant) is among the installed models."""
    for m in model_names:
        if m and (settings.OLLAMA_MODEL in m or m.startswith("llama3.2")):
            return True
    return False


def ollama_ready() -> bool:
    try:
        with httpx.Client(timeout=2.0) as client:
            resp = client.get(f"{settings.OLLAMA_BASE_URL}/api/tags")
        if resp.status_code != 200:
            return False
        names = [m.get("name") for m in resp.json().get("models", [])]
        return model_available(names)
    except Exception:
        return False


def _generate(prompt: str, json_format: bool = False, max_tokens: Optional[int] = None) -> str:
    body: Dict[str, Any] = {
        "model": settings.OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
        "options": {**OPTIONS, "num_ctx": settings.OLLAMA_PARSER_NUM_CTX},
    }
    if json_format:
        body["format"] = "json"
    if max_tokens is not None:
        body["options"]["num_predict"] = max_tokens
    try:
        with httpx.Client(timeout=settings.OLLAMA_TIMEOUT_SECONDS) as client:
            resp = client.post(f"{settings.OLLAMA_BASE_URL}/api/generate", json=body)
    except httpx.TimeoutException as e:
        raise GenerationTimeout(str(e) or "Ollama call timed out") from e
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError) as e:
        raise GenerationUnavailable(str(e) or "Ollama is unreachable") from e
    if resp.status_code != 200:
        raise GenerationUnavailable(f"Ollama returned HTTP {resp.status_code}")
    try:
        return str(resp.json()["response"])
    except (ValueError, KeyError, TypeError) as e:
        raise GenerationUnavailable("Ollama returned an unreadable reply") from e


_REFUSAL_OPENINGS = re.compile(
    r"^\W*(?:i cannot|i can't|i can not|i'm sorry|i am sorry|sorry|the passages do not|the passages don't|"
    r"the provided passages do not|the provided passages don't|there is no information)",
    re.I)


def _is_not_covered(text: str) -> bool:
    """NOT_COVERED anywhere in the reply, or a reply that opens with an obvious refusal."""
    if re.search(r"not[_\s]*covered", text, re.I):
        return True
    return bool(_REFUSAL_OPENINGS.match(text.strip().replace("\u2019", "'")))


def write_part_answer(part: str, context: str, passages: List[Passage],
                      table_sentences: List[str]) -> Optional[str]:
    """One answer paragraph for a part, from the passages only; None when they do not cover it.
    `table_sentences`: the rows of the question's table, for the part it belongs to."""
    numbered = "\n\n".join(f"[P{i}] {p.text}" for i, p in enumerate(passages, 1))
    lines = [
        "You are writing a model answer for an exam question, using only a textbook.",
        f"Answer ONLY from the numbered passages below ([P1] to [P{len(passages)}]). "
        "Do not use any other knowledge and do not add facts that are not in the passages.",
        "Write one plain paragraph of 60 to 180 words, with no bullet points, no headings and no "
        "passage labels in the text.",
        f"If the passages do not answer the question part, reply with exactly {NOT_COVERED} and nothing else.",
    ]
    if context.strip():
        lines.append(f"\nQuestion context: {context.strip()}")
    if table_sentences:
        lines.append("\nThe question includes a table, given as these sentences:\n"
                     + "\n".join(f"- {s}" for s in table_sentences))
    lines.append(f"\nQuestion part: {part.strip()}")
    lines.append(f"\nPassages:\n{numbered}")
    lines.append("\nAnswer:")
    reply = _generate("\n".join(lines)).strip()
    if not reply or _is_not_covered(reply):
        return None
    return reply


_LIST_LINE = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+(.*\S)")


def list_facts(part: str, answer: str) -> List[str]:
    """
    Every separate fact the answer states, each as one sentence without its final full stop. Lines that
    are not list items (an introduction, a closing remark) are ignored; no list gives [].
    """
    prompt = (
        "List every separate fact the model answer states, one per line, numbered.\n"
        "Write each fact as one short, complete sentence that names what it is about, so that it can be understood "
        "on its own. Do not use \"it\", \"this\" or \"they\". Do not use \"such as\", \"including\", \"e.g.\" or \"for example\".\n"
        "Keep the model answer's own technical words, names, dates and numbers. Do not add anything the model "
        "answer does not say, and leave out sentences that only introduce or summarise.\n\n"
        f"Exam question part: {part}\n\nModel answer:\n{answer.strip()}\n\nFacts:\n"
    )
    facts = []
    for line in _generate(prompt).splitlines():
        m = _LIST_LINE.match(line)
        if m:
            fact = m.group(1).strip().strip('"').rstrip(".")
            # The grader cuts a criterion at "; " and at a full stop followed by a space ("et al.", "v."),
            # which would turn this one fact into two.
            facts.append(re.sub(r"\.(?=\s)", "", re.sub(r";\s+", ", ", fact)))
    return list(dict.fromkeys(f for f in facts if f))


def _name_from(text: str) -> Optional[str]:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    name = data.get("name") if isinstance(data, dict) else None
    if not isinstance(name, str) or not name.strip():
        return None
    return name.strip()


def name_criterion(part: str, facts: List[str]) -> Optional[str]:
    """A short name for the criterion marking these facts; None if the model twice returns something
    unusable (the caller then names it from the part's own wording)."""
    prompt = (
        "Name this marking criterion for an exam question part.\n"
        'Reply with JSON only, in exactly this shape: {"name": "<short name, at most 8 words>"}\n\n'
        f"Question part: {part.strip()}\n\nThe facts it marks:\n"
        + "\n".join(f"- {f.strip()}" for f in facts) + "\n"
    )
    for _ in range(2):
        name = _name_from(_generate(prompt, json_format=True, max_tokens=NAME_MAX_TOKENS))
        if name:
            return name
    return None


def _clean_line(line: str) -> str:
    line = line.strip()
    line = re.sub(r"^(?:[-*•]+|\(?\d+[.)]|\(?[a-zA-Z][.)])\s+", "", line)
    return line.strip().strip("\"'“”‘’").strip()


def split_with_llm(question_text: str) -> List[str]:
    """Ask the model for the separate things the question asks for; keep only lines that are
    quoted from the question (case-insensitive substrings)."""
    prompt = (
        "List the separate things this exam question asks the student to do or answer.\n"
        "Write one per line, copying the words exactly from the question. No numbering, no bullets, "
        "no commentary, and do not add anything that is not in the question.\n\n"
        f"Question:\n{question_text.strip()}\n\nParts:"
    )
    haystack = question_text.lower()
    kept: List[str] = []
    for raw in _generate(prompt).splitlines():
        line = _clean_line(raw)
        if line and line.lower() in haystack and line not in kept:
            kept.append(line)
    return kept
