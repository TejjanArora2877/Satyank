"""The Code module's API without running code: the problem bank, tests and their formats,
versions and the ready gate, starter code, assessments and uploads, CSV, ownership and
rate limits. (Judging with the real sandbox is tested in tests/coding.)"""
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app

H = {"X-Satyank-Request": "1"}


@pytest.fixture(autouse=True)
def every_language_installed(monkeypatch):
    # Nothing here runs code, so these tests mustn't depend on which runtimes this machine has
    from backend.app.services.coding.languages import registry

    monkeypatch.setattr(registry, "availability", lambda lang: None)


@pytest.fixture
def client():
    return TestClient(app, headers=H)


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _problem(client, **fields):
    r = client.post("/api/coding/problems", json={"title": "A plus B", **fields})
    assert r.status_code == 201, r.text
    return r.json()


def _make_ready(pid):
    # What a passed validation does (tests/coding checks validation itself)
    with get_db() as conn:
        conn.execute("UPDATE code_problems SET status = 'ready', validated_version = version WHERE id = ?", (pid,))


def as_teacher(user_id="teacher-x"):
    from backend.app.services.auth import deps
    from backend.app.services.auth.accounts import User

    teacher = User(id=user_id, username=user_id, display_name="T", email=None, role="teacher", is_owner=False,
                   disabled=False, has_password=True, created_at="2026-01-01", last_login_at=None)
    from fastapi import HTTPException

    def refuse():
        raise HTTPException(status_code=403, detail="Admins only.")

    for dep in (deps.optional_user, deps.require_user, deps.require_staff):
        app.dependency_overrides[dep] = lambda: teacher
    app.dependency_overrides[deps.require_admin] = refuse
    app.dependency_overrides[deps.require_manager] = refuse
    return teacher


def test_languages_list(client):
    langs = {lang["id"]: lang for lang in client.get("/api/coding/languages").json()}
    for lid in ("c", "cpp", "java", "python", "javascript", "typescript", "sql"):
        assert lid in langs and langs[lid]["template"]
    assert langs["python"]["functions"] and not langs["c"]["functions"]


def test_a_test_is_read_only_through_its_own_problem(client):
    mine, other = _problem(client), _problem(client, title="Other")
    r = client.post(f"/api/coding/problems/{other['id']}/tests", json={"input": "secret input", "answer": "secret answer"})
    tid = next(t["id"] for g in r.json()["groups"] for t in g["tests"])
    assert client.get(f"/api/coding/problems/{other['id']}/tests/{tid}/answer").status_code == 200
    # Another problem's test id, or a path to it, is not found under this problem
    assert client.get(f"/api/coding/problems/{mine['id']}/tests/{tid}/answer").status_code == 404
    for sneaky in (f"..%5C{other['id']}%5Ctests%5C{tid}", f"..%2F{other['id']}%2Ftests%2F{tid}"):
        r = client.get(f"/api/coding/problems/{mine['id']}/tests/{sneaky}/answer")
        assert r.status_code == 404 and "secret" not in r.text


def test_problem_tests_versions_and_ready_gate(client):
    p = _problem(client, time_limit_ms=1000)
    assert [g["name"] for g in p["groups"]] == ["samples", "main"] and p["status"] == "draft"
    v = p["version"]
    r = client.post(f"/api/coding/problems/{p['id']}/tests", json={"input": "1 2\r\n", "answer": "3\r\n", "group": "samples"})
    assert r.status_code == 201 and r.json()["version"] == v + 1
    test = r.json()["groups"][0]["tests"][0]
    assert client.get(f"/api/coding/problems/{p['id']}/tests/{test['id']}/input").json()["text"] == "1 2\n"
    assert client.get(f"/api/coding/problems/{p['id']}/tests/{test['id']}/answer").json()["text"] == "3\n"

    # HackerRank and Polygon layouts
    hr = _zip({"input/input00.txt": "5 5", "output/output00.txt": "10", "input/input01.txt": "1 1"})
    r = client.post(f"/api/coding/problems/{p['id']}/tests/upload", files={"file": ("t.zip", hr)}, data={"replace": "false"})
    assert r.status_code == 200, r.text
    main = next(g for g in r.json()["groups"] if g["name"] == "main")
    # "01" was taken by the test added by hand: the imported one gets its own name
    assert [(t["name"], t["has_answer"]) for t in main["tests"]] == [("00", True), ("01-2", False)]
    poly = _zip({"tests/01": "2 2", "tests/01.a": "4"})
    r = client.post(f"/api/coding/problems/{p['id']}/tests/upload", files={"file": ("t.zip", poly)}, data={"replace": "true"})
    assert sum(len(g["tests"]) for g in r.json()["groups"]) == 1

    # Unsafe archives and nonsense are refused
    evil = _zip({"../escape.in": "1"})
    assert client.post(f"/api/coding/problems/{p['id']}/tests/upload", files={"file": ("t.zip", evil)}).status_code == 400
    assert client.post(f"/api/coding/problems/{p['id']}/tests/upload",
                       files={"file": ("t.zip", b"not a zip")}).status_code == 400

    # Not ready until validated; wording changes keep the version
    assert client.post(f"/api/coding/problems/{p['id']}/ready", json={"ready": True}).status_code == 400
    before = client.get(f"/api/coding/problems/{p['id']}").json()["version"]
    client.patch(f"/api/coding/problems/{p['id']}", json={"statement": "Add **two** numbers."})
    assert client.get(f"/api/coding/problems/{p['id']}").json()["version"] == before
    client.patch(f"/api/coding/problems/{p['id']}", json={"memory_mb": 128})
    assert client.get(f"/api/coding/problems/{p['id']}").json()["version"] == before + 1

    # Settings are checked
    assert client.patch(f"/api/coding/problems/{p['id']}", json={"time_limit_ms": 50}).status_code == 400
    assert client.patch(f"/api/coding/problems/{p['id']}", json={"input_file": "../x"}).status_code == 400
    assert client.patch(f"/api/coding/problems/{p['id']}", json={"checker": {"kind": "nope"}}).status_code == 400


