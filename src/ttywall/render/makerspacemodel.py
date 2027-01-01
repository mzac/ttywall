"""What the makerspace page (#823) shows, read from a ``spaceapi`` source, its optional ``calendar`` and ``printer``
companions and the sources of its machine rows. A state that cannot be told is unknown, never closed; a source that is
not fresh says nothing about now. Pure Python."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.render import machinesmodel as MM
from ttywall.render.cells import sanitize

MAX_EVENTS = 4


def _zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz or "UTC")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def clock(t: float, tz: ZoneInfo, hf: str) -> str:
    d = datetime.fromtimestamp(t, tz)
    if hf == "12h":
        return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"
    return f"{d:%H:%M}"


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def state_of(view: Any) -> str:
    """``open`` | ``closed`` | ``unknown``: closed only when a fresh document says so."""
    if view is None or view.status.state.value != "fresh":
        return "unknown"
    v = view.facts.get("open")
    return "open" if v is True else "closed" if v is False else "unknown"


def since_text(view: Any, hf: str, tz: str = "", now: float | None = None) -> str:
    """"since 22:10 yesterday"; "no news since 18:02" when the data is old; "" when there is nothing to say."""
    if view is None:
        return ""
    z = _zone(tz or str(view.facts.get("tz") or "UTC"))
    now = view.now if now is None else now
    fresh = view.status.state.value == "fresh"
    t = _num(view.facts.get("since" if fresh else "read"))
    if t is None:
        return "" if fresh else "no news from the space"
    d, today = datetime.fromtimestamp(t, z), datetime.fromtimestamp(now, z).date()
    days = (today - d.date()).days
    at = clock(t, z, hf)
    if days == 0:
        text = at
    elif days == 1:
        text = f"{at} yesterday"
    elif 1 < days < 7:
        text = f"{d:%A} {at}"
    else:
        text = f"{d.day} {d:%B}"
    return f"since {text}" if fresh else f"no news since {text}"


@dataclass(frozen=True)
class Event:
    day: str
    time: str
    title: str
    running: bool = False


@dataclass(frozen=True)
class Job:
    name: str           # of the printer
    title: str
    percent: int | None
    word: str           # printing, done, paused, idle, unknown ...
    when: str
    level: str


@dataclass(frozen=True)
class Model:
    title: str
    sign: str                       # open | closed | unknown
    live: bool
    since: str
    line2: str
    line3: str
    strip: str
    info: str
    now: float                      # whole minute
    tz: str
    machines: tuple[MM.Machine, ...]
    events_label: str | None        # None: nothing to list, no card
    events: tuple[Event, ...]
    events_note: str                # why the list is empty
    job: Job | None


def _day(t: float, now: float, z: ZoneInfo) -> str:
    d, today = datetime.fromtimestamp(t, z), datetime.fromtimestamp(now, z).date()
    days = (d.date() - today).days
    if days == 0:
        return "Today"
    return f"{d:%a} {d.day}" if 0 < days < 14 else f"{d.day} {d:%b}"


def upcoming(view: Any, now: float, z: ZoneInfo, hf: str) -> tuple[Event, ...]:
    """The next entries of a ``calendar`` source (what is on now first)."""
    rows = []
    for it in view.items:
        lab = it.labels
        if lab.get("kind") != "event":
            continue
        try:
            start, end = float(lab["start"]), float(lab["end"])
        except (KeyError, ValueError):
            continue
        if end > now:
            rows.append((start, bool(lab.get("allday")), sanitize(it.title)))
    rows.sort()
    return tuple(Event(_day(max(s, now) if allday else s, now, z), "all day" if allday else clock(s, z, hf), title,
                       s <= now)
                 for s, allday, title in rows[:MAX_EVENTS])


def job_of(view: Any, now: float, z: ZoneInfo, hf: str) -> Job:
    if view is None:
        return Job("3D printer", "", None, "unknown", "source not found", "unknown")
    f = view.facts
    name = sanitize(str(f.get("name") or "3D printer"))
    state = str(f.get("state") or "")
    if view.status.state.value != "fresh" or not state:
        return Job(name, "", None, "unknown", "no current data", "unknown")
    title = sanitize(str(f.get("file") or "")) if f.get("show_filename", True) else ""
    for end in (".gcode", ".bgcode", ".gco", ".3mf"):
        title = title.removesuffix(end)
    pct = _num(f.get("progress"))
    percent = None if pct is None else int(pct)
    eta = _num(f.get("eta"))
    if state in ("printing", "paused"):
        when = f"ready about {clock(eta, z, hf)}" if eta is not None and state == "printing" else ""
        return Job(name, title, percent, state, when, "warn" if state == "paused" else "info")
    if state == "finished":
        return Job(name, title, 100, "done", "ready to collect", "ok")
    if state in ("error", "shutdown", "offline"):
        return Job(name, "", None, state, sanitize(str(f.get("message") or ""))[:60], "warn")
    return Job(name, "", None, "idle", "nothing is printing", "ok")


def build(view: Any, t: float, o: Mapping[str, Any], companions: Mapping[str, Any]) -> Model:
    """``view``: the spaceapi source (None: there is none); ``o``: the page options (``core/makerspaceopts.py``);
    ``companions``: views of ``calendar``, ``printer`` and ``source:<id>`` of the machine rows."""
    now = float(int(t // 60) * 60)
    facts = view.facts if view is not None and "open" in view.facts else {}
    tz = str(o.get("tz") or facts.get("tz") or "UTC")
    z = _zone(tz)
    hf = str(o.get("hour_format") or "24h")
    hf = "24h" if hf == "inherit" else hf
    fresh = bool(facts) and view.status.state.value == "fresh"
    sign = state_of(view) if facts else "unknown"
    # a fresh document without a state: its "last change" says nothing about a state that is not there
    since = since_text(view, hf, tz, t) if facts and not (fresh and sign == "unknown") else ""

    def source(sid: str) -> Any:
        return view if view is not None and sid == o.get("source") else companions.get(f"source:{sid}")

    machines = MM.evaluate(o.get("machines") or (), source, t, hf)
    cal = companions.get("calendar")
    events: tuple[Event, ...] = ()
    label: str | None = None
    note = ""
    if o.get("calendar"):
        label = "Coming up"
        if cal is None:
            note = "source not found"
        else:
            events = upcoming(cal, t, z, hf)
            if cal.status.state.value != "fresh":
                label, note = "Coming up (old)", "no current data from the calendar"
            else:
                note = "Nothing in the calendar"
    elif facts.get("events_on"):
        label = "Recent"
        events = tuple(Event(_day(e["t"], t, z), clock(e["t"], z, hf),
                             sanitize(f"{e['name']}  {e['type']}".strip())) for e in facts.get("events") or []
                       )[:MAX_EVENTS]
        note = "No recent events"
    message = sanitize(str(facts.get("message") or "")) if fresh else ""
    # "next" is what has not begun: an entry that is on now is listed, and is not next
    nxt = next((e for e in events if not e.running), None) if label == "Coming up" else None
    upcoming_text = ""
    if nxt:
        day = "today" if nxt.day == "Today" else nxt.day
        upcoming_text = f"Next: {day} {'' if nxt.time == 'all day' else 'at ' + nxt.time}".rstrip()
    line2, line3 = message, ""
    if not facts:
        line2 = "waiting for data" if view is not None else "source not found"
    elif not fresh:
        line2, line3 = "The space cannot be asked", "Whether it is open is not known"
    elif sign == "unknown":
        line2 = message or "The space does not say whether it is open"
    elif sign == "closed" and nxt:
        line2, line3 = message or upcoming_text, nxt.title if not message else f"{upcoming_text}: {nxt.title}"
    parts = [f"{sign.capitalize() if sign != 'unknown' else 'Open state unknown'} {since if fresh else ''}".strip()]
    if machines:
        parts.append(MM.summary(machines))
    if nxt:
        parts.append(f"next: {nxt.title}, {nxt.day} {nxt.time}")
    info = []
    read = _num(facts.get("read"))
    if o.get("subtitle"):
        info.append(str(o["subtitle"]))
    if read is not None:
        age = max(0, int(t - read)) // 60
        info.append("status read just now" if age < 1 else f"status read {age} min ago" if age < 120
                    else f"status read {age // 60} h ago")
    if fresh:
        info += [f"{r['label']} {r['value']} {r['unit']}".strip() for r in facts.get("readings") or []]
    job = None
    if o.get("printer"):
        job = job_of(companions.get("printer"), t, z, hf)
    title = str(o.get("title") or facts.get("space") or "Makerspace")
    return Model(title, sign, fresh, since, line2, line3, "  ·  ".join(parts), "  ·  ".join(info), now, tz, machines,
                 label, events, note, job)
