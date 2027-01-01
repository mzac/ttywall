"""The picture page (scene ``picture``, #815; docs/plugins/picture.md): one still picture from a source with photos.

``earth`` (the ``picture`` source's Earth presets): the disc at the left and, at the right, when it was taken, where the
Sun stood, and small earlier pictures. ``full``: the picture alone with one caption line. Both keep the last good
picture and say how old it is; a picture older than the source's limit is marked old. The pictures come from the
``PhotoHub`` (``picture_set``, memory only), are scaled once per size and are put on the page at the display's own
pixels. Pillow only, no I/O."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Hashable

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from ttywall.core.astro import sun_point
from ttywall.core.state import SourceState
from ttywall.plugins._picture import age_text, is_old, stamp_word, taken_of
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.transitmodel import zone

EARTH_BOX = (152, 96, 944, 944)          # reference units: x, y, width, height of the picture beside the panel
FULL_BOX = (0, 0, 1920, 1040)
PANEL = 1236
THUMB = 132                              # the small earlier pictures: diameter, and the steps of their grid
THUMB_STEP_X = 170
THUMB_STEP_Y = 218
GEO_RADIUS, EARTH_RADIUS = 42164.0, 6378.0
GEO_HALF_ANGLE = 0.151872                # radians from the middle to the edge of a GOES full-disk picture


@dataclass(frozen=True)
class Model:
    note: str                            # what to say instead of a picture ("" when there is one)
    layout: str                          # earth | full
    preset: str
    caption: str
    credit: str
    satellite: str
    taken: float | None
    age: str
    every: float
    old: bool
    down: bool                           # the source is not fresh, or the current picture cannot be had
    since: str                           # "14:05" when ``down``
    picture: str                         # the shown photo's id
    view: tuple[float, float] | None     # latitude, longitude below the camera
    thumbs: tuple[tuple[str, float, bool, bool], ...]    # (id, taken, ready, is the one shown)
    history: bool
    frames: int
    stamp: str                           # "taken", or "published" when only the file's own time is known


def night_share(view: tuple[float, float], sun: tuple[float, float]) -> float:
    """The share of the visible disc that is dark: ``(1 - cos(angle between camera and Sun)) / 2``."""
    (a, b), (c, d) = (map(math.radians, view)), (map(math.radians, sun))
    cos = math.sin(a) * math.sin(c) + math.cos(a) * math.cos(c) * math.cos(b - d)
    return (1 - max(-1.0, min(1.0, cos))) / 2


def sun_on_disc(longitude: float, sun: tuple[float, float]) -> tuple[float, float] | None:
    """Where the point under the Sun appears in a full-disk picture of a satellite over ``longitude``: ``(x, y)`` from
    -1 to 1, y upwards; None when it is on the far side."""
    la, dl = math.radians(sun[0]), math.radians(sun[1] - longitude)
    depth = EARTH_RADIUS * math.cos(la) * math.cos(dl)
    if depth <= EARTH_RADIUS ** 2 / GEO_RADIUS * 1.05:
        return None
    x = math.atan2(EARTH_RADIUS * math.cos(la) * math.sin(dl), GEO_RADIUS - depth)
    y = math.atan2(EARTH_RADIUS * math.sin(la), GEO_RADIUS - depth)
    return x / GEO_HALF_ANGLE, y / GEO_HALF_ANGLE


def place(lat: float, lon: float) -> str:
    lon = (lon + 180) % 360 - 180
    return f"{abs(lat):.0f}° {'N' if lat >= 0 else 'S'}  {abs(lon):.0f}° {'E' if lon >= 0 else 'W'}"


def cropped(img: Image.Image, crop: tuple[float, float, float, float] | None) -> Image.Image:
    if crop is None:
        return img
    x, y, w, h = crop
    left, top = round(img.width * x / 100), round(img.height * y / 100)
    return img.crop((left, top, max(left + 1, round(img.width * (x + w) / 100)),
                     max(top + 1, round(img.height * (y + h) / 100))))


def scaled(img: Image.Image, w: int, h: int, fit: str) -> Image.Image:
    """``fit``: the whole picture inside w x h (its own size is the result's). ``fill``: exactly w x h."""
    k = (max if fit == "fill" else min)(w / img.width, h / img.height)
    size = (max(1, round(img.width * k)), max(1, round(img.height * k)))
    out = img.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0)
    if fit == "fill" and size != (w, h):
        x, y = (size[0] - w) // 2, (size[1] - h) // 2
        out = out.crop((x, y, x + w, y + h))
    return out


class PictureScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", fit: str = "fit",
                 crop: tuple | None = None, background: str = "black", layout: str = "auto", tz: str = "UTC",
                 hour_format: str = "24h", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title)
        self.fit, self.crop, self.background, self.layout = fit, crop, background, layout
        self.tz, self.hour_format = zone(tz), hour_format
        self.state: Any = None
        self.scalings = 0                    # how often a picture was scaled (once per picture and size)
        self._scaled: dict[tuple, Image.Image] = {}
        self._images: dict[str, Any] = {}    # photo id -> decoded picture, of the current model

    def set_pictures(self, state: Any) -> None:
        """The hub's ``PictureState`` (None: there is no such source)."""
        self.state = state
        self._model_key = None

    # ---- what is shown
    def _when(self, epoch: float) -> datetime:
        try:
            return datetime.fromtimestamp(epoch, self.tz)
        except (ValueError, OverflowError, OSError):
            return datetime.fromtimestamp(0, self.tz)

    def _clock_text(self, d: datetime) -> str:
        return P.clock_label(d, self.hour_format)

    def model(self, view: Any, t: float) -> Hashable:
        s = self.state
        facts = view.facts if view is not None else {}
        preset = str(facts.get("preset") or "custom")
        layout = self.layout if self.layout != "auto" else ("full" if preset == "custom" else "earth")
        image = None if s is None else s.image
        shown = None if s is None else s.shown
        note = ""
        if view is None or s is None:
            note = "Source not found"
        elif image is None:
            if s.error or view.status.state is SourceState.FAILED:
                note = "The picture cannot be read"
            elif s.listed and s.current is None:
                note = "No picture"
            else:
                note = "Waiting for the picture"
        # the time of the picture on the screen, which may be an earlier one than the source's current
        taken = (shown.taken or None) if shown is not None else None
        if taken is None and shown is not None and s.current is not None and shown.id == s.current.id:
            taken = taken_of(facts)
        down = view is not None and (view.status.state is not SourceState.FRESH or bool(s and s.error))
        since = ""
        if down:
            stamp = view.status.last_ok or view.status.since
            since = self._clock_text(self._when(stamp)) if stamp else ""
        old = taken is not None and is_old({**facts, "taken": taken}, t)
        lat, lon = facts.get("view_lat"), facts.get("view_lon")
        where = (float(lat), float(lon)) if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) else None
        self._images = {}
        thumbs: list[tuple[str, float, bool, bool]] = []
        history = bool(s and s.history)
        if s is not None and shown is not None:
            rows = [(e.photo, e.image) for e in s.earlier]
            if history and rows and rows[-1][0].id != shown.id:
                rows = [*rows[-7:], (shown, image)]
            for photo, small in rows:
                here = photo.id == shown.id
                if here and small is None:
                    small = image
                self._images[photo.id] = small
                thumbs.append((photo.id, photo.taken, small is not None, here))
            if history and len(thumbs) < 2:
                thumbs = []
        if image is not None:
            self._images[""] = image
        age = "" if taken is None else age_text(t - taken)
        return Model(note, layout, preset, str(facts.get("caption") or ""), str(facts.get("credit") or ""),
                     str(facts.get("satellite") or ""), taken, age, float(facts.get("every") or 600), old, down, since,
                     "" if shown is None or image is None else shown.id, where, tuple(thumbs), history,
                     int(facts.get("frames") or 1), stamp_word(facts))

    # ---- parts
    def parts(self, m: Model) -> list:
        minute = int(self._now // 60)
        out: list = []
        if m.layout == "full":
            if m.note:
                out.append(("note", (0, 400, 1920, 240), m.note, lambda c: self._note(c, m, 960, 520)))
            out.append(("caption", (0, 1040, 1920, 40), (m.caption, m.credit, m.stamp, m.taken, m.age, m.old, m.down, m.since),
                        lambda c: self._caption(c, m)))
            return out
        out.append(("head", (0, 0, 1920, 96), (minute, self.alert[:2], self.alert[3], m.preset, m.caption, m.satellite, m.view,
                                               m.old, m.down, bool(m.note)),
                    lambda c: self._head(c, m, minute * 60.0)))
        if m.note:
            out.append(("note", (152, 400, 944, 240), m.note, lambda c: self._note(c, m, 624, 520)))
        out.append(("taken", (1216, 140, 704, 200), (m.taken, m.stamp, m.age, m.every, m.preset, m.old, m.down, m.since, m.note),
                    lambda c: self._taken(c, m)))
        out.append(("sun", (1216, 372, 704, 120), (m.taken, m.view, m.preset), lambda c: self._sun(c, m)))
        if m.thumbs:
            out.append(("thumbs", (1216, 524, 704, 510), (m.thumbs, m.history, m.down, m.old),
                        lambda c: self._thumb_words(c, m)))
        out.append(("foot", (0, 1040, 1920, 40), (m.preset, m.credit), lambda c: self._foot(c, m)))
        return out

    def _head(self, c: wx.C, m: Model, t: float) -> None:
        now = self._when(t)
        right = c.clock_block(self._clock_text(now), f"{now:%A}", f"{now.day} {now:%B %Y}", 56, 32, 56) - 24
        crit, warn, _muted, unknown = self.alert
        for level, n, word in (("unknown", unknown, "unknown"), ("warn", warn, "warning"), ("crit", crit, "critical")):
            if n:
                right -= P.badge(c, right, 40, level, f"{n} {word}", 14, anchor="r") + 10
        goes = m.preset.startswith("goes")
        title = P.fit(c, self.title or ("Earth now" if goes else "The Earth" if m.preset == "epic" else m.caption), 40, 640, True)
        c.text(32, 54, title, 40, wx.TXT, bold=True)
        x = 32 + c.tw(title, 40, True) + 20
        if m.down:
            word, colour = "Not updated", wx.UNKNOWN
        elif m.old:
            word, colour = "Old", wx.AMBER
        elif m.note:
            word, colour = "Waiting", wx.UNKNOWN
        else:
            word, colour = ("Live" if goes else "Latest"), wx.LIVE
        c.circle(x + 7, 40, 7, fill=colour)
        if m.down or m.old:
            c.circle(x + 7, 40, 3.5, fill=wx.BG)       # a ring: not only the colour says it
        x += 22 + c.caps(x + 22, 47, word, 16, colour) + 18
        info = ""
        if goes and m.view:
            info = f"{m.satellite}  ·  full disc  ·  from 35 786 km above {place(*m.view).split('  ')[1]}"
        elif m.preset == "epic":
            info = "DSCOVR  ·  full disc  ·  from about 1.5 million km"
        if info:
            c.text(x, 48, P.fit(c, info, 18, right - x), 18, wx.LABEL)

    def _note(self, c: wx.C, m: Model, x: float, y: float) -> None:
        bad = "cannot" in m.note or "not found" in m.note
        P.sev_glyph(c, x, y - 62, 44, "unknown" if bad else "info", bg=wx.BG)
        c.text(x, y, m.note, 32, wx.SOFT, anchor="ms")

    def _taken(self, c: wx.C, m: Model) -> None:
        x = PANEL
        c.caps(x, 176, f"Picture {m.stamp}", 17)
        if m.taken is None:
            c.text(x, 270, "–", 112, wx.DIM)
            if not m.note:
                c.text(x, 322, "The server does not say how old it is", 24, wx.SOFT)
            return
        d = self._when(m.taken)
        hero = self._clock_text(d)
        colour = wx.AMBER if m.old else wx.TXT
        w = c.text(x - 4, 278, hero, 112, colour)
        c.text(x + w + 14, 278, d.tzname() or "", 40, wx.LABEL)
        if m.old:
            P.badge(c, 1888, 170, "warn", "old", 16, anchor="r", bg=wx.BG)
        every = int(m.every // 60)
        if m.down:
            line = f"{m.age}  ·  not updated" + (f" since {m.since}" if m.since else "")
        elif m.preset.startswith("goes"):
            line = f"{m.age}  ·  a new one every {every} minutes"
        else:
            line = f"{d.day} {d:%B %Y}  ·  {m.age}"
        c.text(x, 322, P.fit(c, line, 24, 652), 24, wx.AMBER if m.down else wx.SOFT)

    def _sun(self, c: wx.C, m: Model) -> None:
        if m.taken is None or m.preset == "custom":
            return
        x, sun = PANEL, sun_point(m.taken)
        c.caps(x, 398, "The Sun was overhead at", 17)
        wx.icon_sun(c, x + 26, 448, 50)
        c.text(x + 66, 465, place(*sun), 46, wx.TXT)
        if m.view is None:
            return
        x += 452
        if m.preset.startswith("goes"):
            c.caps(x, 398, "Night covers", 17)
            w = c.text(x - 3, 465, f"{night_share(m.view, sun) * 100:.0f}", 46, wx.TXT)
            c.text(x - 3 + w + 8, 465, "% of it", 24, wx.LABEL)
        else:
            c.caps(x, 398, "Centred on", 17)
            where = place(*m.view)
            c.text(x - 2, 465, where, c.fit(where, 36, 200), wx.TXT)

    @staticmethod
    def _spot(k: int) -> tuple[float, float]:
        return PANEL + 70 + (k % 4) * THUMB_STEP_X, 664 + (k // 4) * THUMB_STEP_Y

    def _thumb_words(self, c: wx.C, m: Model) -> None:
        c.caps(PANEL, 556, "The last 24 hours" if m.history else "The same day", 17)
        note = "since this page is up" if m.history else f"{len(m.thumbs)} of {m.frames} pictures"
        c.caps(1888, 556, note, 13, wx.DIM, anchor="r", bold=False)
        for k, (_id, taken, ready, here) in enumerate(m.thumbs[:8]):
            x, y = self._spot(k)
            if not ready:
                c.circle(x, y, THUMB / 2, fill=wx.TRACK)
            if here:
                c.circle(x, y, THUMB / 2 + 7, outline=P.CYAN, width=2)
            label = self._clock_text(self._when(taken)) if taken else "–"
            if here and m.history and m.preset.startswith("goes") and not (m.down or m.old):
                label = "now"
            c.text(x, y + THUMB / 2 + 38, label, 24, wx.TXT if here else wx.SOFT, anchor="ms", bold=here)

    def _foot(self, c: wx.C, m: Model) -> None:
        if m.preset.startswith("goes"):
            text = ("GOES GeoColor, an experimental service that may pause  ·  the picture as received, with its time "
                    "and age")
        elif m.preset == "epic":
            text = "Published some days after it was taken  ·  the picture as received, with its time and age"
        else:
            text = "The picture as received, with its time and age"
        P.footer(c, text, 24 + 1040)

    def _caption(self, c: wx.C, m: Model) -> None:
        y = 1066
        room = 1856.0
        if m.credit:
            size = c.fit(m.credit, 20, 1200)           # a long credit gets smaller, it is never cut
            room -= c.text(1888, y, m.credit, size, wx.LABEL, anchor="rs") + 32
        x = 32.0
        state = ""
        if m.down:
            state = "not updated" + (f" since {m.since}" if m.since else "")
        elif m.old:
            state = "old"
        if state:
            P.sev_glyph(c, x + 10, y - 7, 20, "unknown" if m.down else "warn", bg=wx.BG)
            w = c.text(x + 28, y, state, 20, wx.AMBER, bold=True)
            x += 28 + w + 24
            room -= 28 + w + 24
        when = ""
        if m.taken is not None:
            d = self._when(m.taken)
            when = f"{m.stamp} {d.day} {d:%b %Y} {self._clock_text(d)} {d.tzname() or ''}  ·  {m.age}"
        text = "  ·  ".join(filter(None, (m.caption, when)))
        c.text(x, y, P.fit(c, text, 20, max(0.0, room)), 20, wx.SOFT)

    # ---- frames
    _now = 0.0

    def render(self, t: float) -> Image.Image:
        self._now = t
        return super().render(t)

    def _made(self, key: tuple, make: Any) -> Image.Image:
        img = self._scaled.get(key)
        if img is None:
            img = self._scaled[key] = make()
            self.scalings += 1
        return img

    def _draw_base(self, model: Any, bar: int) -> Image.Image:
        """The parts, then the pictures at the display's own pixels."""
        out = super()._draw_base(model, bar)
        w, h = self.size[0], max(16, self.size[1] - bar)
        s = min(w / wx.REF_W, h / wx.REF_H)
        ox = (w - max(1, round(wx.REF_W * s))) // 2
        oy = (h - max(1, round(wx.REF_H * s))) // 2
        keep: set[tuple] = set()
        image = self._images.get("")
        if image is not None and not model.note:
            self._put_picture(out, model, image, s, ox, oy, keep)
        if model.layout == "earth":
            d = max(2, round(THUMB * s))
            for k, (pid, _taken, ready, _here) in enumerate(model.thumbs[:8]):
                small = self._images.get(pid)
                if not ready or small is None:
                    continue
                key = (pid, id(small), d)
                keep.add(key)
                tile = self._made(key, lambda small=small: scaled(small, d, d, "fill"))
                mask = Image.new("L", (d * 4, d * 4), 0)
                ImageDraw.Draw(mask).ellipse([0, 0, d * 4 - 1, d * 4 - 1], fill=255)
                x, y = self._spot(k)
                left, top = ox + round(x * s) - d // 2, oy + round(y * s) - d // 2
                tile = ImageChops.lighter(out.crop((left, top, left + d, top + d)), tile)   # no black ring of space
                out.paste(tile, (left, top),
                          mask.resize((d, d), Image.Resampling.LANCZOS))
        self._scaled = {k: v for k, v in self._scaled.items() if k in keep}
        return out

    def _put_picture(self, out: Image.Image, m: Model, image: Any, s: float, ox: int, oy: int, keep: set) -> None:
        bx, by, bw, bh = FULL_BOX if m.layout == "full" else EARTH_BOX
        if m.layout == "full":
            x0, y0, bw_px, bh_px = 0, 0, out.width, max(1, oy + round(bh * s))
        else:
            x0, y0 = ox + round(bx * s), oy + round(by * s)
            bw_px, bh_px = max(1, round(bw * s)), max(1, round(bh * s))
        key = ("", m.picture, id(image), bw_px, bh_px)
        keep.add(key)
        pic = self._made(key, lambda: scaled(cropped(image, self.crop), bw_px, bh_px, self.fit))
        x, y = x0 + (bw_px - pic.width) // 2, y0 + (bh_px - pic.height) // 2
        if m.layout == "full":
            if self.background == "blur" and pic.size != (bw_px, bh_px):
                back = ("back", m.picture, id(image), bw_px, bh_px)
                keep.add(back)
                out.paste(self._made(back, lambda: scaled(cropped(image, self.crop), max(8, bw_px // 8), max(8, bh_px // 8), "fill")
                                     .filter(ImageFilter.GaussianBlur(6)).resize((bw_px, bh_px))
                                     .point(lambda v: v * 2 // 5)), (x0, y0))
            else:
                out.paste(Image.new("RGB", (bw_px, bh_px)), (x0, y0))
            out.paste(pic, (x, y))
            return
        # beside the panel the black of space becomes the page's own background
        box = (x, y, x + pic.width, y + pic.height)
        out.paste(ImageChops.lighter(out.crop(box), pic), box)
        if m.preset.startswith("goes") and m.view and m.taken and self.crop is None and self.fit == "fit":
            at = sun_on_disc(m.view[1], sun_point(m.taken))
            if at is not None:
                px = x + pic.width / 2 * (1 + at[0])
                py = y + pic.height / 2 * (1 - at[1])
                d = ImageDraw.Draw(out)
                r = 9 * s
                d.ellipse([px - r, py - r, px + r, py + r], outline=wx.SUN, width=max(1, round(2.5 * s)))
                d.ellipse([px - 2.5 * s, py - 2.5 * s, px + 2.5 * s, py + 2.5 * s], fill=wx.SUN)
                f = wx._ft("DejaVuSans.ttf", max(9, round(20 * s)))
                label = "Sun overhead"
                left = px + 16 * s + d.textlength(label, font=f) > x + pic.width
                d.text((px - 18 * s if left else px + 18 * s, py), label, font=f, fill=wx.SUN,
                       anchor="rm" if left else "lm", stroke_width=max(1, round(3 * s)), stroke_fill=wx.BG)
