"""The display side of graphics pages without a real framebuffer or VT: ``Fb`` on a plain file, ``Vt`` with a fake
ioctl, ``Graphics`` fed with the server's own encoder."""
from __future__ import annotations

import base64
import json
import struct
import zlib

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.client.gfxfake import FakeVt, expect, make_display, make_fb  # noqa: E402
from ttywall.render.gfx import encoder  # noqa: E402

PAL = bytes((i * 7 + c * 31) % 256 for i in range(256) for c in range(3))


def picture(w, h, seed=0):
    return Image.frombytes("L", (w, h), bytes((x * 3 + y * 5 + seed) % 256 for y in range(h) for x in range(w)))


def g_on(w, h, scale=1, pal=PAL):
    return encoder.g_on(w, h, scale, pal)


def read(path, stride, x, y, w, h, B):
    data = path.read_bytes()
    return b"".join(data[(y + j) * stride + x * B:(y + j) * stride + (x + w) * B] for j in range(h))


@pytest.mark.parametrize("kind,B", [("rgb565", 2), ("xrgb8888", 4), ("rgb888", 3), ("bgrx8888", 4)])
def test_key_picture_lands_in_the_framebuffer_with_stride_padding(tt, tmp_path, kind, B):
    gfx, vt, path, _ = make_display(tt, tmp_path, 64, 48, kind, pad=24)
    gfx.on_g(g_on(64, 48))
    pic = picture(64, 48)
    msgs = encoder.PictureEncoder().key(pic)
    assert len(msgs) == 1
    ack = gfx.on_p(msgs[0])
    assert vt.log == ["graphics"]
    seq, ms = struct.unpack("<IH", ack)
    assert seq == 1
    stride = 64 * B + 24
    assert read(path, stride, 0, 0, 64, 48, B) == expect(kind, PAL, pic.tobytes())
    assert path.read_bytes()[64 * B:stride] == bytes([0x5A]) * 24             # the padding is untouched


def test_delta_changes_only_its_rectangles(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path, 64, 48)
    gfx.on_g(g_on(64, 48))
    enc = encoder.PictureEncoder()
    a = picture(64, 48)
    gfx.on_p(enc.key(a)[0])
    b = a.copy()
    b.paste(250, (20, 20, 36, 36))
    before = path.read_bytes()
    gfx.on_p(enc.delta(b)[0])
    assert read(path, 128, 0, 0, 64, 48, 2) == expect("rgb565", PAL, b.tobytes())
    after = path.read_bytes()
    assert before[:128 * 16] == after[:128 * 16]                              # rows above the change: not rewritten


def test_scale_two_doubles_in_both_directions_and_is_centred(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path, 80, 60)
    gfx.on_g(g_on(32, 24, 2))
    pic = picture(32, 24)
    gfx.on_p(encoder.PictureEncoder().key(pic)[0])
    ox, oy = (80 - 64) // 2, (60 - 48) // 2
    want = Image.frombytes("L", (32, 24), pic.tobytes()).resize((64, 48), Image.NEAREST)
    assert read(path, 160, ox, oy, 64, 48, 2) == expect("rgb565", PAL, want.tobytes())
    assert path.read_bytes()[:160] == bytes(160)                              # the margin is black, not the old text


def test_picture_is_black_cleared_once_when_it_does_not_fill_the_screen(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path, 80, 60)
    gfx.on_g(g_on(40, 30))
    gfx.on_p(encoder.PictureEncoder().key(picture(40, 30))[0])
    data = path.read_bytes()
    assert data[:160] == bytes(160) and data[-160:] == bytes(160)


def test_y_offset_of_the_visible_area_is_honoured(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path, 32, 16, yoff=16, vh=32)
    gfx.on_g(g_on(32, 16))
    pic = picture(32, 16)
    gfx.on_p(encoder.PictureEncoder().key(pic)[0])
    data = path.read_bytes()
    assert read(path, 64, 0, 16, 32, 16, 2) == expect("rgb565", PAL, pic.tobytes())
    assert data[:64 * 16] == bytes([0x5A]) * (64 * 16)                         # the hidden page is not touched


