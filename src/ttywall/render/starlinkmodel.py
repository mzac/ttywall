"""What the Starlink pictures show (#746), read from the items and facts of a ``starlink`` source: used by the
graphics page and the pixel box (``render/gfx/starlink.py``). Hashable, so a picture is drawn again only when it
changes; positions move in steps (history: one poll, outage bar: one minute). Pure: no Pillow, no I/O."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

WINDOW = 3600.0             # the history plot
DAY = 86400.0
ALERT_TEXT = {"motors_stuck": "motors stuck", "thermal_throttle": "thermal throttling",
              "thermal_shutdown": "thermal shutdown", "mast_not_near_vertical": "mast not vertical",
              "unexpected_location": "unexpected location", "slow_ethernet_speeds": "slow Ethernet link",
              "roaming": "roaming", "install_pending": "software update pending"}
ORDER = {"crit": 0, "unknown": 1, "warn": 2, "info": 3, "ok": 4}


@dataclass(frozen=True)
class Outage:
    ago: int                    # seconds since it began
    dur: int
    cause: str
    now: bool


@dataclass(frozen=True)
class Sample:
    x: float                    # 0 = an hour before the right edge, 1 = the right edge
    down: float | None
    up: float | None
    latency: float | None
    loss: float | None
    joined: bool                # no gap in time since the sample before


@dataclass(frozen=True)
class Dish:
    reason: str                 # "" = current data; else why nothing can be said
    state: str = "unknown"      # connected | searching | booting | unknown
    cause: str = ""
    for_s: int | None = None    # how long the outage in progress has lasted
    uptime: int | None = None
    down: float | None = None
    up: float | None = None
    latency: float | None = None
    loss: float | None = None
    obstruction: float | None = None
    obstructed_now: bool | None = None
    obstruction_warn: float = 0.0
    loss_warn: float = 0.0
    latency_warn: float = 0.0
    link_level: str = "unknown"
    obstruction_level: str = "ok"
    loss_level: str = "ok"
    latency_level: str = "ok"
    alerts: tuple[tuple[str, str], ...] = ()        # (level, text), worst first
    outages: tuple[Outage, ...] | None = None       # newest first; None: unknown
    outage_seconds: int = 0
    hardware: str = ""
    software: str = ""
    interval: int = 30
    samples: tuple[Sample, ...] = ()
    bands: tuple[tuple[float, float], ...] = ()     # link-down spans of the history plot, as x

    @property
    def level(self) -> str:
        return min((self.link_level, self.obstruction_level), key=lambda s: ORDER.get(s, 5))


def text(x: Any, limit: int = 40) -> str:
    """Text from the dish on one line, printable characters only."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(x or "")[:4 * limit]).split())[:limit]


def num(x: Any) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return float(x) if math.isfinite(x) else None


def _reason(view: Any) -> str:
    if view is None:
        return "source not found"
    state = view.status.state.value
    if view.facts and not (isinstance(view.facts.get("state"), str) and isinstance(view.facts.get("outages"), list)):
        return "not a starlink source"
    if state == "fresh" and view.status.last_ok is not None and view.facts:
        return ""
    if view.status.last_ok is None and state in ("fresh", "stale"):
        return "waiting for data"
    return {"auth_failed": "the dish refused the request", "failed": "the dish cannot be reached"}.get(state, "data is stale")


def _level(view: Any, key: str) -> str:
    it = view.item(key)
    return it.severity.label if it is not None else "ok"


def _history(facts: Any, now: float, interval: float, current: bool,
             outages: list[tuple[float, float]]) -> tuple[tuple[Sample, ...], tuple[tuple[float, float], ...]]:
    at = [num(a) for a in facts.get("history_at") or ()]
    series = [list(facts.get(f"history_{k}") or ()) for k in ("down", "up", "latency", "loss")]
    last = next((a for a in reversed(at) if a is not None), None)
    end = now - now % 30
    if current and last is not None and now - last < 2 * interval + 5:
        end = last                                  # the newest sample sits on the right edge until the next one
    out: list[Sample] = []
    prev = None
    for i, a in enumerate(at):
        if a is None or a < end - WINDOW or a > end + 1:
            continue
        vals = [num(s[i - len(at)]) if len(s) >= len(at) - i else None for s in series]
        out.append(Sample(round((a - end) / WINDOW + 1, 5), *vals,
                          joined=prev is not None and a - prev <= 2.5 * interval))
        prev = a
    bands = []
    for start, dur in outages:
        a, b = (start - end) / WINDOW + 1, (start + dur - end) / WINDOW + 1
        if b > 0 and a < 1:
            bands.append((round(max(0.0, a), 5), round(min(1.0, b), 5)))
    return tuple(out), tuple(sorted(bands))


