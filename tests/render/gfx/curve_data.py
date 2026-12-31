"""Synthetic curves for the tests of the curve card (#806): the four modes it has, on one page."""
from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo

from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

DAY = 1781308800.0                                  # 2026-06-13 00:00 UTC
NOW = DAY + 13.25 * 3600


def stacked(now: float = NOW, bump: float = 0.0) -> P.Curve:
    """Today and tomorrow by source, a load line on top, the forecast after now. ``bump`` changes the newest value."""
    ts = [DAY + i * 1800 for i in range(97)]
    solar = [max(0.0, 20 * math.sin(math.pi * ((t - DAY) / 3600 % 24 - 6) / 14)) for t in ts]
    solar = [v if 6 <= (t - DAY) / 3600 % 24 <= 20 else 0.0 for t, v in zip(ts, solar)]
    wind = [12 + 4 * math.sin((t - DAY) / 3600 / 6) for t in ts]
    hydro = [4.0] * len(ts)
    load = [48 + 10 * math.sin(((t - DAY) / 3600 - 7) / 24 * 2 * math.pi) for t in ts]
    cut = sum(t <= now for t in ts)

    def part(values: list, colour: tuple, name: str, **kw: object) -> P.Series:
        past = list(zip(ts[:cut], values[:cut]))
        past[-1] = (past[-1][0], past[-1][1] + bump)
        return P.Series(tuple(past), colour, name, tuple(zip(ts[cut:], values[cut:])), **kw)

    return P.Curve((part(hydro, wx.RAIN, "Hydro"), part(wind, wx.COLD, "Wind"), part(solar, wx.SUN, "Solar"),
                    part(load, wx.TXT, "Load", line=True)), DAY, DAY + 2 * 86400, unit="GW", now=now, stacked=True)


def banded() -> P.Curve:
    """Five days of a river level with its typical range and a hole of a few hours."""
    start = NOW - 5 * 86400
    pts = []
    for i in range(5 * 96 + 1):
        t = start + i * 900
        v = 1.3 + 0.1 * math.sin(i / 40) + (max(0, i - 420) / 60) ** 2 * 0.4
        pts.append((t, None if 200 <= i < 230 else round(v, 3)))
    return P.Curve((P.Series(tuple(pts), wx.COLD, "Level"),), start, NOW + 3600 * 6, unit="m", now=NOW, fill=True,
                   band=((start, 0.9, 2.1), (NOW + 3600 * 6, 0.9, 2.1)), low=True, peak=True)


def forecast() -> P.Curve:
    """A temperature with a forecast, day and night, 12-hour labels."""
    ts = [DAY + i * 3600 for i in range(25)]
    v = [14 - 6 * math.cos((i - 3) / 24 * 2 * math.pi) for i in range(25)]
    return P.Curve((P.Series(tuple(zip(ts[:14], v[:14])), wx.FEELS, "Temperature", tuple(zip(ts[14:], v[14:]))),),
                   DAY, DAY + 86400, unit="°C", hour_format="12h", now=NOW,
                   daylight=((DAY + 5 * 3600, DAY + 21 * 3600),), peak=True, low=True)


def dense() -> P.Curve:
    """A minute of a fast signal, 100 samples a second, silent for some seconds."""
    start = NOW - 60
    pts = [(start + i / 100, None if 3000 <= i < 3400 else
            math.sin(i / 7) * math.sin(i / 311) * (3 if 1800 < i < 2300 else 1)) for i in range(6001)]
    return P.Curve((P.Series(tuple(pts), wx.COLD),), start, NOW, unit="µm/s", now=NOW, dense=True, head="")


def clock_change(month: int, day: int) -> tuple[float, float]:
    """The local day of a clock change in Europe/Brussels."""
    tz = ZoneInfo("Europe/Brussels")
    return (datetime(2026, month, day, tzinfo=tz).timestamp(),
            datetime(2026, month, day + 1, tzinfo=tz).timestamp())


CARDS = ((32, 124, 920, 450, "Stacked", stacked), (968, 124, 920, 450, "Typical range", banded),
         (32, 590, 920, 450, "Forecast", forecast), (968, 590, 920, 450, "Dense trace", dense))


class CurvesScene(P.PageScene):
    def model(self, view: object, t: float) -> str:
        return "curves"

    def draw(self, c: wx.C, model: str) -> None:
        P.header(c, "Curves", "13:15", "Saturday", "13 June 2026")
        for x, y, w, h, label, make in CARDS:
            P.curve_card(c, x, y, w, h, label, make(), night=self.night)
