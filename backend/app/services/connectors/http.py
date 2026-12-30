"""
HTTP client for the school connectors.

Every request to Google or Microsoft goes through `client()`, so tests can swap the
network for an httpx.MockTransport with `set_transport` (tests/conftest.py refuses all
connector traffic by default).
"""
from typing import Optional

import httpx

from backend.app.config import settings

_transport: Optional[httpx.BaseTransport] = None


def set_transport(transport: Optional[httpx.BaseTransport]):
    global _transport
    _transport = transport


def client() -> httpx.Client:
    return httpx.Client(
        timeout=settings.CONNECTOR_TIMEOUT_SECONDS,
        transport=_transport,
        # Drive and SharePoint answer downloads with a redirect to a signed URL. httpx drops
        # the Authorization header when a redirect leaves the original host.
        follow_redirects=True,
        headers={"User-Agent": "Satyank"},
    )
