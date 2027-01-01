"""School day (#822): the typed timetable (day plans, which plan on which weekday, A/B weeks, holidays) and today's
override, which is a board of the board engine (``core/boards.py``) that ends at local midnight. No I/O.

Labels only: nothing here asks for or keeps the name of a pupil or a teacher. Clock changes are handled as in
``core/schedules.py``: every time of day is read in the school's own zone."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from ttywall.core import boards as B
from ttywall.core.messages import clean

KIND = "schoolday"
BOARD_ID = "today"
NO_SCHOOL = "No school"
KEPT_ON_RESET = ("timetable",)
COLUMNS = ("Start", "End", "Label", "Kind", "Plan")
KINDS = ("lesson", "break")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_PLANS = 12
MAX_PERIODS = 40        # of one plan
MAX_ROWS = 400          # of all plans together (configured or pasted)
MAX_HOLIDAYS = 100
MAX_LABEL = 30
SEARCH_DAYS = 400       # how far the next school day is looked for (a long summer holiday)
_TIME = re.compile(r"^\s*([01]?\d|2[0-3])[:.h]([0-5]\d)\s*$")


@dataclass(frozen=True)
class Period:
    start: int          # minutes after local midnight
    end: int
    label: str
    kind: str           # "lesson" | "break"


@dataclass(frozen=True)
class Rule:
    days: frozenset[int]
    plan: str           # plan id
    week: str = ""      # "" = every week


@dataclass(frozen=True)
class Timetable:
    names: Mapping[str, str] = field(default_factory=dict)                  # plan id -> label, in order
    plans: Mapping[str, tuple[Period, ...]] = field(default_factory=dict)
    rules: tuple[Rule, ...] = ()
    week_start: date | None = None
    week_names: tuple[str, ...] = ("A", "B")
    holidays: tuple[tuple[date, date, str], ...] = ()                      # first day, last day, name

    def week_of(self, d: date) -> str:
        """The week's letter ("" without ``week_start``): calendar weeks counted from the week of that date."""
        if self.week_start is None or len(self.week_names) < 2:
            return ""
        monday = self.week_start - timedelta(days=self.week_start.weekday())
        return self.week_names[((d - monday).days // 7) % len(self.week_names)]

    def plan_for(self, d: date) -> str:
        """The plan id of ``d`` from the weekday rules ("" = no school). A rule for the week wins over one for every
        week; without any rule Monday to Friday use the first plan."""
        if not self.rules:
            return next(iter(self.names), "") if d.weekday() < 5 else ""
        week = self.week_of(d).casefold()
        hits = [r for r in self.rules if d.weekday() in r.days and r.week.casefold() in ("", week)]
        best = next((r for r in hits if r.week), hits[0] if hits else None)
        return best.plan if best else ""

    def holiday(self, d: date) -> tuple[date, str] | None:
        """(last day, name) of the holiday ``d`` is in; ranges that touch or overlap count as one."""
        hit = next(((a, b, n) for a, b, n in self.holidays if a <= d <= b), None)
        if hit is None:
            return None
        _, last, name = hit
        for a, b, _n in sorted(self.holidays):
            if a <= last + timedelta(days=1) and b > last:
                last = b
        return last, name


def parse_time(v: Any) -> int:
    m = _TIME.match(v) if isinstance(v, str) else None
    if not m:
        raise ValueError(f"not a time of day such as 08:40: {clean(v, 20)!r}")
    return int(m.group(1)) * 60 + int(m.group(2))


def fmt_minutes(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def check_row(cells: Sequence[str]) -> list[str]:
    """One row of a timetable (Start, End, Label, Kind, Plan) in one form; ``ValueError`` says what is wrong."""
    start, end, label, kind, plan = (list(cells) + [""] * 5)[:5]
    a, b = parse_time(start), parse_time(end)
    if b <= a:
        raise ValueError(f"the end {clean(end, 10)} is not after the start {clean(start, 10)}")
    label = clean(label, MAX_LABEL)
    if not label:
        raise ValueError("a period needs a label")
    kind = clean(kind, 10).casefold() or ("break" if label.casefold() in ("break", "lunch", "recess") else "lesson")
    if kind not in KINDS:
        raise ValueError("the kind is lesson or break")
    return [fmt_minutes(a), fmt_minutes(b), label, kind, clean(plan, MAX_LABEL)]


def parse_days(v: Any) -> frozenset[int]:
    """"mon-fri", "mon, wed, fri" or "sat"."""
    out: set[int] = set()
    for part in str(v or "").lower().replace(" ", "").split(","):
        if not part:
            continue
        a, dash, b = part.partition("-")
        try:
            i = DAYS.index(a[:3])
            j = DAYS.index(b[:3]) if dash else i
        except ValueError:
            raise ValueError("days: such as mon-fri, or mon,wed,fri") from None
        out.update((i + k) % 7 for k in range((j - i) % 7 + 1))
    if not out:
        raise ValueError("days: such as mon-fri, or mon,wed,fri")
    return frozenset(out)


def _date(v: Any) -> date:
    try:
        return date.fromisoformat(str(v).strip())
    except ValueError:
        raise ValueError(f"not a date such as 2027-03-15: {clean(v, 20)!r}") from None


def week_names_of(v: Any) -> tuple[str, ...]:
    names = tuple(dict.fromkeys(n for n in (clean(x, 10) for x in str(v or "").split(",")) if n))
    return names or ("A", "B")


def _plan_ids(names: dict[str, str], text: str) -> str:
    """The id of the plan ``text`` names (by id or label), adding a new plan for a new name."""
    want = text.casefold()
    for pid, label in names.items():
        if want in (pid.casefold(), label.casefold()):
            return pid
    if len(names) >= MAX_PLANS:
        return ""
    names[text] = text
    return text


def build(options: Mapping[str, Any], pasted: Sequence[Sequence[str]] = (),
          holidays: Sequence[tuple[date, date, str]] = ()) -> Timetable:
    """The timetable of a source's options, its pasted rows (a plan with pasted rows uses those instead of the
    configured ones) and further holidays (a calendar feed). What is not valid is left out (``check_options``)."""
    names: dict[str, str] = {}
    for raw in (options.get("plans") or [])[:MAX_PLANS]:
        pid = clean(raw.get("id") or "", MAX_LABEL)
        if pid:
            names[pid] = clean(raw.get("label") or "", MAX_LABEL) or pid
    first = next(iter(names), "")

    def rows(items: Sequence[Sequence[str]]) -> dict[str, list[Period]]:
        out: dict[str, list[Period]] = {}
        for cells in list(items)[:MAX_ROWS]:
            try:
                start, end, label, kind, plan = check_row(cells)
            except ValueError:
                continue
            pid = _plan_ids(names, plan or first or next(iter(names), "") or "normal")
            if pid and len(out.get(pid, ())) < MAX_PERIODS:
                out.setdefault(pid, []).append(Period(parse_time(start), parse_time(end), label, kind))
        return out

    configured = rows([[str(r.get(k) or "") for k in ("start", "end", "label", "kind", "plan")]
                       for r in options.get("periods") or []])
    plans = {**configured, **rows(pasted)}
    rules: list[Rule] = []
    for raw in options.get("weekdays") or []:
        try:
            days = parse_days(raw.get("days"))
        except ValueError:
            continue
        pid = _plan_ids(names, clean(raw.get("plan") or "", MAX_LABEL) or first or "normal")
        if pid:
            rules.append(Rule(days, pid, clean(raw.get("week") or "", 10)))
    ranges: list[tuple[date, date, str]] = []
    for raw in (options.get("holidays") or [])[:MAX_HOLIDAYS]:
        try:
            a = _date(raw.get("from"))
            b = _date(raw.get("to") or raw.get("from"))
        except ValueError:
            continue
        if b >= a:
            ranges.append((a, b, clean(raw.get("name") or "", 40) or "Holiday"))
    week_start = None
    if options.get("week_start"):
        try:
            week_start = _date(options["week_start"])
        except ValueError:
            pass
    ordered = {pid: tuple(sorted(p, key=lambda x: (x.start, x.end))) for pid, p in plans.items()}
    return Timetable(names, ordered, tuple(rules), week_start, week_names_of(options.get("week_names")),
                     (*ranges, *list(holidays)[:MAX_HOLIDAYS * 4]))


def check_options(options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
    """What is wrong with a source's options: ``(path, reason)``, or None."""
    ids: set[str] = set()
    labels: set[str] = set()
    for i, raw in enumerate(options.get("plans") or []):
        pid = clean(raw.get("id") or "", MAX_LABEL)
        label = clean(raw.get("label") or "", MAX_LABEL) or pid
        if pid.casefold() in ids:
            return ["plans", i, "id"], "duplicate-id"
        if label.casefold() in labels or label.casefold() == NO_SCHOOL.casefold():
            return ["plans", i, "label"], "every plan needs its own label (\"No school\" is taken)"
        ids.add(pid.casefold())
        labels.add(label.casefold())
    for i, raw in enumerate(options.get("periods") or []):
        try:
            check_row([str(raw.get(k) or "") for k in ("start", "end", "label", "kind", "plan")])
        except ValueError as e:
            return ["periods", i], str(e)
    for i, raw in enumerate(options.get("weekdays") or []):
        try:
            parse_days(raw.get("days"))
        except ValueError as e:
            return ["weekdays", i, "days"], str(e)
        week = clean(raw.get("week") or "", 10)
        if week and week.casefold() not in [w.casefold() for w in week_names_of(options.get("week_names"))]:
            return ["weekdays", i, "week"], "not one of week_names"
        if week and not options.get("week_start"):
            return ["week_start"], "a rule names a week: give the date of a first week"
    for i, raw in enumerate(options.get("holidays") or []):
        try:
            a, b = _date(raw.get("from")), _date(raw.get("to") or raw.get("from"))
        except ValueError as e:
            return ["holidays", i], str(e)
        if b < a:
            return ["holidays", i, "to"], "ends before it starts"
    if options.get("week_start"):
        try:
            _date(options["week_start"])
        except ValueError as e:
            return ["week_start"], str(e)
    return None


def choices(tt: Timetable) -> tuple[str, ...]:
    """What today's plan can be set to."""
    return tuple(dict.fromkeys([tt.names[p][:B.MAX_CHOICE] for p in tt.names] + [NO_SCHOOL]))


def board_def(source: str, tt: Timetable, tz: str, title: str = "School day") -> B.BoardDef:
    """The board of a ``schoolday`` source: today's override and the pasted timetable."""
    fields = (
        B.FieldDef("plan", "Plan for today", "choice", choices=choices(tt), today=True),
        B.FieldDef("notice", "Notice for today", "text", max_length=60, today=True),
        B.FieldDef("notice_period", "Period it is about", "text", max_length=MAX_LABEL, today=True),
        B.FieldDef("notice_detail", "More about it", "text", max_length=60, today=True),
        B.FieldDef("timetable", "Pasted timetable", "list", columns=COLUMNS, times=True),
    )
    return B.BoardDef(source, BOARD_ID, clean(title, 60) or "School day", KIND, fields, tz=tz)


def current_def(source: str, options: Mapping[str, Any], engine: B.BoardEngine) -> B.BoardDef | None:
    """The board with the plans of the pasted rows too, whether the source runs yet or not; None when the options are
    not usable (the source then says so, and whoever lists the boards goes on)."""
    running = next(iter(engine.defs(source)), None)
    if running is not None:
        return running
    try:
        tz = str(options.get("timezone") or "UTC")
        ZoneInfo(tz)
        d = board_def(source, build(options), tz)
        return board_def(source, build(options, engine.value(d, d.field_def("timetable"))), tz)
    except Exception:  # noqa: BLE001  options of a bootstrap file that did not pass the source's own check
        return None


def epoch(d: date, minutes: int, tz: ZoneInfo) -> float:
    """A time of day of ``d`` as in ``core/schedules.py``: on the night of a clock change the day is 23 or 25 h."""
    return datetime.combine(d, time(minutes // 60, minutes % 60), tzinfo=tz).timestamp()


def day(tt: Timetable, d: date, tz: ZoneInfo, override: str = "") -> dict[str, Any]:
    """One day as the facts carry it. ``override`` (today only) is a plan label or ``NO_SCHOOL``; a plan chosen for
    the day also holds on a holiday or a day without school."""
    holiday = tt.holiday(d)
    pid, chosen = "", False
    if override == NO_SCHOOL:
        holiday, chosen = None, True
    else:
        pid = next((p for p, label in tt.names.items() if override and label[:B.MAX_CHOICE] == override), "")
        chosen = bool(pid)
        if chosen:
            holiday = None
        elif holiday is None:
            pid = tt.plan_for(d)
    periods = [[epoch(d, p.start, tz), epoch(d, p.end, tz), p.label, p.kind] for p in tt.plans.get(pid, ())]
    return {"date": d.isoformat(), "week": tt.week_of(d), "plan": tt.names.get(pid, ""), "override": chosen,
            "holiday": holiday[1] if holiday else "", "holiday_until": holiday[0].isoformat() if holiday else "",
            "periods": periods}


def next_day(tt: Timetable, after: date, tz: ZoneInfo) -> dict[str, Any] | None:
    """The first day after ``after`` that has periods."""
    for n in range(1, SEARCH_DAYS + 1):
        d = after + timedelta(days=n)
        if tt.holiday(d) is None and tt.plans.get(tt.plan_for(d)):
            return day(tt, d, tz)
    return None


def page_target(config: Any, page: str | None) -> str | None:
    """The ``schoolday`` source whose day ``page`` shows (the full-screen scene, or one of its boxes), else None."""
    raw = config.pages.get(page) if page else None
    if not isinstance(raw, Mapping):
        return None
    sources = {p.id for p in config.plugins if p.type == KIND}
    g = raw.get("graphics")
    if isinstance(g, Mapping) and g.get("scene") == KIND:
        src = str(g.get("source", "")).strip()
        return src if src in sources else None
    for b in raw.get("boxes") or []:
        widget = str(b.get("widget", "")) if isinstance(b, Mapping) else ""
        source, _, name = widget.rpartition(".")
        if name in ("now", "day") and source in sources:
            return source
    return None
