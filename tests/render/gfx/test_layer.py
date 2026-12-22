"""The pixel layer on the server (#149): ``LayerScene``, the clipped differ and the pump's ``G`` for a layer."""
from __future__ import annotations

import json
import struct
import zlib

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.camfakes import card, gradient  # noqa: E402
from ttywall.render.gfx.layer import LayerScene  # noqa: E402
from ttywall.render.gfx.truecolour import TrueColourEncoder, clip_rects, to_native  # noqa: E402
from ttywall.transport import wire  # noqa: E402
from ttywall.transport.displayws import _clean_gfx, _clean_status  # noqa: E402
from ttywall.transport.gfxpump import GfxPump  # noqa: E402

W, H = 256, 160
BOXES = [(16, 16, 96, 64), (136, 16, 96, 64)]
CELL = (8, 16)


class Widget:
    def __init__(self, img=None, boom=False):
        self.img, self.boom, self.calls = img, boom, 0

    def render_pixels(self, view, env, w, h, now):
        self.calls += 1
        if self.boom:
            raise RuntimeError("secret detail")
        return self.img.resize((w, h))


def test_scene_draws_changed_tokens_only_and_returns_the_same_object_when_quiet():
    a, b = Widget(card(96, 64)), Widget(gradient(96, 64))
    sc = LayerScene(W, H, boxes=BOXES)
    sc.set([(a, None, None, "t1"), (b, None, None, "u1")])
    p1 = sc.render(0.0)
    assert sc.render(1.0) is p1 and (a.calls, b.calls) == (1, 1)       # the same token: nothing drawn, same object
    sc.set([(a, None, None, "t2"), (b, None, None, "u1")])
    p2 = sc.render(2.0)
    assert p2 is not p1 and (a.calls, b.calls) == (2, 1)
    assert p2.size == (W, H) and p2.getpixel((0, 0)) == (0, 0, 0)       # black outside the boxes
    assert p2.crop((16, 16, 112, 80)).tobytes() == a.img.resize((96, 64)).tobytes()
    assert p1.crop((16, 16, 112, 80)).tobytes() == a.img.resize((96, 64)).tobytes()   # an earlier picture is unchanged


def test_a_widget_that_raises_gives_a_red_tile_not_a_dead_scene(caplog):
    sc = LayerScene(W, H, boxes=BOXES)
    sc.set([(Widget(boom=True), None, None, 1), None])
    img = sc.render(0.0)
    assert img.getpixel((20, 20)) == (40, 10, 10)
    assert "secret detail" not in img.tobytes().decode("latin-1")


def test_wrong_size_pictures_are_scaled_and_mismatched_item_lists_ignored():
    sc = LayerScene(W, H, boxes=BOXES)

    class Odd:
        def render_pixels(self, view, env, w, h, now):
            return Image.new("L", (3, 3), 200)

    sc.set([(Odd(), None, None, 1), None, None])      # three items for two boxes: ignored
    img = sc.render(0.0)
    assert img.getpixel((20, 20)) == (0, 0, 0)
    sc.set([(Odd(), None, None, 1), None])
    assert sc.render(1.0).getpixel((20, 20)) == (200, 200, 200)


def test_clip_rects_gives_one_piece_per_box():
    assert clip_rects([(0, 0, 256, 160)], BOXES) == [(16, 16, 96, 64), (136, 16, 96, 64)]
    assert clip_rects([(100, 0, 40, 160)], BOXES) == [(100, 16, 12, 64), (136, 16, 4, 64)]
    assert clip_rects([(0, 100, 256, 20)], BOXES) == []


