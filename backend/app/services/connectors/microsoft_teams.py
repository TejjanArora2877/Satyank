"""
Microsoft Teams assignments connector (Microsoft Graph v1.0 Education API, plain REST).

Needs a Microsoft 365 Education tenant. The Education permissions need an IT admin's
approval once per school; `admin_consent_url` gives the link to send them. Satyank is a
public client (no secret): the sign-in is protected by PKCE.
"""
import os
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

from backend.app.config import settings
from backend.app.models import ExternalAssignment, ExternalClass
from backend.app.services.connectors.base import (
    BaseConnector,
    ExternalFile,
    ExternalSubmission,
    RosterEntry,
    SkipFile,
)

GRAPH = "https://graph.microsoft.com/v1.0"
SUPPORTED_EXTS = {".pdf", ".docx", ".txt"}
MAX_PAGES = 50
POINTS_OUTCOME = "#microsoft.graph.educationPointsOutcome"
POINTS_GRADE = "#microsoft.graph.educationAssignmentPointsGrade"
# Resource types that are files in the class's SharePoint drive
FILE_RESOURCES = {
    "#microsoft.graph.educationFileResource": None,
    "#microsoft.graph.educationWordResource": ".docx",
    "#microsoft.graph.educationExcelResource": ".xlsx",
    "#microsoft.graph.educationPowerPointResource": ".pptx",
    "#microsoft.graph.educationMediaResource": None,
}


