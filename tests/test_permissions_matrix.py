"""Every route in the app is guarded, except a short, explicit list of open ones."""
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.services.auth import accounts

pytestmark = pytest.mark.real_auth

H = {"X-Satyank-Request": "1"}

# Reached without signing in, on purpose
OPEN = {
    "/health", "/auth/state", "/auth/login", "/auth/logout", "/auth/redeem", "/auth/link", "/auth/setup",
    "/connections/{provider}/callback", "/",
    # Organization sign-in: a browser on its way to and back from Google or Microsoft
    "/auth/oidc/{provider}/start", "/auth/oidc/{provider}/callback",
    # The desktop app claiming a browser sign-in: needs the single-use code and the secret
    "/auth/desktop/claim",
    # Someone without an account asking to join a class: needs the join code
    "/join", "/join/classes",
}
# Open to any signed-in user (students included)
ANY_USER = {"/auth/me", "/auth/password"}
ADMIN_ONLY_PREFIXES = ("/admin", "/connections")
# Students' own pages: teachers and admins are refused (they have the staff pages)
STUDENT_PREFIX = "/student/"


def _api_routes(routes, prefix=""):
    """(full path, route) for every route, inside included routers too (FastAPI >= 0.160
    keeps an included router as one entry instead of copying its routes)."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield prefix + route.path, route
        elif hasattr(route, "include_context") and hasattr(route, "original_router"):
            yield from _api_routes(route.original_router.routes, prefix + route.include_context.prefix)


def _routes():
    for full, route in _api_routes(app.routes):
        path = full[4:] if full.startswith("/api/") else full
        for method in sorted(route.methods - {"HEAD"}):
            yield full, path, method


def _concrete(path: str) -> str:
    return re.sub(r"\{provider\}", "classroom", re.sub(r"\{[^}]+\}", "x1", path))


ROUTES = sorted(set(_routes()))


def test_the_matrix_covers_the_app():
    paths = {p for _, p, _ in ROUTES}
    assert {"/documents", "/assessments", "/grading/records", "/admin/users", "/connections"} <= paths


@pytest.mark.parametrize("full,path,method", ROUTES)
def test_anonymous(full, path, method):
    if path in OPEN or path.startswith(("/docs", "/openapi", "/redoc")):
        return
    r = TestClient(app, headers=H).request(method, _concrete(full))
    assert r.status_code == 401, f"{method} {full} answered {r.status_code} without signing in"


@pytest.mark.parametrize("full,path,method", ROUTES)
def test_student(full, path, method):
    if path in OPEN or path in ANY_USER or path.startswith(("/docs", "/openapi", "/redoc", STUDENT_PREFIX)):
        return
    accounts.create_user("pupil", "Pupil", "student", password="pupil password 1")
    client = TestClient(app, headers=H)
    assert client.post("/api/auth/login", json={"username": "pupil", "password": "pupil password 1"}).status_code == 200
    r = client.request(method, _concrete(full))
    assert r.status_code == 403, f"{method} {full} answered {r.status_code} to a student"


@pytest.mark.parametrize("full,path,method", [r for r in ROUTES if r[1].startswith(ADMIN_ONLY_PREFIXES)
                                              and r[1] not in OPEN])
def test_teacher_on_admin_routes(full, path, method):
    accounts.create_user("teach", "Teach", "teacher", password="teach password 1")
    client = TestClient(app, headers=H)
    client.post("/api/auth/login", json={"username": "teach", "password": "teach password 1"})
    r = client.request(method, _concrete(full))
    assert r.status_code == 403, f"{method} {full} answered {r.status_code} to a teacher"


@pytest.mark.parametrize("full,path,method", [r for r in ROUTES if r[1].startswith(STUDENT_PREFIX)])
def test_teacher_on_student_routes(full, path, method):
    accounts.create_user("teach", "Teach", "teacher", password="teach password 1")
    client = TestClient(app, headers=H)
    client.post("/api/auth/login", json={"username": "teach", "password": "teach password 1"})
    r = client.request(method, _concrete(full))
    assert r.status_code == 403, f"{method} {full} answered {r.status_code} to a teacher"


@pytest.mark.parametrize("full,path,method", [r for r in ROUTES if r[1].startswith(STUDENT_PREFIX)
                                              and "{" in r[1]])
def test_student_on_someone_elses_work(full, path, method):
    # Ids that aren't the student's own are simply not found
    accounts.create_user("pupil", "Pupil", "student", password="pupil password 1")
    client = TestClient(app, headers=H)
    client.post("/api/auth/login", json={"username": "pupil", "password": "pupil password 1"})
    body = {"language": "python", "source": "print(1)"} if method in ("POST", "PUT") else None
    r = client.request(method, _concrete(full) + ("?language=python" if full.endswith("/starter") else ""),
                       json=body if "written" not in full else None)
    assert r.status_code == 404, f"{method} {full} answered {r.status_code}"
