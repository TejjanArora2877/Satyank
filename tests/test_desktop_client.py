"""The desktop app as a client: its saved choice, server addresses, the server check, and
the system-browser sign-in that ends on its loopback address."""
import hashlib
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from backend import desktop_client as dc


def test_choice_is_saved_and_bad_files_are_ignored(tmp_path):
    assert dc.load(tmp_path) is None
    dc.save({"mode": "server", "server_url": "https://Satyank.Example.edu"}, tmp_path)
    assert dc.load(tmp_path) == {"mode": "server", "server_url": "https://satyank.example.edu"}
    dc.save({"mode": "local"}, tmp_path)
    assert dc.load(tmp_path) == {"mode": "local"}
    joined = {"mode": "classroom", "address": "192.168.1.20:8443", "code": "ABCD-EFGH"}
    dc.save(joined, tmp_path)
    assert dc.load(tmp_path) == joined
    for bad in ("{", json.dumps({**joined, "code": "nope"}), json.dumps({**joined, "address": "a b"}),
                json.dumps({"mode": "classroom"}), json.dumps({"mode": "server", "server_url": "http://evil.example"}), json.dumps({"mode": "x"})):
        (tmp_path / dc.CONFIG_NAME).write_text(bad)
        assert dc.load(tmp_path) is None
    dc.reset(tmp_path)
    dc.reset(tmp_path)
    assert dc.load(tmp_path) is None


CLASSROOM = {"mode": "classroom", "address": "192.168.1.20:8443", "code": "ABCD-EFGH"}
SCHOOL = {"mode": "server", "server_url": "https://satyank.example.edu"}


def test_places_used_before(tmp_path):
    (tmp_path / dc.CONFIG_NAME).write_text(json.dumps(CLASSROOM))           # a file from before the list
    assert [(p["key"], p["name"]) for p in dc.places(tmp_path)] == [("ABCD-EFGH", "192.168.1.20:8443")]
    dc.save(SCHOOL, tmp_path)
    dc.save({"mode": "local"}, tmp_path)
    assert [p["name"] for p in dc.places(tmp_path)] == ["This computer", "satyank.example.edu", "192.168.1.20:8443"]
    # The teacher's address changed: the same classroom, first again, and its name is kept
    dc.save({**CLASSROOM, "address": "10.0.0.5:8443"}, tmp_path, name="Meera")
    dc.save({**CLASSROOM, "address": "10.0.0.6:8443"}, tmp_path)
    first = dc.places(tmp_path)[0]
    assert (first["name"], first["address"], len(dc.places(tmp_path))) == ("Meera", "10.0.0.6:8443", 3)
    assert dc.load(tmp_path) == {**CLASSROOM, "address": "10.0.0.6:8443"}
    dc.reset(tmp_path)
    assert dc.load(tmp_path) is None and len(dc.places(tmp_path)) == 3
    dc.forget("ABCD-EFGH", tmp_path)
    assert [p["key"] for p in dc.places(tmp_path)] == ["local", "https://satyank.example.edu"]
    for bad in ([1], "x", [{"mode": "x"}, SCHOOL, SCHOOL]):
        (tmp_path / dc.CONFIG_NAME).write_text(json.dumps({"places": bad}))
        assert len(dc.places(tmp_path)) <= 1


@pytest.mark.parametrize("typed, url", [
    ("satyank.example.edu", "https://satyank.example.edu"),
    ("  https://satyank.example.edu/some/page?x=1 ", "https://satyank.example.edu"),
    ("satyank.example.edu:8443", "https://satyank.example.edu:8443"),
    ("http://localhost:8000", "http://localhost:8000"),
    ("http://127.0.0.1:8000/", "http://127.0.0.1:8000"),
])
def test_addresses(typed, url):
    assert dc.normalize_server_url(typed) == url


@pytest.mark.parametrize("typed, message", [
    ("", "Type"), ("http://satyank.example.edu", "https://"), ("ftp://x.edu", "web address"),
    ("https://user:pw@x.edu", "user name"), ("https://x.edu:port", "port"),
])
def test_bad_addresses(typed, message):
    with pytest.raises(ValueError, match=message):
        dc.normalize_server_url(typed)


class _Fake(BaseHTTPRequestHandler):
    reply = {"mode": "enterprise"}

    def do_GET(self):  # noqa: N802
        body = json.dumps(self.reply).encode() if self.reply is not None else b"<html>not satyank</html>"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def fake_server():
    server = HTTPServer(("127.0.0.1", 0), _Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_server_check(fake_server, monkeypatch):
    monkeypatch.setattr(_Fake, "reply", {"mode": "enterprise", "user": None})
    assert dc.check_server(fake_server)["mode"] == "enterprise"
    monkeypatch.setattr(_Fake, "reply", {"mode": "individual"})
    with pytest.raises(ValueError, match="choose Individual"):
        dc.check_server(fake_server)
    monkeypatch.setattr(_Fake, "reply", None)
    with pytest.raises(ValueError, match="doesn't look like"):
        dc.check_server(fake_server)
    with pytest.raises(ValueError, match="couldn't reach"):
        dc.check_server("http://127.0.0.1:9", timeout=2)


def test_browser_sign_in_ends_on_the_loopback_address():
    got = []
    done = threading.Event()
    flow = dc.BrowserSignIn("https://satyank.example.edu", lambda code: (got.append(code), done.set()))
    with pytest.raises(ValueError):
        flow.start("github")
    start = urlsplit(flow.start("google"))
    assert (start.scheme, start.netloc, start.path) == ("https", "satyank.example.edu", "/auth/oidc/google/start")
    q = {k: v[0] for k, v in parse_qs(start.query).items()}
    assert q["handoff"] == hashlib.sha256(flow.secret.encode()).hexdigest() and flow.secret not in start.query
    port = int(q["port"])
    # What the server's redirect makes the browser open
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/satyank-signin?code=the-code", timeout=5) as r:
        assert r.status == 200 and b"signed in" in r.read()
    assert done.wait(5) and got == ["the-code"]
    claim = urlsplit(flow.claim_url("the-code"))
    assert claim.path == "/auth/desktop/claim" and parse_qs(claim.query)["secret"] == [flow.secret]
    # One sign-in only: the listener is gone
    with pytest.raises(OSError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/satyank-signin?code=again", timeout=2)
