"""
What every school connector (Google Classroom, Microsoft Teams) does, and the parts that
are the same for both: signing in and out, keeping the access token fresh, authenticated
requests with clear error messages, and size-limited file downloads.

A connector subclass only describes its provider (URLs, scopes) and maps the provider's
classes, assignments and submissions onto the small types below.
"""
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.models import ConnectorStatus, ExternalAssignment, ExternalClass
from backend.app.services.connectors import http, oauth, token_store

logger = logging.getLogger(__name__)

# Access tokens live in memory only: provider -> (token, expiry on the monotonic clock)
_access_tokens: Dict[str, Tuple[str, float]] = {}
_access_lock = threading.Lock()
# One lock per provider around everything that reads, refreshes or replaces its saved
# sign-in. Microsoft rotates refresh tokens and a token is saved in several pieces, so two
# requests refreshing at once could otherwise leave pieces of two tokens behind.
# Reentrant: a refused refresh disconnects while holding it.
_sign_in_locks: Dict[str, threading.RLock] = {}
_sign_in_locks_guard = threading.Lock()


def _sign_in_lock(provider: str) -> threading.RLock:
    with _sign_in_locks_guard:
        return _sign_in_locks.setdefault(provider, threading.RLock())


class SignInRequired(UserFacingError):
    """Not connected, or the sign-in expired or was withdrawn: the teacher must sign in again."""


class ConnectorAPIError(UserFacingError):
    """The provider refused a request; the message says why, in words a teacher can act on."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


class SkipFile(UserFacingError):
    """An attachment Satyank can't grade (wrong type, too large); reported, not fatal."""


@dataclass
class ExternalFile:
    id: str
    name: str
    info: Dict[str, Any] = field(default_factory=dict)  # provider details needed to download it


@dataclass
class ExternalSubmission:
    submission_id: str
    student_id: str
    student_name: str
    updated_at: Optional[str]
    files: List[ExternalFile]
    # Attachments that are not files (links, forms, videos), by name
    other_attachments: List[str] = field(default_factory=list)


@dataclass
class RosterEntry:
    """A student in a school class, as the provider knows them."""
    external_id: str
    name: str
    email: Optional[str] = None


