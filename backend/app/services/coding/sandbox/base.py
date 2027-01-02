"""
What every sandbox backend offers: run one program with limits and report what happened.

A backend never decides the verdict (that is judge.py's job); it only measures and
enforces limits. Every backend must fail closed: if it cannot apply a limit or an
isolation rule it raises SandboxUnavailable instead of running the program anyway.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional


MAX_FILES = 10_000  # files and folders a run may create in its working folder


class SandboxUnavailable(RuntimeError):
    """The sandbox cannot run programs safely on this computer; judging must stay off."""


@dataclass
class Limits:
    cpu_ms: int                    # user + kernel CPU time of the whole process tree
    wall_ms: int                   # elapsed time, catches programs blocked or sleeping
    memory_mb: int                 # committed memory (Windows) / RSS+cache (Linux cgroup)
    max_processes: int = 1         # 1 for a test run; compilers need more
    max_output_bytes: int = 16 * 1024 * 1024   # stdout above this is OLE
    max_stderr_bytes: int = 64 * 1024          # kept for messages; the rest is dropped
    max_write_bytes: int = 80 * 1024 * 1024    # everything written (stdout and files) before OLE
    cpu_core: Optional[int] = None             # pin to one logical CPU (timing stability)
    stack_mb: int = 256                        # Linux/macOS: RLIMIT_STACK (Windows: set at link time)
    # Linux basic mode only: also cap the address space at memory_mb. Right for native code;
    # wrong for the JVM and V8, which reserve far more address space than they use.
    limit_address_space: bool = False
    # A student's program that may start processes (Bash, R): its process count is capped in
    # every mode. Windows' job and Linux's cgroup cap every run already; Linux basic mode adds
    # RLIMIT_NPROC inside the sandbox (counted per user namespace), and both basic Linux and
    # macOS stop the run when the watchdog sees more processes. Compilers are trusted and
    # left out: their threads would count against RLIMIT_NPROC.
    cap_processes: bool = False


@dataclass
class RunResult:
    # ok: exited by itself; cpu_limit / wall_limit / memory_limit / output_limit / process_limit:
    # stopped by the sandbox for that reason. A non-zero exit_code with status "ok" is a crash
    # or an error exit, for the judge to classify.
    status: str
    exit_code: Optional[int] = None
    cpu_ms: int = 0
    wall_ms: int = 0
    peak_memory_kb: int = 0
    stdout: bytes = b""
    stdout_truncated: bool = False
    stderr: bytes = b""
    crash_reason: str = ""         # readable reason for a crash exit code, if known
    details: Dict[str, str] = field(default_factory=dict)


class BoundedReader(threading.Thread):
    """Reads a pipe until EOF, keeping at most `limit` bytes; sets `overflowed` past it."""

    def __init__(self, fd: int, limit: int, keep_overflow: bool):
        super().__init__(daemon=True)
        self.fd = fd
        self.limit = limit
        self.keep_overflow = keep_overflow  # False: past the limit, stop reading (the program is killed)
        self.chunks: List[bytes] = []
        self.size = 0
        self.overflowed = False

    def run(self):
        try:
            while True:
                try:
                    chunk = os.read(self.fd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                room = self.limit - self.size
                if len(chunk) > room:
                    if room > 0:
                        self.chunks.append(chunk[:room])
                        self.size += room
                    self.overflowed = True
                    if not self.keep_overflow:
                        break
                    continue  # stderr: drain and drop the rest so the program never blocks
                self.chunks.append(chunk)
                self.size += len(chunk)
        finally:
            try:
                os.close(self.fd)
            except OSError:
                pass

    def data(self) -> bytes:
        return b"".join(self.chunks)


class Sandbox:
    """Interface implemented by windows.py, linux.py and macos.py."""

    name = "base"

    def run(
        self,
        argv: List[str],
        workdir: str,
        stdin_path: Optional[str],
        limits: Limits,
        env: Dict[str, str],
        readable_dirs: List[str],
        worker: int = 0,
    ) -> RunResult:
        """
        Runs argv with `workdir` as its only writable folder. `readable_dirs` are the
        folders it may read and execute from (the toolchain). stdin is the file at
        `stdin_path` (or empty). Satyank's own environment is never passed on: `env` is
        the whole environment the program sees.
        """
        raise NotImplementedError

    def prepare_dir(self, path: str, worker: int = 0, writable: bool = True) -> None:
        """Lets the given worker's sandbox (and no other) use `path`: read-write, or read-only
        when `writable` is False. Folders created inside it later inherit the same access."""

    def prepare_workdir(self, path: str, worker: int = 0) -> None:
        self.prepare_dir(path, worker, writable=True)

    def mode(self) -> str:
        """Short description recorded with each verdict, e.g. 'appcontainer+job'."""
        return self.name


def folder_usage(path: str) -> tuple:
    """(bytes, entries) under `path`; stops counting past MAX_FILES entries."""
    size = files = 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for entry in it:
                    files += 1
                    if files > MAX_FILES:
                        return size, files
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            size += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return size, files
