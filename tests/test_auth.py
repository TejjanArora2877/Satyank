"""Accounts, sign-in, sessions, codes, CSRF and the Host check, with the real auth checks."""
import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.main import app
from backend.app.services.auth import accounts, passwords, sessions
from backend.app.services.auth.middleware import _host_name

pytestmark = pytest.mark.real_auth

H = {"X-Satyank-Request": "1"}
PASSWORD = "correct horse battery"


def local_client() -> TestClient:
    """A browser on the computer running Satyank."""
    return TestClient(app, client=("127.0.0.1", 50000), headers=H)


def lan_client() -> TestClient:
    return TestClient(app, client=("192.168.1.20", 50000), headers=H)


def make_user(username="teach", role="teacher", password=PASSWORD, **kw):
    return accounts.create_user(username, username.title(), role, password=password, **kw)


def sign_in(client, username="teach", password=PASSWORD):
    return client.post("/api/auth/login", json={"username": username, "password": password})


# ─── Passwords ────────────────────────────────────────────────────────────────

def test_password_hash_round_trip_and_rules():
    stored = passwords.hash_password(PASSWORD)
    assert stored.startswith("$argon2id$")
    assert passwords.verify_password(stored, PASSWORD) == (True, False)
    assert passwords.verify_password(stored, PASSWORD + "!")[0] is False
    assert passwords.verify_password(None, PASSWORD)[0] is False
    for weak in ("short", "aaaaaaaaaaaa", "x" * 300):
        with pytest.raises(ValueError):
            passwords.check_new_password(weak)
    with pytest.raises(ValueError):
        passwords.check_new_password("TeachTeach", "teachteach")


# ─── Signing in ──────────────────────────────────────────────────────────────

def test_no_session_is_refused_on_every_staff_router():
    client = TestClient(app, headers=H)
    for path in ("/api/documents", "/api/assessments", "/api/grading/records", "/api/grading/batches",
                 "/api/connections", "/api/admin/users", "/assessments"):
        assert client.get(path).status_code == 401, path


def test_sign_in_sets_an_httponly_cookie_and_me_works():
    make_user()
    client = TestClient(app, headers=H)
    r = sign_in(client)
    assert r.status_code == 200 and r.json()["user"]["username"] == "teach"
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Secure" not in cookie
    assert client.get("/api/auth/me").json()["user"]["role"] == "teacher"
    assert client.get("/api/assessments").status_code == 200
    # Only the token's hash is stored
    token = client.cookies.get(sessions.COOKIE_NAME)
    with get_db() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM sessions")]
    assert token not in ids and len(ids) == 1


