"""The core ``graph`` widget (#319): time series a source published (``view.series``) as a mirrored traffic graph.

Any source can offer it: ``Plugin.widgets["graph"] = GraphWidget``. Options (``options_schema``): ``title``,
``hours`` (range shown, default 24), the series names ``down``, ``up``, ``down_peak``, ``up_peak``, ``latency``,
``latency_max``, ``loss`` (defaults ``wan.rx`` ... as the ``unifi`` source publishes them; an empty name turns a part
off), ``ip`` (fact keys of the WAN addresses shown in the header, comma separated, default ``wan/ip,wan2/ip``; empty =
none), ``link`` (the name before the address in the subtitle, default ``WAN``), ``subtitle`` (free text that replaces the whole subtitle, default empty = built), ``stats`` (the big-number row), ``strip`` (the latency strip) and ``pixels`` (``auto`` | ``off``).

On a graphics display whose client shows pixel boxes it is a ``PixelBox``: the picture of ``render.gfx.graphpic``,
redrawn only when the data changes or the minute ticks. Everywhere else (text displays, the mirror, ``/view``) it
draws the same structure in cells: big digits, a half-block mirrored graph, a latency line; from 40x8 up.
"""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.core.state import SourceView
from ttywall.plugins.base import SizeHints
from ttywall.render import widgets as W
from ttywall.render.bignum import big_number, big_size, fit_best
from ttywall.render.cells import Canvas
from ttywall.render.raster import PixelCanvas
from ttywall.render.term import TermProfile

PARTS = ("down", "up", "down_peak", "up_peak", "latency", "latency_max", "loss")
DEFAULT_SERIES = {"down": "wan.rx", "up": "wan.tx", "down_peak": "wan.rx_max", "up_peak": "wan.tx_max",
                  "latency": "wan.latency", "latency_max": "wan.latency_max", "loss": "wan.loss"}
PIXELS = ("auto", "off")
DEFAULT_IP = "wan/ip,wan2/ip"

OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "title": {"type": "string", "maxLength": 40, "default": "INTERNET", "title": "Title"},
        "hours": {"type": "number", "minimum": 0.5, "maximum": 168, "default": 24, "title": "Range (hours)"},
        "stats": {"type": "boolean", "default": True, "title": "Big numbers"},
        "strip": {"type": "boolean", "default": True, "title": "Latency strip"},
        "pixels": {"enum": list(PIXELS), "default": "auto", "title": "Pixels",
                   "description": "auto: drawn in pixels on graphics displays that support it; off: always text"},
        "link": {"type": "string", "maxLength": 20, "default": "WAN", "title": "Link name",
                 "description": "the name before the address in the subtitle (WAN, Fibre, Backup line); empty = none"},
        "subtitle": {"type": "string", "maxLength": 80, "default": "", "title": "Subtitle",
                     "description": "free text instead of the built subtitle (link, address, range, averages); empty = built as usual"},
        "ip": {"type": "string", "maxLength": 128, "default": DEFAULT_IP, "title": "WAN address facts",
               "description": "fact keys of the source shown as the WAN address in the header, comma separated; empty = none"},
        **{p: {"type": "string", "maxLength": 64, "default": DEFAULT_SERIES[p], "title": f"Series: {p.replace('_', ' ')}",
               "description": "name of the series the source published; empty = not shown"} for p in PARTS},
    },
}


