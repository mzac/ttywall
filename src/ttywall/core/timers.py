"""Countdowns, timers and stopwatches owned by ttywall (issue #105): the engine behind the ``timer`` source.

Three kinds (``TimerDef.kind``):

* ``countdown``: to a moment (``target``), optionally with a ``start`` (progress bar) and a ``repeat`` (daily or
  weekly at the target's wall-clock time in the timer's zone, so a DST change keeps "09:00" at 09:00; a daily one can
  be limited to some ``days`` of the week, #204). It runs by itself; nothing starts or stops it.
* ``timer``: a duration. ``start`` / ``pause`` / ``resume`` / ``cancel`` / ``add`` (seconds); the END time is stored,
  not the time left, so a restart keeps it.
* ``stopwatch``: counts up from ``start``; ``pause`` / ``resume`` / ``cancel`` (reset).

The engine is plain synchronous code with an injectable clock (tests move time). Definitions come from the options of
``timer`` sources (``configure``); what is running lives in ``state`` and is saved through ``save`` (the settings
database, ``Store.timers_state``). Quick timers (``quick``) are ad-hoc timers created at run time (the MQTT "quick
timer" entities, the Timers page); they are state, not configuration, and go away ten minutes after they finish.

A timer that finishes produces an ``Event`` (listeners: the MQTT bridge turns it into a Home Assistant event entity).
Commands carry who gave them and when; the latest one wins because each one is applied in the order it arrives.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

KINDS = ("countdown", "timer", "stopwatch")
REPEATS = ("none", "daily", "weekly")
ROLES = ("accent", "ok", "info", "warn", "crit")
FINISH_ITEMS = ("off", "info", "warn", "crit")
LAST_ITEMS = ("info", "warn")
ACTIONS = ("start", "pause", "resume", "cancel", "add", "label")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
QUICK_KEEP = 600.0        # seconds a finished quick timer stays
QUICK_MAX = 20
SHOW_FINISHED = 30.0      # seconds a repeating countdown shows "finished" after its moment
LATE_EVENT = 600.0        # a moment missed while the server was down fires its event only if this recent
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class TimerError(Exception):
    """A command that cannot be done. ``code``: ``unknown_timer``, ``bad_action``, ``bad_state``, ``bad_value``,
    ``too_many``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class TimerDef:
    source: str
    id: str
    label: str
    kind: str = "timer"
    target: str = ""            # countdown: "2026-12-24 18:00", "18:00" (daily) or "mon 18:00" (weekly)
    start: str = ""             # countdown: when its progress bar starts (one-off countdowns)
    repeat: str = "none"
    duration: float = 0.0       # timer: seconds
    tz: str = "UTC"
    seconds: bool = True        # show seconds
    role: str = "accent"        # colour role
    finish_item: str = "off"    # off | info | warn | crit while finished
    finish_hold: float = 10.0   # minutes the finished item stays (0 = until the timer is started again or cancelled)
    last_minutes: float = 0.0   # an item in the last N minutes (0 = off)
    last_severity: str = "info"
    quick: bool = False
    bell: bool = False          # #256: ring the console bell of displays with a bell setting when it finishes
    days: tuple[str, ...] = ()  # countdown with repeat daily: only on these weekdays (#204; empty = every day)

    @property
    def key(self) -> str:
        return f"{self.source}/{self.id}"


@dataclass(frozen=True)
class Event:
    key: str
    source: str
    id: str
    label: str
    kind: str
    at: float
    quick: bool = False
    bell: bool = False

    def doc(self) -> dict[str, Any]:
        return {"event_type": "finished", "timer": self.key, "source": self.source, "id": self.id,
                "label": self.label, "kind": self.kind, "at": self.at}


# ---- parsing -----------------------------------------------------------------------------------------------


