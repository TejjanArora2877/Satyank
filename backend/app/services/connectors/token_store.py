"""
Secrets of the school connectors (refresh tokens, a school's own client secret), kept in
the operating system's credential store through `keyring`: Windows Credential Manager,
macOS Keychain or the Secret Service on Linux. Nothing secret is written to SQLite.

Windows limits one stored credential to 2,560 bytes (1,280 characters), and Microsoft
refresh tokens can be longer, so each value is saved in pieces under "<name>#0",
"<name>#1", ... with the count under "<name>#n".
"""
import logging
from typing import Optional

from backend.app.errors import UserFacingError

logger = logging.getLogger(__name__)

SERVICE = "Satyank"
_PIECE_CHARS = 1000

_backend = None  # tests put an in-memory store here


class MemoryKeyring:
    """In-memory stand-in with keyring's API, for tests."""

    def __init__(self):
        self.values = {}

    def get_password(self, service, name):
        return self.values.get((service, name))

    def set_password(self, service, name, value):
        self.values[(service, name)] = value

    def delete_password(self, service, name):
        if (service, name) not in self.values:
            raise KeyError(name)
        del self.values[(service, name)]


def set_backend(backend):
    global _backend
    _backend = backend


def _store():
    if _backend is not None:
        return _backend
    import keyring
    return keyring


def _unavailable(exc: BaseException) -> UserFacingError:
    logger.error(f"Credential store unavailable: {exc!r}")
    return UserFacingError(
        "Satyank couldn't use this computer's secure credential store to keep the sign-in. "
        "On Linux, install and unlock a keyring such as GNOME Keyring or KWallet."
    )


def load(name: str) -> Optional[str]:
    store = _store()
    try:
        count = store.get_password(SERVICE, f"{name}#n")
        if count is None:
            return None
        pieces = [store.get_password(SERVICE, f"{name}#{i}") for i in range(int(count))]
    except Exception as e:
        raise _unavailable(e)
    if any(p is None for p in pieces):
        return None
    return "".join(pieces)


def save(name: str, value: str):
    delete(name)
    store = _store()
    pieces = [value[i:i + _PIECE_CHARS] for i in range(0, len(value), _PIECE_CHARS)] or [""]
    try:
        for i, piece in enumerate(pieces):
            store.set_password(SERVICE, f"{name}#{i}", piece)
        # Written last: a half-saved value is never read back
        store.set_password(SERVICE, f"{name}#n", str(len(pieces)))
    except Exception as e:
        raise _unavailable(e)


def delete(name: str):
    store = _store()
    try:
        count = store.get_password(SERVICE, f"{name}#n")
    except Exception:
        return
    entries = [f"{name}#n"] + [f"{name}#{i}" for i in range(int(count or 0))]
    for entry in entries:
        try:
            store.delete_password(SERVICE, entry)
        except Exception:
            pass  # already gone
