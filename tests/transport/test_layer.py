"""Pixel boxes on a text page, in the viewer registry (#149): frame order (S2), the key picture, overlays (S1), leaving,
full-screen graphics <-> box pages (S3), text displays and clients without a layer, shared fetches, the mirror."""
from __future__ import annotations

import json
import struct

import pytest

pytest.importorskip("PIL")

from tests.camfakes import FakeHub, card  # noqa: E402
from tests.conftest import FakeClock  # noqa: E402
from ttywall.config import build_config  # noqa: E402
from ttywall.core.cameras import CameraFrame, CameraState  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins.camera import CameraPlugin  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import XTERM  # noqa: E402
from ttywall.transport import wire  # noqa: E402
from ttywall.transport.gfxpump import GfxPump  # noqa: E402
from ttywall.transport.viewers import Viewer, ViewerRegistry  # noqa: E402

COLS, ROWS, CELL = 100, 40, (8, 16)
FBW, FBH = 1024, 768

BOXPAGE = {"grid": {"cols": 12, "rows": 12}, "boxes": [
    {"widget": "problems", "at": [0, 0, 6, 12]},
    {"widget": "cams.camera", "at": [6, 0, 6, 12], "options": {"camera": "Gate"}}]}


def cfg(mode="graphics"):
    return build_config({
        "plugins": [{"id": "cams", "type": "camera", "cameras": ["Gate = http://cam1.example.net/s.jpg"]}],
        "pages": {"text": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}, "box": BOXPAGE,
                  "box2": {"grid": {"cols": 12, "rows": 12}, "boxes": [
                      {"widget": "cams.camera", "at": [0, 0, 12, 6], "options": {"camera": "Gate"}}]},
                  "full": {"boxes": [], "graphics": {"scene": "cameras", "cameras": [{"source": "cams", "camera": "Gate"}]}}},
        "displays": {"d1": {"pages": ["text", "box", "box2", "full"], "mode": mode}},
    })


class Session:
    def __init__(self, log, layer=True, enc=("idx8z", "rgb565z")):
        self.gfx = {"w": FBW, "h": FBH, "bpp": 16, "fmt": "rgb565", "scale": [1, 2], "fps": 20, "enc": list(enc)}
        if layer:
            self.gfx["layer"], self.gfx["cell"] = True, list(CELL)
        self.viewer, self.dead, self.queued, self.log = None, False, 0, log

    def send_frame(self, t, payload, check=True):
        wire.encode_frame(t, payload)
        self.log.append((t, payload))


class Rig:
    def __init__(self, clock, config, monkeypatch, layer=True, enc=("idx8z", "rgb565z"), hub=True):
        async def idle(self):          # the pump's loop does nothing: the test ticks by hand
            import asyncio

            await asyncio.Event().wait()

        monkeypatch.setattr(GfxPump, "_run", idle)
        self.log: list = []
        self.clock = clock
        self.store = Store(clock=clock)
        self.store.pages = config.pages if hasattr(config, "pages") else {}
        self.store.register_source("cams", 60.0, CameraPlugin.widgets)
        self.store.publish("cams", Snapshot(items=(), facts={"camera/Gate/name": "Driveway"}))
        self.hub = FakeHub() if hub else None
        self.store.cameras = self.hub
        self.reg = ViewerRegistry(self.store, config, clock=clock, attach=lambda p: b"A")
        self.reg.cameras = self.hub
        self.sess = Session(self.log, layer, enc)
        self.pumps: list[GfxPump] = []
        self.v = Viewer("d1", COLS, ROWS, XTERM, "", lambda b: self.log.append(("D", b)), lambda o: None)
        self.v.gfx, self.v.gfx_start, self.v.gfx_stop = self.sess.gfx, self.start, self.stop
        self.sess.viewer = self.v
        self.reg.add(self.v)
        self.reg.render_pass()      # the attach sequence and the first page (text) are not part of the tests
        self.log.clear()
        self.hub and self.hub.wanted.clear()

    def start(self, make, **kw):
        p = GfxPump(self.sess, make, **kw)
        self.pumps.append(p)
        self.sess.pump = p
        p.start()
        return p

    def stop(self, **kw):
        p = getattr(self.sess, "pump", None)
        if p is not None:
            p.stop()
            self.sess.pump = None

    def go(self, page):
        self.reg.command_page("d1", page)
        self.reg.render_pass()

    def kinds(self):
        return "".join(t for t, *_ in self.log)

    def g(self, i=-1):
        gs = [json.loads(p) for t, p in self.log if t == "G"]
        return gs[i]


