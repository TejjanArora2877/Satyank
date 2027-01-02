"""Web problems through the API (M9): creating one, its tests (specs checked, no answers),
starter files, submissions stored as file bundles, what's refused (input, the playground,
other kinds' languages), the frame page's headers, the classroom network and similarity.
Nothing here needs Chromium: judging itself is in tests/coding/test_web_problems.py."""
import json

import pytest
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app
from backend.app.services.auth import accounts
from backend.app.services.coding import similarity as S, starters, web

pytestmark = pytest.mark.real_auth
H = {"X-Satyank-Request": "1"}
SPEC = {"steps": [{"expect": "text", "selector": "h1", "equals": "Hello"}]}


@pytest.fixture(autouse=True)
def web_available(monkeypatch):
    from backend.app.services.coding.languages import registry
    monkeypatch.setattr(registry, "availability", lambda lang: None)


def _client(username, role):
    password = f"{username} password 1"
    if not accounts.find_user(username):
        accounts.create_user(username, username.title(), role, password=password)
    c = TestClient(app, headers=H)
    assert c.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200
    return c


@pytest.fixture
def teacher():
    return _client("teach", "teacher")


@pytest.fixture
def problem(teacher):
    r = teacher.post("/api/coding/problems", json={"title": "Greeting page", "kind": "web", "statement": "Say hello."})
    assert r.status_code == 201, r.text
    return r.json()


def test_web_problem_defaults(problem, teacher):
    assert problem["kind"] == "web" and problem["time_limit_ms"] == 5000
    langs = {lang["id"]: lang for lang in teacher.get("/api/coding/languages").json()}
    assert langs["html"]["family"] == "web" and langs["react"]["family"] == "web"
    assert json.loads(langs["react"]["template"])["files"]["App.jsx"].startswith("import { useState }")
    starter = teacher.get(f"/api/coding/problems/{problem['id']}/starter", params={"language": "html"}).json()["source"]
    assert set(json.loads(starter)["files"]) == {"index.html", "style.css", "script.js"}


def test_tests_are_specs_without_answers(problem, teacher):
    pid = problem["id"]
    r = teacher.post(f"/api/coding/problems/{pid}/tests", json={"input": json.dumps(SPEC), "group": "samples"})
    assert r.status_code == 201, r.text
    bad = teacher.post(f"/api/coding/problems/{pid}/tests", json={"input": '{"steps": [{"do": "fly"}]}'})
    assert bad.status_code == 400 and "isn't an action" in bad.json()["detail"]
    with_answer = teacher.post(f"/api/coding/problems/{pid}/tests", json={"input": json.dumps(SPEC), "answer": "x"})
    assert with_answer.status_code == 400 and "no expected output" in with_answer.json()["detail"]
    p = teacher.get(f"/api/coding/problems/{pid}").json()
    assert sum(len(g["tests"]) for g in p["groups"]) == 1


def test_only_web_languages_fit_a_web_problem(problem, teacher):
    pid = problem["id"]
    teacher.post(f"/api/coding/problems/{pid}/tests", json={"input": json.dumps(SPEC), "group": "samples"})
    ok = teacher.post(f"/api/coding/problems/{pid}/run", json={"language": "react", "source": "export default () => <h1>Hello</h1>;"})
    assert ok.status_code in (200, 201, 202), ok.text
    wrong = teacher.post(f"/api/coding/problems/{pid}/run", json={"language": "python", "source": "print(1)"})
    assert wrong.status_code == 400
    with_input = teacher.post(f"/api/coding/problems/{pid}/run", json={"language": "html", "source": "<h1>x</h1>", "stdin": "1"})
    assert with_input.status_code == 400
    playground = teacher.post("/api/coding/runs", json={"language": "html", "source": "<h1>x</h1>"})
    assert playground.status_code == 400 and "preview" in playground.json()["detail"]
    # A stdio problem doesn't accept web languages
    other = teacher.post("/api/coding/problems", json={"title": "A+B"}).json()
    teacher.post(f"/api/coding/problems/{other['id']}/tests", json={"input": "1 2", "answer": "3", "group": "samples"})
    refused = teacher.post(f"/api/coding/problems/{other['id']}/run", json={"language": "html", "source": "<p>"})
    assert refused.status_code == 400


def test_submissions_are_stored_as_file_bundles(problem, teacher):
    pid = problem["id"]
    teacher.post(f"/api/coding/problems/{pid}/tests", json={"input": json.dumps(SPEC), "group": "samples"})
    r = teacher.post(f"/api/coding/problems/{pid}/run", json={"language": "html", "source": "<h1>Hello</h1>"})
    with get_db() as conn:
        src = conn.execute("SELECT source FROM code_submissions WHERE id = ?", (r.json()["submission_id"],)).fetchone()[0]
    assert json.loads(src) == {"files": {"index.html": "<h1>Hello</h1>"}}
    evil = teacher.post(f"/api/coding/problems/{pid}/run",
                        json={"language": "html", "source": json.dumps({"files": {"../../x.html": "x"}})})
    assert evil.status_code == 400


def test_frame_page_has_its_own_policy():
    from backend.app.config import BASE_DIR
    from backend.app.services.auth.middleware import SecurityHeadersMiddleware

    async def page(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/html")]})
        await send({"type": "http.response.body", "body": b"<html></html>"})

    sent = []

    async def capture(message):
        sent.append(message)

    import asyncio
    mw = SecurityHeadersMiddleware(page, BASE_DIR / "frontend" / "index.html")
    for path in ("/web/frame.html", "/"):
        sent.clear()
        asyncio.run(mw({"type": "http", "path": path}, None, capture))
        headers = dict(sent[0]["headers"])
        if path == "/web/frame.html":
            assert headers[b"content-security-policy"] == web.FRAME_CSP.encode()
            assert headers[b"x-frame-options"] == b"SAMEORIGIN"
            assert b"connect-src" not in headers[b"content-security-policy"]   # default-src 'none' covers it
        else:
            assert b"default-src 'self'" in headers[b"content-security-policy"]
            assert headers[b"x-frame-options"] == b"DENY"


def test_classroom_network_serves_the_web_runtime():
    from backend.app.services.classroom import path_allowed
    assert path_allowed("/web/frame.html", set()) and path_allowed("/web/react-vendor.js", set())
    assert not path_allowed("/web/../app.db", set())


def test_similarity_compares_the_files_of_a_page():
    a = web.bundle({"index.html": "<ul id=list></ul>", "app.js": starters.WEB_FILES["react"]["App.jsx"] * 3})
    b = web.bundle({"index.html": "<ul id=items></ul>", "main.js": starters.WEB_FILES["react"]["App.jsx"].replace("count", "n") * 3})
    report = S.compare([{"id": "a", "language": "html", "source": a}, {"id": "b", "language": "html", "source": b}], {}, [])
    assert report["pairs"] and report["pairs"][0]["score"] > 0.7
    assert "/* ── app.js ── */" in S.readable(a, "html")
