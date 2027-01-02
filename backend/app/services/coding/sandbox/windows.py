"""
Windows sandbox: an AppContainer for isolation and a Job Object for limits.

AppContainer (the isolation Edge and Chromium use for web content): the process runs with
a token that has no capabilities, so it has no network at all, loopback included, and it
can open only files whose ACL names its AppContainer SID or ALL APPLICATION PACKAGES.
Satyank's data folder, the user's profile and the test files grant neither, so they are
out of reach. Each judge worker has its own AppContainer profile, so two programs running
at the same time can't read each other's run folders.

Job Object: committed-memory limit, process count (no child processes for a test run),
CPU affinity, UI restrictions (no clipboard, no other windows' handles, no system
settings), kill-on-close, and no error dialogs. CPU time (user + kernel, the whole job)
is watched every 10 ms and the job is terminated past the limit.

Only the three standard handles are passed to the child (PROC_THREAD_ATTRIBUTE_HANDLE_LIST),
so no handle Satyank holds (its database, other files) can leak into the program.
"""
from __future__ import annotations

import ctypes
import logging
import msvcrt
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes
from typing import Dict, List, Optional

from backend.app.services.coding.sandbox.base import (
    BoundedReader,
    Limits,
    RunResult,
    Sandbox,
    SandboxUnavailable,
)

logger = logging.getLogger(__name__)

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
userenv = ctypes.WinDLL("userenv", use_last_error=True)

# ─── Constants ────────────────────────────────────────────────────────────────

JobObjectBasicAccountingInformation = 1
JobObjectBasicAndIoAccountingInformation = 8
JobObjectBasicUIRestrictions = 4
JobObjectAssociateCompletionPortInformation = 7
JobObjectExtendedLimitInformation = 9

JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_AFFINITY = 0x00000010
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

JOB_OBJECT_UILIMIT_ALL = 0x000000FF

JOB_OBJECT_MSG_END_OF_PROCESS_TIME = 2
JOB_OBJECT_MSG_ACTIVE_PROCESS_LIMIT = 3
JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT = 9
JOB_OBJECT_MSG_JOB_MEMORY_LIMIT = 10

PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009

EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
STARTF_USESTDHANDLES = 0x00000100

WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102
INFINITE = 0xFFFFFFFF
STILL_ACTIVE = 259

SEM_FAILCRITICALERRORS = 0x0001
SEM_NOGPFAULTERRORBOX = 0x0002
SEM_NOOPENFILEERRORBOX = 0x8000

HRESULT_ALREADY_EXISTS = -2147024713  # HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS) as a signed int

# Exit codes the judge explains instead of showing a bare number
NTSTATUS_REASONS = {
    0xC0000005: "Access violation (invalid memory access, e.g. a null pointer or an array index out of range)",
    0xC00000FD: "Stack overflow (recursion too deep)",
    0xC0000094: "Integer division by zero",
    0xC0000095: "Integer overflow",
    0xC000008E: "Floating-point division by zero",
    0xC000001D: "Illegal instruction",
    0xC0000409: "The program aborted (abort(), a failed assert or a buffer overrun check)",
    0xC0000374: "Heap corruption",
    0xC0000017: "Out of memory",
    0xC000012D: "Out of memory (commit limit reached)",
    0xC0000135: "A DLL the program needs was not found",
    0xC0000142: "The program could not start (DLL initialization failed)",
    0xC000013A: "The program was interrupted",
}

# ─── Structures ───────────────────────────────────────────────────────────────

SIZE_T = ctypes.c_size_t
ULONG_PTR = ctypes.c_size_t


# CPython resolves its own executable with GetFinalPathNameByHandle at startup. Inside an
# AppContainer that can fail on some volumes (it did on GitHub's Windows runners), and Python
# then prints one harmless warning to stderr. Left in, it would show in students' error output
# and be read as a custom checker's message, so it is removed here.
_STARTUP_NOISE = re.compile(rb"\AFailed to find real location of [^\r\n]*\r?\n")


