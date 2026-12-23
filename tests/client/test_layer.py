"""The display side of pixel boxes (docs/wire.md 5.5, #149): ``G`` with ``layer``, the shadow, reblit after text,
VT/screen rules, the cell-size race. Fed with the server's own encoder; a file as framebuffer, a fake VT."""
from __future__ import annotations

import json
import struct

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.camfakes import card, gradient  # noqa: E402
from tests.client.gfxfake import make_display  # noqa: E402
from ttywall.render.gfx import encoder  # noqa: E402
from ttywall.render.gfx.truecolour import TrueColourEncoder, to_native  # noqa: E402

FW, FH, CELL = 160, 96, (8, 16)
BOXES = [(16, 16, 48, 32), (96, 32, 40, 48)]
PATTERN = bytes([0x5A])


def box_img(w, h, seed=0):
    return gradient(w, h, seed)


def disp(tt, tmp_path, kind="rgb565", cell=CELL, w=FW, h=FH, **kw):
    gfx, vt, path, active = make_display(tt, tmp_path, w, h, kind, **kw)
    gfx.cell_fn = lambda: cell
    gfx.rotate_path = str(tmp_path / "no-such-rotate")
    return gfx, vt, path, active


def g_layer(boxes=BOXES, cell=CELL, enc="rgb565z", w=FW, h=FH):
    return encoder.g_on(w, h, 1, enc=enc, layer=boxes, cell=cell)


def picture(boxes=BOXES, seed=0, base=None):
    img = base.copy() if base is not None else Image.new("RGB", (FW, FH), (0, 0, 0))
    for i, (x, y, w, h) in enumerate(boxes):
        img.paste(box_img(w, h, seed + i), (x, y))
    return img


def key(gfx, img, fmt="rgb565", boxes=BOXES, screen_on=True):
    enc = TrueColourEncoder(fmt, 0, clip=boxes)
    acks = [gfx.on_p(m, screen_on) for m in enc.key(img)]
    return enc, acks[-1]


def region(path, x, y, w, h, B=2, stride=None):
    stride = stride or FW * B
    data = path.read_bytes()
    return b"".join(data[(y + j) * stride + x * B:(y + j) * stride + (x + w) * B] for j in range(h))


def native(img, box, fmt="rgb565"):
    x, y, w, h = box
    return to_native(img.crop((x, y, x + w, y + h)), fmt)


# ---- hello ---------------------------------------------------------------------------------------------------


def test_hello_offers_a_layer_only_when_it_can_work(tt, tmp_path):
    gfx, *_ = disp(tt, tmp_path)
    assert "layer" not in gfx.hello()                                  # no text grid size: no layer
    h = gfx.hello(20, 6)                                               # 160 x 96 pixels of text: fits exactly
    assert h["layer"] == 1 and h["cell"] == [8, 16] and "rgb565z" in h["enc"]
    assert "layer" not in gfx.hello(21, 6) and "layer" not in gfx.hello(20, 7)      # margins only right and below
    assert "layer" not in gfx.hello(0, 0)
    gfx.cell_fn = lambda: None                                          # KDFONTOP failed
    assert "layer" not in gfx.hello(20, 6)
    gfx.cell_fn = lambda: (8, 16)
    rot = tmp_path / "rotate"
    gfx.rotate_path = str(rot)
    for val, fits, too_wide in (("0\n", (20, 6), (12, 10)), ("1\n", (12, 10), (20, 6)), ("2\n", (20, 6), (12, 10)),
                                ("3\n", (12, 10), (20, 6))):   # turned by 90/270: the 160x96 screen holds 96x160
        rot.write_text(val)
        assert "layer" in gfx.hello(*fits) and "layer" not in gfx.hello(*too_wide), val


def test_no_layer_without_a_true_colour_format(tt, tmp_path):
    gfx, *_ = disp(tt, tmp_path, "rgb888")
    assert "layer" not in gfx.hello(20, 6) and gfx.hello(20, 6)["enc"] == ["idx8z"]


