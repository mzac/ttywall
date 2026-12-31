"""The graphics pump and the server side of the graphics frames (docs/wire.md section 5), with a fake session and a
synthetic scene: window of one, skipped ticks, key pictures, 1 MiB split, rate adaptation, capability checks."""
from __future__ import annotations

import base64
import json
import os
import struct
import zlib

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from ttywall.transport import wire  # noqa: E402
from ttywall.transport.displayws import _clean_gfx, _clean_status  # noqa: E402
from ttywall.transport.gfxpump import ACK, GfxPump, parse_ack  # noqa: E402


class Viewer:
    screen_on = True


class Session:
    def __init__(self, w=64, h=48, scale=(1, 2), fps=20, fmt="rgb565"):
        self.gfx = {"w": w, "h": h, "bpp": 16, "fmt": fmt, "scale": list(scale), "fps": fps}
        self.viewer = Viewer()
        self.dead = False
        self.queued = 0
        self.frames: list[tuple[str, bytes, bool]] = []

    def send_frame(self, t, payload, check=True):
        wire.encode_frame(t, payload)  # the size limit applies
        self.frames.append((t, payload, check))

    def kinds(self):
        return "".join(t for t, _, _ in self.frames)


class Scene:
    """Closed form of ``t``: a block that moves with ``t`` unless frozen."""

    def __init__(self, w, h, fmt):
        self.size, self.fmt = (w, h), fmt
        self.frozen: float | None = None
        self.noise = False
        self.calls = 0
        self.pal = bytes(range(256)) * 3

    def palette(self):
        return self.pal

    def render(self, t):
        self.calls += 1
        w, h = self.size
        if self.noise:
            return Image.frombytes("L", (w, h), os.urandom(w * h))
        im = Image.new("L", (w, h), 3)
        x = int((self.frozen if self.frozen is not None else t) * 10) % max(1, w - 8)
        im.paste(200, (x, 4, x + 8, 12))
        return im

    def set_alert(self, *a, **k):
        pass


def pump(sess=None, scale=1, **kw):
    sess = sess or Session()
    p = GfxPump(sess, lambda w, h, fmt: Scene(w, h, fmt), scale=scale, **kw)
    return sess, p


def rects_of(payload):
    seq, flags, enc, n = struct.unpack_from("<IBBH", payload)
    return seq, flags, enc, [struct.unpack_from("<HHHH", payload, 8 + 8 * i) for i in range(n)]


async def test_first_tick_is_g_on_then_a_key_picture():
    s, p = pump()
    assert await p.tick() is True
    assert s.kinds() == "GP"
    g = json.loads(s.frames[0][1])
    assert g["on"] is True and (g["w"], g["h"], g["scale"]) == (64, 48, 1) and len(base64.b64decode(g["pal"])) == 768
    seq, flags, enc, rects = rects_of(s.frames[1][1])
    assert flags == 3 and enc == 1 and rects == [(0, 0, 64, 48)]       # last message of the picture + key
    assert s.frames[1][2] is False                                      # P bypasses the write-queue limit
    assert p.inflight == seq == 1 and p.on


async def test_window_of_one_ticks_are_skipped_not_queued():
    clock = iter(range(100, 200))
    s, p = pump(wall=lambda: float(next(clock)) / 10)   # the scene moves between ticks
    await p.tick()
    n = len(s.frames)
    for _ in range(5):
        assert await p.tick() is False
    assert len(s.frames) == n and p.skipped == 5 and p.scene.calls == 1   # skipped ticks do not even render
    p.ack(1, 12)
    assert p.inflight is None and p.last_ack_ms == 12
    assert await p.tick() is True                                        # "now": a delta against the last picture sent
    seq, flags, _, rects = rects_of(s.frames[-1][1])
    assert seq == 2 and flags == 1 and 0 < sum(w * h for *_, w, h in rects) < 64 * 48


