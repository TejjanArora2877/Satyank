"""
The judge: compile a submission once, run it on every test in a fresh folder, and decide
each test's verdict and the score. Nothing here touches the database; callers pass the
problem's tests and settings and get a Judgment back, with the facts needed to reproduce it.

Verdicts, in the order they are decided for each test:
    IE   the judge itself failed (retried once; never charged to the student)
    TLE  CPU time over the limit (a borderline one is run again and the faster run kept),
         or real time over 2 x limit + 1 s (the program is probably waiting for input)
    MLE  memory over the limit
    OLE  too much output (or too much written to files)
    RE   the program crashed or exited with a non-zero code
    AC / WA  decided by the checker
    CE   (the whole submission) the source did not compile or has a syntax error
    SK   not run, because an earlier test in an all-or-nothing group failed
    OK   ran without an answer to compare (Run with your own input)

Time limit for a language = base limit x the language's factor + the CPU time an empty
program takes in that language on this computer (measured once, see calibrate()).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import stat
import statistics
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from backend.app.config import settings

from . import checkers, paths
from .languages import registry
from .languages.registry import Language, LanguageUnavailable, SourceProblem
from .sandbox import Limits, RunResult, SandboxUnavailable, get_sandbox, selftest

logger = logging.getLogger(__name__)

EXCERPT_BYTES = 2048
RERUN_FACTOR = 1.5            # a TLE under 1.5 x the limit is run once more
CALIBRATION_RUNS = 5
COMPILE_OUTPUT_BYTES = 64 * 1024
EXTRA_WRITE_BYTES = 64 * 1024 * 1024
RESULT_FILE_PREFIX = "satyank_"   # a driver's answer file: the program's own stdout stays visible

VERDICT_TEXT = {
    "AC": "Accepted", "WA": "Wrong answer", "TLE": "Time limit exceeded", "MLE": "Memory limit exceeded",
    "OLE": "Output limit exceeded", "RE": "Runtime error", "CE": "Compilation error",
    "IE": "Judge error", "SK": "Skipped", "OK": "Ran",
}


class JudgeError(Exception):
    """The submission can't be judged at all (shown to the teacher or admin)."""


# ─── Inputs ──────────────────────────────────────────────────────────────────

@dataclass
class TestCase:
    name: str
    input_path: Optional[Path]           # None: empty input
    answer_path: Optional[Path] = None   # None: just run it (custom input)
    group: str = "main"


@dataclass
class TestGroup:
    name: str
    points: float = 100.0
    scoring: str = "proportional"        # or "all_or_nothing"


@dataclass
class CheckerSpec:
    kind: str = "tokens"                 # a built-in checker, or "custom"
    options: Dict[str, object] = field(default_factory=dict)
    source: Optional[str] = None         # custom: a testlib-style checker program
    language: str = "cpp"


@dataclass
class ProblemLimits:
    time_limit_ms: int = field(default_factory=lambda: settings.CODE_DEFAULT_TIME_LIMIT_MS)
    memory_mb: int = field(default_factory=lambda: settings.CODE_DEFAULT_MEMORY_MB)
    output_limit_mb: int = field(default_factory=lambda: settings.CODE_MAX_OUTPUT_MB)
    time_factors: Dict[str, float] = field(default_factory=dict)   # per-language overrides
    input_file: Optional[str] = None     # file I/O problems: read this file instead of stdin
    output_file: Optional[str] = None    # ... and write the answer to this one


@dataclass
class Program:
    """A program built around the student's code (function and SQL problems): the judge saves
    `main` as the language's source file and the other files next to it, instead of saving
    the student's code alone. A syntax check looks at `check_src` (the student's file)."""
    main: str
    files: Dict[str, str] = field(default_factory=dict)
    check_src: Optional[str] = None
    values: Dict[str, str] = field(default_factory=dict)   # placeholder overrides, e.g. {class}
    output_file: Optional[str] = None                     # where the program writes its answer


# ─── Results ─────────────────────────────────────────────────────────────────

@dataclass
class TestResult:
    name: str
    group: str
    verdict: str
    score: float = 0.0                   # 0..1 of this test
    cpu_ms: int = 0
    wall_ms: int = 0
    memory_kb: int = 0
    exit_code: Optional[int] = None
    message: str = ""
    stdout: str = ""                     # excerpt
    stderr: str = ""                     # excerpt (the end)
    runs: int = 0


