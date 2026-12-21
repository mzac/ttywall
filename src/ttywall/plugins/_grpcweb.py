"""A minimal protobuf reader and gRPC-Web framing for ttywall's own plugins (no gRPC library, no .proto compiler).

Only what a read-only status query needs: ``encode_message`` builds a request of nested length-delimited fields,
``frame`` wraps it for gRPC-Web, ``unframe`` splits an answer into the message and the trailers, ``parse`` turns a
message into ``{field number: [values]}`` and the ``f32``/``u64``/``packed_f32`` helpers read typed values.
Everything raises ``ValueError`` on malformed input (``WireTypeError`` for a field of an unexpected wire type);
nothing here does I/O.
"""

from __future__ import annotations

import struct
from typing import Any

MAX_DEPTH = 6
MAX_FIELDS = 20000

VARINT, FIXED64, LEN, FIXED32 = 0, 1, 2, 5


class WireTypeError(ValueError):
    """A field is present with another wire type than the reader expects (a field number that means something else
    in this version of the message). Callers that read optional fields may treat it as absent."""


def _varint(data: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        if i >= len(data) or shift > 63:
            raise ValueError("truncated or oversized varint")
        b = data[i]
        i += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, i
        shift += 7


def parse(data: bytes) -> dict[int, list[Any]]:
    """``{field number: [value, ...]}``: varints and fixed32/fixed64 as ``int`` (use ``f32``/``f64`` to read a float),
    length-delimited fields as ``bytes`` (parse them again as a message, or ``packed_f32``)."""
    out: dict[int, list[Any]] = {}
    i, count = 0, 0
    while i < len(data):
        key, i = _varint(data, i)
        field, wire = key >> 3, key & 7
        if field == 0:
            raise ValueError("field number 0")
        count += 1
        if count > MAX_FIELDS:
            raise ValueError("message has too many fields")
        if wire == VARINT:
            v, i = _varint(data, i)
        elif wire == FIXED32:
            if i + 4 > len(data):
                raise ValueError("truncated fixed32")
            v, i = int.from_bytes(data[i:i + 4], "little"), i + 4
        elif wire == FIXED64:
            if i + 8 > len(data):
                raise ValueError("truncated fixed64")
            v, i = int.from_bytes(data[i:i + 8], "little"), i + 8
        elif wire == LEN:
            n, i = _varint(data, i)
            if i + n > len(data):
                raise ValueError("truncated length-delimited field")
            v, i = bytes(data[i:i + n]), i + n
        else:
            raise ValueError(f"unsupported wire type {wire}")
        out.setdefault(field, []).append((wire, v))
    return out


def _one(msg: dict[int, list[Any]], field: int, wire: int) -> Any:
    vals = msg.get(field)
    if not vals:
        return None
    w, v = vals[-1]
    if w != wire:
        raise WireTypeError(f"field {field} has wire type {w}, expected {wire}")
    return v


def f32(msg: dict[int, list[Any]], field: int) -> float | None:
    """The float at ``field``; ``None`` when absent or not a finite number (NaN means "no measurement")."""
    v = _one(msg, field, FIXED32)
    if v is None:
        return None
    x = struct.unpack("<f", v.to_bytes(4, "little"))[0]
    if x != x or x in (float("inf"), float("-inf")):
        return None
    return float(x)


def u64(msg: dict[int, list[Any]], field: int) -> int | None:
    return _one(msg, field, VARINT)


def boolean(msg: dict[int, list[Any]], field: int) -> bool | None:
    v = u64(msg, field)
    return None if v is None else bool(v)


def sub(msg: dict[int, list[Any]], field: int) -> dict[int, list[Any]] | None:
    """The embedded message at ``field`` (the last one when repeated), parsed; ``None`` when absent."""
    v = _one(msg, field, LEN)
    return None if v is None else parse(v)


def subs(msg: dict[int, list[Any]], field: int, limit: int = 1000) -> list[dict[int, list[Any]]]:
    out = []
    for w, v in msg.get(field, [])[:limit]:
        if w != LEN:
            raise ValueError(f"field {field} is not a message")
        out.append(parse(v))
    return out


# ---- writing (requests only) ---------------------------------------------------------------------------------


def _enc_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def encode_message(fields: dict[int, bytes | int]) -> bytes:
    """``{field: bytes}`` -> length-delimited (an embedded message, possibly empty); ``{field: int}`` -> varint."""
    out = bytearray()
    for field, v in sorted(fields.items()):
        if isinstance(v, int):
            out += _enc_varint(field << 3 | VARINT) + _enc_varint(v)
        else:
            out += _enc_varint(field << 3 | LEN) + _enc_varint(len(v)) + v
    return bytes(out)


# ---- gRPC-Web framing ----------------------------------------------------------------------------------------


def frame(message: bytes, flag: int = 0) -> bytes:
    return bytes([flag]) + len(message).to_bytes(4, "big") + message


def unframe(body: bytes) -> tuple[list[bytes], dict[str, str]]:
    """Split a gRPC-Web body into its data messages and its trailers (``grpc-status`` ...)."""
    msgs: list[bytes] = []
    trailers: dict[str, str] = {}
    i = 0
    while i < len(body):
        if i + 5 > len(body):
            raise ValueError("truncated gRPC-Web frame header")
        flag, n = body[i], int.from_bytes(body[i + 1:i + 5], "big")
        i += 5
        if i + n > len(body):
            raise ValueError("truncated gRPC-Web frame")
        chunk, i = body[i:i + n], i + n
        if flag & 0x80:
            for line in chunk.decode("utf-8", "replace").split("\r\n"):
                k, _, v = line.partition(":")
                if k.strip():
                    trailers[k.strip().lower()] = v.strip()
        elif flag & 1:
            raise ValueError("compressed gRPC-Web message")
        else:
            msgs.append(chunk)
    return msgs, trailers
