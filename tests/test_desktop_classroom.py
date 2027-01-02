"""Joining a classroom: the code, the one certificate that is trusted, and the relay between
the student's window and the teacher's computer, over real HTTPS."""
import hashlib
import socket
import ssl
import subprocess
import sys

import httpx
import pytest

from backend import classroom_code, desktop_classroom as dcl
from backend.app.config import settings
from backend.app.data_folder import BASE_DIR
from backend.app.main import app
from backend.app.services import classes, classroom
from backend.app.services.auth import accounts

pytestmark = pytest.mark.real_auth

H = {"X-Satyank-Request": "1"}


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _echo(scope, receive, send):
    """Stands in for the app where a test needs to see exactly what arrives."""
    digest, size, biggest = hashlib.sha256(), 0, 0
    while True:
        m = await receive()
        part = m.get("body", b"")
        digest.update(part)
        size, biggest = size + len(part), max(biggest, len(part))
        if not m.get("more_body"):
            break
    if scope["path"] == "/api/auth/state":
        body, extra = b'{"listener": "classroom"}', []
    else:
        seen = {k.decode(): v.decode() for k, v in scope["headers"]}
        body = repr({"sha": digest.hexdigest(), "size": size, "biggest": biggest, "headers": seen,
                     "path": scope["raw_path"].decode(), "query": scope["query_string"].decode()}).encode()
        extra = [(b"set-cookie", b"a=1; Path=/; Secure; HttpOnly"), (b"set-cookie", b"b=secure; Path=/"),
                 (b"strict-transport-security", b"max-age=1"), (b"x-kept", b"yes")]
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-length", str(len(body)).encode()), *extra]})
    await send({"type": "http.response.body", "body": body})


class Teacher:
    """A teacher's computer that can start and stop hosting."""

    def __init__(self, folder, monkeypatch, port=None):
        self.folder, self.patch, self.port = folder, monkeypatch, port or _free_port()
        self.host = classroom.ClassroomHost()

    def open(self, app=app):
        self.patch.setattr(settings, "DATA_DIR", self.folder)
        return self.host.start(port=self.port, app=app)

    @property
    def address(self):
        return f"127.0.0.1:{self.port}"


@pytest.fixture
def teacher(tmp_path, monkeypatch):
    t = Teacher(tmp_path / "teacher", monkeypatch)
    yield t
    t.host.stop()


@pytest.fixture
def join():
    relays = []

    def start(address, code):
        relay = dcl.Relay(address, code)
        relay.start()
        relays.append(relay)
        return relay
    yield start
    for r in relays:
        r.stop()


def _window(relay):
    return httpx.Client(base_url=relay.url, headers={**H, "Origin": relay.url}, trust_env=False, timeout=20)


# ─── Trust ───────────────────────────────────────────────────────────────────

def test_python_accepts_only_the_pinned_certificate(teacher, tmp_path):
    teacher.open()
    mine = ssl.get_server_certificate(("127.0.0.1", teacher.port))
    # The same names, another key: exactly what an imposter on the network could make
    other = classroom.certificate(classroom.host_names(), classroom.lan_addresses(), folder=tmp_path / "imposter")[0]

    def connect(context):
        with socket.create_connection(("127.0.0.1", teacher.port), timeout=5) as s:
            with context.wrap_socket(s, server_hostname="127.0.0.1") as tls:
                return tls.version()

    assert connect(dcl._trust_only(mine)).startswith("TLSv1.")
    with pytest.raises(ssl.SSLCertVerificationError):
        connect(dcl._trust_only(other.read_text()))
    with pytest.raises(ssl.SSLCertVerificationError):
        connect(ssl.create_default_context())


def test_codes():
    assert classroom_code.normalize(" abcd efgh ") == classroom_code.normalize("ABCD-EFGH") == "ABCD-EFGH"
    for bad in ("", "ABCD", "ABCD-EFG0", "ABCD-EFGH-J"):
        with pytest.raises(ValueError):
            classroom_code.normalize(bad)


@pytest.mark.parametrize("typed, address", [
    ("192.168.1.20", "192.168.1.20:8443"), (" https://192.168.1.20:9000/ ", "192.168.1.20:9000"),
    ("Laptop.local", "laptop.local:8443"), ("10.0.0.5:8443", "10.0.0.5:8443")])
def test_addresses(typed, address):
    assert dcl.normalize_address(typed) == address


@pytest.mark.parametrize("typed", ["", "ftp://x", "a b", "user@10.0.0.5", "10.0.0.5:port", "10.0.0.5:99999", "<b>"])
def test_bad_addresses(typed):
    with pytest.raises(ValueError):
        dcl.normalize_address(typed)


def test_a_wrong_code_or_another_computer_is_refused(teacher):
    status = teacher.open()
    wrong = "AAAA-AAAA" if status["code"] != "AAAA-AAAA" else "BBBB-BBBB"
    with pytest.raises(ValueError, match="doesn't match"):
        dcl.verify(teacher.address, wrong)
    with pytest.raises(dcl.ClassroomUnreachable, match="Can't reach"):
        dcl.verify(f"127.0.0.1:{_free_port()}", status["code"])


def test_a_school_address_is_pointed_to_the_right_choice(teacher, monkeypatch):
    teacher.open()
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    with pytest.raises(ValueError, match="choose School"):
        dcl.verify(teacher.address, "AAAA-AAAA")


# ─── Through the relay ───────────────────────────────────────────────────────