@dataclass
class Judgment:
    verdict: str
    score: float = 0.0
    max_score: float = 0.0
    compile_output: str = ""
    message: str = ""
    tests: List[TestResult] = field(default_factory=list)
    language: str = ""
    toolchain: Dict[str, str] = field(default_factory=dict)
    limits: Dict[str, int] = field(default_factory=dict)
    sandbox: str = ""
    host: Dict[str, str] = field(default_factory=dict)
    compile_cached: bool = False
    duration_ms: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


# ─── Source text ─────────────────────────────────────────────────────────────

def decode_source(data: bytes, max_kb: Optional[int] = None) -> str:
    """Source bytes as text: UTF-8 (with or without BOM), UTF-16 with BOM, else Windows-1252."""
    max_kb = max_kb or settings.CODE_MAX_SOURCE_KB
    if len(data) > max_kb * 1024:
        raise SourceProblem(f"The source is larger than {max_kb} KB.")
    if data.startswith(b"\xef\xbb\xbf"):
        text = data[3:].decode("utf-8", errors="replace")
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            if b"\x00" in data:
                raise SourceProblem("This file isn't source code (it looks like a binary file).") from None
            text = data.decode("cp1252", errors="replace")
    if "\x00" in text:
        raise SourceProblem("This file isn't source code (it looks like a binary file).")
    if not text.strip():
        raise SourceProblem("The source is empty.")
    return text


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _excerpt(data: bytes, tail: bool = False, size: int = EXCERPT_BYTES) -> str:
    if len(data) > size:
        data = data[-size:] if tail else data[:size]
    return checkers.normalize(data).decode("utf-8", errors="replace")


def _clean_paths(text: str, *folders: Path) -> str:
    """Hides Satyank's folders in compiler messages ("C:\\...\\build\\main.cpp:3" -> "main.cpp:3")."""
    for folder in folders:
        for form in {str(folder), str(folder).replace("\\", "/")}:
            text = re.sub(re.escape(form) + r"[\\/]?", "", text, flags=re.IGNORECASE)
    runtimes = paths.runtimes_dir()
    for form in {str(runtimes), str(runtimes).replace("\\", "/")}:
        text = re.sub(re.escape(form) + r"[^\s:'\"]*", "<toolchain>", text, flags=re.IGNORECASE)
    return text


def _absolute_program(argv: List[str]) -> List[str]:
    return [os.path.normpath(argv[0])] + argv[1:]


def _host() -> Dict[str, str]:
    return {
        "os": platform.platform(terse=True),
        "machine": platform.machine(),
        "cpus": str(os.cpu_count() or 0),
        "host": hashlib.sha256(platform.node().encode()).hexdigest()[:12],
    }


def _job_dir(worker: int) -> Path:
    job = paths.runs_dir() / f"w{worker}" / uuid.uuid4().hex[:16]
    job.mkdir(parents=True)
    return job


# ─── Compiling ───────────────────────────────────────────────────────────────

@dataclass
class Build:
    ok: bool
    folder: Path
    values: Dict[str, str]
    output: str = ""
    cached: bool = False
    seconds: float = 0.0


def _cache_key(lang: Language, files: Dict[str, str]) -> str:
    h = hashlib.sha256()
    h.update(json.dumps({"lang": asdict(lang), "toolchain": registry.toolchain_versions(lang),
                         "platform": platform.machine(), "os": registry.OS_KEY}, sort_keys=True).encode())
    for name in sorted(files):
        h.update(name.encode() + b"\0" + files[name].encode("utf-8") + b"\0")
    return h.hexdigest()


