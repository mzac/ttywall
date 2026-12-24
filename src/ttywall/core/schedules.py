"""Time schedules and who wins (docs/architecture.md 17.5).

    A schedule acts at its start and at its end, like a command sent at those two moments. Between them, the
    latest command wins, whoever sent it.

How that is kept simple: every property of a display (``screen``, ``dashboard``, ``page``, ``theme``, ``rotate``,
``flash``, ``night``, ``brightness``, ...) remembers when and by whom it was last set (``Store.display_prov``). A schedule boundary is applied to
a property only when the boundary is LATER than that. So

* a command after 23:00 (Home Assistant on at 23:30) is later than the 23:00 boundary: nothing re-asserts it;
* a restart finds the last boundary of each property and the last command (both kept in the runtime state): the
  later one decides, which is also what makes "no command since 23:00, restarted at 02:00" come back dark;
* the engine can run every second without remembering anything else: applying a boundary stamps the property
  with the boundary's own time, so the next pass finds nothing newer.

At its end a schedule returns the properties it set to their baseline (the assigned dashboard and theme, screen
on, rotation as assigned, flashing as configured) unless another schedule is then active: the one that started
last among those covering that moment supplies the value.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from ttywall.core.screensaver import effective as ss_effective

log = logging.getLogger(__name__)

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PROPERTIES = ("screen", "dashboard", "page", "theme", "rotate", "flash", "screensaver", "night", "brightness")
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
SCHEDULE_BY = "schedule "  # how the provenance of a property names a schedule (a command never starts so)
LOOKBACK_DAYS = 9  # a schedule that has not fired for longer than a week and a bit is not "recent"


def parse_hhmm(v: Any) -> int:
    m = HHMM.match(v) if isinstance(v, str) else None
    if not m:
        raise ValueError(f"not a time of day (use \"HH:MM\" in quotes): {str(v)[:20]!r}")
    return int(m.group(1)) * 60 + int(m.group(2))


def fmt_hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


@dataclass(frozen=True)
class Schedule:
    id: str
    start: int  # minutes after midnight
    end: int  # an end <= start means "until that time on the next day"
    days: frozenset[int] = frozenset(range(7))  # weekdays (Monday = 0) on which the window STARTS
    displays: tuple[str, ...] = ()  # empty = all displays
    set: Mapping[str, Any] = field(default_factory=dict)
    title: str = ""

    def applies_to(self, display: str) -> bool:
        return not self.displays or display in self.displays

    def windows(self, tz: ZoneInfo, first: date, last: date):
        """(start, end) epoch pairs of every window that STARTS between ``first`` and ``last`` (inclusive)."""
        d = first
        while d <= last:
            if d.weekday() in self.days:
                s = datetime.combine(d, dtime(self.start // 60, self.start % 60), tzinfo=tz)
                e_day = d if self.end > self.start else d + timedelta(days=1)
                e = datetime.combine(e_day, dtime(self.end // 60, self.end % 60), tzinfo=tz)
                yield s.timestamp(), e.timestamp()
            d += timedelta(days=1)


def parse_schedule(sid: str, doc: Mapping[str, Any]) -> Schedule:
    days = doc.get("days")
    return Schedule(
        id=sid,
        title=str(doc.get("title") or ""),
        start=parse_hhmm(doc["start"]),
        end=parse_hhmm(doc["end"]),
        days=frozenset(DAYS.index(d) for d in days) if days else frozenset(range(7)),
        displays=tuple(doc.get("displays") or ()),
        set=dict(doc.get("set") or {}),
    )


def normalise_set(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The ``set`` of a schedule in one form: screen -> bool, rotate/flash -> bool, the rest strings."""
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if k == "night" and v is False:
            out[k] = "off"  # YAML reads a bare ``off`` as false (the schema lets no true through)
        elif k in ("screen", "rotate", "flash"):
            out[k] = v if isinstance(v, bool) else str(v).lower() in ("on", "true", "yes", "1")
        else:
            out[k] = v
    return out


@dataclass(frozen=True)
class Boundary:
    ts: float
    kind: str  # start | end
    schedule: Schedule


