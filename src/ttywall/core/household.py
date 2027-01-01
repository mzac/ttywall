"""The household board (#825): bins, turns and dinner of a ``household`` source, and who may be named.

Pure: no I/O, no aiohttp, no Pillow. The privacy level is ``names``, ``initials`` (the default) or ``hidden``. Whatever
leaves the server (facts, items, the board in the API and over MQTT) is built through the functions here, so that a
hidden name is not in it at all: nothing is only hidden in the drawing."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable, Mapping, Sequence

KIND = "household"
BOARD_ID = "home"
LEVELS = ("names", "initials", "hidden")  # each hides more than the one before
DEFAULT_LEVEL = "initials"
ICONS = ("general", "recycling", "paper", "organic", "glass", "garden")
# bin colours are identities, not states: no amber, no red
COLOURS = ("grey", "blue", "green", "brown", "black", "purple", "white")
EVERY = ("day", "week")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
COLUMNS = ("Day", "Dish", "Cook", "Time")
NAME_COLUMN = 2  # "Cook" holds names, the other cells are free text
SOMEONE = "someone"
BUSY = "Busy"
MARKED = "Marked date"
MAX_BINS, MAX_TURNS, MAX_PEOPLE, MAX_DATES = 8, 12, 12, 40
MAX_SWAPS = 60  # successive periods swapped
KEPT_ON_RESET = ("privacy", "dinner")  # reset clears done and swapped; it never shows a hidden name again


def text(v: Any, n: int = 60) -> str:
    """One line of printable text."""
    s = str(v if v is not None else "")[: 4 * n]
    return " ".join("".join(c if c.isprintable() else " " for c in s).split())[:n]


def stricter(a: str, b: str) -> str:
    """The level that hides more; an unknown word hides everything."""
    ia = LEVELS.index(a) if a in LEVELS else len(LEVELS) - 1
    ib = LEVELS.index(b) if b in LEVELS else len(LEVELS) - 1
    return LEVELS[max(ia, ib)]


# ---- names ----------------------------------------------------------------------------------------------------

_SPLIT = re.compile(r"\s*(?:,|&|\+|/|\band\b)\s*", re.I)


def names_in(cell: Any) -> list[str]:
    """The names of a cell such as "Leo, Nora" or "Maya and Sam"."""
    return [n for n in (text(x, 30) for x in _SPLIT.split(str(cell or ""))) if n]


def people_of(*lists: Iterable[str]) -> tuple[str, ...]:
    """Every name once (case is not a difference), in the order they appear."""
    out: dict[str, str] = {}
    for names in lists:
        for raw in names:
            n = text(raw, 30)
            if n:
                out.setdefault(n.casefold(), n)
    return tuple(out.values())


def initials(name: str, people: Sequence[str]) -> str:
    """The first letter; as many more as it takes to differ from everybody else, at most three (never the whole of a
    longer name)."""
    n = text(name, 30)
    if not n:
        return ""
    others = [p.casefold() for p in people if p.casefold() != n.casefold()]
    most = max(1, min(3, len(n) - 1))
    size = next((k for k in range(1, most + 1) if not any(o.startswith(n[:k].casefold()) for o in others)), most)
    if any(o == n[:size].casefold() for o in others):  # "Leonard" beside "Leo" is not "Leo"
        size = max(1, size - 1)
    return n[:1].upper() + n[1:size].lower()


def label(name: str, people: Sequence[str], level: str) -> str:
    if level == "names":
        return text(name, 30)
    return initials(name, people) if level == "initials" else ""


def tagged(title: str, people: Sequence[str]) -> tuple[str, list[str]]:
    """An event marked as somebody's ("Swimming (Nora)", "Football, Leo", "Nora: swimming") without the mark, and whose
    it is. A name inside a sentence ("Lunch with Nora") stays where it is."""
    found: list[str] = []
    for p in sorted(people, key=len, reverse=True):
        n = re.escape(p)
        for rx in (rf"^{n}\s*(?::|\s-\s)\s*", rf"\s*\(\s*{n}\s*\)\s*$", rf"\s*(?:,|:|\s-)\s*{n}\s*$"):
            cut = re.sub(rx, "", title, flags=re.I)
            if cut != title and cut.strip():
                title = cut.strip()
                found.append(p)
                break
    return title, found


def scrub(s: str, people: Sequence[str], level: str) -> str:
    """Free text (a dish, a task, an event) with the known names replaced."""
    if level == "names" or not s:
        return s
    known = sorted((p for p in people if p), key=len, reverse=True)
    if not known:
        return s
    by = {p.casefold(): (initials(p, people) if level == "initials" else SOMEONE) for p in known}
    rx = re.compile(r"(?<!\w)(" + "|".join(map(re.escape, known)) + r")(?!\w)", re.I)
    return rx.sub(lambda m: by.get(m.group(1).casefold(), SOMEONE), s)


# ---- the rota -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Turn:
    task: str
    people: tuple[str, ...]
    every: str
    start: date


def parse_date(s: Any) -> date:
    t = str(s or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        raise ValueError("a date such as 2027-01-04")
    return date.fromisoformat(t)


def make_turn(raw: Mapping[str, Any]) -> Turn:
    task = text(raw.get("task"), 40)
    who = tuple(names_in(raw.get("people")))[:MAX_PEOPLE]
    every = str(raw.get("every") or "day")
    if not task:
        raise ValueError("task")
    if not who:
        raise ValueError("people")
    if every not in EVERY:
        raise ValueError("every")
    return Turn(task, who, every, parse_date(raw.get("start") or "2027-01-04"))


def rota(options: Mapping[str, Any]) -> tuple[Turn, ...]:
    """The usable rows of ``turns``, one per task name."""
    out: dict[str, Turn] = {}
    for raw in (options.get("turns") or [])[:MAX_TURNS]:
        try:
            t = make_turn(raw)
        except (ValueError, TypeError, AttributeError):
            continue
        out.setdefault(t.task.casefold(), t)
    return tuple(out.values())


def period_of(t: Turn, d: date) -> int:
    return (d - t.start).days // (7 if t.every == "week" else 1)


def person_at(t: Turn, period: int, swaps: Sequence[int] = ()) -> str:
    """Who has the turn; each of ``swaps`` (oldest first) is a period that changed places with the one after it. Swaps
    of successive periods add up: who was let off twice is on the third day."""
    for s in reversed(swaps):
        if period == s:
            period += 1
        elif period == s + 1:
            period -= 1
    return t.people[period % len(t.people)]


def swaps_of(meta: Mapping[str, Any], t: Turn) -> list[int]:
    v = (meta.get("swap") or {}).get(t.task)
    return [x for x in v if isinstance(x, int)] if isinstance(v, list) else []


def toggle_swap(swaps: Sequence[int], period: int) -> list[int]:
    """``period`` swapped, or swapped back. Only the unbroken run of swaps up to now still has an effect."""
    if period in swaps:
        return [s for s in swaps if s < period]
    run: list[int] = []
    while len(run) < MAX_SWAPS and period - 1 - len(run) in swaps:
        run.insert(0, period - 1 - len(run))
    return [*run, period]


def find_turn(turns: Sequence[Turn], value: Any) -> Turn | None:
    """A task by its number (1 first) or name."""
    s = str(value if value is not None else "").strip()
    if s.isdigit():
        return turns[int(s) - 1] if 0 < int(s) <= len(turns) else None
    return next((t for t in turns if t.task.casefold() == s.casefold()), None)


def turns_on(turns: Sequence[Turn], d: date, meta: Mapping[str, Any]) -> list[tuple[Turn, str, bool, bool]]:
    """``(turn, person, done, swapped)`` of every task on ``d``; ``swapped``: with the next period, so that it can be
    swapped back."""
    done = meta.get("done") or {}
    out = []
    for t in turns:
        p = period_of(t, d)
        swaps = swaps_of(meta, t)
        out.append((t, person_at(t, p, swaps), done.get(t.task) == p, p in swaps))
    return out


# ---- dinner ---------------------------------------------------------------------------------------------------


def day_word(s: str) -> str:
    """A "Day" cell as ``mon`` .. ``sun`` or an ISO date; ``ValueError`` for anything else."""
    t = s.strip().casefold()
    if t[:3] in DAYS and t in (t[:3], ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
                                       "sunday")[DAYS.index(t[:3])]):
        return t[:3]
    return parse_date(t).isoformat()


def check_row(cells: list[str]) -> list[str]:
    """One row of the dinner list; raises ``ValueError``."""
    try:
        cells[0] = day_word(cells[0])
    except ValueError:
        raise ValueError("the day is mon .. sun or a date such as 2027-01-04") from None
    if not cells[1]:
        raise ValueError("no dish")
    return cells


def dinner_on(rows: Sequence[Sequence[str]], d: date) -> tuple[str, str, str]:
    """``(dish, cook, time)`` of ``d``: a dated row wins over a weekday row, the first of each counts."""
    for want in (d.isoformat(), DAYS[d.weekday()]):
        for r in rows:
            if r and r[0] == want:
                return r[1], r[2], r[3]
    return "", "", ""


def public_rows(rows: Sequence[Sequence[str]], people: Sequence[str], level: str) -> list[list[str]]:
    """The dinner list as it may leave the server."""
    out = []
    for r in rows:
        cells = [scrub(c, people, level) for c in r]
        if level != "names" and len(r) > NAME_COLUMN:
            cells[NAME_COLUMN] = ", ".join(x for x in (label(n, people, level) for n in names_in(r[NAME_COLUMN])) if x)
        out.append(cells)
    return out


# ---- the options ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Home:
    """What the board of a household source knows of its options."""

    turns: tuple[Turn, ...]
    people: tuple[str, ...]      # every name the options know
    privacy: str                 # the source's level, until the board says otherwise


def home(options: Mapping[str, Any]) -> Home:
    turns = rota(options)
    listed = [x for raw in (options.get("people") or []) for x in names_in(raw)]
    level = str(options.get("privacy") or DEFAULT_LEVEL)
    return Home(turns, people_of(*(t.people for t in turns), listed), level if level in LEVELS else DEFAULT_LEVEL)


def _hm(s: Any) -> int:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(s or "").strip())
    if not m:
        raise ValueError("a time of day such as 17:00")
    return int(m.group(1)) * 60 + int(m.group(2))


def minutes(s: Any, default: int) -> int:
    try:
        return _hm(s)
    except ValueError:
        return default


def check_options(options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
    """What is wrong with a source's options: ``(path, reason)``, or None."""
    for i, raw in enumerate(options.get("bins") or []):
        if not text(raw.get("keyword")) or not text(raw.get("name")):
            return ["bins", i], "a bin needs a keyword and a name"
    seen: set[str] = set()
    for i, raw in enumerate(options.get("turns") or []):
        try:
            t = make_turn(raw)
        except ValueError as e:
            return ["turns", i], f"invalid-{e}"
        if t.task.casefold() in seen:
            return ["turns", i, "task"], "duplicate-task"
        seen.add(t.task.casefold())
    for i, raw in enumerate(options.get("dates") or []):
        try:
            parse_date(raw.get("date"))
        except ValueError as e:
            return ["dates", i, "date"], str(e)
    for key in ("evening", "collected_by"):
        if options.get(key):
            try:
                _hm(options[key])
            except ValueError as e:
                return [key], str(e)
    return None