def test_a_student_signs_in_works_and_signs_out(teacher, join):
    accounts.create_user("asha", "Asha", "student", password="asha password 1")
    accounts.create_user("teach", "Teach", "teacher", password="teach password 1")
    relay = join(teacher.address, teacher.open()["code"])
    with _window(relay) as w:
        assert w.get("/api/auth/state").json()["listener"] == "classroom"
        assert w.get("/api/student/assignments").status_code == 401
        r = w.post("/api/auth/login", json={"username": "teach", "password": "teach password 1"})
        assert r.status_code == 403
        r = w.post("/api/auth/login", json={"username": "asha", "password": "asha password 1"})
        assert r.status_code == 200 and "secure" not in r.headers["set-cookie"].lower()
        assert "httponly" in r.headers["set-cookie"].lower()
        assert w.get("/api/student/assignments").status_code == 200
        assert w.get("/api/admin/users").status_code == 404
        assert w.post("/api/auth/logout").status_code == 200
        assert w.get("/api/auth/me").status_code == 401


def test_only_the_apps_own_window_is_answered(teacher, join):
    relay = join(teacher.address, teacher.open()["code"])
    with httpx.Client(base_url=relay.url, trust_env=False) as c:
        for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Host": "evil.example"},
                        {"Host": "localhost:" + relay.host.split(":")[1]}, {"Sec-Fetch-Site": "cross-site"}):
            r = c.get("/api/auth/state", headers=headers)
            assert r.status_code == 403, headers


def test_uploads_and_headers_pass_through(teacher, join):
    relay = join(teacher.address, teacher.open(app=_echo)["code"])
    data = bytes(range(256)) * 4096 * 24      # 24 MB, about the largest hand-in
    with _window(relay) as w:
        r = w.post("/api/student/a%20b?q=1&r=%2F", content=data, headers={"Referer": relay.url + "/x"})
        seen = eval(r.text)  # noqa: S307 - our own echo
        assert seen["size"] == len(data) and seen["sha"] == hashlib.sha256(data).hexdigest()
        assert seen["biggest"] < len(data) / 4          # in pieces, not one block
        assert seen["path"] == "/api/student/a%20b" and seen["query"] == "q=1&r=%2F"
        assert seen["headers"]["host"] == teacher.address and "referer" not in seen["headers"]
        assert seen["headers"]["origin"] == f"https://{teacher.address}"
        assert r.headers.get_list("set-cookie") == ["a=1; Path=/; HttpOnly", "b=secure; Path=/"]
        assert r.headers["x-kept"] == "yes" and "strict-transport-security" not in r.headers


def test_the_teacher_stops_and_hosts_again(teacher, join, monkeypatch):
    status = teacher.open()
    relay = join(teacher.address, status["code"])
    with _window(relay) as w:
        assert w.get("/api/auth/state").status_code == 200
        teacher.host.stop()
        r = w.get("/api/auth/state")
        assert r.status_code == 503 and "Can't reach" in r.json()["detail"]
        page = w.get("/", headers={"Accept": "text/html"})
        assert page.status_code == 503 and "Try again" in page.text
        # Back on another network: a new certificate, the same key, so the same code
        monkeypatch.setattr(classroom, "lan_addresses", lambda: ["10.9.8.7"])
        again = teacher.open()
        assert again["code"] == status["code"] and again["addresses"][0] == f"10.9.8.7:{teacher.port}"
        assert w.get("/api/auth/state").status_code == 200


def test_another_computer_taking_over_the_address_gets_nothing(teacher, join, tmp_path, monkeypatch):
    relay = join(teacher.address, teacher.open()["code"])
    with _window(relay) as w:
        assert w.get("/api/auth/state").status_code == 200
        teacher.host.stop()
        imposter = Teacher(tmp_path / "imposter", monkeypatch, port=teacher.port)
        imposter.open()
        try:
            r = w.post("/api/auth/login", json={"username": "asha", "password": "asha password 1"})
            assert r.status_code == 503 and "doesn't match" in r.json()["detail"]
        finally:
            imposter.host.stop()


def test_a_students_app_loads_no_backend_and_makes_no_data_folder(tmp_path):
    code = ("import sys; import backend.desktop_client, backend.desktop_classroom;"
            "bad = [m for m in sys.modules if m.startswith('backend.app') or m in ('torch', 'fastapi', 'chromadb')];"
            "sys.exit(1 if bad else 0)")
    import os
    env = {**os.environ, "USERPROFILE": str(tmp_path), "HOME": str(tmp_path)}
    assert subprocess.run([sys.executable, "-c", code], cwd=BASE_DIR, env=env, timeout=60).returncode == 0
    assert not (tmp_path / "SatyankData").exists()


def test_a_newcomer_asks_to_join_through_the_app(teacher, join, monkeypatch):
    """The app knows the code, so its page needn't ask; anyone else on the network must show it."""
    owner = accounts.create_user("meera", "Meera", "teacher", password="meera password 1", is_owner=True)
    cid = classes.create_class(owner, "CS 101")["id"]
    monkeypatch.setattr(classroom, "host", teacher.host)
    relay = join(teacher.address, teacher.open()["code"])
    assert relay.name == "Meera"
    newcomer = {"class_id": cid, "name": "Ravi", "username": "ravi", "password": "ravi password 1"}
    with _window(relay) as w:
        assert w.get("/api/auth/state").json()["can_ask_to_join"] is True
        r = w.post("/api/join/classes", json={}, headers={"X-Satyank-Classroom-Code": "AAAA-AAAA"})
        assert [c["name"] for c in r.json()["classes"]] == ["CS 101"]
        assert w.post("/api/join", json=newcomer).status_code == 201
        r = w.post("/api/auth/login", json={"username": "ravi", "password": "ravi password 1"})
        assert r.status_code == 401 and "waiting" in r.json()["detail"]
    with httpx.Client(base_url=f"https://{teacher.address}", headers=H, verify=False, trust_env=False) as stranger:
        assert stranger.post("/api/join/classes", json={}).status_code == 403
