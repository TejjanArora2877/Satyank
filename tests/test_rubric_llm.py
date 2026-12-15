"""Ollama calls for generation: answer paragraph, criterion JSON, LLM question splitting."""
import json
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.services.rubric_generation import llm
from backend.app.services.rubric_generation.passages import Passage

OPTIONS = {"temperature": 0, "seed": 42}
GOOD_CRITERION = {"name": "Hash collisions", "points": ["Two keys map to one bucket", "Chaining resolves it"]}


def _resp(body, status=200):
    return httpx.Response(status, json=body, request=httpx.Request("POST", "http://x/api/generate"))


def _reply(text):
    return _resp({"response": text})


def _passages():
    return [
        Passage("d1", "Algorithms", 12, "A hash table stores keys in buckets.", 3.0),
        Passage("d1", "Algorithms", 13, "Chaining keeps a list per bucket.", 2.0),
    ]


def _capture(replies):
    sent = []
    queue = list(replies)

    def fake_post(self, url, **kwargs):
        sent.append({"url": url, **kwargs})
        return queue.pop(0)

    return sent, fake_post


def test_answer_prompt_contains_numbered_passages_and_only_answer_rule():
    sent, fake = _capture([_reply("A hash table maps keys to buckets. " * 10)])
    with patch.object(httpx.Client, "post", fake):
        out = llm.write_part_answer("Explain hashing", "Hashing context.", _passages(), [])
    assert out.startswith("A hash table")
    body = sent[0]["json"]
    assert sent[0]["url"].endswith("/api/generate")
    assert "[P1]" in body["prompt"] and "[P2]" in body["prompt"]
    assert "only" in body["prompt"].lower() and "NOT_COVERED" in body["prompt"]
    assert "Hashing context." in body["prompt"]
    assert body["stream"] is False
    assert body["model"] == settings.OLLAMA_MODEL
    assert body["options"]["temperature"] == 0 and body["options"]["seed"] == 42
    assert {k: body["options"][k] for k in OPTIONS} == OPTIONS


def test_table_sentences_only_for_table_like_parts():
    for part, expected in [("Compare chaining and probing", True), ("Show the Table of costs", True),
                           ("Explain hashing", False)]:
        sent, fake = _capture([_reply("text")])
        with patch.object(httpx.Client, "post", fake):
            llm.write_part_answer(part, "", _passages(), ["Row one is fast."])
        assert ("Row one is fast." in sent[0]["json"]["prompt"]) is expected


@pytest.mark.parametrize("reply", ["NOT_COVERED", "  not_covered. ", "\"NOT_COVERED\"\n"])
def test_not_covered_reply_returns_none(reply):
    with patch.object(httpx.Client, "post", lambda self, url, **kw: _reply(reply)):
        assert llm.write_part_answer("Explain hashing", "", _passages(), []) is None


def test_criterion_call_retries_once_on_bad_json():
    sent, fake = _capture([_reply("not json"), _reply(json.dumps(GOOD_CRITERION))])
    with patch.object(httpx.Client, "post", fake):
        out = llm.write_criterion("Explain hashing", "A paragraph.")
    assert out == GOOD_CRITERION
    assert len(sent) == 2
    assert sent[0]["json"]["format"] == "json"
    assert sent[0]["json"]["options"]["seed"] == 42


@pytest.mark.parametrize("bad", [
    "not json",
    json.dumps({"name": "x"}),
    json.dumps({"name": "x", "points": "a; b"}),
    json.dumps({"name": 3, "points": ["a", "b"]}),
    json.dumps({"name": "x", "points": ["only one"]}),
    json.dumps({"name": "x", "points": ["a", "b", "c", "d", "e"]}),
    json.dumps({"name": "x", "points": ["a", ""]}),
    json.dumps({"name": "x", "points": ["a", 2]}),
    json.dumps(["a", "b"]),
])
def test_criterion_returns_none_after_two_bad_replies(bad):
    sent, fake = _capture([_reply(bad), _reply(bad)])
    with patch.object(httpx.Client, "post", fake):
        assert llm.write_criterion("Explain hashing", "A paragraph.") is None
    assert len(sent) == 2


def test_criterion_prompt_has_feedback_and_no_example_phrases_rule():
    sent, fake = _capture([_reply(json.dumps(GOOD_CRITERION))])
    with patch.object(httpx.Client, "post", fake):
        llm.write_criterion("Explain hashing", "A paragraph.", feedback="Point 2 is unsupported.")
    prompt = sent[0]["json"]["prompt"]
    assert "Point 2 is unsupported." in prompt
    for phrase in ("such as", "including", "e.g.", "for example"):
        assert phrase in prompt


