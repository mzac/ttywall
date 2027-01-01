"""What a household board shows now (#825): from the facts of a ``household`` source, for the text widgets and the page
(``render/gfx/household.py``). Hashable. Pure: no Pillow, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.core import household as H


def zone(tz: str) -> Any:
    try:
        return ZoneInfo(tz)
    except Exception:  # noqa: BLE001
        return timezone.utc


@dataclass(frozen=True)
class Collection:
    date: date
    days: int                                   # 0: this morning, 1: out tonight
    bins: tuple[Mapping[str, str], ...]

    def __hash__(self) -> int:
        return hash((self.date, self.days, tuple(tuple(sorted(b.items())) for b in self.bins)))


@dataclass(frozen=True)
class TurnRow:
    task: str
    who: str
    i: int
    done: bool


@dataclass(frozen=True)
class Dinner:
    dish: str
    cooks: tuple[tuple[str, int], ...]
    time: str


@dataclass(frozen=True)
class Event:
    day: str
    start: int
    allday: bool
    title: str
    people: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class Mark:
    date: date
    days: int
    name: str


@dataclass(frozen=True)
class Home:
    state: str                  # "" = current, else why the data is old
    level: str                  # names | initials | hidden
    tz: str
    title: str
    date: date
    collection: Collection | None
    later: tuple[Collection, ...]
    bins_none: str              # why there is no collection
    bins_error: str
    turns: tuple[TurnRow, ...]
    dinner: tuple[Dinner, Dinner]
    dinner_error: str
    events: tuple[Event, ...]
    has_events: bool
    events_error: str
    mark: Mark | None


def _state(view: Any) -> str:
    if view is None:
        return "source not found"
    state = view.status.state.value
    if state == "fresh" and view.status.last_ok is not None:
        return ""
    if view.status.last_ok is None and state == "stale":
        return "waiting for data"
    return {"auth_failed": "sign-in failed", "failed": "source failed"}.get(state, "data is stale")


def problem(view: Any) -> str:
    """Why there is nothing to draw ("" when there is data)."""
    if view is None:
        return "source not found"
    return "" if "turns" in view.facts else _state(view) or "not a household source"


def collections(facts: Mapping[str, Any], now: float) -> list[Collection]:
    """The collections still to come: today's counts until ``collected_by``."""
    when = datetime.fromtimestamp(now, zone(str(facts.get("tz") or "UTC")))
    today, minute = when.date(), when.hour * 60 + when.minute
    bins = facts.get("bins") or ()
    out = []
    for iso, idx in facts.get("collections") or ():
        d = date.fromisoformat(iso)
        if d < today or (d == today and minute >= int(facts.get("collected_by") or 0)):
            continue
        hit = tuple(bins[i] for i in idx if 0 <= i < len(bins))
        if hit:
            out.append(Collection(d, (d - today).days, hit))
    return out


def next_collection(facts: Mapping[str, Any], now: float) -> Collection | None:
    return next(iter(collections(facts, now)), None)


def home_of(view: Any, now: float, privacy: str = "names") -> Home | None:
    """``privacy``: the box's or page's own level; it hides more than the source does, never less."""
    if problem(view):
        return None
    facts = H.redact(view.facts, privacy)
    tz = str(facts.get("tz") or "UTC")
    zi = zone(tz)
    today = datetime.fromtimestamp(now, zi).date()
    found = collections(facts, now)
    failed = facts.get("failed") or {}
    feeds, unread = facts.get("feeds") or (), facts.get("unread") or ()
    none = ("no bin calendar" if "bins" not in feeds else "bin days not read yet" if "bins" in unread
            else "no collection found in the next weeks")
    turns = tuple(TurnRow(t["task"], t["who"], int(t["i"]), bool(t["done"])) for t in facts.get("turns") or ())
    dinner = []
    for d in list(facts.get("dinner") or ())[:2]:
        if d.get("date") < today.isoformat():       # yesterday's facts, just past midnight
            continue
        dinner.append(Dinner(d["dish"], tuple((c["who"], int(c["i"])) for c in d["cooks"]), d["time"]))
    dinner += [Dinner("", (), "")] * (2 - len(dinner))
    events = []
    for e in facts.get("events") or ():
        if e["end"] <= now:
            continue
        day = datetime.fromtimestamp(max(e["start"], now), zi).date()
        # from a week ahead the weekday alone would read as this week's
        word = "Today" if day == today else day.strftime("%a") + (f" {day.day}" if (day - today).days >= 7 else "")
        events.append(Event(word, e["start"], e["allday"], e["title"],
                            tuple((p["who"], int(p["i"])) for p in e["people"])))
    mark = None
    m = facts.get("mark")
    if m and date.fromisoformat(m["date"]) >= today:
        d = date.fromisoformat(m["date"])
        mark = Mark(d, (d - today).days, m["name"])
    return Home(state=_state(view), level=facts["privacy"], tz=tz, title=str(facts.get("title") or "Household"),
                date=today, collection=found[0] if found else None, later=tuple(found[1:3]), bins_none=none,
                bins_error=str(failed.get("bins") or ""), turns=turns, dinner=(dinner[0], dinner[1]),
                dinner_error=str(failed.get("dinner") or ""), events=tuple(events), has_events="events" in feeds,
                events_error=str(failed.get("events") or ""), mark=mark)


# ---- words --------------------------------------------------------------------------------------------------------


def when(d: date, today: date, long: bool = False) -> str:
    n = (d - today).days
    if n == 0:
        return "today"
    if n == 1:
        return "tomorrow"
    if n < 7:
        return d.strftime("%A" if long else "%a")
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def bins_headline(c: Collection) -> str:
    return {0: "Put out now: collected this morning", 1: "Put out tonight"}.get(c.days, "Next collection")


def days_text(days: int) -> str:
    return "Today:" if days == 0 else "Tomorrow:" if days == 1 else f"In {days} days:"


def time_text(s: str, hour_format: str) -> str:
    """A typed "19:15" in the reader's clock; anything else as typed."""
    try:
        t = datetime.strptime(s.strip(), "%H:%M")
    except ValueError:
        return s
    return clock(t, hour_format)


def clock(t: datetime, hour_format: str) -> str:
    if hour_format == "12h":
        return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"
    return f"{t.hour:02d}:{t.minute:02d}"


def clock_of(e: Event, tz: str, hour_format: str) -> str:
    return "all day" if e.allday else clock(datetime.fromtimestamp(e.start, zone(tz)), hour_format)


def cooks_line(d: Dinner, hour_format: str) -> str:
    cooks = " and ".join(c[0] for c in d.cooks)
    parts = [f"{cooks} cooks" if cooks else "", f"about {time_text(d.time, hour_format)}" if d.time else ""]
    return "  ·  ".join(p for p in parts if p)
