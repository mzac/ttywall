"""The Starlink page (#746) in the viewer registry and on text displays, and the ``starlink.status`` pixel box.
Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx.starlink_data import NOW, view  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.starlink import StarlinkPlugin, StatusWidget  # noqa: E402
from ttywall.render.gfx.starlink import StarlinkScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402


def cfg(g=None, boxes=None):
    return build_config({
        "general": {"timezone": "UTC", "time_format": "24h"},
        "plugins": [{"id": "dish", "type": "starlink"}],
        "pages": {"text": {"boxes": []},
                  "sl": {"boxes": boxes or [], "graphics": {"scene": "starlink", "source": "dish", **(g or {})}}},
        "displays": {"d1": {"pages": ["text", "sl"], "mode": "graphics"}},
    })


def publish(store, bad=True):
    v = view(bad, now=store.clock())
    store.register_source("dish", 30.0, StarlinkPlugin.widgets)
    store.publish("dish", Snapshot(items=v.items, facts=v.facts))


def test_page_option_reaches_the_scene(clock):
    r = CamRig(clock, cfg({"title": "Uplink"}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("sl")
    sc = r.pumps[0].scene
    assert isinstance(sc, StarlinkScene) and sc.title == "Uplink"
    assert sc.model(sc._view, clock())[0].state == "searching"
    assert r.v.gfx_key[:3] == ("page", "starlink", "dish")
    with pytest.raises(ConfigError, match="source"):
        cfg({"source": ""})


def test_text_version_is_the_sources_own_widgets():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    store.pages = cfg().pages
    out = "\n".join(render_page(store, "sl", 160, 45, LINUX_BLOCKS, 0, info(page_name="sl")).text_lines())
    assert "SEARCHING" in out and "outages in 24 h" in out
    grid = render_page(store, "sl", 160, 45, LINUX_BLOCKS, 0, info(page_name="sl"), pixels=PixelEnv())
    assert not grid.pixel_marks                      # never a picture under or instead of the page's scene
    for cols, rows in ((20, 4), (40, 8)):
        render_page(store, "sl", cols, rows, LINUX_BLOCKS, 0, info(page_name="sl"))


def test_status_box_is_a_picture_on_graphics_displays():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    env = PixelEnv(source="dish")
    w = StatusWidget()
    token = w.pixel_state(store.view("dish"), env, NOW)
    assert token == w.pixel_state(store.view("dish"), env, NOW + 5)
    assert w.render_pixels(store.view("dish"), env, 480, 270, NOW).size == (480, 270)
    assert StatusWidget({"pixels": False}).pixel_state(store.view("dish"), env, NOW) is None
    store.pages = cfg(boxes=[{"widget": "dish.status", "at": [0, 0, 12, 12]}]).pages
    assert render_page(store, "sl", 160, 45, LINUX_BLOCKS, 0, info(page_name="sl"), pixels=PixelEnv()).pixel_marks
