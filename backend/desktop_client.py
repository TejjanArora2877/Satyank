"""The desktop app's choice of where Satyank runs, and its sign-in through the system browser.

Kept apart from desktop.py (which needs pywebview) so it can be tested anywhere.

The choice is kept per user in desktop.json in the system's app-settings folder:
    {"mode": "local"}                                          Individual, teacher: this computer
    {"mode": "classroom", "address": "192.168.1.20:8443", "code": "ABCD-EFGH"}   Individual, student
    {"mode": "server", "server_url": "https://satyank.example.edu"}   School
Beside it, "places" lists every one used before, latest first, each with a "name" to show.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import secrets
import ssl
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlencode, urlsplit

from backend import classroom_code, desktop_classroom

CONFIG_NAME = "desktop.json"
PROVIDERS = ("google", "microsoft")
SIGNIN_WAIT_S = 600
JOIN_INSTEAD = ("That is a teacher's classroom, not a school. Go back, choose Individual and then I'm a student.")


def config_dir() -> Path:
    home = Path.home()
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "Satyank"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Satyank"
    return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "satyank"


def _read(folder: Optional[Path]) -> dict:
    try:
        data = json.loads(((folder or config_dir()) / CONFIG_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict, folder: Optional[Path]) -> None:
    folder = folder or config_dir()
    folder.mkdir(parents=True, exist_ok=True)
    # Replaced in one step: a crash while writing must not lose the list
    temporary = folder / (CONFIG_NAME + ".new")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temporary, folder / CONFIG_NAME)


def load(folder: Optional[Path] = None) -> Optional[dict]:
    """The choice in use; None when the app should ask."""
    return _valid(_read(folder))


def _valid(data: dict) -> Optional[dict]:
    if data.get("mode") == "local":
        return {"mode": "local"}
    if data.get("mode") == "classroom":
        try:
            return {"mode": "classroom", "address": desktop_classroom.normalize_address(data.get("address", "")),
                    "code": classroom_code.normalize(data.get("code", ""))}
        except (ValueError, AttributeError):
            return None
    if data.get("mode") == "server":
        try:
            return {"mode": "server", "server_url": normalize_server_url(data.get("server_url", ""))}
        except ValueError:
            return None
    return None


def place_key(choice: dict) -> str:
    """What makes two choices the same place. A classroom keeps its code when its address changes."""
    return choice.get("code") or choice.get("server_url") or "local"


def _default_name(choice: dict) -> str:
    if choice["mode"] == "local":
        return "This computer"
    return choice["address"] if choice["mode"] == "classroom" else urlsplit(choice["server_url"]).netloc


def places(folder: Optional[Path] = None) -> list:
    """Every place used before, latest first: a choice with its "name" and "key"."""
    data = _read(folder)
    saved = data.get("places")
    out, seen = [], set()
    # A file from before the list existed holds only the choice in use
    for item in saved if isinstance(saved, list) else [data]:
        choice = _valid(item) if isinstance(item, dict) else None
        if choice and place_key(choice) not in seen:
            seen.add(place_key(choice))
            name = item.get("name")
            out.append({**choice, "key": place_key(choice),
                        "name": name[:80] if isinstance(name, str) and name.strip() else _default_name(choice)})
    return out


def _stored(items: list) -> list:
    return [{k: v for k, v in p.items() if k != "key"} for p in items]


def save(config: dict, folder: Optional[Path] = None, name: str = "") -> None:
    """Makes this the choice in use, and first in the list."""
    known = places(folder)
    key = place_key(config)
    name = name.strip() or next((p["name"] for p in known if p["key"] == key and p["name"] != _default_name(p)), "")
    first = {**config, **({"name": name} if name else {})}
    _write({**config, "places": [first, *_stored([p for p in known if p["key"] != key])]}, folder)


def reset(folder: Optional[Path] = None) -> None:
    """Forgets which one is in use, so the app asks; the list stays."""
    known = places(folder)
    if known:
        _write({"places": _stored(known)}, folder)


def forget(key: str, folder: Optional[Path] = None) -> None:
    """Takes a place off the list (only while none is in use: see WindowApi.forget_place)."""
    _write({"places": _stored([p for p in places(folder) if p["key"] != key])}, folder)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_server_url(text: str) -> str:
    """https://host[:port] from what a person typed; plain HTTP only for this computer."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Type your school's Satyank address.")
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("That isn't a web address. It looks like satyank.example.edu.")
    if parts.username or parts.password:
        raise ValueError("Leave the user name and password out of the address.")
    if parts.scheme == "http" and not _is_loopback(parts.hostname):
        raise ValueError("The address must use https://: passwords and student work cross the network.")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("The port in that address isn't a number.") from None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host.lower()}{f':{port}' if port else ''}"


