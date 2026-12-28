"""Ollama calls for generation: answer paragraph, criterion JSON, LLM question splitting."""
import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.services.rubric_generation import llm
from backend.app.services.rubric_generation.passages import Passage

OPTIONS = {"temperature": 0, "seed": 42}
FACTS = ["Two keys can map to one bucket.", "Chaining keeps a list per bucket."]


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


def test_answer_prompt_shows_the_table_rows_it_is_given():
    for rows in (["Row one is fast."], []):
        sent, fake = _capture([_reply("text")])
        with patch.object(httpx.Client, "post", fake):
            llm.write_part_answer("Explain hashing", "", _passages(), rows)
        assert ("The question includes a table, given as these sentences:\n- Row one is fast."
                in sent[0]["json"]["prompt"]) is bool(rows)


@pytest.mark.parametrize("reply", ["NOT_COVERED", "  not_covered. ", "\"NOT_COVERED\"\n"])
def test_not_covered_reply_returns_none(reply):
    with patch.object(httpx.Client, "post", lambda self, url, **kw: _reply(reply)):
        assert llm.write_part_answer("Explain hashing", "", _passages(), []) is None


def test_name_call_sends_part_and_facts_and_returns_the_name():
    sent, fake = _capture([_reply(json.dumps({"name": "Hash collisions"}))])
    with patch.object(httpx.Client, "post", fake):
        assert llm.name_criterion("Explain hashing", FACTS) == "Hash collisions"
    body = sent[0]["json"]
    assert body["format"] == "json"
    assert body["options"]["seed"] == 42
    assert "Explain hashing" in body["prompt"]
    assert all(f in body["prompt"] for f in FACTS)


def test_name_call_retries_once_on_bad_json():
    sent, fake = _capture([_reply("not json"), _reply(json.dumps({"name": " Hash collisions "}))])
    with patch.object(httpx.Client, "post", fake):
        assert llm.name_criterion("Explain hashing", FACTS) == "Hash collisions"
    assert len(sent) == 2


@pytest.mark.parametrize("bad", [
    "not json",
    json.dumps({}),
    json.dumps({"name": ""}),
    json.dumps({"name": "   "}),
    json.dumps({"name": 3}),
    json.dumps(["Hash collisions"]),
])
def test_name_call_returns_none_after_two_bad_replies(bad):
    sent, fake = _capture([_reply(bad), _reply(bad)])
    with patch.object(httpx.Client, "post", fake):
        assert llm.name_criterion("Explain hashing", FACTS) is None
    assert len(sent) == 2


def test_name_call_non_200_is_unavailable_not_bad_reply():
    sent, fake = _capture([_resp({"error": "boom"}, status=500)])
    with patch.object(httpx.Client, "post", fake):
        with pytest.raises(llm.GenerationUnavailable):
            llm.name_criterion("Explain hashing", FACTS)
    assert len(sent) == 1


def test_name_call_is_limited_in_length():
    # llama3.2 in JSON mode sometimes never stops, until the call times out and the question fails.
    sent, fake = _capture([_reply("text"), _reply(json.dumps({"name": "Hash collisions"}))])
    with patch.object(httpx.Client, "post", fake):
        llm.write_part_answer("Explain hashing", "", _passages(), [])
        llm.name_criterion("Explain hashing", FACTS)
    answer, name = (call["json"]["options"] for call in sent)
    assert "num_predict" not in answer
    assert name["num_predict"] == 48


# --- listing the facts of an answer ----------------------------------------------------------


def _list_facts(reply):
    sent, fake = _capture([_reply(reply)])
    with patch.object(httpx.Client, "post", fake):
        return llm.list_facts("Explain stacks.", " A stack is LIFO. Items are pushed. "), sent


def test_list_facts_prompt_carries_part_and_answer():
    _, sent = _list_facts("1. A stack is LIFO.")
    (call,) = sent
    assert "Exam question part: Explain stacks.\n" in call["json"]["prompt"]
    assert "Model answer:\nA stack is LIFO. Items are pushed.\n" in call["json"]["prompt"]
    assert "format" not in call["json"]
    assert {k: call["json"]["options"][k] for k in OPTIONS} == OPTIONS


def test_list_facts_reads_numbered_and_bulleted_lines_only():
    facts, _ = _list_facts('Here are the facts:\n1. A stack is LIFO.\n2) "Items are pushed."\n- Items are popped.\n\nDone')
    assert facts == ["A stack is LIFO", "Items are pushed", "Items are popped"]


def test_list_facts_keeps_each_line_one_fact():
    # The grader cuts a criterion at "; " and at a full stop followed by a space.
    facts, _ = _list_facts("1. Mohri et al. showed it; others followed.\n2. The entropy is 3.5 bits.")
    assert facts == ["Mohri et al showed it, others followed", "The entropy is 3.5 bits"]


def test_list_facts_drops_repeats():
    facts, _ = _list_facts("1. A stack is LIFO.\n2. Items are pushed.\n3. A stack is LIFO")
    assert facts == ["A stack is LIFO", "Items are pushed"]


@pytest.mark.parametrize("reply", ["", "The answer states no separate facts.", "1.", "-   ", '1. "."'])
def test_list_facts_without_a_list_is_empty(reply):
    assert _list_facts(reply)[0] == []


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


@pytest.fixture
def slow_ollama(monkeypatch):
    """A local server that answers a generation call after 0.4 s."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            time.sleep(0.4)
            body = b'{"response": "A slow answer."}'
            try:
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass  # the caller gave up first

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(llm, "httpx", httpx)  # instead of the offline stand-in from conftest
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    yield
    server.shutdown()
    server.server_close()


def test_a_short_feedback_limit_does_not_cut_generation_off(slow_ollama, monkeypatch):
    # A .env copied from an older .env.example holds OLLAMA_TIMEOUT_SECONDS=15, too short for
    # a slow machine to write an answer paragraph.
    monkeypatch.setattr(settings, "OLLAMA_TIMEOUT_SECONDS", 0.05)
    assert llm._generate("Explain hashing") == "A slow answer."


def test_generation_stops_at_its_own_limit(slow_ollama, monkeypatch):
    monkeypatch.setattr(settings, "OLLAMA_GENERATION_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(llm.GenerationTimeout):
        llm._generate("Explain hashing")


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
