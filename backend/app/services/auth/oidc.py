"""
Organization sign-in with Google or Microsoft (OpenID Connect), Enterprise mode only.

Authorization code flow with PKCE and a nonce. The pending sign-in is kept in the database
under the SHA-256 of its `state`, and the state is also put in a short-lived cookie on the
browser that started it: the callback must bring back both, so a sign-in started on
someone else's browser can't be finished on yours (login CSRF). Each state works once,
for 10 minutes.

The ID token is verified against the provider's published keys: signature (RS256),
issuer, audience, expiry and nonce. Then:

- Google: the address must be verified and belong to GOOGLE_SIGNIN_DOMAIN (the `hd`
  claim, which Google sets only for Workspace accounts of that domain).
- Microsoft: discovery is per tenant, so the issuer check pins the organization's tenant;
  accounts in a tenant are managed by its admins, so their sign-in name is trusted.

Only people Satyank knows sign in: an account already linked to this identity, or one
whose email matches (it is then linked). An unknown address in SIGNIN_AUTO_STUDENT_DOMAIN
gets a student account; anyone else is refused.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

import httpx
import jwt

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.services.auth import accounts
from backend.app.services.auth.accounts import USERNAME, User

logger = logging.getLogger(__name__)

STATE_SECONDS = 600
STATE_COOKIE = "satyank_oidc"
METADATA_TTL = 3600
CLOCK_SKEW = 60


class OidcRefused(UserFacingError):
    """Sign-in didn't work; the message says why in words the person can act on."""


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    discovery_url: str
    client_id: str
    client_secret: str
    extra_params: Dict[str, str] = field(default_factory=dict)


def _configured() -> List[Provider]:
    out = []
    if settings.GOOGLE_SIGNIN_CLIENT_ID and settings.GOOGLE_SIGNIN_CLIENT_SECRET and settings.GOOGLE_SIGNIN_DOMAIN:
        out.append(Provider("google", "Google", "https://accounts.google.com/.well-known/openid-configuration",
                            settings.GOOGLE_SIGNIN_CLIENT_ID, settings.GOOGLE_SIGNIN_CLIENT_SECRET,
                            {"hd": settings.GOOGLE_SIGNIN_DOMAIN.strip().lower(), "prompt": "select_account"}))
    if (settings.MICROSOFT_SIGNIN_CLIENT_ID and settings.MICROSOFT_SIGNIN_CLIENT_SECRET
            and settings.MICROSOFT_SIGNIN_TENANT):
        tenant = quote(settings.MICROSOFT_SIGNIN_TENANT.strip(), safe="")
        out.append(Provider("microsoft", "Microsoft",
                            f"https://login.microsoftonline.com/{tenant}/v2.0/.well-known/openid-configuration",
                            settings.MICROSOFT_SIGNIN_CLIENT_ID, settings.MICROSOFT_SIGNIN_CLIENT_SECRET,
                            {"prompt": "select_account"}))
    return out


def enabled() -> bool:
    return settings.SATYANK_MODE == "enterprise" and bool(settings.PUBLIC_BASE_URL.strip())


def providers() -> List[Provider]:
    """The organization sign-ins this server offers (none outside Enterprise mode)."""
    return _configured() if enabled() else []


def get_provider(provider_id: str) -> Provider:
    for p in providers():
        if p.id == provider_id:
            return p
    raise LookupError(provider_id)


def redirect_uri(provider_id: str) -> str:
    return f"{settings.PUBLIC_BASE_URL.strip().rstrip('/')}/auth/oidc/{provider_id}/callback"


# ─── The provider's endpoints and keys ───────────────────────────────────────

_metadata: Dict[str, Tuple[float, dict]] = {}
_jwks: Dict[str, Tuple[float, dict]] = {}
_cache_lock = threading.Lock()


def _get_json(url: str) -> dict:
    from backend.app.services.connectors import http

    try:
        with http.client() as c:
            res = c.get(url, headers={"Accept": "application/json"})
        res.raise_for_status()
        return res.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Organization sign-in: couldn't read %s: %s", url, exc)
        raise OidcRefused("Couldn't reach the sign-in service. Try again in a minute.") from exc


