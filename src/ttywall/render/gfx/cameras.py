"""``CameraScene``: a graphics page of camera pictures (docs/design/cameras.md 2.4). True colour (no palette), tiles
laid out ``auto|1|2x2|3x3|1+3|custom``, a header strip with the alert counts and the clock, an alert border, the keyboard
hints at the bottom. ``render(t)`` returns THE SAME OBJECT when nothing changed (the encoder then sends nothing) and a
new image otherwise; tiles are redrawn only when their ``tile_key`` changed."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw

from ttywall.render.gfx import camview
from ttywall.render.gfx.scene import font, scene_colours

HEADER_H = 24
FOOT_H = 20
GAP = 4
BORDER = 4
RED, AMBER, GREY, GREEN = (235, 64, 52), (255, 176, 0), (110, 120, 110), (60, 200, 90)
LAYOUTS = ("auto", "1", "2x2", "3x3", "1+3", "custom")
MAX_TILES = 9
HIGHLIGHT = 4


def grid_for(n: int) -> tuple[int, int]:
    """Columns, rows of the automatic layout."""
    if n <= 1:
        return 1, 1
    if n == 2:
        return 2, 1
    if n <= 4:
        return 2, 2
    if n <= 6:
        return 3, 2
    return 3, 3


def custom_rects(at: Sequence[Sequence[int]], grid: tuple[int, int], x: int, y: int, w: int, h: int,
                 gap: int = GAP) -> list[tuple[int, int, int, int]]:
    """The cells ``at`` ([x, y, w, h] in grid cells) as pixels of the area. Cell edges are ``k * size // cells``, so
    tiles that touch in the grid share an edge; ``gap`` is split between the two sides of an inner edge (the outer
    edges of the grid are the area's edges)."""
    cols, rows = grid

    def span(k: int, n: int, total: int, cells: int) -> tuple[int, int]:
        a, b = k * total // cells, (k + n) * total // cells
        a += gap // 2 if k > 0 else 0
        b -= (gap - gap // 2) if k + n < cells else 0
        return a, max(a + 1, b)

    out = []
    for ax, ay, aw, ah in at:
        x0, x1 = span(ax, aw, w, cols)
        y0, y1 = span(ay, ah, h, rows)
        out.append((x + x0, y + y0, x1 - x0, y1 - y0))
    return out


def tile_rects(layout: str, n: int, x: int, y: int, w: int, h: int, gap: int = GAP, *,
               at: Sequence[Sequence[int]] = (), grid: tuple[int, int] = (12, 8)) -> list[tuple[int, int, int, int]]:
    """(x, y, w, h) per camera, at most the layout's capacity; fewer cameras than cells leave empty cells.
    ``custom``: one rect per entry of ``at`` (cells of ``grid``)."""
    if layout == "custom":
        return custom_rects(list(at)[:max(n, 0)], grid, x, y, w, h, gap)
    if layout == "1+3":
        big_w = (w - gap) * 2 // 3
        rects = [(x, y, big_w, h)]
        sx, sw = x + big_w + gap, w - big_w - gap
        sh = (h - 2 * gap) // 3
        rects += [(sx, y + i * (sh + gap), sw, sh) for i in range(3)]
        return rects[:max(n, 1)]
    if layout == "1":
        cols, rows = 1, 1
    elif layout == "2x2":
        cols, rows = 2, 2
    elif layout == "3x3":
        cols, rows = 3, 3
    else:
        cols, rows = grid_for(n)
    cw, ch = (w - gap * (cols - 1)) // cols, (h - gap * (rows - 1)) // rows
    return [(x + (i % cols) * (cw + gap), y + (i // cols) * (ch + gap), cw, ch) for i in range(cols * rows)][:max(n, 1)]


class CameraScene:
    night = False   # the red night look (#799)

    truecolour = True

    def __init__(self, w: int, h: int, *, fmt: str = "rgb565", cameras: Sequence[tuple[str, str, str]] = (),
                 layout: str = "auto", fit: str = "fit", sharpen: bool = False, captions: bool = True,
                 tz: str = "UTC", title: str = "", tile_opts: Sequence[tuple] = (), grid: Sequence[int] = (12, 8), at: Sequence[Sequence[int]] = (), tc: Sequence = (), **_ignored: Any) -> None:
        self.size = (w, h)
        self.fmt = fmt
        self.tc = scene_colours(tc)               # accent colours: the theme's (#404) or the scene's own
        self.cameras = list(cameras)[:MAX_TILES]
        self.grid = (int(grid[0]), int(grid[1]))
        self.at = [tuple(a) for a in at][:len(self.cameras)]    # layout custom: cells per camera
        if layout == "custom" and len(self.at) < len(self.cameras):
            self.cameras = self.cameras[:len(self.at)]
        self.layout, self.fit, self.sharpen, self.captions, self.tz, self.title = layout, fit, sharpen, captions, tz, title
        # per camera (fit, rotate, crop, sharpen, caption); None = the page's value (core/camentry.py tile_opts)
        self.tile_opts: list[tuple] = [tuple(o) for o in tile_opts][:len(self.cameras)]
        self.tile_opts += [(None, 0, None, None, None)] * (len(self.cameras) - len(self.tile_opts))
        self.states: list[Any] = [None] * len(self.cameras)
        self.alert = (0, 0, False, 0)
        self.flash = False
        self._hints: tuple = ((), "", "")
        self._banner: tuple = ()                 # the message banner (set_banner), docs/messages.md
        self._help: tuple | None = None          # key help drawn over the tiles while ? is open (set_help)
        self.sel: int | None = None              # highlighted camera (index into ``cameras``)
        self.full = False                        # ``sel`` shown on the whole picture area
        self._shown: list[int] = list(range(len(self.cameras)))   # camera index per rect
        self._tiles: dict[int, tuple] = {}
        self._hl: tuple | None = None            # (key, picture) of the highlighted tile drawn inside its frame
        self._canvas = Image.new("RGB", self.size, (0, 0, 0))
        self._sig: tuple | None = None
        self._out: Image.Image | None = None
        top = HEADER_H + BORDER
        self._foot = FOOT_H
        self._area = (BORDER, top, w - 2 * BORDER, h - top - BORDER)
        self.rects: list[tuple[int, int, int, int]] = []
        self._layout_for(False)

    def _full_index(self) -> int | None:
        return self.sel if self.full and self.sel is not None and 0 <= self.sel < len(self.cameras) else None

    def _layout_for(self, hints: bool) -> None:
        x, y, w, h = self._area
        if hints:
            h -= self._foot
        fi = self._full_index()
        if fi is not None:
            self._shown, self.rects = [fi], [(x, y, w, h)]
            return
        self._shown = list(range(len(self.cameras)))
        self.rects = tile_rects(self.layout, len(self.cameras), x, y, w, h, at=self.at, grid=self.grid)
        self._shown = self._shown[:len(self.rects)]

    # ---- inputs (called under the pump lock, from the event loop) -------------------------------------------------
    def feed(self, states: Sequence[Any]) -> None:
        """The hub's shared ``CameraState`` per camera (read live at every render)."""
        self.states = list(states) + [None] * (len(self.cameras) - len(states))

    def set_view(self, sel: int | None, full: bool = False) -> None:
        """The keyboard's choice: the highlighted tile and whether it fills the picture."""
        self.sel = sel if sel is None or 0 <= sel < len(self.cameras) else None
        self.full = bool(full) and self.sel is not None

    def set_alert(self, crit: int, warn: int, muted: bool = False, *, flash: bool = True, unknown: int = 0) -> None:
        self.alert = (int(crit), int(warn), bool(muted), int(unknown))
        self.flash = bool(flash)

    def set_hints(self, items=(), note: str = "", message: str = "") -> None:
        self._hints = (tuple(items), str(note), str(message))

    def set_banner(self, banner: tuple = ()) -> None:
        """``(severity, title, text, flash, more, id)`` or ``()``: drawn as a bar under the header, over the tiles."""
        self._banner = tuple(banner) if banner else ()

    def set_help(self, rows=None) -> None:
        self._help = tuple(rows) if rows else None

    def palette(self) -> bytes:                    # never sent (true colour); the Scene protocol asks for one
        return bytes(768)

    # ---- drawing ----------------------------------------------------------------------------------------------------
    def _border_colour(self, t: float) -> tuple | None:
        crit, warn, muted, unknown = self.alert
        tc = self.tc
        col = tc["crit"] if crit else tc["warn"] if warn else GREY if unknown else None
        if col is None:
            return None
        if crit and "flash_hi" in tc:                # the theme's own flash colours for a critical border
            if self.flash and not muted and int(t) % 2:
                return tc.get("flash_lo") or (col[0] // 4, col[1] // 4, col[2] // 4)
            return tc["flash_hi"]
        if self.flash and not muted and (crit or warn) and int(t) % 2:
            return (col[0] // 4, col[1] // 4, col[2] // 4)
        return col

    def _tile_args(self, ci: int) -> dict[str, Any]:
        fit, rot, crop, sharp, cap = self.tile_opts[ci]
        return {"fit": fit or self.fit, "sharpen": self.sharpen if sharp is None else sharp,
                "caption": self.captions if cap is None else cap, "tz": self.tz, "rotate": rot, "crop": crop}

    def _keys(self, t: float) -> list[tuple]:
        return [camview.tile_key(self.states[ci], self.cameras[ci][2], r[2], r[3], now=t, **self._tile_args(ci))
                for ci, r in zip(self._shown, self.rects)]

    def render(self, t: float) -> Image.Image:
        has_hints = any(self._hints)
        layout_key = (has_hints, self._full_index())
        if self._sig is None or self._sig[0] != layout_key:
            self._layout_for(has_hints)
            self._canvas.paste((0, 0, 0), (0, 0, *self.size))
            self._tiles = {}
            self._sig = None
        keys = self._keys(t)
        clock = int(t)
        sel = self.sel if not self.full else None
        sig = (layout_key, self._hints if has_hints else None, tuple(keys), self.alert, self._border_colour(t), clock,
               self.title, self._help, sel, self._banner[:5], self._banner_phase(t))
        if sig == self._sig and self._out is not None:
            return self._out
        k2 = 2 * (HIGHLIGHT + 1)
        for ci, rect, key in zip(self._shown, self.rects, keys):
            if ci == sel and rect[2] > k2 + 16 and rect[3] > k2 + 16:
                # the highlight copy covers this tile completely: leave the canvas alone (it is repainted when the
                # selection moves, because the cached key is dropped here)
                self._tiles.pop(ci, None)
                continue
            if self._tiles.get(ci) != key:
                img = camview.tile(self.states[ci], self.cameras[ci][2], rect[2], rect[3], now=t, **self._tile_args(ci))
                if img.size != (rect[2], rect[3]):   # a tile smaller than camview's minimum: never over its neighbours
                    img = img.crop((0, 0, rect[2], rect[3]))
                self._canvas.paste(img, rect[:2])
                self._tiles[ci] = key
        self._draw_chrome(t, has_hints)
        self._sig = sig
        self._out = self._canvas.copy()
        if sel is not None and sel in self._shown:
            self._draw_highlight(t, sel, self.rects[self._shown.index(sel)])   # on the copy: the canvas stays clean
        if self._banner:
            self._draw_banner(self._out, t)
        if self._help:
            self._draw_help(self._out)                  # on the copy: the canvas keeps the tiles under it
        return self._out

    def _banner_phase(self, t: float) -> int:
        return int(t) % 2 if self._banner and self._banner[3] else 0

    def _draw_banner(self, out: Image.Image, t: float) -> None:
        sev = self._banner[0]
        w, _h = self.size
        f = font(max(16, min(30, _h // 28)), True)
        bh = f.size + 14
        col = {"crit": self.tc["crit"], "warn": self.tc["warn"]}.get(sev, self.tc["info"])
        from ttywall.render.messages import picture_line

        room = w - 2 * BORDER - 24
        line = picture_line(self._banner, lambda s: f.getlength(s) <= room)
        d = ImageDraw.Draw(out)
        x0, y0 = BORDER, HEADER_H + BORDER
        if self._banner_phase(t):
            d.rectangle([x0, y0, w - BORDER - 1, y0 + bh - 1], fill=(0, 0, 0), outline=col, width=3)
            d.text((x0 + 12, y0 + 7), line, font=f, fill=col)
        else:
            d.rectangle([x0, y0, w - BORDER - 1, y0 + bh - 1], fill=col)
            d.text((x0 + 12, y0 + 7), line, font=f, fill=(0, 0, 0) if sev != "info" or self.night else (255, 255, 255))

    def _draw_highlight(self, t: float, ci: int, rect: tuple[int, int, int, int]) -> None:
        """A frame on the chosen tile: amber (as the radar's selection) with a dark line inside it, so it shows on
        any picture, light or dark, and in every theme (the colour is not a theme colour). The tile is drawn again
        inside the frame (smaller), so the frame never covers its caption."""
        x, y, w, h = rect
        k = HIGHLIGHT + 1
        out = self._out
        assert out is not None
        if w > 2 * k + 16 and h > 2 * k + 16:
            args = self._tile_args(ci)
            key = (ci, camview.tile_key(self.states[ci], self.cameras[ci][2], w - 2 * k, h - 2 * k, now=t, **args))
            if self._hl is None or self._hl[0] != key:
                self._hl = (key, camview.tile(self.states[ci], self.cameras[ci][2], w - 2 * k, h - 2 * k, now=t, **args))
            out.paste(self._hl[1], (x + k, y + k))
        d = ImageDraw.Draw(out)
        for j in range(HIGHLIGHT + 1):           # a tile of a few pixels (layout custom, fine grid) gets what fits
            if 2 * j >= w or 2 * j >= h:
                break
            d.rectangle([x + j, y + j, x + w - 1 - j, y + h - 1 - j], outline=self.tc["warn"] if j < HIGHLIGHT else (0, 0, 0))

    def _draw_help(self, out: Image.Image) -> None:
        """The key list as a framed box in the middle of the picture (a picture has no text layer)."""
        w, h = self.size
        f = font(max(14, min(22, h // 40)), False)
        fb = font(f.size, True)
        rows = self._help or ()
        kw = max([f.getlength(k) for k, _ in rows] + [0]) + f.size * 2
        tw = max([f.getlength(x) for _, x in rows] + [0])
        lh = f.size + 8
        bw, bh = min(w - 16, round(kw + tw) + 48), min(h - 16, lh * (len(rows) + 2) + 16)
        x0, y0 = (w - bw) // 2, (h - bh) // 2
        d = ImageDraw.Draw(out)
        d.rectangle([x0, y0, x0 + bw - 1, y0 + bh - 1], fill=(0, 0, 0), outline=(120, 140, 120), width=2)
        d.text((x0 + 24, y0 + 12), "KEYS", font=fb, fill=self.tc["warn"])
        for i, (k, x) in enumerate(rows):
            y = y0 + 12 + lh * (i + 2)
            if y + lh > y0 + bh:
                break
            d.text((x0 + 24, y), k, font=fb if not x else f, fill=self.tc["warn"])
            d.text((x0 + 24 + kw, y), x, font=f, fill=(200, 215, 200))

    def _draw_chrome(self, t: float, has_hints: bool) -> None:
        w, h = self.size
        d = ImageDraw.Draw(self._canvas)
        d.rectangle([0, 0, w - 1, HEADER_H + BORDER - 1], fill=(0, 0, 0))
        col = self._border_colour(t)
        for k in range(BORDER):                      # border: the alert colour, or none
            d.rectangle([k, k, w - 1 - k, h - 1 - k], outline=col or (0, 0, 0))
        if col and self.night and not self.alert[0]:
            from ttywall.render.gfx.studioclock import dash_border
            dash_border(d, self.size, BORDER)
        crit, warn, muted, unknown = self.alert
        f = font(15, True)
        d.text((BORDER + 4, BORDER + 2), self.title[:40], font=f, fill=(200, 215, 200))
        parts = []
        if crit:
            parts.append((f"CRIT {crit}", self.tc["crit"]))
        if warn:
            parts.append((f"WARN {warn}", self.tc["warn"]))
        if unknown:
            parts.append((f"? {unknown}", GREY))
        if not parts:
            parts.append(("ALL OK", self.tc["ok"]))
        if muted:
            parts.append(("MUTED", GREY))
        try:
            clock = datetime.fromtimestamp(t, ZoneInfo(self.tz)).strftime("%H:%M:%S")
        except Exception:  # noqa: BLE001
            clock = "--:--:--"
        x = w - BORDER - 6
        d.text((x, BORDER + 2), clock, font=f, fill=(200, 215, 200), anchor="ra")
        x -= int(f.getlength(clock)) + 18
        for text, c in reversed(parts):
            d.text((x, BORDER + 2), text, font=f, fill=c, anchor="ra")
            x -= int(f.getlength(text)) + 14
        if has_hints:
            items, note, message = self._hints
            line = "  ".join(f"{k} {lab}" for k, lab, *_ in items)
            if note:
                line = f"{note}  {line}"
            if message:
                line = f"{message}   {line}"
            fy = h - BORDER - self._foot
            d.rectangle([BORDER, fy, w - BORDER - 1, h - BORDER - 1], fill=(0, 0, 0))
            d.text((BORDER + 6, fy + 3), line[:max(10, (w - 24) // 8)], font=font(13), fill=(150, 170, 150))