def next_mark(options: Mapping[str, Any], today: date) -> tuple[date, str] | None:
    """The next marked date (today counts)."""
    out = []
    for raw in (options.get("dates") or [])[:MAX_DATES]:
        try:
            d = parse_date(raw.get("date"))
        except (ValueError, AttributeError):
            continue
        if d >= today:
            out.append((d, text(raw.get("name"), 40) or MARKED))
    return min(out, default=None)


def collections_of(bins: Sequence[Mapping[str, Any]], events: Iterable[tuple[date, str]],
                   today: date) -> list[tuple[date, tuple[int, ...]]]:
    """``(day, indexes of the bins)`` from today on: an event is a collection of every bin whose keyword its title
    holds."""
    words = [text(b.get("keyword")).casefold() for b in bins]
    days: dict[date, set[int]] = {}
    for d, title in events:
        if d < today:
            continue
        t = title.casefold()
        hit = {i for i, w in enumerate(words) if w and w in t}
        if hit:
            days.setdefault(d, set()).update(hit)
    return [(d, tuple(sorted(days[d]))) for d in sorted(days)]


# ---- the facts ------------------------------------------------------------------------------------------------


def colour_of(name: str, people: Sequence[str]) -> int:
    """The index of a person's colour: their place among the people."""
    return next((i for i, p in enumerate(people) if p.casefold() == name.casefold()), 0)


