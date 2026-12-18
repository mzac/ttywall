"""Camera pages (#150): page option -> scene, true-colour G/P on the wire, nothing sent when nothing changed,
the text fallback, the hub's demand. Synthetic pictures only."""
from __future__ import annotations

import asyncio
import json
import struct

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.camfakes import card, gradient, jpeg  # noqa: E402
from tests.transport.conftest import fake_diff, fake_render  # noqa: E402
from tests.transport.test_gfx_pages import FakePump, Rig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.cameras import CameraFrame, CameraHub, CameraState  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx.cameras import CameraScene, tile_rects  # noqa: E402
from ttywall.render.term import XTERM  # noqa: E402
from ttywall.transport import wire  # noqa: E402
from ttywall.transport.gfxpump import GfxPump  # noqa: E402
from ttywall.transport.viewers import Viewer, ViewerRegistry  # noqa: E402

CAMS = [{"source": "cams", "camera": "Gate"}, {"source": "cams", "camera": "Rack", "label": "Server rack"}]


def cfg(g=None, mode="graphics", **dis):
    gg = {"scene": "cameras", "cameras": CAMS, **(g or {})}
    return build_config({
        "plugins": [{"id": "cams", "type": "camera", "cameras": ["Gate = http://cam1.example.net/s.jpg"]}],
        "pages": {"text": {"boxes": []}, "cams": {"boxes": [], "graphics": gg}},
        "displays": {"d1": {"pages": ["text", "cams"], "mode": mode, **dis}},
    })


class FakeHub:
    def __init__(self):
        self.wanted: list[tuple[str, str, float]] = []
        self.states: dict[tuple[str, str], CameraState] = {}

    def want(self, s, c, interval):
        self.wanted.append((s, c, interval))
        return self.states.setdefault((s, c), CameraState())

    def peek(self, s, c):
        return self.states.get((s, c))


