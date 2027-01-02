"""A student's app joining a classroom: a small relay between the window and the teacher's computer.

The teacher's computer makes its own certificate, which no browser trusts, and the web view
can only be told to ignore every certificate error. So the window opens this relay on the
loopback address instead, and the relay talks HTTPS to the teacher's computer, trusting only
the certificate whose key gives the classroom code (see classroom_code.py).

Needs only uvicorn, httpx and cryptography: a student's computer runs no backend.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import ssl
import threading
import time
from typing import Optional, Tuple
from urllib.parse import urlsplit

import httpx
import uvicorn

from backend import classroom_code

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 6.0
# Long enough for a run of a student's program to be judged
REPLY_TIMEOUT_S = 180.0
UNREACHABLE = ("Can't reach your teacher's computer. Check that you're on the same network and that your "
               "teacher is hosting the class.")
# Headers about one connection only (RFC 9110), plus the ones the relay sets itself
_HOP = {b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization", b"proxy-connection", b"te",
        b"trailer", b"transfer-encoding", b"upgrade"}
_NOT_SENT = _HOP | {b"host", b"origin", b"referer", classroom_code.HEADER.encode()}
_NOT_RETURNED = _HOP | {b"strict-transport-security", b"location", b"set-cookie"}
_SECURE = re.compile(rb";\s*secure(?=;|$)", re.I)


class ClassroomUnreachable(ValueError):
    """Nobody answers at that address."""


def normalize_address(text: str) -> str:
    """host:port from what a person typed; ValueError says what is wrong."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Type the address your teacher shows.")
    wrong = ValueError("That isn't a classroom address. It looks like 192.168.1.20.")
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    try:
        host, port = parts.hostname, parts.port
    except ValueError:
        raise wrong from None
    if parts.scheme not in ("http", "https") or parts.username or not host or not re.fullmatch(r"[a-z0-9.-]+", host):
        raise wrong
    return f"{host}:{port or classroom_code.DEFAULT_PORT}"


def _split(address: str):
    host, _, port = address.rpartition(":")
    return host, int(port)


