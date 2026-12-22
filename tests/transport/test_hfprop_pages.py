"""The HF propagation page (#745) in the viewer registry and on text displays, and the ``hfprop.bands`` pixel box.
Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx.hfprop_data import NOW, view  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.hfprop import BandsWidget, HfPropPlugin  # noqa: E402
from ttywall.render.gfx.hfprop import HfPropScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402
from ttywall.transport.keysession import Keyboard  # noqa: E402


def cfg(g=None, mode="graphics", boxes=None):
    gg = {"scene": "hfprop", "source": "hf", **(g or {})}
    return build_config({
        "general": {"timezone": "UTC", "time_format": "24h"},
        "plugins": [{"id": "hf", "type": "hfprop"}],
        "pages": {"text": {"boxes": []}, "prop": {"boxes": boxes or [], "graphics": gg}},
        "displays": {"d1": {"pages": ["text", "prop"], "mode": mode}},
    })


def publish(store):
    v = view(now=store.clock())
    store.register_source("hf", 3600.0, HfPropPlugin.widgets)
    store.publish("hf", Snapshot(items=v.items, facts=v.facts))


def test_page_option_reaches_the_scene():
    clock = FakeClock(NOW)
    r = CamRig(clock, cfg({"title": "Shack"}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("prop")
    sc = r.pumps[0].scene
    assert isinstance(sc, HfPropScene) and sc.title == "Shack"
    assert sc.model(sc._view, clock())[0].sfi == 168
    assert r.v.gfx_key[:3] == ("page", "hfprop", "hf") and Keyboard.picture(r.v) == "clock"


def test_text_display_and_bad_options():
    r = CamRig(FakeClock(NOW), cfg(mode="text"))
    publish(r.store)
    r.reg.add(r.v)
    r.go("prop")
    assert not r.pumps
    with pytest.raises(ConfigError, match="source"):
        cfg({"source": ""})


def test_text_version_is_the_sources_own_widgets():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    store.pages = cfg().pages
    out = "\n".join(render_page(store, "prop", 160, 45, LINUX_BLOCKS, 0, info(page_name="prop")).text_lines())
    assert "80m-40m" in out and "Good" in out and "SFI" in out
    grid = render_page(store, "prop", 160, 45, LINUX_BLOCKS, 0, info(page_name="prop"), pixels=PixelEnv())
    assert not grid.pixel_marks                      # never a picture under or instead of the page's scene
    for cols, rows in ((20, 4), (40, 8)):
        render_page(store, "prop", cols, rows, LINUX_BLOCKS, 0, info(page_name="prop"))


def test_bands_box_is_a_picture_on_graphics_displays():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    env = PixelEnv(source="hf")
    w = BandsWidget({})
    token = w.pixel_state(store.view("hf"), env, NOW)
    assert token == w.pixel_state(store.view("hf"), env, NOW + 600)     # nothing moves with the time
    assert w.render_pixels(store.view("hf"), env, 480, 270, NOW).size == (480, 270)
    assert BandsWidget({"pixels": False}).pixel_state(store.view("hf"), env, NOW) is None
    store.pages = cfg(boxes=[{"widget": "hf.bands", "at": [0, 0, 12, 12]}]).pages
    assert render_page(store, "prop", 120, 34, LINUX_BLOCKS, 0, info(page_name="prop"), pixels=PixelEnv()).pixel_marks
