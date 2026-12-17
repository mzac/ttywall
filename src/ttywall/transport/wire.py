"""Framing for the ``ttywall`` SSH subsystem: 1 byte type, 4 bytes big-endian length, payload.

See docs/wire.md for the protocol description.
"""

from __future__ import annotations

import json
import struct
from typing import Any

FRAME_TYPES = b"JDHCSR"
MAX_PAYLOAD = 1 << 20
_HEADER = struct.Struct(">cI")


class WireError(Exception):
    """Protocol violation: the connection must be dropped."""


def _type_byte(ftype: bytes | str) -> bytes:
    b = ftype.encode("ascii") if isinstance(ftype, str) else bytes(ftype)
    if len(b) != 1 or b not in (bytes([c]) for c in FRAME_TYPES):
        raise WireError(f"unknown frame type {ftype!r}")
    return b


def encode_frame(ftype: bytes | str, payload: bytes = b"") -> bytes:
    b = _type_byte(ftype)
    if len(payload) > MAX_PAYLOAD:
        raise WireError(f"payload too large ({len(payload)} bytes)")
    return _HEADER.pack(b, len(payload)) + payload


def encode_json(ftype: bytes | str, obj: Any) -> bytes:
    return encode_frame(ftype, json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


class FrameDecoder:
    """Incremental decoder: feed arbitrary chunks, get complete ``(type, payload)`` pairs."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[tuple[bytes, bytes]]:
        self._buf += data
        out: list[tuple[bytes, bytes]] = []
        while len(self._buf) >= _HEADER.size:
            t, n = _HEADER.unpack_from(self._buf)
            if t not in (bytes([c]) for c in FRAME_TYPES):
                raise WireError(f"unknown frame type {t!r}")
            if n > MAX_PAYLOAD:
                raise WireError(f"frame length {n} exceeds limit")
            if len(self._buf) < _HEADER.size + n:
                break
            out.append((t, bytes(self._buf[_HEADER.size : _HEADER.size + n])))
            del self._buf[: _HEADER.size + n]
        return out


def parse_json(payload: bytes) -> dict[str, Any]:
    """Decode a JSON object payload; raises WireError otherwise."""
    try:
        obj = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise WireError(f"bad JSON payload: {e}") from None
    if not isinstance(obj, dict):
        raise WireError("JSON payload must be an object")
    return obj
