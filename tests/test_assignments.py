"""Assignments and the student portal: publishing, windows, limits, drafts, Run and Submit,
feedback settings (hidden tests never reach students), late penalties, release, the
gradebook and written work."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.main import app
from backend.app.services.auth import accounts
from backend.app.services.coding import judge as J, store, submissions

pytestmark = pytest.mark.real_auth


@pytest.fixture(autouse=True)
def every_language_installed(monkeypatch):
    # Nothing is judged here (the queue doesn't run in tests), so these tests mustn't depend on
    # which runtimes this machine has: the CI backend job has none
    from backend.app.services.coding.languages import registry

    monkeypatch.setattr(registry, "availability", lambda lang: None)

H = {"X-Satyank-Request": "1"}
CANARY = "CANARY-7f3e9-hidden-input"


def _client(username, role):
    password = f"{username} password 1"
    if not accounts.find_user(username):
        accounts.create_user(username, username.title(), role, password=password)
    c = TestClient(app, headers=H)
    assert c.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200
    return c


def _iso(delta_hours=0.0):
    return (datetime.now(timezone.utc) + timedelta(hours=delta_hours)).isoformat()


@pytest.fixture
def setup():
    """A teacher with a class of two students, a ready problem (one sample, two hidden tests,
    one of which holds a canary) in a code assessment."""
    teacher = _client("teach", "teacher")
    asha, ben = _client("asha", "student"), _client("ben", "student")
    cid = teacher.post("/api/classes", json={"name": "CS 101"}).json()["id"]
    for name in ("asha", "ben"):
        r = teacher.post(f"/api/classes/{cid}/students", json={"name": name.title(), "username": name})
        assert r.status_code in (200, 201), r.text
    p = teacher.post("/api/coding/problems", json={"title": "A plus B", "statement": "Add two numbers."}).json()
    assert teacher.post(f"/api/coding/problems/{p['id']}/tests", json={"input": "1 2", "answer": "3", "group": "samples"}).status_code == 201
    assert teacher.post(f"/api/coding/problems/{p['id']}/tests", json={"input": f"{CANARY}\n5 5", "answer": "10"}).status_code == 201
    assert teacher.post(f"/api/coding/problems/{p['id']}/tests", json={"input": "7 8", "answer": "15"}).status_code == 201
    ca = teacher.post("/api/coding/assessments", json={"title": "Lab 1", "problems": []}).json()
    return {"teacher": teacher, "asha": asha, "ben": ben, "class_id": cid, "problem_id": p["id"], "ca": ca}


def _ready(pid):
    with get_db() as conn:
        conn.execute("UPDATE code_problems SET status = 'ready', validated_version = version WHERE id = ?", (pid,))


def _coding_assignment(s, **fields):
    t = s["teacher"]
    _ready(s["problem_id"])
    r = t.patch(f"/api/coding/assessments/{s['ca']['id']}",
                json={"title": "Lab 1", "problems": [{"problem_id": s["problem_id"], "points": 10}]})
    assert r.status_code == 200, r.text
    r = t.post("/api/assignments", json={"class_id": s["class_id"], "kind": "coding", "title": "Week 1",
                                         "code_assessment_id": s["ca"]["id"], **fields})
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    r = t.post(f"/api/assignments/{aid}/status", json={"status": "published"})
    assert r.status_code == 200, r.text
    return aid


def _finish(judgment_id, verdicts, stdout=""):
    """Records a judgment as the judge would, one verdict per test in order."""
    with get_db() as conn:
        j = conn.execute("SELECT * FROM code_judgments WHERE id = ?", (judgment_id,)).fetchone()
        s = dict(conn.execute("SELECT * FROM code_submissions WHERE id = ?", (j["submission_id"],)).fetchone())
    p = store.get_problem(s["problem_id"], None)
    tests = store.judge_tests(p["id"], samples_only=s["kind"] == "run")[:len(verdicts)]
    results = [J.TestResult(name=t["name"], group=t["group_name"], verdict=v, score=1.0 if v == "AC" else 0.0,
                            cpu_ms=5, memory_kb=900, exit_code=3, message=f"checker says {CANARY}" if v != "AC" else "",
                            stdout=stdout if t["is_sample"] else f"{CANARY}\n",
                            stderr=f"stderr {CANARY}" if v != "AC" else "")
               for t, v in zip(tests, verdicts)]
    hidden = [r for r, t in zip(results, tests) if not t["is_sample"]]
    score = 100.0 * sum(r.score for r in hidden) / len(hidden) if hidden else 0.0
    verdict = next((v for v in verdicts if v != "AC"), "AC")
    judgment = J.Judgment(verdict=verdict, score=score, max_score=100.0, tests=results, language=s["language"],
                          limits={"time_ms": 1000})
    submissions.save_judgment(judgment_id, s, p, judgment, tests, "x", None, 0, None)


def _submit(client, aid, pid, source="print(sum(map(int, input().split())))"):
    return client.post(f"/api/student/assignments/{aid}/problems/{pid}/submit", json={"language": "python", "source": source})


def _no_canary(response):
    assert CANARY not in response.text, "hidden test data reached a student"


# ─── Publishing and seeing ───────────────────────────────────────────────────

def test_drafts_are_hidden_and_publishing_needs_ready_problems(setup):
    s, t = setup, setup["teacher"]
    _ready(s["problem_id"])
    t.patch(f"/api/coding/assessments/{s['ca']['id']}",
            json={"title": "Lab 1", "problems": [{"problem_id": s["problem_id"], "points": 10}]})
    # The teacher then edits the problem's tests, so it needs validating again
    t.post(f"/api/coding/problems/{s['problem_id']}/tests", json={"input": "2 2", "answer": "4"})
    aid = t.post("/api/assignments", json={"class_id": s["class_id"], "kind": "coding", "title": "Week 1",
                                           "code_assessment_id": s["ca"]["id"]}).json()["id"]
    assert s["asha"].get("/api/student/assignments").json() == []
    assert s["asha"].get(f"/api/student/assignments/{aid}").status_code == 404
    r = t.post(f"/api/assignments/{aid}/status", json={"status": "published"})
    assert r.status_code == 400 and "isn't ready" in r.json()["detail"]
    _ready(s["problem_id"])
    assert t.post(f"/api/assignments/{aid}/status", json={"status": "published"}).status_code == 200
    mine = s["asha"].get("/api/student/assignments").json()
    assert [a["title"] for a in mine] == ["Week 1"] and mine[0]["accepts_work"] is True
    # The code assessment can't be deleted from under the assignment
    r = t.delete(f"/api/coding/assessments/{s['ca']['id']}")
    assert r.status_code == 400 and "Week 1" in r.json()["detail"]


def test_settings_are_checked(setup):
    s, t = setup, setup["teacher"]
    base = {"class_id": s["class_id"], "kind": "coding", "title": "X"}
    bad = [
        {"due_at": _iso(1), "opens_at": _iso(2)},
        {"due_at": _iso(2), "closes_at": _iso(1)},
        {"late_penalty_pct": 120},
        {"max_submissions": -1},
        {"feedback_policy": "everything"},
        {"languages": ["cobol"]},
        {"mode": "exam"},
        {"title": "  "},
    ]
    for fields in bad:
        r = t.post("/api/assignments", json={**base, **fields})
        assert r.status_code == 400, (fields, r.text)
    assert t.post("/api/assignments", json={**base, "kind": "essay"}).status_code == 400
    # Someone else's class, and someone else's assessment
    other = _client("other", "teacher")
    assert other.post("/api/assignments", json=base).status_code == 404
    mine = other.post("/api/classes", json={"name": "Mine"}).json()["id"]
    r = other.post("/api/assignments", json={**base, "class_id": mine, "code_assessment_id": s["ca"]["id"]})
    assert r.status_code == 400 and "your code assessments" in r.json()["detail"]


def test_students_outside_the_class_see_nothing(setup):
    aid = _coding_assignment(setup)
    zoe = _client("zoe", "student")
    assert zoe.get("/api/student/assignments").json() == []
    assert zoe.get(f"/api/student/assignments/{aid}").status_code == 404
    assert _submit(zoe, aid, setup["problem_id"]).status_code == 404
    # Asha's result is hers alone
    jid = _submit(setup["asha"], aid, setup["problem_id"]).json()["judgment_id"]
    assert zoe.get(f"/api/student/judgments/{jid}").status_code == 404
    assert setup["ben"].get(f"/api/student/judgments/{jid}").status_code == 404
    assert setup["asha"].get(f"/api/student/judgments/{jid}").status_code == 200


# ─── Solving ─────────────────────────────────────────────────────────────────

def test_problem_view_shows_samples_but_never_hidden_tests(setup):
    aid = _coding_assignment(setup)
    r = setup["asha"].get(f"/api/student/assignments/{aid}/problems/{setup['problem_id']}")
    assert r.status_code == 200
    _no_canary(r)
    body = r.json()
    assert [x["input"]["text"].strip() for x in body["samples"]] == ["1 2"]
    assert body["problem"]["points"] == 10 and body["submissions_used"] == 0
    assert "python" in {lang["id"] for lang in body["languages"]}
    assert "solutions" not in body["problem"] and "groups" not in body["problem"]
    starter = setup["asha"].get(f"/api/student/assignments/{aid}/problems/{setup['problem_id']}/starter?language=python")
    assert starter.status_code == 200 and "def main" in starter.json()["source"]


def test_drafts_are_saved_and_come_back(setup):
    aid = _coding_assignment(setup)
    url = f"/api/student/assignments/{aid}/problems/{setup['problem_id']}"
    assert setup["asha"].put(f"{url}/draft", json={"language": "python", "source": "print(1)"}).status_code == 200
    assert setup["asha"].put(f"{url}/draft", json={"language": "python", "source": "print(2)"}).status_code == 200
    drafts = setup["asha"].get(url).json()["drafts"]
    assert [(d["language"], d["source"]) for d in drafts] == [("python", "print(2)")]
    assert setup["ben"].get(url).json()["drafts"] == []
    r = setup["asha"].put(f"{url}/draft", json={"language": "cobol", "source": "x"})
    assert r.status_code == 400


def test_run_shows_samples_in_full(setup):
    aid = _coding_assignment(setup)
    url = f"/api/student/assignments/{aid}/problems/{setup['problem_id']}"
    jid = setup["asha"].post(f"{url}/run", json={"language": "python", "source": "print(3)"}).json()["judgment_id"]
    _finish(jid, ["WA"], stdout="4\n")
    view = setup["asha"].get(f"/api/student/judgments/{jid}").json()
    assert view["kind"] == "run" and len(view["tests"]) == 1
    t = view["tests"][0]
    assert t["is_sample"] and t["stdout"] == "4\n" and t["input_text"]["text"].strip() == "1 2"
    assert t["answer_text"]["text"].strip() == "3"
    # Runs don't count as submissions
    assert setup["asha"].get(url).json()["submissions_used"] == 0


@pytest.mark.parametrize("policy", ["samples", "counts", "verdicts", "first_failing"])
def test_feedback_settings(setup, policy):
    aid = _coding_assignment(setup, feedback_policy=policy)
    jid = _submit(setup["asha"], aid, setup["problem_id"]).json()["judgment_id"]
    _finish(jid, ["AC", "WA", "AC"], stdout="3\n")
    r = setup["asha"].get(f"/api/student/judgments/{jid}")
    assert r.status_code == 200
    view = r.json()
    samples = [t for t in view["tests"] if t["is_sample"]]
    hidden = [t for t in view["tests"] if not t["is_sample"]]
    assert len(samples) == 1
    if policy == "first_failing":
        # Shown on purpose: the first failing hidden test, in full
        assert CANARY in r.text
        revealed = [t for t in hidden if t.get("revealed")]
        assert len(revealed) == 1 and CANARY in revealed[0]["input_text"]["text"]
        assert [t["verdict"] for t in hidden] == ["WA", "AC"]
        return
    _no_canary(r)
    if policy == "samples":
        assert view["verdict"] is None and hidden == [] and view["hidden"] == {"shown": False}
    elif policy == "counts":
        assert view["verdict"] == "WA" and hidden == [] and view["hidden"] == {"shown": True, "passed": 1, "total": 2}
    else:
        assert [t["verdict"] for t in hidden] == ["WA", "AC"]
        assert all(t["name"].startswith("Hidden test") for t in hidden)
        assert all("stdout" not in t and "exit_code" not in t and "message" not in t for t in hidden)
    # The submission list follows the same setting
    hist = setup["asha"].get(f"/api/student/assignments/{aid}/problems/{setup['problem_id']}/submissions").json()
    assert hist[0]["verdict"] == (None if policy == "samples" else "WA")


def test_window_and_submission_limit(setup):
    s = setup
    upcoming = _coding_assignment(s, opens_at=_iso(5), due_at=_iso(10))
    assert s["asha"].get(f"/api/student/assignments/{upcoming}").json()["problems"] == []
    r = s["asha"].get(f"/api/student/assignments/{upcoming}/problems/{s['problem_id']}")
    assert r.status_code == 400 and "hasn't opened" in r.json()["detail"]

    closed = _coding_assignment(s, opens_at=_iso(-10), due_at=_iso(-5))
    r = _submit(s["asha"], closed, s["problem_id"])
    assert r.status_code == 400 and "closed" in r.json()["detail"]

    limited = _coding_assignment(s, max_submissions=2)
    first = _submit(s["asha"], limited, s["problem_id"]).json()["judgment_id"]
    # A judge error isn't charged
    _finish(first, ["AC", "AC", "AC"])
    with get_db() as conn:
        conn.execute("UPDATE code_judgments SET verdict = 'IE', score = NULL WHERE id = ?", (first,))
    second = _submit(s["asha"], limited, s["problem_id"]).json()["judgment_id"]
    _finish(second, ["AC", "WA", "AC"])
    third = _submit(s["asha"], limited, s["problem_id"]).json()["judgment_id"]
    _finish(third, ["AC", "AC", "AC"])
    r = _submit(s["asha"], limited, s["problem_id"])
    assert r.status_code == 400 and "all 2 submissions" in r.json()["detail"]


def test_two_submits_at_once_count_against_the_limit(setup, monkeypatch):
    """The limit is checked again in the insert's own write transaction. Here a second Submit
    passes the first check, and before it is stored another one goes in and is judged (so
    'one at a time' doesn't stop it): the second must still be refused."""
    from backend.app.services import student_portal

    s = setup
    aid = _coding_assignment(s, max_submissions=1)
    asha = accounts.find_user("asha")
    real = submissions.create
    other = []

    def racing_create(*args, **kwargs):
        if not other:
            other.append(real(*args, **kwargs))             # the other request gets in first ...
            _finish(other[0]["judgment_id"], ["AC", "AC", "AC"])   # ... and is judged
        return real(*args, **kwargs)
    monkeypatch.setattr(submissions, "create", racing_create)
    with pytest.raises(Exception, match="all 1 submissions"):
        student_portal.submit(aid, s["problem_id"], asha, "python", "print(1)")
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM code_submissions WHERE assignment_id = ? AND kind = 'submit'",
                            (aid,)).fetchone()[0] == 1


