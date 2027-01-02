"""Classes and rosters: CSV parsing, matching accounts, codes, and who may do what."""
import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.services import rosters
from backend.app.services.auth import accounts

pytestmark = pytest.mark.real_auth

H = {"X-Satyank-Request": "1"}


def _client(username, role, password=None):
    password = password or f"{username} password 1"
    if not accounts.find_user(username):
        accounts.create_user(username, username.title(), role, password=password)
    c = TestClient(app, headers=H)
    assert c.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200
    return c


def _csv(text: str):
    return {"file": ("roster.csv", text.encode("utf-8"), "text/csv")}


# ─── Parsing ─────────────────────────────────────────────────────────────────

def test_csv_with_header_aliases_semicolons_and_bom():
    data = "\ufeffRoll No.;Student Name;E-mail\n1;Asha Rao;asha@school.edu\n2;Ravi K;\n\n".encode("utf-8")
    rows = rosters.parse_csv(data)
    assert [(r.roll_no, r.name, r.email) for r in rows] == [("1", "Asha Rao", "asha@school.edu"), ("2", "Ravi K", None)]


def test_csv_without_a_header_and_first_last_columns():
    rows = rosters.parse_csv(b"21CS001,Meera Iyer,meera@school.edu\n21CS002,Dev Shah,dev@school.edu\n")
    assert [(r.roll_no, r.name, r.email) for r in rows][0] == ("21CS001", "Meera Iyer", "meera@school.edu")
    rows = rosters.parse_csv(b"First Name,Last Name,Email\nNia,Lopez,nia@school.edu\n")
    assert rows[0].name == "Nia Lopez" and rows[0].email == "nia@school.edu"


def test_csv_needs_a_name_column_and_text():
    with pytest.raises(Exception, match="name column"):
        rosters.parse_csv(b"Roll,Email\n1,a@b.edu\n")
    with pytest.raises(Exception, match="isn't text"):
        rosters.parse_csv(b"PK\x03\x04\x00\x00binary")


# ─── Importing ───────────────────────────────────────────────────────────────