@pytest.fixture
def rig(clock, monkeypatch):
    def make(mode="graphics", **kw):
        return Rig(clock, cfg(mode), monkeypatch, **kw)
    return make


async def test_box_page_starts_a_layer_g_before_the_text_then_a_key_picture(rig):
    r = rig()
    r.go("box")
    k = r.kinds()
    assert k[:1] == "G" and "D" in k and k.index("G") < k.index("D")      # S2: the layer's G, then the full text paint
    g = r.g()
    assert g["layer"] is True and g["cell"] == [8, 16] and (g["w"], g["h"]) == (FBW, FBH) and g["scale"] == 1
    x, y, w, h = g["boxes"][0]
    assert len(g["boxes"]) == 1 and x % 8 == 0 and y % 16 == 0 and w % 8 == 0 and h % 16 == 0
    assert x + w <= COLS * 8 and y + h <= ROWS * 16 and x >= 50 * 8      # the right half of the page
    assert r.v.gfx_pump is r.pumps[0] and r.v.gfx_key[0] == "layer"
    n = len(r.log)
    assert await r.pumps[0].tick() is True                                # the key picture
    assert r.kinds()[n:] == "P"                                           # no second G
    seq, flags, enc, nr = struct.unpack_from("<IBBH", r.log[-1][1])
    assert flags == 3 and enc == 2 and nr == 1
    assert ("cams", "Gate", 5.0) in r.hub.wanted


async def test_a_quiet_page_sends_nothing_and_a_new_frame_sends_one_picture(rig, clock):
    r = rig()
    r.go("box")
    await r.pumps[0].tick()
    r.pumps[0].ack(r.pumps[0]._enc.seq, 1)
    n = len(r.log)
    clock.advance(0.2)
    r.reg.render_pass()
    assert len(r.log) == n and await r.pumps[0].tick() is False
    r.hub.states[("cams", "Gate")].frame = CameraFrame(card(64, 36), clock(), (64, 36), 1)
    r.reg.render_pass()
    assert await r.pumps[0].tick() is True and r.kinds()[n:] in ("DP", "P")
    assert len(r.pumps) == 1                                              # the same pump all along


async def test_text_display_gets_the_placeholder_and_causes_no_fetch(rig):
    r = rig("text")
    r.go("box")
    assert r.pumps == [] and r.hub.wanted == [] and "G" not in r.kinds()
    text = b"".join(p for t, p in r.log if t == "D").decode()
    assert "[camera Driveway] text display" in text


async def test_client_without_layer_or_true_colour_gets_text(rig):
    for kw in ({"layer": False}, {"enc": ("idx8z",)}):
        r = rig(**kw)
        r.go("box")
        assert r.pumps == [] and r.hub.wanted == [] and "G" not in r.kinds()


async def test_no_hub_means_text_and_no_layer(rig):
    r = rig(hub=False)
    r.go("box")
    assert r.pumps == [] and "G" not in r.kinds()


async def test_leaving_sends_g_off_before_the_full_text_paint(rig):
    r = rig()
    r.go("box")
    n = len(r.log)
    r.go("text")
    assert r.kinds()[n:] == "GD" and r.log[n][1] == b'{"on":false}'     # S2 again: G off, then everything painted
    assert r.v.gfx_pump is None and r.v.gfx_key is None
    r.go("box")
    assert r.kinds()[n + 2:n + 4] == "GD" and r.g()["layer"] is True     # and back: a new layer, G first


async def test_the_mirror_shows_the_placeholder(rig):
    r = rig()
    r.reg.want_mirror(r.v)
    r.go("box")
    assert r.v.mirror_grid is not None
    text = "\n".join("".join(chr(r.v.mirror_grid.get(x, y)[0]) for x in range(COLS)) for y in range(ROWS))
    assert "[camera Driveway]" in text


async def test_overlay_over_a_box_turns_it_into_text_until_it_is_gone(rig, monkeypatch):
    r = rig()
    r.go("box")
    first = r.pumps[0]
    real = r.reg._render
    covered = {"on": True}

    def cover(*a, **k):
        g = real(*a, **k)
        if covered["on"] and g.pixel_marks:
            m = g.pixel_marks[0]
            g.set(m.x + 1, m.y + 1, ord("X"))                              # something drawn over the interior
        return g

    r.reg._render = cover
    r.clock.advance(1)
    r.reg.render_pass()
    assert r.v.gfx_pump is None and r.log[-2][1] == b'{"on":false}'        # S1: no pixels under the overlay
    covered["on"] = False
    r.clock.advance(1)
    r.reg.render_pass()
    assert r.v.gfx_pump is not None and r.v.gfx_pump is not first and r.g()["layer"] is True