async def test_stale_and_unknown_acks_are_ignored():
    s, p = pump()
    await p.tick()
    p.ack(7, 1)
    p.ack(0, 1)
    assert p.inflight == 1
    p.ack(1, 1)
    p.ack(1, 1)
    assert p.inflight is None


async def test_nothing_changed_sends_nothing_and_leaves_the_window_open():
    s, p = pump()
    p.scene.frozen = 5.0
    await p.tick()
    p.ack(1, 1)
    n = len(s.frames)
    assert await p.tick() is False
    assert len(s.frames) == n and p.inflight is None and p.skipped == 0


async def test_nonempty_write_queue_skips():
    s, p = pump()
    s.queued = 10
    assert await p.tick() is False
    assert s.frames == [] and p.skipped == 1 and p.scene.calls == 0
    s.queued = 0
    assert await p.tick() is True


async def test_r_gives_g_on_and_a_key_picture():
    s, p = pump()
    p.scene.frozen = 5.0
    await p.tick()
    p.ack(1, 1)
    s.frames.clear()
    p.request_key()
    assert await p.tick() is True
    assert s.kinds() == "GP"
    _, flags, _, rects = rects_of(s.frames[1][1])
    assert flags & 2 and rects == [(0, 0, 64, 48)]


async def test_screen_off_stops_rendering_and_screen_on_gives_a_key():
    s, p = pump()
    p.scene.frozen = 5.0
    await p.tick()
    p.ack(1, 1)
    s.viewer.screen_on = False
    calls = p.scene.calls
    s.frames.clear()
    assert await p.tick() is False and p.scene.calls == calls and s.frames == []
    s.viewer.screen_on = True
    assert await p.tick() is True
    assert s.kinds() == "GP" and rects_of(s.frames[1][1])[1] & 2


async def test_lost_ack_reopens_the_window_with_a_key_picture():
    t = [0.0]
    s, p = pump(clock=lambda: t[0])
    await p.tick()
    t[0] = 11.0
    s.frames.clear()
    assert await p.tick() is True
    assert s.kinds() == "GP"


async def test_picture_over_one_mib_is_split_and_only_the_last_message_ends_it():
    s, p = pump(Session(w=1920, h=1080, scale=(1,)))
    p.scene.noise = True                        # incompressible: the worst case for the message limit
    assert await p.tick() is True
    ps = [f for t, f, _ in s.frames if t == "P"]
    assert len(ps) >= 3
    flags = [rects_of(f)[1] for f in ps]
    assert [f & 1 for f in flags] == [0] * (len(ps) - 1) + [1]
    assert all(f & 2 for f in flags)
    assert len({rects_of(f)[0] for f in ps}) == 1
    assert all(len(f) + 1 <= wire.MAX_PAYLOAD for f in ps)
    total = sum(w * h for f in ps for *_, w, h in rects_of(f)[3])
    assert total == 1920 * 1080


async def test_scale_two_sends_half_size_pictures():
    s, p = pump(Session(w=64, h=48), scale=2)
    await p.tick()
    g = json.loads(s.frames[0][1])
    assert (g["w"], g["h"], g["scale"]) == (32, 24, 2)
    assert rects_of(s.frames[1][1])[3] == [(0, 0, 32, 24)]
    with pytest.raises(ValueError):
        GfxPump(Session(scale=(1,)), lambda w, h, f: Scene(w, h, f), scale=2)


async def test_stop_sends_g_off_once_and_only_if_graphics_was_on():
    s, p = pump()
    p.stop()
    assert s.kinds() == ""
    s, p = pump()
    await p.tick()
    p.stop()
    p.stop()
    assert s.kinds() == "GPG" and json.loads(s.frames[-1][1]) == {"on": False}
    s, p = pump()
    await p.tick()
    p.stop(send_off=False)
    assert s.kinds() == "GP"


