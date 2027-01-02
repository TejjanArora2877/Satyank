"""Host a classroom: what the lab-network listener serves, who may sign in there, its
certificate, and starting and stopping it for real."""
import http.client
import json
import ssl
import socket

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.services import classroom
from backend.app.services.auth import accounts

pytestmark = pytest.mark.real_auth

H = {"X-Satyank-Request": "1"}
HOSTS = {"testserver", "192.168.1.20"}


@pytest.fixture
def lan(tmp_path):
    (tmp_path / "index.html").write_text("<html></html>")
    (tmp_path / "favicon.svg").write_text("<svg/>")
    return TestClient(classroom.ClassroomApp(app, HOSTS, dist=tmp_path), headers=H)


def _account(username, role):
    password = f"{username} password 1"
    if not accounts.find_user(username):
        accounts.create_user(username, username.title(), role, password=password)
    return {"username": username, "password": password}


def _owner():
    """The teacher whose computer it is, with a password."""
    owner = accounts.ensure_owner()
    accounts.set_password(owner, "owner password 1")
    return {"username": owner.username, "password": "owner password 1"}


def test_only_student_routes_are_served(lan):
    allowed = [route.path for route in app.routes if hasattr(route, "methods")]
    assert allowed, "no routes found"
    for path in allowed:
        concrete = path.replace("{", "x").replace("}", "")
        r = lan.get(concrete)
        served = concrete == "/" or concrete.startswith("/api/student/") or concrete in classroom.API_PATHS
        if not served:
            assert r.status_code == 404 and "classroom network" in r.text, (path, r.status_code)
    for path in ("/docs", "/openapi.json", "/redoc", "/assessments", "/api/assessments", "/api/admin/users",
                 "/api/auth/link?token=x", "/api/auth/setup", "/api/auth/oidc/google/start", "/health",
                 "/connections/google/callback", "/api/coding/problems", "/../../etc/passwd", "/assets/../app.db"):
        assert lan.get(path).status_code == 404, path
    assert lan.post("/api/auth/setup", json={}).status_code == 404


def test_addresses_other_than_the_hosts_are_refused(lan):
    assert lan.get("/api/auth/state", headers={"Host": "evil.example"}).status_code == 400
    state = lan.get("/api/auth/state", headers={"Host": "192.168.1.20:8443"}).json()
    assert state["listener"] == "classroom" and state["providers"] == []


def test_students_sign_in_and_staff_cannot(lan):
    student, teacher, owner = _account("asha", "student"), _account("teach", "teacher"), _owner()
    assert lan.post("/api/auth/login", json=teacher).status_code == 403
    r = lan.post("/api/auth/login", json=owner)
    assert r.status_code == 403 and "computer running Satyank" in r.json()["detail"]
    assert "satyank_session" not in lan.cookies
    assert lan.post("/api/auth/login", json=student).status_code == 200
    assert lan.get("/api/auth/me").json()["user"]["username"] == "asha"
    assert lan.get("/api/student/assignments").status_code == 200

    # A teacher's session from the laptop's own listener counts for nothing here
    main = TestClient(app, headers=H)
    assert main.post("/api/auth/login", json=teacher).status_code == 200
    stolen = TestClient(classroom.ClassroomApp(app, HOSTS, dist=settings.DATA_DIR), headers=H,
                        cookies={"satyank_session": main.cookies["satyank_session"]})
    assert stolen.get("/api/auth/me").status_code == 401
    assert stolen.get("/api/auth/state").json()["user"] is None


def test_teacher_codes_cant_be_redeemed_on_the_classroom_network(lan):
    teacher = accounts.create_user("newteach", "New", "teacher")
    code = accounts.issue_password_code(teacher)
    r = lan.post("/api/auth/redeem", json={"username": "newteach", "code": code, "new_password": "a long password 1"})
    assert r.status_code == 403
    # The code still works on the laptop itself
    main = TestClient(app, headers=H)
    r = main.post("/api/auth/redeem", json={"username": "newteach", "code": code, "new_password": "a long password 1"})
    assert r.status_code == 200


def test_static_files_only_from_the_build(lan):
    for path in ("/favicon.svg", "/assets/index.js"):
        assert lan.get(path).status_code != 400
        assert "classroom network" not in lan.get(path).text, path


def test_certificate_covers_the_addresses_and_is_reused(tmp_path):
    cert, key, code = classroom.certificate(["laptop", "laptop.local"], ["192.168.1.20"], folder=tmp_path)
    c = x509.load_pem_x509_certificate(cert.read_bytes())
    san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert {"laptop", "laptop.local", "localhost"} <= set(san.get_values_for_type(x509.DNSName))
    assert {str(i) for i in san.get_values_for_type(x509.IPAddress)} >= {"192.168.1.20", "127.0.0.1"}
    assert classroom.certificate(["laptop"], ["192.168.1.20"], folder=tmp_path) == (cert, key, code)
    assert cert.read_bytes() == c.public_bytes(serialization.Encoding.PEM)
    # A new address (another network) makes a new one, with the same key: the code stays
    assert classroom.certificate(["laptop"], ["10.0.0.5"], folder=tmp_path)[2] == code
    assert cert.read_bytes() != c.public_bytes(serialization.Encoding.PEM)
    assert classroom.certificate(["laptop"], ["10.0.0.5"], folder=tmp_path / "other")[2] != code
    assert len(code) == 9


def test_hosting_only_in_individual_mode(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    with pytest.raises(Exception, match="Individual mode"):
        classroom.ClassroomHost().start(app=app)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_start_serve_and_stop_over_https(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    port = _free_port()
    h = classroom.ClassroomHost()
    status = h.start(port=port, app=app)
    try:
        assert status["running"] and len(status["code"]) == 9
        assert all(a.endswith(f":{port}") for a in status["addresses"])
        assert h.start(port=port, app=app)["started_at"] == status["started_at"]   # already running
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=10)
        conn.request("GET", "/api/auth/state")
        r = conn.getresponse()
        assert r.status == 200 and json.loads(r.read())["listener"] == "classroom"
        conn.request("GET", "/api/admin/users")
        r = conn.getresponse()
        assert r.status == 404
        r.read()
        conn.close()
    finally:
        assert h.stop()["running"] is False
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2).close()


def test_only_the_owner_hosts(monkeypatch):
    admin = TestClient(app, headers=H)
    assert admin.post("/api/auth/login", json=_owner()).status_code == 200
    assert admin.get("/api/admin/classroom").json()["running"] is False
    teacher = TestClient(app, headers=H)
    assert teacher.post("/api/auth/login", json=_account("teach", "teacher")).status_code == 200
    assert teacher.post("/api/admin/classroom/start", json={}).status_code == 403
    monkeypatch.setattr(settings, "SERVE_FRONTEND", False)
    r = admin.post("/api/admin/classroom/start", json={})
    assert r.status_code == 400 and "desktop app" in r.json()["detail"]
    assert admin.post("/api/admin/classroom/start", json={"port": 80}).status_code == 422


def test_addresses_put_the_likely_lab_network_first():
    from backend.app.services.classroom import _reachability
    found = ["10.2.0.2", "203.0.113.9", "172.20.1.4", "192.168.0.101", "192.168.0.9"]
    assert sorted(found, key=_reachability) == [
        "192.168.0.9", "192.168.0.101", "172.20.1.4", "10.2.0.2", "203.0.113.9"]
