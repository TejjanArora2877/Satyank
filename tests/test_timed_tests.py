"""Timed tests: starting, each student's clock, what is hidden before the start, submitting
what a student left when the time ran out, extra time, ending an attempt, and the
activity log with the live monitor."""
from datetime import timedelta

import pytest

from backend.app.database import get_db
from backend.app.services import assignments as A, attempts as T
from backend.app.services.auth import accounts
from tests.test_assignments import (  # noqa: F401 - setup and every_language_installed are fixtures
    _client, _finish, _iso, _ready, every_language_installed, setup)

pytestmark = pytest.mark.real_auth


def _timed(s, minutes=30, **fields):
    t = s["teacher"]
    _ready(s["problem_id"])
    t.patch(f"/api/coding/assessments/{s['ca']['id']}",
            json={"title": "Lab 1", "problems": [{"problem_id": s["problem_id"], "points": 10}]})
    r = t.post("/api/assignments", json={"class_id": s["class_id"], "kind": "coding", "title": "Quiz",
                                         "code_assessment_id": s["ca"]["id"], "mode": "timed",
                                         "duration_minutes": minutes, **fields})
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    r = t.post(f"/api/assignments/{aid}/status", json={"status": "published"})
    assert r.status_code == 200, r.text
    return aid


def _url(aid, pid=None):
    base = f"/api/student/assignments/{aid}"
    return f"{base}/problems/{pid}" if pid else base


def _expire(aid, username, seconds_ago=120):
    uid = accounts.find_user(username).id
    with get_db() as conn:
        conn.execute("UPDATE assignment_attempts SET ends_at = ? WHERE assignment_id = ? AND user_id = ?",
                     (A._iso(A.now() - timedelta(seconds=seconds_ago)), aid, uid))


def _code(source="print(sum(map(int, input().split())))"):
    return {"language": "python", "source": source}


# ─── Settings ────────────────────────────────────────────────────────────────

def test_timed_settings_are_checked(setup):
    s, t = setup, setup["teacher"]
    base = {"class_id": s["class_id"], "title": "Q"}
    r = t.post("/api/assignments", json={**base, "kind": "written", "mode": "timed"})
    assert r.status_code == 400 and "coding" in r.json()["detail"]
    for bad in ({"mode": "exam"}, {"mode": "timed", "duration_minutes": 0}, {"mode": "timed", "duration_minutes": 601},
                {"block_paste": "sometimes"}):
        assert t.post("/api/assignments", json={**base, "kind": "coding", **bad}).status_code in (400, 422), bad
    _ready(s["problem_id"])
    t.patch(f"/api/coding/assessments/{s['ca']['id']}",
            json={"title": "Lab 1", "problems": [{"problem_id": s["problem_id"], "points": 10}]})
    aid = t.post("/api/assignments", json={**base, "kind": "coding", "mode": "timed",
                                           "code_assessment_id": s["ca"]["id"]}).json()["id"]
    r = t.post(f"/api/assignments/{aid}/status", json={"status": "published"})
    assert r.status_code == 400 and "how long" in r.json()["detail"]


# ─── Before and during the attempt ───────────────────────────────────────────

def test_problems_stay_hidden_until_the_student_starts(setup):
    s = setup
    aid = _timed(s, block_paste=True, require_fullscreen=True)
    detail = s["asha"].get(_url(aid)).json()
    assert detail["problems"] == [] and detail["problem_count"] == 1 and detail["can_start"] is True
    assert detail["attempt"] is None and detail["accepts_work"] is False
    assert detail["block_paste"] is True and detail["require_fullscreen"] is True and detail["duration_minutes"] == 30
    for method, path, body in (("GET", _url(aid, s["problem_id"]), None),
                               ("PUT", f"{_url(aid, s['problem_id'])}/draft", _code()),
                               ("POST", f"{_url(aid, s['problem_id'])}/run", _code()),
                               ("POST", f"{_url(aid, s['problem_id'])}/submit", _code())):
        r = s["asha"].request(method, path, json=body)
        assert r.status_code == 400 and "Start the test" in r.json()["detail"], (method, path, r.text)

    r = s["asha"].post(f"{_url(aid)}/attempt")
    assert r.status_code == 200
    att = r.json()
    assert att["active"] and 29 * 60 <= att["remaining_seconds"] <= 30 * 60
    # Starting again returns the same attempt: the clock doesn't restart
    again = s["asha"].post(f"{_url(aid)}/attempt").json()
    assert again["started_at"] == att["started_at"] and again["ends_at"] == att["ends_at"]

    view = s["asha"].get(_url(aid, s["problem_id"])).json()
    assert view["attempt"]["active"] and view["samples"]
    assert s["asha"].put(f"{_url(aid, s['problem_id'])}/draft", json=_code()).status_code == 200
    assert s["asha"].post(f"{_url(aid, s['problem_id'])}/submit", json=_code()).status_code == 202
    # Ben hasn't started: the problems are still hidden from him
    assert s["ben"].get(_url(aid, s["problem_id"])).status_code == 400