def dish(view: Any, now: float, *, history: bool = True) -> Dish:
    """``view``: the starlink source's ``SourceView`` (None: no such source); ``history`` = also the last hour."""
    reason = _reason(view)
    if view is None or reason == "not a starlink source":
        return Dish(reason=reason)
    f = view.facts
    interval = num(f.get("interval")) or 30.0
    raw: list[tuple[float, float, str]] = []
    for o in f.get("outages") or ():
        if isinstance(o, dict):
            start, dur = num(o.get("at")), num(o.get("dur"))
            if start is not None and dur is not None:
                raw.append((start, max(0.0, dur), text(o.get("cause"), 20)))
    raw.sort(reverse=True)
    samples, bands = _history(f, now, interval, not reason, [(a, d) for a, d, _ in raw]) if history else ((), ())
    if reason:          # old values are never shown as current ones; the history keeps its place in time
        return Dish(reason=reason, interval=int(interval), samples=samples, bands=bands,
                    latency_warn=num(f.get("latency_warn")) or 0.0, loss_warn=num(f.get("loss_warn")) or 0.0,
                    obstruction_warn=num(f.get("obstruction_warn")) or 0.0)
    state = text(f.get("state"), 12) or "unknown"
    link = _level(view, "link")
    if state != "connected" and link == "ok":
        link = "info"                               # a tick must not sit next to "searching"
    running = num(f.get("outage_now"))
    t = now - now % 60
    outages = tuple(Outage(max(0, int((t - a) // 60) * 60), int(d), c, n == 0 and running is not None and state != "connected")
                    for n, (a, d, c) in enumerate(raw) if a + d >= t - DAY)
    alerts = []
    for name in f.get("alerts") or ():
        key = text(name)
        it = view.item(f"alert/{key}")
        alerts.append((it.severity.label if it is not None else "info", ALERT_TEXT.get(key, key)))
    alerts.sort(key=lambda a: (ORDER.get(a[0], 5), a[1]))
    uptime = num(f.get("uptime"))
    now_flag = f.get("obstructed_now")
    return Dish(
        reason="", state=state, cause=text(f.get("cause"), 24), for_s=None if running is None else int(running),
        uptime=None if uptime is None else int(uptime), down=num(f.get("down_mbps")), up=num(f.get("up_mbps")),
        latency=num(f.get("latency_ms")), loss=num(f.get("loss_pct")), obstruction=num(f.get("obstruction_pct")),
        obstructed_now=now_flag if isinstance(now_flag, bool) else None,
        obstruction_warn=num(f.get("obstruction_warn")) or 0.0, loss_warn=num(f.get("loss_warn")) or 0.0,
        latency_warn=num(f.get("latency_warn")) or 0.0, link_level=link,
        obstruction_level=_level(view, "obstruction"), loss_level=_level(view, "loss"),
        latency_level=_level(view, "latency"), alerts=tuple(alerts), outages=outages,
        outage_seconds=int(num(f.get("outage_seconds_24h")) or 0), hardware=text(f.get("hardware")),
        software=text(f.get("software")), interval=int(interval), samples=samples, bands=bands)


def fmt_dur(s: float) -> str:
    s = int(round(s))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s" if s % 60 else f"{s // 60} min"
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


def fmt_ago(s: float) -> str:
    s = int(s)
    return f"{s // 3600} h {s % 3600 // 60:02d} min ago" if s >= 3600 else f"{s // 60} min ago"


def fmt_uptime(s: float) -> str:
    s = int(s)
    return f"{s // 86400} d {s % 86400 // 3600} h" if s >= 86400 else f"{s // 3600} h {s % 3600 // 60:02d} min"


def fmt_rate(v: float | None, decimals: bool = False) -> str:
    if v is None:
        return "–"
    return f"{v:.1f}" if decimals and v < 100 else f"{v:.0f}"


def fmt_pct(v: float | None) -> str:
    if v is None:
        return "–"
    return f"{v:.1f}" if v < 10 else f"{v:.0f}"