def test_a_problem_being_changed_refuses_submissions(setup):
    aid = _coding_assignment(setup)
    with get_db() as conn:
        conn.execute("UPDATE code_problems SET version = version + 1, status = 'draft' WHERE id = ?", (setup["problem_id"],))
    r = _submit(setup["asha"], aid, setup["problem_id"])
    assert r.status_code == 400 and "changing this problem" in r.json()["detail"]


# ─── Grades ──────────────────────────────────────────────────────────────────

def test_gradebook_best_score_late_penalty_and_adjustments(setup):
    s, t = setup, setup["teacher"]
    aid = _coding_assignment(s, due_at=_iso(-30), closes_at=_iso(24), late_penalty_pct=10, late_penalty_cap_pct=50)
    j1 = _submit(s["asha"], aid, s["problem_id"]).json()["judgment_id"]
    _finish(j1, ["AC", "WA", "AC"])
    j2 = _submit(s["asha"], aid, s["problem_id"]).json()["judgment_id"]
    _finish(j2, ["AC", "AC", "AC"])
    book = t.get(f"/api/assignments/{aid}/gradebook").json()
    rows = {st["username"]: st for st in book["students"]}
    cell = rows["asha"]["cells"][s["problem_id"]]
    # 30 hours late = 2 started days at 10% each
    assert cell["chosen"]["days_late"] == 2 and cell["chosen"]["penalty_pct"] == 20
    assert cell["points"] == 8.0 and rows["asha"]["total"] == 8.0
    assert rows["ben"]["cells"] == {} and rows["ben"]["submitted"] is False
    assert book["total_points"] == 10

    r = t.post(f"/api/assignments/{aid}/adjustments", json={"user_id": rows["asha"]["user_id"],
                                                             "problem_id": s["problem_id"], "delta": 1.5, "reason": ""})
    assert r.status_code == 400
    r = t.post(f"/api/assignments/{aid}/adjustments", json={"user_id": rows["asha"]["user_id"],
                                                             "problem_id": s["problem_id"], "delta": 5, "reason": "=Viva"})
    assert r.status_code == 200
    asha = next(st for st in r.json()["students"] if st["username"] == "asha")
    assert asha["cells"][s["problem_id"]]["points"] == 10  # capped at the problem's points

    csv_text = t.get(f"/api/assignments/{aid}/gradebook.csv").text
    assert "Asha" in csv_text and "2 day(s) late" in csv_text and "'=Viva" not in csv_text.split("\n")[0]
    assert "(+5 ('=Viva" not in csv_text and "+5 (=Viva)" in csv_text  # inside a note, not a cell of its own

    # The student sees the released score
    mine = s["asha"].get(f"/api/student/assignments/{aid}").json()
    assert mine["score"] == 10 and mine["problems"][0]["score"] == 10


