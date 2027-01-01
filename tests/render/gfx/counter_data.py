"""An invented bakery for the counter page (#818): built with the real engine, so the facts are what a display gets."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core import boards as B
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.board import build_snapshot

NOW = datetime(2026, 11, 14, 11, 42, tzinfo=timezone.utc).timestamp()
TITLE = "Mill Lane Bakery"
SPECIALS = [["Pumpkin soup", "with a seeded roll", "4.80"], ["Cheese and leek pasty", "warm from the oven", "3.90"],
            ["Apple crumble slice", "with custard", "3.20"], ["Cinnamon knot", "two for 4.00", "2.40"]]
HOURS = {"status": "open", "hours": "7:00 – 18:00", "hours_note": "Sunday 8:00 – 13:00",
         "hours_note2": "Monday closed"}


def engine(*, at: float = NOW) -> tuple[B.BoardEngine, list]:
    clock = [at]
    eng = B.BoardEngine(lambda: clock[0])
    eng.configure("shop", B.parse_defs("shop", {"boards": [{"id": "counter", "label": "Counter", "kind": "counter"}]}))
    return eng, clock


def do(eng: B.BoardEngine, action: str, value=None, field: str | None = None) -> dict:
    return eng.command("shop/counter", action, field, value, by="test", origin=f"test{len(eng._posts)}")


def bakery(*, specials: bool = True, hours: bool = True, at: float = NOW) -> tuple[B.BoardEngine, list]:
    """The mockup: 47 just ready, 45 and 44 ready before it, 48 to 51 preparing."""
    eng, t = engine(at=at - 600)
    for n in (44, 45, 47, 48, 49, 50, 51):
        do(eng, "order", n)
    for n in (44, 45):
        do(eng, "call", n)
    if specials:
        do(eng, "set", SPECIALS, "specials")
    if hours:
        for k, v in HOURS.items():
            do(eng, "set", v, k)
    t[0] = at - 30
    do(eng, "call", 47)
    t[0] = at
    return eng, t


def view_of(eng: B.BoardEngine, now: float = NOW, state: SourceState = SourceState.FRESH) -> SourceView:
    snap = build_snapshot("shop", eng)
    return SourceView("shop", (), snap.facts, SourceStatus(state=state, last_ok=now - 1), now)


def view() -> SourceView:
    return view_of(bakery()[0])


def case(name: str):
    """(view, now, alert counts) of one picture."""
    alert, state, now = (0, 0, False), SourceState.FRESH, NOW
    if name == "empty":
        eng = engine()[0]
    elif name == "nospecials":
        eng = bakery(specials=False)[0]
    elif name == "nohours":
        eng = bakery(hours=False)[0]
    else:
        eng, t = bakery()
        if name == "flash":
            do(eng, "call", 48)
        elif name == "later":
            now = t[0] = NOW + 300
        elif name == "busy":
            for n in range(52, 60):
                do(eng, "order", n)
            for n in (48, 49, 50):
                do(eng, "call", n)
            now = t[0] = NOW + 30
        elif name == "long":
            do(eng, "set", [["A very long name of a dish that goes on and on", "with a note that is just as long, and "
                             "then some more of it", "1 234.50"]] * 6, "specials")
            do(eng, "set", "Saturdays and public holidays 8–13", "hours_note")
            do(eng, "set", "closed Mondays and Tuesdays", "hours_note2")
            for n in (9996, 9997, 9998, 9999):
                do(eng, "call", n)
            now = t[0] = NOW + 30
        elif name == "closed":
            do(eng, "set", "closed", "status")
        elif name == "crit":
            alert = (1, 0, False)
        elif name == "stale":
            state = SourceState.STALE
    return view_of(eng, now, state), now, alert