class GraphWidget:
    options_schema = OPTIONS_SCHEMA

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.title = str(o.get("title", "INTERNET"))[:40]
        try:
            self.hours = min(168.0, max(0.5, float(o.get("hours", 24))))
        except (TypeError, ValueError):
            self.hours = 24.0
        self.stats = bool(o.get("stats", True))
        self.strip = bool(o.get("strip", True))
        px = o.get("pixels", "auto")
        px = "off" if px is False else str(px)  # YAML reads an unquoted ``off`` as false
        self.pixels = px if px in PIXELS else "auto"
        self.link = "".join(ch for ch in str(o.get("link", "WAN") or "") if ch.isprintable())[:20].strip()
        self.subtitle = "".join(ch for ch in str(o.get("subtitle", "") or "") if ch.isprintable())[:80].strip()
        self.names = {p: str(o.get(p, DEFAULT_SERIES[p])) for p in PARTS}
        ip = o.get("ip", DEFAULT_IP)
        self.ip_facts = tuple(k.strip() for k in str(ip or "").split(",") if k.strip())[:4]

    # -- data ------------------------------------------------------------------------------------------------
    def _pts(self, view: SourceView, part: str) -> tuple[tuple[float, float], ...]:
        s = view.series.get(self.names[part]) if self.names[part] else None
        return s.points if s is not None else ()

    def _ips(self, view: SourceView) -> str:
        """The WAN addresses the source has as facts (``wan/ip``, ``wan2/ip``), printable characters only."""
        out = []
        for k in self.ip_facts:
            v = view.facts.get(k)
            if v:
                v = "".join(ch for ch in str(v) if ch.isprintable())[:45]
                if v and v not in out:
                    out.append(v)
        return "  ".join(out)

    def data(self, view: SourceView, tz: str | None = None) -> Any:
        from ttywall.render.gfx import graphpic as G

        d = G.GraphData(title=self.title, tz=tz or view.tz, stats=self.stats, strip=self.strip)
        got = {p: self._pts(view, p) for p in PARTS}
        newest = max((pts[-1][0] for pts in got.values() if pts), default=0.0)
        lo = newest - self.hours * 3600
        for p, pts in got.items():
            setattr(d, p, tuple(x for x in pts if x[0] >= lo))
        main = d.down or d.up
        if len(main) >= 2:
            d.step = G.typical_step(main) or 300.0
        hrs = self.hours
        span = f"{hrs:g} h"
        ip = self._ips(view)
        d.span = span
        head = "  ".join(x for x in (self.link, ip) if x)
        d.subtitle = f"{head + '  ·  ' if head else ''}last {span}  ·  {max(1, round(d.step / 60))} min averages"
        if self.subtitle:
            d.subtitle = self.subtitle
        d.updated = "updated " + W.format_hhmm(view.now, view.tz)
        return d

    def has_data(self, view: SourceView) -> bool:
        return any(self._pts(view, p) for p in ("down", "up"))

    # -- pixels ----------------------------------------------------------------------------------------------
    def pixel_state(self, view: SourceView, env: Any, now: float) -> Any:
        if self.pixels == "off" or not self.has_data(view):
            return None
        last = tuple((self.names[p], len(pts), pts[-1][0] if pts else 0, pts[-1][1] if pts else 0)
                     for p in PARTS for pts in (self._pts(view, p),))
        return (last, self._ips(view), int(view.now // 60), env.timezone, self.title, self.link, self.subtitle, self.hours, self.stats, self.strip, env.colours)

    def render_pixels(self, view: SourceView, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx import graphpic as G

        d = self.data(view, env.timezone)
        d.colours = dict(env.colours)
        return G.draw(w, h, d)

    # -- cells -----------------------------------------------------------------------------------------------
    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if canvas.w < 1 or canvas.h < 1:
            return
        if not self.has_data(view):
            canvas.text(0, 0, "no graph data yet", W.C_GREY)
            return
        from ttywall.render.gfx import graphpic as G

        d = self.data(view)
        s = G.stats_of(d)
        w, h = canvas.w, canvas.h
        unit = str(s["unit"])

        def num(v: Any) -> str:
            return "--" if v is None else G.fmt_num(float(v))

        y = 0
        gl = caps.glyphs
        big = self.stats and h >= 26 and w >= 56
        if h >= 12 and w >= 44:
            canvas.text(0, 0, d.title, W.C_WHITE, bold=True, max_w=w)
            upd = d.updated
            canvas.text(len(d.title) + 2, 0, d.subtitle, W.C_DIM, max_w=max(0, w - len(d.title) - 2 - len(upd) - 3))
            canvas.text(max(0, w - len(upd)), 0, upd, W.C_DIM)
            y = 1
        if big:
            cols = [("DOWNLOAD now", num(s["down_now"]), unit, W.C_CYAN, f"peak {num(s['down_peak'])} avg {num(s['down_avg'])}"),
                    ("UPLOAD now", num(s["up_now"]), unit, W.C_AMBER, f"peak {num(s['up_peak'])} avg {num(s['up_avg'])}"),
                    ("LATENCY", "--" if s["lat_now"] is None else f"{float(s['lat_now']):.0f}", "ms", W.C_LIGHTGREEN,
                     f"max {float(s['lat_max']):.0f} ms loss {float(s['loss_max']):.1f}%" if d.latency or d.loss else "not measured"),
                    (f"TRANSFERRED {d.span}", f"{float(s['gb_down']):.0f}", "GB", W.C_WHITE, f"{float(s['gb_up']):.1f} GB up")]
            cw = w // 4
            k, style = fit_best(max((c[1] for c in cols), key=len), max(1, cw - len(unit) - 2), 9, gl, 3)
            if k:
                bh = big_size("0", gl, k, style)[1]
                for i, (lab, val, un, col, sub) in enumerate(cols):
                    x = i * cw
                    canvas.text(x, y, lab, W.C_DIM, max_w=cw - 1)
                    bw, _ = big_number(canvas.sub(x, y + 1, cw - 1, bh), 0, 0, val, col, k, style=style)
                    canvas.text(x + bw + 1, y + bh, un, col, max_w=max(0, cw - 1 - bw - 1))
                    canvas.text(x, y + 1 + bh, sub, W.C_DIM, max_w=cw - 1)
                y += bh + 2
        elif h >= 4:
            line = (f"down {num(s['down_now'])}  up {num(s['up_now'])} {unit}"
                    f"  lat {'--' if s['lat_now'] is None else format(float(s['lat_now']), '.0f')} ms")
            canvas.text(0, y, line, W.C_CYAN, bold=True, max_w=w)
            y += 1
        strip = 1 if (self.strip and h - y >= 6 and d.latency) else 0
        gh = h - y - strip
        if gh >= 2:
            labels = gh >= 8 and w >= 30
            self._cells_graph(canvas, caps, d, 0, y, w, gh - 1 if labels else gh, s)
            if labels:
                self._cells_time_axis(canvas, d, y + gh - 1, w)
        if strip:
            lw = max(1, w - 30)
            lat, ticks = self._strip_columns(d, min(lw, w), G.LOSS_MIN)
            W.spark(canvas, 0, h - 1, len(lat), lat, W.C_LIGHTGREEN)
            for i in ticks:
                canvas.text(i, h - 1, "!", W.C_RED, bold=True)
            raw = [v for _t, v in d.latency]
            txt = f"{min(raw):.0f}-{max(raw):.0f} ms" + (" ! = loss" if ticks else "")
            if w > lw + 4:
                canvas.text(lw + 1, h - 1, txt, W.C_DIM, max_w=w - lw - 1)

    @staticmethod
    def _strip_columns(d: Any, n: int, loss_min: float) -> tuple[list[float], list[int]]:
        """The latency strip over the whole range in ``n`` columns (the highest value of each column, as the picture
        has it) and the columns with packet loss (a loss point at or above ``loss_min`` falls in that column)."""
        pts = list(d.latency)
        ta, tb = pts[0][0], pts[-1][0]
        if len(pts) <= n or tb <= ta:
            pts, half = pts[-n:], d.step / 2               # one point per column
            lost = [t for t, v in d.loss if v >= loss_min]
            return [v for _t, v in pts], [i for i, (t, _v) in enumerate(pts) if any(abs(t - lt) <= half for lt in lost)]

        def at(t: float) -> int:
            return min(n - 1, max(0, int((t - ta) / (tb - ta) * n)))
        out: list[float | None] = [None] * n
        for t, v in pts:
            c = at(t)
            out[c] = v if out[c] is None else max(out[c], v)
        prev = pts[0][1]
        for c in range(n):                                   # a column without a point keeps the one before it
            prev = out[c] if out[c] is not None else prev
            out[c] = prev
        half = d.step / 2
        ticks = sorted({at(t) for t, v in d.loss if v >= loss_min and ta - half <= t <= tb + half})
        return [float(v) for v in out if v is not None], ticks

    @staticmethod
    def _cells_time_axis(canvas: Canvas, d: Any, y: int, w: int) -> None:
        """A time label (HH:MM, local time) at every third hour under the graph, as the picture has them."""
        from datetime import datetime
        from zoneinfo import ZoneInfo

        pts = [p for sr in (d.down, d.down_peak, d.up, d.up_peak) for p in sr]
        if not pts:
            return
        t0, t1 = min(t for t, _ in pts), max(t for t, _ in pts)
        if t1 <= t0:
            return
        try:
            tz = ZoneInfo(d.tz)
        except Exception:  # noqa: BLE001 - an unknown zone name: UTC
            tz = ZoneInfo("UTC")
        gw = max(1, w - 6) if w > 20 else w
        end = -1
        for t in range((int(t0 // 3600) + 1) * 3600, int(t1) + 1, 3600):
            hr = datetime.fromtimestamp(t, tz)
            if hr.hour % 3:
                continue
            x = round((t - t0) / (t1 - t0) * (gw - 1)) - 2
            x = max(0, min(x, gw - 5))
            if x <= end:  # a label needs the room of the one before it
                continue
            canvas.text(x, y, hr.strftime("%H:%M"), W.C_DIM, max_w=5)
            end = x + 5

    @staticmethod
    def _cells_graph(canvas: Canvas, caps: TermProfile, d: Any, x: int, y: int, w: int, h: int, s: Mapping[str, Any]) -> None:
        from ttywall.render.gfx import graphpic as G

        gw = max(1, w - 6) if w > 20 else w                 # room for the axis labels on the right
        pc = PixelCanvas(gw, h, caps.glyphs)
        pw, ph = pc.pw, pc.ph
        axis = int(ph * 0.65)
        pts = [p for sr in (d.down, d.down_peak, d.up, d.up_peak) for p in sr]
        t0, t1 = min(t for t, _ in pts), max(t for t, _ in pts)
        span = max(1.0, t1 - t0)
        div = float(s["div"])
        dmax = G.nice_max(max((v for sr in (d.down, d.down_peak) for _t, v in sr), default=0) / div)
        umax = G.nice_max(max((v for sr in (d.up, d.up_peak) for _t, v in sr), default=0) / div)

        def col(sr: Any, i: int) -> list[float]:
            """The series value at each pixel column (the nearest point at or before it)."""
            out = [0.0] * pw
            j = 0
            reach = 1.5 * G.typical_step(sr) if len(sr) > 1 else span    # further away is a gap
            for cx in range(pw):
                t = t0 + span * cx / max(1, pw - 1)
                while j + 1 < len(sr) and sr[j + 1][0] <= t:
                    j += 1
                out[cx] = sr[j][1] if sr and -reach <= t - sr[j][0] <= reach else 0.0
            return out

        for sr, peak, c, up in ((d.down, d.down_peak, W.C_CYAN, False), (d.up, d.up_peak, W.C_AMBER, True)):
            mx = (umax if up else dmax) * div
            room = (ph - 1 - axis) if up else axis
            avg, top = col(sr, 0), col(peak, 1) if peak else col(sr, 0)
            for cx in range(pw):
                for v, pri in ((top[cx], 0), (avg[cx], 1)):
                    n = min(room, round(v / mx * room))
                    for k in range(1, n + 1):
                        pc.set(cx, axis + k if up else axis - k, c, pri)
        for cx in range(pw):
            if pc.get(cx, axis) < 0:
                pc.set(cx, axis, W.C_DIM, 0)
        pc.flush(canvas.sub(x, y, gw, h))
        if gw < w:
            lab = w - gw
            canvas.text(x + gw, y, f"{dmax:g}"[:lab - 1], W.C_DIM, max_w=lab)
            canvas.text(x + gw, y + h - 1, f"{umax:g}"[:lab - 1], W.C_DIM, max_w=lab)
            canvas.text(x + gw, y + max(0, axis // pc.vpc), s["unit"][:lab], W.C_DIM, max_w=lab)


GraphWidget.size_hints = SizeHints((40, 8), (100, 30), None, "both")
