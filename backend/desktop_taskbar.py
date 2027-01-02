"""Gives Satyank's window its own taskbar button and icon on Windows.

Setting the app ID for the whole process is not enough when Python comes from the
Microsoft Store: Store apps run with their package's identity, and the taskbar shows the
package's (Python's) icon for every window. An app ID set on the window itself takes
precedence, so the button groups as Satyank and uses the window's own icon.

Set it before the window is first shown (pywebview's before_show event, on the UI thread).
"""
import ctypes
import logging
import sys
import uuid
from ctypes import wintypes

APP_ID = "Satyank.Desktop"

logger = logging.getLogger("satyank.desktop")

_IID_IPROPERTYSTORE = "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"
_FMTID_APPUSERMODEL = "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"
_PID_APPUSERMODEL_ID = 5
_VT_LPWSTR = 31


class _Guid(ctypes.Structure):
    _fields_ = [
        ("data1", wintypes.DWORD),
        ("data2", wintypes.WORD),
        ("data3", wintypes.WORD),
        ("data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, text: str) -> "_Guid":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _PropertyKey(ctypes.Structure):
    _fields_ = [("fmtid", _Guid), ("pid", wintypes.DWORD)]


class _PropVariant(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("reserved", ctypes.c_ushort * 3),
        ("value", ctypes.c_wchar_p),
        ("padding", ctypes.c_void_p),
    ]


def claim_process() -> None:
    """The process-wide app ID: enough with python.org Python, ignored by Store Python."""
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)


def claim_window(hwnd: int) -> None:
    """Sets the app ID on the window itself, which also overrides a Store package's."""
    if sys.platform != "win32":
        return
    store = ctypes.c_void_p()
    iid = _Guid.parse(_IID_IPROPERTYSTORE)
    try:
        ctypes.windll.shell32.SHGetPropertyStoreForWindow(
            wintypes.HWND(hwnd), ctypes.byref(iid), ctypes.byref(store)
        )
        # IPropertyStore methods by vtable slot: 2 Release, 6 SetValue, 7 Commit
        vtable = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        set_value = ctypes.WINFUNCTYPE(
            ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(_PropertyKey), ctypes.POINTER(_PropVariant)
        )(vtable[6])
        commit = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p)(vtable[7])
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
        try:
            key = _PropertyKey(_Guid.parse(_FMTID_APPUSERMODEL), _PID_APPUSERMODEL_ID)
            value = _PropVariant(vt=_VT_LPWSTR, value=APP_ID)
            set_value(store, ctypes.byref(key), ctypes.byref(value))
            commit(store)
        finally:
            release(store)
    except OSError:
        # The window still works; the taskbar just shows Python's icon
        logger.warning("Could not give the window its own taskbar icon.", exc_info=True)
