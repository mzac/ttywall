"""Synthetic data for the "Rocket launches" page (#820): invented rockets, missions and sites (the sites sit in open
ocean on purpose), as a ``SourceView``."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.state import SourceState, SourceStatus, SourceView


def at(day: int, hh: int, mm: int = 0, month: int = 9) -> int:
    return int(datetime(2026, month, day, hh, mm, tzinfo=timezone.utc).timestamp())


NOW = datetime(2026, 9, 23, 13, 17, 43, tzinfo=timezone.utc).timestamp()
SITES = {"Example Island Spaceport": (12.0, -36.0), "North Skerry Range": (62.0, -5.0), "Coral Point": (-12.0, 98.0),
         "Albatross Atoll": (19.0, -168.0), "Windward Station": (-49.0, 70.0)}
TIMELINE = [[-3000, "Prop Load"], [-1200, "GO for Prop Load"], [-420, "Engine Chill"], [-45, "GO for Launch"],
            [0, "Liftoff"], [540, "SECO-1"]]


def row(n: str, net: int, rocket: str, mission: str, site: str, *, status: str = "go", kind: str = "",
        orbit: str = "", pad: str = "", precision: str = "minute", window: int = 0, probability: int | None = None,
        was: int | None = None, timeline: list | None = None, about: str = "") -> dict:
    lat, lon = SITES[site]
    return {"id": n, "rocket": rocket, "mission": mission, "kind": kind, "orbit": orbit, "about": about,
            "provider": "Example Launch Company", "pad": pad, "site": site, "lat": lat, "lon": lon, "status": status,
            "net": net, "precision": precision, "window_start": net, "window_end": net + window,
            "probability": probability, "was": was, "timeline": timeline or []}


def rows(**first) -> list[dict]:
    head = row("a", at(23, 14, 0), "Kestrel 9", "Tern-4", "Example Island Spaceport", kind="Earth observation",
               orbit="Sun-synchronous orbit", pad="Pad 2", window=2700, probability=80, timeline=TIMELINE,
               about="An invented satellite that takes pictures of the example sea.")
    head.update(first)
    return [head,
            row("b", at(24, 6, 30), "Aurora II", "Lighthouse 12", "North Skerry Range", kind="Communications"),
            row("c", at(26, 21, 5), "Minnow", "Smallsat Ride 3", "Coral Point", kind="Rideshare"),
            row("d", at(28, 11, 40), "Kestrel 9", "Station supply CR-7", "Example Island Spaceport", status="tbc",
                kind="Cargo", was=at(28, 9, 10)),
            row("e", at(30, 2, 15), "Vela Heavy", "Lantern", "Albatross Atoll", status="tbc", kind="Astrophysics"),
            row("f", at(2, 0, 0, month=10), "Aurora II", "Stratus-2", "Windward Station", status="tbd",
                kind="Weather satellite", precision="day")]


def view(now: float = NOW, *, state: SourceState = SourceState.FRESH, launches: list | None = None,
         hour_format: str = "24h", filtered: str = "", fetched: float | None = None, **first) -> SourceView:
    facts = {"launches": rows(**first) if launches is None else launches, "count": 6,
             "fetched": int(NOW - 240 if fetched is None else fetched), "tz": "UTC", "hour_format": hour_format,
             "filtered": filtered, "credit": "Launch data: The Space Devs, Launch Library 2", "credit_required": True}
    return SourceView("launches", (), facts, SourceStatus(state=state, last_ok=now - 60), now)
