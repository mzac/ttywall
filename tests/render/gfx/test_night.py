"""The red night look and brightness (#799): no green or blue in any pixel of any scene as it goes on the wire, a
contrast floor for the dim greys, one repaint per switch and no per-frame cost for the indexed encoding. Synthetic
data only."""
from __future__ import annotations

import base64
import json
import struct
import zlib

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.camfakes import card  # noqa: E402
from tests.render.gfx import energy_data, hfprop_data, icinga_data, observatory_data, starlink_data, synth, transit_data  # noqa: E402
from tests.render.gfx import test_weather_scene as weather  # noqa: E402
from tests.transport.test_camera_pages import frame  # noqa: E402
from ttywall.core import clockopts  # noqa: E402
from ttywall.render import night  # noqa: E402
from ttywall.render.gfx import make_scene, wxcanvas as wx  # noqa: E402
from ttywall.transport import wire  # noqa: E402
from ttywall.transport.gfxpump import GfxPump  # noqa: E402

RED = night.Look("red", 100)
T = 1_800_000_000.0


class Session:
    def __init__(self, w=480, h=270, fmt="rgb565"):
        self.gfx = {"w": w, "h": h, "bpp": 16 if fmt == "rgb565" else 32, "fmt": fmt, "scale": [1], "fps": 20,
                    "enc": ["idx8z", "rgb565z", "xrgb8888z"], "layer": True}
        self.viewer = type("V", (), {"screen_on": True})()
        self.dead, self.queued = False, 0
        self.frames: list[tuple[str, bytes]] = []

    def send_frame(self, t, payload, check=True):
        wire.encode_frame(t, payload)
        self.frames.append((t, payload))


def pixels(payload: bytes) -> bytes:
    _seq, _flags, _enc, n = struct.unpack_from("<IBBH", payload)
    return zlib.decompress(payload[8 + 8 * n:])


def assert_only_red(frames, fmt: str) -> None:
    seen = 0
    for t, payload in frames:
        if t == "G":
            doc = json.loads(payload)
            if "pal" in doc:
                pal = base64.b64decode(doc["pal"])
                assert not any(pal[1::3]) and not any(pal[2::3]) and any(pal[0::3])
        elif t == "P":
            if payload[5] == 1:          # indexed: the palette decides
                seen += 1
                continue
            raw = pixels(payload)
            if fmt == "rgb565":
                assert not any(v & 0x07FF for (v,) in struct.iter_unpack("<H", raw))
            else:                        # B, G, R, X
                assert not any(raw[0::4]) and not any(raw[1::4])
            seen += 1
    assert seen


