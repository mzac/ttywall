"""Screensavers drawn on the client (#793): a file-backed framebuffer and a fake VT; fixed seeds and times."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from tests.client.gfxfake import make_display, make_fb

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "client_savers"
PALETTE = ["000000", "cc0000", "4e9a06", "c4a000", "3465a4", "75507b", "06989a", "d3d7cf",
           "555753", "ef2929", "8ae234", "fce94f", "729fcf", "ad7fa8", "34e2e2", "eeeeec"]
STYLES = ("starfield", "wireframe", "rain", "bounce", "clock", "fireworks", "snow",
          "life", "pipes", "maze", "aquarium", "flyby", "boids", "polylines", "ant", "sort", "fire", "plasma")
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
    incremental = path.read_bytes()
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
    incremental = path.read_bytes()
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
    ups, most = len(tt._GEAR_ART) - 1, 0
    for _ in range(3000):
        saver.saver.shapes(0.5)
        most = max(most, sum(o[2] == ups for o in saver.saver.objects))
    assert most == 1


@pytest.mark.parametrize("style", STYLES)
def test_nothing_is_left_behind_over_many_rounds(tt, tmp_path, style):
    """Five minutes of animation: boards are wiped and started again, charts are shuffled, things come and go."""
    saver, fb, path, _ = run(tt, tmp_path, style, frames=600, dt=0.5, w=96, h=64, speed="fast")
    incremental = path.read_bytes()
    saver.invalidate()
    saver.frame()
    assert path.read_bytes() == incremental
