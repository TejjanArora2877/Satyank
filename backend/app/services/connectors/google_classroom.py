"""
Google Classroom connector (Classroom API v1 and Drive API v3, plain REST).

Students attach Drive files to a submission. PDF, Word and text files are downloaded as
they are; Google Docs are exported as Word (.docx). Grades are written back as draft
grades, which Google allows only on coursework created by the same Google Cloud project
(courseWork.associatedWithDeveloper); for other assignments the teacher uses the CSV.
"""
import os
from typing import Dict, List, Optional, Tuple

from backend.app.config import settings
from backend.app.models import ExternalAssignment, ExternalClass
from backend.app.services.connectors import http
from backend.app.services.connectors.base import (
    BaseConnector,
    ExternalFile,
    ExternalSubmission,
    RosterEntry,
    SkipFile,
)

CLASSROOM = "https://classroom.googleapis.com/v1"
DRIVE = "https://www.googleapis.com/drive/v3"
USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
REVOKE = "https://oauth2.googleapis.com/revoke"

GOOGLE_DOC = "application/vnd.google-apps.document"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXT_BY_MIME = {"application/pdf": ".pdf", DOCX: ".docx", "text/plain": ".txt"}
SUPPORTED_EXTS = {".pdf", ".docx", ".txt"}
MAX_PAGES = 50  # of 100 results each

NOT_CREATED_BY_SATYANK = (
    "Google only lets Satyank fill in grades for assignments that Satyank created. "
    "This one was made in Classroom, so download the CSV and enter the grades there."
)


def _turned_in_marker(submission: dict, files: List[ExternalFile]) -> str:
    """
    What changes only when the student hands the work in again: the time of its last
    TURNED_IN state. (updateTime also changes when the teacher sets a draft grade, so
    using it would re-import everyone whose grade was sent.) Without a history, the
    attached files stand in.
    """
    turned_in = [
        h["stateHistory"].get("stateTimestamp")
        for h in submission.get("submissionHistory") or []
        if (h.get("stateHistory") or {}).get("state") == "TURNED_IN"
    ]
    turned_in = [t for t in turned_in if t]
    if turned_in:
        return max(turned_in)
    return "files:" + ",".join(sorted(f.id for f in files))


