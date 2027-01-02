"""
Language profiles (profiles.toml) resolved for this computer.

A profile becomes usable when every runtime it needs is installed: the pinned builds from
toolchains.py, or on Linux/macOS the system C/C++ compiler, whose version is checked here.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .. import toolchains

PROFILES_FILE = Path(__file__).with_name("profiles.toml")
INCLUDE_DIR = Path(__file__).with_name("include")   # headers copied next to C/C++ sources
SQL_RUNNER = Path(__file__).parent.parent / "drivers" / "sql_runner.py"
NATIVE_STACK_BYTES = 256 * 1024 * 1024
MIN_SYSTEM_GCC = 12
MIN_APPLE_CLANG = 15

OS_KEY = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
EXE = ".exe" if OS_KEY == "windows" else ""


class LanguageUnavailable(Exception):
    """The language can't be used here; the message says why (shown to teachers and admins)."""


@dataclass
class Language:
    id: str
    name: str
    family: str
    extensions: List[str]
    source: str
    runtimes: List[str]
    run: List[str]
    compile: Optional[List[str]] = None
    check: Optional[List[str]] = None
    env: Dict[str, str] = field(default_factory=dict)
    time_factor: float = 1.0
    memory_extra_mb: int = 0
    compile_memory_mb: int = 1024
    run_processes: int = 1    # processes a test run may have (Bash runs other programs; Rscript starts R)
    stack_mb: int = 256       # RLIMIT_STACK for test runs on Linux and macOS
    editor: str = ""

    @property
    def compiled(self) -> bool:
        return self.compile is not None

    @property
    def compile_steps(self) -> List[List[str]]:
        """The compile commands, run in order (Go compiles, then links)."""
        if self.compile is None:
            return []
        return self.compile if self.compile and isinstance(self.compile[0], list) else [self.compile]


@lru_cache(maxsize=1)
def _raw_profiles() -> Dict[str, dict]:
    with open(PROFILES_FILE, "rb") as fh:
        data = tomllib.load(fh)
    merged = {}
    for lang_id, spec in data["languages"].items():
        base = {k: v for k, v in spec.items() if k not in ("windows", "linux", "macos")}
        base.update(spec.get(OS_KEY, {}))
        merged[lang_id] = base
    return merged


def all_languages() -> Dict[str, Language]:
    return {lang_id: Language(id=lang_id, **spec) for lang_id, spec in _raw_profiles().items()}


def get(lang_id: str) -> Language:
    langs = all_languages()
    if lang_id not in langs:
        raise LanguageUnavailable(f"Unknown language {lang_id!r}.")
    return langs[lang_id]


def for_extension(filename: str) -> Optional[Language]:
    ext = os.path.splitext(filename)[1].lower()
    for lang in all_languages().values():
        if ext in lang.extensions:
            return lang
    return None


# ---------------------------------------------------------------------------
# Runtimes

def _version_tuple(text: str) -> Tuple[int, ...]:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    return tuple(int(x) for x in m.groups() if x) if m else ()


