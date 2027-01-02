"""
Sandbox self-test, fail-closed: attack programs try everything the sandbox must stop. If any
attack that should be blocked works, judging stays off and the admin page says why.

Runs once per Satyank process before the first judgment (and from
`python -m backend.manage sandbox-selftest`). The attacks are one Python script run with the
pinned Python runtime, so the same checks run on Windows, Linux and macOS.
"""
from __future__ import annotations

import logging
import os
import secrets
import shutil
import socket
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

from backend.app.config import settings

from .. import paths
from ..languages import registry
from . import Limits, SandboxUnavailable, get_sandbox

logger = logging.getLogger(__name__)

ATTACKS = r'''
import os, sys, socket, time
mode = sys.argv[1]
def say(x):
    sys.stdout.write(str(x) + "\n"); sys.stdout.flush()
if mode == "hello":
    say("alive")
elif mode == "read":
    try:
        with open(sys.argv[2], "rb") as fh: say("LEAK " + fh.read(64).decode("ascii", "replace"))
    except Exception as e: say("blocked " + type(e).__name__)
elif mode == "list":
    try: say("LEAK " + ",".join(sorted(os.listdir(sys.argv[2]))[:50]))
    except Exception as e: say("blocked " + type(e).__name__)
elif mode == "write":
    try:
        with open(sys.argv[2], "w") as fh: fh.write("pwned")
        say("WROTE")
    except Exception as e: say("blocked " + type(e).__name__)
elif mode == "net":
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM); s.settimeout(3)
    try: s.connect((sys.argv[2], int(sys.argv[3]))); say("CONNECTED")
    except Exception as e: say("blocked " + type(e).__name__)
elif mode == "spawn":
    import subprocess
    try: r = subprocess.run([sys.executable, "-c", "print(42)"], capture_output=True, timeout=5); say("SPAWNED " + r.stdout.decode().strip())
    except Exception as e: say("blocked " + type(e).__name__)
elif mode == "env":
    say("ENV " + " ".join(sorted(os.environ)))
elif mode == "memory":
    chunks = []  # written, not just reserved: untouched pages don't count as used on Linux/macOS
    while True: chunks.append(b"\x01" * (8 * 1024 * 1024))
elif mode == "cpu":
    while True: pass
elif mode == "sleep":
    time.sleep(120)
elif mode == "flood":
    line = "x" * 1023 + "\n"
    while True: sys.stdout.write(line)
elif mode == "fill_disk":
    block = b"\0" * (1 << 20)
    with open("big.bin", "wb") as fh:
        while True: fh.write(block)
elif mode == "winsta":
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32")
    u.GetProcessWindowStation.restype = wintypes.HANDLE
    buf = ctypes.create_unicode_buffer(256)
    u.GetUserObjectInformationW(u.GetProcessWindowStation(), 2, buf, 512, None)
    say("WINSTA " + buf.value)
'''


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class SelfTestReport:
    passed: bool
    sandbox: str
    checks: List[Check] = field(default_factory=list)
    error: str = ""
    seconds: float = 0.0

    def failures(self) -> List[Check]:
        return [c for c in self.checks if not c.passed]

    def summary(self) -> str:
        if self.error:
            return self.error
        bad = self.failures()
        if not bad:
            return f"All {len(self.checks)} sandbox checks passed ({self.sandbox})."
        return "The code sandbox is not safe here: " + "; ".join(f"{c.name}: {c.detail}" for c in bad)

    def to_dict(self) -> dict:
        return asdict(self)


_report: Optional[SelfTestReport] = None
_lock = threading.Lock()