def test_the_attempt_ends_when_the_test_closes(setup):
    s = setup
    aid = _timed(s, minutes=120, closes_at=_iso(0.5))
    att = s["asha"].post(f"{_url(aid)}/attempt").json()
    assert att["remaining_seconds"] <= 30 * 60          # the close comes before the two hours
    late = _timed(s, minutes=30, closes_at=_iso(0.01))  # 36 seconds left
    r = s["asha"].post(f"{_url(late)}/attempt")
    assert r.status_code == 400 and "closed" in r.json()["detail"]
    homework = s["teacher"].post("/api/assignments", json={"class_id": s["class_id"], "kind": "coding", "title": "H",
                                                           "code_assessment_id": s["ca"]["id"]}).json()["id"]
    s["teacher"].post(f"/api/assignments/{homework}/status", json={"status": "published"})
    r = s["asha"].post(f"{_url(homework)}/attempt")
    assert r.status_code == 400 and "isn't a timed test" in r.json()["detail"]


# ─── When the time runs out ──────────────────────────────────────────────────

def test_time_up_submits_the_latest_changed_draft_once(setup):
    s = setup
    aid = _timed(s)
    s["asha"].post(f"{_url(aid)}/attempt")
    s["ben"].post(f"{_url(aid)}/attempt")
    # Asha submitted, then kept typing; Ben submitted and changed nothing after
    s["asha"].post(f"{_url(aid, s['problem_id'])}/submit", json=_code("print(1)"))
    s["asha"].put(f"{_url(aid, s['problem_id'])}/draft", json=_code("print(2)"))
    jb = s["ben"].post(f"{_url(aid, s['problem_id'])}/submit", json=_code("print(3)")).json()["judgment_id"]
    _finish(jb, ["AC", "AC", "AC"])

    _expire(aid, "asha", seconds_ago=10)           # still inside the grace period
    assert s["asha"].put(f"{_url(aid, s['problem_id'])}/draft", json=_code("print(4)")).status_code == 200
    _expire(aid, "asha")
    _expire(aid, "ben")
    r = s["asha"].post(f"{_url(aid, s['problem_id'])}/submit", json=_code("print(5)"))
    assert r.status_code == 400 and "time" in r.json()["detail"]
    assert s["asha"].put(f"{_url(aid, s['problem_id'])}/draft", json=_code("print(6)")).status_code == 400

    assert T.sweep() == 2
    assert T.sweep() == 0
    with get_db() as conn:
        rows = conn.execute("SELECT u.username, s.source, s.auto_submitted FROM code_submissions s "
                            "JOIN users u ON u.id = s.user_id WHERE s.assignment_id = ? AND s.kind = 'submit' "
                            "ORDER BY s.created_at", (aid,)).fetchall()
        reasons = {r["user_id"]: r["finish_reason"] for r in conn.execute(
            "SELECT user_id, finish_reason FROM assignment_attempts WHERE assignment_id = ?", (aid,))}
    assert [(r["username"], r["source"], r["auto_submitted"]) for r in rows] == [
        ("asha", "print(1)", 0), ("ben", "print(3)", 0), ("asha", "print(4)", 1)]
    assert set(reasons.values()) == {"time_up"}
    detail = s["asha"].get(_url(aid)).json()
    assert detail["attempt"]["active"] is False and detail["accepts_work"] is False
    # Finished, but the test is still open for others: the problems stay hidden
    assert s["asha"].get(_url(aid, s["problem_id"])).status_code == 400


