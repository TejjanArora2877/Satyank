"""Asking to join a class: the code, newcomers and signed-in students, deciding, limits."""
import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.main import app
from backend.app.services import classroom, join_requests as J
from backend.app.services.auth import accounts
from tests.test_assignments import H, _client

pytestmark = pytest.mark.real_auth
CODE = "ABCD-EFGH"
NEWCOMER = {"name": "Ravi Kumar", "roll_no": "21", "username": "ravi", "password": "ravi password 1"}


@pytest.fixture(autouse=True)
def hosting(monkeypatch):
    J.code_throttle.clear()
    accounts.ip_throttle.clear()
    monkeypatch.setattr(classroom.host, "status", lambda: {"running": True, "code": CODE})


@pytest.fixture
def cls():
    t = _client("teach", "teacher")
    return t, t.post("/api/classes", json={"name": "CS 101", "section": "A"}).json()["id"]


def _ask(cid, code=CODE, **changes):
    return TestClient(app, headers=H).post("/api/join", json={"class_id": cid, "code": code, **NEWCOMER, **changes})


def _login(username="ravi", password=NEWCOMER["password"]):
    return TestClient(app, headers=H).post("/api/auth/login", json={"username": username, "password": password})


def test_class_names_need_the_code(cls):
    c = TestClient(app, headers=H)
    for body in ({}, {"code": ""}, {"code": "ABCD-EFGJ"}, {"code": "nonsense"}):
        r = c.post("/api/join/classes", json=body)
        assert r.status_code == 403 and "CS 101" not in r.text, body
    for kwargs in ({"json": {"code": "abcdefgh"}}, {"json": {}, "headers": {"X-Satyank-Classroom-Code": CODE}}):
        found = c.post("/api/join/classes", **kwargs).json()["classes"]
        assert [(x["name"], x["teachers"]) for x in found] == [("CS 101", "Teach")]
    assert _ask(cls[1], code="ABCD-EFGJ").status_code == 403


def test_wrong_codes_are_limited(cls):
    c = TestClient(app, headers=H, client=("192.168.1.50", 5000))
    for _ in range(J.code_throttle.MAX_FAILURES):
        c.post("/api/join/classes", json={"code": "ABCD-EFGJ"})
    assert "Too many" in c.post("/api/join/classes", json={"code": CODE}).json()["detail"]
    other = TestClient(app, headers=H, client=("192.168.1.51", 5000))
    assert other.post("/api/join/classes", json={"code": CODE}).status_code == 200


def test_a_newcomer_waits_then_gets_an_account(cls):
    t, cid = cls
    assert _ask(cid).status_code == 201
    assert accounts.find_user("ravi") is None
    r = _login()
    assert r.status_code == 401 and "waiting" in r.json()["detail"] and "CS 101" in r.json()["detail"]
    assert "waiting" not in _login(password="not the password").json()["detail"]
    assert t.get("/api/classes/requests").json()["waiting"] == 1
    assert t.get("/api/classes").json()[0]["requests"] == 1
    waiting = t.get(f"/api/classes/{cid}/requests").json()["requests"]
    assert waiting[0]["display_name"] == "Ravi Kumar" and waiting[0]["has_account"] is False
    assert "password" not in str(waiting)
    r = t.post(f"/api/classes/{cid}/requests/{waiting[0]['id']}/approve")
    assert r.status_code == 200, r.text
    member = next(m for m in r.json()["members"] if m["username"] == "ravi")
    assert member["roll_no"] == "21" and member["role"] == "student"
    assert _login().status_code == 200
    with get_db() as conn:
        assert conn.execute("SELECT password_hash FROM class_join_requests").fetchone()[0] is None
    assert t.post(f"/api/classes/{cid}/requests/{waiting[0]['id']}/approve").status_code == 404


def test_declining_makes_no_account_and_they_can_ask_again(cls):
    t, cid = cls
    _ask(cid)
    rid = t.get(f"/api/classes/{cid}/requests").json()["requests"][0]["id"]
    assert t.post(f"/api/classes/{cid}/requests/{rid}/decline").status_code == 200
    assert accounts.find_user("ravi") is None and "declined" in _login().json()["detail"]
    assert _ask(cid).status_code == 201
    assert "waiting" in _login().json()["detail"]


def test_what_a_newcomer_types_is_checked(cls):
    t, cid = cls
    assert "taken" in _ask(cid, username="TEACH").json()["detail"]
    assert _ask(cid, username="a b").status_code == 400
    assert _ask(cid, password="short").status_code == 400
    assert _ask(cid, name=" ").status_code == 400
    assert _ask("no-such-class").status_code == 404
    assert _ask(cid).status_code == 201
    assert "taken" in _ask(cid, username="Ravi").json()["detail"]


def test_a_username_taken_meanwhile_leaves_the_request_waiting(cls):
    t, cid = cls
    _ask(cid)
    accounts.create_user("ravi", "Another Ravi", "student")
    rid = t.get(f"/api/classes/{cid}/requests").json()["requests"][0]["id"]
    r = t.post(f"/api/classes/{cid}/requests/{rid}/approve")
    assert r.status_code == 400 and "taken" in r.json()["detail"]
    assert len(t.get(f"/api/classes/{cid}/requests").json()["requests"]) == 1


