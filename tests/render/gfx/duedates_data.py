"""Synthetic due dates of an invented laboratory (#993)."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core import boards as B
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.due_dates import board_def, build_snapshot

NOW = datetime(2027, 3, 10, 12, 0, tzinfo=timezone.utc).timestamp()
OPTIONS = {"title": "Lab checks", "items": [
    {"name": "Eyewash and shower test", "date": "2027-03-08", "repeat": "weekly", "warn": "2", "crit": "off"},
    {"name": "Balance 3 calibration", "date": "2027-03-15", "repeat": "6m"},
    {"name": "Fume hood inspection", "date": "2027-03-31", "repeat": "yearly"},
    {"name": "Autoclave service", "date": "2027-05-20", "repeat": "yearly"},
    {"name": "Gas cylinder order", "date": "2027-06-30", "repeat": "monthly"},
    {"name": "Pipette set to the workshop", "date": "2027-09-01"},
]}


def engine(options=OPTIONS, now=NOW):
    clock = [now]
    eng = B.BoardEngine(lambda: clock[0])
    eng.configure("due", [board_def("due", options)])
    return eng, clock


def view(options=OPTIONS, now=NOW, state=SourceState.FRESH, eng=None):
    eng = eng or engine(options, now)[0]
    snap = build_snapshot(eng, eng.defs("due")[0])
    return SourceView("due", snap.items, snap.facts, SourceStatus(state=state, last_ok=now), now)