def _post_form(url: str, data: Dict[str, str]) -> dict:
    from backend.app.services.connectors import http

    try:
        with http.client() as c:
            res = c.post(url, data=data, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise OidcRefused("Couldn't reach the sign-in service. Try again in a minute.") from exc
    try:
        body = res.json()
    except ValueError:
        body = {}
    if res.status_code != 200 or "id_token" not in body:
        logger.warning("Organization sign-in: the token request failed (%s %s)", res.status_code, body.get("error"))
        raise OidcRefused("The sign-in service refused the sign-in. Try again, or ask an admin to check the setup.")
    return body


def _cached(cache: Dict[str, Tuple[float, dict]], url: str, force: bool = False) -> dict:
    now = time.monotonic()
    with _cache_lock:
        hit = cache.get(url)
        if hit and not force and now - hit[0] < METADATA_TTL:
            return hit[1]
    data = _get_json(url)
    with _cache_lock:
        cache[url] = (now, data)
    return data


def metadata(p: Provider) -> dict:
    data = _cached(_metadata, p.discovery_url)
    for key in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not isinstance(data.get(key), str) or not data[key].startswith("https://"):
            raise OidcRefused("The sign-in service's setup couldn't be read. Try again later.")
    return data


def _signing_key(p: Provider, token: str):
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except jwt.PyJWTError as exc:
        raise OidcRefused("The sign-in answer was damaged. Try again.") from exc
    uri = metadata(p)["jwks_uri"]
    for force in (False, True):  # keys rotate: an unknown key id fetches them once more
        keys = jwt.PyJWKSet.from_dict(_cached(_jwks, uri, force=force))
        for key in keys.keys:
            if key.key_id == kid:
                return key
    raise OidcRefused("The sign-in answer was signed with an unknown key. Try again.")


def clear_caches() -> None:
    with _cache_lock:
        _metadata.clear()
        _jwks.clear()


# ─── Starting and finishing a sign-in ─────────────────────────────────────────

def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def safe_next(value: Optional[str]) -> str:
    """Only a path on this server: never an open redirect."""
    value = value or "/"
    if not value.startswith("/") or value.startswith("//") or "\\" in value or len(value) > 500:
        return "/"
    return value


HANDOFF_HASH = re.compile(r"^[0-9a-f]{64}$")


def start(provider_id: str, next_path: str = "/", handoff_hash: Optional[str] = None,
          handoff_port: Optional[int] = None) -> Tuple[str, str]:
    """(the provider's sign-in URL, the state to put in the browser's cookie). With a handoff
    (the desktop app's secret's SHA-256 and its loopback port), the session goes to the app."""
    if (handoff_hash is None) != (handoff_port is None):
        raise OidcRefused("This sign-in from the Satyank app is incomplete. Start it again from the app.")
    if handoff_hash is not None and (not HANDOFF_HASH.match(handoff_hash) or not 1024 <= int(handoff_port) <= 65535):
        raise OidcRefused("This sign-in from the Satyank app is malformed. Start it again from the app.")
    p = get_provider(provider_id)
    meta = metadata(p)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    nonce = secrets.token_urlsafe(24)
    now = _now()
    with get_db() as conn:
        conn.execute("DELETE FROM oidc_states WHERE created_at < ?", ((now - timedelta(seconds=STATE_SECONDS)).isoformat(),))
        conn.execute("INSERT INTO oidc_states (state_hash, provider, verifier, nonce, next, created_at, "
                     "handoff_hash, handoff_port) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (_sha256(state), p.id, verifier, nonce, safe_next(next_path), now.isoformat(),
                      handoff_hash, int(handoff_port) if handoff_port is not None else None))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    params = {
        "response_type": "code", "client_id": p.client_id, "redirect_uri": redirect_uri(p.id),
        "scope": "openid email profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256", **p.extra_params,
    }
    return f"{meta['authorization_endpoint']}?{urlencode(params)}", state


def _take_state(provider_id: str, state: Optional[str], cookie_state: Optional[str]) -> dict:
    expired = OidcRefused("This sign-in took too long or was already used. Start again from the sign-in page.")
    if not state or not cookie_state or not secrets.compare_digest(state, cookie_state):
        raise OidcRefused("This sign-in wasn't started in this browser. Start again from the sign-in page.")
    with get_db() as conn:
        row = conn.execute("DELETE FROM oidc_states WHERE state_hash = ? RETURNING *", (_sha256(state),)).fetchone()
    if row is None or row["provider"] != provider_id:
        raise expired
    if datetime.fromisoformat(row["created_at"]) < _now() - timedelta(seconds=STATE_SECONDS):
        raise expired
    return dict(row)


def discard_state(state: Optional[str]) -> None:
    if state:
        with get_db() as conn:
            conn.execute("DELETE FROM oidc_states WHERE state_hash = ?", (_sha256(state),))


def verify_id_token(p: Provider, token: str, nonce: str) -> Dict[str, Any]:
    meta = metadata(p)
    key = _signing_key(p, token)
    issuers = [meta["issuer"]]
    if p.id == "google":
        issuers.append("accounts.google.com")   # Google documents both forms
    try:
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=p.client_id, issuer=issuers,
                            leeway=CLOCK_SKEW, options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    except jwt.ExpiredSignatureError as exc:
        raise OidcRefused("The sign-in expired. Try again.") from exc
    except jwt.PyJWTError as exc:
        logger.warning("Organization sign-in: ID token refused: %s", exc)
        raise OidcRefused("The sign-in answer couldn't be verified. Try again.") from exc
    if not secrets.compare_digest(str(claims.get("nonce") or ""), nonce):
        raise OidcRefused("The sign-in answer doesn't belong to this sign-in. Start again.")
    return claims