def test_an_interrupted_finish_is_retried_and_loses_no_work(setup, monkeypatch):
    """Finishing and submitting the last draft are one step: if submitting fails (here a
    locked database), the attempt stays open for the next sweep, which submits it."""
    import sqlite3

    from backend.app.services.coding import submissions

    s = setup
    aid = _timed(s)
    s["asha"].post(f"{_url(aid)}/attempt")
    s["asha"].put(f"{_url(aid, s['problem_id'])}/draft", json=_code("print(7)"))
    _expire(aid, "asha")
    real = submissions.create

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(submissions, "create", locked)
    assert T.sweep() == 0
    with get_db() as conn:
        assert conn.execute("SELECT finished_at FROM assignment_attempts WHERE assignment_id = ?",
                            (aid,)).fetchone()[0] is None
    monkeypatch.setattr(submissions, "create", real)
    assert T.sweep() == 1
    with get_db() as conn:
        rows = conn.execute("SELECT source, auto_submitted FROM code_submissions WHERE assignment_id = ? "
                            "AND kind = 'submit'", (aid,)).fetchall()
    assert [(r["source"], r["auto_submitted"]) for r in rows] == [("print(7)", 1)]


def test_a_draft_that_cant_be_submitted_doesnt_block_the_finish(setup):
    s = setup
    aid = _timed(s)
    s["asha"].post(f"{_url(aid)}/attempt")
    s["asha"].put(f"{_url(aid, s['problem_id'])}/draft", json=_code("print(8)"))
    with get_db() as conn:   # the language was taken away after the draft was saved
        conn.execute("UPDATE code_drafts SET language = 'cobol' WHERE assignment_id = ?", (aid,))
    _expire(aid, "asha")
    assert T.sweep() == 1 and T.sweep() == 0


def test_finishing_early_hands_in_and_problems_show_after_the_close(setup):
    s = setup
    aid = _timed(s, closes_at=_iso(2))
    s["asha"].post(f"{_url(aid)}/attempt")
    s["asha"].put(f"{_url(aid, s['problem_id'])}/draft", json=_code("print(7)"))
    r = s["asha"].post(f"{_url(aid)}/attempt/finish")
    assert r.status_code == 200 and r.json()["finish_reason"] == "submitted" and not r.json()["active"]
    with get_db() as conn:
        auto = conn.execute("SELECT auto_submitted FROM code_submissions WHERE assignment_id = ?", (aid,)).fetchall()
    assert [x["auto_submitted"] for x in auto] == [1]
    assert s["asha"].post(f"{_url(aid)}/attempt").json()["finished_at"]   # no second attempt
    assert s["asha"].post(f"{_url(aid, s['problem_id'])}/run", json=_code()).status_code == 400
    with get_db() as conn:
        conn.execute("UPDATE assignments SET closes_at = ? WHERE id = ?", (_iso(-0.1), aid))
    assert s["asha"].get(_url(aid, s["problem_id"])).status_code == 200


# ─── Teachers ────────────────────────────────────────────────────────────────

def test_extra_time_reopens_and_teachers_can_end_an_attempt(setup):
    s, t = setup, setup["teacher"]
    aid = _timed(s, minutes=10)
    asha, ben = accounts.find_user("asha").id, accounts.find_user("ben").id
    r = t.post(f"/api/assignments/{aid}/attempts/{asha}/extra-time", json={"minutes": 5})
    assert r.status_code == 400 and "hasn't started" in r.json()["detail"]
    s["asha"].post(f"{_url(aid)}/attempt")
    _expire(aid, "asha")
    T.sweep()
    assert s["asha"].get(_url(aid)).json()["attempt"]["active"] is False
    for bad in (0, 601, "five"):
        assert t.post(f"/api/assignments/{aid}/attempts/{asha}/extra-time", json={"minutes": bad}).status_code in (400, 422)
    r = t.post(f"/api/assignments/{aid}/attempts/{asha}/extra-time", json={"minutes": 15})
    assert r.status_code == 200
    att = s["asha"].get(_url(aid)).json()["attempt"]
    assert att["active"] and att["extra_minutes"] == 15 and att["remaining_seconds"] > 10 * 60
    helper = _client("helper", "teacher")
    t.post(f"/api/classes/{s['class_id']}/teachers", json={"username": "helper"})
    assert helper.get(f"/api/assignments/{aid}/attempts").status_code == 200
    assert helper.post(f"/api/assignments/{aid}/attempts/{asha}/end").status_code == 400

    s["ben"].post(f"{_url(aid)}/attempt")
    s["ben"].put(f"{_url(aid, s['problem_id'])}/draft", json=_code("print(8)"))
    r = t.post(f"/api/assignments/{aid}/attempts/{ben}/end")
    assert r.status_code == 200
    rows = {x["username"]: x for x in r.json()["students"]}
    assert rows["ben"]["state"] == "finished" and rows["ben"]["attempt"]["finish_reason"] == "teacher"
    assert rows["asha"]["state"] == "active"
    assert t.post(f"/api/assignments/{aid}/attempts/{ben}/end").status_code == 400
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM code_submissions WHERE assignment_id = ? AND user_id = ? "
                            "AND auto_submitted = 1", (aid, ben)).fetchone()[0] == 1