def compile_source(code: str, lang: Language, build: Path, worker: int, memory_mb: int,
                   program: Optional[Program] = None) -> Build:
    """Writes the source into `build` and compiles (or syntax-checks) it in the sandbox."""
    sandbox = get_sandbox()
    if program is None:
        try:
            filename, extra = registry.source_layout(lang, code)
        except SourceProblem as exc:
            return Build(False, build, {}, output=str(exc))
        files = {filename: code}
    else:
        filename, extra = lang.source, program.values
        files = {filename: program.main, **program.files}
    values = registry.placeholder_values(filename, memory_mb, extra)
    values["build"] = str(build)
    files.update(registry.support_files(lang, "\n".join(files.values())))
    ext = os.path.splitext(filename)[1]
    values["srcs"] = "\0".join([filename] + sorted(n for n in files if n != filename and n.endswith(ext)
                                                   and ext in (".java", ".cs", ".kt")))
    for name, text in files.items():
        (build / name).parent.mkdir(parents=True, exist_ok=True)
        (build / name).write_text(text, encoding="utf-8", newline="")

    step = "compile" if lang.compiled else ("check" if lang.check else None)
    if step is None:
        return Build(True, build, values)

    key = _cache_key(lang, files)
    cached = paths.cache_dir() / key
    if lang.compiled and (cached / ".ok").is_file():
        shutil.copytree(cached, build, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".ok"))
        return Build(True, build, values, cached=True)

    timeout_ms = settings.CODE_COMPILE_TIMEOUT_S * 1000
    limits = Limits(cpu_ms=timeout_ms, wall_ms=timeout_ms * 2, memory_mb=lang.compile_memory_mb,
                    max_processes=32, max_output_bytes=COMPILE_OUTPUT_BYTES, max_stderr_bytes=COMPILE_OUTPUT_BYTES,
                    max_write_bytes=1024 * 1024 * 1024)
    step_values = dict(values, src=program.check_src) if program and program.check_src and step == "check" else values
    steps = registry.commands(lang, step_values) if step == "compile" else [registry.command(lang, step, step_values)]
    started = time.perf_counter()
    raw = b""
    for argv in steps:
        rr = sandbox.run(_absolute_program(argv), str(build), None, limits, registry.environment(lang, step_values),
                         registry.readable_dirs(lang), worker)
        raw += rr.stdout + rr.stderr
        if rr.status != "ok" or rr.exit_code != 0:
            break
    seconds = time.perf_counter() - started
    output = _clean_paths(raw.decode("utf-8", errors="replace"), build)
    output = checkers.normalize(output.encode()).decode().strip()
    if rr.status in ("cpu_limit", "wall_limit"):
        return Build(False, build, values, output=f"Compilation took longer than {settings.CODE_COMPILE_TIMEOUT_S} s.\n{output}".strip(), seconds=seconds)
    if rr.status == "memory_limit":
        return Build(False, build, values, output=f"The compiler ran out of memory ({lang.compile_memory_mb} MB).\n{output}".strip(), seconds=seconds)
    if rr.status != "ok" or rr.exit_code != 0:
        return Build(False, build, values, output=output or f"The compiler stopped with exit code {rr.exit_code}.", seconds=seconds)

    if lang.compiled:
        _store_in_cache(build, cached, files)
    return Build(True, build, values, output=output, seconds=seconds)


def _store_in_cache(build: Path, cached: Path, sources: Dict[str, str]) -> None:
    staging = cached.with_name(cached.name + f".{uuid.uuid4().hex[:8]}")
    try:
        # Links stay links: a link's target is never copied out of the sandbox's reach
        shutil.copytree(build, staging, symlinks=True, ignore=shutil.ignore_patterns(*sources))
        (staging / ".ok").write_text("", encoding="utf-8")
        staging.rename(cached)
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)  # another worker cached it first


# ─── Calibration ─────────────────────────────────────────────────────────────

EMPTY_PROGRAMS = {
    "c": "int main(void) { return 0; }\n",
    "cpp": "int main() { return 0; }\n",
    "java": "public class Main { public static void main(String[] args) { } }\n",
    "python": "pass\n",
    "javascript": "\n",
    "typescript": "const done: number = 0;\n",
    "sql": "SELECT 1;\n",
    "csharp": "class Program { static void Main() { } }\n",
    "go": "package main\n\nfunc main() {}\n",
    "rust": "fn main() {}\n",
    "kotlin": "fun main() {}\n",
    "php": "<?php\n",
    "ruby": "\n",
    "r": "invisible(0)\n",
    "bash": ":\n",
}


@dataclass
class Calibration:
    startup_cpu_ms: int
    startup_memory_kb: int
    samples: List[int]


_calibrations: Dict[Tuple[str, str], Calibration] = {}
_calibration_lock = threading.Lock()

# Optional persistent store (set at start-up): an object with load(key) -> Calibration | None
# and save(key, calibration). The key names the language, its toolchain and this computer.
calibration_store = None


def calibration_key(lang: Language) -> str:
    return json.dumps({"lang": lang.id, "toolchain": registry.toolchain_versions(lang), "host": _host()},
                      sort_keys=True)