def test_grades_released_by_hand(setup):
    s, t = setup, setup["teacher"]
    aid = _coding_assignment(s, release_policy="manual")
    jid = _submit(s["asha"], aid, s["problem_id"]).json()["judgment_id"]
    _finish(jid, ["AC", "AC", "AC"])
    view = s["asha"].get(f"/api/student/judgments/{jid}").json()
    assert view["score"] is None and view["score_hidden"] and view["verdict"] == "AC"
    assert s["asha"].get(f"/api/student/assignments/{aid}").json()["score"] is None
    assert s["asha"].get("/api/student/grades").json() == []
    assert t.post(f"/api/assignments/{aid}/release", json={"released": True}).status_code == 200
    assert s["asha"].get(f"/api/student/assignments/{aid}").json()["score"] == 10
    assert [g["title"] for g in s["asha"].get("/api/student/grades").json()] == ["Week 1"]
    view = s["asha"].get(f"/api/student/judgments/{jid}").json()
    assert (view["score"], view["max_score"]) == (10, 10)  # in the problem's points


def test_teachers_of_the_class_see_its_submissions(setup):
    s, t = setup, setup["teacher"]
    aid = _coding_assignment(s)
    jid = _submit(s["asha"], aid, s["problem_id"]).json()["judgment_id"]
    _finish(jid, ["AC", "WA", "AC"])
    assert t.get(f"/api/coding/judgments/{jid}").status_code == 200
    helper = _client("helper", "teacher")
    assert helper.get(f"/api/coding/judgments/{jid}").status_code == 404
    assert helper.get(f"/api/assignments/{aid}").status_code == 404
    t.post(f"/api/classes/{s['class_id']}/teachers", json={"username": "helper"})
    assert helper.get(f"/api/coding/judgments/{jid}").status_code == 200
    assert helper.get(f"/api/assignments/{aid}/gradebook").status_code == 200
    # A co-teacher sees but doesn't change someone else's assignment
    assert helper.patch(f"/api/assignments/{aid}", json={"title": "Mine now"}).status_code == 400
    work = t.get(f"/api/assignments/{aid}/students/{accounts.find_user('asha').id}").json()
    assert work["kind"] == "coding" and len(work["items"]) == 1