def test_default_cell_query_never_raises(tt, tmp_path):
    gfx, *_ = make_display(tt, tmp_path, FW, FH)        # the fake VT's ioctl refuses KDFONTOP
    assert gfx.cell_size() is None and "layer" not in gfx.hello(20, 6)


def test_kdfontop_struct_matches_the_kernel(tt):
    import ctypes

    class Op(ctypes.Structure):
        _fields_ = [("op", ctypes.c_uint), ("flags", ctypes.c_uint), ("width", ctypes.c_uint), ("height", ctypes.c_uint),
                    ("charcount", ctypes.c_uint), ("data", ctypes.c_void_p)]

    assert tt.FONT_OP.size == ctypes.sizeof(Op)


def test_cell_size_reads_width_and_height_from_the_ioctl(tt, tmp_path):
    gfx, vt, *_ = make_display(tt, tmp_path, FW, FH)

    def ioctl(fd, req, arg=0):
        assert req == tt.KDFONTOP
        op, fl, w, h, n, p = tt.FONT_OP.unpack(bytes(arg))
        assert (op, p) == (tt.KD_FONT_OP_GET, 0)           # a get without a data buffer
        # vt.c con_font_get: ENOSPC when the font is wider/taller than the capacity given in width/height
        assert w >= 32 and h >= 32
        if refuse:
            raise OSError(22, "Invalid argument")         # the kernel answers only in KD_TEXT
        arg[:] = tt.FONT_OP.pack(op, fl, 12, 24, 512, 0)

    refuse = False
    gfx.vt._ioctl = ioctl
    assert gfx.cell_size() == (12, 24)
    refuse = True
    gfx.vt.gfx = True                     # a full-screen picture: the size read in text mode still holds
    assert gfx.cell_size() == (12, 24)
    gfx.vt.gfx = False                    # in text mode a failure means no cell size
    assert gfx.cell_size() is None


# ---- G ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [
    {"w": FW - 8}, {"h": FH + 1}, {"scale": 2}, {"enc": "idx8z"}, {"enc": "xrgb8888z"}, {"enc": "nope"}, {"cell": [8]},
    {"cell": "8x16"}, {"boxes": []}, {"boxes": [[0, 0, 10, 10]] * 17}, {"boxes": [[0, 0, FW + 1, 10]]},
    {"boxes": [[-1, 0, 10, 10]]}, {"boxes": [[0, 0, 0, 10]]}, {"boxes": [[0, 0, 10]]}, {"boxes": [[0, 0, 10, True]]},
    {"boxes": "x"}, {"layer": 1}, {"layer": "yes"}])
def test_g_layer_is_validated(tt, tmp_path, bad):
    gfx, vt, *_ = disp(tt, tmp_path)
    g = json.loads(g_layer())
    g.update(bad)
    with pytest.raises(tt.WireError):
        gfx.on_g(json.dumps(g).encode())
    assert gfx.layer is None and not gfx.resync


def test_g_layer_keeps_the_vt_in_text_mode_and_puts_a_graphics_vt_back(tt, tmp_path):
    gfx, vt, *_ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    assert gfx.on and gfx.layer is not None and gfx.need_key and not gfx.drawing and vt.log == []
    (tmp_path / "b").mkdir()
    gfx2, vt2, *_ = disp(tt, tmp_path / "b")
    gfx2.vt.enter()                                                   # a full-screen picture was showing
    assert vt2.mode == "graphics"
    gfx2.on_g(g_layer())
    assert vt2.mode == "text" and not gfx2.drawing                    # rule 1: KD_TEXT first


