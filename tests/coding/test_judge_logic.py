"""Judge rules that don't need a sandbox: source decoding, Java class detection, limits,
verdict classification, scoring, and the Linux seccomp filter (emulated)."""
import os
import struct
import sys

import pytest

from backend.app.services.coding import judge as J
from backend.app.services.coding.languages import registry
from backend.app.services.coding.languages.registry import SourceProblem
from backend.app.services.coding.sandbox.base import RunResult
from backend.app.services.coding.sandbox.linux import AUDIT_ARCH, SYSCALLS, no_new_processes_filter


# ─── Source text ─────────────────────────────────────────────────────────────

def test_decode_source_encodings():
    assert J.decode_source("print('é')".encode("utf-8")) == "print('é')"
    assert J.decode_source(b"\xef\xbb\xbfx = 1") == "x = 1"
    assert J.decode_source("x = 'é'".encode("utf-16")) == "x = 'é'"
    assert J.decode_source(b"x = '\xe9'") == "x = 'é'"           # Windows-1252
    with pytest.raises(SourceProblem):
        J.decode_source(b"MZ\x90\x00\x03\x00\x00\x00")             # an .exe
    with pytest.raises(SourceProblem):
        J.decode_source(b"   \n ")
    with pytest.raises(SourceProblem):
        J.decode_source(b"x" * (300 * 1024), max_kb=256)


def test_java_class_detection():
    java = registry.get("java")
    assert registry.source_layout(java, "public class Solution { public static void main(String[] a){} }") == \
        ("Solution.java", {"class": "Solution"})
    # no public class: the one with main()
    src = "class Helper { int x; }\nclass Runner { public static void main(String[] a) {} }"
    assert registry.source_layout(java, src)[1]["class"] == "Runner"
    # class names in comments and strings are ignored
    src = '// public class Fake\nString s = "public class Nope";\npublic class Real { }'
    assert registry.source_layout(java, src)[1]["class"] == "Real"
    with pytest.raises(SourceProblem, match="package"):
        registry.source_layout(java, "package a.b;\npublic class Main {}")
    with pytest.raises(SourceProblem, match="one public class"):
        registry.source_layout(java, "public class A {}\npublic class B {}")
    assert registry.source_layout(registry.get("cpp"), "int main(){}") == ("main.cpp", {})


def test_every_profile_resolves_its_placeholders():
    for lang in registry.all_languages().values():
        values = registry.placeholder_values(lang.source, 256, {"class": "Main"})
        values["build"] = "/build"
        templates = [("compile", t) for t in lang.compile_steps] + [(s, getattr(lang, s)) for s in ("check", "run")]
        templates.append(("env", list(lang.env.values())))
        for step, template in templates:
            if not template:
                continue
            for part in template:
                stripped = part
                for key in values:
                    stripped = stripped.replace("{" + key + "}", "")
                for prefix in ("bin:", "home:"):
                    while "{" + prefix in stripped:
                        start = stripped.index("{" + prefix)
                        stripped = stripped[:start] + stripped[stripped.index("}", start) + 1:]
                assert "{" not in stripped, f"{lang.id} {step}: unknown placeholder in {part!r}"


# ─── Limits and verdicts ─────────────────────────────────────────────────────

def test_effective_limits():
    java = registry.get("java")
    eff = J.effective_limits(java, J.ProblemLimits(time_limit_ms=1000, memory_mb=256),
                             J.Calibration(startup_cpu_ms=120, startup_memory_kb=40_000, samples=[]))
    assert eff.time_ms == 2 * 1000 + 120
    assert eff.kill_ms == int(eff.time_ms * 1.5) + 50
    assert eff.wall_ms == max(2 * eff.time_ms + 1000, eff.kill_ms + 1000)
    assert eff.memory_mb == 256 and eff.sandbox_memory_mb == 256 + java.memory_extra_mb
    override = J.effective_limits(java, J.ProblemLimits(time_limit_ms=1000, time_factors={"java": 1.0}),
                                  J.Calibration(0, 0, []))
    assert override.time_ms == 1000


def _eff(time_ms=1000):
    return J.EffectiveLimits(time_ms=time_ms, kill_ms=int(time_ms * 1.5) + 50, wall_ms=3000,
                             memory_mb=256, sandbox_memory_mb=256, output_bytes=1 << 20)


@pytest.mark.parametrize("rr, verdict", [
    (RunResult("cpu_limit", 1, cpu_ms=1550), "TLE"),
    (RunResult("ok", 0, cpu_ms=1200), "TLE"),          # finished, but over the limit
    (RunResult("wall_limit", 1, cpu_ms=10), "TLE"),
    (RunResult("memory_limit", 1), "MLE"),
    (RunResult("output_limit", 1), "OLE"),
    (RunResult("process_limit", 0), "RE"),
    (RunResult("ok", 3), "RE"),
    (RunResult("ok", 1, stderr=b"Exception in thread \"main\" java.lang.OutOfMemoryError: Java heap space"), "MLE"),
])
def test_classify(rr, verdict):
    lang = registry.get("java")
    assert J._classify(lang, rr, _eff())[0] == verdict


