"""Synthetic data for the Tonight page (#800): the night computed by the sky plugin for a documentation place
(40 N 0 E), the night of 10 February 2027; an invented forecast; invented passes."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.severity import Severity
from ttywall.core.state import Item, SourceState, SourceStatus, SourceView
from ttywall.plugins import sky as S

PINNED = ("M 42", "M 45", "NGC 2244", "M 81", "M 51")
TARGETS = ["M 45", "M 42", "NGC 2244", "M 44", "M 81", "M 66", "M 51"]
LAT, LON = 40.0, 0.0


def when(month: int = 2, day: int = 10, hour: int = 16, minute: int = 40, year: int = 2027) -> float:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp()


NOW = when()
_nights: dict = {}


def sky_facts(now: float = NOW, lat: float = LAT, lon: float = LON, targets: list | None = None) -> dict:
    t0, t1 = S.night_window(lat, lon, now)
    key = (lat, lon, t0, tuple(targets or TARGETS))
    if key not in _nights:
        _nights[key] = S.build_night(lat, lon, t0, t1, dark="astronomical", min_alt=30,
                                     targets=S.parse_targets(targets or TARGETS), suggest=True,
                                     planets=["Mercury", "Venus", "Mars", "Jupiter", "Saturn"])
    night = _nights[key]
    facts = {**night, **S.now_facts(lat, lon, now, night), "name": "Example Hill", "hour_format": "24h",
             "min_altitude": 30, "tz": "UTC"}
    facts["targets"] = [{k: v for k, v in t.items() if k not in ("ra", "dec")} for t in night["targets"]]
    facts["target_list"] = ", ".join(t["id"] for t in night["targets"])
    return facts


def view(now: float = NOW, *, state: SourceState = SourceState.FRESH, facts: dict | None = None,
         error: str | None = None, **kw) -> SourceView:
    f = sky_facts(now, **kw) if facts is None else facts
    ok = None if state is SourceState.FAILED and not f else now - 30
    return SourceView("sky", (), f, SourceStatus(state, ok, error, 60), now)


CLOUD = [35, 30, 20, 10, 5, 5, 5, 5, 10, 10, 15, 20, 35, 55, 70, 60, 50]
ARCSEC = [2.8, 2.6, 2.3, 2.0, 2.0, 1.5, 1.5, 1.5, 1.5, 2.0, 2.0, 2.0, 2.5, 2.5, 3.0, 3.0, 3.0]
TRANSP = [5, 5, 4, 4, 2, 2, 2, 2, 2, 3, 3, 3, 4, 5, 5, 5, 4]
WIND = [14, 12, 9, 7, 6, 5, 5, 4, 4, 5, 6, 6, 8, 10, 12, 13, 13]
MARGIN = [7.0, 6.0, 4.8, 3.9, 3.2, 2.7, 2.2, 1.9, 1.6, 1.3, 1.1, 0.9, 0.8, 0.7, 0.7, 0.9, 1.9]


def cond_view(now: float = NOW, *, seeing: bool = True, age: int = 22 * 60, cloud: int | None = None,
              state: SourceState = SourceState.FRESH, dew_item: bool = True, start: int = 16) -> SourceView:
    """The forecast from ``start`` hours UTC of the evening, repeated over two days."""
    day = datetime.fromtimestamp(S.night_window(LAT, LON, now)[0], timezone.utc)
    first = datetime(day.year, day.month, day.day, start, tzinfo=timezone.utc).timestamp() - 4 * 3600
    n = 30
    at = [min(len(CLOUD) - 1, max(0, i - 4)) for i in range(n)]
    cl = [CLOUD[i] if cloud is None else cloud for i in at]
    hourly = {"t": [int(first + i * 3600) for i in range(n)], "cloud": cl, "wind": [WIND[i] for i in at],
              "margin": [MARGIN[i] for i in at], "jet": [90 + 6 * i for i in at]}
    if seeing:
        hourly["seeing_arcsec"] = [[ARCSEC[i] - 0.25, ARCSEC[i]] for i in at]
        hourly["transparency"] = [TRANSP[i] for i in at]
        hourly["seeing_index"] = [6] * n
    good, limits = [], {"max_cloud": 30.0, "max_wind": 20.0, "min_dew_margin": 1.0}
    for t, c, m in zip(hourly["t"], cl, hourly["margin"]):
        if c <= 30 and m >= 1.0:
            if good and good[-1]["end"] == t:
                good[-1]["end"] = t + 3600
            else:
                good.append({"start": t, "end": t + 3600})
    here = next((i for i, t in enumerate(hourly["t"]) if t <= now < t + 3600), 0)
    f = {"hourly": hourly, "good": good, "limits": limits, "updated": int(now - age), "temp_unit": "C",
         "wind_unit": "km/h", "seeing_scale": {"seeing": [1, 8], "transparency": [1, 8]},
         "seeing_from": "7timer" if seeing else None, "cloud": cl[here], "wind": WIND[at[here]],
         "now": {k: v[here] for k, v in hourly.items() if k != "t"}}
    items = (Item("dew", "Dew", Severity.WARN, "margin 0.9 C from 03:00", labels={"kind": "dew"}),) if dew_item else ()
    return SourceView("cast", items, f, SourceStatus(state, now - age, None, 3600), now)


def sats_view(now: float = NOW) -> SourceView:
    rise = now + 2 * 3600 + 60
    f = {"passes": [{"norad": 25544, "name": "ISS (ZARYA)", "rise": rise, "peak": rise + 200, "set": rise + 400,
                     "max_el": 62, "visible": True}]}
    return SourceView("sats", (), f, SourceStatus(SourceState.FRESH, now - 5, None, 60), now)


def space_view(now: float = NOW, kp: float = 6.0) -> SourceView:
    item = Item("space/kp", "Kp index", Severity.OK, f"Kp {kp}", labels={"kp": f"{kp:.2f}"})
    return SourceView("haz", (item,), {"kp": kp}, SourceStatus(SourceState.FRESH, now - 5, None, 900), now)
