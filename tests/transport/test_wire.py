import pytest

from ttywall.transport.wire import MAX_PAYLOAD, FrameDecoder, WireError, encode_frame, encode_json


def test_roundtrip_and_split():
    data = encode_frame("D", b"abc") + encode_json("H", {"t": 1.5}) + encode_frame(b"R")
    d = FrameDecoder()
    out = []
    for i in range(len(data)):
        out += d.feed(data[i : i + 1])
    assert out == [(b"D", b"abc"), (b"H", b'{"t":1.5}'), (b"R", b"")]
    assert FrameDecoder().feed(data) == out


def test_header_layout():
    assert encode_frame("D", b"xy") == b"D\x00\x00\x00\x02xy"


def test_unknown_type():
    with pytest.raises(WireError):
        FrameDecoder().feed(b"X\x00\x00\x00\x00")
    with pytest.raises(WireError):
        encode_frame("Z")


def test_oversize():
    with pytest.raises(WireError):
        FrameDecoder().feed(b"D" + (MAX_PAYLOAD + 1).to_bytes(4, "big"))
    with pytest.raises(WireError):
        encode_frame("D", b"x" * (MAX_PAYLOAD + 1))
    # exactly the limit is fine
    d = FrameDecoder()
    assert d.feed(encode_frame("D", b"x" * MAX_PAYLOAD))[0][0] == b"D"
