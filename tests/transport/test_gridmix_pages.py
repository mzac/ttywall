"""The Grid now page (#809) in the viewer registry and on text displays, its options and the ``gridmix.mix`` pixel box.
Synthetic data only."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx import gridmix_data as D  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.pagescenes import sources_of, text_boxes  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.gridmix import GridMixPlugin, MixWidget  # noqa: E402
from ttywall.render.gfx.gridmix import GridMixScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
PAGE = {"scene": "gridmix", "source": "grid"}


def cfg(g=None, mode="graphics"):
    return build_config({
        "general": {"timezone": "UTC"},
        "plugins": [{"id": "grid", "type": "gridmix"}],
        "pages": {"text": {"boxes": []}, "grid": {"boxes": [], "graphics": {**PAGE, **(g or {})}}},
        "displays": {"d1": {"pages": ["text", "grid"], "mode": mode}},
    })


def publish(store):
    view = D.view(store.clock())
    store.register_source("grid", 3600.0, GridMixPlugin.widgets)
    store.publish("grid", Snapshot(facts=view.facts, series=tuple(view.series.values())))


def test_page_options_reach_the_scene():
    clock = FakeClock(D.NOW)
    r = CamRig(clock, cfg({"title": "Our grid", "hero": "wind_solar", "hour_format": "12h"}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("grid")
    sc = r.pumps[0].scene
    assert isinstance(sc, GridMixScene)
    m = sc.model(sc._view, clock())
    assert m.title == "Our grid" and m.hour_format == "12h" and m.hero.mode == "wind_solar"
    assert r.v.gfx_key[:3] == ("page", "gridmix", "grid")
    assert sources_of(PAGE) == {"grid"}


@pytest.mark.parametrize("bad,word", [({"source": ""}, "source"), ({"hero": "price"}, "hero"),
                                      ({"stack": ["peat"]}, "stack"), ({"title": "x" * 41}, "title")])
def test_bad_options_are_refused(bad, word):
    with pytest.raises(ConfigError, match=word):
        cfg(bad)


def test_the_text_boxes():
    assert [b["widget"] for b in text_boxes(PAGE)] == ["grid.now", "grid.share", "grid.day"]


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45)])
def test_text_version_golden(cols, rows):
    store = Store(clock=FakeClock(D.NOW))
    publish(store)
    store.pages = cfg(mode="text").pages
    out = "\n".join(render_page(store, "grid", cols, rows, LINUX_BLOCKS, 0, info(page_name="grid")).text_lines())
    out = "\n".join(line.rstrip() for line in out.split("\n")) + "\n"
    assert "Westmark" in out and "Energy-Charts.info" in out
    path = GOLDEN / f"gridmix_page_{cols}x{rows}.txt"
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(out, encoding="utf-8")
    assert out == path.read_text(encoding="utf-8")


def test_mix_box_is_a_picture_on_graphics_displays():
    view = D.view()
    env = PixelEnv(source="grid", timezone="UTC")
    w = MixWidget({"hour_format": "12h"})
    token = w.pixel_state(view, env, D.NOW)
    assert token.hero.value == "71" and token.hour_format == "12h"
    assert w.render_pixels(view, env, 480, 270, D.NOW).size == (480, 270)
    assert MixWidget({"pixels": False}).pixel_state(view, env, D.NOW) is None
    view.facts.clear()
    assert MixWidget().pixel_state(view, env, D.NOW) is None