def test_classify_ok_and_messages():
    py = registry.get("python")
    assert J._classify(py, RunResult("ok", 0, cpu_ms=999), _eff()) is None
    v, msg = J._classify(py, RunResult("wall_limit", 1, cpu_ms=5), _eff())
    assert v == "TLE" and "waiting for input" in msg
    rr = RunResult("ok", 1, stderr=b"Traceback (most recent call last):\n  File \"main.py\", line 1\nZeroDivisionError: division by zero\n")
    assert "ZeroDivisionError: division by zero" in J._classify(py, rr, _eff())[1]
    rr = RunResult("ok", 1, stderr=b"RecursionError: maximum recursion depth exceeded\n")
    assert "Stack overflow" in J._classify(py, rr, _eff())[1]


def test_scoring_groups():
    j = J.Judgment(verdict="IE", tests=[
        J.TestResult("s1", "samples", "AC", 1.0),
        J.TestResult("a1", "a", "AC", 1.0), J.TestResult("a2", "a", "WA", 0.0), J.TestResult("a3", "a", "SK"),
        J.TestResult("b1", "b", "AC", 1.0), J.TestResult("b2", "b", "WA", 0.5), J.TestResult("b3", "b", "TLE"),
        J.TestResult("b4", "b", "AC", 1.0),
    ])
    groups = [J.TestGroup("samples", 0), J.TestGroup("a", 40, "all_or_nothing"), J.TestGroup("b", 60)]
    J._score(j, groups)
    assert j.score == pytest.approx(60 * 2.5 / 4)
    assert j.verdict == "WA"  # the first failing test decides


def test_scoring_internal_error_is_not_charged():
    j = J.Judgment(verdict="AC", tests=[J.TestResult("t1", "main", "AC", 1.0), J.TestResult("t2", "main", "IE")])
    J._score(j, [J.TestGroup("main", 100)])
    assert j.verdict == "IE" and "not charged" in j.message


# ─── Linux seccomp filter (emulated, so it is checked on every OS) ───────────

def _bpf(prog: bytes, nr: int, arch: int, arg0: int = 0) -> str:
    data = struct.pack("<IIQ6Q", nr, arch, 0, arg0, 0, 0, 0, 0, 0)
    ins = [struct.unpack("<HBBI", prog[i:i + 8]) for i in range(0, len(prog), 8)]
    pc = acc = 0
    while True:
        code, jt, jf, k = ins[pc]
        if code == 0x20:
            acc = struct.unpack_from("<I", data, k)[0]
            pc += 1
        elif code == 0x15:
            pc += 1 + (jt if acc == k else jf)
        elif code == 0x35:
            pc += 1 + (jt if acc >= k else jf)
        elif code == 0x45:
            pc += 1 + (jt if acc & k else jf)
        elif code == 0x06:
            return {0x7FFF0000: "allow", 0x80000000: "kill"}.get(k, f"errno {k & 0xFFFF}")
        else:
            raise AssertionError(f"unknown BPF op {code:#x}")


@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_seccomp_filter(machine):
    prog, arch, nr = no_new_processes_filter(machine), AUDIT_ARCH[machine], SYSCALLS[machine]
    pthread_flags = 0x3D0F00  # what glibc passes to clone() for a new thread
    assert _bpf(prog, nr["clone"], arch, pthread_flags) == "allow"
    assert _bpf(prog, nr["clone"], arch, 0x11) == "errno 1"            # fork() via clone
    assert _bpf(prog, nr["clone3"], arch) == "errno 38"                # ENOSYS -> libc falls back
    assert _bpf(prog, 0 if machine == "x86_64" else 63, arch) == "allow"   # read()
    assert _bpf(prog, 0, 0x40000003) == "kill"                         # another ABI (i386)
    if machine == "x86_64":
        assert _bpf(prog, nr["fork"], arch) == "errno 1"
        assert _bpf(prog, nr["vfork"], arch) == "errno 1"
        assert _bpf(prog, 0x40000000 | 57, arch) == "errno 1"         # x32 ABI


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows sandbox module needs Windows")
def test_python_startup_warning_is_removed_from_stderr():
    from backend.app.services.coding.sandbox.windows import strip_startup_noise
    noisy = b"Failed to find real location of D:\\a\\x\\python.exe\r\n0.5 only the first number\n"
    assert strip_startup_noise(noisy) == b"0.5 only the first number\n"
    # only a leading warning, and only once: a program's own output is never touched
    own = b"error\nFailed to find real location of x\n"
    assert strip_startup_noise(own) == own


def test_program_files_are_read_only_when_plain(tmp_path):
    """read_program_file refuses links, so a program can't point the judge at other files."""
    plain = tmp_path / "out.txt"
    plain.write_bytes(b"hello")
    assert J.read_program_file(plain, 10) == b"hello"
    assert J.read_program_file(plain, 3) is None  # over the limit
    with pytest.raises(FileNotFoundError):
        J.read_program_file(tmp_path / "missing.txt", 10)
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    hard = tmp_path / "hard.txt"
    os.link(secret, hard)
    with pytest.raises(PermissionError):
        J.read_program_file(hard, 10)
    soft = tmp_path / "soft.txt"
    try:
        os.symlink(secret, soft)
    except OSError:
        pytest.skip("This account can't make symlinks")
    with pytest.raises(PermissionError):
        J.read_program_file(soft, 10)
