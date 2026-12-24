"""satellites plugin: next passes, a sky plot and "where is it now" tiles from orbital element sets (docs/plugins/satellites.md).

Read-only. Element sets come from CelesTrak GP data (``/NORAD/elements/gp.php?GROUP=...&FORMAT=json``, no account) and/or
a pasted TLE list; they are fetched rarely (``refresh_hours``, at least 2 h as CelesTrak asks, a failed fetch is retried
after an hour) and kept in the instance state, so a restart does not fetch again and a brief outage costs nothing: SGP4
runs in-process between refreshes. A refresh that fails while an element set is still on hand keeps the source working
and the set ages; once it is older than ``stale_days`` an item turns ``warn`` (the predictions are getting worse).
With nothing on hand the failure is the source's.

Privacy: the observer position is the write-only secret ``location`` ("lat,lon" or a grid square, optional
",altitude_m"). Only azimuth, elevation and range reach facts, items and widgets; the position itself is never
published, logged or shown.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from datetime import datetime
from typing import Any, Callable, Mapping

from ttywall.plugin_api import Canvas, Context, Item, PixelCanvas, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
import ttywall.plugins._orbit as orb
from ttywall.plugins._adsb import remember_home
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, Column, LocationError,
                                     ProblemsWidget, Tile, draw_table, draw_tiles, fmt_age, notice, parse_position,
                                     read_capped, zone)
from ttywall.plugins._satellites_pixels import PixelPasses, PixelSky, pass_time

USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
MAX_BYTES = 12_000_000
MIN_REFRESH_H = 2.0  # CelesTrak: element sets change a few times a day, do not fetch a group more often than every 2 hours
RETRY_S = 3600.0
EMPTY_RETRY_S = 600.0  # nothing on hand yet: try again sooner (the runtime's back-off spaces the polls in between)
PASS_RECOMPUTE_S = 900.0
TRACK_RECOMPUTE_S = 600.0   # the ground tracks are extended this often
TRACK_MAX = 100             # satellites with a ground track (in element set order; those of a listed pass always have one)
STATE_VERSION = 1
GROUP_RE = r"^[a-z0-9][a-z0-9-]{0,40}$"


def parse_observer(text: str) -> orb.Observer:
    """``"lat,lon"`` or a grid square (locator), either with an optional ``,altitude_m``."""
    lat, lon, alt = parse_position(text, altitude=True)
    alt = alt or 0.0
    if not -500 <= alt <= 9000:
        raise LocationError("the altitude in the location secret is outside -500..9000 m")
    return orb.Observer(lat, lon, alt / 1000.0)


def _hms(t: float, now: float) -> str:
    d = t - now
    if d <= 0:
        return "now"
    if d < 3600:
        return f"{int(d // 60)}m{int(d % 60):02d}s" if d < 600 else f"{int(round(d / 60))}m"
    return f"{int(d // 3600)}h{int(d % 3600 // 60):02d}m"


def _clock(t: float, tz: str = "UTC", twelve: bool = False) -> str:
    """Local time of day in the dashboard's zone; ``twelve``: 12 hours with AM or PM."""
    return pass_time(datetime.fromtimestamp(t, zone(tz)), "12h" if twelve else "24h")