class BaseConnector:
    provider: str = ""          # "classroom" | "teams"
    name: str = ""              # "Google Classroom"
    vendor: str = ""            # "Google"
    redirect_host: str = "127.0.0.1"
    requires_client_secret: bool = False
    scopes: Tuple[str, ...] = ()

    # ---- Provider description (subclasses) ------------------------------------------

    def authorize_url(self, tenant: Optional[str]) -> str:
        raise NotImplementedError

    def token_url(self, tenant: Optional[str]) -> str:
        raise NotImplementedError

    def extra_auth_params(self) -> Dict[str, str]:
        return {}

    def default_client(self) -> Tuple[str, Optional[str]]:
        """Satyank's own app ID (and secret), from settings."""
        raise NotImplementedError

    def admin_consent_url(self, client_id: str, tenant: Optional[str]) -> Optional[str]:
        return None

    def fetch_account_label(self, access_token: str) -> str:
        """The account a new sign-in belongs to, read with that sign-in's own token."""
        raise NotImplementedError

    def revoke(self, refresh_token: str):
        """Best-effort revocation at the provider when disconnecting."""

    # ---- Classes, assignments, submissions (subclasses) -----------------------------

    def list_classes(self) -> List[ExternalClass]:
        raise NotImplementedError

    def list_assignments(self, class_id: str) -> List[ExternalAssignment]:
        raise NotImplementedError

    def get_assignment(self, class_id: str, assignment_id: str) -> ExternalAssignment:
        raise NotImplementedError

    def list_submissions(self, class_id: str, assignment_id: str) -> List[ExternalSubmission]:
        """Turned-in submissions, with their attachments (not yet downloaded)."""
        raise NotImplementedError

    def list_roster(self, class_id: str) -> List["RosterEntry"]:
        """The class's students (teachers left out), for making Satyank accounts."""
        raise NotImplementedError

    def download_file(self, file: ExternalFile, dest_stem: str, max_bytes: int) -> str:
        """Downloads one attachment to dest_stem + its extension and returns the path, or raises SkipFile."""
        raise NotImplementedError

    def send_grade(self, class_id: str, assignment_id: str, submission_id: str, points: float):
        raise NotImplementedError

    # ---- App configuration ----------------------------------------------------------

    def _school_app_row(self):
        with get_db() as conn:
            return conn.execute(
                "SELECT client_id, tenant FROM connector_apps WHERE provider = ?", (self.provider,)
            ).fetchone()

    def app_config(self) -> Tuple[str, Optional[str], Optional[str], bool]:
        """(client_id, client_secret, tenant, uses_school_app)."""
        row = self._school_app_row()
        if row:
            secret = token_store.load(f"{self.provider}.client_secret") if self.requires_client_secret else None
            return row["client_id"], secret, row["tenant"], True
        client_id, secret = self.default_client()
        return client_id, secret, None, False

    def is_configured(self) -> bool:
        client_id, secret, _, _ = self.app_config()
        return bool(client_id) and (bool(secret) or not self.requires_client_secret)

    def redirect_uri(self) -> str:
        return f"http://{self.redirect_host}:{settings.PORT}/connections/{self.provider}/callback"

    def oauth_app(self) -> oauth.OAuthApp:
        client_id, secret, tenant, _ = self.app_config()
        if not client_id or (self.requires_client_secret and not secret):
            raise UserFacingError(
                f"This copy of Satyank has no {self.vendor} app ID yet. Your school's IT team can add one "
                f"under “Use your school's own app” on the {self.name} page."
            )
        return oauth.OAuthApp(
            provider=self.provider,
            vendor=self.vendor,
            authorize_url=self.authorize_url(tenant),
            token_url=self.token_url(tenant),
            client_id=client_id,
            client_secret=secret,
            scopes=self.scopes,
            redirect_uri=self.redirect_uri(),
            extra_params=self.extra_auth_params(),
        )

    def set_school_app(self, client_id: str, client_secret: Optional[str], tenant: Optional[str]):
        client_id = client_id.strip()
        tenant = (tenant or "").strip() or None
        if self.requires_client_secret and not (client_secret or "").strip():
            raise UserFacingError(f"{self.vendor} needs the client secret together with the client ID.")
        # A sign-in belongs to the app it was made with
        self.disconnect()
        if self.requires_client_secret:
            token_store.save(f"{self.provider}.client_secret", client_secret.strip())
        with get_db() as conn:
            conn.execute("""
                INSERT INTO connector_apps (provider, client_id, tenant, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET client_id = excluded.client_id,
                    tenant = excluded.tenant, updated_at = excluded.updated_at
            """, (self.provider, client_id, tenant, _now()))

    def clear_school_app(self):
        self.disconnect()
        token_store.delete(f"{self.provider}.client_secret")
        with get_db() as conn:
            conn.execute("DELETE FROM connector_apps WHERE provider = ?", (self.provider,))

    # ---- Sign-in state --------------------------------------------------------------

    def _account_row(self):
        with get_db() as conn:
            return conn.execute(
                "SELECT account_label, connected_at FROM connector_accounts WHERE provider = ?", (self.provider,)
            ).fetchone()

    def status(self) -> ConnectorStatus:
        row = self._account_row()
        client_id, _, tenant, school = self.app_config()
        return ConnectorStatus(
            provider=self.provider,
            name=self.name,
            configured=self.is_configured(),
            connected=row is not None,
            account_label=row["account_label"] if row else None,
            connected_at=row["connected_at"] if row else None,
            client_id=client_id or None,
            uses_school_app=school,
            school_client_id=client_id if school else None,
            school_tenant=tenant if school else None,
            redirect_uri=self.redirect_uri(),
            admin_consent_url=self.admin_consent_url(client_id, tenant) if client_id else None,
        )

    def start_sign_in(self) -> str:
        return oauth.authorization_url(self.oauth_app())

    def complete_sign_in(self, code: str, state: Optional[str]) -> str:
        """Finishes the browser sign-in and returns the account it connected."""
        verifier = oauth.take_verifier(self.provider, state)
        app = self.oauth_app()
        try:
            tokens = oauth.exchange_code(app, code, verifier)
        except oauth.OAuthError as e:
            logger.warning(f"{self.provider} code exchange refused: {e}")
            raise UserFacingError(f"{self.vendor} didn't accept the sign-in ({e.error}). Please try again.")
        refresh_token = tokens.get("refresh_token")
        if not refresh_token:
            raise UserFacingError(
                f"{self.vendor} didn't give Satyank lasting access. Please sign in again and allow every permission."
            )
        # The new token is used only once the account it belongs to is saved: if anything
        # below fails, the previous sign-in (or none) stays exactly as it was
        label = self.fetch_account_label(tokens["access_token"])
        with _sign_in_lock(self.provider):
            token_store.save(f"{self.provider}.refresh_token", refresh_token)
            with get_db() as conn:
                conn.execute("""
                    INSERT INTO connector_accounts (provider, account_label, connected_at, scopes) VALUES (?, ?, ?, ?)
                    ON CONFLICT(provider) DO UPDATE SET account_label = excluded.account_label,
                        connected_at = excluded.connected_at, scopes = excluded.scopes
                """, (self.provider, label, _now(), tokens.get("scope")))
            self._remember_access(tokens)
        return label

    def disconnect(self, revoke: bool = True):
        with _sign_in_lock(self.provider):
            refresh_token = token_store.load(f"{self.provider}.refresh_token")
            token_store.delete(f"{self.provider}.refresh_token")
            self._forget_access()
            with get_db() as conn:
                conn.execute("DELETE FROM connector_accounts WHERE provider = ?", (self.provider,))
        if refresh_token and revoke:
            try:
                self.revoke(refresh_token)
            except Exception as e:  # the local sign-in is removed either way
                logger.info(f"{self.provider} token revocation failed: {e!r}")

    # ---- Tokens ---------------------------------------------------------------------

    def _remember_access(self, tokens: dict):
        expires_in = int(tokens.get("expires_in") or 3600)
        with _access_lock:
            _access_tokens[self.provider] = (tokens["access_token"], time.monotonic() + expires_in)

    def _forget_access(self):
        with _access_lock:
            _access_tokens.pop(self.provider, None)

    def _sign_in_again(self) -> SignInRequired:
        return SignInRequired(
            f"Your {self.vendor} sign-in has expired or was withdrawn. "
            f"Sign in again on the Connect your school page."
        )

    def _cached_access(self) -> Optional[str]:
        with _access_lock:
            cached = _access_tokens.get(self.provider)
        if cached and cached[1] - 60 > time.monotonic():
            return cached[0]
        return None

    def access_token(self) -> str:
        token = self._cached_access()
        if token:
            return token
        with _sign_in_lock(self.provider):
            # Another request may have refreshed while this one waited
            token = self._cached_access()
            if token:
                return token
            refresh_token = token_store.load(f"{self.provider}.refresh_token")
            if not refresh_token or self._account_row() is None:
                raise SignInRequired(f"{self.name} isn't connected. Sign in on the Connect your school page first.")
            try:
                tokens = oauth.refresh(self.oauth_app(), refresh_token)
            except oauth.OAuthError as e:
                logger.warning(f"{self.provider} token refresh refused: {e}")
                if e.error in ("invalid_grant", "interaction_required", "consent_required", "invalid_client", "unauthorized_client"):
                    self.disconnect(revoke=False)
                    raise self._sign_in_again()
                raise UserFacingError(f"{self.vendor} sign-in failed ({e.error}). Please try again.")
            if tokens.get("refresh_token") and tokens["refresh_token"] != refresh_token:
                token_store.save(f"{self.provider}.refresh_token", tokens["refresh_token"])  # rotated
            self._remember_access(tokens)
            return tokens["access_token"]

    # ---- Requests -------------------------------------------------------------------

    def _error_message(self, res: httpx.Response) -> str:
        detail = ""
        try:
            err = res.json().get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("code") or "")
            elif err:
                detail = str(err)
        except ValueError:
            pass
        detail = " ".join(detail.split())[:300]
        body = res.text
        if res.status_code == 403 and any(
            marker in body for marker in ("SERVICE_DISABLED", "accessNotConfigured", "has not been used in project")
        ):
            # The app's own cloud project is missing an API: a setup problem, not the school's
            api = "an API Satyank needs"
            for name in ("Google Drive API", "Google Classroom API"):
                if name in body:
                    api = f"the {name}"
            return (f"{api[0].upper()}{api[1:]} is turned off in this app's Google Cloud project. "
                    f"Whoever set up the app ID needs to enable it in the Google Cloud console "
                    f"(APIs & Services → Library), wait a few minutes and try again.")
        if res.status_code == 403:
            hint = (f"{self.vendor} refused access. Your school may need to allow Satyank, "
                    f"or this account may not teach this class.")
        elif res.status_code == 404:
            hint = f"{self.vendor} couldn't find it. It may have been deleted or moved."
        elif res.status_code == 429:
            hint = f"{self.vendor} is limiting requests right now. Wait a minute and try again."
        elif res.status_code >= 500:
            hint = f"{self.vendor} had a problem. Try again in a few minutes."
        else:
            hint = f"{self.vendor} refused the request."
        return f"{hint} ({detail})" if detail else hint

    def request(
        self, method: str, url: str, *, params=None, json=None, token: Optional[str] = None, _retry: bool = True
    ) -> httpx.Response:
        """An authenticated request; `token` uses that access token instead of the saved sign-in."""
        headers = {"Authorization": f"Bearer {token or self.access_token()}", "Accept": "application/json"}
        try:
            with http.client() as c:
                res = c.request(method, url, params=params, json=json, headers=headers)
        except httpx.HTTPError as e:
            logger.warning(f"{self.provider} request failed: {e!r}")
            raise UserFacingError(f"Couldn't reach {self.vendor}. Check the internet connection and try again.")
        if res.status_code == 401:
            if token is not None:
                raise UserFacingError(f"{self.vendor} didn't accept the new sign-in. Please try again.")
            self._forget_access()
            if _retry:
                return self.request(method, url, params=params, json=json, _retry=False)
            raise self._sign_in_again()
        if res.status_code >= 400:
            raise ConnectorAPIError(self._error_message(res), res.status_code)
        return res

    def get_json(self, url: str, params=None, token: Optional[str] = None) -> dict:
        return self.request("GET", url, params=params, token=token).json()

    def download(self, url: str, dest_path: str, max_bytes: int, params=None) -> str:
        """Streams a file to dest_path, refusing anything larger than max_bytes."""
        headers = {"Authorization": f"Bearer {self.access_token()}"}
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        try:
            with http.client() as c, c.stream("GET", url, params=params, headers=headers) as res:
                if res.status_code == 401:
                    self._forget_access()
                    raise self._sign_in_again()
                if res.status_code >= 400:
                    res.read()
                    raise ConnectorAPIError(self._error_message(res), res.status_code)
                written = 0
                with open(dest_path, "wb") as out:
                    for chunk in res.iter_bytes():
                        written += len(chunk)
                        if written > max_bytes:
                            raise SkipFile(
                                f"too large: the files of one import can total at most "
                                f"{settings.BATCH_MAX_UNCOMPRESSED_MB:.0f} MB"
                            )
                        out.write(chunk)
        except httpx.HTTPError as e:
            _remove(dest_path)
            logger.warning(f"{self.provider} download failed: {e!r}")
            raise UserFacingError(f"Couldn't download a file from {self.vendor}. Check the internet connection and try again.")
        except BaseException:
            _remove(dest_path)
            raise
        return dest_path


def _remove(path: str):
    try:
        os.remove(path)
    except OSError:
        pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