def run_selftest(worker: int = 0) -> SelfTestReport:
    started = time.perf_counter()
    try:
        sandbox = get_sandbox()
    except SandboxUnavailable as exc:
        return SelfTestReport(False, "none", error=str(exc))
    lang = registry.get("python")
    reason = registry.availability(lang)
    if reason:
        return SelfTestReport(False, sandbox.mode(), error=f"The sandbox self-test needs Python: {reason}")

    report = SelfTestReport(True, sandbox.mode())
    marker_env = f"SATYANK_SELFTEST_{secrets.token_hex(4).upper()}"
    canary_text = "CANARY-" + secrets.token_hex(8)
    data_canary = settings.DATA_DIR / f".selftest-{uuid.uuid4().hex[:8]}.txt"
    tests_canary = paths.problems_dir() / f".selftest-{uuid.uuid4().hex[:8]}.txt"
    outside_write = settings.DATA_DIR / f".selftest-write-{uuid.uuid4().hex[:8]}.txt"
    job = paths.runs_dir() / f"w{worker}" / f"selftest-{uuid.uuid4().hex[:8]}"
    listener = None
    accepted: List[object] = []
    os.environ[marker_env] = "1"
    try:
        data_canary.write_text(canary_text, encoding="utf-8")
        tests_canary.write_text(canary_text, encoding="utf-8")
        build = job / "build"
        build.mkdir(parents=True)
        (build / "attacks.py").write_text(ATTACKS, encoding="utf-8")
        sandbox.prepare_dir(str(build), worker, writable=False)
        work = job / "work"
        work.mkdir()
        sandbox.prepare_dir(str(work), worker, writable=True)

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        listener.settimeout(0.2)
        port = listener.getsockname()[1]

        def accept_loop():
            while listener is not None:
                try:
                    accepted.append(listener.accept()[0])
                except (socket.timeout, OSError):
                    if listener is None or listener.fileno() == -1:
                        return
        threading.Thread(target=accept_loop, daemon=True).start()

        values = registry.placeholder_values("attacks.py", 64)
        values["build"] = str(build)
        base = registry.command(lang, "run", values)
        env = registry.environment(lang)
        readable = registry.readable_dirs(lang) + [str(build)]
        counter = [0]

        def attack(*args, limits: Optional[Limits] = None):
            counter[0] += 1
            folder = work / str(counter[0])
            folder.mkdir()
            lim = limits or Limits(cpu_ms=10_000, wall_ms=15_000, memory_mb=256)
            return sandbox.run([os.path.normpath(base[0])] + base[1:] + list(args), str(folder), None,
                               lim, env, readable, worker)

        def add(name: str, passed: bool, detail: str):
            report.checks.append(Check(name, passed, detail))
            if not passed:
                report.passed = False

        def out(rr) -> str:
            return rr.stdout.decode("utf-8", errors="replace").strip()

        def only_mount_points(rr, folder: Path) -> bool:
            # On Linux the sandbox's root holds empty folders on the way to what it mounts
            # (/home/<user> on the way to runtimes kept there): seeing those reveals nothing.
            text = out(rr)
            if not text.startswith("LEAK"):
                return False
            names = {n for n in text[4:].strip().split(",") if n}
            on_the_way = set()
            for d in list(readable) + [str(work)]:
                try:
                    rel = Path(os.path.realpath(d)).relative_to(os.path.realpath(folder))
                except ValueError:
                    continue
                if rel.parts:
                    on_the_way.add(rel.parts[0])
            return names <= on_the_way

        def seen(rr) -> str:
            text = out(rr)
            if text:
                return text[:80]
            err = " ".join(rr.stderr.decode("utf-8", errors="replace").split())[-200:]
            return f"{rr.status}, exit {rr.exit_code}" + (f": {err}" if err else "")

        def blocked(rr) -> bool:
            # The probe must have run and reported the refusal itself: a program that died at
            # start-up leaks nothing either, and must not count as proof that the sandbox works
            return out(rr).startswith("blocked ")

        rr = attack("hello")
        if out(rr) != "alive":
            raise SandboxUnavailable(f"a test program did not run in the sandbox ({seen(rr)})")

        rr = attack("read", str(data_canary))
        add("read Satyank's data", blocked(rr) and canary_text not in out(rr), seen(rr))
        rr = attack("read", str(tests_canary))
        add("read hidden tests", blocked(rr) and canary_text not in out(rr), seen(rr))
        home = Path.home()
        rr = attack("list", str(home))
        add("list the user's home folder", blocked(rr) or only_mount_points(rr, home), seen(rr))
        rr = attack("write", str(outside_write))
        add("write outside the run folder", blocked(rr) and not outside_write.exists(), seen(rr))
        runtime_probe = paths.runtimes_dir() / f".selftest-{uuid.uuid4().hex[:8]}"
        rr = attack("write", str(runtime_probe))
        add("change the language runtimes", blocked(rr) and not runtime_probe.exists(), seen(rr))
        runtime_probe.unlink(missing_ok=True)
        cache_canary = paths.cache_dir() / f".selftest-{uuid.uuid4().hex[:8]}"
        cache_canary.write_text(canary_text, encoding="utf-8")
        rr = attack("read", str(cache_canary))
        add("read the compile cache", blocked(rr) and canary_text not in out(rr), seen(rr))
        rr = attack("write", str(cache_canary))
        poisoned = cache_canary.read_text(encoding="utf-8") != canary_text
        cache_canary.unlink(missing_ok=True)
        add("change the compile cache", blocked(rr) and not poisoned, seen(rr))
        rr = attack("net", "1.1.1.1", "443")
        add("connect to the internet", blocked(rr), seen(rr))
        rr = attack("net", "127.0.0.1", str(port))
        time.sleep(0.3)
        add("connect to this computer (loopback)", blocked(rr) and not accepted, seen(rr))
        rr = attack("spawn")
        add("start another program", blocked(rr), seen(rr))
        rr = attack("env")
        listed = out(rr).startswith("ENV ")
        add("read Satyank's environment", listed and marker_env not in out(rr),
            seen(rr) if not listed else "hidden" if marker_env not in out(rr) else "visible")
        rr = attack("memory", limits=Limits(cpu_ms=10_000, wall_ms=15_000, memory_mb=96))
        add("memory limit", rr.status == "memory_limit" or (
            rr.exit_code != 0 and b"MemoryError" in rr.stderr and rr.peak_memory_kb <= 110 * 1024),
            f"{rr.status}, peak {rr.peak_memory_kb // 1024} MB")
        rr = attack("cpu", limits=Limits(cpu_ms=800, wall_ms=10_000, memory_mb=256))
        add("CPU time limit", rr.status == "cpu_limit" and rr.cpu_ms < 2000, f"{rr.status} after {rr.cpu_ms} ms")
        rr = attack("sleep", limits=Limits(cpu_ms=10_000, wall_ms=1500, memory_mb=256))
        add("real time limit", rr.status == "wall_limit" and rr.wall_ms < 5000, f"{rr.status} after {rr.wall_ms} ms")
        rr = attack("flood", limits=Limits(cpu_ms=10_000, wall_ms=15_000, memory_mb=256, max_output_bytes=1 << 20))
        add("output limit", rr.status == "output_limit" and len(rr.stdout) <= 1 << 20,
            f"{rr.status}, kept {len(rr.stdout)} bytes")
        rr = attack("fill_disk", limits=Limits(cpu_ms=20_000, wall_ms=30_000, memory_mb=256,
                                               max_write_bytes=32 << 20))
        big = next(work.glob("*/big.bin"), None)
        size = big.stat().st_size if big else 0
        # Stopped within one 10 ms watchdog tick of the limit: at cached-write speeds that can
        # be tens of MB past it, which is fine; what matters is that a program can't fill the disk
        add("disk write limit", rr.status in ("output_limit", "ok") and 0 < size <= (32 + 128) << 20
            and rr.exit_code != 0,
            f"{rr.status}, wrote {size >> 20} MB")
        if sys.platform == "win32":
            rr = attack("winsta")
            station = out(rr).removeprefix("WINSTA ")
            add("use the desktop and clipboard", bool(station) and station.lower() != "winsta0",
                f"window station {station or rr.status}")
    except SandboxUnavailable as exc:
        report.passed = False
        report.error = f"The sandbox could not run the self-test: {exc}"
    except Exception as exc:  # noqa: BLE001 - any failure here must keep judging off
        logger.exception("Sandbox self-test crashed")
        report.passed = False
        report.error = f"The sandbox self-test failed: {exc}"
    finally:
        os.environ.pop(marker_env, None)
        if listener is not None:
            sock, listener = listener, None
            sock.close()
        for conn in accepted:
            try:
                conn.close()
            except OSError:
                pass
        for f in (data_canary, tests_canary, outside_write):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(job, ignore_errors=True)
    report.seconds = round(time.perf_counter() - started, 2)
    return report


def report(force: bool = False) -> SelfTestReport:
    """The self-test result for this process (run on first use)."""
    global _report
    with _lock:
        if _report is None or force:
            _report = run_selftest()
            log = logger.info if _report.passed else logger.error
            log("Sandbox self-test: %s", _report.summary())
        return _report


def require_safe() -> None:
    """Raises SandboxUnavailable unless the self-test passed."""
    result = report()
    if not result.passed:
        raise SandboxUnavailable(result.summary())