def test_cell_mismatch_is_ignored_and_asks_for_s_and_r(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path, cell=(12, 24))                # the font changed: the server still has 8x16
    gfx.on_g(g_layer())
    assert gfx.layer is None and gfx.ignoring and gfx.resync and gfx.on
    img = picture()
    enc = TrueColourEncoder("rgb565", 0, clip=BOXES)
    for m in enc.key(img):                                              # its pictures are acked and dropped, no error
        ack = gfx.on_p(m)
    assert ack is not None and path.read_bytes() == PATTERN * (FW * FH * 2) and vt.log == []
    gfx.cell_fn = lambda: (8, 16)                                       # S + R went out; the server sends the right G
    gfx.on_g(g_layer())
    assert gfx.layer is not None and not gfx.ignoring


def test_a_full_screen_g_ends_the_layer_and_g_off_too(tt, tmp_path):
    gfx, vt, *_ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    gfx.on_g(encoder.g_on(FW, FH, 1, enc="rgb565z"))
    assert gfx.layer is None and gfx.on
    gfx.on_g(g_layer())
    gfx.on_g(encoder.g_off())
    assert gfx.layer is None and not gfx.on


# ---- P and the shadow ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind,B", [("rgb565", 2), ("xrgb8888", 4)])
def test_key_picture_fills_the_boxes_only_and_the_vt_stays_text(tt, tmp_path, kind, B):
    gfx, vt, path, _ = disp(tt, tmp_path, kind)
    gfx.on_g(g_layer(enc="rgb565z" if kind == "rgb565" else "xrgb8888z"))
    img = picture()
    _enc, ack = key(gfx, img, kind)
    assert ack is not None and vt.log == [] and not gfx.need_key and gfx.layer.valid
    for b in BOXES:
        assert region(path, *b, B=B) == native(img, b, kind)
    assert region(path, 0, 0, FW, 8, B=B) == PATTERN * (FW * 8 * B)     # outside the boxes: untouched
    assert region(path, 64, 16, 32, 32, B=B) == PATTERN * (32 * 32 * B)


def test_stride_padding_and_a_vertical_offset_are_honoured(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path, pad=24, yoff=3, vh=FH + 8)
    gfx.on_g(g_layer())
    img = picture()
    key(gfx, img)
    stride = FW * 2 + 24
    for b in BOXES:
        x, y, w, h = b
        data = path.read_bytes()
        got = b"".join(data[(y + 3 + j) * stride + x * 2:(y + 3 + j) * stride + (x + w) * 2] for j in range(h))
        assert got == native(img, b)