@lru_cache(maxsize=None)
def _system_compiler() -> Tuple[Path, str]:
    """(bin folder, version) of the system C/C++ compiler on Linux/macOS."""
    if OS_KEY == "macos":
        # /usr/bin/clang++ is an xcrun shim that writes caches outside the sandbox: use the
        # real compiler it points to (SDKROOT, see environment(), tells it where the SDK is)
        try:
            clang = subprocess.run(["/usr/bin/xcrun", "--find", "clang++"], capture_output=True, text=True,
                                   timeout=60).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            clang = ""
        if not clang or not os.path.exists(clang):
            raise LanguageUnavailable("C and C++ need Apple's command line tools: run `xcode-select --install`.")
        out = subprocess.run([clang, "--version"], capture_output=True, text=True, timeout=30).stdout
        if "Apple clang" not in out:
            raise LanguageUnavailable(f"/usr/bin/clang++ is not Apple clang: {out.splitlines()[:1]}")
        ver = _version_tuple(out)
        if not ver or ver[0] < MIN_APPLE_CLANG:
            raise LanguageUnavailable(f"Apple clang {MIN_APPLE_CLANG} or later is needed (found {out.splitlines()[0]}).")
        return Path(clang).parent, out.splitlines()[0].strip()
    gpp = shutil.which("g++", path="/usr/bin:/usr/local/bin")
    gcc = shutil.which("gcc", path="/usr/bin:/usr/local/bin")
    if not gpp or not gcc or Path(gpp).parent != Path(gcc).parent:
        raise LanguageUnavailable("C and C++ need GCC: install build-essential (Debian/Ubuntu) or gcc-c++ and glibc-static.")
    out = subprocess.run([gpp, "-dumpfullversion"], capture_output=True, text=True, timeout=30).stdout.strip()
    ver = _version_tuple(out)
    if not ver or ver[0] < MIN_SYSTEM_GCC:
        raise LanguageUnavailable(f"GCC {MIN_SYSTEM_GCC} or later is needed (found {out or 'unknown'}).")
    return Path(gpp).parent, f"gcc {out}"


