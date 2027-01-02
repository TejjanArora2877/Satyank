"""
Signing in and out, and one's own account.

    GET  /auth/state     who is signed in, the mode, whether first-time setup is open
    POST /auth/login     username + password
    POST /auth/logout
    GET  /auth/me
    POST /auth/password  change one's own password (the owner may set a first one)
    POST /auth/redeem    set a password with a one-time code from an admin, and sign in
    GET  /auth/link      a sign-in link from the desktop app or `manage signin-link` (this computer only)
    POST /auth/setup     create the first admin (no accounts yet, this computer only)
    GET  /auth/oidc/{provider}/start     organization sign-in (Enterprise): off to Google or Microsoft
    GET  /auth/oidc/{provider}/callback  ... and back
"""
from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from backend.app.services import join_requests
from backend.app.services.classroom import is_classroom
from backend.app.config import settings
from backend.app.errors import UserFacingError
from backend.app.services.auth import handoff, accounts, oidc, sessions
from backend.app.services.auth.accounts import SignInRefused, User
from backend.app.services.auth.deps import (
    check_csrf, client_ip, is_loopback_client, optional_user, require_user,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["Accounts"])


class LoginRequest(BaseModel):
    username: str = Field(..., max_length=64)
    password: str = Field(..., max_length=256)


class PasswordChange(BaseModel):
    current_password: Optional[str] = Field(None, max_length=256)
    new_password: str = Field(..., max_length=256)


class RedeemRequest(BaseModel):
    username: str = Field(..., max_length=64)
    code: str = Field(..., max_length=32)
    new_password: str = Field(..., max_length=256)


class SetupRequest(BaseModel):
    username: str = Field(..., max_length=64)
    display_name: str = Field("", max_length=120)
    password: str = Field(..., max_length=256)


STAFF_ON_CLASSROOM = "Teachers sign in on the computer running Satyank, not on the classroom network."


def _set_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        sessions.COOKIE_NAME, token, max_age=int(settings.SESSION_MAX_DAYS * 86400), path="/",
        httponly=True, samesite="lax", secure=request.url.scheme == "https",
    )


def _start_session(request: Request, response: Response, user: User, kind: str = "browser") -> None:
    # A new session on every sign-in: whatever token the browser had stops working
    sessions.end_session(request.cookies.get(sessions.COOKIE_NAME))
    token = sessions.create_session(user, kind=kind, ip=client_ip(request),
                                    user_agent=request.headers.get("user-agent", ""))
    _set_cookie(response, request, token)


def _refused(e: SignInRefused) -> JSONResponse:
    headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
    code = status.HTTP_429_TOO_MANY_REQUESTS if e.retry_after else status.HTTP_401_UNAUTHORIZED
    return JSONResponse({"detail": str(e)}, status_code=code, headers=headers)


@router.get("/state")
def auth_state(request: Request, user: Optional[User] = Depends(optional_user)):
    no_accounts = accounts.count_users() == 0
    classroom = is_classroom(request)
    return {
        "mode": settings.SATYANK_MODE,
        "user": user.public() if user else None,
        # The setup page shows only where it can work. In Individual mode the desktop app
        # creates the owner's account instead.
        "needs_setup": no_accounts and settings.SATYANK_MODE == "enterprise" and is_loopback_client(request),
        "no_accounts": no_accounts,
        # Organization sign-in needs the server's own address: not on the classroom network
        "providers": [] if classroom else oidc.public_list(),
        "listener": "classroom" if classroom else "main",
        # Whether someone without an account can ask to join a class (services/join_requests.py)
        "can_ask_to_join": join_requests.newcomers_can_ask() and (classroom or settings.SATYANK_MODE == "enterprise"),
        # What the student's app calls this classroom in its list
        "name": accounts.owner_name() if classroom else "",
    }


@router.post("/login")
def login(body: LoginRequest, request: Request, response: Response):
    check_csrf(request)
    try:
        user = accounts.authenticate(body.username, body.password, ip=client_ip(request))
    except SignInRefused as e:
        return _refused(e)
    if user.role != "student" and is_classroom(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, STAFF_ON_CLASSROOM)
    _start_session(request, response, user)
    return {"user": user.public()}


@router.post("/logout")
def logout(request: Request, response: Response):
    check_csrf(request)
    user = optional_user(request)
    sessions.end_session(request.cookies.get(sessions.COOKIE_NAME))
    response.delete_cookie(sessions.COOKIE_NAME, path="/")
    if user:
        accounts.audit("signout", user, ip=client_ip(request))
    return {"signed_out": True}


@router.get("/me")
def me(user: User = Depends(require_user)):
    return {"user": user.public()}


