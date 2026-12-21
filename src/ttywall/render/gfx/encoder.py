"""Pictures on the wire (docs/wire.md, graphics): ``G`` payloads and ``P`` messages, encoding 1 = ``idx8z``
(palette indices, one zlib stream per message). A picture larger than one message (1 MiB) is split over several
``P`` messages with the same ``seq``; the last carries ``F_END``."""
from __future__ import annotations

import base64
import json
import struct
import zlib

from PIL import Image

from ttywall.render.gfx.differ import Rect, dirty_rects

P_HDR = struct.Struct("<IBBH")     # seq, flags, enc, nrect
RECT = struct.Struct("<HHHH")
F_END, F_KEY = 1, 2
ENC_IDX8Z, ENC_RGB565Z, ENC_XRGB8888Z = 1, 2, 3
MAX_MESSAGE = 1 << 20              # frame size limit of the display protocol
MAX_RAW = 900_000                  # raw pixel bytes per message: leaves room for zlib's worst case and the headers
MAX_RECTS = 8192                   # rectangles per message: 64 KiB of table, so raw + zlib worst case + table < 1 MiB


def g_on(w: int, h: int, scale: int, pal: bytes | None = None, enc: str | None = None,
         layer: "list | None" = None, cell: "tuple[int, int] | None" = None) -> bytes:
    """Payload of a ``G`` frame that switches graphics on (or changes the palette; a key picture follows). A
    true-colour picture names its encoding (``enc``, no palette); an indexed one (idx8z) carries the palette."""
    if layer is not None:       # a pixel-box layer over the text console (docs/wire.md 5.5): boxes in pixels
        if enc is None or cell is None:
            raise ValueError("a layer is true colour and names the cell size")
        return json.dumps({"on": True, "layer": True, "w": w, "h": h, "scale": scale, "enc": enc,
                           "cell": [int(cell[0]), int(cell[1])], "boxes": [list(map(int, b)) for b in layer]},
                          separators=(",", ":")).encode()
    if enc is not None:
        return json.dumps({"on": True, "w": w, "h": h, "scale": scale, "enc": enc}, separators=(",", ":")).encode()
    if pal is None or len(pal) != 768:
        raise ValueError("palette must be 768 bytes")
    return json.dumps({"on": True, "w": w, "h": h, "scale": scale, "pal": base64.b64encode(pal).decode()},
                      separators=(",", ":")).encode()


def g_off() -> bytes:
    return b'{"on":false}'


def split_rects(rects: list[Rect], max_raw: int = MAX_RAW) -> list[list[Rect]]:
    """Groups of rectangles whose pixels fit one message; a rectangle larger than that is cut into row bands."""
    bands: list[Rect] = []
    for x, y, w, h in rects:
        step = max(1, max_raw // max(1, w))
        for y0 in range(0, h, step):
            bands.append((x, y + y0, w, min(step, h - y0)))
    groups: list[list[Rect]] = []
    cur: list[Rect] = []
    size = 0
    for r in bands:
        n = r[2] * r[3]
        if cur and (size + n > max_raw or len(cur) >= MAX_RECTS):
            groups.append(cur)
            cur, size = [], 0
        cur.append(r)
        size += n
    if cur:
        groups.append(cur)
    return groups


def encode(seq: int, cur: Image.Image, rects: list[Rect], key: bool, level: int = 6) -> list[bytes]:
    """``P`` payloads for ``rects`` of ``cur`` (mode L)."""
    msgs = []
    groups = split_rects(rects)
    for i, grp in enumerate(groups):
        flags = (F_END if i == len(groups) - 1 else 0) | (F_KEY if key else 0)
        co = zlib.compressobj(level)
        parts = [P_HDR.pack(seq & 0xFFFFFFFF, flags, ENC_IDX8Z, len(grp))]
        parts += [RECT.pack(*r) for r in grp]
        raw = b"".join([cur.crop((x, y, x + w, y + h)).tobytes() for x, y, w, h in grp])
        parts.append(co.compress(raw))
        parts.append(co.flush())
        msgs.append(b"".join(parts))
    return msgs


class PictureEncoder:
    """Per display: the last picture SENT (TCP delivers it or the session ends), the sequence counter. The pump does
    the ack window; this class only turns pictures into messages."""

    def __init__(self, level: int = 6) -> None:
        self.level = level
        self.prev: Image.Image | None = None
        self.seq = 0

    def reset(self) -> None:
        self.prev = None

    def key(self, cur: Image.Image) -> list[bytes]:
        """A picture covering everything (after ``G on``, on ``R``, on a palette change)."""
        return self._send(cur, [(0, 0, *cur.size)], True)

    def delta(self, cur: Image.Image, level: int | None = None) -> list[bytes]:
        """Only what changed since the last picture sent; an empty list when nothing did (no seq used). A first
        picture, or one of another size, goes as a key picture. ``level`` overrides the zlib level for this picture
        (a slow server asks for 1: about 2.3 times faster than 6, about a third larger on a sweeping radar, #174)."""
        if self.prev is None or self.prev.size != cur.size:
            return self.key(cur)
        rects = dirty_rects(self.prev, cur)
        return self._send(cur, rects, False, level) if rects else []

    def _send(self, cur: Image.Image, rects: list[Rect], key: bool, level: int | None = None) -> list[bytes]:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        self.prev = cur
        return encode(self.seq, cur, rects, key, self.level if level is None else level)