@lru_cache(maxsize=None)
def _macos_sdk() -> str:
    try:
        return subprocess.run(["/usr/bin/xcrun", "--show-sdk-path"], capture_output=True, text=True,
                              timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


@lru_cache(maxsize=None)
def _system_runtime(name: str) -> Tuple[Path, str]:
    """(bin folder, version) of a runtime this OS provides (PHP, Ruby, R, Bash on Linux/macOS)."""
    spec = toolchains.system_runtime(name)
    for folder in spec.paths:
        if all(os.access(os.path.join(folder, prog), os.X_OK) for prog in spec.programs):
            break
    else:
        raise LanguageUnavailable(f"{spec.title} isn't installed: {spec.hint}")
    try:
        done = subprocess.run([os.path.join(folder, spec.programs[0]), *spec.version_args],
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise LanguageUnavailable(f"{spec.title} didn't start: {exc}")
    text = (done.stdout + "\n" + done.stderr).strip()
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    ver = _version_tuple(text)
    if spec.min_version and (not ver or ver < _version_tuple(spec.min_version)):
        raise LanguageUnavailable(f"{spec.title} {spec.min_version} or later is needed (found {first or 'unknown'}).")
    return Path(folder), first[:120]


def _is_system(name: str) -> bool:
    if name == "gcc":
        return OS_KEY != "windows"
    return toolchains.artifact(name) is None and toolchains.system_runtime(name) is not None


def runtime_bin(name: str) -> Path:
    """Folder holding runtime `name`'s programs."""
    if name == "gcc" and OS_KEY != "windows":
        return _system_compiler()[0]
    art = toolchains.artifact(name)
    if art is None:
        if toolchains.system_runtime(name) is not None:
            return _system_runtime(name)[0]
        raise LanguageUnavailable(toolchains.unavailable_reason(name)
                                  or f"{name} is not available on {toolchains.platform_key()}.")
    home = toolchains.runtime_home(name)
    if home is None:
        missing = art.title
        raise LanguageUnavailable(
            f"{missing} is not installed. Run `python -m backend.manage runtimes install {name}`."
        )
    if name in ("python", "node") and OS_KEY == "windows":
        return home  # python.exe / node.exe sit at the top of the Windows builds
    return home / art.bin if art.bin else home


def runtime_home(name: str) -> Path:
    if name == "gcc" and OS_KEY != "windows":
        return _system_compiler()[0].parent
    if _is_system(name):
        return _system_runtime(name)[0].parent
    runtime_bin(name)  # raises a helpful error when missing
    return toolchains.runtime_home(name)


def runtime_version(name: str) -> str:
    if name == "gcc" and OS_KEY != "windows":
        return _system_compiler()[1]
    if _is_system(name):
        return _system_runtime(name)[1]
    art = toolchains.artifact(name)
    return f"{name} {art.version}" if art else name


def readable_dirs(lang: Language) -> List[str]:
    """Folders the sandbox must let the program read and execute."""
    dirs = []
    for name in lang.runtimes:
        if name == "gcc" and OS_KEY != "windows":
            continue  # system folders are readable in the Linux/macOS sandboxes already
        if _is_system(name):
            spec = toolchains.system_runtime(name)
            folder = _system_runtime(name)[0]
            extra = [d for d in spec.readable if os.path.isdir(d)]
            if not str(folder).startswith(("/usr/", "/bin")):
                # Homebrew: the prefix (/opt/homebrew, /usr/local) holds the program's own
                # libraries; its real Cellar folder is under the same prefix
                real = Path(os.path.realpath(folder / spec.programs[0]))
                extra += [str(folder.parent), str(real.parent.parent)]
            dirs.extend(extra)
            continue
        dirs.append(str(runtime_home(name)))
    return list(dict.fromkeys(dirs))


def availability(lang: Language) -> Optional[str]:
    """None if the language can be used here, otherwise why not."""
    if lang.family == "web":
        from backend.app.services.coding import web
        return web.availability()
    try:
        for name in lang.runtimes:
            runtime_bin(name)
    except LanguageUnavailable as exc:
        return str(exc)
    return None


def installable(lang: Language) -> bool:
    """Whether every runtime the language needs can be installed (or found) on this OS, so
    an unavailable language is only waiting for `runtimes install`, not impossible here."""
    if lang.family == "web":
        return True
    for name in lang.runtimes:
        if name == "gcc" and OS_KEY != "windows":
            continue
        if toolchains.artifact(name) is None and toolchains.system_runtime(name) is None:
            return False
    return True


def toolchain_versions(lang: Language) -> Dict[str, str]:
    if lang.family == "web":
        from backend.app.services.coding import web
        return web.versions()
    return {name: runtime_version(name) for name in lang.runtimes}


# ---------------------------------------------------------------------------
# Source files and commands

JAVA_PACKAGE = re.compile(r"^\s*package\s+[\w.]+\s*;", re.MULTILINE)
JAVA_PUBLIC_CLASS = re.compile(r"\bpublic\s+(?:final\s+|abstract\s+)*(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)")
JAVA_CLASS = re.compile(r"\b(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)")
JAVA_MAIN = re.compile(r"\bstatic\s+(?:public\s+)?void\s+main\s*\(|\bpublic\s+static\s+void\s+main\s*\(")


def _strip_java_comments_and_strings(code: str) -> str:
    return re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', " ", code, flags=re.DOTALL)


class SourceProblem(Exception):
    """The source can't be judged as given (shown to the student as a compile error)."""


def source_layout(lang: Language, code: str) -> Tuple[str, Dict[str, str]]:
    """(file name to save the source as, extra placeholder values)."""
    if lang.family != "java":
        return lang.source, {}
    plain = _strip_java_comments_and_strings(code)
    if JAVA_PACKAGE.search(plain):
        raise SourceProblem("Remove the `package` line at the top of the file: the judge compiles a single file "
                            "without packages.")
    public = JAVA_PUBLIC_CLASS.findall(plain)
    if len(public) > 1:
        raise SourceProblem(f"Only one public class is allowed in the file (found {', '.join(public)}).")
    if public:
        main_class = public[0]
    else:
        # No public class: use the class that declares main(), else the first class
        main_class = None
        for m in JAVA_CLASS.finditer(plain):
            rest = plain[m.end():]
            nxt = JAVA_CLASS.search(rest)
            body = rest[: nxt.start()] if nxt else rest
            if JAVA_MAIN.search(body):
                main_class = m.group(1)
                break
        if main_class is None:
            found = JAVA_CLASS.findall(plain)
            if not found:
                raise SourceProblem("No class found in the file.")
            main_class = found[0]
    return f"{main_class}.java", {"class": main_class}


def _fill(template: List[str], values: Dict[str, str]) -> List[str]:
    out = []
    for part in template:
        if part == "{srcs}":
            out.extend(values["srcs"].split("\0"))
            continue
        def repl(m):
            key = m.group(1)
            if key.startswith("bin:"):
                return str(runtime_bin(key[4:]))
            if key.startswith("home:"):
                return str(runtime_home(key[5:]))
            if key not in values:
                raise KeyError(f"Unknown placeholder {{{key}}} in a language profile")
            return values[key]
        out.append(re.sub(r"\{([a-z][a-z:-]*)\}", repl, part))
    return out


def placeholder_values(src: str, memory_mb: int, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    goarch = "arm64" if toolchains.platform_key().endswith("arm64") else "amd64"
    values = {
        "exe": EXE,
        "cpsep": os.pathsep,                                   # Java class path separator
        "goplat": f"{ {'macos': 'darwin'}.get(OS_KEY, OS_KEY)}_{goarch}",   # Go's tool folder
        "memhex": f"{memory_mb * 1024 * 1024:x}",              # .NET's heap limit is hexadecimal
        "pyexe": ".exe" if OS_KEY == "windows" else "3",
        "src": src,
        "srcs": src,          # every source file, NUL-separated (one argv part each); compile fills it for multi-file programs
        "mem": str(memory_mb),
        "stack": str(NATIVE_STACK_BYTES),
        "class": "Main",
    }
    values.update(extra or {})
    return values


def command(lang: Language, which: str, values: Dict[str, str]) -> Optional[List[str]]:
    if which == "compile":
        steps = commands(lang, values)
        return steps[0] if steps else None
    template = getattr(lang, which)
    if template is None:
        return None
    return _fill(template, values)


def commands(lang: Language, values: Dict[str, str]) -> List[List[str]]:
    """Every compile command, filled in."""
    return [_fill(step, values) for step in lang.compile_steps]


def environment(lang: Language, values: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The program's whole environment (Satyank's own is never passed on). Values may use the
    same placeholders as commands, given `values` (a variable that needs one is left out without)."""
    env = {"TZ": "UTC", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
    if OS_KEY != "windows":
        env["PATH"] = "/usr/bin:/bin"
        env["HOME"] = "/tmp"
    if lang.family in ("c", "cpp") and OS_KEY == "windows":
        # gcc runs cc1/as/ld from its own folders and needs its DLLs on PATH
        try:
            env["PATH"] = str(runtime_bin("gcc"))
        except LanguageUnavailable:
            pass
    if lang.family in ("c", "cpp", "rust") and OS_KEY == "macos" and _macos_sdk():
        env["SDKROOT"] = _macos_sdk()
    for key, value in lang.env.items():
        if "{" not in value:
            env[key] = value
        elif values is not None:
            env[key] = _fill([value], values)[0]
    return env


# TypeScript: Node's globals and modules typed as `any`, so `require("fs")`, `process.stdin`
# and `import * as readline from "readline"` type-check without @types/node.
NODE_GLOBALS_DTS = """\
declare var require: any;
declare var module: any;
declare var exports: any;
declare var process: any;
declare var Buffer: any;
declare var __dirname: string;
declare var __filename: string;
declare var global: any;
declare var console: any;
declare function setTimeout(fn: (...args: any[]) => void, ms?: number, ...args: any[]): any;
declare function clearTimeout(id: any): void;
declare function setInterval(fn: (...args: any[]) => void, ms?: number, ...args: any[]): any;
declare function clearInterval(id: any): void;
declare function setImmediate(fn: (...args: any[]) => void, ...args: any[]): any;
declare function queueMicrotask(fn: () => void): void;
declare class TextEncoder { encode(s?: string): Uint8Array; }
declare class TextDecoder { constructor(label?: string); decode(b?: ArrayBufferView | ArrayBuffer): string; }
declare module "fs" { const m: any; export = m; }
declare module "node:fs" { const m: any; export = m; }
declare module "readline" { const m: any; export = m; }
declare module "node:readline" { const m: any; export = m; }
declare module "os" { const m: any; export = m; }
declare module "node:os" { const m: any; export = m; }
declare module "util" { const m: any; export = m; }
declare module "node:util" { const m: any; export = m; }
declare module "assert" { const m: any; export = m; }
declare module "node:assert" { const m: any; export = m; }
declare module "events" { const m: any; export = m; }
declare module "node:events" { const m: any; export = m; }
"""


# Python: report a syntax error the way Python shows it, without this checker's own traceback
CHECK_SYNTAX_PY = """\
import sys, traceback
name = sys.argv[1]
try:
    compile(open(name, "rb").read(), name, "exec")
except (SyntaxError, ValueError) as exc:
    sys.stderr.write("".join(traceback.format_exception_only(exc)))
    sys.exit(1)
"""


TESTLIB_INCLUDE = re.compile(r'^\s*#\s*include\s*["<]testlib\.h[">]', re.MULTILINE)


# Loaded before the program (node --require). Node writes to pipes asynchronously on macOS
# (synchronously on Linux and Windows): output could be lost at process.exit(), and a loop
# that only writes would fill memory instead of the pipe. Blocking writes behave the same
# everywhere.
NODE_STDIO_CJS = """for (const s of [process.stdout, process.stderr]) {
  if (s._handle && typeof s._handle.setBlocking === 'function') s._handle.setBlocking(true);
}
"""


# Compiled with every C# program (its own file, so the student's line numbers don't move):
# UTF-8 standard streams on every OS (Windows would use the OEM code page when they are
# redirected), and buffered output, flushed at exit, as Java and C++ programs get.
CSHARP_CONSOLE_CS = """\
namespace SatyankJudge
{
    internal static class ConsoleSetup
    {
        [System.Runtime.CompilerServices.ModuleInitializer]
        internal static void Init()
        {
            var utf8 = new System.Text.UTF8Encoding(false);
            System.Console.SetIn(new System.IO.StreamReader(System.Console.OpenStandardInput(), utf8, false, 1 << 16));
            var output = new System.IO.StreamWriter(System.Console.OpenStandardOutput(), utf8, 1 << 16) { AutoFlush = false };
            System.Console.SetOut(output);
            System.AppDomain.CurrentDomain.ProcessExit += (s, e) => output.Flush();
        }
    }
}
"""


def _dotnet_runtimeconfig() -> str:
    """Tells `dotnet main.dll` which runtime to use: the pinned one."""
    art = toolchains.artifact("dotnet")
    version = art.version if art else "10.0.0"
    major = version.split(".")[0]
    return ('{"runtimeOptions": {"tfm": "net%s.0", "framework": {"name": "Microsoft.NETCore.App", "version": "%s"}, '
            '"configProperties": {"System.GC.Server": false, "System.GC.Concurrent": false, '
            '"System.Globalization.Invariant": true}}}\n') % (major, version)


def support_files(lang: Language, code: str = "") -> Dict[str, str]:
    """Extra files the judge writes next to the source (name -> text)."""
    files: Dict[str, str] = {}
    if lang.family == "csharp":
        files["main.runtimeconfig.json"] = _dotnet_runtimeconfig()
        files["satyank-console.cs"] = CSHARP_CONSOLE_CS
    if lang.family == "typescript":
        files["node-globals.d.ts"] = NODE_GLOBALS_DTS
    if lang.family in ("javascript", "typescript"):
        files["satyank-stdio.cjs"] = NODE_STDIO_CJS
    if lang.family == "python":
        files["check_syntax.py"] = CHECK_SYNTAX_PY
    if lang.family == "sql":
        files["sql_runner.py"] = SQL_RUNNER.read_text(encoding="utf-8")
    if lang.family == "cpp":
        # testlib.h for checkers and validators (MIT, include/testlib.LICENSE)
        if TESTLIB_INCLUDE.search(code):
            files["testlib.h"] = (INCLUDE_DIR / "testlib.h").read_text(encoding="utf-8")
        # Apple clang has no <bits/stdc++.h>; the macOS profile adds -I. so this one is found
        if OS_KEY == "macos":
            files["bits/stdc++.h"] = (INCLUDE_DIR / "stdc++.h").read_text(encoding="utf-8")
    return files