def test_split_picture_acks_only_after_its_last_message(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path, 64, 48)
    gfx.on_g(g_on(64, 48))
    pic = picture(64, 48)
    first = encoder.encode(9, pic, [(0, 0, 64, 20)], True)[0]
    first = bytearray(first)
    first[4] &= ~1                                                             # clear END
    assert gfx.on_p(bytes(first)) is None
    second = encoder.encode(9, pic, [(0, 20, 64, 28)], True)[0]
    assert struct.unpack("<IH", gfx.on_p(second))[0] == 9
    assert read(path, 128, 0, 0, 64, 48, 2) == expect("rgb565", PAL, pic.tobytes())


# ---- protocol errors (each is a dropped connection on the client) ---------------------------------------------


def bad_g(tt, tmp_path, payload):
    gfx, *_ = make_display(tt, tmp_path, 64, 48)
    with pytest.raises(tt.WireError):
        gfx.on_g(payload if isinstance(payload, bytes) else json.dumps(payload).encode())


def test_g_checks(tt, tmp_path):
    ok = json.loads(g_on(64, 48))
    for patch in ({"w": 65}, {"h": 49}, {"scale": 2}, {"scale": 3}, {"w": 0}, {"w": "64"}, {"w": True},
                  {"pal": base64.b64encode(b"x" * 767).decode()}, {"pal": "!!!"}, {"pal": 5}):
        bad_g(tt, tmp_path, {**ok, **patch})
    bad_g(tt, tmp_path, b"not json")
    bad_g(tt, tmp_path, b"[1]")


def make_p(w, h, rects, raw=None, *, enc=1, flags=3, seq=1, extra=b""):
    raw = raw if raw is not None else bytes(sum(a * b for *_, a, b in rects))
    body = b"".join(struct.pack("<HHHH", *r) for r in rects)
    return struct.pack("<IBBH", seq, flags, enc, len(rects)) + body + zlib.compress(raw) + extra


def test_p_checks(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path, 64, 48)
    with pytest.raises(tt.WireError):
        gfx.on_p(make_p(64, 48, [(0, 0, 8, 8)]))                              # before G on
    gfx.on_g(g_on(64, 48))
    cases = {
        "outside x": make_p(64, 48, [(60, 0, 8, 8)]),
        "outside y": make_p(64, 48, [(0, 45, 8, 8)]),
        "empty": make_p(64, 48, [(0, 0, 0, 8)]),
        "no rects": make_p(64, 48, []),
        "unknown enc": make_p(64, 48, [(0, 0, 8, 8)], enc=9),
        "short data": make_p(64, 48, [(0, 0, 8, 8)], raw=bytes(63)),
        "long data": make_p(64, 48, [(0, 0, 8, 8)], raw=bytes(65)),
        "trailing": make_p(64, 48, [(0, 0, 8, 8)], extra=b"junk"),
        "not zlib": struct.pack("<IBBH", 1, 3, 1, 1) + struct.pack("<HHHH", 0, 0, 8, 8) + b"garbage!",
        "truncated header": b"\0\0\0",
        "rect list cut": struct.pack("<IBBH", 1, 3, 1, 4) + struct.pack("<HHHH", 0, 0, 8, 8),
        "too many pixels": make_p(64, 48, [(0, 0, 64, 48)] * 3),
    }
    for name, payload in cases.items():
        with pytest.raises(tt.WireError):
            gfx.on_p(payload)
        assert vt.mode != "graphics", name                                    # a bad frame never enters graphics


def test_decompression_bomb_is_bounded(tt, tmp_path):
    gfx, *_ = make_display(tt, tmp_path, 64, 48)
    gfx.on_g(g_on(64, 48))
    bomb = make_p(64, 48, [(0, 0, 8, 8)], raw=bytes(200_000_000))
    assert len(bomb) < 300_000
    with pytest.raises(tt.WireError):
        gfx.on_p(bomb)


# ---- mode handling ------------------------------------------------------------------------------------------


def test_enter_at_the_first_key_picture_and_leave_with_g_off(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path)
    gfx.on_g(g_on(64, 48))
    assert vt.log == [] and not gfx.drawing                                   # G on alone changes nothing on screen
    gfx.on_p(encoder.PictureEncoder().key(picture(64, 48))[0])
    assert vt.log == ["graphics"] and gfx.drawing
    gfx.on_g(b'{"on":false}')
    assert vt.log == ["graphics", "text"] and not gfx.drawing and not gfx.on


