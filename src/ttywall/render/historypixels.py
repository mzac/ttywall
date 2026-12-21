"""The pixel version of the core ``history`` graph (#162): the same rows on one time axis as the text version in
``render/weatherwidgets.py``, drawn as a picture (``render/gfx/historypic.py``) on graphics displays that show pixel
boxes. Text displays, the mirror and ``/view`` keep the block-element text version.

The rows can read several sources, so the layout reads the store once per render (``history_model``) and hands the
result to a ``HistoryPixels`` object; the token is the model itself (hashable, the time axis moves once a minute), so
an unchanged graph costs nothing in the pixel layer. Text from sources and options is sanitised here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ttywall.core.state import SourceView, Store
from ttywall.render import weatherwidgets as WW
from ttywall.render import widgets as W
from ttywall.render.cells import sanitize

MAX_POINTS = 480        # points per row handed to the picture (averaged per time bucket above this)
LEVEL = {W.C_AMBER: 1, W.C_RED: 2}


@dataclass(frozen=True)
class RowModel:
    label: str
    now_txt: str
    level: int                    # -1 no current value (stale or missing), 0 neutral, 1 warn, 2 crit
    pts: tuple[tuple[float, float], ...]
    lo: float
    hi: float
    gap: float                    # seconds without a point that leave the graph empty
    mm: str                       # "max 18.4 @13:12  min 6.1 @05:47" or ""
    style: str
    warn: float | None
    crit: float | None
    below: bool
    live: bool
    empty: str                    # "" with data, else "no data yet" / "no source"


@dataclass(frozen=True)
class HistoryModel:
    rows: tuple[RowModel, ...]
    hours: float
    now_t: float
    tz: str
    age: str
    live: bool


def _thin(pts: Sequence[tuple[float, float]], t0: float, span: float) -> tuple[tuple[float, float], ...]:
    """At most ``MAX_POINTS`` points: the average per time bucket (a bucket without points stays out)."""
    if len(pts) <= MAX_POINTS:
        return tuple((float(t), float(v)) for t, v in pts)
    width = span / MAX_POINTS
    out: list[tuple[float, float]] = []
    acc: dict[int, list[float]] = {}
    order: list[int] = []
    for t, v in pts:
        b = int((t - t0) // width)
        if b not in acc:
            acc[b] = [0.0, 0.0, 0.0]
            order.append(b)
        a = acc[b]
        a[0] += t
        a[1] += v
        a[2] += 1
    for b in order:
        a = acc[b]
        out.append((round(a[0] / a[2], 1), a[1] / a[2]))
    return tuple(out)


def history_model(store: Store, rows: Sequence[Mapping[str, Any]], o: Mapping[str, Any], now: float) -> HistoryModel:
    """What the picture draws, read from the store with the same rules as the text version (scale, staleness, limits,
    min/max with their times)."""
    top = str(o.get("source") or "")
    stale = float(o.get("stale") or WW.STALE_OBS)
    rows = list(rows)[:WW.MAX_ROWS]
    views: list[SourceView | None] = [WW.get_view(store, str(r.get("source") or top)) for r in rows]
    hours = WW.default_hours(views, rows, o)
    now_t = float(int(now // 60) * 60)          # the axis moves once a minute: the picture is redrawn then, not per render
    tz = next((v.tz for v in views if v is not None), "UTC")
    t0, span = now_t - hours * 3600, hours * 3600
    out: list[RowModel] = []
    for r, view in zip(rows, views):
        live = WW.is_live(view, stale)
        pts = WW.row_points(view, r, hours, now_t) if view is not None else []
        unit = ""
        if view is not None:
            unit = sanitize(str(r.get("unit") or (view.facts.get(str(r["unit_fact"])) if r.get("unit_fact") else "") or ""))[:16]
        digits = r.get("digits") if isinstance(r.get("digits"), int) else None
        cur = (WW.num(view.facts.get(str(r["value"]))) if r.get("value") else (pts[-1][1] if pts else None)) if view is not None else None
        shown = cur if live else None
        label = sanitize(str(r.get("label") or r.get("series") or r.get("fact") or ""))[:40]
        now_txt = WW.NO_VALUE if shown is None else f"{WW.fmt_num(shown, digits)} {unit}".rstrip()
        level = -1 if shown is None else LEVEL.get(WW.limit_colour(shown, r.get("thresholds")), 0)
        ext = WW.extremes(pts)
        lo, hi = WW.row_scale(ext, r)
        mm = ""
        if ext is not None:
            mm = (f"max {WW.fmt_num(ext[0][1], digits)} @{W.format_hhmm(ext[0][0], tz)}  "
                  f"min {WW.fmt_num(ext[1][1], digits)} @{W.format_hhmm(ext[1][0], tz)}")
        gaps = sorted(b[0] - a[0] for a, b in zip(pts, pts[1:]))
        th = r.get("thresholds") if live and isinstance(r.get("thresholds"), Mapping) else {}
        out.append(RowModel(
            label=label, now_txt=now_txt, level=level, pts=_thin(pts, t0, span), lo=lo, hi=hi,
            gap=max(3 * (gaps[len(gaps) // 2] if gaps else span), 2 * span / MAX_POINTS), mm=mm,
            style="line" if r.get("style") == "line" else "area",
            warn=WW.num(th.get("warn")), crit=WW.num(th.get("crit")), below=th.get("direction") == "below", live=live,
            empty="" if ext is not None else ("no data yet" if view is not None else "no source")))
    first = views[0] if views else None
    age, _fg = WW.age_line(first, WW.is_live(first, stale))
    return HistoryModel(rows=tuple(out), hours=hours, now_t=now_t, tz=tz, age=age, live=WW.is_live(first, stale))


class HistoryPixels:
    """The pixel box of one ``history`` box: ``pixel_state`` gives the token, ``render_pixels`` the picture (in the gfx
    worker thread; no store access there, only the model read in the render pass)."""

    def __init__(self, options: Mapping[str, Any] | None, model: HistoryModel) -> None:
        o = options or {}
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"
        self.model = model

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off" or not self.model.rows:
            return None
        return ("history", self.model, env.fg, env.bg, env.accent, env.colours)

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx import historypic

        return historypic.draw(w, h, self.model, env)


def pixels_wanted(options: Mapping[str, Any] | None) -> bool:
    px = (options or {}).get("pixels", "auto")
    return not (px is False or px == "off")