def test_encoder_with_clip_sends_only_inside_the_boxes():
    enc = TrueColourEncoder("rgb565", 0, clip=BOXES)
    img = Image.new("RGB", (W, H), (0, 0, 0))
    msgs = enc.key(img)
    rects = [struct.unpack_from("<HHHH", msgs[0], 8 + 8 * i) for i in range(struct.unpack_from("<H", msgs[0], 6)[0])]
    assert sorted(rects) == sorted(BOXES)
    img2 = img.copy()
    img2.paste((255, 255, 255), (100, 20, 150, 40))         # crosses the gap between the boxes
    msgs = enc.delta(img2)
    n = struct.unpack_from("<H", msgs[0], 6)[0]
    rects = [struct.unpack_from("<HHHH", msgs[0], 8 + 8 * i) for i in range(n)]
    assert rects and all(any(x >= bx and y >= by and x + w <= bx + bw and y + h <= by + bh
                             for bx, by, bw, bh in BOXES) for x, y, w, h in rects)
    assert enc.delta(img2) == []


class Viewer:
    screen_on = True


class Session:
    def __init__(self, layer=True, cell=(8, 16)):
        self.gfx = {"w": W, "h": H, "bpp": 16, "fmt": "rgb565", "scale": [1, 2], "fps": 20,
                    "enc": ["idx8z", "rgb565z"]}
        if layer:
            self.gfx["layer"], self.gfx["cell"] = True, list(cell)
        self.viewer, self.dead, self.queued = Viewer(), False, 0
        self.frames: list[tuple[str, bytes]] = []

    def send_frame(self, t, payload, check=True):
        wire.encode_frame(t, payload)
        self.frames.append((t, payload))

    def kinds(self):
        return "".join(t for t, _ in self.frames)


def layer_pump(sess=None, **kw):
    sess = sess or Session()
    widgets = [Widget(card(96, 64)), Widget(gradient(96, 64))]
    scenes = []

    def make(w, h, fmt):
        sc = LayerScene(w, h, fmt=fmt, boxes=BOXES)
        sc.set([(widgets[0], None, None, "a"), (widgets[1], None, None, "b")])
        scenes.append(sc)
        return sc

    return sess, GfxPump(sess, make, layer=BOXES, cell=CELL, **kw), widgets, scenes


async def test_g_for_a_layer_goes_out_at_start_and_once():
    s, p, _w, _sc = layer_pump()
    p.start()
    assert s.kinds() == "G"                                        # before anything else of the render pass
    g = json.loads(s.frames[0][1])
    assert g == {"on": True, "layer": True, "w": W, "h": H, "scale": 1, "enc": "rgb565z", "cell": [8, 16],
                 "boxes": [list(b) for b in BOXES]}
    p._task.cancel()
    await p.tick()
    assert s.kinds() == "GP"                                       # the first tick does not repeat the G
    seq, flags, enc, n = struct.unpack_from("<IBBH", s.frames[1][1])
    assert flags == 3 and enc == 2 and n == 2
    p.ack(seq, 3)
    p.request_key()                                                 # R from the client: G again, then a key picture
    await p.tick()
    assert s.kinds() == "GPGP"


async def test_key_picture_pixels_are_the_boxes():
    s, p, widgets, _sc = layer_pump()
    p.start()
    p._task.cancel()
    await p.tick()
    payload = s.frames[1][1]
    n = struct.unpack_from("<H", payload, 6)[0]
    head = 8 + 8 * n
    raw = zlib.decompress(payload[head:])
    want = b"".join(to_native(w.img.resize((96, 64)), "rgb565") for w in widgets)
    assert raw == want


async def test_quiet_layer_sends_nothing_and_a_new_token_sends_only_that_box():
    s, p, widgets, scenes = layer_pump(tolerance=0)
    p.start()
    p._task.cancel()
    await p.tick()
    p.ack(1, 1)
    n = len(s.frames)
    assert await p.tick() is False and len(s.frames) == n
    widgets[1].img = card(96, 64, "new")
    scenes[0].set([(widgets[0], None, None, "a"), (widgets[1], None, None, "b2")])
    assert await p.tick() is True
    _seq, flags, _enc, nr = struct.unpack_from("<IBBH", s.frames[-1][1])
    rects = [struct.unpack_from("<HHHH", s.frames[-1][1], 8 + 8 * i) for i in range(nr)]
    assert flags == 1 and rects and all(x >= 136 for x, *_ in rects)