class GoogleClassroomConnector(BaseConnector):
    provider = "classroom"
    name = "Google Classroom"
    vendor = "Google"
    redirect_host = "127.0.0.1"
    requires_client_secret = True  # Google's token endpoint wants it even for desktop apps
    scopes = (
        "openid",
        "email",
        "https://www.googleapis.com/auth/classroom.courses.readonly",
        "https://www.googleapis.com/auth/classroom.coursework.students",
        "https://www.googleapis.com/auth/classroom.rosters.readonly",
        # Students' email addresses on the roster, so organization sign-in finds their accounts
        "https://www.googleapis.com/auth/classroom.profile.emails",
        "https://www.googleapis.com/auth/drive.readonly",
    )

    def authorize_url(self, tenant: Optional[str]) -> str:
        return "https://accounts.google.com/o/oauth2/v2/auth"

    def token_url(self, tenant: Optional[str]) -> str:
        return "https://oauth2.googleapis.com/token"

    def extra_auth_params(self) -> Dict[str, str]:
        # offline + consent: Google returns a refresh token on every sign-in
        return {"access_type": "offline", "prompt": "consent"}

    def default_client(self) -> Tuple[str, Optional[str]]:
        return settings.GOOGLE_CLIENT_ID, settings.GOOGLE_CLIENT_SECRET or None

    def fetch_account_label(self, access_token: str) -> str:
        info = self.get_json(USERINFO, token=access_token)
        return info.get("email") or info.get("name") or "Google account"

    def revoke(self, refresh_token: str):
        with http.client() as c:
            c.post(REVOKE, data={"token": refresh_token})

    # ---- Reading --------------------------------------------------------------------

    def _pages(self, url: str, params: dict, key: str) -> List[dict]:
        params = {**params, "pageSize": 100}
        items: List[dict] = []
        for _ in range(MAX_PAGES):
            data = self.get_json(url, params=params)
            items.extend(data.get(key) or [])
            token = data.get("nextPageToken")
            if not token:
                break
            params["pageToken"] = token
        return items

    def list_roster(self, class_id: str) -> List[RosterEntry]:
        students = self._pages(f"{CLASSROOM}/courses/{class_id}/students", {}, "students")
        out = []
        for st in students:
            profile = st.get("profile") or {}
            name = ((profile.get("name") or {}).get("fullName") or "").strip()
            if st.get("userId") and name:
                out.append(RosterEntry(st["userId"], name, profile.get("emailAddress") or None))
        return out

    def list_classes(self) -> List[ExternalClass]:
        courses = self._pages(f"{CLASSROOM}/courses", {"teacherId": "me", "courseStates": "ACTIVE"}, "courses")
        return [ExternalClass(id=c["id"], name=c.get("name") or "Untitled class", section=c.get("section")) for c in courses]

    @staticmethod
    def _to_assignment(cw: dict) -> ExternalAssignment:
        due = cw.get("dueDate")
        due_text = f"{due['year']:04d}-{due['month']:02d}-{due['day']:02d}" if due and {"year", "month", "day"} <= due.keys() else None
        max_points = cw.get("maxPoints")
        if not max_points:
            can_send, note = False, "This assignment is ungraded in Classroom, so there is nowhere to put a grade."
        elif not cw.get("associatedWithDeveloper"):
            can_send, note = False, NOT_CREATED_BY_SATYANK
        else:
            can_send, note = True, None
        return ExternalAssignment(
            id=cw["id"], title=cw.get("title") or "Untitled assignment",
            max_points=max_points, due=due_text, can_send_grades=can_send, send_grades_note=note,
        )

    def list_assignments(self, class_id: str) -> List[ExternalAssignment]:
        work = self._pages(
            f"{CLASSROOM}/courses/{class_id}/courseWork",
            {"courseWorkStates": "PUBLISHED", "orderBy": "updateTime desc"},
            "courseWork",
        )
        return [self._to_assignment(cw) for cw in work if cw.get("workType", "ASSIGNMENT") == "ASSIGNMENT"]

    def get_assignment(self, class_id: str, assignment_id: str) -> ExternalAssignment:
        return self._to_assignment(self.get_json(f"{CLASSROOM}/courses/{class_id}/courseWork/{assignment_id}"))

    def _student_names(self, class_id: str) -> Dict[str, str]:
        students = self._pages(f"{CLASSROOM}/courses/{class_id}/students", {}, "students")
        names = {}
        for s in students:
            name = ((s.get("profile") or {}).get("name") or {}).get("fullName")
            if name:
                names[s["userId"]] = name
        return names

    def list_submissions(self, class_id: str, assignment_id: str) -> List[ExternalSubmission]:
        names = self._student_names(class_id)
        subs = self._pages(
            f"{CLASSROOM}/courses/{class_id}/courseWork/{assignment_id}/studentSubmissions",
            {"states": "TURNED_IN"},
            "studentSubmissions",
        )
        out = []
        for s in subs:
            files, others = [], []
            for att in (s.get("assignmentSubmission") or {}).get("attachments") or []:
                if "driveFile" in att:
                    f = att["driveFile"]
                    files.append(ExternalFile(id=f["id"], name=f.get("title") or "file"))
                else:
                    kind = next(iter(att), "attachment")
                    item = att.get(kind) or {}
                    others.append(
                        item.get("title") or item.get("url")
                        or {"link": "a link", "form": "a form", "youTubeVideo": "a video"}.get(kind, kind)
                    )
            user_id = s.get("userId", "")
            out.append(ExternalSubmission(
                submission_id=s["id"],
                student_id=user_id,
                student_name=names.get(user_id) or f"Student {user_id[-4:]}",
                updated_at=_turned_in_marker(s, files),
                files=files,
                other_attachments=others,
            ))
        return out

    def download_file(self, file: ExternalFile, dest_stem: str, max_bytes: int) -> str:
        meta = self.get_json(
            f"{DRIVE}/files/{file.id}",
            params={"fields": "id,name,mimeType,size", "supportsAllDrives": "true"},
        )
        name = meta.get("name") or file.name
        mime = meta.get("mimeType") or ""
        if mime == GOOGLE_DOC:
            return self.download(f"{DRIVE}/files/{file.id}/export", dest_stem + ".docx", max_bytes, params={"mimeType": DOCX})
        ext = os.path.splitext(name)[1].lower()
        if ext not in SUPPORTED_EXTS:
            ext = EXT_BY_MIME.get(mime)
        if not ext:
            raise SkipFile(f"“{name}” is not a PDF, Word or text file")
        size = meta.get("size")
        if size and str(size).isdigit() and int(size) > max_bytes:
            raise SkipFile(f"“{name}” is too large")
        return self.download(
            f"{DRIVE}/files/{file.id}", dest_stem + ext, max_bytes,
            params={"alt": "media", "supportsAllDrives": "true"},
        )

    # ---- Writing --------------------------------------------------------------------

    def send_grade(self, class_id: str, assignment_id: str, submission_id: str, points: float):
        self.request(
            "PATCH",
            f"{CLASSROOM}/courses/{class_id}/courseWork/{assignment_id}/studentSubmissions/{submission_id}",
            params={"updateMask": "draftGrade"},
            json={"draftGrade": points},
        )