def strip_startup_noise(stderr: bytes) -> bytes:
    return _STARTUP_NOISE.sub(b"", stderr, count=1)


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", SIZE_T),
        ("MaximumWorkingSetSize", SIZE_T),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ULONG_PTR),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", SIZE_T),
        ("JobMemoryLimit", SIZE_T),
        ("PeakProcessMemoryUsed", SIZE_T),
        ("PeakJobMemoryUsed", SIZE_T),
    ]


class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_longlong),
        ("TotalKernelTime", ctypes.c_longlong),
        ("ThisPeriodTotalUserTime", ctypes.c_longlong),
        ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


class JOBOBJECT_BASIC_AND_IO_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicInfo", JOBOBJECT_BASIC_ACCOUNTING_INFORMATION), ("IoInfo", IO_COUNTERS)]


class JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
    _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]


class JOBOBJECT_ASSOCIATE_COMPLETION_PORT(ctypes.Structure):
    _fields_ = [("CompletionKey", ctypes.c_void_p), ("CompletionPort", wintypes.HANDLE)]


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.c_void_p),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


# ─── Function prototypes ──────────────────────────────────────────────────────

def _proto(lib, name, restype, *argtypes):
    fn = getattr(lib, name)
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


CreateJobObjectW = _proto(kernel32, "CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
SetInformationJobObject = _proto(kernel32, "SetInformationJobObject", wintypes.BOOL,
                                 wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
QueryInformationJobObject = _proto(kernel32, "QueryInformationJobObject", wintypes.BOOL,
                                   wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                   ctypes.POINTER(wintypes.DWORD))
AssignProcessToJobObject = _proto(kernel32, "AssignProcessToJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
TerminateJobObject = _proto(kernel32, "TerminateJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
CreateIoCompletionPort = _proto(kernel32, "CreateIoCompletionPort", wintypes.HANDLE,
                                wintypes.HANDLE, wintypes.HANDLE, ULONG_PTR, wintypes.DWORD)
GetQueuedCompletionStatus = _proto(kernel32, "GetQueuedCompletionStatus", wintypes.BOOL,
                                   wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD),
                                   ctypes.POINTER(ULONG_PTR), ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD)
InitializeProcThreadAttributeList = _proto(kernel32, "InitializeProcThreadAttributeList", wintypes.BOOL,
                                           ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                           ctypes.POINTER(SIZE_T))
UpdateProcThreadAttribute = _proto(kernel32, "UpdateProcThreadAttribute", wintypes.BOOL,
                                   ctypes.c_void_p, wintypes.DWORD, ULONG_PTR, ctypes.c_void_p, SIZE_T,
                                   ctypes.c_void_p, ctypes.c_void_p)
DeleteProcThreadAttributeList = _proto(kernel32, "DeleteProcThreadAttributeList", None, ctypes.c_void_p)
CreateProcessW = _proto(kernel32, "CreateProcessW", wintypes.BOOL,
                        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                        wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p,
                        ctypes.POINTER(PROCESS_INFORMATION))
ResumeThread = _proto(kernel32, "ResumeThread", wintypes.DWORD, wintypes.HANDLE)
WaitForSingleObject = _proto(kernel32, "WaitForSingleObject", wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD)
GetExitCodeProcess = _proto(kernel32, "GetExitCodeProcess", wintypes.BOOL, wintypes.HANDLE,
                            ctypes.POINTER(wintypes.DWORD))
CloseHandle = _proto(kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
SetErrorMode = _proto(kernel32, "SetErrorMode", wintypes.UINT, wintypes.UINT)
CreateAppContainerProfile = _proto(userenv, "CreateAppContainerProfile", ctypes.c_long,
                                   wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                   ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))
DeriveAppContainerSidFromAppContainerName = _proto(userenv, "DeriveAppContainerSidFromAppContainerName",
                                                   ctypes.c_long, wintypes.LPCWSTR,
                                                   ctypes.POINTER(ctypes.c_void_p))
GetAppContainerFolderPath = _proto(userenv, "GetAppContainerFolderPath", ctypes.c_long,
                                   wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPWSTR))
CoTaskMemFree = _proto(ctypes.WinDLL("ole32"), "CoTaskMemFree", None, ctypes.c_void_p)
ConvertSidToStringSidW = _proto(advapi32, "ConvertSidToStringSidW", wintypes.BOOL,
                                ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR))
LocalFree = _proto(kernel32, "LocalFree", ctypes.c_void_p, ctypes.c_void_p)


def _check(ok, what: str):
    if not ok:
        err = ctypes.get_last_error()
        raise SandboxUnavailable(f"{what} failed (Windows error {err}: {ctypes.FormatError(err).strip()})")


# ─── AppContainer profiles ────────────────────────────────────────────────────

ALL_APPLICATION_PACKAGES = "S-1-15-2-1"
_profiles: Dict[int, tuple] = {}   # worker -> (sid pointer, sid string)
_profiles_lock = threading.Lock()
_granted_dirs: set = set()


def _profile(worker: int) -> tuple:
    with _profiles_lock:
        if worker in _profiles:
            return _profiles[worker]
        name = f"Satyank.Judge.W{worker}"
        sid = ctypes.c_void_p()
        hr = CreateAppContainerProfile(name, f"Satyank judge {worker}", "Runs student programs for Satyank",
                                       None, 0, ctypes.byref(sid))
        if hr == HRESULT_ALREADY_EXISTS:
            hr = DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(sid))
        if hr != 0:
            raise SandboxUnavailable(f"Could not create the judge's AppContainer profile (HRESULT {hr & 0xFFFFFFFF:#x}).")
        text = wintypes.LPWSTR()
        _check(ConvertSidToStringSidW(sid, ctypes.byref(text)), "ConvertSidToStringSid")
        sid_string = text.value
        LocalFree(text)
        _profiles[worker] = (sid, sid_string)  # the SID buffer stays allocated for the process lifetime
        return _profiles[worker]