def _trust_only(pem: str) -> ssl.SSLContext:
    """A context that accepts this one certificate and no other. The name in it isn't
    compared: the key is what the code vouches for, and addresses change."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cadata=pem)
    return context


def _is_school(host: str, port: int) -> bool:
    """Whether a School server answers there (only to word the message better)."""
    try:
        with httpx.Client(verify=False, trust_env=False, timeout=CONNECT_TIMEOUT_S) as client:  # noqa: S501
            return client.get(f"https://{host}:{port}/api/auth/state").json().get("mode") == "enterprise"
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def verify(address: str, code: str) -> Tuple[ssl.SSLContext, str]:
    """Checks that the computer at `address` is the one the code belongs to and that it is
    hosting a class. Returns the context to talk to it with, and the teacher's name;
    ValueError says why not."""
    host, port = _split(address)
    try:
        # Not trusted yet: read it, compare its key with the code, then accept only this one
        pem = ssl.get_server_certificate((host, port), timeout=CONNECT_TIMEOUT_S)
    except (OSError, ValueError) as e:
        logger.info("No classroom at %s: %s", address, e)
        raise ClassroomUnreachable(UNREACHABLE) from None
    if not classroom_code.matches(pem, code):
        if _is_school(host, port):
            raise ValueError("That is a school's Satyank, not a classroom. Go back and choose School.")
        raise ValueError("The code doesn't match the computer at that address. Check both with your teacher.")
    context = _trust_only(pem)
    try:
        with httpx.Client(verify=context, trust_env=False, timeout=CONNECT_TIMEOUT_S) as client:
            state = client.get(f"https://{address}/api/auth/state").json()
    except httpx.HTTPError:
        raise ClassroomUnreachable(UNREACHABLE) from None
    except ValueError:
        state = None
    if not isinstance(state, dict) or state.get("listener") != "classroom":
        raise ValueError("That computer isn't hosting a Satyank classroom.")
    return context, str(state.get("name") or "")[:80]


class Relay:
    """Serves http://127.0.0.1:<port>/ and passes every request to the teacher's computer."""

    def __init__(self, address: str, code: str):
        self.address, self.code = address, code
        self._context, self.name = verify(address, code)
        self._client: Optional[httpx.AsyncClient] = None
        self._renewing: Optional[asyncio.Lock] = None
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None
        self.host = ""

    @property
    def url(self) -> str:
        return f"http://{self.host}"

    def start(self) -> str:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        self.host = f"127.0.0.1:{sock.getsockname()[1]}"
        self._server = uvicorn.Server(uvicorn.Config(self, lifespan="off", log_level="warning", access_log=False,
                                                     proxy_headers=False, server_header=False, date_header=False))
        self._thread = threading.Thread(target=self._server.run, kwargs={"sockets": [sock]}, name="classroom-relay",
                                        daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() > deadline:
                raise ValueError("Satyank couldn't open the classroom on this computer. Close it and try again.")
            time.sleep(0.02)
        return self.url

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
            self._server.force_exit = True
            self._thread.join(timeout=5)

    # ── The relay itself (ASGI) ──────────────────────────────────────────────

    def _new_client(self) -> httpx.AsyncClient:
        # trust_env: a proxy set on this computer must not see or break local traffic
        return httpx.AsyncClient(
            base_url=f"https://{self.address}", verify=self._context, trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(REPLY_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
            # No idle connections: after the teacher stops and hosts again, a kept one is dead, and
            # repeating a request that failed on it could submit a student's work twice
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=0))

    async def _renew(self, failed: httpx.AsyncClient) -> None:
        """The certificate changed (the teacher's computer has a new address or renewed it):
        check the new one against the code, the same way as when joining."""
        if self._renewing is None:
            self._renewing = asyncio.Lock()
        async with self._renewing:
            if self._client is failed:
                self._context, _ = await asyncio.to_thread(verify, self.address, self.code)
                self._client = self._new_client()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        headers = scope["headers"]
        first = {k: v for k, v in reversed(headers)}
        own = self.host.encode()
        # Only the app's own window: not another name for this computer, and not another website
        if first.get(b"host") != own or first.get(b"sec-fetch-site") == b"cross-site" or (
                b"origin" in first and first[b"origin"] != b"http://" + own):
            return await self._reply(send, 403, {"detail": "Open your classroom in the Satyank app."})
        if self._client is None:
            self._client = self._new_client()
        sent = [(k, v) for k, v in headers if k not in _NOT_SENT]
        sent.append((b"host", self.address.encode()))
        if scope["path"] == "/api/join" or scope["path"].startswith("/api/join/"):
            sent.append((classroom_code.HEADER.encode(), self.code.encode()))
        if b"origin" in first:
            sent.append((b"origin", f"https://{self.address}".encode()))
        has_body = first.get(b"content-length", b"0") != b"0" or b"transfer-encoding" in first

        async def body():
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    raise httpx.WriteError("The window closed the request")
                if message.get("body"):
                    yield message["body"]
                if not message.get("more_body"):
                    return

        target = scope["raw_path"] + (b"?" + scope["query_string"] if scope["query_string"] else b"")
        reply, started = None, False
        try:
            for attempt in (1, 2):
                client = self._client
                request = client.build_request(scope["method"], httpx.URL(f"https://{self.address}", raw_path=target),
                                               headers=sent, content=body() if has_body else None)
                try:
                    reply = await client.send(request, stream=True)
                    break
                except httpx.ConnectError as e:
                    # Raised before any of the body is read, so the request can be repeated
                    if attempt == 2 or "CERTIFICATE_VERIFY_FAILED" not in str(e):
                        raise
                    await self._renew(client)
            out = [(k, v) for k, v in reply.headers.raw if k.lower() not in _NOT_RETURNED]
            for k, v in reply.headers.raw:
                if k.lower() == b"set-cookie":      # the window's side is plain HTTP on the loopback address
                    out.append((b"set-cookie", _SECURE.sub(b"", v)))
                elif k.lower() == b"location":
                    there = f"https://{self.address}".encode()
                    out.append((b"location", v[len(there):] or b"/" if v.startswith(there) else v))
            await send({"type": "http.response.start", "status": reply.status_code, "headers": out})
            started = True
            async for chunk in reply.aiter_raw():
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b""})
        except (httpx.HTTPError, ValueError) as e:
            logger.info("%s %s didn't reach the classroom: %r", scope["method"], scope["path"], e)
            if started:
                raise       # uvicorn closes the connection, so the page sees a failed request
            detail = str(e) if isinstance(e, ValueError) else UNREACHABLE
            if b"text/html" in first.get(b"accept", b"") and scope["method"] == "GET":
                return await self._reply(send, 503, page=detail)
            await self._reply(send, 503, {"detail": detail})
        finally:
            if reply is not None:
                await reply.aclose()

    @staticmethod
    async def _reply(send, status: int, data: Optional[dict] = None, page: str = "") -> None:
        if data is not None:
            kind, body = b"application/json", json.dumps(data).encode()
        else:
            kind = b"text/html; charset=utf-8"
            body = ("<!doctype html><html lang=en><meta charset=utf-8><title>Satyank</title><style>:root{color-scheme:"
                    "light dark}body{font:15px/1.5 'Segoe UI',system-ui,sans-serif;max-width:30em;margin:22vh auto;"
                    "padding:0 24px}h1{font-size:20px}</style><h1>Can't reach your classroom</h1><p>" + page +
                    "</p><p><a href=\"/\">Try again</a></p></html>").encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", kind), (b"content-length", str(len(body)).encode()), (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
            (b"content-security-policy", b"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")]})
        await send({"type": "http.response.body", "body": body})
