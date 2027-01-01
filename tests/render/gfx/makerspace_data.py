"""An invented workshop for the makerspace page (#823), built with the plugins' own snapshot where there is one.
18 November 2026 is a Wednesday."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from ttywall.core.severity import Severity
from ttywall.core.state import Item, SourceState, SourceStatus, SourceView
from ttywall.plugins.spaceapi import SpaceApiPlugin
from ttywall.render import gfx


def at(day: int, hour: int, minute: int = 0) -> float:
    return datetime(2026, 11, day, hour, minute, tzinfo=timezone.utc).timestamp()


NOW = at(18, 19, 12)
TITLE = "The Tool Shed"


def view_of(sid: str, facts: dict | None = None, items: tuple = (), state: SourceState = SourceState.FRESH,
            now: float = NOW) -> SourceView:
    return SourceView(sid, tuple(items), facts or {}, SourceStatus(state=state, last_ok=now - 60), now)


def space(open_: bool | None = True, *, since: float = at(18, 17, 30), message: str = "Open evening until 22:00",
          now: float = NOW, state: SourceState = SourceState.FRESH, options: dict | None = None,
          doc: dict | None = None) -> SourceView:
    st = {"lastchange": int(since), "message": message}
    if open_ is not None:
        st["open"] = open_
    doc = doc or {"api_compatibility": ["15"], "space": TITLE, "state": st}
    ctx = SimpleNamespace(config=options or {})
    snap = SpaceApiPlugin(now=lambda: now - 60).snapshot(ctx, doc)
    return view_of("space", snap.facts, snap.items, state, now)


MACHINES = [("Laser cutter", "on", "laser"), ("3D printer 1", "printing", "p1"), ("3D printer 2", "idle", "p2"),
            ("CNC mill", "broken", "cnc"), ("Wood lathe", "off", "lathe"), ("Sewing machines", "off", "sewing"),
            ("Soldering bench", "on", "solder"), ("Vinyl cutter", "off", "vinyl")]
NOTES = {"laser": "until 19:45", "p1": "printing", "cnc": "belt on order", "solder": "2 of 4 places"}


def rows(n: int = 8) -> list[dict]:
    out = []
    for i in range(n):
        name, _v, key = MACHINES[i % 8]
        row = {"name": name if i < 8 else f"{name} ({i // 8 + 1})", "source": "shed", "fact": key}
        if key == "cnc":
            row["note"] = "belt on order"
        elif key in NOTES:
            row["note_fact"] = f"{key}_note"
        out.append(row)
    return out


def shed(values: dict | None = None, state: SourceState = SourceState.FRESH, now: float = NOW) -> SourceView:
    facts = {key: v for _n, v, key in MACHINES}
    facts.update({f"{k}_note": v for k, v in NOTES.items() if k != "cnc"})
    facts.update(values or {})
    return view_of("shed", facts, state=state, now=now)


EVENTS = [(19, 18, 30, "Soldering for beginners"), (21, 10, 0, "Repair café"), (24, 19, 0, "Members' meeting"),
          (28, 14, 0, "Kids build a robot")]


def calendar(state: SourceState = SourceState.FRESH, now: float = NOW) -> SourceView:
    items = tuple(Item(f"event/{i}", title, Severity.OK, "", labels={
        "kind": "event", "start": str(int(at(d, h, m))), "end": str(int(at(d, h, m) + 7200)), "allday": ""})
        for i, (d, h, m, title) in enumerate(EVENTS))
    return view_of("cal", {}, items, state, now)


def printer(state: str = "printing", progress: float | None = 64.0, now: float = NOW,
            source_state: SourceState = SourceState.FRESH) -> SourceView:
    return view_of("p1", {"name": "3D printer 1", "state": state, "progress": progress, "eta": at(18, 20, 40),
                          "file": "Plant pot, part 2 of 3.gcode", "show_filename": True}, state=source_state, now=now)


def options(**more) -> dict:
    return {"source": "space", "title": "", "subtitle": "community workshop",
            "welcome": "Not a member yet? Just come in and ask.", "machines": rows(), "calendar": "cal",
            "printer": "p1", "tz": "UTC", "hour_format": "24h", **more}


def companions(now: float = NOW) -> dict:
    return {"calendar": calendar(now=now), "printer": printer(now=now), "source:shed": shed(now=now)}


def view() -> SourceView:
    return space()


def picture(w: int = 1920, h: int = 1080, *, data: SourceView | None = None, others: dict | None = None,
            now: float = NOW, **more):
    """The page as an image (``more``: page options)."""
    from ttywall.core import makerspaceopts

    opts = makerspaceopts.normalise(options(**more))
    scene = gfx.make_scene("makerspace", w, h, fmt="rgb565", **opts)
    scene.set_data(space(now=now) if data is None else data)
    scene.set_companions(companions(now) if others is None else others)
    return scene.render(now)
