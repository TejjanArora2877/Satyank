"""
Linux sandbox: bubblewrap for isolation; cgroup v2 (accurate mode) or rlimits (basic mode)
for limits.

bubblewrap (`bwrap`, the sandbox Flatpak uses) runs the program in new user, PID, network,
IPC, UTS and mount namespaces with no capabilities: no network at all (loopback included),
no other processes visible, and a filesystem holding only the system's /usr, the runtimes,
the folders the judge names (read-only) and the run folder (read-write). Satyank's data,
home folders and the hidden tests are simply not there.

Limits:
  accurate mode, when Satyank runs in a delegated cgroup v2 subtree (systemd `Delegate=yes`):
    each run gets its own cgroup with memory.max (no swap), pids.max, CPU time read from
    cpu.stat and the peak from memory.peak; the whole cgroup is killed at a limit.
  basic mode, anywhere else (desktops, CI): rlimits set by prlimit(1) before bwrap starts
    (CPU seconds, file size, core dumps off, open files, stack, and address space for native
    code), a watchdog that sums the resident memory of the program's processes and checks
    CPU and real time, and CPU time from wait4() at the end.
In both modes a seccomp filter stops a test run from starting other processes (threads are
fine: the JVM and V8 need them), and a watchdog caps what the run folder may hold.
The mode is shown to admins and recorded with each verdict.
"""
from __future__ import annotations

import errno
import logging
import math
import os
import platform
import re
import shutil
import signal
import struct
import subprocess
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from .base import MAX_FILES, BoundedReader, Limits, RunResult, Sandbox, SandboxUnavailable, folder_usage

logger = logging.getLogger(__name__)

CGROUP_ROOT = Path("/sys/fs/cgroup")
WATCH_INTERVAL_S = 0.01
TREE_SCAN_EVERY = 5            # memory/disk checks every 5 ticks (50 ms)
# What abort() callers print first: a failed assert, an uncaught C++ exception
ABORT_MARKERS = (b"Assertion `", b"Assertion failed", b"terminate called", b"Aborted")
PAGE_KB = os.sysconf("SC_PAGE_SIZE") // 1024 if hasattr(os, "sysconf") else 4  # noqa: E501

# Built by name so this module also imports on Windows (its seccomp filter is tested there)
SIGNAL_REASONS = {getattr(signal, name): text for name, text in {
    "SIGSEGV": "Segmentation fault (invalid memory access, e.g. a null pointer or an array index out of range)",
    "SIGBUS": "Bus error (invalid memory access)",
    "SIGFPE": "Arithmetic error (e.g. integer division by zero)",
    "SIGABRT": "The program aborted (abort(), a failed assert or an uncaught C++ exception)",
    "SIGILL": "Illegal instruction",
    "SIGXFSZ": "A file the program wrote grew too large",
    "SIGXCPU": "CPU time limit reached",
    "SIGKILL": "The program was killed",
    "SIGPIPE": "Broken pipe",
    "SIGTRAP": "Trace/breakpoint trap (e.g. a failed sanitizer check)",
}.items() if hasattr(signal, name)}
SIGXCPU = getattr(signal, "SIGXCPU", 24)
SIGXFSZ = getattr(signal, "SIGXFSZ", 25)


# ─── seccomp: no new processes ───────────────────────────────────────────────
# A classic BPF program over struct seccomp_data {u32 nr; u32 arch; u64 ip; u64 args[6]}.

AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
SYSCALLS = {
    "x86_64": {"clone": 56, "fork": 57, "vfork": 58, "clone3": 435},
    "aarch64": {"clone": 220, "clone3": 435},
}
CLONE_THREAD = 0x00010000
X32_SYSCALL_BIT = 0x40000000
LINUX_EPERM, LINUX_ENOSYS = 1, 38   # Linux's numbers (Python's errno differs on Windows)
RET_ALLOW = 0x7FFF0000
RET_KILL_PROCESS = 0x80000000


def _ret_errno(code: int) -> int:
    return 0x00050000 | code


