"""Screensavers drawn on the client (#793): a file-backed framebuffer and a fake VT; fixed seeds and times."""
from __future__ import annotations

import asyncio
import json
import math
import os
from pathlib import Path

import pytest

from tests.client.gfxfake import make_display, make_fb

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "client_savers"
PALETTE = ["000000", "cc0000", "4e9a06", "c4a000", "3465a4", "75507b", "06989a", "d3d7cf",
           "555753", "ef2929", "8ae234", "fce94f", "729fcf", "ad7fa8", "34e2e2", "eeeeec"]
STYLES = ("starfield", "wireframe", "rain", "bounce", "clock", "fireworks", "snow",
          "life", "pipes", "maze", "aquarium", "flyby", "boids", "polylines", "ant", "sort", "fire", "plasma", "scribe", "orb")
T0 = 1766400000.0      # 2025-12-22 10:40:00 UTC
W, H = 192, 108


def message(style="starfield", **kw):
    return {"style": style, "seed": 7, "speed": "normal", "fps": 30, "t": T0, "tz": 0, "clock": "24h",
            "since": T0 - 3600, "crit": 0, "other": 0, "colours": PALETTE, **kw}


def run(tt, tmp_path, style, frames=40, dt=0.1, w=W, h=H, kind="rgb565", rotate=0, **kw):
    fb, path = make_fb(tt, tmp_path, w, h, kind, pad=12)
    now = [100.0]
    saver = tt.LocalSaver(tt.SaverCanvas(fb, rotate), tt.parse_saver(message(style, **kw)), clock=lambda: now[0])
    for _ in range(frames):
        now[0] += dt
        saver.frame()
    return saver, fb, path, now


def settled(saver, path) -> bytes:
    """The screen after what was being prepared (spread over frames) is done; no time passes."""
    for _ in range(200):
        saver.frame()
        if not saver.saver.prep.jobs:
            break
    saver.frame()
    assert not saver.saver.prep.jobs
    return path.read_bytes()


def pixels(fb, path) -> list[list[bytes]]:
    data = path.read_bytes()
    return [[data[y * fb.stride + x * fb.Bpp:y * fb.stride + (x + 1) * fb.Bpp] for x in range(fb.w)]
            for y in range(fb.h)]


def art(fb, path) -> str:
    """The rgb565 frame as text at half size: the brightest of each 2x2 block, dark to light."""
    def luma(p):
        v = int.from_bytes(p, "little")
        return 0.3 * (v >> 11) * 8 + 0.59 * ((v >> 5) & 63) * 4 + 0.11 * (v & 31) * 8
    px = pixels(fb, path)
    ramp = " .:-=+*#%@"
    return "".join("".join(ramp[min(9, int(max(luma(px[y + j][x + i]) for i in (0, 1) for j in (0, 1)) * 10 / 256))]
                           for x in range(0, fb.w, 2)).rstrip() + "\n" for y in range(0, fb.h, 2))


@pytest.mark.parametrize("style", STYLES)
def test_golden_frame(tt, tmp_path, style):
    _, fb, path, _ = run(tt, tmp_path, style)
    got, golden = art(fb, path), GOLDEN / f"{style}.txt"
    if os.environ.get("UPDATE_GOLDEN"):
        golden.write_text(got)
    assert got == golden.read_text()


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("kind,rotate", [("rgb565", 0), ("xrgb8888", 1), ("rgb565", 2), ("xrgb8888", 3)])
def test_nothing_is_left_behind(tt, tmp_path, style, kind, rotate):
    """What the frame-by-frame erasing leaves is exactly what a fresh screen would show."""
    saver, fb, path, now = run(tt, tmp_path, style, frames=150, kind=kind, rotate=rotate)
    incremental = settled(saver, path)
    saver.invalidate()
    saver.frame()           # no time has passed: the same state on a cleared screen
    assert path.read_bytes() == incremental
    assert fb.stride == W * fb.Bpp + 12
    assert all(incremental[y * fb.stride + W * fb.Bpp:(y + 1) * fb.stride] == bytes([0x5A]) * 12 for y in range(H))


