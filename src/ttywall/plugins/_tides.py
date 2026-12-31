"""The tide table behind the ``tides`` source (#784): parsing, highs and lows of a curve, and the small questions the
widgets (and the full-screen page, #786) ask of it. Pure functions, no I/O.

Times are epoch seconds (UTC). Events are ``[t, "H" | "L", height]`` in time order; a curve is ``t0``, ``step`` and a
list of heights (None = no value). Text from a service is untrusted: names are cleaned, numbers checked.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

FEET = 3.280839895
SLACK_SECONDS = 20 * 60      # this close to a high or low the tide is "slack"
HEIGHT_LIMIT = 30.0          # metres; anything beyond is not a tide
TURN = 0.03                  # metres a curve must turn back before an extreme counts (model noise)

Event = list  # [t, "H"|"L", height]


def number(v: Any, limit: float = HEIGHT_LIMIT) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and abs(f) <= limit else None


def clean_name(v: Any, n: int = 40) -> str:
    if not isinstance(v, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in v).split())[:n]


def height_text(h: float) -> str:
    """One decimal, never ``-0.0``."""
    return f"{round(h, 1) + 0.0:.1f}"


def utc_stamp(text: Any) -> float:
    """``YYYY-MM-DD HH:MM`` or ISO 8601 -> epoch; no offset means UTC. Raises ``ValueError``."""
    if not isinstance(text, str):
        raise ValueError("time string expected")
    d = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


# ---- highs and lows ---------------------------------------------------------------------------------------------


def classify(points: Sequence[tuple[float, float]]) -> list[Event]:
    """CHS high/low rows carry no type: a value above its neighbour is a high."""
    out: list[Event] = []
    for i, (t, h) in enumerate(points):
        other = [points[j][1] for j in (i - 1, i + 1) if 0 <= j < len(points)]
        if not other:
            continue
        out.append([t, "H" if h >= sum(other) / len(other) else "L", h])
    return out


def _vertex(t0: float, step: float, heights: Sequence[float | None], i: int) -> tuple[float, float]:
    """The top (or bottom) of the parabola through samples ``i-1, i, i+1``."""
    a, b, c = heights[i - 1], heights[i], heights[i + 1]
    t = t0 + i * step
    if a is None or c is None or a - 2 * b + c == 0:
        return t, b
    off = max(-0.5, min(0.5, 0.5 * (a - c) / (a - 2 * b + c)))
    return t + off * step, b - 0.25 * (a - c) * off


def extrema(t0: float, step: float, heights: Sequence[float | None], turn: float = TURN) -> list[Event]:
    """Highs and lows of a sampled curve. An extreme counts once the curve has turned back by ``turn`` from it, so
    ripples are ignored; the ends of the curve are never extremes."""
    known = [(i, h) for i, h in enumerate(heights) if h is not None]
    if len(known) < 3:
        return []
    out: list[Event] = []
    hi = lo = known[0]
    seek = ""  # "H", "L" or not yet known
    for i, h in known[1:]:
        if h > hi[1]:
            hi = (i, h)
        if h < lo[1]:
            lo = (i, h)
        for kind, ext, turned in (("H", hi, hi[1] - h), ("L", lo, h - lo[1])):
            if seek in ("", kind) and turned >= turn:
                if 0 < ext[0] < len(heights) - 1 and ext[0] != known[0][0]:
                    t, v = _vertex(t0, step, heights, ext[0])
                    out.append([t, kind, v])
                seek = "L" if kind == "H" else "H"
                hi = lo = (i, h)
                break
    return out


# ---- questions --------------------------------------------------------------------------------------------------


def height_at(t: float, curve: Mapping[str, Any], events: Sequence[Event]) -> float | None:
    """The height at ``t``: from the curve, else a cosine between the high and low around ``t``."""
    heights = curve.get("heights") or []
    step = curve.get("step") or 0
    if step and heights:
        x = (t - curve["t0"]) / step
        i = math.floor(x)
        if 0 <= i < len(heights) - 1 and heights[i] is not None and heights[i + 1] is not None:
            return heights[i] + (heights[i + 1] - heights[i]) * (x - i)
        if i == len(heights) - 1 and x == i:
            return heights[i]
    for a, b in zip(events, events[1:]):
        if a[0] <= t <= b[0] and b[0] > a[0]:
            return a[2] + (b[2] - a[2]) * (1 - math.cos(math.pi * (t - a[0]) / (b[0] - a[0]))) / 2
    return None


def following(events: Sequence[Event], now: float, kind: str = "") -> Event | None:
    return next((e for e in events if e[0] >= now and (not kind or e[1] == kind)), None)


def tide_state(events: Sequence[Event], now: float) -> str:
    """``rising``, ``falling``, ``slack`` or ``""`` when the table says nothing about ``now``."""
    if any(abs(e[0] - now) <= SLACK_SECONDS for e in events):
        return "slack"
    nxt = following(events, now)
    return "" if nxt is None else "rising" if nxt[1] == "H" else "falling"


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001  unknown zone
        return ZoneInfo("UTC")


def local_date(t: float, tz: str) -> date:
    return datetime.fromtimestamp(t, zone(tz)).date()


def midnight(day: date, tz: str) -> float:
    return datetime(day.year, day.month, day.day, tzinfo=zone(tz)).timestamp()


def day_events(events: Sequence[Event], day: date, tz: str) -> list[Event]:
    """The highs and lows of a civil day (23, 24 or 25 hours long)."""
    a, b = midnight(day, tz), midnight(day + timedelta(days=1), tz)
    return [e for e in events if a <= e[0] < b]


def day_range(day: date, tz: str, curve: Mapping[str, Any], events: Sequence[Event]) -> float | None:
    """Highest minus lowest water of a civil day: from the curve when it covers the whole day, else from the day's
    highs and lows when there is at least one of each."""
    a, b = midnight(day, tz), midnight(day + timedelta(days=1), tz)
    heights, step = curve.get("heights") or [], curve.get("step") or 0
    if step and heights and curve["t0"] <= a and curve["t0"] + (len(heights) - 1) * step >= b - step:
        first = math.ceil((a - curve["t0"]) / step)
        vals = [h for h in heights[first:math.ceil((b - curve["t0"]) / step)] if h is not None]
        if vals:
            return max(vals) - min(vals)
    found = day_events(events, day, tz)
    if {e[1] for e in found} >= {"H", "L"}:
        return max(e[2] for e in found) - min(e[2] for e in found)
    return None


def springs_or_neaps(today: date, tz: str, curve: Mapping[str, Any], events: Sequence[Event],
                     fallback: str) -> str:
    """``springs``, ``neaps`` or ``between`` from the daily ranges of the week from ``today``; ``fallback`` (from
    the moon) when the table has too few days or the ranges hardly differ."""
    ranges = [day_range(today + timedelta(days=n), tz, curve, events) for n in range(8)]
    known = [r for r in ranges if r is not None]
    if ranges[0] is None or len(known) < 5:
        return fallback
    top, bottom = max(known), min(known)
    spread = top - bottom
    if top <= 0 or spread < 0.15 * top:
        return fallback
    if ranges[0] >= top - 0.15 * spread:
        return "springs"
    if ranges[0] <= bottom + 0.15 * spread:
        return "neaps"
    return "between"


# ---- the station's time zone ------------------------------------------------------------------------------------

_NOAA_ZONES = {(-10, False): "Pacific/Honolulu", (-10, True): "America/Adak", (-9, True): "America/Anchorage",
               (-8, True): "America/Los_Angeles", (-7, True): "America/Denver", (-6, True): "America/Chicago",
               (-5, True): "America/New_York", (-4, False): "America/Puerto_Rico", (-4, True): "America/Halifax",
               (10, False): "Pacific/Guam", (-11, False): "Pacific/Pago_Pago"}


_NO_DST_STATES = ("HI", "PR", "VI", "GU", "AS", "FM", "MP")


def _summer_time(state: str, lat: float, lon: float, hours: int) -> bool:
    """Whether a NOAA station whose metadata does not say so keeps summer time: subordinate stations (most of them)
    carry only the hours from UTC. The US states do, the islands and the countries to the south do not."""
    if state:
        return state not in _NO_DST_STATES
    if hours == -7:   # only Mexican stations
        return False
    return -180 <= lon < -60 and (lat >= 30 or (lat >= 24.4 and lon > -98))


def noaa_zone(corr: Any, dst: Any, state: Any = "", lat: float | None = None, lon: float | None = None) -> str:
    """An IANA zone from the station's hours from UTC and whether it keeps summer time (a guess from the state and
    the position when the station does not say)."""
    if isinstance(corr, bool) or not isinstance(corr, (int, float)) or corr != int(corr) or not -12 <= corr <= 14:
        return "UTC"
    n, st = int(corr), str(state or "").strip().upper()
    if lat is not None and lon is not None:
        if n in (-9, -10, -11) and (st == "AK" or (not st and lat > 50)):
            # the hours given for Alaska are not reliable; the zones meet at 169.5 W in the Aleutians
            return "America/Adak" if lat < 54 and (lon < -169.5 or lon > 0) else "America/Anchorage"
        if not isinstance(dst, bool):
            dst = _summer_time(st, lat, lon, n)
    if st == "HI":
        return "Pacific/Honolulu"
    return _NOAA_ZONES.get((n, bool(dst))) or ("UTC" if not n else f"Etc/GMT{-n:+d}")


def chs_zone(province: Any, region: Any, lat: float, lon: float) -> str:
    """The Canadian Hydrographic Service gives no time zone: a good guess from the province and position (the
    ``timezone`` option overrides it)."""
    p = str(province or "").upper()
    if p == "BC":
        return "America/Vancouver"
    if p in ("NS", "NB", "PE"):
        return "America/Halifax"
    if p in ("NL", "NF"):
        return "America/Goose_Bay" if lat > 52 and lon < -57.5 else "America/St_Johns"
    if p == "QC":
        return "America/Halifax" if lon > -63 and lat < 48.5 else "America/Toronto"
    if p == "ON":
        return "America/Toronto"
    if p == "MB":
        return "America/Winnipeg"
    if p == "YT":
        return "America/Whitehorse"
    if p == "NT":
        return "America/Inuvik"
    if p == "NU":
        return "America/Iqaluit" if lon > -85 else "America/Rankin_Inlet" if lon > -102 else "America/Cambridge_Bay"
    return {"PAC": "America/Vancouver", "ATL": "America/Halifax", "QUE": "America/Toronto"}.get(
        str(region or "").upper(), "UTC")