def test_wrong_password_and_unknown_user_get_the_same_answer():
    make_user()
    client = TestClient(app, headers=H)
    a = sign_in(client, password="wrong password")
    b = sign_in(client, username="nobody")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_repeated_failures_lock_the_account(monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES", 3)
    make_user()
    client = TestClient(app, headers=H)
    for _ in range(2):
        assert sign_in(client, password="wrong password").status_code == 401
    locked = sign_in(client, password="wrong password")
    assert locked.status_code == 429 and "locked" in locked.json()["detail"]
    # Even the right password waits out the lockout
    assert sign_in(client).status_code == 429
    events = [e["event"] for e in accounts.recent_audit()]
    assert events.count("signin_failed") == 3


def test_disabled_account_cannot_sign_in_and_loses_its_sessions(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    admin = make_user("boss", "admin")
    teacher = make_user()
    client = TestClient(app, headers=H)
    assert sign_in(client).status_code == 200
    accounts.update_user(teacher.id, actor=admin, disabled=True)
    assert client.get("/api/auth/me").status_code == 401
    assert sign_in(client).status_code == 401


def test_logout_ends_the_session():
    make_user()
    client = TestClient(app, headers=H)
    sign_in(client)
    token = client.cookies.get(sessions.COOKIE_NAME)
    assert client.post("/api/auth/logout").status_code == 200
    assert sessions.session_user(token) is None


def test_sign_in_replaces_an_existing_session():
    make_user()
    client = TestClient(app, headers=H)
    sign_in(client)
    first = client.cookies.get(sessions.COOKIE_NAME)
    sign_in(client)
    assert client.cookies.get(sessions.COOKIE_NAME) != first
    assert sessions.session_user(first) is None


def test_idle_session_expires(monkeypatch):
    user = make_user()
    token = sessions.create_session(user)
    with get_db() as conn:
        conn.execute("UPDATE sessions SET last_seen_at = '2000-01-01T00:00:00+00:00'")
    assert sessions.session_user(token) is None


def test_password_change_needs_the_current_one_and_ends_other_sessions():
    make_user()
    a, b = TestClient(app, headers=H), TestClient(app, headers=H)
    sign_in(a), sign_in(b)
    bad = a.post("/api/auth/password", json={"current_password": "nope nope", "new_password": "a new password"})
    assert bad.status_code == 400
    ok = a.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": "a new password"})
    assert ok.status_code == 200
    assert a.get("/api/auth/me").status_code == 200  # this session stays
    assert b.get("/api/auth/me").status_code == 401  # the other one ends
    assert sign_in(a, password="a new password").status_code == 200


# ─── Codes and links ─────────────────────────────────────────────────────────

def test_a_code_sets_a_password_once():
    student = accounts.create_user("s101", "Asha", "student")
    code = accounts.issue_password_code(student)
    client = TestClient(app, headers=H)
    r = client.post("/api/auth/redeem", json={"username": "S101", "code": code.lower().replace("-", " "),
                                              "new_password": PASSWORD})
    assert r.status_code == 200 and r.json()["user"]["has_password"] is True
    assert client.get("/api/auth/me").json()["user"]["username"] == "s101"
    again = client.post("/api/auth/redeem", json={"username": "s101", "code": code, "new_password": "another one!"})
    assert again.status_code == 400
    assert sign_in(client, "s101").status_code == 200


def test_a_code_works_only_for_its_own_username():
    accounts.create_user("s101", "Asha", "student")
    other = accounts.create_user("s102", "Ben", "student")
    code = accounts.issue_password_code(other)
    r = TestClient(app, headers=H).post("/api/auth/redeem",
                                        json={"username": "s101", "code": code, "new_password": PASSWORD})
    assert r.status_code == 400


def test_a_new_code_replaces_the_old_one():
    student = accounts.create_user("s101", "Asha", "student")
    old = accounts.issue_password_code(student)
    accounts.issue_password_code(student)
    r = TestClient(app, headers=H).post("/api/auth/redeem",
                                        json={"username": "s101", "code": old, "new_password": PASSWORD})
    assert r.status_code == 400


def test_sign_in_link_works_once_and_only_from_this_computer():
    owner = accounts.ensure_owner()
    assert owner.is_owner and owner.role == "teacher" and not owner.has_password
    assert accounts.ensure_owner().id == owner.id

    remote_token = accounts.issue_signin_link(owner)
    assert lan_client().get(f"/auth/link?token={remote_token}", follow_redirects=False).status_code == 403

    token = accounts.issue_signin_link(owner)
    client = local_client()
    r = client.get(f"/auth/link?token={token}&next=//evil.example", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert client.get("/api/auth/me").json()["user"]["id"] == owner.id
    assert local_client().get(f"/auth/link?token={token}", follow_redirects=False).status_code == 400


def test_owner_without_a_password_can_set_one():
    owner = accounts.ensure_owner()
    client = local_client()
    client.get(f"/auth/link?token={accounts.issue_signin_link(owner)}", follow_redirects=False)
    r = client.post("/api/auth/password", json={"new_password": PASSWORD})
    assert r.status_code == 200 and r.json()["user"]["has_password"]


# ─── First admin ─────────────────────────────────────────────────────────────

def test_setup_is_closed_in_individual_mode():
    body = {"username": "head", "display_name": "Head of IT", "password": PASSWORD}
    assert local_client().get("/api/auth/state").json()["needs_setup"] is False
    assert local_client().post("/api/auth/setup", json=body).status_code == 409


def test_setup_creates_the_first_admin_only_locally_and_once(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    body = {"username": "head", "display_name": "Head of IT", "password": PASSWORD}
    assert local_client().get("/api/auth/state").json()["needs_setup"] is True
    assert lan_client().get("/api/auth/state").json()["needs_setup"] is False
    assert lan_client().post("/api/auth/setup", json=body).status_code == 403
    client = local_client()
    r = client.post("/api/auth/setup", json=body)
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
    assert client.get("/api/admin/users").status_code == 200
    assert local_client().post("/api/auth/setup", json={**body, "username": "second"}).status_code == 409


# ─── Roles ───────────────────────────────────────────────────────────────────

def test_students_are_refused_on_staff_routes_and_teachers_on_admin_routes():
    make_user("s1", "student")
    make_user("t1", "teacher")
    student, teacher = TestClient(app, headers=H), TestClient(app, headers=H)
    sign_in(student, "s1"), sign_in(teacher, "t1")
    for path in ("/api/documents", "/api/assessments", "/api/grading/records/summary", "/api/connections"):
        assert student.get(path).status_code == 403, path
    assert teacher.get("/api/assessments").status_code == 200
    assert teacher.get("/api/admin/users").status_code == 403
    assert teacher.get("/api/connections").status_code == 403


def test_admin_creates_accounts_with_a_code_and_keeps_one_admin(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    admin = make_user("boss", "admin")
    client = TestClient(app, headers=H)
    sign_in(client, "boss")
    r = client.post("/api/admin/users", json={"username": "t2", "display_name": "Tara", "role": "teacher"})
    assert r.status_code == 201
    created = r.json()
    assert len(created["code"]) == 14 and created["user"]["has_password"] is False
    assert client.post("/api/admin/users", json={"username": "T2", "role": "student"}).status_code == 400
    # The last admin can't be demoted or turned off, and nobody turns themselves off
    assert client.patch(f"/api/admin/users/{admin.id}", json={"role": "teacher"}).status_code == 400
    assert client.patch(f"/api/admin/users/{admin.id}", json={"disabled": True}).status_code == 400
    listed = client.get("/api/admin/users?role=teacher").json()
    assert [u["username"] for u in listed["users"]] == ["t2"]
    assert any(e["event"] == "user_created" for e in client.get("/api/admin/audit").json()["events"])


def test_role_change_ends_the_users_sessions(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    admin = make_user("boss", "admin")
    teacher = make_user()
    client = TestClient(app, headers=H)
    sign_in(client)
    accounts.update_user(teacher.id, actor=admin, role="student")
    assert client.get("/api/auth/me").status_code == 401


def _old_individual_admin(username, owner):
    """An account as earlier versions made it: an admin in Individual mode."""
    user = make_user(username)
    with get_db() as conn:
        conn.execute("UPDATE users SET role = 'admin', is_owner = ? WHERE id = ?", (int(owner), user.id))
    return user


def test_individual_mode_has_no_admins_and_the_owner_keeps_every_ability():
    other = make_user("t2")
    owner, second = _old_individual_admin("mehta", True), _old_individual_admin("second", False)
    assert accounts.ensure_owner().id == owner.id
    assert accounts.get_user(owner.id).role == "teacher" and accounts.get_user(owner.id).manages_all
    assert accounts.get_user(second.id).role == "teacher" and not accounts.get_user(second.id).manages_all
    assert [e["event"] for e in accounts.recent_audit()].count("role_changed") == 2
    assert accounts.retire_individual_admins() == 0

    boss, teacher = TestClient(app, headers=H), TestClient(app, headers=H)
    me = sign_in(boss, "mehta").json()["user"]
    sign_in(teacher, "t2")
    assert me["role"] == "teacher" and me["manages_all"] is True
    theirs = _assessment(teacher, "Theirs")
    assert boss.get(f"/api/assessments/{theirs}").status_code == 200
    for path in ("/api/admin/classroom", "/api/connections"):
        assert boss.get(path).status_code == 200, path
        assert teacher.get(path).status_code == 403, path
    for path in ("/api/admin/users", "/api/admin/audit", "/api/admin/sign-in"):
        assert boss.get(path).status_code == 403, path
    with pytest.raises(accounts.AccountError, match="teachers and students only"):
        accounts.create_user("boss", "Boss", "admin")
    with pytest.raises(accounts.AccountError, match="teachers and students only"):
        accounts.update_user(other.id, actor=owner, role="admin")


def test_a_school_keeps_its_admins(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    boss = make_user("boss", "admin")
    assert accounts.retire_individual_admins() == 0
    assert accounts.get_user(boss.id).is_admin and accounts.get_user(boss.id).manages_all
    # An Individual owner's database used for a School server: being the owner gives nothing there
    owner = make_user("owner")
    with get_db() as conn:
        conn.execute("UPDATE users SET is_owner = 1 WHERE id = ?", (owner.id,))
    assert not accounts.get_user(owner.id).manages_all


# ─── Ownership ───────────────────────────────────────────────────────────────

def _assessment(client, title):
    r = client.post("/api/assessments", json={
        "title": title, "question": "Explain osmosis.", "model_answer": "Water moves across a membrane.",
        "total_marks": 2, "criteria": [{"name": "Idea", "description": "Names the idea", "max_marks": 2}],
    })
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_teachers_see_their_own_and_legacy_assessments_admins_see_all(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    make_user("t1"), make_user("t2"), make_user("boss", "admin")
    one, two, boss = (TestClient(app, headers=H) for _ in range(3))
    sign_in(one, "t1"), sign_in(two, "t2"), sign_in(boss, "boss")
    mine = _assessment(one, "Mine")
    theirs = _assessment(two, "Theirs")
    legacy = _assessment(boss, "Legacy")
    with get_db() as conn:
        conn.execute("UPDATE assessments SET owner_id = NULL WHERE id = ?", (legacy,))

    titles = {a["title"] for a in one.get("/api/assessments").json()["assessments"]}
    assert titles == {"Mine", "Legacy"}
    assert one.get(f"/api/assessments/{theirs}").status_code == 404
    assert one.delete(f"/api/assessments/{theirs}").status_code == 404
    assert one.get(f"/api/assessments/{mine}").status_code == 200
    assert {a["title"] for a in boss.get("/api/assessments").json()["assessments"]} == {"Mine", "Theirs", "Legacy"}


# ─── Request checks ──────────────────────────────────────────────────────────

def test_unsafe_requests_need_the_header_and_a_same_site_origin():
    make_user()
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "teach", "password": PASSWORD}).status_code == 403
    client = TestClient(app, headers=H)
    sign_in(client)
    no_header = client.post("/api/auth/logout", headers={"X-Satyank-Request": ""})
    assert no_header.status_code == 403
    cross = client.post("/api/assessments", json={}, headers={"Origin": "https://evil.example"})
    assert cross.status_code == 403
    same = client.post("/api/auth/logout", headers={"Origin": "http://testserver"})
    assert same.status_code == 200


def test_unknown_host_is_refused():
    client = TestClient(app, base_url="http://attacker.example")
    r = client.get("/api/auth/state")
    assert r.status_code == 400
    assert TestClient(app, base_url="http://localhost:8000").get("/api/auth/state").status_code == 200
    assert TestClient(app, base_url="http://[::1]:8000").get("/api/auth/state").status_code == 200


@pytest.mark.parametrize("header,name", [
    ("localhost:8000", "localhost"), ("127.0.0.1", "127.0.0.1"), ("[::1]:8000", "::1"),
    ("EXAMPLE.org", "example.org"),
])
def test_host_name_parsing(header, name):
    assert _host_name(header) == name


def test_security_headers_on_every_response():
    r = TestClient(app).get("/api/auth/state")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "content-security-policy" not in r.headers  # JSON, not a page


def test_anonymous_health_is_minimal():
    data = TestClient(app).get("/health").json()
    assert data["storage_status"] == {"database_connected": True}


def test_csp_allows_exactly_the_inline_theme_script(tmp_path):
    import base64
    import hashlib

    from backend.app.services.auth.middleware import content_security_policy

    script = "document.documentElement.dataset.theme='dark'"
    index = tmp_path / "index.html"
    index.write_text(f'<html><head><script>{script}</script><script type="module" src="/a.js"></script></head></html>',
                     encoding="utf-8")
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    policy = content_security_policy(index)
    assert f"script-src 'self' 'sha256-{digest}';" in policy
    assert "'unsafe-inline'" not in policy.split("script-src")[1].split(";")[0]
    assert "frame-ancestors 'none'" in policy
