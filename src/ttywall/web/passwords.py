"""Password hashing: scrypt from the standard library (docs/architecture.md 14.2).

Stored as ``scrypt$N$r$p$salt$hash`` (base64url, no padding) so the parameters can be raised later:
``needs_rehash`` tells a successful login to store a new hash.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os

SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
KEY_BYTES = 32
MIN_LENGTH = 10
MAX_LENGTH = 1024  # scrypt cost does not grow with length, but bodies are bounded anyway


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # maxmem: 128 * N * r bytes plus slack (the default limit of 32 MiB is exactly what N=2^15, r=8 needs)
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=KEY_BYTES,
                          maxmem=128 * n * r * p + 4 * 1024 * 1024)


def hash_password(password: str, *, n: int | None = None, r: int | None = None, p: int | None = None) -> str:
    n, r, p = n or SCRYPT_N, r or SCRYPT_R, p or SCRYPT_P
    salt = os.urandom(SALT_BYTES)
    return f"scrypt${n}${r}${p}${_b64(salt)}${_b64(_scrypt(password, salt, n, r, p))}"


def _parse(stored: str) -> tuple[int, int, int, bytes, bytes] | None:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return None
        return int(n), int(r), int(p), _unb64(salt), _unb64(digest)
    except (ValueError, TypeError):
        return None


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time check. A missing or malformed hash (no usable password) is False after the same work."""
    parsed = _parse(stored) if stored else None
    if parsed is None:
        _scrypt(password, b"\0" * SALT_BYTES, SCRYPT_N, SCRYPT_R, SCRYPT_P)  # keep the timing alike
        return False
    n, r, p, salt, digest = parsed
    if not (2 <= n <= 2 ** 20 and 1 <= r <= 32 and 1 <= p <= 16):  # a tampered row must not eat memory
        return False
    return hmac.compare_digest(_scrypt(password, salt, n, r, p), digest)


def needs_rehash(stored: str) -> bool:
    parsed = _parse(stored)
    return parsed is None or parsed[:3] != (SCRYPT_N, SCRYPT_R, SCRYPT_P)
