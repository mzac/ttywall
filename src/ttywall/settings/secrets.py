"""Secrets at rest: AES-256-GCM, random 96-bit nonce per value, the owner
(kind, id) and field name as associated data (a ciphertext cannot be moved to
another field). Master key: ``TTYWALL_SECRET_KEY`` / ``TTYWALL_SECRET_KEY_FILE``,
else generated in ``<data dir>/secret.key`` (mode 0600).

A value that cannot be decrypted raises ``NeedsReentry`` (never a crash of the
server): the source using it shows ``auth_failed``, everything else works.
Values never appear in messages or logs.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import os
import secrets as _secrets
from pathlib import Path
from typing import Mapping

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = logging.getLogger(__name__)

KEY_FILE = "secret.key"
_SALT = b"ttywall-secret-key-v1"


class NeedsReentry(Exception):
    """A stored secret cannot be decrypted with the current master key."""


class MasterKeyError(Exception):
    """The master key cannot be read or created (message is safe to print)."""


def _parse_key(text: str) -> bytes:
    """32 bytes as hex or base64 are used as is; any other non-empty string is
    stretched with scrypt (so a passphrase works)."""
    t = text.strip()
    if not t:
        raise MasterKeyError("the secret key is empty")
    if len(t) == 64:
        try:
            return bytes.fromhex(t)
        except ValueError:
            pass
    # standard base64 (`openssl rand -base64 32`) goes straight to b64decode: urlsafe_b64decode warns about '+'/'/'
    # (and future Python versions drop them)
    decoders = (base64.b64decode,) if ("+" in t or "/" in t) else (base64.urlsafe_b64decode, base64.b64decode)
    for dec in decoders:
        try:
            raw = dec(t + "=" * (-len(t) % 4))
        except (binascii.Error, ValueError):
            continue
        if len(raw) == 32:
            return raw
    return hashlib.scrypt(t.encode(), salt=_SALT, n=2**14, r=8, p=1, dklen=32)


def new_key_text() -> str:
    return base64.urlsafe_b64encode(_secrets.token_bytes(32)).decode().rstrip("=")


class SecretBox:
    def __init__(self, key: bytes, source: str = "memory") -> None:
        if len(key) != 32:
            raise MasterKeyError("the master key must be 32 bytes")
        self._aes = AESGCM(key)
        self._key = key  # only for wrapping into a passphrase-protected backup (16.3); never logged or returned
        self.key_id = hashlib.sha256(b"ttywall-key-id" + key).hexdigest()[:12]
        self.source = source  # 'env' | 'file' | 'generated' | 'memory' (never the key itself)

    def export_key(self) -> bytes:
        """The raw master key. Only ``settings.backup`` calls this, and wraps it with a passphrase at once."""
        return self._key

    def __repr__(self) -> str:
        return f"SecretBox(key_id={self.key_id}, source={self.source})"

    @classmethod
    def from_key_text(cls, text: str, source: str = "env") -> "SecretBox":
        return cls(_parse_key(text), source)

    @classmethod
    def load(cls, data_dir: str | os.PathLike[str] | None,
             env: Mapping[str, str] | None = None) -> "SecretBox":
        """Env var, env-named file, else ``<data_dir>/secret.key`` (created on
        first use), else (no data dir) a throwaway in-memory key."""
        env = os.environ if env is None else env
        if env.get("TTYWALL_SECRET_KEY"):
            return cls.from_key_text(env["TTYWALL_SECRET_KEY"], "env")
        kf = env.get("TTYWALL_SECRET_KEY_FILE")
        if kf:
            try:
                return cls.from_key_text(Path(kf).read_text(encoding="utf-8"), "file")
            except OSError as e:
                raise MasterKeyError(f"cannot read TTYWALL_SECRET_KEY_FILE {kf!r}: {e.strerror}") from None
        if data_dir is None:
            return cls(_secrets.token_bytes(32), "memory")
        path = Path(data_dir) / KEY_FILE
        try:
            if path.exists():
                return cls.from_key_text(path.read_text(encoding="utf-8"), "file")
            path.parent.mkdir(parents=True, exist_ok=True)
            text = new_key_text()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            log.info("generated a new master key in %s", path)
            return cls.from_key_text(text, "generated")
        except FileExistsError:  # raced with another start: read theirs
            return cls.from_key_text(path.read_text(encoding="utf-8"), "file")
        except OSError as e:
            raise MasterKeyError(f"cannot read or create the master key {str(path)!r}: {e.strerror}") from None

    @staticmethod
    def _aad(kind: str, owner: str, name: str) -> bytes:
        return f"{kind}\x1f{owner}\x1f{name}".encode()

    def encrypt(self, kind: str, owner: str, name: str, value: str) -> tuple[bytes, bytes]:
        nonce = _secrets.token_bytes(12)
        return nonce, self._aes.encrypt(nonce, value.encode("utf-8"), self._aad(kind, owner, name))

    def decrypt(self, kind: str, owner: str, name: str, nonce: bytes, ciphertext: bytes) -> str:
        try:
            return self._aes.decrypt(nonce, ciphertext, self._aad(kind, owner, name)).decode("utf-8")
        except (InvalidTag, ValueError):
            raise NeedsReentry(f"secret {name!r} of {kind}/{owner} needs re-entry") from None
