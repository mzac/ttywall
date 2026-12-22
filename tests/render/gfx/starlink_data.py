"""Synthetic Starlink data of the approved mockup (docs/design/new-graphics.md) as a ``SourceView``."""
from __future__ import annotations

import math
import random

from ttywall.core.severity import Severity
from ttywall.core.state import Item, SourceState, SourceStatus, SourceView

NOW = 1_781_360_820.0       # Saturday 2026-06-13 14:27:00 UTC


def _series(bad: bool):
    r = random.Random(7)
    down, up, lat, loss = [], [], [], [0.0] * 120
    for i in range(120):
        burst = 90 * math.exp(-((i - 38) / 9.0) ** 2) + 120 * math.exp(-((i - 92) / 14.0) ** 2)
        down.append(round(max(2.0, 62 + burst + r.uniform(-14, 14) + (60 if i > 112 else 0)), 2))
        up.append(round(max(0.5, 9 + 0.07 * burst + r.uniform(-2.5, 2.5) + (11 if i > 112 else 0)), 2))
        lat.append(round(31 + r.uniform(-4, 6) + (22 if i in (57, 58) else 0), 1))
    down[-1], up[-1], lat[-1] = 182.4, 22.3, 32.0
    for i, v in ((20, 0.8), (57, 6.5), (58, 2.4), (101, 0.6), (119, 0.1)):
        loss[i] = v
    if bad:
        for i in range(120):
            if 70 <= i < 76 or 88 <= i < 91 or i >= 104:
                down[i], up[i], lat[i], loss[i] = 0.0, 0.0, None, 100.0
            elif 60 <= i:
                down[i], up[i] = round(down[i] * 0.45, 2), round(up[i] * 0.5, 2)
                lat[i], loss[i] = round(48 + r.uniform(-8, 40), 1), round(max(0.0, r.uniform(-6, 14)), 2)
    return down, up, lat, loss


def view(bad: bool = False, *, state=SourceState.FRESH, now: float = NOW, **extra) -> SourceView:
    """The healthy dish of the mockup, or (``bad``) searching, obstructed and throttled. ``extra`` facts win."""
    down, up, lat, loss = _series(bad)
    at = [now - 30.0 * (119 - i) for i in range(120)]
    if bad:
        outs = [(21 * 3600 + 2400, 38, "obstructed"), (17 * 3600 + 300, 14, "no satellites"),
                (9 * 3600 + 1800, 310, "obstructed"), (5 * 3600 + 600, 95, "obstructed"), (25 * 60, 180, "obstructed"),
                (16 * 60, 90, "obstructed"), (8 * 60, 480, "obstructed")]
        alerts = ["thermal_throttle", "install_pending"]
    else:
        outs, alerts = [(3 * 3600 + 720, 14, "no satellites")], []
    facts = {"state": "searching" if bad else "connected", "cause": "obstructed" if bad else "",
             "uptime": 12 * 86400 + 4 * 3600 + 780.0, "down_mbps": down[-1], "up_mbps": up[-1],
             "loss_pct": 100.0 if bad else 0.1, "obstruction_pct": 9.2 if bad else 0.4, "obstructed_now": bad,
             "obstruction_warn": 5.0, "loss_warn": 5.0, "latency_warn": 100.0, "alerts": alerts, "interval": 30.0,
             "outages": [{"at": now - a, "dur": float(d), "cause": c} for a, d, c in outs],
             "outages_24h": len(outs), "outage_seconds_24h": float(sum(d for _, d, _ in outs)),
             "hardware": "rev-example", "software": "2026.06.01.example", "history_at": at, "history_down": down,
             "history_up": up, "history_latency": lat, "history_loss": loss}
    if bad:
        facts["outage_now"] = 480.0
    else:
        facts["latency_ms"] = 32.0
    facts.update(extra)

    def item(key, sev, title):
        return Item(key, title, Severity.parse(sev), "", labels={"kind": key.partition("/")[0]})

    items = [item("link", "crit" if bad else "ok", "link"),
             item("obstruction", "warn" if bad else "ok", "obstruction"),
             item("loss", "warn" if bad else "ok", "packet loss")]
    if not bad:
        items.append(item("latency", "ok", "latency"))
    items += [item(f"alert/{a}", "info" if a == "install_pending" else "warn", a) for a in alerts]
    return SourceView("dish", tuple(items), facts, SourceStatus(state=state, last_ok=now - 5), now)
