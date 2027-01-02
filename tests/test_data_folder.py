"""Where data lives, and moving it out of the app folder: nothing is ever lost or opened empty."""
import os
import shutil
import sqlite3
import subprocess
import sys
from collections import namedtuple
from pathlib import Path

import pytest

from backend.app import data_folder as df
from backend.app.config import Settings


@pytest.fixture
def places(tmp_path, monkeypatch):
    """An old data folder with work in it, and a home folder; both have spaces in their paths."""
    old, home = tmp_path / "old app" / "backend" / "data", tmp_path / "A Teacher"
    home.mkdir()
    for rel, text in {"uploads/notes.pdf": "notes", "uploads/batch_1/a.txt": "answer", "chroma/x/index.bin": "i",
                      "coding/problems/p1/tests/1.in": "1 2", "coding/problems/gone/1.in": "x", "coding/runs/r1/junk": "junk",
                      "coding/cache/c": "junk", "classroom/classroom-key.pem": "key",
                      "runtimes/go/1/satyank-importcfg": f"packagefile fmt={old}{os.sep}runtimes",
                      "eios.pre-migration-v1.bak": "old backup"}.items():
        (old / rel).parent.mkdir(parents=True, exist_ok=True)
        (old / rel).write_text(text)
    with sqlite3.connect(old / df.DB_NAME) as conn:
        conn.execute("CREATE TABLE documents (id TEXT, file_path TEXT)")
        conn.execute("CREATE TABLE code_problems (id TEXT)")
        conn.execute("INSERT INTO code_problems VALUES ('p1')")
        conn.execute("CREATE TABLE batch_items (id TEXT, file_path TEXT)")
        conn.executemany("INSERT INTO documents VALUES (?, ?)", [
            ("in", str(old / "uploads" / "notes.pdf")), ("elsewhere", str(tmp_path / "other.pdf")),
            ("lookalike", str(old) + "-2/x.pdf"), ("none", None)])
        conn.execute("INSERT INTO batch_items VALUES ('b', ?)", (str(old / "uploads" / "batch_1" / "a.txt"),))
    conn.close()
    monkeypatch.setattr(df, "LEGACY_DIR", old)
    monkeypatch.setattr(df, "home_folder", lambda: home / df.FOLDER_NAME)
    yield old, home / df.FOLDER_NAME
    for folder in (old, home / df.FOLDER_NAME):
        df.unlock(folder)


def _snapshot(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and p.name not in (df.LOCK_NAME, df.MOVED_NOTE)}


def test_move_copies_everything_and_keeps_the_original(places):
    old, new = places
    before = _snapshot(old)
    assert df.default_folder("individual") == old and df.needs_move()
    seen = []
    assert df.move(progress=seen.append) == new
    assert seen == sorted(seen) and seen[-1] == pytest.approx(1)
    assert (new / "uploads" / "batch_1" / "a.txt").read_text() == "answer"
    assert (new / "coding" / "problems" / "p1" / "tests" / "1.in").read_text() == "1 2"
    assert not (new / "coding" / "problems" / "gone").exists()      # no such problem any more
    assert not (new / "coding" / "runs").exists() and not (new / "coding" / "cache").exists()
    assert str(new) in (new / "runtimes" / "go" / "1" / "satyank-importcfg").read_text()
    conn = sqlite3.connect(new / df.DB_NAME)
    paths = dict(conn.execute("SELECT id, file_path FROM documents"))
    item = conn.execute("SELECT file_path FROM batch_items").fetchone()[0]
    conn.close()
    assert Path(paths["in"]) == new / "uploads" / "notes.pdf" and Path(paths["in"]).is_file() and Path(item).is_file()
    assert paths["elsewhere"].endswith("other.pdf") and paths["lookalike"] == str(old) + "-2/x.pdf" and paths["none"] is None

    assert _snapshot(old) == before and str(new) in (old / df.MOVED_NOTE).read_text(encoding="utf-8")
    # The next start uses the new folder and doesn't move again
    assert df.default_folder("individual") == new and not df.needs_move()
    with pytest.raises(df.MoveError, match="already holds"):
        df.move()


@pytest.mark.parametrize("step", ["database", "files", "last_file", "rename"])
def test_an_interrupted_move_changes_nothing_and_can_be_repeated(places, monkeypatch, step):
    old, new = places
    before = _snapshot(old)

    def fail(*a, **k):
        raise OSError("the disk went away")

    with monkeypatch.context() as m:
        if step == "database":
            m.setattr(df, "_copy_database", fail)
        elif step == "files":
            m.setattr(shutil, "copy2", fail)
        elif step == "last_file":
            real, calls = shutil.copy2, []
            m.setattr(shutil, "copy2", lambda s, d: fail() if len(calls) == 5 else (calls.append(s), real(s, d)))
        else:
            m.setattr(Path, "rename", fail)
        with pytest.raises(df.MoveError, match="disk went away"):
            df.move()
    assert not new.exists() and not new.with_name(new.name + ".moving").exists()
    assert _snapshot(old) == before and df.default_folder("individual") == old
    assert df.move() == new


