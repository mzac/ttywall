"""What a transit departure board shows (#742), read from the items and facts of a ``transit`` source: used by the
graphics page and the pixel box (``render/gfx/transit.py``). Hashable, so a picture is drawn again only when it
changes. Pure: no Pillow, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Collection
from zoneinfo import ZoneInfo

GRACE = 30.0            # as the plugin: a departure this many seconds past is still shown ("now")


@dataclass(frozen=True)
class Dep:
    stop: str
    stop_name: str
    route: str
    dest: str
    mins: int | None            # minutes from now (None: the feed gives no time)
    time: str                   # predicted, "HH:MM" ("" without a time)
    scheduled: str              # "HH:MM" when the feed gives a delay, else ""
    delay: int | None           # minutes (None: no delay information)
    cancelled: bool
    late: bool                  # delayed by delay_warn_minutes or more
    level: str                  # the item's severity: ok info warn crit unknown


@dataclass(frozen=True)
class Stop:
    id: str
    name: str
    rows: tuple[Dep, ...]

    @property
    def next_running(self) -> int | None:
        return next((r.mins for r in self.rows if not r.cancelled and r.mins is not None), None)


@dataclass(frozen=True)
class Alert:
    level: str
    effect: str
    routes: tuple[str, ...]
    head: str
    detail: str


@dataclass(frozen=True)
class Board:
    state: str                  # "" = current; else why there is nothing to show
    stops: tuple[Stop, ...]
    alerts: tuple[Alert, ...]   # service alerts and cancelled trips, worst first
    cancelled: int = 0
    n_alerts: int = 0
    feed_age: int | None = None
    static_names: bool = True
    look_ahead: int = 60

    @property
    def departures(self) -> int:
        return sum(len(s.rows) for s in self.stops)


def zone(tz: str) -> Any:
    try:
        return ZoneInfo(tz)
    except Exception:  # noqa: BLE001
        return timezone.utc


def clock_text(when: datetime, hour_format: str) -> str:
    if hour_format == "12h":
        return f"{when.hour % 12 or 12}:{when.minute:02d}"
    return f"{when.hour:02d}:{when.minute:02d}"


def _text(x: Any, limit: int = 140) -> str:
    """Text from the feed on one line, printable characters only: ids are published as the agency sends them."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(x or "")[:4 * limit]).split())[:limit]


def _int(x: Any) -> int | None:
    try:
        return int(float(x))
    except (TypeError, ValueError, OverflowError):
        return None


def _state_word(view: Any) -> str:
    if view is None:
        return "source not found"
    state = view.status.state.value
    if state == "fresh" and view.status.last_ok is not None:
        return ""
    if view.status.last_ok is None and state == "stale":
        return "waiting for data"
    return {"auth_failed": "sign-in failed", "failed": "feed cannot be read"}.get(state, "data is stale")


def _dep(it: Any, now: float, tz: Any, hour_format: str) -> Dep | None:
    lb = it.labels
    t = _int(lb.get("time"))
    if t is not None and t < now - GRACE:
        return None
    delay_s = _int(lb.get("delay"))
    cancelled = bool(lb.get("cancelled"))
    when = sched = ""
    mins = None
    if t is not None:
        try:
            when = clock_text(datetime.fromtimestamp(t, tz), hour_format)
            if delay_s is not None:
                sched = clock_text(datetime.fromtimestamp(t - delay_s, tz), hour_format)
        except (OverflowError, OSError, ValueError):
            when = sched = ""
            t = None
        else:
            mins = max(0, int((t - now) // 60))
    return Dep(stop=lb.get("stop", ""), stop_name=_text(lb.get("stop_name")), route=_text(lb.get("route"), 40),
               dest=_text(lb.get("dest")), mins=mins, time=when, scheduled=sched,
               delay=None if delay_s is None else int(round(delay_s / 60)), cancelled=cancelled,
               late=bool(lb.get("late")) and not cancelled, level=it.severity.label)


def board(view: Any, now: float, *, tz: str = "UTC", hour_format: str = "24h",
          stops: Collection[str] = ()) -> Board:
    """``view``: the transit source's ``SourceView`` (None: no such source); ``stops``: only these stop ids."""
    state = _state_word(view)
    facts = view.facts if view is not None else {}
    items = view.items if view is not None else ()
    configured: list[tuple[str, str]] = []
    for s in facts.get("stops") or ():
        if isinstance(s, dict) and s.get("id"):
            configured.append((str(s["id"]), str(s.get("name") or s["id"])))
    deps = [i for i in items if i.labels.get("kind") == "departure"]
    if not configured:
        seen = {i.labels.get("stop", ""): (_int(i.labels.get("order")) or 0, i.labels.get("stop_name", "")) for i in deps}
        configured = [(sid, name or sid) for sid, (_o, name) in sorted(seen.items(), key=lambda kv: kv[1][0])]
    if stops:
        by_id = dict(configured)
        configured = [(s, by_id[s]) for s in stops if s in by_id]
    if not state and not configured:       # another kind of source, or stop ids it does not have: not "no departures"
        state = "none of these stops in the source" if stops else "source has no stops"
    zi = zone(tz)
    out = []
    for sid, name in configured:
        rows = []
        if not state:      # never show departures of a feed that is not current
            found = sorted((i for i in deps if i.labels.get("stop") == sid),
                           key=lambda i: (not i.labels.get("time"), _int(i.labels.get("time")) or 0))
            rows = [d for d in (_dep(i, now, zi, hour_format) for i in found) if d is not None]
        out.append(Stop(_text(sid, 60), _text(name), tuple(rows)))
    alerts = []
    if not state:
        for it in items:
            kind = it.labels.get("kind")
            names = str(it.labels.get("routes") or it.labels.get("route") or "").split(",")
            routes = tuple(r for r in (_text(n, 40) for n in names) if r)
            if kind == "alert":
                alerts.append(Alert(it.severity.label, _text(it.labels.get("effect")) or "service alert", routes, _text(it.title),
                                    "" if it.detail == it.title else _text(it.detail)))
            elif kind == "cancellation":
                alerts.append(Alert(it.severity.label, "cancelled", routes, _text(it.title), _text(it.detail)))
    order = {"crit": 0, "unknown": 1, "warn": 2, "info": 3, "ok": 4}
    alerts.sort(key=lambda a: (order.get(a.level, 5), a.head))
    age = _int(facts.get("feed_age")) or 0         # 0: the feed has no timestamp; below 0: its clock is ahead
    return Board(state=state, stops=tuple(out), alerts=tuple(alerts), cancelled=_int(facts.get("cancelled")) or 0,
                 n_alerts=_int(facts.get("alerts")) or 0, feed_age=age if age > 0 else None,
                 static_names=bool(facts.get("static_names")), look_ahead=_int(facts.get("look_ahead_minutes")) or 60)


def ahead_text(minutes: int) -> str:
    if minutes == 60:
        return "next hour"
    if minutes % 60 == 0:
        return f"next {minutes // 60} hours"
    return f"next {minutes} min"