def no_new_processes_filter(machine: Optional[str] = None) -> bytes:
    """seccomp filter: fork/vfork fail with EPERM, clone only for threads, clone3 -> ENOSYS
    (its flags are in memory BPF can't read; libc then falls back to clone)."""
    machine = machine or platform.machine()
    if machine not in AUDIT_ARCH:
        raise SandboxUnavailable(f"The Linux sandbox has no process filter for {machine}.")
    nr = SYSCALLS[machine]
    LD_ABS, JEQ, JGE, JSET, RET = 0x20, 0x15, 0x35, 0x45, 0x06
    prog: List[tuple] = []

    def op(code, k, jt=0, jf=0):
        prog.append((code, jt, jf, k))

    op(LD_ABS, 4)                                   # arch
    op(JEQ, AUDIT_ARCH[machine], 1, 0)
    op(RET, RET_KILL_PROCESS)
    op(LD_ABS, 0)                                   # syscall number
    if machine == "x86_64":
        op(JGE, X32_SYSCALL_BIT, 0, 1)              # x32 ABI: refuse outright
        op(RET, _ret_errno(LINUX_EPERM))
    op(JEQ, nr["clone3"], 0, 1)
    op(RET, _ret_errno(LINUX_ENOSYS))
    for name in ("fork", "vfork"):
        if name in nr:
            op(JEQ, nr[name], 0, 1)
            op(RET, _ret_errno(LINUX_EPERM))
    op(JEQ, nr["clone"], 0, 3)                      # not clone: allow
    op(LD_ABS, 16)                                  # args[0] (flags), low 32 bits
    op(JSET, CLONE_THREAD, 1, 0)                    # a thread: allow
    op(RET, _ret_errno(LINUX_EPERM))
    op(RET, RET_ALLOW)
    return b"".join(struct.pack("<HBBI", *ins) for ins in prog)


def _bwrap_version(bwrap: str) -> tuple:
    try:
        out = subprocess.run([bwrap, "--version"], capture_output=True, text=True, timeout=10).stdout
        m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out)
        return tuple(int(x or 0) for x in m.groups()) if m else (0, 0, 0)
    except (OSError, subprocess.SubprocessError):
        return (0, 0, 0)


def _write(path: Path, text: str) -> None:
    with open(path, "w") as fh:
        fh.write(text)


class _Cgroups:
    """A delegated cgroup v2 subtree Satyank may manage, or None when there is none."""

    def __init__(self, parent: Path):
        self.parent = parent  # <our cgroup>/satyank-judge; runs are created under it

    @classmethod
    def setup(cls) -> Optional["_Cgroups"]:
        try:
            line = next(ln for ln in Path("/proc/self/cgroup").read_text().splitlines() if ln.startswith("0::"))
        except (OSError, StopIteration):
            return None
        base = CGROUP_ROOT / line[3:].lstrip("/")
        try:
            controllers = (base / "cgroup.controllers").read_text().split()
            if not {"memory", "pids", "cpu"} <= set(controllers):
                return None
            if not os.access(base / "cgroup.procs", os.W_OK) or not os.access(base / "cgroup.subtree_control", os.W_OK):
                return None
            # cgroup v2's "no internal processes" rule: move Satyank into a leaf first, then
            # enable the controllers for the subtree the runs live in.
            leaf = base / "satyank-main"
            leaf.mkdir(exist_ok=True)
            _write(leaf / "cgroup.procs", str(os.getpid()))
            _write(base / "cgroup.subtree_control", "+memory +pids +cpu")
            parent = base / "satyank-judge"
            parent.mkdir(exist_ok=True)
            _write(parent / "cgroup.subtree_control", "+memory +pids +cpu")
            probe = parent / f"probe-{uuid.uuid4().hex[:8]}"
            probe.mkdir()
            ok = (probe / "memory.max").exists() and (probe / "pids.max").exists()
            probe.rmdir()
            return cls(parent) if ok else None
        except OSError as exc:
            logger.info("cgroup v2 delegation not available (%s); using basic limits", exc)
            return None

    def create(self, limits: Limits) -> Path:
        group = self.parent / f"run-{uuid.uuid4().hex[:12]}"
        group.mkdir()
        _write(group / "memory.max", str(limits.memory_mb * 1024 * 1024))
        if (group / "memory.swap.max").exists():
            _write(group / "memory.swap.max", "0")
        if (group / "memory.oom.group").exists():
            _write(group / "memory.oom.group", "1")
        _write(group / "pids.max", str(max(1, limits.max_processes) + 2))  # + bwrap and its init
        return group

    @staticmethod
    def cpu_ms(group: Path) -> int:
        try:
            for line in (group / "cpu.stat").read_text().splitlines():
                if line.startswith("usage_usec "):
                    return int(line.split()[1]) // 1000
        except OSError:
            pass
        return 0

    @staticmethod
    def peak_kb(group: Path) -> Optional[int]:
        try:
            return int((group / "memory.peak").read_text()) // 1024
        except (OSError, ValueError):
            return None

    @staticmethod
    def oom_killed(group: Path) -> bool:
        try:
            for line in (group / "memory.events").read_text().splitlines():
                key, _, value = line.partition(" ")
                if key in ("oom_kill", "oom_group_kill") and int(value) > 0:
                    return True
        except (OSError, ValueError):
            pass
        return False

    @staticmethod
    def pids_limited(group: Path) -> bool:
        try:
            for line in (group / "pids.events").read_text().splitlines():
                key, _, value = line.partition(" ")
                if key == "max" and int(value) > 0:
                    return True
        except (OSError, ValueError):
            pass
        return False

    @staticmethod
    def kill(group: Path) -> None:
        try:
            _write(group / "cgroup.kill", "1")
            return
        except OSError:
            pass
        try:
            for pid in (group / "cgroup.procs").read_text().split():
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
        except OSError:
            pass

    @staticmethod
    def remove(group: Path) -> None:
        for _ in range(50):
            try:
                group.rmdir()
                return
            except OSError as exc:
                if exc.errno != errno.EBUSY:
                    return
                time.sleep(0.01)


