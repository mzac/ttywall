"""frab-style schedule JSON (as pretalx publishes it at ``/<event>/schedule/export/schedule.json``) -> talks by
room, for the ``rooms`` source. Pure: a decoded document in, plain records out. Speakers are only read on request;
pictures and biographies never."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from typing import Any, Collection
from zoneinfo import ZoneInfo

from ttywall.plugins._ical import clean

MAX_TALKS = 5000


class NotSchedule(ValueError):
    """The answer is not a schedule document."""


@dataclass(frozen=True)
class Talk:
    uid: str
    room: str
    title: str
    start: float
    end: float
    speakers: str = ""


@dataclass(frozen=True)
class Schedule:
    title: str
    url: str                        # the event's public address ("" when the document names none)
    rooms: tuple[str, ...]
    talks: tuple[Talk, ...]


def _duration(text: Any) -> float:
    """``HH:MM`` (or ``D:HH:MM``) in seconds."""
    parts = [int(p) for p in str(text).split(":")]
    if not 2 <= len(parts) <= 3 or min(parts) < 0:
        raise ValueError("not a duration")
    days, hours, minutes = [0] * (3 - len(parts)) + parts
    return days * 86400.0 + hours * 3600.0 + minutes * 60.0


def _zone(name: Any) -> tzinfo:
    try:
        return ZoneInfo(str(name))
    except Exception:  # noqa: BLE001
        return timezone.utc


def parse(doc: Any, *, tracks: Collection[str] = (), speakers: bool = False) -> Schedule:
    """``tracks`` (names, any case): only talks of these tracks. One odd talk does not cost the others."""
    try:
        schedule = doc["schedule"]
        conf = schedule["conference"]
        days = list(conf["days"])
    except (KeyError, TypeError):
        raise NotSchedule("the answer is not a schedule (no schedule.conference.days)") from None
    tz = _zone(conf.get("time_zone_name"))
    wanted = {t.strip().casefold() for t in tracks if t.strip()}
    rooms: dict[str, None] = {}
    for r in conf.get("rooms") or []:
        if isinstance(r, dict) and r.get("name"):
            rooms.setdefault(clean(r["name"], 40))
    talks: list[Talk] = []
    for day in days:
        by_room = day.get("rooms") if isinstance(day, dict) else None
        if not isinstance(by_room, dict):
            continue
        for room, entries in by_room.items():
            room = clean(room, 40)
            rooms.setdefault(room)
            for t in entries if isinstance(entries, list) else []:
                if len(talks) >= MAX_TALKS:
                    break
                try:
                    if wanted and str(t.get("track") or "").strip().casefold() not in wanted:
                        continue
                    begin = datetime.fromisoformat(str(t["date"]))
                    if begin.tzinfo is None:
                        begin = begin.replace(tzinfo=tz)
                    start = begin.timestamp()
                    end = start + _duration(t["duration"])
                    if end <= start:
                        continue
                    who = ""
                    if speakers:
                        who = clean(", ".join(str(p.get("public_name") or p.get("name") or "")
                                              for p in t.get("persons") or [] if isinstance(p, dict)), 80)
                    talks.append(Talk(clean(t.get("guid") or t.get("id") or "", 80), room,
                                      clean(t.get("title") or ""), start, end, who))
                except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                    continue
    url = str(conf.get("url") or schedule.get("url") or schedule.get("base_url") or "")
    url = clean(url, 80)
    if not url.lower().startswith(("http://", "https://")) or "@" in url or "?" in url:
        url = ""
    return Schedule(clean(conf.get("title") or "", 60), url, tuple(rooms), tuple(talks))
