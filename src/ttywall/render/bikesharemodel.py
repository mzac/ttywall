"""What the Bike share page and widget (#821) show, read from a ``bikeshare`` source's facts. Pure Python.

A source that is not fresh, or a feed that is old, gives names and distances only: no count is shown as current."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.render.cells import sanitize

#: A station that has not reported for this long is not counted as current. A day: some systems stamp a station only
#: when a bike comes or goes, and on a quiet winter morning half of them are hours old with the right counts.
SILENT = 86400
FEED_OLD = 900
WORDS = {"empty": "No bikes", "full": "Full", "few_bikes": "Few bikes", "few_docks": "Few docks", "closed": "Closed",
         "no_rentals": "No rentals", "no_returns": "No returns", "silent": "No report", "missing": "Not in feed"}
WARNINGS = ("empty", "full", "few_bikes", "few_docks", "no_rentals", "no_returns")


@dataclass(frozen=True)
class Row:
    name: str
    bikes: int | None = None
    ebikes: int | None = None
    docks: int | None = None
    broken: int = 0
    mark: str = ""
    since: int | None = None
    reported: int | None = None
    metres: int | None = None
    walk_min: int | None = None
    trend: tuple[int, int] | None = None        # change in bikes, since when
    silent: str = ""

    @property
    def word(self) -> str:
        return WORDS.get(self.mark, "")


@dataclass(frozen=True)
class Model:
    reason: str = ""                    # why there is nothing to show
    old: str = ""                       # why the counts are not to be taken as current
    system: str = ""
    updated: int = 0
    rows: tuple[Row, ...] = ()


def zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def clock(t: int | None, tz: ZoneInfo, hour_format: str) -> str:
    if t is None:
        return "–"
    d = datetime.fromtimestamp(t, tz)
    if hour_format != "12h":
        return f"{d:%H:%M}"
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"


def _str(value: Any, limit: int = 60) -> str:
    return " ".join(sanitize(str(value or "")[:200]).split())[:limit]


def _int(value: Any, top: int = 2 ** 36) -> int | None:
    return value if type(value) is int and 0 <= value < top else None


def model(view: Any, now: float) -> Model:
    if view is None:
        return Model(reason="source not found")
    f = view.facts
    state = view.status.state.value
    raw = f.get("stations")
    if not isinstance(raw, (list, tuple)):
        if state != "fresh":
            return Model(reason="the feed cannot be read")
        return Model(reason="not a bike share source" if view.items or f else "waiting for data")
    updated = _int(f.get("updated")) or 0
    old = "" if state == "fresh" and now - updated <= FEED_OLD else "not updated lately"
    rows = []
    for r in raw[:12]:
        if not isinstance(r, Mapping):
            continue
        reported, mark, since = _int(r.get("reported")), str(r.get("mark") or ""), _int(r.get("since"))
        silent = reported is not None and now - reported > SILENT
        t = r.get("trend")
        trend = (t[0], t[1]) if isinstance(t, (list, tuple)) and len(t) == 2 and all(type(v) is int for v in t) else None
        row = Row(_str(r.get("name"), 40) or "?", _int(r.get("bikes"), 10_000), _int(r.get("ebikes"), 10_000),
                  _int(r.get("docks"), 10_000), _int(r.get("broken"), 10_000) or 0,
                  "silent" if silent else mark if mark in WORDS else "", since, reported,
                  _int(r.get("metres")), _int(r.get("walk_min")), trend, "no report" if silent else "")
        if old or silent:
            row = Row(row.name, mark=row.mark if silent else "", reported=reported, metres=row.metres,
                      walk_min=row.walk_min, silent=row.silent)
        rows.append(row)
    if not rows:
        return Model(reason="no stations", system=_str(f.get("system"), 40), updated=updated)
    return Model(old=old, system=_str(f.get("system"), 40), updated=updated, rows=tuple(rows))
