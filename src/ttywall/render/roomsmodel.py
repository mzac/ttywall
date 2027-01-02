"""What a ``rooms`` source says (#811), read back from its items and facts: used by the text widgets and the page.
Pure: no Pillow, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ttywall.render import resourcemodel as R

OUT_TITLE = "Out of order"
STATES = {"stale": "stale", "failed": "source failed", "auth_failed": "access refused", "starting": "waiting for data"}


@dataclass(frozen=True)
class Board:
    state: str                              # "" = current; else why the data is old or missing
    tz: str
    now: float
    day_end: float                          # the next local midnight
    rows: tuple[R.Row, ...]
    notices: tuple[tuple[str, str], ...]    # (room, title) of today's all-day entries
    free_text: str
    busy_only: bool
    age: float | None                       # seconds since the calendars were read
    failing: int = 0                        # rooms whose data is old or was never read
    kind: str = "rooms"                     # or "instruments" (#994): the words

    @property
    def noun(self) -> str:
        return "instrument" if self.kind == "instruments" else "room"

    @property
    def heading(self) -> str:
        return "Instruments" if self.kind == "instruments" else "Rooms"


def zone(tz: str) -> Any:
    try:
        return ZoneInfo(tz or "UTC")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def clock(epoch: float, tz: Any, hour_format: str = "24h") -> str:
    d = datetime.fromtimestamp(epoch, tz)
    if hour_format == "12h":
        return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"
    return f"{d:%H:%M}"


def when(epoch: float, board: Board, hour_format: str = "24h") -> str:
    """A time, with "tomorrow" or the weekday when it is not today."""
    tz = zone(board.tz)
    text = clock(epoch, tz, hour_format)
    if epoch < board.day_end:
        return text
    d, today = datetime.fromtimestamp(epoch, tz).date(), datetime.fromtimestamp(board.now, tz).date()
    return f"tomorrow {text}" if (d - today).days == 1 else f"{d:%a} {text}"


def until(epoch: float, board: Board, hour_format: str = "24h") -> str:
    """The end of something that is on: with the weekday when that is later than the coming night."""
    tz = zone(board.tz)
    text = clock(epoch, tz, hour_format)
    return text if epoch <= board.day_end + 6 * 3600 else f"{datetime.fromtimestamp(epoch, tz):%a} {text}"


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def board(view: Any, *, tz: str = "", now: float | None = None) -> Board | None:
    """None: there is no such source, or it is not a rooms source that has published."""
    if view is None:
        return None
    facts = view.facts
    rooms = facts.get("rooms")
    if not isinstance(rooms, (list, tuple)):
        return None
    now = view.now if now is None else now
    tz = tz or str(facts.get("tz") or "UTC")
    z = zone(tz)
    today = datetime.fromtimestamp(now, z).date()
    day0 = datetime.combine(today, time(), z).timestamp()
    day_end = datetime.combine(today + timedelta(days=1), time(), z).timestamp()
    slots: dict[str, list[R.Slot]] = {}
    allday: list[tuple[str, float, float, str]] = []
    for it in view.items:
        lab = it.labels
        if lab.get("kind") != "event":
            continue
        try:
            start, end = float(lab["start"]), float(lab["end"])
        except (KeyError, ValueError):
            continue
        if lab.get("out"):
            note = "" if it.title == OUT_TITLE else it.title
            slots.setdefault(lab.get("room", ""), []).append(R.Slot(start, end, OUT_TITLE, note, out=True))
        elif lab.get("allday"):
            if start < day_end and end > day0:
                allday.append((lab.get("room", ""), start, end, it.title))
        else:
            slots.setdefault(lab.get("room", ""), []).append(R.Slot(start, end, it.title, lab.get("speakers", "")))
    status = view.status.state.value
    soon_s = (_num(facts.get("soon_minutes")) or 0) * 60
    booking = facts.get("allday") == "booking"
    rows: list[R.Row] = []
    notices: list[tuple[str, str]] = []
    failing = 0
    for n, r in enumerate(rooms):
        if not isinstance(r, dict):
            continue
        rid, name = str(r.get("id", n)), str(r.get("name") or "")
        mine = slots.get(rid, [])
        days = [(s, e, t) for room_id, s, e, t in allday if room_id == rid]
        if booking:
            mine = mine + [R.Slot(s, e, t, "all day") for s, e, t in days]
        else:
            notices += [(name, t) for _, _, t in days]
        marked = r.get("out")
        marked = marked if isinstance(marked, str) else None
        if facts.get("hide_empty") and marked is None and not days and not any(s.start < day_end and s.end > day0 for s in mine) \
                and r.get("read", True) and not r.get("stale"):
            continue
        since = _num(r.get("since")) if r.get("stale") else None
        failing += 1 if r.get("stale") or not r.get("read", True) else 0
        rows.append(R.row(R.Resource(name, tuple(mine), since, bool(r.get("read", True)), marked), now, day_end=day_end,
                          soon_s=soon_s))
    fetched = _num(facts.get("fetched"))
    return Board("" if status == "fresh" else STATES.get(status, status.replace("_", " ")), tz, now, day_end,
                 tuple(rows), tuple(notices), str(facts.get("free_text") or "Free"), bool(facts.get("busy_only")),
                 None if fetched is None else max(0.0, now - fetched), failing,
                 "instruments" if facts.get("kind") == "instruments" else "rooms")