def person(name: str, people: Sequence[str], level: str) -> dict[str, Any]:
    """``who`` and the colour index ``i`` of one person; a hidden person has neither (a colour names too)."""
    who = label(name, people, level) if name else ""
    return {"who": who, "i": colour_of(name, people) if who else -1}


def redact(facts: Mapping[str, Any], level: str) -> dict[str, Any]:
    """The facts of a household source at ``level`` (or stricter than they are). The source publishes what this makes
    of the full facts, and a box or page with a stricter ``privacy`` of its own runs it again."""
    level = stricter(str(facts.get("privacy") or "names"), level)
    people = tuple(facts.get("people") or ())  # only there at level "names"

    def free(s: Any) -> str:
        return scrub(str(s), people, level)

    def who(row: Mapping[str, Any]) -> dict[str, Any]:
        name = str(row.get("who") or "")
        if level == "names":
            return {"who": name, "i": row.get("i", -1)}
        if level == "hidden":
            return {"who": "", "i": -1}
        if people:  # from names
            return person(name, people, level) if name else {"who": "", "i": -1}
        return {"who": name, "i": row.get("i", -1)}

    out = dict(facts)
    out["privacy"] = level
    if level != "names":
        out.pop("people", None)
    out["bins"] = [{**b, "name": free(b["name"]), "contents": free(b["contents"])} for b in facts.get("bins") or ()]
    out["turns"] = [{**t, "task": free(t["task"]), **who(t)} for t in facts.get("turns") or ()]
    out["dinner"] = [{**d, "dish": free(d["dish"]),
                      "cooks": [w for w in (who(c) for c in d.get("cooks") or ()) if w["who"]]}
                     for d in facts.get("dinner") or ()]
    out["events"] = [{**e, "title": BUSY if level == "hidden" else free(e["title"]),
                      "people": [] if level == "hidden" else [who(c) for c in e.get("people") or ()]}
                     for e in facts.get("events") or ()]
    mark = facts.get("mark")
    if mark:
        out["mark"] = {**mark, "name": MARKED if level == "hidden" else free(mark["name"])}
    return out
