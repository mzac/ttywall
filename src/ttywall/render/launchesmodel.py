"""What the "Rocket launches" page and widgets (#820) show, read from a ``launches`` source's facts. Pure Python.

The countdown runs here, on the server's clock, from the "no earlier than" time the feed gave; the feed itself is
asked seldom. So a passed time is said as passed: nothing here claims a liftoff the source has not reported."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ttywall.render.cells import sanitize
from ttywall.render.onthisdaymodel import local_now  # noqa: F401 (also for the plugin)
from ttywall.render.transitmodel import zone

# status -> (level of the mark, word, short word)
STATUS = {
    "go": ("ok", "Go", "Go"),
    "tbc": ("info", "To be confirmed", "TBC"),
    "tbd": ("unknown", "To be determined", "TBD"),
    "hold": ("warn", "Hold", "Hold"),
    "inflight": ("ok", "In flight", "In flight"),
    "success": ("ok", "Success", "Success"),
    "deployed": ("ok", "Payload deployed", "Deployed"),
    "partial": ("warn", "Partial failure", "Partial"),
    "failure": ("crit", "Failure", "Failure"),
    "unknown": ("unknown", "Status unknown", "?"),
}
FINAL = frozenset(("success", "deployed", "partial", "failure"))
PRECISIONS = ("minute", "hour", "day", "month", "quarter", "half", "year")      # how exact the time is
KEEP_RESULT = 1800                                       # a result stays up this long after the launch time
# a launch without a result leaves the page this long after its time
GONE_AFTER = {"minute": 3 * 3600, "hour": 6 * 3600, "day": 36 * 3600, "month": 32 * 86400,
              "quarter": 32 * 86400, "half": 32 * 86400, "year": 183 * 86400}
SOON = 3600                                              # the rail and the "in N min" pill
RAIL = (-3600, 720)                                      # the count drawn as a rail: T-60 min .. T+12 min


@dataclass(frozen=True)
class Launch:
    id: str
    rocket: str
    mission: str = ""
    kind: str = ""
    about: str = ""
    orbit: str = ""
    provider: str = ""
    pad: str = ""
    site: str = ""
    lat: float | None = None
    lon: float | None = None
    status: str = "unknown"
    net: float = 0.0
    precision: str = "minute"
    window_start: float | None = None
    window_end: float | None = None
    probability: int | None = None          # the source's "weather N % go"
    was: float | None = None                # the time before it last moved
    timeline: tuple[tuple[int, str], ...] = ()

    @property
    def undated(self) -> bool:
        """Not even the day is known: only a month, a quarter, half a year or a year."""
        return self.precision not in ("minute", "hour", "day")


@dataclass(frozen=True)
class Model:
    reason: str = ""            # why there is nothing to show
    old: str = ""               # why the list is not to be taken as current
    launches: tuple[Launch, ...] = ()       # the next one first
    fetched: float = 0.0
    tz: str = "UTC"
    hour_format: str = "24h"
    filtered: str = ""


def _text(v: Any, limit: int) -> str:
    return " ".join(sanitize(str(v)[:limit * 2]).split())[:limit] if isinstance(v, str) else ""


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e11 else None


def _launch(e: Any) -> Launch | None:
    try:
        net = _num(e["net"])
        rocket = _text(e.get("rocket"), 60)
        if net is None or net <= 0 or not rocket:
            return None
        lat, lon = _num(e.get("lat")), _num(e.get("lon"))
        if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
            lat = lon = None
        chance = _num(e.get("probability"))
        steps = tuple((int(a), _text(b, 24)) for a, b in list(e.get("timeline") or ())[:40]
                      if _num(a) is not None and abs(a) < 86400 and _text(b, 24))
        return Launch(
            _text(e.get("id"), 60), rocket, _text(e.get("mission"), 90), _text(e.get("kind"), 40),
            _text(e.get("about"), 200), _text(e.get("orbit"), 40), _text(e.get("provider"), 60), _text(e.get("pad"), 60),
            _text(e.get("site"), 80), lat, lon, e.get("status") if e.get("status") in STATUS else "unknown", net,
            e.get("precision") if e.get("precision") in PRECISIONS else "minute", _num(e.get("window_start")),
            _num(e.get("window_end")), int(chance) if chance is not None and 0 <= chance <= 100 else None,
            _num(e.get("was")), steps)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def upcoming(rows: list[Launch], now: float) -> list[Launch]:
    """The launches still to show, the focal one first: a result stays half an hour, a passed time without a result
    a few hours, and neither holds the first place when the next launch is under an hour away."""
    out = [x for x in sorted(rows, key=lambda x: x.net)
           if now - x.net <= (KEEP_RESULT if x.status in FINAL else GONE_AFTER[x.precision])]
    while len(out) > 1 and now - out[0].net > KEEP_RESULT and out[1].net - now < SOON \
            and out[1].precision == "minute":
        out.pop(0)
    return out


def model(view: Any, now: float) -> Model:
    if view is None:
        return Model(reason="source not found")
    f = view.facts
    fresh = view.status.state.value == "fresh"
    raw = f.get("launches")
    if not isinstance(raw, (list, tuple)):
        if not fresh:
            return Model(reason="the feed cannot be read")
        return Model(reason="not a launches source" if view.items or f else "waiting for data")
    rows = [x for x in map(_launch, raw[:60]) if x is not None]
    count = f.get("count")
    rows = upcoming(rows, now)[:count if type(count) is int and 0 < count <= 10 else 6]
    filtered = _text(f.get("filtered"), 80)
    empty = "no launch passes the filter" if filtered else "no upcoming launch in the feed"
    return Model(reason="" if rows else empty, old="" if fresh else "feed not read lately", launches=tuple(rows),
                 fetched=_num(f.get("fetched")) or 0.0, tz=str(f.get("tz") or view.tz or "UTC"),
                 hour_format="12h" if f.get("hour_format") == "12h" else "24h", filtered=filtered)


# ---------------------------------------------------------------- words and the countdown
def local(t: float, tz: str) -> datetime:
    return datetime.fromtimestamp(t, zone(tz))


def clock(t: float, tz: str, hour_format: str) -> str:
    return clock_text(local(t, tz), hour_format)


def clock_text(d: datetime, hour_format: str) -> str:
    if hour_format == "12h":
        return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"
    return f"{d:%H:%M}"


def day_text(t: float, tz: str) -> str:
    d = local(t, tz)
    return f"{d:%a} {d.day} {d:%b}"


def launch_day(x: Launch, tz: str) -> datetime:
    """The launch time in ``tz``. A time that is only a day (or less exact) is midnight UTC in the feed: that date is
    kept, or it would be the day before west of Greenwich."""
    return local(x.net, tz if x.precision in ("minute", "hour") else "UTC")


def period_text(x: Launch, long: bool = False) -> str:
    """The month, quarter, half or year of an ``undated`` launch (the feed's date is only the end of it)."""
    d = launch_day(x, "UTC")
    if x.precision == "year":
        return f"{d.year}"
    if x.precision == "half":
        return f"{'1st' if d.month <= 6 else '2nd'} half {d.year}"
    if x.precision == "quarter":
        return f"Q{(d.month + 2) // 3} {d.year}"
    return f"{d:%B %Y}" if long else f"{d:%b %Y}"


def when_text(x: Launch, tz: str, hour_format: str) -> str:
    """The launch time as exact as the feed has it."""
    if x.undated:
        return period_text(x, long=True)
    if x.precision == "day":
        return f"{day_text(x.net, "UTC")}, time open"
    about = "about " if x.precision == "hour" else ""
    return f"{day_text(x.net, tz)} {about}{clock(x.net, tz, hour_format)}"


def until_text(x: Launch, now: float) -> str:
    """How far away, short: ``17 h``, ``3 d``, ``42 min``."""
    left = x.net - now
    if x.undated or left < 0:
        return ""
    if left >= 2 * 86400 or x.precision == "day":
        return f"{max(1, round(left / 86400))} d"
    if left >= 3600 or x.precision == "hour":
        return f"{max(1, int(left // 3600))} h"
    return f"{max(1, int(left // 60))} min"


def _hms(s: int) -> str:
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def countdown(x: Launch, now: float) -> tuple[str, str, str]:
    """``(sign, number, note)`` of the hero: ``("T−", "00:42:17", "liftoff in")``. ``sign`` is empty when there is
    no count: a hold, a time that is only a day or a month, or a passed time nobody confirmed."""
    if x.status == "hold":
        return "", "HOLD", "the count is stopped"
    left = x.net - now
    if x.precision == "day":
        days = (local(x.net, "UTC").date() - local(now, "UTC").date()).days
        return "", "today" if days <= 0 else f"{days} day{'' if days == 1 else 's'}", "no launch time yet"
    if x.undated:
        return "", period_text(x), "no launch date yet"
    if x.precision == "hour":
        if left <= 0:
            return "", "any time", "the exact time is not set"
        return "T−", f"{int(left // 86400)} d" if left >= 2 * 86400 else f"{max(1, round(left / 3600))} h", \
            "about; the exact time is not set"
    if left > 0:
        s = int(left) + (1 if left % 1 else 0)
        if s >= 86400:
            return "T−", f"{s // 86400} d {s // 3600 % 24:02d} h", "liftoff in"
        return "T−", _hms(s), "liftoff in"
    if x.status in ("tbc", "tbd", "unknown"):
        return "", "time passed", "not confirmed by the source"
    word = {"success": "launched", "deployed": "launched", "partial": "launched", "failure": "launch failed",
            "inflight": "in flight"}.get(x.status, "time passed, no report yet")
    return "T+", _hms(int(-left)), word


def spoken_status(x: Launch) -> str:
    return STATUS[x.status][1]
