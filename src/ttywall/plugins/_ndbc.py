"""NOAA NDBC realtime buoy files (``realtime2/<id>.txt`` and ``<id>.spec``) for the ``marine`` source.

Plain text, newest line first, a ``#YY  MM DD hh mm ...`` header naming the columns, ``MM`` for a missing value; times
are UTC, speeds m/s, heights m, temperatures C. Many buoys lack sensors, and waves are reported less often than the
rest, so every value is the newest one of its own column that is not older than ``MAX_AGE``. The files are untrusted:
only numbers in plausible ranges and compass names are taken.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

MAX_AGE = 3 * 3600.0
MAX_ROWS = 300          # newest first: 3 hours of a 10 minute buoy are 18 lines
_AHEAD = 900.0          # a clock a little ahead is fine
_POINTS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")
RANGES = {"WDIR": (0, 360), "WSPD": (0, 100), "GST": (0, 150), "WVHT": (0, 35), "DPD": (0, 40), "APD": (0, 40),
          "MWD": (0, 360), "WTMP": (-5, 45), "SwH": (0, 35), "SwP": (0, 40), "WWH": (0, 35), "WWP": (0, 40)}
_DIRECTIONS = ("SwD", "WWD")


def _value(name: str, text: str) -> float | None:
    if name in _DIRECTIONS:
        return _POINTS.index(text) * 22.5 if text in _POINTS else None
    low, high = RANGES[name]
    try:
        v = float(text)
    except ValueError:
        return None          # MM, or nonsense
    return v if low <= v <= high else None          # nan fails both comparisons


def parse(text: str, now: float) -> dict[str, tuple[float, float]]:
    """``column -> (value, time)``: the newest fresh value of each known column. ``ValueError`` when the text is not
    one of these files (an empty file, an error page)."""
    lines: Iterable[str] = text.split("\n", MAX_ROWS + 4)[: MAX_ROWS + 3]
    head: list[str] | None = None
    out: dict[str, tuple[float, float]] = {}
    for line in lines:
        words = line.split()
        if head is None:
            if words[:5] in (["#YY", "MM", "DD", "hh", "mm"], ["#yr", "mo", "dy", "hr", "mn"]):
                head = words
            elif words:
                break
            continue
        if line.startswith("#") or len(words) < len(head):
            continue
        try:
            t = datetime(*(int(w) for w in words[:5]), tzinfo=timezone.utc).timestamp()
        except (ValueError, OverflowError):
            continue
        if not -_AHEAD <= now - t <= MAX_AGE:
            continue
        for name, word in zip(head[5:], words[5:]):
            if name not in RANGES and name not in _DIRECTIONS:
                continue
            v = _value(name, word)
            if v is not None and (name not in out or t > out[name][1]):
                out[name] = (v, t)
    if head is None:
        raise ValueError("not a buoy file")
    return out


def reading(rows: dict[str, tuple[float, float]]) -> dict[str, Any]:
    """The groups the source uses, each from one observation time: ``wave``, ``swell``, ``wind_wave``, ``water``,
    ``wind``; a group without its main value is left out. Also ``time``, when the first group
    there was observed (the waves when there are any: wind is reported more often and must not make them look newer)."""
    out: dict[str, Any] = {}
    used: list[float] = []

    def same(t: float, *names: str) -> float | None:
        for name in names:
            got = rows.get(name)
            if got and abs(got[1] - t) <= 3600:
                return got[0]
        return None

    for group, main, extra in (
            ("wave", "WVHT", {"period": ("DPD", "APD"), "direction": ("MWD",)}),
            ("swell", "SwH", {"period": ("SwP",), "direction": ("SwD",)}),
            ("wind_wave", "WWH", {"period": ("WWP",), "direction": ("WWD",)}),
            ("water", "WTMP", {}),
            ("wind", "WSPD", {"direction": ("WDIR",), "gust": ("GST",)})):
        if main not in rows:
            continue
        value, t = rows[main]
        out[group] = {"value": value, **{k: same(t, *names) for k, names in extra.items()}}
        used.append(t)
    if used:
        out["time"] = used[0]
    return out