async def test_fps_is_capped_by_the_client_and_halves_under_load_then_recovers():
    t = [0.0]
    s, p = pump(Session(fps=10), fps=20, clock=lambda: t[0])
    assert p.fps == 10.0                                             # the client's ceiling
    # overloaded: render takes 60 ms at 10 fps (0.6 of a core)
    p._load, p._adapt_at = 0.6, -10.0
    t[0] = 1.0
    p._adapt()
    assert p.fps == 5.0
    t[0] = 2.0
    p._load, p._adapt_at = 0.7, -10.0
    p._adapt()
    assert p.fps == 5.0                                              # floor
    # calm for more than 10 s: up again, slowly
    p._load, p._rtt, p._adapt_at, p._calm_since = 0.05, 20.0, 0.0, 2.0
    t[0] = 20.0
    p._adapt()
    assert 5.0 < p.fps <= 6.25
    # slow acks (more than two frame periods) count as load
    p.fps, p._load, p._rtt, p._adapt_at = 10.0, 0.01, 500.0, 0.0
    t[0] = 40.0
    p._adapt()
    assert p.fps == 5.0


async def test_pump_task_stops_with_the_session_and_survives_a_scene_error():
    s, p = pump()
    p.start()
    import asyncio
    for _ in range(100):
        if s.frames:
            break
        await asyncio.sleep(0.01)
    assert s.kinds().startswith("GP")
    p.scene.render = lambda t: 1 / 0
    p.ack(1, 1)
    await asyncio.sleep(0.2)
    assert p._task is None                                          # logged and stopped, not raised into the loop
    assert s.kinds().endswith("G")                                  # G off


def test_ack_parsing():
    assert parse_ack(ACK.pack(5, 70)) == (5, 70)
    for bad in (b"", b"x" * 5, b"x" * 7):
        with pytest.raises(wire.WireError):
            parse_ack(bad)


def test_wire_knows_the_graphics_frames():
    for t in "GPA":
        assert wire.split_frame(wire.encode_frame(t, b"x"))[0] == t.encode()


GOOD = {"w": 1920, "h": 1080, "bpp": 16, "fmt": "rgb565", "enc": ["idx8z"], "scale": [1, 2], "fps": 20}


def test_clean_gfx_accepts_the_capability_and_rejects_the_rest():
    assert _clean_gfx(GOOD) == {"w": 1920, "h": 1080, "bpp": 16, "fmt": "rgb565", "scale": [1, 2], "fps": 20.0,
                              "enc": ["idx8z"]}
    assert _clean_gfx({**GOOD, "enc": ["idx8z", "rgb565z", "xrgb8888z"]})["enc"] == ["idx8z", "rgb565z"]
    assert _clean_gfx({**GOOD, "enc": ["idx8z", {"a": 1}, ["rgb565z"], "rgb565z"]})["enc"] == ["idx8z", "rgb565z"]
    assert _clean_gfx({**GOOD, "fmt": "xrgb8888", "bpp": 32, "enc": ["idx8z", "rgb565z"]})["enc"] == ["idx8z"]
    assert _clean_gfx({**GOOD, "fmt": "32:16/8,8/8,0/8"})["fmt"] == "32:16/8,8/8,0/8"
    assert _clean_gfx({**GOOD, "scale": [2, 7, "x", 1]})["scale"] == [1, 2]
    assert _clean_gfx({**GOOD, "fps": 5000})["fps"] == 20.0
    assert _clean_gfx({k: v for k, v in GOOD.items() if k != "scale"})["scale"] == [1]
    for bad in (None, [], "x", {**GOOD, "w": 0}, {**GOOD, "w": 100000}, {**GOOD, "h": True}, {**GOOD, "bpp": 8},
                {**GOOD, "fmt": "rgb999"}, {**GOOD, "fmt": "16:1/9,2/2,3/3"}, {**GOOD, "fmt": "16:a/b"},
                {**GOOD, "enc": ["raw"]}, {**GOOD, "enc": "idx8z"}, {k: v for k, v in GOOD.items() if k != "fmt"}):
        assert _clean_gfx(bad) is None, bad


