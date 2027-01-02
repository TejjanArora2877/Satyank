"""A School server on an ordinary computer (backend/school.py), with Tailscale simulated."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend import school
from backend.app import data_folder

ROOT = Path(__file__).resolve().parent.parent


def _status(monkeypatch, **state):
    monkeypatch.setattr(school.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(state), ""))


def test_what_is_missing_is_said(monkeypatch):
    monkeypatch.setattr(school.shutil, "which", lambda _: None)
    monkeypatch.setattr(school.Path, "is_file", lambda _: False)
    with pytest.raises(school.NotReady, match="Install it from"):
        school.find_tailscale()
    _status(monkeypatch, BackendState="NeedsLogin")
    with pytest.raises(school.NotReady, match="sign in"):
        school.public_name("tailscale")
    _status(monkeypatch, BackendState="Running", Self={"DNSName": ""})
    with pytest.raises(school.NotReady, match="MagicDNS"):
        school.public_name("tailscale")
    _status(monkeypatch, BackendState="Running", Self={"DNSName": "My-PC.tail1234.ts.net."})
    assert school.public_name("tailscale") == "my-pc.tail1234.ts.net"


def test_the_individual_data_is_never_used(tmp_path):
    """Even with an .env that names every Individual path, as .env.example once did."""
    home, app = tmp_path / "SatyankSchool", tmp_path / "app"
    app.mkdir()
    (app / ".env").write_text("SATYANK_MODE=individual\nDATA_DIR=backend/data\nSQLITE_DB_PATH=backend/data/eios.db\n"
                              "UPLOADS_DIR=backend/data/uploads\nCHROMA_PERSIST_DIR=backend/data/chroma\n"
                              "BM25_PERSIST_DIR=backend/data/bm25\nCODE_WORK_DIR=backend/data/coding\nHOST=0.0.0.0\n"
                              "TLS_CERT_FILE=x.pem\nDEBUG=true\n")
    env = {k: v for k, v in os.environ.items() if k not in data_folder.LAYOUT and k != "DATA_DIR"}
    env.update(school.environment("pc.t.ts.net", 8010, home, {"CODE_RUNTIMES_DIR": str(tmp_path / "runtimes")}))
    env.update(CODE_RUNTIMES_DIR=str(tmp_path / "runtimes"), PYTHONPATH=str(ROOT))
    code = ("import json; from backend import server; s = server.settings; "
            f"print(json.dumps([[str(getattr(s, n)) for n in ['DATA_DIR', *{list(data_folder.LAYOUT)!r}]], "
            "server.check(), s.HOST, s.DEBUG, s.TRUST_THIS_COMPUTER, s.SATYANK_MODE]))")
    done = subprocess.run([sys.executable, "-c", code], cwd=app, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    paths, (problems, _), host, debug, trust, mode = json.loads(done.stdout.splitlines()[-1])
    assert all(Path(p).is_relative_to(home.resolve()) for p in paths if "runtimes" not in p), paths
    assert problems == [] and (host, debug, trust, mode) == ("127.0.0.1", False, False, "enterprise")


def test_funnel_opens_after_the_server_and_closes_with_it(monkeypatch, capsys):
    started, answers = [], []

    class Process:
        def __init__(self, args, **_):
            started.append(args)
            self.code = None

        def poll(self):
            return self.code

        def terminate(self):
            self.code = 1

        def wait(self, _):
            return self.code

    monkeypatch.setattr(school.subprocess, "Popen", Process)
    monkeypatch.setattr(school, "_answers", lambda url: answers.append((url, len(started))) or True)
    f = school.Funnel("tailscale", "pc.t.ts.net", 8010)
    f._run()
    assert answers == [("http://127.0.0.1:8010", 0), ("https://pc.t.ts.net", 1)]     # never public before it runs
    assert started == [["tailscale", "funnel", "--https=443", "http://127.0.0.1:8010"]]
    assert "https://pc.t.ts.net" in capsys.readouterr().out
    f.stop()
    assert f.process.code == 1
    late = school.Funnel("tailscale", "pc.t.ts.net", 8010)
    late.stop()
    late._run()
    assert len(started) == 1
