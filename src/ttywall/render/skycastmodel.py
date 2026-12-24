"""What the ``skycast`` boxes show (#896). Hashable, so a box is drawn again only when what it shows changes. Pure: no
Pillow, no I/O. The hourly cells are those of the Tonight page (``tonightmodel.conditions``)."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from ttywall.render import tonightmodel as M
from ttywall.render.satmodel import clean

HOUR = 3600


@dataclass(frozen=True)
class Stamp:
    """The line every box must show: how old the forecast is and who it is from."""

    age: str
    old: bool
    credit: str


@dataclass(frozen=True)
class Hours:
    stamp: Stamp
    labels: tuple[str, ...] = ()                                    # the hour of each column, the first is this hour
    rows: tuple[tuple[str, str, tuple[M.Cell, ...]], ...] = ()      # (key, unit, cells)
    notes: tuple[tuple[str, str], ...] = ()                         # (key, a second value) of the first hour


@dataclass(frozen=True)
class Night:
    name: str
    hours: tuple[tuple[int, str, bool], ...]      # (hours after 18:00, good|bad|unknown, over)
    phrase: tuple[str, ...]                       # the parts of the text version's line, the most important first
    good: int                                     # good hours still to come


@dataclass(frozen=True)
class Outlook:
    stamp: Stamp
    nights: tuple[Night, ...] = ()
    ticks: tuple[str, str, str] = ("18", "00", "06")
    now: float | None = None                      # hours after 18:00, while tonight's night runs


def _stamp(view: Any, now: float) -> Stamp:
    updated = M._num(view.facts.get("updated"))
    age = None if updated is None else max(0.0, now - updated)
    old = view.status.state.value != "fresh" or (age is not None and age >= M.OLD_AFTER)
    text = "forecast age unknown" if age is None else \
        f"forecast {int(age // 60)} min old" if age < 5400 else f"forecast {int(age // HOUR)} h old"
    return Stamp(text, old, clean(view.facts.get("credit"), 60))


def hours(view: Any, now: float, *, server_tz: str = "UTC", twelve: bool = False, count: int = 24) -> Hours:
    """``count`` hours from the running one; an hour the forecast does not have is unknown."""
    f = view.facts
    clock = M._Clock(M.zone(str(f.get("tz") or "") or server_tz), twelve)
    hourly = f.get("hourly") or {}
    times = [int(t) for t in M._column(hourly, "t") if M._num(t) is not None]
    first = next((t for t in times if t <= now < t + HOUR), int(now // HOUR) * HOUR)
    cond = M.conditions(view, now, first, first + count * HOUR, (), clock, full=True)
    keys = {"Cloud": "cloud", "Seeing": "seeing", "Transparency": "transparency", "Jet stream": "jet", "Wind": "wind",
            "Dew margin": "dew"}
    rows = tuple((keys[label], unit.split(" at ")[0], cells) for label, unit, cells in cond.rows)
    notes: list[tuple[str, str]] = []
    if count == 1 and first in times:
        i = times.index(first)

        def at(key: str) -> float | None:
            col = M._column(hourly, key)
            return M._num(col[i]) if i < len(col) else None

        layers = [(word, at(key)) for word, key in (("low", "cloud_low"), ("mid", "cloud_mid"), ("high", "cloud_high"))]
        if any(v is not None for _, v in layers):
            notes.append(("cloud", "  ".join(f"{w} {'?' if v is None else f'{v:.0f}'}" for w, v in layers)))
        if at("gust") is not None:
            notes.append(("wind", f"gusts {at('gust'):.0f}"))
        if at("rh") is not None:
            notes.append(("dew", f"humidity {at('rh'):.0f}%"))
    return Hours(_stamp(view, now), tuple(clock.hour(first + i * HOUR) for i in range(count)), rows, tuple(notes))


def outlook(view: Any, widget: Any, now: float) -> Outlook:
    """``widget``: the ``skycast.outlook`` widget, whose nights and words the picture shows."""
    view = replace(view, now=now)
    hourly = view.facts["hourly"]
    evening = (widget.local(view, now) - timedelta(hours=6)).date()
    nights, mark = [], None
    for day, idx in widget.night_indices(view):
        cells, good = [], 0
        for i in idx:
            t, ok = hourly["t"][i], hourly["ok"][i]
            over = t + HOUR <= now
            good += ok is True and not over
            cells.append(((widget.local(view, t).hour - 18) % 24, "unknown" if ok is None else "good" if ok else "bad",
                          over))
            if t <= now < t + HOUR:      # in ten minute steps: nothing to redraw in between
                mark = cells[-1][0] + int((now - t) // 600) / 6
        name = "Tonight" if day == evening else day.strftime("%A")
        nights.append(Night(name, tuple(cells), tuple(widget.describe(view, idx).split("; ")), good))
    base = datetime(2000, 1, 1, 18)
    ticks = tuple(f"{d.hour % 12 or 12} {'AM' if d.hour < 12 else 'PM'}" if widget.twelve(view) else f"{d.hour:02d}"
                  for d in (base, base + timedelta(hours=6), base + timedelta(hours=12)))
    return Outlook(_stamp(view, now), tuple(nights), ticks, mark)