def calibrate(lang: Language, worker: int = 0, cpu_core: Optional[int] = None, force: bool = False) -> Calibration:
    """CPU time and memory of an empty program in `lang` on this computer (median of 5 runs)."""
    key = (lang.id, json.dumps(registry.toolchain_versions(lang), sort_keys=True))
    with _calibration_lock:
        if key in _calibrations and not force:
            return _calibrations[key]
    if calibration_store is not None and not force:
        try:
            stored = calibration_store.load(calibration_key(lang))
        except Exception:  # noqa: BLE001 - a broken store only means measuring again
            logger.exception("Could not read the stored calibration")
            stored = None
        if stored is not None:
            with _calibration_lock:
                _calibrations[key] = stored
            return stored
    sandbox = get_sandbox()
    job = _job_dir(worker)
    try:
        build = job / "build"
        build.mkdir()
        sandbox.prepare_dir(str(build), worker, writable=True)
        b = compile_source(EMPTY_PROGRAMS[lang.family], lang, build, worker, settings.CODE_DEFAULT_MEMORY_MB)
        if not b.ok:
            raise JudgeError(f"An empty {lang.name} program did not compile here:\n{b.output}")
        sandbox.prepare_dir(str(build), worker, writable=False)
        work = job / "tests"
        work.mkdir()
        sandbox.prepare_dir(str(work), worker, writable=True)
        argv = _absolute_program(registry.command(lang, "run", b.values))
        limits = Limits(cpu_ms=10_000, wall_ms=20_000, max_processes=lang.run_processes,
                        cap_processes=lang.run_processes > 1, stack_mb=lang.stack_mb,
                        memory_mb=settings.CODE_DEFAULT_MEMORY_MB + lang.memory_extra_mb, cpu_core=cpu_core)
        cpu, mem = [], []
        for i in range(CALIBRATION_RUNS + 1):
            folder = work / str(i)
            folder.mkdir()
            # The program is in the build folder, which only the bind mounts (Linux) or the
            # profile (macOS) make readable: it must be listed, as when judging
            rr = sandbox.run(argv, str(folder), None, limits, registry.environment(lang, b.values),
                             registry.readable_dirs(lang) + [str(build)], worker)
            if rr.status != "ok" or rr.exit_code != 0:
                raise JudgeError(f"An empty {lang.name} program failed here ({rr.status}, exit code "
                                 f"{rr.exit_code}): {_excerpt(rr.stderr, tail=True)}")
            if i:  # the first run warms the file cache
                cpu.append(rr.cpu_ms)
                mem.append(rr.peak_memory_kb)
        result = Calibration(int(statistics.median(cpu)), int(statistics.median(mem)), cpu)
    finally:
        shutil.rmtree(job, ignore_errors=True)
    with _calibration_lock:
        _calibrations[key] = result
    if calibration_store is not None:
        try:
            calibration_store.save(calibration_key(lang), result)
        except Exception:  # noqa: BLE001
            logger.exception("Could not store the calibration")
    logger.info("Calibrated %s: start-up %d ms CPU, %d KB (samples %s)", lang.id,
                result.startup_cpu_ms, result.startup_memory_kb, result.samples)
    return result


@dataclass
class EffectiveLimits:
    time_ms: int          # the limit a test is judged against
    kill_ms: int          # CPU time at which the program is stopped
    wall_ms: int
    memory_mb: int        # what the student's program may use ({mem})
    sandbox_memory_mb: int
    output_bytes: int


def effective_limits(lang: Language, limits: ProblemLimits, calibration: Calibration) -> EffectiveLimits:
    factor = limits.time_factors.get(lang.id, lang.time_factor)
    time_ms = int(round(limits.time_limit_ms * factor)) + calibration.startup_cpu_ms
    kill_ms = int(time_ms * RERUN_FACTOR) + 50
    return EffectiveLimits(
        time_ms=time_ms,
        kill_ms=kill_ms,
        wall_ms=max(2 * time_ms + 1000, kill_ms + 1000),
        memory_mb=limits.memory_mb,
        sandbox_memory_mb=limits.memory_mb + lang.memory_extra_mb,
        output_bytes=int(limits.output_limit_mb * 1024 * 1024),
    )


# ─── Running one test ────────────────────────────────────────────────────────

MEMORY_ERRORS = {
    "java": ("java.lang.OutOfMemoryError",),
    "python": ("MemoryError",),
    "javascript": ("JavaScript heap out of memory", "Allocation failed - "),
    "typescript": ("JavaScript heap out of memory", "Allocation failed - "),
    "cpp": ("std::bad_alloc",),
    "c": (),
    "sql": ("MemoryError", "SQL error: out of memory"),
    # At its heap limit .NET may fail fast with just "Out of memory." (exit 0xE0434352)
    "csharp": ("System.OutOfMemoryException", "Out of memory."),
    "go": ("runtime: out of memory", "fatal error: out of memory"),
    "rust": ("memory allocation of",),
    "kotlin": ("java.lang.OutOfMemoryError",),
    "php": ("Allowed memory size of",),
    "ruby": ("failed to allocate memory (NoMemoryError)",),
    "r": ("cannot allocate vector of size",),
    "bash": (),
}