def test_status_gfx_flag_must_be_a_boolean():
    assert _clean_status({"screen": "on", "gfx": True})["gfx"] is True
    assert "gfx" not in _clean_status({"screen": "on", "gfx": "yes"})


async def test_radar_with_the_sweep_off_sends_nothing_between_updates():
    from tests.render.gfx.synth import facts
    from ttywall.render.gfx.radar import RadarScene

    t0 = 1_800_000_000.0
    now = [t0]
    s = Session(w=320, h=200, scale=(1,))
    p = GfxPump(s, lambda w, h, f: RadarScene(w, h, fmt=f, sweep=False), clock=lambda: now[0], wall=lambda: now[0])
    p.with_scene(lambda sc: sc.update(facts(20, emergency=None), t0))
    assert await p.tick() is True and s.kinds() == "GP"
    sent = []
    for i in range(1, 20):                      # 20 ticks at 0.1 s: nothing changes, so nothing is sent
        now[0] = t0 + 0.1 * i
        p.ack(p.inflight, 3) if p.inflight is not None else None
        sent.append(await p.tick())
    assert not any(sent) and s.kinds() == "GP" and p.frames == 1
    p.ack(p.inflight, 3)
    p.with_scene(lambda sc: sc.update(facts(20, seed=3, emergency=None), now[0]))
    now[0] += 0.2
    assert await p.tick() is True               # new data: a delta
    assert s.kinds() == "GPP"
    p.ack(p.inflight, 3)
    p.with_scene(lambda sc: sc.set_view(None, 0, 0, True))     # the key turns the beam on: pictures follow time again
    got = 0
    for i in range(5):
        now[0] += 0.5
        p.ack(p.inflight, 3) if p.inflight is not None else None
        got += bool(await p.tick())
    assert got >= 4


def test_with_scene_async_waits_only_for_a_render_in_progress():
    _sess, p = pump()
    seen = []
    p.with_scene_async(lambda sc: seen.append(1))
    assert seen == [1] and p._pending == []          # no render going on: applied at once, nothing queued
    with p.lock:                                      # a render in progress: queued, in order, not waited for
        p.with_scene_async(lambda sc: seen.append(2))
        p.with_scene_async(lambda sc: seen.append(3))
        assert seen == [1] and len(p._pending) == 2
    p.with_scene(lambda sc: None)                     # a blocking read sees what was fed before
    assert seen == [1, 2, 3] and p._pending == []


# ---- console rotation (#147) -----------------------------------------------------------------------------

def test_rotate_picture_maps_pixels_clockwise():
    from ttywall.transport.gfxpump import rotate_picture

    im = Image.new("L", (4, 2), 0)          # logical 4 wide, 2 high; one marked pixel at x=3, y=0 (top right)
    im.putpixel((3, 0), 9)
    r1, r2, r3 = (rotate_picture(im, n) for n in (1, 2, 3))
    assert r1.size == (2, 4) and r1.getpixel((1, 3)) == 9      # 90 clockwise: the top right goes to the bottom right
    assert r2.size == (4, 2) and r2.getpixel((0, 1)) == 9      # 180: bottom left
    assert r3.size == (2, 4) and r3.getpixel((0, 0)) == 9      # 270 clockwise: the top left
    assert rotate_picture(im, 0) is im and rotate_picture(im, 4) is im


def test_clean_gfx_rotate_keeps_the_layer():
    base = {"w": 64, "h": 48, "bpp": 16, "fmt": "rgb565", "enc": ["idx8z", "rgb565z"], "cell": [8, 16], "layer": 1}
    assert "rotate" not in _clean_gfx(dict(base))
    assert _clean_gfx(dict(base))["layer"] is True
    g = _clean_gfx({**base, "rotate": 1})
    assert g["rotate"] == 1 and g["layer"] is True and g["cell"] == [8, 16]
    assert "rotate" not in _clean_gfx({**base, "rotate": 7}) and "rotate" not in _clean_gfx({**base, "rotate": True})


