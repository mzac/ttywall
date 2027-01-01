"""The observatory page (#802) in the viewer registry and on text displays. Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx.observatory_data import NOW, sky_view, view  # noqa: E402
from tests.render.test_layout import info  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core import pagescenes  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.observatory import ObservatoryPlugin  # noqa: E402
from ttywall.plugins.sky import SkyPlugin  # noqa: E402
from ttywall.render.gfx.observatory import ObservatoryScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402


def cfg(g=None, mode="graphics"):
    gg = {"scene": "observatory", "source": "obs", **(g or {})}
    return build_config({
        "general": {"timezone": "UTC", "time_format": "24h"},
        "plugins": [{"id": "obs", "type": "observatory", "alpaca_url": "http://192.0.2.10:11111"}],
        "pages": {"text": {"boxes": []}, "scope": {"boxes": [], "graphics": gg}},
        "displays": {"d1": {"pages": ["text", "scope"], "mode": mode}},
    })


def publish(store):
    v = view(now=store.clock())
    store.register_source("obs", 5.0, ObservatoryPlugin.widgets)
    store.publish("obs", Snapshot(items=v.items, facts=v.facts))


def test_page_option_reaches_the_scene():
    clock = FakeClock(NOW)
    r = CamRig(clock, cfg({"title": "Dome one", "east": "right", "stars": False}))
    publish(r.store)
    r.reg.add(r.v)
    r.go("scope")
    sc = r.pumps[0].scene
    assert isinstance(sc, ObservatoryScene)
    assert sc.title == "Dome one" and not sc.east_left and not sc.stars and sc.source == "obs"
    assert sc.model(sc._view, clock())[0].mount.state == "tracking"
    assert r.v.gfx_key[:3] == ("page", "observatory", "obs")


def test_text_display_and_bad_options():
    r = CamRig(FakeClock(NOW), cfg(mode="text"))
    publish(r.store)
    r.reg.add(r.v)
    r.go("scope")
    assert not r.pumps
    with pytest.raises(ConfigError, match="east"):
        cfg({"east": "north"})


def test_text_version_is_the_sources_own_widgets():
    store = Store(clock=FakeClock(NOW))
    publish(store)
    store.pages = cfg().pages
    out = "\n".join(render_page(store, "scope", 160, 45, LINUX_BLOCKS, 0, info(page_name="scope")).text_lines())
    assert "RA 11h 20m" in out and "RMS" in out and "safety" in out
    for cols, rows in ((40, 8), (240, 67)):
        render_page(store, "scope", cols, rows, LINUX_BLOCKS, 0, info(page_name="scope"))


def test_the_sky_companion_reaches_the_scene_and_the_text_version():
    clock = FakeClock(NOW)
    r = CamRig(clock, cfg({"sky": "sky1"}))
    publish(r.store)
    sky = sky_view(now=clock())
    r.store.register_source("sky1", 60.0, SkyPlugin.widgets)
    r.store.publish("sky1", Snapshot(items=(), facts=sky.facts))
    r.reg.add(r.v)
    r.go("scope")
    sc = r.pumps[0].scene
    assert sc.sky_source == "sky1" and sc.model(sc._view, clock())[0].mount.target == "M 66"
    boxes = pagescenes.text_boxes({"scene": "observatory", "source": "obs", "sky": "sky1"})
    assert [b["widget"] for b in boxes] == ["obs.status", "obs.guiding", "obs.equipment", "sky1.altitude"]
    assert pagescenes.sources_of({"scene": "observatory", "source": "obs", "sky": "sky1"}) == {"obs", "sky1"}
    assert len(pagescenes.text_boxes({"scene": "observatory", "source": "obs"})) == 3
