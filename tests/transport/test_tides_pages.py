"""The tide and surf page (#786) in the viewer registry and on text displays, its options and the ``tides.board`` pixel
box. Synthetic data only."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx import tides_data as D  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.pagescenes import sources_of, text_boxes  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.marine import MarinePlugin  # noqa: E402
from ttywall.plugins.tides import BoardWidget, TidesPlugin  # noqa: E402
from ttywall.render.gfx.tides import TidesScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
PAGE = {"scene": "tides", "source": "tide", "marine": "surf", "title": "Example Surf Shop"}


def cfg(g=None, mode="graphics"):
    return build_config({
        "general": {"timezone": "UTC", "time_format": "12h"},
        "plugins": [{"id": "tide", "type": "tides", "station": "0000000"},
                    {"id": "surf", "type": "marine", "location_env": "NOWHERE"}],
        "pages": {"text": {"boxes": []}, "tides": {"boxes": [], "graphics": {**PAGE, **(g or {})}}},
        "displays": {"d1": {"pages": ["text", "tides"], "mode": mode}},
    })


def publish(store):
    for sid, view, plugin in (("tide", D.view(store.clock()), TidesPlugin), ("surf", D.marine_view(store.clock()),
                                                                             MarinePlugin)):
        store.register_source(sid, 3600.0, plugin.widgets)
        store.publish(sid, Snapshot(items=view.items, facts=view.facts))


def test_page_options_and_companions_reach_the_scene():
    clock = FakeClock(D.NOW)
    r = CamRig(clock, cfg({"subtitle": "open 9 to 6", "beach_facing": 270}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("tides")
    sc = r.pumps[0].scene
    assert isinstance(sc, TidesScene)
    m = sc.model(sc._view, clock())
    assert m.title == "Example Surf Shop" and m.hour_format == "12h" and m.surf.swell == "1.4" and m.hero
    assert r.v.gfx_key[:3] == ("page", "tides", "tide")
    assert sources_of(PAGE) == {"tide", "surf"}


@pytest.mark.parametrize("bad,word", [({"source": ""}, "source"), ({"hours": 12}, "hours"),
                                      ({"beach_facing": 400}, "beach_facing"), ({"units": "nautical"}, "units"),
                                      ({"height_unit": "yd"}, "height_unit"), ({"subtitle": "x" * 41}, "subtitle")])
def test_bad_options_are_refused(bad, word):
    with pytest.raises(ConfigError, match=word):
        cfg(bad)


def test_an_empty_beach_direction_is_none():
    assert cfg({"beach_facing": "", "hours": 36, "units": "inherit"})


def test_the_text_boxes():
    with_marine = [b["widget"] for b in text_boxes(PAGE)]
    assert with_marine == ["tide.next", "tide.curve", "tide.table", "surf.now", "tide.sun_moon"]
    alone = text_boxes({"scene": "tides", "source": "tide"})
    assert [b["widget"] for b in alone] == ["tide.next", "tide.curve", "tide.table", "tide.sun_moon"]


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45)])
def test_text_version_golden(cols, rows):
    store = Store(clock=FakeClock(D.NOW))
    publish(store)
    store.pages = cfg(mode="text").pages
    out = "\n".join(render_page(store, "tides", cols, rows, LINUX_BLOCKS, 0, info(page_name="tides")).text_lines())
    out = "\n".join(line.rstrip() for line in out.split("\n")) + "\n"
    assert "Example Bay" in out and "Not for navigation" in out
    path = GOLDEN / f"tides_page_{cols}x{rows}.txt"
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(out, encoding="utf-8")
    assert out == path.read_text(encoding="utf-8")


def test_board_box_is_a_picture_on_graphics_displays():
    view = D.view()
    env = PixelEnv(source="tide", timezone="UTC")
    w = BoardWidget({"hour_format": "12h", "units": "imperial"})
    token = w.pixel_state(view, env, D.NOW)
    assert token.hero.countdown == "1 h 18" and token.unit == "ft"
    assert w.render_pixels(view, env, 480, 270, D.NOW).size == (480, 270)
    assert BoardWidget({"pixels": False}).pixel_state(view, env, D.NOW) is None
