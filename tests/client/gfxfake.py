"""A fake display for graphics tests: a file-backed framebuffer (no ioctls) and a fake VT that records its ioctls."""
from __future__ import annotations

import struct
from pathlib import Path

KDSETMODE, KD_TEXT, KD_GRAPHICS = 0x4B3A, 0, 1
VT_SETMODE, VT_RELDISP = 0x5602, 0x5605


class FakeVt:
    def __init__(self):
        self.log: list[str] = []
        self.vt_log: list = []  # VT_SETMODE / VT_RELDISP (switching, see Vt.watch)
        self.fail = False

    def ioctl(self, fd, req, arg=0):
        if req in (VT_SETMODE, VT_RELDISP):
            self.vt_log.append((req, arg))
            return
        assert req == KDSETMODE
        if self.fail:
            raise OSError(5, "I/O error")
        self.log.append("text" if arg == KD_TEXT else "graphics")

    @property
    def mode(self) -> str:
        return self.log[-1] if self.log else "unset"


GEOM = {
    "rgb565": {"bpp": 16, "rgb": (11, 5, 5, 6, 0, 5)},
    "xrgb8888": {"bpp": 32, "rgb": (16, 8, 8, 8, 0, 8)},
    "rgb888": {"bpp": 24, "rgb": (16, 8, 8, 8, 0, 8)},
    "bgrx8888": {"bpp": 32, "rgb": (0, 8, 8, 8, 16, 8)},
}


def make_fb(tt, tmp: Path, w: int, h: int, kind: str = "rgb565", pad: int = 0, yoff: int = 0, vh: int | None = None):
    kind_g = GEOM[kind]
    stride = w * kind_g["bpp"] // 8 + pad
    vh = vh or h
    path = tmp / "fb0"
    path.write_bytes(bytes([0x5A]) * (stride * max(vh, yoff + h)))   # a pattern the console text would leave
    geometry = {"name": "fake", "w": w, "h": h, "vh": vh, "xoff": 0, "yoff": yoff, "stride": stride, **kind_g}
    return tt.Fb(str(path), geometry), path


def make_display(tt, tmp: Path, w=64, h=48, kind="rgb565", active_path=None, **kw):
    fb, path = make_fb(tt, tmp, w, h, kind, **kw)
    vt = FakeVt()
    ap = active_path or str(tmp / "active")
    if active_path is None:
        Path(ap).write_text("tty1\n")
    gfx = tt.Graphics(fb, tt.Vt(-1, "tty1", ioctl=vt.ioctl, active_path=ap))
    return gfx, vt, path, Path(ap)


def expect(kind: str, pal: bytes, idx: bytes) -> bytes:
    """Independent per-pixel conversion of palette indices to the framebuffer's bytes."""
    out = bytearray()
    for i in idx:
        r, g, b = pal[3 * i], pal[3 * i + 1], pal[3 * i + 2]
        if kind == "rgb565":
            out += struct.pack("<H", (r >> 3) << 11 | (g >> 2) << 5 | b >> 3)
        elif kind == "xrgb8888":
            out += struct.pack("<I", r << 16 | g << 8 | b)
        elif kind == "bgrx8888":
            out += struct.pack("<I", b << 16 | g << 8 | r)
        elif kind == "rgb888":
            out += bytes((b, g, r))
    return bytes(out)
