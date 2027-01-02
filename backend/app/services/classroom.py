"""
Host a classroom (Individual mode): students on the lab network reach this laptop's Satyank.

A second listener (HTTPS on 0.0.0.0:8443, with a self-signed certificate made on first use)
serves the same app, wrapped in ClassroomApp. On that listener only the student
pages, the student API and the password sign-in routes exist; every teacher route answers
404, and a staff account can neither sign in there nor use a session there. The loopback
listener the desktop window uses is unchanged.

The listener runs with lifespan="off": the main listener has already done the startup work
(migrations, the judge, resumed batches), which must not run twice.
"""
from __future__ import annotations

import datetime as _dt
import ipaddress
import logging
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from backend import classroom_code
from backend.app.config import settings
from backend.app.errors import UserFacingError

logger = logging.getLogger(__name__)

LISTENER_KEY = "satyank.listener"
CLASSROOM = "classroom"
CERT_DAYS = 825                     # what browsers accept for a certificate's lifetime
RENEW_DAYS = 30

# What students need. Everything else, the unprefixed API copies included, is not served.
API_PREFIXES = ("/api/student/", "/api/join/")
API_PATHS = {"/api/join", "/api/auth/state", "/api/auth/login", "/api/auth/logout", "/api/auth/me", "/api/auth/password",
             "/api/auth/redeem"}


def is_classroom(scope_or_request) -> bool:
    scope = getattr(scope_or_request, "scope", scope_or_request)
    return scope.get(LISTENER_KEY) == CLASSROOM


def _static_names(dist: Path) -> Set[str]:
    """Top-level files of the built interface (index.html, the icon...), served as /<name>."""
    try:
        return {p.name for p in dist.iterdir() if p.is_file()}
    except OSError:
        return set()


def path_allowed(path: str, static: Iterable[str]) -> bool:
    if path in API_PATHS or path.startswith(API_PREFIXES):
        return True
    if path == "/" or path.startswith(("/assets/", "/web/")):
        return ".." not in path
    return path.startswith("/") and path[1:] in static


def _host_name(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


async def _refuse(send, status: int, detail: str) -> None:
    body = ('{"detail":"' + detail + '"}').encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class ClassroomApp:
    """The app as students on the lab network see it."""

    def __init__(self, app, hosts: Iterable[str], dist: Optional[Path] = None):
        self.app = app
        self.hosts = {h.lower() for h in hosts}
        if dist is None:
            from backend.app.main import FRONTEND_DIST
            dist = FRONTEND_DIST
        self.static = _static_names(dist)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        host = next((v.decode("latin-1") for k, v in scope.get("headers") or () if k == b"host"), "")
        if _host_name(host) not in self.hosts:
            return await _refuse(send, 400, "Open the address shown on the teacher's screen.")
        if not path_allowed(scope.get("path") or "/", self.static):
            return await _refuse(send, 404, "Not available on the classroom network.")
        return await self.app({**scope, LISTENER_KEY: CLASSROOM}, receive, send)


# ─── Addresses and the certificate ───────────────────────────────────────────

def lan_addresses() -> List[str]:
    """This computer's IPv4 addresses on its networks (not loopback or link-local)."""
    found: Set[str] = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))          # no packet is sent: this only picks a route
            found.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    out = []
    for a in found:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
            out.append(a)
    return sorted(out, key=_reachability)


_HOME_LAN = ipaddress.ip_network("192.168.0.0/16")
_MID_LAN = ipaddress.ip_network("172.16.0.0/12")


def _reachability(address: str):
    """Orders addresses so the likeliest lab-network one comes first: 192.168.x (Wi-Fi and
    small networks), then 172.16–31.x, then 10.x (campus networks, but also most VPNs, which
    students can't reach), then anything else. The teacher can pick another on the page."""
    ip = ipaddress.ip_address(address)
    if ip in _HOME_LAN:
        rank = 0
    elif ip in _MID_LAN:
        rank = 1
    elif ip.is_private:
        rank = 2
    else:
        rank = 3
    return (rank, tuple(int(p) for p in address.split(".")))


def host_names() -> List[str]:
    name = socket.gethostname().lower()
    return [n for n in (name, f"{name}.local") if n]