def test_limits(cls, monkeypatch):
    _, cid = cls
    monkeypatch.setattr(J, "MAX_WAITING_PER_CLASS", 1)
    assert _ask(cid).status_code == 201
    assert "too many requests" in _ask(cid, username="ravi2").json()["detail"]
    monkeypatch.setattr(J, "MAX_WAITING_PER_CLASS", 10)
    monkeypatch.setattr(J, "MAX_PER_ADDRESS_PER_HOUR", 1)
    assert "this network" in _ask(cid, username="ravi2").json()["detail"]


def test_a_class_can_stop_taking_requests(cls):
    t, cid = cls
    assert t.patch(f"/api/classes/{cid}", json={"accepts_requests": False}).json()["accepts_requests"] is False
    assert TestClient(app, headers=H).post("/api/join/classes", json={"code": CODE}).json()["classes"] == []
    assert _ask(cid).status_code == 404
    s = _client("asha", "student")
    assert s.get("/api/student/open-classes").json() == []
    assert s.post(f"/api/student/open-classes/{cid}/request").status_code == 404


def test_a_signed_in_student_asks_and_takes_it_back(cls):
    t, cid = cls
    s, url = _client("asha", "student"), f"/api/student/open-classes/{cid}/request"
    assert s.get("/api/student/open-classes").json()[0]["request"] is None
    assert s.post(url).status_code == 201 and s.post(url).status_code == 201
    assert s.get("/api/student/open-classes").json()[0]["request"] == "pending"
    assert t.get("/api/classes/requests").json()["waiting"] == 1
    assert s.delete(url).status_code == 200 and s.delete(url).status_code == 404
    s.post(url, json={"roll_no": "7"})
    waiting = t.get(f"/api/classes/{cid}/requests").json()["requests"][0]
    assert waiting["has_account"] is True
    t.post(f"/api/classes/{cid}/requests/{waiting['id']}/decline")
    assert s.get("/api/student/open-classes").json()[0]["request"] == "declined"
    s.post(url)
    rid = t.get(f"/api/classes/{cid}/requests").json()["requests"][0]["id"]
    t.post(f"/api/classes/{cid}/requests/{rid}/approve")
    assert [c["name"] for c in s.get("/api/student/classes").json()] == ["CS 101"]
    assert s.get("/api/student/open-classes").json() == [] and s.post(url).status_code == 400


def test_only_the_class_s_teachers_decide(cls):
    t, cid = cls
    _ask(cid)
    rid = t.get(f"/api/classes/{cid}/requests").json()["requests"][0]["id"]
    other = _client("other", "teacher")
    assert other.get(f"/api/classes/{cid}/requests").status_code == 404
    assert other.post(f"/api/classes/{cid}/requests/{rid}/approve").status_code == 404
    assert other.get("/api/classes/requests").json()["waiting"] == 0


def test_the_school_s_code(cls, monkeypatch):
    _, cid = cls
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    c = TestClient(app, headers=H)
    assert c.get("/api/auth/state").json()["can_ask_to_join"] is False
    assert c.post("/api/join/classes", json={"code": CODE}).status_code == 403
    admin = _client("head", "admin")
    first = admin.post("/api/admin/join-code").json()["code"]
    assert c.get("/api/auth/state").json()["can_ask_to_join"] is True
    assert c.post("/api/join/classes", json={"code": first}).status_code == 200
    second = admin.post("/api/admin/join-code").json()["code"]
    assert c.post("/api/join/classes", json={"code": first}).status_code == 403
    assert admin.get("/api/admin/join-code").json()["code"] == second
    admin.delete("/api/admin/join-code")
    assert _ask(cid, code=second).status_code == 403


def test_a_proxy_that_hides_who_calls_gives_no_trust(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "https://pc.example.ts.net")
    setup = {"username": "head", "display_name": "Head", "password": "head password 1"}
    here = TestClient(app, headers=H, client=("127.0.0.1", 5000), base_url="http://127.0.0.1")
    public = TestClient(app, headers=H, client=("127.0.0.1", 5000), base_url="https://pc.example.ts.net")
    with get_db() as conn:
        conn.execute("DELETE FROM users")
    monkeypatch.setattr(settings, "BEHIND_PROXY", True)
    assert here.get("/api/auth/state").json()["needs_setup"] is True
    assert public.get("/api/auth/state").json()["needs_setup"] is False
    assert public.post("/api/auth/setup", json=setup).status_code == 403
    assert public.get("/api/auth/link?token=x").status_code == 403
    monkeypatch.setattr(settings, "TRUST_THIS_COMPUTER", False)     # even with a forged Host
    assert here.post("/api/auth/setup", json=setup).status_code == 403
    for _ in range(accounts.ip_throttle.MAX_FAILURES + 1):
        here.post("/api/auth/login", json={"username": "nobody", "password": "x"})
    accounts.create_user("asha", "Asha", "student", password="asha password 1")
    assert here.post("/api/auth/login", json={"username": "asha", "password": "asha password 1"}).status_code == 200
