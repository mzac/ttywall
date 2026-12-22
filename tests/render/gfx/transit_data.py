"""Synthetic departure board data of the approved mockup (docs/design/new-graphics.md) as a ``SourceView``."""
from __future__ import annotations

from ttywall.core.severity import Severity
from ttywall.core.state import Item, SourceState, SourceStatus, SourceView

NOW = 1_781_595_720.0      # Tuesday 2026-06-16 07:42:00 UTC

NORMAL = [
    ("1042", "Mill Lane", [("4", "Northfield", 3, 0), ("17", "Eastgate Loop", 8, 4), ("4", "Northfield", 15, 0),
                           ("N2", "Quarry Hill via Old Market", 22, 0), ("17", "Eastgate Loop", 31, 1)]),
    ("2210", "Harbour Square", [("T1", "Westbrook Park", 0, 0), ("T1", "Westbrook Park", 9, 0),
                                ("36", "Ferry Terminal", 12, 0), ("T3", "Linden Gardens", 19, None),
                                ("36", "Ferry Terminal", 27, 0)]),
]
DISRUPTED = [
    ("1042", "Mill Lane", [("4", "Northfield", 2, None, "crit"), ("17", "Eastgate Loop", 9, 6),
                           ("4", "Northfield", 17, 3), ("N2", "Quarry Hill via Old Market", 22, 0),
                           ("4", "Northfield", 29, None, "info")]),
    ("2210", "Harbour Square", [("T1", "Westbrook Park", 14, 12), ("36", "Ferry Terminal", 16, 2),
                                ("T1", "Westbrook Park", 24, 11), ("T3", "Linden Gardens", 26, None),
                                ("36", "Ferry Terminal", 33, 0)]),
]
ALERTS = [
    ("crit", "no service", "4", "Line 4 suspended between Mill Lane and Northfield",
     "A burst water main has closed Canal Road. Line 4 turns back at Mill Lane until further notice; use line 17 to "
     "Eastgate Loop and change there."),
    ("info", "accessibility issue", "T1,T3", "Lift out of order at Harbour Square",
     "Step-free access to the tram platforms is by the ramp on the Quay Street side."),
]


def view(stops=NORMAL, alerts=(), *, delay_warn: int = 5, state=SourceState.FRESH, static: bool = True,
         feed_age: int = 14, now: float = NOW) -> SourceView:
    items = []
    for order, (sid, name, rows) in enumerate(stops):
        for n, row in enumerate(rows):
            route, dest, mins, delay = row[:4]
            cancelled = len(row) > 4
            late = not cancelled and delay is not None and delay >= delay_warn
            sev = row[4] if cancelled else "info" if late and n == 0 else "ok"
            items.append(Item(f"dep/{sid}/{n}", f"{route} {dest}", Severity.parse(sev), "",
                              labels={"kind": "departure", "stop": sid, "stop_name": name, "route": route,
                                      "dest": dest if static else "", "order": str(order),
                                      "time": str(int(now) + mins * 60),
                                      "delay": "" if delay is None else str(delay * 60),
                                      "cancelled": "1" if cancelled else "", "late": "1" if late else ""}))
    for n, (sev, effect, routes, head, detail) in enumerate(alerts):
        items.append(Item(f"alert/{n}", head, Severity.parse(sev), detail,
                          labels={"kind": "alert", "routes": routes, "effect": effect}))
    facts = {"departures": sum(len(s[2]) for s in stops), "alerts": len(alerts),
             "cancelled": sum(1 for s in stops for r in s[2] if len(r) > 4), "feed_age": feed_age,
             "static_names": static, "stops": [{"id": s, "name": n} for s, n, _ in stops], "look_ahead_minutes": 60}
    return SourceView("tr", tuple(items), facts, SourceStatus(state=state, last_ok=now - 5), now)