def _folder() -> Path:
    folder = settings.DATA_DIR / "classroom"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def certificate(names: List[str], ips: List[str], folder: Optional[Path] = None) -> Tuple[Path, Path, str]:
    """A self-signed certificate for these names and addresses, made again only when it
    doesn't cover them or is about to expire. The key stays the same, and with it the
    classroom code that students' apps keep. Returns (cert, key, classroom code)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    folder = folder or _folder()
    folder.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = folder / "classroom-cert.pem", folder / "classroom-key.pem"
    wanted_ips = {ipaddress.ip_address(i) for i in ips} | {ipaddress.ip_address("127.0.0.1")}
    wanted_names = set(names) | {"localhost"}
    now = _dt.datetime.now(_dt.timezone.utc)
    if cert_path.is_file() and key_path.is_file():
        try:
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            have_ips = set(san.get_values_for_type(x509.IPAddress))
            have_names = set(san.get_values_for_type(x509.DNSName))
            if (wanted_ips <= have_ips and wanted_names <= have_names
                    and cert.not_valid_after_utc - now > _dt.timedelta(days=RENEW_DAYS)):
                return cert_path, key_path, classroom_code.of_certificate(cert_path.read_text("ascii"))
        except (ValueError, x509.ExtensionNotFound):
            pass
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError):
        key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Satyank classroom ({socket.gethostname()})"[:64])])
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - _dt.timedelta(minutes=5))
            .not_valid_after(now + _dt.timedelta(days=CERT_DAYS))
            .add_extension(x509.SubjectAlternativeName(
                [x509.DNSName(n) for n in sorted(wanted_names)] + [x509.IPAddress(i) for i in sorted(wanted_ips)]),
                critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256()))
    key_bytes = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption())
    # The key is readable by this account only
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key_bytes)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path, classroom_code.of_certificate(cert_path.read_text("ascii"))


# ─── The listener ────────────────────────────────────────────────────────────

def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


class ClassroomHost:
    def __init__(self):
        self._lock = threading.Lock()
        self._server = None
        self._thread: Optional[threading.Thread] = None
        self._info: Dict[str, Any] = {}

    @property
    def running(self) -> bool:
        return bool(self._server and self._thread and self._thread.is_alive())

    def status(self) -> Dict[str, Any]:
        if not self.running:
            return {"running": False, "port": settings.CLASSROOM_PORT,
                    "available": settings.SATYANK_MODE == "individual"}
        return {"running": True, "available": True, **self._info}

    def start(self, port: Optional[int] = None, app=None) -> Dict[str, Any]:
        import uvicorn

        if settings.SATYANK_MODE != "individual":
            raise UserFacingError("Hosting a classroom is for Individual mode: on a server, students use its address.")
        port = int(port or settings.CLASSROOM_PORT)
        if not 1024 <= port <= 65535:
            raise UserFacingError("Choose a port between 1024 and 65535.")
        with self._lock:
            if self.running:
                return self.status()
            if app is None:
                from backend.app.main import FRONTEND_DIST, app as main_app
                if not settings.SERVE_FRONTEND or not (FRONTEND_DIST / "index.html").is_file():
                    raise UserFacingError("Open Satyank as the desktop app to host a classroom: "
                                          "students need the built interface.")
                app = main_app
            if not _port_free(port):
                raise UserFacingError(f"Port {port} is in use by another program. Choose another port.")
            ips, names = lan_addresses(), host_names()
            hosts = set(ips) | set(names) | {"127.0.0.1", "localhost"}
            cert, key, code = certificate(names, ips)
            config = uvicorn.Config(ClassroomApp(app, hosts), host="0.0.0.0", port=port, lifespan="off",
                                    proxy_headers=False, server_header=False, log_level=settings.LOG_LEVEL.lower(),
                                    ssl_certfile=str(cert), ssl_keyfile=str(key),
                                    # An idle HTTPS connection would otherwise hold "Stop hosting" up
                                    timeout_graceful_shutdown=3)
            server = uvicorn.Server(config)
            thread = threading.Thread(target=server.run, name="classroom-listener", daemon=True)
            thread.start()
            deadline = time.monotonic() + 15
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not server.started:
                server.should_exit = True
                thread.join(5)
                raise UserFacingError(f"The classroom listener couldn't start on port {port}.")
            # What students type: the port only when it isn't the usual one
            suffix = "" if port == classroom_code.DEFAULT_PORT else f":{port}"
            self._server, self._thread = server, thread
            self._info = {
                "port": port, "code": code,
                "addresses": [f"{a}{suffix}" for a in ips] + [f"{n}{suffix}" for n in names[-1:]],
                "started_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            }
            logger.info("Hosting a classroom on port %s", port)
            return self.status()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            server, thread = self._server, self._thread
            self._server = self._thread = None
            self._info = {}
        if server is not None:
            server.should_exit = True
            if thread is not None:
                thread.join(10)
            logger.info("Stopped hosting the classroom")
        return self.status()


host = ClassroomHost()