def _icacls(path: str, *args: str):
    res = subprocess.run(["icacls", path, *args, "/Q"], capture_output=True, text=True,
                         creationflags=CREATE_NO_WINDOW)
    if res.returncode != 0:
        raise SandboxUnavailable(f"Could not set the sandbox's access to {path}: {res.stdout.strip() or res.stderr.strip()}")


def grant_read_execute(path: str):
    """Lets every judge AppContainer read and run files under `path` (a toolchain folder)."""
    key = os.path.normcase(os.path.abspath(path))
    if key in _granted_dirs:
        return
    _icacls(path, "/grant", f"*{ALL_APPLICATION_PACKAGES}:(OI)(CI)RX")
    _granted_dirs.add(key)


def protect_dir(path: str, appcontainers_may_run: bool = False) -> None:
    """Gives a judge folder its own ACL, inheriting nothing from its parent: full control for
    this user, SYSTEM and Administrators only (plus read and run for every AppContainer when
    `appcontainers_may_run`, for the runtimes). Whatever a parent folder grants (a packaged
    app's own folder grants that app full control, and its child AppContainers inherit it)
    can't reach the sandbox this way; each worker gets its own grant per run folder."""
    key = ("protect", os.path.normcase(os.path.abspath(path)), appcontainers_may_run)
    if key in _granted_dirs:
        return
    grants = [f"*{_current_user_sid()}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"]
    if appcontainers_may_run:
        grants.append(f"*{ALL_APPLICATION_PACKAGES}:(OI)(CI)RX")
    args = ["/inheritance:r"]
    for g in grants:
        args += ["/grant:r", g]
    _icacls(path, *args)
    _granted_dirs.add(key)


# Applied once to the Satyank process; child processes inherit it, so a crashing student
# program never opens a Windows Error Reporting dialog that would wait for a click.
SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX)


def _container_temp(worker: int) -> Optional[str]:
    _, sid_string = _profile(worker)
    path = wintypes.LPWSTR()
    if GetAppContainerFolderPath(sid_string, ctypes.byref(path)) != 0:
        return None
    folder = path.value
    CoTaskMemFree(path)
    return os.path.join(folder, "Temp")


