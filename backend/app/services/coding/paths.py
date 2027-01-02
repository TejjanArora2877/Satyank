"""
Where the judge keeps run folders, the compile cache and runtimes.

On Windows the sandbox grants access to a folder through its ACL, so these folders must be
on a volume that stores ACLs (NTFS, ReFS), and each gets an ACL of its own that inherits
nothing from its parent (see sandbox.windows.protect_dir). exFAT and FAT have no ACLs: an
AppContainer can't use anything on them. When the configured folder is on such a volume, the judge uses
%LOCALAPPDATA%\\Satyank instead (problem tests stay where they are configured, since only
Satyank reads them).
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
from functools import lru_cache
from pathlib import Path

from backend.app.config import settings

logger = logging.getLogger(__name__)

FILE_PERSISTENT_ACLS = 0x00000008


def volume_has_acls(path: Path) -> bool:
    if sys.platform != "win32":
        return True
    from ctypes import wintypes

    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    flags = wintypes.DWORD()
    fs_name = ctypes.create_unicode_buffer(64)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        root, None, 0, None, None, ctypes.byref(flags), fs_name, len(fs_name)
    )
    if not ok:
        return False
    return bool(flags.value & FILE_PERSISTENT_ACLS)


def _local_appdata() -> Path:
    """The real %LOCALAPPDATA%. A packaged (MSIX) Python, such as the Microsoft Store one,
    has its AppData writes silently redirected into its package folder, where other programs
    (icacls, the sandboxed process) don't see them; use that folder's real path instead."""
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
    if sys.platform != "win32":
        return base
    from ctypes import wintypes

    length = wintypes.UINT(0)
    get_name = ctypes.windll.kernel32.GetCurrentPackageFamilyName
    if get_name(ctypes.byref(length), None) != 122:  # ERROR_INSUFFICIENT_BUFFER: packaged
        return base
    buf = ctypes.create_unicode_buffer(length.value)
    if get_name(ctypes.byref(length), buf) != 0:
        return base
    return base / "Packages" / buf.value / "LocalCache" / "Local"


def _judge_dir(configured: Path, name: str, appcontainers_may_run: bool = False) -> Path:
    path = configured
    if not volume_has_acls(path):
        fallback = _local_appdata() / "Satyank" / name
        logger.warning(
            "%s is on a volume without file permissions (e.g. exFAT), where the code sandbox can't "
            "grant access; using %s instead.", configured, fallback
        )
        path = fallback
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        from .sandbox.windows import protect_dir

        protect_dir(str(path), appcontainers_may_run)
    return path


@lru_cache(maxsize=None)
def runs_dir() -> Path:
    return _judge_dir(settings.CODE_WORK_DIR / "runs", "runs")


@lru_cache(maxsize=None)
def cache_dir() -> Path:
    return _judge_dir(settings.CODE_WORK_DIR / "cache", "cache")


def _has_runtimes(folder: Path) -> bool:
    """Whether anything is installed there (.downloads and such don't count)."""
    try:
        return any(p.is_dir() and not p.name.startswith(".") for p in folder.iterdir())
    except OSError:
        return False


@lru_cache(maxsize=None)
def runtimes_dir() -> Path:
    configured = settings.CODE_RUNTIMES_DIR
    if sys.platform == "win32" and not _has_runtimes(configured):
        # Installed while the data was on a volume without permissions: still usable after the
        # data moved to one that has them, and several GB that needn't be downloaded again
        earlier = _local_appdata() / "Satyank" / "runtimes"
        if _has_runtimes(earlier):
            configured = earlier
    return _judge_dir(configured, "runtimes", appcontainers_may_run=True)


@lru_cache(maxsize=None)
def problems_dir() -> Path:
    """Problem statements and hidden tests: only Satyank reads them, never the sandbox."""
    path = settings.CODE_WORK_DIR / "problems"
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32" and volume_has_acls(path):
        from .sandbox.windows import protect_dir

        protect_dir(str(path))
    return path
