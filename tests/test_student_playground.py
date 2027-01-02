"""The playground for students: their own runs and draft, closed during a timed test."""
import pytest

from backend.app.database import get_db
from tests.test_assignments import _client, every_language_installed, setup  # noqa: F401 - fixtures
from tests.test_timed_tests import _timed, _url

pytestmark = pytest.mark.real_auth
RUN = {"language": "python", "source": "print(input())", "stdin": "hi"}
URL = "/api/student/playground"


def test_runs_wait_behind_assignments_and_only_the_student_reads_them(setup):
    asha, ben = setup["asha"], setup["ben"]
    r = asha.post(f"{URL}/run", json=RUN)
    assert r.status_code == 202, r.text
    jid = r.json()["judgment_id"]
    with get_db() as conn:
        assert conn.execute("SELECT priority FROM code_jobs WHERE ref_id = ?", (jid,)).fetchone()[0] == 2
    assert asha.get(f"/api/student/judgments/{jid}").status_code == 200
    assert ben.get(f"/api/student/judgments/{jid}").status_code == 404
    assert asha.post(f"{URL}/run", json=RUN).status_code == 429     # one at a time
    assert ben.post(f"{URL}/run", json={**RUN, "language": "nope"}).status_code == 400


def test_the_draft_is_kept_per_student(setup):
    asha, ben = setup["asha"], setup["ben"]
    draft = {"language": "python", "sources": {"python": "print(1)", "nope": "x"}, "stdin": "5"}
    assert asha.put(URL, json=draft).status_code == 200
    assert asha.get(URL).json() == {"language": "python", "sources": {"python": "print(1)"}, "stdin": "5"}
    assert ben.get(URL).json()["sources"] == {}
    assert asha.put(URL, json={**draft, "sources": {"python": "x" * (1024 * 1024)}}).status_code == 400
    assert any(x["id"] == "python" for x in asha.get("/api/student/languages").json())


def test_closed_during_a_timed_test(setup):
    asha = setup["asha"]
    aid = _timed(setup)
    assert asha.get(URL).status_code == 200                         # not started yet
    assert asha.post(f"{_url(aid)}/attempt", json={}).status_code in (200, 201)
    for r in (asha.get(URL), asha.put(URL, json={}), asha.post(f"{URL}/run", json=RUN)):
        assert r.status_code == 400 and "timed test" in r.json()["detail"]
    assert setup["ben"].get(URL).status_code == 200
    asha.post(f"{_url(aid)}/attempt/finish", json={})
    assert asha.get(URL).status_code == 200
