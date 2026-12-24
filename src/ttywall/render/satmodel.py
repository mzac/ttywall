"""What the satellites page and the ``satellites.sky`` pixel box show (#744), read from the items and facts of a
``satellites`` source (``render/gfx/satellites.py`` draws it). Hashable, so a picture is drawn again only when it
changes: times are held at the precision they are shown with. Pure: no Pillow, no I/O.

Nothing here knows where the observer is; the sky plot is made of the azimuth and elevation the source publishes."""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from ttywall.render.transitmodel import clock_text, zone

TRACK_BACK_S = 1500.0


@dataclass(frozen=True)
class Sat:
    norad: int
    name: str
    lat: float
    lon: float
    alt: int
    speed: float
    sunlit: bool
    az: int | None
    el: int | None
    range: int | None

    @property
    def above(self) -> bool:
        return self.el is not None and self.el > 0


@dataclass(frozen=True)
class Pass:
    norad: int
    name: str
    live: bool
    rise: str                       # "HH:MM"
    peak: str
    set: str
    start: int                      # minutes from now (negative: in progress), for the lane
    end: int
    mins: int                       # minutes until the rise (0 while in progress)
    length: int                     # minutes
    max_el: int
    rise_az: int
    set_az: int
    visible: bool
    arc: tuple[tuple[int, int], ...]        # (azimuth, elevation)
    rise_t: float = 0.0             # epoch seconds
    set_t: float = 0.0


@dataclass(frozen=True)
class Track:
    norad: int
    name: str
    period: int                     # seconds
    back: tuple[tuple[float, float], ...]   # (lat, lon), oldest first, ends now
    ahead: tuple[tuple[float, float], ...]  # starts now, one orbit
    marks: tuple[int, ...]          # indexes into ``ahead``: every 15 minutes (slow orbits: 6 per orbit), for the direction arrows


@dataclass(frozen=True)
class Model:
    state: str = ""                 # "" = current; else why there is nothing to show
    no_location: bool = False
    tracked: int = 0
    above: int = 0
    sats: tuple[Sat, ...] = ()
    passes: tuple[Pass, ...] = ()   # not yet over, soonest first
    cur: Pass | None = None
    nxt: Pass | None = None         # the next one to rise
    left: int = 0                   # seconds until ``cur`` sets
    progress: int = 0               # arc point of ``cur`` reached
    hero: int | None = None         # NORAD number the map follows
    track: Track | None = None
    age: float | None = None        # facts elements_age_days
    stale: float | None = None      # days: the newest element set is older than the source allows
    stale_limit: float = 7.0
    error: str = ""                 # the last refresh failed
    error_ago: int | None = None    # minutes
    retry_in: int | None = None
    lost: tuple[str, ...] = ()      # satellites whose element set no longer propagates
    alerts: tuple[tuple[str, str], ...] = ()    # (level, text) of the announced passes
    interval: int = 0
    min_el: int = 10
    hours: int = 24
    cut: bool = False               # the source's pass list is full: there may be more
    utc: int = 0                    # the minute, for day and night (seconds, rounded down to 5 minutes)
    utc_text: str = ""

    def sat(self, norad: int | None) -> Sat | None:
        return next((s for s in self.sats if s.norad == norad), None)