def test_back_to_draft_only_before_work_and_delete_removes_it(setup):
    s, t = setup, setup["teacher"]
    aid = _coding_assignment(s)
    jid = _submit(s["asha"], aid, s["problem_id"]).json()["judgment_id"]
    _finish(jid, ["AC", "AC", "AC"])
    r = t.post(f"/api/assignments/{aid}/status", json={"status": "draft"})
    assert r.status_code == 400 and "archive" in r.json()["detail"]
    assert t.post(f"/api/assignments/{aid}/status", json={"status": "archived"}).status_code == 200
    r = _submit(s["asha"], aid, s["problem_id"])
    assert r.status_code == 400 and "closed" in r.json()["detail"]
    assert t.delete(f"/api/assignments/{aid}").status_code == 204
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM code_submissions WHERE assignment_id = ?", (aid,)).fetchone()[0] == 0
    assert s["asha"].get(f"/api/student/judgments/{jid}").status_code == 404


# ─── Written work ────────────────────────────────────────────────────────────

def _written_assignment(s, **fields):
    t = s["teacher"]
    r = t.post("/api/assessments", json={
        "title": "Osmosis essay", "question": "Explain osmosis.", "model_answer": "Water moves across a membrane.",
        "total_marks": 4, "criteria": [{"name": "Idea", "description": "Names the idea", "max_marks": 4}]})
    assert r.status_code == 201, r.text
    wid = r.json()["id"]
    aid = t.post("/api/assignments", json={"class_id": s["class_id"], "kind": "written", "title": "Essay",
                                           "written_assessment_id": wid, **fields}).json()["id"]
    assert t.post(f"/api/assignments/{aid}/status", json={"status": "published"}).status_code == 200
    return aid, wid


