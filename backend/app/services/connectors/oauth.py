"""
OAuth 2.0 authorization-code sign-in with PKCE (RFC 7636) for an installed app.

The browser is sent to the provider with a one-time `state` and a code challenge; the
provider redirects back to Satyank's own loopback address (http://127.0.0.1:<port>/...),
where the code is exchanged together with the matching verifier. Pending sign-ins are
kept in memory for 10 minutes and each state can be used once.
"""
import base64
import hashlib
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple
from urllib.parse import urlencode

import httpx

from backend.app.errors import UserFacingError
from backend.app.services.connectors import http

STATE_TTL_SECONDS = 600

_pending: Dict[str, Tuple[str, str, float]] = {}  # state -> (provider, verifier, created)
_lock = threading.Lock()


@dataclass(frozen=True)
class OAuthApp:
    provider: str
    vendor: str  # "Google" / "Microsoft", for messages
    authorize_url: str
    token_url: str
    client_id: str
    client_secret: Optional[str]
    scopes: Tuple[str, ...]
    redirect_uri: str
    extra_params: Dict[str, str] = field(default_factory=dict)


class OAuthError(Exception):
    """The token endpoint refused a request (error code and description from the provider)."""

    def __init__(self, error: str, description: str = ""):
        super().__init__(f"{error}: {description}")
        self.error = error
        self.description = description


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _purge_expired(now: float):
    for state in [s for s, (_, _, t) in _pending.items() if now - t > STATE_TTL_SECONDS]:
        del _pending[state]


def authorization_url(app: OAuthApp) -> str:
    verifier = secrets.token_urlsafe(64)  # 86 characters (PKCE allows 43-128)
    state = secrets.token_urlsafe(24)
    now = time.monotonic()
    with _lock:
        _purge_expired(now)
        _pending[state] = (app.provider, verifier, now)
    params = {
        "response_type": "code",
        "client_id": app.client_id,
        "redirect_uri": app.redirect_uri,
        "scope": " ".join(app.scopes),
        "state": state,
        "code_challenge": _challenge(verifier),
        "code_challenge_method": "S256",
        **app.extra_params,
    }
    return f"{app.authorize_url}?{urlencode(params)}"


def take_verifier(provider: str, state: Optional[str]) -> str:
    """The verifier of a pending sign-in; each state works once, for its own provider only."""
    with _lock:
        entry = _pending.pop(state, None) if state else None
    if entry is None or entry[0] != provider or time.monotonic() - entry[2] > STATE_TTL_SECONDS:
        raise UserFacingError(
            "This sign-in link has expired or was already used. "
            "Go back to Satyank and click Sign in again."
        )
    return entry[1]


def clear_pending():
    with _lock:
        _pending.clear()


def _token_request(app: OAuthApp, data: Dict[str, str]) -> dict:
    data = {**data, "client_id": app.client_id}
    if app.client_secret:
        data["client_secret"] = app.client_secret
    try:
        with http.client() as c:
            res = c.post(app.token_url, data=data, headers={"Accept": "application/json"})
    except httpx.HTTPError:
        raise UserFacingError(f"Couldn't reach {app.vendor}. Check the internet connection and try again.")
    try:
        body = res.json()
    except ValueError:
        body = {}
    if res.status_code != 200 or "access_token" not in body:
        raise OAuthError(str(body.get("error") or res.status_code), str(body.get("error_description") or ""))
    return body


def exchange_code(app: OAuthApp, code: str, verifier: str) -> dict:
    return _token_request(app, {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": app.redirect_uri,
        "code_verifier": verifier,
    })


def refresh(app: OAuthApp, refresh_token: str) -> dict:
    return _token_request(app, {"grant_type": "refresh_token", "refresh_token": refresh_token})