@pytest.mark.parametrize("rot", [1, 2, 3])
async def test_rotated_console_scene_is_upright_and_the_picture_is_the_framebuffers(rot):
    sess = Session(w=64, h=48)
    sess.gfx["rotate"] = rot
    wall = iter(x / 10 for x in range(100, 400))
    p = GfxPump(sess, lambda w, h, fmt: Scene(w, h, fmt), wall=lambda: next(wall))
    expect = (48, 64) if rot % 2 else (64, 48)
    assert p.scene.size == expect                       # the scene draws the upright picture
    await p.tick()
    g = json.loads(sess.frames[0][1])
    assert (g["w"], g["h"]) == (64, 48)                 # G on describes the framebuffer
    _, flags, _, rects = rects_of(sess.frames[1][1])
    assert rects == [(0, 0, 64, 48)]
    p.ack(1, 1)
    assert await p.tick() is True                       # the differ works on the rotated picture
    _, flags, _, rects = rects_of(sess.frames[-1][1])
    assert flags == 1 and rects and all(x + w <= 64 and y + h <= 48 for x, y, w, h in rects)


@pytest.mark.parametrize("rot", [0, 1, 2, 3])
def test_a_layer_box_lands_where_the_turned_picture_has_it(rot):
    from PIL import ImageDraw

    from ttywall.transport.gfxpump import rotate_box, rotate_picture

    w, h = (48, 64) if rot % 2 else (64, 48)        # the upright picture of a 64x48 framebuffer
    box = (8, 16, 24, 16)
    im = Image.new("L", (w, h), 0)
    ImageDraw.Draw(im).rectangle((box[0], box[1], box[0] + box[2] - 1, box[1] + box[3] - 1), fill=200)
    x, y, bw, bh = rotate_box(box, rot, 64, 48)
    assert rotate_picture(im, rot).getbbox() == (x, y, x + bw, y + bh)


async def test_rotated_console_layer_boxes_are_laid_out_upright_and_sent_in_framebuffer_places():
    sess = Session(w=64, h=48)
    sess.gfx.update(rotate=1, layer=True, cell=[8, 16], enc=["idx8z", "rgb565z"])
    seen = []

    class Boxes(Scene):
        truecolour = True

        def render(self, t):
            return Image.new("RGB", self.size, (200, 10, 10))

    p = GfxPump(sess, lambda w, h, fmt: seen.append((w, h)) or Boxes(w, h, fmt), layer=[(8, 16, 24, 16)], cell=(8, 16))
    assert seen == [(48, 64)] and p.layer == [(32, 8, 16, 24)]
    await p.tick()
    g = json.loads(sess.frames[0][1])
    assert g["boxes"] == [[32, 8, 16, 24]] and (g["w"], g["h"]) == (64, 48) and g["cell"] == [8, 16]
    assert rects_of(sess.frames[1][1])[3] == [(32, 8, 16, 24)]


class MovingScene(Scene):
    """A scene that animates (like ``LayerScene``): the pump steers it with ``set_motion_scale``."""

    motion = True
    wants_motion = True

    def __init__(self, w, h, fmt):
        super().__init__(w, h, fmt)
        self.scale, self.max_fps = 1.0, 0.0

    def set_motion_scale(self, s):
        self.scale = s


def test_overload_stops_motion_before_the_rate_drops_and_calm_brings_it_back(caplog):
    t = [0.0]
    sess = Session(fps=20)
    p = GfxPump(sess, lambda w, h, f: MovingScene(w, h, f), fps=20, clock=lambda: t[0])
    sc = p.scene
    p._load, p._adapt_at = 0.9, -10.0
    with caplog.at_level("WARNING", logger="ttywall.gfx"):
        p._adapt()
    assert (sc.scale, p.fps, p.stats()["motion"]) == (0.5, 20.0, 0.5)    # motion slows first, the rate is kept
    p._load, p._adapt_at = 0.9, -10.0
    p._adapt()
    assert (sc.scale, p.fps) == (0.0, 20.0)
    p._load, p._adapt_at = 0.9, -10.0
    p._adapt()
    assert sc.scale == 0.0 and p.fps == 10.0                              # only now the rate halves
    assert "pixel motion stopped" in caplog.text
    p.fps, p._load, p._rtt, p._adapt_at, p._motion_calm_since = 20.0, 0.01, 1.0, 0.0, 0.0
    t[0] = 100.0
    p._adapt()
    assert sc.scale == 0.5
    p._adapt_at = 0.0
    t[0] = 200.0
    p._adapt()
    assert sc.scale == 1.0


