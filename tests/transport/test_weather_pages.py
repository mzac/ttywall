"""The weather scene page (#599) in the viewer registry: page option -> scene, facts of the source and of the forecast source
fed when they change, the display's motion setting, text everywhere else, the keyboard class of the picture. Synthetic data."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.test_weather_scene import T, full  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core.state import Snapshot  # noqa: E402
from ttywall.render.gfx.weather import WeatherScene  # noqa: E402
from ttywall.transport.keysession import Keyboard  # noqa: E402


def cfg(g=None, mode="graphics", boxes=None, **dis):
    gg = {"scene": "weather", "style": "dashboard", "source": "wf", "forecast": "wx", "title": "Northfield", **(g or {})}
    return build_config({
        "general": {"timezone": "Europe/Berlin", "time_format": "24h"},
        "plugins": [{"id": "wf", "type": "clock"}, {"id": "wx", "type": "clock"}],
        "pages": {"text": {"boxes": []}, "wx": {"boxes": boxes or [], "graphics": gg}},
        "displays": {"d1": {"pages": ["text", "wx"], "mode": mode, **dis}},
    })


@pytest.fixture
def rig(clock):
    def make(config, **kw):
        r = CamRig(clock, config, **kw)
        r.store.register_source("wf", 60.0)
        r.store.publish("wf", Snapshot(facts=full()))
        r.store.register_source("wx", 60.0)
        r.store.publish("wx", Snapshot(facts={"temp_unit": "C", "daily": full()["daily"]}))
        r.reg.add(r.v)
        return r
    return make


def test_page_option_reaches_the_scene_and_the_facts_follow_the_sources(rig):
    r = rig(cfg(fps=10, bandwidth=1000))
    r.reg.want_mirror(r.v)
    r.go("wx")
    assert r.starts == [{"fps": 10.0, "kbs": 1000.0, "scale": 1, "tolerance": 8}]
    sc = r.pumps[0].scene
    assert isinstance(sc, WeatherScene) and sc.style == "dashboard" and sc.opts["tz"] == "Europe/Berlin"
    assert sc.opts["title"] == "Northfield" and sc.opts["hour_format"] == "24h"
    assert sc._facts["temperature"] == 21.4 and sc._fc_facts is not None and "daily" in sc._fc_facts
    v0 = sc._version
    r.clock.advance(1)
    r.reg.render_pass()
    assert sc._version == v0                                       # nothing changed: not fed again
    f = full()
    f["temperature"] = 5.0
    r.store.publish("wf", Snapshot(facts=f))
    r.clock.advance(1)
    r.reg.render_pass()
    assert sc._version == v0 + 1 and sc._facts["temperature"] == 5.0


def test_motion_setting_reaches_the_scene(rig):
    r = rig(cfg(motion=False))
    r.go("wx")
    assert r.pumps[0].scene.motion is False


def test_unknown_source_draws_without_data_and_text_everywhere_else(rig):
    r = rig(cfg({"source": "nope", "forecast": "nope2"}))
    r.go("wx")
    assert r.pumps and r.pumps[0].scene._facts == {}
    caps = {"w": 256, "h": 160, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 20, "enc": ["idx8z"]}
    r = rig(cfg(), gfx_caps=caps)                       # no true-colour encoding
    r.go("wx")
    assert not r.pumps
    r = rig(cfg(mode="text"))
    r.go("wx")
    assert not r.pumps
    r = rig(cfg())
    r.go("text")
    assert not r.pumps


def test_the_page_keys_only_on_the_picture(rig):
    r = rig(cfg())
    r.go("wx")
    r.v.gfx_key = r.v.gfx_key                          # ("weather", ...)
    assert r.v.gfx_key[0] == "weather" and Keyboard.picture(r.v) == "clock"


def test_text_version_of_a_page_with_and_without_boxes():
    from tests.conftest import FakeClock
    from tests.render.test_layout import T0, info
    from ttywall.core.state import Store
    from ttywall.render.layout import render_page
    from ttywall.render.term import LINUX_BLOCKS

    store = Store(clock=FakeClock(T0))
    store.register_source("wf", 60.0)
    store.publish("wf", Snapshot(facts=full()))
    store.pages = cfg().pages                           # no boxes: the scene's own text lines
    out = "\n".join(render_page(store, "wx", 80, 24, LINUX_BLOCKS, 0, info(page_name="wx")).text_lines())
    assert "Northfield" in out and "21.4 °C" in out and "1016.4 hPa" in out
    store.pages = cfg(boxes=[{"widget": "problems", "at": [0, 0, 12, 6], "title": "Boxed"}]).pages   # boxes: the boxes are the page
    out = "\n".join(render_page(store, "wx", 80, 24, LINUX_BLOCKS, 0, info(page_name="wx")).text_lines())
    assert "Boxed" in out and "21.4 °C" not in out
    for cols, rows in ((20, 4), (12, 3), (40, 3)):
        render_page(store, "wx", cols, rows, LINUX_BLOCKS, 0, info(page_name="wx"))


def test_fallback_sources_fill_the_fields_the_source_lacks(rig):
    """#587: the page's ``fallback`` sources fill missing contract fields; a change in a fallback feeds the scene."""
    r = rig(cfg({"fallback": ["wx"]}))
    r.store.publish("wf", Snapshot(facts={"temperature": 3.0, "temp_unit": "C"}))
    r.store.publish("wx", Snapshot(facts={"temperature": 9.0, "temp_unit": "C", "humidity": 55}))
    r.go("wx")
    sc = r.pumps[0].scene
    assert sc._facts["temperature"] == 3.0 and sc._facts["humidity"] == 55
    r.clock.advance(1)
    r.store.publish("wx", Snapshot(facts={"temp_unit": "C", "humidity": 70}))
    r.reg.render_pass()
    assert sc._facts["humidity"] == 70