def test_a_move_cut_off_by_a_power_failure_starts_over(places):
    old, new = places
    partial = new.with_name(new.name + ".moving")
    (partial / "uploads").mkdir(parents=True)
    (partial / df.MARKER).write_text("x")
    (partial / "uploads" / "half").write_text("x")
    df.move()
    assert not partial.exists() and not (new / "uploads" / "half").exists() and not (new / df.MARKER).exists()


def test_other_peoples_folders_are_never_removed(places):
    old, new = places
    partial = new.with_name(new.name + ".moving")
    partial.mkdir()
    (partial / "holiday.jpg").write_text("x")
    with pytest.raises(df.MoveError, match="in the way"):
        df.move()
    assert (partial / "holiday.jpg").exists()
    shutil.rmtree(partial)
    new.mkdir()
    (new / "thesis.docx").write_text("x")
    with pytest.raises(df.MoveError, match="already has files"):
        df.move()
    assert (new / "thesis.docx").exists() and df.default_folder("individual") == old


def test_low_disk_space_is_noticed_first(places, monkeypatch):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage(10, 10, 1024))
    with pytest.raises(df.MoveError, match="free space"):
        df.move()
    assert not places[1].exists()


def test_only_one_process_uses_a_data_folder(places):
    old, new = places
    code = f"import sys; from pathlib import Path; from backend.app import data_folder as d; sys.exit(0 if d.lock(Path({str(old)!r})) else 3)"
    run = lambda: subprocess.run([sys.executable, "-c", code], cwd=df.BASE_DIR, timeout=60).returncode  # noqa: E731
    assert df.lock(old) and df.lock(old)
    assert run() == 3
    df.unlock(old)
    assert run() == 0
    # The move refuses while another process has the folder
    holder = subprocess.Popen([sys.executable, "-c", code.replace("sys.exit(", "print(").replace("else 3)", "else 3, flush=True); sys.stdin.read()")],
                              cwd=df.BASE_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert holder.stdout.readline().strip() == b"0"
        with pytest.raises(df.MoveError, match="Another copy"):
            df.move()
    finally:
        holder.communicate()
    assert df.move() == new


# ─── Settings ────────────────────────────────────────────────────────────────

NAMES = ["DATA_DIR", *df.LAYOUT]


@pytest.fixture
def no_paths_set(monkeypatch):
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


def _settings(**kw):
    return Settings(_env_file=None, **kw)


def test_settings_follow_the_data_folder(places, no_paths_set, tmp_path):
    old, new = places
    s = _settings()
    assert s.DATA_DIR == old and s.data_awaits_move()
    df.move()
    s.use_data_folder(new)
    assert s.SQLITE_DB_PATH == new / "eios.db" and s.CODE_WORK_DIR == new / "coding"
    fresh = _settings()
    assert fresh.DATA_DIR == new and not fresh.data_awaits_move()
    assert all(getattr(fresh, n) == getattr(s, n) for n in NAMES)


def test_an_env_file_copied_from_the_old_example_counts_as_not_set(places, no_paths_set, tmp_path):
    env = tmp_path / ".env"
    env.write_text("DATA_DIR=backend/data\nSQLITE_DB_PATH=backend/data/eios.db\nCHROMA_PERSIST_DIR=backend/data/chroma\n"
                   "BM25_PERSIST_DIR=backend/data/bm25\nUPLOADS_DIR=backend/data/uploads\n"
                   "CODE_RUNTIMES_DIR=backend/data/runtimes\nCODE_WORK_DIR=backend/data/coding\n")
    s = Settings(_env_file=env)
    assert s.DATA_DIR == places[0] and s.data_awaits_move()


def test_a_folder_set_by_hand_is_respected(places, no_paths_set, tmp_path):
    old, _ = places
    mine = tmp_path / "mine"
    s = _settings(DATA_DIR=mine)
    assert s.DATA_DIR == mine and not s.data_awaits_move()
    # What is still in the old place stays in use rather than starting empty
    assert s.SQLITE_DB_PATH == old / "eios.db" and s.BM25_PERSIST_DIR == mine / "bm25"


def test_a_school_server_is_never_moved(places, no_paths_set):
    s = _settings(SATYANK_MODE="enterprise")
    assert s.DATA_DIR == places[0] and not s.data_awaits_move() and not df.needs_move("enterprise")


@pytest.mark.skipif(sys.platform != "win32", reason="the fallback folder is for Windows volumes without permissions")
def test_runtimes_installed_in_the_fallback_folder_survive_the_move(tmp_path, monkeypatch):
    from backend.app.config import settings
    from backend.app.services.coding import paths

    used = lambda: paths.runtimes_dir.__wrapped__()  # noqa: E731 - without the cache
    monkeypatch.setattr(paths, "_judge_dir", lambda folder, name, **k: folder)
    monkeypatch.setattr(paths, "_local_appdata", lambda: tmp_path)
    monkeypatch.setattr(settings, "CODE_RUNTIMES_DIR", tmp_path / "new")
    (tmp_path / "Satyank" / "runtimes" / ".downloads").mkdir(parents=True)
    assert used() == tmp_path / "new"
    (tmp_path / "Satyank" / "runtimes" / "gcc").mkdir()
    assert used() == tmp_path / "Satyank" / "runtimes"
    (tmp_path / "new" / "python").mkdir(parents=True)
    assert used() == tmp_path / "new"
