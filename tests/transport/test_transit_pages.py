"""The departure board page (#742) in the viewer registry and on text displays, and the ``transit.board`` pixel box.
Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx.transit_data import ALERTS, DISRUPTED, NOW, view  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.transit import BoardWidget, TransitPlugin  # noqa: E402
from ttywall.render.gfx.transit import TransitScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402
from ttywall.transport.keysession import Keyboard  # noqa: E402


def cfg(g=None, mode="graphics", boxes=None):
    gg = {"scene": "transit", "source": "bus", **(g or {})}
    return build_config({
        "general": {"timezone": "UTC", "time_format": "24h"},
        "plugins": [{"id": "bus", "type": "transit", "trip_updates_url": "https://transit.example.com/tu",
                     "stops": ["1042", "2210"]}],
        "pages": {"text": {"boxes": []}, "tr": {"boxes": boxes or [], "graphics": gg}},
        "displays": {"d1": {"pages": ["text", "tr"], "mode": mode}},
    })


def publish(store):
    v = view(DISRUPTED, ALERTS, now=store.clock())
    store.register_source("bus", 30.0, TransitPlugin.widgets)
    store.publish("bus", Snapshot(items=v.items, facts=v.facts))


def test_page_option_reaches_the_scene(clock):
    r = CamRig(clock, cfg({"title": "Buses", "stops": ["2210"]}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("tr")
    sc = r.pumps[0].scene
    assert isinstance(sc, TransitScene) and sc.title == "Buses" and sc.stops == ("2210",) and sc.hour_format == "24h"
    assert [s.name for s in sc.model(sc._view, clock())[0].stops] == ["Harbour Square"]
    assert r.v.gfx_key[:3] == ("page", "transit", "bus") and Keyboard.picture(r.v) == "clock"


def test_text_display_unknown_client_and_bad_options(clock):
    r = CamRig(clock, cfg(mode="text"))
    publish(r.store)
    r.reg.add(r.v)
    r.go("tr")
    assert not r.pumps
    with pytest.raises(ConfigError, match="source"):
        cfg({"source": ""})


def test_text_version_is_the_sources_own_widgets():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    store.pages = cfg().pages
    out = "\n".join(render_page(store, "tr", 120, 34, LINUX_BLOCKS, 0, info(page_name="tr")).text_lines())
    assert "Eastgate Loop" in out and "CANC" in out and "Lift out of order" in out
    grid = render_page(store, "tr", 120, 34, LINUX_BLOCKS, 0, info(page_name="tr"), pixels=PixelEnv())
    assert not grid.pixel_marks                      # never a picture under or instead of the page's scene
    store.pages = cfg({"stops": ["2210"]}).pages
    out = "\n".join(render_page(store, "tr", 120, 34, LINUX_BLOCKS, 0, info(page_name="tr")).text_lines())
    assert "Westbrook Park" in out and "Eastgate Loop" not in out
    for cols, rows in ((20, 4), (40, 8)):
        render_page(store, "tr", cols, rows, LINUX_BLOCKS, 0, info(page_name="tr"))


def test_board_box_is_a_picture_on_graphics_displays():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    env = PixelEnv(source="bus")
    w = BoardWidget({"stop": "1042"})
    token = w.pixel_state(store.view("bus"), env, NOW - 20)
    assert token == w.pixel_state(store.view("bus"), env, NOW - 5)
    assert token != w.pixel_state(store.view("bus"), env, NOW + 60)
    assert w.render_pixels(store.view("bus"), env, 480, 270, NOW).size == (480, 270)
    assert BoardWidget({"pixels": False}).pixel_state(store.view("bus"), env, NOW) is None
    store.pages = cfg(boxes=[{"widget": "bus.board", "at": [0, 0, 12, 12]}]).pages
    assert render_page(store, "tr", 120, 34, LINUX_BLOCKS, 0, info(page_name="tr"), pixels=PixelEnv()).pixel_marks


def test_page_holds_the_rotation_while_its_source_has_a_crit():
    from ttywall.core.dashboards import holding_pages

    store = Store(clock=FakeClock(NOW))
    publish(store)
    assert holding_pages(store, cfg(), ["text", "tr"]) == ["tr"]
    assert holding_pages(store, cfg({"source": "other"}), ["text", "tr"]) == []