def _crash_message(lang: Language, rr: RunResult) -> str:
    stderr = checkers.normalize(rr.stderr).decode("utf-8", errors="replace")
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    detail = ""
    if lang.family == "java":
        for line in lines:
            m = re.search(r"(?:Exception in thread \"\S+\" )?((?:java|javax)\.[\w.$]+(?:Exception|Error)\b.*)", line)
            if m:
                detail = m.group(1)
                break
    elif lang.family == "python":
        for line in reversed(lines):
            if re.match(r"^[A-Za-z_][\w.]*(Error|Exception|Exit|Interrupt)\b", line):
                detail = line
                break
    elif lang.family in ("javascript", "typescript"):
        for line in lines:
            if re.match(r"^(\w*Error|Error)\b", line):
                detail = line
                break
    elif lang.family == "sql":
        detail = next((line for line in lines if line.startswith("SQL error")), "")
    elif lang.family == "kotlin":
        for line in lines:
            m = re.search(r"(?:Exception in thread \"\S+\" )?((?:java|javax|kotlin)\.[\w.$]+(?:Exception|Error)\b.*)", line)
            if m:
                detail = m.group(1)
                break
    elif lang.family == "csharp":
        detail = next((m.group(1) for line in lines if (m := re.match(r"^Unhandled exception\. (System\.\S+.*)", line))), "")
    elif lang.family == "go":
        detail = next((line for line in lines if line.startswith(("panic:", "fatal error:"))), "")
    elif lang.family == "rust":
        detail = next((line for line in lines if "panicked at" in line or line.startswith("memory allocation of")), "")
        idx = next((i for i, line in enumerate(lines) if "panicked at" in line), None)
        if idx is not None and idx + 1 < len(lines):
            detail = lines[idx + 1]   # the panic message follows the location line
    elif lang.family == "php":
        detail = next((line for line in lines if line.startswith(("PHP Fatal error", "Fatal error", "PHP Warning"))), "")
    elif lang.family == "ruby":
        detail = next((line for line in lines if re.search(r"\(\w*(Error|Exception)\)", line)), "")
    elif lang.family == "r":
        detail = next((line for line in lines if line.startswith("Error")), "")
    if any(sign in stderr for sign in ("StackOverflowError", "RecursionError", "Maximum call stack size exceeded",
                                       "Stack overflow.", "has overflowed its stack", "goroutine stack exceeds",
                                       "stack level too deep", "infinite recursion", "Maximum function nesting level")):
        reason = "Stack overflow (recursion too deep)"
    else:
        reason = rr.crash_reason or (f"The program exited with code {rr.exit_code}" if rr.exit_code is not None else "The program crashed")
    if detail and detail not in reason:
        return f"{reason}: {detail[:300]}"
    return reason


def _classify(lang: Language, rr: RunResult, eff: EffectiveLimits) -> Optional[Tuple[str, str]]:
    """(verdict, message) for a run that failed before its output can be checked, else None."""
    if rr.status == "cpu_limit" or (rr.status == "ok" and rr.cpu_ms > eff.time_ms):
        return "TLE", f"The program used more than {eff.time_ms / 1000:g} s of CPU time."
    if rr.status == "wall_limit":
        if rr.cpu_ms < eff.time_ms / 2:
            return "TLE", (f"The program ran for {eff.wall_ms / 1000:g} s without finishing while using little CPU: "
                           "it may be waiting for input that isn't there, or sleeping.")
        return "TLE", f"The program took longer than {eff.wall_ms / 1000:g} s."
    if rr.status == "memory_limit":
        return "MLE", f"The program needed more than {eff.memory_mb} MB of memory."
    if rr.status == "output_limit":
        return "OLE", f"The program wrote more than {eff.output_bytes // (1024 * 1024)} MB."
    if rr.status == "process_limit":
        if lang.run_processes > 1:
            return "RE", f"The program started more than {lang.run_processes} processes at once, which isn't allowed."
        return "RE", "The program tried to start another program, which isn't allowed."
    if rr.status != "ok":
        return "IE", f"Unexpected sandbox status {rr.status}"
    if rr.exit_code != 0:
        stderr = rr.stderr.decode("utf-8", errors="replace")
        if any(marker in stderr for marker in MEMORY_ERRORS.get(lang.family, ())):
            return "MLE", f"The program needed more than {eff.memory_mb} MB of memory."
        return "RE", _crash_message(lang, rr)
    return None


