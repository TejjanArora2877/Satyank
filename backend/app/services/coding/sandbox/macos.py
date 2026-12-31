"""
macOS sandbox: Seatbelt (sandbox-exec) for isolation, rlimits and a watchdog for limits.

The Seatbelt profile denies everything by default, then allows: running programs only from
the runtimes, the developer tools and the run folder; reading system libraries, the runtimes,
the folders the judge names and the run folder; writing only the run folder; no network at
all; and, for a test run, no new processes (threads are fine). Satyank's data, the user's
files and the hidden tests can't be read.

Limits: a small launcher (Satyank's own Python) sets rlimits (CPU seconds as a backstop,
file size, no core dumps, open files, stack) and becomes sandbox-exec. A watchdog reads each
process's CPU time and memory footprint through libproc every 10 ms (macOS ignores
RLIMIT_AS, so memory is enforced here), checks real time, and caps the run folder's size.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import logging
import math
import os
import signal
import subprocess
import sys
import time
from typing import Dict, List, Optional

from .base import MAX_FILES, BoundedReader, Limits, RunResult, Sandbox, SandboxUnavailable, folder_usage

logger = logging.getLogger(__name__)

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
WATCH_INTERVAL_S = 0.01
FOLDER_SCAN_EVERY = 5
RUSAGE_INFO_V2 = 2
PROC_PPID_ONLY = 6

SIGNAL_REASONS = {getattr(signal, name): text for name, text in {
    "SIGSEGV": "Segmentation fault (invalid memory access, e.g. a null pointer or an array index out of range)",
    "SIGBUS": "Bus error (invalid memory access, e.g. a null pointer or a stack overflow)",
    "SIGFPE": "Arithmetic error (e.g. integer division by zero)",
    "SIGABRT": "The program aborted (abort(), a failed assert or an uncaught C++ exception)",
    "SIGILL": "Illegal instruction",
    "SIGXFSZ": "A file the program wrote grew too large",
    "SIGXCPU": "CPU time limit reached",
    "SIGKILL": "The program was killed",
    "SIGPIPE": "Broken pipe",
    "SIGTRAP": "Trace/breakpoint trap",
    "SIGSYS": "The program made a call the sandbox does not allow",
}.items() if hasattr(signal, name)}

# Runs before the program: set limits, then become sandbox-exec (rlimits survive exec)
LAUNCHER = r"""
import json, os, resource, sys
spec = json.loads(sys.argv[1])
for name, value in spec["rlimits"].items():
    which = getattr(resource, name)
    # A hard limit can only go down: one already below ours is stricter, so it stays
    hard = resource.getrlimit(which)[1]
    if hard != resource.RLIM_INFINITY and (value == resource.RLIM_INFINITY or value > hard):
        value = hard
    try:
        resource.setrlimit(which, (value, value))
    except (ValueError, OSError):
        # macOS refuses a stack above its kernel maximum (64 MB) even when the hard limit
        # reads unlimited; a smaller stack is only less room, never less safety. Other
        # limits fail closed.
        if name != "RLIMIT_STACK":
            raise