@router.post("/password")
def change_password(body: PasswordChange, request: Request, user: User = Depends(require_user)):
    try:
        accounts.set_password(user, body.new_password, current_password=body.current_password,
                              ip=client_ip(request), keep_session=request.state.session_id)
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    return {"user": accounts.get_user(user.id).public()}


@router.post("/redeem")
def redeem_code(body: RedeemRequest, request: Request, response: Response):
    check_csrf(request)
    if is_classroom(request):
        found = accounts.find_user(body.username)
        if found is not None and found.role != "student":
            raise HTTPException(status.HTTP_403_FORBIDDEN, STAFF_ON_CLASSROOM)
    try:
        user = accounts.redeem_password_code(body.username, body.code, body.new_password, ip=client_ip(request))
    except SignInRefused as e:
        return _refused(e)
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    _start_session(request, response, user)
    return {"user": user.public()}


@router.get("/link", include_in_schema=False)
def sign_in_link(token: str, request: Request, next: str = "/"):
    if not is_loopback_client(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sign-in links work only on the computer running Satyank.")
    user = accounts.claim_signin_link(token)
    if user is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "This sign-in link has expired or was already used. Make a new one.")
    # Only a path on this server: never an open redirect
    target = next if next.startswith("/") and not next.startswith("//") and "\\" not in next else "/"
    response = RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER)
    _start_session(request, response, user, kind="link")
    accounts.mark_signed_in(user, client_ip(request), "sign-in link")
    return response


@router.post("/setup")
def first_admin(body: SetupRequest, request: Request, response: Response):
    check_csrf(request)
    if not is_loopback_client(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Create the first admin on the server itself, or run python -m backend.manage create-admin.")
    if settings.SATYANK_MODE != "enterprise":
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "On this computer, open the Satyank app: it signs you in as the owner.")
    if accounts.count_users() > 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "Satyank already has accounts. Sign in instead.")
    try:
        user = accounts.create_user(body.username, body.display_name, "admin", password=body.password)
    except UserFacingError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    _start_session(request, response, user)
    accounts.mark_signed_in(user, client_ip(request), "setup")
    return {"user": user.public()}


# ─── Organization sign-in (Enterprise) ───────────────────────────────────────

def _to_sign_in_page(message: str) -> RedirectResponse:
    response = RedirectResponse(f"/#/sign-in?{urlencode({'error': message})}", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(oidc.STATE_COOKIE, path="/auth/oidc")
    return response


@router.get("/oidc/{provider}/start", include_in_schema=False)
def oidc_start(provider: str, request: Request, next: str = "/", handoff: Optional[str] = None,
               port: Optional[int] = None):
    try:
        url, state = oidc.start(provider, next, handoff, port)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This sign-in isn't set up on this server.")
    except UserFacingError as e:
        return _to_sign_in_page(str(e))
    response = RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)
    # Lax: sent back on the provider's top-level redirect, never on cross-site requests
    response.set_cookie(oidc.STATE_COOKIE, state, max_age=oidc.STATE_SECONDS, path="/auth/oidc", httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")
    return response


@router.get("/oidc/{provider}/callback", include_in_schema=False)
def oidc_callback(provider: str, request: Request, code: Optional[str] = None, state: Optional[str] = None,
                  error: Optional[str] = None):
    try:
        oidc.get_provider(provider)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This sign-in isn't set up on this server.")
    if error:
        # The person cancelled, or the organization refused the app
        oidc.discard_state(state)
        return _to_sign_in_page("The sign-in was cancelled." if error == "access_denied"
                                else "The sign-in service refused the sign-in. Ask an admin to check the setup.")
    try:
        user, target, desktop = oidc.finish(provider, code, state, request.cookies.get(oidc.STATE_COOKIE),
                                            ip=client_ip(request))
    except UserFacingError as e:
        return _to_sign_in_page(str(e))
    if desktop is not None:
        # Started by the desktop app: the code goes to the app on this computer, not a session
        # to this browser (see services/auth/handoff.py)
        handoff_hash, port = desktop
        app_code = handoff.create(user, handoff_hash)
        response = RedirectResponse(f"http://127.0.0.1:{int(port)}/satyank-signin?{urlencode({'code': app_code})}",
                                    status_code=status.HTTP_303_SEE_OTHER)
        response.delete_cookie(oidc.STATE_COOKIE, path="/auth/oidc")
        return response
    response = RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(oidc.STATE_COOKIE, path="/auth/oidc")
    _start_session(request, response, user, kind="oidc")
    return response


@router.get("/desktop/claim", include_in_schema=False)
def desktop_claim(request: Request, code: str = "", secret: str = ""):
    """The desktop app's window takes the session its browser sign-in made (handoff.py)."""
    user = handoff.claim(code, secret)
    if user is None:
        return _to_sign_in_page("This sign-in has expired or was already used. Sign in again from the app.")
    response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    _start_session(request, response, user, kind="desktop")
    return response