_DUR_RE = re.compile(r"^\s*(?:(\d+(?:\.\d+)?)\s*d)?\s*(?:(\d+(?:\.\d+)?)\s*h)?\s*(?:(\d+(?:\.\d+)?)\s*m)?\s*"
                     r"(?:(\d+(?:\.\d+)?)\s*s)?\s*$", re.I)
_HMS_RE = re.compile(r"^\s*(?:(\d+):)?(\d{1,2}):(\d{2})\s*$")


def parse_seconds(v: Any) -> float:
    """``90``, ``"90"``, ``"25m"``, ``"1h30m"``, ``"1d"``, ``"1:30:00"``, ``"05:00"`` (minutes:seconds) -> seconds."""
    if isinstance(v, bool):
        raise ValueError("duration")
    if isinstance(v, (int, float)):
        if v != v or v < 0 or v > 366 * 86400:
            raise ValueError("duration")
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if re.fullmatch(r"\d+(\.\d+)?", s):
            return parse_seconds(float(s))
        m = _HMS_RE.match(s)
        if m:
            h, mi, se = m.groups()
            return parse_seconds((int(h or 0)) * 3600 + int(mi) * 60 + int(se))
        m = _DUR_RE.match(s)
        if m and any(m.groups()):
            d, h, mi, se = (float(x or 0) for x in m.groups())
            return parse_seconds(d * 86400 + h * 3600 + mi * 60 + se)
    raise ValueError("duration")


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError("timezone") from None


_TARGET_RE = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})[T ](\d{1,2}):(\d{2})(?::(\d{2}))?\s*(Z|[+-]\d{2}:?\d{2})?\s*$")
_TOD_RE = re.compile(r"^\s*(?:(mon|tue|wed|thu|fri|sat|sun)[a-z]*\s+)?(\d{1,2}):(\d{2})(?::(\d{2}))?\s*$", re.I)


@dataclass(frozen=True)
class Moment:
    """A parsed ``target``: ``date``/``weekday`` may be None (daily at a time; weekly on a named weekday)."""

    day: date | None
    weekday: int | None
    tod: tuple[int, int, int]
    offset: timezone | None = None  # a target written with an offset or Z is an absolute instant


def parse_moment(text: str) -> Moment:
    m = _TARGET_RE.match(text or "")
    if m:
        y, mo, d, h, mi, s, off = m.groups()
        try:
            day = date(int(y), int(mo), int(d))
            if int(h) > 23 or int(mi) > 59 or int(s or 0) > 59:
                raise ValueError
        except ValueError:
            raise ValueError("target") from None
        tzo = None
        if off:
            if off == "Z":
                tzo = timezone.utc
            else:
                sign = -1 if off[0] == "-" else 1
                digits = off[1:].replace(":", "")
                tzo = timezone(sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:])))
        return Moment(day, None, (int(h), int(mi), int(s or 0)), tzo)
    m = _TOD_RE.match(text or "")
    if m:
        wd, h, mi, s = m.groups()
        if int(h) > 23 or int(mi) > 59 or int(s or 0) > 59:
            raise ValueError("target")
        return Moment(None, WEEKDAYS.index(wd.lower()) if wd else None, (int(h), int(mi), int(s or 0)))
    raise ValueError("target")


def _occ(day: date, tod: tuple[int, int, int], tz: ZoneInfo | timezone) -> float:
    """The instant of ``day`` at wall-clock ``tod`` in ``tz`` (a DST gap moves it forward, an overlap takes the first)."""
    return datetime(day.year, day.month, day.day, *tod, tzinfo=tz).timestamp()


def check_def(raw: Mapping[str, Any], default_tz: str = "UTC") -> tuple[list[str | int], str] | None:
    """(path, rule) of the first problem in one timer entry, else None. Never quotes a value."""
    try:
        make_def("x", raw, default_tz)
    except ValueError as e:
        return [str(e)], str(e)
    return None


def _flag(v: Any) -> bool:
    if not isinstance(v, bool):
        raise ValueError("bell")
    return v


