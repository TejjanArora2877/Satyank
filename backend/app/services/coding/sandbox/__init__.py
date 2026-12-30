"""The code sandbox for this operating system (see base.py for the interface)."""
from __future__ import annotations

import sys
import threading
from typing import Optional

from .base import Limits, RunResult, Sandbox, SandboxUnavailable

__all__ = ["Limits", "RunResult", "Sandbox", "SandboxUnavailable", "get_sandbox"]

_sandbox: Optional[Sandbox] = None
_lock = threading.Lock()


def get_sandbox() -> Sandbox:
    """The backend for this OS. Raises SandboxUnavailable if it can't work here."""
    global _sandbox
    with _lock:
        if _sandbox is None:
            if sys.platform == "win32":
                from .windows import WindowsSandbox
                _sandbox = WindowsSandbox()
            elif sys.platform == "darwin":
                from .macos import MacSandbox
                _sandbox = MacSandbox()
            else:
                from .linux import LinuxSandbox
                _sandbox = LinuxSandbox()
        return _sandbox