class SatellitesPlugin(Plugin):
    api = 1
    name = "satellites"
    title = "Satellites (TLE tracking)"
    category = "space"
    page_scenes = ("satellites",)
    summary = "ISS and other satellites from TLEs: next passes, sky plot, position now (CelesTrak, SGP4)."
    keywords = ("satellite", "iss", "tle", "celestrak", "sgp4", "pass", "orbit", "starlink", "amateur radio", "weather satellite")
    default_interval = 10.0
    secrets = {"location": "Your position as 'lat,lon' or a grid square (locator, such as JJ00aa; 6 or more characters are "
                           "better for passes), optionally followed by ',altitude_m'. Used only to compute passes and look angles "
                           "(never published or logged; drawn only on a page with 'show_position'). Without it there are no passes, "
                           "only positions"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "groups": {"type": "array", "items": {"type": "string", "pattern": GROUP_RE}, "maxItems": 10,
                       "default": ["stations"], "title": "CelesTrak groups",
                       "description": "For example stations, visual, weather, amateur, noaa, cubesat. Big groups (starlink) need 'track'",
                       "x-ttywall": {"order": 1}},
            "catnr": {"type": "array", "items": {"type": "string", "pattern": "^[0-9]{1,9}$"}, "maxItems": 20,
                      "title": "NORAD catalogue numbers", "description": "Single satellites, one request each (the ISS is 25544)",
                      "x-ttywall": {"order": 2}},
            "track": {"type": "array", "items": {"type": "string", "maxLength": 24}, "maxItems": 50, "title": "Only these names",
                      "description": "Keep only satellites whose name contains one of these (not case sensitive); empty keeps all",
                      "x-ttywall": {"order": 3}},
            "tle": {"type": "array", "items": {"type": "string", "maxLength": 80}, "maxItems": 1500, "title": "Pasted TLE list",
                    "description": "Three-line element sets (name, line 1, line 2), one line per entry, added to the groups; "
                                   "works without network", "x-ttywall": {"order": 4}},
            "min_elevation": {"type": "number", "minimum": 0, "maximum": 80, "default": 10, "title": "Smallest peak elevation",
                              "description": "Passes that stay lower are not listed", "x-ttywall": {"order": 5, "unit": "deg"}},
            "hours": {"type": "integer", "minimum": 1, "maximum": 72, "default": 24, "title": "Look ahead",
                      "x-ttywall": {"order": 6, "unit": "hours"}},
            "max_passes": {"type": "integer", "minimum": 1, "maximum": 50, "default": 12, "title": "Most passes listed",
                           "x-ttywall": {"order": 7}},
            "per_satellite": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3, "title": "Passes per satellite",
                              "x-ttywall": {"order": 8}},
            "time_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Time format",
                            "description": "Pass times: 24h, or 12h with AM/PM. inherit: the page's own setting or the server's "
                                           "(text boxes: 24h)", "x-ttywall": {"order": 9}},
            "alert_minutes": {"type": "integer", "minimum": 1, "maximum": 240, "title": "Announce a pass this many minutes ahead",
                              "description": "Unset: passes are facts only and never an item with a severity",
                              "x-ttywall": {"order": 10, "unit": "min"}},
            "alert_visible_only": {"type": "boolean", "default": True, "title": "Only visible passes",
                                   "description": "Dark sky and a sunlit satellite", "x-ttywall": {"order": 11}},
            "alert_severity": {"enum": ["info", "warn"], "default": "info", "title": "Severity of an announced pass",
                               "x-ttywall": {"order": 12}},
            "refresh_hours": {"type": "number", "minimum": MIN_REFRESH_H, "maximum": 168, "default": 12,
                              "title": "Fetch element sets every", "x-ttywall": {"order": 13, "unit": "hours", "advanced": True}},
            "stale_days": {"type": "number", "minimum": 1, "maximum": 60, "default": 7, "title": "Element sets are stale after",
                           "description": "Older sets give a warning (the predictions drift)",
                           "x-ttywall": {"order": 14, "unit": "days", "advanced": True}},
            "max_objects": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100, "title": "Most satellites tracked",
                            "description": "A group with more (after 'track') is refused rather than cut",
                            "x-ttywall": {"order": 15, "advanced": True}},
            "celestrak_url": {"type": "string", "format": "uri", "default": "https://celestrak.org", "title": "CelesTrak URL",
                              "description": "Change only for a mirror or a test server", "x-ttywall": {"order": 16, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._sats: list[orb.Sat] = []
        self._raw: list[dict[str, Any]] = []  # what was fetched: records for the state
        self._fetched = 0.0
        self._tried = 0.0
        self._err: str | None = None  # the last failed fetch, repeated while nothing is on hand
        self._loaded = False
        self._passes: list[orb.Pass] = []
        self._passes_at = -1e18
        self._passes_sig: Any = None
        self._tracks: list[dict[str, Any]] = []
        self._tracks_sig: Any = None

    # ---- element sets -------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, url: str, what: str) -> str:
        async with ctx.http().get(url, headers={"Accept": "application/json, text/plain", "User-Agent": USER_AGENT}) as r:
            if r.status != 200:
                raise ConnectionError(f"{what} answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BYTES, what)
        return raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)

    def _keep(self, ctx: Context) -> Callable[[str], bool]:
        names = [str(n).lower() for n in (ctx.config.get("track") or []) if str(n).strip()]
        return (lambda n: any(x in n.lower() for x in names)) if names else (lambda n: True)

    async def _fetch(self, ctx: Context) -> list[dict[str, Any]]:
        """Element sets as plain records ``{"name", "l1", "l2"}`` or OMM dicts; CelesTrak is asked for JSON."""
        cfg = ctx.config
        base = str(cfg.get("celestrak_url") or "https://celestrak.org").rstrip("/")
        queries = [f"GROUP={g}" for g in (cfg.get("groups") if cfg.get("groups") is not None else ["stations"])]
        queries += [f"CATNR={int(n)}" for n in cfg.get("catnr") or []]
        keep = self._keep(ctx)
        out: dict[int, dict[str, Any]] = {}
        cap = int(cfg.get("max_objects") or 100)
        for q in queries:
            what = f"CelesTrak ({q.split('=')[0].lower()} {q.split('=')[1]})"
            text = await self._get(ctx, f"{base}/NORAD/elements/gp.php?{q}&FORMAT=json", what)
            try:
                doc = json.loads(text)
            except ValueError:
                if "No GP data found" in text:  # CelesTrak answers 200 with this text for an unknown group
                    raise ValueError(f"{what}: no such group or object") from None
                raise ValueError(f"unexpected answer from {what}") from None
            if not isinstance(doc, list):
                raise ValueError(f"unexpected answer from {what}")
            kept = [r for r in doc if isinstance(r, dict) and keep(str(r.get("OBJECT_NAME") or ""))]
            if len(kept) > cap:
                raise ValueError(f"{what} has {len(kept)} satellites after 'track' (limit {cap}): narrow 'track' or raise "
                                 "'max_objects'")
            for r in kept:
                try:
                    out[int(r["NORAD_CAT_ID"])] = r
                except (KeyError, TypeError, ValueError):
                    continue
        if len(out) > cap:
            raise ValueError(f"{len(out)} satellites in all groups (limit {cap}): narrow 'track' or raise 'max_objects'")
        return list(out.values())

    def _build(self, ctx: Context, raw: list[dict[str, Any]]) -> list[orb.Sat]:
        sats: dict[int, orb.Sat] = {}
        for r in raw:
            try:
                s = orb.sat_from_omm(r)
            except orb.OrbitError:
                if not _sgp4_ok():
                    raise
                continue  # one bad record does not spoil the rest
            sats[s.norad] = s
        text = _tle_text(ctx.config)
        if text.strip():
            keep = self._keep(ctx)
            for s in orb.sats_from_tle_text(text):
                if keep(s.name):
                    sats[s.norad] = s
        return list(sats.values())

    def _load(self, ctx: Context) -> None:
        self._loaded = True
        st = ctx.load_state()
        if not isinstance(st, dict) or st.get("v") != STATE_VERSION or not isinstance(st.get("sets"), list):
            return
        try:
            if st.get("sig") != self._signature(ctx):
                return  # the groups changed: fetch again
            self._raw = [r for r in st["sets"] if isinstance(r, dict)]
            self._fetched = float(st.get("fetched") or 0)
            self._sats = self._build(ctx, self._raw)
        except (TypeError, ValueError):
            self._raw, self._sats, self._fetched = [], [], 0.0

    @staticmethod
    def _signature(ctx: Context) -> list[Any]:
        c = ctx.config
        return [c.get("groups"), c.get("catnr"), c.get("track"), c.get("max_objects")]

    async def _refresh(self, ctx: Context) -> str | None:
        """Fetch when due. Returns the error text of a failed refresh that left usable sets in place."""
        now = self._now()
        every = float(ctx.config.get("refresh_hours") or 12) * 3600
        has_net = bool(ctx.config.get("groups") if ctx.config.get("groups") is not None else True) or bool(ctx.config.get("catnr"))
        if not self._sats and has_net:
            self._sats = self._build(ctx, self._raw)  # the pasted list, or the sets from the state
        retry = RETRY_S if self._sats else EMPTY_RETRY_S
        due = (now - self._fetched >= every or self._fetched == 0.0) and now - self._tried >= retry
        if not due or not has_net:
            if not self._sats:
                self._sats = self._build(ctx, self._raw)
            if not self._sats and self._err:
                raise ConnectionError(f"{self._err} (next try within {retry / 60:.0f} min)")
            return None if not self._err else self._err
        self._tried = now
        try:
            raw = await self._fetch(ctx)
        except Exception as e:
            self._err = str(e)[:120] or type(e).__name__
            if self._sats:
                return self._err
            raise
        self._err = None
        self._raw = raw
        self._sats = self._build(ctx, raw)
        self._fetched = now
        self._passes_at = -1e18
        ctx.save_state({"v": STATE_VERSION, "fetched": now, "sets": raw, "sig": self._signature(ctx)})
        return None

    # ---- poll -----------------------------------------------------------------------------------------------------

    def _observer(self, ctx: Context) -> orb.Observer | None:
        loc = ctx.secret("location")
        return parse_observer(loc) if loc else None

    async def poll(self, ctx: Context) -> Snapshot:
        orb.need_sgp4()
        cfg = ctx.config
        if not self._loaded:
            self._load(ctx)
        obs = self._observer(ctx)
        remember_home(ctx.id, (obs.lat, obs.lon) if obs is not None else None)   # memory only, for the page's map (#775)
        err = await self._refresh(ctx)
        if not self._sats:
            raise ValueError("no element sets: set 'groups', 'catnr' or 'tle'")
        now = self._now()
        min_el = float(cfg.get("min_elevation", 10))
        hours = float(cfg.get("hours") or 24)
        per = int(cfg.get("per_satellite") or 3)
        facts: dict[str, Any] = {"tracked": len(self._sats)}
        items: list[Item] = []
        sats_fact: list[dict[str, Any]] = []
        for s in self._sats:
            f = orb.fix(s, now, obs)
            if f is None:
                items.append(Item(f"sat/{s.norad}", s.name, Severity.WARN, "element set no longer propagates (decayed or stale)",
                                  labels={"kind": "sat", "norad": str(s.norad)}))
                continue
            above = f.el is not None and f.el > 0
            row = {"norad": s.norad, "name": s.name, "lat": round(f.lat, 1), "lon": round(f.lon, 1),
                   "alt": round(f.alt_km), "speed": round(f.speed_kms, 2), "sunlit": f.sunlit}
            if f.az is not None:
                row.update(az=round(f.az), el=round(f.el or 0), range=round(f.range_km or 0), above=above)
            sats_fact.append(row)
            text = f"{f.lat:+.1f} {f.lon:+.1f}, {f.alt_km:.0f} km"
            if above:
                text = f"overhead az {f.az:.0f} el {f.el:.0f}, " + text
            items.append(Item(f"sat/{s.norad}", s.name, Severity.OK, text, labels={
                "kind": "sat", "norad": str(s.norad), "lat": f"{f.lat:.1f}", "lon": f"{f.lon:.1f}", "alt_km": f"{f.alt_km:.0f}",
                "speed_kms": f"{f.speed_kms:.2f}", "sunlit": "1" if f.sunlit else "",
                **({"az": f"{f.az:.0f}", "el": f"{f.el:.0f}", "range_km": f"{f.range_km:.0f}",
                    "above": "1" if above else ""} if f.az is not None else {})}))
        facts["sats"] = sats_fact
        facts["min_elevation"] = min_el
        facts["hours"] = hours
        if cfg.get("time_format") in ("24h", "12h"):
            facts["time_format"] = cfg["time_format"]        # how pages and boxes write the pass times (#782)
        facts["max_passes"] = int(cfg.get("max_passes") or 12)
        facts["stale_days"] = float(cfg.get("stale_days") or 7)
        facts["above"] = sum(1 for r in sats_fact if r.get("above"))
        facts["no_location"] = obs is None
        age_days = (now - min(s.epoch for s in self._sats)) / 86400.0
        newest = (now - max(s.epoch for s in self._sats)) / 86400.0
        facts["elements_age_days"] = round(age_days, 1)
        facts["elements_fetched"] = int(self._fetched) if self._fetched else 0
        stale_days = facts["stale_days"]
        if newest > stale_days:
            items.append(Item("elements/stale", "Element sets", Severity.WARN,
                              f"newest element set is {newest:.0f} days old: predictions are drifting",
                              labels={"kind": "elements", "age_days": f"{newest:.1f}"}))
        if err:
            facts["refresh_error"] = err
            facts["refresh_tried"] = int(self._tried)
            facts["refresh_retry_s"] = int(RETRY_S)
        if obs is not None:
            await self._update_passes(obs, now, hours, min_el, per, int(cfg.get("max_passes") or 12))
            facts["passes"] = [self._pass_fact(p) for p in self._passes if p.set > now]
            items += self._announce(cfg, now)
        facts["tracks"] = await self._update_tracks(now, {p["norad"] for p in facts.get("passes", ())})
        return Snapshot(items=tuple(items), facts=facts)

    async def _update_tracks(self, now: float, wanted: set[int]) -> list[dict[str, Any]]:
        """The ground track of each satellite, for the world map: from the element sets and the time only. ``wanted``:
        satellites of the listed passes, included beyond ``TRACK_MAX`` (the map follows one of them)."""
        t0 = now - now % TRACK_RECOMPUTE_S
        sats = [s for i, s in enumerate(self._sats) if i < TRACK_MAX or s.norad in wanted]
        sig = (t0, tuple((s.norad, s.epoch) for s in sats))
        if sig != self._tracks_sig:
            def build() -> list[dict[str, Any]]:
                out = []
                for s in sats:
                    tr = orb.ground_track(s, t0, TRACK_RECOMPUTE_S)
                    if tr and len(tr[2]) > 1:
                        out.append({"norad": s.norad, "period": round(orb.period_s(s) or 0), "t0": tr[0],
                                    "step": tr[1], "points": tr[2]})
                return out

            self._tracks = await asyncio.get_running_loop().run_in_executor(None, build)
            self._tracks_sig = sig
        return self._tracks

    async def _update_passes(self, obs: orb.Observer, now: float, hours: float, min_el: float, per: int, maxn: int) -> None:
        sig = (obs, len(self._sats), self._fetched, hours, min_el, per, maxn)
        live = [p for p in self._passes if p.set > now]
        if sig == self._passes_sig and now - self._passes_at < PASS_RECOMPUTE_S and len(live) == len(self._passes):
            return
        if sig == self._passes_sig and now - self._passes_at < PASS_RECOMPUTE_S:
            self._passes = live  # a pass ended: drop it, the next recompute adds what came into range
            return
        sats = list(self._sats)

        def search() -> list[orb.Pass]:
            found: list[orb.Pass] = []
            for s in sats:
                found += orb.find_passes(s, obs, now, hours, min_el, per)
            found.sort(key=lambda p: p.rise)
            return found[:maxn]

        # up to a few seconds of CPU with hundreds of satellites over 72 h: off the event loop
        self._passes = await asyncio.get_running_loop().run_in_executor(None, search)
        self._passes_at, self._passes_sig = now, sig

    @staticmethod
    def _pass_fact(p: orb.Pass) -> dict[str, Any]:
        return {"norad": p.norad, "name": p.name, "rise": int(p.rise), "peak": int(p.peak), "set": int(p.set),
                "max_el": round(p.max_el), "rise_az": round(p.rise_az), "peak_az": round(p.peak_az),
                "set_az": round(p.set_az), "visible": p.visible, "arc": [list(a) for a in p.arc]}

    def _announce(self, cfg: Mapping[str, Any], now: float) -> list[Item]:
        mins = cfg.get("alert_minutes")
        if not mins:
            return []
        sev = Severity.parse(cfg.get("alert_severity") or "info")
        out = []
        for p in self._passes:
            if p.set <= now or p.rise - now > int(mins) * 60:
                continue
            if cfg.get("alert_visible_only", True) and not p.visible:
                continue
            when = "in progress" if p.rise <= now else f"rises in {_hms(p.rise, now)}"
            out.append(Item(f"pass/{p.norad}", f"{p.name} pass", sev,
                            f"{when}, peak {p.max_el:.0f} deg" + (", visible" if p.visible else ""),
                            labels={"kind": "pass", "norad": str(p.norad), "rise": str(int(p.rise)),
                                                  "max_el": f"{p.max_el:.0f}", "visible": "1" if p.visible else ""}))
        return out

    async def test(self, ctx: Context) -> str:
        orb.need_sgp4()
        self._observer(ctx)  # a malformed location fails the test; a missing one is fine (positions only)
        raw = await self._fetch(ctx) if (ctx.config.get("groups") is None or ctx.config.get("groups") or ctx.config.get("catnr")) else []
        sats = self._build(ctx, raw)
        return f"connected; {len(sats)} element sets"


def _tle_text(cfg: Mapping[str, Any]) -> str:
    v = cfg.get("tle")
    return "\n".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v or "")


def _sgp4_ok() -> bool:
    try:
        orb.need_sgp4()
    except orb.OrbitError:
        return False
    return True


# ---- widgets ---------------------------------------------------------------------------------------------------


def _passes_of(view: SourceView) -> list[dict[str, Any]]:
    return [p for p in view.facts.get("passes") or [] if isinstance(p, dict) and p.get("set", 0) > view.now]


PASS_COLUMNS = (
    Column("SATELLITE", 8, 10),
    Column("RISE", 5, 9),
    Column("IN", 6, 8, "r"),
    Column("MAX", 4, 7, "r"),
    Column("DUR", 4, 4, "r"),
    Column("FROM", 4, 3),
    Column("VIS", 3, 5),
)


def _compass(az: float) -> str:
    return ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int(((az % 360) + 22.5) // 45) % 8]


class PassesWidget(PixelPasses):
    """The next passes, soonest first: satellite, rise time (local), countdown, peak elevation, duration, where it rises,
    and ``VIS`` for a visible pass (dark sky, sunlit satellite). A pass in progress is highlighted. On a graphics display
    it is a picture (``plugins/_satellites_pixels.py``). Options: ``max`` (passes), ``visible_only``, ``pixels``."""

    size_hints = SizeHints((32, 4), (80, 20), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "maximum": 50, "title": "Most rows"},
        "visible_only": {"type": "boolean", "default": False, "title": "Only visible passes"},
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
                   "description": "auto: drawn in pixels on graphics displays that support it; off: always text"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.visible_only = bool(o.get("visible_only"))
        self.init_pixels(o)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "tracked" not in f:
            notice(canvas, view, "no data")
            return
        if f.get("no_location"):
            notice(canvas, view, "set the location secret to list passes")
            return
        passes = [p for p in _passes_of(view) if p.get("visible") or not self.visible_only]
        if not passes:
            notice(canvas, view, "no passes in the look-ahead window")
            return
        rows = []
        twelve = f.get("time_format") == "12h"
        for p in passes[: self.max] if self.max else passes:
            live = p["rise"] <= view.now < p["set"]
            fg = C_GREEN if live else (C_CYAN if p.get("visible") else C_WHITE)
            rows.append((Cell(p["name"], fg, live),
                         Cell(_clock(p["rise"], view.tz, twelve), fg, live),
                         Cell("NOW" if live else _hms(p["rise"], view.now), C_YELLOW if live else C_GREY, live),
                         Cell(f"{p['max_el']}\u00b0", fg),
                         Cell(f"{max(1, round((p['set'] - p['rise']) / 60))}m", C_GREY),
                         Cell(_compass(p["rise_az"]), C_GREY),
                         Cell("vis" if p.get("visible") else "", C_CYAN)))
        draw_table(canvas, PASS_COLUMNS, rows)


class TilesWidget:
    """Where the satellites are now: latitude/longitude (rounded to a degree), altitude, speed, and the countdown to the
    next pass. One tile per satellite; option ``max``."""

    size_hints = SizeHints((24, 4), (80, 14), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "maximum": 20, "title": "Most tiles"},
        "name": {"type": "string", "maxLength": 24, "title": "Only the satellite whose name contains this"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.name = str(o.get("name") or "").lower()

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        sats = [s for s in view.facts.get("sats") or [] if isinstance(s, dict)]
        if "tracked" not in view.facts:
            notice(canvas, view, "no data")
            return
        if self.name:
            sats = [s for s in sats if self.name in str(s.get("name", "")).lower()]
        if not sats:
            notice(canvas, view, "no satellite")
            return
        nxt: dict[int, dict[str, Any]] = {}
        for p in _passes_of(view):
            nxt.setdefault(p["norad"], p)
        tiles = []
        for s in sats[: self.max] if self.max else sats:
            lat, lon = s["lat"], s["lon"]
            pos = f"{abs(lat):.0f}{'N' if lat >= 0 else 'S'} {abs(lon):.0f}{'E' if lon >= 0 else 'W'}"
            p = nxt.get(s["norad"])
            if s.get("above"):
                note, fg = f"overhead el {s['el']}", C_GREEN
            elif p:
                note = f"pass in {_hms(p['rise'], view.now)}" + (" vis" if p.get("visible") else "")
                fg = C_CYAN
            else:
                note, fg = f"{s['alt']} km {s['speed']:.1f} km/s", C_GREY
            tiles.append(Tile(s["name"], pos, fg if s.get("above") else C_WHITE, note))
        draw_tiles(canvas, tiles, 20)


P_RING, P_ARC, P_SAT = 0, 1, 2


class SkyWidget(PixelSky):
    """A polar sky plot, north up: the horizon, rings at 30 and 60 degrees, the satellites above the horizon with their
    names, and the path of the pass now in progress or the next one. On a graphics display whose client shows pixel boxes
    it is a picture (``plugins/_satellites_pixels.py``). Options: ``labels``, ``pixels``, ``hour_format``."""

    size_hints = SizeHints((24, 11), (60, 33), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "labels": {"type": "boolean", "default": True, "title": "Name the satellites"},
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
                   "description": "auto: drawn in pixels on graphics displays that support it; off: always text"},
        "hour_format": {"enum": ["24h", "12h"], "title": "Hours (picture)",
                        "description": "Empty: the time format of the source, else 24h"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.labels = bool((options or {}).get("labels", True))
        self.init_pixels(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "tracked" not in f:
            notice(canvas, view, "no data")
            return
        if f.get("no_location"):
            notice(canvas, view, "set the location secret for a sky plot")
            return
        g = caps.glyphs
        half = g.half_blocks
        vpc, ys = (2, 1.0) if half else (1, 0.5)
        R = min((canvas.w - 1) // 2 - 3, int((canvas.h // 2 - 1.5) * vpc / ys))
        if R < 6:
            above = [s for s in f.get("sats") or [] if isinstance(s, dict) and s.get("above")]
            canvas.text_ellipsis(0, 0, f"{len(above)} above the horizon", canvas.w, C_GREEN if above else C_GREY)
            for i, s in enumerate(above[: max(0, canvas.h - 1)]):
                canvas.text_ellipsis(0, i + 1, f"{s['name']} {_compass(s['az'])} {s['el']}", canvas.w, C_WHITE)
            return
        cx, cy = canvas.w // 2, (canvas.h // 2) * vpc

        def at(az: float, el: float) -> tuple[int, int]:
            rr = R * (90.0 - max(0.0, el)) / 90.0
            a = math.radians(az)
            return round(cx + rr * math.sin(a)), round(cy - rr * math.cos(a) * ys)

        px = PixelCanvas(canvas.w, canvas.h, g)
        for el in (0, 30, 60):
            px.circle(cx, cy, round(R * (90 - el) / 90), C_GREEN, P_RING)
        ry = round(R * ys)
        px.line(cx, cy - ry, cx, cy + ry, C_GREEN, P_RING, every=2)
        px.line(cx - R, cy, cx + R, cy, C_GREEN, P_RING, every=2)
        # the pass arc: one in progress, else the next one
        passes = _passes_of(view)
        arc_pass = next((p for p in passes if p["rise"] <= view.now < p["set"]), passes[0] if passes else None)
        if arc_pass and len(arc_pass.get("arc") or ()) >= 2:
            pts = [at(a, e) for a, e in arc_pass["arc"]]
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                px.line(x0, y0, x1, y1, C_CYAN, P_ARC)
        marks = []
        for s in f.get("sats") or []:
            if isinstance(s, dict) and s.get("above"):
                x, y = at(s["az"], s["el"])
                marks.append((s, x, y))
                if half:
                    px.disc_cell(x, y // 2, C_WHITE if s.get("sunlit") else C_GREY, P_SAT)
        px.flush(canvas)
        crow = cy // vpc
        for ch, x, y in (("N", cx, 0), ("S", cx, canvas.h - 1), ("E", cx + R + 2, crow), ("W", cx - R - 2, crow)):
            if 0 <= x < canvas.w and 0 <= y < canvas.h:
                canvas.text(x, y, ch, C_GREEN, bold=True)
        canvas.text(0, 0, f"{len(marks)} up", C_GREEN)
        for s, x, y in marks:
            cell_y = y // vpc if half else y
            if not half:
                canvas.text(x, cell_y, "o", C_WHITE if s.get("sunlit") else C_GREY, bold=True)
            if self.labels and 0 <= cell_y < canvas.h:
                lx = x + 2 if x + 2 + len(s["name"]) <= canvas.w else max(0, x - 1 - len(s["name"]))
                canvas.text_ellipsis(lx, cell_y, s["name"], canvas.w - lx, C_YELLOW, bold=True)
        if view.status.state.value != "fresh":
            t = f"STALE {fmt_age(view.age) if view.age is not None else '?'}"
            canvas.text(canvas.w - len(t), canvas.h - 1, t, C_YELLOW, bold=True)


SatellitesPlugin.widgets = {"passes": PassesWidget, "tiles": TilesWidget, "sky": SkyWidget, "problems": ProblemsWidget}
