"""Satyank as an organization's server (Enterprise mode): headless, every device a client.

    python -m backend.server            # check the settings, then serve
    python -m backend.server --check    # only check the settings

The server does all the processing: judging code, the written-grading models, PDF
extraction and the language model (Ollama here, or OLLAMA_BASE_URL on another machine of
the organization). It refuses to start with settings that would be unsafe on a network:
see check() and docs/enterprise.md. It always runs as one process: the judge queue, timed
tests and grading batches live in it, and SQLite has one writer.
"""
from __future__ import annotations

import argparse
import ipaddress
import logging
import os
import sys
from typing import List, Tuple
from urllib.parse import urlsplit

from backend.app.config import settings

logger = logging.getLogger("satyank.server")


def _is_loopback(host: str) -> bool:
    if host in ("localhost", ""):
        return host == "localhost"
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check() -> Tuple[List[str], List[str]]:
    """(problems that stop the server, warnings)."""
    problems: List[str] = []
    warnings: List[str] = []
    if settings.SATYANK_MODE != "enterprise":
        problems.append("Set SATYANK_MODE=enterprise. (Individual mode is the desktop app: python -m backend.desktop.)")
    public = urlsplit(settings.PUBLIC_BASE_URL) if settings.PUBLIC_BASE_URL else None
    if not public or not public.scheme or not public.hostname:
        problems.append("Set PUBLIC_BASE_URL to the address people use, e.g. https://satyank.example.edu.")
    elif public.scheme != "https" and not settings.ALLOW_INSECURE_HTTP:
        problems.append("PUBLIC_BASE_URL must start with https://. Passwords and student work cross the network; "
                        "set ALLOW_INSECURE_HTTP=true only for a test on a network you trust.")
    elif public.path not in ("", "/"):
        problems.append("PUBLIC_BASE_URL must be the server's root (no path): Satyank isn't served under a folder.")

    has_cert = bool(settings.TLS_CERT_FILE and settings.TLS_KEY_FILE)
    if bool(settings.TLS_CERT_FILE) != bool(settings.TLS_KEY_FILE):
        problems.append("Set both TLS_CERT_FILE and TLS_KEY_FILE, or neither.")
    for name in ("TLS_CERT_FILE", "TLS_KEY_FILE"):
        path = getattr(settings, name)
        if path and not os.path.isfile(path):
            problems.append(f"{name} doesn't exist: {path}")
    if has_cert and settings.BEHIND_PROXY:
        problems.append("Choose one: TLS_CERT_FILE/TLS_KEY_FILE (Satyank serves HTTPS) or BEHIND_PROXY "
                        "(a reverse proxy serves HTTPS).")
    if not has_cert and not settings.BEHIND_PROXY and not settings.ALLOW_INSECURE_HTTP:
        problems.append("Serve HTTPS: set TLS_CERT_FILE and TLS_KEY_FILE, or put Satyank behind a reverse proxy "
                        "that does and set BEHIND_PROXY=true.")

    if settings.BEHIND_PROXY and not _is_loopback(settings.HOST):
        warnings.append(f"BEHIND_PROXY is set but HOST={settings.HOST} lets clients reach Satyank around the proxy. "
                        "Use HOST=127.0.0.1 unless the proxy runs on another machine (then firewall this port).")
    if not settings.BEHIND_PROXY and _is_loopback(settings.HOST):
        warnings.append(f"HOST={settings.HOST}: only this machine can connect. Set HOST=0.0.0.0 to serve the network.")
    if settings.BEHIND_PROXY and settings.FORWARDED_ALLOW_IPS.strip() == "*":
        warnings.append("FORWARDED_ALLOW_IPS=* trusts every client's X-Forwarded-For: anyone can pose as loopback "
                        "(first-admin setup). List the proxy's address instead.")
    if public and public.hostname and settings.ALLOWED_HOSTS and public.hostname.lower() not in {
            h.lower() for h in settings.ALLOWED_HOSTS}:
        warnings.append(f"{public.hostname} isn't in ALLOWED_HOSTS; it is allowed anyway because PUBLIC_BASE_URL names it.")
    if settings.DEBUG:
        warnings.append("DEBUG is on: turn it off on a server.")
    return problems, warnings


def grading_threads() -> int:
    """Threads for the grading models: the cores the judge workers don't use, so a grading
    batch doesn't slow (and so change) the judge's timings."""
    if settings.GRADING_THREADS > 0:
        return settings.GRADING_THREADS
    from backend.app.services.coding.queue import worker_count

    cores = os.cpu_count() or 2
    return max(1, cores - (worker_count() if settings.CODING_ENABLED else 0))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.server", description="Satyank's Enterprise server")
    parser.add_argument("--check", action="store_true", help="Check the settings and exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s [%(name)s] %(message)s")

    problems, warnings = check()
    for w in warnings:
        logger.warning(w)
    if problems:
        for p in problems:
            logger.error(p)
        logger.error("Satyank did not start. See docs/enterprise.md.")
        return 2
    if args.check:
        print("The settings are fine.")
        return 0

    # Before torch is imported (by the app): its thread pools read these once
    threads = str(grading_threads())
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ.setdefault(var, threads)
    settings.SERVE_FRONTEND = True
    import uvicorn

    from backend.app.main import FRONTEND_DIST, app

    if not (FRONTEND_DIST / "index.html").is_file():
        logger.error("The interface hasn't been built: run npm --prefix frontend run build.")
        return 2
    ssl = {}
    if settings.TLS_CERT_FILE:
        ssl = {"ssl_certfile": settings.TLS_CERT_FILE, "ssl_keyfile": settings.TLS_KEY_FILE}
    logger.info("Satyank Enterprise server for %s, on %s:%s, %s threads for grading",
                settings.PUBLIC_BASE_URL, settings.HOST, settings.PORT, threads)
    uvicorn.run(app, host=settings.HOST, port=settings.PORT, workers=1, server_header=False,
                proxy_headers=settings.BEHIND_PROXY, forwarded_allow_ips=settings.FORWARDED_ALLOW_IPS,
                log_level=settings.LOG_LEVEL.lower(), **ssl)
    return 0


if __name__ == "__main__":
    sys.exit(main())