def _grade_written(submission_id, score):
    """Finishes the student's one-file batch as the written engine would."""
    from backend.app.models import BatchItemResult, CriterionGradingResult, GradingResponse
    from backend.app.services.grading_records import save_grading_record

    with get_db() as conn:
        ws = conn.execute("SELECT * FROM written_submissions WHERE id = ?", (submission_id,)).fetchone()
        job = conn.execute("SELECT * FROM batch_jobs WHERE batch_id = ?", (ws["batch_id"],)).fetchone()
        assert job["source"] == "student"
        crit = CriterionGradingResult(criterion_name="Idea", max_marks=4, awarded_marks=score,
                                      awarded_percentage=score * 25, reason=f"compared with the model answer {CANARY}",
                                      feedback="Name the membrane.")
        res = GradingResponse(assessment_id=job["assessment_id"], assessment_title="Osmosis essay", total_score=score,
                              max_score=4, percentage=score * 25, criterion_breakdown=[crit],
                              overall_feedback="Good start.", requires_teacher_review=False, review_reasons=[],
                              citations=[], provenance={})
        save_grading_record(res, "Water moves.", sub_type="file", sub_filename="answer.txt", conn=conn)
        item = BatchItemResult(filename="answer.txt", status="completed", total_score=score, max_score=4,
                               record_id=res.id)
        conn.execute("UPDATE batch_items SET status = 'completed', result_json = ? WHERE batch_id = ? AND seq = 0",
                     (item.model_dump_json(), ws["batch_id"]))
        conn.execute("UPDATE batch_jobs SET status = 'completed' WHERE batch_id = ?", (ws["batch_id"],))