def make_def(source: str, raw: Mapping[str, Any], default_tz: str = "UTC") -> TimerDef:
    """A ``TimerDef`` from one entry of a ``timer`` source's ``timers`` option. Raises ``ValueError(<option>)``."""
    tid = str(raw.get("id", ""))
    if not ID_RE.match(tid):
        raise ValueError("id")
    kind = str(raw.get("kind", "timer"))
    if kind not in KINDS:
        raise ValueError("kind")
    tzname = str(raw.get("timezone") or default_tz or "UTC")
    zone(tzname)
    repeat = str(raw.get("repeat", "none"))
    if repeat not in REPEATS:
        raise ValueError("repeat")
    target, start, duration = str(raw.get("target", "") or ""), str(raw.get("start", "") or ""), 0.0
    if kind == "countdown":
        mom = parse_moment(target)
        if repeat == "none" and mom.day is None:
            raise ValueError("target")
        if repeat == "weekly" and mom.day is None and mom.weekday is None:
            raise ValueError("target")
        if start:
            if repeat != "none":
                raise ValueError("start")
            if parse_moment(start).day is None:
                raise ValueError("start")
    elif kind == "timer":
        if "duration" not in raw:
            raise ValueError("duration")
        try:
            duration = parse_seconds(raw["duration"])
        except ValueError:
            raise ValueError("duration") from None
        if duration <= 0:
            raise ValueError("duration")
    days: tuple[str, ...] = ()
    if kind == "countdown" and (text := raw.get("days")) not in (None, ""):
        given = re.split(r"[\s,]+", text.strip().lower()) if isinstance(text, str) else []
        if repeat != "daily" or not given or any(x not in WEEKDAYS for x in given):
            raise ValueError("days")
        days = tuple(w for w in WEEKDAYS if w in given)
    role = str(raw.get("role", "accent"))
    fi, ls = str(raw.get("finish_item", "off")), str(raw.get("last_severity", "info"))
    if role not in ROLES:
        raise ValueError("role")
    if fi not in FINISH_ITEMS:
        raise ValueError("finish_item")
    if ls not in LAST_ITEMS:
        raise ValueError("last_severity")
    nums = []
    for k, d in (("finish_hold", 10.0), ("last_minutes", 0.0)):
        v = raw.get(k, d)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or v != v or v > 1e5:
            raise ValueError(k)
        nums.append(float(v))
    label = str(raw.get("label") or tid)[:60]
    return TimerDef(source=source, id=tid, label=label, kind=kind, target=target, start=start, repeat=repeat,
                    duration=duration, tz=tzname, seconds=bool(raw.get("seconds", True)), role=role,
                    finish_item=fi, finish_hold=nums[0], last_minutes=nums[1], last_severity=ls,
                    bell=_flag(raw.get("bell", False)), days=days)


def parse_defs(source: str, options: Mapping[str, Any], default_tz: str = "UTC") -> list[TimerDef]:
    """Every valid entry of ``options["timers"]``; an invalid one is skipped (the form and ``check_config`` report it)."""
    tz = str(options.get("timezone") or default_tz or "UTC")
    out: list[TimerDef] = []
    seen: set[str] = set()
    for raw in options.get("timers") or []:
        try:
            d = make_def(source, raw, tz)
        except (ValueError, AttributeError, TypeError):
            continue
        if d.id in seen:
            continue
        seen.add(d.id)
        out.append(d)
    return out


# ---- countdown arithmetic ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Window:
    """Where a countdown is: ``prev`` (the last moment, or the start of a one-off bar), ``end`` (the next moment),
    ``last`` (the last moment that has passed, None before the first), ``done`` (a one-off has passed)."""

    prev: float | None
    end: float | None
    last: float | None
    done: bool


