"""What a ``due_dates`` source shows now (#993): from its facts, for the text widgets and the pixel box
(``render/gfx/duedates.py``). The days are counted at the time of drawing, in the source's time zone, so a picture is
right after midnight even before the source has published again. Hashable. Pure: no Pillow, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ttywall.core import duedates as D

WORD = {"crit": "CRIT", "warn": "WARN"}


@dataclass(frozen=True)
class Row:
    id: str
    name: str
    due: date
    days: int
    level: str          # ok | warn | crit
    done: bool
    repeat: str


@dataclass(frozen=True)
class Model:
    reason: str         # why there is nothing to draw ("" when there is)
    state: str          # "" = current, else why the data is old
    title: str
    today: date | None
    rows: tuple[Row, ...]       # open ones by date, then the done ones

    @property
    def open(self) -> tuple[Row, ...]:
        return tuple(r for r in self.rows if not r.done)

    def count(self, level: str) -> int:
        return sum(1 for r in self.rows if r.level == level and not r.done)


def _state(view: Any) -> str:
    state = view.status.state.value
    if state == "fresh" and view.status.last_ok is not None:
        return ""
    if view.status.last_ok is None and state == "stale":
        return "waiting for data"
    return {"auth_failed": "sign-in failed", "failed": "source failed"}.get(state, "data is stale")


def _nothing(reason: str) -> Model:
    return Model(reason, "", "", None, ())


def model(view: Any, now: float) -> Model:
    if view is None:
        return _nothing("source not found")
    facts = view.facts
    if "rows" not in facts or "tz" not in facts:
        return _nothing(_state(view) or "not a due dates source")
    try:
        tz: Any = ZoneInfo(str(facts["tz"]))
    except Exception:  # noqa: BLE001
        tz = timezone.utc
    today = datetime.fromtimestamp(now, tz).date()
    rows = []
    for r in facts["rows"]:
        due = date.fromisoformat(r["due"])
        days = (due - today).days
        level = "ok" if r["done"] else D.level_of(days, r["warn"], r["crit"])
        rows.append(Row(r["id"], r["name"], due, days, level, bool(r["done"]), r["repeat"]))
    return Model("" if rows else "no dates yet", _state(view), str(facts.get("title") or "Due dates"), today, tuple(rows))


def days_text(days: int) -> str:
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    if days > 1:
        return f"in {days} days"
    return f"{-days} day{'s' if days != -1 else ''} overdue"


def short_days(days: int) -> str:
    """``days_text`` for a narrow box."""
    if -1 < days < 2:
        return days_text(days)
    return f"in {days}d" if days > 0 else f"{-days}d late"


def date_text(d: date, today: date) -> str:
    """"12 Mar", with the year when it is another one."""
    return f"{d.day} {d.strftime('%b')}" + ("" if d.year == today.year else f" {d.year}")