async def test_a_resize_replaces_the_layer_with_new_boxes(rig):
    r = rig()
    r.go("box")
    before = r.g()["boxes"]
    r.reg.resize(r.v, 120, 40)
    r.clock.advance(1)
    r.reg.render_pass()
    assert len(r.pumps) == 2 and r.g()["boxes"] != before
    assert r.v.last_grid is not None


async def test_a_text_grid_that_does_not_fit_the_framebuffer_stays_text(rig):
    r = rig()
    r.reg.resize(r.v, 140, 40)                  # 140 * 8 > 1024: the console would not fit; the client says no layer
    r.go("box")
    assert r.pumps == [] and "G" not in r.kinds()


async def test_full_screen_graphics_page_and_box_page_replace_each_other(rig):
    r = rig()
    r.go("full")
    await r.pumps[-1].tick()
    assert r.v.gfx_key[0] == "cameras" and "layer" not in r.g()
    n = len(r.log)
    r.go("box")                                 # S3: the layer pump replaces the full-screen pump
    assert r.v.gfx_key[0] == "layer" and r.g()["layer"] is True and r.log[n][0] == "G"
    assert "D" in r.kinds()[n:] and r.kinds()[n:].index("G") < r.kinds()[n:].index("D")
    r.go("full")
    await r.pumps[-1].tick()
    assert r.v.gfx_key[0] == "cameras" and "layer" not in r.g()
    r.go("text")                                # and to a plain text page: G off after the text, as before
    assert r.v.gfx_pump is None and r.kinds()[-2:] in ("DG", "GD")


async def test_a_dead_pump_falls_back_to_text_for_a_while(rig):
    r = rig()
    r.go("box")
    r.pumps[0]._task.cancel()
    import asyncio

    await asyncio.sleep(0)
    await asyncio.sleep(0)
    r.clock.advance(1)
    r.reg.render_pass()
    assert r.v.gfx_pump is None and r.v.gfx_retry_at > r.clock()
    r.clock.advance(1)
    r.reg.render_pass()
    assert r.v.gfx_pump is None
    text = b"".join(p for t, p in r.log if t == "D").decode()
    assert "[camera Driveway] no picture yet" in text


async def test_screen_off_idles_the_pump_and_screen_on_sends_g_and_a_key(rig):
    r = rig()
    r.go("box")
    p = r.pumps[0]
    await p.tick()
    p.ack(p._enc.seq, 1)
    r.v.screen_on = False
    assert await p.tick() is False
    r.v.screen_on = True
    n = len(r.log)
    assert await p.tick() is True and r.kinds()[n:] == "GP"


def test_one_fetch_is_shared_by_a_box_and_a_camera_page():
    import asyncio

    from ttywall.core.cameras import CameraHub

    async def run():
        class P:
            async def frames(self, ctx, camera, *, interval):
                while True:
                    yield b"x"
                    await asyncio.sleep(1)

        class Src:
            plugin, ctx = P(), object()

            def redact(self, t):
                return t

        hub = CameraHub(lambda s: Src())
        a = hub.want("cams", "Gate", 5.0)           # the box
        b = hub.want("cams", "Gate", 2.0)           # a camera page
        assert a is b and hub.active() == [("cams", "Gate")]
        await hub.close()

    asyncio.run(run())


async def test_the_mirror_is_not_rendered_while_nobody_looks(rig, clock):
    r = rig()
    r.go("box")
    assert r.v.mirror_grid is None            # nobody asked: no second render of the page for it
    r.reg.want_mirror(r.v)
    clock.advance(1.1)
    r.reg.render_pass()
    assert r.v.mirror_grid is not None
    at = r.v.mirror_at
    clock.advance(20)                          # the interest ran out
    r.reg.render_pass()
    assert r.v.mirror_at == at


async def test_pixel_boxes_on_a_turned_console(rig):
    """#543: the text grid lies on the turned console; the boxes go out where they are in the framebuffer."""
    r = rig()
    r.go("box")
    await r.pumps[0].tick()
    upright = r.g()["boxes"][0]
    t = rig()
    t.sess.gfx.update(w=FBH, h=FBW, rotate=1)       # the same console, on a framebuffer lying on its side
    t.go("box")
    await t.pumps[0].tick()
    x, y, w, h = upright
    assert t.g()["boxes"] == [[FBH - y - h, x, h, w]] and (t.g()["w"], t.g()["h"]) == (FBH, FBW)