def _children(pid: int) -> List[int]:
    found = []
    try:
        for tid in os.listdir(f"/proc/{pid}/task"):
            try:
                with open(f"/proc/{pid}/task/{tid}/children") as fh:
                    found.extend(int(x) for x in fh.read().split())
            except OSError:
                pass
    except OSError:
        pass
    return found


def _tree(pid: int) -> List[int]:
    out, stack = [], [pid]
    while stack and len(out) < 256:
        p = stack.pop()
        out.append(p)
        stack.extend(_children(p))
    return out


def _rss_kb(pids: List[int]) -> int:
    total = 0
    for p in pids:
        try:
            with open(f"/proc/{p}/statm") as fh:
                total += int(fh.read().split()[1]) * PAGE_KB
        except (OSError, ValueError, IndexError):
            pass
    return total


class LinuxSandbox(Sandbox):
    name = "linux-bwrap"

    def __init__(self):
        self.bwrap = shutil.which("bwrap")
        if not self.bwrap:
            raise SandboxUnavailable("The code sandbox needs bubblewrap: install the `bubblewrap` package "
                                     "(apt install bubblewrap / dnf install bubblewrap).")
        self.prlimit = shutil.which("prlimit")
        if not self.prlimit:
            raise SandboxUnavailable("The code sandbox needs prlimit (part of util-linux).")
        self.version = _bwrap_version(self.bwrap)
        self.cgroups = _Cgroups.setup()
        self.seccomp = no_new_processes_filter()
        self.system_dirs = [d for d in ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32") if os.path.exists(d)]

    def mode(self) -> str:
        return "bwrap+cgroup" if self.cgroups else "bwrap+rlimit"

    def prepare_dir(self, path: str, worker: int = 0, writable: bool = True) -> None:
        # Bind mounts decide access (read-write for the run folder, read-only otherwise);
        # the folder only has to be readable by Satyank's own user.
        os.chmod(path, 0o755 if not writable else 0o700)

    def _bwrap_args(self, argv: List[str], workdir: str, readable_dirs: List[str], env: Dict[str, str],
                    seccomp_fd: Optional[int], as_pid_1: bool = False) -> List[str]:
        args = [self.bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
                "--clearenv", "--hostname", "judge"]
        if as_pid_1:
            # The program is PID 1 of its namespace and bwrap's own child, so bwrap waits for it
            # and its CPU time and peak memory reach wait4(). With bwrap's reaper as PID 1 they
            # are lost: the reaper is killed once the program's exit code is passed on.
            args.append("--as-pid-1")
        if self.version >= (0, 8, 0):
            # No nested user namespaces inside the sandbox. bwrap insists on an explicit
            # --unshare-user here: the one implied by --unshare-all is only "try".
            args += ["--unshare-user", "--disable-userns"]
        for d in self.system_dirs:
            if os.path.islink(d):
                args += ["--symlink", os.readlink(d), d]
            else:
                args += ["--ro-bind", d, d]
        for f in ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/alternatives", "/etc/localtime"):
            if os.path.exists(f):
                args += ["--ro-bind", f, f]
        # /dev is a small tmpfs: read-only so nothing can be stored in it (device nodes still
        # work). /tmp is the run folder itself, so the folder watchdog counts what goes there.
        args += ["--proc", "/proc", "--dev", "/dev", "--remount-ro", "/dev", "--bind", workdir, "/tmp"]
        for d in readable_dirs:
            real = os.path.realpath(d)
            args += ["--ro-bind", real, real]
            if real != d:
                args += ["--ro-bind", real, d]
        args += ["--bind", workdir, workdir, "--chdir", workdir]
        # The root is bwrap's own tmpfs, holding the folders it made for the mounts above.
        # Read-only, so a program can't fill memory with files outside the run folder (the
        # mounts under it keep their own modes).
        args += ["--remount-ro", "/"]
        for key, value in env.items():
            args += ["--setenv", key, value]
        args += ["--setenv", "TMPDIR", "/tmp"]
        if seccomp_fd is not None:
            args += ["--seccomp", str(seccomp_fd)]
        args += ["--"] + argv
        return args

    def _prlimit_args(self, limits: Limits) -> List[str]:
        cpu_s = max(1, math.ceil(limits.cpu_ms / 1000)) + 1   # backstop; the watchdog acts first
        args = [self.prlimit, f"--cpu={cpu_s}", "--core=0", f"--fsize={limits.max_write_bytes}",
                "--nofile=256", f"--stack={limits.stack_mb * 1024 * 1024}"]
        if limits.limit_address_space and not self.cgroups:
            args.append(f"--as={(limits.memory_mb + 32) * 1024 * 1024}")
        return args + ["--"]

    def run(self, argv: List[str], workdir: str, stdin_path: Optional[str], limits: Limits,
            env: Dict[str, str], readable_dirs: List[str], worker: int = 0) -> RunResult:
        env = dict(env)
        env.setdefault("PATH", "/usr/bin:/bin")
        seccomp_r = None
        if limits.max_processes <= 1:
            seccomp_r, seccomp_w = os.pipe()
            os.write(seccomp_w, self.seccomp)
            os.close(seccomp_w)
        # One process (a run, not a compile): nothing else to reap, so no reaper is needed
        as_pid_1 = limits.max_processes <= 1
        if limits.cap_processes and limits.max_processes > 1 and not self.cgroups:
            # Set inside the sandbox, after bwrap made its user namespace, the limit counts only
            # the sandbox's own processes (Linux 5.14+; older kernels count all of the user's,
            # so forks fail: safe, if unhelpful)
            argv = [self.prlimit, f"--nproc={limits.max_processes}", "--"] + list(argv)
        command = self._prlimit_args(limits) + self._bwrap_args(argv, workdir, readable_dirs, env, seccomp_r, as_pid_1)
        group = self.cgroups.create(limits) if self.cgroups else None
        if group is not None:
            # Join the run's cgroup before anything else starts, then become prlimit -> bwrap
            command = ["/bin/sh", "-c", 'echo $$ > "$0" && exec "$@"', str(group / "cgroup.procs")] + command
        if limits.cpu_core is not None:
            command = ["taskset", "-c", str(limits.cpu_core)] + command if shutil.which("taskset") else command

        stdin = open(stdin_path if stdin_path else os.devnull, "rb")
        try:
            proc = subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    close_fds=True, pass_fds=(seccomp_r,) if seccomp_r is not None else (),
                                    start_new_session=True, cwd="/")
        except OSError as exc:
            if group is not None:
                _Cgroups.remove(group)
            raise SandboxUnavailable(f"Could not start the sandbox: {exc}") from exc
        finally:
            stdin.close()
            if seccomp_r is not None:
                os.close(seccomp_r)
        out_reader = BoundedReader(os.dup(proc.stdout.fileno()), limits.max_output_bytes, keep_overflow=False)
        err_reader = BoundedReader(os.dup(proc.stderr.fileno()), limits.max_stderr_bytes, keep_overflow=True)
        proc.stdout.close()
        proc.stderr.close()
        out_reader.start()
        err_reader.start()

        status = "ok"
        peak_rss = 0
        cpu_ms = 0
        watched_cpu_ms = 0
        start = time.perf_counter()
        tick = 0
        rusage = None
        wait_status = None

        def stop():
            if group is not None:
                _Cgroups.kill(group)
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
                wall_ms = int((time.perf_counter() - start) * 1000)
                if group is not None:
                    cpu_ms = _Cgroups.cpu_ms(group)
                elif tick % TREE_SCAN_EVERY == 0:  # basic mode: walk the process tree every 50 ms
                    pids = _tree(proc.pid)
                    rss = _rss_kb(pids[1:])  # not prlimit/bwrap's own
                    peak_rss = max(peak_rss, rss)
                    if rss > limits.memory_mb * 1024:
                        status = "memory_limit"
                    elif limits.cap_processes and len(pids) > limits.max_processes + 3:  # + prlimit, bwrap, its init
                        status = "process_limit"
                    cpu_ms = self._tree_cpu_ms(pids)
                watched_cpu_ms = max(watched_cpu_ms, cpu_ms)
                if tick % TREE_SCAN_EVERY == 0 and status == "ok":
                    size, files = folder_usage(workdir)
                    if size > limits.max_write_bytes or files > MAX_FILES:
                        status = "output_limit"
                if status == "ok":
                    if cpu_ms > limits.cpu_ms:
                        status = "cpu_limit"
                    elif wall_ms > limits.wall_ms:
                        status = "wall_limit"
                    elif out_reader.overflowed:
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
            proc.returncode = 0  # reaped by us; keep Popen from waiting again

        wall_ms = int((time.perf_counter() - start) * 1000)
        out_reader.join(5)
        err_reader.join(5)

        # A program killed at a limit is never waited for inside the sandbox, so wait4() lacks
        # its time: the watchdog's own reading is then the measure
        cpu_ms = max(int((rusage.ru_utime + rusage.ru_stime) * 1000) if rusage else 0, watched_cpu_ms)
        peak_kb = int(rusage.ru_maxrss) if rusage else 0
        if group is not None:
            cpu_ms = max(cpu_ms, _Cgroups.cpu_ms(group))
            cg_peak = _Cgroups.peak_kb(group)
            if cg_peak is not None:
                peak_kb = cg_peak
            if status == "ok" and _Cgroups.oom_killed(group):
                status = "memory_limit"
            if status == "ok" and _Cgroups.pids_limited(group):
                status = "process_limit"
            _Cgroups.remove(group)
        else:
            peak_kb = max(peak_kb, peak_rss)

        exit_code, reason = self._exit(wait_status)
        stderr = err_reader.data()
        if as_pid_1 and exit_code == 128 + signal.SIGSEGV and any(m in stderr for m in ABORT_MARKERS):
            # PID 1 ignores the SIGABRT it sends itself, so abort() falls back to a faulting
            # instruction; the message it printed says what really happened
            exit_code, reason = 128 + signal.SIGABRT, SIGNAL_REASONS[signal.SIGABRT]
        if status == "ok" and exit_code == 1 and stderr.startswith(b"bwrap:"):
            # bubblewrap itself failed before the program started
            message = stderr[:300].decode("utf-8", errors="replace").strip()
            hint = ""
            if b"uid map" in stderr or b"Permission denied" in stderr or b"namespace" in stderr:
                hint = (" Unprivileged user namespaces seem to be blocked; on Ubuntu 24.04 and later run "
                        "`sysctl kernel.apparmor_restrict_unprivileged_userns=0` (or install an AppArmor "
                        "profile for bwrap).")
            raise SandboxUnavailable(f"bubblewrap could not create the sandbox: {message}.{hint}")
        if status == "ok" and out_reader.overflowed:
            status = "output_limit"
        if status == "ok" and exit_code is not None and exit_code - 128 == SIGXCPU:
            status = "cpu_limit"
        if status == "ok" and exit_code is not None and exit_code - 128 == SIGXFSZ:
            status = "output_limit"
        if (status == "ok" and exit_code not in (0, None) and limits.limit_address_space
                and group is None and peak_kb >= 0.8 * limits.memory_mb * 1024):
            status = "memory_limit"  # basic mode: malloc refused by RLIMIT_AS near the limit
        return RunResult(
            status=status,
            exit_code=exit_code,
            cpu_ms=cpu_ms,
            wall_ms=wall_ms,
            peak_memory_kb=peak_kb,
            stdout=out_reader.data(),
            stdout_truncated=out_reader.overflowed,
            stderr=stderr,
            crash_reason=reason,
            details={"mode": self.mode()},
        )

    @staticmethod
    def _tree_cpu_ms(pids: List[int]) -> int:
        ticks = os.sysconf("SC_CLK_TCK")
        total = 0
        for p in pids:
            try:
                with open(f"/proc/{p}/stat") as fh:
                    fields = fh.read().rsplit(")", 1)[1].split()
                total += int(fields[11]) + int(fields[12])  # utime, stime
            except (OSError, ValueError, IndexError):
                pass
        return total * 1000 // ticks

    @staticmethod
    def _exit(wait_status) -> tuple:
        if wait_status is None:
            return None, ""
        if os.WIFSIGNALED(wait_status):
            sig = os.WTERMSIG(wait_status)
            return 128 + sig, SIGNAL_REASONS.get(sig, f"Killed by signal {sig}")
        code = os.WEXITSTATUS(wait_status)
        # bwrap reports a program killed by a signal as 128 + the signal number
        if code > 128 and (code - 128) in SIGNAL_REASONS:
            return code, SIGNAL_REASONS[code - 128]
        return code, ""
