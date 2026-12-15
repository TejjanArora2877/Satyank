"""
Ollama calls for textbook-grounded generation. This is the only module that talks to the LLM
for generation: one answer paragraph per part, one criterion per part, and an LLM fallback for
splitting a question into parts. Every call is deterministic (temperature 0, seed 42).
"""
import json
import re
from typing import Any, Dict, List, Optional

import httpx

from backend.app.config import settings
from backend.app.services.rubric_generation.passages import Passage

OPTIONS: Dict[str, Any] = {"temperature": 0, "seed": 42}
NOT_COVERED = "NOT_COVERED"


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


def _generate(prompt: str, json_format: bool = False) -> str:
    body: Dict[str, Any] = {
        "model": settings.OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
        "options": {**OPTIONS, "num_ctx": settings.OLLAMA_PARSER_NUM_CTX},
    }
    if json_format:
        body["format"] = "json"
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
    """One answer paragraph for a part, from the passages only; None when they do not cover it."""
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
    if table_sentences and re.search(r"table|compar", part, re.I):
        lines.append("\nThe question includes a table, given as these sentences:\n"
                     + "\n".join(f"- {s}" for s in table_sentences))
    lines.append(f"\nQuestion part: {part.strip()}")
    lines.append(f"\nPassages:\n{numbered}")
    lines.append("\nAnswer:")
    reply = _generate("\n".join(lines)).strip()
    if not reply or _is_not_covered(reply):
        return None
    return reply


def _criterion_from(text: str) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    name, points = data.get("name"), data.get("points")
    if not isinstance(name, str) or not name.strip():
        return None
    if not isinstance(points, list) or not 2 <= len(points) <= 4:
        return None
    if not all(isinstance(p, str) and p.strip() for p in points):
        return None
    return {"name": name.strip(), "points": [p.strip() for p in points]}


def write_criterion(part: str, paragraph: str, feedback: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """A rubric criterion {"name", "points"} for a part, from its answer paragraph; None if the model
    twice returns something unusable."""
    prompt = (
        "You are writing one marking criterion for an exam question part, from its model answer.\n"
        "Reply with JSON only, in exactly this shape: "
        '{"name": "<short name, at most 8 words>", "points": ["<point 1>", "<point 2>"]}\n'
        "Rules:\n"
        "- Give 2 to 4 points. Each point is one short, self-contained, checkable statement taken "
        "from the model answer.\n"
        "- Do not add facts that are not in the model answer.\n"
        "- Never use the phrases \"such as\", \"including\", \"e.g.\" or \"for example\" in a point. "
        "State each item directly.\n\n"
        f"Question part: {part.strip()}\n\nModel answer:\n{paragraph.strip()}\n"
    )
    if feedback:
        prompt += f"\nA previous attempt was rejected. Fix this: {feedback.strip()}\n"
    for _ in range(2):
        criterion = _criterion_from(_generate(prompt, json_format=True))
        if criterion:
            return criterion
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
