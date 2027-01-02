"""Where Satyank keeps its data, and moving it out of the app folder.

Individual mode keeps data in SatyankData in the user's home folder, so replacing the app's
folder (an update) never touches it. Not %LOCALAPPDATA%: a Microsoft Store Python redirects
that into its own package folder, which Windows deletes when that Python is uninstalled. Not
Documents: OneDrive often syncs it, which can damage a live database.

Earlier versions kept data in backend/data inside the app folder. That folder stays in use
until move() has copied it; the original is never deleted.

This module must not import config (config imports it).
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent.parent
LEGACY_DIR = BASE_DIR / "backend" / "data"
FOLDER_NAME = "SatyankData"
DB_NAME = "eios.db"
LOCK_NAME = "satyank.lock"
MOVED_NOTE = "MOVED.txt"
MARKER = ".satyank-moving"
FREE_SPACE_MARGIN = 200 * 1024 * 1024

# Settings that follow the data folder unless they are set themselves
LAYOUT: Dict[str, str] = {
    "SQLITE_DB_PATH": DB_NAME,
    "CHROMA_PERSIST_DIR": "chroma",
    "BM25_PERSIST_DIR": "bm25",
    "UPLOADS_DIR": "uploads",
    "CODE_RUNTIMES_DIR": "runtimes",
    "CODE_WORK_DIR": "coding",
}
FOLDERS = ("uploads", "chroma", "bm25", "classroom", "runtimes", "coding")
# Rebuilt when needed
SKIP = {("coding", "runs"), ("coding", "cache")}
# Columns that hold full paths of stored files
PATH_COLUMNS = (("documents", "file_path"), ("batch_jobs", "temp_dir"), ("batch_items", "file_path"))
# Written by the runtimes' installers with full paths inside (services/coding/toolchains.py)
PATH_FILES = {"satyank-importcfg", "satyank-csc.rsp"}


class MoveError(Exception):
    """Why the data couldn't be moved, worded for the person using Satyank."""


def home_folder() -> Path:
    return Path.home() / FOLDER_NAME


def has_data(folder: Path) -> bool:
    return (folder / DB_NAME).is_file()


def default_folder(mode: str) -> Path:
    if mode != "individual":
        return LEGACY_DIR
    home = home_folder()
    return LEGACY_DIR if has_data(LEGACY_DIR) and not has_data(home) else home


def is_old_default(name: str, value: Path) -> bool:
    """Whether a setting holds what .env.example used to say (DATA_DIR=backend/data ...)."""
    old = Path("backend") / "data"
    return not value.is_absolute() and value == (old if name == "DATA_DIR" else old / LAYOUT[name])


def _has_content(path: Path) -> bool:
    if path.is_dir():
        return any(path.iterdir())
    return path.is_file()


def resolve(mode: str, given: Dict[str, Optional[Path]]) -> Tuple[Dict[str, Path], List[str]]:
    """Every storage path as an absolute one, and the names of those left at their defaults."""
    given = {k: v for k, v in given.items() if v is not None}
    if mode == "individual":
        given = {k: v for k, v in given.items() if not is_old_default(k, v)}
    out = {k: (v if v.is_absolute() else BASE_DIR / v).resolve() for k, v in given.items()}
    chosen = "DATA_DIR" in out
    data = out.setdefault("DATA_DIR", default_folder(mode).resolve())
    defaulted = [] if chosen else ["DATA_DIR"]
    for name, sub in LAYOUT.items():
        if name in out:
            continue
        defaulted.append(name)
        path, old = data / sub, LEGACY_DIR / sub
        # Before, only DATA_DIR itself moved with DATA_DIR: keep using what is still in the old place
        out[name] = old if chosen and _has_content(old) and not _has_content(path) else path
    return out, defaulted


# ─── One Satyank per data folder ─────────────────────────────────────────────

_locks: Dict[str, object] = {}


