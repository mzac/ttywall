"""Frames of the display protocol, version 2 (docs/wire.md): one WebSocket binary message is one frame,
1 byte type followed by the payload. The WebSocket layer does the framing, so there is no length field."""

from __future__ import annotations

import json
from typing import Any

FRAME_TYPES = b"JDHCSRGPAK"
MAX_PAYLOAD = 1 << 20
PROTO = 2


class WireError(Exception):
    """Protocol violation: the connection must be closed."""


def _type_byte(ftype: bytes | str) -> bytes:
    b = ftype.encode("ascii") if isinstance(ftype, str) else bytes(ftype)
    if len(b) != 1 or b not in (bytes([c]) for c in FRAME_TYPES):
        raise WireError(f"unknown frame type {ftype!r}")
    return b


def encode_frame(ftype: bytes | str, payload: bytes = b"") -> bytes:
    b = _type_byte(ftype)
    if len(payload) > MAX_PAYLOAD:
        raise WireError(f"payload too large ({len(payload)} bytes)")
    return b + payload


def encode_json(ftype: bytes | str, obj: Any) -> bytes:
    return encode_frame(ftype, json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def split_frame(message: bytes) -> tuple[bytes, bytes]:
    """One received message -> (type, payload); raises ``WireError`` for an empty message, an unknown type or
    an oversized payload."""
    if not message:
        raise WireError("empty message")
    t = message[:1]
    if t not in (bytes([c]) for c in FRAME_TYPES):
        raise WireError(f"unknown frame type {t!r}")
    if len(message) - 1 > MAX_PAYLOAD:
        raise WireError("payload too large")
    return t, message[1:]


KEY_PAYLOAD_MAX = 64


def parse_key(payload: bytes) -> str:
    """A ``K`` payload (wire.md 4.2): ``{"k": "<1-8 characters>"}``, at most 64 bytes. Raises ``WireError``
    for anything else (the connection is then closed with 4400)."""
    if len(payload) > KEY_PAYLOAD_MAX:
        raise WireError("key frame too large")
    obj = parse_json(payload)
    k = obj.get("k")
    if set(obj) != {"k"} or not isinstance(k, str) or not 1 <= len(k) <= 8:
        raise WireError("bad key frame")
    return k


def parse_json(payload: bytes) -> dict[str, Any]:
    """Decode a JSON object payload; raises WireError otherwise."""
    try:
        obj = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise WireError(f"bad JSON payload: {e}") from None
    if not isinstance(obj, dict):
        raise WireError("JSON payload must be an object")
    return obj