def _email_from(p: Provider, claims: Dict[str, Any]) -> str:
    if p.id == "google":
        domain = settings.GOOGLE_SIGNIN_DOMAIN.strip().lower()
        email = str(claims.get("email") or "").strip()
        if claims.get("email_verified") is not True or not email:
            raise OidcRefused("Google hasn't verified this account's email address.")
        if str(claims.get("hd") or "").lower() != domain or not email.lower().endswith("@" + domain):
            raise OidcRefused(f"Sign in with your {domain} account.")
        return email
    email = str(claims.get("email") or claims.get("preferred_username") or "").strip()
    if "@" not in email:
        raise OidcRefused("This Microsoft account has no email address. Ask an admin to add one.")
    return email


def _username_from_email(email: str) -> str:
    local = re.sub(r"[^A-Za-z0-9._-]+", ".", email.split("@")[0]).strip("._-")[:50] or "student"
    if len(local) < 2:
        local = f"student-{local}"
    name, n = local, 2
    while accounts.find_user(name):
        name = f"{local}-{n}"
        n += 1
    return name if USERNAME.match(name) else f"student-{uuid.uuid4().hex[:8]}"


def resolve_user(p: Provider, claims: Dict[str, Any], email: str, ip: str = "") -> User:
    subject = str(claims["sub"])
    with get_db() as conn:
        row = conn.execute("SELECT user_id FROM user_identities WHERE provider = ? AND subject = ?",
                           (p.id, subject)).fetchone()
        if row is None:
            match = conn.execute("SELECT id FROM users WHERE email = ? COLLATE NOCASE", (email,)).fetchone()
            user_id = match["id"] if match else None
        else:
            user_id = row["user_id"]
    user = accounts.get_user(user_id) if user_id else None
    if user is None:
        auto = settings.SIGNIN_AUTO_STUDENT_DOMAIN.strip().lower().lstrip("@")
        if not auto or not email.lower().endswith("@" + auto):
            accounts.audit("oidc_unknown", username=email[:64], ip=ip, detail=p.id)
            raise OidcRefused(f"{email} has no Satyank account yet. Ask your teacher to add you to a class "
                              "with this address.")
        name = str(claims.get("name") or "").strip()[:120] or email.split("@")[0]
        user = accounts.create_user(_username_from_email(email), name, "student", email=email)
        accounts.audit("oidc_student_created", user, ip=ip, detail=p.id)
    if user.disabled:
        raise OidcRefused("This account is turned off. Ask an admin.")
    with get_db() as conn:
        linked = conn.execute("SELECT user_id FROM user_identities WHERE provider = ? AND subject = ?",
                              (p.id, subject)).fetchone()
        if linked is None:
            # One identity per provider per account: a second one for the same account is refused
            other = conn.execute("SELECT 1 FROM user_identities WHERE provider = ? AND user_id = ?",
                                 (p.id, user.id)).fetchone()
            if other:
                raise OidcRefused(f"Another {p.name} account is already linked to {user.username}. Ask an admin.")
            conn.execute("INSERT INTO user_identities (provider, subject, user_id, email, created_at) VALUES (?, ?, ?, ?, ?)",
                         (p.id, subject, user.id, email, _now().isoformat()))
            accounts.audit("oidc_linked", user, ip=ip, detail=p.id, conn=conn)
    return user


def finish(provider_id: str, code: Optional[str], state: Optional[str], cookie_state: Optional[str],
           ip: str = "") -> Tuple[User, str, Optional[Tuple[str, int]]]:
    """(the signed-in user, the path to go to, the desktop app's (handoff hash, port) or None)."""
    p = get_provider(provider_id)
    pending = _take_state(provider_id, state, cookie_state)
    if not code:
        raise OidcRefused("The sign-in was cancelled.")
    tokens = _post_form(metadata(p)["token_endpoint"], {
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(p.id),
        "client_id": p.client_id, "client_secret": p.client_secret, "code_verifier": pending["verifier"],
    })
    claims = verify_id_token(p, tokens["id_token"], pending["nonce"])
    email = _email_from(p, claims)
    user = resolve_user(p, claims, email, ip)
    accounts.mark_signed_in(user, ip, f"{p.name} sign-in")
    handoff = (pending["handoff_hash"], pending["handoff_port"]) if pending.get("handoff_hash") else None
    return user, pending["next"], handoff


def public_list() -> List[Dict[str, str]]:
    return [{"id": p.id, "name": p.name, "start_url": f"/auth/oidc/{p.id}/start"} for p in providers()]


def describe() -> Dict[str, Any]:
    """For admins: what is set up, without secrets."""
    return {"enabled": enabled(), "mode": settings.SATYANK_MODE, "public_base_url": settings.PUBLIC_BASE_URL,
            "providers": [{"id": p.id, "name": p.name, "redirect_uri": redirect_uri(p.id)} for p in _configured()],
            "auto_student_domain": settings.SIGNIN_AUTO_STUDENT_DOMAIN or None}