def test_groups(client):
    p = _problem(client)
    samples, main = p["groups"]
    client.post(f"/api/coding/problems/{p['id']}/tests", json={"input": "1", "answer": "1"})
    r = client.put(f"/api/coding/problems/{p['id']}/groups", json={"groups": [
        {"id": samples["id"], "name": "samples", "points": 0, "is_sample": True},
        {"id": main["id"], "name": "small", "points": 40, "scoring": "all_or_nothing"},
        {"name": "large", "points": 60}]})
    assert r.status_code == 200, r.text
    assert [(g["name"], g["points"], g["scoring"]) for g in r.json()["groups"]] == [
        ("samples", 0, "proportional"), ("small", 40, "all_or_nothing"), ("large", 60, "proportional")]
    # A group with tests can't be dropped; points must add up to something
    assert client.put(f"/api/coding/problems/{p['id']}/groups", json={"groups": [
        {"id": samples["id"], "name": "samples", "points": 10}]}).status_code == 400
    assert client.put(f"/api/coding/problems/{p['id']}/groups", json={"groups": [
        {"id": main["id"], "name": "x", "points": 0}]}).status_code == 400


def test_function_problem_checks_and_starters(client):
    assert client.post("/api/coding/problems", json={"title": "F", "kind": "function"}).status_code == 400
    sig = {"function": "maxDepth", "params": [{"name": "root", "type": "TreeNode"}], "returns": "int"}
    p = _problem(client, kind="function", signature=sig)
    r = client.post(f"/api/coding/problems/{p['id']}/tests", json={"input": "[3,9,20,null,null,15,7]", "answer": "3"})
    assert r.status_code == 201
    bad = client.post(f"/api/coding/problems/{p['id']}/tests", json={"input": "[3]\n[4]", "answer": "1"})
    assert bad.status_code == 400 and "Expected 1 line" in bad.json()["detail"]
    for lang in ("python", "java", "cpp", "javascript", "typescript"):
        code = client.get(f"/api/coding/problems/{p['id']}/starter", params={"language": lang}).json()["source"]
        assert "maxDepth" in code and "TreeNode" in code
    assert client.get(f"/api/coding/problems/{p['id']}/starter", params={"language": "c"}).status_code == 400