@pytest.fixture
def no_written_worker(monkeypatch):
    from backend.app.services.batch_manager import BatchManager

    monkeypatch.setattr(BatchManager, "_enqueue", classmethod(lambda cls, batch_id: None))


def test_written_hand_in_grading_and_feedback(setup, no_written_worker):
    s, t = setup, setup["teacher"]
    aid, wid = _written_assignment(s, release_policy="manual", max_submissions=2)
    detail = s["asha"].get(f"/api/student/assignments/{aid}").json()
    assert detail["questions"][0]["question_text"] == "Explain osmosis."
    assert "model_answer" not in json.dumps(detail) and "membrane" not in json.dumps(detail)

    r = s["asha"].post(f"/api/student/assignments/{aid}/written", data={"text": "  "})
    assert r.status_code == 400
    r = s["asha"].post(f"/api/student/assignments/{aid}/written",
                       files={"file": ("answer.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 400 and "PDF" in r.json()["detail"]
    r = s["asha"].post(f"/api/student/assignments/{aid}/written", data={"text": "Water moves through it."})
    assert r.status_code == 202, r.text
    sid = r.json()["id"]
    r = s["asha"].post(f"/api/student/assignments/{aid}/written", data={"text": "Again"})
    assert r.status_code == 400 and "still being graded" in r.json()["detail"]
    # Teachers don't see students' one-file batches among their own
    assert t.get("/api/grading/batches").json()["batches"] == []

    _grade_written(sid, 3)
    result = s["asha"].get(f"/api/student/assignments/{aid}/written/{sid}").json()
    assert result["status"] == "graded" and result["released"] is False and "total_score" not in result
    book = t.get(f"/api/assignments/{aid}/gradebook").json()
    asha = next(st for st in book["students"] if st["username"] == "asha")
    assert asha["cells"][""]["points"] == 3 and asha["cells"][""]["chosen"]["record_id"]

    t.post(f"/api/assignments/{aid}/release", json={"released": True})
    r = s["asha"].get(f"/api/student/assignments/{aid}/written/{sid}")
    _no_canary(r)  # the grader's reasons may quote the model answer: only feedback is shown
    result = r.json()
    assert result["total_score"] == 3 and result["overall_feedback"] == "Good start."
    assert result["criteria"] == [{"name": "Idea", "awarded": 3, "max": 4, "feedback": "Name the membrane."}]
    assert s["asha"].get(f"/api/student/assignments/{aid}").json()["score"] == 3

    # Still one hand-in left, then the limit
    sid2 = s["asha"].post(f"/api/student/assignments/{aid}/written", data={"text": "Better"}).json()["id"]
    _grade_written(sid2, 2)
    r = s["asha"].post(f"/api/student/assignments/{aid}/written", data={"text": "Third"})
    assert r.status_code == 400 and "most allowed" in r.json()["detail"]
    # Best score counts
    assert s["asha"].get(f"/api/student/assignments/{aid}").json()["score"] == 3
    # The written assessment can't be deleted while the assignment uses it
    r = t.delete(f"/api/assessments/{wid}")
    assert r.status_code == 400 and "Essay" in r.json()["detail"]
    # Other students can't read Asha's result
    assert s["ben"].get(f"/api/student/assignments/{aid}/written/{sid}").status_code == 404


def test_written_upload_of_a_file(setup, no_written_worker):
    aid, _ = _written_assignment(setup)
    r = setup["asha"].post(f"/api/student/assignments/{aid}/written",
                           files={"file": ("../../My Answer.txt", b"Osmosis is water moving.", "text/plain")})
    assert r.status_code == 202, r.text
    with get_db() as conn:
        ws = conn.execute("SELECT * FROM written_submissions WHERE id = ?", (r.json()["id"],)).fetchone()
        item = conn.execute("SELECT * FROM batch_items WHERE batch_id = ?", (ws["batch_id"],)).fetchone()
    assert ws["filename"] == "My Answer.txt" and item["file_path"].endswith("My Answer.txt")
    assert ".." not in item["file_path"]
    # A coding assignment takes no written work
    coding = _coding_assignment(setup)
    assert setup["asha"].post(f"/api/student/assignments/{coding}/written", data={"text": "x"}).status_code == 404
