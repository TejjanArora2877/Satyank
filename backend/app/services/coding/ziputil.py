"""Reading uploaded ZIP archives safely (tests, packages, students' code).

Every entry is checked before anything is written: no absolute paths, drive letters or
".." parts; hidden files, folders and macOS metadata are skipped; the number of files and
the bytes actually written are capped (a declared size can lie, so the copy itself counts).
Paths inside the archive are kept, with "/" separators, so folder names can carry meaning
(a student's name, a test group).
"""
from __future__ import annotations

import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import List

from backend.app.errors import UserFacingError

SKIPPED_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
DRIVE = re.compile(r"^[A-Za-z]:")


@dataclass
class Entry:
    path: str        # inside the archive, "/"-separated, e.g. "asha/A.cpp"
    file: Path       # where it was extracted
    size: int


def _clean_path(raw: str) -> str:
    name = raw.replace("\\", "/")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if name.startswith("/") or DRIVE.match(name) or ".." in parts:
        raise UserFacingError(f"The archive contains an unsafe path: “{raw}”.")
    return "/".join(parts)


def _skipped(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return (any(p.startswith(".") or p == "__MACOSX" for p in parts)
            or parts[-1].lower() in SKIPPED_NAMES)


def extract(zip_path: Path, dest: Path, max_files: int, max_total_bytes: int, max_file_bytes: int) -> List[Entry]:
    if not zipfile.is_zipfile(zip_path):
        raise UserFacingError("The file is not a ZIP archive.")
    dest.mkdir(parents=True, exist_ok=True)
    entries: List[Entry] = []
    total = 0
    try:
        with zipfile.ZipFile(zip_path) as archive:
            infos = archive.infolist()
            for info in infos:
                path = _clean_path(info.filename)
                if info.is_dir() or not path or _skipped(path):
                    continue
                if info.flag_bits & 0x1:
                    raise UserFacingError("The archive is password-protected.")
                if len(entries) >= max_files:
                    raise UserFacingError(f"The archive has more than {max_files} files.")
                target = dest / f"{len(entries):05d}"
                written = 0
                with archive.open(info) as src, open(target, "wb") as out:
                    while True:
                        chunk = src.read(1 << 20)
                        if not chunk:
                            break
                        written += len(chunk)
                        total += len(chunk)
                        if written > max_file_bytes:
                            raise UserFacingError(f"“{path}” is larger than {max_file_bytes // (1 << 20)} MB.")
                        if total > max_total_bytes:
                            raise UserFacingError(f"The archive holds more than {max_total_bytes // (1 << 20)} MB.")
                        out.write(chunk)
                entries.append(Entry(path, target, written))
    except zipfile.BadZipFile as exc:
        raise UserFacingError("The ZIP archive is damaged or could not be read.") from exc
    except (RuntimeError, NotImplementedError) as exc:  # encrypted or unsupported compression
        raise UserFacingError(f"The archive could not be read: {exc}") from exc
    return entries


def natural_key(text: str):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


def remove_tree(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)


def safe_stem(name: str) -> str:
    return os.path.splitext(PurePosixPath(name).name)[0]
