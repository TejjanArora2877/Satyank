"""
"Connect your school": optional sign-in to Google Classroom or Microsoft Teams, importing
turned-in answers as a batch, and sending grades back. Nothing here runs until a teacher
signs in; disconnecting removes the saved sign-in.
"""
import html
import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import HTMLResponse

from backend.app.errors import UserFacingError, public_error_message
from backend.app.models import (
    ConnectorStatus,
    ConnectorStatusList,
    ExternalAssignmentList,
    ExternalClassList,
    ImportSubmissionsRequest,
    ImportSubmissionsResponse,
    SchoolAppRequest,
    SendGradesRequest,
    SendGradesResponse,
    StartSignInResponse,
)
from backend.app.routers.assessments import _fetch_assessment_by_id
from backend.app.services import school_import
from backend.app.services.auth.accounts import User
from backend.app.services.auth.deps import require_manager
from backend.app.services.connectors import CONNECTORS, get_connector
from backend.app.services.connectors.base import SignInRequired

logger = logging.getLogger(__name__)

# One school account per installation, so only admins (in Individual mode, the owner) use it
router = APIRouter(prefix="/connections", tags=["School connections"], dependencies=[Depends(require_manager)])
# The provider sends the system browser here after sign-in: no Satyank session, guarded by
# the PKCE state instead
callback_router = APIRouter(prefix="/connections", tags=["School connections"])

Provider = Literal["classroom", "teams"]


def _run(action, summary: str):
    """Runs a connector action; a teacher-facing problem becomes a 4xx with its message."""
    try:
        return action()
    except (HTTPException, school_import.BatchNotFound):
        raise
    except SignInRequired as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e))
    except UserFacingError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=public_error_message(e, summary))


# ---- Status and sign-in -----------------------------------------------------------

@router.get("", response_model=ConnectorStatusList)
def list_connections():
    return ConnectorStatusList(connectors=[c.status() for c in CONNECTORS.values()])


@router.get("/{provider}", response_model=ConnectorStatus)
def get_connection(provider: Provider):
    return get_connector(provider).status()


@router.post("/{provider}/start", response_model=StartSignInResponse)
def start_sign_in(provider: Provider):
    return StartSignInResponse(auth_url=_run(get_connector(provider).start_sign_in, "Sign-in could not start"))


_HINTS = {
    "access_denied": "The sign-in was cancelled, or your school hasn't allowed Satyank yet.",
    "admin_policy_enforced": "Your school's Google admin hasn't allowed Satyank. Ask them to trust it under Admin console → Security → API controls.",
    "consent_required": "Your school's IT admin needs to approve Satyank first. The Teams page in Satyank has a link to send them.",
}


def _provider_error(error: str, description: Optional[str]) -> str:
    desc = description or ""
    # Azure AD: "need admin approval" / "admin consent required"
    if any(code in desc for code in ("AADSTS65001", "AADSTS90094", "AADSTS90008")):
        return _HINTS["consent_required"]
    return _HINTS.get(error) or f"The sign-in didn't finish ({error})."


def _callback_page(ok: bool, title: str, message: str) -> HTMLResponse:
    color = "#15803d" if ok else "#b91c1c"
    close_script = "<script>setTimeout(function(){window.close();},1500);</script>" if ok else ""
    body = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Satyank: {html.escape(title)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f5f6f8;
font-family:system-ui,-apple-system,'Segoe UI',sans-serif;color:#111827}}
main{{max-width:440px;margin:24px;padding:28px;background:#fff;border:1px solid #e6e8ec;border-radius:14px}}
h1{{font-size:19px;margin:0 0 8px;color:{color}}}p{{margin:0 0 8px;line-height:1.5;color:#374151}}
</style></head><body><main><h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>
<p>You can close this tab and go back to Satyank.</p></main>{close_script}</body></html>"""
    return HTMLResponse(body, status_code=200 if ok else 400)


@callback_router.get("/{provider}/callback", response_class=HTMLResponse, include_in_schema=False)
def sign_in_callback(
    provider: Provider,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
):
    connector = get_connector(provider)
    if error or not code:
        logger.info(f"{provider} sign-in returned error={error!r} description={error_description!r}")
        return _callback_page(False, "Not connected", _provider_error(error or "no_code", error_description))
    try:
        account = connector.complete_sign_in(code, state)
    except UserFacingError as e:
        return _callback_page(False, "Not connected", str(e))
    except Exception as e:
        return _callback_page(False, "Not connected", public_error_message(e, "Sign-in failed"))
    return _callback_page(True, f"{connector.name} is connected", f"Signed in as {account}.")


@router.delete("/{provider}", response_model=ConnectorStatus)
def disconnect(provider: Provider):
    connector = get_connector(provider)
    _run(connector.disconnect, "Disconnecting failed")
    return connector.status()


@router.put("/{provider}/school-app", response_model=ConnectorStatus)
def set_school_app(provider: Provider, body: SchoolAppRequest):
    connector = get_connector(provider)
    _run(lambda: connector.set_school_app(body.client_id, body.client_secret, body.tenant), "Saving the app ID failed")
    return connector.status()


@router.delete("/{provider}/school-app", response_model=ConnectorStatus)
def clear_school_app(provider: Provider):
    connector = get_connector(provider)
    _run(connector.clear_school_app, "Removing the app ID failed")
    return connector.status()


# ---- Classes, assignments, import ---------------------------------------------------

@router.get("/{provider}/classes", response_model=ExternalClassList)
def list_classes(provider: Provider):
    return ExternalClassList(classes=_run(get_connector(provider).list_classes, "Loading classes failed"))


@router.get("/{provider}/classes/{class_id}/assignments", response_model=ExternalAssignmentList)
def list_assignments(provider: Provider, class_id: str):
    connector = get_connector(provider)
    return ExternalAssignmentList(
        assignments=_run(lambda: connector.list_assignments(class_id), "Loading assignments failed")
    )


@router.post("/{provider}/import", response_model=ImportSubmissionsResponse, status_code=status.HTTP_202_ACCEPTED)
def import_submissions(provider: Provider, body: ImportSubmissionsRequest, user: User = Depends(require_manager)):
    assessment = _fetch_assessment_by_id(body.assessment_id)  # 404 if it doesn't exist
    return _run(lambda: school_import.import_submissions(provider, body, assessment, owner_id=user.id),
                "Importing answers failed")


@router.post("/batches/{batch_id}/send-grades", response_model=SendGradesResponse)
def send_grades(batch_id: str, body: SendGradesRequest):
    try:
        return _run(lambda: school_import.send_grades(batch_id, body.include_needs_review), "Sending grades failed")
    except school_import.BatchNotFound:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Batch job '{batch_id}' not found.")
