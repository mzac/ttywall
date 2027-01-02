"""Due dates (#993): rows of a name, a date, an optional repeat and the days before at which the row turns amber and
red; the engine behind the ``due_dates`` source (docs/plugins/due_dates.md).

Pure: no I/O, no aiohttp, no Pillow. The dates of the options (or of the imported list) are the truth; "done" is a mark
kept in the board's runtime state: ``{row id: the day up to which it is done}``. A lost or damaged mark means the row is
due on its original date again (fail safe: shown as due, never as done).

A repeating row keeps its place in the calendar: every occurrence is counted from the row's date, so the 31st of a
month stays the 31st after a February, and 29 February is 28 February in the years without one."""
from __future__ import annotations

import calendar
import hashlib
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Iterable, Mapping, Sequence

KIND = "due_dates"
BOARD_ID = "dates"
COLUMNS = ("Name", "Date", "Repeat", "Warn", "Critical")
MAX_TYPED = 100             # rows in the source's options
MAX_ITEMS = 200             # rows in all
MAX_NAME = 60
WARN_DAYS, CRIT_DAYS = 30, 7
MAX_DAYS = 3650
OFF = "off"
MIN_YEAR, MAX_YEAR = 1970, 2999
WORDS = {"daily": (1, "d"), "weekly": (1, "w"), "monthly": (1, "m"), "quarterly": (3, "m"), "yearly": (1, "y")}
_EVERY = re.compile(r"([1-9]\d{0,2}) ?([dwmy])")
Repeat = tuple[int, str]    # (3, "m"): every three months


def text(v: Any, n: int = MAX_NAME) -> str:
    """One line of printable text."""
    s = str(v if v is not None else "")[: 4 * n]
    return " ".join("".join(c if c.isprintable() else " " for c in s).split())[:n]


def parse_date(v: Any) -> date:
    t = str(v or "").strip()
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
            raise ValueError
        d = date.fromisoformat(t)
    except ValueError:
        raise ValueError("a date such as 2027-03-15") from None
    if not MIN_YEAR <= d.year <= MAX_YEAR:
        raise ValueError(f"a year from {MIN_YEAR} to {MAX_YEAR}")
    return d


def parse_repeat(v: Any) -> Repeat | None:
    """None: once."""
    t = str(v or "").strip().casefold()
    if t in ("", "once", "-"):
        return None
    if t in WORDS:
        return WORDS[t]
    m = _EVERY.fullmatch(t)
    if not m:
        raise ValueError("repeat: once, daily, weekly, monthly, quarterly, yearly or such as 6m, 2w, 90d, 2y")
    return int(m.group(1)), m.group(2)


def parse_level(v: Any, default: int | None) -> int | None:
    """Days before the date; None: the level is off. Empty: ``default``."""
    t = str(v if v is not None else "").strip().casefold()
    if t == "":
        return default
    if t == OFF or v is False:   # YAML reads an unquoted ``off`` as false
        return None
    if not re.fullmatch(r"\d{1,4}", t) or int(t) > MAX_DAYS:
        raise ValueError(f"days from 0 to {MAX_DAYS}, or off")
    return int(t)


def add_months(d: date, n: int) -> date:
    """``d`` moved by ``n`` months; a day the month does not have becomes its last."""
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def occurrence(anchor: date, rep: Repeat, k: int) -> date:
    """The ``k``-th date of a series that starts at ``anchor`` (0), always counted from the anchor."""
    n, unit = rep
    if unit in "dw":
        return anchor + timedelta(days=k * n * (7 if unit == "w" else 1))
    return add_months(anchor, k * n * (12 if unit == "y" else 1))


