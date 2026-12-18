"""The keyboard tells a radar picture from a camera page and from a text page with pixel boxes (#150)."""
from __future__ import annotations

from types import SimpleNamespace

from ttywall.core import keyboard as K
from ttywall.transport.keysession import Keyboard


def _v(pump, key):
    return SimpleNamespace(gfx_pump=pump, gfx_key=key)


def test_picture_kinds():
    assert Keyboard.picture(_v(None, None)) is None
    assert Keyboard.picture(_v(object(), ("fr24", (), 15, 500))) == "radar"
    assert Keyboard.picture(_v(object(), ("cameras", (), 15, 500, 1, 8))) == "cameras"
    assert Keyboard.picture(_v(object(), ("layer", (), (10, 20), 15, 500))) is None  # a text page with boxes


def test_camera_page_hints_have_no_radar_keys():
    hints = K.picture_hints(K.NAVIGATE)
    labels = {label for _k, label, _r in hints}
    assert {"page", "pause", "help"} <= labels
    assert not labels & {"zoom", "pan", "sweep", "radar control", "centre", "select"}
    assert ("m", "mute", 6) in K.picture_hints(K.OPERATE)