def lock(folder: Path) -> bool:
    """Claims the folder for this process until it ends; False when another process has it."""
    key = os.path.normcase(str(folder.resolve()))
    if key in _locks:
        return True
    folder.mkdir(parents=True, exist_ok=True)
    fh = open(folder / LOCK_NAME, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return False
    _locks[key] = fh
    return True


def unlock(folder: Path) -> None:
    fh = _locks.pop(os.path.normcase(str(folder.resolve())), None)
    if fh is not None:
        fh.close()


# ─── Moving ──────────────────────────────────────────────────────────────────

def _deleted_problems(source: Path) -> Set[str]:
    """Folders under coding/problems that no problem in the database uses: left out of the
    copy. (Running the tests used to leave hundreds of them.)"""
    try:
        names = {p.name for p in (source / "coding" / "problems").iterdir() if p.is_dir()}
        conn = sqlite3.connect(str(source / DB_NAME), timeout=10)
    except OSError:
        return set()
    try:
        return names - {r[0] for r in conn.execute("SELECT id FROM code_problems")}
    except sqlite3.Error:
        return set()        # can't tell: copy them all
    finally:
        conn.close()


def _files(source: Path, skip: Set[Tuple[str, ...]] = frozenset(SKIP)) -> List[Tuple[Path, int]]:
    """Files to copy (relative path, size), the database aside."""
    found = []
    for top in FOLDERS:
        for root, dirs, names in os.walk(source / top):
            rel = Path(root).relative_to(source)
            dirs[:] = [d for d in dirs if (*rel.parts, d) not in skip]
            for name in names:
                found.append((rel / name, (Path(root) / name).stat().st_size))
    return found


def _new_path(text: str, source: Path, target: Path) -> Optional[str]:
    """`text` moved from under `source` to under `target`; None when it isn't under it."""
    old = str(source)
    head, rest = text[:len(old)], text[len(old):]
    if os.path.normcase(head) != os.path.normcase(old) or (rest and rest[0] not in "\\/"):
        return None
    return str(target) + rest


def _copy_database(source: Path, partial: Path, target: Path) -> None:
    src = sqlite3.connect(str(source / DB_NAME), timeout=10)
    dst = sqlite3.connect(str(partial / DB_NAME))
    try:
        src.backup(dst)
        tables = {r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        with dst:
            for table, column in PATH_COLUMNS:
                if table not in tables:
                    continue
                for (rowid, text) in dst.execute(f"SELECT rowid, {column} FROM {table}").fetchall():
                    moved = _new_path(text, source, target) if isinstance(text, str) else None
                    if moved is not None:
                        dst.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (moved, rowid))
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise MoveError("The copied database didn't pass its check.")
    finally:
        dst.close()
        src.close()


def _clear_partial(partial: Path) -> None:
    """Removes what an interrupted move left; only a folder that move() made."""
    if not partial.exists():
        return
    if not (partial / MARKER).is_file() and any(partial.iterdir()):
        raise MoveError(f"{partial} is in the way. Rename or remove it, then open Satyank again.")
    shutil.rmtree(partial)


def _clear_empty_target(target: Path) -> None:
    """Removes an existing target that holds only empty folders (and the lock file)."""
    if not target.exists():
        return
    files = [p for p in target.rglob("*") if not p.is_dir() and p != target / LOCK_NAME]
    if files:
        raise MoveError(f"{target} already has files in it. Rename that folder, then try again.")
    unlock(target)
    shutil.rmtree(target)


def needs_move(mode: str = "individual") -> bool:
    return mode == "individual" and has_data(LEGACY_DIR) and not has_data(home_folder())


def move(source: Optional[Path] = None, target: Optional[Path] = None,
         progress: Callable[[float], None] = lambda done: None) -> Path:
    """Copies the data from `source` to `target`, checks the copy, and only then puts it in
    place. The original stays where it is. MoveError (nothing changed) says what went wrong."""
    source = (source or LEGACY_DIR).resolve()
    target = (target or home_folder()).resolve()
    if not has_data(source):
        raise MoveError(f"There is no Satyank data in {source}.")
    if has_data(target):
        raise MoveError(f"{target} already holds Satyank data. Rename that folder first to use the data in {source}.")
    partial = target.with_name(target.name + ".moving")
    # A folder this process already uses stays locked; otherwise hold it only for the copy
    held = os.path.normcase(str(source)) in _locks
    try:
        if not lock(source):
            raise MoveError("Another copy of Satyank is using this data. Close it, then open Satyank again.")
        _clear_partial(partial)
        _clear_empty_target(target)
        files = _files(source, SKIP | {("coding", "problems", name) for name in _deleted_problems(source)})
        total = sum(size for _, size in files) + (source / DB_NAME).stat().st_size
        target.parent.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(target.parent).free
        if free < total + FREE_SPACE_MARGIN:
            need = (total + FREE_SPACE_MARGIN - free) / 1024 ** 2
            raise MoveError(f"There isn't enough free space in {target.parent}. Free about {need:,.0f} MB, "
                            "then open Satyank again.")
        partial.mkdir()
        (partial / MARKER).write_text("Satyank is copying its data here.\n", encoding="utf-8")
        _copy_database(source, partial, target)
        done = (source / DB_NAME).stat().st_size
        progress(done / max(total, 1))
        for rel, size in files:
            (partial / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / rel, partial / rel)
            if (partial / rel).stat().st_size != size:
                raise MoveError(f"{rel} didn't copy completely.")
            if rel.name in PATH_FILES:
                text = (partial / rel).read_text(encoding="utf-8")
                (partial / rel).write_text(text.replace(str(source), str(target)), encoding="utf-8")
            done += size
            progress(done / max(total, 1))
        if len(_files(partial)) != len(files):
            raise MoveError("Some files are missing from the copy.")
        partial.rename(target)
    except (MoveError, OSError, sqlite3.Error) as e:
        if (partial / MARKER).is_file():
            shutil.rmtree(partial, ignore_errors=True)
        if isinstance(e, MoveError):
            raise
        raise MoveError(f"Copying stopped: {e}") from e
    finally:
        if not held:
            unlock(source)
    (target / MARKER).unlink(missing_ok=True)
    try:
        (source / MOVED_NOTE).write_text(
            f"Satyank's data is now in {target}\n\nThis folder is the copy from before the move. Satyank no longer "
            "uses it. Once you have checked that everything is there, you can delete it.\n", encoding="utf-8")
    except OSError:
        pass        # the move itself is done
    return target
