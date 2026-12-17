"""MaskGuard: the RFC 6455 5.1 mask check in front of aiohttp's reader, fed in arbitrary chunks."""

import os
import struct

from ttywall.transport.displayws import MaskGuard


def frame(payload: bytes, mask: bool = True, op: int = 2) -> bytes:
    n = len(payload)
    m = 0x80 if mask else 0
    if n < 126:
        head = bytes([0x80 | op, m | n])
    elif n < 65536:
        head = bytes([0x80 | op, m | 126]) + struct.pack(">H", n)
    else:
        head = bytes([0x80 | op, m | 127]) + struct.pack(">Q", n)
    return head + (os.urandom(4) if mask else b"") + payload


class Inner:
    def __init__(self):
        self.data = b""

    def feed_data(self, d):
        self.data += d
        return False, b""

    def feed_eof(self):
        pass


def run(stream: bytes, chunk: int):
    inner, hits = Inner(), []
    g = MaskGuard(inner, lambda: hits.append(1))
    for i in range(0, len(stream), chunk):
        g.feed_data(stream[i:i + chunk])
    return inner.data, hits


def test_masked_frames_pass_unchanged_in_any_chunking():
    stream = frame(b"J{}") + frame(b"x" * 200) + frame(b"y" * 70000) + frame(b"")
    for chunk in (1, 2, 3, 7, 1000, len(stream)):
        data, hits = run(stream, chunk)
        assert data == stream and hits == []


def test_unmasked_frame_after_masked_ones_is_caught_and_dropped():
    good = frame(b"J{}") + frame(b"z" * 300)
    for chunk in (1, 5, 4096):
        data, hits = run(good + frame(b"S{}", mask=False) + frame(b"R"), chunk)
        assert hits == [1] and len(data) <= len(good) + 1  # at most the first header byte of the bad frame