def countdown_window(d: TimerDef, now: float) -> Window:
    mom = parse_moment(d.target)
    tz: ZoneInfo | timezone = mom.offset or zone(d.tz)
    if d.repeat == "none":
        assert mom.day is not None
        end = _occ(mom.day, mom.tod, tz)
        prev = None
        if d.start:
            sm = parse_moment(d.start)
            assert sm.day is not None
            prev = _occ(sm.day, sm.tod, sm.offset or tz)
        done = now >= end
        return Window(prev, end, end if done else None, done)
    step = 1 if d.repeat == "daily" else 7
    today = datetime.fromtimestamp(now, tz).date()
    first = mom.day
    if d.days and d.repeat == "daily":
        return _days_window(d.days, mom, tz, today, now)
    if d.repeat == "weekly":
        wd = mom.weekday if mom.weekday is not None else (first.weekday() if first else 0)
        c = today - timedelta(days=(today.weekday() - wd) % 7)
    else:
        c = today
    first_occ = None
    if first is not None:
        first_occ = first if d.repeat == "daily" else first + timedelta(days=(wd - first.weekday()) % 7)
        if now < _occ(first_occ, mom.tod, tz):
            return Window(None, _occ(first_occ, mom.tod, tz), None, False)
    # c: the latest candidate day whose moment is not after now, then the one after it
    for _ in range(4):
        if _occ(c, mom.tod, tz) > now:
            c -= timedelta(days=step)
        else:
            break
    for _ in range(4):
        if _occ(c + timedelta(days=step), mom.tod, tz) <= now:
            c += timedelta(days=step)
        else:
            break
    prev = _occ(c, mom.tod, tz)
    return Window(prev, _occ(c + timedelta(days=step), mom.tod, tz), prev, False)


def _days_window(days: tuple[str, ...], mom: Moment, tz: ZoneInfo | timezone, today: date, now: float) -> Window:
    """A daily repeat limited to some weekdays: the last such moment (not before the target's date) and the next."""
    low = today - timedelta(days=8)
    if mom.day is not None:
        low = max(low, mom.day)
    prev = None
    for i in range((max(low, today) - low).days + 9):
        c = low + timedelta(days=i)
        if WEEKDAYS[c.weekday()] not in days:
            continue
        at = _occ(c, mom.tod, tz)
        if at > now:
            return Window(prev, at, prev, False)
        prev = at
    return Window(prev, None, prev, False)  # not reached: one of the weekdays comes within a week


# ---- formatting ------------------------------------------------------------------------------------------------


