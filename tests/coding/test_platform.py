"""
The Code platform end to end, with the real sandbox and a scratch database: problems and
tests, answer generation, validation, code assessments graded from uploads, results,
adjustments, rejudging, packages, the playground and the queue. Jobs are run here one by
one instead of by the background workers.
"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

ADMIN = None
TEACHER = None


@pytest.fixture(autouse=True)
def clean_state_fixture():
    """Replaces the suite's per-test wipe: this module keeps one scratch database (see
    `platform`) so validated problems can be shared between its tests."""
    yield


@pytest.fixture(scope="module")
def platform(tmp_path_factory, sandbox):
    global ADMIN, TEACHER
    from backend.app.config import settings
    from backend.app.database import init_db
    from backend.app.services.auth.accounts import User
    from backend.app.services.coding import calibration_store, queue, submissions, validation  # noqa: F401

    root = tmp_path_factory.mktemp("platform")
    saved = (settings.SQLITE_DB_PATH, settings.UPLOADS_DIR)
    settings.SQLITE_DB_PATH = root / "satyank.db"
    settings.UPLOADS_DIR = root / "uploads"
    settings.UPLOADS_DIR.mkdir()
    init_db()
    calibration_store.install()
    start, wake = queue.service.start, queue.service.wake
    queue.service.start = lambda: None   # jobs run in drain() instead
    queue.service.wake = lambda: None
    ADMIN = User(id="admin-1", username="admin", display_name="Admin", email=None, role="admin", is_owner=True,
                 disabled=False, has_password=True, created_at="2026-01-01", last_login_at=None)
    TEACHER = User(id="teacher-1", username="teacher", display_name="Teacher", email=None, role="teacher",
                   is_owner=False, disabled=False, has_password=True, created_at="2026-01-01", last_login_at=None)
    yield root
    queue.service.start, queue.service.wake = start, wake
    from backend.app.services.coding import judge as J
    J.calibration_store = None
    settings.SQLITE_DB_PATH, settings.UPLOADS_DIR = saved


def drain():
    from backend.app.services.coding import queue

    n = 0
    while queue.service.run_one(0, None):
        n += 1
    return n


def _zip(files: dict) -> Path:
    from backend.app.config import settings

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    path = settings.UPLOADS_DIR / f"z{len(files)}_{abs(hash(tuple(files)))}.zip"
    path.write_bytes(buf.getvalue())
    return path


SUM_PY = "a, b = map(int, input().split())\nprint(a + b)\n"
SUM_CPP = "#include <cstdio>\nint main(){long long a,b;scanf(\"%lld %lld\",&a,&b);printf(\"%lld\\n\",a+b);}\n"
SUM_JAVA = ("import java.util.*;\npublic class Main { public static void main(String[] x) { Scanner s = new Scanner(System.in);"
            " long a = s.nextLong(), b = s.nextLong(); System.out.println(a + b); } }\n")
WRONG_PY = "a, b = map(int, input().split())\nprint(a - b)\n"
SLOW_PY = "while True:\n    pass\n"


_shared = {}


def _sum_problem(language, slow=False, shared=True):
    """A validated A+B problem; one shared copy unless the test changes it."""
    from backend.app.services.coding import store, validation

    language("python")
    if shared and not slow and "sum" in _shared:
        return store.get_problem(_shared["sum"])
    p = store.create_problem({"title": "A plus B", "statement": "Add two numbers.", "time_limit_ms": 1000}, TEACHER)
    store.add_test(p["id"], TEACHER, b"1 2\r\n", None, group="samples")      # CRLF, no answer yet
    for a, b in [(5, 7), (-3, 3), (10 ** 12, 10 ** 12)]:
        store.add_test(p["id"], TEACHER, f"{a} {b}".encode(), None)
    store.save_solution(p["id"], TEACHER, {"name": "Reference", "language": "python", "source": SUM_PY})
    store.save_solution(p["id"], TEACHER, {"name": "Subtracts", "language": "python", "source": WRONG_PY, "expected": "WA"})
    if slow:
        store.save_solution(p["id"], TEACHER, {"name": "Loops", "language": "python", "source": SLOW_PY,
                                               "expected": "TLE"})
    validation.request("generate", p["id"], TEACHER)
    drain()
    validation.request("validate", p["id"], TEACHER)
    drain()
    if shared and not slow:
        _shared["sum"] = p["id"]
    return store.get_problem(p["id"])


def test_problem_answers_validation_and_ready(platform, language):
    from backend.app.services.coding import store

    p = _sum_problem(language, slow=True)
    tests = [t for g in p["groups"] for t in g["tests"]]
    assert all(t["has_answer"] for t in tests)
    first = tests[0]
    assert store.read_test(p["id"], first["id"], "input") == b"1 2\n"       # normalized on save
    assert store.read_test(p["id"], first["id"], "answer") == b"3\n"
    report = p["validation"]
    assert report["passed"], report
    assert {s["name"]: s["ok"] for s in report["solutions"]} == {"Reference": True, "Subtracts": True, "Loops": True}
    assert p["ready"] and p["validated_version"] == p["version"]

    # Any change that can change a verdict puts it back to draft
    store.update_problem(p["id"], {"time_limit_ms": 1500}, TEACHER)
    again = store.get_problem(p["id"])
    assert not again["ready"] and again["version"] == p["version"] + 1
    store.update_problem(p["id"], {"statement": "Add them."}, TEACHER)          # wording: no new version
    assert store.get_problem(p["id"])["version"] == again["version"]


def test_validation_catches_a_wrong_reference_and_a_bad_input(platform, language):
    from backend.app.services.coding import store, validation

    language("python")
    p = store.create_problem({"title": "Double"}, TEACHER)
    store.add_test(p["id"], TEACHER, b"4\n", b"8\n")
    store.add_test(p["id"], TEACHER, b"-1\n", b"-2\n")
    store.save_solution(p["id"], TEACHER, {"name": "Off by one", "language": "python", "source": "print(int(input())*2+1)\n"})
    store.update_problem(p["id"], {"validator": {"language": "python", "source":
                                                "import sys\nn = int(sys.stdin.read())\nsys.exit(0 if n >= 0 else 'n must be >= 0')\n"}},
                         TEACHER)
    validation.request("validate", p["id"], TEACHER)
    drain()
    report = store.get_problem(p["id"])["validation"]
    failed = {c["name"] for c in report["checks"] if not c["ok"]}
    assert "Every input passes the validator" in failed
    assert any("Off by one" in name for name in failed)
    assert not report["passed"] and not store.get_problem(p["id"])["ready"]


def test_grading_an_upload_end_to_end(platform, language):
    from backend.app.services.coding import assessments as A, store, submissions

    for lang in ("cpp", "java"):
        language(lang)
    p = _sum_problem(language)
    a = A.save_assessment({"title": "Lab 1", "problems": [{"problem_id": p["id"], "key": "A", "points": 10}]}, TEACHER)
    zip_path = _zip({
        "asha/A.cpp": SUM_CPP,                      # correct
        "ben_A.java": SUM_JAVA,                     # correct
        "chen/A.py": WRONG_PY,                      # wrong answer
        "dev/A.py": "print(\n",                     # syntax error
        "notes.txt": "not code",                    # ignored
        "misc/helper.cob": "DISPLAY 1.",            # unknown language (COBOL): unmatched
        "emma.bin": b"\x00\x01\x02MZ",              # binary: refused
    })
    batch = A.grade_uploads(a["id"], TEACHER, [("lab1.zip", zip_path)])
    statuses = {i["filename"]: i["status"] for i in batch["items"]}
    assert statuses["asha/A.cpp"] == statuses["ben_A.java"] == "judging"
    assert statuses["misc/helper.cob"] == "unmatched" and statuses["emma.bin"] in ("failed", "unmatched")
    assert "notes.txt" not in statuses
    drain()
    res = A.results(a["id"], TEACHER)
    scores = {s["student_name"]: s["total"] for s in res["students"]}
    assert scores == {"asha": 10, "ben": 10, "chen": 0, "dev": 0}
    dev = next(s for s in res["students"] if s["student_name"] == "dev")
    assert dev["cells"][p["id"]]["chosen"]["verdict"] == "CE"

    # A teacher's adjustment, with its reason, kept as history and capped at the points
    chen = next(s for s in res["students"] if s["student_name"] == "chen")
    res = A.adjust(a["id"], TEACHER, chen["student_key"], p["id"], 3, "Right idea, sign error")
    assert next(s for s in res["students"] if s["student_name"] == "chen")["total"] == 3
    res = A.adjust(a["id"], TEACHER, chen["student_key"], p["id"], 50, "Generous")
    assert next(s for s in res["students"] if s["student_name"] == "chen")["total"] == 10
    csv_text = A.results_csv(a["id"], TEACHER)
    assert "Right idea, sign error" in csv_text and "asha,10" in csv_text

    # Rejudging keeps history; the new judgment becomes current
    asha = next(s for s in A.results(a["id"], TEACHER)["students"] if s["student_name"] == "asha")
    sid = asha["cells"][p["id"]]["chosen"]["submission_id"]
    assert submissions.rejudge([sid], TEACHER) == 1
    drain()
    s = submissions.get_submission(sid)
    assert len(s["judgments"]) == 2 and s["judgments"][1]["is_current"] and s["current"]["verdict"] == "AC"

    # The unmatched file is assigned by hand (COBOL isn't judged: refused clearly)
    item = next(i for i in batch["items"] if i["filename"] == "misc/helper.cob")
    with pytest.raises(Exception):
        A.assign_item(item["id"], TEACHER, "misc", p["id"])

    # Another teacher sees none of it
    other = TEACHER.__class__(**{**TEACHER.__dict__, "id": "teacher-2"})
    with pytest.raises(A.NotFound):
        A.results(a["id"], other)
    with pytest.raises(store.NotFound):
        store.get_problem(p["id"], other)


def test_judge_error_never_replaces_a_result(platform, language):
    from backend.app.services.coding import submissions
    from backend.app.services.coding import judge as J
    from backend.app.database import get_db

    p = _sum_problem(language)
    ids = submissions.create("submit", ADMIN, "python", SUM_PY.encode(), problem=p)
    drain()
    assert submissions.get_judgment(ids["judgment_id"])["verdict"] == "AC"
    real = J.judge
    J.judge = lambda *a, **k: (_ for _ in ()).throw(J.JudgeError("simulated"))
    try:
        submissions.rejudge([ids["submission_id"]], ADMIN)
        drain()
    finally:
        J.judge = real
    s = submissions.get_submission(ids["submission_id"])
    assert s["current"]["verdict"] == "AC" and s["current"]["id"] == ids["judgment_id"]
    with get_db() as conn:
        last = conn.execute("SELECT verdict, score FROM code_judgments WHERE submission_id = ? ORDER BY created_at DESC",
                            (ids["submission_id"],)).fetchone()
    assert last["verdict"] == "IE" and last["score"] is None


def test_run_uses_only_samples_and_keeps_output(platform, language):
    from backend.app.services.coding import submissions

    p = _sum_problem(language)
    ids = submissions.create("run", ADMIN, "python", SUM_PY.encode(), problem=p)
    drain()
    j = submissions.get_judgment(ids["judgment_id"])
    assert [t["is_sample"] for t in j["tests"]] == [True] and j["tests"][0]["stdout"].strip() == "3"
    ids = submissions.create("run", TEACHER, "python", SUM_PY.encode(), problem=p, stdin="40 2")
    drain()
    j = submissions.get_judgment(ids["judgment_id"])
    assert j["verdict"] == "OK" and j["tests"][0]["stdout"].strip() == "42"
    # Provenance names the problem version and the tests' hash
    ids = submissions.create("submit", TEACHER, "python", SUM_PY.encode(), problem=p)
    drain()
    j = submissions.get_judgment(ids["judgment_id"])
    assert j["problem_version"] == p["version"] and len(j["tests_sha256"]) == 64
    assert j["provenance"]["toolchain"] and j["provenance"]["sandbox"]
    hidden = [t for t in j["tests"] if not t["is_sample"]]
    assert hidden and all(t["stdout"] is None for t in hidden)   # accepted hidden tests keep no output


def test_playground_and_rate_limit(platform, language):
    from backend.app.services.coding import submissions

    language("python")
    first = submissions.create("playground", TEACHER, "python", b"print(input()[::-1])\n", stdin="stressed")
    with pytest.raises(submissions.RateLimited):
        submissions.create("playground", TEACHER, "python", b"print(1)\n", stdin="")
    drain()
    j = submissions.get_judgment(first["judgment_id"])
    assert j["verdict"] == "OK" and j["tests"][0]["stdout"].strip() == "desserts"
    with pytest.raises(Exception):
        submissions.create("playground", TEACHER, "sql", b"SELECT 1;", stdin="")


def test_function_problem_from_a_zip(platform, language):
    from backend.app.services.coding import store, validation

    language("python")
    language("java")
    sig = {"function": "twoSum", "params": [{"name": "nums", "type": "int[]"}, {"name": "target", "type": "int"}],
           "returns": "int[]"}
    p = store.create_problem({"title": "Two sum", "kind": "function", "signature": sig}, TEACHER)
    assert p["checker"]["kind"] == "json_struct"
    zip_path = _zip({"samples/1.in": "[2,7,11,15]\n9\n", "samples/1.out": "[0, 1]",
                     "2.in": "[3,2,4]\n6\n", "2.out": "[1,2]", "3.in": "[3,3]\n6\n", "3.out": "[0,1]"})
    p = store.import_tests_zip(p["id"], zip_path, TEACHER, replace=True)
    samples = next(g for g in p["groups"] if g["name"] == "samples")
    assert len(samples["tests"]) == 1 and samples["is_sample"]
    bad = _zip({"1.in": "[1,2]\n", "1.out": "[0]"})
    with pytest.raises(Exception, match="Expected 2 line"):
        store.import_tests_zip(p["id"], bad, TEACHER, replace=False)
    py = ("class Solution:\n    def twoSum(self, nums, target):\n        seen = {}\n        for i, x in enumerate(nums):\n"
          "            if target - x in seen:\n                return [seen[target - x], i]\n            seen[x] = i\n")
    java = ("import java.util.*;\nclass Solution { public int[] twoSum(int[] n, int t) { Map<Integer,Integer> m = new HashMap<>();"
            " for (int i = 0; i < n.length; i++) { if (m.containsKey(t - n[i])) return new int[]{m.get(t - n[i]), i};"
            " m.put(n[i], i); } return null; } }\n")
    store.save_solution(p["id"], TEACHER, {"name": "Python", "language": "python", "source": py})
    store.save_solution(p["id"], TEACHER, {"name": "Java", "language": "java", "source": java})
    validation.request("validate", p["id"], TEACHER)
    drain()
    p = store.get_problem(p["id"])
    assert p["validation"]["passed"], p["validation"]


def test_test_names_are_never_paths_and_custom_checkers_run_without_answers(platform, language):
    from backend.app.services.coding import store, validation

    language("python")
    p = store.create_problem({"title": "Odd names", "statement": "Add."}, TEACHER)
    for name, inp in ((r"..\..\..\evil", b"1 2\n"), ("a:b?*", b"3 4\n"), ("../up", b"5 6\n")):
        store.add_test(p["id"], TEACHER, inp, None, name=name)
    store.save_solution(p["id"], TEACHER, {"name": "Ref", "language": "python", "source": SUM_PY})
    validation.request("generate", p["id"], TEACHER)
    drain()
    p = store.get_problem(p["id"])
    answers = [store.read_test(p["id"], t["id"], "answer") for g in p["groups"] for t in g["tests"]]
    assert answers == [b"3\n", b"7\n", b"11\n"], p.get("validation")

    # Any output with the right sum is right: no answers at all, and the checker still decides
    checker = ("import sys\n"
               "a, b = map(int, open(sys.argv[1]).read().split())\n"
               "out = open(sys.argv[2]).read().split()\n"
               "sys.exit(0 if out == [str(a + b)] else 1)\n")
    q = store.create_problem({"title": "Checked", "statement": "Add.",
                              "checker": {"kind": "custom", "language": "python", "source": checker}}, TEACHER)
    for inp in (b"1 2\n", b"10 20\n"):
        store.add_test(q["id"], TEACHER, inp, None)
    store.save_solution(q["id"], TEACHER, {"name": "Ref", "language": "python", "source": SUM_PY})
    store.save_solution(q["id"], TEACHER, {"name": "Subtracts", "language": "python", "source": WRONG_PY,
                                           "expected": "WA"})
    validation.request("validate", q["id"], TEACHER)
    drain()
    q = store.get_problem(q["id"])
    assert q["validation"]["passed"], q["validation"]


def test_sql_problem_answers_from_the_reference(platform, language):
    from backend.app.services.coding import store, validation

    language("python")
    p = store.create_problem({"title": "Top earners", "kind": "sql"}, TEACHER)
    assert store.allowed_languages(p) == ["sql"] and p["checker"]["kind"] == "sql_resultset"
    setup = ("CREATE TABLE emp(name TEXT, salary INT);\n"
             "INSERT INTO emp VALUES ('a', 10), ('b', 30), ('c', 20);\n")
    store.add_test(p["id"], TEACHER, setup.encode(), None)
    store.save_solution(p["id"], TEACHER, {"name": "Ref", "language": "sql",
                                           "source": "SELECT name FROM emp WHERE salary > 15;"})
    validation.request("generate", p["id"], TEACHER)
    drain()
    p = store.get_problem(p["id"])
    tid = p["groups"][1]["tests"][0]["id"]
    assert json.loads(store.read_test(p["id"], tid, "answer")) == {"columns": ["name"], "rows": [["b"], ["c"]]}
    validation.request("validate", p["id"], TEACHER)
    drain()
    assert store.get_problem(p["id"])["ready"]


def test_package_round_trip(platform, language):
    from backend.app.services.coding import packages, store

    p = _sum_problem(language)
    data = packages.export_problem(p["id"], TEACHER)
    path = Path(platform) / "pkg.zip"
    path.write_bytes(data)
    q = packages.import_problem(path, ADMIN)
    assert q["title"] == p["title"] and q["status"] == "draft" and not q["ready"]
    hashes = lambda prob: [(g["name"], [store.read_test(prob["id"], t["id"], "input") for t in g["tests"]])  # noqa: E731
                           for g in prob["groups"]]
    assert hashes(q) == hashes(p)
    assert [s["name"] for s in q["solutions"]] == [s["name"] for s in p["solutions"]]
    # A damaged package is refused
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    files["tests/001.in"] = b"9 9\n"
    with pytest.raises(Exception, match="damaged"):
        packages.import_problem(_zip(files), ADMIN)


def test_queue_recovers_interrupted_jobs_and_calibration_is_kept(platform, language):
    from backend.app.database import get_db
    from backend.app.services.coding import judge as J
    from backend.app.services.coding import queue, submissions

    language("python")
    J._calibrations.clear()               # earlier tests may have measured it in memory only
    ids = submissions.create("playground", ADMIN, "python", b"print(5)\n", stdin="")
    queue.service._claim(0)              # a worker took it ... and Satyank stopped
    assert queue.service.recover() == 1
    drain()
    assert submissions.get_judgment(ids["judgment_id"])["verdict"] == "OK"
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM code_calibrations").fetchone()[0] >= 1
    # A restart forgets the memory cache; the stored calibration is used instead of measuring
    J._calibrations.clear()
    stored = J.calibration_store.load(J.calibration_key(language("python")))
    assert stored is not None
    assert J.calibrate(language("python")) == stored