def test_a_spent_bandwidth_cap_counts_as_overload_for_motion():
    t = [0.0]
    p = GfxPump(Session(fps=20), lambda w, h, f: MovingScene(w, h, f), fps=20, clock=lambda: t[0])
    p.capped, p._adapt_at = 3, -10.0
    p._adapt()
    assert p.scene.scale == 0.5


def test_motion_off_in_the_scene_leaves_the_rate_logic_alone():
    t = [0.0]
    p = GfxPump(Session(fps=20), lambda w, h, f: MovingScene(w, h, f), fps=20, clock=lambda: t[0])
    p.scene.motion = p.scene.wants_motion = False
    p._load, p._adapt_at = 0.9, -10.0
    p._adapt()
    assert p.scene.scale == 1.0 and p.fps == 10.0


def test_a_layer_without_moving_boxes_lowers_the_rate_at_once(caplog):
    """Camera boxes alone (motion on, no box asks for it): overload is not blamed on motion."""
    t = [0.0]
    p = GfxPump(Session(fps=20), lambda w, h, f: MovingScene(w, h, f), fps=20, clock=lambda: t[0])
    p.scene.wants_motion = False
    p._load, p._adapt_at = 0.9, -10.0
    with caplog.at_level("WARNING", logger="ttywall.gfx"):
        p._adapt()
    assert p.scene.scale == 1.0 and p.fps == 10.0 and "pixel motion" not in caplog.text


async def test_deltas_use_the_fast_zlib_level_only_when_the_server_is_short_of_cpu():
    s, p = pump()
    seen = []
    orig = p._enc.delta
    p._enc.delta = lambda img, level=None: (seen.append(level), orig(img, level))[1]
    p._work(0.0, True)                   # key picture
    for t, load in ((1.0, 0.01), (2.0, 0.9)):
        p._load = load
        p._work(t, False)
    assert seen == [None, 1]


def test_a_sweep_slowed_by_cpu_logs_the_hint_once_and_reports_slow(caplog):
    t = [0.0]
    p = GfxPump(Session(fps=20), lambda w, h, f: Scene(w, h, f), fps=20, clock=lambda: t[0])
    p.scene.sweeping = True
    p._load, p._rtt, p._adapt_at = 0.0, 1000.0, -10.0     # a slow link alone: no hint (turning the sweep off would not help)
    p._adapt()
    assert p.fps == 10.0 and not p.stats()["slow"]
    p._rtt, p._load, t[0] = 0.0, 0.9, 5.0
    with caplog.at_level("WARNING", logger="ttywall.gfx"):
        p._adapt()
        t[0] = 10.0
        p._adapt()
    assert p.stats()["slow"] and caplog.text.count("saves CPU") == 1


def test_cheap_afterglow_follows_the_load_with_hysteresis():
    class Sc:
        cheap_fade = False
    p = GfxPump.__new__(GfxPump)
    p.scene, p._last_img, p.session = Sc(), 1, None
    for load, want in ((0.05, False), (0.3, True), (0.15, True), (0.05, False)):
        p._load = load
        p._set_cheap_fade()
        assert p.scene.cheap_fade is want


def test_status_borders_are_cleaned():
    assert _clean_status({"borders": ["dashed", "wavy", 3, "heavy"]})["borders"] == ["heavy", "dashed"]
    assert _clean_status({"borders": "heavy"})["borders"] == []