os.execv(spec["argv"][0], spec["argv"])
"""


class _RusageInfoV2(ctypes.Structure):
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
        "ri_user_time", "ri_system_time", "ri_pkg_idle_wkups", "ri_interrupt_wkups", "ri_pageins",
        "ri_wired_size", "ri_resident_size", "ri_phys_footprint", "ri_proc_start_abstime",
        "ri_proc_exit_abstime", "ri_child_user_time", "ri_child_system_time", "ri_child_pkg_idle_wkups",
        "ri_child_interrupt_wkups", "ri_child_pageins", "ri_child_elapsed_abstime",
        "ri_diskio_bytesread", "ri_diskio_byteswritten")]


class _Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


def _sb_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _real(path: str) -> str:
    return os.path.realpath(path)  # Seatbelt matches resolved paths (/var -> /private/var)


class MacSandbox(Sandbox):
    name = "macos-seatbelt"

    def __init__(self):
        if not os.path.exists(SANDBOX_EXEC):
            raise SandboxUnavailable("This version of macOS has no sandbox-exec; the code sandbox can't run.")
        try:
            libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib", use_errno=True)
            libc = ctypes.CDLL(ctypes.util.find_library("c") or "/usr/lib/libSystem.B.dylib", use_errno=True)
        except OSError as exc:
            raise SandboxUnavailable(f"Could not load libproc: {exc}") from exc
        self.proc_pid_rusage = libproc.proc_pid_rusage
        self.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        self.proc_listpids = libproc.proc_listpids
        self.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        tb = _Timebase()
        libc.mach_timebase_info(ctypes.byref(tb))
        self.ns_per_tick = tb.numer / tb.denom if tb.denom else 1.0
        self.launcher_python = self._launcher_python()
        self.dev_roots = self._developer_roots()

    @staticmethod
    def _launcher_python() -> str:
        if not getattr(sys, "frozen", False):
            return sys.executable
        from ..toolchains import runtime_home  # packaged app: use the pinned Python
        home = runtime_home("python")
        if home is None:
            raise SandboxUnavailable("The code sandbox needs the Python runtime: run "
                                     "`python -m backend.manage runtimes install python`.")
        return str(home / "bin" / "python3")

    @staticmethod
    def _developer_roots() -> List[str]:
        roots = []
        for path in ("/Library/Developer/CommandLineTools", "/Applications/Xcode.app/Contents/Developer"):
            if os.path.isdir(path):
                roots.append(_real(path))
        try:
            out = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, text=True, timeout=10).stdout.strip()
            if out and os.path.isdir(out):
                roots.append(_real(out))
        except (OSError, subprocess.SubprocessError):
            pass
        return sorted(set(roots))

    def mode(self) -> str:
        return "seatbelt+rlimit"

    def prepare_dir(self, path: str, worker: int = 0, writable: bool = True) -> None:
        os.chmod(path, 0o700)  # the profile decides what the program may write

    # ── profile ──────────────────────────────────────────────────────────────

    def _profile(self, argv: List[str], workdir: str, readable_dirs: List[str], allow_fork: bool) -> str:
        work = _real(workdir)
        readable = [_real(d) for d in readable_dirs] + self.dev_roots
        exec_paths = readable + [work, _real(os.path.dirname(argv[0]))] + ["/usr/bin", "/bin"] * allow_fork
        sub = lambda paths: " ".join(f"(subpath {_sb_string(p)})" for p in paths)  # noqa: E731
        rules = [
            "(version 1)",
            "(deny default)",
            '(import "system.sb")',
            f"(allow process-exec {sub(sorted(set(exec_paths)))})",
            f"(allow file-read* {sub(sorted(set(readable + [work])))} "
            '(subpath "/usr/lib") (subpath "/usr/share") (subpath "/System/Library") '
            '(subpath "/private/var/db/dyld") (subpath "/private/var/db/timezone") '
            '(literal "/dev/null") (literal "/dev/zero") (literal "/dev/random") (literal "/dev/urandom") '
            '(literal "/private/etc/localtime"))',
            "(allow file-read-metadata)",
            # dyld maps the runtimes' own libraries (libpython, extension modules, the JDK's
            # .dylibs) as executable; system.sb only allows that for system paths
            f"(allow file-map-executable {sub(sorted(set(exec_paths)))})",
            f'(allow file-write* (subpath {_sb_string(work)}) (literal "/dev/null"))',
            "(allow sysctl-read)",
            "(allow signal (target self))",
            "(deny network*)",
        ]
        if allow_fork:
            rules.append("(allow process-fork)")
            rules.append("(allow signal (target children))")
        else:
            rules.append("(deny process-fork)")
        return "\n".join(rules)

    # ── watchdog helpers ─────────────────────────────────────────────────────

    def _children(self, pid: int) -> List[int]:
        buf = (ctypes.c_int * 512)()
        n = self.proc_listpids(PROC_PPID_ONLY, pid, buf, ctypes.sizeof(buf))
        return [buf[i] for i in range(max(0, n) // ctypes.sizeof(ctypes.c_int)) if buf[i] > 0]

    def _tree(self, pid: int) -> List[int]:
        out, stack = [], [pid]
        while stack and len(out) < 256:
            p = stack.pop()
            out.append(p)
            stack.extend(self._children(p))
        return out

    def _usage(self, pids: List[int]) -> tuple:
        cpu_ns = footprint = 0
        info = _RusageInfoV2()
        for p in pids:
            if self.proc_pid_rusage(p, RUSAGE_INFO_V2, ctypes.byref(info)) == 0:
                cpu_ns += (info.ri_user_time + info.ri_system_time) * self.ns_per_tick
                footprint += info.ri_phys_footprint
        return int(cpu_ns // 1_000_000), footprint // 1024

    # ── run ──────────────────────────────────────────────────────────────────

    def run(self, argv: List[str], workdir: str, stdin_path: Optional[str], limits: Limits,
            env: Dict[str, str], readable_dirs: List[str], worker: int = 0) -> RunResult:
        env = dict(env)
        env.setdefault("PATH", "/usr/bin:/bin")
        env["TMPDIR"] = _real(workdir) + "/"
        profile = self._profile(argv, workdir, readable_dirs, allow_fork=limits.max_processes > 1)
        cpu_s = max(1, math.ceil(limits.cpu_ms / 1000)) + 1
        spec = {
            "rlimits": {
                "RLIMIT_CPU": cpu_s,
                "RLIMIT_FSIZE": limits.max_write_bytes,
                "RLIMIT_CORE": 0,
                "RLIMIT_NOFILE": 256,
                "RLIMIT_STACK": min(limits.stack_mb, 512) * 1024 * 1024,
            },
            "argv": [SANDBOX_EXEC, "-p", profile, "--"] + argv,
        }
        command = [self.launcher_python, "-I", "-S", "-c", LAUNCHER, json.dumps(spec)]

        stdin = open(stdin_path if stdin_path else os.devnull, "rb")
        try:
            proc = subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    close_fds=True, start_new_session=True, cwd=workdir, env=env)
        except OSError as exc:
            raise SandboxUnavailable(f"Could not start the sandbox: {exc}") from exc
        finally:
            stdin.close()
        out_reader = BoundedReader(os.dup(proc.stdout.fileno()), limits.max_output_bytes, keep_overflow=False)
        err_reader = BoundedReader(os.dup(proc.stderr.fileno()), limits.max_stderr_bytes, keep_overflow=True)
        proc.stdout.close()
        proc.stderr.close()
        out_reader.start()
        err_reader.start()

        status = "ok"
        peak_kb = 0
        cpu_live = 0
        tick = 0
        start = time.perf_counter()
        wait_status = rusage = None
        pids: List[int] = [proc.pid]

        def stop():
            for p in reversed(self._tree(proc.pid)):
                try:
                    os.kill(p, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        try:
            while True:
                pid, wait_status, rusage = os.wait4(proc.pid, os.WNOHANG)
                if pid == proc.pid:
                    break
                tick += 1
                pids = self._tree(proc.pid)
                cpu_live, footprint = self._usage(pids)
                peak_kb = max(peak_kb, footprint)
                wall_ms = int((time.perf_counter() - start) * 1000)
                if footprint > limits.memory_mb * 1024:
                    status = "memory_limit"
                elif limits.cap_processes and len(pids) > limits.max_processes:
                    status = "process_limit"
                elif cpu_live > limits.cpu_ms:
                    status = "cpu_limit"
                elif wall_ms > limits.wall_ms:
                    status = "wall_limit"
                elif out_reader.overflowed:
                    status = "output_limit"
                elif tick % FOLDER_SCAN_EVERY == 0:
                    size, files = folder_usage(workdir)
                    if size > limits.max_write_bytes or files > MAX_FILES:
                        status = "output_limit"
                if status != "ok":
                    stop()
                    _, wait_status, rusage = os.wait4(proc.pid, 0)
                    break
                time.sleep(WATCH_INTERVAL_S)
        finally:
            if wait_status is None:
                stop()
                try:
                    _, wait_status, rusage = os.wait4(proc.pid, 0)
                except ChildProcessError:
                    pass
            proc.returncode = 0

        wall_ms = int((time.perf_counter() - start) * 1000)
        out_reader.join(5)
        err_reader.join(5)
        cpu_ms = int((rusage.ru_utime + rusage.ru_stime) * 1000) if rusage else cpu_live
        cpu_ms = max(cpu_ms, cpu_live)
        if rusage:
            peak_kb = max(peak_kb, int(rusage.ru_maxrss) // 1024)  # bytes on macOS
        exit_code, reason = None, ""
        if wait_status is not None:
            if os.WIFSIGNALED(wait_status):
                sig = os.WTERMSIG(wait_status)
                exit_code, reason = 128 + sig, SIGNAL_REASONS.get(sig, f"Killed by signal {sig}")
                if status == "ok" and sig == getattr(signal, "SIGXCPU", -1):
                    status = "cpu_limit"
                if status == "ok" and sig == getattr(signal, "SIGXFSZ", -1):
                    status = "output_limit"
            else:
                exit_code = os.WEXITSTATUS(wait_status)
        if status == "ok" and out_reader.overflowed:
            status = "output_limit"
        stderr = err_reader.data()
        if status == "ok" and exit_code == 65 and b"sandbox-exec:" in stderr[:200]:
            raise SandboxUnavailable(f"sandbox-exec refused the profile: {stderr[:300].decode(errors='replace')}")
        return RunResult(status=status, exit_code=exit_code, cpu_ms=cpu_ms, wall_ms=wall_ms,
                         peak_memory_kb=peak_kb, stdout=out_reader.data(), stdout_truncated=out_reader.overflowed,
                         stderr=stderr, crash_reason=reason, details={"mode": self.mode()})