def test_assessment_upload_matching_and_csv(client):
    p = _problem(client)
    client.post(f"/api/coding/problems/{p['id']}/tests", json={"input": "1 2", "answer": "3"})
    r = client.post("/api/coding/assessments", json={"title": "Lab", "problems": [{"problem_id": p["id"], "points": 10}]})
    assert r.status_code == 400 and "isn't ready" in r.json()["detail"]
    _make_ready(p["id"])
    q = _problem(client, title="Second")
    _make_ready(q["id"])
    a = client.post("/api/coding/assessments", json={"title": "Lab", "problems": [
        {"problem_id": p["id"], "key": "A", "points": 10}, {"problem_id": q["id"], "key": "B", "points": 5}]}).json()
    assert a["total_points"] == 15 and [x["key"] for x in a["problems"]] == ["A", "B"]

    upload = _zip({"=cmd/A.py": "print(1)", "asha/B.cpp": "int main(){}", "ben_A.java": "class Main {}",
                   "loose.py": "print(2)", "readme.md": "hi"})
    r = client.post(f"/api/coding/assessments/{a['id']}/grade", files=[("files", ("lab.zip", upload))])
    assert r.status_code == 202, r.text
    items = {i["filename"]: i for i in r.json()["items"]}
    assert items["asha/B.cpp"]["status"] == "judging" and items["asha/B.cpp"]["problem_id"] == q["id"]
    assert items["ben_A.java"]["student_name"] == "ben"
    assert items["loose.py"]["status"] == "unmatched"          # two problems: which one?
    assert "readme.md" not in items

    # Assign the loose file by hand
    r = client.post(f"/api/coding/batch-items/{items['loose.py']['id']}/assign",
                    json={"student": "Chen", "problem_id": p["id"]})
    assert r.status_code == 200 and next(i for i in r.json()["items"] if i["filename"] == "loose.py")["status"] == "judging"

    res = client.get(f"/api/coding/assessments/{a['id']}/results").json()
    names = sorted(s["student_name"] for s in res["students"])
    assert names == ["=cmd", "Chen", "asha", "ben"]
    assert all(c["pending"] for s in res["students"] for c in s["cells"].values())

    csv_text = client.get(f"/api/coding/assessments/{a['id']}/results.csv").text
    assert "'=cmd" in csv_text and "still being judged" in csv_text

    # Problems with graded code can't be removed from the assessment
    assert client.patch(f"/api/coding/assessments/{a['id']}", json={"problems": [
        {"problem_id": q["id"], "key": "B", "points": 5}]}).status_code == 400
    # ... nor deleted while an assessment uses them
    assert client.delete(f"/api/coding/problems/{p['id']}").status_code == 400


def test_matching_rules():
    from backend.app.services.coding.assessments import _match

    keys = {"A": "pa", "B": "pb"}
    assert _match("asha/A.cpp", keys, None) == ("asha", "pa")
    assert _match("lab1/asha/b.py", keys, None) == ("asha", "pb")
    assert _match("Asha Rao_A.java", keys, None) == ("Asha Rao", "pa")
    assert _match("asha.cpp", keys, None) == (None, None)
    assert _match("asha.cpp", {"A": "pa"}, "pa") == ("asha", "pa")
    assert _match("asha/solution.cpp", {"A": "pa"}, "pa") == ("asha", "pa")


def test_rate_limit_and_playground_validation(client):
    r = client.post("/api/coding/runs", json={"language": "python", "source": "print(1)", "stdin": ""})
    assert r.status_code == 202
    r = client.post("/api/coding/runs", json={"language": "python", "source": "print(1)", "stdin": ""})
    assert r.status_code == 429 and r.headers["retry-after"]
    assert client.post("/api/coding/runs", json={"language": "cobol", "source": "x"}).status_code == 400
    assert client.post("/api/coding/runs", json={"language": "python", "source": "   "}).status_code == 400


def test_package_round_trip_over_http(client):
    p = _problem(client, statement="Add them.", tags=["math"])
    client.post(f"/api/coding/problems/{p['id']}/tests", json={"input": "1 2", "answer": "3", "group": "samples"})
    client.post(f"/api/coding/problems/{p['id']}/solutions",
                json={"name": "Ref", "language": "python", "source": "print(sum(map(int, input().split())))"})
    data = client.get(f"/api/coding/problems/{p['id']}/export").content
    r = client.post("/api/coding/problems/import", files={"file": ("p.zip", data)})
    assert r.status_code == 201, r.text
    q = r.json()
    assert q["id"] != p["id"] and q["statement"] == "Add them." and q["tags"] == ["math"]
    assert q["solutions"][0]["is_main"] and q["groups"][0]["tests"][0]["has_answer"]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        meta = json.loads(z.read("problem.json"))
    assert meta["format"] == "satyank-problem"


def test_teachers_see_only_their_own(client):
    p = _problem(client)                      # made by the test admin
    _make_ready(p["id"])
    with get_db() as conn:
        conn.execute("UPDATE code_problems SET owner_id = 'someone-else' WHERE id = ?", (p["id"],))
    as_teacher()
    try:
        assert client.get(f"/api/coding/problems/{p['id']}").status_code == 404
        assert client.get("/api/coding/problems").json() == []
        mine = _problem(client, title="Mine")
        assert [x["id"] for x in client.get("/api/coding/problems").json()] == [mine["id"]]
        assert client.post("/api/coding/assessments", json={"title": "x", "problems": [
            {"problem_id": p["id"], "points": 1}]}).status_code == 400
        assert client.get("/api/coding/status/selftest").status_code == 403
    finally:
        from backend.app.services.auth import deps
        for dep in (deps.optional_user, deps.require_user, deps.require_staff, deps.require_manager, deps.require_admin):
            app.dependency_overrides.pop(dep, None)
