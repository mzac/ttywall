"""The satellites page (#744) in the viewer registry and on text displays, and the ``satellites.sky`` pixel box.
Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")
pytest.importorskip("sgp4")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx.satellites_data import NOW, view  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.satellites import SatellitesPlugin, SkyWidget  # noqa: E402
from ttywall.render.gfx.satellites import SatellitesScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402
from ttywall.transport.keysession import Keyboard  # noqa: E402


def cfg(g=None, mode="graphics", boxes=None):
    gg = {"scene": "satellites", "source": "sky", **(g or {})}
    return build_config({
        "general": {"timezone": "UTC", "time_format": "24h"},
        "plugins": [{"id": "sky", "type": "satellites"}],
        "pages": {"text": {"boxes": []}, "sat": {"boxes": boxes or [], "graphics": gg}},
        "displays": {"d1": {"pages": ["text", "sat"], "mode": mode}},
    })


def publish(store):
    v = view(now=store.clock())
    store.register_source("sky", 10.0, SatellitesPlugin.widgets)
    store.publish("sky", Snapshot(items=v.items, facts=v.facts))


def test_page_option_reaches_the_scene():
    clock = FakeClock(NOW)
    r = CamRig(clock, cfg({"title": "Above us", "hours": 24}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("sat")
    sc = r.pumps[0].scene
    assert isinstance(sc, SatellitesScene) and sc.title == "Above us" and sc.hours == 24
    assert sc.model(sc._view, clock())[0].cur.name == "ISS (ZARYA)"
    assert r.v.gfx_key[:3] == ("page", "satellites", "sky") and Keyboard.picture(r.v) == "clock"


def test_text_display_and_bad_options():
    r = CamRig(FakeClock(NOW), cfg(mode="text"))
    publish(r.store)
    r.reg.add(r.v)
    r.go("sat")
    assert not r.pumps
    with pytest.raises(ConfigError, match="source"):
        cfg({"source": ""})


def test_text_version_is_the_sources_own_widgets():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    store.pages = cfg().pages
    out = "\n".join(render_page(store, "sat", 160, 45, LINUX_BLOCKS, 0, info(page_name="sat")).text_lines())
    assert "SATELLITE" in out and "ISS (ZARYA)" in out and "NOW" in out
    grid = render_page(store, "sat", 160, 45, LINUX_BLOCKS, 0, info(page_name="sat"), pixels=PixelEnv())
    assert not grid.pixel_marks                      # never a picture under or instead of the page's scene
    for cols, rows in ((20, 4), (40, 8)):
        render_page(store, "sat", cols, rows, LINUX_BLOCKS, 0, info(page_name="sat"))


def test_sky_box_is_a_picture_on_graphics_displays():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    env = PixelEnv(source="sky")
    w = SkyWidget({})
    token = w.pixel_state(store.view("sky"), env, NOW)
    assert token == w.pixel_state(store.view("sky"), env, NOW - 0.0)
    assert token != w.pixel_state(store.view("sky"), env, NOW + 2)      # the countdown of the pass in progress
    assert w.render_pixels(store.view("sky"), env, 480, 270, NOW).size == (480, 270)
    assert SkyWidget({"pixels": False}).pixel_state(store.view("sky"), env, NOW) is None
    store.pages = cfg(boxes=[{"widget": "sky.sky", "at": [0, 0, 12, 12]}]).pages
    assert render_page(store, "sat", 120, 34, LINUX_BLOCKS, 0, info(page_name="sat"), pixels=PixelEnv()).pixel_marks


def test_the_position_is_drawn_only_when_the_page_asks():
    """#775: from process memory to the picture; it is in no fact and not in the pump's key."""
    from ttywall.plugins._adsb import remember_home

    home = (12.3456, -45.6789)
    try:
        for show in (False, True):
            remember_home("sky", home)
            clock = FakeClock(NOW)
            r = CamRig(clock, cfg({"show_position": show}))
            publish(r.store)
            r.reg.add(r.v)
            r.go("sat")
            sc = r.pumps[0].scene
            assert sc._home == (home if show else None)
            assert "12.34" not in repr(r.v.gfx_key) + repr(dict(r.store.view("sky").facts))
    finally:
        remember_home("sky", None)
    with pytest.raises(ConfigError, match="show_position"):
        cfg({"show_position": "yes"})


@pytest.mark.parametrize("server,source,page,want", [
    ("24h", None, None, "24h"), ("12h", None, None, "12h"), ("24h", "12h", None, "12h"), ("12h", "24h", None, "24h"),
    ("24h", "12h", "24h", "24h")])
def test_time_format_page_then_source_then_server(server, source, page, want):
    """#782: with 12 hours a pass time says AM or PM."""
    clock = FakeClock(NOW)
    c = build_config({"general": {"timezone": "UTC", "time_format": server},
                      "plugins": [{"id": "sky", "type": "satellites"}],
                      "pages": {"text": {"boxes": []}, "sat": {"boxes": [], "graphics": {
                          "scene": "satellites", "source": "sky", **({"hour_format": page} if page else {})}}},
                      "displays": {"d1": {"pages": ["text", "sat"], "mode": "graphics"}}})
    r = CamRig(clock, c)
    v = view(now=clock())
    r.store.register_source("sky", 10.0, SatellitesPlugin.widgets)
    r.store.publish("sky", Snapshot(items=v.items, facts={**v.facts, **({"time_format": source} if source else {})}))
    r.reg.add(r.v)
    r.go("sat")
    sc = r.pumps[0].scene
    rises = [p.rise for p in sc.model(sc._view, clock())[0].passes]
    assert sc.hour_format == want and rises
    assert all(t.endswith((" AM", " PM")) for t in rises) is (want == "12h"), rises