def clean(x: Any, limit: int = 100) -> str:
    """Text from a source on one line, printable characters only."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(x or "")[:4 * limit]).split())[:limit]


def pass_time(when: datetime, hour_format: str) -> str:
    """Time of day of a pass, which can be half a day away: with 12 hours it says AM or PM (#782)."""
    text = clock_text(when, hour_format)
    return f"{text} {'AM' if when.hour < 12 else 'PM'}" if hour_format == "12h" else text


def source_format(view: Any) -> str | None:
    """The source's option ``time_format``: ``24h`` or ``12h``, None when it leaves that to the page and the server."""
    v = view.facts.get("time_format") if view is not None else None
    return v if v in ("24h", "12h") else None


def _num(x: Any, default: float | None = None) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return default
    return v if math.isfinite(v) else default


def _int(x: Any, default: int = 0) -> int:
    v = _num(x)
    return default if v is None else int(round(v))


def state_word(view: Any) -> str:
    if view is None:
        return "source not found"
    state = view.status.state.value
    if state == "fresh" and view.status.last_ok is not None:
        if "tracked" not in view.facts or not isinstance(view.facts.get("sats"), (list, tuple)):
            return "not a satellites source"
        return ""
    if view.status.last_ok is None and state == "stale":
        return "waiting for data"
    return {"auth_failed": "sign-in failed", "failed": "element sets cannot be read"}.get(state, "data is stale")


def _sats(facts: Any) -> list[Sat]:
    out = []
    for r in facts.get("sats") or ():
        if not isinstance(r, dict):
            continue
        lat, lon = _num(r.get("lat")), _num(r.get("lon"))
        if lat is None or lon is None:
            continue
        has = _num(r.get("az")) is not None and _num(r.get("el")) is not None
        out.append(Sat(_int(r.get("norad")), clean(r.get("name"), 24), max(-90.0, min(90.0, lat)), lon,
                       _int(r.get("alt")), round(_num(r.get("speed"), 0.0) or 0.0, 1), bool(r.get("sunlit")),
                       _int(r.get("az")) if has else None, _int(r.get("el")) if has else None,
                       _int(r.get("range")) if has else None))
    return out


def _pass(r: Any, now: float, tz: Any, hour_format: str) -> Pass | None:
    if not isinstance(r, dict):
        return None
    rise, peak, setting = _num(r.get("rise")), _num(r.get("peak")), _num(r.get("set"))
    if rise is None or setting is None or peak is None or setting <= now:
        return None
    try:
        texts = [pass_time(datetime.fromtimestamp(t, tz), hour_format) for t in (rise, peak, setting)]
    except (OverflowError, OSError, ValueError):
        return None
    arc = tuple((_int(a[0]) % 360, max(0, min(90, _int(a[1])))) for a in r.get("arc") or ()
                if isinstance(a, (list, tuple)) and len(a) == 2)
    live = rise <= now
    return Pass(_int(r.get("norad")), clean(r.get("name"), 24), live, texts[0], texts[1], texts[2],
                int((rise - now) // 60), int((setting - now) // 60), 0 if live else int((rise - now) // 60),
                max(1, round((setting - rise) / 60)), _int(r.get("max_el")), _int(r.get("rise_az")),
                _int(r.get("set_az")), bool(r.get("visible")), arc, rise, setting)


def _track(facts: Any, sat: Sat | None, now: float) -> Track | None:
    if sat is None:
        return None
    row = next((t for t in facts.get("tracks") or () if isinstance(t, dict) and _int(t.get("norad")) == sat.norad),
               None)
    if row is None:
        return None
    t0, step, period = _num(row.get("t0")), _num(row.get("step")), _num(row.get("period"))
    pts = row.get("points")
    if t0 is None or not step or step <= 0 or not period or period <= 0 or not isinstance(pts, (list, tuple)):
        return None
    cut = int((now - t0) // step) + 1                  # the first point after now
    if cut < 1 or cut >= len(pts):
        return None
    first = max(0, int(math.ceil((now - TRACK_BACK_S - t0) / step)))
    last = min(len(pts), cut + int(period // step) + 1)

    def take(a: int, b: int) -> list[tuple[float, float]]:
        return [(float(p[0]), float(p[1])) for p in pts[a:b]
                if isinstance(p, (list, tuple)) and len(p) == 2 and _num(p[0]) is not None and _num(p[1]) is not None]

    here = (sat.lat, sat.lon)
    ahead = [here] + take(cut, last)
    every = max(1, round(max(900.0, period / 6.5) / step))      # a slow (navigation, geostationary) orbit: 6 or 7
    # anchored to the orbit, not to "now", so the arrows move with the points
    marks = tuple(i for i in range(1, len(ahead) - 1) if (cut + i - 1) % every == 0 and i * step >= 600)
    return Track(sat.norad, sat.name, int(period), tuple(take(first, cut) + [here]), tuple(ahead), marks)


def model(view: Any, now: float, *, tz: str = "UTC", hour_format: str = "24h") -> Model:
    """``view``: the satellites source's ``SourceView`` (None: no such source)."""
    utc = int(now // 300) * 300
    utc_text = clock_text(datetime.fromtimestamp(int(now // 60) * 60, zone("UTC")), "24h")
    state = state_word(view)
    if state:
        return Model(state=state, utc=utc, utc_text=utc_text)
    facts, zi = view.facts, zone(tz)
    sats = _sats(facts)
    passes = [p for p in (_pass(r, now, zi, hour_format) for r in facts.get("passes") or ()) if p is not None]
    passes.sort(key=lambda p: p.start)                # soonest rise first
    cur = next((p for p in passes if p.live), None)
    nxt = next((p for p in passes if not p.live), None)
    left = progress = 0
    if cur is not None:
        for r in facts.get("passes") or ():
            if isinstance(r, dict) and _int(r.get("norad")) == cur.norad:
                rise, setting = _num(r.get("rise")), _num(r.get("set"))
                if rise is not None and setting is not None and rise <= now < setting:
                    left = int(setting - now)
                    frac = (now - rise) / max(1.0, setting - rise)
                    progress = max(0, min(len(cur.arc) - 1, round(frac * (len(cur.arc) - 1))))
                    break
    with_track = {_int(t.get("norad")) for t in facts.get("tracks") or () if isinstance(t, dict)}
    hero_pass = cur or nxt
    hero = hero_pass.norad if hero_pass is not None else next((s.norad for s in sats if s.norad in with_track),
                                                             sats[0].norad if sats else None)
    hsat = next((s for s in sats if s.norad == hero), None)
    stale = None
    lost, alerts = [], []
    for it in view.items:
        kind = it.labels.get("kind")
        if it.key == "elements/stale":
            stale = _num(it.labels.get("age_days"), 0.0)
        elif kind == "sat" and it.severity.label == "warn":
            lost.append(clean(it.title, 24))
        elif kind == "pass":
            alerts.append((it.severity.label, clean(it.title, 40)))
    error = clean(facts.get("refresh_error"), 120)
    tried, retry = _num(facts.get("refresh_tried")), _num(facts.get("refresh_retry_s"))
    return Model(
        no_location=bool(facts.get("no_location")), tracked=_int(facts.get("tracked")),
        above=sum(1 for s in sats if s.above), sats=tuple(sats), passes=tuple(passes), cur=cur, nxt=nxt, left=left,
        progress=progress, hero=hero, track=_track(facts, hsat, now), age=_num(facts.get("elements_age_days")),
        stale=stale, stale_limit=_num(facts.get("stale_days"), 7.0) or 7.0, error=error,
        error_ago=max(0, int((now - tried) // 60)) if error and tried else None,
        retry_in=max(0, int(math.ceil((tried + retry - now) / 60))) if error and tried and retry else None,
        lost=tuple(lost), alerts=tuple(alerts), interval=_int(view.status.interval), min_el=_int(facts.get("min_elevation"), 10),
        hours=_int(facts.get("hours"), 24), cut=len(facts.get("passes") or ()) >= _int(facts.get("max_passes"), 10 ** 6),
        utc=utc, utc_text=utc_text)


def boxed(m: Model) -> Model:
    """``m`` without what the pixel box does not show (the map, the other satellites' positions), so that the box is
    drawn again only when its picture changes."""
    hero = m.cur or m.nxt
    keep = tuple(s for s in m.sats if s.above or hero is not None and s.norad == hero.norad)
    return replace(m, sats=keep, track=None, utc=0, utc_text="", interval=0, age=None, error_ago=None, retry_in=None)


# ---- the ``satellites.passes`` pixel box -----------------------------------------------------------------------------


@dataclass(frozen=True)
class BoxPass:
    name: str
    live: bool
    rise: str
    mins: int                       # until the rise; while in progress until the set
    length: int
    max_el: int
    rise_az: int
    set_az: int
    visible: bool
    done: int = 0                   # per cent of a pass in progress that is over


@dataclass(frozen=True)
class PassesBox:
    """What the passes box shows. Countdowns are counted from the full minute, so the picture is drawn again once a
    minute (and when a pass begins or ends), not once for every pass at its own second."""

    state: str = ""
    no_location: bool = False
    passes: tuple[BoxPass, ...] = ()
    visible_only: bool = False
    stale: float | None = None      # days: the element sets are older than the source allows
    min_el: int = 10
    hours: int = 24


def passes_box(view: Any, now: float, *, tz: str = "UTC", hour_format: str = "24h", most: int | None = None,
               visible_only: bool = False) -> PassesBox:
    m = model(view, now, tz=tz, hour_format=hour_format)
    if m.state or m.no_location:
        return PassesBox(state=m.state, no_location=m.no_location)
    minute = int(now // 60) * 60
    out = []
    for p in [p for p in m.passes if p.visible or not visible_only][:most]:
        total = max(1.0, p.set_t - p.rise_t)
        out.append(BoxPass(
            p.name, p.live, p.rise, max(0, int(((p.set_t if p.live else p.rise_t) - minute) // 60)), p.length,
            p.max_el, p.rise_az, p.set_az, p.visible,
            max(0, min(100, int((minute - p.rise_t) / total * 100))) if p.live else 0))
    return PassesBox(passes=tuple(out), visible_only=visible_only,
                     stale=None if m.stale is None else round(m.stale, 1), min_el=m.min_el, hours=m.hours)