def test_a_layer_needs_the_capability_scale_one_and_a_cell():
    with pytest.raises(ValueError):
        layer_pump(Session(layer=False))
    sess = Session()
    with pytest.raises(ValueError):
        GfxPump(sess, lambda w, h, f: LayerScene(w, h, boxes=BOXES), layer=BOXES, cell=CELL, scale=2)
    with pytest.raises(ValueError):
        GfxPump(sess, lambda w, h, f: LayerScene(w, h, boxes=BOXES), layer=BOXES)


def test_hello_and_status_cell_are_validated():
    base = {"w": 1920, "h": 1080, "bpp": 16, "fmt": "rgb565", "scale": [1], "enc": ["idx8z", "rgb565z"]}
    ok = _clean_gfx({**base, "cell": [8, 16], "layer": 1})
    assert ok["layer"] is True and ok["cell"] == [8, 16]
    for bad in ({"cell": [8, 16]}, {"cell": [8, 16], "layer": 0}, {"cell": [2, 16], "layer": 1},
                {"cell": [8], "layer": 1}, {"cell": "8x16", "layer": 1}, {"cell": [8.5, 16], "layer": 1},
                {"cell": [True, 16], "layer": 1}):
        assert "layer" not in _clean_gfx({**base, **bad}) and "cell" not in _clean_gfx({**base, **bad})
    no_tc = {**base, "enc": ["idx8z"], "cell": [8, 16], "layer": 1}      # a layer needs a true-colour encoding
    assert "layer" not in _clean_gfx(no_tc)
    assert _clean_status({"cell": [8, 16]})["cell"] == [8, 16]
    assert "cell" not in _clean_status({"cell": [999, 16]})


# ---- animation (#562, PixelBox.pixel_motion) ---------------------------------------------------------------------

class Mover:
    """A tiny pixel box: a bar at x = f(now) while it wants ``fps`` frames, otherwise its still frame (x = 0)."""

    def __init__(self, fps=4.0):
        self.fps, self.calls = fps, 0

    def pixel_motion(self, view, env, now):
        return self.fps

    def render_pixels(self, view, env, w, h, now):
        self.calls += 1
        im = Image.new("RGB", (w, h), (10, 10, 10))
        x = int(now * 10) % (w - 8) if self.fps else 0
        im.paste((250, 250, 250), (x, 0, x + 8, h))
        return im


def _mover_scene(widget):
    sc = LayerScene(W, H, boxes=BOXES[:1])
    sc.set([(widget, None, None, "tok")])
    return sc


def test_a_moving_box_is_redrawn_at_its_own_rate_and_a_still_scene_costs_nothing():
    w = Mover(4.0)
    sc = _mover_scene(w)
    p0 = sc.render(0.0)
    assert sc.render(0.1) is p0 and w.calls == 1                      # not due: the same object
    p1 = sc.render(0.3)                                                # 4 fps: due after 0.25 s
    assert p1 is not p0 and w.calls == 2 and p1.tobytes() != p0.tobytes()
    sc.render(0.4)
    assert w.calls == 2
    w2 = Widget(card(96, 64))                                          # no pixel_motion: never redrawn for time
    sc2 = _mover_scene(w2)
    a = sc2.render(0.0)
    assert sc2.render(50.0) is a and w2.calls == 1


def test_motion_never_runs_faster_than_the_pump_and_only_moving_boxes_are_redrawn():
    w, still = Mover(100.0), Widget(card(96, 64))
    sc = LayerScene(W, H, boxes=BOXES)
    sc.set([(w, None, None, "m"), (still, None, None, "s")])
    sc.max_fps = 5.0
    sc.render(0.0)
    sc.render(0.1)
    assert w.calls == 1
    sc.render(0.25)
    assert (w.calls, still.calls) == (2, 1)


