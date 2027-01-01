"""The Icinga page (#832) in the viewer registry and on text displays, its options, and the ``icinga.status`` pixel
box. Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx.icinga_data import NOW, view  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.icinga import IcingaPlugin, StatusWidget  # noqa: E402
from ttywall.render.gfx.icinga import IcingaScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402


def cfg(g=None, mode="graphics", boxes=None):
    gg = {"scene": "icinga", "source": "ic", **(g or {})}
    return build_config({
        "general": {"timezone": "UTC", "time_format": "24h"},
        "plugins": [{"id": "ic", "type": "icinga", "url": "https://icinga.example.com:5665", "username": "ttywall-ro"}],
        "pages": {"text": {"boxes": []}, "mon": {"boxes": boxes or [], "graphics": gg}},
        "displays": {"d1": {"pages": ["text", "mon"], "mode": mode}},
    })


def publish(store):
    v = view(now=store.clock())
    store.register_source("ic", 3600.0, IcingaPlugin.widgets)
    store.publish("ic", Snapshot(items=v.items, facts=v.facts))


def test_page_options_reach_the_scene():
    clock = FakeClock(NOW)
    r = CamRig(clock, cfg({"title": "Ops", "hours": 6, "comments": False, "group_checks": 4, "agent_checks": 5}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("mon")
    sc = r.pumps[0].scene
    assert isinstance(sc, IcingaScene) and sc.title == "Ops" and sc.options["agent_checks"] == 5
    m = sc.model(sc._view, clock())[0]
    assert (m.total, m.hours, len(m.history)) == (16, 6, 72) and sc.options["comments"] is False
    assert r.v.gfx_key[:3] == ("page", "icinga", "ic")


@pytest.mark.parametrize("bad,word", [({"source": ""}, "source"), ({"hours": 48}, "hours"),
                                      ({"group_checks": 1}, "group_checks"), ({"agent_checks": 1}, "agent_checks"),
                                      ({"comments": "x"}, "comments")])
def test_bad_options_are_refused(bad, word):
    with pytest.raises(ConfigError, match=word):
        cfg(bad)


def test_text_version_shows_the_causes():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    store.pages = cfg(mode="text").pages
    out = "\n".join(render_page(store, "mon", 160, 45, LINUX_BLOCKS, 0, info(page_name="mon")).text_lines())
    assert "16 problems in 8 causes" in out and "db-02 (5)" in out and "services" in out
    grid = render_page(store, "mon", 160, 45, LINUX_BLOCKS, 0, info(page_name="mon"), pixels=PixelEnv())
    assert not grid.pixel_marks                      # never a picture under or instead of the page's scene
    for cols, rows in ((20, 4), (40, 8)):
        render_page(store, "mon", cols, rows, LINUX_BLOCKS, 0, info(page_name="mon"))


def test_status_box_is_a_picture_on_graphics_displays():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    w = StatusWidget({})
    env = PixelEnv(source="ic")
    token = w.pixel_state(store.view("ic"), env, NOW)
    assert token.total == 16
    assert w.render_pixels(store.view("ic"), env, 480, 270, NOW).size == (480, 270)
    assert StatusWidget({"pixels": False}).pixel_state(store.view("ic"), env, NOW) is None
    store.pages = cfg(boxes=[{"widget": "ic.status", "at": [0, 0, 12, 12]}]).pages
    assert render_page(store, "mon", 120, 34, LINUX_BLOCKS, 0, info(page_name="mon"), pixels=PixelEnv()).pixel_marks
