"""The Field and garden page (#817) in the viewer registry and on text displays, and its options. Synthetic data
only."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx import garden_data as D  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.pagescenes import sources_of, text_boxes  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.garden import GardenPlugin  # noqa: E402
from ttywall.render.gfx.garden import GardenScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
PAGE = {"scene": "garden", "source": "plot"}


def cfg(g=None, mode="graphics"):
    return build_config({
        "general": {"timezone": "UTC"},
        "plugins": [{"id": "plot", "type": "garden"}],
        "pages": {"text": {"boxes": []}, "plot": {"boxes": [], "graphics": {**PAGE, **(g or {})}}},
        "displays": {"d1": {"pages": ["text", "plot"], "mode": mode}},
    })


def publish(store):
    view = D.view(store.clock())
    store.register_source("plot", 3600.0, GardenPlugin.widgets)
    store.publish("plot", Snapshot(facts=view.facts))


def test_page_options_reach_the_scene():
    clock = FakeClock(D.NOW)
    r = CamRig(clock, cfg({"title": "Our plot", "hour_format": "12h"}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("plot")
    sc = r.pumps[0].scene
    assert isinstance(sc, GardenScene)
    m = sc.model(sc._view, clock())
    assert (m.title, m.hour_format, m.night.low_when) == ("Our plot", "12h", "5:00 AM")
    assert sources_of(PAGE) == {"plot"}


@pytest.mark.parametrize("bad,word", [({"source": ""}, "source"), ({"title": "x" * 41}, "title")])
def test_bad_options_are_refused(bad, word):
    with pytest.raises(ConfigError, match=word):
        cfg(bad)


def test_the_text_boxes():
    assert [b["widget"] for b in text_boxes(PAGE)] == ["plot.today", "plot.week", "plot.windows"]


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45)])
def test_text_version_golden(cols, rows):
    store = Store(clock=FakeClock(D.NOW))
    publish(store)
    store.pages = cfg(mode="text").pages
    out = "\n".join(render_page(store, "plot", cols, rows, LINUX_BLOCKS, 0, info(page_name="plot")).text_lines())
    out = "\n".join(line.rstrip() for line in out.split("\n")) + "\n"
    assert "No frost forecast" in out and "17 mm short" in out and "Open-Meteo" in out
    path = GOLDEN / f"garden_page_{cols}x{rows}.txt"
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(out, encoding="utf-8")
    assert out == path.read_text(encoding="utf-8")