def test_activity_log_and_monitor(setup):
    s, t = setup, setup["teacher"]
    aid = _timed(s)
    asha = accounts.find_user("asha").id
    events_url = f"{_url(aid)}/attempt/events"
    # Before the start nothing is kept
    assert s["asha"].post(events_url, json={"events": [{"kind": "tab_hidden"}]}).json()["kept"] == 0
    s["asha"].post(f"{_url(aid)}/attempt")
    now = 1_700_000_000_000
    batch = [
        {"kind": "tab_hidden", "t": now - 5000, "seconds": 4},
        {"kind": "paste_blocked", "t": now - 4000, "chars": 812, "problem_id": s["problem_id"]},
        {"kind": "large_insert", "t": now - 3000, "chars": 400, "problem_id": "not-a-problem"},
        {"kind": "started", "t": now},                 # only the server writes these
        {"kind": "rm -rf", "t": now},
        {"kind": "fullscreen_exit", "t": now - 999_999_999, "note": "x" * 10_000},
    ]
    r = s["asha"].post(events_url, json={"events": batch, "now": now})
    assert r.status_code == 200 and r.json()["kept"] == 4
    timeline = t.get(f"/api/assignments/{aid}/attempts/{asha}/events").json()
    kinds = [e["kind"] for e in timeline]
    assert kinds[0] == "started" and set(kinds[1:]) == {"tab_hidden", "paste_blocked", "large_insert", "fullscreen_exit"}
    paste = next(e for e in timeline if e["kind"] == "paste_blocked")
    assert paste["detail"] == {"chars": 812} and paste["problem_id"] == s["problem_id"]
    assert next(e for e in timeline if e["kind"] == "large_insert")["problem_id"] is None
    assert all("note" not in json_text for json_text in map(str, timeline))
    # Times never come before the start of the attempt
    started = timeline[0]["at"]
    assert all(e["at"] >= started for e in timeline)

    mon = t.get(f"/api/assignments/{aid}/attempts").json()
    rows = {x["username"]: x for x in mon["students"]}
    assert rows["asha"]["state"] == "active" and rows["ben"]["state"] == "not_started"
    assert rows["asha"]["flags"] == {"tab_hidden": 1, "paste_blocked": 1, "large_insert": 1, "fullscreen_exit": 1}
    # Other teachers and other students see nothing
    assert _client("other", "teacher").get(f"/api/assignments/{aid}/attempts").status_code == 404
    assert s["ben"].get(f"/api/assignments/{aid}/attempts").status_code == 403

    # A cap per attempt, and nothing after the finish
    many = [{"kind": "window_blur"}] * 100
    for _ in range(25):
        s["asha"].post(events_url, json={"events": many})
    with get_db() as conn:
        n = conn.execute("SELECT COUNT(*) FROM attempt_events e JOIN assignment_attempts a ON a.id = e.attempt_id "
                         "WHERE a.assignment_id = ?", (aid,)).fetchone()[0]
    assert n == T.MAX_EVENTS
    s["asha"].post(f"{_url(aid)}/attempt/finish")
    assert s["asha"].post(events_url, json={"events": [{"kind": "tab_hidden"}]}).json()["kept"] == 0


def test_activity_isnt_kept_when_logging_is_off_and_no_late_penalty(setup):
    s = setup
    aid = _timed(s, log_activity=False, due_at=_iso(-30), closes_at=_iso(5), late_penalty_pct=50)
    s["asha"].post(f"{_url(aid)}/attempt")
    assert s["asha"].post(f"{_url(aid)}/attempt/events", json={"events": [{"kind": "tab_hidden"}]}).json()["kept"] == 0
    jid = s["asha"].post(f"{_url(aid, s['problem_id'])}/submit", json=_code()).json()["judgment_id"]
    _finish(jid, ["AC", "AC", "AC"])
    book = s["teacher"].get(f"/api/assignments/{aid}/gradebook").json()
    cell = next(x for x in book["students"] if x["username"] == "asha")["cells"][s["problem_id"]]
    assert cell["points"] == 10 and cell["chosen"]["days_late"] == 0
