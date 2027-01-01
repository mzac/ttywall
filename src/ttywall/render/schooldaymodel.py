"""What a ``schoolday`` source says now (#822), read from its facts and the display's clock: used by the text widgets
and the page. The day's periods are resource slots (``render/resourcemodel.py``, #811). Pure: no Pillow, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from ttywall.render import resourcemodel as R
from ttywall.render.roomsmodel import STATES, clock, zone

LESSON, BREAK, GAP, BEFORE, AFTER, CLOSED, EMPTY = "lesson", "break", "gap", "before", "after", "closed", "empty"
SECONDS_BELOW = 300             # the last five minutes count down in minutes and seconds
BEFORE_COUNT_S = 3600           # "minutes until the first bell" from an hour before it


@dataclass(frozen=True)
class OtherDay:
    date: date
    plan: str
    slots: tuple[R.Slot, ...]           # title = label, detail = kind


@dataclass(frozen=True)
class Day:
    state: str                          # "" = current; else why the data is old
    tz: str
    now: float
    phase: str
    date: date
    week: str                           # "A", "B" ... ("" without A/B weeks)
    plan: str                           # the day plan's label ("" = no school)
    override: bool                      # the plan was chosen for today
    holiday: str
    holiday_until: date | None
    slots: tuple[R.Slot, ...]           # today's periods
    row: R.Row                          # now and next of today
    then: R.Slot | None                 # the one after the next
    next_day: OtherDay | None
    notice: str
    notice_period: str
    notice_detail: str

    @property
    def count_to(self) -> float | None:
        """The bell the page counts to: the end of what is on, else the next start (before school: only close to
        it)."""
        if self.row.now:
            return self.row.now.end
        if self.phase == GAP and self.row.next:
            return self.row.next.start
        if self.phase == BEFORE and self.row.next and self.row.next.start - self.now <= BEFORE_COUNT_S:
            return self.row.next.start
        return None

    @property
    def count_text(self) -> tuple[str, str]:
        """(the number, its unit) of the time left: whole minutes, rounded up; in the last five minutes m:ss."""
        if self.count_to is None:
            return "", ""
        left = max(0, int(self.count_to - self.now + 0.999))
        if left < SECONDS_BELOW:
            return f"{left // 60}:{left % 60:02d}", "minutes"
        m = (left + 59) // 60
        return str(m), "minute" if m == 1 else "minutes"

    @property
    def count_short(self) -> str:
        """The time left for a list row: "12 min", or "4:12" in the last five minutes."""
        number, _unit = self.count_text
        return number if ":" in number or not number else f"{number} min"


def _slots(raw: Any) -> tuple[R.Slot, ...]:
    out = []
    for p in raw or []:
        try:
            out.append(R.Slot(float(p[0]), float(p[1]), str(p[2]), str(p[3])))
        except (TypeError, ValueError, IndexError):
            continue
    return tuple(sorted(out, key=lambda s: (s.start, s.end)))


def _date(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v))
    except ValueError:
        return None


def problem(view: Any) -> str:
    """Why there is nothing current to show ("" when there is)."""
    if view is None:
        return "source not found"
    status = view.status.state.value
    if "today" not in view.facts:
        return "waiting for data" if status in ("fresh", "starting") else STATES.get(status, status)
    return "" if status == "fresh" else STATES.get(status, status.replace("_", " "))


def day_of(view: Any, now: float | None = None) -> Day | None:
    """None: no such source, no facts, or the facts are of another day."""
    if view is None:
        return None
    facts = view.facts
    if not isinstance(facts.get("today"), dict):
        return None
    now = view.now if now is None else now
    tz = str(facts.get("tz") or "UTC")
    z = zone(tz)
    today = datetime.fromtimestamp(now, z).date()
    raw = facts["today"]
    upcoming = facts.get("next") if isinstance(facts.get("next"), dict) else None
    notices = True
    if raw.get("date") != today.isoformat():        # the facts are from before midnight
        if not upcoming or upcoming.get("date") != today.isoformat():
            return None
        raw, upcoming, notices = upcoming, None, False
    slots = _slots(raw.get("periods"))
    day_end = datetime.combine(today + timedelta(days=1), time(), z).timestamp()
    row = R.row(R.Resource("", slots), now, day_end=day_end)
    then = next((s for s in row.slots if row.next and s.start >= row.next.end), None)
    nxt = None
    if upcoming and (d := _date(upcoming.get("date"))) and d > today:
        nxt = OtherDay(d, str(upcoming.get("plan") or ""), _slots(upcoming.get("periods")))
    if not slots:
        phase = EMPTY if facts.get("empty") else CLOSED
    elif row.now:
        phase = BREAK if row.now.detail == "break" else LESSON
    elif now < slots[0].start:
        phase = BEFORE
    elif row.next:
        phase = GAP
    else:
        phase = AFTER
    status = view.status.state.value
    extra = {k: str(facts.get(k) or "") if notices else "" for k in ("notice", "notice_period", "notice_detail")}
    return Day("" if status == "fresh" else STATES.get(status, status.replace("_", " ")), tz, now, phase, today,
               str(raw.get("week") or ""), str(raw.get("plan") or ""), bool(raw.get("override")),
               str(raw.get("holiday") or ""), _date(raw.get("holiday_until")), slots, row, then, nxt, **extra)


def when(d: date, today: date, long: bool = False) -> str:
    """"tomorrow", "Monday", or with the date when it is a week or more away."""
    n = (d - today).days
    if n == 1:
        return "tomorrow"
    if n < 7:
        return f"{d:%A}"
    return f"{d:%A} {d.day} {d:%B}" if long else f"{d:%a} {d.day} {d:%b}"


def closed_word(day: Day) -> str:
    return day.holiday or "No school today"


def headline(day: Day) -> str:
    """The name of what is on."""
    if day.row.now:
        return day.row.now.title
    return {BEFORE: "Before school", GAP: "Between periods", AFTER: "School is over", EMPTY: "No timetable yet",
            CLOSED: closed_word(day)}[day.phase]


def then_line(day: Day, hf: str) -> str:
    """"then Lunch, 12:35 – 13:25" or, outside school, when the next day starts."""
    z = zone(day.tz)
    if day.row.next:
        s = day.row.next
        return f"then {s.title}, {clock(s.start, z, hf)} – {clock(s.end, z, hf)}"
    n = day.next_day
    if n and n.slots:
        return f"first bell {when(n.date, day.date)} {clock(n.slots[0].start, z, hf)}"
    return ""


def holiday_line(day: Day) -> str:
    if not day.holiday_until:
        return ""
    return f"Holiday until {day.holiday_until:%A} {day.holiday_until.day} {day.holiday_until:%B}"


def marked(day: Day, slot: R.Slot) -> bool:
    """The period today's notice is about."""
    return bool(day.notice and day.notice_period) and slot.title.casefold() == day.notice_period.casefold()


def tag(day: Day) -> str:
    """The word beside the marked period: the notice's first one ("Assembly"), "Note" when that says nothing."""
    first = day.notice.split()[0].strip(":,.") if day.notice.split() else ""
    return "Note" if len(first) > 12 or first.casefold() in ("", "the", "a", "an", "no", "all", "this", "today") \
        else first