def test_a_delta_before_the_key_picture_is_dropped(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    enc = TrueColourEncoder("rgb565", 0, clip=BOXES)
    enc.key(picture())                                                  # never delivered: a lost/late key picture
    img2 = picture(seed=5)
    msgs = enc.delta(img2)
    assert msgs and gfx.on_p(msgs[-1]) is not None
    assert path.read_bytes() == PATTERN * (FW * FH * 2) and not gfx.layer.valid


def test_rectangles_must_lie_inside_one_box(tt, tmp_path):
    gfx, *_ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    enc = TrueColourEncoder("rgb565", 0)                                 # an unclipped encoder: the whole picture
    with pytest.raises(tt.WireError):
        gfx.on_p(enc.key(picture())[0])
    gfx.on_g(g_layer())
    enc2 = TrueColourEncoder("rgb565", 0, clip=[(16, 16, 60, 32)])       # sticks out of the first box
    with pytest.raises(tt.WireError):
        gfx.on_p(enc2.key(picture())[0])


def test_p_enc_must_match_the_g(tt, tmp_path):
    gfx, *_ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    enc = TrueColourEncoder("xrgb8888", 0, clip=BOXES)
    with pytest.raises(tt.WireError):
        gfx.on_p(enc.key(picture())[0])


# ---- reblit ------------------------------------------------------------------------------------------------------


def clobber(path, box, B=2, stride=None, val=b"\x11"):
    stride = stride or FW * B
    x, y, w, h = box
    data = bytearray(path.read_bytes())
    for j in range(h):
        data[(y + j) * stride + x * B:(y + j) * stride + (x + w) * B] = val * (w * B)
    path.write_bytes(bytes(data))


def test_reblit_puts_the_boxes_back_over_text_and_leaves_the_rest(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    img = picture()
    key(gfx, img)
    clobber(path, BOXES[0])                                             # text written over the box by the console
    clobber(path, (64, 16, 32, 32))                                     # and text between the boxes
    gfx.reblit()
    assert region(path, *BOXES[0]) == native(img, BOXES[0])
    assert region(path, 64, 16, 32, 32) == b"\x11" * (32 * 32 * 2)      # outside the boxes the text stays


def test_reblit_waits_for_the_key_picture_and_for_permission(tt, tmp_path):
    gfx, vt, path, active = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    gfx.reblit()
    assert path.read_bytes() == PATTERN * (FW * FH * 2)                 # no shadow yet
    img = picture()
    key(gfx, img)
    clobber(path, BOXES[1])
    gfx.hold = True
    gfx.reblit()
    assert region(path, *BOXES[1]) == b"\x11" * (BOXES[1][2] * BOXES[1][3] * 2)
    gfx.hold = False
    gfx.reblit(screen_on=False)
    assert region(path, *BOXES[1]) == b"\x11" * (BOXES[1][2] * BOXES[1][3] * 2)
    active.write_text("tty2\n")                                         # another VT is on screen
    gfx.reblit()
    assert region(path, *BOXES[1]) == b"\x11" * (BOXES[1][2] * BOXES[1][3] * 2)
    active.write_text("tty1\n")
    gfx.reblit()
    assert region(path, *BOXES[1]) == native(img, BOXES[1])


def test_pictures_for_another_vt_update_the_shadow_and_ask_for_r_later(tt, tmp_path):
    gfx, vt, path, active = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    img = picture()
    enc, _ = key(gfx, img)
    active.write_text("tty2\n")
    img2 = picture(seed=9)
    for m in enc.delta(img2):
        gfx.on_p(m)                                                      # acked, shadow only
    assert region(path, *BOXES[0]) == native(img, BOXES[0]) and gfx.r_pending
    assert not gfx.poll()
    active.write_text("tty1\n")
    gfx.reblit()
    assert region(path, *BOXES[0]) == native(img2, BOXES[0])             # the newest picture, from the shadow
    assert gfx.poll() is True                                           # and R is asked for
    assert vt.log == []


def test_same_boxes_keep_the_shadow_other_boxes_drop_it(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    key(gfx, picture())
    sh = gfx.layer.shadow
    gfx.on_g(g_layer())                                                  # R was answered: the same G again
    assert gfx.layer.shadow is sh and gfx.need_key
    gfx.on_g(g_layer(boxes=BOXES[:1]))
    assert gfx.layer.shadow is None and gfx.layer.boxes == [BOXES[0]]


def test_leave_ends_the_layer_picture_and_returns_true_once_there_was_one(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    assert gfx.leave() is False                                          # nothing drawn yet
    key(gfx, picture())
    assert gfx.leave() is True and not gfx.layer.valid and gfx.need_key and vt.log == []
    gfx.reblit()
    assert gfx.leave() is False


def test_screen_off_and_hold_do_not_draw_to_the_framebuffer(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    _enc, ack = key(gfx, picture(), screen_on=False)
    assert ack is not None and path.read_bytes() == PATTERN * (FW * FH * 2)
    gfx.on_g(g_layer())
    gfx.hold = True
    key(gfx, picture())
    assert path.read_bytes() == PATTERN * (FW * FH * 2)


def test_end_session_forgets_the_layer(tt, tmp_path):
    gfx, *_ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    gfx.end_session()
    assert gfx.layer is None and not gfx.on
    with pytest.raises(tt.WireError):
        gfx.on_p(b"\0" * 12)


# ---- the client: D frames, status, VT switching ---------------------------------------------------------------------


class FakeTty(object):
    owned, path, in_fd = True, "/dev/tty1", None

    def __init__(self, tt, path):
        self.writes: list[bytes] = []
        self._fb = path
        self.on_write = None

    def size(self):
        return 20, 6

    async def write(self, data):
        self.writes.append(data)
        if self.on_write:
            self.on_write()

    def read_input(self):
        return b""

    def flow_on(self):
        pass

    def drain_input(self):
        pass

    def set_screen(self, on):
        return "test"

    def close(self):
        pass


def make_client(tt, tmp_path, gfx):
    s = tt.Settings(server="https://127.0.0.1:1", pin="", tty="/dev/null", blank_method="black",
                    state_dir=str(tmp_path / "state"), term="linux")
    c = tt.Client(s, FakeTty(tt, None), probes=False, graphics=lambda: (gfx, ""))
    c.gfx = gfx
    return c


async def test_d_frames_are_followed_by_a_reblit_and_status_carries_the_cell(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path)
    c = make_client(tt, tmp_path, gfx)
    h = json.loads(c.hello()[1:])
    assert h["gfx"]["cell"] == [8, 16] and h["gfx"]["layer"] == 1 and c.status()["cell"] == [8, 16]
    await c._on_frame(b"G", g_layer())
    img = picture()
    for m in TrueColourEncoder("rgb565", 0, clip=BOXES).key(img):
        await c._on_frame(b"P", m)
    c.tty.on_write = lambda: clobber(path, BOXES[0])                      # the console draws text over the box
    await c._on_frame(b"D", b"text")
    assert c.tty.writes == [b"text"] and region(path, *BOXES[0]) == native(img, BOXES[0])
    gfx.cell_fn = lambda: (12, 24)                                        # the font changed: no layer any more
    assert "cell" not in c.status()


async def test_a_g_for_another_font_makes_the_client_send_s_and_r(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path, cell=(12, 24))
    c = make_client(tt, tmp_path, gfx)
    sent = []

    async def send(frame):
        sent.append(frame[:1])

    c._send = send
    await c._on_graphics(b"G", g_layer())
    assert sent == [b"R"] and c._status_now.is_set() and not gfx.resync


async def test_vt_switch_keeps_the_layer_and_acquire_redraws_it(tt, tmp_path):
    gfx, vt, path, active = disp(tt, tmp_path)
    c = make_client(tt, tmp_path, gfx)
    await c._on_frame(b"G", g_layer())
    img = picture()
    for m in TrueColourEncoder("rgb565", 0, clip=BOXES).key(img):
        await c._on_frame(b"P", m)
    c._vt_release()
    assert gfx.layer is not None and gfx.layer.valid and gfx.r_pending and vt.log == []   # nothing to give back
    active.write_text("tty2\n")
    clobber(path, BOXES[0])
    active.write_text("tty1\n")
    c._vt_acquire()                                                       # the kernel redrew the text
    assert region(path, *BOXES[0]) == native(img, BOXES[0])
    assert gfx.poll() is True


async def test_screen_off_ends_the_layer_and_a_new_session_starts_clean(tt, tmp_path):
    gfx, vt, path, _ = disp(tt, tmp_path)
    c = make_client(tt, tmp_path, gfx)
    await c._on_frame(b"G", g_layer())
    for m in TrueColourEncoder("rgb565", 0, clip=BOXES).key(picture()):
        await c._on_frame(b"P", m)
    await c.set_screen(False)
    assert not gfx.layer.valid and gfx.need_key
    gfx.end_session()
    assert gfx.layer is None


def test_the_shadow_holds_the_boxes_only_not_a_framebuffer(tt, tmp_path):
    """#656: 1920x1080 at 16 bit was a 4 MB shadow for a few boxes; now it is the boxes' area."""
    gfx, vt, path, _ = disp(tt, tmp_path)
    gfx.on_g(g_layer())
    key(gfx, picture())
    sizes = [len(b) for b in gfx.layer.shadow]
    assert sizes == [w * h * 2 for _x, _y, w, h in BOXES] and sum(sizes) < FW * FH * 2 // 2