def next_after(anchor: date, rep: Repeat, day: date) -> date | None:
    """The first date of the series after ``day`` (never before ``anchor``); None past the end of the calendar."""
    n, unit = rep
    if day < anchor:
        return anchor
    if unit in "dw":
        k = (day - anchor).days // (n * (7 if unit == "w" else 1))
    else:
        k = ((day.year - anchor.year) * 12 + day.month - anchor.month) // (n * (12 if unit == "y" else 1))
    try:
        k = max(0, k - 1)
        while (d := occurrence(anchor, rep, k)) <= day:
            k += 1
        return d
    except (ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class Row:
    id: str
    name: str
    date: date
    repeat: str              # as written ("" = once)
    every: Repeat | None
    warn: int | None         # days before; None = off
    crit: int | None


def row_id(name: str, day: date, every: Repeat | None) -> str:
    """Stable across a reorder and a change of the levels; a changed name, date or repeat is a new row (and so not
    done)."""
    seed = f"{name.casefold()}|{day.isoformat()}|{'' if every is None else f'{every[0]}{every[1]}'}"
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")[:30] or "row"
    return f"{slug}-{hashlib.sha256(seed.encode()).hexdigest()[:8]}"


def make_row(name: Any, day: Any, repeat: Any = "", warn: Any = "", crit: Any = "",
             defaults: tuple[int | None, int | None] = (WARN_DAYS, CRIT_DAYS)) -> Row:
    """Raises ``ValueError(<what is wrong>)``."""
    n = text(name)
    if not n:
        raise ValueError("no name")
    d = parse_date(day)
    every = parse_repeat(repeat)
    word = "" if every is None else str(repeat).strip().casefold()
    return Row(row_id(n, d, every), n, d, word, every, parse_level(warn, defaults[0]), parse_level(crit, defaults[1]))


def check_row(cells: list[str]) -> list[str]:
    """One row of the board's list (``COLUMNS``); raises ``ValueError``."""
    make_row(*cells[:5])
    return cells


def defaults_of(options: Mapping[str, Any]) -> tuple[int | None, int | None]:
    out = []
    for key, fallback in (("warn_days", WARN_DAYS), ("crit_days", CRIT_DAYS)):
        try:
            out.append(parse_level(options.get(key), fallback))
        except ValueError:
            out.append(fallback)
    return out[0], out[1]


def typed_rows(options: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [r for r in (options.get("items") or [])[:MAX_TYPED] if isinstance(r, Mapping)]


def rows_of(options: Mapping[str, Any], listed: Iterable[Sequence[str]] = ()) -> list[Row]:
    """The rows of the options, then those of the imported list; the same row twice counts once. A broken row is left
    out (``check_options`` and the list's import report them)."""
    defaults = defaults_of(options)
    raw = [(r.get("name"), r.get("date"), r.get("repeat"), r.get("warn"), r.get("crit")) for r in typed_rows(options)]
    out: dict[str, Row] = {}
    for cells in [*raw, *listed]:
        try:
            row = make_row(*cells[:5], defaults=defaults)
        except (ValueError, TypeError):
            continue
        out.setdefault(row.id, row)
        if len(out) >= MAX_ITEMS:
            break
    return list(out.values())


def check_options(options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
    """What is wrong with a source's options: ``(path, reason)``, or None."""
    for i, r in enumerate(options.get("items") or []):
        if not isinstance(r, Mapping):
            return ["items", i], "a row has a name and a date"
        for key, check in (("name", lambda v: None if text(v) else _no_name()), ("date", parse_date),
                           ("repeat", parse_repeat), ("warn", lambda v: parse_level(v, None)),
                           ("crit", lambda v: parse_level(v, None))):
            try:
                check(r.get(key))
            except ValueError as e:
                return ["items", i, key], str(e)
    return None


def _no_name() -> None:
    raise ValueError("no name")


# ---- what is due ------------------------------------------------------------------------------------------------


def level_of(days: int, warn: int | None, crit: int | None) -> str:
    """``crit``, ``warn`` or ``ok``. Overdue is always critical; ``None`` switches the early level off."""
    if days < 0 or (crit is not None and days <= crit):
        return "crit"
    return "warn" if warn is not None and days <= warn else "ok"


def through_of(marks: Mapping[str, Any], row: Row) -> date | None:
    try:
        return parse_date(marks.get(row.id)) if row.id in marks else None
    except ValueError:
        return None


def due_of(row: Row, through: date | None) -> tuple[date, bool]:
    """``(the date the row is due, done for good)``."""
    if through is None:
        return row.date, False
    if row.every is None:
        return row.date, through >= row.date
    nxt = next_after(row.date, row.every, through)
    return (nxt, False) if nxt is not None else (row.date, False)


def mark_done(row: Row, marks: Mapping[str, Any], today: date) -> dict[str, str]:
    """``marks`` with ``row`` done today. A repeating row moves to its first date after both today and the date it was
    due (done early counts for that date; done late skips what was missed). A row done for good becomes due again."""
    out = {str(k): str(v) for k, v in marks.items()}
    due, done = due_of(row, through_of(marks, row))
    if done:
        out.pop(row.id, None)
    else:
        out[row.id] = max(due, today).isoformat()
    return out


def evaluate(rows: Sequence[Row], marks: Mapping[str, Any], today: date) -> list[dict[str, Any]]:
    """Every row as it stands today: open ones by date, then the done ones."""
    out = []
    for r in rows:
        due, done = due_of(r, through_of(marks, r))
        days = (due - today).days
        out.append({"id": r.id, "name": r.name, "due": due.isoformat(), "days": days, "done": done,
                    "level": "ok" if done else level_of(days, r.warn, r.crit), "repeat": r.repeat,
                    "warn": r.warn, "crit": r.crit})
    return sorted(out, key=lambda x: (x["done"], x["due"], x["name"].casefold(), x["id"]))


def find(rows: Sequence[Row], marks: Mapping[str, Any], value: Any, today: date) -> Row | None:
    """A row by its id or name; of several with one name the open one that is due first."""
    s = text(value, 200)
    hit = next((r for r in rows if r.id == s), None)
    if hit is not None:
        return hit
    named = {r.id: r for r in rows if r.name.casefold() == s.casefold()}
    return next((named[x["id"]] for x in evaluate(list(named.values()), marks, today)), None)


@dataclass(frozen=True)
class Due:
    """What the board of a ``due_dates`` source knows of its options."""

    options: Mapping[str, Any]

    def rows(self, listed: Iterable[Sequence[str]]) -> list[Row]:
        return rows_of(self.options, listed)

    def __hash__(self) -> int:
        return id(self)