def test_motion_off_and_the_pumps_scale_stop_it_with_one_last_still_frame():
    w = Mover(4.0)
    sc = _mover_scene(w)
    sc.render(0.0)
    sc.render(0.3)
    assert w.calls == 2
    sc.set_motion(False)
    w.fps = 0.0                                                         # the widget reports its resting state
    still = sc.render(0.6)
    assert w.calls == 3                                                 # the still frame, once
    assert sc.render(5.0) is still and w.calls == 3
    sc2 = _mover_scene(Mover(4.0))
    sc2.set_motion_scale(0.5)
    assert sc2._want(0, sc2._items[0], 0.0) == 2.0                         # half the frame rate
    sc2.set_motion_scale(0.0)
    assert sc2._want(0, sc2._items[0], 0.0) == 0.0


def test_a_broken_pixel_motion_means_no_motion():
    class Bad(Mover):
        def pixel_motion(self, view, env, now):
            raise RuntimeError("x")

    w = Bad()
    sc = _mover_scene(w)
    a = sc.render(0.0)
    assert sc.render(9.0) is a and not sc.wants_motion


def test_a_broken_hook_or_picture_is_logged_once_per_state_not_per_frame(caplog):
    class Bad(Mover):
        n = 0

        def pixel_motion(self, view, env, now):
            Bad.n += 1
            raise RuntimeError("x")

    sc = _mover_scene(Bad())
    with caplog.at_level("ERROR", logger="ttywall.gfx"):
        for k in range(20):
            sc.render(k * 0.5)
    assert Bad.n == 1 and caplog.text.count("pixel_motion of Bad failed") == 1
    sc.set([(sc._items[0][0], None, None, "tok2")])                    # a new state: it may try again
    sc.render(11.0)
    assert Bad.n == 2

    class BadPicture(Mover):
        def render_pixels(self, view, env, w, h, now):
            if now > 0:
                raise RuntimeError("y")
            return super().render_pixels(view, env, w, h, now)

    caplog.clear()
    sc = _mover_scene(BadPicture(4.0))
    with caplog.at_level("ERROR", logger="ttywall.gfx"):
        sc.render(0.0)
        for k in range(1, 20):
            sc.render(k * 0.5)
    assert caplog.text.count("pixel box BadPicture failed") == 1     # one red tile, then still until the state changes
    assert not sc.animating


def test_moving_frames_send_only_changed_tiles():
    sc = _mover_scene(Mover(4.0))
    enc = TrueColourEncoder("rgb565", 8, clip=BOXES[:1])
    enc.key(sc.render(0.0))
    msgs = enc.delta(sc.render(0.3))
    seq, flags, e, n = struct.unpack_from("<IBBH", msgs[0])
    assert n >= 1
    boxx, boxy, boxw, boxh = BOXES[0]
    for i in range(n):
        x, y, rw, rh = struct.unpack_from("<HHHH", msgs[0], 8 + 8 * i)
        assert boxx <= x and x + rw <= boxx + boxw and boxy <= y and y + rh <= boxy + boxh
        assert rw * rh < boxw * boxh                                    # a bar moved: not the whole box


async def test_close_colours_are_sent_in_drawn_boxes_but_not_as_camera_noise():
    """#774: a change below the tolerance stayed on the display for good."""
    for noise, sent in ((False, True), (True, False)):
        s, p, widgets, scenes = layer_pump()
        widgets[0].pixel_noise = noise
        widgets[0].img = Image.new("RGB", (96, 64), (16, 24, 30))
        p.start()
        p._task.cancel()
        await p.tick()
        p.ack(struct.unpack_from("<I", s.frames[-1][1])[0], 1)
        n = len(s.frames)
        widgets[0].img = Image.new("RGB", (96, 64), (10, 18, 24))
        scenes[0].set([(widgets[0], None, None, "a2"), (widgets[1], None, None, "b")])
        await p.tick()
        assert (len(s.frames) > n) is sent, noise
