"""
Backups of a running Satyank: python -m backend.manage backup (nightly from cron, a
systemd timer or Task Scheduler; see docs/enterprise.md).

Each backup is a folder satyank-<UTC time>/ holding:
    app.db       a consistent copy made with SQLite's backup API (safe while serving)
    uploads/     uploaded documents and student files
    coding/problems/   problems' tests, solutions and checkers
    chroma/, bm25/     the search indexes (rebuilt from app.db and uploads if they disagree:
                 the storage reconciler does that at startup)
Run folders and the compile cache are left out: they are rebuilt as needed.

To restore: stop Satyank, put app.db at SQLITE_DB_PATH and the folders back under
DATA_DIR (and CODE_WORK_DIR for coding/), then start it.
"""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from backend.app.config import settings

PREFIX = "satyank-"


def _copy_tree(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)


def create(to: Optional[str] = None, keep: int = 14) -> Path:
    root = Path(to) if to else settings.DATA_DIR / "backups"
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = root / f"{PREFIX}{stamp}"
    partial = root / f".{PREFIX}{stamp}.partial"
    partial.mkdir()
    src = sqlite3.connect(str(settings.SQLITE_DB_PATH), timeout=30)
    dst = sqlite3.connect(str(partial / "app.db"))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    _copy_tree(settings.UPLOADS_DIR, partial / "uploads")
    _copy_tree(settings.CODE_WORK_DIR / "problems", partial / "coding" / "problems")
    _copy_tree(settings.CHROMA_PERSIST_DIR, partial / "chroma")
    _copy_tree(settings.BM25_PERSIST_DIR, partial / "bm25")
    partial.rename(target)          # only complete backups carry the name
    if keep > 0:
        old = sorted(p for p in root.iterdir() if p.is_dir() and p.name.startswith(PREFIX))
        for p in old[:-keep]:
            shutil.rmtree(p, ignore_errors=True)
    return target
