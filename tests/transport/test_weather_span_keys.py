"""The weather page's span keys (#623): - and + step 6/12/24/48 h on this display only; the span is gone after the idle
time and on a page change; other pages refuse the keys. Synthetic data."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.test_weather_scene import full  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core import keyboard as K  # noqa: E402
from ttywall.core.state import Snapshot  # noqa: E402


def cfg(hours=None):
    g = {"scene": "weather", "style": "pro", "source": "wf", "title": "Northfield"}
    if hours is not None:
        g["hours"] = hours
    return build_config({
        "plugins": [{"id": "wf", "type": "clock"}],
        "pages": {"text": {"boxes": []}, "wx": {"boxes": [], "graphics": g}},
        "displays": {"d1": {"pages": ["text", "wx"], "mode": "graphics", "keyboard": {"mode": "navigate", "idle": 20}}},
    })


class KRig(CamRig):
    def __init__(self, clock, config):
        super().__init__(clock, config)
        self.v.caps = ("keys",)

    def key(self, *names):
        for n in names:
            self.reg.keyboard.on_key(self.v, n)
            self.clock.advance(0.05)
        self.clock.advance(0.2)
        self.reg.render_pass()


@pytest.fixture
def rig(clock):
    def make(config=None):
        r = KRig(clock, config or cfg())
        r.store.register_source("wf", 60.0)
        r.store.publish("wf", Snapshot(facts=full()))
        r.reg.add(r.v)
        r.go("wx")
        return r
    return make


def test_keys_are_in_the_key_table_and_only_resolve_on_a_weather_page():
    assert K.resolve("-", K.PAGE, weather=True) == "wx_shorter"
    assert K.resolve("+", K.PAGE, weather=True) == "wx_longer" and K.resolve("=", K.PAGE, weather=True) == "wx_longer"
    assert K.resolve("-", K.PAGE) is None and K.resolve("+", K.PAGE) is None
    assert {"-", "+", "="} <= set(K.keys_for(K.NAVIGATE))
    assert ("- +", "span 12 h", 1) in K.clock_hints(K.NAVIGATE, span=12)
    assert not any(k == "- +" for k, _l, _r in K.clock_hints(K.NAVIGATE))
    assert any("span" in what for _k, what in K.gfx_key_help(K.NAVIGATE, clock=True, weather=True))


def test_keys_step_the_span_and_stop_at_the_ends(rig):
    r = rig()
    sc = r.v.gfx_pump.scene
    assert sc.span == 24
    r.key("-")
    assert sc.span == 12
    r.key("-", "-")
    assert sc.span == 6 and r.v.keys.message                     # the shortest: said, not changed
    r.key("+", "+", "+")
    assert sc.span == 48
    r.key("=")
    assert sc.span == 48
    assert r.reg.keyboard.footer(r.v, r.clock(), graphics=True)[0]


def test_page_option_is_the_start_and_the_idle_time_returns_to_it(rig):
    r = rig(cfg(12))
    sc = r.v.gfx_pump.scene
    assert sc.span == 12
    r.key("+")
    assert sc.span == 24
    r.clock.advance(25)
    r.reg.render_pass()
    assert sc.span == 12


def test_a_page_change_ends_it_and_it_is_this_display_only(rig):
    r = rig()
    sc = r.v.gfx_pump.scene
    r.key("+")
    assert sc.span == 48
    r.key("<")
    r.key(">")
    r.go("wx")
    r.key("-")                                                  # any key after a page change: the view started over
    assert r.v.gfx_pump.scene.span == 12
    assert r.reg.config.pages["wx"]["graphics"].get("hours") is None   # the page itself is untouched


def test_other_pages_refuse_the_keys(rig):
    r = rig()
    r.go("text")
    r.key("+")
    assert r.v.keys.wx.hours is None
