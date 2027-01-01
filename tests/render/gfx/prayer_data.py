"""Synthetic data of the Prayer times page (#814): the times of an invented place (45 N, 1 E) on 20 October 2026,
calculated by the source's own code."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins import _prayer as P

DAY = date(2026, 10, 20)
NOW = datetime(2026, 10, 20, 13, 25, tzinfo=timezone.utc).timestamp()
JOINS = {"fajr": "05:15", "dhuhr": "13:00", "asr": "15:15", "maghrib": "+5", "isha": "19:00", "jumuah": "13:15"}
PLACE = (45.0, 1.0)


def facts(day: date = DAY, joins=JOINS, table=None, place=PLACE, tz: str = "UTC", **extra) -> dict:
    rules = P.Rules(P.METHODS["mwl"])
    days = [P.day_of(rules, place, table or {}, day + timedelta(days=n), ZoneInfo(tz), joins) for n in (-1, 0, 1)]
    return {"prayer_days": days, "tz": tz, "place": "Example Town", "time_format": "",
            "method_title": "Muslim World League", "angles": "Fajr 18°, Isha 17°", "asr": "standard",
            "high_latitude": "angle based", "calculated": place is not None, "has_timetable": bool(table), **extra}


def view(state: SourceState = SourceState.FRESH, now: float = NOW, data: dict | None = None) -> SourceView:
    return SourceView("prayer", (), facts() if data is None else data, SourceStatus(state=state, last_ok=now - 20), now)