def test_delta_before_the_key_picture_is_acked_and_dropped(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path)
    gfx.on_g(g_on(64, 48))
    enc = encoder.PictureEncoder()
    enc.key(picture(64, 48))                                                  # sent, but the client "missed" it
    ack = gfx.on_p(enc.delta(picture(64, 48, 1))[0])
    assert ack is not None and vt.log == [] and path.read_bytes() == bytes([0x5A]) * len(path.read_bytes())


def test_after_leaving_by_itself_deltas_are_dropped_until_a_key(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path)
    gfx.on_g(g_on(64, 48))
    enc = encoder.PictureEncoder()
    gfx.on_p(enc.key(picture(64, 48))[0])
    assert gfx.leave() is True and vt.mode == "text"
    assert gfx.leave() is False                                               # idempotent
    snapshot = path.read_bytes()
    assert gfx.on_p(enc.delta(picture(64, 48, 1))[0]) is not None             # acked ...
    assert vt.mode == "text" and path.read_bytes() == snapshot                # ... not drawn, not re-entered
    gfx.on_p(enc.key(picture(64, 48, 2))[0])
    assert vt.mode == "graphics"


def test_hold_blocks_pictures_while_a_local_screen_shows(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path)
    gfx.on_g(g_on(64, 48))
    gfx.hold = True
    assert gfx.on_p(encoder.PictureEncoder().key(picture(64, 48))[0]) is not None
    assert vt.log == [] and not gfx.poll()
    gfx.hold = False
    gfx.leave()
    gfx.on_p(encoder.PictureEncoder().key(picture(64, 48))[0])
    assert vt.mode == "graphics"


def test_screen_off_drops_pictures(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path)
    gfx.on_g(g_on(64, 48))
    assert gfx.on_p(encoder.PictureEncoder().key(picture(64, 48))[0], screen_on=False) is not None
    assert vt.log == []


def test_pictures_are_skipped_while_another_vt_is_on_screen_and_r_follows(tt, tmp_path):
    gfx, vt, path, active = make_display(tt, tmp_path)
    gfx.on_g(g_on(64, 48))
    enc = encoder.PictureEncoder()
    gfx.on_p(enc.key(picture(64, 48))[0])
    snap = path.read_bytes()
    active.write_text("tty2\n")
    assert gfx.on_p(enc.delta(picture(64, 48, 1))[0]) is not None             # acked, so the server keeps going
    assert path.read_bytes() == snap                                          # but it did not write over tty2
    assert gfx.poll() is False                                                # still not ours
    active.write_text("tty1\n")
    assert gfx.poll() is True and gfx.poll() is False                         # one R
    assert gfx.on_p(enc.delta(picture(64, 48, 3))[0]) is not None             # delta still dropped: need the key
    assert path.read_bytes() == snap
    gfx.on_p(enc.key(picture(64, 48, 3))[0])
    assert read(path, 128, 0, 0, 64, 48, 2) == expect("rgb565", PAL, picture(64, 48, 3).tobytes())


def test_new_palette_is_followed_by_a_key_picture(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path)
    gfx.on_g(g_on(64, 48))
    enc = encoder.PictureEncoder()
    gfx.on_p(enc.key(picture(64, 48))[0])
    pal2 = bytes(255 - b for b in PAL)
    gfx.on_g(g_on(64, 48, pal=pal2))
    assert vt.mode == "graphics"                                              # no flicker through text mode
    gfx.on_p(enc.key(picture(64, 48))[0])
    assert read(path, 128, 0, 0, 64, 48, 2) == expect("rgb565", pal2, picture(64, 48).tobytes())


def test_vt_restore_survives_errors_and_repeats(tt, tmp_path, capsys):
    gfx, vt, *_ = make_display(tt, tmp_path)
    gfx.vt.enter()
    vt.fail = True
    gfx.close()
    gfx.vt.restore()
    assert "KD_TEXT failed" in capsys.readouterr().err and not gfx.vt.gfx


