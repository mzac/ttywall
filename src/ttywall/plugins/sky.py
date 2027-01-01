"""sky plugin: the night for an observer: darkness, moon, planets and well-placed targets (docs/plugins/sky.md).

No network at all: everything comes from ``core.astro`` (sun, moon) and ``core.skycalc`` (planets, fixed objects).

Privacy: the observer position is the write-only secret ``location`` ("lat,lon" or a grid square). Facts and items carry
times, altitudes and azimuths only, never a coordinate. Many such values together would give the place away to a few
hundred metres, so everything is calculated for the position rounded to ``PLACE_STEP`` (12 seconds of time at most).
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from datetime import datetime
from typing import Any, Callable, Mapping

import ttywall.core.astro as astro
import ttywall.core.skycalc as sky
import ttywall.core.skycatalogue as cat
from ttywall.plugin_api import (Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView,
                                TermProfile)
from ttywall.plugins._common import (C_BLUE, C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell,
                                     ProblemsWidget, draw_table, notice, parse_location, zone)
from ttywall.plugins._tonight_box import PixelAltitude, PixelPlanets, PixelTonight

DARK_LIMITS = {"astronomical": astro.ASTRONOMICAL_ALT, "nautical": astro.NAUTICAL_ALT}
PLACE_STEP = 0.1           # degrees
CURVE_STEP = 600
SUGGEST_UP_TO = 8          # suggestions fill the list up to this many targets
SUGGEST_MIN_HOURS = 1.0
MAX_TARGETS = 30


# ---- the calculation (pure; runs off the event loop) -------------------------------------------------------------


def night_window(lat: float, lon: float, now: float) -> tuple[float, float]:
    """Solar noon to solar noon around the night that is running or next to come: the night just past is left once the
    sun is up again."""
    # counted from the mean noon of the longitude: 12:00 UTC would skip or repeat a noon near the date line
    mean = (now + lon * 240) // 86400 * 86400 + 43200 - lon * 240
    noons = [astro.solar_noon_near(lon, mean + d * 86400) for d in range(-2, 4)]
    i = max(k for k, n in enumerate(noons) if n <= now)
    t0, t1 = noons[i], noons[i + 1]
    down = sky.windows(lambda t: astro.SUNRISE_ALT - _sun_alt(lat, lon, t), t0, t1)
    if down and down[-1][1] < t1 and now > down[-1][1]:
        t0, t1 = t1, noons[i + 2]
    return t0, t1


def _sun_alt(lat: float, lon: float, t: float) -> float:
    return astro.sun_altitude(lat, lon, astro.sun_point(t))


def _spans(spans: list[tuple[float, float]]) -> list[list[int]]:
    return [[int(round(a)), int(round(b))] for a, b in spans]


def night_facts(lat: float, lon: float, t0: float, t1: float, dark: str) -> dict[str, Any]:
    """Twilights, darkness and the moon over the window. An event that does not happen is left out."""
    out: dict[str, Any] = {"night_start": int(round(t0)), "night_end": int(round(t1))}
    below: dict[float, list[tuple[float, float]]] = {}
    for alt, evening, morning in ((astro.SUNRISE_ALT, "sunset", "sunrise"), (astro.CIVIL_ALT, "civil_end", "civil_start"),
                                  (astro.NAUTICAL_ALT, "nautical_end", "nautical_start"),
                                  (astro.ASTRONOMICAL_ALT, "astro_end", "astro_start")):
        spans = sky.windows(lambda t: alt - _sun_alt(lat, lon, t), t0, t1)
        below[alt] = spans
        if spans and spans[0][0] > t0:
            out[evening] = int(round(spans[0][0]))
        if spans and spans[-1][1] < t1:
            out[morning] = int(round(spans[-1][1]))
    night = below[astro.SUNRISE_ALT]
    out["sun_state"] = ("polar_day" if not night else
                        "polar_night" if night[0][0] <= t0 and night[-1][1] >= t1 else "normal")
    kind, spans = dark, below[DARK_LIMITS[dark]]
    if not spans and dark == "astronomical":
        kind, spans = "nautical", below[astro.NAUTICAL_ALT]
    out["dark_wanted"] = dark
    out["dark_kind"] = kind if spans else "none"
    out["dark"] = _spans(spans)
    if spans:
        out["dark_start"], out["dark_end"] = int(round(spans[0][0])), int(round(spans[-1][1]))
    out["dark_hours"] = round(sky.total(spans) / 3600, 1)

    def moon_up(t: float) -> float:
        return astro.moon_above_horizon(t, lat, lon)

    up = sky.windows(moon_up, t0, t1)
    moonfree = sky.intersect(spans, sky.windows(lambda t: -moon_up(t), t0, t1))
    out["moon_up"] = _spans(up)
    out["moonfree"] = _spans(moonfree)
    out["moonfree_hours"] = round(sky.total(moonfree) / 3600, 1)
    rises = [a for a, _ in up if a > t0]
    sets = [b for _, b in up if b < t1]
    if rises:
        out["moonrise"] = int(round(rises[0]))
    if sets:
        out["moonset"] = int(round(sets[0]))
    return out


def curve_range(night: Mapping[str, Any]) -> tuple[int, int]:
    """(first, last) sample time of the altitude curves: sunset to sunrise, on whole steps; the whole window when the
    sun does not set or rise."""
    a = night.get("sunset", night["night_start"])
    b = night.get("sunrise", night["night_end"])
    return int(a // CURVE_STEP * CURVE_STEP), int(math.ceil(b / CURVE_STEP) * CURVE_STEP)


CURVE_MARGIN = 3600      # the curves start and end this much before sunset and after sunrise (the Tonight page)


def margin_range(night: Mapping[str, Any]) -> tuple[int, int]:
    a, b = curve_range(night)
    return a - CURVE_MARGIN, b + CURVE_MARGIN


def object_facts(position: Callable[[float], tuple[float, float]], lat: float, lon: float, night: Mapping[str, Any],
                 min_alt: float) -> dict[str, Any]:
    """Altitude curve, meridian time, best time while dark, hours dark and above ``min_alt``, moon distance."""
    def alt(t: float) -> float:
        return sky.altaz(*position(t), lat, lon, t)[0]

    c0, c1 = curve_range(night)
    w0, w1 = margin_range(night)
    out: dict[str, Any] = {"curve": {"t0": w0, "step": CURVE_STEP,
                                     "alt": [round(alt(t)) for t in range(w0, w1 + 1, CURVE_STEP)]}}
    t0, t1 = night["night_start"], night["night_end"]
    meridian = sky.transit(position, lon, t0, t1)
    if meridian is not None:
        out["transit"] = int(round(meridian))
    dark = [(a, b) for a, b in night["dark"]]
    spans = sky.intersect(dark, sky.windows(lambda t: alt(t) - min_alt, t0, t1, 900)) if dark else []
    out["hours"] = round(sky.total(spans) / 3600, 1)
    if spans:
        out["start"], out["end"] = int(round(spans[0][0])), int(round(spans[-1][1]))
    # best: on the meridian if that is in the dark, else the highest end of the dark
    cands = [t for a, b in dark or [(c0, c1)] for t in (a, b)]
    if meridian is not None and any(a <= meridian <= b for a, b in dark or [(c0, c1)]):
        cands.append(meridian)
    best = max(cands, key=alt)
    out["best"], out["best_alt"] = int(round(best)), round(alt(best))
    mid = best
    mra, mdec, _ = astro.moon_equatorial(mid)
    out["moon_sep"] = round(sky.separation(*position(mid), mra, mdec))
    return out


def build_night(lat: float, lon: float, t0: float, t1: float, *, dark: str, min_alt: float,
                targets: list[dict[str, Any]], suggest: bool, planets: list[str]) -> dict[str, Any]:
    """Everything that stays the same for one night."""
    night = night_facts(lat, lon, t0, t1, dark)

    def fixed(ra: float, dec: float) -> Callable[[float], tuple[float, float]]:
        ra_d, dec_d = sky.precess(ra, dec, (t0 + t1) / 2)   # precession moves nothing within one night
        return lambda t: (ra_d, dec_d)

    def row(t: Mapping[str, Any], suggested: bool) -> dict[str, Any]:
        return {"id": t["id"], "name": t["name"], "type": t["type"], "const": t["const"], "mag": t["mag"],
                "suggested": suggested, "ra": round(t["ra"], 4), "dec": round(t["dec"], 4),
                **object_facts(fixed(t["ra"], t["dec"]), lat, lon, night, min_alt)}

    rows = [row(t, False) for t in targets]
    if suggest and len(rows) < SUGGEST_UP_TO and night["dark"]:
        have = {r["id"] for r in rows}
        for obj in sorted(cat.CATALOGUE, key=lambda o: o.mag):
            if len(rows) >= SUGGEST_UP_TO:
                break
            if obj.id in have or obj.type in ("ds", "as"):
                continue
            r = row(_catalogue_target(obj), True)
            if r["hours"] >= SUGGEST_MIN_HOURS:
                rows.append(r)
    out_planets = []
    for name in planets:
        def position(t: float, n: str = name) -> tuple[float, float]:
            return sky.planet_position(n, t)

        p = {"id": name, "name": name, **object_facts(position, lat, lon, night, min_alt)}
        up = sky.windows(lambda t: sky.altaz(*position(t), lat, lon, t)[0] - sky.PLANET_HORIZON, t0, t1)
        rises = [a for a, _ in up if a > t0]
        sets = [b for _, b in up if b < t1]
        if rises:
            p["rise"] = int(round(rises[0]))
        if sets:
            p["set"] = int(round(sets[0]))
        out_planets.append(p)
    night["targets"] = rows
    night["planets"] = out_planets
    c0, c1 = margin_range(night)
    night["moon_curve"] = {"t0": c0, "step": CURVE_STEP,
                           "alt": [round(sky.moon_altaz(lat, lon, t)[0]) for t in range(c0, c1 + 1, CURVE_STEP)]}
    return night


def _dot(name: str, kind: str, alt: float, az: float, ra: float, dec: float) -> dict[str, Any]:
    """An object above the horizon now. ``ra``/``dec`` (degrees, of date) do not depend on the observer's place; the
    observatory page names what a telescope points at with them."""
    return {"name": name, "kind": kind, "alt": round(alt), "az": round(az) % 360, "ra": round(ra % 360, 1),
            "dec": round(dec, 1)}


def now_facts(lat: float, lon: float, now: float, night: Mapping[str, Any]) -> dict[str, Any]:
    """Where things are at this minute."""
    lit, waxing, name = astro.moon_phase(now)
    malt, maz = sky.moon_altaz(lat, lon, now)
    out: dict[str, Any] = {"moon_lit": round(lit * 100), "moon_waxing": waxing, "moon_name": name,
                           "moon_age": round(astro.moon_age(now), 1), "moon_alt": round(malt), "moon_az": round(maz) % 360}
    mra, mdec, _ = astro.moon_equatorial(now)
    dots = [_dot("Moon", "moon", malt, maz, mra, mdec)]
    for p in night["planets"]:
        ra, dec = sky.planet_position(p["id"], now)
        dots.append(_dot(p["name"], "planet", *sky.altaz(ra, dec, lat, lon, now), ra, dec))
    for t in night["targets"]:
        ra, dec = sky.precess(t["ra"], t["dec"], now)
        dots.append(_dot(t["id"], "target", *sky.altaz(ra, dec, lat, lon, now), ra, dec))
    out["sky"] = [d for d in dots if d["alt"] > 0]
    out["jupiter_moons"] = [{"name": n, "x": round(x, 1), "hidden": z < 0 and abs(x) < 1}
                            for n, x, z in sky.jupiter_moons(now)]
    return out


# ---- targets from the options ------------------------------------------------------------------------------------


def _catalogue_target(o: cat.Target) -> dict[str, Any]:
    return {"id": o.id, "name": o.name, "type": cat.TYPES[o.type], "const": o.const, "mag": o.mag,
            "ra": o.ra, "dec": o.dec}


def _angle(value: Any, limit: float, what: str) -> float:
    """``5.588``, ``"5 35 17"``, ``"-05:23:28"``."""
    text = str(value).strip()
    parts = [p for p in re.split(r"[:\shdms\u00b0'\"]+", text) if p]
    try:
        nums = [float(p) for p in parts]
        if not 1 <= len(nums) <= 3 or any(not 0 <= n < 60 for n in nums[1:]):
            raise ValueError
    except ValueError:
        raise ValueError(f"{what}: {text[:20]!r} is not a number or 'h m s' / 'd m s'") from None
    v = abs(nums[0]) + sum(n / 60 ** (i + 1) for i, n in enumerate(nums[1:]))
    v = -v if text.startswith("-") else v
    if not (math.isfinite(v) and abs(v) <= limit):
        raise ValueError(f"{what}: {text[:20]!r} is out of range")
    return v


def parse_targets(entries: Any) -> list[dict[str, Any]]:
    """The ``targets`` option: catalogue ids (as a string, or ``{name}`` alone, which is what the form's rows write), or
    ``{name, ra (hours), dec (degrees)}`` (J2000)."""
    out: list[dict[str, Any]] = []
    for i, e in enumerate(entries or []):
        where = f"targets[{i}]"
        if not isinstance(e, str) and e.get("ra") in (None, "") and e.get("dec") in (None, ""):
            e = str(e.get("name") or "")
        if isinstance(e, str):
            obj = cat.find(e)
            if obj is None:
                raise ValueError(f"{where}: {e[:20]!r} is not in ttywall's table (Messier and a few NGC): "
                                 "give it as name, ra and dec")
            t = _catalogue_target(obj)
        else:
            name = " ".join(str(e.get("name") or "").split())[:24]
            if not name or e.get("ra") is None or e.get("dec") is None:
                raise ValueError(f"{where}: needs name, ra and dec")
            ra = _angle(e["ra"], 24, f"{where}.ra")
            if ra < 0:
                raise ValueError(f"{where}.ra: hours from 0 to 24")
            t = {"id": name, "name": "", "type": "own target", "const": "", "mag": None,
                 "ra": ra * 15 % 360, "dec": _angle(e["dec"], 90, f"{where}.dec")}
        if all(t["id"] != x["id"] for x in out):
            out.append(t)
    return out[:MAX_TARGETS]


# ---- the plugin --------------------------------------------------------------------------------------------------


class SkyPlugin(Plugin):
    api = 1
    name = "sky"
    title = "Night sky (observing)"
    category = "space"
    page_scenes = ("tonight",)
    summary = "When it is dark tonight, where the Moon and planets are, which targets are well placed. No network."
    keywords = ("astronomy", "observing", "telescope", "moon", "planets", "twilight", "messier", "stargazing", "night")
    default_interval = 60.0
    secrets = {"location": "Your position as 'lat,lon' or a grid square (locator, such as JJ00aa), needed for every time "
                           "and altitude. Never published, logged or shown; the times and altitudes do narrow it down"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "maxLength": 24, "default": "Sky", "title": "Site name",
                     "description": "Shown on the boxes; do not put the place's coordinates here", "x-ttywall": {"order": 1}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone of the site",
                         "description": "Times are shown in this zone; empty: the server's", "x-ttywall": {"order": 2}},
            "hour_format": {"enum": ["24h", "12h"], "default": "24h", "title": "Hours", "x-ttywall": {"order": 3}},
            "dark": {"enum": list(DARK_LIMITS), "default": "astronomical", "title": "What counts as dark",
                     "description": "The sun below -18 or -12 degrees; a summer night without astronomical darkness "
                                    "falls back to nautical", "x-ttywall": {"order": 4}},
            "min_altitude": {"type": "number", "minimum": 0, "maximum": 80, "default": 30, "title": "Lowest useful altitude",
                             "x-ttywall": {"order": 5, "unit": "deg"}},
            "targets": {"type": "array", "maxItems": MAX_TARGETS, "title": "Targets",
                        "description": "A catalogue id (M 42, NGC 7000) alone, or your own name with ra (hours) and "
                                       "dec (degrees), J2000",
                        "items": {"anyOf": [
                            {"type": "string", "maxLength": 24},
                            {"type": "object", "additionalProperties": False, "required": ["name"],
                             "properties": {"name": {"type": "string", "maxLength": 24, "title": "Object or name"},
                                            "ra": {"type": ["number", "string"], "title": "RA (hours)"},
                                            "dec": {"type": ["number", "string"], "title": "Dec (degrees)"}}}]},
                        "x-ttywall": {"order": 6}},
            "suggest": {"type": "boolean", "default": True, "title": "Suggest targets",
                        "description": f"Add bright, well-placed Messier and NGC objects up to {SUGGEST_UP_TO} targets",
                        "x-ttywall": {"order": 7}},
            "planets": {"type": "boolean", "default": True, "title": "Planets (Mercury to Saturn)", "x-ttywall": {"order": 8}},
            "outer_planets": {"type": "boolean", "default": False, "title": "Uranus and Neptune", "x-ttywall": {"order": 9}},
            "bortle": {"type": "integer", "minimum": 1, "maximum": 9, "title": "Bortle class of the sky",
                       "description": "Your own estimate, shown as given", "x-ttywall": {"order": 10}},
            "sqm": {"type": "number", "minimum": 15, "maximum": 23, "title": "Sky quality (mag/arcsec2)",
                    "description": "Your own reading, shown as given", "x-ttywall": {"order": 11}},
            "notify_dark_minutes": {"type": "integer", "minimum": 1, "maximum": 240, "title": "Announce darkness ahead",
                                    "description": "An info item this many minutes before it gets dark; unset: none",
                                    "x-ttywall": {"order": 12, "unit": "min"}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        for i, entry in enumerate(options.get("targets") or []):
            try:
                parse_targets([entry])
            except ValueError as e:
                return ["targets", i], str(e).removeprefix("targets[0]").lstrip(": .")
        return None

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._night: dict[str, Any] | None = None
        self._key: Any = None

    @staticmethod
    def _place(ctx: Context) -> tuple[float, float]:
        loc = ctx.secret("location")
        if not loc:
            raise ValueError("set the 'location' secret ('lat,lon' or a grid square)")
        lat, lon = parse_location(loc)
        return round(lat / PLACE_STEP) * PLACE_STEP, round(lon / PLACE_STEP) * PLACE_STEP

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        lat, lon = self._place(ctx)
        targets = parse_targets(cfg.get("targets"))
        planets = list(sky.PLANETS[:5]) if cfg.get("planets", True) else []
        if cfg.get("outer_planets"):
            planets += sky.PLANETS[5:]
        dark = str(cfg.get("dark") or "astronomical")
        if dark not in DARK_LIMITS:
            raise ValueError("dark: astronomical or nautical")
        min_alt = float(cfg.get("min_altitude", 30))
        suggest = bool(cfg.get("suggest", True))
        now = self._now()
        key, night = self._key, self._night

        def work() -> tuple[Any, dict[str, Any], dict[str, Any]]:
            t0, t1 = night_window(lat, lon, now)
            k = (lat, lon, t0, dark, min_alt, suggest, tuple(planets), repr(targets))
            n = night if k == key and night is not None else build_night(
                lat, lon, t0, t1, dark=dark, min_alt=min_alt, targets=targets, suggest=suggest, planets=planets)
            return k, n, now_facts(lat, lon, now, n)

        # well over a tenth of a second on a small board when a night is built: off the event loop
        self._key, self._night, current = await asyncio.get_running_loop().run_in_executor(None, work)
        night = self._night
        facts: dict[str, Any] = {**night, **current, "name": str(cfg.get("name") or "Sky"),
                                 "hour_format": str(cfg.get("hour_format") or "24h"), "min_altitude": min_alt,
                                 "tz": str(cfg.get("timezone") or ""),
                                 "target_list": ", ".join(t["id"] for t in night["targets"])}
        facts["targets"] = [{k: v for k, v in t.items() if k not in ("ra", "dec")} for t in night["targets"]]
        for k in ("bortle", "sqm"):
            if cfg.get(k) is not None:
                facts[k] = cfg[k]
        items: list[Item] = []
        ahead = cfg.get("notify_dark_minutes")
        start = night.get("dark_start")
        if ahead and start is not None and 0 < start - now <= int(ahead) * 60:
            items.append(Item("dark/soon", "Darkness", Severity.INFO, f"dark in {span_text(start - now)}",
                              labels={"kind": "dark", "at": str(start)}))
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        return (f"location read; dark tonight {snap.facts['dark_hours']} h, "
                f"{len(snap.facts['targets'])} targets")


# ---- widgets -----------------------------------------------------------------------------------------------------


def span_text(seconds: float) -> str:
    m = max(0, int(round(seconds / 60)))
    return f"{m // 60} h {m % 60:02d}" if m >= 60 else f"{m} min"


class _Times:
    """Times of day in the site's zone (the source's ``timezone``, else the server's) and hour format."""

    def __init__(self, view: SourceView, option: str) -> None:
        self.zone = zone(str(view.facts.get("tz") or view.tz))
        self.twelve = (option if option in ("24h", "12h") else view.facts.get("hour_format")) == "12h"

    def __call__(self, t: float | None) -> str:
        if t is None:
            return "-"
        dt = datetime.fromtimestamp(round(t / 60) * 60, self.zone)
        if not self.twelve:
            return dt.strftime("%H:%M")
        return f"{dt.hour % 12 or 12}{dt.strftime(':%M')}{'a' if dt.hour < 12 else 'p'}"

    def hour(self, t: float) -> str:
        dt = datetime.fromtimestamp(t, self.zone)
        return f"{dt.hour % 12 or 12}{'a' if dt.hour < 12 else 'p'}" if self.twelve else f"{dt.hour:02d}"


_HOURS_SCHEMA = {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Hours",
                 "description": "inherit: the source's hour format"}


_PIXELS_SCHEMA = {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
                  "description": "auto: drawn in pixels on graphics displays that support it; off: always text"}


class _SkyWidget:
    size_hints = SizeHints((40, 8), (80, 20), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {"hour_format": _HOURS_SCHEMA}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.hour_format = str((options or {}).get("hour_format", "inherit"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "night_start" not in view.facts:
            notice(canvas, view, "no data")
            return
        self.draw(view, canvas, _Times(view, self.hour_format))

    def draw(self, view: SourceView, canvas: Canvas, clock: _Times) -> None:
        raise NotImplementedError


def _inside(t: float, spans: Any) -> bool:
    return any(a <= t < b for a, b in spans or ())


class NightWidget(_SkyWidget):
    """Time to darkness, the dark hours, the moon, and the night as a one-row bar."""

    def draw(self, view: SourceView, canvas: Canvas, clock: _Times) -> None:
        f, now, w = view.facts, view.now, canvas.w
        dark = f.get("dark") or []
        kind = f.get("dark_kind")
        fallback = kind == "nautical" and f.get("dark_wanted") == "astronomical"
        lines: list[tuple[str, int, bool]] = []
        ahead = [s for s in dark if s[1] > now]
        if not dark:
            head = "Sun does not set" if f.get("sun_state") == "polar_day" else "No darkness tonight"
            lines.append((head, C_YELLOW, True))
        else:
            if not ahead:
                head = "Darkness is over"
            elif ahead[0][0] <= now:
                head = f"Dark now, {span_text(ahead[0][1] - now)} left"
            else:
                head = f"Dark in {span_text(ahead[0][0] - now)}"
            lines.append((head, C_WHITE, True))
            whole = f.get("sun_state") == "polar_night" and dark[0][0] <= f["night_start"] and dark[-1][1] >= f["night_end"]
            text = "Dark all day" if whole else f"Dark {clock(dark[0][0])} - {clock(dark[-1][1])}, {f['dark_hours']:g} h"
            lines.append((text, C_GREY, False))
        if fallback:
            lines.append(("No full darkness: nautical only", C_YELLOW, False))
        elif not dark and f.get("dark_wanted") == "astronomical":
            lines.append(("No full or nautical darkness", C_GREY, False))
        if dark:
            lines.append((f"Moon-free {f.get('moonfree_hours', 0):g} h", C_CYAN, False))
        moon = f"{f.get('moon_name', 'Moon')} {f.get('moon_lit', 0)}%"
        events = [(f["moonrise"], "rises")] if f.get("moonrise") else []
        events += [(f["moonset"], "sets")] if f.get("moonset") else []
        next_ = sorted(e for e in events if e[0] > now)
        if next_:
            moon += f", {next_[0][1]} {clock(next_[0][0])}"
        lines.append((moon, C_GREY, False))
        sky_q = ([f"Bortle {f['bortle']}"] if "bortle" in f else []) + ([f"SQM {f['sqm']:g}"] if "sqm" in f else [])
        if sky_q:
            lines.append((", ".join(sky_q), C_DIM, False))
        bar_rows = 2 if canvas.h >= 4 else 0
        y = 0
        for text, fg, bold in lines[: max(1, canvas.h - bar_rows)]:
            canvas.text_ellipsis(0, y, text, w, fg, bold=bold)
            y += 1
        if bar_rows:
            self._bar(f, now, canvas, clock, y)

    def _bar(self, f: Mapping[str, Any], now: float, canvas: Canvas, clock: _Times, y: int) -> None:
        """Sunset to sunrise: twilight light, dark solid, dark with the moon up in between; a marker for now."""
        a, b, w = f.get("sunset", f["night_start"]), f.get("sunrise", f["night_end"]), canvas.w
        if w < 8 or b <= a:
            return
        shades = canvas.glyphs.shades
        for x in range(w):
            t = a + (x + 0.5) * (b - a) / w
            if not _inside(t, f.get("dark")):
                ch, fg = shades[1], C_GREY
            elif _inside(t, f.get("moon_up")):
                ch, fg = shades[2], C_YELLOW
            else:
                ch, fg = shades[-1], C_BLUE
            canvas.text(x, y, ch, fg)
        if a <= now < b:
            canvas.text(int((now - a) / (b - a) * w), y, "|", C_WHITE)
        left, right = clock(a), clock(b)
        canvas.text_ellipsis(0, y + 1, left, w, C_DIM)
        canvas.text_ellipsis(w - len(right), y + 1, right, len(right), C_DIM)
        key = "dark / moon up"
        if w >= len(left) + len(right) + len(key) + 6:
            x = (w - len(key)) // 2
            canvas.text_ellipsis(x, y + 1, "dark", 4, C_BLUE)
            canvas.text_ellipsis(x + 4, y + 1, " / ", 3, C_DIM)
            canvas.text_ellipsis(x + 7, y + 1, "moon up", 7, C_YELLOW)


TARGET_COLUMNS = (
    Column("OBJECT", 7, 10),
    Column("NAME", 10, 2),
    Column("BEST", 6, 9),
    Column("ALT", 3, 8, "r"),
    Column("HOURS", 5, 7, "r"),
    Column("MOON", 4, 4, "r"),
)


class TargetsWidget(_SkyWidget):
    """Targets by their best time: altitude, hours dark and high enough, distance from the moon. Own targets are white,
    suggestions grey."""

    def draw(self, view: SourceView, canvas: Canvas, clock: _Times) -> None:
        targets = sorted(view.facts.get("targets") or (), key=lambda t: (t["hours"] <= 0, t["best"]))
        if not targets:
            notice(canvas, view, "no targets")
            return
        rows = []
        for t in targets:
            fg = C_DIM if t["hours"] <= 0 else C_GREY if t.get("suggested") else C_WHITE
            rows.append((Cell(t["id"], fg, not t.get("suggested")), Cell(t.get("name") or t.get("type") or "", fg),
                         Cell(clock(t["best"]), fg), Cell(f"{t['best_alt']}", fg),
                         Cell(f"{t['hours']:.1f}", C_GREEN if t["hours"] >= 2 else fg), Cell(f"{t['moon_sep']}", fg)))
        draw_table(canvas, TARGET_COLUMNS, rows)


PLANET_COLUMNS = (
    Column("PLANET", 7, 10),
    Column("BEST", 6, 9),
    Column("ALT", 3, 8, "r"),
    Column("RISE", 6, 5),
    Column("SET", 6, 5),
)


def moons_row(moons: Any, width: int) -> str:
    """Jupiter's moons as seen in the sky from the north: east on the left. ``O`` Jupiter, ``1``-``4`` Io to Callisto."""
    width = max(15, width | 1)
    mid = width // 2
    cells = [" "] * width
    cells[mid] = "O"
    scale = mid / 27.0                           # Callisto reaches 26.4 radii
    for i, m in enumerate(moons):
        if m.get("hidden"):
            continue
        x = min(width - 1, max(0, mid + int(round(m["x"] * scale))))   # x is west positive: west is right
        if x == mid and m["x"]:
            x += 1 if m["x"] > 0 else -1
        cells[x] = str(i + 1)
    return "".join(cells)


class PlanetsWidget(PixelPlanets, _SkyWidget):
    """What the planets do tonight, and where Jupiter's moons stand now. On a graphics display it is a picture with a
    bar over the night for every planet (``plugins/_tonight_box.py``); option ``pixels``: auto or off."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "hour_format": _HOURS_SCHEMA, "pixels": _PIXELS_SCHEMA}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.init_pixels(options or {})

    def draw(self, view: SourceView, canvas: Canvas, clock: _Times) -> None:
        planets = view.facts.get("planets") or []
        if not planets:
            notice(canvas, view, "planets are off")
            return
        moons = view.facts.get("jupiter_moons") or []
        jup = any(p["id"] == "Jupiter" for p in planets) and moons and canvas.h >= 8
        rows = []
        for p in sorted(planets, key=lambda p: (p["hours"] <= 0, p["best"])):
            up = p["best_alt"] > 0
            fg = C_WHITE if p["hours"] > 0 else C_GREY if up else C_DIM
            rows.append((Cell(p["name"], fg, p["hours"] > 0), Cell(clock(p["best"]) if up else "-", fg),
                         Cell(f"{p['best_alt']}" if up else "-", fg), Cell(clock(p.get("rise")), fg),
                         Cell(clock(p.get("set")), fg)))
        draw_table(canvas.sub(0, 0, canvas.w, canvas.h - (1 if jup else 0)), PLANET_COLUMNS, rows)
        if jup:
            label = "E " if canvas.w >= 24 else ""
            w = min(canvas.w - 2 * len(label), 55)
            line = moons_row(moons, w - (1 - w % 2))
            canvas.text_ellipsis(0, canvas.h - 1, f"{label}{line}{' W' if label else ''}", canvas.w, C_CYAN)


CURVE_COLOURS = (C_GREEN, C_CYAN, C_YELLOW, C_RED, C_WHITE, C_BLUE)


class AltitudeWidget(PixelAltitude, _SkyWidget):
    """Altitude over the night for your targets (else the first suggestions), in half blocks where the font has them.
    Every curve carries its name at its peak; the dotted row is the lowest useful altitude, the dotted column is now.
    Options: ``max`` (curves, default 4). On a graphics display it is a picture of the same curves with the Moon and
    the twilight steps (``plugins/_tonight_box.py``); option ``pixels``: auto or off."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "hour_format": _HOURS_SCHEMA,
        "max": {"type": "integer", "minimum": 1, "maximum": 6, "default": 4, "title": "Most curves"},
        "pixels": _PIXELS_SCHEMA}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.max = min(6, max(1, int((options or {}).get("max") or 4)))
        self.init_pixels(options or {})

    def curve_targets(self, facts: Mapping[str, Any]) -> list[Any]:
        """Your own targets in your order, else the suggestions with the most hours; at most ``max``."""
        targets = [t for t in facts.get("targets") or () if not t.get("suggested")]
        targets = targets or sorted(facts.get("targets") or (), key=lambda t: -t["hours"])
        return targets[: self.max]

    def draw(self, view: SourceView, canvas: Canvas, clock: _Times) -> None:
        f = view.facts
        targets = self.curve_targets(f)
        if not targets:
            notice(canvas, view, "no targets")
            return
        axis, w, h = 3, canvas.w - 3, canvas.h - 1
        step = targets[0]["curve"]["step"]
        # sunset to sunrise: the curves carry a margin on either side, which only the Tonight page draws
        c0, end = curve_range(f)
        skip = max(0, (c0 - targets[0]["curve"]["t0"]) // step)
        count = (end - c0) // step + 1
        if w < 8 or h < 3 or end <= c0:
            notice(canvas, view, "box too small")
            return
        half = canvas.glyphs.half_blocks
        rows = h * 2 if half else h

        def level(alt: float) -> int:
            return min(rows - 1, max(0, int(round((1 - alt / 90.0) * (rows - 1)))))

        def column(t: float) -> int:
            return axis + min(w - 1, max(0, int((t - c0) / (end - c0) * w)))

        low = float(f.get("min_altitude", 30))
        low_y = level(low) // (2 if half else 1)
        canvas.text_ellipsis(0, 0, "90", 2, C_DIM)
        if 0 < low_y < h - 1:
            canvas.text_ellipsis(0, low_y, f"{low:.0f}", 2, C_DIM)
            for x in range(axis, canvas.w):
                canvas.text(x, low_y, "-", C_DIM)
        canvas.text_ellipsis(0, h - 1, "0", 2, C_DIM)
        if c0 <= view.now < end:
            for y in range(h):
                canvas.text(column(view.now), y, ":", C_WHITE)
        cells: dict[tuple[int, int], list[Any]] = {}       # (x, y) -> [top, bottom, colour, curve]
        peaks = []
        for i, t in enumerate(targets):
            alts = t["curve"]["alt"][skip:skip + count]
            best: tuple[float, int] | None = None
            for x in range(w):
                pos = (x + 0.5) / w * (len(alts) - 1)
                j = min(len(alts) - 2, int(pos))
                alt = alts[j] + (alts[j + 1] - alts[j]) * (pos - j)
                if alt <= 0:
                    continue
                v = level(alt)
                y, part = (v // 2, v % 2) if half else (v, 0)
                cell = cells.setdefault((axis + x, y), [False, False, 0, i])
                cell[part] = True
                cell[2], cell[3] = CURVE_COLOURS[i], i
                if best is None or alt > best[0]:
                    best = (alt, x)
            if best is not None:
                peaks.append((i, t["id"], axis + best[1], level(best[0]) // (2 if half else 1)))
        for (x, y), (top, bottom, fg, i) in cells.items():
            ch = ("█" if top and bottom else "▀" if top else "▄") if half else str(i + 1)
            canvas.text(x, y, ch, fg)
        taken: list[tuple[int, int, int]] = []             # (row, first, last) of the labels placed
        for i, ident, x, y in peaks:
            text = ident if half else f"{i + 1} {ident}"
            x = min(max(axis, x - len(text) // 2), canvas.w - len(text))
            above = [y - 1, y + 1, y - 2, y + 2, y - 3, y + 3]
            for ly in above:
                if 0 <= ly < h and not any(r == ly and x <= b + 1 and x + len(text) >= a for r, a, b in taken):
                    canvas.text_ellipsis(x, ly, text, len(text), CURVE_COLOURS[i], bold=True)
                    taken.append((ly, x, x + len(text) - 1))
                    break
        # hour labels on the last row
        hours = (end - c0) / 3600
        every = next((n for n in (1, 2, 3, 4, 6, 12) if w / hours * n >= 5), 24)
        t = math.ceil(c0 / 900) * 900                      # quarters: not every zone is whole hours from UTC
        while t < end:
            local = datetime.fromtimestamp(t, clock.zone)
            text = clock.hour(t)
            if local.minute == 0 and local.hour % every == 0 and column(t) + len(text) <= canvas.w:
                canvas.text_ellipsis(column(t), canvas.h - 1, text, len(text), C_DIM)
            t += 900


class TonightWidget(PixelTonight, NightWidget):
    """The night in brief. On a graphics display it is a picture (hero, Moon, the night as a bar, up to six targets;
    ``plugins/_tonight_box.py``), elsewhere the text of the ``night`` widget. Option ``pixels``: auto or off."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "hour_format": _HOURS_SCHEMA, "pixels": _PIXELS_SCHEMA}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.init_pixels(options or {})


class ItemsWidget(ProblemsWidget):
    """The source's items (only the opt-in darkness notice; the sky is never a problem)."""

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if view.problems:
            super().render(view, canvas, caps)
        elif view.items:
            for y, it in enumerate(view.items[: canvas.h]):
                canvas.text_ellipsis(0, y, f"{it.title}: {it.detail}", canvas.w, C_CYAN)
        else:
            notice(canvas, view, "nothing to report" if "night_start" in view.facts else "no data")


SkyPlugin.widgets = {"night": NightWidget, "targets": TargetsWidget, "planets": PlanetsWidget,
                     "altitude": AltitudeWidget, "tonight": TonightWidget,
                     "problems": ItemsWidget}
