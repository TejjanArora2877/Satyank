"""Satyank's own title bar on Windows, in place of the system one.

The window stays an ordinary resizable window. A hook on its window procedure only
stops Windows from reserving the title strip, so the page reaches the top edge; the side
and bottom resize borders, snapping and the shadow are left as they are. WebView2's
non-client region support then reads the page's CSS `app-region`:

- `drag` areas move the window, double-click maximizes and right-click opens the system menu;
- `minimize`, `maximize` and `close` act as the system buttons (maximize shows Snap Layouts).

Must run on the window's UI thread: call install() through the form's Invoke.
"""
import ctypes
import sys
from ctypes import wintypes

WM_NCCALCSIZE = 0x0083
GWLP_WNDPROC = -4
SWP_REFRAME = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE NOMOVE NOZORDER NOACTIVATE FRAMECHANGED


class _NcCalcSizeParams(ctypes.Structure):
    _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]


if sys.platform == "win32":
    _WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )
    _user32 = ctypes.windll.user32
    _user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    _user32.CallWindowProcW.restype = ctypes.c_ssize_t
    _user32.CallWindowProcW.argtypes = [
        ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    _user32.IsZoomed.argtypes = [wintypes.HWND]
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT
    ]

# hwnd -> window procedure. Holding the ctypes callback keeps it from being freed.
_installed: dict[int, object] = {}


def supported() -> bool:
    return sys.platform == "win32"


def is_maximized(hwnd: int) -> bool:
    return bool(_user32.IsZoomed(hwnd))


def install(form) -> int:
    """Hands the title strip of a pywebview WinForms window to the page. Returns its handle."""
    form.webview.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True

    hwnd = form.Handle.ToInt64()
    if hwnd in _installed:
        return hwnd
    previous = {}

    @_WNDPROC
    def window_proc(h, msg, wparam, lparam):
        if msg == WM_NCCALCSIZE and wparam:
            rect = _NcCalcSizeParams.from_address(lparam).rgrc[0]
            top, left = rect.top, rect.left
            result = _user32.CallWindowProcW(previous["proc"], h, msg, wparam, lparam)
            # Windows has fitted the frame in; take the title strip back. A maximized window
            # hangs past the screen edge by its border, so keep that much off the top too.
            rect.top = top + (rect.left - left if _user32.IsZoomed(h) else 0)
            return result
        return _user32.CallWindowProcW(previous["proc"], h, msg, wparam, lparam)

    previous["proc"] = _user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(window_proc, ctypes.c_void_p))
    _installed[hwnd] = window_proc
    _user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_REFRAME)  # recalculate the frame now
    return hwnd