def _is_classroom(url: str) -> bool:
    """Whether a teacher's classroom answers there (only to word the message better)."""
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    try:
        with urllib.request.urlopen(url + "/api/auth/state", timeout=5, context=context) as response:
            return json.loads(response.read(1_000_000)).get("listener") == "classroom"
    except (OSError, ValueError, AttributeError):
        return False


def check_server(url: str, timeout: float = 8.0, context: Optional[ssl.SSLContext] = None) -> dict:
    """The server's sign-in state, if it is a Satyank in Enterprise mode; ValueError says why not."""
    request = urllib.request.Request(url + "/api/auth/state", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            data = json.loads(response.read(1_000_000))
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, ssl.SSLCertVerificationError):
            if _is_classroom(url):
                raise ValueError(JOIN_INSTEAD) from None
            raise ValueError("This computer doesn't trust the server's certificate. Ask your IT team to "
                             "install their certificate, or check the address.") from None
        raise ValueError(f"Satyank couldn't reach {url}. Check the address and your network.") from None
    except (ValueError, OSError):
        raise ValueError(f"{url} doesn't look like a Satyank server.") from None
    if not isinstance(data, dict) or "mode" not in data:
        raise ValueError(f"{url} doesn't look like a Satyank server.")
    if data["mode"] != "enterprise":
        raise ValueError(JOIN_INSTEAD)
    return data


class BrowserSignIn:
    """One organization sign-in through the system browser (see services/auth/handoff.py)."""

    def __init__(self, server_url: str, on_code: Callable[[str], None]):
        self.server_url = server_url
        self.on_code = on_code
        self.secret = secrets.token_urlsafe(32)
        self._server: Optional[HTTPServer] = None

    def claim_url(self, code: str) -> str:
        return f"{self.server_url}/auth/desktop/claim?{urlencode({'code': code, 'secret': self.secret})}"

    def start(self, provider: str) -> str:
        """Listens on the loopback address; returns the address to open in the browser."""
        if provider not in PROVIDERS:
            raise ValueError("Unknown sign-in provider.")
        flow = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - the http.server name
                parts = urlsplit(self.path)
                code = parse_qs(parts.query).get("code", [""])[0]
                if parts.path != "/satyank-signin" or not code:
                    self.send_error(404)
                    return
                body = ("<!doctype html><meta charset=utf-8><title>Satyank</title>"
                        "<body style=\"font:16px system-ui;margin:15vh auto;max-width:34em;text-align:center\">"
                        "<h1 style=\"font-size:20px\">You're signed in</h1>"
                        "<p>Go back to the Satyank app. You can close this tab.</p>").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                threading.Thread(target=flow._done, args=(code,), daemon=True).start()

            def log_message(self, *args):  # quiet
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, name="desktop-signin", daemon=True).start()
        timer = threading.Timer(SIGNIN_WAIT_S, self.stop)
        timer.daemon = True
        timer.start()
        digest = hashlib.sha256(self.secret.encode("utf-8")).hexdigest()
        return f"{self.server_url}/auth/oidc/{provider}/start?{urlencode({'handoff': digest, 'port': port})}"

    def _done(self, code: str) -> None:
        self.stop()
        self.on_code(code)

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
