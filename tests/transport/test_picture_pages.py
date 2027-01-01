"""A picture page on a display (#815): the scene, the demand for the picture, and nothing on a dark screen."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import museum_data  # noqa: E402
from tests.render.gfx import picture_data as D  # noqa: E402
from tests.render.gfx.test_picture_scene import Source  # noqa: E402
from tests.transport.test_photo_pages import Pump  # noqa: E402
from tests.transport.conftest import fake_diff, fake_render  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core.photos import PhotoHub  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.render.term import XTERM  # noqa: E402
from ttywall.transport.viewers import Viewer, ViewerRegistry  # noqa: E402

PAGE = {"scene": "picture", "source": "earth"}


class Rig:
    def __init__(self, clock, scene="picture", facts=None):
        cfg = build_config({"plugins": [{"id": "earth", "type": scene}],
                            "pages": {"earth": {"boxes": [], "graphics": {**PAGE, "scene": scene}}},
                            "displays": {"d1": {"pages": ["earth"], "mode": "graphics"}}})
        self.store = Store(clock=clock)
        self.store.register_source("earth", 600.0)
        self.store.publish("earth", Snapshot(facts=facts or D.facts()))
        self.plugin = Source()
        self.hub = PhotoHub(lambda sid: self.plugin, autorun=False)
        self.reg = ViewerRegistry(self.store, cfg, clock=clock, render=fake_render, differ=fake_diff,
                                  attach=lambda p: b"A")
        self.reg.photos = self.store.photos = self.hub
        self.pumps = []
        self.v = Viewer("d1", 100, 40, XTERM, "", lambda b: None, lambda o: None)
        self.v.gfx = {"w": 256, "h": 160, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 20,
                      "enc": ["idx8z", "rgb565z"]}
        self.v.gfx_start = lambda make, **kw: self.pumps.append(Pump(make(640, 360, "rgb565"))) or self.pumps[-1]
        self.v.gfx_stop = lambda: None
        self.reg.add(self.v)


@pytest.mark.asyncio
async def test_the_display_asks_for_the_picture_and_gets_the_scene(clock):
    rig = Rig(clock)
    rig.reg.render_pass()
    scene = rig.pumps[0].scene
    assert type(scene).__name__ == "PictureScene"
    for _ in range(100):
        await asyncio.sleep(0.005)
    rig.reg.render_pass()
    assert scene.state.image is not None and len(rig.pumps) == 1 and rig.plugin.asked == ["a"]
    assert scene.render(clock()).size == (640, 360)
    await rig.hub.close()


@pytest.mark.asyncio
async def test_a_dark_screen_fetches_nothing(clock):
    rig = Rig(clock)
    rig.v.screen_on = False
    rig.reg.render_pass()
    await asyncio.sleep(0.02)
    assert rig.plugin.asked == []
    await rig.hub.close()


@pytest.mark.asyncio
async def test_a_museum_page_gets_its_picture_the_same_way(clock):
    rig = Rig(clock, scene="museum", facts=museum_data.facts(work="a"))
    rig.reg.render_pass()
    scene = rig.pumps[0].scene
    assert type(scene).__name__ == "MuseumScene"
    for _ in range(100):
        await asyncio.sleep(0.005)
    rig.reg.render_pass()
    assert scene.state.image is not None and rig.plugin.asked == ["a"]
    assert scene.render(clock()).size == (640, 360)
    await rig.hub.close()
