import os
from typing import BinaryIO

from fastapi import HTTPException, UploadFile

_CHUNK_BYTES = 1024 * 1024


def mb_to_bytes(mb: float) -> int:
    return int(mb * 1024 * 1024)


def _too_large(label: str, max_bytes: int) -> HTTPException:
    return HTTPException(
        status_code=413,  # Content Too Large
        detail=f"{label} is larger than the {max_bytes / (1024 * 1024):.0f} MB limit."
    )


def save_upload_limited(upload: UploadFile, dest_path: str, max_bytes: int, label: str = "The file") -> int:
    """
    Streams an upload to dest_path in 1 MB pieces and stops as soon as it exceeds max_bytes,
    removing the partial file. Returns the number of bytes written.
    """
    written = 0
    try:
        with open(dest_path, "wb") as out:
            while True:
                chunk = upload.file.read(_CHUNK_BYTES)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise _too_large(label, max_bytes)
                out.write(chunk)
    except BaseException:
        if os.path.exists(dest_path):
            os.remove(dest_path)
        raise
    return written


def read_upload_limited(upload: UploadFile, max_bytes: int, label: str = "The file") -> bytes:
    """Reads an upload into memory, refusing anything larger than max_bytes."""
    data = upload.file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise _too_large(label, max_bytes)
    return data


def copy_limited(src: BinaryIO, dst: BinaryIO, max_bytes: int) -> int:
    """
    Copies at most max_bytes from src to dst; returns the bytes copied, or -1 if src had more.
    Used for ZIP entries, whose declared size can't be trusted.
    """
    copied = 0
    while True:
        chunk = src.read(min(_CHUNK_BYTES, max_bytes - copied + 1))
        if not chunk:
            return copied
        copied += len(chunk)
        if copied > max_bytes:
            return -1
        dst.write(chunk)
