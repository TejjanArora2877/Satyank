"""The code that proves a classroom is the teacher's own computer.

The teacher's screen shows it and the student types it once. It is derived from the public
key of the teacher's computer, so an imposter on the network would need a key that gives the
same eight characters. scrypt makes each try cost about 50 ms and 16 MB, which puts the
2^39 tries that takes out of reach.

Used by the host (services/classroom.py) and by a student's app, which has none of the
backend's packages: standard library and cryptography only.
"""
from __future__ import annotations

import hashlib
import hmac

DEFAULT_PORT = 8443
# No 0/O, 1/I/L: codes are read off a screen or paper
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LENGTH = 8
# How a student's app passes the code on when they ask to join a class (services/join_requests.py)
HEADER = "x-satyank-classroom-code"


def of_certificate(pem: str) -> str:
    """The code ("ABCD-EFGH") of the key in a PEM certificate."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    key = x509.load_pem_x509_certificate(pem.encode("ascii")).public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    number = int.from_bytes(hashlib.scrypt(key, salt=b"satyank-classroom-code-1", n=2 ** 14, r=8, p=1, dklen=32), "big")
    chars = ""
    for _ in range(LENGTH):
        number, i = divmod(number, len(ALPHABET))
        chars += ALPHABET[i]
    return f"{chars[:4]}-{chars[4:]}"


def normalize(text: str) -> str:
    """A typed code as "ABCD-EFGH"; ValueError says what is wrong with it."""
    chars = "".join(c for c in (text or "").upper() if c not in " -")
    if not chars:
        raise ValueError("Type the classroom code your teacher shows.")
    if len(chars) != LENGTH or any(c not in ALPHABET for c in chars):
        raise ValueError(f"A classroom code has {LENGTH} letters and digits, like ABCD-EFGH. Check it and try again.")
    return f"{chars[:4]}-{chars[4:]}"


def matches(pem: str, code: str) -> bool:
    return hmac.compare_digest(of_certificate(pem), code)