def _empty_container_temp(worker: int):
    """The container's TEMP persists between runs; empty it so no test sees another's files."""
    import shutil
    temp = _container_temp(worker)
    if not temp or not os.path.isdir(temp):
        return
    for name in os.listdir(temp):
        target = os.path.join(temp, name)
        try:
            if os.path.isdir(target) and not os.path.islink(target):
                shutil.rmtree(target, ignore_errors=True)
            else:
                os.remove(target)
        except OSError:
            logger.warning("Could not remove %s from the judge's temporary folder", target)


# ─── A window station of the judge's own ──────────────────────────────────────
# The job's UI limits stop clipboard reads and writes and messages to other windows, but
# EmptyClipboard still works, so a program on the user's desktop could wipe the clipboard.
# Programs therefore run on a window station Satyank creates: it has its own clipboard, atom
# table and desktop, and nothing the user sees is on it.

user32 = ctypes.WinDLL("user32", use_last_error=True)


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL)]


class TOKEN_USER(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


CreateWindowStationW = _proto(user32, "CreateWindowStationW", wintypes.HANDLE, wintypes.LPCWSTR,
                              wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES))
GetProcessWindowStation = _proto(user32, "GetProcessWindowStation", wintypes.HANDLE)
SetProcessWindowStation = _proto(user32, "SetProcessWindowStation", wintypes.BOOL, wintypes.HANDLE)
CreateDesktopW = _proto(user32, "CreateDesktopW", wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPCWSTR,
                        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES))
ConvertStringSecurityDescriptorToSecurityDescriptorW = _proto(
    advapi32, "ConvertStringSecurityDescriptorToSecurityDescriptorW", wintypes.BOOL,
    wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG))
OpenProcessToken = _proto(advapi32, "OpenProcessToken", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
                          ctypes.POINTER(wintypes.HANDLE))
GetTokenInformation = _proto(advapi32, "GetTokenInformation", wintypes.BOOL, wintypes.HANDLE, ctypes.c_int,
                             ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
GetCurrentProcess = _proto(kernel32, "GetCurrentProcess", wintypes.HANDLE)
GetUserObjectInformationW = _proto(user32, "GetUserObjectInformationW", wintypes.BOOL, wintypes.HANDLE,
                                   ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
UOI_NAME = 2

GENERIC_ALL = 0x10000000
TOKEN_QUERY = 0x0008
TokenUser = 1

_desktop_lock = threading.Lock()
_desktop: Optional[str] = None
_desktop_handles: list = []  # kept open for the life of the process


def _current_user_sid() -> str:
    token = wintypes.HANDLE()
    _check(OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)), "OpenProcessToken")
    try:
        size = wintypes.DWORD(0)
        GetTokenInformation(token, TokenUser, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        _check(GetTokenInformation(token, TokenUser, buf, size, ctypes.byref(size)), "GetTokenInformation")
        sid = ctypes.cast(buf, ctypes.POINTER(TOKEN_USER)).contents.Sid
        text = wintypes.LPWSTR()
        _check(ConvertSidToStringSidW(sid, ctypes.byref(text)), "ConvertSidToStringSid")
        try:
            return text.value
        finally:
            LocalFree(text)
    finally:
        CloseHandle(token)


def judge_desktop() -> str:
    """'<window station>\\<desktop>' for STARTUPINFO.lpDesktop, created on first use."""
    global _desktop
    with _desktop_lock:
        if _desktop is not None:
            return _desktop
        # SYSTEM, this user and AppContainers; low integrity label so AppContainers may use it
        sddl = f"D:P(A;;GA;;;SY)(A;;GA;;;{_current_user_sid()})(A;;GA;;;AC)S:(ML;;NW;;;LW)"
        sd = ctypes.c_void_p()
        _check(ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(sd), None),
               "security descriptor")
        try:
            sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), sd, False)
            # Unnamed: Windows refuses named window stations to some (packaged) processes and
            # picks a unique name itself, read back below.
            station = CreateWindowStationW(None, 0, GENERIC_ALL, ctypes.byref(sa))
            _check(station, "CreateWindowStation")
            name_buf = ctypes.create_unicode_buffer(256)
            _check(GetUserObjectInformationW(station, UOI_NAME, name_buf, ctypes.sizeof(name_buf), None),
                   "window station name")
            station_name = name_buf.value
            # A desktop is created on the process's current window station, so switch for
            # the one call (window creation uses the thread's desktop and is unaffected).
            original = GetProcessWindowStation()
            _check(SetProcessWindowStation(station), "SetProcessWindowStation")
            try:
                desktop = CreateDesktopW("Judge", None, None, 0, GENERIC_ALL, ctypes.byref(sa))
                err = ctypes.get_last_error()
            finally:
                SetProcessWindowStation(original)
            if not desktop:
                raise SandboxUnavailable(f"CreateDesktop failed (Windows error {err})")
            _desktop_handles.extend([station, desktop])
        finally:
            LocalFree(sd)
        _desktop = f"{station_name}\\Judge"
        return _desktop