@pytest.mark.parametrize("rotate", [1, 2, 3])
@pytest.mark.parametrize("style", ["rain", "clock", "starfield"])
def test_a_rotated_console_gets_the_upright_picture_turned(tt, tmp_path, style, rotate):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _, fb, path, _ = run(tt, tmp_path / "a", style)
    size = (H, W) if rotate in (1, 3) else (W, H)
    _, fb2, path2, _ = run(tt, tmp_path / "b", style, w=size[0], h=size[1], rotate=rotate)
    upright = pixels(fb, path)
    for _ in range(rotate):     # one quarter turn clockwise
        upright = [list(row) for row in zip(*upright[::-1])]
    assert pixels(fb2, path2) == upright


@pytest.mark.parametrize("w,h", [(17, 16), (64, 40), (800, 480), (3840, 2160)])
def test_any_resolution(tt, tmp_path, w, h):
    for style in STYLES:
        run(tt, tmp_path, style, frames=5, w=w, h=h, crit=100000, other=100000, clock="12h")


def test_time_not_frames_drives_the_movement(tt, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a, *_ = run(tt, tmp_path / "a", "wireframe", frames=60 + 1, dt=1 / 30)
    b, *_ = run(tt, tmp_path / "b", "wireframe", frames=10 + 1, dt=0.2)
    assert a.saver.t == pytest.approx(b.saver.t)
    fast, *_ = run(tt, tmp_path / "a", "wireframe", frames=10 + 1, dt=0.2, speed="fast")
    slow, *_ = run(tt, tmp_path / "b", "wireframe", frames=10 + 1, dt=0.2, speed="slow")
    assert fast.saver.t - slow.saver.t == pytest.approx(2.0 * (2.0 - 0.5) * fast.saver.PACE)


def test_status_line_text_and_band(tt, tmp_path):
    saver, fb, path, now = run(tt, tmp_path, "bounce", frames=1)
    assert saver.status_text(T0) == "10:40  ALL CLEAR SINCE 09:40"
    saver.update(tt.parse_saver(message("bounce", crit=1, other=2, tz=3600, clock="12h")))
    assert saver.status_text(T0) == "11:40 AM  1 CRITICAL, 2 OTHER OPEN"
    saver.update(tt.parse_saver(message("bounce", other=1)))
    assert saver.status_text(T0) == "10:40  1 PROBLEM OPEN"
    saver.frame()
    top = saver.line.rect
    now[0] += 600                  # ten minutes: the other band, and shifted
    saver.frame()
    assert top[1] < saver.band and saver.line.rect[1] >= H - saver.band and saver.line.rect[0] != top[0]
    data = path.read_bytes()
    assert not any(data[:saver.band * fb.stride].replace(b"\x5a" * 12, b""))     # nothing left where it was


@pytest.mark.parametrize("change", [
    {"style": "x-own"}, {"style": "../x"}, {"style": None}, {"speed": "warp"}, {"speed": []}, {"clock": "25h"},
    {"seed": "1"}, {"seed": True}, {"fps": float("nan")}, {"t": float("inf")}, {"t": None}, {"tz": "0"},
    {"crit": None}, {"colours": PALETTE[:15]}, {"colours": ["zzzzzz"] * 16}, {"colours": "000000"},
    {"colours": [0] * 16}])
def test_wrong_values_are_refused(tt, change):
    with pytest.raises(ValueError):
        tt.parse_saver(message(**change))


def test_hostile_numbers_are_limited(tt):
    p = tt.parse_saver(message(fps=10 ** 9, seed=-5, crit=10 ** 30, other=-1, tz=10 ** 9, t=-1, extra="x"))
    assert (p["fps"], p["seed"], p["crit"], p["other"], p["tz"], p["t"]) == (60, 0, 100000, 0, 86400, 0.0)
    for bad in (None, 3, [], "starfield"):
        with pytest.raises(ValueError):
            tt.parse_saver(bad)


# ---- inside the client ------------------------------------------------------------------------------------------


class FakeTty:
    owned, path, in_fd = True, "/dev/tty1", None

    def size(self):
        return 80, 25

    def set_screen(self, on):
        return "fake"

    def flow_on(self):
        pass

    async def write(self, data):
        pass


def client(tt, tmp_path, **kw):
    gfx, vt, path, active = make_display(tt, tmp_path, W, H)
    gfx.rotate_path = str(tmp_path / "no-rotation")
    c = tt.Client(tt.Settings(server="https://ttywall.example.com:8443", state_dir=str(tmp_path / "s"), **kw), FakeTty())
    c.gfx = gfx
    return c, gfx, vt, path, active


def black(path) -> bool:
    return not any(path.read_bytes())


async def settle(n=0.15):
    await asyncio.sleep(n)


async def saver_on(c, **kw):
    await c.handle_control(json.dumps({"saver": message(**kw)}).encode())
    await settle()


async def test_runs_and_ends_leaving_the_console_in_text(tt, tmp_path):
    c, gfx, vt, path, _ = client(tt, tmp_path)
    assert "saver" in json.loads(c.hello()[1:])["caps"] and json.loads(c.hello()[1:])["savers"] == list(STYLES)
    await saver_on(c)
    assert vt.mode == "graphics" and gfx.busy and not black(path)
    gfx.on_g(b'{"on": false}')                  # the picture that ran before ends: the saver keeps the screen
    assert vt.mode == "graphics"
    frame = path.read_bytes()
    await settle()
    assert path.read_bytes() != frame           # it animates
    await c.handle_control(b'{"saver": null}')
    assert vt.mode == "text" and black(path) and c.saver is None and not gfx.busy
    await settle()
    assert black(path)


async def test_other_vt_screen_off_identify_and_close(tt, tmp_path):
    c, gfx, vt, path, active = client(tt, tmp_path)
    await saver_on(c)
    active.write_text("tty2\n")
    c._vt_release()
    assert vt.mode == "text" and black(path)
    await settle()
    assert vt.mode == "text" and black(path)    # nothing is drawn while another VT shows
    active.write_text("tty1\n")
    await settle()
    assert vt.mode == "graphics" and not black(path)

    gfx.hold = True                             # identify, a font change
    c.leave_graphics()
    await settle()
    assert vt.mode == "text" and black(path)
    gfx.hold = False
    await settle()
    assert vt.mode == "graphics"

    await c.handle_control(b'{"screen": "off"}')
    assert vt.mode == "text" and c.saver is None and black(path)
    await saver_on(c)                           # a screen that is off draws nothing
    assert c.saver is None
    await c.handle_control(b'{"screen": "on"}')
    await saver_on(c)
    c.close_graphics()                          # SIGTERM, atexit
    assert vt.mode == "text" and c.saver is None


async def test_picture_replaces_the_saver(tt, tmp_path):
    c, gfx, vt, path, _ = client(tt, tmp_path)
    await saver_on(c)
    await c._on_graphics(b"G", json.dumps({"on": True, "w": W, "h": H, "enc": "rgb565z"}).encode())
    assert c.saver is None and gfx.on and vt.mode == "text"


async def test_a_bad_order_or_a_crash_reports_and_restores(tt, tmp_path):
    c, gfx, vt, path, _ = client(tt, tmp_path)
    await saver_on(c)
    await saver_on(c, style="x-own")
    assert c.saver is None and vt.mode == "text" and black(path)
    assert c.status()["saver_error"] == "saver: unknown style"
    await saver_on(c)
    assert c.saver is not None and "saver_error" not in c.status()
    c.saver.frame = lambda: 1 / 0
    await settle()
    assert c.saver is None and vt.mode == "text" and "division" in c.status()["saver_error"]


async def test_slow_frames_lower_the_rate_and_the_loop_stays_responsive(tt, tmp_path):
    import time

    c, gfx, vt, path, _ = client(tt, tmp_path)
    await saver_on(c, fps=60)
    count = [0]

    def slow():
        count[0] += 1
        time.sleep(0.05)        # a device that needs 50 ms a frame
    c.saver.frame = slow
    worst, t0 = 0.0, time.monotonic()
    while time.monotonic() - t0 < 1.0:
        a = time.monotonic()
        await asyncio.sleep(0.01)
        worst = max(worst, time.monotonic() - a)
    c.saver_stop()
    assert 4 <= count[0] <= 11          # at most half of the second is spent drawing
    assert worst < 0.2                  # other work waits for one frame at most


def test_no_capability_without_graphics(tt, tmp_path):
    c = tt.Client(tt.Settings(server="https://ttywall.example.com:8443", state_dir=str(tmp_path)), FakeTty())
    hello = json.loads(c.hello()[1:])
    assert "saver" not in hello["caps"] and "savers" not in hello
    c.saver_start(message())
    assert c.saver is None


def test_wireframe_shows_only_finished_lines(tt, tmp_path):
    """Seen on a Raspberry Pi: gaps in the lines. No byte of the screen is written twice in one frame."""
    class Screen(bytearray):
        def __setitem__(self, key, value):
            for i in range(*key.indices(len(self))):
                writes[i] = writes.get(i, 0) + 1
            super().__setitem__(key, value)

    saver, fb, _, now = run(tt, tmp_path, "wireframe")
    fb.mm = Screen(fb.mm)
    for _ in range(20):
        writes: dict[int, int] = {}
        now[0] += 0.033
        saver.frame()
        assert writes and max(writes.values()) == 1


@pytest.mark.parametrize("style", STYLES)
def test_the_red_palette_draws_only_red(tt, tmp_path, style):
    """#799: the client draws with nothing but the 16 colours it was sent, so the night look holds for its savers."""
    from ttywall.render.themes import BUILTIN

    _, fb, path, _ = run(tt, tmp_path, style, colours=list(BUILTIN["red"].palette), crit=1, other=1)
    seen = {int.from_bytes(p, "little") for row in pixels(fb, path) for p in row}
    assert max(seen) > 0 and not any(v & 0x07FF for v in seen)          # rgb565: no green, no blue


def test_wireframe_solids_come_as_wire_frames_then_filled(tt, tmp_path):
    saver, fb, path, now = run(tt, tmp_path, "wireframe", frames=1, w=640, h=360)

    def lit():
        return sum(any(p) for row in pixels(fb, path) for p in row)

    share = []
    for turns in (0, 3, 6):
        saver.saver.turns = turns
        now[0] += 0.1
        saver.frame()
        share.append(lit())
    assert share[1] > 4 * share[0] and share[1] > 4 * share[2]
    assert [len(tt._faces(*s)) for s in tt._solids()] == [20, 6, 8]
    saver.saver.turns = 3       # filled: erasing leaves nothing behind either
    for _ in range(100):
        now[0] += 0.1
        saver.frame()
    incremental = settled(saver, path)
    saver.invalidate()
    saver.frame()
    assert path.read_bytes() == incremental


@pytest.mark.parametrize("w,h,rotate", [(1366, 768, 0), (1366, 768, 1), (1366, 768, 2), (1366, 768, 3)])
def test_scaled_savers_fill_their_area_at_a_size_that_does_not_divide(tt, tmp_path, w, h, rotate):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    size = (h, w) if rotate in (1, 3) else (w, h)
    saver, fb, path, _ = run(tt, tmp_path / "a", "plasma", frames=3, w=w, h=h)
    _, fb2, path2, _ = run(tt, tmp_path / "b", "plasma", frames=3, w=size[0], h=size[1], rotate=rotate)
    upright = pixels(fb, path)
    assert all(any(p) for row in upright[saver.band:h - saver.band] for p in row)
    for _ in range(rotate):
        upright = [list(row) for row in zip(*upright[::-1])]
    assert pixels(fb2, path2) == upright


def test_flyby_has_one_ups_at_a_time(tt, tmp_path):
    saver, *_ = run(tt, tmp_path, "flyby", w=1920, h=1080)
    ups, most = len(tt._GEAR_BOX) - 1, 0
    for _ in range(3000):
        saver.saver.move(0.5)
        most = max(most, sum(o[2] == ups for o in saver.saver.objects))
    assert most == 1


@pytest.mark.parametrize("style", STYLES)
def test_nothing_is_left_behind_over_many_rounds(tt, tmp_path, style):
    """Five minutes of animation: boards are wiped and started again, charts are shuffled, things come and go."""
    saver, fb, path, _ = run(tt, tmp_path, style, frames=600, dt=0.5, w=96, h=64, speed="fast")
    incremental = settled(saver, path)
    saver.invalidate()
    saver.frame()
    assert path.read_bytes() == incremental


# ---- smooth drawing (#879) ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("style", ["aquarium", "flyby", "boids", "rain", "bounce", "clock"])
def test_preparation_is_spread_over_frames(tt, tmp_path, style, monkeypatch):
    """No frame makes everything at once: each takes a slice of what yields its cost, and it gets done."""
    spent = []
    real = tt._Prep.run

    def counted(prep):
        total = [0]
        for key, job in list(prep.jobs.items()):
            def counting(job=job, total=total):
                while True:
                    try:
                        cost = next(job)
                    except StopIteration as done:
                        return done.value
                    total[0] += cost
                    yield cost
            if not job.__name__ == "counting":
                prep.jobs[key] = counting()
        real(prep)
        spent.append(total[0])

    monkeypatch.setattr(tt._Prep, "run", counted)
    saver, *_ = run(tt, tmp_path, style, frames=1, w=1920, h=1080)
    assert saver.saver.prep.jobs                       # the first frame has not made it all
    now = saver._clock()
    for i in range(400):
        saver._clock = lambda i=i: now + (i + 1) / 30
        saver.frame()
        if not saver.saver.prep.jobs:
            break
    assert not saver.saver.prep.jobs or style == "flyby"      # flyby asks for more as things arrive
    assert 0 < max(spent) <= 2 * tt._Prep.BUDGET


def test_prepared_pictures_are_bounded(tt):
    prep = tt._Prep(100)
    for i in range(10):
        prep.put(i, f"p{i}", 30)
        assert prep.size <= 100
    assert prep.get(0) is None and prep.get(9) == "p9"
    prep.get(7)                        # used again: kept longer than what was used before it
    prep.put("new", "n", 30)
    assert prep.get(7) == "p7" and prep.get(8) is None


def test_the_way_through_the_maze_has_no_gaps(tt, tmp_path):
    saver, fb, path, now = run(tt, tmp_path, "maze", frames=1, w=640, h=360)
    maze = saver.saver
    for _ in range(5000):
        maze.draw(maze.PERIOD)
        if maze.way and len(maze.solved) == len(maze.way):
            break
    px, gold = pixels(fb, path), saver.cv.colour(saver.p["colours"][11])
    c = maze.c
    for (ax, ay), (bx, by) in zip(maze.way, maze.way[1:]):
        x = maze.x0 + (ax + bx) * c // 2 + c // 2
        y = maze.y0 + (ay + by) * c // 2 + c // 2
        # the two pixels at the border of the two cells, on the middle of the line
        assert px[y][x] == gold and px[y - (by - ay)][x - (bx - ax)] == gold, ((ax, ay), (bx, by))


@pytest.mark.parametrize("size", [6, 30, 48])
def test_the_lettering_has_straight_edges(tt, size):
    """The bar of a T: the same coverage all along its edge (no scallops where a disc lies on a bar)."""
    _w, _h, rows = tt._now(tt._Kit.letters(type("K", (), {"glyphs": {}})(), "T", size))
    for y in range(size):
        edge = rows[y][size:2 * size - 1] + rows[y][3 * size + 1:4 * size]      # beside the stem
        assert max(edge) - min(edge) <= 1, (y, list(edge))


@pytest.mark.parametrize("kind", ["rgb565", "xrgb8888"])
@pytest.mark.parametrize("style", STYLES)
def test_a_framebuffer_offset_stays_untouched_outside(tt, tmp_path, style, kind):
    fb, path = make_fb(tt, tmp_path, W, H, kind)
    B, stride = fb.Bpp, fb.stride + 6 * fb.Bpp
    path.write_bytes(bytes(stride * (H + 5)))
    geometry = {"name": "t", "w": W, "h": H, "vh": H + 5, "xoff": 4, "yoff": 3, "bpp": fb.bpp, "stride": stride,
                "rgb": fb.rgb}
    fb = tt.Fb(str(path), geometry)
    now = [100.0]
    saver = tt.LocalSaver(tt.SaverCanvas(fb), tt.parse_saver(message(style)), clock=lambda: now[0])
    for _ in range(60):
        now[0] += 0.1
        saver.frame()
    incremental = settled(saver, path)
    saver.invalidate()
    saver.frame()
    assert path.read_bytes() == incremental
    for y in range(H + 5):
        row = incremental[y * stride:(y + 1) * stride]
        if 3 <= y < H + 3:
            row = row[:4 * B] + row[(4 + W) * B:]
        assert not any(row), y


@pytest.mark.parametrize("rotate", [0, 1])
def test_a_filled_solid_has_no_dark_seams_beside_its_edges(tt, tmp_path, rotate):
    """A solid is convex: along a row nothing is black between its two sides. An edge smoothed over black on top of
    the filled sides would be."""
    saver, fb, path, now = run(tt, tmp_path, "wireframe", frames=1, w=640, h=360, rotate=rotate)
    saver.saver.turns = 3       # filled
    holed = total = 0
    for _ in range(60):
        now[0] += 0.4
        saver.frame()
        rows = pixels(fb, path)
        if rotate:
            rows = [list(column) for column in zip(*rows)]      # along the framebuffer's columns: the upright rows
        for row in rows[20:-20]:       # without the status line
            lit = [x for x, p in enumerate(row) if any(p)]
            total += bool(lit)
            holed += bool(lit) and len(lit) != lit[-1] - lit[0] + 1
    assert total > 5000 and holed < total / 100        # a pixel where two strokes of the outline meet at a corner


@pytest.mark.parametrize("rotate", [0, 1, 2, 3])
def test_a_steep_line_at_the_edge_is_cut_not_left_out(tt, tmp_path, rotate):
    """A line that runs into the left or right edge reaches it: every row of it is there, and none leaves the screen."""
    fb, _path = make_fb(tt, tmp_path, W, H, "rgb565")
    cv = tt.SaverCanvas(fb, rotate)
    lines = tt._Lines(cv, tt._Kit(cv), 0, cv.h)
    tab = lines.shade((255, 255, 255))
    for x0, x1 in ((0, 0), (cv.w - 1, cv.w - 1), (0, 30), (cv.w - 1, cv.w - 31)):
        out: list = []
        lines.line(out, x0, 5, x1, 45, 3.0, tab)
        assert out
        if rotate in (0, 2):        # turned sideways it lies flat: few, long runs
            assert len({a // fb.stride for a, _, _ in out}) == 40
        for a, e, run in out:
            assert 0 <= a < e <= len(fb.mm) and len(run) == e - a
            assert a // fb.stride == (e - 1) // fb.stride


# -- scribe (#889): a network that learns while it runs
def scribe(tt, tmp_path, w=W, h=H, **kw):
    saver, fb, path, now = run(tt, tmp_path, "scribe", frames=1, w=w, h=h, **kw)

    def step(dt=0.1):
        now[0] += dt
        saver.frame()
    return saver.saver, step


def test_scribe_error_falls_during_a_lesson(tt, tmp_path):
    s, step = scribe(tt, tmp_path)
    errors: list = []
    while s.lessons == 1 and s.phase in ("teach", "write"):
        step()
        if s.phase == "write" and s.tries == len(errors) + 1:
            errors.append(s.err)
    assert s.tries >= s.MIN_TRIES
    assert errors[-1] < errors[0] / 4 and s.err < 0.04 ** 2


def test_scribe_ground_is_black_after_a_lesson(tt, tmp_path):
    s, step = scribe(tt, tmp_path, w=480, h=270)
    seen = set()
    while s.lessons == 1:
        step()
        seen.add(s.phase)
    assert {"teach", "write", "flare", "rest", "snap", "fly"} <= seen
    # the next lesson has only just begun: nothing of the light, the sparks or the flight is left
    assert not any(s.ink) and not s.sparks and not s.over and s.flight is None
    fb, left, right = s.cv.fb, s.fx, s.fx + s.fw      # the ground: between the known characters at the edges
    rows = [fb.mm[y * fb.stride + left * fb.Bpp:y * fb.stride + right * fb.Bpp] for y in range(s.top, s.top + s.h)]
    assert s.bs and s.memory and not any(map(any, rows))


def test_scribe_keeps_going_for_half_an_hour(tt, tmp_path):
    s, step = scribe(tt, tmp_path, w=129, h=97, speed="fast")
    phases, dreams = set(), 0
    for _ in range(1800):       # 0.5 s frames at double speed: 30 minutes of the saver's time
        before = s.phase
        step(0.5)
        phases.add(s.phase)
        dreams += s.dream and before != s.phase == "flare"
    assert s.lessons >= 20 and dreams >= 5 and {"line", "shine", "flare"} <= phases
    assert s.KNOWN - 1 <= len(s._live()) <= s.KNOWN and len(s.memory) <= s.KNOWN + 2
    assert all(math.isfinite(v) and abs(v) < 50 for row in s.net.w1 for v in row)


def test_scribe_same_seed_same_picture(tt, tmp_path):
    shots = []
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        *_, path, _ = run(tt, tmp_path / name, "scribe", frames=120, w=320, h=200)
        shots.append(path.read_bytes())
    assert shots[0] == shots[1]


@pytest.mark.parametrize("kind,rotate", [("rgb565", 1), ("xrgb8888", 0)])
def test_scribe_every_phase_redraws_the_same(tt, tmp_path, kind, rotate):
    """What is on the screen at any moment, the flight and the sparks included, is what a cleared screen would get."""
    saver, fb, path, now = run(tt, tmp_path, "scribe", frames=1, w=480, h=270, kind=kind, rotate=rotate)
    s, seen = saver.saver, set()
    while s.lessons < 3 and len(seen) < 6:
        now[0] += 0.1
        saver.frame()
        if s.phase in seen or s.since < 0.2 and s.phase != "snap":
            continue
        seen.add(s.phase)
        for _ in range(100):
            if not s.jobs:
                break
            saver.frame()
        saver.frame()
        incremental = path.read_bytes()
        saver.invalidate()
        saver.frame()
        assert path.read_bytes() == incremental, s.phase
    assert {"flare", "fly"} <= seen


# -- orb (#892): a sphere of units that is a memory
def orb(tt, tmp_path, w=W, h=H, **kw):
    saver, fb, path, now = run(tt, tmp_path, "orb", frames=1, w=w, h=h, **kw)

    def step(dt=1 / 30):
        now[0] += dt
        saver.frame()
    return saver, fb, path, step


def upto(s, step, phase, dt=0.1, limit=400):
    for _ in range(limit):
        if s.phase == phase:
            return
        step(dt)
    raise AssertionError(f"never reached {phase}: {s.phase}")


def ask(s, step, cue):
    """One thought about the pattern after the one it holds, with this cue; returns the verdict."""
    s.MIX, s.NOISY = {"clean": (0.0, 0.0), "mixture": (1.0, 0.0), "damaged": (0.0, 1.0)}[cue]
    s._begin()
    assert s.cue_kind == cue and s.target != s.cur
    upto(s, step, "settle")
    for _ in range(100):
        if s.phase != "settle":
            break
        step(0.1)
    return s.outcome


def test_orb_recalls_a_clean_cue_and_the_verdict_is_the_overlap(tt, tmp_path):
    saver, _, _, step = orb(tt, tmp_path, w=480, h=270)
    s = saver.saver
    for _ in range(4):
        assert ask(s, step, "clean") == "recalled"
        assert s.phase == "insight" and s.m[s.target] >= s.GOOD
        overlap = sum(a * b for a, b in zip(s.s, s.pat[s.target])) / s.N
        assert overlap == pytest.approx(s.m[s.target])


@pytest.mark.parametrize("held,verdict", [("other", "wrong pattern"), ("inverse", "inverted pattern"),
                                          ("noise", "mixture")])
def test_orb_every_miss_is_named_and_a_clean_cue_repairs_it(tt, tmp_path, held, verdict):
    saver, _, _, step = orb(tt, tmp_path, w=480, h=270)
    s = saver.saver
    s.MIX = s.NOISY = 0.0
    s._begin()
    other = next(k for k in range(len(s.pat)) if k not in (s.target, s.cur))
    pattern = {"other": s.pat[other], "inverse": [-v for v in s.pat[s.target]],
               "noise": [s.rng.choice((-1, 1)) for _ in range(s.N)]}[held]
    s.s = list(pattern)
    s._bind_patterns()
    s._judge()
    assert s.outcome == verdict and s.phase == "doubt" and s.wave_at is None
    step()
    assert s.dim == 2           # the sphere dims with its middle
    step(1.0)
    step(1.0)
    assert s.dim == 0           # for a moment
    upto(s, step, "think")      # the same pattern again, this time with a clean cue: it gets there
    assert s.cue_kind == "clean"
    upto(s, step, "insight")
    assert s.outcome == "recalled"


def test_orb_the_inverse_is_a_resting_state(tt, tmp_path):
    saver, _, _, _ = orb(tt, tmp_path, w=480, h=270)
    s = saver.saver
    s.s = [-v for v in s.pat[0]]
    s._bind_patterns()
    assert not any(s._decide(i, 0.05, 0.0) for i in range(s.N))
    assert s.m[0] == pytest.approx(-1.0)


def test_orb_keeps_going_for_half_an_hour(tt, tmp_path):
    saver, *_ = orb(tt, tmp_path, w=129, h=97)
    s = saver.saver
    last, since, stall, seen = None, 0.0, 0.0, set()
    for _ in range(3600):       # the story alone, half a second a step: 30 minutes
        s.t += 0.5
        s._story(0.5)
        s._advance()
        since = 0.0 if s.phase != last else since + 0.5
        last, stall = s.phase, max(stall, since)
        seen.add(s.phase)
        while s.jobs:
            list(s.jobs.pop())
    assert seen == {"calm", "think", "settle", "doubt", "insight", "after"} and stall <= 15
    assert s.recalls >= 40 and s.misses >= 3 and all(math.isfinite(v) for v in s.m + s.a)
    assert len(s.rays) <= s.RAYS and len(s.pending) == len(s.rays)


def test_orb_same_seed_same_picture(tt, tmp_path):
    shots = []
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        *_, path, _ = run(tt, tmp_path / name, "orb", frames=200, w=320, h=200)
        shots.append(path.read_bytes())
    assert shots[0] == shots[1]


def test_orb_is_there_in_the_first_frame_and_its_buffers_are_bounded(tt, tmp_path):
    saver, fb, path, _ = orb(tt, tmp_path, w=1920, h=1080, kind="xrgb8888")
    s = saver.saver
    assert any(path.read_bytes()[fb.stride * 540:fb.stride * 541])
    for _ in range(100):
        if not s.jobs:
            break
        saver.frame()

    def held(rows):
        return sum({id(r[2]): len(r[2]) for r in rows}.values())
    total = (len(s.back) + held(s.ground) + held(s.ground_dim) + sum(held(v) for v in s.glow.values())
             + sum(len(r[2]) for kind in s.spr for spr in kind for r in spr[1] + spr[2]))
    assert total < 9e6


@pytest.mark.parametrize("w,h,kind,rotate,speed", [(129, 97, "rgb565", 1, "fast"), (480, 270, "rgb888", 2, "slow"),
                                                   (480, 270, "xrgb8888", 3, "fast"), (640, 360, "rgb565", 0, "slow")])
def test_orb_every_phase_redraws_the_same(tt, tmp_path, w, h, kind, rotate, speed):
    """What is on the screen at any moment, the rays, the wave, the ring and a miss included, is what a cleared
    screen would get."""
    saver, fb, path, step = orb(tt, tmp_path, w=w, h=h, kind=kind, rotate=rotate, speed=speed)
    s, seen = saver.saver, set()
    s.MIX = 1.0             # the first thought misses
    for i in range(3000):
        step()
        if s.phase == "doubt":
            s.MIX = s.NOISY = 0.0
        key = "ring" if s.ring_old else s.phase
        if key in seen or s.since < 0.1 and key != "ring" or s.jobs:
            continue
        seen.add(key)
        incremental = path.read_bytes()
        saver.invalidate()
        saver.frame()
        assert path.read_bytes() == incremental, key
        if {"think", "doubt", "insight", "ring", "after"} <= seen:
            return
    raise AssertionError(seen)


def test_orb_draws_the_sphere_thirty_times_a_second(tt, tmp_path, monkeypatch):
    drawn = []
    monkeypatch.setattr(tt.OrbSaver, "_blit", lambda self: drawn.append(1))
    for fps, calls, expect in ((30, 30, 30), (60, 60, 30), (10, 10, 10)):
        drawn.clear()
        (tmp_path / str(fps)).mkdir()
        _, _, _, step = orb(tt, tmp_path / str(fps), fps=fps)
        for _ in range(calls):
            step(1 / fps)
        assert len(drawn) - 1 == expect, fps
