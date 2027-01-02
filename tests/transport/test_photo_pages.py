"""A photo page on a display (#905): the scene and the demand for pictures; text otherwise."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.photofakes import FakePhotos, source  # noqa: E402
from tests.transport.conftest import fake_diff, fake_render  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core.photos import PhotoHub  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.render.term import XTERM  # noqa: E402
from ttywall.transport.viewers import Viewer, ViewerRegistry  # noqa: E402

PAGE = {"scene": "photos", "source": "album1", "duration": 60, "layout": "fill"}


class Pump:
    running = True

    def __init__(self, scene):
        self.scene = scene

    def with_scene(self, fn):
        return fn(self.scene)

    def stats(self):
        return {"fps": 15.0, "frames": 0, "skipped": 0, "bytes": 0, "render_seconds": 0.0}


class Rig:
    def __init__(self, clock, enc=("idx8z", "rgb565z"), keys=None):
        cfg = build_config({"plugins": [{"id": "album1", "type": "adsb", "url": "http://192.0.2.10/x"}],
                            "pages": {"family": {"boxes": [], "graphics": PAGE}, "other": {"boxes": []}},
                            "displays": {"d1": {"pages": ["family", "other"], "mode": "graphics",
                                                **({"keyboard": keys} if keys else {})}}})
        self.store = Store(clock=clock)
        self.store.register_source("album1", 300.0)
        self.store.publish("album1", Snapshot())
        self.plugin = FakePhotos(range(3))
        self.hub = PhotoHub(lambda sid: source(self.plugin), autorun=False, clock=clock)
        self.reg = ViewerRegistry(self.store, cfg, clock=clock, render=fake_render, differ=fake_diff,
                                  attach=lambda p: b"A")
        self.reg.photos = self.store.photos = self.hub
        self.pumps = []
        self.v = Viewer("d1", 100, 40, XTERM, "", lambda b: None, lambda o: None)
        self.v.gfx = {"w": 256, "h": 160, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 20, "enc": list(enc)}
        self.v.gfx_start = lambda make, **kw: self.pumps.append(Pump(make(640, 360, "rgb565"))) or self.pumps[-1]
        self.v.gfx_stop = lambda: None
        if keys:
            self.v.caps, self.v.send_control = {"keys"}, lambda o: None
        self.reg.add(self.v)


@pytest.mark.asyncio
async def test_the_display_asks_for_the_photos_and_gets_the_scene(clock):
    rig = Rig(clock)
    rig.reg.render_pass()
    scene = rig.pumps[0].scene
    assert type(scene).__name__ == "PhotosScene" and scene.layout == "fill"
    key = ("album1", "shuffle", 60.0)
    await rig.hub.tick(key)
    rig.reg.render_pass()
    assert scene.state.frame is not None and len(rig.pumps) == 1
    assert scene.render(clock()).size == (640, 360)


@pytest.mark.asyncio
async def test_no_truecolour_or_screen_off_means_no_fetch(clock):
    rig = Rig(clock, enc=("idx8z",))
    rig.reg.render_pass()
    assert rig.pumps == [] and rig.hub._shows == {}
    rig = Rig(clock)
    rig.v.screen_on = False
    rig.reg.render_pass()
    assert rig.plugin.fetched == []


@pytest.mark.asyncio
async def test_screen_off_drops_the_composed_picture_and_on_starts_again(clock):
    rig = Rig(clock)
    rig.v.framed = True
    rig.reg.render_pass()
    assert rig.v.gfx_pump is rig.pumps[0]
    stopped = []
    rig.v.gfx_stop = lambda: stopped.append(1)
    rig.reg.command_screen("d1", False)
    rig.reg.render_pass()
    rig.reg.render_pass()
    assert rig.v.gfx_pump is None and stopped == [1]      # scene, encoder and their pictures are gone
    rig.reg.command_screen("d1", True)
    rig.reg.render_pass()
    assert len(rig.pumps) == 2 and rig.v.gfx_pump is rig.pumps[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("layout,wall", [("collage", ("collage",)), ("filmstrip", ("filmstrip",)), ("auto", ())])
async def test_several_photos_go_by_the_shape_of_the_turned_picture(clock, monkeypatch, layout, wall):
    monkeypatch.setitem(PAGE, "layout", layout)
    rig = Rig(clock)
    rig.v.gfx = {**rig.v.gfx, "rotate": 1}
    rig.reg.render_pass()
    assert list(rig.hub._shows) == [("album1", "shuffle", 60.0, round(160 / 256, 2), *wall)]


@pytest.mark.asyncio
async def test_the_brightness_of_the_display_dims_the_photo_page(clock):
    """#799 brightness (setting, schedule, MQTT, API; the latest wins) reaches the photo pump, which darkens every
    picture before it is sent (render/night.py)."""
    rig = Rig(clock)
    rig.reg.render_pass()
    looks = []
    rig.v.gfx_pump.set_look = looks.append
    rig.store.set_display_state("d1", brightness=30, by="mqtt")
    rig.reg.render_pass()
    assert looks[-1].brightness == 30 and len(rig.pumps) == 1       # the same stream, no new photo


def number(state):
    return int(state.frame.photo.id.split("-")[1])


async def keyed(clock):
    """A photo page with keys, the first photo on screen, the second one due next."""
    rig = Rig(clock, keys={"mode": "navigate", "hints": "always"})
    rig.plugin.listing = rig.plugin.listing[:]
    rig.reg.render_pass()
    rig.key = ("album1", "shuffle", 60.0)
    await rig.hub.tick(rig.key)
    rig.reg.render_pass()
    rig.scene = rig.pumps[0].scene
    rig.first = rig.scene.state.frame

    def press(name):
        assert rig.reg.keyboard.on_key(rig.v, name) == "accepted"
        rig.reg.render_pass()

    rig.press = press
    return rig


@pytest.mark.asyncio
async def test_next_back_and_esc_are_this_displays_own(clock):
    rig = await keyed(clock)
    shared = rig.scene.state
    rig.press("down")
    assert rig.scene.state is not shared and rig.scene.state.frame is not rig.first
    assert shared.frame is rig.first
    rig.press("up")
    assert rig.scene.state.frame is rig.first
    rig.press("esc")
    assert rig.scene.state is shared and not any(s.private for s in rig.hub._shows.values())


@pytest.mark.asyncio
async def test_details_show_the_position_only_and_fit_fill(clock):
    rig = await keyed(clock)
    assert rig.scene.model(rig.store.view("album1"), clock())[7:] == ("", "")
    rig.press("enter")
    rig.press("-")
    info, fit = rig.scene.model(rig.store.view("album1"), clock())[7:]
    assert info == f"{rig.scene.state.position} of 3" and fit == "fit"
    assert rig.scene.render(clock()).size == (640, 360)
    rig.press("+")
    assert rig.scene.fit == "fill" and rig.scene.details
    rig.press("esc")
    assert (rig.scene.fit, rig.scene.details) == ("", False)


@pytest.mark.asyncio
async def test_space_holds_the_photo_and_the_rotation(clock):
    rig = await keyed(clock)
    rig.press("space")
    own = next(k for k, s in rig.hub._shows.items() if s.private)
    for _ in range(3):
        clock.advance(70)
        rig.reg.render_pass()
        await rig.hub.tick(own)
    assert rig.v.page == "family" and rig.scene.state.frame is rig.first
    rig.press("space")
    assert not rig.hub._shows[own].paused
    clock.advance(61)
    rig.hub._shows[own].last_want = clock()
    await rig.hub.tick(own)
    assert rig.scene.state.frame is not rig.first


@pytest.mark.asyncio
async def test_the_view_ends_by_itself_and_with_a_page_change(clock):
    rig = await keyed(clock)
    shared = rig.scene.state
    rig.press("down")
    clock.advance(rig.v.keys.cfg.idle + 1)
    rig.reg.render_pass()
    assert rig.v.keys.photo.is_default() and not any(s.private for s in rig.hub._shows.values())
    rig.press("down")
    rig.press("right")
    assert rig.v.page == "other" and rig.v.keys.photo.is_default()
    assert shared.frame is not None


@pytest.mark.asyncio
async def test_photo_boxes_keep_no_picture_while_the_screen_is_off(clock, monkeypatch):
    from tests.transport.test_layer import Rig as LayerRig
    from ttywall.plugins.immich import ImmichPlugin

    cfg = build_config({
        "plugins": [{"id": "album1", "type": "immich", "url": "http://192.0.2.10"}],
        "pages": {"text": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
                  "home": {"boxes": [{"widget": "album1.photo", "at": [0, 0, 6, 12]},
                                     {"widget": "album1.strip", "at": [6, 0, 6, 12]}]}},
        "displays": {"d1": {"pages": ["text", "home"], "mode": "graphics"}}})
    r = LayerRig(clock, cfg, monkeypatch)
    r.store.register_source("album1", 300.0, ImmichPlugin.widgets)
    r.store.publish("album1", Snapshot())
    hub = PhotoHub(lambda sid: source(FakePhotos(range(6))), autorun=False, clock=clock)
    r.reg.photos = r.store.photos = hub
    r.v.framed = True
    r.go("home")
    assert len(r.pumps) == 1 and len(hub._shows) == 2 and r.v.layer_photos
    r.reg.command_screen("d1", False)
    r.reg.render_pass()
    assert r.v.gfx_pump is None
    clock.advance(31)
    r.reg.render_pass()
    hub.reap()
    assert hub._shows == {}
    r.reg.command_screen("d1", True)
    r.reg.render_pass()
    assert len(r.pumps) == 2 and r.v.gfx_pump is r.pumps[1] and len(hub._shows) == 2