def _environment_block(env: Dict[str, str]) -> ctypes.Array:
    # Windows wants the block sorted case-insensitively, each entry NUL-terminated, ending in NUL
    items = sorted(env.items(), key=lambda kv: kv[0].upper())
    text = "".join(f"{k}={v}\0" for k, v in items) + "\0"
    return ctypes.create_unicode_buffer(text, len(text))


def _inheritable_handle(fd: int) -> int:
    handle = msvcrt.get_osfhandle(fd)
    os.set_handle_inheritable(handle, True)
    return handle


class WindowsSandbox(Sandbox):
    name = "windows-appcontainer"

    def mode(self) -> str:
        return "appcontainer+job"

    def prepare_dir(self, path: str, worker: int = 0, writable: bool = True) -> None:
        _, sid_string = _profile(worker)
        # /grant:r replaces this worker's earlier grant on the folder (and what its files inherit)
        _icacls(path, "/grant:r", f"*{sid_string}:(OI)(CI){'M' if writable else 'RX'}")

    def run(self, argv: List[str], workdir: str, stdin_path: Optional[str], limits: Limits,
            env: Dict[str, str], readable_dirs: List[str], worker: int = 0) -> RunResult:
        sid, _ = _profile(worker)
        for d in readable_dirs:
            grant_read_execute(d)

        env = dict(env)
        env.setdefault("SystemRoot", os.environ.get("SystemRoot", r"C:\Windows"))
        # Windows needs LOCALAPPDATA to start an AppContainer process, and points LOCALAPPDATA,
        # TEMP and TMP at the container's own folder (emptied after every run, see below)
        env["LOCALAPPDATA"] = os.environ.get("LOCALAPPDATA", "")

        # stdin: a read-only handle to the test file (the program can't open that file by path)
        stdin_fd = os.open(stdin_path if stdin_path else os.devnull, os.O_RDONLY | os.O_BINARY)
        out_r, out_w = os.pipe()
        err_r, err_w = os.pipe()
        handles = [_inheritable_handle(stdin_fd), _inheritable_handle(out_w), _inheritable_handle(err_w)]

        job = CreateJobObjectW(None, None)
        _check(job, "CreateJobObject")
        port = None
        attr_list = None
        pi = PROCESS_INFORMATION()
        process_started = False
        try:
            port = CreateIoCompletionPort(wintypes.HANDLE(-1), None, 0, 1)
            _check(port, "CreateIoCompletionPort")
            assoc = JOBOBJECT_ASSOCIATE_COMPLETION_PORT(CompletionKey=None, CompletionPort=port)
            _check(SetInformationJobObject(job, JobObjectAssociateCompletionPortInformation,
                                           ctypes.byref(assoc), ctypes.sizeof(assoc)), "job completion port")

            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            flags = (JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_JOB_MEMORY
                     | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
            if limits.cpu_core is not None:
                flags |= JOB_OBJECT_LIMIT_AFFINITY
                info.BasicLimitInformation.Affinity = 1 << limits.cpu_core
            info.BasicLimitInformation.LimitFlags = flags
            info.BasicLimitInformation.ActiveProcessLimit = max(1, limits.max_processes)
            info.JobMemoryLimit = limits.memory_mb * 1024 * 1024
            _check(SetInformationJobObject(job, JobObjectExtendedLimitInformation,
                                           ctypes.byref(info), ctypes.sizeof(info)), "job limits")
            ui = JOBOBJECT_BASIC_UI_RESTRICTIONS(UIRestrictionsClass=JOB_OBJECT_UILIMIT_ALL)
            _check(SetInformationJobObject(job, JobObjectBasicUIRestrictions,
                                           ctypes.byref(ui), ctypes.sizeof(ui)), "job UI restrictions")

            # Attribute list: the AppContainer, and the only handles the child may inherit
            size = SIZE_T(0)
            InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
            attr_list = ctypes.create_string_buffer(size.value)
            _check(InitializeProcThreadAttributeList(attr_list, 2, 0, ctypes.byref(size)),
                   "InitializeProcThreadAttributeList")
            caps = SECURITY_CAPABILITIES(AppContainerSid=sid, Capabilities=None, CapabilityCount=0, Reserved=0)
            _check(UpdateProcThreadAttribute(attr_list, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                                             ctypes.byref(caps), ctypes.sizeof(caps), None, None),
                   "AppContainer attribute")
            handle_array = (wintypes.HANDLE * 3)(*handles)
            _check(UpdateProcThreadAttribute(attr_list, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                             handle_array, ctypes.sizeof(handle_array), None, None),
                   "handle list attribute")

            si = STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            desktop_name = ctypes.create_unicode_buffer(judge_desktop())
            si.StartupInfo.lpDesktop = ctypes.cast(desktop_name, wintypes.LPWSTR)
            si.StartupInfo.hStdInput, si.StartupInfo.hStdOutput, si.StartupInfo.hStdError = handles
            si.lpAttributeList = ctypes.cast(attr_list, ctypes.c_void_p)

            cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
            env_block = _environment_block(env)
            create_flags = (EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED | CREATE_NO_WINDOW
                            | CREATE_UNICODE_ENVIRONMENT)
            ok = CreateProcessW(argv[0], cmdline, None, None, True, create_flags,
                                env_block, workdir, ctypes.byref(si), ctypes.byref(pi))
            if not ok:
                # Satyank may itself run inside a job that forbids nesting on old Windows; try breakaway
                err = ctypes.get_last_error()
                if err == 5:
                    ok = CreateProcessW(argv[0], cmdline, None, None, True, create_flags | CREATE_BREAKAWAY_FROM_JOB,
                                        env_block, workdir, ctypes.byref(si), ctypes.byref(pi))
                if not ok:
                    err = ctypes.get_last_error()
                    if err in (2, 3):  # file / path not found: the toolchain is missing
                        raise SandboxUnavailable(f"The program {argv[0]} was not found.")
                    raise SandboxUnavailable(f"Could not start the sandboxed program (Windows error {err}: "
                                             f"{ctypes.FormatError(err).strip()}).")
            process_started = True
            if not AssignProcessToJobObject(job, pi.hProcess):
                err = ctypes.get_last_error()
                kernel32.TerminateProcess(pi.hProcess, 1)
                raise SandboxUnavailable(f"Could not apply the job limits (Windows error {err}).")
        finally:
            # Our copies of the child's ends: closing them lets the readers see EOF
            os.close(stdin_fd)
            os.close(out_w)
            os.close(err_w)
            if attr_list is not None:
                DeleteProcThreadAttributeList(attr_list)
            if not process_started:
                os.close(out_r)
                os.close(err_r)
                if port:
                    CloseHandle(port)
                CloseHandle(job)

        out_reader = BoundedReader(out_r, limits.max_output_bytes, keep_overflow=False)
        err_reader = BoundedReader(err_r, limits.max_stderr_bytes, keep_overflow=True)
        out_reader.start()
        err_reader.start()

        status = "ok"
        start = time.perf_counter()
        ResumeThread(pi.hThread)
        CloseHandle(pi.hThread)
        acct = JOBOBJECT_BASIC_AND_IO_ACCOUNTING_INFORMATION()
        try:
            while True:
                waited = WaitForSingleObject(pi.hProcess, 10)
                cpu_ms = self._cpu_ms(job, acct)
                wall_ms = int((time.perf_counter() - start) * 1000)
                msg = self._drain_messages(port)
                if msg == "memory_limit" and status == "ok":
                    status = "memory_limit"
                elif msg == "process_limit" and status == "ok":
                    status = "process_limit"
                if waited == WAIT_OBJECT_0:
                    break
                if status == "ok":
                    if cpu_ms > limits.cpu_ms:
                        status = "cpu_limit"
                    elif wall_ms > limits.wall_ms:
                        status = "wall_limit"
                    elif out_reader.overflowed or acct.IoInfo.WriteTransferCount > limits.max_write_bytes:
                        # Writes to files count too: a job can't cap disk use, so this stops a
                        # program filling the disk from its working folder
                        status = "output_limit"
                if status in ("cpu_limit", "wall_limit", "output_limit"):
                    TerminateJobObject(job, 1)
                    WaitForSingleObject(pi.hProcess, 5000)
                    break
            # The process may have left children (compilers); end the whole job
            TerminateJobObject(job, 1)
            wall_ms = int((time.perf_counter() - start) * 1000)
            cpu_ms = self._cpu_ms(job, acct)
            msg = self._drain_messages(port)
            if msg == "memory_limit" and status == "ok":
                status = "memory_limit"
            code = wintypes.DWORD()
            GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
            ext = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            QueryInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(ext),
                                      ctypes.sizeof(ext), None)
            peak_kb = int(ext.PeakJobMemoryUsed // 1024)
        finally:
            CloseHandle(pi.hProcess)
            CloseHandle(port)
            CloseHandle(job)

        out_reader.join(5)
        err_reader.join(5)
        _empty_container_temp(worker)
        if out_reader.overflowed and status == "ok":
            status = "output_limit"
        exit_code = code.value
        if status == "ok" and peak_kb >= limits.memory_mb * 1024 and exit_code != 0:
            status = "memory_limit"
        return RunResult(
            status=status,
            exit_code=exit_code,
            cpu_ms=cpu_ms,
            wall_ms=wall_ms,
            peak_memory_kb=peak_kb,
            stdout=out_reader.data(),
            stdout_truncated=out_reader.overflowed,
            stderr=strip_startup_noise(err_reader.data()),
            crash_reason=NTSTATUS_REASONS.get(exit_code, ""),
        )

    @staticmethod
    def _cpu_ms(job, acct) -> int:
        """CPU time of the whole job; also refreshes acct.IoInfo (bytes written so far)."""
        QueryInformationJobObject(job, JobObjectBasicAndIoAccountingInformation, ctypes.byref(acct),
                                  ctypes.sizeof(acct), None)
        return int((acct.BasicInfo.TotalUserTime + acct.BasicInfo.TotalKernelTime) // 10_000)

    @staticmethod
    def _drain_messages(port) -> Optional[str]:
        found = None
        n = wintypes.DWORD()
        key = ULONG_PTR()
        ov = ctypes.c_void_p()
        while GetQueuedCompletionStatus(port, ctypes.byref(n), ctypes.byref(key), ctypes.byref(ov), 0):
            if n.value in (JOB_OBJECT_MSG_JOB_MEMORY_LIMIT, JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT):
                found = "memory_limit"
            elif n.value == JOB_OBJECT_MSG_ACTIVE_PROCESS_LIMIT and found is None:
                found = "process_limit"
        return found