def boundaries(schedules: list[Schedule], display: str, tz: ZoneInfo, now: float, days_back: int = LOOKBACK_DAYS,
               days_ahead: int = 0) -> list[Boundary]:
    """Every start and end of the schedules that apply to ``display`` between ``days_back`` days ago and the end
    of today (+ ``days_ahead``), oldest first. Includes boundaries after ``now`` (the caller filters)."""
    today = datetime.fromtimestamp(now, tz).date()
    out: list[Boundary] = []
    for s in schedules:
        if not s.applies_to(display):
            continue
        for st, en in s.windows(tz, today - timedelta(days=days_back), today + timedelta(days=days_ahead)):
            out.append(Boundary(st, "start", s))
            out.append(Boundary(en, "end", s))
    out.sort(key=lambda b: (b.ts, 0 if b.kind == "end" else 1))  # at one instant an end settles before a start
    return out


def active_at(schedules: list[Schedule], display: str, tz: ZoneInfo, ts: float) -> list[Schedule]:
    """Schedules whose window covers ``ts``, the one that started EARLIEST first (the latest start wins last)."""
    today = datetime.fromtimestamp(ts, tz).date()
    hits: list[tuple[float, Schedule]] = []
    for s in schedules:
        if not s.applies_to(display):
            continue
        for st, en in s.windows(tz, today - timedelta(days=2), today):
            if st <= ts < en:
                hits.append((st, s))
    hits.sort(key=lambda h: h[0])
    return [s for _, s in hits]


def value_at(schedules: list[Schedule], display: str, tz: ZoneInfo, b: Boundary, prop: str) -> tuple[bool, Any, str]:
    """What boundary ``b`` says about ``prop``: (is there a value, the value, why). The end of a window hands the
    property to whichever other window then covers it, else back to the baseline (value None)."""
    if b.kind == "start":
        return True, b.schedule.set[prop], f"{SCHEDULE_BY}{b.schedule.id}"
    # at the end instant the window itself no longer covers it (end is exclusive)
    cover = [s for s in active_at(schedules, display, tz, b.ts) if prop in s.set and s.id != b.schedule.id]
    if cover:
        s = cover[-1]
        return True, s.set[prop], f"{SCHEDULE_BY}{s.id}"
    return True, None, f"{SCHEDULE_BY}{b.schedule.id} ended"