class CamRig(Rig):
    def __init__(self, clock, config, gfx_caps=None):
        super().__init__(clock, config)
        self.hub = FakeHub()
        self.reg.cameras = self.hub
        self.store.cameras = self.hub
        self.v.gfx = gfx_caps or {"w": 256, "h": 160, "bpp": 16, "fmt": "rgb565", "scale": [1, 2], "fps": 20,
                                  "enc": ["idx8z", "rgb565z"]}
        self.starts: list[dict] = []

    def start(self, make, fps=15.0, max_kbs=0.0, scale=1, tolerance=8):
        self.starts.append({"fps": fps, "kbs": max_kbs, "scale": scale, "tolerance": tolerance})
        p = FakePump(self.log, make, fps, max_kbs)
        p.scene = make(256 // scale, 160 // scale, "rgb565")
        self.pumps.append(p)
        return p


@pytest.fixture
def rig(clock):
    def make(config, **kw):
        r = CamRig(clock, config, **kw)
        r.store.register_source("cams", 60.0)
        r.store.publish("cams", Snapshot(items=(), facts={"camera/Gate/name": "Front gate"}))
        r.reg.add(r.v)
        return r
    return make


def test_schema():
    cfg({"layout": "2x2", "fit": "fill", "interval": 0.5, "captions": False, "sharpen": True, "resolution": "half",
         "tolerance": 0})
    for bad in ({"layout": "4x4"}, {"interval": 0.1}, {"tolerance": 99}, {"cameras": []}, {"cameras": [{"source": "x"}]},
                {"cameras": CAMS * 5}, {"resolution": "double"}, {"map": "vector", "bogus": 1}):
        with pytest.raises(ConfigError):
            cfg(bad)
    with pytest.raises(ConfigError):
        build_config({"pages": {"c": {"boxes": [], "graphics": {"scene": "cameras"}}}})   # cameras are required


def test_page_option_reaches_the_scene_and_the_hub(rig):
    r = rig(cfg({"layout": "2x2", "fit": "fill", "interval": 3}, fps=10, bandwidth=2000))
    r.reg.want_mirror(r.v)  # the text mirror is only rendered while somebody looks at it
    r.go("cams")
    assert r.starts == [{"fps": 10.0, "kbs": 2000.0, "scale": 1, "tolerance": 8}]
    sc = r.pumps[0].scene
    assert isinstance(sc, CameraScene) and sc.layout == "2x2" and sc.fit == "fill" and sc.title == "cams"
    assert sc.cameras == [("cams", "Gate", "Front gate"), ("cams", "Rack", "Server rack")]   # a fact, then the option
    assert ("cams", "Gate", 3.0) in r.hub.wanted and r.v.mirror_grid is not None
    n = len(r.hub.wanted)
    r.clock.advance(2)
    r.reg.render_pass()
    assert len(r.hub.wanted) > n                  # demand is renewed on every pass
    assert sc.states == [r.hub.states[("cams", "Gate")], r.hub.states[("cams", "Rack")]]


def test_half_resolution_is_chosen_for_a_small_bandwidth(rig):
    r = rig(cfg({"interval": 0.5}, bandwidth=100))    # 256x160x2 bytes twice a second > 100 kB/s
    r.go("cams")
    assert r.starts[0]["scale"] == 2 and r.pumps[0].scene.size == (128, 80)
    r2 = rig(cfg({"resolution": "full", "interval": 1}, bandwidth=100))
    r2.go("cams")
    assert r2.starts[0]["scale"] == 1
    r3 = rig(cfg({"resolution": "half"}))
    r3.go("cams")
    assert r3.starts[0]["scale"] == 2


def test_text_everywhere_else(rig):
    caps = {"w": 256, "h": 160, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 20, "enc": ["idx8z"]}
    r = rig(cfg(), gfx_caps=caps)                      # a client without the true-colour encoding
    r.go("cams")
    assert not r.pumps and r.v.mirror_grid is None
    r = rig(cfg(mode="text"))                          # a display in text mode
    r.go("cams")
    assert not r.pumps
    r = rig(cfg())
    r.reg.cameras = None                               # no hub
    r.go("cams")
    assert not r.pumps


def test_leaving_the_page_stops_the_pump_and_demand_lapses(rig):
    r = rig(cfg())
    r.go("cams")
    assert r.v.gfx_pump is r.pumps[0]
    r.go("text")
    assert r.v.gfx_pump is None and ("G off",) in r.log
    n = len(r.hub.wanted)
    r.clock.advance(5)
    r.reg.render_pass()
    assert len(r.hub.wanted) == n                      # nobody asks for the cameras of a page that is not shown


# ---- the text version -------------------------------------------------------------------------------------------

def test_text_version_has_placeholders_never_pictures_or_errors():
    from ttywall.render.layout import render_page
    from ttywall.render.widgets import HeaderInfo

    c = cfg()
    store = Store()
    store.pages = c.pages
    store.register_source("cams", 60.0)
    store.publish("cams", Snapshot(items=(), facts={"camera/Gate/name": "Front gate"}))
    hub = FakeHub()
    store.cameras = hub
    info = HeaderInfo(display_id="d1", page_name="cams", page_index=0, page_count=2, now=1_800_000_000.0, timezone="UTC",
                      connected_since=None, screen_on=True)

    def text():
        g = render_page(store, "cams", 60, 12, XTERM, 0, info)
        return "\n".join(g.text_lines())

    t = text()
    assert "[camera Front gate] text display" in t and "[camera Server rack] text display" in t
    hub.states[("cams", "Gate")] = CameraState(frame=CameraFrame(Image.new("RGB", (8, 8)), 1_800_000_000.0, (640, 360), 1))
    hub.states[("cams", "Rack")] = CameraState(error="boom")
    t = text()
    assert "[camera Front gate] 08:00:00 640x360" in t and "[camera Server rack] no picture" in t
    assert "boom" not in t and hub.wanted == []         # a text display never asks for a picture


# ---- the wire: a real pump with a fake session -------------------------------------------------------------------

class Viewer0:
    screen_on = True


class Session:
    def __init__(self, w=256, h=160, enc=("idx8z", "rgb565z"), fmt="rgb565"):
        self.gfx = {"w": w, "h": h, "bpp": 16, "fmt": fmt, "scale": [1, 2], "fps": 20, "enc": list(enc)}
        self.viewer = Viewer0()
        self.dead, self.queued = False, 0
        self.frames: list[tuple[str, bytes]] = []

    def send_frame(self, t, payload, check=True):
        wire.encode_frame(t, payload)
        self.frames.append((t, payload))

    def kinds(self):
        return "".join(t for t, _ in self.frames)


def frame(img, t, seq=1, interval=2.0):
    return CameraState(frame=CameraFrame(img, t, img.size, seq), interval=interval)


def scene_pump(states, **kw):
    s = Session()
    now = [1_800_000_000.0]
    p = GfxPump(s, lambda w, h, fmt: gfx.make_scene("cameras", w, h, fmt=fmt, cameras=[("c", "a", "A"), ("c", "b", "B")],
                                                   layout="auto", captions=True, tz="UTC", title="cams"),
                wall=lambda: now[0], **kw)
    p.with_scene(lambda sc: sc.feed(states))
    return s, p, now


def rects(payload):
    seq, flags, enc, n = struct.unpack_from("<IBBH", payload)
    return flags, enc, [struct.unpack_from("<HHHH", payload, 8 + 8 * i) for i in range(n)]


async def test_true_colour_g_key_then_nothing_then_only_the_changed_tile():
    a, b = frame(card(160, 90, "a"), 1_800_000_000.0, 1), frame(gradient(160, 90), 1_800_000_000.0, 1)
    s, p, now = scene_pump([a, b])
    assert await p.tick() is True
    assert s.kinds() == "GP"
    g = json.loads(s.frames[0][1])
    assert g["enc"] == "rgb565z" and "pal" not in g and (g["w"], g["h"]) == (256, 160)
    flags, enc, rs = rects(s.frames[1][1])
    assert flags == 3 and enc == 2 and rs == [(0, 0, 256, 160)]
    p.ack(1, 5)
    assert await p.tick() is False                      # same pictures, same second: nothing is sent
    assert s.kinds() == "GP"
    b.frame = CameraFrame(card(160, 90, "new"), 1_800_000_000.0, (160, 90), 2)    # camera B delivers a new picture
    assert await p.tick() is True
    flags, enc, rs = rects(s.frames[-1][1])
    assert flags == 1 and enc == 2
    x0, y0, w0, h0 = p.scene.rects[1]
    assert all(x >= x0 - 16 and x + w <= x0 + w0 + 16 for x, y, w, h in rs)       # only camera B's tile (plus edge tiles)
    assert sum(w * h for *_, w, h in rs) < 0.6 * 256 * 160


async def test_clock_change_alone_sends_only_the_header():
    a = frame(card(160, 90), 1_800_000_000.0)
    s, p, now = scene_pump([a, a])
    await p.tick()
    p.ack(1, 1)
    now[0] += 1.0
    assert await p.tick() is True
    flags, _, rs = rects(s.frames[-1][1])
    assert all(y < 40 for x, y, w, h in rs) and sum(w * h for *_, w, h in rs) < 256 * 160 / 4


async def test_bandwidth_cap_delays_big_pictures():
    a = frame(card(160, 90), 1_800_000_000.0)
    s, p, now = scene_pump([a, a], max_kbs=1.0)           # 1 kB/s: the key picture overdraws the balance
    assert await p.tick() is True
    p.ack(1, 1)
    now[0] += 5
    a.frame = CameraFrame(gradient(160, 90), 1_800_000_005.0, (160, 90), 9)
    assert await p.tick() is False and p.capped == 1


async def test_pump_refuses_a_display_without_the_encoding():
    s = Session(enc=("idx8z",))
    with pytest.raises(ValueError, match="true-colour"):
        GfxPump(s, lambda w, h, fmt: gfx.make_scene("cameras", w, h, fmt=fmt, cameras=[("c", "a", "A")]))


async def test_half_resolution_g_says_scale_2():
    a = frame(card(160, 90), 1_800_000_000.0)
    s = Session()
    p = GfxPump(s, lambda w, h, fmt: gfx.make_scene("cameras", w, h, fmt=fmt, cameras=[("c", "a", "A")]), scale=2)
    p.with_scene(lambda sc: sc.feed([a]))
    await p.tick()
    g = json.loads(s.frames[0][1])
    assert (g["w"], g["h"], g["scale"]) == (128, 80, 2)


# ---- scene layout, stale, placeholders ---------------------------------------------------------------------------

@pytest.mark.parametrize("layout,n,count", [("auto", 1, 1), ("auto", 2, 2), ("auto", 4, 4), ("auto", 5, 5), ("auto", 9, 9),
                                            ("1", 3, 1), ("2x2", 3, 3), ("3x3", 9, 9), ("1+3", 4, 4)])
def test_tile_rects_stay_inside_and_do_not_overlap(layout, n, count):
    rs = tile_rects(layout, n, 4, 28, 1912, 1048)
    assert len(rs) == count
    for i, (x, y, w, h) in enumerate(rs):
        assert x >= 4 and y >= 28 and x + w <= 1916 and y + h <= 1076 and w > 0 and h > 0
        for x2, y2, w2, h2 in rs[i + 1:]:
            assert x + w <= x2 or x2 + w2 <= x or y + h <= y2 or y2 + h2 <= y


def test_scene_marks_stale_and_shows_placeholders():
    t0 = 1_800_000_000.0
    sc = CameraScene(320, 200, cameras=[("c", "a", "Gate"), ("c", "b", "Rack")])
    st = frame(card(160, 90), t0, interval=2.0)
    sc.feed([st, CameraState(error="no route")])
    fresh = sc.render(t0 + 1)
    assert sc.render(t0 + 1) is fresh                    # same second, same data: the same object
    stale = sc.render(t0 + 60)                           # more than max(10 s, 5 x interval): stale
    assert stale is not fresh and stale.tobytes() != fresh.tobytes()
    assert sc.render(t0 + 60) is stale
    st.frame = CameraFrame(card(160, 90, "n"), t0 + 61, (160, 90), 2)
    assert sc.render(t0 + 61) is not stale


def test_alert_header_and_hints_change_the_picture():
    sc = CameraScene(320, 200, cameras=[("c", "a", "Gate")])
    sc.feed([frame(card(160, 90), 1_800_000_000.0)])
    base = sc.render(1_800_000_000.0)
    sc.set_alert(1, 0, False, flash=False)
    crit = sc.render(1_800_000_000.0)
    assert crit is not base and crit.getpixel((1, 100)) == (235, 64, 52)
    sc.set_hints((("+", "zoom", 0),), "", "")
    assert sc.render(1_800_000_000.0) is not crit