@dataclass
class _Context:
    lang: Language
    argv: List[str]
    env: Dict[str, str]
    readable: List[str]
    eff: EffectiveLimits
    limits: ProblemLimits
    checker: CheckerSpec
    checker_build: Optional[Build]
    work: Path
    worker: int
    cpu_core: Optional[int]
    excerpt_bytes: int = EXCERPT_BYTES
    keep_outputs: Optional[Path] = None


def _run_once(ctx: _Context, test: TestCase, index: int, attempt: int) -> Tuple[RunResult, Path]:
    sandbox = get_sandbox()
    folder = ctx.work / f"{index}-{attempt}"
    folder.mkdir()
    stdin_path = str(test.input_path) if test.input_path else None
    if ctx.limits.input_file:
        if test.input_path:
            shutil.copyfile(test.input_path, folder / ctx.limits.input_file)
        stdin_path = None
    limits = Limits(cpu_ms=ctx.eff.kill_ms, wall_ms=ctx.eff.wall_ms, memory_mb=ctx.eff.sandbox_memory_mb,
                    max_processes=ctx.lang.run_processes, cap_processes=ctx.lang.run_processes > 1,
                    stack_mb=ctx.lang.stack_mb,
                    max_output_bytes=ctx.eff.output_bytes,
                    max_write_bytes=ctx.eff.output_bytes + EXTRA_WRITE_BYTES, cpu_core=ctx.cpu_core,
                    limit_address_space=ctx.lang.family in ("c", "cpp", "rust"))
    rr = sandbox.run(ctx.argv, str(folder), stdin_path, limits, ctx.env, ctx.readable, ctx.worker)
    return rr, folder


def _program_output(ctx: _Context, rr: RunResult, folder: Path) -> Tuple[Optional[bytes], Optional[Tuple[str, str]]]:
    if not ctx.limits.output_file:
        return rr.stdout, None
    name = ctx.limits.output_file
    try:
        data = read_program_file(folder / name, ctx.eff.output_bytes)
    except FileNotFoundError:
        return None, ("WA", f"The program did not create {name}.")
    except PermissionError:
        return None, ("WA", f"{name} must be a file the program wrote, not a link to another file.")
    if data is None:
        return None, ("OLE", f"The program wrote more than {ctx.eff.output_bytes // (1024 * 1024)} MB.")
    return data, None


