import pytest

from ttywall.transport.wire import MAX_PAYLOAD, WireError, encode_frame, encode_json, parse_json, split_frame


def test_roundtrip():
    for frame, want in ((encode_frame("D", b"abc"), (b"D", b"abc")), (encode_json("H", {"t": 1.5}), (b"H", b'{"t":1.5}')),
                        (encode_frame(b"R"), (b"R", b""))):
        assert split_frame(frame) == want


def test_layout_is_type_byte_then_payload():
    assert encode_frame("D", b"xy") == b"Dxy"


def test_unknown_type_and_empty():
    for bad in (b"Xabc", b"", b"j"):
        with pytest.raises(WireError):
            split_frame(bad)
    with pytest.raises(WireError):
        encode_frame("Z")


def test_oversize():
    with pytest.raises(WireError):
        split_frame(b"D" + b"x" * (MAX_PAYLOAD + 1))
    with pytest.raises(WireError):
        encode_frame("D", b"x" * (MAX_PAYLOAD + 1))
    assert split_frame(encode_frame("D", b"x" * MAX_PAYLOAD))[0] == b"D"


def test_parse_json():
    assert parse_json(b'{"a":1}') == {"a": 1}
    for bad in (b"[]", b"\xff", b"{"):
        with pytest.raises(WireError):
            parse_json(bad)
