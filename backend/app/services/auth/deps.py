"""
FastAPI dependencies that decide who may call a route.

    require_user   anyone signed in
    require_staff  teachers and admins
    require_manager  who looks after the installation: a School admin, or the owner in
                   Individual mode (User.manages_all)
    require_admin  admins (School only: Individual mode has none)

Each one also runs the CSRF check on unsafe methods, so a router guarded by one of them is
covered for its /api copy and its unprefixed copy alike. The check: the request carries
the header X-Satyank-Request: 1 (a cross-site form can't set headers, and a cross-site
fetch that sets one needs a CORS preflight, which only the dev origins pass), and an
Origin header, when the browser sends one, names this server.

Tests replace these dependencies with app.dependency_overrides (see tests/conftest.py).
"""
from __future__ import annotations

import ipaddress
from typing import Optional
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, status

from backend.app.services.classroom import is_classroom
from backend.app.config import settings

from .accounts import User
from .sessions import COOKIE_NAME, session_user

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_HEADER = "x-satyank-request"
# The Vite dev server (see CORS in main.py)
DEV_ORIGINS = {"http://127.0.0.1:5173", "http://localhost:5173", "http://127.0.0.1:3000", "http://localhost:3000"}


def _loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def client_ip(request: Request) -> str:
    """The caller's address, or "" when it can't be known: behind a proxy on this computer
    that doesn't pass it on, everyone seems to call from here. Limits per address then don't
    apply (they would lock everyone out together); the lockout of each account still does."""
    address = request.client.host if request.client else ""
    if not _loopback(address):
        return address          # uvicorn has already put the proxy's X-Forwarded-For here
    if not settings.TRUST_THIS_COMPUTER:
        return ""
    if settings.BEHIND_PROXY and settings.PUBLIC_BASE_URL:
        host = (request.headers.get("host") or "").lower()
        if host in (urlsplit(settings.PUBLIC_BASE_URL).netloc.lower(), urlsplit(settings.PUBLIC_BASE_URL).hostname):
            return ""
    return address


def is_loopback_client(request: Request) -> bool:
    """Whether the request surely comes from this computer."""
    return _loopback(client_ip(request))


def _origin_allowed(request: Request, origin: str) -> bool:
    if origin in DEV_ORIGINS:
        return True
    parts = urlsplit(origin)
    if not parts.scheme or not parts.netloc:
        return False  # "null" (sandboxed frames, file pages) and anything malformed
    if parts.netloc.lower() == (request.headers.get("host") or "").lower():
        return True
    public = urlsplit(settings.PUBLIC_BASE_URL) if settings.PUBLIC_BASE_URL else None
    return bool(public and public.scheme == parts.scheme and public.netloc.lower() == parts.netloc.lower())


def check_csrf(request: Request) -> None:
    if request.method in SAFE_METHODS:
        return
    if request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is missing Satyank's request header. "
                                                       "Reload the page and try again.")
    origin = request.headers.get("origin")
    if origin and not _origin_allowed(request, origin):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Requests from other websites are refused.")


def optional_user(request: Request) -> Optional[User]:
    """The signed-in user, or None (read once per request)."""
    if not hasattr(request.state, "user"):
        found = session_user(request.cookies.get(COOKIE_NAME))
        if found and found[0].role != "student" and is_classroom(request):
            found = None    # the classroom network serves students only
        request.state.user, request.state.session_id = (found if found else (None, None))
    return request.state.user


def require_user(request: Request, user: Optional[User] = Depends(optional_user)) -> User:
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in to continue.")
    check_csrf(request)
    return user


def require_staff(user: User = Depends(require_user)) -> User:
    if not user.is_staff:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only teachers can do this.")
    return user


def require_student(user: User = Depends(require_user)) -> User:
    if user.role != "student":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This page is for students.")
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an admin can do this.")
    return user


def require_manager(user: User = Depends(require_user)) -> User:
    if not user.manages_all:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an admin can do this."
                            if settings.SATYANK_MODE == "enterprise"
                            else "Only the teacher whose computer runs Satyank can do this.")
    return user


# ─── Ownership ────────────────────────────────────────────────────────────────

def owner_filter(user: User, column: str = "owner_id") -> tuple[str, list]:
    """SQL condition limiting rows to what `user` may see: whoever manages the installation everything, other teachers their
    own rows plus rows made before accounts existed (owner NULL)."""
    if user.manages_all:
        return "1=1", []
    return f"({column} = ? OR {column} IS NULL)", [user.id]


def may_change(user: User, owner_id: Optional[str]) -> bool:
    return user.manages_all or owner_id is None or owner_id == user.id
