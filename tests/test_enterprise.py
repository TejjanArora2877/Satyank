"""Enterprise mode: the server refuses unsafe settings, backups are complete and rotate."""
import sqlite3

import pytest

from backend import server
from backend.app.config import settings
from backend.app.database import get_db
from backend.app.services import backup


@pytest.fixture
def enterprise(monkeypatch, tmp_path):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert.write_text("x")
    key.write_text("x")
    values = {"SATYANK_MODE": "enterprise", "PUBLIC_BASE_URL": "https://satyank.example.edu", "TLS_CERT_FILE": str(cert),
              "TLS_KEY_FILE": str(key), "BEHIND_PROXY": False, "ALLOW_INSECURE_HTTP": False, "HOST": "0.0.0.0",
              "ALLOWED_HOSTS": [], "DEBUG": False, "FORWARDED_ALLOW_IPS": "127.0.0.1"}
    for k, v in values.items():
        monkeypatch.setattr(settings, k, v)
    return monkeypatch


def test_good_settings_pass(enterprise):
    assert server.check() == ([], [])


def test_behind_a_proxy(enterprise):
    enterprise.setattr(settings, "TLS_CERT_FILE", "")
    enterprise.setattr(settings, "TLS_KEY_FILE", "")
    enterprise.setattr(settings, "BEHIND_PROXY", True)
    enterprise.setattr(settings, "HOST", "127.0.0.1")
    assert server.check() == ([], [])
    enterprise.setattr(settings, "HOST", "0.0.0.0")
    enterprise.setattr(settings, "FORWARDED_ALLOW_IPS", "*")
    problems, warnings = server.check()
    assert not problems and any("around the proxy" in w for w in warnings) and any("pose as loopback" in w for w in warnings)


@pytest.mark.parametrize("change, message", [
    ({"SATYANK_MODE": "individual"}, "SATYANK_MODE=enterprise"),
    ({"PUBLIC_BASE_URL": ""}, "PUBLIC_BASE_URL"),
    ({"PUBLIC_BASE_URL": "http://satyank.example.edu"}, "https://"),
    ({"PUBLIC_BASE_URL": "https://example.edu/satyank"}, "no path"),
    ({"TLS_CERT_FILE": "", "TLS_KEY_FILE": ""}, "Serve HTTPS"),
    ({"TLS_KEY_FILE": ""}, "both"),
    ({"TLS_CERT_FILE": "/nowhere/cert.pem"}, "doesn't exist"),
    ({"BEHIND_PROXY": True}, "Choose one"),
])
def test_unsafe_settings_stop_the_server(enterprise, change, message):
    for k, v in change.items():
        enterprise.setattr(settings, k, v)
    problems, _ = server.check()
    assert any(message in p for p in problems), problems
    assert server.main(["--check"]) == 2


def test_insecure_http_only_when_asked(enterprise):
    for k, v in {"PUBLIC_BASE_URL": "http://10.0.0.5:8000", "TLS_CERT_FILE": "", "TLS_KEY_FILE": ""}.items():
        enterprise.setattr(settings, k, v)
    assert server.check()[0]
    enterprise.setattr(settings, "ALLOW_INSECURE_HTTP", True)
    assert server.check()[0] == []
    assert server.main(["--check"]) == 0


def test_grading_threads_leave_the_judge_its_cores(monkeypatch):
    monkeypatch.setattr(settings, "GRADING_THREADS", 0)
    monkeypatch.setattr(settings, "CODE_JUDGE_WORKERS", 3)
    monkeypatch.setattr("os.cpu_count", lambda: 8)
    assert server.grading_threads() == 5
    monkeypatch.setattr(settings, "GRADING_THREADS", 2)
    assert server.grading_threads() == 2


def test_backup_is_consistent_and_rotates(tmp_path, monkeypatch):
    upload = settings.UPLOADS_DIR / "backup-probe.txt"
    upload.write_text("student work")
    with get_db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS backup_probe (v TEXT)")
        conn.execute("INSERT INTO backup_probe VALUES ('kept')")
    try:
        made = [backup.create(str(tmp_path), keep=2) for _ in range(3)]
        left = sorted(p.name for p in tmp_path.iterdir())
        assert left == sorted(p.name for p in made[1:])
        latest = made[-1]
        db = sqlite3.connect(str(latest / "app.db"))
        assert db.execute("SELECT v FROM backup_probe").fetchone() == ("kept",)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        db.close()
        assert (latest / "uploads" / "backup-probe.txt").read_text() == "student work"
    finally:
        upload.unlink(missing_ok=True)
        with get_db() as conn:
            conn.execute("DROP TABLE IF EXISTS backup_probe")
