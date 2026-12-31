"""Password hashing (argon2id) and the rules a new password must meet."""
from __future__ import annotations

import os
import threading
from typing import Optional, Tuple

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from backend.app.errors import UserFacingError

# argon2-cffi's defaults (RFC 9106 low-memory profile: 64 MiB, 3 passes, 4 lanes)
_hasher = PasswordHasher()
# Verified when the username doesn't exist, so a wrong username takes as long as a wrong password
_DUMMY_HASH = _hasher.hash("satyank-no-such-user")

# Each hash takes 64 MiB: with a class signing in at once, FastAPI's 40 worker threads
# would otherwise need 2.5 GB. Sign-ins queue here instead.
_slots = threading.BoundedSemaphore(max(2, min(8, (os.cpu_count() or 4) // 2)))

MIN_LENGTH = 8
MAX_LENGTH = 256


def hash_password(password: str) -> str:
    with _slots:
        return _hasher.hash(password)


def verify_password(stored_hash: Optional[str], password: str) -> Tuple[bool, bool]:
    """(matches, needs_rehash). An account without a password never matches."""
    with _slots:
        if not stored_hash:
            try:
                _hasher.verify(_DUMMY_HASH, password + "x")
            except (VerificationError, InvalidHashError):
                pass
            return False, False
        try:
            _hasher.verify(stored_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False, False
    return True, _hasher.check_needs_rehash(stored_hash)


def check_new_password(password: str, username: str = "") -> None:
    """Raises UserFacingError when `password` is too weak to set."""
    if len(password) < MIN_LENGTH:
        raise UserFacingError(f"Use at least {MIN_LENGTH} characters.")
    if len(password) > MAX_LENGTH:
        raise UserFacingError(f"Use at most {MAX_LENGTH} characters.")
    if len(set(password)) < 4:
        raise UserFacingError("Use a less repetitive password.")
    if username and password.casefold() == username.casefold():
        raise UserFacingError("The password can't be your username.")
