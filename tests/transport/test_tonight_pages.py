"""The Tonight page (#800) in the viewer registry, on text displays, for hold-on-problem and for source renames.
Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx import tonight_data as D  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core import dashboards, pagescenes  # noqa: E402
from ttywall.core.severity import Severity  # noqa: E402
from ttywall.core.state import Item, Snapshot, Store  # noqa: E402
from ttywall.plugins.sky import SkyPlugin  # noqa: E402
from ttywall.plugins.skycast import SkycastPlugin  # noqa: E402
from ttywall.render.gfx.tonight import TonightScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402
from ttywall.settings import rename  # noqa: E402

GFX = {"scene": "tonight", "source": "sky", "conditions": "cast"}


def cfg(g=None, mode="graphics", time_format="24h"):
    return build_config({
        "general": {"timezone": "UTC", "time_format": time_format},
        "plugins": [{"id": "sky", "type": "sky"}, {"id": "cast", "type": "skycast"}],
        "pages": {"text": {"boxes": []}, "night": {"boxes": [], "graphics": {**GFX, **(g or {})}}},
        "displays": {"d1": {"pages": ["text", "night"], "mode": mode}},
    })


def publish(store):
    store.register_source("sky", 60.0, SkyPlugin.widgets)
    store.register_source("cast", 3600.0, SkycastPlugin.widgets)
    store.publish("sky", Snapshot(facts=D.sky_facts(store.clock())))
    cast = D.cond_view(store.clock())
    store.publish("cast", Snapshot(items=cast.items, facts=cast.facts))


def test_page_and_companions_reach_the_scene():
    clock = FakeClock(D.NOW)
    r = CamRig(clock, cfg({"title": "Backyard", "pinned": ["M 42"]}, time_format="12h"))
    publish(r.store)
    r.reg.add(r.v)
    r.go("night")
    sc = r.pumps[0].scene
    assert isinstance(sc, TonightScene) and sc.title == "Backyard" and sc.pinned == ("M 42",)
    assert sc.named == ("conditions",) and sc.hour_format == "12h"
    m = sc.model(sc._view, clock())[0]
    assert m.cond.state == "ok" and m.big == "2 h 21"


def test_text_version_is_the_sources_widgets():
    store = Store(clock=FakeClock(D.NOW))
    publish(store)
    store.pages = cfg(mode="text").pages
    out = "\n".join(render_page(store, "night", 160, 45, LINUX_BLOCKS, 0, info(page_name="night")).text_lines())
    assert "Dark in" in out and "OBJECT" in out and "cld%" in out
    assert [b["widget"] for b in pagescenes.text_boxes(GFX)] == ["sky.night", "sky.altitude", "sky.targets",
                                                                  "cast.hours"]
    assert [b["widget"] for b in pagescenes.text_boxes({"scene": "tonight", "source": "sky"})] == \
        ["sky.night", "sky.altitude", "sky.targets"]
    for cols, rows in ((40, 8), (240, 67)):
        render_page(store, "night", cols, rows, LINUX_BLOCKS, 0, info(page_name="night"))


def test_a_companion_holds_the_page():
    store = Store(clock=FakeClock(D.NOW))
    publish(store)
    c = cfg()
    store.publish("cast", Snapshot(items=(Item("provider/x", "Sky forecast", Severity.CRIT, "broken"),)))
    assert dashboards.holding_pages(store, c, ["text", "night"]) == ["night"]


def test_rename_of_a_companion():
    g = {"scene": "tonight", "source": "sky", "conditions": "cast", "satellites": "s", "space": "h"}
    for old in ("sky", "cast", "s", "h"):
        doc = dict(g)
        rename._graphics(doc, old, "new")
        assert "new" in doc.values() and old not in doc.values()
    assert pagescenes.sources_of(g) == {"sky", "cast", "s", "h"}