class MicrosoftTeamsConnector(BaseConnector):
    provider = "teams"
    name = "Microsoft Teams"
    vendor = "Microsoft"
    # Azure accepts any port on http://localhost for desktop apps, so one registered
    # redirect URI (http://localhost/connections/teams/callback) works on every install
    redirect_host = "localhost"
    requires_client_secret = False
    scopes = (
        "offline_access",
        "User.Read",
        "EduRoster.ReadBasic",       # the teacher's classes and their members
        "EduAssignments.ReadWrite",  # submissions, and points outcomes for grades
        "Files.Read.All",            # the submitted files in the class's SharePoint drive
    )

    def _authority(self, tenant: Optional[str]) -> str:
        return f"https://login.microsoftonline.com/{quote(tenant or 'organizations', safe='')}/oauth2/v2.0"

    def authorize_url(self, tenant: Optional[str]) -> str:
        return f"{self._authority(tenant)}/authorize"

    def token_url(self, tenant: Optional[str]) -> str:
        return f"{self._authority(tenant)}/token"

    def extra_auth_params(self) -> Dict[str, str]:
        return {"prompt": "select_account"}

    def default_client(self) -> Tuple[str, Optional[str]]:
        return settings.MICROSOFT_CLIENT_ID, None

    def admin_consent_url(self, client_id: str, tenant: Optional[str]) -> Optional[str]:
        return f"https://login.microsoftonline.com/{quote(tenant or 'common', safe='')}/adminconsent?client_id={quote(client_id, safe='')}"

    def fetch_account_label(self, access_token: str) -> str:
        me = self.get_json(f"{GRAPH}/me", params={"$select": "displayName,userPrincipalName,mail"}, token=access_token)
        return me.get("mail") or me.get("userPrincipalName") or me.get("displayName") or "Microsoft account"

    # ---- Reading --------------------------------------------------------------------

    def _pages(self, url: str, params: Optional[dict] = None) -> List[dict]:
        items: List[dict] = []
        for _ in range(MAX_PAGES):
            data = self.get_json(url, params=params)
            items.extend(data.get("value") or [])
            url = data.get("@odata.nextLink")
            if not url or not url.startswith(GRAPH + "/"):
                break
            params = None  # the next link carries them
        return items

    def list_classes(self) -> List[ExternalClass]:
        classes = self._pages(f"{GRAPH}/education/me/taughtClasses")
        return [
            ExternalClass(id=c["id"], name=c.get("displayName") or "Untitled class", section=c.get("classCode"))
            for c in classes
        ]

    @staticmethod
    def _to_assignment(a: dict) -> ExternalAssignment:
        grading = a.get("grading") or {}
        max_points = grading.get("maxPoints")
        return ExternalAssignment(
            id=a["id"],
            title=a.get("displayName") or "Untitled assignment",
            max_points=max_points,
            due=a.get("dueDateTime"),
            can_send_grades=bool(max_points),
            send_grades_note=None if max_points else "This assignment has no points in Teams, so there is nowhere to put a grade.",
        )

    def list_assignments(self, class_id: str) -> List[ExternalAssignment]:
        assignments = self._pages(f"{GRAPH}/education/classes/{class_id}/assignments")
        return [self._to_assignment(a) for a in assignments if a.get("status") in ("assigned", "published", None)]

    def get_assignment(self, class_id: str, assignment_id: str) -> ExternalAssignment:
        return self._to_assignment(self.get_json(f"{GRAPH}/education/classes/{class_id}/assignments/{assignment_id}"))

    def list_roster(self, class_id: str) -> List[RosterEntry]:
        members = self._pages(f"{GRAPH}/education/classes/{class_id}/members",
                              {"$select": "id,displayName,mail,userPrincipalName,primaryRole"})
        teachers = {t.get("id") for t in self._pages(f"{GRAPH}/education/classes/{class_id}/teachers",
                                                      {"$select": "id"})}
        out = []
        for m in members:
            if not m.get("id") or not m.get("displayName") or m["id"] in teachers:
                continue
            if m.get("primaryRole") and m["primaryRole"] != "student":
                continue
            email = m.get("mail") or (m.get("userPrincipalName") if "@" in (m.get("userPrincipalName") or "") else None)
            out.append(RosterEntry(m["id"], m["displayName"], email or None))
        return out

    def _student_names(self, class_id: str) -> Dict[str, str]:
        members = self._pages(f"{GRAPH}/education/classes/{class_id}/members")
        return {m["id"]: m["displayName"] for m in members if m.get("id") and m.get("displayName")}

    def list_submissions(self, class_id: str, assignment_id: str) -> List[ExternalSubmission]:
        base = f"{GRAPH}/education/classes/{class_id}/assignments/{assignment_id}/submissions"
        names = self._student_names(class_id)
        out = []
        for s in self._pages(base):
            if s.get("status") != "submitted":
                continue
            files, others = [], []
            for r in self._pages(f"{base}/{s['id']}/submittedResources"):
                res = r.get("resource") or {}
                kind = res.get("@odata.type", "")
                label = res.get("displayName") or "an attachment"
                if kind in FILE_RESOURCES and res.get("fileUrl"):
                    files.append(ExternalFile(id=r.get("id", ""), name=label, info={"url": res["fileUrl"], "type": kind}))
                else:
                    others.append(label)
            user_id = (s.get("recipient") or {}).get("userId", "")
            out.append(ExternalSubmission(
                submission_id=s["id"],
                student_id=user_id,
                student_name=names.get(user_id) or f"Student {user_id[-4:]}",
                updated_at=s.get("submittedDateTime"),
                files=files,
                other_attachments=others,
            ))
        return out

    def download_file(self, file: ExternalFile, dest_stem: str, max_bytes: int) -> str:
        url = file.info.get("url", "")
        # The access token is sent only to Graph itself
        if not url.startswith(GRAPH + "/drives/"):
            raise SkipFile(f"“{file.name}” is stored somewhere Satyank can't download from")
        ext = os.path.splitext(file.name)[1].lower() or (FILE_RESOURCES.get(file.info.get("type")) or "")
        if ext not in SUPPORTED_EXTS:
            raise SkipFile(f"“{file.name}” is not a PDF, Word or text file")
        return self.download(url.rstrip("/") + "/content", dest_stem + ext, max_bytes)

    # ---- Writing --------------------------------------------------------------------

    def send_grade(self, class_id: str, assignment_id: str, submission_id: str, points: float):
        base = f"{GRAPH}/education/classes/{class_id}/assignments/{assignment_id}/submissions/{submission_id}/outcomes"
        outcomes = self.get_json(base).get("value") or []
        outcome = next((o for o in outcomes if o.get("@odata.type") == POINTS_OUTCOME), None)
        if outcome is None:
            raise SkipFile("Teams has no points for this submission")
        self.request("PATCH", f"{base}/{outcome['id']}", json={
            "@odata.type": POINTS_OUTCOME,
            "points": {"@odata.type": POINTS_GRADE, "points": points},
        })
