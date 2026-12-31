"""Similarity checks (M8): the algorithm on its own (renaming, reformatting and comments
don't hide copying; unrelated code isn't paired; starter code and class-wide boilerplate are
ignored; reference solutions are reported; matched lines line up), then the API: who may
run and read reports, reviews carrying over, and marks never changing."""
import pytest
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app
from backend.app.services.auth import accounts
from backend.app.services.coding import similarity as S

ORIGINAL = '''
import sys

def solve(data):
    n = int(data[0])
    values = list(map(int, data[1:n + 1]))
    best = values[0]
    current = 0
    for v in values:
        current = max(v, current + v)
        best = max(best, current)
    return best

def main():
    data = sys.stdin.read().split()
    print(solve(data))
    counts = {}
    for word in data:
        counts[word] = counts.get(word, 0) + 1
    print(len(counts))

main()
'''

# The same program with every name changed, other numbers, comments and new spacing
DISGUISED = '''
import sys
# my own solution!!

def kadane(tokens):
    size = int(tokens[0])       # how many
    arr = list(map(int, tokens[1:size + 1]))
    answer = arr[0]
    running = 0
    for x in arr:
        running = max(x, running + x)
        answer = max(answer, running)
    return answer


def main():
    tokens = sys.stdin.read().split()
    print(kadane(tokens))
    freq = {}
    for t in tokens:
        freq[t] = freq.get(t, 7) + 1
    print(len(freq))

main()
'''

UNRELATED = '''
def gcd(a, b):
    while b:
        a, b = b, a % b
    return a

line = input().split()
x, y = int(line[0]), int(line[1])
print(gcd(x, y), x * y // gcd(x, y))
items = sorted(set(int(t) for t in input().split()))
for i, item in enumerate(items):
    if i % 2 == 0:
        print("even", item)
    else:
        print("odd", item, sep=":")
'''


def _items(*sources, language="python"):
    return [{"id": f"s{i}", "language": language, "source": src} for i, src in enumerate(sources)]


def test_renamed_and_reformatted_copy_scores_high():
    report = S.compare(_items(ORIGINAL, DISGUISED, UNRELATED), {}, [])
    pairs = {(p["a"], p["b"]): p for p in report["pairs"]}
    assert ("s0", "s1") in pairs
    assert pairs[("s0", "s1")]["score"] >= S.HIGH
    assert not any("s2" in key for key in pairs)


def test_tokens_drop_comments_and_normalize_names_and_literals():
    toks = [t for t, _ in S.tokens('x = 5  # note\nprint("hi", x)\n', "python")]
    assert toks == ["N", "=", "0", "print", "(", "S", ",", "N", ")"]


def test_identical_files_score_one_and_report_is_deterministic():
    one = S.compare(_items(ORIGINAL, ORIGINAL, UNRELATED), {}, [])
    two = S.compare(_items(ORIGINAL, ORIGINAL, UNRELATED), {}, [])
    assert one == two
    assert one["pairs"][0]["score"] == 1.0 and one["pairs"][0]["jaccard"] == 1.0


def test_short_program_copied_into_a_longer_one_still_flags():
    longer = ORIGINAL + UNRELATED
    report = S.compare(_items(ORIGINAL, longer), {}, [])
    p = report["pairs"][0]
    assert p["containment_a"] >= 0.9 and p["containment_b"] < 0.8 and p["score"] == p["containment_a"]


def test_starter_code_is_ignored():
    starter = ORIGINAL
    report = S.compare(_items(ORIGINAL, DISGUISED), {"python": S.all_hashes(starter, "python")}, [])
    assert report["pairs"] == []


def test_boilerplate_most_of_a_large_class_shares_is_ignored():
    # Twelve students: all start with the same block, and each adds their own different code
    own = [f"def f{i}(v):\n" + "".join(f"    v = v * {i} + {j} - abs(v) // {j + 1}\n    print(v, {i}, {j})\n"
                                       for j in range(4)) + "    return v\n" for i in range(12)]
    shared = ORIGINAL
    report = S.compare(_items(*[shared + own[i] for i in range(12)]), {}, [])
    assert report["common_fingerprints"] > 0
    assert report["pairs"] == []


def test_small_class_keeps_shared_code():
    # Below the minimum class size nothing is treated as boilerplate: three students sharing
    # a program out of five is exactly what a teacher needs to see
    report = S.compare(_items(ORIGINAL, ORIGINAL, DISGUISED, UNRELATED, UNRELATED.replace("gcd", "h")), {}, [])
    flagged = {(p["a"], p["b"]) for p in report["pairs"]}
    assert {("s0", "s1"), ("s0", "s2"), ("s1", "s2"), ("s3", "s4")} <= flagged


