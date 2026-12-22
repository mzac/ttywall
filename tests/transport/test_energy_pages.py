"""The energy page (#743) in the viewer registry and on text displays, and the ``energy.flow`` pixel box. Synthetic
data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx.energy_data import NOW, view  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.energy import FlowWidget  # noqa: E402
from ttywall.plugins.fronius import FroniusPlugin  # noqa: E402
from ttywall.render.gfx.energy import EnergyScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402


def cfg(g=None, mode="graphics", boxes=None):
    gg = {"scene": "energy", "source": "solar1", **(g or {})}
    return build_config({
        "general": {"timezone": "UTC", "time_format": "24h"},
        "plugins": [{"id": "solar1", "type": "fronius", "url": "http://inverter.example.com"}],
        "pages": {"text": {"boxes": []}, "en": {"boxes": boxes or [], "graphics": gg}},
        "displays": {"d1": {"pages": ["text", "en"], "mode": mode}},
    })


def publish(store):
    v = view(now=NOW)
    store.register_source("solar1", 30.0, FroniusPlugin.widgets)
    store.publish("solar1", Snapshot(items=v.items, facts=v.facts, series=tuple(v.series.values())))


def test_page_option_reaches_the_scene(clock):
    r = CamRig(clock, cfg({"title": "Power", "px_per_kw": 12}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("en")
    sc = r.pumps[0].scene
    assert isinstance(sc, EnergyScene) and sc.title == "Power" and sc.px_per_kw == 12 and sc.source == "solar1"
    assert r.v.gfx_key[:3] == ("page", "energy", "solar1")


def test_bad_options():
    for bad in ({"source": ""}, {"px_per_kw": 0}, {"px_per_kw": "wide"}):
        with pytest.raises(ConfigError):
            cfg(bad)


def test_text_version_is_the_sources_own_widgets():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    store.pages = cfg().pages
    out = "\n".join(render_page(store, "en", 120, 40, LINUX_BLOCKS, 0, info(page_name="en")).text_lines())
    assert "SOLAR" in out and "BATTERY" in out and "Export" in out
    grid = render_page(store, "en", 120, 40, LINUX_BLOCKS, 0, info(page_name="en"), pixels=PixelEnv())
    assert not grid.pixel_marks
    for cols, rows in ((20, 4), (40, 8)):
        render_page(store, "en", cols, rows, LINUX_BLOCKS, 0, info(page_name="en"))


def test_flow_box_is_a_picture_on_graphics_displays():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    env = PixelEnv(source="solar1")
    w = FlowWidget({})
    token = w.pixel_state(store.view("solar1"), env, NOW)
    assert token == w.pixel_state(store.view("solar1"), env, NOW + 2)
    assert token != w.pixel_state(store.view("solar1"), env, NOW + 60)
    assert w.render_pixels(store.view("solar1"), env, 480, 270, NOW).size == (480, 270)
    assert FlowWidget({"pixels": False}).pixel_state(store.view("solar1"), env, NOW) is None
    store.pages = cfg(boxes=[{"widget": "solar1.flow", "at": [0, 0, 12, 12]}]).pages
    assert render_page(store, "en", 120, 34, LINUX_BLOCKS, 0, info(page_name="en"), pixels=PixelEnv()).pixel_marks