def test_vt_active_follows_sysfs_and_defaults_to_active(tt, tmp_path):
    p = tmp_path / "active"
    vt = tt.Vt(-1, "tty3", ioctl=FakeVt().ioctl, active_path=str(p))
    assert vt.is_active()                                                     # unreadable: draw
    p.write_text("tty1\n")
    assert not vt.is_active()
    p.write_text("tty3\n")
    assert vt.is_active()


# ---- the framebuffer ------------------------------------------------------------------------------------------


def test_fb_formats(tt, tmp_path):
    assert make_fb(tt, tmp_path, 16, 16, "rgb565")[0].fmt() == "rgb565"
    assert make_fb(tt, tmp_path, 16, 16, "xrgb8888")[0].fmt() == "xrgb8888"
    assert make_fb(tt, tmp_path, 16, 16, "bgrx8888")[0].fmt() == "32:0/8,8/8,16/8"
    assert make_fb(tt, tmp_path, 16, 16, "rgb888")[0].fmt() == "24:16/8,8/8,0/8"


def test_fb_refuses_what_it_cannot_drive(tt, tmp_path):
    path = tmp_path / "fb"
    path.write_bytes(bytes(10000))
    base = {"w": 16, "h": 16, "stride": 32, "bpp": 16, "rgb": (11, 5, 5, 6, 0, 5)}
    for patch in ({"bpp": 8}, {"bpp": 15}, {"truecolor": False}, {"rgb": (11, 5, 5, 6, 0, 0)}, {"stride": 8}, {"w": 0}):
        with pytest.raises(ValueError):
            tt.Fb(str(path), {**base, **patch})
    with pytest.raises(OSError):
        tt.Fb(str(tmp_path / "missing"), base)


def test_open_graphics_reasons(tt, tmp_path):
    s = tt.Settings(graphics="off")
    assert tt.open_graphics(s, type("T", (), {"owned": True, "path": "/dev/tty1", "fd": -1})()) == (None, "graphics = off")
    s = tt.Settings(framebuffer=str(tmp_path / "nofb"))
    tty = type("T", (), {"owned": True, "path": "/dev/pts/3", "fd": -1})()
    assert "not a /dev/ttyN" in tt.open_graphics(s, tty)[1]
    view = tt.Settings(view=True)
    assert tt.open_graphics(view, tty) == (None, "")                          # --view: no capability, no error
    vt_calls = []
    tty1 = type("T", (), {"owned": True, "path": "/dev/tty1", "fd": -1})()
    orig = tt.Vt.restore
    tt.Vt.restore = lambda self: vt_calls.append("restore")
    try:
        g, why = tt.open_graphics(s, tty1)
    finally:
        tt.Vt.restore = orig
    assert g is None and "no usable framebuffer" in why and vt_calls == ["restore"]   # KD_TEXT even when it fails


def test_settings_for_graphics(tt, tmp_path):
    conf = tmp_path / "c.conf"
    conf.write_text("server=https://192.0.2.1:8443\ngraphics = off\ngraphics_fps=12\nframebuffer=/dev/fb1\n")
    s, _ = tt.load_settings(["--config", str(conf)])
    assert (s.graphics, s.graphics_fps, s.framebuffer) == ("off", 12.0, "/dev/fb1")
    s, _ = tt.load_settings(["--config", str(conf), "--graphics", "auto"])
    assert s.graphics == "auto"
    conf.write_text("server=https://192.0.2.1:8443\ngraphics=maybe\n")
    with pytest.raises(SystemExit):
        tt.load_settings(["--config", str(conf)])
    conf.write_text("server=https://192.0.2.1:8443\n")
    s, _ = tt.load_settings(["--config", str(conf)])
    assert s.graphics == "auto" and s.graphics_fps == 20.0


def test_hello_of_the_graphics_object(tt, tmp_path):
    gfx, *_ = make_display(tt, tmp_path, 64, 48)
    assert gfx.hello() == {"w": 64, "h": 48, "bpp": 16, "fmt": "rgb565", "enc": ["idx8z", "rgb565z"], "scale": [1, 2],
                           "fps": 20.0}


