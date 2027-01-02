"""Organization sign-in (OpenID Connect) against a fake Google and Microsoft with real keys."""
import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.services.auth import accounts, oidc

pytestmark = pytest.mark.real_auth

GOOGLE_ISS = "https://accounts.google.com"
MS_TENANT = "11111111-2222-3333-4444-555555555555"
MS_ISS = f"https://login.microsoftonline.com/{MS_TENANT}/v2.0"


def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEY = _key()
OTHER_KEY = _key()


def _jwk(key, kid):
    data = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {**data, "kid": kid, "use": "sig", "alg": "RS256"}


class FakeProvider:
    def __init__(self, monkeypatch):
        self.token_claims = {}
        self.sign_with = (KEY, "k1")
        self.posts = []
        docs = {
            "https://accounts.google.com/.well-known/openid-configuration": {
                "issuer": GOOGLE_ISS, "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                "token_endpoint": "https://oauth2.googleapis.com/token", "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs"},
            f"https://login.microsoftonline.com/{MS_TENANT}/v2.0/.well-known/openid-configuration": {
                "issuer": MS_ISS, "authorization_endpoint": f"https://login.microsoftonline.com/{MS_TENANT}/oauth2/v2.0/authorize",
                "token_endpoint": f"https://login.microsoftonline.com/{MS_TENANT}/oauth2/v2.0/token",
                "jwks_uri": "https://login.microsoftonline.com/keys"},
            "https://www.googleapis.com/oauth2/v3/certs": {"keys": [_jwk(KEY, "k1")]},
            "https://login.microsoftonline.com/keys": {"keys": [_jwk(KEY, "k1")]},
        }
        monkeypatch.setattr(oidc, "_get_json", lambda url: docs[url])
        monkeypatch.setattr(oidc, "_post_form", self._token)
        oidc.clear_caches()

    def _token(self, url, data):
        self.posts.append((url, data))
        key, kid = self.sign_with
        return {"id_token": jwt.encode(self.token_claims, key, algorithm="RS256", headers={"kid": kid}),
                "access_token": "x"}


@pytest.fixture
def enterprise(monkeypatch):
    for name, value in {
        "SATYANK_MODE": "enterprise", "PUBLIC_BASE_URL": "https://satyank.school.edu",
        "GOOGLE_SIGNIN_CLIENT_ID": "google-client", "GOOGLE_SIGNIN_CLIENT_SECRET": "g-secret",
        "GOOGLE_SIGNIN_DOMAIN": "school.edu",
        "MICROSOFT_SIGNIN_CLIENT_ID": "ms-client", "MICROSOFT_SIGNIN_CLIENT_SECRET": "m-secret",
        "MICROSOFT_SIGNIN_TENANT": MS_TENANT, "SIGNIN_AUTO_STUDENT_DOMAIN": "",
    }.items():
        monkeypatch.setattr(settings, name, value)
    return FakeProvider(monkeypatch)


def _start(client, provider="google", next_path="/"):
    r = client.get(f"/auth/oidc/{provider}/start", params={"next": next_path}, follow_redirects=False)
    assert r.status_code == 303, r.text
    q = {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}
    return q


def _claims(q, **over):
    now = int(time.time())
    base = {"iss": GOOGLE_ISS, "aud": "google-client", "sub": "g-123", "iat": now, "exp": now + 600,
            "nonce": q["nonce"], "email": "asha@school.edu", "email_verified": True, "hd": "school.edu",
            "name": "Asha Rao"}
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def _finish(client, fake, q, provider="google", **over):
    fake.token_claims = _claims(q, **over)
    return client.get(f"/auth/oidc/{provider}/callback", params={"code": "the-code", "state": q["state"]},
                      follow_redirects=False)


def _error(r):
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/#/sign-in?"), loc
    return parse_qs(loc.split("?", 1)[1])["error"][0]


def test_known_student_signs_in_and_the_identity_is_linked(enterprise):
    student = accounts.create_user("asha", "Asha Rao", "student", email="Asha@School.edu")
    c = TestClient(app)
    state = c.get("/api/auth/state").json()
    assert [p["id"] for p in state["providers"]] == ["google", "microsoft"]

    q = _start(c, next_path="/#/classes")
    assert q["hd"] == "school.edu" and q["code_challenge_method"] == "S256"
    assert q["redirect_uri"] == "https://satyank.school.edu/auth/oidc/google/callback"
    r = _finish(c, enterprise, q)
    assert r.status_code == 303 and r.headers["location"] == "/#/classes"
    me = c.get("/api/auth/me").json()["user"]
    assert me["id"] == student.id
    token_request = enterprise.posts[-1][1]
    assert token_request["code_verifier"] and token_request["client_secret"] == "g-secret"

    # Next time the linked identity counts, even after the email changed
    accounts.update_user(student.id, actor=student, email="asha.rao@school.edu")
    c2 = TestClient(app)
    q = _start(c2)
    assert _finish(c2, enterprise, q).headers["location"] == "/"
    assert c2.get("/api/auth/me").json()["user"]["id"] == student.id


@pytest.mark.parametrize("over,message", [
    ({"email_verified": False}, "hasn't verified"),
    ({"hd": None}, "school.edu account"),
    ({"hd": "other.edu", "email": "asha@other.edu"}, "school.edu account"),
    ({"aud": "someone-else"}, "couldn't be verified"),
    ({"iss": "https://evil.example"}, "couldn't be verified"),
    ({"exp": int(time.time()) - 3600}, "expired"),
    ({"nonce": "not-the-nonce"}, "doesn't belong"),
])
def test_bad_answers_are_refused(enterprise, over, message):
    accounts.create_user("asha", "Asha Rao", "student", email="asha@school.edu")
    c = TestClient(app)
    q = _start(c)
    assert message in _error(_finish(c, enterprise, q, **over))
    assert c.get("/api/auth/me").status_code == 401


def test_a_token_signed_with_another_key_is_refused(enterprise):
    accounts.create_user("asha", "Asha Rao", "student", email="asha@school.edu")
    enterprise.sign_with = (OTHER_KEY, "k1")
    c = TestClient(app)
    assert "couldn't be verified" in _error(_finish(c, enterprise, _start(c)))
    enterprise.sign_with = (OTHER_KEY, "unknown-kid")
    c = TestClient(app)
    assert "unknown key" in _error(_finish(c, enterprise, _start(c)))


def test_state_must_come_back_to_the_same_browser_once(enterprise):
    accounts.create_user("asha", "Asha Rao", "student", email="asha@school.edu")
    attacker = TestClient(app)
    q = _start(attacker)
    victim = TestClient(app)          # a link with the attacker's state, opened elsewhere
    enterprise.token_claims = _claims(q)
    r = victim.get("/auth/oidc/google/callback", params={"code": "c", "state": q["state"]}, follow_redirects=False)
    assert "wasn't started in this browser" in _error(r)
    assert victim.get("/api/auth/me").status_code == 401
    # The real browser finishes once; the same state again is refused
    assert _finish(attacker, enterprise, q).headers["location"] == "/"
    attacker.cookies.set(oidc.STATE_COOKIE, q["state"], path="/auth/oidc")
    assert "already used" in _error(_finish(attacker, enterprise, q))


def test_unknown_people_are_refused_unless_their_domain_makes_students(enterprise, monkeypatch):
    c = TestClient(app)
    assert "no Satyank account" in _error(_finish(c, enterprise, _start(c)))
    monkeypatch.setattr(settings, "SIGNIN_AUTO_STUDENT_DOMAIN", "school.edu")
    c = TestClient(app)
    assert _finish(c, enterprise, _start(c)).headers["location"] == "/"
    me = c.get("/api/auth/me").json()["user"]
    assert me["role"] == "student" and me["email"] == "asha@school.edu" and me["display_name"] == "Asha Rao"


def test_turned_off_accounts_and_open_redirects(enterprise):
    admin = accounts.create_user("boss", "Boss", "admin", password="boss password 12")
    s = accounts.create_user("asha", "Asha Rao", "student", email="asha@school.edu")
    accounts.update_user(s.id, actor=admin, disabled=True)
    c = TestClient(app)
    assert "turned off" in _error(_finish(c, enterprise, _start(c)))
    accounts.update_user(s.id, actor=admin, disabled=False)
    c = TestClient(app)
    assert _finish(c, enterprise, _start(c, next_path="//evil.example/x")).headers["location"] == "/"


def test_microsoft_pins_the_tenant(enterprise):
    accounts.create_user("ravi", "Ravi", "student", email="ravi@school.edu")
    ms = {"iss": MS_ISS, "aud": "ms-client", "sub": "m-9", "email": None, "preferred_username": "ravi@school.edu",
          "email_verified": None, "hd": None}
    c = TestClient(app)
    q = _start(c, "microsoft")
    assert q["prompt"] == "select_account"
    assert _finish(c, enterprise, q, "microsoft", **ms).headers["location"] == "/"
    c = TestClient(app)
    other = {**ms, "iss": "https://login.microsoftonline.com/99999999-0000-0000-0000-000000000000/v2.0"}
    assert "couldn't be verified" in _error(_finish(c, enterprise, _start(c, "microsoft"), "microsoft", **other))


def test_cancelling_and_individual_mode(enterprise, monkeypatch):
    c = TestClient(app)
    q = _start(c)
    r = c.get("/auth/oidc/google/callback", params={"error": "access_denied", "state": q["state"]}, follow_redirects=False)
    assert _error(r) == "The sign-in was cancelled."
    monkeypatch.setattr(settings, "SATYANK_MODE", "individual")
    assert TestClient(app).get("/api/auth/state").json()["providers"] == []
    assert TestClient(app).get("/auth/oidc/google/start", follow_redirects=False).status_code == 404


# ─── The desktop app signs in through the system browser ────────────────────

def _app_secret():
    import hashlib
    import secrets
    secret = secrets.token_urlsafe(32)
    return secret, hashlib.sha256(secret.encode()).hexdigest()


def test_desktop_app_gets_the_session_and_the_browser_does_not(enterprise):
    student = accounts.create_user("asha", "Asha Rao", "student", email="asha@school.edu")
    secret, digest = _app_secret()
    browser = TestClient(app)
    r = browser.get("/auth/oidc/google/start", params={"handoff": digest, "port": 51234}, follow_redirects=False)
    assert r.status_code == 303
    q = {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}
    r = _finish(browser, enterprise, q)
    loc = urlparse(r.headers["location"])
    assert r.status_code == 303 and (loc.scheme, loc.hostname, loc.port, loc.path) == ("http", "127.0.0.1", 51234, "/satyank-signin")
    code = parse_qs(loc.query)["code"][0]
    assert browser.get("/api/auth/me").status_code == 401          # no session in the browser

    window = TestClient(app)
    assert window.get("/auth/desktop/claim", params={"code": code, "secret": "wrong"}, follow_redirects=False).status_code == 303
    # A wrong secret used the code up: the real app must start again
    r = window.get("/auth/desktop/claim", params={"code": code, "secret": secret}, follow_redirects=False)
    assert "sign-in" in r.headers["location"]
    assert window.get("/api/auth/me").status_code == 401

    browser = TestClient(app)
    r = browser.get("/auth/oidc/google/start", params={"handoff": digest, "port": 51234}, follow_redirects=False)
    q = {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}
    code = parse_qs(urlparse(_finish(browser, enterprise, q).headers["location"]).query)["code"][0]
    r = window.get("/auth/desktop/claim", params={"code": code, "secret": secret}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert window.get("/api/auth/me").json()["user"]["id"] == student.id
    # Once only
    other = TestClient(app)
    other.get("/auth/desktop/claim", params={"code": code, "secret": secret}, follow_redirects=False)
    assert other.get("/api/auth/me").status_code == 401


def test_desktop_codes_expire(enterprise, monkeypatch):
    from backend.app.services.auth import handoff
    user = accounts.create_user("asha", "Asha Rao", "student")
    secret, digest = _app_secret()
    code = handoff.create(user, digest)
    monkeypatch.setattr(handoff, "CODE_SECONDS", -1)
    assert handoff.claim(code, secret) is None


@pytest.mark.parametrize("params", [{"handoff": "a" * 64}, {"port": 5000}, {"handoff": "not-hex", "port": 5000},
                                    {"handoff": "a" * 64, "port": 80}])
def test_malformed_desktop_sign_in_is_refused(enterprise, params):
    r = TestClient(app).get("/auth/oidc/google/start", params=params, follow_redirects=False)
    assert "Satyank app" in _error(r)
