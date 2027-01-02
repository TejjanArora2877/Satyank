"""A School server on this computer that people reach from any network, free of charge.

    python -m backend.school

For a trial, or a small school without an IT team: an ordinary computer runs Satyank in
School (Enterprise) mode, and Tailscale Funnel gives it a public https address with a valid
certificate. Traffic is decrypted on this computer, not on Tailscale's. People type the
address once in their Satyank app, under School. A school with its own server and address
uses `python -m backend.server` instead (docs/enterprise.md).

It needs Tailscale installed and signed in on this computer only. Everything is kept in
SatyankSchool in the home folder, apart from this computer's Individual data: the storage
settings in .env are for Individual mode and are not used here. Ctrl+C stops the server and
takes the address offline.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional

# Nothing here may import the settings before prepare() has set the environment
from backend.app import data_folder

FOLDER_NAME = "SatyankSchool"
DEFAULT_PORT = 8010
START_TIMEOUT_S = 300
ONLINE_TIMEOUT_S = 600          # a new address can take ten minutes to be known everywhere
DOWNLOAD = "https://tailscale.com/download"


class NotReady(Exception):
    """What is missing, worded for the person at the keyboard."""


# ─── Tailscale ───────────────────────────────────────────────────────────────

def find_tailscale() -> str:
    found = shutil.which("tailscale")
    for path in (found, r"C:\Program Files\Tailscale\tailscale.exe", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        if path and Path(path).is_file():
            return path
    raise NotReady(f"Tailscale isn't installed on this computer. Install it from {DOWNLOAD}, sign in "
                   "(a free account is enough for non-commercial use), then run this command again.")


def public_name(tailscale: str) -> str:
    """This computer's address in the owner's Tailscale network, e.g. my-pc.tail1234.ts.net."""
    try:
        done = subprocess.run([tailscale, "status", "--json"], capture_output=True, text=True, encoding="utf-8",
                              timeout=20)
        state = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise NotReady("Tailscale doesn't answer. Open the Tailscale app, then run this command again.") from None
    if state.get("BackendState") != "Running":
        raise NotReady("Tailscale isn't connected. Open the Tailscale app, sign in and connect, then run this command again.")
    name = ((state.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
    if not name.endswith(".ts.net"):
        raise NotReady("Tailscale has no name for this computer. Turn on MagicDNS and HTTPS certificates under DNS at "
                       "https://login.tailscale.com/admin/dns, then run this command again.")
    return name


# ─── Settings ────────────────────────────────────────────────────────────────

def environment(name: str, port: int, folder: Path, dotenv: Dict[str, Optional[str]]) -> Dict[str, str]:
    """Every setting that matters here, set outright: environment variables win over .env,
    whose storage paths belong to this computer's Individual data."""
    runtimes = (os.environ.get("CODE_RUNTIMES_DIR") or dotenv.get("CODE_RUNTIMES_DIR")
                or str(data_folder.default_folder("individual") / data_folder.LAYOUT["CODE_RUNTIMES_DIR"]))
    return {
        "SATYANK_MODE": "enterprise",
        "PUBLIC_BASE_URL": f"https://{name}",
        "HOST": "127.0.0.1", "PORT": str(port),
        "BEHIND_PROXY": "true", "FORWARDED_ALLOW_IPS": "127.0.0.1",
        # Visitors arrive from this computer's own address: being here proves nothing
        "TRUST_THIS_COMPUTER": "false",
        "TLS_CERT_FILE": "", "TLS_KEY_FILE": "", "ALLOW_INSECURE_HTTP": "false", "DEBUG": "false",
        "DATA_DIR": str(folder),
        **{key: str(folder / sub) for key, sub in data_folder.LAYOUT.items()},
        # Compilers are only read, so the ones installed for Individual mode serve here too
        "CODE_RUNTIMES_DIR": str(data_folder.BASE_DIR / runtimes),
    }