GUARD_CHILD = r"""
import importlib.machinery, importlib.util, os, signal, sys, time
loader = importlib.machinery.SourceFileLoader("ttywall_tty", sys.argv[1])
spec = importlib.util.spec_from_loader("ttywall_tty", loader)
tt = importlib.util.module_from_spec(spec)
sys.modules["ttywall_tty"] = tt
loader.exec_module(tt)
fd = os.open(sys.argv[2], os.O_WRONLY | os.O_APPEND)
g = tt.Guard(fd)
print(g.pid, flush=True)
if sys.argv[3] == "kill":
    os.kill(os.getpid(), signal.SIGKILL)       # no cleanup at all: the guard must act
g.release()                                    # a clean exit: the guard leaves the console alone
"""


@pytest.mark.parametrize("how", ["kill", "clean"])
def test_guard_restores_the_console_after_kill_9(tt, tmp_path, how):
    """kill -9 of the client in graphics mode must not leave a frozen picture: the Guard child sets KD_TEXT (a
    regular file stands in for the tty here, so the ioctl fails and only the message shows) and says so."""
    import os
    import subprocess
    import sys
    import time
    from tests.client.conftest import PATH

    out = tmp_path / "tty"
    out.write_bytes(b"")
    script = tmp_path / "child.py"
    script.write_text(GUARD_CHILD)
    p = subprocess.run([sys.executable, str(script), str(PATH), str(out), how], capture_output=True, timeout=30)
    guard_pid = int(p.stdout.split()[0])
    for _ in range(100):                       # the guard is reparented; wait until it has gone
        try:
            os.kill(guard_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("the guard did not exit")
    if how == "kill":
        assert p.returncode == -9
        assert b"stopped unexpectedly" in out.read_bytes() and out.read_bytes().startswith(b"\x1b[0m\x1b[2J")
    else:
        assert p.returncode == 0 and out.read_bytes() == b""


async def test_vt_switching_is_handed_to_the_client(tt):
    """The kernel ignores VT switches away from a KD_GRAPHICS VT in VT_AUTO mode (chvt hangs): the client takes
    VT_PROCESS mode, goes back to text when asked to release, then allows the switch; a key picture follows later."""
    import asyncio
    import os
    import signal

    calls = []

    def ioctl(fd, req, arg=0):
        calls.append((req, arg))

    vt = tt.Vt(-1, "tty7", ioctl=ioctl)
    loop = asyncio.get_running_loop()
    events = []
    vt.watch(loop, lambda: (events.append("release"), vt.restore()), lambda: events.append("acquire"))
    assert calls[-1] == (tt.VT_SETMODE, tt.VT_MODE.pack(tt.VT_PROCESS, 0, signal.SIGUSR1, signal.SIGUSR2, 0))
    vt.enter()
    calls.clear()
    os.kill(os.getpid(), signal.SIGUSR1)
    for _ in range(50):
        await asyncio.sleep(0.01)
        if calls:
            break
    assert events == ["release"] and calls == [(tt.KDSETMODE, tt.KD_TEXT), (tt.VT_RELDISP, 1)]  # text first, then allow
    calls.clear()
    os.kill(os.getpid(), signal.SIGUSR2)
    for _ in range(50):
        await asyncio.sleep(0.01)
        if calls:
            break
    assert events == ["release", "acquire"] and calls == [(tt.VT_RELDISP, tt.VT_ACKACQ)]
    calls.clear()
    vt.unwatch()
    vt.unwatch()
    assert calls == [(tt.VT_SETMODE, tt.VT_MODE.pack(tt.VT_AUTO, 0, 0, 0, 0))]


async def test_client_leaves_graphics_on_release_and_asks_for_a_key_picture(tt, tmp_path):
    gfx, *_ = make_display(tt, tmp_path, 64, 48)
    c = tt.Client(tt.Settings(server="https://192.0.2.1:8443"), tt.NullTty(), graphics=lambda: (gfx, ""))
    c.setup_graphics()
    gfx.on = True
    gfx.vt.enter()
    c._vt_release()
    assert not gfx.drawing and gfx.r_pending and gfx.need_key
    c._vt_acquire()
    assert gfx.poll(True) is True