class Swatches:
    """A pixel box of white, green, blue and yellow stripes."""

    def render_pixels(self, view, env, w, h, t):
        img = Image.new("RGB", (w, h), (255, 255, 255))
        for i, c in enumerate(((0, 255, 0), (0, 0, 255), (255, 255, 0))):
            img.paste(c, (i * w // 4, 0, (i + 1) * w // 4, h))
        return img


def _data(view, t, **kw):
    def build(name):
        def make(w, h, fmt):
            s = make_scene(name, w, h, fmt=fmt, **kw)
            s.set_data(view)
            return s
        return make, t
    return build


def _radar(look_name):
    def make(w, h, fmt):
        s = make_scene("radar", w, h, fmt=fmt, look=look_name)
        s.update(synth.facts(8), T)
        s.set_alert(1, 1)
        return s
    return make, T + 3


def _cameras():
    def make(w, h, fmt):
        s = make_scene("cameras", w, h, fmt=fmt, cameras=[("c", "a", "A"), ("c", "b", "B")], tz="UTC", title="cams")
        s.feed([frame(card(160, 90, "a"), T), None])
        return s
    return make, T


def _clock(**g):
    def make(w, h, fmt):
        s = make_scene("clock", w, h, fmt=fmt, **clockopts.normalise({"scene": "clock", **g}, "UTC"))
        s.set_alert(2, 1)
        return s
    return make, T


def _weather(style):
    def make(w, h, fmt):
        s = weather.scene(w, h, weather.full(storm=True), weather.full(), style=style)
        return s
    return make, weather.T


def _layer():
    def make(w, h, fmt):
        s = make_scene("layer", w, h, fmt=fmt, boxes=[(16, 16, 96, 48)])
        s.set([(Swatches(), None, None, "1")])
        return s
    return make, T


def _scenes():
    out = {f"radar-{n}": _radar(n) for n in ("atc", "tracker", "phosphor")}
    out.update({"cameras": _cameras(), "clock": _clock(), "clock-analog": _clock(style="analog"),
                "weather": _weather("dashboard"), "weather-pro": _weather("pro"), "layer": _layer(),
                "transit": _data(transit_data.view(transit_data.DISRUPTED, transit_data.ALERTS), transit_data.NOW)("transit"),
                "energy": _data(energy_data.view(), energy_data.NOW, source="solar1")("energy"),
                "starlink": _data(starlink_data.view(True), starlink_data.NOW)("starlink"),
                "hfprop": _data(hfprop_data.view(), hfprop_data.NOW)("hfprop"),
                "icinga": _data(icinga_data.view(), icinga_data.NOW)("icinga"),
                "observatory": _data(observatory_data.view(), observatory_data.NOW, source="obs1")("observatory")})
    try:
        from tests.render.gfx import satellites_data

        v = satellites_data.view()
        out["satellites"] = _data(v, v.now)("satellites")
    except ImportError:          # sgp4 is not installed
        pass
    return out


SCENES = _scenes()        # built here: some of the synthetic data helpers run their own event loop


@pytest.mark.parametrize("fmt", ["rgb565", "xrgb8888"])
@pytest.mark.parametrize("name", sorted(SCENES))
async def test_only_red_reaches_the_display(name, fmt):
    make, t = SCENES[name]
    s = Session(fmt=fmt)
    extra = {"layer": [(16, 16, 96, 48)], "cell": (8, 16)} if name == "layer" else {}
    p = GfxPump(s, make, wall=lambda: t, **extra)
    p.set_look(RED)
    assert p.scene.night is True
    assert await p.tick() is True
    assert_only_red(s.frames, fmt)


def test_filter_keeps_dim_labels_readable():
    def lum(rgb):
        def lin(v):
            v /= 255
            return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
        return sum(k * lin(v) for k, v in zip((0.2126, 0.7152, 0.0722), rgb)) + 0.05

    card_ = night.colour(wx.CARD, RED)
    assert card_[0] < 30                                          # backgrounds stay near black
    for grey, floor in ((wx.DIM, 2.2), (wx.LABEL, 2.7), (wx.TXT, 3.6)):
        out = night.colour(grey, RED)
        assert out[1:] == (0, 0) and lum(out) / lum(card_) >= floor, grey
    # the picture filter and the palette filter agree, and brighter in is never darker out
    ramp = [night.colour((v, v // 2, v // 3), RED)[0] for v in range(256)]
    assert ramp == sorted(ramp) and ramp[255] == 232
    img = night.image(Image.new("RGB", (4, 4), (88, 98, 116)), RED)
    assert img.getpixel((0, 0)) == night.colour((88, 98, 116), RED)


def test_brightness_scales_with_and_without_the_night_look():
    assert night.colour((200, 100, 50), night.Look("off", 50)) == (100, 50, 25)
    assert night.colour((255, 255, 255), night.Look("red", 10)) == (23, 0, 0)
    assert night.image(Image.new("RGB", (2, 2), (200, 100, 50)), night.Look("off", 10)).getpixel((0, 0)) == (20, 10, 5)
    pal = bytes(range(256)) * 3
    assert night.palette(pal, night.PLAIN) is pal
    assert night.look("blue", "x") == night.PLAIN and night.look("red", 5) == night.Look("red", 10)


async def test_switching_is_one_key_picture_and_costs_nothing_afterwards():
    """The indexed encoding: the palette changes; the pictures that follow are the same bytes as without the look."""
    def run(look):
        s = Session()
        now = [T]
        p = GfxPump(s, _radar("phosphor")[0], wall=lambda: now[0])
        return s, p, now

    sizes = {}
    for name, lk in (("plain", night.PLAIN), ("red", RED)):
        s, p, now = run(lk)
        await p.tick()
        p.ack(p.inflight, 1)
        p.set_look(lk)
        keys = p.keys
        for _ in range(5):
            now[0] += 0.2
            p._load = 0.0                    # no cheaper afterglow, whatever this machine's speed
            await p.tick()
            p.ack(p.inflight, 1)
        assert p.keys - keys == (1 if lk.active else 0)
        sizes[name] = [pixels(b) for t, b in s.frames if t == "P"][-4:]        # before zlib: its level follows the load
    assert sizes["red"] == sizes["plain"]


async def test_back_to_off_shows_the_colours_again():
    make, t = _layer()
    s = Session()
    p = GfxPump(s, make, wall=lambda: t, layer=[(16, 16, 96, 48)], cell=(8, 16))
    p.set_look(RED)
    await p.tick()
    p.ack(p.inflight, 1)
    p.set_look(night.PLAIN)
    n = len(s.frames)
    assert await p.tick() is True
    with pytest.raises(AssertionError):
        assert_only_red(s.frames[n:], "rgb565")


@pytest.mark.parametrize("name", ["clock", "cameras", "energy", "weather", "radar-atc"])
def test_a_warning_border_is_dashed_and_a_critical_one_solid(name):
    """Both are the same red: the pattern tells them apart."""
    make, t = SCENES[name]

    def top_edge(crit, warn):
        s = make(480, 270, "rgb565")
        s.night = True
        s.set_alert(crit, warn, flash=False)
        img = s.render(t + (0 if crit else 0.0))
        img = img[0] if isinstance(img, tuple) else img
        if img.mode == "RGB":
            return [max(img.getpixel((x, 0))) > 20 for x in range(img.width)]
        return [img.getpixel((x, 0)) != 0 for x in range(img.width)]

    assert all(top_edge(1, 0))
    dashed = top_edge(0, 1)
    assert any(dashed) and not all(dashed)


def test_radar_emergency_row_keeps_its_text_on_the_red_bar():
    make, t = SCENES["radar-atc"]
    s = make(1920, 1080, "rgb565")
    s.night = True
    img = s.render(t)
    img = img[0] if isinstance(img, tuple) else img
    pal = night.palette(s.palette(), RED)
    img.putpalette(pal)
    row = img.convert("RGB").crop((1662, 121, 1910, 135))       # the pinned 7700 row at the top of the flight list
    reds = row.tobytes()[0::3]
    assert sum(r > 180 for r in reds) > len(reds) // 2 and sum(r < 40 for r in reds) > 100


def test_the_grey_line_map_is_dark_enough_for_its_labels():
    """The filter lifts mid tones: the day side of the map would be nearly as bright as the text on it."""
    from ttywall.render.gfx.worldmap import TONES_GREYLINE_RED as tones

    day, dusk, dark = ([night.colour(c, RED)[0] for c in side] for side in (tones.day, tones.twilight, tones.night))
    assert day[1] < 90 and night.colour(wx.TXT, RED)[0] > 2 * day[1]
    assert day[0] > dusk[0] > dark[0] and day[1] > dusk[1] > dark[1]