def first_admin() -> None:
    """Made here, before anyone can reach the server."""
    from backend.app.database import init_db
    from backend.app.errors import UserFacingError
    from backend.app.services.auth import accounts

    init_db()
    if accounts.count_users():
        return
    if not sys.stdin.isatty():
        raise NotReady("Run this command in a terminal: it asks for the first admin's name and password.")
    print("\nThis school has no accounts yet. Make the first admin, who adds teachers and students.")
    print("The address is public, so choose a long password that you use nowhere else.\n")
    while True:
        name = input("Your name: ").strip()
        username = input("Username: ").strip()
        password = getpass.getpass("Password (not shown): ")
        if password != getpass.getpass("Password again: "):
            print("The two passwords differ. Try again.\n")
            continue
        try:
            accounts.create_user(username, name, "admin", password=password)
            return
        except UserFacingError as e:
            print(f"{e}\n")


# ─── Going online ────────────────────────────────────────────────────────────

def _answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/api/auth/state", timeout=10) as r:
            return json.loads(r.read(100_000)).get("mode") == "enterprise"
    except (OSError, ValueError, AttributeError):       # URLError is an OSError
        return False


class Funnel:
    """Opens the address once the server answers, and closes it with the server. Run in the
    foreground, Tailscale drops the address when this process ends, and leaves alone anything
    else the owner shares with it."""

    def __init__(self, tailscale: str, name: str, port: int):
        self.tailscale, self.url, self.local = tailscale, f"https://{name}", f"http://127.0.0.1:{port}"
        self.process: Optional[subprocess.Popen] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._run, name="funnel", daemon=True).start()

    def _wait(self, url: str, seconds: float, every: float) -> bool:
        deadline = time.monotonic() + seconds
        while not self._stop.is_set() and time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                return False
            if _answers(url):
                return True
            self._stop.wait(every)
        return False

    def _run(self) -> None:
        if not self._wait(self.local, START_TIMEOUT_S, 1):
            return
        with self._lock:
            if self._stop.is_set():
                return
            # Its output is shown: the first time, it has a link for allowing Funnel
            self.process = subprocess.Popen([self.tailscale, "funnel", "--https=443", self.local],
                                            stdin=subprocess.DEVNULL)
        print("\nOpening the public address. If Tailscale shows a link below, open it and allow Funnel.\n", flush=True)
        if self._wait(self.url, ONLINE_TIMEOUT_S, 5):
            print(f"\nYour school is online at {self.url}\n"
                  "In the Satyank app, people choose School and type that address.\n"
                  "Keep this window open and the computer awake. Ctrl+C takes the school offline.\n", flush=True)
        elif not self._stop.is_set():
            print("\nThe public address isn't working: see Tailscale's message above. Satyank still runs on this "
                  "computer; press Ctrl+C to stop it.\n", flush=True)

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(10)
                except subprocess.TimeoutExpired:
                    self.process.kill()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.school",
                                     description="Run a School server on this computer, reachable from any network")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port on this computer (default {DEFAULT_PORT})")
    args = parser.parse_args(argv)
    try:
        tailscale = find_tailscale()
        name = public_name(tailscale)
        from dotenv import dotenv_values

        folder = Path.home() / FOLDER_NAME
        os.environ.update(environment(name, args.port, folder, dotenv_values(".env")))
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", args.port)) == 0:
                raise NotReady(f"Port {args.port} is in use. Is the school already running? If not, choose another: --port {args.port + 1}")
        if not data_folder.lock(folder):
            raise NotReady("The school is already running on this computer.")
        from backend import server

        if "backend.app.config" not in sys.modules or server.settings.DATA_DIR != folder.resolve():
            raise NotReady("The settings were read too early. Run this as its own command: python -m backend.school")
        first_admin()
    except NotReady as e:
        print(e, file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        return 1
    print(f"Starting the school. Its data is in {folder}")
    funnel = Funnel(tailscale, name, args.port)
    funnel.start()
    try:
        return server.main([])
    except KeyboardInterrupt:
        return 0
    finally:
        funnel.stop()


if __name__ == "__main__":
    sys.exit(main())