def test_reference_solution_match_is_reported():
    refs = [{"name": "Main solution", "language": "python", "source": ORIGINAL}]
    report = S.compare(_items(DISGUISED, UNRELATED), {}, refs)
    assert [m["submission_id"] for m in report["reference_matches"]] == ["s0"]
    assert report["reference_matches"][0]["solution"] == "Main solution"


def test_c_and_cpp_are_compared_with_each_other():
    c = '''#include <stdio.h>
int main(void) {
    long long n, total = 0, x;
    scanf("%lld", &n);
    for (long long i = 0; i < n; i++) { scanf("%lld", &x); if (x > 0) total += x; else total -= x; }
    printf("%lld\\n", total);
    for (long long i = 0; i < n; i++) { if (i % 3 == 0) total += i; }
    return 0;
}'''
    report = S.compare([{"id": "a", "language": "c", "source": c},
                        {"id": "b", "language": "cpp", "source": c.replace("total", "sum")},
                        {"id": "j", "language": "java", "source": c}], {}, [])
    assert [(p["a"], p["b"]) for p in report["pairs"]] == [("a", "b")]


def test_too_short_programs_are_listed_not_compared():
    report = S.compare(_items("print(1)", ORIGINAL), {}, [])
    assert report["too_short"] == ["s0"] and report["compared"] == 1


def test_regions_line_up_the_copied_lines():
    head = "\n".join(f"print({i} * {i} + {i})" for i in range(20)) + "\n"   # different from the other
    other = "\n".join(f"x{i} = sorted([{i}, {i}])" for i in range(20)) + "\n"
    a, b = S.Program(ORIGINAL, "python"), S.Program(head + DISGUISED, "python")
    ranges = S.regions(a, b, set())
    assert ranges, "the copied function wasn't found"
    first = ranges[0]
    # In b the copy starts after the 20 extra lines
    assert first["b"][0] > 20 and first["a"][0] < 10
    assert all(r["a"][0] <= r["a"][1] and r["b"][0] <= r["b"][1] for r in ranges)
    assert S.regions(S.Program(other, "python"), S.Program(UNRELATED, "python"), set()) == []


def test_unknown_language_falls_back_to_words():
    report = S.compare(_items(ORIGINAL, DISGUISED, language="cobol"), {}, [])
    assert report["compared"] == 2


# ─── The API ─────────────────────────────────────────────────────────────────

H = {"X-Satyank-Request": "1"}


def _client(username, role):
    password = f"{username} password 1"
    if not accounts.find_user(username):
        accounts.create_user(username, username.title(), role, password=password)
    c = TestClient(app, headers=H)
    assert c.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200
    return c


@pytest.fixture
def lab(monkeypatch):
    """A coding assignment for a class of three, with each student's code handed in."""
    from backend.app.services.coding.languages import registry
    monkeypatch.setattr(registry, "availability", lambda lang: None)
    teacher = _client("teach", "teacher")
    students = {n: _client(n, "student") for n in ("asha", "ben", "chen")}
    cid = teacher.post("/api/classes", json={"name": "CS 101"}).json()["id"]
    for n in students:
        assert teacher.post(f"/api/classes/{cid}/students", json={"name": n.title(), "username": n}).status_code in (200, 201)
    p = teacher.post("/api/coding/problems", json={"title": "Max subarray", "statement": "Find it."}).json()
    teacher.post(f"/api/coding/problems/{p['id']}/tests", json={"input": "1 2", "answer": "2", "group": "samples"})
    with get_db() as conn:
        conn.execute("UPDATE code_problems SET status = 'ready', validated_version = version WHERE id = ?", (p["id"],))
    ca = teacher.post("/api/coding/assessments", json={"title": "Lab", "problems": [{"problem_id": p["id"], "points": 10}]}).json()
    aid = teacher.post("/api/assignments", json={"class_id": cid, "kind": "coding", "title": "Week 1",
                                                 "code_assessment_id": ca["id"], "max_submissions": 0}).json()["id"]
    assert teacher.post(f"/api/assignments/{aid}/status", json={"status": "published"}).status_code == 200

    def submit(name, source):
        r = students[name].post(f"/api/student/assignments/{aid}/problems/{p['id']}/submit",
                                json={"language": "python", "source": source})
        assert r.status_code in (200, 201, 202), r.text
        with get_db() as conn:     # the judge doesn't run in tests: finish it as it would
            conn.execute("UPDATE code_judgments SET status = 'done', verdict = 'AC', score = 1, max_score = 1 "
                         "WHERE status IN ('queued', 'running')")
        return r.json()

    submit("asha", ORIGINAL)
    submit("ben", UNRELATED)          # replaced below: only the latest submission counts
    submit("ben", DISGUISED)
    submit("chen", UNRELATED)
    return {"teacher": teacher, "students": students, "aid": aid, "pid": p["id"], "ca": ca, "submit": submit}