class ScheduleEngine:
    """Applies schedule boundaries through the controller. ``evaluate`` is cheap and idempotent: call it about
    once a second, and once at start (that is the restart rule)."""

    def __init__(self, store: Any, controller: Any, config_getter: Callable[[], Any],
                 clock: Callable[[], float] = time.time) -> None:
        self.store, self.controller, self.config_getter, self.clock = store, controller, config_getter, clock
        self._sig: Any = None
        self._tz_cache: dict[str, ZoneInfo] = {}

    def tz(self) -> ZoneInfo:
        name = self.config_getter().timezone or "UTC"
        z = self._tz_cache.get(name)
        if z is None:
            try:
                z = ZoneInfo(name)
            except Exception:  # noqa: BLE001 - an unknown zone name falls back to UTC
                z = ZoneInfo("UTC")
            self._tz_cache[name] = z
        return z

    def evaluate(self, now: float | None = None) -> list[str]:
        cfg = self.config_getter()
        now = self.clock() if now is None else now
        scheds = [s for s in cfg.schedules if s.set]
        if not scheds:
            return []
        tz = self.tz()
        done: list[str] = []
        for did in list(cfg.displays):
            state = self.store.display_state(did)
            if "schedules" in state:
                on = bool(state["schedules"])
            else:
                on = cfg.displays[did].schedules
            if not on:
                continue
            prov = self.store.display_prov(did)
            latest: dict[str, Boundary] = {}
            for b in boundaries(scheds, did, tz, now):
                if b.ts > now:
                    continue
                for prop in b.schedule.set:
                    if prop in PROPERTIES:
                        latest[prop] = b  # oldest first: the last one stays
            for prop, b in latest.items():
                if b.ts <= float(prov.get(prop, {}).get("at", 0.0)):
                    continue  # a command (or this very boundary) is newer
                _, value, why = value_at(scheds, did, tz, b, prop)
                try:
                    self._apply(did, prop, value, why, b.ts)
                    done.append(f"{did}.{prop}")
                except Exception:  # noqa: BLE001 - one bad value never stops the others
                    log.exception("schedule %s: cannot set %s of %s", b.schedule.id, prop, did)
        return done

    def _apply(self, did: str, prop: str, value: Any, why: str, ts: float) -> None:
        c = self.controller
        kw = {"by": why, "at": ts}
        self.store.annotate(ts, "sched")
        if prop == "screen":
            c.set_screen(did, True if value is None else bool(value), **kw)
        elif prop == "page":
            if value is not None:
                c.set_page(did, str(value), **kw)
            else:
                self.store.stamp_display_prop(did, "page", why, ts)  # no baseline page: only the boundary is noted
        elif prop == "dashboard":
            c.set_dashboard(did, value, **kw)
        elif prop == "theme":
            c.set_theme(did, value, **kw)
        elif prop == "rotate":
            c.set_rotate_override(did, value, **kw)
        elif prop == "flash":
            c.set_flash(did, value, **kw)
        elif prop == "screensaver":
            c.set_screensaver(did, value, **kw)
        elif prop == "night":
            c.set_night(did, value, **kw)
        elif prop == "brightness":
            c.set_brightness(did, value, **kw)

    # ---- the Schedules page ------------------------------------------------------------------------------

    def explain(self, display: str, now: float | None = None) -> dict[str, Any]:
        """Per property: the value in force, who set it and when; the schedules active now; today's boundaries."""
        cfg = self.config_getter()
        now = self.clock() if now is None else now
        tz = self.tz()
        state = self.store.display_state(display)
        prov = self.store.display_prov(display)
        d = cfg.displays.get(display)
        base = {"screen": True, "dashboard": d.dashboard if d else None, "page": None,
                "theme": d.theme if d else None, "rotate": None, "flash": True,
                "screensaver": ss_effective(cfg, {k: v for k, v in state.items() if k != "screensaver"}, display)[0],
                "night": d.night if d else "off", "brightness": d.brightness if d else 100}
        props = {}
        for p in PROPERTIES:
            v = state.get(p, base[p])
            pr = prov.get(p)
            props[p] = {"value": v, "set_by": pr["by"] if pr else None, "at": pr["at"] if pr else None}
        scheds = [s for s in cfg.schedules]
        today = datetime.fromtimestamp(now, tz).date()
        start_of_day = datetime.combine(today, dtime(0, 0), tzinfo=tz).timestamp()
        events = [{"at": b.ts, "kind": b.kind, "schedule": b.schedule.id,
                   "set": dict(b.schedule.set) if b.kind == "start" else {k: "(baseline)" for k in b.schedule.set}}
                  for b in boundaries(scheds, display, tz, now, days_back=1, days_ahead=1)
                  if start_of_day <= b.ts < start_of_day + 86400]
        return {"display": display, "properties": props,
                "active": [s.id for s in active_at(scheds, display, tz, now)], "today": events,
                "timeline": timeline(scheds, display, tz, now),
                "schedules_on": schedules_enabled_state(cfg, state, display)}


def timeline(schedules: list[Schedule], display: str, tz: ZoneInfo, now: float) -> dict[str, Any]:
    """Today's windows of the schedules that apply to ``display``, clipped to the local day (one lane per schedule;
    a window that began yesterday or ends tomorrow is cut at midnight and says so). Read only, computed from the
    schedule definitions: nothing is stored."""
    today = datetime.fromtimestamp(now, tz).date()
    day0 = datetime.combine(today, dtime(0, 0), tzinfo=tz).timestamp()
    day1 = datetime.combine(today + timedelta(days=1), dtime(0, 0), tzinfo=tz).timestamp()
    lanes = []
    for s in schedules:
        if not s.applies_to(display):
            continue
        wins = []
        for st, en in s.windows(tz, today - timedelta(days=1), today):
            if en <= day0 or st >= day1:
                continue
            wins.append({"from": max(st, day0), "to": min(en, day1), "starts": st, "ends": en,
                         "cut_before": st < day0, "cut_after": en > day1})
        lanes.append({"schedule": s.id, "title": s.title, "set": dict(s.set), "windows": wins})
    # the axis marks as instants: on a daylight saving day the local day is 23 or 25 hours long
    hours = [[h, datetime.combine(today, dtime(h, 0), tzinfo=tz).timestamp()] for h in (0, 6, 12, 18)] + [[24, day1]]
    return {"from": day0, "to": day1, "now": now, "hours": hours, "lanes": lanes}


def schedules_enabled_state(cfg: Any, state: Mapping[str, Any], display: str) -> bool:
    d = cfg.displays.get(display)
    return bool(state["schedules"]) if "schedules" in state else (d.schedules if d else True)