def read_program_file(path: Path, limit: int) -> Optional[bytes]:
    """Reads a file a sandboxed program made; None if it is over `limit` bytes.

    Satyank reads it outside the sandbox, with its own access. A symlink, junction or hard
    link made inside the sandbox would point that read at any file Satyank can open (its
    database, settings, hidden tests), so only a plain file with one name, inside the run
    folder, is read. FileNotFoundError if it is missing; PermissionError if it is a link.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise
    except OSError as exc:  # for example a name the file system can't hold
        raise FileNotFoundError(str(path)) from exc
    if not stat.S_ISREG(info.st_mode):
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0):
            raise PermissionError(str(path))
        raise FileNotFoundError(str(path))  # a folder or a device: no output file
    if info.st_nlink != 1 or getattr(info, "st_reparse_tag", 0):
        raise PermissionError(str(path))
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(path.parent):
        raise PermissionError(str(path))
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise PermissionError(str(path)) from exc  # replaced by a link since the check
    with os.fdopen(fd, "rb") as fh:
        opened = os.fstat(fh.fileno())
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise PermissionError(str(path))
        data = fh.read(limit + 1)
    return None if len(data) > limit else data


def _check(ctx: _Context, test: TestCase, index: int, output: bytes) -> checkers.CheckResult:
    expected = test.answer_path.read_bytes()
    if ctx.checker.kind != "custom":
        return checkers.run_builtin(ctx.checker.kind, expected, output, ctx.checker.options)
    # Custom checker: a program run in the sandbox as `checker input output answer`
    sandbox = get_sandbox()
    folder = ctx.work / f"{index}-checker"
    folder.mkdir()
    (folder / "input.txt").write_bytes(test.input_path.read_bytes() if test.input_path else b"")
    (folder / "output.txt").write_bytes(output)
    (folder / "answer.txt").write_bytes(expected)
    clang = registry.get(ctx.checker.language)
    argv = _absolute_program(registry.command(clang, "run", ctx.checker_build.values))
    argv += [str(folder / "input.txt"), str(folder / "output.txt"), str(folder / "answer.txt")]
    limits = Limits(cpu_ms=10_000, wall_ms=20_000, memory_mb=1024 + clang.memory_extra_mb, cpu_core=ctx.cpu_core)
    # The checker's build folder is outside the run folder: it must be made readable, as for the program
    rr = sandbox.run(argv, str(folder), None, limits, registry.environment(clang, ctx.checker_build.values),
                     registry.readable_dirs(clang) + [str(ctx.checker_build.folder)], ctx.worker)
    shutil.rmtree(folder, ignore_errors=True)
    if rr.status != "ok":
        raise ValueError(f"The checker stopped early ({rr.status}).")
    return checkers.read_custom_result(rr.exit_code, rr.stderr or rr.stdout)


def run_test(ctx: _Context, test: TestCase, index: int) -> TestResult:
    result = TestResult(name=test.name, group=test.group, verdict="IE")
    rr, folder = _run_once(ctx, test, index, 0)
    result.runs = 1
    failure = _classify(ctx.lang, rr, ctx.eff)
    if failure and failure[0] == "TLE" and rr.status == "ok":
        # Finished, but between the limit and 1.5 x: timing noise is likely; try once more
        rr2, folder2 = _run_once(ctx, test, index, 1)
        result.runs = 2
        if rr2.status == "ok" and rr2.cpu_ms < rr.cpu_ms:
            shutil.rmtree(folder, ignore_errors=True)
            rr, folder = rr2, folder2
            failure = _classify(ctx.lang, rr, ctx.eff)
        else:
            shutil.rmtree(folder2, ignore_errors=True)
    try:
        result.cpu_ms, result.wall_ms, result.memory_kb = rr.cpu_ms, rr.wall_ms, rr.peak_memory_kb
        result.exit_code = rr.exit_code
        result.stdout = _excerpt(rr.stdout, size=ctx.excerpt_bytes)
        result.stderr = _excerpt(rr.stderr, tail=True, size=ctx.excerpt_bytes)
        if failure:
            result.verdict, result.message = failure
            return result
        output, problem = _program_output(ctx, rr, folder)
        if problem:
            result.verdict, result.message = problem
            return result
        if ctx.limits.output_file and not ctx.limits.output_file.startswith(RESULT_FILE_PREFIX):
            result.stdout = _excerpt(output, size=ctx.excerpt_bytes)
        if ctx.keep_outputs is not None:
            # By position: a test's name is free text, never a path
            (ctx.keep_outputs / output_name(index)).write_bytes(output)
        if test.answer_path is None:
            result.verdict, result.score = "OK", 0.0
            return result
        check = _check(ctx, test, index, output)
        result.verdict = "AC" if check.accepted else "WA"
        result.score = check.score
        result.message = check.message
        return result
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ─── The whole submission ────────────────────────────────────────────────────

def judge(
    source: bytes,
    language_id: str,
    tests: List[TestCase],
    groups: Optional[List[TestGroup]] = None,
    checker: Optional[CheckerSpec] = None,
    limits: Optional[ProblemLimits] = None,
    worker: int = 0,
    cpu_core: Optional[int] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    program_builder: Optional[Callable[[str, Language], Program]] = None,
    keep_outputs: Optional[Path] = None,
    excerpt_bytes: int = EXCERPT_BYTES,
) -> Judgment:
    """Judges `source` on `tests`. program_builder turns the student's code into the program
    to run (function and SQL problems); keep_outputs, a folder, receives every test's full
    output as output_name(<its position>) (to generate answers from a reference solution)."""
    started = time.perf_counter()
    checker = checker or CheckerSpec()
    limits = limits or ProblemLimits()
    groups = groups or [TestGroup("main", 100.0)]
    group_by_name = {g.name: g for g in groups}
    for t in tests:
        if t.group not in group_by_name:
            raise JudgeError(f"Test {t.name} is in an unknown group {t.group!r}.")

    lang = registry.get(language_id)
    reason = registry.availability(lang)
    if reason:
        raise LanguageUnavailable(reason)
    selftest.require_safe()  # fail closed: never judge in a sandbox that failed its self-test
    sandbox = get_sandbox()
    judgment = Judgment(verdict="IE", language=lang.id, toolchain=registry.toolchain_versions(lang),
                        sandbox=sandbox.mode(), host=_host(),
                        max_score=sum(g.points for g in groups))
    try:
        code = decode_source(source)
        program = program_builder(code, lang) if program_builder else None
    except SourceProblem as exc:
        judgment.verdict, judgment.compile_output = "CE", str(exc)
        return judgment
    if program and program.output_file:
        limits = replace(limits, output_file=program.output_file)

    calibration = calibrate(lang, worker, cpu_core)
    eff = effective_limits(lang, limits, calibration)
    judgment.limits = {"time_ms": eff.time_ms, "memory_mb": eff.memory_mb, "wall_ms": eff.wall_ms,
                       "output_bytes": eff.output_bytes, "startup_ms": calibration.startup_cpu_ms}

    job = _job_dir(worker)
    try:
        build_dir = job / "build"
        build_dir.mkdir()
        sandbox.prepare_dir(str(build_dir), worker, writable=True)
        build = compile_source(code, lang, build_dir, worker, eff.memory_mb, program)
        judgment.compile_output, judgment.compile_cached = build.output, build.cached
        if not build.ok:
            judgment.verdict = "CE"
            return judgment
        sandbox.prepare_dir(str(build_dir), worker, writable=False)

        checker_build = None
        if checker.kind == "custom":
            checker_build = _build_checker(checker, job, worker)

        work = job / "tests"
        work.mkdir()
        sandbox.prepare_dir(str(work), worker, writable=True)
        ctx = _Context(
            lang=lang, argv=_absolute_program(registry.command(lang, "run", build.values)),
            env=registry.environment(lang, build.values), readable=registry.readable_dirs(lang) + [str(build_dir)],
            eff=eff, limits=limits, checker=checker, checker_build=checker_build, work=work,
            worker=worker, cpu_core=cpu_core, excerpt_bytes=excerpt_bytes, keep_outputs=keep_outputs,
        )
        failed_groups = set()
        for index, test in enumerate(tests):
            group = group_by_name[test.group]
            if group.scoring == "all_or_nothing" and group.name in failed_groups:
                judgment.tests.append(TestResult(name=test.name, group=test.group, verdict="SK",
                                                 message="Not run: an earlier test in this group failed."))
            else:
                judgment.tests.append(_run_with_retry(ctx, test, index))
                if judgment.tests[-1].verdict not in ("AC", "OK"):
                    failed_groups.add(group.name)
            if progress:
                progress(index + 1, len(tests))
    finally:
        shutil.rmtree(job, ignore_errors=True)

    _score(judgment, groups)
    judgment.duration_ms = int((time.perf_counter() - started) * 1000)
    return judgment


def _build_checker(checker: CheckerSpec, job: Path, worker: int) -> Build:
    if not checker.source:
        raise JudgeError("The custom checker has no source.")
    clang = registry.get(checker.language)
    reason = registry.availability(clang)
    if reason:
        raise JudgeError(f"The checker's language can't be used here: {reason}")
    folder = job / "checker"
    folder.mkdir()
    sandbox = get_sandbox()
    sandbox.prepare_dir(str(folder), worker, writable=True)
    build = compile_source(checker.source, clang, folder, worker, 1024)
    if not build.ok:
        raise JudgeError(f"The checker did not compile:\n{build.output}")
    sandbox.prepare_dir(str(folder), worker, writable=False)
    return build


def output_name(index: int) -> str:
    """The file keep_outputs gives the output of the test at `index` (its position in the list)."""
    return f"{index % RETRY_INDEX:05d}.out"


RETRY_INDEX = 100_000   # a retried test runs in folder index + RETRY_INDEX


def _run_with_retry(ctx: _Context, test: TestCase, index: int) -> TestResult:
    last_error = ""
    for attempt in range(2):
        try:
            result = run_test(ctx, test, index if attempt == 0 else index + RETRY_INDEX)
            if result.verdict != "IE":
                return result
            last_error = result.message
        except (SandboxUnavailable, OSError, ValueError) as exc:
            last_error = str(exc)
            logger.warning("Judge error on test %s (attempt %d): %s", test.name, attempt + 1, exc)
    return TestResult(name=test.name, group=test.group, verdict="IE",
                      message=f"The judge could not run this test: {last_error}")


def _score(judgment: Judgment, groups: List[TestGroup]) -> None:
    total = 0.0
    for group in groups:
        results = [t for t in judgment.tests if t.group == group.name]
        if not results:
            continue
        if group.scoring == "all_or_nothing":
            earned = group.points if all(t.verdict == "AC" for t in results) else 0.0
        else:
            earned = group.points * sum(t.score if t.verdict in ("AC", "WA") else 0.0 for t in results) / len(results)
        total += earned
    judgment.score = round(total, 4)
    verdicts = [t.verdict for t in judgment.tests if t.verdict != "SK"]
    if "IE" in verdicts:
        judgment.verdict = "IE"
        judgment.message = "The judge failed on at least one test; this submission is not charged."
    else:
        judgment.verdict = next((v for v in verdicts if v not in ("AC", "OK")), "OK" if "OK" in verdicts else "AC")
