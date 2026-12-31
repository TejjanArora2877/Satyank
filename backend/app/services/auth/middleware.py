"""
ASGI middleware for every response.

HostGuardMiddleware   refuses requests whose Host isn't this server's, so a web page can't
                      reach the loopback API through DNS rebinding.
SecurityHeadersMiddleware  nosniff, no framing, a same-origin referrer, and on HTML pages a
                      Content-Security-Policy that allows only Satyank's own scripts (plus
                      the hash of the theme script inlined in index.html).
"""
from __future__ import annotations

import base64
import hashlib
import re
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional, Set
from urllib.parse import urlsplit

from backend.app.config import settings
from backend.app.services.classroom import CLASSROOM, LISTENER_KEY

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}
# Pages that carry their own inline script or style (API docs, the school sign-in callback)
WEB_FRAME_PATH = "/web/frame.html"
_NO_CSP = re.compile(r"^(/api)?/(docs|redoc)(/|$)|^(/api)?/connections/[^/]+/callback$")


def _host_name(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):  # [::1]:8000
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def allowed_hosts() -> Set[str]:
    hosts = set(LOOPBACK_NAMES) | {h.strip().lower() for h in settings.ALLOWED_HOSTS if h.strip()}
    if settings.PUBLIC_BASE_URL:
        name = urlsplit(settings.PUBLIC_BASE_URL).hostname
        if name:
            hosts.add(name.lower())
    return hosts


class HostGuardMiddleware:
    def __init__(self, app, extra_hosts: Optional[Iterable[str]] = None):
        self.app = app
        self.extra_hosts = {h.lower() for h in (extra_hosts or ())}

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or scope.get(LISTENER_KEY) == CLASSROOM:
            # The classroom listener checks its own addresses (services/classroom.py)
            return await self.app(scope, receive, send)
        host = ""
        for name, value in scope.get("headers") or ():
            if name == b"host":
                host = value.decode("latin-1")
                break
        allowed = allowed_hosts() | self.extra_hosts
        if "*" in allowed or _host_name(host) in allowed:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        body = b'{"detail":"This address isn\'t one Satyank answers to. Add it to ALLOWED_HOSTS."}'
        await send({"type": "http.response.start", "status": 400,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


@lru_cache(maxsize=4)
def _inline_script_hashes(index_html: str) -> tuple:
    path = Path(index_html)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ()
    hashes = []
    for match in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", text, re.S | re.I):
        digest = hashlib.sha256(match.group(1).encode("utf-8")).digest()
        hashes.append("'sha256-" + base64.b64encode(digest).decode() + "'")
    return tuple(hashes)


def content_security_policy(index_html: Path) -> str:
    scripts = " ".join(("'self'",) + _inline_script_hashes(str(index_html)))
    return "; ".join([
        "default-src 'self'",
        f"script-src {scripts}",
        # React and KaTeX set style attributes
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "frame-src 'self' blob:",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


class SecurityHeadersMiddleware:
    def __init__(self, app, index_html: Path, https: bool = False):
        self.app = app
        self.index_html = index_html
        self.https = https

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path") or "/"

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                present = {k.lower() for k, _ in headers}
                extra = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"same-origin"),
                    (b"x-frame-options", b"DENY"),
                    (b"cross-origin-opener-policy", b"same-origin"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
                ]
                content_type = next((v for k, v in headers if k.lower() == b"content-type"), b"")
                if path == WEB_FRAME_PATH:
                    # The web problems' frame: framed by Satyank's own pages, with its own policy
                    # (the page's own scripts, no network); see services/coding/web.py
                    from backend.app.services.coding.web import FRAME_CSP
                    extra = [(b"x-frame-options", b"SAMEORIGIN") if k == b"x-frame-options" else (k, v)
                             for k, v in extra]
                    extra.append((b"content-security-policy", FRAME_CSP.encode()))
                elif content_type.startswith(b"text/html") and not _NO_CSP.match(path):
                    extra.append((b"content-security-policy",
                                  content_security_policy(self.index_html).encode()))
                if self.https:
                    extra.append((b"strict-transport-security", b"max-age=31536000"))
                headers += [(k, v) for k, v in extra if k not in present]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