@pytest.mark.real_auth
def test_check_flags_the_copy_and_explains_it(lab):
    t = lab["teacher"]
    q = {"problem_id": lab["pid"], "assignment_id": lab["aid"]}
    assert t.get("/api/coding/similarity", params=q).json()["report"] is None
    r = t.post("/api/coding/similarity", json=q)
    assert r.status_code == 200, r.text
    report = r.json()
    assert report["summary"]["submissions"] == 3 and report["summary"]["compared"] == 3
    assert report["settings"]["k"] == S.K and report["settings"]["window"] == S.W
    assert len(report["pairs"]) == 1
    pair = report["pairs"][0]
    assert {pair["a"]["name"], pair["b"]["name"]} == {"Asha", "Ben"} and pair["level"] == "high"
    detail = t.get(f"/api/coding/similarity/{report['id']}/pairs/{pair['id']}").json()
    assert detail["regions"] and "kadane" in (detail["a"]["source"] + detail["b"]["source"])
    assert t.get("/api/coding/similarity", params=q).json()["report"]["id"] == report["id"]


@pytest.mark.real_auth
def test_review_carries_over_and_marks_never_change(lab):
    t = lab["teacher"]
    q = {"problem_id": lab["pid"], "assignment_id": lab["aid"]}
    before = t.get(f"/api/assignments/{lab['aid']}/gradebook").json()
    report = t.post("/api/coding/similarity", json=q).json()
    pid = report["pairs"][0]["id"]
    r = t.post(f"/api/coding/similarity/{report['id']}/pairs/{pid}/review",
               json={"review": "concern", "note": "Talk to both after class."})
    assert r.status_code == 200, r.text
    again = t.post("/api/coding/similarity", json=q).json()
    assert again["id"] != report["id"]
    assert again["pairs"][0]["review"] == "concern" and again["pairs"][0]["note"] == "Talk to both after class."
    assert t.get(f"/api/assignments/{lab['aid']}/gradebook").json() == before
    # A new submission is new code: its pair starts unreviewed
    lab["submit"]("ben", DISGUISED + "\nprint('done')\n")
    third = t.post("/api/coding/similarity", json=q).json()
    assert third["pairs"][0]["review"] == "open"
    bad = t.post(f"/api/coding/similarity/{report['id']}/pairs/{pid}/review", json={"review": "guilty"})
    assert bad.status_code == 422


@pytest.mark.real_auth
def test_only_the_class_teachers_see_reports(lab):
    t = lab["teacher"]
    q = {"problem_id": lab["pid"], "assignment_id": lab["aid"]}
    report = t.post("/api/coding/similarity", json=q).json()
    pid = report["pairs"][0]["id"]
    other = _client("other", "teacher")
    assert other.post("/api/coding/similarity", json=q).status_code == 404
    assert other.get("/api/coding/similarity", params=q).status_code == 404
    assert other.get(f"/api/coding/similarity/{report['id']}/pairs/{pid}").status_code == 404
    assert other.post(f"/api/coding/similarity/{report['id']}/pairs/{pid}/review",
                      json={"review": "cleared"}).status_code == 404
    student = lab["students"]["asha"]
    assert student.get("/api/coding/similarity", params=q).status_code == 403
    assert student.get(f"/api/coding/similarity/{report['id']}/pairs/{pid}").status_code == 403


@pytest.mark.real_auth
def test_problem_outside_the_scope_is_refused(lab):
    t = lab["teacher"]
    p2 = t.post("/api/coding/problems", json={"title": "Other", "statement": "x"}).json()
    r = t.post("/api/coding/similarity", json={"problem_id": p2["id"], "assignment_id": lab["aid"]})
    assert r.status_code == 404
    r = t.post("/api/coding/similarity", json={"problem_id": lab["pid"]})
    assert r.status_code == 400
    r = t.post("/api/coding/similarity", json={"problem_id": lab["pid"], "assignment_id": lab["aid"],
                                               "assessment_id": lab["ca"]["id"]})
    assert r.status_code == 400


@pytest.mark.real_auth
def test_code_assessment_uploads_are_checked_too(lab):
    t = lab["teacher"]
    ca = lab["ca"]["id"]
    files = [("files", ("riya.py", ORIGINAL.encode(), "text/x-python")),
             ("files", ("sam.py", DISGUISED.encode(), "text/x-python")),
             ("files", ("tom.py", UNRELATED.encode(), "text/x-python"))]
    r = t.post(f"/api/coding/assessments/{ca}/grade", files=files)
    assert r.status_code == 202, r.text
    report = t.post("/api/coding/similarity", json={"problem_id": lab["pid"], "assessment_id": ca}).json()
    assert report["summary"]["submissions"] == 3
    assert [{p["a"]["name"], p["b"]["name"]} for p in report["pairs"]] == [{"riya", "sam"}]