def clock_text(sec: float, seconds: bool = True, *, ceil: bool = True) -> tuple[str, str]:
    """(digits for the big font, text for lists) of a span: ``MM:SS`` under an hour, ``H:MM:SS`` over; from a day on
    the text is ``Nd HH:MM:SS`` and the digits are the number of days alone (``day_rest`` gives the line under them),
    so a countdown weeks away reads "23" + "days 04:10:00", not "556:10:00". Without seconds ``H:MM`` (rounded up)."""
    s = max(0, math.ceil(sec - 1e-9) if ceil else int(sec))
    if not seconds:
        mins = math.ceil(s / 60) if ceil else s // 60
        h, m = divmod(mins, 60)
        if h >= 24:
            return str(h // 24), f"{h // 24}d {h % 24:02d}:{m:02d}"
        digits = f"{h}:{m:02d}"
        return digits, digits
    h, rem = divmod(s, 3600)
    m, se = divmod(rem, 60)
    if h == 0:
        t = f"{m:02d}:{se:02d}"
        return t, t
    if h >= 24:
        return str(h // 24), f"{h // 24}d {h % 24:02d}:{m:02d}:{se:02d}"
    t = f"{h}:{m:02d}:{se:02d}"
    return t, t


def day_rest(text: str) -> str:
    """The line under day digits: ``"23d 04:10:00"`` -> ``"days 04:10:00"`` (``"day"`` for one); "" under a day."""
    n, sp, rest = text.partition("d ")
    if not sp or not n.isdigit():
        return ""
    return f"{'day' if n == '1' else 'days'} {rest}"


def describe(row: Mapping[str, Any], now: float) -> dict[str, Any]:
    """What a row (an engine row or a Home Assistant timer row) looks like at ``now``: ``state``, ``value`` (seconds
    left, or elapsed for a stopwatch), ``progress`` (0..1 or None), ``digits``, ``text`` and ``days`` ("days HH:MM:SS"
    when the digits are a number of days, else "")."""
    kind, state = str(row.get("kind", "timer")), str(row.get("state", "idle"))
    seconds = bool(row.get("seconds", True))
    if kind != "stopwatch" and state == "running" and row.get("end") is not None and float(row["end"]) <= now:
        state = "finished"   # between two publishes of a source that does not tick
    if kind == "stopwatch":
        el = float(row.get("accum") or 0.0)
        if state == "running" and row.get("since") is not None:
            el += max(0.0, now - float(row["since"]))
        digits, text = clock_text(el, seconds, ceil=False)
        return {"state": state, "value": el, "progress": None, "digits": digits, "text": text, "days": day_rest(text)}
    dur = row.get("duration")
    if state == "running" and row.get("end") is not None:
        left = max(0.0, float(row["end"]) - now)
    elif state == "paused" and row.get("remaining") is not None:
        left = float(row["remaining"])
    elif state == "finished":
        left = 0.0
    else:
        left = float(dur or 0.0)
    prog: float | None = None
    if kind == "countdown":
        st, en = row.get("start"), row.get("end")
        if st is not None and en is not None and float(en) > float(st):
            prog = (now - float(st)) / (float(en) - float(st))
        if state == "finished":
            prog = 1.0
    elif dur:
        prog = 1.0 - left / float(dur)
        if state == "idle":
            prog = 0.0
    if prog is not None:
        prog = min(1.0, max(0.0, prog))
    digits, text = clock_text(left, seconds)
    return {"state": state, "value": left, "progress": prog, "digits": digits, "text": text, "days": day_rest(text)}


# ---- the engine ----------------------------------------------------------------------------------------------


Listener = Callable[[Event], None]


class TimerEngine:
    def __init__(self, clock: Callable[[], float] = time.time, *, state: Mapping[str, Any] | None = None,
                 save: Callable[[dict[str, Any]], None] | None = None, default_tz: str = "UTC") -> None:
        self.clock = clock
        self.default_tz = default_tz
        self._save = save
        self._defs: dict[str, dict[str, TimerDef]] = {}      # source -> id -> def (configured ones)
        self._quick: dict[str, TimerDef] = {}                # key -> def
        self._state: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._listeners: list[Listener] = []
        self._wakers: list[Callable[[], None]] = []
        self._dirty = False
        self.version = 0
        self.events: list[Event] = []   # the last few, for the web page
        self._load(state or {})

    # -- persistence --

    def _load(self, data: Mapping[str, Any]) -> None:
        try:
            for k, s in (data.get("state") or {}).items():
                if isinstance(s, dict):
                    self._state[str(k)] = dict(s)
            for k, q in (data.get("quick") or {}).items():
                self._quick[str(k)] = TimerDef(**{**q, "quick": True, "days": ()})
            self._seq = int(data.get("seq", 0))
        except (TypeError, ValueError):
            self._state.clear()
            self._quick.clear()

    def snapshot(self) -> dict[str, Any]:
        return {"v": 1, "state": self._state, "seq": self._seq,
                "quick": {k: {f: getattr(d, f) for f in d.__dataclass_fields__} for k, d in self._quick.items()}}

    def _touch(self, persist: bool = True) -> None:
        self.version += 1
        self._dirty = self._dirty or persist
        for w in list(self._wakers):
            w()

    def flush(self) -> None:
        if self._dirty and self._save is not None:
            self._dirty = False
            try:
                self._save(self.snapshot())
            except Exception:  # noqa: BLE001 never break a command for a failed save
                self._dirty = True

    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def add_waker(self, fn: Callable[[], None]) -> None:
        self._wakers.append(fn)

    def remove_waker(self, fn: Callable[[], None]) -> None:
        if fn in self._wakers:
            self._wakers.remove(fn)

    # -- definitions --

    def configure(self, source: str, defs: list[TimerDef]) -> None:
        """Replace the definitions of one source. State of timers that are gone is dropped."""
        self._defs[source] = {d.id: d for d in defs}
        live = {d.key for ds in self._defs.values() for d in ds.values()} | set(self._quick)
        for k in [k for k in self._state if k.split("/", 1)[0] in self._defs and k not in live]:
            del self._state[k]
        self._touch(persist=True)

    def forget_source(self, source: str) -> None:
        if self._defs.pop(source, None) is not None:
            self._touch(persist=False)

    def rename_source(self, old: str, new: str) -> None:
        """A renamed ``timer`` source (#230): its definitions, quick timers and what is running move along."""
        def key(k: str) -> str:
            head, sep, tail = k.partition("/")
            return f"{new}{sep}{tail}" if head == old else k

        if old in self._defs:
            self._defs[new] = {i: replace(d, source=new) for i, d in self._defs.pop(old).items()}
        self._quick = {key(k): replace(d, source=new) if d.source == old else d for k, d in self._quick.items()}
        self._state = {key(k): v for k, v in self._state.items()}
        self._touch(persist=True)
        self.flush()

    def sources(self) -> list[str]:
        return sorted(self._defs)

    def defs(self, source: str | None = None) -> list[TimerDef]:
        out: list[TimerDef] = []
        for s in ([source] if source is not None else sorted(self._defs)):
            out += list((self._defs.get(s) or {}).values())
            out += [q for q in self._quick.values() if q.source == s]
        return out

    def get(self, key: str) -> TimerDef:
        src, _, tid = key.partition("/")
        d = (self._defs.get(src) or {}).get(tid) or self._quick.get(key)
        if d is None:
            raise TimerError("unknown_timer", "no such timer")
        return d

    def quick_source(self) -> str | None:
        return min(self._defs, key=str.lower) if self._defs else None

    # -- queries --

    def state(self, key: str) -> dict[str, Any]:
        return self._state.get(key, {})

    def row(self, d: TimerDef, now: float | None = None) -> dict[str, Any]:
        now = self.clock() if now is None else now
        s = self._state.get(d.key, {})
        label = str(s.get("label") or d.label)
        r: dict[str, Any] = {"id": d.id, "key": d.key, "label": label, "kind": d.kind, "role": d.role,
                             "seconds": d.seconds, "quick": d.quick, "duration": d.duration or None,
                             "last_fired": s.get("last_fired"), "by": s.get("by", ""), "at": s.get("at")}
        if d.kind == "countdown":
            w = countdown_window(d, now)
            fired = s.get("last_fired")
            showing = w.done or (w.last is not None and now - w.last < SHOW_FINISHED)
            r.update(state="finished" if showing else "running", end=w.end, start=w.prev,
                     finished_at=w.last if showing else None, repeat=d.repeat, target=d.target)
            r["last_fired"] = fired
            return r
        r.update(state=s.get("state", "idle"), end=s.get("end"), remaining=s.get("remaining"),
                 since=s.get("since"), accum=s.get("accum", 0.0), finished_at=s.get("finished_at"))
        if d.kind == "timer":
            r["duration"] = s.get("duration") or d.duration
        return r

    def rows(self, source: str, now: float | None = None) -> list[dict[str, Any]]:
        now = self.clock() if now is None else now
        return [self.row(d, now) for d in self.defs(source)]

    def live(self, source: str | None = None) -> bool:
        """Something changes every second (a running timer, stopwatch or countdown)."""
        for d in self.defs(source):
            if d.kind == "countdown":
                return True
            if self._state.get(d.key, {}).get("state") == "running":
                return True
        return False

    # -- commands --

    def command(self, key: str, action: str, value: Any = None, *, by: str = "") -> dict[str, Any]:
        """Apply one command and return the timer's row. Raises ``TimerError``."""
        d = self.get(key)
        if action not in ACTIONS:
            raise TimerError("bad_action", "action is one of: " + ", ".join(ACTIONS))
        now = self.clock()
        s = self._state.setdefault(d.key, {})
        st = s.get("state", "idle")
        if action == "label":
            text = "" if value is None else str(value).strip()[:60]
            if text and text != d.label:
                s["label"] = text
            else:
                s.pop("label", None)
        elif d.kind == "countdown":
            raise TimerError("bad_action", "a countdown runs by itself")
        elif action == "start":
            if d.kind == "stopwatch":
                if st == "paused":
                    s.update(state="running", since=now)
                else:
                    s.update(state="running", since=now, accum=0.0, finished_at=None)
            else:
                dur = self._seconds(value) if value not in (None, "") else d.duration
                if dur <= 0:
                    raise TimerError("bad_value", "a timer needs a duration")
                s.update(state="running", end=now + dur, duration=dur, remaining=None, finished_at=None, started=now)
        elif action == "pause":
            if st != "running":
                raise TimerError("bad_state", "the timer is not running")
            if d.kind == "stopwatch":
                s.update(state="paused", accum=float(s.get("accum", 0.0)) + max(0.0, now - float(s["since"])), since=None)
            else:
                s.update(state="paused", remaining=max(0.0, float(s["end"]) - now), end=None)
        elif action == "resume":
            if st != "paused":
                raise TimerError("bad_state", "the timer is not paused")
            if d.kind == "stopwatch":
                s.update(state="running", since=now)
            else:
                s.update(state="running", end=now + float(s["remaining"]), remaining=None)
        elif action == "cancel":
            if d.quick:
                self._quick.pop(d.key, None)
                self._state.pop(d.key, None)
                self._touch()
                return {**self.row(d, now), "state": "removed"}
            self._state[d.key] = {k: v for k, v in s.items() if k in ("label", "last_fired")}
            s = self._state[d.key]
        elif action == "add":
            if d.kind == "stopwatch":
                raise TimerError("bad_action", "a stopwatch has no time to add")
            extra = self._seconds(value)
            if extra <= 0:
                raise TimerError("bad_value", "add a positive number of seconds")
            if st == "running":
                s["end"] = float(s["end"]) + extra
                s["duration"] = float(s.get("duration") or d.duration) + extra
            elif st == "paused":
                s["remaining"] = float(s["remaining"]) + extra
                s["duration"] = float(s.get("duration") or d.duration) + extra
            elif st == "finished":
                s.update(state="running", end=now + extra, duration=extra, finished_at=None, started=now)
            else:
                raise TimerError("bad_state", "start the timer first")
        s["by"], s["at"] = by[:80], now
        self._touch()
        self.flush()
        return self.row(d, now)

    @staticmethod
    def _seconds(value: Any) -> float:
        try:
            return parse_seconds(value)
        except ValueError:
            raise TimerError("bad_value", "not a duration") from None

    def quick(self, label: str, seconds: Any, *, source: str | None = None, by: str = "") -> dict[str, Any]:
        """Start an ad-hoc timer on ``source`` (default: the first timer source)."""
        src = source or self.quick_source()
        if src is None or src not in self._defs:
            raise TimerError("unknown_timer", "there is no timer source to put it on")
        secs = self._seconds(seconds)
        if secs <= 0:
            raise TimerError("bad_value", "a timer needs a duration")
        if len([q for q in self._quick.values() if q.source == src]) >= QUICK_MAX:
            raise TimerError("too_many", f"at most {QUICK_MAX} quick timers at once")
        self._seq += 1
        tid = f"q{self._seq}"
        d = TimerDef(source=src, id=tid, label=(label.strip() or "Timer")[:60], kind="timer", duration=secs,
                     tz=self.default_tz, quick=True, finish_item="off", bell=True)
        self._quick[d.key] = d
        return self.command(d.key, "start", secs, by=by)

    # -- time passing --

    def tick(self) -> list[Event]:
        """Fire what finished since the last call (idempotent); drop old quick timers. Returns the new events."""
        now = self.clock()
        fired: list[Event] = []
        for ds in list(self._defs):
            for d in self.defs(ds):
                s = self._state.setdefault(d.key, {}) if (d.kind != "countdown" or d.key in self._state) else None
                if d.kind == "countdown":
                    w = countdown_window(d, now)
                    if s is None:   # first time we see it: what is past is not news
                        self._state[d.key] = {"last_fired": w.last, "seen": True}
                        self._touch()
                        continue
                    if w.last is None:
                        continue
                    lf = s.get("last_fired")
                    if lf is None or w.last > float(lf):
                        s["last_fired"] = w.last
                        if now - w.last < LATE_EVENT:
                            fired.append(Event(d.key, d.source, d.id, str(s.get("label") or d.label), d.kind, w.last, bell=d.bell))
                        self._touch()
                elif d.kind == "timer" and s is not None and s.get("state") == "running" and float(s["end"]) <= now:
                    s.update(state="finished", end=None, remaining=0.0, finished_at=now, last_fired=now)
                    fired.append(Event(d.key, d.source, d.id, str(s.get("label") or d.label), d.kind, now, d.quick, d.bell))
                    self._touch()
        for k, q in list(self._quick.items()):
            fa = self._state.get(k, {}).get("finished_at")
            if fa is not None and now - float(fa) > QUICK_KEEP:
                self._quick.pop(k, None)
                self._state.pop(k, None)
                self._touch()
        for e in fired:
            self.events = (self.events + [e])[-20:]
            for fn in list(self._listeners):
                try:
                    fn(e)
                except Exception:  # noqa: BLE001 a listener must not stop the others
                    pass
        self.flush()
        return fired

    # -- items --

    def items(self, source: str, now: float | None = None) -> list[tuple[str, str, str, str, float | None]]:
        """(key, severity, title, detail, since) of the problems the timers of ``source`` raise (finished, last minutes)."""
        now = self.clock() if now is None else now
        out = []
        for d in self.defs(source):
            r = self.row(d, now)
            v = describe(r, now)
            if d.kind == "countdown" and d.repeat != "none" and d.finish_item != "off":
                # a repeating countdown shows "finished" for SHOW_FINISHED seconds only, then counts to the next
                # moment; its item stays finish_hold minutes (0 = the default 10: "until started again" means nothing)
                last = countdown_window(d, now).last
                hold = (d.finish_hold or 10.0) * 60
                if last is not None and now - last < hold:
                    out.append((f"{d.id}/finished", d.finish_item, f"{r['label']}: finished", "", float(last)))
                    continue
            if r["state"] == "finished" and d.finish_item != "off":
                fa = r.get("finished_at")
                if fa is not None and (d.finish_hold == 0 or now - float(fa) < d.finish_hold * 60):
                    out.append((f"{d.id}/finished", d.finish_item, f"{r['label']}: finished", "", float(fa)))
            elif (d.kind != "stopwatch" and r["state"] == "running" and d.last_minutes > 0
                  and 0 < v["value"] <= d.last_minutes * 60):
                out.append((f"{d.id}/ending", d.last_severity, f"{r['label']}: ending soon",
                            f"{v['text']} left", None))
        return out


# ---- the process-wide engine (the ``timer`` source, the controller and the MQTT bridge share it) -----------------

_ENGINE: TimerEngine | None = None


def install(engine: TimerEngine | None) -> None:
    global _ENGINE
    _ENGINE = engine


def engine() -> TimerEngine:
    """The installed engine; an in-memory one (nothing saved) until the application installs its own."""
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = TimerEngine()
    return _ENGINE