def test_import_previews_then_creates_students_with_codes():
    t = _client("teach", "teacher")
    cls = t.post("/api/classes", json={"name": "CS 101", "section": "A"}).json()
    existing = accounts.create_user("old.student", "Old Student", "student", email="old@school.edu")
    roster = ("Roll,Name,Email\n1,Asha Rao,asha@school.edu\n2,Old Student,OLD@school.edu\n"
              "3,Teach Er,teach@school.edu\n4,,x@school.edu\n5,Bad Mail,not-an-email\n6,Asha Two,asha@school.edu\n")
    accounts.update_user(accounts.find_user("teach").id, actor=accounts.find_user("teach"), email="teach@school.edu")

    preview = t.post(f"/api/classes/{cls['id']}/roster", files=_csv(roster), data={"dry_run": "true"}).json()
    actions = [r["action"] for r in preview["rows"]]
    assert actions == ["new", "existing", "error", "error", "error", "error"]
    assert preview["rows"][0]["planned_username"] == "asha"
    assert "teacher or admin" in preview["rows"][2]["message"]
    assert accounts.find_user("asha") is None                      # a preview changes nothing

    done = t.post(f"/api/classes/{cls['id']}/roster", files=_csv(roster), data={"dry_run": "false"}).json()
    assert done["counts"] == {"new": 1, "existing": 1, "error": 4}
    new = done["rows"][0]
    assert new["code"] and done["rows"][1]["code"] is None         # only new accounts get a code here
    student = accounts.find_user("asha")
    assert student.role == "student" and student.email == "asha@school.edu"

    detail = t.get(f"/api/classes/{cls['id']}").json()
    students = {m["username"]: m for m in detail["members"] if m["class_role"] == "student"}
    assert set(students) == {"asha", "old.student"} and students["asha"]["roll_no"] == "1"
    assert students["old.student"]["user_id"] == existing.id and not students["asha"]["signed_up"]

    # The code from the sheet sets the student's password
    c = TestClient(app, headers=H)
    r = c.post("/api/auth/redeem", json={"username": "asha", "code": new["code"], "new_password": "asha's secret 42"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "student"

    # Importing again only updates: nobody is made twice
    again = t.post(f"/api/classes/{cls['id']}/roster", files=_csv("Roll,Name,Email\n9,Asha Rao,asha@school.edu\n"),
                   data={"dry_run": "false"}).json()
    assert again["rows"][0]["action"] == "in_class"
    assert {m["roll_no"] for m in t.get(f"/api/classes/{cls['id']}").json()["members"] if m["username"] == "asha"} == {"9"}


def test_usernames_are_unique_and_safe():
    t = _client("teach", "teacher")
    cid = t.post("/api/classes", json={"name": "Maths"}).json()["id"]
    accounts.create_user("priya", "Someone Else", "student")
    done = t.post(f"/api/classes/{cid}/roster", data={"dry_run": "false"},
                  files=_csv("Name,Email\nPriya Nair,priya@a.edu\nPriya N,priya@b.edu\nZoë Ångström,\n")).json()
    names = [r["planned_username"] for r in done["rows"]]
    assert names == ["priya-2", "priya-3", "zoe.angstrom"]
    assert all(accounts.find_user(n) for n in names)


def test_add_one_student_and_new_codes_for_a_sign_in_sheet():
    t = _client("teach", "teacher")
    cid = t.post("/api/classes", json={"name": "Lab"}).json()["id"]
    r = t.post(f"/api/classes/{cid}/students", json={"name": "Kiran Das", "roll_no": "12"})
    assert r.status_code == 201 and r.json()["row"]["code"]
    sid = r.json()["row"]["user_id"]
    codes = t.post(f"/api/classes/{cid}/codes", json={"user_ids": [sid, accounts.find_user("teach").id]}).json()["codes"]
    assert [c["user"]["id"] for c in codes] == [sid]             # teachers never get codes this way
    assert codes[0]["code"] != r.json()["row"]["code"]
    assert t.post(f"/api/classes/{cid}/students", json={"name": " "}).status_code == 400


# ─── Who may do what ─────────────────────────────────────────────────────────

def test_teachers_see_only_their_classes_and_co_teachers_help(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    a = _client("alice", "teacher")
    b = _client("bob", "teacher")
    admin = _client("boss", "admin")
    cid = a.post("/api/classes", json={"name": "Physics"}).json()["id"]
    assert b.get(f"/api/classes/{cid}").status_code == 404
    assert [c["id"] for c in b.get("/api/classes").json()] == []
    assert b.post(f"/api/classes/{cid}/students", json={"name": "X"}).status_code == 404
    assert admin.get(f"/api/classes/{cid}").status_code == 200

    # The owner adds Bob as a teacher: he can now manage students, not teachers or the class itself
    assert a.post(f"/api/classes/{cid}/teachers", json={"username": "bob"}).status_code == 200
    assert b.post(f"/api/classes/{cid}/students", json={"name": "Stu Dent"}).status_code == 201
    assert b.post(f"/api/classes/{cid}/teachers", json={"username": "boss"}).status_code == 400
    assert b.delete(f"/api/classes/{cid}").status_code == 400
    owner_id = accounts.find_user("alice").id
    assert b.delete(f"/api/classes/{cid}/members/{owner_id}").status_code == 400

    # Students can't be teachers, and students can't use these pages at all
    accounts.create_user("pupil", "Pupil", "student", password="pupil password 1")
    assert a.post(f"/api/classes/{cid}/teachers", json={"username": "pupil"}).status_code == 400
    p = _client("pupil", "student", "pupil password 1")
    assert p.get("/api/classes").status_code == 403

    # Bob teaches Stu Dent in every class, so he may give a new code; a student shared with a
    # class Bob doesn't teach needs an admin, or Bob could enrol Alice's students and take over
    stu = accounts.find_user("stu.dent")
    assert b.post(f"/api/classes/{cid}/codes", json={"user_ids": [stu.id]}).status_code == 200
    accounts.create_user("alices.student", "Alice's Student", "student", password="her password 12")
    mine = a.post("/api/classes", json={"name": "Alice only"}).json()["id"]
    assert a.post(f"/api/classes/{mine}/students", json={"name": "Alice's Student", "username": "alices.student"}).status_code == 201
    theirs = accounts.find_user("alices.student")
    bobs = b.post("/api/classes", json={"name": "Bob's own"}).json()["id"]
    assert b.post(f"/api/classes/{bobs}/students", json={"name": "x", "username": "alices.student"}).status_code == 201
    r = b.post(f"/api/classes/{bobs}/codes", json={"user_ids": [theirs.id]})
    assert r.status_code == 400 and "Ask an admin" in r.json()["detail"]
    assert a.post(f"/api/classes/{mine}/codes", json={"user_ids": [theirs.id]}).status_code == 400  # Bob's class too
    assert admin.post(f"/api/classes/{bobs}/codes", json={"user_ids": [theirs.id]}).status_code == 200

    # Deleting the class keeps the accounts
    assert a.delete(f"/api/classes/{cid}").status_code == 204
    assert accounts.get_user(stu.id) is not None


def test_school_roster_import_is_for_admins_and_links_the_class(monkeypatch):
    monkeypatch.setattr(settings, "SATYANK_MODE", "enterprise")
    from backend.app.services.connectors.base import RosterEntry
    from backend.app.services.connectors.google_classroom import GoogleClassroomConnector

    monkeypatch.setattr(GoogleClassroomConnector, "list_roster", lambda self, cid: [
        RosterEntry("g-1", "Asha Rao", "asha@school.edu"), RosterEntry("g-2", "Ravi Kumar", None)])
    t = _client("teach", "teacher")
    cid = t.post("/api/classes", json={"name": "From Classroom"}).json()["id"]
    body = {"provider": "classroom", "class_id": "course-9", "class_name": "CS 9", "dry_run": False}
    assert t.post(f"/api/classes/{cid}/roster/school", json=body).status_code == 403

    admin = _client("boss", "admin")
    admin.post(f"/api/classes/{cid}/teachers", json={"username": "boss"})
    done = admin.post(f"/api/classes/{cid}/roster/school", json=body).json()
    assert done["counts"] == {"new": 2}
    detail = admin.get(f"/api/classes/{cid}").json()
    assert detail["provider"] == "classroom" and detail["external_id"] == "course-9"
    # Imported again: matched by the provider's id even without an email
    again = admin.post(f"/api/classes/{cid}/roster/school", json={**body, "dry_run": True}).json()
    assert [r["action"] for r in again["rows"]] == ["in_class", "in_class"]