def test_criterion_non_200_is_unavailable_not_bad_reply():
    sent, fake = _capture([_resp({"error": "boom"}, status=500)])
    with patch.object(httpx.Client, "post", fake):
        with pytest.raises(llm.GenerationUnavailable):
            llm.write_criterion("Explain hashing", "A paragraph.")
    assert len(sent) == 1


def test_llm_split_drops_lines_not_in_question():
    question = "Explain how hashing works and why collisions occur. Also describe chaining."
    reply = ("1. Explain how hashing works\n"
             "- \"why collisions occur\"\n"
             "* DESCRIBE CHAINING.\n"
             "Define a heap\n"
             "\n")
    with patch.object(httpx.Client, "post", lambda self, url, **kw: _reply(reply)):
        parts = llm.split_with_llm(question)
    assert [p.lower().strip(" .") for p in parts] == ["explain how hashing works", "why collisions occur",
                                                       "describe chaining"]
    assert not any("heap" in p.lower() for p in parts)


def test_timeout_raises_generation_timeout():
    def boom(self, url, **kw):
        raise httpx.ReadTimeout("slow")
    with patch.object(httpx.Client, "post", boom):
        with pytest.raises(llm.GenerationTimeout):
            llm.write_part_answer("Explain hashing", "", _passages(), [])
        with pytest.raises(llm.GenerationTimeout):
            llm.split_with_llm("Explain hashing and collisions.")


def test_connect_error_and_non_200_raise_unavailable():
    def boom(self, url, **kw):
        raise httpx.ConnectError("down")
    with patch.object(httpx.Client, "post", boom):
        with pytest.raises(llm.GenerationUnavailable):
            llm.write_part_answer("Explain hashing", "", _passages(), [])
    with patch.object(httpx.Client, "post", lambda self, url, **kw: _resp({}, status=503)):
        with pytest.raises(llm.GenerationUnavailable):
            llm.write_part_answer("Explain hashing", "", _passages(), [])


def test_model_available_rule():
    assert llm.model_available([settings.OLLAMA_MODEL])
    assert llm.model_available(["llama3.2:1b"])
    assert not llm.model_available(["mistral:7b"])
    assert not llm.model_available([])


def _tags(names):
    return httpx.Response(200, json={"models": [{"name": n} for n in names]},
                          request=httpx.Request("GET", "http://x/api/tags"))


def test_ollama_ready_true_false_and_exception():
    with patch.object(httpx.Client, "get", lambda self, url, **kw: _tags(["llama3.2:latest"])):
        assert llm.ollama_ready() is True
    with patch.object(httpx.Client, "get", lambda self, url, **kw: _tags(["other"])):
        assert llm.ollama_ready() is False
    assert llm.ollama_ready() is False  # offline stand-in refuses the connection


def test_health_still_reports_ollama_ready_with_shared_rule():
    async def fake_get(self, url, **kw):
        return _tags(["llama3.2:latest"])

    with patch.object(httpx.AsyncClient, "get", fake_get):
        data = TestClient(app).get("/health").json()
    assert data["ollama_ready"] is True

    async def fake_other(self, url, **kw):
        return _tags(["mistral:7b"])

    with patch.object(httpx.AsyncClient, "get", fake_other):
        assert TestClient(app).get("/health").json()["ollama_ready"] is False


@pytest.mark.parametrize("reply", [
    "NOT_COVERED. The passages do not mention hashing.",
    "I'm sorry, but the passages do not cover this.",
    "Sorry.\nNOT_COVERED",
    "The provided passages do not discuss this topic.",
    "There is no information about this in the text.",
    "I cannot answer this from the passages.",
    "not covered",
])
def test_refusals_and_embedded_token_are_not_covered(reply):
    with patch.object(httpx.Client, "post", lambda self, url, **kw: _reply(reply)):
        assert llm.write_part_answer("Explain hashing", "", _passages(), []) is None


def test_genuine_answer_mentioning_passages_is_kept():
    text = "Regular languages are closed under union, as the passages show. " * 3
    with patch.object(httpx.Client, "post", lambda self, url, **kw: _reply(text)):
        assert llm.write_part_answer("Explain closure", "", _passages(), []) == text.strip()


@pytest.mark.parametrize("exc", [httpx.InvalidURL("bad"), httpx.StreamError("bad")])
def test_non_http_error_httpx_exceptions_are_unavailable(exc):
    def boom(self, url, **kw):
        raise exc
    with patch.object(httpx.Client, "post", boom):
        with pytest.raises(llm.GenerationUnavailable):
            llm.write_part_answer("Explain hashing", "", _passages(), [])


def test_ollama_ready_false_on_invalid_url():
    def boom(self, url, **kw):
        raise httpx.InvalidURL("bad")
    with patch.object(httpx.Client, "get", boom):
        assert llm.ollama_ready() is False
